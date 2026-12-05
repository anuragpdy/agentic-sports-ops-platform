"""M4 S3 test 10: the SQL in the alert-context query layer, checked without a database.

Spec D3: no server SQL may mention alert_labels (nor label/scenario words), and the account's
status is never read (D2). Every statement must be a fixed module-level constant handed to
text(); an f-string or concatenation could smuggle values (or other tables) into the SQL.
"""

import ast
import re
from pathlib import Path

import pytest

from app.mcp_servers.alert_context import queries

SOURCE = Path(queries.__file__)

# Words no SQL in the agent's tool may contain.
BANNED_SQL = re.compile(r"alert_labels|\blabels?\b|\bscenarios?\b|\bstory\b", re.IGNORECASE)


def sql_constants(tree: ast.Module) -> dict[str, str]:
    """Module-level `NAME_SQL = "..."` assignments."""
    found: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if (
                isinstance(target, ast.Name)
                and target.id.endswith("_SQL")
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            ):
                found[target.id] = node.value.value
    return found


def problems(source: str) -> list[str]:
    """Everything wrong with the SQL handling in `source`; empty means clean."""
    tree = ast.parse(source)
    constants = sql_constants(tree)
    # finditer, not search: report every banned word, not just the first one in a string.
    found = [
        f"{name}: {m.group()!r}"
        for name, sql in constants.items()
        for m in BANNED_SQL.finditer(sql)
    ]
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "text"
        ):
            arg = node.args[0] if node.args else None
            fixed = isinstance(arg, ast.Name) and arg.id in constants
            # `sql` is the parameter of the helpers count()/rows(), which only receive constants;
            # checked below by looking at every call to them.
            helper_param = isinstance(arg, ast.Name) and arg.id == "sql"
            if not (fixed or helper_param):
                found.append(
                    f"line {node.lineno}: text() given something other than a *_SQL constant"
                )
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in {"count", "rows"}
        ):
            arg = node.args[0] if node.args else None
            if not (isinstance(arg, ast.Name) and arg.id in constants):
                found.append(f"line {node.lineno}: {node.func.id}() given a non-constant SQL")
    return found


def test_the_query_layer_has_no_problems() -> None:
    assert problems(SOURCE.read_text()) == []


def test_there_is_sql_to_check() -> None:
    # A zero count needs a positive control: an empty scan would also report no problems.
    names = set(sql_constants(ast.parse(SOURCE.read_text())))
    assert {
        "ALERT_SQL",
        "DEPOSIT_COUNT_SQL",
        "DEPOSITS_SQL",
        "BET_COUNT_SQL",
        "BETS_SQL",
        "EARLIER_ALERT_COUNT_SQL",
        "EARLIER_ALERTS_SQL",
    } <= names


def test_the_account_query_never_reads_status() -> None:
    # Bets legitimately have a status; the alert+account query must not have any.
    assert "status" not in queries.ALERT_SQL.lower()


def test_no_sql_selects_star() -> None:
    # SELECT * would silently pick up any column added later (e.g. a label-like one).
    for name, sql in sql_constants(ast.parse(SOURCE.read_text())).items():
        assert "*" not in sql.replace("count(*)", ""), name


@pytest.mark.parametrize(
    ("planted", "expected"),
    [
        ('X_SQL = "SELECT label FROM alert_labels"', "alert_labels"),
        ('X_SQL = "SELECT scenario FROM alerts"', "scenario"),
        ('X_SQL = "SELECT 1"\ntext(f"SELECT {x}")', "text() given"),
        ('X_SQL = "SELECT 1"\ntext(X_SQL + " LIMIT 5")', "text() given"),
        ('X_SQL = "SELECT 1"\nrows("SELECT 2", 5)', "rows() given"),
    ],
)
def test_positive_control_the_scanner_catches_planted_problems(planted: str, expected: str) -> None:
    found = problems(planted)
    assert any(expected in p for p in found), found
