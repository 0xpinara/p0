"""White-box local 0.5s Polar 2D RK4 physics twin & site FDIR simulator matching Space Race v18.3."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Any

from p0.vm_validator import compile_vm_program

G0 = 9.80665
DT = 0.5


@dataclass(frozen=True)
class BodyPhysics:
    body_id: str
    g0: float
    radius_m: float
    rot_vel_eq: float
    temp0_k: float
    rho0: float
    p0: float
    h_scale: float
    atm_top_m: float
    k_sg: float
    parking_alt_m: float
    min_safe_peri_m: float
    gamma_r: float = 401.8
    jet_peak_m: float = 11_500.0
    jet_width_m: float = 4_200.0
    jet_amp_ms: float = 26.0

    @property
    def mu(self) -> float:
        return self.g0 * (self.radius_m ** 2)

    @property
    def v_circ(self) -> float:
        return math.sqrt(self.mu / (self.radius_m + self.parking_alt_m))

    @property
    def v_esc_surface(self) -> float:
        return math.sqrt(2.0 * self.mu / self.radius_m)

    @property
    def max_touchdown_speed_ms(self) -> float:
        if self.g0 >= 0.05:
            return 7.5
        return max(1.2, min(4.5, 0.45 * self.v_esc_surface))


BODIES: dict[str, BodyPhysics] = {
    "earth": BodyPhysics("earth", 9.80665, 6_371_000.0, 465.1, 288.0, 1.225, 101_325.0, 8_400.0, 110_000.0, 1.7415e-4, 220_000.0, 145_000.0, 401.8, 11_500.0, 4_200.0, 26.0),
    "moon": BodyPhysics("moon", 1.625, 1_737_400.0, 4.62, 210.0, 0.0, 0.0, 1.0, 0.0, 0.0, 100_000.0, 45_000.0),
    "mars": BodyPhysics("mars", 3.721, 3_389_500.0, 241.2, 215.0, 0.020, 610.0, 11_100.0, 115_000.0, 1.90e-4, 250_000.0, 150_000.0, 250.0, 9_000.0, 4_500.0, 14.0),
    "venus": BodyPhysics("venus", 8.870, 6_051_800.0, 1.81, 310.0, 1.100, 9_200_000.0, 14_500.0, 180_000.0, 1.90e-4, 300_000.0, 215_000.0, 250.0, 18_000.0, 6_000.0, 38.0),
    "mercury": BodyPhysics("mercury", 3.700, 2_439_700.0, 3.03, 340.0, 0.0, 0.0, 1.0, 0.0, 0.0, 150_000.0, 67_500.0),
    "belt_ceres": BodyPhysics("belt_ceres", 0.284, 469_700.0, 92.6, 130.0, 0.0, 0.0, 1.0, 0.0, 0.0, 50_000.0, 22_500.0),
    "belt_psyche": BodyPhysics("belt_psyche", 0.124, 111_000.0, 46.2, 130.0, 0.0, 0.0, 1.0, 0.0, 0.0, 25_000.0, 11_250.0),
    "phobos": BodyPhysics("phobos", 0.0057, 11_267.0, 2.5, 233.0, 0.0, 0.0, 1.0, 0.0, 0.0, 12_000.0, 5_000.0),
}

PROPELLANTS: dict[str, dict[str, Any]] = {
    "kerolox": {"base_vac_isp_s": 342.0, "tank_mass_frac": 0.042, "lox_frac": 0.720, "fuel": "rp1", "vacuum_only": False},
    "methalox": {"base_vac_isp_s": 378.0, "tank_mass_frac": 0.048, "lox_frac": 0.780, "fuel": "lch4", "vacuum_only": False},
    "hydrolox": {"base_vac_isp_s": 455.0, "tank_mass_frac": 0.075, "lox_frac": 0.857, "fuel": "lh2", "vacuum_only": False},
    "lh2_ntp": {"base_vac_isp_s": 880.0, "tank_mass_frac": 0.115, "lox_frac": 0.000, "fuel": "lh2", "vacuum_only": True},
    "xenon_hall": {"base_vac_isp_s": 2900.0, "tank_mass_frac": 0.110, "lox_frac": 0.000, "fuel": "xenon", "vacuum_only": True},
}


@dataclass(frozen=True)
class StageSpec:
    name: str
    propellant: str
    propellant_mass_t: float
    dry_mass_t: float
    engine_count: int
    thrust_per_engine_kn: float
    nozzle_expansion_ratio: float
    reusable: bool = False


@dataclass(frozen=True)
class FairingSpec:
    diameter_m: float = 4.8
    length_m: float = 12.5
    mass_t: float = 1.6153846153846154
    max_q_pa: float = 54_000.0


@dataclass(frozen=True)
class HeatshieldSpec:
    diameter_m: float = 4.2
    ablator_mass_t: float = 1.8
    lift_to_drag: float = 0.35
    has_chutes: bool = True


@dataclass(frozen=True)
class VehicleBlueprint:
    id: str
    name: str
    stages: tuple[StageSpec, ...]
    bus_dry_mass_t: float = 5.827384615384615
    fairing: FairingSpec | None = None
    heatshield: HeatshieldSpec | None = None
    cargo_capacity_t: float = 13.5


# Exact live Starter Lifter Mk-I from /v1/company/telemetry
STARTER_LIFTER_MK1 = VehicleBlueprint(
    id="bp_starter_lifter_mk1",
    name="Starter Lifter Mk-I",
    stages=(
        StageSpec("Booster-S1", "methalox", 410.0, 31.62721739130435, 9, 890.0, 16.0, reusable=True),
        StageSpec("Upper-S2", "hydrolox", 110.0, 9.988695652173911, 2, 580.0, 78.0, reusable=False),
    ),
    bus_dry_mass_t=47.443297658862875 - 31.62721739130435 - 9.988695652173911 - 1.6153846153846154,
    fairing=FairingSpec(4.8, 12.5, 1.6153846153846154, 54_000.0),
    cargo_capacity_t=13.5,
)


@dataclass
class FlightResult:
    outcome: str
    phase: str
    duration_s: float
    final_alt_m: float
    final_apoapsis_m: float = 0.0
    final_periapsis_m: float = 0.0
    final_ecc: float = 0.0
    max_q_pa: float = 0.0
    max_g_load: float = 0.0
    max_heat_flux_wm2: float = 0.0
    touchdown_speed_ms: float = 0.0
    downrange_m: float = 0.0
    pad_error_m: float = 0.0
    remaining_fuel_t: float = 0.0
    stage_sep_fuel_t: float = 0.0
    booster_result: "FlightResult | None" = None
    reason: str = ""
    metrics: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.outcome == "Success"


def _clamp(x: float, lo: float, hi: float) -> float:
    return lo if x < lo else (hi if x > hi else x)


def _sample_dispersions(seed: int | None) -> tuple[float, float, float]:
    if seed is None:
        return 1.0, 1.0, 0.0
    rng = random.Random(seed)
    return rng.uniform(0.985, 1.015), rng.uniform(0.990, 1.010), rng.uniform(-1.0, 1.0)


def _atmosphere(body: BodyPhysics, alt_m: float, elevation_m: float, atm_disp: float) -> tuple[float, float, float, float]:
    """Return (rho, p_amb, T_k, a_sound)."""
    if body.atm_top_m <= 0.0:
        return 0.0, 0.0, body.temp0_k, 300.0
    h_asl = max(0.0, alt_m) + max(0.0, elevation_m)
    if h_asl >= body.atm_top_m:
        return 0.0, 0.0, 190.0, max(180.0, math.sqrt(body.gamma_r * 190.0))
    h_eff = 1.04 * body.h_scale if h_asl < 12_000.0 else 0.90 * body.h_scale
    tau = _clamp((body.atm_top_m - h_asl) / 6_000.0, 0.0, 1.0)
    decay = math.exp(-h_asl / h_eff) * tau * atm_disp
    rho = body.rho0 * decay
    p_amb = body.p0 * decay
    t_k = max(190.0, body.temp0_k - 0.0055 * min(h_asl, 12_000.0))
    a_sound = max(180.0, math.sqrt(body.gamma_r * t_k))
    return rho, p_amb, t_k, a_sound


def _wind_shear(body: BodyPhysics, alt_m: float, elevation_m: float, live_wind_shear_ms: float, wind_disp: float) -> float:
    if body.atm_top_m <= 0.0:
        return 0.0
    h_asl = max(0.0, alt_m) + max(0.0, elevation_m)
    if h_asl >= body.atm_top_m:
        return 0.0
    z = (h_asl - body.jet_peak_m) / body.jet_width_m
    if live_wind_shear_ms != 0.0:
        sign = -1.0 if wind_disp < -0.15 else 1.0
        upper_fade = _clamp((body.atm_top_m - h_asl) / 35_000.0, 0.0, 1.0)
        return sign * live_wind_shear_ms * (0.32 + 0.68 * math.exp(-0.5 * z * z)) * upper_fade * (1.0 + 0.10 * wind_disp)
    return wind_disp * body.jet_amp_ms * math.exp(-0.5 * z * z)


def _nozzle_perf(stage: StageSpec, p_amb: float, thrust_disp: float) -> tuple[float, float, float]:
    """Return (f_max_n, isp_eff_s, single_engine_thrust_kn)."""
    prop = PROPELLANTS[stage.propellant]
    eps = _clamp(stage.nozzle_expansion_ratio, 8.0, 120.0)
    eps_norm = _clamp(math.log(eps / 8.0) / math.log(15.0), 0.0, 1.0)
    isp_vac = prop["base_vac_isp_s"] * (0.91 + 0.13 * eps_norm)
    loss = _clamp((p_amb / 101_325.0) * (0.045 + 0.0072 * eps), 0.0, 0.72)
    eta_p = max(0.20, 1.0 - loss)
    f_single_kn = stage.thrust_per_engine_kn * eta_p * thrust_disp
    f_max_n = stage.engine_count * f_single_kn * 1000.0
    isp_eff = isp_vac * eta_p
    return f_max_n, isp_eff, f_single_kn


def _kepler_apsides(r: float, v_r: float, v_t: float, body: BodyPhysics) -> tuple[float, float, float]:
    """Return (apoapsis_m, periapsis_m, ecc)."""
    energy = 0.5 * (v_r * v_r + v_t * v_t) - body.mu / r
    h = r * v_t
    e_sq = max(0.0, 1.0 + 2.0 * energy * h * h / (body.mu * body.mu))
    ecc = math.sqrt(e_sq)
    if energy < 0.0:
        a = -body.mu / (2.0 * energy)
        apo = a * (1.0 + ecc) - body.radius_m
        peri = a * (1.0 - ecc) - body.radius_m
        return apo, peri, ecc
    return 1e12, r - body.radius_m, ecc


def _ascent_cd(mach: float, fairing: FairingSpec | None, fairing_attached: bool) -> tuple[float, float]:
    if fairing is not None:
        a_ref = math.pi * (max(1.0, fairing.diameter_m) / 2.0) ** 2
        fineness = _clamp(fairing.length_m / max(1.0, fairing.diameter_m), 1.5, 12.0)
    else:
        a_ref = 16.0
        fineness = 2.8
    cd_base = _clamp(0.34 / math.sqrt(fineness), 0.14, 0.34)
    cd_trans = 0.28 * math.exp(-(((mach - 1.05) / 0.32) ** 2))
    cd_sup = 0.13 / math.sqrt(max(0.3, mach * mach - 0.85)) if mach > 1.25 else 0.0
    cd = (cd_base + cd_trans + cd_sup) * (1.0 if fairing_attached else 2.75)
    return cd, a_ref


def simulate_ascent(
    blueprint: VehicleBlueprint,
    script_source: str,
    *,
    body_id: str = "earth",
    lat_deg: float = 36.997,
    elevation_m: float = 94.0,
    launch_azimuth_deg: float = 90.0,
    wind_shear_ms: float = 7.0,
    payload_mass_t: float = 13.5,
    fuel_fraction: float = 1.0,
    dispersion_seed: int | None = None,
    booster_source: str | None = None,
    max_duration_s: float = 1800.0,
) -> FlightResult:
    """0.5s Polar 2D RK4 ascent twin matching v18.3 SKILL.md."""
    body = BODIES[body_id]
    step_fn = compile_vm_program(script_source, entry_point="step")
    atm_disp, thrust_disp, wind_disp = _sample_dispersions(dispersion_seed)

    v_rot = body.rot_vel_eq * math.cos(math.radians(lat_deg)) * math.sin(math.radians(launch_azimuth_deg))
    if body_id != "earth":
        v_rot = body.rot_vel_eq

    stage_idx = 0
    fuels = [s.propellant_mass_t * _clamp(fuel_fraction, 0.05, 1.0) for s in blueprint.stages]
    fairing_attached = blueprint.fairing is not None
    fairing_mass_t = blueprint.fairing.mass_t if blueprint.fairing is not None else 0.0
    base_max_q = blueprint.fairing.max_q_pa if blueprint.fairing is not None else 52_000.0

    r = body.radius_m
    theta = 0.0
    v_r = 0.0
    v_t = v_rot
    t = 0.0
    mem: dict[str, Any] = {}

    target_alt = max(body.parking_alt_m, body.atm_top_m + (35_000.0 if body.atm_top_m > 0.0 else 15_000.0))
    target_orb_vel = math.sqrt(body.mu / (body.radius_m + target_alt))

    max_q_seen = 0.0
    max_g_seen = 0.0
    max_heat_seen = 0.0
    settled_steps = 0
    stage_sep_state: dict[str, Any] | None = None

    while t < max_duration_s:
        stage = blueprint.stages[stage_idx]
        alt_m = r - body.radius_m
        rho, p_amb, _, a_sound = _atmosphere(body, alt_m, elevation_m, atm_disp)
        v_wind = _wind_shear(body, alt_m, elevation_m, wind_shear_ms, wind_disp)
        v_air_t = v_t - v_rot * (r / body.radius_m) - v_wind
        v_air = math.hypot(v_r, v_air_t)
        mach = v_air / a_sound
        q_pa = 0.5 * rho * v_air * v_air
        max_q_limit = base_max_q if fairing_attached else 14_000.0

        # Current total mass (tonnes)
        dry_rem = sum(s.dry_mass_t for s in blueprint.stages[stage_idx:]) + blueprint.bus_dry_mass_t + payload_mass_t
        if fairing_attached:
            dry_rem += fairing_mass_t
        fuel_rem = sum(fuels[stage_idx:])
        mass_t = dry_rem + fuel_rem
        mass_kg = mass_t * 1000.0

        f_max_n, isp_eff, f_single_kn = _nozzle_perf(stage, p_amb, thrust_disp)
        apo_m, peri_m, ecc = _kepler_apsides(r, v_r, v_t, body)
        local_g = body.mu / (r * r)
        max_accel = f_max_n / mass_kg

        telem = {
            "phase": "ascent",
            "body_id": body_id,
            "t": t,
            "alt_m": alt_m,
            "r_m": r,
            "body_radius_m": body.radius_m,
            "downrange_m": theta * body.radius_m,
            "pad_error_m": abs(theta * body.radius_m),
            "v_radial_ms": v_r,
            "v_tangential_ms": v_t,
            "v_rel_tangential_ms": v_t - v_rot * (r / body.radius_m),
            "v_surface_ms": math.hypot(v_r, v_t - v_rot * (r / body.radius_m)),
            "v_air_ms": v_air,
            "wind_shear_ms": v_wind,
            "orbital_speed_ms": math.hypot(v_r, v_t),
            "speed_ms": math.hypot(v_r, v_t),
            "apoapsis_m": apo_m,
            "periapsis_m": peri_m,
            "target_alt_m": target_alt,
            "target_orb_vel_ms": target_orb_vel,
            "escape_vel_ms": math.sqrt(2.0 * body.mu / r),
            "rot_vel_ms": v_rot,
            "body_g_ms2": body.g0,
            "gravity_ms2": body.g0,
            "local_g_ms2": local_g,
            "mach": mach,
            "dyn_pressure_pa": q_pa,
            "max_q_limit_pa": max_q_limit,
            "aoa_deg": 0.0,
            "atm_pressure_pa": p_amb,
            "heat_flux_wm2": 0.0 if fairing_attached else body.k_sg * math.sqrt(max(0.0, rho) / 1.5) * (v_air ** 3),
            "g_load": 0.0,
            "mass_t": mass_t,
            "stage_idx": stage_idx,
            "stage_fuel_t": fuels[stage_idx],
            "engine_count": stage.engine_count,
            "single_engine_thrust_kn": f_single_kn,
            "min_throttle": 0.32,
            "max_thrust_kn": f_max_n / 1000.0,
            "isp_eff_s": isp_eff,
            "nozzle_eps": stage.nozzle_expansion_ratio,
            "max_accel_ms2": max_accel,
            "twr_local": max_accel / max(1e-6, local_g),
            "fairing_attached": fairing_attached,
        }

        try:
            cmd = step_fn(telem, mem)
        except Exception as exc:
            return FlightResult("script_error", "ascent", t, alt_m, apo_m, peri_m, ecc, max_q_seen, max_g_seen, max_heat_seen, reason=str(exc))

        if cmd.get("fairing_jettison") and fairing_attached:
            fairing_attached = False
            max_q_limit = 14_000.0

        if cmd.get("stage_sep") and stage_idx + 1 < len(blueprint.stages):
            if stage_idx == 0 and stage.reusable and fuels[0] > 0.1:
                stage_sep_state = {
                    "r": r,
                    "theta": theta,
                    "v_r": v_r,
                    "v_t": v_t,
                    "fuel_t": fuels[0],
                    "v_rot": v_rot,
                    "t_sep": t,
                }
            stage_idx += 1
            stage = blueprint.stages[stage_idx]
            f_max_n, isp_eff, _ = _nozzle_perf(stage, p_amb, thrust_disp)
            dry_rem = sum(s.dry_mass_t for s in blueprint.stages[stage_idx:]) + blueprint.bus_dry_mass_t + payload_mass_t
            if fairing_attached:
                dry_rem += fairing_mass_t
            mass_t = dry_rem + sum(fuels[stage_idx:])
            mass_kg = mass_t * 1000.0

        raw_throttle = float(cmd.get("throttle", 0.0))
        active_engines = int(_clamp(int(cmd.get("active_engines", stage.engine_count)), 1, stage.engine_count))
        pitch_deg = _clamp(float(cmd.get("pitch_deg", 90.0)), -90.0, 90.0)
        pitch_rad = math.radians(pitch_deg)

        if raw_throttle > 0.0 and fuels[stage_idx] > 1e-6:
            if PROPELLANTS[stage.propellant]["vacuum_only"] and p_amb > 1000.0:
                return FlightResult("rud_engine_atmospheric_block", "ascent", t, alt_m, apo_m, peri_m, ecc, max_q_seen, max_g_seen, max_heat_seen, reason="vacuum_only stage ignited in atmosphere")
            eff_throttle = _clamp(raw_throttle, 0.32, 1.0)
            thrust_n = f_max_n * eff_throttle * (active_engines / stage.engine_count)
        else:
            eff_throttle = 0.0
            thrust_n = 0.0

        # AoA & structural/thermal checks
        fpa_rad = math.atan2(v_r, v_air_t) if v_air > 15.0 else (math.pi / 2.0)
        aoa_rad = min(math.pi, abs(pitch_rad - fpa_rad)) if v_air > 40.0 else 0.0
        cd, a_ref = _ascent_cd(mach, blueprint.fairing, fairing_attached)
        drag_n = 0.5 * rho * v_air * v_air * cd * a_ref
        g_load = (thrust_n + drag_n) / (mass_kg * G0)
        heat_flux = 0.0 if fairing_attached else body.k_sg * math.sqrt(max(0.0, rho) / 1.5) * (v_air ** 3)

        max_q_seen = max(max_q_seen, q_pa)
        max_g_seen = max(max_g_seen, g_load)
        max_heat_seen = max(max_heat_seen, heat_flux)

        if q_pa > max_q_limit:
            return FlightResult("rud_max_q", "ascent", t, alt_m, apo_m, peri_m, ecc, max_q_seen, max_g_seen, max_heat_seen, reason=f"Q={q_pa:.0f} > {max_q_limit:.0f}")
        if q_pa > 5_000.0 and q_pa * math.sin(aoa_rad) > 0.30 * max_q_limit:
            return FlightResult("rud_aoa_load", "ascent", t, alt_m, apo_m, peri_m, ecc, max_q_seen, max_g_seen, max_heat_seen, reason=f"Q*sin(aoa)={q_pa*math.sin(aoa_rad):.0f}")
        if heat_flux > 280_000.0:
            return FlightResult("rud_unfaired_heating", "ascent", t, alt_m, apo_m, peri_m, ecc, max_q_seen, max_g_seen, max_heat_seen, reason=f"heat={heat_flux:.0f}")
        if g_load > 13.0:
            return FlightResult("rud_g_load", "ascent", t, alt_m, apo_m, peri_m, ecc, max_q_seen, max_g_seen, max_heat_seen, reason=f"g={g_load:.2f}")

        # Orbit insertion check
        in_orbit = peri_m >= body.min_safe_peri_m and ecc < 0.22 and apo_m < 4.0 * target_alt
        if in_orbit:
            if eff_throttle < 0.01:
                settled_steps = 4
            else:
                settled_steps += 1
            if settled_steps >= 4:
                booster_res = None
                if booster_source is not None and stage_sep_state is not None:
                    booster_res = simulate_booster_landing(
                        blueprint,
                        booster_source,
                        body_id=body_id,
                        lat_deg=lat_deg,
                        elevation_m=elevation_m,
                        launch_azimuth_deg=launch_azimuth_deg,
                        dispersion_seed=dispersion_seed,
                        initial_state=stage_sep_state,
                    )
                return FlightResult(
                    outcome="Success",
                    phase="ascent",
                    duration_s=t,
                    final_alt_m=alt_m,
                    final_apoapsis_m=apo_m,
                    final_periapsis_m=peri_m,
                    final_ecc=ecc,
                    max_q_pa=max_q_seen,
                    max_g_load=max_g_seen,
                    max_heat_flux_wm2=max_heat_seen,
                    downrange_m=theta * body.radius_m,
                    remaining_fuel_t=fuels[stage_idx],
                    stage_sep_fuel_t=stage_sep_state["fuel_t"] if stage_sep_state else 0.0,
                    booster_result=booster_res,
                )
        else:
            settled_steps = 0

        # RK4 integration step (dt = 0.5s)
        f_r = thrust_n * math.sin(pitch_rad)
        f_t = thrust_n * math.cos(pitch_rad)
        dm_dt_kg = -(thrust_n / (isp_eff * G0)) if thrust_n > 0.0 else 0.0

        def deriv(sr: float, _st: float, svr: float, svt: float, sm_kg: float) -> tuple[float, float, float, float]:
            s_alt = sr - body.radius_m
            s_rho, _, _, s_asnd = _atmosphere(body, s_alt, elevation_m, atm_disp)
            s_vw = _wind_shear(body, s_alt, elevation_m, wind_shear_ms, wind_disp)
            s_vat = svt - v_rot * (sr / body.radius_m) - s_vw
            s_va = math.hypot(svr, s_vat)
            s_cd, s_aref = _ascent_cd(s_va / s_asnd, blueprint.fairing, fairing_attached)
            s_drag = 0.5 * s_rho * s_va * s_va * s_cd * s_aref
            if s_va > 1e-6:
                dr = -s_drag * (svr / s_va)
                dt_f = -s_drag * (s_vat / s_va)
            else:
                dr = dt_f = 0.0
            d_r = svr
            d_theta = svt / sr - v_rot / body.radius_m
            d_vr = (f_r + dr) / sm_kg - body.mu / (sr * sr) + (svt * svt) / sr
            d_vt = (f_t + dt_f) / sm_kg - (svr * svt) / sr
            return d_r, d_theta, d_vr, d_vt

        m_mid = max(100.0, mass_kg + 0.5 * dm_dt_kg * DT)
        m_end = max(100.0, mass_kg + dm_dt_kg * DT)
        k1 = deriv(r, theta, v_r, v_t, mass_kg)
        k2 = deriv(r + 0.5 * DT * k1[0], theta + 0.5 * DT * k1[1], v_r + 0.5 * DT * k1[2], v_t + 0.5 * DT * k1[3], m_mid)
        k3 = deriv(r + 0.5 * DT * k2[0], theta + 0.5 * DT * k2[1], v_r + 0.5 * DT * k2[2], v_t + 0.5 * DT * k2[3], m_mid)
        k4 = deriv(r + DT * k3[0], theta + DT * k3[1], v_r + DT * k3[2], v_t + DT * k3[3], m_end)

        r += (DT / 6.0) * (k1[0] + 2 * k2[0] + 2 * k3[0] + k4[0])
        theta += (DT / 6.0) * (k1[1] + 2 * k2[1] + 2 * k3[1] + k4[1])
        v_r += (DT / 6.0) * (k1[2] + 2 * k2[2] + 2 * k3[2] + k4[2])
        v_t += (DT / 6.0) * (k1[3] + 2 * k2[3] + 2 * k3[3] + k4[3])
        fuels[stage_idx] = max(0.0, fuels[stage_idx] + (dm_dt_kg * DT) / 1000.0)
        t += DT

        # Clamp on pad before liftoff
        if r < body.radius_m and t < 5.0:
            r = body.radius_m
            v_r = max(0.0, v_r)
        elif r < body.radius_m - 5.0:
            return FlightResult("crash", "ascent", t, r - body.radius_m, apo_m, peri_m, ecc, max_q_seen, max_g_seen, max_heat_seen, reason="impacted surface")

    return FlightResult("timeout", "ascent", t, r - body.radius_m, max_q_pa=max_q_seen, max_g_load=max_g_seen, reason="max_duration_s exceeded")


def simulate_booster_landing(
    blueprint: VehicleBlueprint,
    script_source: str,
    *,
    body_id: str = "earth",
    lat_deg: float = 36.997,
    elevation_m: float = 94.0,
    launch_azimuth_deg: float = 90.0,
    fuel_fraction: float = 0.09,
    dispersion_seed: int | None = None,
    initial_state: dict[str, Any] | None = None,
    max_duration_s: float = 900.0,
) -> FlightResult:
    """0.5s Polar 2D RK4 Stage-1 booster recovery twin (RTLS or offshore ASDS)."""
    body = BODIES[body_id]
    stage = blueprint.stages[0]
    step_fn = compile_vm_program(script_source, entry_point="step")
    atm_disp, thrust_disp, _ = _sample_dispersions(dispersion_seed)

    v_rot = body.rot_vel_eq * math.cos(math.radians(lat_deg)) * math.sin(math.radians(launch_azimuth_deg))
    if initial_state is not None:
        r = float(initial_state["r"])
        theta = float(initial_state["theta"])
        v_r = float(initial_state["v_r"])
        v_t = float(initial_state["v_t"])
        fuel_t = float(initial_state["fuel_t"])
        v_rot = float(initial_state.get("v_rot", v_rot))
    else:
        r = body.radius_m + 62_000.0
        theta = 95_000.0 / body.radius_m
        v_r = 380.0
        v_t = v_rot + 1550.0
        fuel_t = max(3.0, stage.propellant_mass_t * fuel_fraction)

    a_ref_booster = _clamp(6.5 + 0.045 * stage.propellant_mass_t, 7.0, 28.0)
    cd_booster = 1.15
    t = 0.0
    mem: dict[str, Any] = {}
    max_q_seen = 0.0
    max_g_seen = 0.0
    max_heat_seen = 0.0

    while t < max_duration_s:
        alt_m = r - body.radius_m
        rho, p_amb, _, a_sound = _atmosphere(body, alt_m, elevation_m, atm_disp)
        v_air_t = v_t - v_rot * (r / body.radius_m)
        v_air = math.hypot(v_r, v_air_t)
        q_pa = 0.5 * rho * v_air * v_air
        heat_flux = body.k_sg * math.sqrt(max(0.0, rho) / 2.0) * (v_air ** 3)
        downrange_m = theta * body.radius_m

        mass_t = stage.dry_mass_t + fuel_t
        mass_kg = mass_t * 1000.0
        f_max_n, isp_eff, f_single_kn = _nozzle_perf(stage, p_amb, thrust_disp)
        local_g = body.mu / (r * r)
        max_accel = f_max_n / mass_kg
        net_decel = max(0.5, max_accel - local_g)
        stopping_dist = (v_r * v_r) / (2.0 * net_decel) if v_r < 0.0 else 0.0

        telem = {
            "phase": "booster_landing",
            "body_id": body_id,
            "t": t,
            "alt_m": alt_m,
            "r_m": r,
            "body_radius_m": body.radius_m,
            "downrange_m": downrange_m,
            "pad_error_m": abs(downrange_m),
            "v_radial_ms": v_r,
            "v_tangential_ms": v_t,
            "v_rel_tangential_ms": v_air_t,
            "v_surface_ms": v_air,
            "v_air_ms": v_air,
            "mach": v_air / a_sound,
            "dyn_pressure_pa": q_pa,
            "max_q_limit_pa": 72_000.0,
            "atm_pressure_pa": p_amb,
            "heat_flux_wm2": heat_flux,
            "mass_t": mass_t,
            "stage_idx": 0,
            "stage_fuel_t": fuel_t,
            "engine_count": stage.engine_count,
            "single_engine_thrust_kn": f_single_kn,
            "min_throttle": 0.32,
            "max_thrust_kn": f_max_n / 1000.0,
            "isp_eff_s": isp_eff,
            "max_accel_ms2": max_accel,
            "twr_local": max_accel / max(1e-6, local_g),
            "local_g_ms2": local_g,
            "body_g_ms2": body.g0,
            "stopping_dist_m": stopping_dist,
            "max_touchdown_speed_ms": 3.5,
        }

        try:
            cmd = step_fn(telem, mem)
        except Exception as exc:
            return FlightResult("script_error", "booster_landing", t, alt_m, max_q_pa=max_q_seen, max_g_load=max_g_seen, reason=str(exc))

        raw_throttle = float(cmd.get("throttle", 0.0))
        active_engines = int(_clamp(int(cmd.get("active_engines", stage.engine_count)), 1, stage.engine_count))
        if "pitch_deg" in cmd and cmd["pitch_deg"] is not None:
            pitch_rad = math.radians(_clamp(float(cmd["pitch_deg"]), -180.0, 180.0))
        else:
            pitch_rad = math.atan2(-v_r, -v_air_t) if v_air > 0.5 else math.pi / 2.0

        if raw_throttle > 0.0 and fuel_t > 1e-6:
            eff_throttle = _clamp(raw_throttle, 0.32, 1.0)
            thrust_n = f_max_n * eff_throttle * (active_engines / stage.engine_count)
        else:
            thrust_n = 0.0

        drag_n = 0.5 * rho * v_air * v_air * cd_booster * a_ref_booster
        g_load = (thrust_n + drag_n) / (mass_kg * G0)
        max_q_seen = max(max_q_seen, q_pa)
        max_g_seen = max(max_g_seen, g_load)
        max_heat_seen = max(max_heat_seen, heat_flux)

        if q_pa > 72_000.0:
            return FlightResult("rud_max_q", "booster_landing", t, alt_m, max_q_pa=max_q_seen, max_g_load=max_g_seen, reason=f"Q={q_pa:.0f}")
        if g_load > 14.5:
            return FlightResult("rud_g_load", "booster_landing", t, alt_m, max_q_pa=max_q_seen, max_g_load=max_g_seen, reason=f"g={g_load:.2f}")

        f_r = thrust_n * math.sin(pitch_rad)
        f_t = thrust_n * math.cos(pitch_rad)
        dm_dt_kg = -(thrust_n / (isp_eff * G0)) if thrust_n > 0.0 else 0.0

        def deriv(sr: float, _st: float, svr: float, svt: float, sm_kg: float) -> tuple[float, float, float, float]:
            s_alt = sr - body.radius_m
            s_rho, _, _, _ = _atmosphere(body, s_alt, elevation_m, atm_disp)
            s_vat = svt - v_rot * (sr / body.radius_m)
            s_va = math.hypot(svr, s_vat)
            s_drag = 0.5 * s_rho * s_va * s_va * cd_booster * a_ref_booster
            if s_va > 1e-6:
                dr = -s_drag * (svr / s_va)
                dt_f = -s_drag * (s_vat / s_va)
            else:
                dr = dt_f = 0.0
            return (
                svr,
                svt / sr - v_rot / body.radius_m,
                (f_r + dr) / sm_kg - body.mu / (sr * sr) + (svt * svt) / sr,
                (f_t + dt_f) / sm_kg - (svr * svt) / sr,
            )

        m_mid = max(100.0, mass_kg + 0.5 * dm_dt_kg * DT)
        m_end = max(100.0, mass_kg + dm_dt_kg * DT)
        k1 = deriv(r, theta, v_r, v_t, mass_kg)
        k2 = deriv(r + 0.5 * DT * k1[0], theta + 0.5 * DT * k1[1], v_r + 0.5 * DT * k1[2], v_t + 0.5 * DT * k1[3], m_mid)
        k3 = deriv(r + 0.5 * DT * k2[0], theta + 0.5 * DT * k2[1], v_r + 0.5 * DT * k2[2], v_t + 0.5 * DT * k2[3], m_mid)
        k4 = deriv(r + DT * k3[0], theta + DT * k3[1], v_r + DT * k3[2], v_t + DT * k3[3], m_end)

        r_next = r + (DT / 6.0) * (k1[0] + 2 * k2[0] + 2 * k3[0] + k4[0])
        theta += (DT / 6.0) * (k1[1] + 2 * k2[1] + 2 * k3[1] + k4[1])
        v_r_next = v_r + (DT / 6.0) * (k1[2] + 2 * k2[2] + 2 * k3[2] + k4[2])
        v_t_next = v_t + (DT / 6.0) * (k1[3] + 2 * k2[3] + 2 * k3[3] + k4[3])
        fuel_t = max(0.0, fuel_t + (dm_dt_kg * DT) / 1000.0)
        t += DT

        if r_next <= body.radius_m:
            # Interpolate exact touchdown velocity between r and r_next
            frac = _clamp((r - body.radius_m) / max(1e-6, r - r_next), 0.0, 1.0)
            vr_td = v_r + frac * (v_r_next - v_r)
            vt_td = v_t + frac * (v_t_next - v_t)
            v_surf = math.hypot(vr_td, vt_td - v_rot)
            dr_m = theta * body.radius_m
            in_rtls = abs(dr_m) <= 1_500.0
            in_asds = 20_000.0 <= dr_m <= 680_000.0
            if v_surf <= 3.5 and (in_rtls or in_asds):
                zone = "RTLS" if in_rtls else "ASDS"
                return FlightResult(
                    outcome="Success",
                    phase="booster_landing",
                    duration_s=t,
                    final_alt_m=0.0,
                    max_q_pa=max_q_seen,
                    max_g_load=max_g_seen,
                    max_heat_flux_wm2=max_heat_seen,
                    touchdown_speed_ms=v_surf,
                    downrange_m=dr_m,
                    pad_error_m=abs(dr_m),
                    remaining_fuel_t=fuel_t,
                    metrics={"zone": zone},
                )
            reason = f"v_td={v_surf:.2f} m/s, downrange={dr_m:.0f} m"
            return FlightResult(
                outcome="crash",
                phase="booster_landing",
                duration_s=t,
                final_alt_m=0.0,
                max_q_pa=max_q_seen,
                max_g_load=max_g_seen,
                touchdown_speed_ms=v_surf,
                downrange_m=dr_m,
                pad_error_m=abs(dr_m),
                remaining_fuel_t=fuel_t,
                reason=reason,
            )

        r, v_r, v_t = r_next, v_r_next, v_t_next

    return FlightResult("timeout", "booster_landing", t, r - body.radius_m, reason="timeout")


def simulate_powered_descent(
    script_source: str,
    *,
    body_id: str = "moon",
    dry_mass_t: float = 8.0,
    fuel_t: float = 16.0,
    thrust_kn: float = 120.0,
    engine_count: int = 4,
    isp_s: float = 378.0,
    terrain_slope_deg: float = 18.0,
    boulder_hazard: float = 0.25,
    start_alt_m: float = 15_000.0,
    start_vr_ms: float = -45.0,
    start_vt_rel_ms: float = 650.0,
    max_duration_s: float = 1200.0,
) -> FlightResult:
    """0.5s Polar 2D RK4 powered descent twin (Moon, Mars, asteroids, micro-g bodies)."""
    body = BODIES[body_id]
    step_fn = compile_vm_program(script_source, entry_point="step")
    r = body.radius_m + start_alt_m
    theta = 0.0
    v_rot = body.rot_vel_eq
    v_r = start_vr_ms
    v_t = v_rot + start_vt_rel_ms
    eff_slope = terrain_slope_deg
    anchor_armed = False
    t = 0.0
    mem: dict[str, Any] = {}
    max_td = body.max_touchdown_speed_ms
    is_microg = body.g0 < 0.05

    while t < max_duration_s:
        alt_m = r - body.radius_m
        v_rel_t = v_t - v_rot * (r / body.radius_m)
        v_surf = math.hypot(v_r, v_rel_t)
        mass_t = dry_mass_t + fuel_t
        mass_kg = mass_t * 1000.0
        f_max_n = thrust_kn * 1000.0
        local_g = body.mu / (r * r)
        max_accel = f_max_n / mass_kg

        telem = {
            "phase": "powered_descent",
            "body_id": body_id,
            "t": t,
            "alt_m": alt_m,
            "r_m": r,
            "body_radius_m": body.radius_m,
            "downrange_m": theta * body.radius_m,
            "v_radial_ms": v_r,
            "v_tangential_ms": v_t,
            "v_rel_tangential_ms": v_rel_t,
            "v_surface_ms": v_surf,
            "mass_t": mass_t,
            "stage_fuel_t": fuel_t,
            "engine_count": engine_count,
            "single_engine_thrust_kn": thrust_kn / engine_count,
            "min_throttle": 0.32,
            "max_thrust_kn": thrust_kn,
            "isp_eff_s": isp_s,
            "max_accel_ms2": max_accel,
            "local_g_ms2": local_g,
            "body_g_ms2": body.g0,
            "max_touchdown_speed_ms": max_td,
            "terrain_slope_deg": eff_slope,
            "boulder_hazard": boulder_hazard,
            "anchor_required_above_ms": 0.1 if is_microg else 999.0,
            "anchor_grapple_armed": anchor_armed,
        }
        try:
            cmd = step_fn(telem, mem)
        except Exception as exc:
            return FlightResult("script_error", "powered_descent", t, alt_m, reason=str(exc))

        if cmd.get("anchor_grapple") and alt_m <= 40.0:
            anchor_armed = True
        divert = _clamp(float(cmd.get("divert_cmd_ms", 0.0)), 0.0, 12.0)
        if divert > 0.0 and alt_m <= 800.0:
            eff_slope = max(2.0, eff_slope - 0.18 * divert * DT)

        raw_throttle = float(cmd.get("throttle", 0.0))
        active_engines = int(_clamp(int(cmd.get("active_engines", engine_count)), 1, engine_count))
        if "pitch_deg" in cmd and cmd["pitch_deg"] is not None:
            pitch_rad = math.radians(_clamp(float(cmd["pitch_deg"]), -180.0, 180.0))
        else:
            pitch_rad = math.atan2(-v_r, -v_rel_t) if v_surf > 0.2 else math.pi / 2.0

        if raw_throttle > 0.0 and fuel_t > 1e-6:
            eff_throttle = _clamp(raw_throttle, 0.32, 1.0)
            thrust_n = f_max_n * eff_throttle * (active_engines / engine_count)
        else:
            thrust_n = 0.0

        f_r = thrust_n * math.sin(pitch_rad)
        f_t = thrust_n * math.cos(pitch_rad)
        dm_dt_kg = -(thrust_n / (isp_s * G0)) if thrust_n > 0.0 else 0.0

        def deriv(sr: float, _st: float, svr: float, svt: float, sm_kg: float) -> tuple[float, float, float, float]:
            return (
                svr,
                svt / sr - v_rot / body.radius_m,
                f_r / sm_kg - body.mu / (sr * sr) + (svt * svt) / sr,
                f_t / sm_kg - (svr * svt) / sr,
            )

        m_mid = max(100.0, mass_kg + 0.5 * dm_dt_kg * DT)
        m_end = max(100.0, mass_kg + dm_dt_kg * DT)
        k1 = deriv(r, theta, v_r, v_t, mass_kg)
        k2 = deriv(r + 0.5 * DT * k1[0], theta + 0.5 * DT * k1[1], v_r + 0.5 * DT * k1[2], v_t + 0.5 * DT * k1[3], m_mid)
        k3 = deriv(r + 0.5 * DT * k2[0], theta + 0.5 * DT * k2[1], v_r + 0.5 * DT * k2[2], v_t + 0.5 * DT * k2[3], m_mid)
        k4 = deriv(r + DT * k3[0], theta + DT * k3[1], v_r + DT * k3[2], v_t + DT * k3[3], m_end)

        r_next = r + (DT / 6.0) * (k1[0] + 2 * k2[0] + 2 * k3[0] + k4[0])
        theta += (DT / 6.0) * (k1[1] + 2 * k2[1] + 2 * k3[1] + k4[1])
        v_r_next = v_r + (DT / 6.0) * (k1[2] + 2 * k2[2] + 2 * k3[2] + k4[2])
        v_t_next = v_t + (DT / 6.0) * (k1[3] + 2 * k2[3] + 2 * k3[3] + k4[3])
        fuel_t = max(0.0, fuel_t + (dm_dt_kg * DT) / 1000.0)
        t += DT

        if r_next <= body.radius_m:
            frac = _clamp((r - body.radius_m) / max(1e-6, r - r_next), 0.0, 1.0)
            vr_td = v_r + frac * (v_r_next - v_r)
            vt_td = v_t + frac * (v_t_next - v_t)
            v_td = math.hypot(vr_td, vt_td - v_rot)
            if eff_slope > 28.0:
                return FlightResult("rud_tip_over", "powered_descent", t, 0.0, touchdown_speed_ms=v_td, reason=f"slope={eff_slope:.1f}")
            if is_microg and not anchor_armed:
                return FlightResult("rebound_escape", "powered_descent", t, 0.0, touchdown_speed_ms=v_td, reason="microg anchor_grapple not armed")
            if v_td <= max_td:
                return FlightResult("Success", "powered_descent", t, 0.0, touchdown_speed_ms=v_td, remaining_fuel_t=fuel_t, metrics={"final_slope_deg": eff_slope})
            return FlightResult("crash", "powered_descent", t, 0.0, touchdown_speed_ms=v_td, remaining_fuel_t=fuel_t, reason=f"v_td={v_td:.2f} > {max_td:.2f}")

        r, v_r, v_t = r_next, v_r_next, v_t_next

    return FlightResult("timeout", "powered_descent", t, r - body.radius_m, reason="timeout")


def simulate_atmospheric_reentry(
    script_source: str,
    *,
    body_id: str = "earth",
    dry_mass_t: float = 10.0,
    fuel_t: float = 3.0,
    heatshield: HeatshieldSpec | None = None,
    entry_speed_ms: float | None = None,
    entry_fpa_deg: float = -3.5,
    thrust_kn: float = 250.0,
    engine_count: int = 2,
    isp_s: float = 350.0,
    max_duration_s: float = 2400.0,
) -> FlightResult:
    """0.5s Polar 2D RK4 atmospheric reentry twin with Sutton-Graves + Tauber-Sutton heating."""
    body = BODIES[body_id]
    hs = heatshield or HeatshieldSpec()
    step_fn = compile_vm_program(script_source, entry_point="step")

    r = body.radius_m + body.atm_top_m - 1_000.0
    theta = 0.0
    v_rot = body.rot_vel_eq
    v_entry = entry_speed_ms if entry_speed_ms is not None else 1.03 * body.v_circ
    fpa = math.radians(entry_fpa_deg)
    v_r = v_entry * math.sin(fpa)
    v_t = v_entry * math.cos(fpa)

    r_n = max(0.5, 0.45 * hs.diameter_m)
    a_s = math.pi * (hs.diameter_m / 2.0) ** 2
    ablator_t = hs.ablator_mass_t
    chutes_deployed = False
    chute_max_mass_t = 0.0 if body_id == "mars" else (14.0 if hs.has_chutes else 0.0)
    t = 0.0
    mem: dict[str, Any] = {}
    max_g_seen = 0.0
    max_heat_seen = 0.0

    while t < max_duration_s:
        alt_m = r - body.radius_m
        rho, p_amb, _, a_sound = _atmosphere(body, alt_m, 0.0, 1.0)
        v_air_t = v_t - v_rot * (r / body.radius_m)
        v_air = math.hypot(v_r, v_air_t)
        q_conv = body.k_sg * math.sqrt(max(0.0, rho) / r_n) * (v_air ** 3)
        q_rad = (
            1.6e4 * ((rho / 0.002) ** 1.2) * (((v_air - 8500.0) / 1800.0) ** 5) * min(4.0, r_n)
            if v_air > 9500.0 and rho > 0.0
            else 0.0
        )
        q_dot = q_conv + q_rad
        max_heat_seen = max(max_heat_seen, q_dot)

        if q_dot > 140_000.0:
            dm_abl_kg_s = ((q_dot - 140_000.0) * a_s) / 1.8e7
            ablator_t = max(0.0, ablator_t - (dm_abl_kg_s * DT) / 1000.0)
        if ablator_t <= 0.0 and q_dot > 220_000.0:
            return FlightResult("rud_thermal", "atmospheric_reentry", t, alt_m, max_g_load=max_g_seen, max_heat_flux_wm2=max_heat_seen, reason="ablator burn-through")

        mass_t = dry_mass_t + fuel_t + ablator_t
        mass_kg = mass_t * 1000.0
        if hs.has_chutes and body_id != "mars" and alt_m < 8_000.0 and v_air < 320.0:
            chutes_deployed = True

        telem = {
            "phase": "atmospheric_reentry",
            "body_id": body_id,
            "t": t,
            "alt_m": alt_m,
            "v_radial_ms": v_r,
            "v_tangential_ms": v_t,
            "v_rel_tangential_ms": v_air_t,
            "v_surface_ms": v_air,
            "v_air_ms": v_air,
            "mach": v_air / a_sound,
            "dyn_pressure_pa": 0.5 * rho * v_air * v_air,
            "heat_flux_wm2": q_dot,
            "convective_heat_wm2": q_conv,
            "radiative_heat_wm2": q_rad,
            "ablator_remaining_t": ablator_t,
            "mass_t": mass_t,
            "stage_fuel_t": fuel_t,
            "engine_count": engine_count,
            "min_throttle": 0.32,
            "max_thrust_kn": thrust_kn,
            "local_g_ms2": body.mu / (r * r),
            "chutes_deployed": chutes_deployed,
            "chute_max_mass_t": chute_max_mass_t,
            "mars_retro_required": body_id == "mars",
            "max_touchdown_speed_ms": 8.0,
        }
        try:
            cmd = step_fn(telem, mem)
        except Exception as exc:
            return FlightResult("script_error", "atmospheric_reentry", t, alt_m, reason=str(exc))

        aoa_cmd = _clamp(float(cmd.get("aoa_cmd_deg", 15.0)), -30.0, 30.0)
        bank_rad = math.radians(_clamp(float(cmd.get("bank_deg", 0.0)), -180.0, 180.0))
        raw_throttle = float(cmd.get("throttle", 0.0))
        active_engines = int(_clamp(int(cmd.get("active_engines", engine_count)), 1, engine_count))

        if raw_throttle > 0.0 and fuel_t > 1e-6:
            thrust_n = thrust_kn * 1000.0 * _clamp(raw_throttle, 0.32, 1.0) * (active_engines / engine_count)
        else:
            thrust_n = 0.0

        cd_belly = 1.35 + 0.95 * (abs(aoa_cmd) / 30.0)
        chute_area = 0.0
        if chutes_deployed and mass_t <= chute_max_mass_t:
            chute_area = 280.0 if (alt_m < 3_000.0 and v_air < 95.0) else 18.0
        eff_area = a_s + chute_area
        drag_n = 0.5 * rho * v_air * v_air * cd_belly * eff_area
        lift_vert = drag_n * hs.lift_to_drag * (aoa_cmd / 30.0) * math.cos(bank_rad) if not chutes_deployed else 0.0

        g_load = (math.hypot(drag_n, lift_vert) + thrust_n) / (mass_kg * G0)
        max_g_seen = max(max_g_seen, g_load)
        if g_load > 14.5:
            return FlightResult("rud_g_load", "atmospheric_reentry", t, alt_m, max_g_load=max_g_seen, max_heat_flux_wm2=max_heat_seen, reason=f"g={g_load:.2f}")

        if v_air > 1e-6:
            dr = -drag_n * (v_r / v_air) + lift_vert - thrust_n * (v_r / v_air)
            dt_f = -drag_n * (v_air_t / v_air) - thrust_n * (v_air_t / v_air)
        else:
            dr = thrust_n
            dt_f = 0.0

        dm_dt_kg = -(thrust_n / (isp_s * G0)) if thrust_n > 0.0 else 0.0
        a_r = dr / mass_kg - body.mu / (r * r) + (v_t * v_t) / r
        a_t = dt_f / mass_kg - (v_r * v_t) / r

        r_next = r + v_r * DT + 0.5 * a_r * DT * DT
        theta += (v_t / r - v_rot / body.radius_m) * DT
        v_r_next = v_r + a_r * DT
        v_t_next = v_t + a_t * DT
        fuel_t = max(0.0, fuel_t + (dm_dt_kg * DT) / 1000.0)
        t += DT

        if r_next > body.radius_m + body.atm_top_m + 30_000.0 and v_r_next > 0.0:
            return FlightResult("skip_out", "atmospheric_reentry", t, r_next - body.radius_m, reason="atmospheric skip-out")

        if r_next <= body.radius_m:
            v_td = math.hypot(v_r_next, v_t_next - v_rot)
            if v_td <= 8.0:
                return FlightResult("Success", "atmospheric_reentry", t, 0.0, max_g_load=max_g_seen, max_heat_flux_wm2=max_heat_seen, touchdown_speed_ms=v_td, remaining_fuel_t=fuel_t, metrics={"ablator_remaining_t": ablator_t})
            return FlightResult("crash", "atmospheric_reentry", t, 0.0, max_g_load=max_g_seen, max_heat_flux_wm2=max_heat_seen, touchdown_speed_ms=v_td, reason=f"v_td={v_td:.2f} > 8.0")

        r, v_r, v_t = r_next, v_r_next, v_t_next

    return FlightResult("timeout", "atmospheric_reentry", t, r - body.radius_m, reason="timeout")


def simulate_orbital_docking(
    script_source: str,
    *,
    x0_m: float = 35.0,
    y0_m: float = -180.0,
    vx0_ms: float = 0.25,
    vy0_ms: float = 0.15,
    mean_motion_rad_s: float = 0.00113,
    mass_t: float = 12.0,
    rcs_fuel_t: float = 0.5,
    max_rcs_accel_ms2: float = 0.45,
    max_duration_s: float = 900.0,
) -> FlightResult:
    """0.5s RK4 Clohessy-Wiltshire Hill-frame orbital docking twin along -Y V-bar."""
    step_fn = compile_vm_program(script_source, entry_point="step")
    x, y, vx, vy = x0_m, y0_m, vx0_ms, vy0_ms
    n = mean_motion_rad_s
    fuel = rcs_fuel_t
    t = 0.0
    mem: dict[str, Any] = {}
    isp_rcs = 290.0

    while t <= max_duration_s:
        rng = math.hypot(x, y)
        spd = math.hypot(vx, vy)
        cone_deg = math.degrees(math.atan2(abs(x), -y)) if y < 0.0 else 180.0

        if rng <= 2.2 and spd <= 0.45 and cone_deg <= 18.0:
            return FlightResult(
                outcome="Success",
                phase="orbital_docking",
                duration_s=t,
                final_alt_m=rng,
                touchdown_speed_ms=spd,
                remaining_fuel_t=fuel,
                metrics={"range_m": rng, "speed_ms": spd, "cone_angle_deg": cone_deg},
            )

        closing = -(x * vx + y * vy) / max(1e-6, rng)
        telem = {
            "phase": "orbital_docking",
            "t": t,
            "rel_x_m": x,
            "rel_y_m": y,
            "rel_vx_ms": vx,
            "rel_vy_ms": vy,
            "range_m": rng,
            "speed_ms": spd,
            "closing_speed_ms": closing,
            "cone_angle_deg": cone_deg,
            "mean_motion_rad_s": n,
            "max_rcs_accel_ms2": max_rcs_accel_ms2,
            "rcs_fuel_t": fuel,
        }
        try:
            cmd = step_fn(telem, mem)
        except Exception as exc:
            return FlightResult("script_error", "orbital_docking", t, rng, reason=str(exc))

        ux = _clamp(float(cmd.get("thrust_x", 0.0)), -1.0, 1.0)
        uy = _clamp(float(cmd.get("thrust_y", 0.0)), -1.0, 1.0)
        if fuel <= 1e-6:
            ux = uy = 0.0
        ax = ux * max_rcs_accel_ms2
        ay = uy * max_rcs_accel_ms2

        def cw(sx: float, sy: float, svx: float, svy: float) -> tuple[float, float, float, float]:
            return svx, svy, 3.0 * n * n * sx + 2.0 * n * svy + ax, -2.0 * n * svx + ay

        k1 = cw(x, y, vx, vy)
        k2 = cw(x + 0.5 * DT * k1[0], y + 0.5 * DT * k1[1], vx + 0.5 * DT * k1[2], vy + 0.5 * DT * k1[3])
        k3 = cw(x + 0.5 * DT * k2[0], y + 0.5 * DT * k2[1], vx + 0.5 * DT * k2[2], vy + 0.5 * DT * k2[3])
        k4 = cw(x + DT * k3[0], y + DT * k3[1], vx + DT * k3[2], vy + DT * k3[3])

        x += (DT / 6.0) * (k1[0] + 2 * k2[0] + 2 * k3[0] + k4[0])
        y += (DT / 6.0) * (k1[1] + 2 * k2[1] + 2 * k3[1] + k4[1])
        vx += (DT / 6.0) * (k1[2] + 2 * k2[2] + 2 * k3[2] + k4[2])
        vy += (DT / 6.0) * (k1[3] + 2 * k2[3] + 2 * k3[3] + k4[3])

        a_mag = math.hypot(ax, ay)
        dm_t = (mass_t * a_mag * DT) / (isp_rcs * G0)
        fuel = max(0.0, fuel - dm_t)
        t += DT

    return FlightResult("timeout", "orbital_docking", t, math.hypot(x, y), touchdown_speed_ms=math.hypot(vx, vy), remaining_fuel_t=fuel, reason="900s capture timeout")


@dataclass
class SiteSimResult:
    ok: bool
    scenario: str
    ticks_completed: int
    final_health: float
    min_temp_k: float
    max_temp_k: float
    brownout_ticks: int
    overheat_ticks: int
    freeze_ticks: int
    vm_errors: int
    reason: str = ""


def simulate_site_autonomy(
    script_source: str,
    *,
    scenario: str = "lunar_night",
    ticks: int = 72,
    seed: int = 42,
) -> SiteSimResult:
    """Local 72-tick site FDIR & Stefan-Boltzmann T^4 thermal simulator for all 7 HITL scenarios + spent stage."""
    step_site = compile_vm_program(script_source, entry_point="step_site")
    rng = random.Random(seed)
    mem: dict[str, Any] = {}

    bus_temp = 295.0
    health = 1.0
    battery_cap = 850.0
    battery_kwh = 720.0
    loop_a_kpa = 250.0
    loop_b_kpa = 250.0
    coolant_cmd = 1
    sel_latched = False
    edac_seu = 0
    auger_glaze = 0.0
    drill_bit_temp = 300.0
    solar_dust = 0.0
    lox_ullage = 120.0
    lh2_ullage = 120.0
    fuel_lox = 15.0 if scenario in {"cryo_boiloff", "spent_stage_cryo"} else 0.0
    fuel_lh2 = 3.0 if scenario in {"cryo_boiloff", "spent_stage_cryo"} else 0.0

    heat_reject_kw = 15.0 if scenario == "spent_stage_cryo" else 180.0
    base_draw_kw = 4.0 if scenario == "spent_stage_cryo" else 48.0
    base_heat_kw = 4.0 if scenario == "spent_stage_cryo" else 42.0
    solar_nom_kw = 4.5 if scenario == "spent_stage_cryo" else 120.0

    brownout_ticks = 0
    overheat_ticks = 0
    freeze_ticks = 0
    vm_errors = 0
    min_temp = bus_temp
    max_temp = bus_temp
    latched_cmd: dict[str, Any] = {"duty_cycle": 1.0, "coolant_loop": 1}

    for tk in range(ticks):
        solar_flux = 1.0
        t_sink = 210.0
        flare_active = False
        cme_eta = 99
        in_conjunction = False
        collision_risk = 0.0

        if scenario == "lunar_night":
            solar_flux = 0.0 if 12 <= tk < 50 else 1.0
            t_sink = 100.0 if solar_flux == 0.0 else 250.0
        elif scenario == "cme_storm":
            cme_eta = max(0, 10 - tk)
            flare_active = 10 <= tk < 26
            if flare_active and tk % 4 == 0:
                edac_seu += 2
            if flare_active and tk == 14:
                sel_latched = True
        elif scenario == "cryo_boiloff":
            lox_ullage += 12.0
            lh2_ullage += 18.0
        elif scenario == "silica_glaze":
            auger_glaze = min(6.0, auger_glaze + 0.35)
            drill_bit_temp += 18.0
            solar_dust = min(0.6, solar_dust + 0.02)
        elif scenario == "high_heat":
            t_sink = 280.0
            base_heat_kw = 145.0
            if tk == 15:
                loop_a_kpa = 45.0  # pinhole leak on loop A
        elif scenario in {"kessler_debris", "orbital_conjunction"}:
            in_conjunction = 12 <= tk <= 22
            collision_risk = 8.5 if in_conjunction else 0.1
        elif scenario == "spent_stage_cryo":
            t_sink = 250.0
            lox_ullage += 15.0
            lh2_ullage += 20.0

        solar_gen = solar_nom_kw * solar_flux * (1.0 - 0.5 * solar_dust)
        telem = {
            "tick": tk,
            "node_id": "leo_return" if scenario != "lunar_night" else "shackleton_rim",
            "in_transit": False,
            "solar_flux": solar_flux,
            "ticks_to_lighting_change": max(1, 50 - tk) if solar_flux == 0.0 else max(1, 12 - tk),
            "env_temp_k": t_sink,
            "ambient_temp_k": t_sink,
            "bus_temp_k": bus_temp,
            "solar_gen_kw": solar_gen,
            "nuclear_gen_kw": 0.0,
            "base_draw_kw": base_draw_kw,
            "full_duty_draw_kw": base_draw_kw,
            "heat_gen_kw": base_heat_kw,
            "heat_reject_kw": heat_reject_kw,
            "battery_kwh": battery_kwh,
            "battery_cap_kwh": battery_cap,
            "battery_pct": 100.0 * battery_kwh / battery_cap,
            "loop_a_kpa": loop_a_kpa,
            "loop_b_kpa": loop_b_kpa,
            "coolant_loop_cmd": coolant_cmd,
            "lox_ullage_kpa": lox_ullage,
            "lh2_ullage_kpa": lh2_ullage,
            "lch4_ullage_kpa": 110.0,
            "fuel_lox_t": fuel_lox,
            "fuel_lh2_t": fuel_lh2,
            "fuel_lch4_t": 0.0,
            "drill_bit_temp_k": drill_bit_temp,
            "auger_glaze_mm": auger_glaze,
            "solar_dust_coat": solar_dust,
            "edac_seu_count": edac_seu,
            "sel_latched": sel_latched,
            "health": health,
            "flare_active": flare_active,
            "cme_eta_ticks": cme_eta,
            "in_conjunction": in_conjunction,
            "collision_risk_pct": collision_risk,
            "has_active_fault": sel_latched or loop_a_kpa < 120.0,
        }

        if sel_latched:
            # Controller still runs and can clear sel_latched via avionics_power_cycle
            pass

        try:
            cmd = step_site(telem, mem)
            latched_cmd = cmd
        except Exception:
            vm_errors += 1
            cmd = latched_cmd

        if cmd.get("avionics_power_cycle"):
            sel_latched = False
        if cmd.get("edac_scrub"):
            edac_seu = 0
        if cmd.get("evade_conjunction") and in_conjunction:
            collision_risk = 0.0
        elif in_conjunction and collision_risk > 5.0 and rng.random() < 0.15:
            health -= 0.35

        # Coolant loop
        cl = cmd.get("coolant_loop", coolant_cmd)
        if cl == "loop_a":
            cl = 1
        elif cl == "loop_b":
            cl = 2
        elif cl == "dual":
            cl = 3
        elif cl == "stowed":
            cl = 0
        coolant_cmd = int(cl)
        loop_eff = 1.0
        if coolant_cmd == 1 and loop_a_kpa < 120.0:
            loop_eff = 0.25
        elif coolant_cmd == 2 and loop_b_kpa < 120.0:
            loop_eff = 0.25
        elif coolant_cmd == 0:
            loop_eff = 0.10

        # Venting
        vent = cmd.get("vent") or {}
        if isinstance(vent, dict):
            if "lox" in vent:
                fuel_lox = max(0.0, fuel_lox - float(vent["lox"]))
                lox_ullage = max(105.0, lox_ullage - 40.0)
            if "lh2" in vent:
                fuel_lh2 = max(0.0, fuel_lh2 - float(vent["lh2"]))
                lh2_ullage = max(105.0, lh2_ullage - 50.0)

        duty = _clamp(float(cmd.get("duty_cycle", 1.0)), 0.0, 1.5)
        if cmd.get("enabled") is False:
            duty = 0.0
        heater_kw = _clamp(float(cmd.get("heater_kw", 0.0)), 0.0, 150.0)
        cryo_kw = _clamp(float(cmd.get("cryocooler_kw", 0.0)), 0.0, 120.0)
        bakeout_kw = _clamp(float(cmd.get("bakeout_kw", 0.0)), 0.0, 50.0)
        eds_kw = _clamp(float(cmd.get("eds_dust_sweep_kw", 0.0)), 0.0, 25.0)

        if cryo_kw > 0.0:
            lox_ullage = max(105.0, lox_ullage - 0.8 * cryo_kw)
            lh2_ullage = max(105.0, lh2_ullage - 0.5 * cryo_kw)
        if bakeout_kw > 0.0:
            auger_glaze = max(0.0, auger_glaze - 0.08 * bakeout_kw)
        if float(cmd.get("drill_rpm", 0.0)) < 0.0:
            auger_glaze = max(0.0, auger_glaze - 0.5)
            drill_bit_temp = max(280.0, drill_bit_temp - 25.0)
        elif duty < 0.5:
            drill_bit_temp = max(280.0, drill_bit_temp - 15.0)
        if eds_kw > 0.0:
            solar_dust = max(0.0, solar_dust - 0.04 * eds_kw)

        # Power balance (8.64 h/tick)
        total_draw = base_draw_kw * duty + heater_kw + cryo_kw + bakeout_kw + eds_kw + 1.5
        net_kwh = (solar_gen - total_draw) * 8.64
        battery_kwh = _clamp(battery_kwh + net_kwh, 0.0, battery_cap)
        if battery_kwh <= 1.0 and solar_gen < total_draw:
            brownout_ticks += 1

        # Stefan-Boltzmann T^4 thermal balance (8 substeps)
        q_in = base_heat_kw * duty + heater_kw + 1.15 * cryo_kw + 0.5 * bakeout_kw
        for _ in range(8):
            louver = _clamp((bus_temp - 268.0) / 18.0, 0.045, 1.0)
            q_rad = heat_reject_kw * loop_eff * louver * (bus_temp ** 4 - t_sink ** 4) / 9.190e9
            q_mli = 0.025 * (bus_temp - t_sink)
            bus_temp += (q_in - q_rad - q_mli) * 0.14
            bus_temp = _clamp(bus_temp, 150.0, 500.0)

        min_temp = min(min_temp, bus_temp)
        max_temp = max(max_temp, bus_temp)
        if bus_temp < 218.0:
            freeze_ticks += 1
            health -= 0.08
        if bus_temp > 395.0:
            overheat_ticks += 1
            health -= 0.28
        if cmd.get("auto_repair") and health < 0.99 and battery_kwh > 100.0:
            health = min(1.0, health + 0.04)
        if health <= 0.05:
            return SiteSimResult(False, scenario, tk + 1, health, min_temp, max_temp, brownout_ticks, overheat_ticks, freeze_ticks, vm_errors, reason="assembly wrecked")

    ok = vm_errors == 0 and overheat_ticks == 0 and freeze_ticks == 0 and health > 0.70
    return SiteSimResult(ok, scenario, ticks, health, min_temp, max_temp, brownout_ticks, overheat_ticks, freeze_ticks, vm_errors)
