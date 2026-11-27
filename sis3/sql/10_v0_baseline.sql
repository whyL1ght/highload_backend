-- BEFORE: the entity model from SIS #1 exactly as drawn (PK only, no other index, one table).
DROP SCHEMA IF EXISTS v0 CASCADE;
CREATE SCHEMA v0;
SET search_path = v0;

CREATE TABLE users (
  id         uuid PRIMARY KEY,
  username   varchar NOT NULL UNIQUE,
  password   text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE pastes (
  id         varchar(8) PRIMARY KEY,
  size_bytes int NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz,            -- NULL = never
  deleted_at timestamptz,            -- NULL = alive (soft delete)
  user_id    uuid                    -- NULL = anonymous
);
GRANT USAGE ON SCHEMA v0 TO app; GRANT ALL ON ALL TABLES IN SCHEMA v0 TO app;
