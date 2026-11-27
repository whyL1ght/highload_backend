-- STEP 2b (partitioning): RANGE(expires_at). Cleanup of expired data = DROP PARTITION (no DELETE, no bloat).
-- Price: partition key must be in the PK -> PK(id, expires_at), so id is NOT globally unique in the DB,
-- and GET by id has to probe the PK index of every partition. "never" is stored as 'infinity' (NOT NULL).
DROP SCHEMA IF EXISTS v2r CASCADE;
CREATE SCHEMA v2r;
SET search_path = v2r, public;

CREATE TABLE users (LIKE v0.users INCLUDING ALL);
INSERT INTO users SELECT * FROM v0.users;

CREATE TABLE pastes (
  id         varchar(8) NOT NULL,
  size_bytes int NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL DEFAULT 'infinity',
  deleted_at timestamptz,
  user_id    uuid,
  PRIMARY KEY (id, expires_at)
) PARTITION BY RANGE (expires_at);
CREATE TABLE pastes_past     PARTITION OF pastes FOR VALUES FROM (MINVALUE) TO ('2026-11-25 00:00+00');
CREATE TABLE pastes_d1125    PARTITION OF pastes FOR VALUES FROM ('2026-11-25 00:00+00') TO ('2026-11-26 00:00+00');
CREATE TABLE pastes_d1126    PARTITION OF pastes FOR VALUES FROM ('2026-11-26 00:00+00') TO ('2026-11-27 00:00+00');
CREATE TABLE pastes_nov_rest PARTITION OF pastes FOR VALUES FROM ('2026-11-27 00:00+00') TO ('2026-12-01 00:00+00');
DO $$ DECLARE m date := '2026-12-01'; BEGIN
  FOR i IN 0..11 LOOP
    EXECUTE format('CREATE TABLE pastes_m%s PARTITION OF pastes FOR VALUES FROM (%L) TO (%L)',
      to_char(m + (i||' month')::interval, 'YYYYMM'),
      (m + (i||' month')::interval)::date::text || ' 00:00+00',
      (m + ((i+1)||' month')::interval)::date::text || ' 00:00+00');
  END LOOP; END $$;
CREATE TABLE pastes_never    PARTITION OF pastes FOR VALUES FROM ('2027-12-01 00:00+00') TO (MAXVALUE);
CREATE INDEX ON pastes (user_id, created_at DESC) INCLUDE (id, expires_at) WHERE deleted_at IS NULL AND user_id IS NOT NULL;
CREATE INDEX ON pastes (deleted_at) WHERE deleted_at IS NOT NULL;
INSERT INTO pastes SELECT id, size_bytes, created_at, updated_at, COALESCE(expires_at, 'infinity'), deleted_at, user_id FROM v0.pastes;
GRANT USAGE ON SCHEMA v2r TO app; GRANT ALL ON ALL TABLES IN SCHEMA v2r TO app;
VACUUM (ANALYZE) pastes; VACUUM (ANALYZE) users;
