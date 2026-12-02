"""agent_reader: the database login agent tools use can read 4 tables and nothing else (M4 D4).

Most tests use SET ROLE from the owner connection: Postgres then checks every privilege as
agent_reader, without logging in, so no password is needed. Login-time settings (read-only,
statement timeout) only apply to a real login, so those tests use `agent_engine`.

Every "denied" check asserts the exact error (InsufficientPrivilege, SQLSTATE 42501), so a
missing table or a typo can't pass as a denial.
"""

import time

import psycopg
import pytest
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import DBAPIError

pytestmark = pytest.mark.integration

READABLE = ("accounts", "deposits", "bets", "alerts")
# Every table in the schema, with a column to use in the UPDATE check.
ALL_TABLES = {
    "accounts": "id",
    "deposits": "id",
    "bets": "id",
    "alerts": "id",
    "cases": "id",
    "alert_labels": "alert_id",
    "alembic_version": "version_num",
}


def _run_as_agent(engine: Engine, sql: str) -> None:
    # NullPool: the connection really closes after the block, so SET ROLE never leaks.
    with engine.connect() as conn:
        conn.execute(text("SET ROLE agent_reader"))
        conn.execute(text(sql))


def _assert_denied(engine: Engine, sql: str) -> None:
    with pytest.raises(DBAPIError) as exc:
        _run_as_agent(engine, sql)
    assert isinstance(exc.value.orig, psycopg.errors.InsufficientPrivilege), exc.value.orig


def test_table_list_matches_the_schema(migrated_db: Engine) -> None:
    """Positive control for the loops below: a new table must be added here (and decided)."""
    assert set(inspect(migrated_db).get_table_names()) == set(ALL_TABLES)


def test_owner_can_read_alert_labels(migrated_db: Engine) -> None:
    """Positive control: the table exists and is readable, so the denial below is the role."""
    with migrated_db.connect() as conn:
        conn.execute(text("SELECT count(*) FROM alert_labels")).scalar_one()


def test_agent_reader_cannot_read_alert_labels(migrated_db: Engine) -> None:
    _assert_denied(migrated_db, "SELECT count(*) FROM alert_labels")


def test_agent_reader_cannot_read_cases(migrated_db: Engine) -> None:
    """Deny by default: cases was never granted (M5 will decide what agents may see)."""
    _assert_denied(migrated_db, "SELECT count(*) FROM cases")


def test_every_table_outside_the_four_is_unreadable(migrated_db: Engine) -> None:
    others = set(inspect(migrated_db).get_table_names()) - set(READABLE)
    assert others == {"cases", "alert_labels", "alembic_version"}
    for table in sorted(others):
        _assert_denied(migrated_db, f"SELECT count(*) FROM {table}")


@pytest.mark.parametrize("table", READABLE)
def test_agent_reader_can_read_the_four_tables(migrated_db: Engine, table: str) -> None:
    _run_as_agent(migrated_db, f"SELECT count(*) FROM {table}")


@pytest.mark.parametrize("table", sorted(ALL_TABLES))
@pytest.mark.parametrize("write", ["INSERT", "UPDATE", "DELETE", "TRUNCATE"])
def test_agent_reader_cannot_write_any_table(migrated_db: Engine, table: str, write: str) -> None:
    # Privileges are checked before any row is touched, so these need no data and
    # `WHERE false` / DEFAULT VALUES never reach a constraint.
    column = ALL_TABLES[table]
    sql = {
        "INSERT": f"INSERT INTO {table} DEFAULT VALUES",
        "UPDATE": f"UPDATE {table} SET {column} = {column} WHERE false",
        "DELETE": f"DELETE FROM {table} WHERE false",
        "TRUNCATE": f"TRUNCATE {table}",
    }[write]
    _assert_denied(migrated_db, sql)


def test_agent_reader_cannot_create_tables(migrated_db: Engine) -> None:
    _assert_denied(migrated_db, "CREATE TABLE public.agent_scratch (x int)")


# --- Real login as agent_reader (CI always; locally only with AGENT_TEST_DATABASE_URL) ---


def test_real_login_is_agent_reader_and_can_read(agent_engine: Engine) -> None:
    with agent_engine.connect() as conn:
        is_agent = conn.execute(text("SELECT current_user = 'agent_reader'")).scalar_one()
        conn.execute(text("SELECT count(*) FROM alerts")).scalar_one()
    assert is_agent is True


def test_real_login_cannot_read_alert_labels(agent_engine: Engine) -> None:
    with agent_engine.connect() as conn, pytest.raises(DBAPIError) as exc:
        conn.execute(text("SELECT count(*) FROM alert_labels"))
    assert isinstance(exc.value.orig, psycopg.errors.InsufficientPrivilege), exc.value.orig


def test_real_login_gets_the_role_settings(agent_engine: Engine) -> None:
    with agent_engine.connect() as conn:
        read_only = conn.execute(text("SHOW default_transaction_read_only")).scalar_one()
        timeout = conn.execute(text("SHOW statement_timeout")).scalar_one()
    assert read_only == "on"
    assert timeout == "5s"


def test_real_login_is_read_only(agent_engine: Engine) -> None:
    """A TEMP table is the one thing PUBLIC may create, so only read-only mode stops it."""
    with agent_engine.connect() as conn, pytest.raises(DBAPIError) as exc:
        conn.execute(text("CREATE TEMP TABLE agent_scratch (x int)"))
    assert isinstance(exc.value.orig, psycopg.errors.ReadOnlySqlTransaction), exc.value.orig


def test_read_only_is_a_default_not_a_wall(agent_engine: Engine) -> None:
    """Positive control for the test above, and a documented limit: a session can switch
    read-only off. Our tools never do; the GRANTs, not this setting, protect the data."""
    with agent_engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ WRITE"))
        conn.execute(text("CREATE TEMP TABLE agent_scratch (x int)"))
    # And writes to real tables are still refused by the grants.
    with agent_engine.connect() as conn, pytest.raises(DBAPIError) as exc:
        conn.execute(text("SET TRANSACTION READ WRITE"))
        conn.execute(text("DELETE FROM alerts WHERE false"))
    assert isinstance(exc.value.orig, psycopg.errors.InsufficientPrivilege), exc.value.orig


def test_real_login_statement_timeout_is_5_s(agent_engine: Engine) -> None:
    with agent_engine.connect() as conn:
        started = time.monotonic()
        with pytest.raises(DBAPIError) as exc:
            conn.execute(text("SELECT pg_sleep(6)"))
        waited = time.monotonic() - started
    assert isinstance(exc.value.orig, psycopg.errors.QueryCanceled), exc.value.orig
    assert 5.0 <= waited < 6.0, f"waited {waited:.2f} s; expected the 5 s statement_timeout"
