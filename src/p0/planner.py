"""Macro-aware, deterministic mission planner for company p0 (Azores -> SSO/LEO -> Shipyard)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from p0.astro import EARTH_SHELLS, solve_best_azimuth, stoichiometric_propellant_split
from p0.flight_software import ALL_FLIGHT_PROGRAMS
from p0.site_autonomy import ALL_SITE_PROGRAMS

# Blueprints designed to fit Starter Lifter Mk-I (13.5 t cargo bay), frame_orbital (8 slots),
# and stay Earth-buildable (vacuum_only=False: <=1 solar_power_transmitter or compute_cluster per sat).
BLUEPRINT_SPECS: dict[str, dict[str, Any]] = {
    "p0-hybrid-sat-v1": {
        "frame": "frame_orbital",
        "modules": [
            "solar_power_transmitter",
            "compute_cluster",
            "solar_array",
            "radiator",
            "radiator",
            "comms_relay",
        ],
    },
    "p0-power-sat-v2": {
        "frame": "frame_orbital",
        "modules": [
            "solar_power_transmitter",
            "solar_array",
            "radiator",
            "comms_relay",
        ],
    },
    "p0-compute-sat-v1": {
        "frame": "frame_orbital",
        "modules": [
            "compute_cluster",
            "solar_array",
            "solar_array",
            "radiator",
            "radiator",
            "comms_relay",
        ],
    },
    "p0-shipyard-boot-v1": {
        "frame": "frame_orbital",
        "modules": [
            "shipyard_core",
            "solar_array",
            "radiator",
            "battery_bank",
            "comms_relay",
        ],
    },
}

STARTER_BP_ID = "bp_starter_lifter_mk1"
SITE_FDIR_NAME = "p0-site-fdir-v2"
ASCENT_PROG_NAME = "p0-ascent-v1"
BOOSTER_PROG_NAME = "p0-booster-v1"


@dataclass
class PlanDecision:
    phase: str
    summary: str
    actions: list[dict[str, Any]]
    idempotency_key: str


def _make_key(phase: str, tick: int, actions: list[dict[str, Any]]) -> str:
    body = json.dumps({"phase": phase, "actions": actions}, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]
    # Bucket by 4-tick window so retries within the same phase don't double-execute
    return f"p0-{phase}-t{tick // 4}-{digest}"


def _starter_propellant_needs(blueprint: dict[str, Any] | None = None) -> dict[str, float]:
    """Compute exact stoichiometric propellant needed to fill Starter Lifter Mk-I."""
    if blueprint and blueprint.get("stages"):
        totals: dict[str, float] = {}
        for st in blueprint["stages"]:
            split = stoichiometric_propellant_split(st["propellant"], float(st["propellant_mass_t"]))
            for comm, qty in split.items():
                totals[comm] = totals.get(comm, 0.0) + qty
        return totals
    # Fallback matching live bp_starter_lifter_mk1 (410t methalox + 110t hydrolox)
    return {"lox": 414.07, "lch4": 90.2, "lh2": 15.73}


def _split_spot_buys(node_id: str, commodity: str, tonnes: float) -> list[dict[str, Any]]:
    """Split terrestrial spot_trade buys into <= 500t chunks per v18.3 cap."""
    out: list[dict[str, Any]] = []
    rem = round(tonnes, 3)
    while rem > 0.01:
        chunk = min(490.0, rem)
        out.append({"kind": "spot_trade", "node_id": node_id, "commodity": commodity, "delta_tonnes": round(chunk, 3)})
        rem = round(rem - chunk, 3)
    return out


def _is_kessler_hazardous(node_id: str, nodes: dict[str, Any] | None) -> bool:
    """Return True if an orbital shell has elevated Kessler debris risk (fail-safe: True when unknown)."""
    if not nodes or node_id not in nodes:
        return True
    n = nodes[node_id]
    return float(n.get("collision_risk_pct", 0.0)) >= 50.0 or float(n.get("orbital_debris_t", 0.0)) >= 5.0


def _pick_cleanest_leo_shell(
    nodes: dict[str, Any] | None,
    preferred: tuple[str, ...] = ("sso_polar", "leo_freeflyer", "leo_return"),
) -> str:
    """Pick the highest-priority clean LEO shell; fail-safe to lowest-risk shell or leo_freeflyer."""
    for cand in preferred:
        if not _is_kessler_hazardous(cand, nodes):
            return cand
    if nodes:
        ranked = [
            (float(nodes[c].get("collision_risk_pct", 100.0)), float(nodes[c].get("orbital_debris_t", 999.0)), c)
            for c in preferred
            if c in nodes
        ]
        if ranked:
            ranked.sort()
            return ranked[0][2]
    return "leo_freeflyer"


def choose_next_payload_target(
    telemetry: dict[str, Any],
    macro: dict[str, Any] | None = None,
    nodes: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Select (blueprint_name, destination_node) maximizing ROI while avoiding Kessler shells."""
    assemblies = telemetry.get("assemblies") or {}
    deployed_power = 0
    deployed_shipyard = False
    for asm in assemblies.values():
        bp_id = str(asm.get("blueprint_id", ""))
        label = str(asm.get("label", ""))
        node = str(asm.get("node_id", ""))
        if node.startswith("earth_"):
            continue
        if "power-sat" in bp_id or "power-sat" in label:
            deployed_power += 1
        if "shipyard" in bp_id or "shipyard" in label:
            deployed_shipyard = True

    sectors = (macro or {}).get("sectors") or (macro or {}).get("macro_economy", {}).get("sectors") or {}
    bp_sat = float(sectors.get("beamed_energy", {}).get("saturation_ratio", 0.2))
    oc_sat = float(sectors.get("orbital_compute", {}).get("saturation_ratio", 2.0))

    # Pick cleanest direct-reachable Earth orbital shell from live /v1/world debris data
    preferred_sat_node = _pick_cleanest_leo_shell(nodes, ("sso_polar", "leo_freeflyer", "leo_return"))
    preferred_shipyard_node = _pick_cleanest_leo_shell(nodes, ("leo_freeflyer", "leo_return"))

    # First 4 launches: scale dual-revenue hybrid sats (beamed_energy + orbital_compute on 1 launch!)
    if deployed_power < 4 or (bp_sat < 0.75):
        return "p0-hybrid-sat-v1", preferred_sat_node
    # Bootstrap vacuum shipyard in cleanest LEO shell once recurring cashflow is running
    if not deployed_shipyard:
        return "p0-shipyard-boot-v1", preferred_shipyard_node
    # Continue scaling hybrid sats (both beamed_energy + orbital_compute)
    return "p0-hybrid-sat-v1", preferred_sat_node


