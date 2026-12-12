"""Comprehensive local physics twin & Monte Carlo verification for all GNC and Site FDIR programs."""

from __future__ import annotations

import pytest

from p0.flight_software import (
    ALL_FLIGHT_PROGRAMS,
    ASCENT_GNC_SOURCE,
    BOOSTER_LANDING_GNC_SOURCE,
    ORBITAL_DOCKING_GNC_SOURCE,
    POWERED_DESCENT_GNC_SOURCE,
    REENTRY_GNC_SOURCE,
)
from p0.physics_twin import (
    STARTER_LIFTER_MK1,
    simulate_ascent,
    simulate_atmospheric_reentry,
    simulate_booster_landing,
    simulate_orbital_docking,
    simulate_powered_descent,
    simulate_site_autonomy,
)
from p0.site_autonomy import ALL_SITE_PROGRAMS, SITE_FDIR_SOURCE
from p0.vm_validator import validate_vm_source


def test_all_programs_pass_vm_subset_validation():
    for name, spec in ALL_FLIGHT_PROGRAMS.items():
        res = validate_vm_source(spec["source"], entry_point="step")
        assert res.ok, f"{name} failed VM validation: {res.errors}"
    for name, src in ALL_SITE_PROGRAMS.items():
        res = validate_vm_source(src, entry_point="step_site")
        assert res.ok, f"{name} failed VM validation: {res.errors}"


@pytest.mark.parametrize("az_deg", [51.0, 90.0, 189.5])
def test_starter_lifter_ascent_and_chained_booster_from_azores(az_deg: float):
    res = simulate_ascent(
        STARTER_LIFTER_MK1,
        ASCENT_GNC_SOURCE,
        body_id="earth",
        lat_deg=36.997,
        elevation_m=94.0,
        launch_azimuth_deg=az_deg,
        wind_shear_ms=7.0,
        payload_mass_t=13.5,
        booster_source=BOOSTER_LANDING_GNC_SOURCE,
    )
    assert res.ok, f"Ascent az={az_deg} failed: {res.outcome} ({res.reason})"
    assert res.final_periapsis_m >= 145_000.0
    assert res.final_ecc < 0.22
    assert res.max_q_pa < 54_000.0
    assert res.max_g_load < 13.0
    assert res.booster_result is not None
    assert res.booster_result.ok, (
        f"Chained booster az={az_deg} failed: {res.booster_result.outcome} "
        f"({res.booster_result.reason}) td={res.booster_result.touchdown_speed_ms:.2f}"
    )
    assert res.booster_result.touchdown_speed_ms <= 3.5


def test_ascent_and_booster_monte_carlo_25_seeds_with_wind_shear():
    for seed in range(1, 26):
        wind = 7.0 + (seed % 5) * 4.0  # up to 23 m/s wind shear
        res = simulate_ascent(
            STARTER_LIFTER_MK1,
            ASCENT_GNC_SOURCE,
            body_id="earth",
            lat_deg=36.997,
            elevation_m=94.0,
            launch_azimuth_deg=51.0 if seed % 2 == 0 else 189.5,
            wind_shear_ms=wind,
            payload_mass_t=13.5,
            dispersion_seed=seed,
            booster_source=BOOSTER_LANDING_GNC_SOURCE,
        )
        assert res.ok, f"Seed {seed} wind={wind} ascent failed: {res.outcome} ({res.reason})"
        assert res.booster_result is not None and res.booster_result.ok, (
            f"Seed {seed} booster failed: {res.booster_result}"
        )


def test_standalone_booster_landing_test_stand_initial_conditions():
    for seed in [None, 1, 7, 13, 42]:
        res = simulate_booster_landing(
            STARTER_LIFTER_MK1,
            BOOSTER_LANDING_GNC_SOURCE,
            body_id="earth",
            lat_deg=36.997,
            elevation_m=94.0,
            launch_azimuth_deg=90.0,
            dispersion_seed=seed,
        )
        assert res.ok, f"Standalone booster seed={seed} failed: {res.outcome} ({res.reason})"
        assert res.touchdown_speed_ms <= 3.5


def test_powered_descent_moon_steep_slope_and_microg_phobos():
    moon_res = simulate_powered_descent(
        POWERED_DESCENT_GNC_SOURCE,
        body_id="moon",
        terrain_slope_deg=32.0,  # steeper than 28 deg -> requires hazard divert!
        boulder_hazard=0.45,
    )
    assert moon_res.ok, f"Moon descent failed: {moon_res.outcome} ({moon_res.reason})"
    assert moon_res.touchdown_speed_ms <= 7.5
    assert moon_res.metrics["final_slope_deg"] <= 28.0

    phobos_res = simulate_powered_descent(
        POWERED_DESCENT_GNC_SOURCE,
        body_id="phobos",
        dry_mass_t=4.0,
        fuel_t=2.0,
        thrust_kn=4.0,
        engine_count=2,
        start_alt_m=1500.0,
        start_vr_ms=-2.0,
        start_vt_rel_ms=3.5,
        terrain_slope_deg=10.0,
    )
    assert phobos_res.ok, f"Phobos micro-g descent failed: {phobos_res.outcome} ({phobos_res.reason})"


def test_atmospheric_reentry_earth_and_mars():
    earth_res = simulate_atmospheric_reentry(REENTRY_GNC_SOURCE, body_id="earth", dry_mass_t=10.0, fuel_t=2.5)
    assert earth_res.ok, f"Earth reentry failed: {earth_res.outcome} ({earth_res.reason})"
    assert earth_res.touchdown_speed_ms <= 8.0

    mars_res = simulate_atmospheric_reentry(
        REENTRY_GNC_SOURCE, body_id="mars", dry_mass_t=8.0, fuel_t=12.0, thrust_kn=450.0
    )
    assert mars_res.ok, f"Mars reentry failed: {mars_res.outcome} ({mars_res.reason})"
    assert mars_res.touchdown_speed_ms <= 8.0


@pytest.mark.parametrize("x0,y0,vx0,vy0", [(35.0, -180.0, 0.25, 0.15), (-45.0, -140.0, -0.3, 0.2), (10.0, -60.0, 0.1, -0.1)])
def test_orbital_docking_cw_hill_frame(x0: float, y0: float, vx0: float, vy0: float):
    res = simulate_orbital_docking(ORBITAL_DOCKING_GNC_SOURCE, x0_m=x0, y0_m=y0, vx0_ms=vx0, vy0_ms=vy0)
    assert res.ok, f"Docking ({x0},{y0}) failed: {res.outcome} ({res.reason})"
    assert res.metrics["range_m"] <= 2.2
    assert res.metrics["speed_ms"] <= 0.45
    assert res.metrics["cone_angle_deg"] <= 18.0


@pytest.mark.parametrize(
    "scenario",
    [
        "lunar_night",
        "cme_storm",
        "cryo_boiloff",
        "silica_glaze",
        "high_heat",
        "kessler_debris",
        "orbital_conjunction",
        "spent_stage_cryo",
    ],
)
def test_site_autonomy_fdir_all_scenarios(scenario: str):
    res = simulate_site_autonomy(SITE_FDIR_SOURCE, scenario=scenario, ticks=72, seed=42)
    assert res.ok, f"Site scenario '{scenario}' failed: {res}"
    assert res.vm_errors == 0
    assert res.overheat_ticks == 0
    assert res.freeze_ticks == 0
    assert res.final_health > 0.70
