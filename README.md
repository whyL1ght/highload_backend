# Pastebin: Scale-out and Resilience (SIS #4)

Extends the Paste service from SIS #1-#3 with caching, async processing, resilience patterns,
Kubernetes deployment with autoscaling, and a load test.

## What was added

| Part | Implementation | File |
|---|---|---|
| Source of truth | PostgreSQL (shared by all pods; SIS #2 in-memory store would break with >1 pod) | `app/init.sql` |
| Cache | Redis, **cache-aside** for `GET /pastes/{id}`, TTL 60 s, invalidated on `DELETE` | `app/app.py` |
| Async | Kafka topic `paste-views`: API sends one event per read, **one consumer** counts views in batches | `app/consumer.py` |
| Resilience | timeouts, retry with growing pause, circuit breaker, degradation without Redis/Kafka | `app/resilience.py`, `app/app.py` |
| Kubernetes | one `api` Deployment + HPA (CPU 50%, 1-5 pods), Postgres/Redis/Kafka/consumer | `k8s/` |
| Load test | one k6 scenario with ramp-up (20 -> 100 -> 300 VUs) | `loadtest/k6.js` |

```mermaid
flowchart LR
    C[Client / k6] --> S[Service api<br/>HPA 1-5 pods]
    S -->|1. GET key| R[(Redis)]
    S -->|2. on miss| P[(PostgreSQL)]
    S -.->|view event| K[[Kafka paste-views]]
    K --> W[consumer] -->|views += n| P
```

## Resilience patterns

| Pattern | Where | Setting |
|---|---|---|
| Timeout | Redis 200 ms, Postgres connect 2 s / statement 2 s, Kafka send 1 s | clients in `app.py` |
| Retry with pause | every DB call, 3 tries, pause 50 ms -> 100 ms | `retry()` |
| Circuit breaker | Redis (5 failures -> open 10 s), Kafka (3 failures -> open 15 s) | `CircuitBreaker` |
| Degradation | Redis down: read from Postgres. Kafka down: drop the view event. Reads keep working. | `cache_get`, `send_view_event` |

Retries are used only for DB calls (reads and the insert with a fresh random id), not for Redis/Kafka:
a slow cache must not make the request slower, so we skip it instead.

## Run locally (Docker Compose)

```bash
docker compose up --build
curl -XPOST localhost:8000/pastes -d '{"content":"hello"}'      # -> {"id":"abc12345",...}
curl localhost:8000/pastes/abc12345
curl localhost:8000/pastes/abc12345/views                        # counted by Kafka consumer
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
Metrics-server is required for the CPU-based HPA. Results and analysis: [REPORT.md](REPORT.md).

Note: view events go to an in-memory queue sent by a background thread, so GET never waits for Kafka.
If Kafka is down or the queue (1000) is full, events are dropped on purpose: the view counter is then approximate.
