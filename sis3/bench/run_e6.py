#!/usr/bin/env python3
"""E6: partition granularity (none / weekly / daily) and cleanup method (batched DELETE vs DETACH+DROP PARTITION).
3M rows whose TTL is spread over 4 weeks (half already expired). Cleanup = remove everything expired, then VACUUM."""
import datetime as dt, json, os, subprocess, time, pgb

PSQL = ["psql", "-h", "/tmp", "-p", "5433", "-U", "postgres", "-d", "pastebin", "-qAt", "-v", "ON_ERROR_STOP=1", "-c"]
def sql(q): return subprocess.run(PSQL + [q], capture_output=True, text=True, check=True).stdout.strip()
ROWS = 3_000_000
now = dt.datetime.now(dt.timezone.utc)
base = (now - dt.timedelta(days=14)); base = (base - dt.timedelta(days=base.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
iso = lambda d: d.strftime("%Y-%m-%d %H:%M:%S+00")

def build(case):
    sql("DROP SCHEMA IF EXISTS pt CASCADE; CREATE SCHEMA pt; GRANT USAGE ON SCHEMA pt TO app")
    cols = "id varchar(8) NOT NULL, size_bytes int NOT NULL, created_at timestamptz NOT NULL, expires_at timestamptz NOT NULL, user_id uuid"
    if case == "none":
        sql(f"CREATE TABLE pt.t ({cols}, PRIMARY KEY (id)) WITH (autovacuum_enabled=false)")
        parts = []
    else:
        sql(f"CREATE TABLE pt.t ({cols}, PRIMARY KEY (id, expires_at)) PARTITION BY RANGE (expires_at)")
        step = dt.timedelta(days=7 if case == "week" else 1)
        parts, d = [], base
        while d < base + dt.timedelta(days=28):
            parts.append((f"p_{d:%Y%m%d}", d, d + step))
            sql(f"CREATE TABLE pt.p_{d:%Y%m%d} PARTITION OF pt.t FOR VALUES FROM ('{iso(d)}') TO ('{iso(d+step)}') WITH (autovacuum_enabled=false)")
            d += step
    sql("CREATE INDEX ON pt.t (expires_at)")
    sql(f"""INSERT INTO pt.t SELECT id_of_fast(n), 5000, now(), '{iso(base)}'::timestamptz + random() * interval '28 days',
            user_uuid(1 + n % 200000) FROM generate_series(1, {ROWS}) n""")
    sql("GRANT SELECT ON pt.t TO app")
    sql("ANALYZE pt.t")
    return parts

def timed(f):
    t = time.time(); r = f(); return r, round(time.time() - t, 2)

def purge_delete():
    return int(sql("CALL public.purge_expired('pt.t', 1000)").split()[0])

def purge_drop(parts):
    n = 0; cut = dt.datetime.now(dt.timezone.utc)
    for name, lo, hi in parts:
        if hi <= cut:
            n += int(sql(f"SELECT count(*) FROM (SELECT id FROM pt.{name}) s"))       # ids for the S3 delete
            sql(f"ALTER TABLE pt.t DETACH PARTITION pt.{name} CONCURRENTLY"); sql(f"DROP TABLE pt.{name}")
    n += int(sql("CALL public.purge_expired('pt.t', 1000)").split()[0])                 # partly expired partition
    return n

os.makedirs("scripts/pt", exist_ok=True)
open("scripts/pt/get.sql", "w").write("\\set n random(1, %d)\nSELECT size_bytes, created_at, expires_at FROM pt.t WHERE id = id_of_fast(:n);\n" % ROWS)
out = {}
for case in ["none", "week", "day"]:
    parts = build(case)
    r = pgb.run(f"e6-get-{case}", "pt", [("get", 1)], clients=1, duration=15, threads=1, warmup=2)
    g = r["scripts"]["get"]; out[f"get_{case}"] = g
    print(f"{case:5s} GET p50/p95/p99 = {g['p50']}/{g['p95']}/{g['p99']} ms  partitions={len(parts)}", flush=True)
    for method in (["delete"] if case == "none" else ["delete", "drop"]):
        if method == "drop" or case != "none":
            if not (case != "none" and method == "delete"): pass
        if method == "drop" or (case != "none" and method == "delete" and False): pass
        if method == "delete" and case != "none" and out.get(f"purge_{case}_delete"): pass
        if method == "drop": parts = build(case)  # fresh table
        elif case != "none" and method == "delete": parts = parts  # reuse table built for GET test
        expired = int(sql("SELECT count(*) FROM pt.t WHERE expires_at < now()"))
        rows, secs = timed(lambda: purge_delete() if method == "delete" else purge_drop(parts))
        _, vsecs = timed(lambda: sql("VACUUM (ANALYZE) pt.t"))
        size = sql("SELECT pg_size_pretty(sum(pg_total_relation_size(c.oid))) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='pt' AND c.relkind IN ('r') ")
        left = int(sql("SELECT count(*) FROM pt.t"))
        out[f"purge_{case}_{method}"] = {"expired": expired, "rows": rows, "purge_s": secs, "vacuum_s": vsecs, "size_after": size, "rows_left": left}
        print(f"{case:5s} {method:6s} expired={expired} purged={rows} purge={secs}s vacuum={vsecs}s total={round(secs+vsecs,2)}s size_after={size} left={left}", flush=True)
json.dump(out, open("../results/e6_partition_cleanup.json", "w"), indent=1)
