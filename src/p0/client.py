"""Space Race v18.3 HTTP client with DSN quota guard and dry-run safety gate."""

from __future__ import annotations

from collections import deque
from typing import Any

import httpx

from p0.config import Config


class DryRunGuardError(RuntimeError):
    """Raised when a mutating or metered endpoint is called while dry_run=True."""


class DsnQuotaExceededError(RuntimeError):
    """Raised when a telemetry pull would exceed the free 8-tick DSN allowance."""


class DsnBudgetGuard:
    """Enforces v18.3 free-tier telemetry quotas (6 compact / 8 ticks, 2 full / 8 ticks)."""

    def __init__(self, compact_limit: int = 6, full_limit: int = 2, window_ticks: int = 8) -> None:
        self.compact_limit = compact_limit
        self.full_limit = full_limit
        self.window_ticks = window_ticks
        self._compact_ticks: deque[int] = deque()
        self._full_ticks: deque[int] = deque()

    def _prune(self, buf: deque[int], current_tick: int) -> None:
        cutoff = current_tick - self.window_ticks
        while buf and buf[0] <= cutoff:
            buf.popleft()

    def can_pull(self, current_tick: int, *, compact: bool) -> bool:
        buf = self._compact_ticks if compact else self._full_ticks
        limit = self.compact_limit if compact else self.full_limit
        self._prune(buf, current_tick)
        return len(buf) < limit

    def record_pull(self, current_tick: int, *, compact: bool) -> None:
        buf = self._compact_ticks if compact else self._full_ticks
        self._prune(buf, current_tick)
        buf.append(current_tick)


class SpaceRaceClient:
    """Thin 1:1 HTTP/1.1 client for Space Race v18.3."""

    def __init__(
        self,
        config: Config,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.config = config
        self.dsn_guard = DsnBudgetGuard(
            compact_limit=config.compact_free_per_8t,
            full_limit=config.full_free_per_8t,
        )
        headers = {
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
        }
        if config.api_token:
            headers["Authorization"] = f"Bearer {config.api_token}"
        self._client = httpx.Client(
            base_url=config.base_url,
            headers=headers,
            timeout=config.http_timeout_s,
            http2=False,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "SpaceRaceClient":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def _get_json(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Idempotent GET with a single retry on transient transport reset errors."""
        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                resp = self._client.get(path, params=params)
                resp.raise_for_status()
                return resp.json()
            except (httpx.RemoteProtocolError, httpx.ReadError, httpx.ConnectError) as exc:
                last_exc = exc
                if attempt == 1:
                    raise
        assert last_exc is not None
        raise last_exc

    # --- Read-only endpoints (safe in dry_run) ---

    def whoami(self) -> dict[str, Any]:
        return self._get_json("/v1/company/whoami")

    def get_catalog(self) -> dict[str, Any]:
        return self._get_json("/v1/catalog")

    def get_world(self) -> dict[str, Any]:
        return self._get_json("/v1/world")

    def get_schema(self) -> dict[str, Any]:
        return self._get_json("/v1/schema")

    def get_leaderboard(self) -> dict[str, Any]:
        return self._get_json("/v1/leaderboard")

    def get_macro_market(self) -> dict[str, Any]:
        return self._get_json("/v1/market/macro")

    def get_orderbook(self) -> dict[str, Any]:
        return self._get_json("/v1/market/orderbook")

    def get_rfps(self) -> dict[str, Any]:
        return self._get_json("/v1/rfps")

    def poll_stream(self, *, after_seq: int = 0, limit: int = 200) -> dict[str, Any]:
        return self._get_json("/v1/company/stream", params={"after_seq": after_seq, "limit": limit})

    def mint_ws_ticket(self) -> dict[str, Any]:
        """Read-only auth ticket mint ($0, safe in dry-run for passive stream ingestion)."""
        resp = self._client.post("/v1/company/ws-ticket")
        resp.raise_for_status()
        return resp.json()

    def get_telemetry(
        self,
        *,
        compact: bool = True,
        current_tick: int | None = None,
        enforce_free_quota: bool = True,
    ) -> dict[str, Any]:
        if enforce_free_quota and current_tick is not None:
            if not self.dsn_guard.can_pull(current_tick, compact=compact):
                raise DsnQuotaExceededError(
                    f"Free DSN quota reached for {'compact' if compact else 'full'} pull at tick {current_tick}"
                )
        params = {"compact": 1 if compact else 0}
        data = self._get_json("/v1/company/telemetry", params=params)
        tick = int(data.get("tick", current_tick or 0))
        self.dsn_guard.record_pull(tick, compact=compact)
        return data

    # --- Mutating / metered endpoints (blocked in dry_run) ---

    def _assert_live(self, op_name: str) -> None:
        if self.config.dry_run:
            raise DryRunGuardError(f"Blocked '{op_name}' because dry_run=True")

    def submit_actions(
        self,
        actions: list[dict[str, Any]],
        *,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Queue 1..=64 typed actions. Never blindly retried; requires idempotency_key."""
        self._assert_live("submit_actions")
        if not actions:
            raise ValueError("actions must be non-empty")
        if len(actions) > self.config.max_actions_per_batch:
            raise ValueError(f"actions batch exceeds cap ({self.config.max_actions_per_batch})")
        if not idempotency_key:
            raise ValueError("idempotency_key is required")
        resp = self._client.post(
            "/v1/company/actions",
            json={"actions": actions, "idempotency_key": idempotency_key},
        )
        resp.raise_for_status()
        return resp.json()

    def run_flight_test_stand(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Metered $2,000/run HITL flight stand. Never auto-retried."""
        self._assert_live("run_flight_test_stand")
        resp = self._client.post("/v1/company/test-stand/flight", json=payload)
        resp.raise_for_status()
        return resp.json()

    def run_autonomy_test_stand(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Metered $750/run HITL site autonomy stand. Never auto-retried."""
        self._assert_live("run_autonomy_test_stand")
        resp = self._client.post("/v1/company/test-stand/autonomy", json=payload)
        resp.raise_for_status()
        return resp.json()
