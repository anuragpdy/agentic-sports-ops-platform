# Component card: `alert-context` MCP server, tool `get_alert_context` (M4)

> In progress: S1–S3 done (role, answer models, queries + indexes + timing). S4 / S5: to be added.
> Spec: `docs/specs/m04-mcp-alert-context.md`.

## What it is
One read-only tool, `get_alert_context(alert_id)`, that returns everything an investigator needs
for one alert, as of the moment the alert fired: the alert, the account (with its age at alert
time), and the account's deposits, bets and other alerts in the 30-day window before it. No LLM
yet; the agent uses it from M5.

## Why (the failure it prevents)
The agent must reason from data, not guesses, and must never see the answer key
(`alert_labels`), or the M9 benchmark is meaningless. Two walls: the tool asks only for what we
designed (no free SQL), and Postgres refuses everything else (the `agent_reader` role).

## S1 — the `agent_reader` role (a3277e9)
- Migration ② creates it NOLOGIN if missing (roles are server-wide: dev and test share it) and
  refuses a role with extra powers. SELECT on accounts, deposits, bets, alerts only; labels,
  cases and every write denied. Login defaults: read-only, `statement_timeout = 5s`.
- Login + password are switched on by hand per server (`\password`), by a workflow step in CI;
  never in git. Downgrade revokes this database's grants and never drops the role.

