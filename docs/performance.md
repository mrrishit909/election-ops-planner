# Performance

Docker stack (one uvicorn process, one worker, Postgres 16) after the demo: 25 polling places, 60 precincts, 1,260 pieces of equipment,
430 poll workers, the morning's queue reports. Reproduce with `make demo`, then `make load-test`.

## Reads: the public wait view and two places' operational status, in rotation, closed loop, 10 s per level

| Concurrency | Requests | Throughput | p50 | p95 | p99 | Errors |
|---|---|---|---|---|---|---|
| 1 | 3074 | 307.3 req/s | 3.2 ms | 3.9 ms | 4.3 ms | 0.00% |
| 8 | 4119 | 411.5 req/s | 19.6 ms | 25.5 ms | 28.4 ms | 0.00% |
| 32 | 3145 | 312.6 req/s | 79.3 ms | 89.9 ms | 94.5 ms | 0.00% |

Target from the blueprint: p95 under 500 ms for reads: met. The public view is one query with two correlated subqueries per place
(25 places); the status view is seven small indexed queries and a cached forecast. On election night a public page would sit behind a
cache with a one-minute expiry; it is not needed at this size.

## Compute (in-process, one core)

| Work | Time |
|---|---|
| Forecasts for 25 places, 200 draws each | 0.1 s |
| Queue simulation, one place, 20 days minute by minute | 0.1 s |
| Resource plan: devices and booths needed per place by simulation, CP-SAT, worker assignment | 2.2 s |
| Simulation of every place, 20 runs | 2 s |
| Evaluation: three counties | 13 s |

Not measured: a county of hundreds of places (the plan is linear in places; the search for each place's needs dominates), or live
queue reports arriving every few minutes from every place.
