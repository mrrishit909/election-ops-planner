# Nonpartisan Election Operations & Polling

For a county election office on election day: it forecasts how many people will arrive at each polling place and when, simulates the
lines that equipment and staff will produce, moves spare equipment to the places that need it while keeping a reserve, tracks incidents,
supplies and dispatches, and publishes a public view of operational status and wait times that carries nothing else.

Built from blueprint 14 of "Advanced Engineering Build Book, Volume III" as a **vertical slice**: the demo scenario end to end,
with the platform parts real and the rest listed under [Not built](#not-built-and-why).

**Strictly operational. The system counts people arriving and waiting; it holds no voter identities, no preferences and nothing about
how anyone votes, and no code path could compute any. The county, its places, precincts, equipment, workers and arrivals come from a
simulator in this repository; nothing is a real county or voter.**

## Run it

```bash
docker compose up --build        # migrates, seeds, serves http://localhost:8224/ui/ with one worker
docker compose run --rm test     # 11 tests against a throwaway database (about 8 s)
```

Open http://localhost:8224/ui/ and press **Run all steps** (about 6 seconds), or `make bootstrap demo`.
Demo tokens (local only): `county-election_director-demo`, `county-coordinator-demo`, `county-public-demo`. Run `make reset` before a second demo run.

## The demo, step by step

1. 10:30 on election day in an invented county: 25 polling places, 60 precincts, 126,823 registered, 71,355 expected voters (80% band 61,802–80,711), 247 check-in devices and 896 booths as allocated last time, a depot of spares, 430 poll workers by skill, three past elections of turnout timing. The morning peak has been reported: 18,555 checked in. The response names what the models never see: left alone, 9 places go over 30 minutes and 2,731 people are still in line at 20:00, and at 10:30 two devices fail at Cedar Elementary #21.
2. The plan for the rest of the day: the fewest devices and booths per place that simulation says keep the worst hour's 90th-percentile wait under 30 minutes; CP-SAT moves 5 devices and 16 booths from the depot, keeping 3 devices, 4 booths and 6 workers in reserve. By its own simulation, places meeting the standard go from 6 to 16. Cedar Elementary, the worst place, gets nothing: the planner brings the most places to standard first.
3. Every place simulated twenty times for the rest of the day: 18 of 25 meet the standard; Cedar Elementary is worst at 97 minutes.
4. Two check-in devices fail at Cedar Elementary. They come out of service, the place is marked disrupted, and its projected worst-hour wait goes from 97 to 254 minutes, with 579 still in line at close instead of 9.
5. Three devices and two workers dispatched from the reserve, 35 minutes away; the incident is resolved. Rerun: 58 minutes, better than before the failure and still over the standard. A supply count flags provisional envelopes short of what the forecast's high case still needs. A request for nine more devices is refused: the depot is empty.
6. The public view: name, hours, accessibility, status and a wait bucket for each place. The public token cannot read anything else. The audit log, in a hash chain.

## Architecture

```mermaid
flowchart LR
  UI[Web UI: plan, queues, dispatch] --> API
  PUB[Public page] --> API
  subgraph API[FastAPI monolith]
    PP[precincts + polling places]
    RP[resource-planner: CP-SAT]
    QS[queue-simulation]
    IN[inventory]
    DS[dispatch]
    IC[incidents]
    PS[public-status: redacted]
  end
  subgraph W[worker]
    LD[election load: county, history, morning reports]
  end
  API -->|tenant tx, RLS| PG[(PostgreSQL 16)]
  W --> PG
```

| Piece | How it works |
|---|---|
| Simulator (`el/world.py`) | Places by kind (urban, suburban, rural) with morning, lunch and evening peaks; precincts with registered counts; equipment allocated last time for an average day's peak with a spread; three past elections' turnout rates and hourly timing; the real day's arrivals; a place as three stations in series (check-in, booth, tabulator) minute by minute, the wait being from arrival to entering a booth. |
| Forecast | Each place's precincts' turnout drawn from its past elections' spread, timing drawn around its past hourly shares; 200 draws give the expected arrivals per hour and an 80% band. |
| Queue simulation | Twenty simulated rests of the day per place: hours already reported keep their counts, later hours draw from the forecast; equipment as it stands in the database, so failures and dispatches show at once. |
| Planner | For each place, the fewest devices and booths that meet the standard (starting from the expected peak at the service rates, adding to the binding station); CP-SAT moves the depot's spares, never taking equipment from a place, to bring the most places to standard and then reduce the voter-weighted shortfall; a reserve is never planned. Workers assigned nearest-first by skill, with a lead and an accessibility-trained worker where the place is accessible. Supplies at the forecast's high case. |
| Incidents and dispatch | A device failure takes devices out of service; a dispatch puts spares in service and resolves the incident; the place's status follows the worst open incident. |
| Public view | A whitelist of fields: name, hours, accessibility, status, a wait bucket from the latest report. The public role can read nothing else. |
| Platform | Row-level security per election office, Postgres job queue, Idempotency-Key replay, hash-chained audit log, `/metrics`. |

## Data model

`migrations/002_election.sql` follows the blueprint (polling_places, precincts, equipment, poll_workers, inventory, incidents,
queue_observations); additions are marked `(+)`: elections (seed and clock), dispatches, plans, a role on workers, a source on queue
observations. There is no voter table, and nothing that could become one.

## API

| Method | Endpoint | Purpose |
|---|---|---|
| POST | `/v1/planning/resources` | Devices, booths, workers and supplies per place; spares moved; reserve kept |
| POST | `/v1/simulations/queues` | The rest of the day per place, with optional hypothetical failures |
| GET | `/v1/polling-places/{id}/status` | One place's operations |
| POST | `/v1/incidents` | Report an incident; device failures take devices out of service |
| POST | `/v1/inventory/update` | A supply count, checked against what the forecast still needs |
| POST | `/v1/dispatch` | Spares and workers to a place; the incident resolved |
| GET | `/v1/public/wait-times` | The public view |
| POST | `/v1/election:load` | (+) 202 + job: load the county at 10:30 on the day |

Contract: [`docs/openapi.json`](docs/openapi.json).

## Measured

[`docs/evaluation.md`](docs/evaluation.md) (`python -m el.evaluate`, three counties the demo never uses) and
[`docs/performance.md`](docs/performance.md).

| Component | Result | Baseline |
|---|---|---|
| Place total voters, error | 7–9% | last election's rate 9–10% |
| Hourly arrivals, error | 59–62 voters | an even pace told the true total: 70–73 |
| Places really over 30 min, found beforehand | 8–11 of 12–14 | |
| Places really over 30 min, after the plan | one fewer per county | the plan's own view: eight or nine fewer |
| People in line at close, after the plan | 11–35% fewer | |
| Failure projection at 10:30 | high case covers the real outcome in 3 of 3 | median low in 2 of 3 |

Three things these numbers say plainly. The forecast's gain is in the timing, not the total. The plan's own simulation is much rosier
than the real day: a few spares against a county short at most places move one place under the standard, and the page says so rather
than repeating the planner's own number. And the failure projection gets the size right, which is what a dispatch decision needs.

## The hardest tradeoff

What the planner should optimise. Maximising the number of places that meet the standard is easy to explain and to audit, and it is what
this planner does; it also means the place furthest short can get nothing, because the same spares bring two nearer places over the
line. In the demo that place is Cedar Elementary, and it is the one where the devices fail. The alternative, sending spares to the worst
place first, would have helped the people in the longest line and left more places over the standard. Both are defensible and neither is
a technical question; the system keeps the objective explicit in the plan's "how" and keeps a reserve for exactly the case where the
choice turns out wrong.

## Threat model (summary)

| Threat | Mitigation here | Gap |
|---|---|---|
| Operational data leaking to the public | The public role has one permission and one endpoint; the view is built from a field whitelist; a test checks the response for operational words | No rate limiting or caching layer |
| A false incident pulling equipment | Every incident and dispatch is audited with its author; dispatches draw only from spares | No second confirmation of an incident |
| The system used for anything partisan | No voter records, preferences or results exist in the schema; incident types are fixed and operational | Policy, not code, governs who gets a token |
| One county seeing another's operations | Row-level security on every table; tested through the API and directly in the database | |

## Not built, and why

- **A road network**: dispatch ETAs are stated; OpenStreetMap routing earns its place when the county is large.
- **Live queue reports from every place**: the morning's reports are loaded; a mobile reporting app is the next piece.
- **Provisional ballots, language assistance, people leaving the line**: the queue model has three stations and patient voters.
- **Staffing beyond role counts**: no shifts, breaks or overtime.
- **Anything about voters as people, or votes**: out of scope by design.
- **Kafka, Redis, OpenTelemetry, Grafana, MLflow, Terraform, CI, SSO, a Next.js front end**: not needed to prove the slice; no cloud account used.

## Commercial sketch

Buyer: county and municipal election offices and nonpartisan election-support organisations. Pricing shape from the blueprint: a
government annual or per-site licence, an election-event deployment package, training. Strictly nonpartisan operational scope.

## Layout

```
core/        platform kit: db + RLS, jobs, audit chain, HTTP, scenario runner, load test
el/          world (county, history, the day, the queue), engine (forecast, simulation, planner, public view), api, seed, evaluate
migrations/  forward-only SQL          web/   UI, scenario.json, demo.json (recorded run)
tests/       11 tests                  docs/  evaluation.md, performance.md, openapi.json
```