## S2 — answer models (528aa88)
- Strict, frozen Pydantic models; every field has a factual description (no "suspicious").
- Point-in-time in rows AND columns: nothing after the alert; a bet settled later is shown
  `open` with null result. No account `status` (it holds today's value, not the value then).
- Caps: 200 deposits, 200 bets, 50 other alerts, each with `total` and `truncated`.

## S3 — queries (f77d1b8), indexes (02b4f1f), timing (0f94982)
- 7 fixed, parameterised SQL statements in ONE `REPEATABLE READ, READ ONLY` transaction in UTC,
  so counts and lists come from the same snapshot (`src/app/mcp_servers/alert_context/queries.py`).
- Window = [alert − 720 h, alert], both ends inclusive, computed in Python (no DST drift).
- Fixed error messages: "alert not found", "query timed out"; never SQL or parameters.
- Migration ③ replaces `ix_deposits_account_id` / `ix_alerts_account_id` with
  `(account_id, created_at)` composites (create first, then drop; downgrade mirrors).

## Performance evidence

**Headline.** For a realistic heavy customer (2 years: 700 deposits, 3,000 bets, 30 alerts), the
window queries read **700 → 29 deposits** and **30 → 2 alerts** after migration ③. The Sort
stays (ties are broken by `id`, which isn't in the index); success was defined as fewer rows
read, not "Sort gone". At today's data size every query is < 0.1 ms either way.

**Index rule (decided before measuring):** add a composite only if a plan shows a Sort or
Rows Removed by Filter AND that has a measurable cost now or for a realistic heavy customer.
Cost depends on rows per account, not table size, so "10× more accounts" is not the test.

### Before → after (warm runs, as `agent_reader`)
Rows read → kept comes first. "Read" = rows the scan visited before the filter.

**Synthetic heavy customer** (target alert 2026-06-30 12:00 UTC; window: 29 dep / 123 bets / 1 alert)
| Query | Rows read → kept | Plan before → after | Buffers | Time ms |
|---|---|---|---|---|
| Q2a deposit count | **700→29 ⇒ 29→29** | bitmap on `account_id` → index-only scan on composite | 11 → 7 | 0.033 → 0.012 |
| Q2b deposits | **700→29 ⇒ 29→29** | bitmap + Sort → bitmap on composite + Sort | 11 → 6 | 0.037 → 0.018 |
| Q4a other-alert count | **30→1 ⇒ 2→1** | bitmap on `account_id` → bitmap on composite | 3 → 3 | 0.011 → 0.008 |
| Q4b other alerts | **30→1 ⇒ 2→1** | bitmap + Sort → bitmap on composite + Sort | 3 → 3 | 0.008 → 0.007 |
| Q3a/Q3b bets | 123→123 | index on `(account_id, placed_at)` (unchanged) | *not comparable* | — |

Synthetic bets "after" is **not comparable**: the first run's rollback left 3,000 dead bet index
entries (VACUUM skipped index cleanup), so the second run touched 130 pages instead of 7. The
migration doesn't touch bets; see the real alerts below for bets.

**Real heaviest alert** `5585de62-ac35-4de1-a03a-f54d3abadd8b` (window: 20 dep / 49 bets / 6 alerts)
| Query | Rows read → kept | Plan before → after | Buffers | Time ms |
|---|---|---|---|---|
| Q2a | 20→20 (all in window) | bitmap → index-only scan, 0 heap fetches | **22 → 4** | 0.073 → 0.023 |
| Q2b | 20→20 | bitmap + Sort → same on composite | 28 → 29 | 0.027 → 0.073 |
| Q3a | 49→49 | index-only scan (unchanged) | 4 → 4 | 0.020 → 0.020 |
| Q3b | 49→49 | bitmap + Sort (unchanged) | 52 → 52 | 0.074 → 0.080 |
| Q4a | 7→6 (the 1 removed is the alert itself) | bitmap → index scan on composite | 9 → 9 | 0.020 → 0.025 |
| Q4b | 7→6 | bitmap + Sort → index scan backward + Incremental Sort | 9 → 12 | 0.014 → 0.013 |

**Real typical (median) alert** `01106837-738d-428d-acf7-eac7af61700e` (window: 2 dep / 2 bets / 5 alerts)
| Query | Rows read → kept | Plan before → after | Buffers | Time ms |
|---|---|---|---|---|
| Q2a | **16→2 ⇒ 2→2** | bitmap → index-only scan, 0 heap fetches | **18 → 4** | 0.051 → 0.019 |
| Q2b | **16→2 ⇒ 2→2** | bitmap + Sort → same on composite | 24 → 11 | 0.016 → 0.021 |
| Q3a | 2→2 | index-only scan (unchanged) | 4 → 4 | 0.016 → 0.017 |
| Q3b | 2→2 | bitmap + Sort (unchanged) | 5 → 5 | 0.016 → 0.018 |
| Q4a | **10→5 ⇒ 6→5** | bitmap → bitmap on composite | 12 → 8 | 0.024 → 0.020 |
| Q4b | **10→5 ⇒ 6→5** | bitmap + Sort → same on composite | 12 → 8 | 0.011 → 0.015 |

Q1 (alert + account by primary key) is 6 buffers, < 0.04 ms, before and after.
Sub-0.1 ms time differences are run-to-run noise; rows and buffers are the measure.

### Timing of the whole call (`scripts/time_alert_context.py`, dev, seed 42)
- 100 seeded alerts, 1 warm-up, one open connection, two runs:
  **median 2.66–2.87 ms, p95 3.37–3.41 ms**, max 5.8–9.0 ms (a different alert each run: noise).
- **Connect: 13–25 ms, once** — 5 to 9 calls' worth.
- Why ~2.7 ms when the queries do ~0.3 ms of work: each call is ~10 round trips (BEGIN, 2 SETs,
  7 queries, COMMIT) plus building and validating the answer model.
- **Input for S4:** the MCP server keeps one connection open (and reconnects if it drops)
  instead of connecting per call.

### Method and caveats
- `VACUUM ANALYZE` first (fresh statistics); each EXPLAIN run twice, the warm second run reported.
- Run as `agent_reader` inside the tool's own transaction shape (REPEATABLE READ, READ ONLY, UTC).
- Heavy customer: inserted, ANALYZEd and EXPLAINed in ONE transaction, then ROLLBACK; row counts
  checked afterwards (5,000 / 37,784 / 160,172 / 4,031).
- Synthetic rows are inserted together, so they sit on a few neighbouring pages: before-buffers
  **understate** a real 2-year customer, whose rows would be spread across up to ~700 pages.
- Rolled-back rows remain as dead rows: the script now ends with
  `VACUUM (INDEX_CLEANUP ON, ANALYZE)` to force index cleanup (a plain VACUUM may skip it when
  < ~2% of pages are affected). Check it with `VACUUM (VERBOSE)` ("0 removed"), not
  `pg_stat_user_tables.n_dead_tup`: that counter is reported late and can still show the
  rolled-back rows right after a clean vacuum (seen 2026-12-07: 3,000 shown, 0 physically left).
- Laptop numbers (local Docker Postgres 18.7): compare before/after, not absolute values.

### How to re-run
- Real alert plans: `scripts/perf/explain_alert.sql` (usage in its header; pass `-v aid=<uuid>`).
- Heavy customer: `scripts/perf/explain_heavy_customer.sql` (dev DB only; always rolls back).
- Whole-call timing: `uv run python scripts/time_alert_context.py [--alerts 100] [--seed 42]`.

### Not done on purpose
- **CREATE INDEX CONCURRENTLY:** a plain CREATE INDEX blocks writes while it builds; fine for
  local/CI. A live table needs CONCURRENTLY outside a transaction → M13/M14.
- **`id` as a third index column:** would remove the Sort, but a Sort of ≤ 200 rows is cheap and
  the index would grow; the cost driver was rows read.

## S4 / S5
To be added (MCP server: tool, errors, logging, protocol tests; Claude Code connected on dev).
