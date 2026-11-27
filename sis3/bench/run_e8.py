#!/usr/bin/env python3
"""E8: replica vs no replica, same SIS #1 load (1000 RPS read + 50 RPS write) on v1.
Primary is pinned to CPU0 and the replica to CPU1 (like two servers). Optional background job on the primary
(a heavy 'report' query: full scan of 10M rows, one connection) shows read isolation."""
import json, subprocess, threading, pgb
from run_e2 import mixed

def pin(datadir, cpu):
    pid = open(f"{datadir}/postmaster.pid").readline().strip()
    subprocess.run(["taskset", "-a", "-cp", str(cpu), pid], check=True, capture_output=True)
pin("/home/claude/pg/primary", 0); pin("/home/claude/pg/replica", 1)
for p in ("5433", "5434"): subprocess.run(["./prewarm.sh", "v1", p], check=True)
subprocess.run(["./prewarm.sh", "v0", "5433"], check=True)

def scenario(name, read_port, job):
    box = {}
    t = None
    if job:
        t = threading.Thread(target=lambda: box.update(job=pgb.run(name + "-job", "job", [("job", 1)], 1, 50, threads=1,
                 env_extra={"PGOPTIONS": "-c max_parallel_workers_per_gather=0"})))
        t.start()
    r = mixed(name, "v1", dur=40, warm=5, read_port=read_port, write_port=5433)
    if t: t.join(); r["job"] = box["job"]
    return r

R = {}
for name, port, job in [("no-replica-idle", 5433, False), ("replica-idle", 5434, False),
                        ("no-replica-job", 5433, True), ("replica-job", 5434, True)]:
    r = scenario("e8-" + name, port, job); R[name] = r
    a, w = r["reads"]["all"], r["writes"]["all"]
    jn = r["job"]["scripts"]["job"]["n"] if job else "-"
    print(f"{name:16s} reads: {a['tps']:6.1f} RPS p50={a['p50']:7.3f} p95={a['p95']:7.3f} p99={a['p99']:7.3f} | "
          f"writes p99={w['p99']:7.3f} | background job runs={jn}", flush=True)
json.dump(R, open("../results/e8_replica_compare.json", "w"), indent=1)
