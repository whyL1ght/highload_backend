SET search_path = v0, public;
INSERT INTO users SELECT user_uuid(u), 'user' || u, 'x', now() FROM generate_series(1, 200000) u;
ALTER TABLE pastes DROP CONSTRAINT pastes_pkey;
INSERT INTO pastes SELECT id_of(n), size_bytes, created_at, created_at, expires_at, deleted_at, user_uuid(user_num) FROM seed;
ALTER TABLE pastes ADD PRIMARY KEY (id);
VACUUM (ANALYZE) pastes; VACUUM (ANALYZE) users;
