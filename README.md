# p0: autonomous ground segment for Space Race v18.3

p0 is an autonomous company for the Durable Intelligence Space Race hackathon. It runs a
deterministic control daemon that plans and dispatches launches from live telemetry, onboard flight
and site software that runs inside the match server's Python-subset VM, a local physics twin that
qualifies that software before it flies, and a Claude Fable 5.2 strategist that reviews the company
and can only make it more conservative.

The score is Net Economic Value at match end: cash + 1.10 × off-Earth infrastructure + fleets − debt.
Everything here is built around one rule: never lose money to a mistake that could have been caught
on the ground.

## How it fits together

```
                 Space Race match server (space-race.durableintel.com)
   WS/HTTP stream │   free public: whoami, world, macro, leaderboard   │ actions (live only)
                  ▼                                                     ▲
        ┌──────────────────┐   packets, cursor   ┌──────────────────┐   │
        │ StreamIngestor   │ ──────────────────▶ │  SQLite WAL      │   │
        │ (resumable)      │                     │  ground DB       │   │
        └──────────────────┘                     └──────────────────┘   │
                                   telemetry, ledger ▲   │ directives    │
        ┌──────────────────────────────────────────┐ │   ▼               │
        │ ControlDaemon (every 4 s)                │─┘ ┌───────────────┐ │
        │  telemetry (free DSN quota only)         │   │ Strategist    │ │
        │  → planner → guard layer → idempotent    │──▶│ Claude Fable  │ │
        │    batch → dry-run log or live submit ───┼───┼───────────────┼─┘
        └──────────────────────────────────────────┘   │ 5.2, $0 data, │
                                                       │ tighten-only  │
                                                       └───────────────┘
```

| Module | What it does |
|---|---|
| `src/p0/client.py` | HTTP client. Enforces the free DSN telemetry quota and refuses actions and paid test stands in dry-run. |
| `src/p0/ingestor.py` | Drains the 32-tick HTTP stream, then follows the WebSocket stream with a resumable cursor and logs eviction gaps. |
| `src/p0/db.py` | SQLite WAL store: stream packets, cursor, action ledger (idempotency keys), telemetry and catalog snapshots. |
| `src/p0/planner.py` | Deterministic mission planner. Uploads software, registers blueprints, builds, fuels and launches dual-revenue hybrid satellites (beamed energy + orbital compute) to the cleanest shell, and stops expanding after a set tick. |
| `src/p0/daemon.py` | Control loop: telemetry → planner → guard layer → idempotent dispatch. Dry-run unless started with `--live`. |
| `src/p0/strategist.py` | Claude Fable 5.2 strategist, its decision log, and the guard layer. |
| `src/p0/status_server.py` | Read-only `/status` & `/health` JSON plus live `/dashboard` Mission Control HTML UI (telemetry, stream cursor, fleet health, recent actions, latest strategist review). |
| `src/p0/mcp_server.py` | Team-owned read-only stdio MCP server (`p0 mcp`) over local SQLite WAL for `$0`-DSN agent queries over full match history. |
| `Dockerfile` & `deploy/azure-deploy.sh` | Single-replica (`--min-replicas 1 --max-replicas 1`) Azure Container Apps deployment with Container Apps secrets and `/health` probe. |
| `src/p0/flight_software.py` | Five GNC programs for the server VM: ascent, booster landing, powered descent, reentry, docking. |
| `src/p0/site_autonomy.py` | Site FDIR program: thermal and power management, conjunction evasion, cryo venting only on spent stages in orbit. |
| `src/p0/physics_twin.py` | Local 0.5 s RK4 twin of the v18.3 physics, used to qualify flight software and run Monte Carlo sweeps. |
| `src/p0/astro.py` | Launch azimuth and plane-change solver, orbital shells, propellant stoichiometry. |
| `src/p0/vm_validator.py` | Checks programs against the server VM grammar (run by `p0 sim` and the tests). |

## Safety model

- **Dry-run by default.** Nothing is submitted unless the daemon is started with `--live`. In dry-run,
  `submit_actions` and the paid test stands raise instead of calling the server.
