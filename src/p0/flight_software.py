"""Production Python-subset VM flight software for all 5 Space Race v18.3 flight phases."""

from __future__ import annotations

ASCENT_GNC_SOURCE = '''import math

def step(telem, mem):
    alt = telem.get("alt_m", 0.0)
    vr = telem.get("v_radial_ms", 0.0)
    vt = telem.get("v_tangential_ms", 0.0)
    v_rel_t = telem.get("v_rel_tangential_ms", 0.0)
    v_air = telem.get("v_air_ms", 0.0)
    q_pa = telem.get("dyn_pressure_pa", 0.0)
    max_q = telem.get("max_q_limit_pa", 52000.0)
    p_amb = telem.get("atm_pressure_pa", 0.0)
    apo = telem.get("apoapsis_m", 0.0)
    peri = telem.get("periapsis_m", -1e9)
    target_alt = telem.get("target_alt_m", 220000.0)
    stage_idx = telem.get("stage_idx", 0)
    fuel = telem.get("stage_fuel_t", 0.0)
    max_accel = telem.get("max_accel_ms2", 20.0)
    fairing = telem.get("fairing_attached", False)
    eng_n = telem.get("engine_count", 1)
    body_id = telem.get("body_id", "earth")

    if mem.get("init") == None:
        mem["init"] = 1
        mem["s1_fuel0"] = fuel
        mem["sep_done"] = 0

    # Target minimum safe periapsis with margin
    if body_id == "earth":
        min_peri = 148000.0
        target_apo = max(target_alt, 220000.0)
        atm_top = 112000.0
    elif body_id == "mars":
        min_peri = 165000.0
        target_apo = max(target_alt, 250000.0)
        atm_top = 117000.0
    elif body_id == "venus":
        min_peri = 230000.0
        target_apo = max(target_alt, 300000.0)
        atm_top = 182000.0
    else:
        min_peri = max(12000.0, 0.55 * target_alt)
        target_apo = target_alt
        atm_top = 0.0

    # Clean SECO once safely in orbit (never keep burning past min_peri!)
    if peri >= min_peri and apo >= min_peri:
        return {"throttle": 0.0, "pitch_deg": 0.0}

    # Fairing jettison strictly above atmosphere while climbing
    jettison = False
    if fairing and alt > atm_top + 8000.0 and p_amb < 1.0 and vr > 0.0:
        jettison = True

    # Stage 1 separation: reserve ~8.5% fuel for reusable booster landing
    s1_reserve = 35.0 if mem["s1_fuel0"] > 200.0 else max(0.5, 0.02 * mem["s1_fuel0"])
    if stage_idx == 0 and mem["sep_done"] == 0:
        if fuel <= s1_reserve or (alt > 68000.0 and fuel < 0.14 * mem["s1_fuel0"]):
            mem["sep_done"] = 1
            return {
                "throttle": 0.0,
                "pitch_deg": 28.0,
                "stage_sep": True,
                "fairing_jettison": jettison,
            }

    # Compute prograde air-relative FPA for AoA-safe gravity turn
    if v_air > 25.0:
        fpa_deg = degrees(atan2(vr, v_rel_t))
    else:
        fpa_deg = 90.0

    # Pitch guidance
    if stage_idx == 0:
        if alt < 1200.0:
            pitch = 90.0
        elif alt < 5000.0:
            frac = (alt - 1200.0) / 3800.0
            pitch = 90.0 - 10.0 * frac
        elif alt < 65000.0:
            prog = clamp((alt - 5000.0) / 60000.0, 0.0, 1.0)
            sched = 80.0 - 50.0 * pow(prog, 0.72)
            if q_pa > 4000.0:
                pitch = clamp(sched, fpa_deg - 4.0, fpa_deg + 4.0)
            else:
                pitch = sched
        else:
            pitch = 28.0
    else:
        # Upper stage closed-loop apoapsis + Hohmann apogee circularization
        if apo < target_apo * 0.98 and mem.get("circ", 0) == 0:
            # Keep climbing safely above atmosphere while building horizontal speed
            if alt < 145000.0:
                pitch = clamp(28.0 - 0.16 * (alt / 1000.0 - 65.0), 12.0, 32.0)
                if vr < 180.0:
                    pitch = max(pitch, 24.0)
            elif alt < target_apo * 0.85:
                pitch = clamp(16.0 - 0.12 * (alt / 1000.0 - 145.0), 4.0, 22.0)
                if vr < 60.0:
                    pitch = max(pitch, 14.0)
            else:
                pitch = clamp(-0.05 * vr, -4.0, 10.0)
        else:
            # True centrifugal-corrected time to apoapsis for exact Hohmann circularization
            r_m = telem.get("r_m", 6371000.0 + alt)
            g_eff = max(0.5, telem.get("local_g_ms2", 9.0) - (vt * vt) / max(1.0, r_m))
            time_to_apo = vr / g_eff
            if mem.get("circ", 0) == 0 and vr > 30.0 and time_to_apo > 32.0:
                return {
                    "throttle": 0.0,
                    "pitch_deg": 0.0,
                    "fairing_jettison": jettison,
                }
            mem["circ"] = 1
            if vr < -15.0:
                pitch = clamp(-0.15 * vr, 2.0, 18.0)
            elif apo > target_apo * 1.45 and vr > 0.0:
                pitch = clamp(-0.10 * vr - 2.0, -10.0, 0.0)
            else:
                pitch = clamp(-0.08 * vr, -6.0, 12.0)

    # Throttle control: Max-Q protection + 13g axial load protection
    throttle = 1.0
    if q_pa > 0.62 * max_q:
        q_ratio = (q_pa - 0.62 * max_q) / max(1000.0, 0.25 * max_q)
        throttle = clamp(1.0 - 0.55 * q_ratio, 0.35, 1.0)
    if max_accel > 0.1:
        g_cap_accel = 4.8 * 9.80665 if stage_idx == 0 else 6.0 * 9.80665
        if max_accel * throttle > g_cap_accel:
            throttle = clamp(g_cap_accel / max_accel, 0.32, 1.0)

    # Gentle finish near orbit insertion
    if stage_idx > 0 and peri > min_peri - 25000.0 and apo >= target_apo * 0.90:
        throttle = min(throttle, 0.55)

    return {
        "throttle": throttle,
        "active_engines": eng_n,
        "pitch_deg": clamp(pitch, -90.0, 90.0),
        "fairing_jettison": jettison,
    }
'''


