"""J2000 3D astrodynamics, spaceport azimuth corridor, Lambert solver, and Friis pass predictor."""

from __future__ import annotations

import math
from dataclasses import dataclass

G0 = 9.80665
SIM_HOURS_PER_TICK = 8.64
SECONDS_PER_TICK = 31_104.0
AU_KM = 149_597_870.7
LIGHT_SPEED_KMS = 299_792.458
MU_SUN = 1.32712440018e11
MU_EARTH = 398_600.4418
MU_MOON = 4_904.8695
MU_MARS = 42_828.37
MU_JUPITER = 126_686_534.0
EARTH_RADIUS_KM = 6_378.0


@dataclass(frozen=True)
class OrbitalShell:
    node_id: str
    alt_km: float
    a_km: float
    inc_deg: float
    market_hub: bool

    @property
    def v_circ_ms(self) -> float:
        return math.sqrt(MU_EARTH / self.a_km) * 1000.0


EARTH_SHELLS: dict[str, OrbitalShell] = {
    "leo_equatorial": OrbitalShell("leo_equatorial", 400.0, 6_778.0, 2.5, True),
    "leo_return": OrbitalShell("leo_return", 400.0, 6_778.0, 51.64, True),
    "leo_freeflyer": OrbitalShell("leo_freeflyer", 560.0, 6_938.0, 28.5, False),
    "sso_polar": OrbitalShell("sso_polar", 620.0, 6_998.0, 97.6, True),
    "meo_ring": OrbitalShell("meo_ring", 20_200.0, 26_578.0, 55.0, True),
    "geo_ring": OrbitalShell("geo_ring", 35_786.0, 42_164.0, 0.2, True),
}

STOICHIOMETRY: dict[str, tuple[float, str]] = {
    "kerolox": (0.720, "rp1"),
    "methalox": (0.780, "lch4"),
    "hydrolox": (0.857, "lh2"),
    "lh2_ntp": (0.000, "lh2"),
    "xenon_hall": (0.000, "xenon"),
}


def rotational_assist_ms(lat_deg: float, az_deg: float) -> float:
    return 465.1 * math.cos(math.radians(lat_deg)) * math.sin(math.radians(az_deg))


def achieved_inclination_deg(lat_deg: float, az_deg: float) -> float:
    cos_inc = max(-1.0, min(1.0, math.cos(math.radians(lat_deg)) * math.sin(math.radians(az_deg))))
    return math.degrees(math.acos(cos_inc))


def plane_change_dv_ms(v_orb_ms: float, inc_achieved_deg: float, inc_target_deg: float) -> float:
    d_inc = math.radians(abs(inc_achieved_deg - inc_target_deg))
    return 2.0 * v_orb_ms * math.sin(d_inc / 2.0)


@dataclass(frozen=True)
class AzimuthSolution:
    azimuth_deg: float
    achieved_inc_deg: float
    dv_plane_ms: float
    v_rot_ms: float
    effective_cost_ms: float


def solve_best_azimuth(
    lat_deg: float,
    min_az_deg: float,
    max_az_deg: float,
    target_inc_deg: float,
    *,
    v_orb_ms: float = 7_670.0,
) -> AzimuthSolution:
    """Find launch azimuth inside [min_az_deg, max_az_deg] minimizing plane-change dv minus Earth rotation boost."""
    candidates: list[float] = [min_az_deg, max_az_deg]
    # Analytical zero-plane-change solutions: sin(az) = cos(inc_target) / cos(lat)
    cos_lat = math.cos(math.radians(lat_deg))
    if abs(cos_lat) > 1e-6:
        sin_az = math.cos(math.radians(target_inc_deg)) / cos_lat
        if -1.0 <= sin_az <= 1.0:
            a1 = math.degrees(math.asin(sin_az))
            for az in (a1, 180.0 - a1, 360.0 + a1):
                az_norm = az % 360.0
                if min_az_deg <= az_norm <= max_az_deg:
                    candidates.append(az_norm)
    # Also scan 0.5-deg grid for robustness near corridor boundaries
    step = 0.5
    n = int((max_az_deg - min_az_deg) / step) + 1
    for i in range(n):
        candidates.append(min(max_az_deg, min_az_deg + i * step))

    best: AzimuthSolution | None = None
    for az in candidates:
        inc = achieved_inclination_deg(lat_deg, az)
        dv_p = plane_change_dv_ms(v_orb_ms, inc, target_inc_deg)
        v_rot = rotational_assist_ms(lat_deg, az)
        cost = dv_p - v_rot
        sol = AzimuthSolution(az, inc, dv_p, v_rot, cost)
        if best is None or sol.effective_cost_ms < best.effective_cost_ms:
            best = sol
    assert best is not None
    return best


