"""Tests for Python-subset VM validator and local RK4 physics twin primitives."""

from __future__ import annotations

import math

import pytest

from p0.physics_twin import BODIES, STARTER_LIFTER_MK1, _atmosphere, _kepler_apsides, _nozzle_perf
from p0.vm_validator import compile_vm_program, validate_vm_source


def test_vm_validator_rejects_forbidden_constructs():
    bad_scripts = [
        "def step(telem, mem):\n    if mem.get('x') is None:\n        return {}\n    return {}",
        "def step(telem, mem):\n    f = lambda x: x + 1\n    return {}",
        "def step(telem, mem):\n    try:\n        return {}\n    except Exception:\n        return {}",
        "import os\ndef step(telem, mem):\n    return {}",
        "def step(telem, mem):\n    x = 10\n    x //= 2\n    return {}",
        "def wrong_name(telem, mem):\n    return {}",
    ]
    for src in bad_scripts:
        res = validate_vm_source(src, entry_point="step")
        assert not res.ok, f"Expected failure for: {src}"


def test_vm_validator_accepts_valid_script_and_executes():
    src = """
import math
def step(telem, mem):
    if mem.get("init") == None:
        mem["init"] = 1
    x = clamp(telem.get("alt_m", 0.0) / 1000.0, 0.0, 100.0)
    return {"throttle": 1.0, "pitch_deg": 90.0 - 0.5 * x}
"""
    res = validate_vm_source(src, entry_point="step")
    assert res.ok, res.errors
    fn = compile_vm_program(src, entry_point="step")
    mem = {}
    out = fn({"alt_m": 20_000.0}, mem)
    assert out["throttle"] == 1.0
    assert math.isclose(out["pitch_deg"], 80.0)
    assert mem["init"] == 1


def test_physics_twin_matches_skill_md_constants():
    earth = BODIES["earth"]
    assert math.isclose(earth.v_circ, 7772.5, rel_tol=2e-3)
    rho0, p0, t0, a0 = _atmosphere(earth, 0.0, 0.0, 1.0)
    assert math.isclose(rho0, 1.225, rel_tol=1e-4)
    assert math.isclose(p0, 101_325.0, rel_tol=1e-4)
    assert math.isclose(t0, 288.0, rel_tol=1e-4)
    assert math.isclose(a0, math.sqrt(401.8 * 288.0), rel_tol=1e-4)

    # Check Starter Lifter Mk-I nozzle performance in vacuum vs sea level
    s1 = STARTER_LIFTER_MK1.stages[0]
    f_vac, isp_vac, _ = _nozzle_perf(s1, 0.0, 1.0)
    f_sl, isp_sl, _ = _nozzle_perf(s1, 101_325.0, 1.0)
    assert math.isclose(f_vac, 8_010_000.0, rel_tol=1e-4)
    assert math.isclose(isp_vac, 356.5578, rel_tol=1e-3)
    assert f_sl < f_vac and isp_sl < isp_vac

    # Circular orbit apsides check
    r_orb = earth.radius_m + 220_000.0
    apo, peri, ecc = _kepler_apsides(r_orb, 0.0, earth.v_circ, earth)
    assert abs(apo - 220_000.0) < 10.0
    assert abs(peri - 220_000.0) < 10.0
    assert ecc < 1e-6
