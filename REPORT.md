# Load test and bottleneck analysis (SIS #4)

## Setup
- Cluster: **kind** (1 node) in Docker Desktop on a MacBook, 8 CPU / 3.8 GB for Docker; metrics-server on.
  k6 runs on the same machine, so the load generator competes with the cluster for CPU: numbers are
  relative (A vs B), not absolute.
- api pod: request 200m CPU, limit 500m; gunicorn 2 workers x 8 threads. HPA: CPU 50% of request, 1-5 pods.
- Scenario `loadtest/k6.js`: 95% GET on 100 hot pastes, 5% POST (1 KB), ramp 20 -> 100 -> 300 VUs, 3 min.
- Target (SIS #1): p95 < 150 ms, errors < 1%.
- Each scenario was run **twice** on the final code. Raw data: `results/*.json` (k6 summaries),
  `results/*_top.log` (`kubectl top` / HPA every 5 s).

## Two measurements (2 runs each)

| | A. Baseline (run 1 / run 2) | B. Improved (run 1 / run 2) |
|---|---|---|
| Setup | Redis scaled to 0, HPA deleted, 1 api pod | Redis on, HPA on (1-5 pods) |
| Requests/s (avg) | 210 / 215 | 1562 / 1736 |
| Total requests | 37 853 / 38 782 | 281 390 / 312 713 |
| p50, ms | 396 / 388 | 63 / 65 |
| p95, ms | **1307 / 1311** | **200 / 195** |
| p99, ms | 1505 / 1702 | 301 / 296 |
| Error rate | 0.27% / 0.24% | 0% / 0% |
| Pods at the end | 1 | 5 (max) |
| Peak CPU, api pod | 502m (limit 500m) | ~503m each (limit) |
| Peak CPU, Postgres | 526m | 642m |
| Cache hit ratio | n/a (Redis off) | ~99.8% |
| Kafka events dropped | n/a | 0 |
| p95 < 150 ms | no | **no** (about 200 ms) |
| errors < 1% | yes | yes |

Results are repeatable (A: p95 1.31 s twice, B: 195-200 ms twice). B gives **about 7-8x throughput and
6.5x better p95** than A. The 150 ms target is still missed in B.
(An earlier A run before fixing the liveness probe gave 120 req/s: that run is discarded, the pod
had been restarted by the probe during the test.)

## Bottleneck analysis

1. **A: the single api pod is on its CPU limit, and every GET goes to Postgres.** The pod sits at 502m of
   500m the whole ramp, Postgres at 526m. Requests queue in the pod, so latency is high from the start
   and errors (about 0.25%) are DB statement timeouts / pool exhaustion (pool of 10 per pod).
   The cache removes the DB from the read path; the HPA multiplies the api CPU.
2. **B: the bottleneck moved to the api CPU at `maxReplicas: 5`.** Latency per 15 s window (run 1):

   | time, s | 0 | 15 | 30 | 45 | 60 | 75 | 90 | 105 | 120 | 135 | 150 | 165 |
   |---|---|---|---|---|---|---|---|---|---|---|---|---|
   | req/s | 545 | 392 | 890 | 1903 | 1808 | 1867 | 1776 | 2033 | 1555 | 2142 | 2109 | 1736 |
   | p95, ms | 77 | 95 | 100 | 99 | 113 | 138 | 193 | 197 | 303 | 274 | 219 | 110 |

   p95 is **good (77-113 ms) while the load is at 20-100 VUs and the HPA scales up** (5 pods reached about
   40 s after the start). It gets worse (190-300 ms) in the 300 VU stage, when all 5 pods are
   at their 500m limit (HPA shows about 245% of the 50% target the whole time) and requests wait for
   CPU. So the cause is the **pod cap / CPU limit, not slow scaling and not Redis** (Redis used 130m max,
   hit ratio 99.8%). Raising `maxReplicas` or the CPU limit on a real cluster would be the next step; here
   Docker has only 8 CPUs and k6 uses part of them.
   *(My first draft of this report blamed the slow HPA reaction. The time series above disproved it.)*
3. **Kafka.** In the first version one thread waited for an ack per event and about 46% of events were dropped
   under load. After the fix (async `send()` with callbacks, `linger_ms=20`) the load test dropped **0** events
   on all 5 pods. Accuracy check: 1000 GETs gave exactly 1000 views. The counter is still at-most-once if
   Kafka is down (events are dropped on purpose, see below).
4. **POST (5%) and cache misses always go to the single Postgres** (peak 642m of 1 CPU). It is not saturated
   here, but it is the next shared single point once the api scales further. Next: read replica (SIS #3).

## Resilience checks (in Kubernetes, kind)

| Failure | Result |
|---|---|
| Redis scaled to 0 | GET stays 200; first 5 requests 30-440 ms (timeouts 200 ms), then `cache_breaker: open` and 2-7 ms (reads from Postgres); an open breaker lets one probe through every 10 s (about +200 ms). After Redis returned the breaker closed. |
| Kafka scaled to 0 | GET stays 200 (2-40 ms), `kafka_breaker: open`, 10 events counted as dropped; after Kafka returned the breaker closed and counting resumed |
| Postgres scaled to 0 | cached GET: 200; uncached GET: **503** after 0.17 s (3 tries with 50 + 100 ms pauses); POST: 503 after 2.2 s (connect timeout). After Postgres returned: POST 201 again, no restart needed |
| api pods started while Postgres was down | pods became Ready (lazy connection pool), recovered when Postgres came back |

## Problems found and fixed while testing
- `kafka-python 2.0.2` does not import on Python 3.12 -> `kafka-python-ng`.
- Kafka image needs the full KRaft env, not only the advertised listener.
- `producer.send()` inside the request made GET take 2 s when Kafka was down -> background queue + thread.
- One-thread-waits-for-ack producer dropped 46% of events under load -> async send with callbacks.
- Liveness probe (1 s timeout) restarted the api pod under full CPU load -> `timeoutSeconds: 5`, `failureThreshold: 6`.
- Consumer lost its group (heartbeat expired) under CPU starvation -> `session_timeout_ms=30000`, CPU limit 500m.
- DB errors returned 500 -> now 503 `database unavailable`.

## Limits of this study
- One-node kind cluster, k6 on the same machine, 2 runs per scenario: good for the A/B comparison and for
  finding the bottleneck, not for absolute capacity numbers.
- Consumer and the Kafka broker are single replicas; Postgres has no persistent volume.

## Conclusion
Redis cache-aside gave the biggest gain (the DB leaves the read path); the CPU-based HPA turned it into
about 7-8x throughput (about 213 -> about 1650 req/s) and 6.5x lower p95 (1.31 s -> about 0.2 s). The 150 ms target is
still missed at 300 VUs because all 5 pods are on their CPU limit. Next: higher `maxReplicas` / limits on a real
cluster, a read replica for cache misses, more consumers and partitions.
