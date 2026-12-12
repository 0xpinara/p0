"""Read-only HTTP /status & /health server for judges, dashboards, and Azure Container Apps."""

from __future__ import annotations

import json
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


def _strategist_summary(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """Latest Claude Fable 5.2 strategist review and total spend (table exists once it has run)."""
    try:
        row = conn.execute(
            "SELECT tick, trigger_reason, effort, model, ok, risk_level, advice_json, directives_json, error "
            "FROM strategist_advice ORDER BY id DESC LIMIT 1"
        ).fetchone()
        reviews, spend = conn.execute("SELECT COUNT(*), COALESCE(SUM(cost_usd), 0) FROM strategist_advice").fetchone()
    except sqlite3.OperationalError:
        return None
    if row is None:
        return {"reviews": 0, "spend_usd": 0.0, "latest": None}
    advice = json.loads(row["advice_json"]) if row["advice_json"] else {}
    return {
        "reviews": reviews,
        "spend_usd": round(float(spend), 4),
        "latest": {
            "tick": row["tick"],
            "trigger": str(row["trigger_reason"])[:200],
            "effort": row["effort"],
            "model": row["model"],
            "ok": bool(row["ok"]),
            "risk_level": row["risk_level"],
            "assessment": advice.get("assessment"),
            "diagnosis": advice.get("diagnosis"),
            "recommendations": advice.get("recommendations"),
            "directives": json.loads(row["directives_json"]) if row["directives_json"] else None,
            "error": row["error"],
        },
    }


def build_status_payload(db_path: Path) -> dict[str, Any]:
    """Read latest telemetry, cursor, eviction gaps, and recent actions from SQLite WAL."""
    if not db_path.exists():
        return {"ok": False, "error": f"Database not found at {db_path}"}

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        cursor_rows = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM cursor_state").fetchall()}
        pkt_count = conn.execute("SELECT COUNT(*) FROM stream_packets").fetchone()[0]
        gap_count = conn.execute("SELECT COUNT(*) FROM eviction_gaps").fetchone()[0]
        latest_telem_row = conn.execute(
            "SELECT tick, compact, payload_json, fetched_at FROM telemetry_snapshots ORDER BY id DESC LIMIT 1"
        ).fetchone()
        recent_actions = [
            dict(r)
            for r in conn.execute(
                "SELECT idempotency_key, tick_submitted, status, dry_run, created_at FROM action_ledger ORDER BY created_at DESC LIMIT 15"
            ).fetchall()
        ]
        strategist = _strategist_summary(conn)
    finally:
        conn.close()

    telem_summary: dict[str, Any] = {}
    if latest_telem_row:
        payload = json.loads(latest_telem_row["payload_json"])
        score = payload.get("score") or {}
        assemblies = payload.get("assemblies") or {}
        telem_summary = {
            "tick": latest_telem_row["tick"],
            "compact": bool(latest_telem_row["compact"]),
            "fetched_at": latest_telem_row["fetched_at"],
            "company": score.get("name") or payload.get("name"),
            "cash_usd": score.get("cash", payload.get("cash_usd")),
            "net_economic_value": score.get("net_economic_value", payload.get("net_economic_value")),
            "physical_off_earth_assets_value": score.get("physical_off_earth_assets_value"),
            "beamed_power_revenue_usd": score.get("beamed_power_revenue_usd"),
            "orbital_compute_revenue_usd": score.get("orbital_compute_revenue_usd"),
            "booster_recovered_count": score.get("booster_recovered_count"),
            "rud_count": score.get("rud_count"),
            "overheat_ticks": score.get("overheat_ticks"),
            "brownout_ticks": score.get("brownout_ticks"),
            "vacuum_shipyard_deployed": score.get("vacuum_shipyard_deployed"),
            "assembly_count": len(assemblies),
            "assemblies": [
                {
                    "id": aid,
                    "label": a.get("label"),
                    "node_id": a.get("node_id"),
                    "health": a.get("health"),
                    "fdir": a.get("site_autonomy_program_id"),
                }
                for aid, a in assemblies.items()
            ],
        }

    return {
        "ok": True,
        "stream": {
            "stream_epoch": int(cursor_rows.get("stream_epoch", 0)),
            "last_seq": int(cursor_rows.get("last_seq", 0)),
            "packets_stored": pkt_count,
            "eviction_gaps": gap_count,
        },
        "telemetry": telem_summary,
        "recent_actions": recent_actions,
        "strategist": strategist,
    }


def make_handler(db_path: Path) -> type[BaseHTTPRequestHandler]:
    class StatusHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path in ("/", "/status", "/health"):
                body = json.dumps(build_status_payload(db_path), indent=2).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            print(json.dumps({"event": "http_get", "path": self.path, "client": self.client_address[0]}), flush=True)

    return StatusHandler


def run_status_server(db_path: Path, host: str = "0.0.0.0", port: int = 8080) -> None:
    server = ThreadingHTTPServer((host, port), make_handler(db_path))
    print(json.dumps({"event": "status_server_started", "host": host, "port": port, "db": str(db_path)}), flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
