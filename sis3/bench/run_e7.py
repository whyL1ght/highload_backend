#!/usr/bin/env python3
"""E7: the slowest query that an index cannot fix: "List my pastes" with a total count / deep pages.
Compares: COUNT(*), OFFSET paging, keyset paging (cursor = watermark), and a counter column (flag)."""
import json, os, subprocess, pgb

PSQL = ["psql", "-h", "/tmp", "-p", "5433", "-U", "postgres", "-d", "pastebin", "-qAt", "-v", "ON_ERROR_STOP=1", "-c"]
def sql(q): return subprocess.run(PSQL + [q], capture_output=True, text=True, check=True).stdout.strip()

# users: heavy (max pastes) and a typical one
sql("ALTER TABLE v1.users ADD COLUMN IF NOT EXISTS paste_count int NOT NULL DEFAULT 0")
sql("""UPDATE v1.users u SET paste_count = c.n FROM (SELECT user_id, count(*) n FROM v1.pastes
       WHERE deleted_at IS NULL GROUP BY user_id) c WHERE c.user_id = u.id""")
sql("VACUUM (ANALYZE) v1.users"); sql("VACUUM (ANALYZE) v1.pastes")
heavy, heavy_n = sql("SELECT user_id, count(*) FROM v1.pastes WHERE deleted_at IS NULL AND user_id IS NOT NULL GROUP BY 1 ORDER BY 2 DESC LIMIT 1").split("|")
typ = sql("SELECT user_uuid(100000)")
cur = sql(f"SELECT created_at FROM v1.pastes WHERE user_id='{heavy}' AND deleted_at IS NULL ORDER BY created_at DESC OFFSET 1979 LIMIT 1")
print("heavy user has", heavy_n, "live pastes; cursor for page 100 =", cur, flush=True)

LIVE = "deleted_at IS NULL AND (expires_at IS NULL OR expires_at > now())"
def q(u, body): return f"SELECT {body} FROM v1.pastes WHERE user_id = '{u}' AND {LIVE}"
Q = {
 "count":        lambda u: q(u, "count(*)") + ";",
 "page1_offset": lambda u: q(u, "id, created_at, expires_at") + " ORDER BY created_at DESC LIMIT 20 OFFSET 0;",
 "page100_off":  lambda u: q(u, "id, created_at, expires_at") + " ORDER BY created_at DESC LIMIT 20 OFFSET 1980;",
 "page100_key":  lambda u: q(u, "id, created_at, expires_at") + f" AND created_at < '{cur}' ORDER BY created_at DESC LIMIT 20;",
 "counter_read": lambda u: f"SELECT paste_count FROM v1.users WHERE id = '{u}';",
}
os.makedirs("scripts/lst", exist_ok=True)
res = {}
for who, u in [("heavy", heavy), ("typical", typ)]:
    for name, f in Q.items():
        if who == "typical" and name == "page100_key": continue
        open("scripts/lst/%s.sql" % name, "w").write(f(u) + "\n")
        r = pgb.run(f"e7-{who}-{name}", "lst", [(name, 1)], clients=1, duration=10, threads=1, warmup=2)
        s = r["scripts"][name]; res[f"{who}_{name}"] = s
        print(f"{who:8s} {name:13s} p50={s['p50']:8.3f} p95={s['p95']:8.3f} p99={s['p99']:8.3f} ms (n={s['n']})", flush=True)

# cost of keeping the counter: create with and without the UPDATE of users.paste_count, 1 client and 8 clients on ONE hot user
mk = lambda cnt, user: ("BEGIN;\nINSERT INTO v1.pastes (id, size_bytes, user_id) VALUES (substr(translate(encode(decode(md5(random()::text),'hex'),'base64'),'+/=','abc'),1,8), 5000, '%s');\n" % user
      + ("UPDATE v1.users SET paste_count = paste_count + 1 WHERE id = '%s';\n" % user if cnt else "") + "END;\n")
for name, cnt, user, c in [("create_plain", 0, typ, 1), ("create_counter", 1, typ, 1),
                           ("create_plain_hot8", 0, heavy, 8), ("create_counter_hot8", 1, heavy, 8)]:
    open("scripts/lst/%s.sql" % name, "w").write(mk(cnt, user))
    r = pgb.run(f"e7-{name}", "lst", [(name, 1)], clients=c, duration=10, threads=min(c, 2), warmup=2)
    s = r["scripts"][name]; s["tps"] = round(s["n"] / 10, 0); res[name] = s
    print(f"{name:20s} clients={c} tps={s['tps']:7.0f} p50={s['p50']:7.3f} p95={s['p95']:7.3f} p99={s['p99']:7.3f} ms", flush=True)
json.dump(res, open("../results/e7_list_count.json", "w"), indent=1)
