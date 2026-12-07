# Progress

> Read at the start of every session (by you and by Claude Code). Update at the end of every session.

## Current
- **Milestone:** M4 (first agent tool via MCP, server `alert-context`) ▶ in progress. M3 merged as PR #6 (`9f6729a`).
- **Branch:** feat/m04-mcp-alert-context (draft PR #7, CI green)
- **Status:** S1 role, S2 answer models, S3 (queries, migration ③ indexes, timing) done; next S4.
## Exact next step
S4 (MCP server), plan first, in slices:
1. Skeleton with the official `mcp` Python SDK: a NEW dependency to approve (check the installed
   version and current docs; say why + alternatives). stdio transport, one tool `get_alert_context`.
2. One open `agent_reader` connection for the server's life (connect costs 13–25 ms vs ~2.7 ms per
   call), with reconnect if it drops.
3. Fixed error messages ("alert not found", "query timed out", bad UUID → input error); no SQL,
   parameters or URLs in results or logs.
4. Logging to stderr only (stdout is the MCP protocol channel): tool, alert_id, duration, row counts.
5. Protocol tests: an in-memory MCP client lists and calls the tool; one stdio subprocess smoke test.
Then S5: Claude Code calls the tool on dev for an F1 alert, finish the card, PR.

## Done
- Setup (2026-11-19): template repo public + CI green; platform repo created from it; PR #1 rename, PR #2 kickoff kit; /start-day verified (stops with no spec)
- Day 1 (2026-11-20): Postgres 18.7 + pgvector 0.8.7 and Redis 8.10.3 in compose (healthchecks, 127.0.0.1-only ports, one .env for uv run and compose); `/health` = liveness only; new `/ready` checks both concurrently with a 1 s timeout (Postgres down → 503, Redis down → 200 degraded). 27 tests; break tests passed by hand (Redis stop, Postgres stop, Postgres pause → timeout in 1.01 s, app boot with Postgres down; all recover without app restart). Card: docs/cards/health-check.md. PR: PR #3.
- M2 (2026-11-25): six tables (accounts, deposits, bets, alerts, cases, alert_labels) via SQLAlchemy models + one reviewed Alembic migration; DB rules: FKs (no cascade), NOT NULL, CHECKs for amounts, odds > 1, ISO codes, allowed values, bet/case state, alerts.details is a JSON object; strict frozen Pydantic read models; migrations get connect_timeout 10 s + lock_timeout 5 s. 90 tests (32 integration against sportsops_test: up/down/up, no drift, 25 constraint tests naming the rule that fired, read models, lock timeout); CI runs them against a Postgres service container; pytest-timeout 60 s. Hand break tests done on dev. Card: docs/cards/data-model.md. PR #5, merged as 6fa33b4.
- M3 day 1 (2026-11-26): spec settled (95cfe5e); S1 strict create models, closes I5 + I6 (d58907d); S2 seeded core, single-currency AUD book (cc211b8); S3 fraud stories F1/F2 + look-alikes L1/L2 + in-memory registry (6ac1be9); S4 behaviour-only alert rules with cooldown + stake escalation (d4bea24); ordinary variety (match-day top-ups, high rollers) + scripts/sim_report.py (a7d5df6). Alert mix at 5,000 accounts, seed 42: fraud-in-episode 22.3%, look-alikes 26.0%, ordinary 51.5%. 194 tests.
- M3 day 2 (2026-12-01): fix(sim) ordinary variety + signup range for planted accounts (fc24726); S5 labels (fraud = F1/F2 AND trigger time inside the episode) + D7 leakage tests with computed tolerances and positive controls, held-out seed 2718 + guard (9ec5453); CLAUDE.md lessons (cb6b4d3); timeouts → app.db.limits (1928900); S6 writer: EXCLUSIVE lock → empty check → one-transaction insert, shuffled order (6202ba9); `python -m app.sim` CLI (c8ce817); card docs/cards/simulator.md (a811be1). Seed 42: 37,784 deposits, 160,172 bets, 4,031 alerts (823 fraud). 260 tests (46 integration). Hand run, 5,000 accounts: generate 1.54 s, insert 4.28 s; second run refused, exit 1.
- M4 so far (2026-12-02 → 05): spec 503ccd7 + decisions d25dad1 (window [alert − 720 h, alert], no look-ahead; alert-context name; reporting style in CLAUDE.md); S1 agent_reader role a3277e9 (read 4 tables, labels/cases/writes denied; dev card switched on by hand, 44 tests pass locally with 0 skipped); deny list 4b2aa8b (no plain python/python3/sed for Claude Code); S2 point-in-time answer models 528aa88 (bets settled later shown open, no account status, caps 200/200/50); S3 slice 1 queries f77d1b8 (7 parameterised SQL in one REPEATABLE READ READ ONLY snapshot, oracle matches 205 alerts). 396 tests (107 integration).
- M4 S3 slice 2 (2026-12-07): EXPLAIN evidence → migration ③ 02b4f1f ((account_id, created_at) on deposits and alerts, replacing the account_id indexes; create first, then drop) → timing script 0f94982. Synthetic heavy customer (700 dep / 3,000 bets / 30 alerts, one rolled-back transaction on dev): deposits read 700 → 29, alerts 30 → 2; Sort stays. Real alerts: deposit count now index-only (18–22 → 4 buffers). Whole call on dev: median ~2.7 ms, p95 ~3.4 ms; connect 13–25 ms once. Evidence + re-run scripts: docs/cards/mcp-alert-context.md, scripts/perf/. 414 tests.

