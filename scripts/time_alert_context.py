"""Time get_alert_context's query layer on a loaded database (M4 S3, spec "one call timed").

Usage: uv run python scripts/time_alert_context.py [--alerts 100] [--seed 42]

A dev measurement, not a test and not used by the app. Read-only by construction: it
connects ONLY through AGENT_DATABASE_URL (the agent_reader login: SELECT on four tables,
read-only by default) and refuses if the login is anyone else. It runs only when APP_ENV is
local, so it never puts load on a shared database by accident.

What is timed: fetch_alert_context() on ONE open connection (the 7 queries in one read-only
snapshot, plus building and validating the answer model), with time.perf_counter. Opening
the connection is a one-time cost, reported separately. One warm-up call (an alert outside
the sample) first loads catalog caches, so call 1 isn't an outlier for a reason we know.
"""

import argparse
import math
import random
import sys
import time
import uuid
from collections.abc import Sequence

from sqlalchemy import create_engine, pool, text

from app.core.config import get_settings
from app.db.limits import CONNECT_TIMEOUT_SECONDS
from app.db.url import sqlalchemy_url
from app.mcp_servers.alert_context.queries import fetch_alert_context

ALLOWED_ENVS = ("local",)
EXPECTED_ROLE = "agent_reader"


def nearest_rank(values: Sequence[float], percent: float) -> float:
    """The `percent`-th percentile by the nearest-rank method.

    Sort the values; the answer is the value at rank ceil(percent / 100 * n), counting from 1.
    It is always one of the measured values (no interpolation between two calls), so "p95"
    names a real call. For n = 100, p95 is rank 95: five calls are slower, so it is the
    6th-slowest call. For an even n, p50 is the lower of the two middle values.
    """
    if not values:
        raise ValueError("nearest_rank needs at least one value")
    if not 0 < percent <= 100:
        raise ValueError(f"percent must be in (0, 100], got {percent}")
    ordered = sorted(values)
    rank = math.ceil(percent / 100 * len(ordered))
    return ordered[rank - 1]


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Time fetch_alert_context as agent_reader.")
    parser.add_argument("--alerts", type=int, default=100, help="alerts to time (default 100)")
    parser.add_argument("--seed", type=int, default=42, help="sampling seed (default 42)")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    settings = get_settings()
    if settings.app_env not in ALLOWED_ENVS:
        print(f"refusing to run: APP_ENV is {settings.app_env!r}; allowed: {ALLOWED_ENVS}")
        return 1
    if settings.agent_database_url is None:
        print("refusing to run: AGENT_DATABASE_URL is not set (agent_reader login required)")
        return 1

    url = sqlalchemy_url(settings.agent_database_url.get_secret_value())
    engine = create_engine(
        url, poolclass=pool.NullPool, connect_args={"connect_timeout": CONNECT_TIMEOUT_SECONDS}
    )
    try:
        started = time.perf_counter()
        conn = engine.connect()
        connect_ms = (time.perf_counter() - started) * 1000
        with conn:
            with conn.begin():
                role = conn.execute(text("SELECT current_user")).scalar_one()
                if role != EXPECTED_ROLE:
                    print(f"refusing to run: logged in as {role!r}, expected {EXPECTED_ROLE!r}")
                    return 1
                ids: list[uuid.UUID] = list(
                    conn.execute(text("SELECT id FROM alerts ORDER BY id")).scalars()
                )
            if len(ids) < args.alerts + 1:
                print(f"refusing to run: {len(ids)} alerts, need {args.alerts + 1}")
                return 1

            # Host, port, database and role only: the URL itself would carry the password.
            print(
                f"target: host={url.host} port={url.port} database={url.database} "
                f"role={role} alerts={len(ids)}"
            )
            picked = random.Random(args.seed).sample(ids, args.alerts + 1)
            warm_up, sample = picked[0], picked[1:]

            fetch_alert_context(conn, warm_up)
            timings: list[tuple[float, uuid.UUID]] = []
            for alert_id in sample:
                t0 = time.perf_counter()
                fetch_alert_context(conn, alert_id)
                timings.append(((time.perf_counter() - t0) * 1000, alert_id))
    finally:
        engine.dispose()

    ms = [t for t, _ in timings]
    slowest_ms, slowest_id = max(timings)
    print(f"connect (one-time, not in the timings): {connect_ms:.2f} ms")
    print(f"calls: {len(ms)} (seed {args.seed}, after 1 warm-up call), one open connection")
    print(
        f"median {nearest_rank(ms, 50):.2f} ms · p95 {nearest_rank(ms, 95):.2f} ms · "
        f"max {slowest_ms:.2f} ms"
    )
    print(f"slowest alert: {slowest_id}")
    print(
        f"note: percentiles are nearest-rank; with {len(ms)} calls, p95 is rough "
        f"(about the {len(ms) - math.ceil(0.95 * len(ms)) + 1}th-slowest call)."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