def stoichiometric_propellant_split(propellant: str, total_t: float) -> dict[str, float]:
    """Return exact {commodity: tonnes} needed to fill total_t of a propellant."""
    lox_frac, fuel_key = STOICHIOMETRY[propellant]
    out: dict[str, float] = {}
    if lox_frac > 0.0:
        out["lox"] = total_t * lox_frac
    fuel_t = total_t * (1.0 - lox_frac)
    if fuel_t > 0.0:
        out[fuel_key] = fuel_t
    return out


def oberth_dv_ms(v_inf_ms: float, r_p_km: float, mu_km3_s2: float) -> float:
    v_circ = math.sqrt(mu_km3_s2 / r_p_km) * 1000.0
    v_esc = math.sqrt(2.0) * v_circ
    return math.sqrt(v_inf_ms * v_inf_ms + v_esc * v_esc) - v_circ


def tsiolkovsky_prop_t(m0_t: float, dv_ms: float, isp_s: float) -> float:
    return m0_t * (1.0 - math.exp(-dv_ms / (isp_s * G0)))


def tsiolkovsky_dv_ms(m0_t: float, mf_t: float, isp_s: float) -> float:
    if mf_t <= 0.0 or m0_t <= mf_t:
        return 0.0
    return isp_s * G0 * math.log(m0_t / mf_t)


def sep_thrust_kn(p_avail_kw: float, isp_s: float = 2900.0) -> float:
    return (2.0 * 0.65 * p_avail_kw) / (isp_s * G0)


# --- 3D J2000 Keplerian Propagation ---

def solve_kepler_e(mean_anomaly_rad: float, ecc: float) -> float:
    m = mean_anomaly_rad % (2.0 * math.pi)
    e_anom = m if ecc < 0.8 else math.pi
    for _ in range(30):
        f = e_anom - ecc * math.sin(e_anom) - m
        fp = 1.0 - ecc * math.cos(e_anom)
        delta = f / fp
        e_anom -= delta
        if abs(delta) < 1e-12:
            break
    return e_anom


