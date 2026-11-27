#!/usr/bin/env python3
"""E4: connection pooling. Same schema (v1), same SIS #1 mixed workload; only the way the app talks to PostgreSQL changes."""
import json, subprocess, pgb
from run_e2 import mixed

R = {}
subprocess.run(["./prewarm.sh", "v1"], check=True)
cases = [
  ("p1-conn-per-request-direct", dict(read_clients=32, connect_per_tx=True)),             # Django default CONN_MAX_AGE=0
  ("p2-200-persistent-direct",   dict(read_clients=200)),                                 # many app workers, no pooler
  ("p3-pgbouncer-200-clients",   dict(read_clients=200, read_port=6432, write_port=6432)),
  ("p4-pgbouncer-conn-per-req",  dict(read_clients=32, read_port=6432, write_port=6432, connect_per_tx=True)),
]
for name, kw in cases:
    r = mixed("e4-" + name, "v1", dur=30, warm=5, **kw); R[name] = r
    pgb.show(r["reads"]); pgb.show(r["writes"])
# saturation: closed loop (no rate limit), GET only
for name, kw in [("sat-direct-200", dict(clients=200, port=5433)), ("sat-direct-16", dict(clients=16, port=5433)),
                 ("sat-pgbouncer-200", dict(clients=200, port=6432))]:
    r = pgb.run("e4-" + name, "v1", [("get", 1)], duration=30, warmup=5, **kw); R[name] = r; pgb.show(r)
json.dump(R, open("../results/e4_pooling.json", "w"), indent=1)
