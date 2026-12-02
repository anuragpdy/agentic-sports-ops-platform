"""S6: `python -m app.sim` refusals that happen before any database work (no DB needed)."""

import logging
from collections.abc import Iterator

import pytest

from app.core.config import get_settings
from app.sim.__main__ import main, parse_args

# Port 9 (discard) on localhost: if a refusal ever reached the database step, the run would
# fail loudly on connect instead of touching a real database.
UNREACHABLE = "postgresql://nobody@127.0.0.1:9/never_used"


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Iterator[pytest.MonkeyPatch]:
    """Settings rebuilt from the env vars a test sets (environment beats .env)."""
    monkeypatch.setenv("DATABASE_URL", UNREACHABLE)
    monkeypatch.setenv("APP_ENV", "local")
    get_settings.cache_clear()
    yield monkeypatch
    get_settings.cache_clear()


def _errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]


@pytest.mark.parametrize("app_env", ["staging", "prod"])
def test_refuses_outside_local_and_ci(
    env: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, app_env: str
) -> None:
    env.setenv("APP_ENV", app_env)
    get_settings.cache_clear()

    assert main([]) == 1
    assert _errors(caplog) == [
        f"refusing to run: APP_ENV is {app_env!r}; the simulator only writes when "
        "APP_ENV is local or ci"
    ]


def test_too_few_accounts_for_the_story_minimums_is_a_clear_error(
    env: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    assert main(["--accounts", "399"]) == 1

    [message] = _errors(caplog)
    assert "399 accounts is too few" in message
    assert "Use at least 400 accounts" in message


@pytest.mark.parametrize("accounts", ["0", "-5"])
def test_a_non_positive_account_count_is_a_clear_error(
    env: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, accounts: str
) -> None:
    assert main(["--accounts", accounts]) == 1

    [message] = _errors(caplog)
    assert message.startswith(f"invalid --accounts {accounts}: Input should be greater than")


def test_defaults_are_seed_42_and_5000_accounts() -> None:
    args = parse_args([])

    assert (args.seed, args.accounts) == (42, 5_000)


def test_there_is_no_wipe_or_reset_option() -> None:
    # Resetting stays a deliberate manual step (alembic downgrade base && upgrade head).
    assert set(vars(parse_args([]))) == {"seed", "accounts"}
