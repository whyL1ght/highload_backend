#!/usr/bin/env python3
import json, subprocess, pgb
from run_e2 import mixed
R = {}
subprocess.run(["./prewarm.sh", "v0"], check=True)
# E2b: baseline schema, but without LIST traffic -> is the hot path (GET by PK) already fine in v0?
r = mixed("e2b-v0-get-only", "v0", dur=30, warm=5, read_mix=(("get", 1),)); R["e2b_v0_get_only"] = r
pgb.show(r["reads"]); pgb.show(r["writes"])
# E4b: what does ONE new connection cost the app? 1 client, closed loop, reconnect for every query
subprocess.run(["./prewarm.sh", "v1"], check=True)
for name, kw in [("persistent-direct", dict(port=5433)), ("new-conn-direct", dict(port=5433, connect_per_tx=True)),
                 ("persistent-pgbouncer", dict(port=6432)), ("new-conn-pgbouncer", dict(port=6432, connect_per_tx=True))]:
    r = pgb.run("e4b-" + name, "v1", [("get", 1)], clients=1, duration=15, threads=1, warmup=2, **kw); R["e4b_" + name] = r; pgb.show(r)
json.dump(R, open("../results/e2b_e4b.json", "w"), indent=1)
