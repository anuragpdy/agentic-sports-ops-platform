"""Read one alert's context from Postgres as of the alert's created_at (M4 spec D2, S3).

Seven fixed SQL statements, run inside ONE read-only REPEATABLE READ transaction:
- REPEATABLE READ: every statement reads the same snapshot, so each list's count and items
  agree even while the simulator writes. (Postgres's default, READ COMMITTED, takes a new
  snapshot per statement.) Read-only, repeatable read never raises serialization failures.
- READ ONLY: agent_reader is read-only by default already; this holds even if the role changes.
- TimeZone UTC (SET LOCAL, this transaction only): timestamptz values come back in the
  session time zone, and the answer models accept only UTC.

The SQL is plain text with bound parameters (never built from strings); a unit test scans
every *_SQL constant (no alert_labels, no label/scenario, no account status). The 30-day
window is computed in Python (exactly 720 h), not with SQL `interval '30 days'`, which adds
calendar days in the session time zone and so drifts by an hour across a DST change.

Bets are rewound in SQL: a bet settled after the alert comes back as open with nulls, so
its real result never enters this process (and can't be logged by mistake).

The answer models re-check point-in-time; a query bug raises ValidationError, not a leak.
"""

import uuid
from datetime import datetime, timedelta
from typing import Any

from psycopg.errors import QueryCanceled
from sqlalchemy import Connection, text
from sqlalchemy.exc import OperationalError

from app.schemas.alert_context import (
    MAX_BETS,
    MAX_DEPOSITS,
    MAX_EARLIER_ALERTS,
    WINDOW_DAYS,
    AccountInfo,
    AlertContext,
    AlertInfo,
    AlertSummary,
    AlertSummaryList,
    BetItem,
    BetList,
    DepositItem,
    DepositList,
    Window,
)

# --- The SQL (fixed text; values only as :parameters) -----------------------------------------

# Must be the transaction's first statement (before any query takes the snapshot).
SNAPSHOT_SQL = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
UTC_SQL = "SET LOCAL TimeZone = 'UTC'"

# Q1. The alert and its account, by primary key. No account status (spec D2).
ALERT_SQL = """
SELECT a.id, a.rule, a.severity, a.details, a.created_at,
       ac.id AS account_id, ac.country, ac.currency, ac.created_at AS account_created_at
FROM alerts a
JOIN accounts ac ON ac.id = a.account_id
WHERE a.id = :alert_id
"""

# Q2. Deposits in the window [start, end], both ends inclusive: count, then newest first.
# `id DESC` breaks ties, so equal timestamps always come back in the same order and the
# cut at the cap is always the same cut.
DEPOSIT_COUNT_SQL = """
SELECT count(*) FROM deposits
WHERE account_id = :account_id AND created_at >= :start AND created_at <= :end
"""
DEPOSITS_SQL = """
SELECT id, amount_minor, currency, method, created_at
FROM deposits
WHERE account_id = :account_id AND created_at >= :start AND created_at <= :end
ORDER BY created_at DESC, id DESC
LIMIT :cap
"""

# Q3. Bets placed in the window, rewound to the alert's created_at (= :end). For a bet with
# no settlement, `settled_at <= :end` is NULL, so the CASE falls through to open + nulls.
# A bet settled exactly at :end keeps its result. NUMERIC(8,3)::text always has 3 decimals.
BET_COUNT_SQL = """
SELECT count(*) FROM bets
WHERE account_id = :account_id AND placed_at >= :start AND placed_at <= :end
"""
BETS_SQL = """
SELECT id, event_ref, market, selection, stake_minor, currency,
       odds::text AS odds, placed_at,
       CASE WHEN settled_at <= :end THEN status ELSE 'open' END AS status,
       CASE WHEN settled_at <= :end THEN settled_at END AS settled_at,
       CASE WHEN settled_at <= :end THEN payout_minor END AS payout_minor
FROM bets
WHERE account_id = :account_id AND placed_at >= :start AND placed_at <= :end
ORDER BY placed_at DESC, id DESC
LIMIT :cap
"""

