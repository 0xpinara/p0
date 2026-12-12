"""Tests for GroundDB, SpaceRaceClient safety/DSN guards, and StreamIngestor."""

from __future__ import annotations

import httpx
import pytest

from p0.client import DsnBudgetGuard, DsnQuotaExceededError, DryRunGuardError, SpaceRaceClient
from p0.config import Config
from p0.db import GroundDB
from p0.ingestor import StreamIngestor, resolve_resume_cursor


def test_ground_db_packets_cursor_and_idempotency(tmp_path):
    db = GroundDB(tmp_path / "ground.sqlite3")
    assert db.get_cursor() == (0, 0)

    pkts = [
        {"seq": 10, "tick": 100, "kind": "telemetry_pulse", "data": {"cash": 4e6}},
        {"seq": 11, "tick": 101, "kind": "action_receipt", "data": {"ok": True}},
    ]
    assert db.upsert_packets(1, pkts) == 2
    # Idempotent re-insert
    assert db.upsert_packets(1, pkts) == 0
    assert db.get_cursor() == (1, 11)
    assert db.packet_count() == 2

    receipts = db.get_packets(kind="action_receipt")
    assert len(receipts) == 1
    assert receipts[0]["seq"] == 11

    assert db.record_action_intent("key-1", [{"kind": "spot_trade"}], tick_submitted=100, dry_run=True) is True
    assert db.record_action_intent("key-1", [{"kind": "spot_trade"}], tick_submitted=100, dry_run=True) is False
    assert db.has_action_key("key-1") is True
    db.close()


def test_dsn_budget_guard():
    guard = DsnBudgetGuard(compact_limit=6, full_limit=2, window_ticks=8)
    for t in range(100, 106):
        assert guard.can_pull(t, compact=True)
        guard.record_pull(t, compact=True)
    assert not guard.can_pull(106, compact=True)
    # After 8 ticks pass from tick 100 -> tick 108 frees a slot
    assert guard.can_pull(108, compact=True)

    assert guard.can_pull(100, compact=False)
    guard.record_pull(100, compact=False)
    assert guard.can_pull(102, compact=False)
    guard.record_pull(102, compact=False)
    assert not guard.can_pull(105, compact=False)
    assert guard.can_pull(108, compact=False)


def test_client_dry_run_blocks_mutations_and_retries_get():
    calls = {"get": 0, "post": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/v1/company/whoami":
            calls["get"] += 1
            if calls["get"] == 1:
                raise httpx.RemoteProtocolError("simulated stream reset")
            return httpx.Response(200, json={"company_id": "co-38335", "tick": 2200})
        if request.method == "GET" and request.url.path == "/v1/company/telemetry":
            return httpx.Response(200, json={"tick": 2200, "compact": True})
        calls["post"] += 1
        return httpx.Response(200, json={"ok": True})

    cfg = Config(api_token="test-token", dry_run=True)
    client = SpaceRaceClient(cfg, transport=httpx.MockTransport(handler))
    who = client.whoami()
    assert who["company_id"] == "co-38335"
    assert calls["get"] == 2  # single retry succeeded

    with pytest.raises(DryRunGuardError):
        client.submit_actions([{"kind": "spot_trade"}], idempotency_key="k1")
    with pytest.raises(DryRunGuardError):
        client.run_flight_test_stand({"blueprint_id": "bp_starter_lifter_mk1"})
    with pytest.raises(DryRunGuardError):
        client.run_autonomy_test_stand({"program_id": "site_fdir"})
    assert calls["post"] == 0

    # Enforce free DSN quota on telemetry
    for _ in range(6):
        client.get_telemetry(compact=True, current_tick=2200)
    with pytest.raises(DsnQuotaExceededError):
        client.get_telemetry(compact=True, current_tick=2201)
    client.close()


def test_ingestor_epoch_reset_and_ws_hello(tmp_path):
    assert resolve_resume_cursor(1, 500, server_epoch=2, latest_seq=12, min_available_seq=1) == (0, True)
    assert resolve_resume_cursor(1, 500, server_epoch=1, latest_seq=10, min_available_seq=1) == (0, True)
    assert resolve_resume_cursor(1, 100, server_epoch=1, latest_seq=200, min_available_seq=150) == (149, False)

    db = GroundDB(tmp_path / "stream.sqlite3")
    db.set_cursor(1, 400)

    def handler(request: httpx.Request) -> httpx.Response:
        after_seq = int(request.url.params.get("after_seq", "0"))
        if after_seq == 400:
            return httpx.Response(
                200,
                json={
                    "stream_epoch": 2,
                    "latest_seq": 5,
                    "min_available_seq": 1,
                    "has_more": False,
                    "packets": [],
                },
            )
        return httpx.Response(
            200,
            json={
                "stream_epoch": 2,
                "latest_seq": 5,
                "min_available_seq": 1,
                "has_more": False,
                "packets": [
                    {"seq": 4, "tick": 2210, "kind": "telemetry_pulse", "data": {}},
                    {"seq": 5, "tick": 2211, "kind": "event", "data": {}},
                ],
            },
        )

    cfg = Config(api_token="t", dry_run=True)
    client = SpaceRaceClient(cfg, transport=httpx.MockTransport(handler))
    ing = StreamIngestor(cfg, client, db)
    res = ing.poll_http_once()
    assert res["stream_epoch"] == 2
    assert res["inserted"] == 2
    assert db.get_cursor() == (2, 5)

    # Test WS hello frame + live packet
    ep = ing.handle_ws_frame(
        {"kind": "hello", "stream_epoch": 2, "latest_seq": 6, "buffer_evicted_before_seq": None},
        2,
    )
    assert ep == 2
    ing.handle_ws_frame({"seq": 6, "tick": 2212, "kind": "action_receipt", "data": {"ok": True}}, ep)
    assert db.get_cursor() == (2, 6)
    client.close()
    db.close()
