-- Synthetic data for the SIS #1 workload: 10M pastes, 200k users.
-- id_of(n): bijection n -> 8-char base62 id (random-looking, unique, reproducible),
-- so the benchmark can compute an existing id from a random number n without a lookup.
CREATE OR REPLACE FUNCTION id_of(n bigint) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT string_agg(substr('0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ',
         ((((n * 548938111233) % 218340105584896) / (62::bigint ^ k)::bigint) % 62)::int + 1, 1), '' ORDER BY k DESC)
  FROM generate_series(0, 7) AS k
$$;

CREATE OR REPLACE FUNCTION user_uuid(u int) RETURNS uuid
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$ SELECT md5('user' || u)::uuid $$;

SELECT setseed(0.42);

DROP TABLE IF EXISTS seed;
CREATE UNLOGGED TABLE seed AS
SELECT n::int AS n,
       CASE WHEN random() < 0.30 THEN NULL                       -- 30% anonymous
            ELSE 1 + floor(200000 * power(random(), 1.5))::int   -- mild skew: some power users
       END AS user_num,
       (100 + floor(10000 * -ln(1 - random())))::int AS size_bytes,  -- mean ~10 KB
       random() AS r_exp, random() AS r_del, random() AS r_cr
FROM generate_series(1, 10000000) n;

ALTER TABLE seed ADD COLUMN expires_at timestamptz, ADD COLUMN created_at timestamptz,
                 ADD COLUMN deleted_at timestamptz;
UPDATE seed SET
  expires_at = CASE WHEN r_exp < 0.50 THEN NULL                                   -- 50% never expire
                    WHEN r_exp < 0.54 THEN now() - random() * interval '2 days'   -- 4% expired, not yet cleaned
                    ELSE now() + random() * interval '365 days' END;
UPDATE seed SET
  created_at = LEAST(now() - random() * interval '90 days',
                     COALESCE(expires_at, now()) - interval '1 hour'),
  deleted_at = CASE WHEN r_del < 0.03 THEN now() - random() * interval '30 days' END;  -- 3% soft-deleted
ALTER TABLE seed DROP COLUMN r_exp, DROP COLUMN r_del, DROP COLUMN r_cr;
ANALYZE seed;