BOOSTER_LANDING_GNC_SOURCE = '''import math

def step(telem, mem):
    alt = telem.get("alt_m", 0.0)
    vr = telem.get("v_radial_ms", 0.0)
    v_rel_t = telem.get("v_rel_tangential_ms", 0.0)
    v_surf = telem.get("v_surface_ms", 0.0)
    q_pa = telem.get("dyn_pressure_pa", 0.0)
    dr = telem.get("downrange_m", 0.0)
    mass_t = telem.get("mass_t", 40.0)
    fuel = telem.get("stage_fuel_t", 0.0)
    eng_n = telem.get("engine_count", 9)
    f_single_kn = telem.get("single_engine_thrust_kn", 700.0)
    local_g = telem.get("local_g_ms2", 9.80665)

    if fuel <= 0.01:
        return {"throttle": 0.0}

    # Pure retrograde pitch angle
    if v_surf > 0.5:
        retro_deg = degrees(atan2(-vr, -v_rel_t))
    else:
        retro_deg = 90.0

    # Phase 1: High-altitude entry burn to protect Max-Q (<72 kPa) and keep ASDS corridor (<680 km)
    if alt > 18000.0:
        need_entry = False
        if alt < 56000.0 and v_surf > 1250.0 and vr < 0.0:
            need_entry = True
        if q_pa > 34000.0 and v_surf > 450.0:
            need_entry = True
        if dr > 500000.0 and v_rel_t > 500.0:
            need_entry = True
        if need_entry:
            n_eng = min(3, eng_n)
            return {
                "throttle": 0.85,
                "active_engines": n_eng,
                "pitch_deg": retro_deg,
            }
        return {"throttle": 0.0, "pitch_deg": retro_deg}

    # Phase 2: Mid-altitude horizontal velocity damping if still fast
    if alt > 4500.0:
        if q_pa > 42000.0 or v_surf > 420.0:
            n_eng = min(3, eng_n)
            return {
                "throttle": 0.75,
                "active_engines": n_eng,
                "pitch_deg": retro_deg,
            }
        return {"throttle": 0.0, "pitch_deg": retro_deg}

    # Phase 3: Closed-loop terminal landing burn using 1..3 engines to beat 0.32 deep-throttle floor
    a_one = (f_single_kn * 1000.0) / max(1000.0, mass_t * 1000.0)
    a_net_1 = max(1.0, a_one - local_g)

    # Desired vertical speed profile approaching surface
    if alt > 80.0:
        v_des = -clamp(sqrt(2.0 * 0.55 * a_net_1 * max(0.0, alt - 8.0)), 4.0, 260.0)
    elif alt > 12.0:
        v_des = -clamp(1.6 + 0.14 * alt, 1.8, 14.0)
    else:
        v_des = -1.6

    # Start burn when downward speed exceeds desired profile or horizontal speed still high
    speed_err = v_des - vr  # positive when falling faster than v_des
    horiz_need = abs(v_rel_t) > 6.0 and alt < 2800.0

    if speed_err <= -2.5 and not horiz_need and alt > 150.0:
        return {"throttle": 0.0, "pitch_deg": retro_deg}

    # Required vertical acceleration (upward)
    a_req_r = local_g + clamp(1.8 * speed_err, -local_g, 45.0)
    # Required horizontal deceleration
    if alt > 40.0:
        a_req_t = clamp(-0.9 * v_rel_t, -25.0, 25.0)
    else:
        a_req_t = clamp(-1.6 * v_rel_t, -12.0, 12.0)

    a_req = hypot(a_req_r, a_req_t)
    pitch_cmd = degrees(atan2(max(0.5, a_req_r), a_req_t))

    # Choose minimal engine count so throttle sits comfortably in [0.35, 0.95]
    n_eng = 1
    if a_req > 0.92 * a_one and eng_n >= 2:
        n_eng = 2
    if a_req > 1.85 * a_one and eng_n >= 3:
        n_eng = 3

    a_avail = n_eng * a_one
    thr = a_req / max(0.1, a_avail)
    if thr < 0.24 and alt > 30.0 and speed_err < 0.0:
        return {"throttle": 0.0, "pitch_deg": 90.0}
    thr = clamp(thr, 0.32, 1.0)

    return {
        "throttle": thr,
        "active_engines": n_eng,
        "pitch_deg": clamp(pitch_cmd, -180.0, 180.0),
    }
'''


