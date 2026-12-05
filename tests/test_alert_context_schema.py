"""The get_alert_context answer: exact field list, factual wording, strict values, no look-ahead.

The golden answers are real rows from a planted F1 account on dev (seed 42), read as
agent_reader: its deposit_burst alert (no bets yet) and its large_stake alert 32 minutes later
(the big bet, shown as open because it settled at 10:00, after the alert).
"""

import copy
import json
import re
import uuid
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from app.schemas.alert_context import (
    MAX_BETS,
    MAX_DEPOSITS,
    MAX_EARLIER_ALERTS,
    AccountInfo,
    AlertContext,
    AlertContextRequest,
    AlertInfo,
    AlertSummaryList,
    BetItem,
    BetList,
    DepositItem,
    DepositList,
    Window,
)

# --- Golden answers --------------------------------------------------------------------------

ACCOUNT: dict[str, Any] = {
    "id": "024c95c5-6f42-453d-92af-d076a5ebc3fa",
    "country": "AU",
    "currency": "AUD",
    "created_at": "2026-01-21T11:57:54Z",
    "age_days": 6,
}
DEP_0356: dict[str, Any] = {
    "id": "542aded3-a6fc-497f-9386-b1f939ef0d81",
    "amount_minor": 10000,
    "currency": "AUD",
    "method": "bank",
    "created_at": "2026-01-28T03:56:34Z",
}
DEP_0359: dict[str, Any] = {
    "id": "3ead7708-e8b3-4d9f-ab2f-dbc090b1923b",
    "amount_minor": 32600,
    "currency": "AUD",
    "method": "card",
    "created_at": "2026-01-28T03:59:56Z",
}
DEP_0404: dict[str, Any] = {
    "id": "d5013594-cc65-4aad-890b-304d34fa9474",
    "amount_minor": 18000,
    "currency": "AUD",
    "method": "card",
    "created_at": "2026-01-28T04:04:53Z",
}
DEP_0415: dict[str, Any] = {
    "id": "7de4e1c6-7158-4ca5-9a34-63ebe71a716f",
    "amount_minor": 5300,
    "currency": "AUD",
    "method": "wallet",
    "created_at": "2026-01-28T04:15:01Z",
}

# deposit_burst at 04:04:53: the burst itself, nothing bet yet, no earlier alerts.
GOLDEN_BURST: dict[str, Any] = {
    "alert": {
        "id": "2a6841fc-8af9-4ea6-a703-839d7df246b3",
        "rule": "deposit_burst",
        "severity": "medium",
        "created_at": "2026-01-28T04:04:53Z",
        "details": {"total_minor": 60600, "span_minutes": 8, "deposits_in_window": 3},
    },
    "account": ACCOUNT,
    "window": {"start": "2025-12-29T04:04:53Z", "end": "2026-01-28T04:04:53Z"},
    "deposits": {"total": 3, "truncated": False, "items": [DEP_0404, DEP_0359, DEP_0356]},
    "bets": {"total": 0, "truncated": False, "items": []},
    "earlier_alerts": {"total": 0, "truncated": False, "items": []},
}

# large_stake at 04:37:21: the big bet (stored as lost, settled 10:00) appears as open;
# the long_odds_stake alert raised in the same second is included.
GOLDEN_BIG_BET: dict[str, Any] = {
    "alert": {
        "id": "3a6596ed-57cb-46cd-a82e-cddbd6338344",
        "rule": "large_stake",
        "severity": "medium",
        "created_at": "2026-01-28T04:37:21Z",
        "details": {"odds_millis": 12149, "stake_minor": 39300},
    },
    "account": ACCOUNT,
    "window": {"start": "2025-12-29T04:37:21Z", "end": "2026-01-28T04:37:21Z"},
    "deposits": {
        "total": 4,
        "truncated": False,
        "items": [DEP_0415, DEP_0404, DEP_0359, DEP_0356],
    },
    "bets": {
        "total": 1,
        "truncated": False,
        "items": [
            {
                "id": "a7454d9d-5a79-43ad-a2c2-fd369eb68b8e",
                "event_ref": "fx-00173",
                "market": "match_result",
                "selection": "home",
                "stake_minor": 39300,
                "currency": "AUD",
                "odds": "12.149",
                "placed_at": "2026-01-28T04:37:21Z",
                "status": "open",
                "settled_at": None,
                "payout_minor": None,
            }
        ],
    },
    "earlier_alerts": {
        "total": 2,
        "truncated": False,
        "items": [
            {
                "id": "7ad189c2-4971-4ab4-a1cd-773c41be1a3e",
                "rule": "long_odds_stake",
                "severity": "low",
                "created_at": "2026-01-28T04:37:21Z",
            },
            {
                "id": "2a6841fc-8af9-4ea6-a703-839d7df246b3",
                "rule": "deposit_burst",
                "severity": "medium",
                "created_at": "2026-01-28T04:04:53Z",
            },
        ],
    },
}