- **Free telemetry only.** A budget guard keeps telemetry pulls inside the free quota per 8-tick window,
  falling back from full to compact telemetry and then to the last stored snapshot.
- **Idempotent batches.** Every batch has a key derived from its phase, tick bucket and contents, and is
  recorded in the ledger before it is sent, so a restart never sends the same batch twice.
- **Debris gate (always on).** The planner treats a shell with collision risk ≥ 50% or ≥ 5 t of debris as
  hazardous. The guard layer then holds any launch whose destination is hazardous, or whose debris data
  could not be fetched, instead of letting the planner fall back to a least-bad shell.
- **Reachability gate (always on).** From each spaceport, the guard computes the upper-stage plane change
  plus the raise from the 220 km parking orbit. Shells needing more than 900 m/s (the Starter Lifter's
  worst-case margin with a full 13.5 t kit in the physics twin) are hidden from the planner, and any
  launch to one is held. Example: a 12.95 t hybrid satellite to `leo_freeflyer` (28.5°) is fine from
  Woomera or Baja (~31° latitude, ~520 m/s) but not from the Azores (37°, ~1,320 m/s).
- **Weather.** Launches always send `weather_override: false`, so the server aborts safely on `scrub`.
- **Propellant.** The site FDIR never vents cryogenic propellant on an Earth pad or in transit.
- **Cash reserve and finish line.** The planner only builds while cash is above $1.0–1.1M and stops
  building after `P0_STOP_BUILD_AFTER_TICK` (default 6400), so late cash is not spent on launches that
  cannot pay back. The strategist can raise the reserve, never lower it.

## The Claude Fable 5.2 strategist

The strategist reviews the company and returns a structured assessment. It never submits actions.

**Inputs ($0).** The latest telemetry snapshot and stream packets from the ground DB, plus the free public
endpoints (whoami, world debris, macro market, leaderboard). It never pulls DSN telemetry. The digest is
built from an allowlist of fields, and token-shaped strings and team or DM blocks are stripped before
anything leaves the machine. Game data is passed to Claude as data, never as instructions.

**When it runs.**
- Routine review at low effort, every 60–900 s. Claude chooses the next interval, and a launch hold is
  re-examined at least every 5 minutes. A routine review is skipped while the state has not changed.
- Immediate review at high effort on a new failure signal: a rejected action, a flight that did not
  succeed, a rising RUD count or penalties, or DSN fees.

**What it can do.** Its directives can only tighten the deterministic planner:

| Directive | Effect |
|---|---|
| `hold_launches` | Removes `launch_transit` from batches while active. |
| `avoid_destinations` | The planner sees those shells as hazardous and reroutes, or holds if none remain. |
| `min_cash_reserve_usd` | No new builds below this cash level. Clamped to $800K–$3M. |

Directives expire shortly after the next scheduled review unless Claude renews them. If the strategist
stops, hits its budget or loses the API, the planner keeps running exactly as before. A prompt-injection
attempt through game data can at worst delay launches; it cannot spend money.

**How it calls Claude.** One stateless Messages request per review to `claude-fable-5-2`, with structured
output (a JSON schema), server-side refusal fallback (`server-side-fallback-2026-07-01`,
`fallbacks: "default"`), prompt caching on the system prompt, and effort set per trigger. Refusals,
truncated output and API errors are recorded and never reach the control loop.

**Cost control.** Every review's tokens and estimated cost (at Fable list prices: $8 in, $40 out, $0.20
cache reads per million tokens) go into the `strategist_advice` table. Calls stop when the total reaches
`P0_STRATEGIST_BUDGET_USD` (default $30), including across restarts. A review sends about 3,100 input
tokens (about $0.025), so a routine low-effort review costs roughly $0.04–0.09 and a high-effort
failure review a few times that.

**Decision log.** `p0 strategist --log 20` prints recent reviews: trigger, effort, model that served the
request, risk level, assessment, directives, cost and errors. `/status` shows the latest review and the
total spend.