POWERED_DESCENT_GNC_SOURCE = '''import math

def step(telem, mem):
    alt = telem.get("alt_m", 0.0)
    vr = telem.get("v_radial_ms", 0.0)
    v_rel_t = telem.get("v_rel_tangential_ms", 0.0)
    v_surf = telem.get("v_surface_ms", 0.0)
    mass_t = telem.get("mass_t", 10.0)
    fuel = telem.get("stage_fuel_t", 0.0)
    eng_n = telem.get("engine_count", 1)
    f_single_kn = telem.get("single_engine_thrust_kn", 30.0)
    local_g = telem.get("local_g_ms2", 1.625)
    body_g = telem.get("body_g_ms2", local_g)
    slope = telem.get("terrain_slope_deg", 0.0)
    boulder = telem.get("boulder_hazard", 0.0)
    max_td = telem.get("max_touchdown_speed_ms", 7.5)

    # Arm micro-gravity anchor grapple below 40m
    arm_grapple = False
    if body_g < 0.05 and alt <= 40.0:
        arm_grapple = True

    # Lateral hazard divert below 800m if terrain slope or boulder hazard is unsafe
    divert = 0.0
    if alt <= 800.0 and (slope > 20.0 or boulder > 0.35):
        divert = 10.0

    if fuel <= 0.001:
        return {"throttle": 0.0, "anchor_grapple": arm_grapple, "divert_cmd_ms": divert}

    a_one = (f_single_kn * 1000.0) / max(100.0, mass_t * 1000.0)
    a_max = eng_n * a_one
    a_net = max(0.05, 0.55 * (a_max - local_g))

    # Phase 1: Kill horizontal velocity while holding safe descent rate
    if abs(v_rel_t) > 15.0 and alt > 200.0:
        v_des_r = -clamp(sqrt(2.0 * 0.45 * a_net * max(0.0, alt - 100.0)), 2.0, 120.0)
        a_req_r = local_g + clamp(1.2 * (v_des_r - vr), -local_g, 0.8 * a_max)
        a_req_t = clamp(-1.2 * v_rel_t, -0.95 * a_max, 0.95 * a_max)
    else:
        # Phase 2: Terminal vertical descent & fine horizontal nulling
        td_target = min(1.5, 0.45 * max_td)
        if alt > 50.0:
            v_des_r = -clamp(sqrt(2.0 * 0.45 * a_net * max(0.0, alt - 5.0)), td_target, 80.0)
        elif alt > 8.0:
            v_des_r = -clamp(td_target + 0.08 * alt, td_target, 8.0)
        else:
            v_des_r = -td_target
        a_req_r = local_g + clamp(1.8 * (v_des_r - vr), -local_g, a_max)
        a_req_t = clamp(-1.5 * v_rel_t, -0.5 * a_max, 0.5 * a_max)

    a_req = hypot(a_req_r, a_req_t)
    pitch_cmd = degrees(atan2(max(0.01, a_req_r), a_req_t))

    # Select engine count to stay above 0.32 throttle floor
    n_eng = 1
    while n_eng < eng_n and a_req > 0.90 * n_eng * a_one:
        n_eng += 1

    # On microgravity bodies, coast downward when already descending safely below target speed
    if body_g < 0.05 and abs(v_rel_t) < 0.4 and alt > 45.0 and vr > -5.0:
        return {
            "throttle": 0.0,
            "active_engines": 1,
            "pitch_deg": 90.0,
            "divert_cmd_ms": divert,
            "anchor_grapple": arm_grapple,
        }

    thr = a_req / max(1e-4, n_eng * a_one)
    if thr < 0.22 and vr > -1.0 and abs(v_rel_t) < 2.0:
        thr = 0.0
    else:
        thr = clamp(thr, 0.32, 1.0)

    return {
        "throttle": thr,
        "active_engines": n_eng,
        "pitch_deg": clamp(pitch_cmd, -180.0, 180.0),
        "divert_cmd_ms": divert,
        "anchor_grapple": arm_grapple,
    }
'''


