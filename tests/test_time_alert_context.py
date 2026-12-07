"""The timing script's percentile helper (nearest-rank), on lists with known answers.

scripts/ is not a package, so the script is loaded from its file path.
"""

import importlib.util
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import cast

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "time_alert_context.py"


def _load_nearest_rank() -> Callable[[Sequence[float], float], float]:
    spec = importlib.util.spec_from_file_location("time_alert_context", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return cast(Callable[[Sequence[float], float], float], module.nearest_rank)


nearest_rank = _load_nearest_rank()


# Normal: the textbook nearest-rank example (n = 5), given unsorted.
@pytest.mark.parametrize(
    ("percent", "expected"),
    [(5, 15), (30, 20), (40, 20), (50, 35), (100, 50)],
)
def test_known_list(percent: float, expected: float) -> None:
    assert nearest_rank([35, 50, 15, 40, 20], percent) == expected


def test_one_to_hundred_p95_is_the_sixth_slowest() -> None:
    values = [float(v) for v in range(1, 101)]

    assert nearest_rank(values, 50) == 50  # even n: the lower middle value
    assert nearest_rank(values, 95) == 95  # 96..100 are slower: the 6th-slowest


# Edge: one value is every percentile.
@pytest.mark.parametrize("percent", [0.1, 50, 95, 100])
def test_single_value(percent: float) -> None:
    assert nearest_rank([7.5], percent) == 7.5


# Never: no values -> a clear error, not an IndexError.
def test_empty_list_is_a_clear_error() -> None:
    with pytest.raises(ValueError, match="at least one value"):
        nearest_rank([], 50)


# Outside: a percent outside (0, 100].
@pytest.mark.parametrize("percent", [0, -5, 100.1])
def test_percent_out_of_range(percent: float) -> None:
    with pytest.raises(ValueError, match="percent must be in"):
        nearest_rank([1.0, 2.0], percent)