def _validate(doc: dict[str, Any]) -> AlertContext:
    # JSON in, as an MCP client would send/receive it (strict mode accepts UUID/time strings).
    return AlertContext.model_validate_json(json.dumps(doc))


def _t(text: str) -> datetime:
    return datetime.fromisoformat(text)


@pytest.mark.parametrize("golden", [GOLDEN_BURST, GOLDEN_BIG_BET], ids=["burst", "big-bet"])
def test_golden_answers_round_trip_exactly(golden: dict[str, Any]) -> None:
    assert _validate(golden).model_dump(mode="json") == golden


def test_built_from_python_values_serialises_to_the_golden_json() -> None:
    """How S3 will build it: UUIDs, aware datetimes, ints, odds already formatted as text."""
    alert_time = _t("2026-01-28T04:04:53+00:00")
    answer = AlertContext(
        alert=AlertInfo(
            id=uuid.UUID("2a6841fc-8af9-4ea6-a703-839d7df246b3"),
            rule="deposit_burst",
            severity="medium",
            created_at=alert_time,
            details={"total_minor": 60600, "span_minutes": 8, "deposits_in_window": 3},
        ),
        account=AccountInfo(
            id=uuid.UUID(ACCOUNT["id"]),
            country="AU",
            currency="AUD",
            created_at=_t("2026-01-21T11:57:54+00:00"),
            age_days=6,
        ),
        window=Window(start=alert_time - timedelta(days=30), end=alert_time),
        deposits=DepositList(
            total=3,
            truncated=False,
            items=[
                DepositItem(
                    id=uuid.UUID(d["id"]),
                    amount_minor=d["amount_minor"],
                    currency="AUD",
                    method=d["method"],
                    created_at=_t(d["created_at"]),
                )
                for d in (DEP_0404, DEP_0359, DEP_0356)
            ],
        ),
        bets=BetList(total=0, truncated=False, items=[]),
        earlier_alerts=AlertSummaryList(total=0, truncated=False, items=[]),
    )

    assert json.loads(answer.model_dump_json()) == GOLDEN_BURST


# --- Field allow-list and wording (what the LLM sees) ---------------------------------------


def _field_paths(schema: dict[str, Any]) -> set[str]:
    """Every field path in a JSON schema, e.g. 'bets.items[].payout_minor'."""
    defs = schema.get("$defs", {})
    paths: set[str] = set()

    def walk(node: dict[str, Any], prefix: str) -> None:
        if "$ref" in node:
            walk(defs[node["$ref"].rsplit("/", 1)[-1]], prefix)
        for key in ("anyOf", "allOf", "oneOf"):
            for sub in node.get(key, []):
                walk(sub, prefix)
        if "items" in node:
            walk(node["items"], prefix + "[]")
        for name, sub in node.get("properties", {}).items():
            path = f"{prefix}.{name}" if prefix else name
            paths.add(path)
            walk(sub, path)

    walk(schema, "")
    return paths


_LIST = ("total", "truncated", "items")
EXPECTED_FIELDS = {
    "alert",
    *(f"alert.{f}" for f in ("id", "rule", "severity", "created_at", "details")),
    "account",
    *(f"account.{f}" for f in ("id", "country", "currency", "created_at", "age_days")),
    "window",
    "window.start",
    "window.end",
    "deposits",
    *(f"deposits.{f}" for f in _LIST),
    *(f"deposits.items[].{f}" for f in ("id", "amount_minor", "currency", "method", "created_at")),
    "bets",
    *(f"bets.{f}" for f in _LIST),
    *(
        f"bets.items[].{f}"
        for f in (
            "id",
            "event_ref",
            "market",
            "selection",
            "stake_minor",
            "currency",
            "odds",
            "placed_at",
            "status",
            "settled_at",
            "payout_minor",
        )
    ),
    "earlier_alerts",
    *(f"earlier_alerts.{f}" for f in _LIST),
    *(f"earlier_alerts.items[].{f}" for f in ("id", "rule", "severity", "created_at")),
}
EXPECTED_MODELS = {
    "AccountInfo",
    "AlertInfo",
    "AlertSummary",
    "AlertSummaryList",
    "BetItem",
    "BetList",
    "DepositItem",
    "DepositList",
    "Window",
}


