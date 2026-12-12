"""Tests for J2000 astrodynamics, Azores azimuth corridor, Lambert solver, and Friis passes."""

from __future__ import annotations

import math

from p0.astro import (
    EARTH_SHELLS,
    MU_EARTH,
    MU_SUN,
    kepler_state_km,
    oberth_dv_ms,
    predict_ground_pass,
    solve_best_azimuth,
    solve_lambert_km,
    stoichiometric_propellant_split,
    tsiolkovsky_dv_ms,
    tsiolkovsky_prop_t,
)


def test_azores_direct_insertion_into_leo_return_and_sso_polar():
    # earth_azores: lat=36.997, corridor=[10.0, 195.0]
    sol_leo = solve_best_azimuth(36.997, 10.0, 195.0, EARTH_SHELLS["leo_return"].inc_deg)
    assert 10.0 <= sol_leo.azimuth_deg <= 195.0
    assert sol_leo.dv_plane_ms < 1.0  # exact zero plane change!
    assert abs(sol_leo.achieved_inc_deg - 51.64) < 0.05

    sol_sso = solve_best_azimuth(36.997, 10.0, 195.0, EARTH_SHELLS["sso_polar"].inc_deg)
    assert 10.0 <= sol_sso.azimuth_deg <= 195.0
    assert sol_sso.dv_plane_ms < 1.0  # Azores max_azimuth=195 reaches 97.6 deg SSO directly!
    assert abs(sol_sso.achieved_inc_deg - 97.6) < 0.05

    sol_meo = solve_best_azimuth(36.997, 10.0, 195.0, EARTH_SHELLS["meo_ring"].inc_deg)
    assert sol_meo.dv_plane_ms < 1.0


def test_stoichiometry_and_tsiolkovsky_roundtrip():
    split = stoichiometric_propellant_split("methalox", 410.0)
    assert math.isclose(split["lox"], 319.8, rel_tol=1e-6)
    assert math.isclose(split["lch4"], 90.2, rel_tol=1e-6)

    dv = tsiolkovsky_dv_ms(100.0, 40.0, 380.0)
    prop = tsiolkovsky_prop_t(100.0, dv, 380.0)
    assert math.isclose(prop, 60.0, rel_tol=1e-6)

    dv_ob = oberth_dv_ms(3000.0, 6778.0, MU_EARTH)
    assert 3500.0 < dv_ob < 3900.0


def test_kepler_and_lambert_circular_hohmann_transfer():
    # Circular LEO (r=6778 km) to circular GEO (r=42164 km) half-period Hohmann check
    r1 = (6778.0, 0.0, 0.0)
    r2 = (-42164.0, 100.0, 0.0)  # slight offset from 180 deg to avoid collinear singularity
    a_tx = 0.5 * (6778.0 + 42164.0)
    tof_hohmann = math.pi * math.sqrt((a_tx ** 3) / MU_EARTH)
    v1, v2 = solve_lambert_km(r1, r2, tof_hohmann, MU_EARTH, prograde=True)
    v1_mag = math.hypot(*v1)
    v_circ_leo = math.sqrt(MU_EARTH / 6778.0)
    dv1_km_s = abs(v1_mag - v_circ_leo)
    # Standard LEO->GEO first burn is ~2.42 km/s
    assert 2.35 < dv1_km_s < 2.50

    pos, vel = kepler_state_km(
        a_km=6778.0,
        e=0.0,
        inc_deg=0.0,
        lon_asc_node_deg=0.0,
        arg_periapsis_deg=0.0,
        mean_anomaly_0_deg=0.0,
        period_hours=1.544,
        t_hours=0.0,
        mu_km3_s2=MU_EARTH,
    )
    assert math.isclose(pos[0], 6778.0, rel_tol=1e-6)
    assert math.isclose(math.hypot(*vel), v_circ_leo, rel_tol=1e-4)


def test_ground_pass_and_friis_bandwidth():
    in_cone, bw, lag = predict_ground_pass(-25.171, 0.0, tick=0, dish_mbps=150.0, r_au=0.00257)
    assert in_cone is True
    assert bw == 500_000.0
    assert lag == 1  # ceil(2 * 1.28s / 31104s) = 1