# Q4. Other alerts on the account in the window: same-time ones included, this one excluded.
EARLIER_ALERT_COUNT_SQL = """
SELECT count(*) FROM alerts
WHERE account_id = :account_id AND created_at >= :start AND created_at <= :end
  AND id <> :alert_id
"""
EARLIER_ALERTS_SQL = """
SELECT id, rule, severity, created_at
FROM alerts
WHERE account_id = :account_id AND created_at >= :start AND created_at <= :end
  AND id <> :alert_id
ORDER BY created_at DESC, id DESC
LIMIT :cap
"""


# --- Errors (fixed messages: never SQL text, parameters or connection details) ----------------


class AlertContextError(Exception):
    """A failure the tool reports to its caller with a fixed, safe message."""


class AlertNotFound(AlertContextError):
    def __init__(self) -> None:
        super().__init__("alert not found")


class ContextQueryTimeout(AlertContextError):
    def __init__(self) -> None:
        super().__init__("query timed out")


# --- Reading ----------------------------------------------------------------------------------


def start_snapshot(conn: Connection) -> None:
    """Make the current (just begun) transaction one read-only snapshot, in UTC."""
    conn.execute(text(SNAPSHOT_SQL))
    conn.execute(text(UTC_SQL))


def fetch_alert_context(conn: Connection, alert_id: uuid.UUID) -> AlertContext:
    """The alert's context as of its created_at. `conn` must not be inside a transaction.

    Raises AlertNotFound, ContextQueryTimeout; anything else (connection lost, permission
    denied, a ValidationError from a query bug) propagates for the caller to report generically.
    """
    try:
        with conn.begin():
            start_snapshot(conn)
            return _read(conn, alert_id)
    except OperationalError as exc:
        if isinstance(exc.orig, QueryCanceled):
            # `from None`: SQLAlchemy's error text carries [SQL: ...] and [parameters: ...].
            raise ContextQueryTimeout() from None
        raise


def _read(conn: Connection, alert_id: uuid.UUID) -> AlertContext:
    row = conn.execute(text(ALERT_SQL), {"alert_id": alert_id}).mappings().one_or_none()
    if row is None:
        raise AlertNotFound()

    end: datetime = row["created_at"]
    start = end - timedelta(days=WINDOW_DAYS)
    where: dict[str, Any] = {"account_id": row["account_id"], "start": start, "end": end}

    def count(sql: str, **extra: Any) -> int:
        n: int = conn.execute(text(sql), where | extra).scalar_one()
        return n

    def rows(sql: str, cap: int, **extra: Any) -> list[dict[str, Any]]:
        result = conn.execute(text(sql), where | extra | {"cap": cap}).mappings()
        return [dict(r) for r in result]

    deposits = [DepositItem(**r) for r in rows(DEPOSITS_SQL, MAX_DEPOSITS)]
    bets = [BetItem(**r) for r in rows(BETS_SQL, MAX_BETS)]
    others = [
        AlertSummary(**r) for r in rows(EARLIER_ALERTS_SQL, MAX_EARLIER_ALERTS, alert_id=alert_id)
    ]
    n_deposits = count(DEPOSIT_COUNT_SQL)
    n_bets = count(BET_COUNT_SQL)
    n_others = count(EARLIER_ALERT_COUNT_SQL, alert_id=alert_id)

    account_created: datetime = row["account_created_at"]
    return AlertContext(
        alert=AlertInfo(
            id=row["id"],
            rule=row["rule"],
            severity=row["severity"],
            created_at=end,
            details=row["details"],
        ),
        account=AccountInfo(
            id=row["account_id"],
            country=row["country"],
            currency=row["currency"],
            created_at=account_created,
            age_days=(end - account_created) // timedelta(days=1),
        ),
        window=Window(start=start, end=end),
        deposits=DepositList(
            total=n_deposits, truncated=n_deposits > len(deposits), items=deposits
        ),
        bets=BetList(total=n_bets, truncated=n_bets > len(bets), items=bets),
        earlier_alerts=AlertSummaryList(
            total=n_others, truncated=n_others > len(others), items=others
        ),
    )
