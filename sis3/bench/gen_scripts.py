#!/usr/bin/env python3
"""Generate pgbench scripts for every schema variant (same logical workload, schema-specific SQL)."""
import os, sys

VARIANTS = {
    # name: (schema, live-condition, expires expr for INSERT)
    "v0":  ("v0",  "(expires_at IS NULL OR expires_at > now())", "NULL"),
    "v1":  ("v1",  "(expires_at IS NULL OR expires_at > now())", "NULL"),
    "v2h": ("v2h", "(expires_at IS NULL OR expires_at > now())", "NULL"),
    "v2r": ("v2r", "expires_at > now()", "'infinity'::timestamptz"),
}

def scripts(schema, live, never):
    s = {}
    # Hot path. Uniform ids: Redis/CDN absorb the hot head, the DB only sees the long tail of cache misses.
    s["get"] = f"""\\set n random(1, 10000000)
SELECT size_bytes, created_at, expires_at, deleted_at FROM {schema}.pastes WHERE id = id_of_fast(:n);
"""
    s["list"] = f"""\\set u random(1, 200000)
SELECT id, created_at, expires_at FROM {schema}.pastes
WHERE user_id = user_uuid(:u) AND deleted_at IS NULL AND {live}
ORDER BY created_at DESC LIMIT 20;
"""
    s["create"] = f"""\\set u random(1, 200000)
\\set r random(0, 99)
\\set sz random(100, 100000)
INSERT INTO {schema}.pastes (id, size_bytes, expires_at, user_id)
VALUES (substr(translate(encode(decode(md5(random()::text), 'hex'), 'base64'), '+/=', 'abc'), 1, 8), :sz,
        CASE WHEN :r < 50 THEN {never} ELSE now() + make_interval(days => :r + 1) END,
        CASE WHEN :r % 3 = 0 THEN NULL ELSE user_uuid(:u) END);
"""
    s["update"] = f"""\\set n random(1, 10000000)
\\set sz random(100, 100000)
UPDATE {schema}.pastes SET updated_at = now(), size_bytes = :sz WHERE id = id_of_fast(:n) AND deleted_at IS NULL;
"""
    s["delete"] = f"""\\set n random(1, 10000000)
UPDATE {schema}.pastes SET deleted_at = now() WHERE id = id_of_fast(:n) AND deleted_at IS NULL;
"""
    return s

if __name__ == "__main__":
    base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scripts")
    for name, (schema, live, never) in VARIANTS.items():
        d = os.path.join(base, name); os.makedirs(d, exist_ok=True)
        for k, v in scripts(schema, live, never).items():
            open(os.path.join(d, k + ".sql"), "w").write(v)
    print("scripts generated:", list(VARIANTS))
