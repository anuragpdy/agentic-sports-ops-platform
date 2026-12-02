# Component card: Simulated sportsbook + ground truth (M3)

## What it is
A seeded simulator (`src/app/sim/`) that fills five of the six M2 tables with synthetic data:
ordinary customers, two planted fraud stories (F1, F2), their innocent look-alikes (L1, L2),
behaviour-only alert rules, and an answer key (`alert_labels`). `cases` stays empty.
Same seed → same rows. Spec: `docs/specs/m03-simulator.md`.

## Signal table
Thresholds are measured from the rows by `src/app/sim/signals.py` (an evaluation tool; the alert
rules never import it). Rule thresholds live in `RuleConfig` (`src/app/sim/rules.py`).
Stories: `F1_SIGNALS` stories.py:54, `F2_SIGNALS` stories.py:57; borrow quotas `L1_BORROW`
stories.py:58, `L2_BORROW` stories.py:65 (each look-alike borrows at most one, in equal quotas).

| Signal | Measures | Threshold (signals.py) | Fraud | Borrowed by | Alert rule (rules.py) |
|---|---|---|---|---|---|
| N new account | account opened shortly before the episode | created ≥ episode start − 14 d (:20, :51) | F1 | L1 | none |
| D deposit burst | many deposits close together in the episode | ≥ 3 deposits within 60 min (:21, :53) | F1 | — (L1's base) | `deposit_burst`: ≥ 3 deposits in 60 min (:40, :160) |
| B big stake | an absolutely large stake in the episode | stake ≥ A$200 (:22, :58) | F1 | L1 | `large_stake`: ≥ A$200, high ≥ A$1,000 (:42, :172) |
| O long odds | a long shot in the episode | odds ≥ 8.0 (:23, :60) | F1, F2 | L1, L2 | `long_odds_stake`: odds ≥ 8.0 AND stake ≥ A$50 (:44–45, :177) |
| W wake-up | first activity after a silence, with history before it | no activity in the 45 d before the episode, ≥ 1 earlier bet (:24, :62) | F2 | — (L2's base) | `dormant_reactivation`: silent ≥ 45 d (:46, :145) |
| J stake jump | a stake far above the account's own history | ≥ 5 × median of earlier bets (:25, :68) | F2 | L1, L2 | `stake_spike`: ≥ 5 × median of last 20 bets, needs ≥ 3 (:47, :188) |

Notes: J is not in F1's signature but appears in most F1s (small early bets, then the big one),
which is why L1 borrows it. Rules are de-duplicated per (account, rule) for 7 d (rules.py:50);
stake rules re-fire when the stake is larger (rules.py:54).

## Numbers at seed 42 (default 5,000 accounts)
| Table | Rows |
|---|---|
| accounts | 5,000 (F1 100, F2 100, L1 150, L2 150, ordinary 4,500) |
| deposits | 37,784 |
| bets | 160,172 |
| alerts | 4,031 |
| alert_labels | 4,031 (fraud 823, benign 3,208) |
| cases | 0 |

Alert mix: fraud in episode 20.4% · look-alikes 28.6% · ordinary 48.4% · fraud account outside
its episode 2.6% (benign). Source: `scripts/sim_report.py --seed 42`, in memory; the CLI inserts
the same rows (the shuffle only changes order).

Timing (hand run, `python -m app.sim --seed 42`, local Docker Postgres): insert 4.28 s;
generate 1.54 s, total 5.83 s.: copy from the `done:` log line. In-memory generate from sim_report: 1.50 s.


## How to run / reset
```sh
uv run python -m app.sim --seed 42 [--accounts 5000]   # needs an empty DB; APP_ENV local or ci
uv run python scripts/sim_report.py --seed 42          # alert mix per story (dev tool, in memory)
uv run alembic downgrade base && uv run alembic upgrade head   # reset by hand (no wipe flag)
```
Seeds: dev 42 (tuning). Held-out 2718 (final scores only, M9; never run before M9; a test fails if
it appears in src/, tests/ or scripts/).

## Known limits
- **I8:** closed and suspended accounts keep betting to the end of the window.
- **I9:** stories are perfectly separable by their full signal combination; 2–4% of F1 sign up after the last possible ordinary signup (end − 14 d).
- **I10:** `alert_labels.scenario` has no DB CHECK; allowed values live only in `app.sim.labels.Scenario`.
- **I11:** L1/L2 raise 4–5× more out-of-episode alerts than ordinary customers (look-alike high-roller quotas).
- **Test power:** F1 vs L1-with-N created_at test has m = 30 (KS limit ≈ 0.41), so it catches clustering, not a modest shift.
- **Test power:** out-of-episode alert rate test: counts are heavy-tailed (sd ≈ 2), band ≈ 0.5–0.8; catches a rate near zero, misses ~2× ordinary.
- **Test power:** status test (F1+F2, n = 200, allowed [2, 21] non-active) catches a status that tracks the label, not a small tilt.
- **Test power:** every leakage check runs on one seed (42) at α = 0.001; KS limits are asymptotic (slightly lenient).

## Why we need it (the failure it prevents)
The agent needs a practice exam with an answer key. Real sportsbook data is confidential and has
no reliable labels; random data has no stories to find. The simulator plants known fraud stories
among innocent look-alikes, so we know the right answer for every alert and can score the agent
(M9). Same seed → same exam, so two agent versions are compared on identical data.

## What breaks without it
- No answer key → "the agent seems right" is an opinion, not a measurement.
- No look-alikes → the agent learns "every alert is fraud" and still scores well.
- No fixed seed → a score change could come from new data, not a better agent.
- No leakage tests → the agent can cheat on accidents: today we found F2 signups drawn from an
  earlier date range (created_at gave fraud away) and fraud accounts with no ordinary alerts
  (the account's label was the alert's label). Both were fixed before the answer key was committed.

## Alternatives and why not
- **Public fraud datasets** (e.g. card-fraud sets): not a sportsbook, no stories, labels per row
  not per episode, and we can't control leaks.
- **LLM-generated data:** not reproducible, costly, and hard to prove leak-free.
- **Synthetic-data libraries (Faker, SDV):** realistic columns, but no planted episodes with exact
  ground truth; a new dependency for little gain.
- **COPY instead of executemany:** 3–5× faster, but bypasses SQLAlchemy types; 4.3 s is fine at
  this size. Switch when loads get large.
- **Advisory lock instead of a table lock:** only stops other simulator runs, not other writers.
- **A `--wipe` flag:** one typo deletes data; reset stays a deliberate manual step.

## How it behaves under failure
- Generation is pure and in memory: it can't half-fail the database.
- The write is one transaction: any error (FK, CHECK, crash) rolls back all six tables.
- Tables already have rows → refused, exit 1, nothing written, reset hint shown.
- Another session holds the tables → fails after the 5 s lock timeout instead of queueing.
- Stuck statement → 60 s statement timeout; unreachable DB → 10 s connect timeout. No retries:
  a failed load is re-run by hand.
- APP_ENV not local/ci, or too few accounts → refused before touching the database.

## How it scales (Sportsbet tier ~2.4M customers; Junglee tier ~150M users)
- Today: 5,000 accounts → ~211k rows, generate 1.5 s, insert 4.3 s (~47k rows/s).
- Sportsbet tier (~480×): ~77M bets ≈ 30 min to insert this way, and the whole exam no longer fits
  in memory. Change: generate in chunks of accounts and stream them, COPY instead of executemany,
  load into a staging schema and swap it in, build indexes after loading, partition bets by month.
- Junglee tier: don't simulate everyone. An evaluation needs a representative, enriched sample;
  pure load testing uses separate tools.

## How this maps to production at a large company
- Labels come from investigated cases, chargebacks and confirmed fraud: late, noisy and
  incomplete, unlike our exact answer key.
- The label store is separate, with restricted, audited access (our M4 DB role does the same).
- Seeds ≈ versioned datasets; the held-out seed ≈ a frozen evaluation set nobody tunes on.
- Synthetic scenarios are still used in production for regression tests and red-teaming,
  because real fraud is rare and you can't wait for it.

## What we monitor
For the simulator (a dev tool): leakage and seed tests in CI, row counts per table, alert mix per
story (`sim_report`), generate and insert time.
In a real system, the equivalent: alert volume per rule, label delay and coverage, fraud
prevalence over time, false-positive rate per rule.

## Interview questions
1. How do you know your labels are right? → A pure labelling step from a registry; hand-made edge
   cases at both window ends; one label per alert enforced by the primary key.
2. What is leakage, and how did you test for it? → The exam hinting at the answer; KS tests on
   order and signup date, a status test, an import test. Each shown to fail on a leaky version.
3. Why compare F1 with other new accounts, not with everyone? → "New account" is an allowed
   signal; the leak question is whether F1 differs from accounts that could have been F1.
4. Two loads start at once: what happens? → EXCLUSIVE lock before the emptiness check; the second
   fails after 5 s. Without the lock, different seeds would mix two exams.
5. Why a held-out seed, and what did you do when it was viewed? → A sealed exam; we replaced it
   (7 → 2718) and added a guard test.
6. How would this change at 100× scale? → Stream in chunks, COPY, staging-schema swap.
