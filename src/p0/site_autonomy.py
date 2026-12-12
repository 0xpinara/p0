"""Production zero-lag Edge Site Autonomy step_site(telem, mem) FDIR controller."""

from __future__ import annotations

SITE_FDIR_SOURCE = '''import math

def step_site(telem, mem):
    bus_t = telem.get("bus_temp_k", 295.0)
    solar_flux = telem.get("solar_flux", 1.0)
    solar_gen = telem.get("solar_gen_kw", 0.0)
    nuc_gen = telem.get("nuclear_gen_kw", 0.0)
    base_draw = telem.get("full_duty_draw_kw", telem.get("base_draw_kw", 10.0))
    heat_gen = telem.get("heat_gen_kw", 10.0)
    heat_rej = telem.get("heat_reject_kw", 20.0)
    batt_pct = telem.get("battery_pct", 80.0)
    loop_a = telem.get("loop_a_kpa", 250.0)
    loop_b = telem.get("loop_b_kpa", 250.0)
    lox_u = telem.get("lox_ullage_kpa", 110.0)
    lh2_u = telem.get("lh2_ullage_kpa", 110.0)
    lch4_u = telem.get("lch4_ullage_kpa", 110.0)
    f_lox = telem.get("fuel_lox_t", 0.0)
    f_lh2 = telem.get("fuel_lh2_t", 0.0)
    f_lch4 = telem.get("fuel_lch4_t", 0.0)
    glaze = telem.get("auger_glaze_mm", 0.0)
    bit_t = telem.get("drill_bit_temp_k", 293.0)
    dust = telem.get("solar_dust_coat", 0.0)
    seu = telem.get("edac_seu_count", 0)
    sel = telem.get("sel_latched", False)
    health = telem.get("health", 1.0)
    flare = telem.get("flare_active", False)
    cme_eta = telem.get("cme_eta_ticks", 99)
    conj = telem.get("in_conjunction", False)
    risk = telem.get("collision_risk_pct", 0.0)

    cmd = {}

    # 1. Avionics radiation FDIR: clear SEL latch immediately & scrub SEUs
    if sel:
        cmd["avionics_power_cycle"] = True
    if seu > 0 or flare:
        cmd["edac_scrub"] = True

    # 2. Orbital conjunction / Kessler debris avoidance
    if conj or risk > 1.0:
        cmd["evade_conjunction"] = True

    # 3. Coolant loop pinhole failover
    if loop_a < 130.0 and loop_b >= 130.0:
        cmd["coolant_loop"] = 2
    elif loop_b < 130.0 and loop_a >= 130.0:
        cmd["coolant_loop"] = 1
    elif bus_t > 335.0 and loop_a >= 130.0 and loop_b >= 130.0:
        cmd["coolant_loop"] = 3
    else:
        cmd["coolant_loop"] = 1

    # 4. Duty cycle: thermal throttle, CME safe mode, and lunar-night battery conservation
    duty = 1.0
    if bus_t > 365.0:
        duty = 0.0
    elif bus_t > 335.0:
        duty = clamp(1.0 - (bus_t - 335.0) / 35.0, 0.15, 1.0)

    if flare or cme_eta <= 1:
        duty = min(duty, 0.25)

    total_gen = solar_gen + nuc_gen
    if solar_flux < 0.05 and nuc_gen < base_draw:
        # Night / eclipse survival mode
        if batt_pct < 35.0:
            duty = 0.0
        elif batt_pct < 65.0:
            duty = min(duty, 0.20)
        else:
            duty = min(duty, 0.35)
    elif batt_pct < 25.0 and total_gen < base_draw:
        duty = min(duty, 0.20)

    # 5. Freeze protection heater
    heater_kw = 0.0
    if bus_t < 240.0:
        heater_kw = clamp((248.0 - bus_t) * 1.4, 2.0, 30.0)
        if batt_pct < 15.0:
            heater_kw = min(heater_kw, 8.0)

    # 6. Cryogenics: NEVER exceed radiator margin (1 kW cryo adds 1.15 kW heat!)
    # Only vent small residual cryo (<40t) on off-Earth spent stages (never in transit or on Earth pads!)
    node_id = telem.get("node_id", "")
    in_transit = telem.get("in_transit", False)
    total_cryo = f_lox + f_lh2 + f_lch4
    is_orbital_spent = (
        (not in_transit)
        and (total_cryo > 0.01)
        and (total_cryo < 40.0)
        and (heat_rej <= 25.0)
        and (node_id == "leo_return" or node_id == "sso_polar" or node_id == "leo_freeflyer" or node_id == "leo_equatorial" or node_id == "meo_ring" or node_id == "geo_ring" or node_id == "llo_depot" or node_id == "low_mars_orbit" or node_id == "")
    )
    cryo_kw = 0.0
    vent = {}
    if is_orbital_spent:
        if f_lox > 0.01:
            vent["lox"] = f_lox
        if f_lh2 > 0.01:
            vent["lh2"] = f_lh2
        if f_lch4 > 0.01:
            vent["lch4"] = f_lch4
    elif lox_u > 190.0 or lh2_u > 190.0 or lch4_u > 190.0:
        rad_margin = max(0.0, heat_rej - heat_gen * duty - 12.0)
        max_safe_cryo = rad_margin / 1.15
        pwr_margin = max(0.0, total_gen - base_draw * duty - heater_kw + (20.0 if batt_pct > 55.0 else 0.0))
        want_cryo = 35.0 if max(lox_u, lh2_u, lch4_u) > 230.0 else 18.0
        cryo_kw = clamp(min(want_cryo, max_safe_cryo, pwr_margin), 0.0, 80.0)

    # 7. Surface drilling / silica glaze / solar dust mitigation
    bakeout_kw = 0.0
    eds_kw = 0.0
    drill_rpm = 0.0
    if glaze > 1.2:
        bakeout_kw = 18.0 if batt_pct > 30.0 else 6.0
        drill_rpm = -40.0
        duty = min(duty, 0.5)
    elif bit_t > 380.0:
        drill_rpm = -20.0
        duty = min(duty, 0.4)
    if dust > 0.12 and batt_pct > 30.0:
        eds_kw = 8.0

    # 8. Auto-repair when damaged and power healthy
    auto_rep = health < 0.96 and batt_pct > 30.0 and bus_t < 350.0

    cmd["duty_cycle"] = duty
    cmd["enabled"] = duty > 0.01
    cmd["heater_kw"] = heater_kw
    cmd["cryocooler_kw"] = cryo_kw
    cmd["auto_repair"] = auto_rep
    if bakeout_kw > 0.0:
        cmd["bakeout_kw"] = bakeout_kw
    if eds_kw > 0.0:
        cmd["eds_dust_sweep_kw"] = eds_kw
    if drill_rpm != 0.0:
        cmd["drill_rpm"] = drill_rpm
    if len(vent) > 0:
        cmd["vent"] = vent
    return cmd
'''

ALL_SITE_PROGRAMS: dict[str, str] = {
    "p0-site-fdir-v2": SITE_FDIR_SOURCE,
}
