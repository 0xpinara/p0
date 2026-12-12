"""Autonomous Space Race control daemon (dry-run by default; requires explicit live flag)."""

from __future__ import annotations

import asyncio
import logging
import signal
from typing import Any

from p0.client import DsnQuotaExceededError, SpaceRaceClient
from p0.config import Config
from p0.db import GroundDB
from p0.ingestor import StreamIngestor
from p0.planner import PlanDecision, plan_next_batch
from p0.strategist import AdviceStore, Strategist, apply_guards, guarded_nodes_view

logger = logging.getLogger(__name__)


class ControlDaemon:
    """Runs passive WS stream ingestion + periodic DSN-safe planning & idempotent execution."""

    def __init__(self, config: Config, client: SpaceRaceClient, db: GroundDB) -> None:
        self.config = config
        self.client = client
        self.db = db
        self.ingestor = StreamIngestor(config, client, db)
        self.advice = AdviceStore(db)
        self._stop = asyncio.Event()

    def stop(self) -> None:
        self._stop.set()
        self.ingestor.stop()

    def step_once(self) -> PlanDecision:
        """Execute a single planning/dispatch cycle (strictly read-only when dry_run=True)."""
        who = self.client.whoami()
        tick = int(who.get("tick", 0))
        macro = self.client.get_macro_market()
        world_nodes: dict[str, Any] | None = None
        try:
            world = self.client.get_world()
            raw_nodes = world.get("nodes")
            if isinstance(raw_nodes, dict):
                world_nodes = raw_nodes
            elif isinstance(raw_nodes, list):
                world_nodes = {n["id"]: n for n in raw_nodes if isinstance(n, dict) and "id" in n}
        except Exception as exc:
            logger.warning("Failed to fetch /v1/world nodes for debris gate: %s", exc)
            world_nodes = None

        # Pull full telemetry if free quota permits, otherwise fall back to compact or DB cache
        telem: dict[str, Any] | None = None
        try:
            telem = self.client.get_telemetry(compact=False, current_tick=tick, enforce_free_quota=True)
            self.db.save_telemetry(tick, False, telem)
        except DsnQuotaExceededError:
            try:
                telem = self.client.get_telemetry(compact=True, current_tick=tick, enforce_free_quota=True)
                self.db.save_telemetry(tick, True, telem)
            except DsnQuotaExceededError:
                telem = self.db.latest_telemetry()

        if telem is None:
            return PlanDecision("wait_telemetry", "No telemetry available yet", [], f"wait-{tick}")

        # Strategist directives (if any) can only tighten: avoided shells look hazardous to the
        # planner, and the guard strips launches/builds the gates forbid. The debris gate is
        # always on, so a launch with no debris data or a hazardous destination holds on the pad.
        directives = self.advice.active_directives(tick)
        planner_nodes = guarded_nodes_view(world_nodes, directives, tick, telemetry=telem)
        decision = plan_next_batch(telem, macro, planner_nodes)
        decision = apply_guards(decision, telemetry=telem, nodes=planner_nodes, directives=directives, tick=tick)
        if not decision.actions:
            return decision

        if self.db.has_action_key(decision.idempotency_key):
            logger.info("Skipping already-recorded batch %s (%s)", decision.idempotency_key, decision.phase)
            return decision

        self.db.record_action_intent(
            decision.idempotency_key,
            decision.actions,
            tick_submitted=tick,
            dry_run=self.config.dry_run,
        )

        if self.config.dry_run:
            logger.info(
                "[DRY-RUN] Would submit %d actions (%s): %s",
                len(decision.actions),
                decision.phase,
                decision.summary,
            )
            return decision

        resp = self.client.submit_actions(decision.actions, idempotency_key=decision.idempotency_key)
        self.db.update_action_result(decision.idempotency_key, "queued", resp)
        logger.info("[LIVE] Queued %d actions (%s): %s", len(decision.actions), decision.phase, resp)
        return decision

    async def run_forever(self, *, loop_interval_s: float = 4.0, strategist: Strategist | None = None) -> None:
        """Run WebSocket stream ingestor (and optionally the Claude strategist) alongside the control loop."""
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self.stop)
            except NotImplementedError:
                pass

        # Drain retained HTTP packets before opening live WebSocket
        await asyncio.to_thread(self.ingestor.drain_http)
        ws_task = asyncio.create_task(self.ingestor.run_ws_forever())
        strategist_task = asyncio.create_task(strategist.run_forever(self._stop)) if strategist else None
        try:
            while not self._stop.is_set():
                try:
                    await asyncio.to_thread(self.step_once)
                except Exception as exc:
                    logger.exception("Control loop error: %s", exc)
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=loop_interval_s)
                except asyncio.TimeoutError:
                    pass
        finally:
            self.stop()
            for task in (ws_task, strategist_task):
                if task is None:
                    continue
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
