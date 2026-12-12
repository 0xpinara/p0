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


DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>p0 Mission Control — Space Race Ground Segment</title>
<style>
  :root { --bg:#070a10; --card:#101622; --line:#202b3d; --fg:#e8edf5; --muted:#8c98ad; --ok:#34d399; --warn:#fbbf24; --bad:#f87171; --accent:#60a5fa; }
  * { box-sizing:border-box; }
  body { margin:0; padding:20px; font:14px/1.5 ui-sans-serif,system-ui,-apple-system,sans-serif; background:var(--bg); color:var(--fg); }
  h1 { margin:0 0 4px; font-size:20px; letter-spacing:-.02em; }
  .sub { color:var(--muted); margin-bottom:18px; font-size:13px; }
  .grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(175px,1fr)); gap:12px; margin-bottom:18px; }
  .card { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:14px; }
  .k { font-size:11px; text-transform:uppercase; letter-spacing:.06em; color:var(--muted); }
  .v { font-size:22px; font-weight:700; margin-top:4px; font-variant-numeric:tabular-nums; }
  .ok { color:var(--ok); } .warn { color:var(--warn); } .bad { color:var(--bad); } .accent { color:var(--accent); }
  table { width:100%; border-collapse:collapse; font-size:13px; }
  th, td { text-align:left; padding:7px 8px; border-bottom:1px solid var(--line); }
  th { color:var(--muted); font-size:11px; text-transform:uppercase; }
  .two { display:grid; grid-template-columns:1.2fr 1fr; gap:14px; }
  @media (max-width:900px){ .two { grid-template-columns:1fr; } }
  code { font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:12px; }
</style>
</head>
<body>
  <h1>p0 Mission Control <span id="company" class="accent"></span></h1>
  <div class="sub">Read-only local SQLite WAL telemetry ($0 DSN) · Auto-refreshes every 5s · <a href="/status" style="color:var(--accent)">/status JSON</a> · <a href="/health" style="color:var(--accent)">/health</a></div>
  <div class="grid" id="kpis"></div>
  <div class="two">
    <div class="card">
      <div class="k" style="margin-bottom:8px">Orbital Fleet &amp; FDIR Health</div>
      <table><thead><tr><th>Label</th><th>Orbit</th><th>Health</th><th>FDIR</th></tr></thead><tbody id="fleet"></tbody></table>
    </div>
    <div class="card">
      <div class="k" style="margin-bottom:8px">Claude Fable 5.2 Strategist (Tighten-Only)</div>
      <div id="strat" style="font-size:13px"></div>
      <div class="k" style="margin:14px 0 8px">Recent Verified Actions</div>
      <table><thead><tr><th>Key</th><th>Tick</th><th>Status</th></tr></thead><tbody id="acts"></tbody></table>
    </div>
  </div>
<script>
const fmt = n => n == null ? "—" : "$" + Number(n).toLocaleString(undefined,{maximumFractionDigits:0});
async function refresh() {
  const r = await fetch("/status"); const d = await r.json();
  const t = d.telemetry || {}; const s = d.stream || {};
  document.getElementById("company").textContent = t.company ? `· ${t.company} (tick ${t.tick})` : "";
  const cards = [
    ["Net Economic Value", fmt(t.net_economic_value), "accent"],
    ["Cash Reserve", fmt(t.cash_usd), "ok"],
    ["Off-Earth Assets", fmt(t.physical_off_earth_assets_value), ""],
    ["Total Revenue", fmt((t.beamed_power_revenue_usd||0)+(t.orbital_compute_revenue_usd||0)), "ok"],
    ["Boosters Recovered", `${t.booster_recovered_count ?? 0}`, "ok"],
    ["RUDs / Overheat / Brownout", `${t.rud_count ?? 0} / ${t.overheat_ticks ?? 0} / ${t.brownout_ticks ?? 0}`, (t.rud_count||0)? "warn":"ok"],
    ["Stream Packets (Gaps)", `${s.packets_stored ?? 0} (${s.eviction_gaps ?? 0})`, ""],
  ];
  document.getElementById("kpis").innerHTML = cards.map(([k,v,c]) => `<div class="card"><div class="k">${k}</div><div class="v ${c}">${v}</div></div>`).join("");
  const asms = t.assemblies || [];
  document.getElementById("fleet").innerHTML = asms.length ? asms.map(a => {
    const hp = a.health != null ? (100*a.health).toFixed(1)+"%" : "—";
    const cls = a.health > 0.7 ? "ok" : a.health > 0.2 ? "warn" : "bad";
    return `<tr><td><code>${a.label||a.id}</code></td><td><code>${a.node_id||"—"}</code></td><td class="${cls}">${hp}</td><td><code>${a.fdir||"—"}</code></td></tr>`;
  }).join("") : `<tr><td colspan="4" style="color:var(--muted)">No active assemblies</td></tr>`;
  const st = d.strategist;
  document.getElementById("strat").innerHTML = st && st.latest
    ? `<div><b>Reviews:</b> ${st.reviews} · <b>Spend:</b> $${st.spend_usd} · <b>Risk:</b> <span class="warn">${st.latest.risk_level||"—"}</span></div><div style="margin-top:6px;color:var(--muted)">${st.latest.assessment||st.latest.diagnosis||"Active"}</div>`
    : `<div style="color:var(--muted)">No Claude Fable 5.2 reviews recorded in this DB yet (run <code>p0 strategist --once</code>).</div>`;
  const acts = (d.recent_actions || []).slice(0, 8);
  document.getElementById("acts").innerHTML = acts.length ? acts.map(a =>
    `<tr><td><code>${a.idempotency_key}</code></td><td>${a.tick_submitted}</td><td class="${a.status==='verified'?'ok':'warn'}">${a.status}</td></tr>`
  ).join("") : `<tr><td colspan="3" style="color:var(--muted)">No actions logged</td></tr>`;
}
refresh(); setInterval(refresh, 5000);
</script>
</body>
</html>
"""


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
            elif self.path == "/dashboard":
                body = DASHBOARD_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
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
