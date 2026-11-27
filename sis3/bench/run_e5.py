#!/usr/bin/env python3
"""E5: SIS #1 mixed load on v1. Reads go to the streaming replica (via PgBouncer db pastebin_ro), writes to the primary."""
import json, subprocess, threading, time, pgb
from run_e2 import mixed
subprocess.run(["./prewarm.sh", "v1", "5433"], check=True); subprocess.run(["./prewarm.sh", "v1", "5434"], check=True)
lags = []; stop = False
def sample():
    while not stop:
        o = subprocess.run(["psql","-h","/tmp","-p","5433","-U","postgres","-d","pastebin","-qAt","-c",
            "select coalesce(extract(epoch from replay_lag)*1000,0), pg_wal_lsn_diff(pg_current_wal_lsn(), replay_lsn) from pg_stat_replication"],
            capture_output=True, text=True).stdout.strip().split("|")
        if len(o) == 2 and o[0]: lags.append((float(o[0]), float(o[1])))
        time.sleep(0.5)
t = threading.Thread(target=sample); t.start()
r = mixed("e5-replica", "v1", dur=40, warm=5, read_port=5434, write_port=5433)
stop = True; t.join()
pgb.show(r["reads"]); pgb.show(r["writes"])
l = sorted(x[0] for x in lags); b = sorted(x[1] for x in lags)
r["replay_lag_ms"] = {"p50": l[len(l)//2], "max": l[-1]}; r["lag_bytes_max"] = b[-1]
print("replay lag ms p50/max:", l[len(l)//2], l[-1], " bytes max:", b[-1])
json.dump(r, open("../results/e5_replica.json", "w"), indent=1)
