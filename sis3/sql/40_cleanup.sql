-- Cleanup worker (SIS #1 "TTL and Delete -> Active: background job").
-- Deletes expired rows in batches and commits after every batch, so locks and WAL stay small.
-- RETURNING ids are what the worker would use to delete the objects from S3.
CREATE OR REPLACE PROCEDURE public.purge_expired(tbl regclass, batch int DEFAULT 1000, INOUT total bigint DEFAULT 0)
LANGUAGE plpgsql AS $$
DECLARE n bigint;
BEGIN
  LOOP
    EXECUTE format($q$WITH d AS (DELETE FROM %s WHERE id IN
                       (SELECT id FROM %s WHERE expires_at < now() ORDER BY expires_at LIMIT %s) RETURNING id)
                       SELECT count(*) FROM d$q$, tbl, tbl, batch) INTO n;
    total := total + n;
    COMMIT;
    EXIT WHEN n = 0;
  END LOOP;
END $$;

-- Range-partitioned variant (run by the worker as separate statements, CONCURRENTLY cannot run inside a function):
--   SELECT id FROM v2r.pastes_d1125;                                   -- ids for the S3 delete
--   ALTER TABLE v2r.pastes DETACH PARTITION v2r.pastes_d1125 CONCURRENTLY;   -- does not block readers
--   DROP TABLE v2r.pastes_d1125;                                       -- instant, no dead rows, no VACUUM
--   CALL public.purge_expired('v2r.pastes_d1126');                     -- only the current partition needs batched DELETE
