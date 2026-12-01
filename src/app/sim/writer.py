"""Write one simulated dataset into an EMPTY database, all or nothing (spec D6).

One transaction:
1. time limits (SET LOCAL, this transaction only): lock_timeout from app.db.limits, plus a
   per-statement limit so a stuck insert can't hang the command;
2. LOCK all six tables IN EXCLUSIVE MODE: blocks every other writer, including a second
   simulator run, but not plain reads. Without it, two runs could both see empty tables;
   with different seeds both would commit and mix two datasets. A run that can't get the
   lock within lock_timeout fails fast (TablesLocked) instead of queueing;
3. refuse (DatabaseNotEmpty) if ANY of the six tables has a row, `cases` included. The check
   runs after the lock, and under READ COMMITTED each statement sees the latest commits, so
   a run that waited for another run's lock sees that run's rows;
4. insert in foreign-key order. Any error rolls back every table.

Rows arrive already validated by the create models; the database constraints still apply.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass

import psycopg.errors
from pydantic import BaseModel
from sqlalchemy import Engine, Table, insert, text
from sqlalchemy.exc import OperationalError

from app.db import models  # noqa: F401  # registers the six tables on Base.metadata
from app.db.base import Base
from app.db.limits import LOCK_TIMEOUT_SQL
from app.sim.build import InsertOrder

log = logging.getLogger(__name__)

# Generous for one insert batch; a backstop against a hung statement, not a tuning knob.
STATEMENT_TIMEOUT_SQL = "SET LOCAL statement_timeout = '60s'"


def _table(name: str) -> Table:
    # MetaData.tables is typed as Table; a model's __table__ is typed as the wider
    # FromClause, which insert() and .name don't accept without a cast.
    return Base.metadata.tables[name]


ACCOUNTS, DEPOSITS, BETS, CASES, ALERTS, LABELS = (
    _table(name) for name in ("accounts", "deposits", "bets", "cases", "alerts", "alert_labels")
)
TABLES: tuple[Table, ...] = (ACCOUNTS, DEPOSITS, BETS, CASES, ALERTS, LABELS)


class WriteRefused(Exception):
    """Nothing was written; the message says why."""


class DatabaseNotEmpty(WriteRefused):
    pass


class TablesLocked(WriteRefused):
    pass


@dataclass(frozen=True)
class WriteSummary:
    rows: dict[str, int]  # table name -> rows inserted


def write(engine: Engine, order: InsertOrder) -> WriteSummary:
    plan: list[tuple[Table, Sequence[BaseModel]]] = [
        (ACCOUNTS, order.accounts),
        (DEPOSITS, order.deposits),
        (BETS, order.bets),
        (ALERTS, order.alerts),
        (LABELS, order.labels),
    ]
    names = ", ".join(t.name for t in TABLES)
    try:
        with engine.begin() as conn:
            conn.execute(text(LOCK_TIMEOUT_SQL))
            conn.execute(text(STATEMENT_TIMEOUT_SQL))
            conn.execute(text(f"LOCK TABLE {names} IN EXCLUSIVE MODE"))
            filled = [
                t.name
                for t in TABLES
                if conn.execute(text(f"SELECT EXISTS (SELECT 1 FROM {t.name})")).scalar()
            ]
            if filled:
                raise DatabaseNotEmpty(
                    f"refusing to write: table(s) {', '.join(filled)} already have rows; "
                    "nothing written. Reset by hand: "
                    "uv run alembic downgrade base && uv run alembic upgrade head"
                )
            for table, rows in plan:
                if rows:
                    conn.execute(insert(table), [r.model_dump() for r in rows])
                log.info("inserted %d rows into %s", len(rows), table.name)
    except OperationalError as exc:
        if isinstance(exc.orig, psycopg.errors.LockNotAvailable):
            raise TablesLocked(
                "the simulator tables are locked by another session (another simulator "
                "run?); nothing written"
            ) from exc
        raise
    return WriteSummary({table.name: len(rows) for table, rows in plan})