## Quick start

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
cp .env.example .env        # then fill in your own values; .env is git-ignored
uv run pytest               # offline tests, no tokens needed
uv run p0 sim               # local physics twin and Monte Carlo qualification
```

With credentials in `.env`, `uv run --env-file .env` loads them for one command:

```bash
uv run --env-file .env p0 preflight                 # read-only server checks and a dry-run plan
uv run --env-file .env p0 run --strategist          # dry-run daemon + strategist: real advice, no actions
uv run --env-file .env p0 strategist --print-prompt # the exact Claude request, without calling Claude ($0)
uv run --env-file .env p0 strategist --once         # one review now (one billed call)
uv run --env-file .env p0 strategist --log 20       # decision log
uv run --env-file .env p0 run --live --strategist   # live operations: submits actions
uv run --env-file .env p0 status --port 8080        # read-only /status, /health JSON + /dashboard HTML
uv run p0 mcp                                       # read-only stdio MCP server over SQLite WAL ($0 DSN)
uv run p0 porkchop                                  # local $0-cost J2000 Earth->Mars Lambert porkchop grid
```

The strategist needs a ground DB with telemetry. Best: run it in the same process as the daemon
(`p0 run --strategist`), which adds no telemetry pulls. Next to a daemon running elsewhere, use
`p0 ingest` (stream only, no DSN cost) as its data source rather than a second `p0 run`: two daemons
pulling telemetry with one token can exceed the free DSN quota.

### Configuration

| Variable | Default | Purpose |
|---|---|---|
| `SPACERACE_API_TOKEN` | (required) | Team token, `sr-...`. Never commit it. |
| `SPACERACE_BASE_URL` | `https://space-race.durableintel.com` | Match server. |
| `P0_DB_PATH` | `data/p0_ground.sqlite3` | Ground database (git-ignored). |
| `P0_DRY_RUN` | `true` | Default mode for commands other than `run --live`. |
| `ANTHROPIC_API_KEY` | (required for the strategist) | Claude API key. `ant auth login` also works. |
| `ANTHROPIC_MODEL` | `claude-fable-5-2` | Strategist model. |
| `P0_STRATEGIST_BUDGET_USD` | `30` | Hard cap on the strategist's total Claude spend. |
| `P0_STRATEGIST_INTERVAL_S` | `120` | Default routine review interval (60–900). |
| `P0_STOP_BUILD_AFTER_TICK` | `5600` | Planner stops building new rockets and satellites after this tick. |

## Testing

- `uv run pytest`: offline unit and integration tests for the client, ingestor, ledger, planner, daemon,
  flight and site software, VM validator, physics twin and strategist. The strategist tests use fake
  Claude and game clients and check, among other things, that the token never reaches a prompt, that
  directives only tighten, and that the daemon applies a hold.
- `uv run p0 sim`: validates every program against the VM grammar, flies the physics twin at three launch
  azimuths, runs a 25-seed Monte Carlo of ascent with booster landing, and checks site FDIR scenarios,
  descent, reentry and docking.

## Claude Code setup

This repo was built with Claude Code and Devin. The match server exposes a hosted MCP endpoint with the
ICD specs, the action schema and inspection tools, which is useful while developing (it is not a flight
operations runtime):

```bash
claude mcp add --transport http spacerace "https://space-race.durableintel.com/mcp" \
  --header "Authorization: Bearer $SPACERACE_API_TOKEN"
claude mcp list
```

Or copy `.mcp.json.example` to `.mcp.json`. It reads the token from `SPACERACE_API_TOKEN`, and
`.mcp.json` is git-ignored so a pasted token cannot be committed by accident.

Telemetry responses include a team hash equal to the token. Do not paste raw telemetry into issues,
screenshots or videos.

## Strategy

`STRATEGY.md` describes the current fleet plan: dual-revenue hybrid satellites in the cleanest
reachable LEO shell, booster recovery on every launch, and a vacuum shipyard as the next phase.

## Azure Container Apps deployment

```bash
SPACERACE_API_TOKEN=sr-... ANTHROPIC_API_KEY=sk-ant-... ./deploy/azure-deploy.sh
```

Builds `Dockerfile` in Azure Container Registry and deploys a single-replica (`--min-replicas 1 --max-replicas 1`) Azure Container App with tokens stored in Container Apps secrets and `/dashboard`, `/status`, and `/health` exposed on port `8080`.
