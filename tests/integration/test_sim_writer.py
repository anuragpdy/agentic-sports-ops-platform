"""S6: the simulator writer against a real Postgres (sportsops_test).

Every test starts from six empty tables (TRUNCATE) at `head`; the writer commits, so the
rolled-back `db` fixture can't be used here.
"""

import time
import uuid
from collections.abc import Iterator

import pytest
from pydantic import BaseModel
from sqlalchemy import Engine, insert, text
from sqlalchemy.exc import IntegrityError

from app.db.models import Case
from app.schemas.entities import AccountRead, AlertLabelRead, AlertRead, BetRead, DepositRead
from app.sim.build import InsertOrder, SimResult, generate, insert_order
from app.sim.config import SimConfig
from app.sim.writer import TABLES, DatabaseNotEmpty, TablesLocked, write
from tests.rows import case_row
from tests.stats import ks_critical, ks_statistic

pytestmark = pytest.mark.integration

CFG = SimConfig(accounts=200, min_per_story=10)
SEED = 42
ALPHA = 0.001
ALL_TABLES = [t.name for t in TABLES]
WRITTEN = ("accounts", "deposits", "bets", "alerts", "alert_labels")
READ: dict[str, tuple[type[BaseModel], str]] = {
    "accounts": (AccountRead, "id"),
    "deposits": (DepositRead, "id"),
    "bets": (BetRead, "id"),
    "alerts": (AlertRead, "id"),
    "alert_labels": (AlertLabelRead, "alert_id"),
}


@pytest.fixture(scope="module")
def result() -> SimResult:
    return generate(SEED, CFG)


@pytest.fixture
def clean_db(migrated_db: Engine) -> Iterator[Engine]:
    def truncate() -> None:
        with migrated_db.begin() as conn:
            conn.execute(text(f"TRUNCATE {', '.join(ALL_TABLES)}"))

    truncate()
    yield migrated_db
    truncate()


def _counts(engine: Engine) -> dict[str, int]:
    with engine.connect() as conn:
        return {t: conn.execute(text(f"SELECT count(*) FROM {t}")).scalar_one() for t in ALL_TABLES}


def _expected(order: InsertOrder) -> dict[str, list[BaseModel]]:
    return {
        "accounts": list(order.accounts),
        "deposits": list(order.deposits),
        "bets": list(order.bets),
        "alerts": list(order.alerts),
        "alert_labels": list(order.labels),
    }


def _unshuffled(result: SimResult) -> InsertOrder:
    pop = result.population
    return InsertOrder(pop.accounts, pop.deposits, pop.bets, result.alerts, result.labels)


# --- a successful write ----------------------------------------------------------------------


def test_fills_an_empty_database(clean_db: Engine, result: SimResult) -> None:
    order = insert_order(result, SEED)
    summary = write(clean_db, order)

    expected = {t: len(rows) for t, rows in _expected(order).items()}
    assert summary.rows == expected
    assert _counts(clean_db) == expected | {"cases": 0}
    with clean_db.connect() as conn:
        linked = conn.execute(text("SELECT count(*) FROM alerts WHERE case_id IS NOT NULL"))
        assert linked.scalar() == 0


def test_every_row_reads_back_exactly_as_generated(clean_db: Engine, result: SimResult) -> None:
    """Strict read models: odds stay Decimal, times stay UTC-aware, details stay a dict."""
    order = insert_order(result, SEED)
    write(clean_db, order)

    with clean_db.connect() as conn:
        for table, rows in _expected(order).items():
            model, key = READ[table]
            back = [
                model.model_validate(r).model_dump()
                for r in conn.execute(text(f"SELECT * FROM {table}"))
            ]
            want = [r.model_dump() for r in rows]
            assert sorted(back, key=lambda d: str(d[key])) == sorted(
                want, key=lambda d: str(d[key])
            ), table


def test_generated_data_obeys_the_i7_rules_in_the_database(
    clean_db: Engine, result: SimResult
) -> None:
    write(clean_db, insert_order(result, SEED))

    checks = {
        "deposit currency differs from account": """
            SELECT count(*) FROM deposits d JOIN accounts a ON a.id = d.account_id
            WHERE d.currency <> a.currency""",
        "bet currency differs from account": """
            SELECT count(*) FROM bets b JOIN accounts a ON a.id = b.account_id
            WHERE b.currency <> a.currency""",
        "lost bet with a payout": """
            SELECT count(*) FROM bets WHERE status = 'lost' AND payout_minor <> 0""",
    }
    with clean_db.connect() as conn:
        broken = {name: conn.execute(text(sql)).scalar_one() for name, sql in checks.items()}
        lost = conn.execute(text("SELECT count(*) FROM bets WHERE status = 'lost'")).scalar_one()

    assert lost > 0  # the lost-bet rule is checked on real rows, not vacuously
    assert broken == dict.fromkeys(checks, 0)


