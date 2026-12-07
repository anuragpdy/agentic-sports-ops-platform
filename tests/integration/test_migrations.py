"""Migrations against real Postgres: they build the schema, reverse cleanly, match the models."""

import time

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import DBAPIError, OperationalError

from tests.integration.conftest import (
    ALEMBIC_INI,
    alembic_check,
    alembic_downgrade,
    alembic_upgrade,
)

pytestmark = pytest.mark.integration

SPEC_TABLES = {"accounts", "deposits", "bets", "alerts", "cases", "alert_labels"}


def _tables(engine: Engine) -> set[str]:
    # alembic_version is Alembic's own bookkeeping table, not part of our schema.
    return set(inspect(engine).get_table_names()) - {"alembic_version"}


def test_upgrade_head_on_empty_db_creates_the_six_tables(empty_db: Engine) -> None:
    assert _tables(empty_db) == set()

    alembic_upgrade(empty_db)

    assert _tables(empty_db) == SPEC_TABLES


def test_upgrade_downgrade_upgrade_is_reversible(empty_db: Engine) -> None:
    alembic_upgrade(empty_db)
    alembic_downgrade(empty_db, "base")

    assert _tables(empty_db) == set()

    alembic_upgrade(empty_db)

    assert _tables(empty_db) == SPEC_TABLES


def test_migration_gives_up_when_a_table_stays_locked(empty_db: Engine) -> None:
    """lock_timeout: a blocked migration fails after ~5 s instead of hanging (and blocking
    every query queued behind it)."""
    alembic_upgrade(empty_db)

    with empty_db.connect() as blocker:
        # An open transaction that has read `accounts` holds a lock until it ends;
        # DROP TABLE needs an exclusive lock, so the downgrade has to wait for it.
        blocker.begin()
        blocker.execute(text("SELECT 1 FROM accounts"))

        started = time.monotonic()
        with pytest.raises(OperationalError) as exc:
            alembic_downgrade(empty_db, "base")
        waited = time.monotonic() - started

        blocker.rollback()

    assert isinstance(exc.value.orig, psycopg.errors.LockNotAvailable)
    assert 4 < waited < 10, f"waited {waited:.1f} s; expected ~5 s lock_timeout"
    # The failed downgrade rolled back as a whole: every table is still there.
    assert _tables(empty_db) == SPEC_TABLES


CORE_REVISION = "c318440307dc"  # the tables, before the agent_reader role
GRANTED = ("accounts", "deposits", "bets", "alerts")


def _role_exists(engine: Engine) -> bool:
    with engine.connect() as conn:
        found = conn.execute(text("SELECT count(*) FROM pg_roles WHERE rolname = 'agent_reader'"))
        return bool(found.scalar_one() == 1)


def _agent_privileges(engine: Engine) -> dict[str, bool]:
    with engine.connect() as conn:
        privileges = {
            t: conn.execute(
                text("SELECT has_table_privilege('agent_reader', :t, 'SELECT')"), {"t": t}
            ).scalar_one()
            for t in GRANTED
        }
        privileges["schema usage"] = conn.execute(
            text("SELECT has_schema_privilege('agent_reader', 'public', 'USAGE')")
        ).scalar_one()
    return privileges


def test_agent_reader_downgrade_keeps_role_and_removes_grants(empty_db: Engine) -> None:
    alembic_upgrade(empty_db)
    assert all(_agent_privileges(empty_db).values())

    alembic_downgrade(empty_db, CORE_REVISION)

    # The role is server-wide (another database may use it): downgrade must not drop it.
    assert _role_exists(empty_db)
    assert not any(_agent_privileges(empty_db).values())

    alembic_upgrade(empty_db)

    assert all(_agent_privileges(empty_db).values())


