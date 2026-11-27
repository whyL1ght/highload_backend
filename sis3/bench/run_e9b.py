#!/usr/bin/env python3
"""E9b: BEFORE vs AFTER at a load the baseline can still carry: 20 RPS read (5% LIST = 1 LIST/s) + 50 RPS write."""
import json, subprocess
from run_e2 import mixed
R = {}
for v in ["v0", "v1"]:
    subprocess.run(["./prewarm.sh", v], check=True)
    r = mixed(f"e9b-{v}", v, dur=60, warm=5, read_rate=20, write_rate=50, read_clients=8)
    R[v] = r
    a, g, l, w = r["reads"]["all"], r["reads"]["scripts"]["get"], r["reads"]["scripts"]["list"], r["writes"]["all"]
    print(f"{v} reads {a['tps']:5.1f} RPS p50={a['p50']:8.3f} p95={a['p95']:8.3f} p99={a['p99']:8.3f} | GET p50={g['p50']} p99={g['p99']} | LIST n={l['n']} p50={l['p50']} p99={l['p99']} | writes {w['tps']} RPS p50={w['p50']} p95={w['p95']} p99={w['p99']}", flush=True)
json.dump(R, open("../results/e9b_normal_load.json", "w"), indent=1)
