"""S6: insert order. A shuffle from its own seeded stream (D3), applied to copies (D7)."""

from typing import Any

import pytest
from pydantic import BaseModel

from app.sim.build import InsertOrder, SimResult, generate, insert_order
from app.sim.config import SimConfig

CFG = SimConfig(accounts=200, min_per_story=10)
TABLES = ("accounts", "deposits", "bets", "alerts", "labels")


@pytest.fixture(scope="module")
def result() -> SimResult:
    return generate(42, CFG)


def _generated(result: SimResult) -> dict[str, list[Any]]:
    pop = result.population
    return {
        "accounts": pop.accounts,
        "deposits": pop.deposits,
        "bets": pop.bets,
        "alerts": result.alerts,
        "labels": result.labels,
    }


def _dumps(rows: list[BaseModel]) -> list[dict[str, Any]]:
    return [r.model_dump() for r in rows]


def _key(row: dict[str, Any]) -> str:
    return str(row.get("id", row.get("alert_id")))


def _order(order: InsertOrder) -> dict[str, list[dict[str, Any]]]:
    return {t: _dumps(getattr(order, t)) for t in TABLES}


def test_same_seed_gives_the_same_insert_order(result: SimResult) -> None:
    assert _order(insert_order(result, 42)) == _order(insert_order(generate(42, CFG), 42))


def test_different_seed_gives_a_different_insert_order(result: SimResult) -> None:
    a, b = _order(insert_order(result, 42)), _order(insert_order(result, 43))

    assert all(a[t] != b[t] for t in TABLES)


@pytest.mark.parametrize("table", TABLES)
def test_insert_order_holds_exactly_the_generated_rows(result: SimResult, table: str) -> None:
    shuffled = _dumps(getattr(insert_order(result, 42), table))
    generated = _dumps(_generated(result)[table])

    assert sorted(shuffled, key=_key) == sorted(generated, key=_key)


@pytest.mark.parametrize("table", TABLES)
def test_rows_are_actually_reordered(result: SimResult, table: str) -> None:
    shuffled = getattr(insert_order(result, 42), table)

    assert shuffled != _generated(result)[table]


def test_shuffling_leaves_the_generated_result_untouched(result: SimResult) -> None:
    before = {t: _dumps(rows) for t, rows in _generated(result).items()}
    insert_order(result, 42)

    assert {t: _dumps(rows) for t, rows in _generated(result).items()} == before


def test_the_shuffle_does_not_change_what_a_seed_generates(result: SimResult) -> None:
    # The insert-order stream is separate: generating again after a shuffle gives the
    # same rows as before it, in the same order.
    insert_order(result, 42)
    again = generate(42, CFG)

    for table, rows in _generated(again).items():
        assert _dumps(rows) == _dumps(_generated(result)[table]), table