def test_answer_fields_are_exactly_the_allow_list() -> None:
    """Adding, renaming or removing ANY field fails here until this list is updated on
    purpose, so a label (or account status) can't slip into the answer unnoticed."""
    assert _field_paths(AlertContext.model_json_schema()) == EXPECTED_FIELDS


def test_model_names_are_exactly_the_allow_list() -> None:
    # Model names appear in the schema the LLM sees, so they are pinned too.
    assert set(AlertContext.model_json_schema()["$defs"]) == EXPECTED_MODELS


def test_request_fields_are_exactly_alert_id() -> None:
    assert _field_paths(AlertContextRequest.model_json_schema()) == {"alert_id"}


# Word stems that judge or hint at the answer. Descriptions state facts; the agent decides.
BANNED = re.compile(
    r"\b(fraud\w*|suspic\w*|suspect\w*|risk\w*|label\w*|scenario\w*|stor(?:y|ies)|"
    r"episode\w*|planted|look-?alikes?|benign|legit\w*|anomal\w*|unusual\w*|"
    r"red[ _-]?flags?|abus\w*|launder\w*|mules?|ground[ _-]truth|answer[ _-]key)\b",
    re.IGNORECASE,
)


def test_banned_word_checker_catches_a_suggestive_sentence() -> None:
    """Positive control: a zero-match result below means something only if this matches."""
    assert BANNED.search("This deposit looks suspicious.")
    assert BANNED.search("Scenario: look-alike account")
    assert not BANNED.search("Bet status as known at the alert's created_at; history.")


@pytest.mark.parametrize("model", [AlertContext, AlertContextRequest])
def test_schema_has_no_label_or_suspicion_words(model: type[BaseModel]) -> None:
    # The whole schema text: field names, titles, descriptions, enum values.
    found = sorted({m.group(0) for m in BANNED.finditer(json.dumps(model.model_json_schema()))})
    assert found == []


@pytest.mark.parametrize("model", [AlertContext, AlertContextRequest])
def test_every_model_and_field_has_a_description(model: type[BaseModel]) -> None:
    """A field typed as another model shows only {"$ref": ...}: the LLM then reads that
    model's docstring, so the referenced model's description counts."""
    schema = model.model_json_schema()
    defs = schema.get("$defs", {})

    def described(node: dict[str, Any]) -> bool:
        if "$ref" in node:
            node = defs[node["$ref"].rsplit("/", 1)[-1]]
        return bool(node.get("description", "").strip())

    missing = []
    for name, node in {"<root>": schema, **defs}.items():
        if not described(node):
            missing.append(name)
        for field, sub in node.get("properties", {}).items():
            if not described(sub):
                missing.append(f"{name}.{field}")
    assert missing == []


# --- Strict values ---------------------------------------------------------------------------

DEPOSIT_KW: dict[str, Any] = {
    "id": uuid.UUID(int=1),
    "amount_minor": 18000,
    "currency": "AUD",
    "method": "card",
    "created_at": datetime(2026, 1, 28, 4, 4, 53, tzinfo=UTC),
}


def test_deposit_accepts_the_valid_baseline() -> None:
    """Positive control for the rejections below."""
    DepositItem(**DEPOSIT_KW)


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        pytest.param("amount_minor", 180.0, id="float-money"),
        pytest.param("amount_minor", "18000", id="string-money"),
        pytest.param("amount_minor", True, id="bool-money"),
        pytest.param("created_at", datetime(2026, 1, 28, 4, 4, 53), id="naive-time"),
        pytest.param(
            "created_at",
            datetime(2026, 1, 28, 14, 4, 53, tzinfo=timezone(timedelta(hours=10))),
            id="non-utc-time",
        ),
        pytest.param("currency", "aud", id="lowercase-currency"),
        pytest.param("method", "crypto", id="unknown-method"),
        pytest.param("id", "not-a-uuid", id="bad-uuid"),
    ],
)
def test_deposit_rejects_bad_values(field: str, bad: object) -> None:
    with pytest.raises(ValidationError):
        DepositItem(**{**DEPOSIT_KW, field: bad})


def test_unknown_field_is_rejected() -> None:
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        DepositItem.model_validate({**DEPOSIT_KW, "account_id": uuid.UUID(int=2)})


def test_answer_is_frozen() -> None:
    answer = _validate(GOLDEN_BURST)
    with pytest.raises(ValidationError, match="frozen"):
        answer.account.age_days = 7  # type: ignore[misc]