def plan_next_batch(
    telemetry: dict[str, Any],
    macro: dict[str, Any] | None = None,
    nodes: dict[str, Any] | None = None,
) -> PlanDecision:
    """Compute the next idempotent action batch from live telemetry and macro state."""
    tick = int(telemetry.get("tick", 0))
    home_id = str(telemetry.get("home_spaceport_id", "earth_azores"))
    home = telemetry.get("home_spaceport") or {}
    lat_deg = float(home.get("lat_deg", home.get("lat", 36.997)))
    min_az = float(home.get("min_azimuth_deg", 10.0))
    max_az = float(home.get("max_azimuth_deg", 195.0))
    weather = (home.get("weather") or {}).get("clearance", "clear")
    cash = float(telemetry.get("cash_usd", telemetry.get("cash", 0.0)))

    blueprints = telemetry.get("blueprints") or {}
    bp_names = {str(bp.get("name", "")) for bp in blueprints.values()} | set(blueprints.keys())
    flight_progs = telemetry.get("flight_software") or {}
    flight_names = {str(p.get("name", "")) for p in flight_progs.values()} | set(flight_progs.keys())
    site_progs = telemetry.get("site_autonomy_programs") or {}
    site_names = {str(p.get("name", "")) for p in site_progs.values()} | set(site_progs.keys())
    assemblies = telemetry.get("assemblies") or {}
    kits = telemetry.get("payload_kits") or {}
    inv_home = (telemetry.get("inventories") or {}).get(home_id) or {}

    # Phase 0: Upload all flight + site software and register blueprints
    setup_actions: list[dict[str, Any]] = []
    for prog_name, spec in ALL_FLIGHT_PROGRAMS.items():
        if prog_name not in flight_names:
            setup_actions.append(
                {
                    "kind": "upload_flight_software",
                    "name": prog_name,
                    "phase": spec["phase"],
                    "source": spec["source"],
                }
            )
    for prog_name, src in ALL_SITE_PROGRAMS.items():
        if prog_name not in site_names:
            setup_actions.append(
                {
                    "kind": "upload_site_autonomy",
                    "name": prog_name,
                    "source": src,
                }
            )
    for bp_name, spec in BLUEPRINT_SPECS.items():
        if bp_name not in bp_names:
            setup_actions.append(
                {
                    "kind": "register_blueprint",
                    "name": bp_name,
                    "frame": spec["frame"],
                    "modules": spec["modules"],
                }
            )
    if setup_actions:
        return PlanDecision(
            phase="phase0_setup",
            summary=f"Upload {len(setup_actions)} software programs & satellite blueprints",
            actions=setup_actions,
            idempotency_key=_make_key("phase0_setup", tick, setup_actions),
        )

    # Maintenance: Deploy arrived kits in orbit, bind site_fdir on off-Earth assets, scrap spent upper stages
    ops_actions: list[dict[str, Any]] = []
    kits_iter = kits.values() if isinstance(kits, dict) else kits
    for kit in kits_iter:
        k_node = str(kit.get("node_id", ""))
        k_id = str(kit.get("id") or kit.get("kit_id") or kit.get("label", ""))
        if k_node and not k_node.startswith("earth_") and k_id:
            ops_actions.append({"kind": "deploy_kit", "kit_id": k_id})

    for asm_id, asm in assemblies.items():
        node = str(asm.get("node_id", ""))
        in_transit = bool(asm.get("in_transit", False))
        bp_id = str(asm.get("blueprint_id", ""))
        if in_transit or node.startswith("earth_"):
            continue
        # Scrap spent Starter Lifter upper stages so they never become orbital wrecks
        if bp_id == STARTER_BP_ID:
            ops_actions.append({"kind": "scrap_assembly", "assembly_id": asm_id})
            continue
        # Ensure every off-Earth satellite/shipyard has site_fdir bound
        if not asm.get("site_autonomy_program_id"):
            ops_actions.append(
                {
                    "kind": "bind_site_autonomy",
                    "assembly_id": asm_id,
                    "program_id": SITE_FDIR_NAME,
                }
            )

    # Phase 1+: Prepare & launch next Starter Lifter Mk-I from home spaceport
    target_bp, dest_node = choose_next_payload_target(telemetry, macro, nodes)
    # Find idle lifter at home spaceport
    idle_lifter_id: str | None = None
    idle_lifter: dict[str, Any] | None = None
    for asm_id, asm in assemblies.items():
        if (
            str(asm.get("node_id", "")) == home_id
            and not bool(asm.get("in_transit", False))
            and str(asm.get("blueprint_id", "")) == STARTER_BP_ID
        ):
            idle_lifter_id = asm_id
            idle_lifter = asm
            break

    # Find packed kit ready at home spaceport
    ready_kit_id: str | None = None
    for kit in (kits.values() if isinstance(kits, dict) else kits):
        if str(kit.get("node_id", "")) == home_id:
            ready_kit_id = str(kit.get("id") or kit.get("kit_id") or kit.get("label", ""))
            break

    # Build missing lifter or packed kit if cash allows (always keep >= $800k safety reserve!)
    prep_actions: list[dict[str, Any]] = list(ops_actions)
    if idle_lifter_id is None and cash > 1_100_000.0:
        prep_actions.append(
            {
                "kind": "build_assembly",
                "blueprint_id": STARTER_BP_ID,
                "node_id": home_id,
                "label": f"p0-lifter-{tick}",
                "packed": False,
            }
        )
    if ready_kit_id is None and cash > 1_000_000.0:
        prep_actions.append(
            {
                "kind": "build_assembly",
                "blueprint_id": target_bp,
                "node_id": home_id,
                "label": f"{target_bp}-k{tick}",
                "packed": True,
            }
        )

    if idle_lifter_id is None or idle_lifter is None:
        if prep_actions:
            return PlanDecision(
                phase="phase1_build",
                summary="Build lifter/payload kit and maintain orbital fleet",
                actions=prep_actions[:64],
                idempotency_key=_make_key("phase1_build", tick, prep_actions[:64]),
            )
        return PlanDecision("idle", "Waiting for cash/transit completion", [], _make_key("idle", tick, []))

    # Bind ascent + booster landing + site FDIR software to lifter
    bound = idle_lifter.get("flight_programs") or {}
    if "ascent" not in bound:
        prep_actions.append(
            {
                "kind": "bind_flight_software",
                "assembly_id": idle_lifter_id,
                "phase": "ascent",
                "program_id": ASCENT_PROG_NAME,
            }
        )
    if "booster_landing" not in bound:
        prep_actions.append(
            {
                "kind": "bind_flight_software",
                "assembly_id": idle_lifter_id,
                "phase": "booster_landing",
                "program_id": BOOSTER_PROG_NAME,
            }
        )
    if not idle_lifter.get("site_autonomy_program_id"):
        prep_actions.append(
            {
                "kind": "bind_site_autonomy",
                "assembly_id": idle_lifter_id,
                "program_id": SITE_FDIR_NAME,
            }
        )

    # Check propellant on board lifter and buy/refuel shortfall
    req_prop = _starter_propellant_needs(blueprints.get(STARTER_BP_ID))
    cur_prop = {
        "lox": float(idle_lifter.get("fuel_lox_t", 0.0)),
        "lch4": float(idle_lifter.get("fuel_lch4_t", 0.0)),
        "lh2": float(idle_lifter.get("fuel_lh2_t", 0.0)),
    }
    refuel_cmd: dict[str, Any] = {"kind": "refuel_assembly", "assembly_id": idle_lifter_id}
    need_buy = False
    need_refuel = False
    for comm, target_t in req_prop.items():
        shortfall = max(0.0, target_t - cur_prop.get(comm, 0.0))
        if shortfall > 0.5:
            need_refuel = True
            inv_have = float(inv_home.get(comm, 0.0))
            to_buy = max(0.0, shortfall - inv_have)
            if to_buy > 0.2:
                need_buy = True
                prep_actions.extend(_split_spot_buys(home_id, comm, to_buy + 0.5))
            refuel_cmd[f"{comm}_tonnes"] = round(shortfall, 3)

    if need_buy:
        return PlanDecision(
            phase="phase1_procure",
            summary=f"Procure propellant, bind GNC, and pack {target_bp} at {home_id}",
            actions=prep_actions[:64],
            idempotency_key=_make_key("phase1_procure", tick, prep_actions[:64]),
        )

    if need_refuel or ready_kit_id is None or len(prep_actions) > len(ops_actions):
        if need_refuel:
            prep_actions.append(refuel_cmd)
        return PlanDecision(
            phase="phase1_refuel",
            summary=f"Refuel {idle_lifter_id} and finalize pre-launch bindings",
            actions=prep_actions[:64],
            idempotency_key=_make_key("phase1_refuel", tick, prep_actions[:64]),
        )

    # All fueled, bound, and kit packed -> check weather before launch!
    if weather == "scrub":
        if ops_actions:
            return PlanDecision(
                phase="weather_hold_ops",
                summary=f"Weather SCRUB at {home_id}; executing orbital ops only",
                actions=ops_actions[:64],
                idempotency_key=_make_key("weather_hold_ops", tick, ops_actions[:64]),
            )
        return PlanDecision(
            phase="weather_hold",
            summary=f"Weather SCRUB at {home_id}; holding launch safely on pad",
            actions=[],
            idempotency_key=_make_key("weather_hold", tick, []),
        )

    shell = EARTH_SHELLS[dest_node]
    az_sol = solve_best_azimuth(lat_deg, min_az, max_az, shell.inc_deg, v_orb_ms=shell.v_circ_ms)
    launch_action = {
        "kind": "launch_transit",
        "assembly_id": idle_lifter_id,
        "destination_node": dest_node,
        "launch_azimuth_deg": round(az_sol.azimuth_deg, 3),
        "kits": [ready_kit_id],
        "weather_override": False,
    }
    final_actions = ops_actions + [launch_action]
    return PlanDecision(
        phase="phase2_launch",
        summary=(
            f"Launch {idle_lifter_id} + {ready_kit_id} -> {dest_node} "
            f"(az={az_sol.azimuth_deg:.2f} deg, dv_plane={az_sol.dv_plane_ms:.1f} m/s)"
        ),
        actions=final_actions[:64],
        idempotency_key=_make_key("phase2_launch", tick, final_actions[:64]),
    )