# --- D7: physical order doesn't cluster planted accounts --------------------------------------


def _planted_spread(engine: Engine, result: SimResult) -> tuple[float, float, int]:
    """KS distance of planted accounts' positions in physical (ctid) order vs uniform."""
    planted = {s.account_id for s in result.registry}
    with engine.connect() as conn:
        ids = list(conn.execute(text("SELECT id FROM accounts ORDER BY ctid")).scalars())
    u = [(i + 0.5) / len(ids) for i, a in enumerate(ids) if a in planted]
    return ks_statistic(u), ks_critical(len(u), ALPHA), len(u)


def test_planted_accounts_are_spread_through_physical_order(
    clean_db: Engine, result: SimResult
) -> None:
    """`SELECT * FROM accounts` with no ORDER BY returns rows in physical order (ctid),
    which follows insert order in a freshly loaded table. One-sample KS, alpha = 0.001:
    D <= sqrt(-ln(alpha/2) / 2) / sqrt(n)."""
    write(clean_db, insert_order(result, SEED))

    d, d_max, n = _planted_spread(clean_db, result)
    assert d <= d_max, f"planted accounts clustered by ctid: D={d:.3f} > {d_max:.3f} (n={n})"


def test_positive_control_an_unshuffled_write_is_caught(
    clean_db: Engine, result: SimResult
) -> None:
    """Permanent positive control: planted accounts are generated last, so writing in
    generation order puts them together at the end, and the check above must notice."""
    write(clean_db, _unshuffled(result))

    d, d_max, n = _planted_spread(clean_db, result)
    assert d > d_max, f"unshuffled write not detected: D={d:.3f} <= {d_max:.3f} (n={n})"


# --- refusals: nothing written ----------------------------------------------------------------


@pytest.mark.parametrize("second_seed", [SEED, SEED + 1])
def test_a_second_write_is_refused_and_changes_nothing(
    clean_db: Engine, result: SimResult, second_seed: int
) -> None:
    write(clean_db, insert_order(result, SEED))
    before = _counts(clean_db)
    other = generate(second_seed, CFG)

    with pytest.raises(DatabaseNotEmpty, match="accounts, deposits, bets, alerts, alert_labels"):
        write(clean_db, insert_order(other, second_seed))
    assert _counts(clean_db) == before


def test_a_single_case_row_blocks_the_write(clean_db: Engine, result: SimResult) -> None:
    with clean_db.begin() as conn:
        conn.execute(insert(Case), case_row())

    with pytest.raises(DatabaseNotEmpty, match=r"table\(s\) cases already"):
        write(clean_db, insert_order(result, SEED))
    assert _counts(clean_db) == dict.fromkeys(ALL_TABLES, 0) | {"cases": 1}


def test_a_failure_in_the_last_table_rolls_back_every_table(
    clean_db: Engine, result: SimResult
) -> None:
    """A real database error in alert_labels, the last table written: accounts, deposits,
    bets and alerts were already inserted in the same transaction. ALL six must be empty."""
    order = insert_order(result, SEED)
    labels = list(order.labels)
    labels[-1] = labels[-1].model_copy(update={"alert_id": uuid.UUID(int=0, version=4)})
    broken = InsertOrder(order.accounts, order.deposits, order.bets, order.alerts, labels)

    with pytest.raises(IntegrityError, match="fk_alert_labels_alert_id_alerts"):
        write(clean_db, broken)
    assert _counts(clean_db) == dict.fromkeys(ALL_TABLES, 0)


def test_a_locked_table_fails_fast_and_writes_nothing(clean_db: Engine, result: SimResult) -> None:
    """Another session writing to `accounts` (ROW EXCLUSIVE, what an INSERT takes) holds a
    lock that conflicts with the writer's EXCLUSIVE lock: the writer gives up after the
    5 s lock_timeout with a clear error instead of queueing behind it.

    Band [5.0, 6.5) s. Lower bound: nothing else in this path can end the wait early
    (statement_timeout is 60 s; deadlock_timeout only runs a check, and there's no cycle;
    the test engine sets no connect timeout), and Postgres never fires lock_timeout early.
    Upper bound: connect + SET statements + rollback, ~20 ms locally, with room for a slow
    CI runner. Measured locally: 5.011-5.021 s.
    """
    order = insert_order(result, SEED)  # outside the timed part
    with clean_db.connect() as blocker:
        blocker.begin()
        blocker.execute(text("LOCK TABLE accounts IN ROW EXCLUSIVE MODE"))

        started = time.monotonic()
        with pytest.raises(TablesLocked, match="locked by another session"):
            write(clean_db, order)
        waited = time.monotonic() - started

        blocker.rollback()

    assert 5.0 <= waited < 6.5, f"waited {waited:.3f} s; expected just over the 5 s lock_timeout"
    assert _counts(clean_db) == dict.fromkeys(ALL_TABLES, 0)