@pytest.mark.parametrize(
    "make_unsafe",
    [
        pytest.param("GRANT pg_read_all_data TO agent_reader", id="member-of-read-all"),
        pytest.param("ALTER ROLE agent_reader CREATEROLE", id="createrole"),
    ],
)
def test_upgrade_refuses_an_agent_reader_with_extra_powers(
    empty_db: Engine, make_unsafe: str
) -> None:
    alembic_upgrade(empty_db)
    alembic_downgrade(empty_db, CORE_REVISION)

    # Role changes are transactional: everything below is rolled back, so the server-wide
    # role (shared with dev) is never left unsafe, even if the test fails.
    with empty_db.connect() as conn:
        trans = conn.begin()
        conn.execute(text(make_unsafe))
        cfg = Config(ALEMBIC_INI)
        cfg.attributes["connection"] = conn
        with pytest.raises(DBAPIError) as exc:
            command.upgrade(cfg, "head")
        trans.rollback()

    assert isinstance(exc.value.orig, psycopg.errors.RaiseException), exc.value.orig
    assert "fix the role by hand" in str(exc.value.orig)
    with empty_db.connect() as conn:
        still_safe = conn.execute(
            text(
                "SELECT NOT r.rolcreaterole AND NOT EXISTS "
                "(SELECT FROM pg_auth_members m WHERE m.member = r.oid) "
                "FROM pg_roles r WHERE r.rolname = 'agent_reader'"
            )
        ).scalar_one()
    assert still_safe is True


def test_models_and_migrations_are_in_sync(empty_db: Engine) -> None:
    alembic_upgrade(empty_db)

    # Raises AutogenerateDiffsDetected (listing the differences) if they drift.
    alembic_check(empty_db)


# --- Migration ③: (account_id, created_at) indexes replace the account_id ones (M4 D10) ---

ROLE_REVISION = "4e6766ec8b09"  # agent_reader role, before the time indexes
COMPOSITES = {
    ("deposits", "ix_deposits_account_id_created_at"): ["account_id", "created_at"],
    ("alerts", "ix_alerts_account_id_created_at"): ["account_id", "created_at"],
}
SINGLES = {
    ("deposits", "ix_deposits_account_id"): ["account_id"],
    ("alerts", "ix_alerts_account_id"): ["account_id"],
}


def _indexes(engine: Engine) -> dict[tuple[str, str], list[str | None]]:
    """(table, index name) -> its columns in order, for deposits and alerts.

    A fresh inspector each call: SQLAlchemy's inspector caches what it has read.
    """
    inspector = inspect(engine)
    return {
        (table, str(ix["name"])): list(ix["column_names"])
        for table in ("deposits", "alerts")
        for ix in inspector.get_indexes(table)
    }


def test_head_has_the_account_time_composites(empty_db: Engine) -> None:
    alembic_upgrade(empty_db)

    found = _indexes(empty_db)

    # Column ORDER matters: (created_at, account_id) could not serve "one account's window".
    for key, columns in COMPOSITES.items():
        assert found.get(key) == columns, key


def test_head_has_no_single_column_account_id_index(empty_db: Engine) -> None:
    alembic_upgrade(empty_db)

    found = _indexes(empty_db)

    assert not set(SINGLES) & set(found)


def test_time_indexes_downgrade_restores_the_old_indexes(empty_db: Engine) -> None:
    alembic_upgrade(empty_db)

    alembic_downgrade(empty_db, ROLE_REVISION)
    found = _indexes(empty_db)

    for key, columns in SINGLES.items():
        assert found.get(key) == columns, key
    assert not set(COMPOSITES) & set(found)


def test_time_indexes_up_down_up_ends_at_head_without_drift(empty_db: Engine) -> None:
    alembic_upgrade(empty_db)
    alembic_downgrade(empty_db, ROLE_REVISION)

    alembic_upgrade(empty_db)
    found = _indexes(empty_db)

    for key, columns in COMPOSITES.items():
        assert found.get(key) == columns, key
    assert not set(SINGLES) & set(found)
    alembic_check(empty_db)
