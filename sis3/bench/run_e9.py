#!/usr/bin/env python3
"""E9: (a) BEFORE vs AFTER under a load the baseline can carry (100 RPS read + 50 RPS write);
(b) cost of the indexes on hard DELETE of one paste."""
import json, subprocess, pgb
from run_e2 import mixed
R = {}
for v in ["v0", "v1"]:
    subprocess.run(["./prewarm.sh", v], check=True)
    r = mixed(f"e9-{v}", v, dur=40, warm=5, read_rate=100, write_rate=50, read_clients=16)
    R[f"normal_{v}"] = r
    a, g, l, w = r["reads"]["all"], r["reads"]["scripts"]["get"], r["reads"]["scripts"]["list"], r["writes"]["all"]
    print(f"{v} reads {a['tps']:6.1f} RPS p50={a['p50']:8.3f} p95={a['p95']:8.3f} p99={a['p99']:8.3f} | GET p99={g['p99']} LIST p50={l['p50']} p99={l['p99']} | writes p50={w['p50']} p95={w['p95']} p99={w['p99']}", flush=True)
for v in ["v0", "v1"]:
    subprocess.run(["./prewarm.sh", v], check=True)
    r = pgb.run(f"e9-hdel-{v}", v, [("hdelete", 1)], clients=1, duration=15, threads=1, warmup=2)
    s = r["scripts"]["hdelete"]; R[f"hdelete_{v}"] = s
    print(f"{v} hard DELETE by id: p50={s['p50']} p95={s['p95']} p99={s['p99']} ms  ({s['n']} samples)", flush=True)
json.dump(R, open("../results/e9_normal_load_and_delete.json", "w"), indent=1)
