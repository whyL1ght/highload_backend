#!/usr/bin/env python3
"""E1: one query type at a time, 1 client, closed loop (no rate limit). Shows the raw cost of each query per schema."""
import json, sys, pgb
variant = sys.argv[1]
dur = {"get": 15, "list": 15, "create": 15, "update": 15}
if variant == "v0": dur["list"] = 40   # ~300 ms per query: need time for >100 samples
out = {}
for q in ["get", "list", "create", "update"]:
    r = pgb.run(f"e1-{variant}-{q}", variant, [(q, 1)], clients=1, duration=dur[q], threads=1, warmup=2)
    pgb.show(r); out[q] = r
json.dump(out, open(f"../results/e1_{variant}.json", "w"), indent=1)
