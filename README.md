# Pastebin: Database Tuning (SIS #3)

This repo tunes the **metadata database** of the Pastebin service from SIS #1 (entity model `Paste` + `User`).
Paste text itself lives in S3 (see SIS #1), so the database only stores small rows.

Database: PostgreSQL 16. Pooler: PgBouncer 1.22. Load generator: pgbench (custom scripts).

Tasks of the assignment:
schema and indexes for the workload, EXPLAIN ANALYZE, partitioning, read replicas, connection pooling,
before/after benchmark with p95/p99 and an explanation of every gain.

## Workload (from SIS #1)

```
10M pastes, 200k users, 1000 RPS read, 50 RPS write (read:write = 20:1), p99 < 150 ms
reads : 95% GET paste by id, 5% LIST my pastes (assumption: login-only endpoint is rare)
writes: 80% create, 10% update, 10% soft delete
background: cleanup of expired pastes (TTL), soft delete (deleted_at)
```

Test data (`sql/00_seed.sql`): 10M pastes with random 8-char base62 ids, 30% anonymous, 50% never expire,
4% already expired but not cleaned yet, 3% soft-deleted, some "power users" (max 2118 pastes, average 35).

GET ids are uniform random. This is on purpose: Redis and CDN absorb the hot head (SIS #1),
so the database sees mostly the long tail of cache misses.

## Test setup

One VM: 2 vCPU, 7 GB RAM. PostgreSQL primary, replica, PgBouncer and pgbench all run on this VM.

Same PostgreSQL config for BEFORE and AFTER (`config/postgresql.tuned.conf`: shared_buffers 3GB, random_page_cost 1.1,
jit off ...). So the benchmark compares schema, pooling and replica, not config tuning.

Latency numbers are **response time**: service time + pgbench schedule lag, with a fixed arrival rate (`pgbench -R`).
So if the database cannot keep up, the queue shows up in p95/p99 (no coordinated omission).
Every run is 30-40 s after 5 s warmup, prepared statements, relations pre-loaded into shared_buffers.

## Schema: BEFORE and AFTER

BEFORE (`sql/10_v0_baseline.sql`): the entity model of SIS #1 exactly as drawn: PK on `id`, no other index.

```
pastes(id varchar(8) PK, size_bytes, created_at, updated_at, expires_at NULL=never, deleted_at NULL=alive, user_id NULL=anonymous)
users (id uuid PK, username unique, password, created_at)
```

AFTER (`sql/20_v1_indexes.sql`): same columns, three new indexes, one for each real access path:

```
1. pastes_user_live_idx  (user_id, created_at DESC) INCLUDE (id, expires_at)
                         WHERE deleted_at IS NULL AND user_id IS NOT NULL      438 MB   <- LIST my pastes
2. pastes_expires_idx    (expires_at) WHERE expires_at IS NOT NULL             107 MB   <- cleanup of expired
3. pastes_deleted_idx    (deleted_at) WHERE deleted_at IS NOT NULL             6.6 MB   <- cleanup of soft-deleted
(PK pastes_pkey on id stays, 301 MB, it already serves GET by id)
```

Why these indexes:

- `(user_id, created_at DESC)`: the query has `WHERE user_id = ? ORDER BY created_at DESC LIMIT 20`.
  The index returns rows already sorted, so there is no sort and the scan stops after 20 rows.
- `INCLUDE (id, expires_at)`: the index has all columns the query needs, so it is an **Index Only Scan**
  (Heap Fetches: 0). The check "not expired" is done on the index data.
- Partial `WHERE deleted_at IS NULL AND user_id IS NOT NULL`: dead and anonymous rows are not in the index,
  so it is smaller and updates of deleted rows do not touch it.
- `expires_at` partial index: only rows that can expire (50%) are indexed. The cleanup worker reads the oldest
  expired rows in index order instead of scanning 10M rows.

Not changed on purpose: GET by id already uses the PK (0.04 ms). Column order does not change the row size
(PostgreSQL aligns the row to 8 bytes both ways), and the database default collation is already C, so no gain there.

## EXPLAIN ANALYZE (warm cache, full output in `results/explain_*.txt`)

```
Query                                 BEFORE (v0)                                  AFTER (v1)
Q1 GET by id                          Index Scan pastes_pkey, 0.036 ms, 4 buffers  same plan, no change
Q2 LIST my pastes (LIMIT 20)          Parallel Seq Scan, 10M rows read,            Index Only Scan pastes_user_live_idx,
                                      92,764 buffers, 295.7 ms                     Heap Fetches: 0, 18 buffers, 0.062 ms
Q3 CLEANUP oldest 1000 expired        Parallel Seq Scan + top-N sort,              Index Scan pastes_expires_idx,
                                      92,764 buffers, 305.1 ms                     1,005 buffers, 3.95 ms
```

Q2: 295.7 ms -> 0.062 ms (~4,800x) and 5,100x fewer buffers.
Q3: 305 ms -> 3.95 ms (~77x).

## Benchmark 1: one query at a time (1 client, closed loop, 15 s each, ms)

```
query    schema          p50       p95       p99      samples
GET      BEFORE (v0)    0.073     0.108     0.163    184,889
         AFTER  (v1)    0.072     0.107     0.158    190,194
LIST     BEFORE (v0)  305.8     332.3     349.2          129
         AFTER  (v1)    0.096     0.140     0.275    142,020
CREATE   BEFORE (v0)    0.211     0.379     0.579     62,557
         AFTER  (v1)    0.244     0.417     0.634     56,485
UPDATE   BEFORE (v0)    0.214     0.379     0.564     62,760
         AFTER  (v1)    0.217     0.385     0.586     61,959
```

Hard DELETE of one paste by id (1 client, 15 s, `bench/run_e9.py`): p50 0.455 -> 0.415 ms, p99 1.432 -> 1.239 ms.
No measurable cost (within noise): the new indexes are partial, and most rows are not in them.

The price of the indexes: CREATE is about 15% slower at p50 (0.211 -> 0.244 ms) because every insert now also updates
the new indexes. Table + indexes grew from 1.0 GB to 1.65 GB.
For a read-heavy service (20:1) this is a good trade.

## Benchmark 2: SIS #1 workload at target rates (1000 RPS read + 50 RPS write, 32 read connections, 40 s)

```
                         sustained RPS     p50        p95        p99          (read response time, ms)
BEFORE (v0)                   57          38,677     60,511     64,474    <- overloaded, queue grows
AFTER  (v1, indexes)         994           0.388      0.709      1.240

write response time, ms:       p50       p95       p99
BEFORE (v0)                   21.4      42.2      62.3
AFTER  (v1)                    1.0       2.0      14.5
```

BEFORE cannot hold 1000 RPS: the 50 LIST requests per second cost ~300 ms of CPU each (sequential scan of 10M rows),
this is more than the 2 CPUs can give. All requests, also GET, wait in one queue.
Proof that GET itself is fine in v0: with LIST traffic removed (`results/e2b_e4b.json`), v0 holds 1000 RPS with p99 = 0.995 ms.
So the whole problem of the baseline is one missing index.
Writes became faster too (62 -> 14.5 ms p99) only because the CPUs are no longer busy with sequential scans.
The 14.5 ms p99 of writes in v1 is checkpoint / WAL fsync noise (max 142 ms in 2,000 writes).

### Benchmark 2b: BEFORE vs AFTER at a load the baseline can still carry

The 57 RPS in Benchmark 2 is an overload: the baseline cannot serve 1000 RPS, requests wait in a queue, and the 38 s are
waiting time, not the cost of one request. That shows how the system fails, not how it works. A normal-mode
comparison needs a load that BEFORE can carry. Its limit is about 2 LIST/s: each LIST scans 10M rows
(~300 ms alone, but it uses 3 processes of the parallel scan, so on 2 CPUs 5 LIST/s are already too much).
At 100 RPS read (5 LIST/s) BEFORE still fails (served 45 RPS, p99 47 s; AFTER served 96 RPS, p99 1.6 ms).
So the comparison is done at 20 RPS read (5% LIST = 1 LIST/s) + 50 RPS write, 60 s (`bench/run_e9b.py`):

```
                          BEFORE (v0)      AFTER (v1)
reads served, RPS             18.6             19.4
read  p50 / p95 / p99 ms    0.8 / 23.5 / 1,194.8     0.9 / 1.3 / 1.8
GET   p50 / p99 ms          0.8 / 12.6               0.9 / 1.5
LIST  p50 / p99 ms        551.9 / 2,102.6            1.3 / 2.6
write p50 / p95 / p99 ms    2.1 / 16.9 / 31.2        1.9 / 2.6 / 5.0
```

Even at this low load the baseline is slow: one LIST per second is enough to make GET p99 8x worse (12.6 vs 1.5 ms)
and write p99 6x worse (31.2 vs 5.0 ms), because LIST takes all CPUs for half a second. GET p50 is the same in both
(0.8 vs 0.9 ms): the GET itself did not change, only the waiting behind LIST.

## Benchmark 3: cleanup of expired pastes while GET runs at 1000 RPS

Purge of 401k expired rows (4% of the table), batches of 1000 rows, commit after every batch (`sql/40_cleanup.sql`).

```
                                     cleanup time    GET p50    GET p95    GET p99   (ms, during cleanup)
BEFORE (v0, seq scan per batch)         254.6 s       0.323      0.731      1.607
AFTER  (v1, index on expires_at)          4.9 s       0.314      1.343      3.271
```

52x faster cleanup. In v0 every batch scans the table again (about 0.6 s each, 400 batches).
GET p99 during the cleanup is a bit higher in v1 only because the same work happens in 5 s instead of 255 s
(the window is short, 5k requests, so p99 is noisy).

## Partitioning

I tested two partitioning schemes on the same 10M rows (full numbers: `results/e1_*`, `e2_*`, `e3_*`).

```
v2h: HASH(id), 16 partitions        sql/30_v2h_hash_partitions.sql   PK(id) stays unique, GET goes to 1 partition
v2r: RANGE(expires_at), 17 parts    sql/31_v2r_range_partitions.sql  cleanup = DETACH + DROP PARTITION
     (past, 2 daily, monthly, "never" = 'infinity')
```

Single query, p50 / p99 in ms:

```
            GET            LIST           CREATE         UPDATE
v1 (none)   0.072/0.158    0.096/0.275    0.244/0.634    0.217/0.586
v2h hash    0.203/0.464    0.385/1.116    0.269/0.972    0.421/1.557
v2r range   0.515/1.207    0.340/0.645    0.224/0.655    0.750/1.948
```

Mixed workload (1000 + 50 RPS), read response time p95 / p99: v1 0.71/1.24, v2h 1.60/2.70, v2r 3.32/5.73.
Cleanup of 401k rows: v1 4.9 s, v2h 8.3 s, v2r 2.8 s.

Why partitioning is slower here:

- **hash(id):** GET still touches only one partition, but with 16 partitions PostgreSQL prefers to re-plan the
  statement on every call (auto mode never switches to the cached generic plan). Measured: 0.157 ms auto,
  0.086 ms with `plan_cache_mode = force_generic_plan`, 0.071 ms without partitions. LIST has to ask all 16
  partitions (`Merge Append` over 16 index scans, 2.5 ms vs 0.06 ms), because it filters by `user_id`, not by `id`.
- **range(expires_at):** the partition key must be part of the PK, so the PK is `(id, expires_at)`.
  GET knows only `id`, so it probes the PK of all 17 partitions (`Append`, 0.69 ms vs 0.04 ms).
  Also the database no longer guarantees that `id` is unique (only the pair is). With 8-char random ids a collision
  is rare (5e-8 per insert) but it would return the wrong paste.
- **What range partitioning gives:** cleanup by `DROP` (2.8 s total, no dead rows, no VACUUM, no WAL for the
  dropped data). But the index on `expires_at` already brings cleanup to 4.9 s, so the extra gain is small.

### Partition size: none vs weekly vs daily, and cleanup method: DELETE vs DROP PARTITION

Second test (`bench/run_e6.py`): 3M rows with TTL spread over 4 weeks, half of them already expired (2.0M rows to remove).
RANGE(expires_at), PK(id, expires_at), index on `expires_at` everywhere. GET = 1 client, ms.
"Cleanup" = remove all expired rows, then VACUUM, nothing else running.

```
                              GET p50 / p99       purge      VACUUM     total     table size after
no partitions, DELETE         0.082 / 0.176       35.8 s     1.8 s      37.7 s    412 MB   (does not shrink)
weekly (4 parts), DELETE      0.159 / 0.418       70.3 s     1.4 s      71.7 s    338 MB
weekly, DROP PARTITION            -                9.5 s     0.7 s      10.2 s    224 MB
daily (28 parts), DELETE      1.025 / 1.731      285.7 s     2.2 s     287.8 s    303 MB
daily, DROP PARTITION             -                6.5 s     1.0 s       7.5 s    159 MB
```

(DROP = read ids for S3, `DETACH ... CONCURRENTLY`, `DROP TABLE` for every fully expired partition, then batched DELETE
for the partly expired current partition. After the purge about 1.0M rows are left in every case.)

What we see:

- **DROP beats DELETE:** 5x faster than DELETE on one table (10.2 s vs 37.7 s) and 7x on daily partitions (7.5 s vs 287.8 s).
  DROP creates no dead rows, so VACUUM has almost nothing to do and the disk space comes back at once
  (159-224 MB vs 412 MB: a plain DELETE leaves the file as big as before).
- **DELETE on partitioned tables is slower than on one table:** every batch has to plan and merge the indexes of all partitions
  (2x for weekly, 8x for daily). So if the table is partitioned, never clean it with DELETE.
- **Daily vs weekly:** daily cleans a little faster (7.5 s vs 10.2 s), because less data is left in the partly expired
  partition that still needs a row DELETE. But GET does not know `expires_at`, so it probes all partitions:
  28 partitions = 1.0 ms p50 (12x slower than no partitions), 4 partitions = 0.16 ms (2x). Weekly is the better trade-off.

### Why we do NOT partition at the SIS #1 size (reasons and proof)

```
Reason                                        Proof (measured)
1 Nothing to fix: cleanup is already fast     index on expires_at: purge of 401k expired rows 254.6 s -> 4.9 s (Benchmark 3)
                                              partitioning could make it 2.8 s (range + DROP), a 2 s gain per run
2 It slows the hot path                       GET   p50 0.072 -> 0.203 (hash) / 0.515 (range) ms
                                              UPDATE p50 0.217 -> 0.421 (hash) / 0.750 (range) ms
                                              LIST  p50 0.096 -> 0.385 (hash) ms
3 It slows the real workload                  read p99 at 1000 + 50 RPS: 1.24 ms -> 2.70 (hash) / 5.73 (range) ms
4 It makes batched DELETE slower              2M rows: 37.7 s (one table) -> 71.7 s (weekly) -> 287.8 s (daily)
5 It weakens integrity                        range: PK(id, expires_at), the database no longer keeps id unique
6 More partitions = worse                     GET p50: 4 weekly partitions 0.16 ms, 28 daily partitions 1.03 ms
7 The gain appears only on huge tables        DROP is 3.7x faster than DELETE on 2M rows (10.2 s vs 37.7 s),
                                              but SIS #1 removes ~400k rows per run (4% backlog), where DELETE takes 4.9 s
```

Hash partitioning has one more cause: with 16 partitions PostgreSQL re-plans the statement on every call
(0.157 ms with auto plan cache vs 0.086 ms with `force_generic_plan` vs 0.071 ms without partitions).

Conclusion: the index gives the same cleanup benefit without any of the costs 2-6, so partitioning is rejected for 10M rows.

When it should be added (a trigger, not a guess): the table is 10x+ bigger or batched DELETE + VACUUM starts to take a
noticeable part of the day or to hurt p99. Then use **weekly RANGE(expires_at) partitions with DETACH CONCURRENTLY + DROP**
(not daily, not DELETE), put Redis / CDN before GET and check `id` uniqueness in the app.
Worker steps are in `sql/40_cleanup.sql` (comments).

## Connection pooling (PgBouncer)

`config/pgbouncer.ini`: `pool_mode = transaction`, `default_pool_size = 16`, `max_client_conn = 1000`,
`max_prepared_statements = 200` (prepared statements keep working).

Cost of one new connection (pgbench `-C`, scram-sha-256): **5.6 ms direct**, 6.8 ms through PgBouncer.
One query on an open connection costs 0.07 ms. So a connection per request (this is the Django default,
`CONN_MAX_AGE = 0`) is ~80x more expensive than the query.

SIS #1 workload on v1, read response time and write response time (ms):

```
                                                     sustained RPS   read p50   read p95   read p99   write p99
P1 connection per request, direct                         164        32,346     56,240     58,384       201.5   <- overload
P4 connection per request, through PgBouncer              145        34,050     56,800     59,169       356.0   <- overload
P2 200 persistent connections, direct to PostgreSQL       970         0.425      0.897      2.866        17.4
P3 200 client connections through PgBouncer (pool 16)     957         0.421      0.854      1.617         3.7
```

Closed loop, GET only, maximum speed (30 s):

```
                                   queries/s     p50       p95       p99
200 clients direct                   23,818      5.97     12.75     18.55
200 clients through PgBouncer        23,951      7.84     10.33     12.54
16 clients direct (right-sized)      34,551      0.40      0.69      1.01
```

What this shows:

- A new connection per request kills the service on its own (164 RPS instead of 1000), PgBouncer does not fix it:
  the client still pays the connect and scram cost. The app must keep connections open (`CONN_MAX_AGE > 0`).
- With many app connections (200), PgBouncer keeps only 16 PostgreSQL backends busy. This cuts the tail:
  read p99 2.87 -> 1.62 ms, write p99 17.4 -> 3.7 ms, saturated p99 18.5 -> 12.5 ms.
- PgBouncer is not faster than a right-sized direct pool (34.5k vs 24.0k q/s): it is one more hop, single threaded.
  Its value is protection from connection storms and a limit on backends, not raw speed.

## Read replica: with replica vs without replica

PostgreSQL streaming replication (`pg_basebackup -R`, async, hot standby, port 5434). PgBouncer has the alias
`pastebin_ro` for it. GET and LIST go to the replica, create/update/delete go to the primary.
Safe for this service because SIS #1 accepts eventual consistency.

Controlled test (`bench/run_e8.py`): the same SIS #1 load on v1 (1000 RPS read + 50 RPS write), 40 s.
The primary is pinned to CPU0 and the replica to CPU1 (so they behave like two servers, not like two processes
fighting for the same CPUs). Scenarios 3 and 4 add a heavy "report" query on the primary (full scan of 10M rows,
one connection, runs all the time), the same as a big cleanup, a backup or an analytics job.

```
                                          reads RPS     p50      p95      p99     write p99    report job finished
1 without replica, normal load              999        0.568    0.972    1.749      4.5            -
2 with replica,    normal load             1000        0.564    0.971    1.783      4.6            -
3 without replica, heavy job on primary     994        0.487    1.645    3.178      7.4          57 times
4 with replica,    heavy job on primary     994        0.519    1.046    1.820     10.3          68 times
(ms; read = response time of GET + LIST)
```

Results:

- **Normal load (1 vs 2): no difference.** One primary already holds 1000 RPS with p99 = 1.7 ms. A replica does not make
  the service faster, so it is not needed for speed at this size.
- **With a heavy job on the primary (3 vs 4): the replica helps.** Read p99 3.18 -> 1.82 ms (-43%), p95 1.65 -> 1.05 ms.
  Reads are isolated from the job. The job itself also finished 19% more runs (57 -> 68), because reads no longer compete with it.
- **What it costs:** one more server, and the replica is asynchronous: replay lag in the earlier run was 0.9 ms (p50),
  6.8 ms max, 23 KB max. A paste read from the replica right after create may not be found for a few ms
  (fix: read-your-writes, the first read after create goes to the primary). Write p99 did not improve (7.4 -> 10.3 ms):
  writes stay on the primary and still share it with the job (about 2,000 writes, noisy).

Decision: **a replica is needed for availability and isolation, not for speed.** For SIS #1 it is the answer to the failure mode
"DB primary down: failover to a replica, reads continue", and it protects reads from cleanup and reports. If there is only
one server and no heavy jobs, the primary alone is enough.

## The slowest query that an index cannot fix: List my pastes (count and deep pages)

After the indexes the slowest read is "List my pastes" for a user with many pastes. It already uses an Index Only Scan
(Heap Fetches: 0), so another index cannot help. The problem is the work itself: `COUNT(*)` has to visit every index entry
of the user, and `OFFSET N` has to walk and throw away N rows. The cost grows with the number of pastes of the user.
(In SIS #2 `ListMyPastes` returns everything, without pagination, so it grows the same way.)
Test (`bench/run_e7.py`): 1 client, ms. Heavy user = the user with most pastes (1,987 live), typical user = about 35.

```
heavy user, 1,987 pastes                         p50      p95      p99
COUNT(*) of live pastes                         0.399    0.663    0.877
page 1,   OFFSET 0                              0.064    0.093    0.128
page 100, OFFSET 1980                           0.385    0.613    0.747
page 100, keyset cursor (watermark)             0.057    0.081    0.107
read counter column (flag)                      0.049    0.072    0.098
typical user: COUNT 0.057, page 100 by OFFSET 0.054 (all < 0.1 ms)
```

Two ways to remove this cost:

```
WATERMARK (keyset cursor): the client sends back the created_at of the last row it got:
    WHERE user_id = ? AND ... AND created_at < :cursor ORDER BY created_at DESC LIMIT 20
    page 100 costs the same as page 1: 0.057 ms (7x faster than OFFSET). No cost for writes.
FLAG / COUNTER: users.paste_count, +1 on create:
    count read 0.399 -> 0.049 ms (8x), but every create is slower:
    1 client:                      p50 0.432 -> 0.593 ms (+37%), 2102 -> 1560 creates/s
    8 clients, same (hot) user:    5749 -> 1964 creates/s (-66%), p99 3.1 -> 17.5 ms  (row lock on the user)
    and the counter is wrong after TTL expiry unless the cleanup worker also decrements it.
```

Decision: **watermark (keyset pagination), no counter flag.** The write path is the rare and expensive one (50 RPS) and must
stay simple, and a counter breaks with TTL. The UI does not need the exact total: "load more" with the cursor is enough
(if a number is needed, show an approximate one). Note: the slowest case is still only 0.4 ms (target p99 is 150 ms),
so this is a design decision to avoid linear growth, not an emergency.

## Summary: before and after (SIS #1 workload, 1000 RPS read + 50 RPS write)

```
                                        sustained RPS   p50 ms     p95 ms     p99 ms    (reads)
BEFORE: v0, no indexes                       57         38,677     60,511     64,474
AFTER : v1 indexes                          994          0.388      0.709      1.240
AFTER : v1 + PgBouncer, 200 app conns       957          0.421      0.854      1.617
AFTER : v1 + replica, normal load           1000          0.564      0.971      1.783   (same as without replica)

LIST my pastes, single query p99          349 ms  ->  0.275 ms
Cleanup of 401k expired rows               254.6 s  ->  4.9 s
```

Every gain and its reason:

```
Gain                                   Where it comes from
LIST 349 ms -> 0.28 ms (p99)           composite partial index (user_id, created_at DESC): no scan of 10M rows, no sort
LIST: Index Only Scan                  INCLUDE (id, expires_at): the heap is not read (Heap Fetches 0)
Workload 57 -> 994 RPS                 the 50 LIST/s no longer eat all CPU, so GET and writes stop waiting in the queue
Cleanup 255 s -> 4.9 s                 partial index on expires_at: the worker reads expired rows in order
Write p99 62 -> 14.5 ms                same CPU effect, not an index effect (writes got +15% slower alone)
Read p99 2.87 -> 1.62 ms (200 conns)   PgBouncer: 16 PostgreSQL backends instead of 200, less context switching
Write p99 17.4 -> 3.7 ms (200 conns)   PgBouncer: same reason
Connection per request: 5.6 ms each    keep connections open + pooler
Replica: read p99 3.18 -> 1.82 ms      only while the primary is busy with a heavy job (reads isolated); no gain on normal load
Partitioning: not used at 10M rows     slower GET/LIST/UPDATE, weaker id uniqueness, index already solves cleanup
If the table grows: weekly + DROP      cleanup 10 s instead of 38 s (DELETE), disk space returned; daily is worse for GET (1.0 ms)
List my pastes deep pages              keyset cursor (watermark): page 100 0.385 -> 0.057 ms; counter flag rejected (+37% create time)
```

## Limitations

- One 2-vCPU VM, localhost. Database, replica, PgBouncer and load generator compete for CPU.
  Absolute numbers will be different on real hardware, the relative changes are what matters.
- All data is in memory (3 GB shared_buffers + OS cache). With a cold cache GET would need disk reads.
- GET ids are uniform. Real traffic has a hot head, but SIS #1 puts Redis and CDN in front of the database.
- S3, Redis, CDN and the API gateway are not part of this test, only the metadata DB (SIS #3 is about database tuning).
- The SIS #2 code keeps pastes in Python dictionaries in memory (`pastes = {}`), it has no real database yet, so the application
  was not connected to PostgreSQL. The data layer follows the entity model from SIS #1.
- BEFORE numbers are for an overloaded system (open-loop queue), they show how the system fails,
  not a steady state. The first runs were repeated after fixing the test (id collisions, shared_buffers), only the final runs are reported.
- The write test has about 2,000 samples per run, so write p99 is noisy.
- Cleanup windows are short (3-8 s) for the indexed variants, so the GET p99 during them is noisy.
- The replica test pins primary and replica to separate CPUs to imitate two servers; earlier benchmarks (1-4) are not pinned.
- The partition test (E6) has no concurrent load and 3M rows. The list/count test (E7) is one client, one heavy user.
- The replica is async. A paste created and read from the replica within a few ms may be not found yet.
  If this is a problem, read-your-writes can be done by sending the first read after create to the primary.

## Project structure

```
.
├── README.MD
├── config/
│   ├── postgresql.tuned.conf      # same for BEFORE and AFTER
│   ├── pgbouncer.ini
│   └── replica.postgresql.auto.conf.example
├── sql/
│   ├── 00_seed.sql                # 10M rows of test data
│   ├── 01_id_of_fast.sql          # helper: id from number (for the benchmark)
│   ├── 10_v0_baseline.sql, 11_v0_load.sql      # BEFORE
│   ├── 20_v1_indexes.sql                       # AFTER (chosen)
│   ├── 30_v2h_hash_partitions.sql, 31_v2r_range_partitions.sql   # tested, not chosen
│   └── 40_cleanup.sql             # batched cleanup worker
├── bench/
│   ├── gen_scripts.py, pgb.py     # pgbench scripts, p50/p95/p99 from per-transaction logs
│   ├── explain_*.sql              # EXPLAIN ANALYZE of the 5 queries
│   └── run_e1.py ... run_e9b.py    # e1-e5 main benchmarks, e6 partition size + DELETE vs DROP, e7 list/count, e8 replica compare
└── results/                       # raw json, logs, EXPLAIN outputs
```

## How to run

```bash
# PostgreSQL 16 + pgbouncer + pgbench installed, a database "pastebin", roles app/app and repl/repl
psql -f sql/00_seed.sql -f sql/01_id_of_fast.sql
psql -f sql/10_v0_baseline.sql -f sql/11_v0_load.sql
psql -f sql/20_v1_indexes.sql
psql -f sql/40_cleanup.sql
cd bench && python3 gen_scripts.py
psql -f explain_v0.sql ; psql -f explain_v1.sql
python3 run_e1.py v0 ; python3 run_e1.py v1       # one query at a time
python3 run_e2.py v0 v1                           # SIS #1 workload
python3 run_e3.py v0 ; python3 run_e3.py v1       # cleanup under load
python3 run_e4.py                                 # pooling (PgBouncer on 6432)
python3 run_e5.py                                 # replica (on 5434)
python3 run_e6.py                                 # partition size, DELETE vs DROP
python3 run_e7.py                                 # list my pastes: count, offset, keyset, counter
python3 run_e8.py                                 # replica vs no replica (pins CPUs)
python3 run_e9.py ; python3 run_e9b.py            # hard DELETE cost; BEFORE vs AFTER at a load the baseline carries
```

(`run_e3.py` needs the `expired_snap` table: `psql -f sql/41_expired_snap.sql`, run it once before the first cleanup test.)
