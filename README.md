# LoopWatch

Replays the June 17, 2026 chilled-water main break at UW-Madison ($15.8M, 34 buildings) on a simulated copy of the campus network. A water-balance detector watches the plant's make-up water and flags the leak days before the pipe bursts, a mixed-integer program (scipy HiGHS) decides which buildings get plant water, a rented chiller or a closure once the main is shut, and every drafted work order, plan and campus email waits for a named person to approve it.

![Overview: a generator script turns public facts plus an EPANET run into the simulated dataset, one uvicorn process loads it, runs the tools and serves the browser UI, and approvals go to a JSON file](docs/figures/overview.svg)

*Figure 1 - where the data comes from and where it goes. `scripts/build_twin_data.py` is run by hand to make the dataset, and its output is committed. At runtime everything is one FastAPI process, and the only outside calls are the browser fetching map tiles and the intro photo.*

The network, sensors and equipment are simulated from public facts (the list of affected buildings, weather, OpenStreetMap footprints, news reports). Pipe routes are approximate and this is not UW's real network. [LOOPWATCH_C3_PLAYBOOK.md](LOOPWATCH_C3_PLAYBOOK.md) section 12 lists what is real, estimated and simulated. The Python package, the environment variables and the C3 package still carry the project's earlier name, BadgerTwin.

