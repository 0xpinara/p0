"""Tests for the read-only local SQLite MCP server and /dashboard HTML endpoint."""

from __future__ import annotations

import json
from pathlib import Path

from p0.db import GroundDB
from p0.mcp_server import handle_jsonrpc
from p0.status_server import DASHBOARD_HTML


def _seed_db(db_path: Path) -> None:
    db = GroundDB(db_path)
    try:
        db.set_cursor(9, 42)
        db.upsert_packets(
            9,
            [
                {"seq": 41, "tick": 3980, "kind": "action_receipt", "data": {"ok": True, "summary": "launched"}},
                {"seq": 42, "tick": 3981, "kind": "event", "data": {"message": "coolant loop isolated"}},
            ],
        )
        db.record_action_intent("launch-3980", [{"kind": "launch"}], tick_submitted=3980, dry_run=False)
        db.update_action_result("launch-3980", "verified", {"ok": True})
        db.save_telemetry(
            3981,
            compact=False,
            payload={
                "score": {
                    "name": "catman",
                    "cash": 1_095_000.0,
                    "net_economic_value": 2_650_000.0,
                    "booster_recovered_count": 8,
                    "rud_count": 0,
                },
                "assemblies": {},
            },
        )
    finally:
        db.close()


def test_mcp_initialize_and_tools_list(tmp_path: Path) -> None:
    db_path = tmp_path / "ground.sqlite3"
    _seed_db(db_path)

    init = handle_jsonrpc(db_path, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init is not None
    assert init["result"]["serverInfo"]["name"] == "p0-ground-db"

    listed = handle_jsonrpc(db_path, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert listed is not None
    tool_names = {t["name"] for t in listed["result"]["tools"]}
    assert tool_names == {
        "get_company_status",
        "query_stream_packets",
        "query_action_ledger",
        "query_strategist_reviews",
    }

    assert handle_jsonrpc(db_path, {"jsonrpc": "2.0", "method": "notifications/initialized"}) is None


def test_mcp_tool_calls_read_sqlite_wal(tmp_path: Path) -> None:
    db_path = tmp_path / "ground.sqlite3"
    _seed_db(db_path)

    r_status = handle_jsonrpc(
        db_path,
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_company_status", "arguments": {}}},
    )
    assert r_status is not None and not r_status["result"]["isError"]
    status_data = json.loads(r_status["result"]["content"][0]["text"])
    assert status_data["ok"] is True
    assert status_data["telemetry"]["company"] == "catman"
    assert status_data["stream"]["packets_stored"] == 2

    r_pkts = handle_jsonrpc(
        db_path,
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "query_stream_packets", "arguments": {"kind": "action_receipt", "limit": 5}},
        },
    )
    assert r_pkts is not None and not r_pkts["result"]["isError"]
    pkts_data = json.loads(r_pkts["result"]["content"][0]["text"])
    assert pkts_data["count"] == 1
    assert pkts_data["packets"][0]["kind"] == "action_receipt"

    r_acts = handle_jsonrpc(
        db_path,
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "query_action_ledger", "arguments": {}}},
    )
    assert r_acts is not None and not r_acts["result"]["isError"]
    acts_data = json.loads(r_acts["result"]["content"][0]["text"])
    assert acts_data["count"] == 1
    assert acts_data["actions"][0]["idempotency_key"] == "launch-3980"

    r_strat = handle_jsonrpc(
        db_path,
        {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {"name": "query_strategist_reviews", "arguments": {}},
        },
    )
    assert r_strat is not None and not r_strat["result"]["isError"]
    strat_data = json.loads(r_strat["result"]["content"][0]["text"])
    assert strat_data["ok"] is True and strat_data["count"] == 0


def test_dashboard_html_contains_status_fetch() -> None:
    assert "p0 Mission Control" in DASHBOARD_HTML
    assert 'fetch("/status")' in DASHBOARD_HTML
