"""`uv run python -m app.sim [--seed 42] [--accounts 5000]`: fill an EMPTY database.

Writes to DATABASE_URL (Settings), only when APP_ENV is local or ci. There is deliberately
no wipe/reset flag: resetting stays a manual step,
    uv run alembic downgrade base && uv run alembic upgrade head
Exit codes: 0 written; 1 refused or failed, with the reason logged at ERROR and nothing
written (the writer is all-or-nothing).
"""

import argparse
import logging
import sys
import time
from collections.abc import Sequence

from pydantic import ValidationError
from sqlalchemy import create_engine, pool

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.db.limits import CONNECT_TIMEOUT_SECONDS
from app.db.url import sqlalchemy_url
from app.sim.build import generate, insert_order
from app.sim.config import SimConfig
from app.sim.stories import story_counts
from app.sim.writer import WriteRefused, write

log = logging.getLogger("app.sim")

ALLOWED_ENVS = ("local", "ci")


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m app.sim",
        description="Fill an empty database with one seeded simulated sportsbook.",
    )
    parser.add_argument("--seed", type=int, default=42, help="generation seed (default 42)")
    parser.add_argument(
        "--accounts", type=int, default=5_000, help="number of accounts (default 5000)"
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    settings = get_settings()
    configure_logging(settings.log_level)

    if settings.app_env not in ALLOWED_ENVS:
        log.error(
            "refusing to run: APP_ENV is %r; the simulator only writes when APP_ENV is %s",
            settings.app_env,
            " or ".join(ALLOWED_ENVS),
        )
        return 1

    try:
        cfg = SimConfig(accounts=args.accounts)
        story_counts(cfg)  # too few accounts for the story minimums -> clear ValueError
    except ValidationError as exc:
        log.error("invalid --accounts %s: %s", args.accounts, exc.errors()[0]["msg"])
        return 1
    except ValueError as exc:
        log.error("invalid --accounts: %s", exc)
        return 1

    url = sqlalchemy_url(settings.database_url.get_secret_value())
    # Host, port and name only: the URL itself would carry the password.
    log.info("target database: host=%s port=%s database=%s", url.host, url.port, url.database)

    started = time.perf_counter()
    result = generate(args.seed, cfg)
    order = insert_order(result, args.seed)
    generated = time.perf_counter() - started
    log.info(
        "generated seed %d, %d accounts in %.2f s; inserting", args.seed, cfg.accounts, generated
    )

    engine = create_engine(
        url, poolclass=pool.NullPool, connect_args={"connect_timeout": CONNECT_TIMEOUT_SECONDS}
    )
    started = time.perf_counter()
    try:
        summary = write(engine, order)
    except WriteRefused as exc:
        log.error("%s", exc)
        return 1
    finally:
        engine.dispose()
    inserted = time.perf_counter() - started

    for table, rows in summary.rows.items():
        log.info("  %-13s %7d rows", table, rows)
    log.info(
        "done: generate %.2f s, insert %.2f s, total %.2f s",
        generated,
        inserted,
        generated + inserted,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
