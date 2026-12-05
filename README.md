# Pastebin: Scale-out and Resilience (SIS #4)

This repo builds on the **Paste service** idea from SIS #1-#3 and adds caching (Redis), asynchronous
processing (Kafka), resilience patterns, a Kubernetes deployment with horizontal pod autoscaling (HPA),
and a load test with a bottleneck analysis.

**Simplified on purpose.** The service is a small REST rewrite (Flask), not the gRPC/Django code of SIS #2:
it has create, get, soft delete and a view counter, but no update, "my pastes", `user_id`/ownership or
idempotency keys. The database is plain PostgreSQL with one table and no SIS #3 tuning (no indexes beyond the
primary key, partitions, PgBouncer or replica), and the text is stored in the table, not in S3.

Language: Python (Flask + gunicorn). Storage: PostgreSQL. Cache: Redis. Queue: Kafka (KRaft).
Cluster: Kubernetes (kind). Load generator: k6.

## What was added

| Part | Implementation | File |
|---|---|---|
| Source of truth | PostgreSQL, shared by all pods (the in-memory store from SIS #2 would break with more than one pod) | `app/init.sql` |
| Cache | Redis, **cache-aside** for `GET /pastes/{id}`, TTL 60 s, entry removed on `DELETE` | `app/app.py` |
| Async | Kafka topic `paste-views`: the API sends one event per read, **one consumer** counts views in batches | `app/consumer.py` |
| Resilience | timeouts, retry with growing pause, circuit breaker, degradation without Redis/Kafka | `app/resilience.py`, `app/app.py` |
| Kubernetes | one `api` Deployment + HPA (CPU 50%, 1-5 pods); Postgres, Redis, Kafka, consumer | `k8s/` |
| Load test | one k6 scenario with ramp-up (20 -> 100 -> 300 VUs) | `loadtest/k6.js` |

## Architecture

```mermaid
flowchart LR
    C[Client / k6] --> S[Service api<br/>HPA 1-5 pods]
    S -->|1. GET key| R[(Redis)]
    S -->|2. on miss| P[(PostgreSQL)]
    S -.->|view event, async| K[[Kafka paste-views]]
    K --> W[consumer] -->|views += n| P
```

Solid lines are on the request path, the dotted line is not: a read never waits for Kafka.

## Why these choices (kept simple on purpose)

- **Cache-aside, not write-through.** The service is read-heavy (SIS #1: 1000 RPS read, 50 RPS write).
  On a miss the service reads Postgres and fills Redis; on delete it removes the key. A TTL of 60 s limits
  how long a stale entry can live. Only GET by id is cached.
- **One Kafka event: "paste viewed".** It is a natural async job: counting views must not slow down reads.
  One topic, one consumer group, one consumer. The consumer groups events per paste and writes one `UPDATE`
  per paste per batch, then commits offsets (at-least-once on the consumer side).
- **CPU-based HPA.** The API is CPU-bound (JSON, gunicorn), so CPU utilisation is the simplest signal.
  Target 50% of the CPU request, 1-5 pods.
- **Shared state in Postgres.** Pods are stateless, so any pod can serve any request.

## API

| Method | Path | Notes |
|---|---|---|
| POST | `/pastes` | body `{"content": "...", "ttl_seconds": 0}` -> `201 {"id", "expires_at"}`; 413 if content > 1 MB |
| GET | `/pastes/{id}` | cache-aside; 404 not found/deleted, 410 expired; emits a view event |
| DELETE | `/pastes/{id}` | soft delete, removes the cache key -> 204 |
| GET | `/pastes/{id}/views` | view counter written by the Kafka consumer |
| GET | `/stats` | per-pod cache hit/miss, Kafka sent/dropped, breaker states |
| GET | `/healthz` | liveness/readiness probe (does not touch the DB) |

Table `pastes(id, content, created_at, expires_at, deleted, views)`. If the database is unavailable after
retries, the API returns `503 {"detail": "database unavailable"}`.

## Repository layout

```
app/            service (app.py), resilience helpers, Kafka consumer, Dockerfile, init.sql
k8s/            infra.yaml (Postgres, Redis, Kafka), app.yaml (api, HPA, consumer),
                nodeport.yaml, kind-cluster.yaml
loadtest/k6.js  load scenario
results/        raw k6 summaries (*.json) and kubectl top / HPA logs (*.log)
docker-compose.yml  local run
```

## Resilience patterns

| Pattern | Where | Setting |
|---|---|---|
| Timeout | Redis 200 ms, Postgres connect 2 s / statement 2 s, Kafka request 1 s | clients in `app.py` |
| Retry with pause | every DB call, 3 tries, pause 50 ms -> 100 ms | `retry()` |
| Circuit breaker | Redis (5 failures -> open 10 s), Kafka (3 failures -> open 15 s), half-open probe after that | `CircuitBreaker` |
| Degradation | Redis down: read from Postgres. Kafka down: drop the view event. Postgres down: cached reads still work, others get 503 | `cache_get`, `send_view_event` |

Retries are used only for DB calls, not for Redis/Kafka: a slow cache must not make the request slower,
so it is skipped instead. View events go to an in-memory queue (1000) sent by a background thread; if Kafka
is down or the queue is full, events are dropped on purpose, so the view counter is approximate in that case.

## Run locally (Docker Compose)

```bash
docker compose up --build
curl -XPOST localhost:8000/pastes -d '{"content":"hello"}'      # -> {"id":"abc12345",...}
curl localhost:8000/pastes/abc12345
curl localhost:8000/pastes/abc12345/views                        # counted by the Kafka consumer
curl localhost:8000/stats                                        # cache hit/miss, breaker states
```

Degradation test: `docker compose stop redis`, GET still returns 200 (stats show `cache_breaker: open`).
Then `docker compose stop kafka`: GET still returns 200, `kafka_dropped` grows.

## Run in Kubernetes (kind; this is how the results were produced)

```bash
kind create cluster --name sis4 --config k8s/kind-cluster.yaml     # api is exposed on localhost:8080
docker build -t pastebin-api:sis4 app/ && kind load docker-image pastebin-api:sis4 --name sis4
kubectl apply -f https://github.com/kubernetes-sigs/metrics-server/releases/latest/download/components.yaml
kubectl -n kube-system patch deploy metrics-server --type=json \
  -p='[{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"}]'
kubectl apply -f k8s/infra.yaml -f k8s/app.yaml -f k8s/nodeport.yaml
kubectl get hpa api -w                                             # second terminal
k6 run --summary-export results/B_improved.json -e BASE=http://localhost:8080 loadtest/k6.js
```

Baseline (A): `kubectl delete hpa api; kubectl scale deploy redis --replicas=0` before the run.
Metrics-server is required for the CPU-based HPA.

## Load test

**Setup.** kind (1 node) in Docker Desktop on a MacBook, 8 CPU / 3.8 GB for Docker. k6 runs on the same
machine, so the load generator competes with the cluster for CPU: numbers are relative (A vs B), not absolute.
api pod: request 200m CPU, limit 500m; gunicorn 2 workers x 8 threads. HPA: 50% of request, 1-5 pods.
Scenario `loadtest/k6.js`: 95% GET on 100 hot pastes, 5% POST (1 KB), ramp 20 -> 100 -> 300 VUs, 3 min.
Target (SIS #1): p95 < 150 ms, errors < 1%. Each scenario was run **twice** on the final code.

### Three measurements

A and B differ in two things at once (cache and HPA), so a third measurement C isolates them.
A and B were run twice, C once.

| | A. No cache, 1 pod (run 1 / run 2) | C. Redis only, 1 pod | B. Redis + HPA (run 1 / run 2) |
|---|---|---|---|
| Setup | Redis scaled to 0, HPA deleted | Redis on, HPA deleted | Redis on, HPA on (1-5 pods) |
| Requests/s (avg) | 210 / 215 | 575 | 1562 / 1736 |
| Total requests | 37 853 / 38 782 | 103 566 | 281 390 / 312 713 |
| p50, ms | 396 / 388 | 138 | 63 / 65 |
| p95, ms | **1307 / 1311** | **587** | **200 / 195** |
| p99, ms | 1505 / 1702 | 691 | 301 / 296 |
| Error rate | 0.27% / 0.24% | 0% | 0% / 0% |
| Pods at the end | 1 | 1 | 5 (max) |
| Peak CPU, api pod | 502m (limit 500m) | 501m (limit) | ~503m each (limit) |
| Peak CPU, Postgres | 526m | 125m | 642m |
| Cache hit ratio | n/a (Redis off) | 99.5% | ~99.8% |
| p95 < 150 ms | no | no | **no** (about 200 ms) |
| errors < 1% | yes | yes | yes |

What each change gave (rounded):
- **Cache (A -> C):** 2.7x throughput (213 -> 575 req/s), p95 2.2x lower (1.31 s -> 0.59 s), errors gone,
  Postgres CPU 526m -> 125m. The single pod is still on its CPU limit, so this is its ceiling.
- **HPA (C -> B):** another 2.9x throughput (575 -> about 1650 req/s) and p95 3x lower (0.59 s -> about 0.2 s).
- Both matter and they multiply (A -> B is about 7.7x throughput, 6.5x p95). Neither alone reaches the target.
- Caveats: C is a single run; B used 5 pods, so part of its gain is just 5x the CPU.

(An earlier A run before fixing the liveness probe gave 120 req/s: it is discarded, the pod had been
restarted by the probe during the test.) Raw data: `results/*.json` (k6 summaries), `results/*_top.log`
(`kubectl top` / HPA every 5 s).

### Bottleneck analysis

1. **A: the single api pod is on its CPU limit, and every GET goes to Postgres.** The pod sits at 502m of
   500m the whole ramp, Postgres at 526m. Requests queue in the pod, so latency is high from the start and
   errors (about 0.25%) are DB statement timeouts / pool exhaustion (pool of 10 per pod). Run C
   shows the cache removes the DB from the read path (Postgres 526m -> 125m) but one pod is still at its CPU
   limit; the HPA then multiplies the api CPU.
2. **B: the bottleneck moved to the api CPU at `maxReplicas: 5`.** Latency per 15 s window (run 1):

   | time, s | 0 | 15 | 30 | 45 | 60 | 75 | 90 | 105 | 120 | 135 | 150 | 165 |
   |---|---|---|---|---|---|---|---|---|---|---|---|---|
   | req/s | 545 | 392 | 890 | 1903 | 1808 | 1867 | 1776 | 2033 | 1555 | 2142 | 2109 | 1736 |
   | p95, ms | 77 | 95 | 100 | 99 | 113 | 138 | 193 | 197 | 303 | 274 | 219 | 110 |

   p95 is **good (77-113 ms) while the load is at 20-100 VUs and the HPA scales up** (5 pods reached about
   40 s after the start). It gets worse (190-300 ms) in the 300 VU stage, when all 5 pods are at their 500m
   limit (HPA shows about 245% of the 50% target the whole time) and requests wait for CPU. So the cause is
   the **pod cap / CPU limit, not slow scaling and not Redis** (Redis used 130m max, hit ratio 99.8%).
   Raising `maxReplicas` or the CPU limit on a real cluster is the next step; here Docker has only 8 CPUs
   and k6 uses part of them.
3. **Kafka.** In the first version one thread waited for an ack per event and about 46% of events were
   dropped under load. After the fix (async `send()` with callbacks, `linger_ms=20`) the load test dropped
   **0** events on all 5 pods. Accuracy check: 1000 GETs gave exactly 1000 views.
4. **POST (5%) and cache misses always go to the single Postgres** (peak 642m of 1 CPU). It is not saturated
   here, but it is the next shared single point once the api scales further. Next: read replica (SIS #3).

### Resilience checks (in Kubernetes, kind)

| Failure | Result |
|---|---|
| Redis scaled to 0 | GET stays 200; first 5 requests 30-440 ms (timeouts 200 ms), then `cache_breaker: open` and 2-7 ms (reads from Postgres); an open breaker lets one probe through every 10 s (about +200 ms). After Redis returned the breaker closed. |
| Kafka scaled to 0 | GET stays 200 (2-40 ms), `kafka_breaker: open`, 10 events counted as dropped; after Kafka returned the breaker closed and counting resumed |
| Postgres scaled to 0 | cached GET: 200; uncached GET: **503** after 0.17 s (3 tries with 50 + 100 ms pauses); POST: 503 after 2.2 s (connect timeout). After Postgres returned: POST 201 again, no restart needed |
| api pods started while Postgres was down | pods became Ready (lazy connection pool), recovered when Postgres came back |

### Problems found and fixed while testing

- `kafka-python 2.0.2` does not import on Python 3.12 -> `kafka-python-ng`.
- Kafka image needs the full KRaft env, not only the advertised listener.
- `producer.send()` inside the request made GET take 2 s when Kafka was down -> background queue + thread.
- One-thread-waits-for-ack producer dropped 46% of events under load -> async send with callbacks.
- Liveness probe (1 s timeout) restarted the api pod under full CPU load -> `timeoutSeconds: 5`, `failureThreshold: 6`.
- Consumer lost its group (heartbeat expired) under CPU starvation -> `session_timeout_ms=30000`, CPU limit 500m.
- DB errors returned 500 -> now 503 `database unavailable`.

## Limits

- **A and B changed two things at once;** C separates them, but C is one run and B has 5x the pods.
- **Closed load model.** k6 `ramping-vus` keeps a fixed number of users: if the server slows down the users wait
  and fewer requests arrive, so latency under overload looks better than with a fixed request rate
  (`constant-arrival-rate`), which was not tested.
- **Only 100 distinct pastes** are read, so the cache hit ratio (99.5-99.8%) is higher than with a realistic,
  long-tail key distribution. The gain from the cache is overstated for real traffic.
- **The view counter is inexact in both directions.** Events are lost when Kafka is down or the queue is full,
  and duplicated when the consumer crashes after the DB write but before the offset commit (at-least-once).
- One-node kind cluster, k6 on the same machine, 2 runs per scenario: good for the A/B comparison and for
  finding the bottleneck, not for absolute capacity numbers.
- The Kafka broker and the consumer are single replicas; Postgres has no persistent volume.

## Conclusion

Both changes matter: the Redis cache (A -> C) gave about 2.7x throughput and 2.2x lower p95 and took the load
off Postgres; the CPU-based HPA (C -> B) gave another 2.9x and 3x. Together: about 213 -> 1650 req/s and
1.31 s -> 0.2 s at p95. The 150 ms target is still missed at 300 VUs because all 5 pods are on their CPU limit.
Next: higher `maxReplicas` / limits on a real cluster, a read replica for cache misses, more consumers and
partitions, and a test with a fixed request rate and many more distinct pastes.