## Setup & Run

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
(cd ui && npm install && npm run build)                  # builds the React app into badgertwin/web_dist
.venv/bin/uvicorn badgertwin.server:app --port 8765      # open http://localhost:8765
.venv/bin/python -m pytest -q                            # 23 tests
```

The app is on http://localhost:8765. A built copy of the UI is already committed in `badgertwin/web_dist/`, so the `npm` line is only needed after changing `ui/`. These commands come from the earlier README, `pyproject.toml`, `ui/package.json`, `data/README.md` and `C3_IMPORT.md` and were not re-run for this write-up.

- UI with hot reload - `cd ui && npm run dev` (Vite proxies `/api` to port 8765)
- rebuild the dataset - `.venv/bin/pip install -e ".[data]"`, then `.venv/bin/python scripts/build_twin_data.py`
- regenerate the C3 package - `.venv/bin/python scripts/export_c3_package.py`
- `BADGERTWIN_DATA` - data folder, default `data/`
- `BADGERTWIN_STATE` - approvals and audit file, default `state/state.json` (created on first use)
- `BADGERTWIN_ALLOW_RESET` - anything other than `1` turns off `POST /api/reset`

## Example

The replay covers Jun 2 to Aug 15, 2026, one step per hour. The timeline has six jump points: Normal (Jun 5), Leak spotted (Jun 8 14:00), Leak grows (Jun 14), Burst (Jun 17 15:00), Cooling cut (Jun 19) and Fixed (Aug 10).

- `/?skip&t=2026-06-14%2012:00` - the growing leak (`skip` drops the intro, `t` is the replay hour)
- `/?skip&t=2026-06-17%2016:00` - the burst
- `/?skip&tab=plan` - the emergency plan (tabs are `live`, `incident`, `plan`, `fix`)
- `/classic` - the older plain-HTML UI

A typical pass: play until the Watcher reports missing water, start a case, approve the drafted repair order with a name, jump past the burst, move the plan sliders (hottest day, lost chiller tons, daily budget), sign the plan with two names and approve the campus email it drafts.

## How It Works

### Leak detection (`badgertwin/leak.py`)

`LeakDetector` precomputes everything once from the hourly readings, so `at(as_of)` is cheap enough to call on every replay hour.

- water balance - `S-MKUP-P1` (Charter plant make-up water, gal/h) is forward-filled up to 3 h, averaged over 24 h and scaled to gal/day. A closed loop only needs make-up water for small losses, so a sustained rise means water is leaving
- alert - the rate stays above baseline mean + 4 sigma for 3 hours in a row (baseline is Jun 2 to Jun 6). Above 500,000 gal/day it is called a burst
- localisation - each of the 19 trunk and crossover pipes gets `0.5 x flow imbalance + 0.3 x pressure drop + 0.2 x prior risk` and the top 3 are returned. Pressure drop is a median/MAD z-score of the pressure at the pipe's two end nodes, after a linear fit on the load factor takes the weather out
- sensor-fault guard - one pressure sensor below z = -6 while the median of the others stays above -2 and the water balance is quiet is reported as a sensor fault, not a leak (this is what rejects the planted `S-PRES-J03` glitch on Jun 3)
- `scan()` walks Jun 1 to Jun 20 hour by hour and scores the detector against `data/simulated/event_labels.csv`

![Chart: the 24 hour rolling make-up water rate stays near 9,000 gallons a day, crosses the alert line on June 8 at 13:00 and climbs to about 99,000 before the burst on June 17 at 14:00, 217 hours later](docs/figures/leak-signal.svg)

*Figure 2 - the water-balance signal, recomputed for this README from `data/simulated/sensor_readings_hourly.csv` (sensor `S-MKUP-P1`) with the rule above, using a separate script and not `leak.py` itself. The alert line is 9,429 gal/day (mean 9,012 + 4 x 104). The rate is above it for the third hour in a row on Jun 8 13:00, 217 h before the burst.*

The earlier README and `C3_IMPORT.md` report the same result from `scan()`: first alert Jun 8 13:00, 0 false alarms, glitch rejected. The tests also expect `CW-M01` in the top 3 at the first alert and ranked first three days later.

### Equipment health (`badgertwin/health.py`)

Every pipe, chiller and pump gets `risk = 1 - exp(-lambda)`, read as the chance of a failure in the next 10 years.

- pipes - `lambda` is material base x (age / 50)^2 x depth factor x soil factor x 0.6 if in a tunnel x (1 + 0.5 per past emergency work order). Concrete-coated steel has the highest base (0.25)
- chillers - age, efficiency drift (`current_kw_per_ton` over `design_kw_per_ton`) and past emergencies
- pumps - age and past emergencies
- labels - 0.25 and up is Watch, 0.5 and up is Act, the rest is Normal
- only work orders opened before `as_of` count, so the 2026 break does not raise the risk of `CW-M01` until it has happened

### Emergency cooling plan (`badgertwin/planner.py`)

With `CW-M01` shut, the east zone (the 34 affected buildings, 11,691 design tons) only gets plant water through two 8-inch crossovers. `plan_emergency()` sizes a plan for the peak hour of the next 72 h.

- capacity - 3,500 tons rated until the main has been shut for 6 h, after that the median crossover flow of the last 24 h at 2 gpm per ton
- decisions - plant tons per building, how many 300 / 400 / 500 ton rented chillers go to each of 14 candidate sites (a site feeds buildings within 150 m), and which buildings close
- objective - criticality weights of the open buildings minus rental cost per day over `value_per_weight_usd` (default $2,000 per weight point per day)
- constraints - a building is open only if it gets enough cooling to stay 2 °F under its indoor limit (22 °F rise at full design load with no cooling), patient care is always open and fully served, optional daily budget
- solver - `scipy.optimize.milp` with a 10 s time limit. If it fails, or with `solver="greedy"`, a greedy rule (patient care first, then weight per ton) still returns a valid plan
- a 72 h hour-by-hour replay then reports the peak indoor temperature of every open building
- cost per rented unit comes from `CostParams` - chiller rent, generator rent, diesel at $4.96/gal and setup spread over 54 days

### Repair priorities (`badgertwin/repairs.py`)

`rank_repairs()` scores all 69 pipes by expected loss, which is risk x cost of a failure.

- cost of a failure - criticality-weighted tons that can no longer reach buildings (networkx max-flow with the pipe removed) x $15.84 per ton-day x outage days (54, 21 or 7 by diameter), plus an emergency repair scaled from the $1.8M of 2026
- $15.84 per ton-day is $10M of temporary cooling over 11,691 tons and 54 days
- replacing a pipe is assumed to remove 90% of its expected loss
- a 0/1 knapsack (dynamic programming on $50K steps) picks the replacements that fit the budget

### Agents and approvals (`badgertwin/agents.py`, `badgertwin/store.py`)

The agents are plain deterministic functions - no LLM is called anywhere in the repo. Each one builds a draft from tool results: a diagnosis, a work order (crew, parts, valves to close), a campus email, a Regents funding request, a cited answer to a question (keyword match over the saved article text) and the feed the UI shows.

![Approval chain: a leak alert opens an incident with a drafted work order, the emergency plan needs two signatures, the campus alert is drafted only from an approved plan, and every draft, edit and signature is written to the audit log](docs/figures/how-it-works.svg)

*Figure 3 - the approval chain. The code only drafts. `store.py` refuses to mark anything approved without a name, and the dashed link is optional because a plan can be saved without an incident.*

- work order - needs a named shift supervisor, and only 8 fields can be edited at approval
- plan - needs both the FP&M director and the VC for Finance, and they have to be two different names
- campus alert - can only be drafted from an approved plan, and is approved once. Nothing is sent (the status becomes `approved (not sent: demo)`)
- every draft, edit and signature appends a row to the audit log in the same JSON file

### Simulated dataset (`scripts/build_twin_data.py`)

- buildings - the 34 affected ones plus 16 others for contrast. Footprint x levels gives floor area, floor area over a ft² per ton figure by use gives design tons. Criticality weights and indoor limits are also set by use
- network - two zones. East (the 34 affected) hangs off the Charter Street plant through the 48-inch main `CW-M01`, west is fed by Walnut Street and West Campus Cogen. Hubs come from k-means, trunks from a minimum spanning tree plus two loop-closing edges per zone, and the zones meet only through two 8-inch crossovers
- hydraulics - WNTR builds the model and EPANET runs it with pressure-driven demand, hourly, Jun 1 to Aug 15, 2026 (1,824 hours)
- failure - the leak on `CW-M01` grows from 0 to 70 gpm between Jun 7 06:00 and Jun 17 14:00, then the main bursts (4,500 gpm), the valves close at 20:00 and the pipe is back on Aug 10
- sensors - 142 of them with Gaussian noise, about 1% dropouts and one planted glitch (`S-PRES-J03`, Jun 3 02:00 to 05:00)
- also written - 12 chillers, 9 pumps, 34 valves, 422 work orders (420 simulated plus the 1980 and 2026 events), 14 rental sites and a 200,000-draw Monte Carlo of the daily rental cost
- fixed seed (1980), and most tables carry a `data_origin` column saying what is public, estimated, assumed or simulated

### UI (`ui/`)

- React + TypeScript built with Vite into `badgertwin/web_dist/`, Tailwind and shadcn/ui components, Recharts, Motion
- map - MapLibre GL over Esri satellite imagery and OpenFreeMap tiles and 3D buildings, no API keys
- 41 of the 50 buildings are extruded from their OpenStreetMap footprints, the other 9 had no match and are drawn as 44 m squares
- pipe width follows the square root of the flow, and each water dot moves in proportion to the simulated velocity
- four tabs (Live, Case, Emergency plan, Fix first), a Cmd/Ctrl+K search and a detail card per building or pipe
- every replay step fetches `/api/state` and `/api/agents` for that hour

## What's In The Repo

| Path | What |
|---|---|
| `badgertwin/data.py` | loads `data/simulated/`, `data/curated/` and the article text into one frozen `Dataset`. Scenario times and the load-factor formula |
| `badgertwin/leak.py` | Tool 1 - water-balance detector, pipe localisation, sensor-fault guard, `scan()` scoring |
| `badgertwin/health.py` | Tool 2 - 10-year failure risk for pipes, chillers and pumps |
| `badgertwin/planner.py` | Tool 3 - emergency cooling MILP with greedy fallback and a 72 h temperature replay |
| `badgertwin/repairs.py` | Tool 5 - expected loss via max-flow, plus a knapsack within budget (Tool 4, energy management, is future work in the playbook) |
| `badgertwin/agents.py` | monitoring, diagnosis, work order, campus alert, Regents request, cited Q&A and the agent feed |
| `badgertwin/store.py` | approvals and audit log in one JSON file (named approvers, two-person plan approval) |
| `badgertwin/geo.py` | GeoJSON for the map - building footprints, pipes, plants, hubs |
| `badgertwin/server.py` | FastAPI - 19 `/api/*` routes plus the built UI. [C3_IMPORT.md](C3_IMPORT.md) maps the main routes to C3 methods |
| `badgertwin/web/` | older plain-HTML UI, served at `/classic` (and at `/` if `web_dist` is missing) |
| `badgertwin/web_dist/` | committed Vite build of `ui/` (generated) |
| `ui/` | React source - map, agents panel, timeline, plan, detail card |
| `scripts/build_twin_data.py` | rebuilds `data/simulated/` (EPANET replay via WNTR, seed 1980) |
| `scripts/export_c3_package.py` | generates the C3 package in `c3/badgerTwin/` |
| `scripts/fetch_nih.py`, `scripts/fetch_nsf.py`, `scripts/overpass_*.txt` | how the award lists and the OpenStreetMap extracts in `data/raw/` were pulled |
| `c3/badgerTwin/` | generated C3 package - 18 entity types with seed JSON, 7 app types, Python wrappers, a copy of `badgertwin/` (without `server.py`, `store.py` and `web/`) and of the UI source. See [C3_IMPORT.md](C3_IMPORT.md) |
| `data/` | `raw/` downloads, `curated/` cited facts, `simulated/` twin, `c3_upload/` small CSVs for C3 Code chat. See [data/README.md](data/README.md) |
| `tests/test_badgertwin.py` | 23 tests - detector, health, planner, knapsack, approval rules and one API path end to end |
| [LOOPWATCH_C3_PLAYBOOK.md](LOOPWATCH_C3_PLAYBOOK.md) | background guide for building the app on C3 - data sources, data model, algorithm specs, prompts |

## Key Numbers

| | |
|---|---|
| Leak alert lead time | 217 h (Jun 8 13:00 -> Jun 17 14:00), 0 false alarms, glitch rejected (earlier README and `C3_IMPORT.md`, alert hour recomputed for Figure 2) |
| East-zone load (34 buildings) | 11,691 design tons (sum over `data/simulated/buildings.csv`), about 30 rented chillers x 300-500 t |
| Rental cost model | P50 $162K/day, P10 $134K, P90 $196K (`data/simulated/cost_model_summary.csv`) against UW's $10M over 43-64 days ($156K-$233K/day, `UW_ACTUAL_USD_PER_DAY` in `planner.py`) |
| Planner at 95 °F | about 0.5 s per the earlier README (not re-measured), patient care always 100%, closures only where a rental is not worth it |

## Optimizations Implemented (marked in code with opt: comments)

- `badgertwin/leak.py` `_sensor_faults()` - the median over the other 14 pressure sensors is skipped unless the sensor in hand dropped below z = -6 - it was computed for all 15 sensors on every `at()` call and can only matter when there is a drop
- `badgertwin/agents.py` `agent_feed()` - the pre-burst `scan()` runs once per detector (`lru_cache`) - `/api/agents` is polled on every replay step and re-ran the same scan with the same arguments each time

Both are in `badgertwin/` only. The generated copy under `c3/badgerTwin/src/py/badgertwin/` picks them up the next time `scripts/export_c3_package.py` runs.

## Optimizations Worth Doing Next (not done here)

- `badgertwin/repairs.py` `rank_repairs()` runs 70 max-flow solves (one per pipe plus the base case) on every `/api/repairs` call, and the Fix first budget slider calls it on every change (150 ms debounce). Only the knapsack depends on the budget. Building the per-pipe table once would leave one O(pipes x budget / $50K) knapsack per call. Catch: `Dataset` is a frozen dataclass full of DataFrames and is not hashable, so the cache has to live next to `ds()` in `server.py`
- `badgertwin/agents.py` `agent_feed()` still makes three `det.at()` calls and two threshold searches per poll that do not depend on the replay hour. The event list could be built once per detector and filtered by `as_of`. Catch: the planner entries only call `plan_fn` once the replay has passed them, and that has to stay deferred or the first poll pays for two MILP solves
- `badgertwin/agents.py` `answer_question()` re-splits all 15 article snapshots in `_passages()` and re-tokenises every passage for each question. Passages and token sets could be computed once (a `cached_property` on `Dataset`, like `wide`). Catch: `Dataset` grows a field only the Q&A uses
- `badgertwin/server.py` `pipe_flows()` rebuilds the networkx graph and the distance-from-plant map on every `/api/state` call, but there are only two cases (`CW-M01` open or closed). Both maps could be computed once. Catch: `closed` is a free parameter, so the cache needs to key on `frozenset(closed)`
- `badgertwin/server.py` `state()` rebuilds the 90-row health table on every replay step although it only changes when a work order's `opened` date passes the replay hour. Catch: the filter is a strict `<` on timestamps, so a per-day cache key is off by one at midnight
- `ui/src/components/CampusMap.tsx` (TypeScript, could not be checked here) rebuilds the `pipe_id -> state` lookup from `state.pipes` inside `frame()`, so 69 entries on every animation frame. It only needs rebuilding when `state` changes

## Issues & Special Notes

- the network, the sensor readings and most equipment data are simulated or assumed. The affected-building list, the weather, the incident timeline and the reported costs are public (the tables in `data/curated/` carry a `source_url` per row)
- 9 of the 50 buildings have no OpenStreetMap footprint. They were geocoded through Nominatim and use an assumed 1,500 m² x 4 levels (Medical Sciences Center, the patient-care building in the east zone, is one of them)
- one scenario - `CW-M01`, the sensor ids and the dates are hardcoded in `leak.py`, `server.py`, `agents.py` and the UI. The flow-imbalance signal (half the localisation score) exists only for `CW-M01`, the one pipe with a meter on each side of the leak
- the plan tab opens on a 95 °F what-if. The recorded weather in the default 72 h window after the shut-off (Jun 17 20:00 to Jun 20 19:00) peaks at 72.2 °F (`data/simulated/weather_demand_hourly.csv`)
- state is one JSON file behind an in-process lock, so run a single worker. There is no login, an approver is whatever name is typed (2 characters minimum), and `POST /api/reset` wipes everything unless it is turned off
- the browser needs internet access for the map tiles and the intro photo. No API keys or accounts
- both scripts overwrite committed files - `build_twin_data.py` rewrites `data/simulated/` (it needs `wntr` and network access for the Nominatim lookups), `export_c3_package.py` deletes and regenerates `c3/badgerTwin/`
- the C3 package is generated and, per `C3_IMPORT.md`, not yet verified on a C3 platform. Its state-changing methods are declared and left for C3 Code to implement

## Requirements

- Python 3.11+ with pandas, numpy, scipy, networkx, fastapi and uvicorn (versions in `pyproject.toml`). Without scipy the planner falls back to the greedy rule
- `pytest` and `httpx` for the tests (`.[dev]`), `wntr` to rebuild the dataset (`.[data]`)
- Node and npm for the UI build - React 19, Vite 8, Tailwind 4, MapLibre GL 6 (`ui/package.json`, Node version not pinned)
- internet access in the browser for map tiles

A hackathon demo (as `pyproject.toml` puts it) of one scenario on a simulated network, with deterministic agents. The local app runs on its own and has 23 tests. The C3 package is generated from it and is the part still to be verified on a platform.
