-- Heavy-customer EXPLAIN for get_alert_context's window queries (M4 S3, spec D10).
-- LOCAL DEV ONLY: refuses unless the database is `sportsops` (the compose dev DB, seed 42).
--
-- Why: the seed-42 data has at most 27 deposits per account, too few to show what an
-- index costs or saves. This adds ONE realistic heavy customer for the length of one
-- transaction and EXPLAINs the window queries for it, among the 5,000 real accounts.
--
-- What it inserts (inside one transaction, all rolled back): 1 account (AU/AUD), 700 deposits
-- (~1/day) and 3,000 settled bets (~4/day) over 2024-07 → 2026-06, 30 alerts (every ~25 days;
-- the target alert is 2026-06-30 12:00 UTC). Deterministic: no random(), fixed jitter.
--
-- Safety: ONE session, ONE transaction, always ROLLBACK, never COMMIT. agent_reader must run
-- in the SAME transaction (SET LOCAL ROLE), because another session can't see uncommitted
-- rows. If any statement fails, ON_ERROR_STOP makes psql exit and the server aborts the open
-- transaction when the connection closes, so nothing is kept.
--
-- Cleanup: ends with RESET ROLE + VACUUM (INDEX_CLEANUP ON, ANALYZE) + a row-count check.
-- Rolled-back rows still exist physically as dead rows. A plain VACUUM may skip index cleanup
-- when few pages hold dead rows (~2%); on 2026-12-07 that left 3,000 dead bet index entries
-- that skewed the next run's bets plan. ANALYZE inside the transaction also updated
-- pg_class.reltuples, which a ROLLBACK does not undo. Expected counts afterwards:
-- 5,000 / 37,784 / 160,172 / 4,031 and synthetic_left = 0.
--
-- Run (as the owner, via the compose container):
--   docker compose exec -T postgres sh -c 'psql -X -U "$POSTGRES_USER" -d "$POSTGRES_DB"' \
--     < scripts/perf/explain_heavy_customer.sql
\set ON_ERROR_STOP 1

-- Guard: an ERROR (not \quit), so with ON_ERROR_STOP psql exits non-zero (3) on refusal and a
-- refusal never looks like success. It runs before BEGIN: nothing has been touched.
DO $$
BEGIN
    IF current_database() <> 'sportsops' THEN
        RAISE EXCEPTION 'refusing to run: database is %, this script is for the local dev database sportsops only',
            current_database();
    END IF;
END
$$;
\echo '== guard passed: dev database sportsops =='

BEGIN;
SET LOCAL TimeZone = 'UTC';

-- Fixed ids so the plan text is easy to read.
\set acc '00000000-0000-4000-8000-00000000a11c'
\set aid '00000000-0000-4000-8000-0000000a1e70'

-- 1 account, created 2 years before the end of the simulated data.
INSERT INTO accounts (id, country, currency, status, created_at)
VALUES (:'acc', 'AU', 'AUD', 'active', '2024-06-30 00:00:00+00');

-- ~700 deposits over 730 days (~1/day).
INSERT INTO deposits (id, account_id, amount_minor, currency, method, created_at)
SELECT gen_random_uuid(), :'acc', 1000 + (i * 37) % 9000, 'AUD',
       (ARRAY['card','upi','bank','wallet'])[1 + i % 4],
       timestamptz '2024-07-01 00:00:00+00' + (i - 1) * interval '1 day' * (730.0 / 700)
         + ((i * 7919) % 36000) * interval '1 second'
FROM generate_series(1, 700) AS i;

-- 3,000 bets over 730 days (~4/day); every bet settles 2 h after placement (won or lost).
INSERT INTO bets (id, account_id, event_ref, market, selection, stake_minor, currency, odds,
                  status, placed_at, settled_at, payout_minor)
SELECT gen_random_uuid(), :'acc', 'EVT-SYN-' || i, 'match_winner', 'home',
       500 + (i * 53) % 5000, 'AUD', 1.500 + (i % 20) * 0.250,
       CASE WHEN i % 3 = 0 THEN 'won' ELSE 'lost' END,
       t, t + interval '2 hours',
       CASE WHEN i % 3 = 0 THEN 2 * (500 + (i * 53) % 5000) ELSE 0 END
FROM generate_series(1, 3000) AS i,
     LATERAL (SELECT timestamptz '2024-07-01 00:00:00+00'
                     + (i - 1) * interval '1 day' * (730.0 / 3000)
                     + ((i * 104729) % 18000) * interval '1 second' AS t) AS x;

