"""Team-owned read-only MCP server (JSON-RPC 2.0 over stdio) over local SQLite WAL.

Lets Claude Code, Claude Fable 5.2, or any MCP client query full match history,
action receipts, eviction gaps, and strategist reviews at $0 DSN cost.
Never reads or exposes API tokens and never submits live game actions.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

from p0.status_server import build_status_payload

SERVER_INFO = {"name": "p0-ground-db", "version": "0.1.0"}
PROTOCOL_VERSION = "2024-11-05"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "get_company_status",
        "description": "Read latest company telemetry, fleet health, stream cursor, eviction gaps, and strategist summary from local SQLite WAL ($0 DSN).",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "query_stream_packets",
        "description": "Read stored Space Race stream packets (action_receipt, event, flight_playback, etc.) beyond the server's 16-tick retention window ($0 DSN).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "description": "Optional packet kind filter (e.g. action_receipt, event)"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 25},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "query_action_ledger",
        "description": "Read idempotent submitted actions and their verification statuses from local SQLite WAL.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 25},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "query_strategist_reviews",
        "description": "Read recent Claude Fable 5.2 strategist reviews, tighten-only directives, and cumulative API spend.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
            },
            "additionalProperties": False,
        },
    },
]


def _ro_connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def call_tool(db_path: Path, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    args = arguments or {}
    if name == "get_company_status":
        return build_status_payload(db_path)

    if not db_path.exists():
        return {"ok": False, "error": f"Database not found at {db_path}"}

    conn = _ro_connect(db_path)
    try:
        if name == "query_stream_packets":
            limit = max(1, min(200, int(args.get("limit", 25))))
            kind = args.get("kind")
            if kind:
                rows = conn.execute(
                    "SELECT seq, stream_epoch, tick, kind, payload_json FROM stream_packets "
                    "WHERE kind = ? ORDER BY seq DESC LIMIT ?",
                    (str(kind), limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT seq, stream_epoch, tick, kind, payload_json FROM stream_packets "
                    "ORDER BY seq DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return {
                "ok": True,
                "count": len(rows),
                "packets": [
                    {
                        "seq": r["seq"],
                        "stream_epoch": r["stream_epoch"],
                        "tick": r["tick"],
                        "kind": r["kind"],
                        "data": json.loads(r["payload_json"]),
                    }
                    for r in rows
                ],
            }

        if name == "query_action_ledger":
            limit = max(1, min(200, int(args.get("limit", 25))))
            rows = conn.execute(
                "SELECT idempotency_key, tick_submitted, status, dry_run, created_at "
                "FROM action_ledger ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return {"ok": True, "count": len(rows), "actions": [dict(r) for r in rows]}

        if name == "query_strategist_reviews":
            limit = max(1, min(50, int(args.get("limit", 10))))
            try:
                rows = conn.execute(
                    "SELECT id, tick, trigger_reason, effort, model, ok, risk_level, cost_usd, "
                    "advice_json, directives_json, error FROM strategist_advice ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            except sqlite3.OperationalError:
                return {"ok": True, "count": 0, "reviews": []}
            return {
                "ok": True,
                "count": len(rows),
                "reviews": [
                    {
                        "id": r["id"],
                        "tick": r["tick"],
                        "trigger_reason": r["trigger_reason"],
                        "effort": r["effort"],
                        "model": r["model"],
                        "ok": bool(r["ok"]),
                        "risk_level": r["risk_level"],
                        "cost_usd": r["cost_usd"],
                        "advice": json.loads(r["advice_json"]) if r["advice_json"] else None,
                        "directives": json.loads(r["directives_json"]) if r["directives_json"] else None,
                        "error": r["error"],
                    }
                    for r in rows
                ],
            }

        raise ValueError(f"Unknown tool: {name}")
    finally:
        conn.close()


def handle_jsonrpc(db_path: Path, request: dict[str, Any]) -> dict[str, Any] | None:
    """Handle one MCP JSON-RPC 2.0 message; return None for notifications."""
    req_id = request.get("id")
    method = request.get("method", "")
    params = request.get("params") or {}

    if method == "notifications/initialized":
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = str(params.get("name", ""))
        arguments = params.get("arguments") or {}
        try:
            payload = call_tool(db_path, name, arguments)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(payload, indent=2, default=str)}],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps({"ok": False, "error": str(exc)})}],
                    "isError": True,
                },
            }
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def run_stdio_mcp_server(db_path: Path) -> None:
    """Serve MCP over stdin/stdout (one JSON-RPC object per line)."""
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            err = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}
            sys.stdout.write(json.dumps(err) + "\n")
            sys.stdout.flush()
            continue
        resp = handle_jsonrpc(db_path, req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