## Open questions / known issues
- **I1 (medium):** every /ready call opens a fresh Postgres + Redis connection with no cap; ~100 concurrent calls could exhaust Postgres `max_connections` (100). Safe today (127.0.0.1 only). Fix before /ready faces a load balancer: cache the result 1–2 s or allow one in-flight check (src/app/core/readiness.py, src/app/core/dependency_checks.py).
- **I2 (medium):** DATABASE_URL / REDIS_URL default to localhost, so a missing setting in staging/prod starts "fine" and only shows as /ready 503. Make them required when app_env is not local/ci (src/app/core/config.py).
- **I3 (low):** a WARNING is logged on every failed /ready poll (log noise during an outage). Consider logging state changes only (src/app/core/readiness.py).
- **I4 (low):** compose `env_file: required: false` is misleading (the `${POSTGRES_*:?}` checks need .env anyway), and the app container also receives POSTGRES_PASSWORD via env_file though it only needs DATABASE_URL (docker-compose.yml).
- ~~**I5 (low):** odds NUMERIC(8,3) silently rounds extra decimals.~~ **Closed by d58907d:** `BetCreate` rejects odds that rounding to 3 dp would change, or that don't fit NUMERIC(8,3) (src/app/schemas/create.py).
- ~~**I6 (low):** a naive datetime is stored as if it were UTC.~~ **Closed by d58907d:** create models reject naive and non-UTC datetimes (src/app/schemas/create.py).
- **I7 (low, accepted scope):** rules across tables or columns not enforced: deposit/bet currency = account currency (needs a trigger), a lost bet with payout > 0, closed_at < opened_at, closed_at set on an open case (src/app/db/models.py bets/cases CHECKs). The simulator (M3) must keep them consistent; revisit if real writers appear (M5 case actions). The one-row part (lost bet → payout 0) is now enforced by `BetCreate` (d58907d).
- **I8 (low):** closed/suspended accounts keep betting to the end of the window (status is random and label-independent, D7, but has no effect on activity). Recorded in the M3 spec's "Known simplifications" (src/app/sim/population.py).
- **I9 (medium, revisit M9):** planted stories are perfectly separable by their full signal combination (every fraud account has it; no look-alike or ordinary account does: 0/4500 at seed 42). Before the benchmark, consider fraud variants missing one signal and harder look-alikes (src/app/sim/stories.py). Edge: 2–4% of F1 accounts sign up after end − 14 d, the last possible ordinary signup (an F1 episode can fall in the last 14 days), so a very late signup implies a planted account.
- **I11 (medium, revisit M9 with I9):** L1/L2 raise 4–5× more out-of-episode alerts per account than ordinary customers (seed 42: L1 2.33, L2 1.72 vs ordinary 0.43), from the look-alike high-roller quotas. A reverse tell: "many background alerts → not fraud" (src/app/sim/stories.py L1_BORROW / l2_high_roller_share).
- **I10 (low):** `alert_labels.scenario` has no DB CHECK and `AlertLabelCreate.scenario` is a plain `str`; the allowed set (F1/L1/F2/L2/ordinary) lives only in `app.sim.labels.Scenario`. Add a CHECK (and a values.py Literal) in the next migration, likely M5 (src/app/db/models.py alert_labels, src/app/schemas/create.py).
- ~~**I12 (security):** a test printed the local DB password once (2026-12-01).~~ **Closed:** the test now asserts on a plain bool; the password was rotated (`\password` + .env). No secret is in git.
- **I13 (low):** the M2 migration lock-timeout test still uses a 4–10 s band copied without measuring; tighten it to [5.0, 6.5) s like the writer test (tests/integration/test_migrations.py).
- Known constraint: POSTGRES_PASSWORD must be letters/numbers only (inserted into a URL unencoded). REDIS_URL must become SecretStr if Redis ever gets a password.
- **I14 (low, revisit M13):** migration ② needs rights to create/alter roles; a hosted database's migration user might not have them. Fine locally and in CI.

