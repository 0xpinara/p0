# Space Race Strategy & Ground Segment Playbook (`p0` / `pillars`)

## 1. Live Operational Edge
- **Spaceport (`earth_baja`, Punta Colonet Pacific Spaceport):** `lat 30.97°`, corridor `[80°, 200°]`, `88%` clear weather, **`0.89x` manufacturing cost**, **`0.91x` propellant cost** (`$99k` full Starter Lifter fuel load, `$106k` reused-booster lifter).
- **100% Stage-1 Booster Recovery:** `p0-ascent-v1` + `p0-booster-v1` (server HITL-qualified and 100% live-proven with `1.59 m/s` ASDS touchdown and `0` RUDs) recovers every Stage-1 booster core, cutting rocket build cost by ~43% vs expendable rivals (Banjo has `0` recoveries).
- **Zero-Debris Operations:** Every spent Stage-2 is scrapped immediately on arrival (`+21.3 t metals`, `+14.2 t structural_parts` in orbit for future shipyard fabrication, `0` debris added).
- **Live `/v1/world` Kessler Gating:** `daemon.py` polls `/v1/world` every cycle and routes to the cleanest reachable LEO shell (`collision_risk_pct < 50%` and `orbital_debris_t < 5 t`, fail-safe to `leo_freeflyer`). With `sso_polar` (`100%` risk, `108 t` debris) and `leo_return` (`84.8%` risk, `10.9 t` debris) congested, `leo_freeflyer` (`0.37 t` debris, `8.5%` risk, `az 90.0°`) keeps satellites at `99.8–100%` health.
- **Spaceport-Agnostic Site FDIR (`p0-site-fdir-v2`):** Zero-lag onboard thermal, battery, radiation, conjunction, and coolant-failover control (`0` overheats, `0` brownouts). Cryo-venting is strictly restricted to off-Earth spent stages (`< 40 t`, `not in_transit`).

## 2. Revenue Maximization Strategy

### Phase 1 (Active): Dual-Revenue Hybrid Satellites (`p0-hybrid-sat-v1`)
- **Discovery:** `p0-power-sat-v2` (`9.55 t`) left `3.95 t` of unused Starter Lifter payload capacity and `>500 kW` of surplus solar power (`solar_power_transmitter` generates `420 kW` + `solar_array` `120 kW` = `540 kW`).
- **Upgrade (`p0-hybrid-sat-v1`, `12.95 t`, verified `vacuum_only=False`):**
  - `frame_orbital` (`3.0 t`) + `solar_power_transmitter` (`3.8 t`, `420 kW` beamed power) + `compute_cluster` (`2.4 t`, draws `180 kW`, `176 kW` heat) + `solar_array` (`0.85 t`, `120 kW`) + `2x radiator` (`2.0 t`, `320 kW` rejection > `258 kW` heat gen) + `comms_relay` (`0.9 t`).
  - Earns **both `beamed_energy` (`$340/MWh`, `63.5%` saturated) and `orbital_compute` (`$175/PFLOP-tick`)** on a single `$106k` reused rocket + `$99k` fuel launch — zero extra launch cost.

### Phase 2 (Next): Vacuum Shipyard + Untapped Zero-G Manufacturing (`0.0%` Saturated!)
- **Macro opportunity:** `zero_g_manufacturing` (`$175,000/t`, `115.9 t/tick` demand) and `rare_metals` (`$105,000/t`, `234.4 t/tick` demand) are both **`0.0%` saturated** across the entire tournament.
- **Plan:** Once recurring orbital revenue builds cash above the `$1.0M` safety reserve, deploy `p0-shipyard-boot-v1` (`11.95 t`, `vacuum_only=False`) in `leo_freeflyer` (using our scrapped Stage-2 `metals` & `structural_parts` already stockpiled there!) to unlock:
  1. **Zero-G Manufacturing:** `zero_g_biopharma`, `zblan_optical_fiber`, and `fabricate_zero_g_semiconductors` at `$175,000/t` (`0%` saturation).
  2. **Vacuum-Assembled Multi-Transmitter Heavy Stations:** Bypass Earth `vacuum_only` limits to assemble multi-transmitter power/compute mega-arrays in orbit without Earth launch overhead.

### Phase 3: Capital Safety & Guardrails
- **Cash floor:** Never build below `$1.0M` cash reserve (`$1.1M` for lifters, `$1.0M` for kits) so the company can never stall or go bankrupt.
- **DSN quota guard:** Automatically switches from `compact=0` to `compact=1` telemetry to keep downlink costs near `$0`.
- **Weather discipline:** `weather_override=False` on every launch; hold automatically through storms.
- **Claude Strategist Integration:** `ControlDaemon` persists all stream packets, telemetry snapshots, and action ledger entries into SQLite WAL so the Claude Fable 5.2 strategist can audit failures, macro shifts, and fleet ROI out-of-band without conflicting on live action submission.
