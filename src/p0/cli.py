"""CLI entrypoint for p0 Space Race Ground Segment (safe dry-run by default)."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import sys

from p0.astro import EARTH_SHELLS, solve_best_azimuth
from p0.client import SpaceRaceClient
from p0.config import Config
from p0.daemon import ControlDaemon
from p0.db import GroundDB
from p0.flight_software import (
    ALL_FLIGHT_PROGRAMS,
    ASCENT_GNC_SOURCE,
    BOOSTER_LANDING_GNC_SOURCE,
    ORBITAL_DOCKING_GNC_SOURCE,
    POWERED_DESCENT_GNC_SOURCE,
    REENTRY_GNC_SOURCE,
)
from p0.ingestor import StreamIngestor
from p0.physics_twin import (
    STARTER_LIFTER_MK1,
    simulate_ascent,
    simulate_atmospheric_reentry,
    simulate_booster_landing,
    simulate_orbital_docking,
    simulate_powered_descent,
    simulate_site_autonomy,
)
from p0.planner import plan_next_batch
from p0.site_autonomy import ALL_SITE_PROGRAMS, SITE_FDIR_SOURCE
from p0.strategist import Strategist
from p0.vm_validator import validate_vm_source


def cmd_sim() -> int:
    """Run full local physics twin & Monte Carlo verification suite."""
    for name, spec in ALL_FLIGHT_PROGRAMS.items():
        res = validate_vm_source(spec["source"], entry_point="step")
        assert res.ok, f"{name}: {res.errors}"
    for name, src in ALL_SITE_PROGRAMS.items():
        res = validate_vm_source(src, entry_point="step_site")
        assert res.ok, f"{name}: {res.errors}"

    az_results = {}
    for az in (51.0, 90.0, 189.5):
        r = simulate_ascent(
            STARTER_LIFTER_MK1,
            ASCENT_GNC_SOURCE,
            lat_deg=36.997,
            elevation_m=94.0,
            launch_azimuth_deg=az,
            wind_shear_ms=7.0,
            payload_mass_t=13.5,
            booster_source=BOOSTER_LANDING_GNC_SOURCE,
        )
        az_results[f"az_{az}"] = {
            "ascent_ok": r.ok,
            "apo_km": round(r.final_apoapsis_m / 1000.0, 1),
            "peri_km": round(r.final_periapsis_m / 1000.0, 1),
            "max_q_kpa": round(r.max_q_pa / 1000.0, 1),
            "booster_ok": bool(r.booster_result and r.booster_result.ok),
            "booster_td_ms": round(r.booster_result.touchdown_speed_ms, 2) if r.booster_result else None,
            "booster_zone": r.booster_result.metrics.get("zone") if r.booster_result else None,
        }

    mc_ok = 0
    for seed in range(1, 26):
        r = simulate_ascent(
            STARTER_LIFTER_MK1,
            ASCENT_GNC_SOURCE,
            lat_deg=36.997,
            elevation_m=94.0,
            launch_azimuth_deg=51.0 if seed % 2 == 0 else 189.5,
            wind_shear_ms=7.0 + (seed % 5) * 4.0,
            payload_mass_t=13.5,
            dispersion_seed=seed,
            booster_source=BOOSTER_LANDING_GNC_SOURCE,
        )
        if r.ok and r.booster_result and r.booster_result.ok:
            mc_ok += 1

    standalone_b = simulate_booster_landing(STARTER_LIFTER_MK1, BOOSTER_LANDING_GNC_SOURCE)
    moon_d = simulate_powered_descent(POWERED_DESCENT_GNC_SOURCE, body_id="moon", terrain_slope_deg=32.0)
    earth_r = simulate_atmospheric_reentry(REENTRY_GNC_SOURCE, body_id="earth", dry_mass_t=10.0, fuel_t=2.5)
    dock = simulate_orbital_docking(ORBITAL_DOCKING_GNC_SOURCE)
    site_ok = sum(
        1
        for sc in ("lunar_night", "cme_storm", "cryo_boiloff", "silica_glaze", "high_heat", "kessler_debris", "orbital_conjunction", "spent_stage_cryo")
        if simulate_site_autonomy(SITE_FDIR_SOURCE, scenario=sc).ok
    )

    report = {
        "azores_ascent_and_booster": az_results,
        "monte_carlo_25_seeds": f"{mc_ok}/25",
        "standalone_booster_ok": standalone_b.ok,
        "moon_descent_ok": moon_d.ok,
        "earth_reentry_ok": earth_r.ok,
        "orbital_docking_ok": dock.ok,
        "site_fdir_scenarios": f"{site_ok}/8",
    }
    print(json.dumps(report, indent=2))
    return 0 if mc_ok == 25 and site_ok == 8 and standalone_b.ok and moon_d.ok and earth_r.ok and dock.ok else 1


def cmd_preflight(cfg: Config) -> int:
    """Read-only live server preflight ($0, zero launches)."""
    with SpaceRaceClient(cfg) as client:
        who = client.whoami()
        macro = client.get_macro_market()
        telem = client.get_telemetry(compact=False, current_tick=int(who["tick"]))
        home = who["home_spaceport"]
        az_table = {}
        for shell_id in ("leo_return", "sso_polar", "meo_ring", "leo_freeflyer", "leo_equatorial"):
            sh = EARTH_SHELLS[shell_id]
            sol = solve_best_azimuth(home["lat_deg"], home["min_azimuth_deg"], home["max_azimuth_deg"], sh.inc_deg, v_orb_ms=sh.v_circ_ms)
            az_table[shell_id] = {
                "az_deg": round(sol.azimuth_deg, 2),
                "inc_deg": round(sol.achieved_inc_deg, 2),
                "dv_plane_ms": round(sol.dv_plane_ms, 1),
            }
        decision = plan_next_batch(telem, macro)
        out = {
            "company": who["name"],
            "company_id": who["company_id"],
            "tick": who["tick"],
            "cash_usd": who["cash_usd"],
            "nev_usd": round(who["net_economic_value"], 2),
            "home_spaceport": home["id"],
            "weather": home["weather"]["clearance"],
            "azores_azimuths": az_table,
            "macro_saturation": {
                k: {
                    "price": round(v["clearing_price_usd"], 2),
                    "sat_pct": round(100.0 * v["saturation_ratio"], 1),
                }
                for k, v in macro.get("sectors", {}).items()
            },
            "next_dry_run_plan": {
                "phase": decision.phase,
                "summary": decision.summary,
                "action_count": len(decision.actions),
                "action_kinds": [a["kind"] for a in decision.actions],
                "idempotency_key": decision.idempotency_key,
            },
        }
        print(json.dumps(out, indent=2))
    return 0


def cmd_strategist(cfg: Config, args: argparse.Namespace) -> int:
    """Claude Fable 5.2 strategist: advisory and tighten-only; it never submits actions."""
    db = GroundDB(cfg.db_path)
    try:
        with SpaceRaceClient(cfg) as client:
            strategist = Strategist(client, db)
            if args.log:
                print(json.dumps(strategist.store.recent(args.log), indent=2, default=str))
                return 0
            if args.print_prompt:
                telemetry, events = strategist.local_state()
                if not telemetry:
                    print("No telemetry in the ground DB yet; run `p0 run` (dry-run) first.", file=sys.stderr)
                    return 1
                failures = strategist.detect_failures(telemetry, events)
                _, digest = strategist.build_review_digest(telemetry, events, failures)
                print(json.dumps(strategist.advisor.request_params(digest, effort=args.effort), indent=2, default=str))
                return 0
            if args.once:
                record = strategist.step(force_effort=args.effort)
                if record is None:
                    print("No review made: budget reached or no telemetry in the ground DB yet.", file=sys.stderr)
                    return 1
                print(json.dumps(record, indent=2, default=str))
                return 0 if record.get("ok") else 1
            asyncio.run(strategist.run_forever())
            return 0
    finally:
        db.close()


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(prog="p0", description="p0 Space Race v18.3 Ground Segment")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("sim", help="Run local RK4 physics twin & Monte Carlo verification")
    sub.add_parser("preflight", help="Read-only live server preflight & dry-run plan")
    sub.add_parser("ingest", help="Run passive HTTP+WS stream ingestor into SQLite WAL (read-only)")
    run_p = sub.add_parser("run", help="Run autonomous control daemon (dry-run by default)")
    run_p.add_argument("--live", action="store_true", help="Enable live action submission (default: dry-run)")
    run_p.add_argument("--interval", type=float, default=4.0, help="Control loop interval seconds")
    run_p.add_argument(
        "--strategist", action="store_true", help="Also run the Claude Fable 5.2 strategist in-process"
    )
    strat_p = sub.add_parser("strategist", help="Run the Claude Fable 5.2 strategist (advisory, tighten-only)")
    strat_p.add_argument("--once", action="store_true", help="One review now, print it and exit (one billed call)")
    strat_p.add_argument(
        "--print-prompt", action="store_true", help="Print the exact request without calling Claude ($0)"
    )
    strat_p.add_argument("--log", type=int, metavar="N", help="Print the last N recorded reviews and exit")
    strat_p.add_argument("--effort", choices=["low", "medium", "high"], default="low", help="Effort for --once")
    st_p = sub.add_parser("status", help="Serve read-only /status, /health, and /dashboard for judges/Azure")
    st_p.add_argument("--host", default="0.0.0.0", help="Bind host (default 0.0.0.0)")
    st_p.add_argument("--port", type=int, default=8080, help="Bind port (default 8080)")
    sub.add_parser("mcp", help="Run read-only stdio MCP server over local SQLite WAL ($0 DSN)")
    sub.add_parser("porkchop", help="Run local $0-cost J2000 Earth->Mars Lambert porkchop Δv grid")

    args = parser.parse_args(argv)
    if args.cmd == "sim":
        return cmd_sim()
    if args.cmd == "porkchop":
        import math
        from p0.astro import MU_EARTH, MU_SUN, kepler_state_km, oberth_dv_ms, solve_lambert_km

        r_leo_km = 6371.0 + 220.0
        best: dict[str, float] | None = None
        samples = 0
        for dep_day in range(0, 720, 30):
            r1, v1_p = kepler_state_km(
                a_km=149_597_870.7,
                e=0.0167,
                inc_deg=0.0,
                lon_asc_node_deg=0.0,
                arg_periapsis_deg=0.0,
                mean_anomaly_0_deg=0.0,
                period_hours=8766.0,
                t_hours=dep_day * 24.0,
                mu_km3_s2=MU_SUN,
            )
            for tof_days in range(150, 330, 15):
                r2, v2_p = kepler_state_km(
                    a_km=227_939_200.0,
                    e=0.0934,
                    inc_deg=1.85,
                    lon_asc_node_deg=49.558,
                    arg_periapsis_deg=286.5,
                    mean_anomaly_0_deg=23.0,
                    period_hours=16487.0,
                    t_hours=(dep_day + tof_days) * 24.0,
                    mu_km3_s2=MU_SUN,
                )
                try:
                    v1_t, v2_t = solve_lambert_km(r1, r2, tof_days * 86400.0, MU_SUN)
                except Exception:
                    continue
                samples += 1
                v_inf_dep_ms = math.dist(v1_t, v1_p) * 1000.0
                v_inf_arr_ms = math.dist(v2_t, v2_p) * 1000.0
                dv_tmi = oberth_dv_ms(v_inf_dep_ms, r_leo_km, MU_EARTH)
                cand = {
                    "dep_day": dep_day,
                    "tof_days": tof_days,
                    "v_inf_dep_ms": round(v_inf_dep_ms, 1),
                    "v_inf_arr_ms": round(v_inf_arr_ms, 1),
                    "dv_tmi_leo_ms": round(dv_tmi, 1),
                    "total_metric_ms": round(dv_tmi + v_inf_arr_ms, 1),
                }
                if best is None or cand["total_metric_ms"] < best["total_metric_ms"]:
                    best = cand
        print(json.dumps({"route": "earth_to_mars_j2000", "grid_evaluated": samples, "best_window": best}, indent=2))
        return 0
    if args.cmd == "status":
        from p0.status_server import run_status_server

        cfg = Config.from_env(dry_run=True)
        run_status_server(cfg.db_path, host=args.host, port=args.port)
        return 0
    if args.cmd == "mcp":
        from p0.mcp_server import run_stdio_mcp_server

        cfg = Config.from_env(dry_run=True)
        run_stdio_mcp_server(cfg.db_path)
        return 0

    dry_run = True if args.cmd != "run" else (not args.live)
    cfg = Config.from_env(dry_run=dry_run)
    if not cfg.api_token:
        print("Error: SPACERACE_API_TOKEN env var is required", file=sys.stderr)
        return 2

    if args.cmd == "preflight":
        return cmd_preflight(cfg)
    if args.cmd == "strategist":
        return cmd_strategist(cfg, args)

    db = GroundDB(cfg.db_path)
    try:
        with SpaceRaceClient(cfg) as client:
            if args.cmd == "ingest":
                ing = StreamIngestor(cfg, client, db)
                ing.drain_http()
                asyncio.run(ing.run_ws_forever())
                return 0
            daemon = ControlDaemon(cfg, client, db)
            with contextlib.ExitStack() as stack:
                strategist = None
                if args.strategist:
                    # Own DB connection and HTTP client, so its worker thread never shares the daemon's.
                    strategist_db = GroundDB(cfg.db_path)
                    stack.callback(strategist_db.close)
                    strategist_client = stack.enter_context(SpaceRaceClient(cfg))
                    strategist = Strategist(strategist_client, strategist_db)
                asyncio.run(daemon.run_forever(loop_interval_s=args.interval, strategist=strategist))
            return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
