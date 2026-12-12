"""Tests for macro-aware mission planner and dry-run ControlDaemon."""

from __future__ import annotations

import httpx

from p0.client import SpaceRaceClient
from p0.config import Config
from p0.daemon import ControlDaemon
from p0.db import GroundDB
from p0.planner import BLUEPRINT_SPECS, STARTER_BP_ID, plan_next_batch


def _base_telemetry(*, setup_done: bool = False, fueled: bool = False, kit_ready: bool = False, weather: str = "clear"):
    telem = {
        "tick": 2500,
        "cash_usd": 4_000_000.0,
        "home_spaceport_id": "earth_azores",
        "home_spaceport": {
            "id": "earth_azores",
            "lat_deg": 36.997,
            "min_azimuth_deg": 10.0,
            "max_azimuth_deg": 195.0,
            "weather": {"clearance": weather},
        },
        "blueprints": {
            STARTER_BP_ID: {
                "name": "Starter Lifter Mk-I",
                "stages": [
                    {"propellant": "methalox", "propellant_mass_t": 410.0},
                    {"propellant": "hydrolox", "propellant_mass_t": 110.0},
                ],
            }
        },
        "flight_software": {},
        "site_autonomy_programs": {},
        "assemblies": {
            "asm_starter_lifter_1": {
                "blueprint_id": STARTER_BP_ID,
                "node_id": "earth_azores",
                "in_transit": False,
                "flight_programs": {"ascent": "gnc-1", "booster_landing": "gnc-2"} if fueled else {},
                "site_autonomy_program_id": "edge-1" if fueled else None,
                "fuel_lox_t": 414.07 if fueled else 0.0,
                "fuel_lch4_t": 90.2 if fueled else 0.0,
                "fuel_lh2_t": 15.73 if fueled else 0.0,
            }
        },
        "payload_kits": {"kit-1": {"id": "kit-1", "node_id": "earth_azores"}} if kit_ready else {},
        "inventories": {},
    }
    if setup_done:
        telem["flight_software"] = {
            "g1": {"name": "p0-ascent-v1"},
            "g2": {"name": "p0-booster-v1"},
            "g3": {"name": "p0-descent-v1"},
            "g4": {"name": "p0-reentry-v1"},
            "g5": {"name": "p0-docking-v1"},
        }
        telem["site_autonomy_programs"] = {"e1": {"name": "p0-site-fdir-v2"}}
        for bp_name in BLUEPRINT_SPECS:
            telem["blueprints"][bp_name] = {"name": bp_name}
    return telem


def test_planner_progression_from_setup_to_sso_launch_and_weather_hold():
    macro = {
        "sectors": {
            "beamed_energy": {"saturation_ratio": 0.19, "clearing_price_usd": 427.0},
            "orbital_compute": {"saturation_ratio": 2.01, "clearing_price_usd": 268.0},
        }
    }
    # Step 0: Upload software & blueprints
    d0 = plan_next_batch(_base_telemetry(setup_done=False), macro)
    assert d0.phase == "phase0_setup"
    assert len(d0.actions) == 5 + 1 + 4  # 5 flight + 1 site + 4 blueprints

    # Step 1: Procure fuel, pack power sat, bind GNC
    d1 = plan_next_batch(_base_telemetry(setup_done=True), macro)
    assert d1.phase == "phase1_procure"
    kinds = [a["kind"] for a in d1.actions]
    assert "spot_trade" in kinds
    assert "build_assembly" in kinds
    assert "bind_flight_software" in kinds

    # Step 2: Ready on pad during weather SCRUB -> holds safely!
    d_scrub = plan_next_batch(_base_telemetry(setup_done=True, fueled=True, kit_ready=True, weather="scrub"), macro)
    assert d_scrub.phase == "weather_hold"
    assert d_scrub.actions == []

    # Step 3: Ready on pad during CLEAR weather -> launches to sso_polar when explicitly clean
    clean_nodes = {
        "sso_polar": {"collision_risk_pct": 5.0, "orbital_debris_t": 0.2},
        "leo_return": {"collision_risk_pct": 10.0, "orbital_debris_t": 1.0},
    }
    d_launch = plan_next_batch(
        _base_telemetry(setup_done=True, fueled=True, kit_ready=True, weather="clear"),
        macro,
        clean_nodes,
    )
    assert d_launch.phase == "phase2_launch"
    launch = [a for a in d_launch.actions if a["kind"] == "launch_transit"][0]
    assert launch["destination_node"] == "sso_polar"
    assert 189.0 <= launch["launch_azimuth_deg"] <= 190.0
    assert launch["weather_override"] is False

    # Step 4: When nodes unknown (fail-safe) or sso_polar & leo_return are hazardous -> routes safely to leo_freeflyer!
    kessler_nodes = {
        "sso_polar": {"collision_risk_pct": 100.0, "orbital_debris_t": 100.9},
        "leo_return": {"collision_risk_pct": 84.8, "orbital_debris_t": 10.9},
        "leo_freeflyer": {"collision_risk_pct": 8.5, "orbital_debris_t": 0.38},
    }
    for nodes_arg in (None, kessler_nodes):
        d_safe = plan_next_batch(
            _base_telemetry(setup_done=True, fueled=True, kit_ready=True, weather="clear"),
            macro,
            nodes_arg,
        )
        assert d_safe.phase == "phase2_launch"
        safe_launch = [a for a in d_safe.actions if a["kind"] == "launch_transit"][0]
        assert safe_launch["destination_node"] == "leo_freeflyer"


def test_control_daemon_dry_run_never_posts_actions(tmp_path):
    posts = {"actions": 0}
    telem = _base_telemetry(setup_done=False)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/company/whoami":
            return httpx.Response(200, json={"tick": 2500, "company_id": "co-38335"})
        if request.url.path == "/v1/market/macro":
            return httpx.Response(200, json={"sectors": {}})
        if request.url.path == "/v1/company/telemetry":
            return httpx.Response(200, json=telem)
        if request.url.path == "/v1/company/actions":
            posts["actions"] += 1
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    cfg = Config(api_token="t", dry_run=True, db_path=tmp_path / "d.sqlite3")
    db = GroundDB(cfg.db_path)
    client = SpaceRaceClient(cfg, transport=httpx.MockTransport(handler))
    daemon = ControlDaemon(cfg, client, db)

    decision = daemon.step_once()
    assert decision.phase == "phase0_setup"
    assert posts["actions"] == 0  # strictly dry-run!
    assert db.has_action_key(decision.idempotency_key)

    from p0.status_server import build_status_payload

    status = build_status_payload(cfg.db_path)
    assert status["ok"] is True
    assert status["telemetry"]["tick"] == 2500
    assert len(status["recent_actions"]) == 1
    client.close()
    db.close()
