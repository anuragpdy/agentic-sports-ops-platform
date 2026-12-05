# M4 — First agent tool via MCP: `get_alert_context`

## What
A read-only MCP server `alert-context` (`src/app/mcp_servers/alert_context/`) offering ONE tool, `get_alert_context(alert_id)`,
that returns everything an investigator needs for one alert, through a database role that cannot
read the answer key. No LLM agent yet.

## Why
The agent (M5+) must investigate alerts using data, not guesses, and must never see `alert_labels`
(otherwise M9 scores are meaningless). A narrow tool + a restricted DB role = least privilege with
two walls: we only ask for what we designed, and Postgres refuses the rest.

## Decisions
- D1 **One narrow tool**, no "run any SQL" tool. Input: `alert_id` (UUID only).
- D2 **Output** (strict Pydantic model, JSON):
  - alert: id, rule, severity, created_at, details
  - account: id, country, currency, created_at, **age_days at alert time**
    = whole days, rounded down: floor((alert.created_at − account.created_at) / 1 day).
    **No `status`:** the column holds today's status, not the status at alert time (and after M5
    case actions it could encode past decisions). It can come back only with a status history.
  - window: start, end — the window below, so "no rows" is never ambiguous
  - deposits and bets in the window [alert.created_at − 30 d, alert.created_at], **both ends
    inclusive**, newest first, **capped at 200 each**, with `total` and `truncated` per list.
    Rows keep their ids (the agent cites evidence by id in M5).
  - **Bets are point-in-time:** a bet settled after alert.created_at is shown as `open`, with
    `settled_at` and `payout_minor` null (its result was not known when the alert fired)
  - `earlier_alerts`: other alerts on the account, **earlier or same-time ones only** (created_at in
    [alert.created_at − 30 d, alert.created_at], both ends inclusive, this alert excluded by id;
    one event can fire two rules at the same instant): id, rule, severity, created_at only;
    newest first, **capped at 50**, with `total` and `truncated`
  - **No look-ahead:** nothing after alert.created_at is ever returned, so the agent sees only what
    an analyst could see when the alert fired (same input for S0–S3 in M9)
  - money as integer minor units + currency; odds as decimal strings ("12.149"); times ISO 8601 UTC
  - every field has a factual description (the LLM reads them); never suggestive words such as
    "suspicious", "risky", "fraud"
- D3 **Never returned or queried:** `alert_labels`, scenario/story names, episode windows, the
  registry. A test fails if any server SQL mentions `alert_labels`.
- D4 **DB role `agent_reader`** (via a migration): SELECT only on accounts, deposits, bets, alerts;
  no write privileges; read-only by default; its own statement timeout. Its own setting
  `AGENT_DATABASE_URL` (SecretStr); the password is never in git.
- D5 **Transport: stdio** (local subprocess, no network port).
- D6 **Errors:** unknown alert → a clear tool error ("alert not found"); invalid UUID → input error.
  Never a stack trace, SQL text or connection string in a tool result or log.
- D7 **Logging:** tool name, alert_id, duration, row counts. Nothing else.
- D8 **New dependency:** the official MCP Python SDK. Check the installed version and current docs
  before use; state why + alternatives (e.g. plain function calling, FastAPI endpoint).
- D9 **Timeout:** a query that exceeds `agent_reader`'s statement timeout → a clean tool error
  ("query timed out"), no SQL text.
- D10 **Indexes on evidence, not guesses:** EXPLAIN the window queries first; add composite
  `(account_id, created_at)` indexes on deposits/alerts only if EXPLAIN shows they are needed, in
  their own migration, then EXPLAIN again.

## Done when
- [ ] Connected as `agent_reader`: `SELECT … FROM alert_labels` → permission denied; INSERT/UPDATE
      on any table → denied; SELECT on the 4 tables works. Positive control: the owner role CAN read
      alert_labels (so the denial is the role, not a missing table).
- [ ] Tool returns correct context on a loaded `sportsops_test` for a planted F1 account: its
      deposit_burst alert (burst deposits, age_days, the later big bet not yet visible) and its large_stake alert (the
      big bet, shown as open because it settled later); and for an ordinary alert.
- [ ] Window edges (exactly −30 d and exactly alert time included; 1 µs later excluded), other alerts
      (same-time included, the alert itself excluded), the 200 / 50 caps + `truncated`, unknown id,
      bad UUID and timeout are tested.
- [ ] Leak test: tool output contains no label fields or label/story words, and no row timestamped
      after the alert.
- [ ] An MCP client test lists the tool and calls it over the protocol (not just the Python function).
- [ ] Queries use indexes (EXPLAIN before and after any index migration); one call on the
      5,000-account DB timed.
- [ ] By hand: Claude Code connected as an MCP client calls the tool on dev for yesterday's F1 alert.
- [ ] Tests pass in CI (log shows passed, not skipped); card `docs/cards/mcp-alert-context.md`.

## Not today
LLM agent loop · more tools · case actions/writes (M5) · HTTP transport and auth · caching ·
I1–I4 · I9/I11 (M9).

## Questions for /start-day (answered 2026-12-02)
1. Postgres roles belong to the whole server, not to one database: dev and test share them. How
   does the migration create `agent_reader` safely when it already exists, and what does
   downgrade do? Where does the role's password come from (not git, not the migration)?
   → Create NOLOGIN only if missing (`DO $$ … IF NOT EXISTS (pg_roles) …`); grants are per
   database. Downgrade revokes this database's grants and never drops the role. LOGIN + password
   set once per server by hand (`\password`), in CI by a workflow step. Tests use `SET ROLE`; one
   real-login test checks read-only + timeout (role-level settings apply only at login).
2. Do existing indexes cover deposits/bets/alerts by (account_id, time)? If not, propose one.
   → bets yes (`ix_bets_account_id_placed_at`); deposits/alerts only `account_id`. See D10.
3. With the SDK's test client, can the protocol test run without a subprocess?
   → Likely (1.x had an in-memory client session); latest is `mcp` 2.3.0, API to be checked in
   the docs before use. Plus one stdio subprocess smoke test.
