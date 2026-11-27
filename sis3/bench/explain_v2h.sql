\set QUIET on
SET search_path = v2h, public;
SET max_parallel_workers_per_gather = 2;
\echo '=== Q1 GET paste by id (hot path, ~95% of reads) ==='
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, SUMMARY ON)
SELECT size_bytes, created_at, expires_at, deleted_at FROM pastes WHERE id = id_of_fast(4242424);
\echo
\echo '=== Q2 LIST my pastes (login only), median user ==='
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, SUMMARY ON)
SELECT id, created_at, expires_at FROM pastes
WHERE user_id = user_uuid(100000) AND deleted_at IS NULL AND (expires_at IS NULL OR expires_at > now())
ORDER BY created_at DESC LIMIT 20;
\echo
\echo '=== Q3 CLEANUP: find expired rows (oldest 1000, what the cleanup worker needs) ==='
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, SUMMARY ON)
SELECT id FROM pastes WHERE expires_at < now() ORDER BY expires_at LIMIT 1000;
\echo
\echo '=== Q4 CREATE ==='
BEGIN;
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, SUMMARY ON)
INSERT INTO pastes (id, size_bytes, expires_at, user_id) VALUES ('zzzzzzz1', 5000, now() + interval '1 day', user_uuid(100000));
ROLLBACK;
\echo
\echo '=== Q5 soft DELETE ==='
BEGIN;
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, SUMMARY ON)
UPDATE pastes SET deleted_at = now() WHERE id = id_of_fast(777) AND user_id = (SELECT user_id FROM pastes WHERE id = id_of_fast(777));
ROLLBACK;
