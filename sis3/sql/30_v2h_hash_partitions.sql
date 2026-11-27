-- STEP 2a (partitioning): HASH(id), 16 partitions. PK(id) stays a real global unique constraint,
-- GET by id is pruned to exactly 1 partition.
DROP SCHEMA IF EXISTS v2h CASCADE;
CREATE SCHEMA v2h;
SET search_path = v2h, public;

CREATE TABLE users (LIKE v0.users INCLUDING ALL);
INSERT INTO users SELECT * FROM v0.users;

CREATE TABLE pastes (
  id         varchar(8) NOT NULL,
  size_bytes int NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz,
  deleted_at timestamptz,
  user_id    uuid,
  PRIMARY KEY (id)
) PARTITION BY HASH (id);
DO $$ BEGIN FOR i IN 0..15 LOOP
  EXECUTE format('CREATE TABLE pastes_p%s PARTITION OF pastes FOR VALUES WITH (MODULUS 16, REMAINDER %s)', i, i);
END LOOP; END $$;
CREATE INDEX ON pastes (user_id, created_at DESC) INCLUDE (id, expires_at) WHERE deleted_at IS NULL AND user_id IS NOT NULL;
CREATE INDEX ON pastes (expires_at) WHERE expires_at IS NOT NULL;
CREATE INDEX ON pastes (deleted_at) WHERE deleted_at IS NOT NULL;
INSERT INTO pastes SELECT * FROM v0.pastes;
GRANT USAGE ON SCHEMA v2h TO app; GRANT ALL ON ALL TABLES IN SCHEMA v2h TO app;
VACUUM (ANALYZE) pastes; VACUUM (ANALYZE) users;