-- 29 background alerts every ~25 days, then the target alert near the end of the history.
INSERT INTO alerts (id, account_id, case_id, rule, severity, details, created_at)
SELECT gen_random_uuid(), :'acc', NULL, 'large_stake', 'medium',
       '{"stake_minor": 34500, "odds_millis": 10047}'::jsonb,
       timestamptz '2024-07-15 12:00:00+00' + (i - 1) * interval '25 days'
FROM generate_series(1, 29) AS i;
INSERT INTO alerts (id, account_id, case_id, rule, severity, details, created_at)
VALUES (:'aid', :'acc', NULL, 'large_stake', 'medium',
        '{"stake_minor": 34500, "odds_millis": 10047}'::jsonb, '2026-06-30 12:00:00+00');

\echo '== synthetic account: whole history =='
SELECT (SELECT count(*) FROM deposits WHERE account_id = :'acc') AS deposits,
       (SELECT count(*) FROM bets     WHERE account_id = :'acc') AS bets,
       (SELECT count(*) FROM alerts   WHERE account_id = :'acc') AS alerts;

-- Fresh statistics including the uncommitted rows (ANALYZE counts this transaction's own inserts).
ANALYZE deposits, bets, alerts;

SET LOCAL ROLE agent_reader;
SELECT current_user AS running_as;

SELECT a.created_at AS t_end, a.created_at - interval '720 hours' AS t_start
FROM alerts a WHERE a.id = :'aid' \gset

\echo '== window rows for the target alert =='
SELECT (SELECT count(*) FROM deposits WHERE account_id = :'acc' AND created_at BETWEEN :'t_start' AND :'t_end') AS dep_in_window,
       (SELECT count(*) FROM bets WHERE account_id = :'acc' AND placed_at BETWEEN :'t_start' AND :'t_end') AS bets_in_window,
       (SELECT count(*) FROM alerts WHERE account_id = :'acc' AND created_at BETWEEN :'t_start' AND :'t_end' AND id <> :'aid') AS other_alerts_in_window;

\echo '### Q2a DEPOSIT_COUNT_SQL'
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, SUMMARY ON)
SELECT count(*) FROM deposits
WHERE account_id = :'acc' AND created_at >= :'t_start' AND created_at <= :'t_end';

\echo '### Q2b DEPOSITS_SQL'
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, SUMMARY ON)
SELECT id, amount_minor, currency, method, created_at FROM deposits
WHERE account_id = :'acc' AND created_at >= :'t_start' AND created_at <= :'t_end'
ORDER BY created_at DESC, id DESC LIMIT 200;

\echo '### Q3a BET_COUNT_SQL'
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, SUMMARY ON)
SELECT count(*) FROM bets
WHERE account_id = :'acc' AND placed_at >= :'t_start' AND placed_at <= :'t_end';

\echo '### Q3b BETS_SQL'
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, SUMMARY ON)
SELECT id, event_ref, market, selection, stake_minor, currency, odds::text AS odds, placed_at,
       CASE WHEN settled_at <= :'t_end' THEN status ELSE 'open' END AS status,
       CASE WHEN settled_at <= :'t_end' THEN settled_at END AS settled_at,
       CASE WHEN settled_at <= :'t_end' THEN payout_minor END AS payout_minor
FROM bets
WHERE account_id = :'acc' AND placed_at >= :'t_start' AND placed_at <= :'t_end'
ORDER BY placed_at DESC, id DESC LIMIT 200;

\echo '### Q4a EARLIER_ALERT_COUNT_SQL'
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, SUMMARY ON)
SELECT count(*) FROM alerts
WHERE account_id = :'acc' AND created_at >= :'t_start' AND created_at <= :'t_end' AND id <> :'aid';

\echo '### Q4b EARLIER_ALERTS_SQL'
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, SUMMARY ON)
SELECT id, rule, severity, created_at FROM alerts
WHERE account_id = :'acc' AND created_at >= :'t_start' AND created_at <= :'t_end' AND id <> :'aid'
ORDER BY created_at DESC, id DESC LIMIT 50;

ROLLBACK;
\echo '== rolled back =='

RESET ROLE;
VACUUM (INDEX_CLEANUP ON, ANALYZE) accounts, deposits, bets, alerts;
SELECT (SELECT count(*) FROM accounts) AS accounts, (SELECT count(*) FROM deposits) AS deposits,
       (SELECT count(*) FROM bets) AS bets, (SELECT count(*) FROM alerts) AS alerts,
       (SELECT count(*) FROM accounts WHERE id = :'acc') AS synthetic_left;
