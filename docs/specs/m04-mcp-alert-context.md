# M4 — First agent tool via MCP: `get_alert_context`

## What
A read-only MCP server (`src/app/mcp_servers/`) offering ONE tool, `get_alert_context(alert_id)`,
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
  - account: id, status, country, currency, created_at, **age_days at alert time**
  - deposits and bets in the window [alert.created_at − 30 d, alert.created_at + 1 d], newest first,
    **capped at 200 each**, with `total` and `truncated` per list
  - other alerts on the account in the same window: id, rule, severity, created_at only
  - money as integer minor units + currency; odds as decimal strings ("12.149"); times ISO 8601 UTC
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

## Done when
- [ ] Connected as `agent_reader`: `SELECT … FROM alert_labels` → permission denied; INSERT/UPDATE
      on any table → denied; SELECT on the 4 tables works. Positive control: the owner role CAN read
      alert_labels (so the denial is the role, not a missing table).
- [ ] Tool returns correct context for a planted F1 alert on a loaded `sportsops_test`
      (burst deposits, the big bet, age_days) and for an ordinary alert.
- [ ] Window edges, the 200 cap + `truncated`, unknown id and bad UUID are tested.
- [ ] Leak test: tool output contains no label fields or label/story words.
- [ ] An MCP client test lists the tool and calls it over the protocol (not just the Python function).
- [ ] Queries use indexes (EXPLAIN shown for one call); one call on the 5,000-account DB timed.
- [ ] By hand: Claude Code connected as an MCP client calls the tool on dev for yesterday's F1 alert.
- [ ] Tests pass in CI (log shows passed, not skipped); card `docs/cards/mcp-alert-context.md`.

## Not today
LLM agent loop · more tools · case actions/writes (M5) · HTTP transport and auth · caching ·
I1–I4 · I9/I11 (M9).

## Questions for /start-day
1. Postgres roles belong to the whole server, not to one database: dev and test share them. How
   does the migration create `agent_reader` safely when it already exists, and what does
   downgrade do? Where does the role's password come from (not git, not the migration)?
2. Do existing indexes cover deposits/bets/alerts by (account_id, time)? If not, propose one.
3. With the SDK's test client, can the protocol test run without a subprocess?