def kepler_state_km(
    *,
    a_km: float,
    e: float,
    inc_deg: float,
    lon_asc_node_deg: float,
    arg_periapsis_deg: float,
    mean_anomaly_0_deg: float,
    period_hours: float,
    t_hours: float,
    mu_km3_s2: float,
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """Return 3D J2000 (pos_km, vel_km_s) in parent body frame."""
    if period_hours <= 0.0:
        return (a_km, 0.0, 0.0), (0.0, 0.0, 0.0)
    m_rad = math.radians(mean_anomaly_0_deg) + 2.0 * math.pi * (t_hours / period_hours)
    e_anom = solve_kepler_e(m_rad, e)
    cos_e = math.cos(e_anom)
    sin_e = math.sin(e_anom)
    sqrt_1me2 = math.sqrt(max(0.0, 1.0 - e * e))

    x_p = a_km * (cos_e - e)
    y_p = a_km * sqrt_1me2 * sin_e
    r = a_km * (1.0 - e * cos_e)
    n = math.sqrt(mu_km3_s2 / (a_km ** 3))
    vx_p = -(a_km * n * sin_e) / max(1e-9, 1.0 - e * cos_e)
    vy_p = (a_km * n * sqrt_1me2 * cos_e) / max(1e-9, 1.0 - e * cos_e)

    # 3-1-3 rotation (Omega, inc, omega)
    co = math.cos(math.radians(lon_asc_node_deg))
    so = math.sin(math.radians(lon_asc_node_deg))
    ci = math.cos(math.radians(inc_deg))
    si = math.sin(math.radians(inc_deg))
    cw = math.cos(math.radians(arg_periapsis_deg))
    sw = math.sin(math.radians(arg_periapsis_deg))

    px = co * cw - so * sw * ci
    py = so * cw + co * sw * ci
    pz = sw * si
    qx = -co * sw - so * cw * ci
    qy = -so * sw + co * cw * ci
    qz = cw * si

    pos = (px * x_p + qx * y_p, py * x_p + qy * y_p, pz * x_p + qz * y_p)
    vel = (px * vx_p + qx * vy_p, py * vx_p + qy * vy_p, pz * vx_p + qz * vy_p)
    return pos, vel


# --- Universal-Variable Lambert Solver ---

def _stumpff_c(z: float) -> float:
    if z > 1e-6:
        sz = math.sqrt(z)
        return (1.0 - math.cos(sz)) / z
    if z < -1e-6:
        sz = math.sqrt(-z)
        return (math.cosh(sz) - 1.0) / (-z)
    return 0.5 - z / 24.0 + (z * z) / 720.0


def _stumpff_s(z: float) -> float:
    if z > 1e-6:
        sz = math.sqrt(z)
        return (sz - math.sin(sz)) / (sz ** 3)
    if z < -1e-6:
        sz = math.sqrt(-z)
        return (math.sinh(sz) - sz) / (sz ** 3)
    return 1.0 / 6.0 - z / 120.0 + (z * z) / 5040.0


def solve_lambert_km(
    r1: tuple[float, float, float],
    r2: tuple[float, float, float],
    tof_s: float,
    mu_km3_s2: float,
    *,
    prograde: bool = True,
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """Universal-variable Lambert solver returning (v1_km_s, v2_km_s)."""
    r1_mag = math.sqrt(r1[0] ** 2 + r1[1] ** 2 + r1[2] ** 2)
    r2_mag = math.sqrt(r2[0] ** 2 + r2[1] ** 2 + r2[2] ** 2)
    dot = r1[0] * r2[0] + r1[1] * r2[1] + r1[2] * r2[2]
    cos_dnu = max(-1.0, min(1.0, dot / (r1_mag * r2_mag)))
    cross_z = r1[0] * r2[1] - r1[1] * r2[0]
    dnu = math.acos(cos_dnu)
    if prograde and cross_z < 0.0:
        dnu = 2.0 * math.pi - dnu
    elif not prograde and cross_z >= 0.0:
        dnu = 2.0 * math.pi - dnu

    sin_dnu = math.sin(dnu)
    if abs(sin_dnu) < 1e-9:
        raise ValueError("Collinear Lambert geometry (dnu ~ 0 or pi)")
    a_param = sin_dnu * math.sqrt(r1_mag * r2_mag / (1.0 - cos_dnu))

    def y_of_z(z: float) -> float:
        c = _stumpff_c(z)
        s = _stumpff_s(z)
        return r1_mag + r2_mag + a_param * (z * s - 1.0) / math.sqrt(max(1e-12, c))

    def tof_of_z(z: float) -> float:
        y = y_of_z(z)
        if y <= 0.0:
            return -1.0
        c = _stumpff_c(z)
        s = _stumpff_s(z)
        x = math.sqrt(y / c)
        return ((x ** 3) * s + a_param * math.sqrt(y)) / math.sqrt(mu_km3_s2)

    z_lo = -4.0 * math.pi * math.pi
    z_hi = 4.0 * math.pi * math.pi - 1e-3
    # Ensure y(z_lo) > 0
    while y_of_z(z_lo) <= 0.0 and z_lo < z_hi:
        z_lo += 0.5
    z = 0.0
    for _ in range(80):
        z = 0.5 * (z_lo + z_hi)
        t_est = tof_of_z(z)
        if abs(t_est - tof_s) / max(1.0, tof_s) < 1e-8:
            break
        if t_est < tof_s:
            z_lo = z
        else:
            z_hi = z

    y = y_of_z(z)
    f = 1.0 - y / r1_mag
    g = a_param * math.sqrt(y / mu_km3_s2)
    g_dot = 1.0 - y / r2_mag

    v1 = tuple((r2[i] - f * r1[i]) / g for i in range(3))
    v2 = tuple((g_dot * r2[i] - r1[i]) / g for i in range(3))
    return v1, v2  # type: ignore[return-value]


def predict_ground_pass(
    dish_lon_deg: float,
    target_ecliptic_lon_deg: float,
    tick: int,
    *,
    dish_mbps: float = 150.0,
    r_au: float = 0.00257,
    relay_boosted: bool = False,
) -> tuple[bool, float, int]:
    """Return (in_high_gain_cone, pass_bandwidth_kbps, light_lag_ticks) per SKILL.md Section 5."""
    cur_lon = (dish_lon_deg + 129.6 * tick) % 360.0
    diff = abs((cur_lon - target_ecliptic_lon_deg + 180.0) % 360.0 - 180.0)
    in_cone = diff <= 118.0
    bw_raw = (max(25.0, dish_mbps) * 1000.0) / (max(0.015, r_au) ** 2 * 400.0)
    floor_kbps = 25_000.0 if r_au <= 0.02 else 80.0
    bw = max(floor_kbps, min(500_000.0, bw_raw * (1.35 if relay_boosted else 1.0)))
    light_time_s = (r_au * AU_KM) / LIGHT_SPEED_KMS
    light_lag_ticks = math.ceil((2.0 * light_time_s) / SECONDS_PER_TICK) if r_au > 0.0 else 0
    return in_cone, bw, light_lag_ticks