@pytest.mark.parametrize("bad", ["bad-uuid", "", "2a6841fc8af94ea6a703839d7df246b3x"])
def test_request_rejects_a_bad_alert_id(bad: str) -> None:
    with pytest.raises(ValidationError):
        AlertContextRequest.model_validate_json(json.dumps({"alert_id": bad}))


def test_request_accepts_a_uuid_string() -> None:
    request = AlertContextRequest.model_validate_json(
        json.dumps({"alert_id": "2a6841fc-8af9-4ea6-a703-839d7df246b3"})
    )
    assert request.alert_id == uuid.UUID("2a6841fc-8af9-4ea6-a703-839d7df246b3")


# --- Bets: odds as text, settlement consistent ------------------------------------------------

BET = GOLDEN_BIG_BET["bets"]["items"][0]
SETTLED = {
    **BET,
    "status": "lost",
    "settled_at": "2026-01-28T10:00:00Z",
    "payout_minor": 0,
}


def _bet(**changes: Any) -> BetItem:
    return BetItem.model_validate_json(json.dumps({**BET, **changes}))


def test_bet_baselines_are_valid() -> None:
    """Positive controls: an open bet and a settled bet both validate."""
    _bet()
    BetItem.model_validate_json(json.dumps(SETTLED))


@pytest.mark.parametrize("odds", ["12.1", "12.1490", "12", "1e1", "-2.000", "123456.000", ""])
def test_odds_must_be_text_with_exactly_three_decimals(odds: str) -> None:
    with pytest.raises(ValidationError):
        _bet(odds=odds)


