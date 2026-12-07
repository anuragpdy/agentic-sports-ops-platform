# Project: Agentic Sports Ops Platform

> Global rules live in ~/.claude/CLAUDE.md. This file adds only what is specific to this repo.

## Purpose
An internal AI operations platform for regulated risk and compliance work, using a simulated
sportsbook as the worked example. Analysts investigate streamed risk alerts (workflow A) and ask
multi-document policy questions (workflow B). Every answer is evidence-backed; every consequential
action needs human approval. Headline result: a measured comparison of rules vs single LLM call vs
single agent vs multi-agent (systems S0-S3). All data is public or synthetic; nothing from any
former employer.

## Sources of truth (read these, never rely on memory)
- `docs/progress.md` — where we are and the exact next step. **Read it at the start of every session.**
- `docs/plan.md` — the 28-day plan and later phases.
- `docs/architecture.md` — components, flows, scale targets.
- `docs/specs/` — one spec per day/module, written before code. **The spec wins over your ideas;**
  if the spec looks wrong, say so and stop; don't silently deviate.
- `docs/decisions/` — ADRs. `docs/cards/` — component cards.

## Architecture (short)
- `src/app/api/` FastAPI routers · `src/app/worker/` event consumer + case runner
- `src/app/agents/` LangGraph graphs, state · `src/app/prompts/` versioned prompt files
- `src/app/guardrails/` validation, permissions, budgets · `src/app/llm/` provider interface + router
- `src/app/schemas/` pydantic models · `src/app/mcp_servers/` one folder per MCP server (e.g. `alert_context/`)
- `src/app/sim/` simulator (`python -m app.sim`) · `retrieval/` ingestion, parsing, search, rerank · `ml/` risk model
- `evals/` datasets, scorers, baselines S0-S3 · `tests/` unit, integration, chaos
(Folders are created when their day arrives, not before.)

## Commands
- Sync: `uv sync` · Tests: `uv run pytest` · Lint/format: `uv run ruff check . --fix && uv run ruff format .`
- Types: `uv run mypy` · Evals: `uv run python -m evals.run_evals`
- Stack: `docker compose up -d` · Logs: `docker compose logs -f <service>`
- Migrations: `uv run alembic upgrade head` · Integration tests only: `uv run pytest -m integration`
  (needs TEST_DATABASE_URL → `sportsops_test`; see `.env.example`)

## Working rules for this repo
- One milestone per branch: `feat/mNN-<slug>` (e.g. `feat/m02-data-model`). Work only on the current milestone's spec.
- Plan first (plan mode), wait for approval, then build in small slices; explain each file you change.
- Never claim something works without showing the command and its output.
- Code facts: read the file and cite `path:line`; don't answer from memory.
- Library facts: check the installed version (`uv tree`, `uv pip show <pkg>`) and current docs before
  using an API you're unsure of. Say "I'm not sure" rather than guess.
- Tests never call real LLM APIs (use the fake provider or recorded responses).
- No new dependency without saying why and what the alternatives were.
- At the end of a session, update `docs/progress.md` (done, open issues, exact next step).
- Commit messages: I make all commits myself; propose messages without a Co-Authored-By line.

## Reporting style (for Pady)
Pady is a data scientist, new to backend and software engineering. Explain as to a newcomer:
- Start with **"In plain words"**: 5–7 short sentences. Say *why* before *how*.
- Define every technical term the first time, in one plain sentence, before using it.
- Use **one concrete example from this project**, built step by step (real values, a small diagram if it helps).
- Add an everyday analogy. Where data-science ideas match (leakage, point-in-time, sampling), say so.
- Tables only after the idea is clear. No stacked jargon; one idea per sentence.
- For tests, list them under: **Normal / Never / Edges / Outside / Can it fail?**
- For each decision: what it is, why, the alternative, and the risk, in plain words.
- End with **"Decisions I need from you"**: at most 3, each with your recommendation.

## Lessons learned
- Never commit before I approve the slice; stop and show the diff first.
- Never read or edit .env; tell me what to change and I'll do it.
- No retries inside health probes; the caller's next poll is the retry.
- Measure the generated data for tells; a zero count needs a positive control.
- Never run the held-out seed during development.
- uv run only; use the Edit tool for text edits, never system python.
- Absence tests need a twin that proves the check can see the thing.
- Measurements must leave the DB as found, physically too (VACUUM after rollback).
