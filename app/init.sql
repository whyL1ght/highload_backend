CREATE TABLE IF NOT EXISTS pastes (
  id         varchar(8) PRIMARY KEY,
  content    text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at bigint NOT NULL DEFAULT 0,   -- unix time, 0 = never
  deleted    boolean NOT NULL DEFAULT false,
  views      bigint NOT NULL DEFAULT 0
);