REENTRY_GNC_SOURCE = '''import math

def step(telem, mem):
    alt = telem.get("alt_m", 0.0)
    vr = telem.get("v_radial_ms", 0.0)
    v_air = telem.get("v_air_ms", 0.0)
    q_dot = telem.get("heat_flux_wm2", 0.0)
    mass_t = telem.get("mass_t", 10.0)
    fuel = telem.get("stage_fuel_t", 0.0)
    chutes = telem.get("chutes_deployed", False)
    chute_max = telem.get("chute_max_mass_t", 14.0)
    mars_retro = telem.get("mars_retro_required", False)
    max_thrust_kn = telem.get("max_thrust_kn", 200.0)
    eng_n = telem.get("engine_count", 1)
    local_g = telem.get("local_g_ms2", 9.80665)

    # Lifting bank guidance: lift up (bank=0) to cap peak heat/G and maximize Mars aerobraking
    aoa_cmd = 30.0 if mars_retro else 24.0
    if vr > 0.0 and alt > 45000.0:
        bank_deg = 135.0
    elif mars_retro:
        bank_deg = 0.0
    elif q_dot > 150000.0:
        bank_deg = 0.0
        aoa_cmd = 30.0
    elif alt > 55000.0:
        bank_deg = 30.0
    else:
        bank_deg = 60.0

    # Terminal retro-propulsion when chutes cannot land vehicle safely
    need_retro = mars_retro or (mass_t > chute_max)
    throttle = 0.0
    if need_retro and fuel > 0.01 and alt < 10000.0:
        a_max = (max_thrust_kn * 1000.0) / max(500.0, mass_t * 1000.0)
        a_net = max(1.0, 0.75 * (a_max - local_g))
        stop_dist = (vr * vr) / (2.0 * a_net)
        if alt < max(1800.0, 1.35 * stop_dist + 250.0) or (alt < 4000.0 and v_air > 500.0):
            v_des = clamp(sqrt(2.0 * a_net * max(0.0, alt - 5.0)), 2.0, 350.0)
            if v_air > v_des or (alt < 120.0 and v_air > 4.5):
                a_req = local_g + clamp(1.8 * (v_air - v_des), 0.0, a_max)
                throttle = clamp(a_req / max(0.1, a_max), 0.32, 1.0)
    elif chutes and alt < 250.0 and v_air > 5.0 and fuel > 0.01:
        a_max = (max_thrust_kn * 1000.0) / max(500.0, mass_t * 1000.0)
        a_req = local_g + clamp(1.5 * (-2.5 - vr), 0.0, a_max)
        throttle = clamp(a_req / max(0.1, a_max), 0.32, 1.0)

    return {
        "aoa_cmd_deg": aoa_cmd,
        "bank_deg": bank_deg,
        "throttle": throttle,
        "active_engines": eng_n,
    }
'''


