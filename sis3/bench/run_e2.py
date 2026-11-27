#!/usr/bin/env python3
"""E2: SIS #1 workload at the target rates: 1000 RPS reads (95% GET / 5% LIST) + 50 RPS writes
(80% create / 10% update / 10% delete), both open-loop (pgbench -R), run at the same time against one DB."""
import json, subprocess, sys, threading, pgb

def mixed(label, variant, dur=40, warm=5, read_port=5433, write_port=5433, read_clients=32, write_clients=4,
          connect_per_tx=False, read_rate=1000, write_rate=50, read_mix=(("get", 95), ("list", 5))):
    out = {}
    def rd(): out["reads"] = pgb.run(label + "-r", variant, list(read_mix), read_clients, dur, port=read_port,
                                     rate=read_rate, warmup=warm, connect_per_tx=connect_per_tx)
    def wr(): out["writes"] = pgb.run(label + "-w", variant, [("create", 80), ("update", 10), ("delete", 10)],
                                      write_clients, dur, port=write_port, rate=write_rate, warmup=warm,
                                      threads=1, connect_per_tx=connect_per_tx)
    ts = [threading.Thread(target=rd), threading.Thread(target=wr)]
    [t.start() for t in ts]; [t.join() for t in ts]
    return out

if __name__ == "__main__":
    res = {}
    for v in sys.argv[1:]:
        subprocess.run(["./prewarm.sh", v], check=True)
        r = mixed(f"e2-{v}", v, dur=30 if v == "v0" else 40)
        pgb.show(r["reads"]); pgb.show(r["writes"]); res[v] = r
        json.dump(r, open(f"../results/e2_{v}.json", "w"), indent=1)