def test_odds_as_a_json_number_is_rejected() -> None:
    with pytest.raises(ValidationError):
        _bet(odds=12.149)


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"settled_at": "2026-01-28T10:00:00Z"}, id="open-with-settled-at"),
        pytest.param({"payout_minor": 0}, id="open-with-payout"),
        pytest.param({"status": "lost"}, id="settled-without-time-or-payout"),
        pytest.param({"status": "won", "settled_at": "2026-01-28T10:00:00Z"}, id="no-payout"),
        pytest.param(
            {"status": "lost", "settled_at": "2026-01-28T04:00:00Z", "payout_minor": 0},
            id="settled-before-placed",
        ),
    ],
)
def test_bet_settlement_must_match_status(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        _bet(**changes)


# --- Capped lists ----------------------------------------------------------------------------


def _deposits(n: int) -> list[dict[str, Any]]:
    end = _t("2026-01-28T04:04:53+00:00")
    return [
        {**DEP_0404, "id": str(uuid.UUID(int=i)), "created_at": _iso(end - timedelta(seconds=i))}
        for i in range(n)
    ]


def _iso(t: datetime) -> str:
    return t.isoformat().replace("+00:00", "Z")


@pytest.mark.parametrize(
    ("total", "truncated", "n_items"),
    [
        pytest.param(0, False, 0, id="empty"),
        pytest.param(3, False, 3, id="complete"),
        pytest.param(MAX_DEPOSITS, False, MAX_DEPOSITS, id="exactly-the-cap"),
        pytest.param(5000, True, MAX_DEPOSITS, id="truncated-at-the-cap"),
    ],
)
def test_list_accepts_consistent_counts(total: int, truncated: bool, n_items: int) -> None:
    DepositList.model_validate_json(
        json.dumps({"total": total, "truncated": truncated, "items": _deposits(n_items)})
    )


@pytest.mark.parametrize(
    ("total", "truncated", "n_items"),
    [
        pytest.param(MAX_DEPOSITS + 1, True, MAX_DEPOSITS + 1, id="over-the-cap"),
        pytest.param(2, False, 3, id="total-below-items"),
        pytest.param(5, False, 3, id="missing-rows-not-flagged"),
        pytest.param(3, True, 3, id="flagged-but-complete"),
        pytest.param(5, True, 3, id="truncated-below-the-cap"),
    ],
)
def test_list_rejects_inconsistent_counts(total: int, truncated: bool, n_items: int) -> None:
    with pytest.raises(ValidationError):
        DepositList.model_validate_json(
            json.dumps({"total": total, "truncated": truncated, "items": _deposits(n_items)})
        )


def test_caps_match_the_spec() -> None:
    assert (MAX_DEPOSITS, MAX_BETS, MAX_EARLIER_ALERTS) == (200, 200, 50)


# --- Point in time: the answer itself refuses look-ahead -------------------------------------


def _mutated(path: list[Any], value: Any, base: dict[str, Any] = GOLDEN_BIG_BET) -> dict[str, Any]:
    doc = copy.deepcopy(base)
    node: Any = doc
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    return doc


@pytest.mark.parametrize(
    ("path", "value", "error"),
    [
        pytest.param(
            ["deposits", "items", 0, "created_at"],
            "2026-01-28T04:37:22Z",
            "inside the window",
            id="deposit-1s-after-alert",
        ),
        pytest.param(
            ["deposits", "items", 3, "created_at"],
            "2025-12-29T04:37:20Z",
            "inside the window",
            id="deposit-1s-before-window",
        ),
        pytest.param(
            ["bets", "items", 0, "placed_at"],
            "2026-01-28T04:37:22Z",
            "inside the window",
            id="bet-after-alert",
        ),
        pytest.param(
            ["bets", "items", 0],
            SETTLED,
            "settled after the alert",
            id="bet-result-from-the-future",
        ),
        pytest.param(
            ["earlier_alerts", "items", 0, "id"],
            "3a6596ed-57cb-46cd-a82e-cddbd6338344",
            "the alert itself",
            id="alert-lists-itself",
        ),
        pytest.param(
            ["window"],
            {"start": "2025-12-29T04:37:21Z", "end": "2026-01-29T04:37:21Z"},
            "window must span",
            id="window-not-30-days",
        ),
        pytest.param(
            ["window"],
            {"start": "2025-12-30T04:37:21Z", "end": "2026-01-29T04:37:21Z"},
            "window.end",
            id="window-ends-after-alert",
        ),
        pytest.param(["account", "age_days"], 7, "age_days", id="age-rounded-up"),
        pytest.param(
            ["deposits", "items"],
            [DEP_0356, DEP_0359, DEP_0404, DEP_0415],
            "newest first",
            id="oldest-first",
        ),
    ],
)
def test_answer_rejects_look_ahead_and_inconsistency(
    path: list[Any], value: Any, error: str
) -> None:
    with pytest.raises(ValidationError, match=error):
        _validate(_mutated(path, value))


def test_window_edges_are_inclusive() -> None:
    """A row at exactly the window start and one at exactly the alert time are both fine."""
    items = [
        {**DEP_0415, "created_at": "2026-01-28T04:37:21Z"},
        {**DEP_0356, "created_at": "2025-12-29T04:37:21Z"},
    ]
    _validate(_mutated(["deposits"], {"total": 2, "truncated": False, "items": items}))


def test_bet_settled_exactly_at_alert_time_keeps_its_result() -> None:
    settled_at_alert = {**SETTLED, "settled_at": "2026-01-28T04:37:21Z"}
    _validate(_mutated(["bets", "items", 0], settled_at_alert))


# --- Size ------------------------------------------------------------------------------------

WORST_CASE_LIMIT_BYTES = 100_000


def test_worst_case_answer_stays_under_the_size_limit() -> None:
    """200 deposits + 200 bets + 50 alerts with the widest values seen on dev. A new field on
    every row shows up here first (measured 2026-12-02: ~91 KB compact)."""
    alert_time = _t("2026-01-28T04:37:21+00:00")

    def at(i: int) -> str:
        return _iso(alert_time - timedelta(minutes=i))

    doc = _mutated(
        ["alert", "details"],
        {"prior_bets": 20, "stake_minor": 1_000_000, "prior_median_minor": 1650},
    )
    doc["deposits"] = {
        "total": 9999,
        "truncated": True,
        "items": [
            {**DEP_0415, "id": str(uuid.uuid4()), "amount_minor": 1_000_000, "created_at": at(i)}
            for i in range(MAX_DEPOSITS)
        ],
    }
    doc["bets"] = {
        "total": 9999,
        "truncated": True,
        "items": [
            {
                **SETTLED,
                "id": str(uuid.uuid4()),
                "stake_minor": 1_000_000,
                "payout_minor": 12_149_000,
                "placed_at": at(i + 1),
                "settled_at": at(i),
            }
            for i in range(MAX_BETS)
        ],
    }
    doc["earlier_alerts"] = {
        "total": 999,
        "truncated": True,
        "items": [
            {
                "id": str(uuid.uuid4()),
                "rule": "dormant_reactivation",
                "severity": "medium",
                "created_at": at(i),
            }
            for i in range(MAX_EARLIER_ALERTS)
        ],
    }

    size = len(_validate(doc).model_dump_json())

    assert size < WORST_CASE_LIMIT_BYTES, f"worst-case answer is {size:,} bytes"
