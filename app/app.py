"""Pastebin service for SIS #4: Postgres + Redis cache-aside + Kafka events + resilience."""
import json
import logging
import os
import queue
import random
import string
import threading
import time

import psycopg2.pool
import redis
from flask import Flask, jsonify, request
from kafka import KafkaProducer

from resilience import CircuitBreaker, CircuitOpen, retry

log = logging.getLogger("paste")
logging.basicConfig(level=logging.INFO)

MAX_SIZE = 1024 * 1024
ALPHABET = string.ascii_letters + string.digits
CACHE_TTL = int(os.environ.get("CACHE_TTL", "60"))
TOPIC = "paste-views"

# --- clients, each with a short timeout -------------------------------------
_db_pool = None


def get_pool():
    """Created on first use, so the pod can start before Postgres is ready."""
    global _db_pool
    if _db_pool is None:
        _db_pool = psycopg2.pool.ThreadedConnectionPool(
            1, int(os.environ.get("DB_POOL", "10")),
            host=os.environ.get("DB_HOST", "localhost"), dbname="pastebin",
            user="pastebin", password=os.environ.get("DB_PASSWORD", "pastebin"),
            connect_timeout=2, options="-c statement_timeout=2000")
    return _db_pool


cache = redis.Redis(host=os.environ.get("REDIS_HOST", "localhost"),
                    socket_timeout=0.2, socket_connect_timeout=0.2)
cache_breaker = CircuitBreaker(max_failures=5, reset_after=10)

_producer = None
_worker_started = False
kafka_breaker = CircuitBreaker(max_failures=3, reset_after=15)
stats = {"cache_hit": 0, "cache_miss": 0, "cache_skipped": 0,
         "kafka_sent": 0, "kafka_dropped": 0}

app = Flask(__name__)


@app.errorhandler(psycopg2.Error)
def db_down(e):
    """Database is unavailable even after retries: tell the client to come back later."""
    log.error("database error: %s", e)
    return jsonify(detail="database unavailable"), 503


def producer():
    global _producer
    if _producer is None:
        _producer = KafkaProducer(
            bootstrap_servers=os.environ.get("KAFKA_HOST", "localhost:9092"),
            value_serializer=lambda v: json.dumps(v).encode(),
            request_timeout_ms=1000, max_block_ms=500, retries=0, linger_ms=20)
    return _producer


def db_run(fn):
    """Run fn(cursor) in a transaction. Retry on DB errors."""
    def once():
        pool = get_pool()
        conn = pool.getconn()
        try:
            with conn, conn.cursor() as cur:
                return fn(cur)
        finally:
            pool.putconn(conn)
    return retry(once, attempts=3, pause=0.05)


def new_id():
    return "".join(random.choice(ALPHABET) for _ in range(8))


# --- cache helpers: every failure means "no cache", never an error ----------
def cache_get(key):
    try:
        return cache_breaker.call(lambda: cache.get(key))
    except CircuitOpen:
        stats["cache_skipped"] += 1
    except redis.RedisError:
        log.warning("redis get failed")
    return None


def cache_set(key, value, ttl=CACHE_TTL):
    try:
        cache_breaker.call(lambda: cache.set(key, value, ex=ttl))
    except (CircuitOpen, redis.RedisError):
        pass


def cache_delete(key):
    try:
        cache_breaker.call(lambda: cache.delete(key))
    except (CircuitOpen, redis.RedisError):
        pass


_events = queue.Queue(maxsize=1000)


def _on_ok(_):
    stats["kafka_sent"] += 1
    kafka_breaker.record_success()


def _on_err(_):
    stats["kafka_dropped"] += 1
    kafka_breaker.record_failure()


def _kafka_worker():
    """Background thread: the request never waits for Kafka. send() is async (batched),
    so one thread keeps up; the result comes in callbacks, which also feed the breaker."""
    while True:
        pid = _events.get()
        if kafka_breaker.state == "open":      # Kafka is down: do not even try
            stats["kafka_dropped"] += 1
            continue
        try:
            fut = producer().send(TOPIC, {"id": pid, "ts": time.time()})
            fut.add_callback(_on_ok)
            fut.add_errback(_on_err)
        except Exception:
            _on_err(None)


def send_view_event(pid):
    """Put the event in a queue. If the queue is full (Kafka is slow or down) drop it."""
    global _worker_started
    if not _worker_started:
        _worker_started = True
        threading.Thread(target=_kafka_worker, daemon=True).start()
    try:
        _events.put_nowait(pid)
    except queue.Full:
        stats["kafka_dropped"] += 1


# --- endpoints ----------------------------------------------------------------
@app.get("/healthz")
def healthz():
    return "ok"


@app.get("/stats")
def get_stats():
    return jsonify(**stats, cache_breaker=cache_breaker.state, kafka_breaker=kafka_breaker.state)


@app.post("/pastes")
def create_paste():
    body = request.get_json(force=True)
    content = body.get("content", "")
    if len(content.encode()) > MAX_SIZE:
        return jsonify(detail="content is too big (max 1 MB)"), 413
    ttl = int(body.get("ttl_seconds", 0))
    expires_at = int(time.time()) + ttl if ttl > 0 else 0
    pid = new_id()
    db_run(lambda cur: cur.execute(
        "INSERT INTO pastes(id, content, expires_at) VALUES (%s, %s, %s)",
        (pid, content, expires_at)))
    return jsonify(id=pid, expires_at=expires_at), 201


@app.get("/pastes/<pid>")
def get_paste(pid):
    key = "paste:" + pid
    raw = cache_get(key)                       # 1. try the cache
    if raw is not None:
        stats["cache_hit"] += 1
        data = json.loads(raw)
    else:                                      # 2. miss (or Redis down) -> database
        stats["cache_miss"] += 1
        row = db_run(lambda cur: (cur.execute(
            "SELECT content, created_at, expires_at FROM pastes WHERE id=%s AND deleted=false",
            (pid,)), cur.fetchone())[1])
        if row is None:
            return jsonify(detail="paste not found"), 404
        data = {"content": row[0], "created_at": int(row[1].timestamp()), "expires_at": row[2]}
        cache_set(key, json.dumps(data))       # 3. fill the cache
    if data["expires_at"] and time.time() > data["expires_at"]:
        return jsonify(detail="paste expired"), 410
    send_view_event(pid)                       # async: counted by the consumer
    return jsonify(data)


@app.delete("/pastes/<pid>")
def delete_paste(pid):
    db_run(lambda cur: cur.execute("UPDATE pastes SET deleted=true WHERE id=%s", (pid,)))
    cache_delete("paste:" + pid)               # invalidate
    return "", 204


@app.get("/pastes/<pid>/views")
def views(pid):
    row = db_run(lambda cur: (cur.execute(
        "SELECT views FROM pastes WHERE id=%s", (pid,)), cur.fetchone())[1])
    if row is None:
        return jsonify(detail="paste not found"), 404
    return jsonify(id=pid, views=row[0])
