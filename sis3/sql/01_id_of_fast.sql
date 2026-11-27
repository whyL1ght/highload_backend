-- Cheap, inlinable version of id_of (pure expression, no sub-select) used by the benchmark.
-- Produces exactly the same ids as the aggregate version in 00_seed.sql.
CREATE OR REPLACE FUNCTION id_of_fast(n bigint) RETURNS text LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
SELECT substr('0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ', (((n * 548938111233) % 218340105584896 / 3521614606208::bigint) % 62)::int + 1, 1) ||
  substr('0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ', (((n * 548938111233) % 218340105584896 / 56800235584::bigint) % 62)::int + 1, 1) ||
  substr('0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ', (((n * 548938111233) % 218340105584896 / 916132832::bigint) % 62)::int + 1, 1) ||
  substr('0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ', (((n * 548938111233) % 218340105584896 / 14776336::bigint) % 62)::int + 1, 1) ||
  substr('0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ', (((n * 548938111233) % 218340105584896 / 238328::bigint) % 62)::int + 1, 1) ||
  substr('0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ', (((n * 548938111233) % 218340105584896 / 3844::bigint) % 62)::int + 1, 1) ||
  substr('0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ', (((n * 548938111233) % 218340105584896 / 62::bigint) % 62)::int + 1, 1) ||
  substr('0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ', (((n * 548938111233) % 218340105584896 / 1::bigint) % 62)::int + 1, 1)
$$;
