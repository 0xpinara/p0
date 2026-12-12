"""Monotonic WebSocket + HTTP cursor stream ingestor for the 32-tick Space Race window."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Callable

import websockets

from p0.client import SpaceRaceClient
from p0.config import Config
from p0.db import GroundDB

logger = logging.getLogger(__name__)


def resolve_resume_cursor(
    local_epoch: int,
    local_last_seq: int,
    *,
    server_epoch: int,
    latest_seq: int,
    min_available_seq: int,
) -> tuple[int, bool]:
    """Compute safe after_seq and whether a stream_epoch reset occurred."""
    if server_epoch != local_epoch or latest_seq < local_last_seq:
        return 0, True
    if local_last_seq == 0 and min_available_seq > 1:
        return min_available_seq - 1, False
    return max(local_last_seq, max(0, min_available_seq - 1)), False


class StreamIngestor:
    """Persists every CompanyStreamPacket into SQLite WAL across reconnects & epoch resets."""

    def __init__(
        self,
        config: Config,
        client: SpaceRaceClient,
        db: GroundDB,
        *,
        on_packet: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.config = config
        self.client = client
        self.db = db
        self.on_packet = on_packet
        self._stop = asyncio.Event()

    def stop(self) -> None:
        self._stop.set()

    def poll_http_once(self, *, limit: int = 1000) -> dict[str, Any]:
        """Single HTTP cursor catch-up pass over GET /v1/company/stream."""
        local_epoch, local_last_seq = self.db.get_cursor()
        resp = self.client.poll_stream(after_seq=local_last_seq, limit=limit)
        server_epoch = int(resp.get("stream_epoch", local_epoch or 1))
        latest_seq = int(resp.get("latest_seq", local_last_seq))
        min_avail = int(resp.get("min_available_seq", 0))

        resume_after, reset = resolve_resume_cursor(
            local_epoch,
            local_last_seq,
            server_epoch=server_epoch,
            latest_seq=latest_seq,
            min_available_seq=min_avail,
        )
        if reset:
            logger.warning(
                "Stream epoch reset detected (local=%s/%s -> server=%s/%s); resetting cursor to 0",
                local_epoch,
                local_last_seq,
                server_epoch,
                latest_seq,
            )
            self.db.set_cursor(server_epoch, 0)
            resp = self.client.poll_stream(after_seq=0, limit=limit)

        evicted_seq = resp.get("buffer_evicted_before_seq")
        evicted_tick = resp.get("buffer_evicted_before_tick")
        if evicted_seq is not None and local_last_seq > 0 and local_last_seq < int(evicted_seq):
            self.db.log_eviction_gap(server_epoch, local_last_seq, int(evicted_seq), evicted_tick)

        packets = resp.get("packets") or []
        inserted = self.db.upsert_packets(server_epoch, packets)
        if self.on_packet:
            for pkt in packets:
                self.on_packet(pkt)
        return {
            "stream_epoch": server_epoch,
            "inserted": inserted,
            "received": len(packets),
            "has_more": bool(resp.get("has_more", False)),
            "latest_seq": latest_seq,
            "resume_after": resume_after,
        }

    def drain_http(self, *, max_pages: int = 10) -> int:
        """Drain all currently available retained packets via HTTP cursor polling."""
        total = 0
        for _ in range(max_pages):
            res = self.poll_http_once(limit=1000)
            total += res["inserted"]
            if not res["has_more"] or res["received"] == 0:
                break
        return total

    def handle_ws_frame(self, frame: dict[str, Any], current_epoch: int) -> int:
        """Process a single decoded WS JSON frame (hello or CompanyStreamPacket)."""
        if frame.get("kind") == "hello":
            server_epoch = int(frame.get("stream_epoch", current_epoch or 1))
            local_epoch, local_last_seq = self.db.get_cursor()
            latest_seq = int(frame.get("latest_seq", 0))
            if server_epoch != local_epoch or latest_seq < local_last_seq:
                self.db.set_cursor(server_epoch, 0)
            evicted_seq = frame.get("buffer_evicted_before_seq")
            evicted_tick = frame.get("buffer_evicted_before_tick")
            if evicted_seq is not None and local_last_seq > 0 and local_last_seq < int(evicted_seq):
                self.db.log_eviction_gap(server_epoch, local_last_seq, int(evicted_seq), evicted_tick)
            return server_epoch

        if "seq" in frame:
            self.db.upsert_packets(current_epoch or 1, [frame])
            if self.on_packet:
                self.on_packet(frame)
        return current_epoch

    async def run_ws_forever(self) -> None:
        """Maintain live WebSocket connection with ticket auth and exponential backoff."""
        backoff = self.config.ws_backoff_min_s
        while not self._stop.is_set():
            try:
                ticket_resp = await asyncio.to_thread(self.client.mint_ws_ticket)
                ticket = ticket_resp["ticket"]
                local_epoch, local_last_seq = self.db.get_cursor()
                url = f"{self.config.ws_base_url}/ws/company/stream?ticket={ticket}&after_seq={local_last_seq}"
                async with websockets.connect(url, ping_interval=20, ping_timeout=20) as ws:
                    backoff = self.config.ws_backoff_min_s
                    epoch = local_epoch or 1
                    async for raw in ws:
                        if self._stop.is_set():
                            break
                        frame = json.loads(raw)
                        epoch = self.handle_ws_frame(frame, epoch)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("WS stream disconnected (%s); reconnecting in %.1fs", exc, backoff)
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(self.config.ws_backoff_max_s, backoff * 2.0)
