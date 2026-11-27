-- STEP 1 (schema + indexes): same table as v0, indexes chosen for the 3 real access paths.
DROP SCHEMA IF EXISTS v1 CASCADE;
CREATE SCHEMA v1;
SET search_path = v1, public;

CREATE TABLE users  (LIKE v0.users  INCLUDING ALL);
CREATE TABLE pastes (LIKE v0.pastes INCLUDING ALL);   -- same columns, PK on id
INSERT INTO users  SELECT * FROM v0.users;
ALTER TABLE pastes DROP CONSTRAINT pastes_pkey;
INSERT INTO pastes SELECT * FROM v0.pastes;
ALTER TABLE pastes ADD PRIMARY KEY (id);

-- Q2 "list my pastes": equality on user_id + sorted by created_at DESC + LIMIT -> no sort, stops after 20 rows.
-- Partial (live rows only, no anonymous) = smaller; INCLUDE (id, expires_at) = index-only scan, no heap visits.
CREATE INDEX pastes_user_live_idx ON pastes (user_id, created_at DESC) INCLUDE (id, expires_at)
  WHERE deleted_at IS NULL AND user_id IS NOT NULL;

-- Q3 cleanup of expired: partial (only rows that can expire, 50%) and ordered by expires_at.
CREATE INDEX pastes_expires_idx ON pastes (expires_at) WHERE expires_at IS NOT NULL;

-- Q3b cleanup of soft-deleted rows (3% of table): tiny index.
CREATE INDEX pastes_deleted_idx ON pastes (deleted_at) WHERE deleted_at IS NOT NULL;

GRANT USAGE ON SCHEMA v1 TO app; GRANT ALL ON ALL TABLES IN SCHEMA v1 TO app;
VACUUM (ANALYZE) pastes; VACUUM (ANALYZE) users;
