-- EXPLAIN (ANALYZE, BUFFERS) of get_alert_context's 7 queries for one real alert (M4 S3, D10).
-- Read-only: the same transaction shape as queries.fetch_alert_context (REPEATABLE READ,
-- READ ONLY, UTC) as agent_reader, ended by ROLLBACK. Literal values, so Postgres plans each
-- query for these exact values, as it does for the app's first calls.
-- Run it twice and read the second (warm) run; VACUUM ANALYZE the tables first.
--   docker compose exec -T postgres sh -c \
--     'psql -X -v ON_ERROR_STOP=1 -v aid=<alert uuid> -U "$POSTGRES_USER" -d "$POSTGRES_DB"' \
--     < scripts/perf/explain_alert.sql
BEGIN;
SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY;
SET LOCAL TimeZone = 'UTC';
SET LOCAL ROLE agent_reader;
SELECT current_user AS running_as;

SELECT a.account_id AS acc, a.created_at AS t_end, a.created_at - interval '720 hours' AS t_start
FROM alerts a WHERE a.id = :'aid' \gset

\echo '### Q1 ALERT_SQL'
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, SUMMARY ON)
SELECT a.id, a.rule, a.severity, a.details, a.created_at,
       ac.id AS account_id, ac.country, ac.currency, ac.created_at AS account_created_at
FROM alerts a JOIN accounts ac ON ac.id = a.account_id
WHERE a.id = :'aid';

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
