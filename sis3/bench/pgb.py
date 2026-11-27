"""Tiny pgbench wrapper: runs pgbench with per-transaction logs and computes p50/p95/p99 per script."""
import glob, os, subprocess, tempfile, shutil, re, json, sys

BASE = os.path.dirname(os.path.abspath(__file__))

def pct(sorted_list, p):
    if not sorted_list: return None
    i = min(len(sorted_list) - 1, int(len(sorted_list) * p / 100))
    return sorted_list[i]

def run(label, variant, mix, clients, duration, port=5433, rate=None, connect_per_tx=False,
        host="127.0.0.1", db="pastebin", threads=2, warmup=0, cpu=None, extra=(), side=None, env_extra=None):
    """mix: list of (script_name, weight). Returns dict with per-script stats (ms)."""
    d = tempfile.mkdtemp(prefix="pgb_")
    prefix = os.path.join(d, "log")
    cmd = ["pgbench", "-n", "-M", "prepared" if port not in (6432,) else "prepared", "-h", host, "-p", str(port), "-U", "app",
           "-c", str(clients), "-j", str(threads), "-T", str(duration + warmup), "-l", "--log-prefix=" + prefix,
           "--max-tries=1"]
    if rate: cmd += ["-R", str(rate)]
    if connect_per_tx: cmd += ["-C"]
    for name, w in mix:
        cmd += ["-f", f"{BASE}/scripts/{variant}/{name}.sql@{w}"]
    cmd += list(extra) + [db]
    if cpu: cmd = ["taskset", "-c", cpu] + cmd
    env = dict(os.environ, PGPASSWORD="app", **(env_extra or {}))
    window = None; side_result = None
    if side is None:
        out = subprocess.run(cmd, capture_output=True, text=True, env=env)
    else:
        # run `side()` (e.g. the cleanup job) while the load is running; only transactions finished inside the side window count
        import time
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        time.sleep(warmup)
        w0 = time.time(); side_result = side(); w1 = time.time()
        window = (w0, w1); duration = w1 - w0
        time.sleep(0.5)
        proc.send_signal(2)   # SIGINT: pgbench stops gracefully and flushes its per-transaction logs
        so, se = proc.communicate()
        out = subprocess.CompletedProcess(cmd, proc.returncode, so, se)
    names = [n for n, _ in mix]
    lat = {n: [] for n in names}; lag = {n: [] for n in names}
    t0 = None
    rows = []
    for f in glob.glob(prefix + "*"):
        for line in open(f):
            p = line.split()
            if len(p) < 6: continue
            rows.append((int(p[4]) * 1_000_000 + int(p[5]), int(p[3]), int(p[2]), int(p[6]) if len(p) > 6 else 0))
    if rows:
        t0 = min(r[0] for r in rows)
        for ts, sno, l, g in rows:
            if window:
                if not (window[0] * 1e6 <= ts <= window[1] * 1e6): continue
            elif (ts - t0) / 1e6 < warmup: continue
            lat[names[sno]].append((l + g) / 1000.0); lag[names[sno]].append(g / 1000.0)  # response time = service time + schedule lag (no coordinated omission)
    shutil.rmtree(d, ignore_errors=True)
    res = {"side_result": side_result, "label": label, "variant": variant, "clients": clients, "rate": rate, "duration": duration,
           "port": port, "connect_per_tx": connect_per_tx, "scripts": {}}
    for n in names:
        v = sorted(lat[n])
        if not v: res["scripts"][n] = {"n": 0}; continue
        res["scripts"][n] = {"n": len(v), "tps": round(len(v) / duration, 1),
            "mean": round(sum(v) / len(v), 3), "p50": round(pct(v, 50), 3), "p95": round(pct(v, 95), 3),
            "p99": round(pct(v, 99), 3), "max": round(v[-1], 2),
            "lag_p99": round(pct(sorted(lag[n]), 99), 3)}
    allv = sorted(x for n in names for x in lat[n])
    if allv:
        res["all"] = {"n": len(allv), "tps": round(len(allv) / duration, 1), "p50": round(pct(allv, 50), 3),
                      "p95": round(pct(allv, 95), 3), "p99": round(pct(allv, 99), 3), "max": round(allv[-1], 2)}
    m = re.search(r"latency average = ([\d.]+) ms", out.stdout)
    res["pgbench_latency_avg"] = float(m.group(1)) if m else None
    res["stderr"] = out.stderr.strip()[-300:] if out.returncode else ""
    return res

def show(r):
    print(f"[{r['label']}] clients={r['clients']} rate={r['rate']} port={r['port']} C={r['connect_per_tx']}"
          + (f"  ERR {r['stderr']}" if r.get('stderr') else ""))
    for n, s in r["scripts"].items():
        if s["n"]:
            print(f"   {n:7s} n={s['n']:6d} tps={s['tps']:7.1f} mean={s['mean']:8.3f} p50={s['p50']:8.3f} "
                  f"p95={s['p95']:8.3f} p99={s['p99']:8.3f} max={s['max']:9.2f} lag99={s['lag_p99']}")
    if "all" in r:
        a = r["all"]; print(f"   ALL     n={a['n']:6d} tps={a['tps']:7.1f} p50={a['p50']} p95={a['p95']} p99={a['p99']}  (pgbench avg={r['pgbench_latency_avg']})")