ORBITAL_DOCKING_GNC_SOURCE = '''import math

def step(telem, mem):
    x = telem.get("rel_x_m", 0.0)
    y = telem.get("rel_y_m", -100.0)
    vx = telem.get("rel_vx_ms", 0.0)
    vy = telem.get("rel_vy_ms", 0.0)
    n = telem.get("mean_motion_rad_s", 0.00113)
    a_max = telem.get("max_rcs_accel_ms2", 0.45)

    # First align onto -Y V-bar corridor (x -> 0) before final close-in
    if abs(x) > 3.0 and y > -20.0:
        y_target = -25.0
    elif abs(x) > 1.5 and y > -8.0:
        y_target = -12.0
    else:
        y_target = -0.8

    # Desired velocities (bounded, damped)
    ex = -x
    ey = y_target - y
    v_cap_x = clamp(0.12 * abs(ex), 0.08, 1.8)
    v_cap_y = clamp(0.10 * abs(ey), 0.12, 2.2)
    if abs(y) < 10.0:
        v_cap_y = min(v_cap_y, 0.32)
        v_cap_x = min(v_cap_x, 0.25)

    vx_des = clamp(0.14 * ex, -v_cap_x, v_cap_x)
    vy_des = clamp(0.12 * ey, -v_cap_y, v_cap_y)

    # Exact Clohessy-Wiltshire dynamics cancellation + PD feedback
    ax_ff = -(3.0 * n * n * x + 2.0 * n * vy)
    ay_ff = 2.0 * n * vx
    ax = ax_ff + 0.55 * (vx_des - vx)
    ay = ay_ff + 0.55 * (vy_des - vy)

    return {
        "thrust_x": clamp(ax / max(0.01, a_max), -1.0, 1.0),
        "thrust_y": clamp(ay / max(0.01, a_max), -1.0, 1.0),
    }
'''


ALL_FLIGHT_PROGRAMS: dict[str, dict[str, str]] = {
    "p0-ascent-v1": {"phase": "ascent", "source": ASCENT_GNC_SOURCE},
    "p0-booster-v1": {"phase": "booster_landing", "source": BOOSTER_LANDING_GNC_SOURCE},
    "p0-descent-v1": {"phase": "powered_descent", "source": POWERED_DESCENT_GNC_SOURCE},
    "p0-reentry-v1": {"phase": "atmospheric_reentry", "source": REENTRY_GNC_SOURCE},
    "p0-docking-v1": {"phase": "orbital_docking", "source": ORBITAL_DOCKING_GNC_SOURCE},
}