## Decisions since last update
- M3 S5–S6: label = fraud only if the account is F1/F2 AND the alert's trigger time is inside the episode (both ends
  inclusive); scenario = the account's story. Leakage tests compare like with like (N and W are allowed signals: F1
  vs new accounts, F2 vs accounts old enough to wake up), tolerances from formula + n, each with a positive control.
  Held-out seed 2718 (seed 7 was viewed). Writer: LOCK TABLE … IN EXCLUSIVE MODE before the empty check (two runs
  can't both see empty tables); insert order from a second seeded stream; SQLAlchemy Core executemany (COPY kept
  for M14); no wipe flag; CLI only when APP_ENV is local/ci. Details: spec D3/D6/D7/D8 and the commit messages.
- Lesson: never put a secret on either side of an assert (pytest prints both sides on failure); assert on a bool.
- M3: single-currency AUD book (country AU), money assumptions in SimConfig; create models reject bad odds/times, never round.
  Alert de-duplication = 7-day cooldown per (account, rule), but stake rules escalate (a larger stake re-fires).
  Stake jump (J, relative to own history) is a separate signal from big stake (B, absolute); look-alikes borrow at most
  one fraud signal by exact quota. Details: docs/specs/m03-simulator.md, plus the S3/S4 commit messages (6ac1be9, d4bea24).
- /health and /ready split (liveness vs readiness); Postgres critical, Redis optional until it stores idempotency keys / rate limits. See docs/specs/day01-kickoff.md.
- psycopg[binary] 3 over asyncpg (ships type hints, works with mypy strict); redis-py for Redis.
- Readiness probes do not retry (the caller's polling is the retry); redis-py's default 10 retries disabled on purpose.
- Postgres 18 over 19 (19 only ~2 months old; tooling may lag). PG18+ images need the volume at /var/lib/postgresql.
- M2: decisions recorded in docs/specs/m02-data-model.md (uuid4 until M14; bets carry currency; TEXT + CHECK not ENUM; no created_at default until M5; no separate bets.account_id index; separate sportsops_test DB with *_test guard). Also: SQLAlchemy 2.1 + Alembic 1.20 (approved deps); pytest-timeout (dev); read models strict + frozen; value rules live only in the DB; first migration edited in place before push (same revision id) to add the details CHECK.
- Learned: `alembic check` does not compare CHECK constraints, so constraint tests (not the drift test) prove CHECKs exist.
- No ADR written: these are recorded in the spec and commit messages. Consider an ADR if the Postgres version or Redis criticality is revisited.
- M4: one narrow tool (no free SQL); DB role agent_reader is the second wall (grants = wall, read-only/timeout defaults = safety net); role created by migration (NOLOGIN, no password, never dropped on downgrade), switched on by hand per server, CI uses a throwaway password via psql; AGENT_DATABASE_URL has no default; point-in-time in rows AND columns; account status dropped until a status history exists; indexes only on EXPLAIN evidence. Details: docs/specs/m04-mcp-alert-context.md.
- Working: I make all commits myself (no co-author line); CLAUDE.md reporting style; deny list enforces uv-only and Edit-only.
- M4 S3 indexes: add a composite only if a plan shows Sort or Rows Removed by Filter AND it costs
  something now or for a realistic heavy customer (rows per account drive cost, not table size).
  Success = fewer rows read (and buffers), not "Sort gone"; no `id` third column; CONCURRENTLY → M13/M14.
- Measuring with synthetic rows: ONE session, ONE transaction, always ROLLBACK, agent_reader via
  SET LOCAL ROLE; then a forced VACUUM (INDEX_CLEANUP ON, ANALYZE) and a row-count check.
- S4: the MCP server reuses one open connection (connect is 5–9× a call), reconnecting if needed.

## Things I don't fully understand yet (ask in the next mentoring chat)
-
