"""S6: `python -m app.sim` end to end, in-process (`main([...])`) against sportsops_test.

DATABASE_URL is pointed at the test database for the duration of each test only.
--accounts 400 is the smallest run the default story minimums allow (fast).
"""

import logging
import time
from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, text

from app.core.config import get_settings
from app.sim.__main__ import main
from tests.integration.conftest import SIX_TABLES

pytestmark = pytest.mark.integration

RUN = ["--seed", "42", "--accounts", "400"]


@pytest.fixture
def cli_db(clean_db: Engine, monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    monkeypatch.setenv("DATABASE_URL", clean_db.url.render_as_string(hide_password=False))
    monkeypatch.setenv("APP_ENV", "local")
    get_settings.cache_clear()
    yield clean_db
    get_settings.cache_clear()


def _counts(engine: Engine) -> dict[str, int]:
    with engine.connect() as conn:
        return {t: conn.execute(text(f"SELECT count(*) FROM {t}")).scalar_one() for t in SIX_TABLES}


def _messages(caplog: pytest.LogCaptureFixture, level: int) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == level]


def test_first_run_fills_the_database_and_logs_what_it_did(
    cli_db: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)

    assert main(RUN) == 0

    counts = _counts(cli_db)
    assert counts["accounts"] == 400 and counts["cases"] == 0
    assert all(counts[t] > 0 for t in SIX_TABLES if t != "cases")
    info = _messages(caplog, logging.INFO)
    url = cli_db.url
    assert f"target database: host={url.host} port={url.port} database={url.database}" in info
    for table in ("accounts", "deposits", "bets", "alerts", "alert_labels"):
        assert any(m.split() == [table, str(counts[table]), "rows"] for m in info), table
    assert any(m.startswith("done: generate ") and " insert " in m for m in info)
    assert _messages(caplog, logging.ERROR) == []


def test_the_password_never_reaches_the_logs(
    cli_db: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    password = cli_db.url.password
    assert password  # the test database has one, so this check means something

    main(RUN)
    main(RUN)  # the refusal path logs too

    # A plain bool, so pytest's failure report can't print the password it was looking for.
    leaked = str(password) in caplog.text
    assert not leaked, "the database password appeared in the logs"


def test_a_second_run_is_refused_with_exit_1_and_changes_nothing(
    cli_db: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    assert main(RUN) == 0
    before = _counts(cli_db)
    caplog.clear()

    assert main(["--seed", "43", "--accounts", "400"]) == 1

    [message] = _messages(caplog, logging.ERROR)
    assert message.startswith("refusing to write: table(s) accounts, deposits, bets, alerts")
    assert "alembic downgrade base && uv run alembic upgrade head" in message
    assert _counts(cli_db) == before


def test_locked_tables_exit_1_with_a_clear_message(
    cli_db: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    with cli_db.connect() as blocker:
        blocker.begin()
        blocker.execute(text("LOCK TABLE bets IN ROW EXCLUSIVE MODE"))
        started = time.monotonic()
        code = main(RUN)
        waited = time.monotonic() - started
        blocker.rollback()

    assert code == 1
    assert _messages(caplog, logging.ERROR) == [
        "the simulator tables are locked by another session (another simulator run?); "
        "nothing written"
    ]
    assert waited >= 5.0  # it waited out lock_timeout rather than failing on something else
    assert _counts(cli_db) == dict.fromkeys(SIX_TABLES, 0)
