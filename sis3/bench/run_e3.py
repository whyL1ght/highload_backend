#!/usr/bin/env python3
"""E3: purge ~400k expired rows (4% of table) while the service keeps answering GET at 1000 RPS."""
import json, subprocess, sys, time, pgb

PSQL = ["psql", "-h", "/tmp", "-p", "5433", "-U", "postgres", "-d", "pastebin", "-qAt", "-v", "ON_ERROR_STOP=1", "-c"]
def sql(q): return subprocess.run(PSQL + [q], capture_output=True, text=True, check=True).stdout.strip()

RESTORE_V2R = """
CREATE TABLE IF NOT EXISTS v2r.pastes_past PARTITION OF v2r.pastes FOR VALUES FROM (MINVALUE) TO ('2026-11-25 00:00+00');
CREATE TABLE IF NOT EXISTS v2r.pastes_d1125 PARTITION OF v2r.pastes FOR VALUES FROM ('2026-11-25 00:00+00') TO ('2026-11-26 00:00+00');
"""

def restore(variant):
    if variant == "v2r":
        sql(RESTORE_V2R)
        sql("INSERT INTO v2r.pastes SELECT id,size_bytes,created_at,updated_at,COALESCE(expires_at,'infinity'),deleted_at,user_id FROM public.expired_snap ON CONFLICT DO NOTHING")
    else:
        sql(f"INSERT INTO {variant}.pastes SELECT * FROM public.expired_snap ON CONFLICT DO NOTHING")
    sql(f"VACUUM (ANALYZE) {variant}.pastes")

def purge(variant):
    t = time.time()
    total = 0
    if variant == "v2r":
        for p in ["pastes_past", "pastes_d1125"]:
            total += int(sql(f"SELECT count(*) FROM (SELECT id FROM v2r.{p}) s"))      # ids for the S3 delete
            sql(f"ALTER TABLE v2r.pastes DETACH PARTITION v2r.{p} CONCURRENTLY")
            sql(f"DROP TABLE v2r.{p}")
        total += int(sql("CALL public.purge_expired('v2r.pastes_d1126', 1000)").split()[0])
    else:
        total = int(sql(f"CALL public.purge_expired('{variant}.pastes', 1000)").split()[0])
    return {"rows": total, "seconds": round(time.time() - t, 2)}

if __name__ == "__main__":
    variant = sys.argv[1]
    restore(variant)
    subprocess.run(["./prewarm.sh", variant], check=True)
    cnt = sql(f"SELECT count(*) FROM {variant}.pastes WHERE expires_at < now()")
    r = pgb.run(f"e3-{variant}", variant, [("get", 1)], clients=16, duration=600, rate=1000, warmup=3, side=lambda: purge(variant))
    r["expired_before"] = int(cnt)
    r["expired_after"] = int(sql(f"SELECT count(*) FROM {variant}.pastes WHERE expires_at < now()"))
    pgb.show(r); print("   cleanup:", r["side_result"], "expired before/after:", r["expired_before"], r["expired_after"])
    json.dump(r, open(f"../results/e3_{variant}.json", "w"), indent=1)
