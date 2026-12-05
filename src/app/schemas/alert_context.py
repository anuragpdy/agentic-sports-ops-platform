"""Input and output of the `get_alert_context` MCP tool (M4 spec D2).

What the LLM sees: the JSON schema built from these models, i.e. field names, types and the
`description` of every field AND every class docstring. So class docstrings here are one
factual line each; notes for developers live in comments. tests/test_alert_context_schema.py
pins the field list (an allow-list) and bans label / suspicion words in that schema.

Point in time (no look-ahead): the answer describes the account as an analyst could have seen
it when the alert fired. The query layer (S3) builds it that way; the validators below refuse
an answer that breaks it (a row after the alert, a bet result settled later, a wrong window),
so a query bug fails loudly instead of leaking the future.

Config: strict (no silent conversion), frozen (answers are snapshots), extra="forbid"
(a misspelt or unexpected field is an error, never dropped or passed through).
"""

import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.create import UtcDatetime
from app.schemas.values import AlertSeverity, BetStatus, DepositMethod

WINDOW_DAYS = 30
MAX_DEPOSITS = 200
MAX_BETS = 200
MAX_EARLIER_ALERTS = 50

# NUMERIC(8,3) as text: up to 5 digits, a point, exactly 3 decimals ("12.149").
ODDS_PATTERN = r"^\d{1,5}\.\d{3}$"

_MINOR = "minor units of currency (18000 = 180.00)"


class _ToolModel(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")


# --- Input ---------------------------------------------------------------------------------


class AlertContextRequest(_ToolModel):
    """Input of get_alert_context."""

    alert_id: uuid.UUID = Field(description="ID of the alert to fetch (UUID).")


# --- Output parts --------------------------------------------------------------------------


class AlertInfo(_ToolModel):
    """The alert being investigated."""

    id: uuid.UUID = Field(description="Alert ID.")
    rule: str = Field(description="Name of the rule that raised the alert, e.g. deposit_burst.")
    severity: AlertSeverity = Field(description="Severity set by the rule: low, medium or high.")
    created_at: UtcDatetime = Field(description="When the alert was raised (ISO 8601, UTC).")
    # Integers only: the simulator's rules store evidence numbers, never text (sim/rules.py).
    details: dict[str, int] = Field(
        description=(
            "Numbers the rule recorded when it fired. Keys ending in _minor are money in minor "
            "units of the account currency (18000 = 180.00); odds_millis is decimal odds "
            "x 1000 (12149 = 12.149)."
        )
    )


class AccountInfo(_ToolModel):
    """The account the alert belongs to."""

    # No `status` (spec D2): the column holds today's status, not the status at alert time.
    id: uuid.UUID = Field(description="Account ID.")
    country: str = Field(pattern=r"^[A-Z]{2}$", description="Country code, ISO 3166-1 alpha-2.")
    currency: str = Field(
        pattern=r"^[A-Z]{3}$",
        description="Currency code, ISO 4217. Money on this account is in this currency.",
    )
    created_at: UtcDatetime = Field(description="When the account was opened (ISO 8601, UTC).")
    age_days: int = Field(
        ge=0,
        description=("Whole days from account opening to the alert's created_at, rounded down."),
    )


class Window(_ToolModel):
    """The time range that deposits, bets and earlier_alerts cover."""

    start: UtcDatetime = Field(
        description="30 days before the alert's created_at. Rows at exactly this time are included."
    )
    end: UtcDatetime = Field(
        description=(
            "The alert's created_at. Rows at exactly this time are included; nothing later is."
        )
    )

    @model_validator(mode="after")
    def _thirty_days(self) -> Self:
        if self.end - self.start != timedelta(days=WINDOW_DAYS):
            raise ValueError(f"window must span exactly {WINDOW_DAYS} days")
        return self


class DepositItem(_ToolModel):
    """One deposit."""

    id: uuid.UUID = Field(description="Deposit ID.")
    amount_minor: int = Field(description=f"Amount in {_MINOR}.")
    currency: str = Field(pattern=r"^[A-Z]{3}$", description="Currency code, ISO 4217.")
    method: DepositMethod = Field(description="Payment method: card, upi, bank or wallet.")
    created_at: UtcDatetime = Field(description="When the deposit was made (ISO 8601, UTC).")


class BetItem(_ToolModel):
    """One bet, as known at the alert's created_at."""

    id: uuid.UUID = Field(description="Bet ID.")
    event_ref: str = Field(description="Reference of the sporting event.")
    market: str = Field(description="Betting market, e.g. match_result.")
    selection: str = Field(description="Outcome the bet backs, e.g. home.")
    stake_minor: int = Field(description=f"Stake in {_MINOR}.")
    currency: str = Field(pattern=r"^[A-Z]{3}$", description="Currency code, ISO 4217.")
    # Text, not a number: JSON numbers are floats to most readers, and 12.149 must stay exact.
    odds: str = Field(
        pattern=ODDS_PATTERN, description='Decimal odds with 3 decimals, e.g. "12.149".'
    )
    placed_at: UtcDatetime = Field(description="When the bet was placed (ISO 8601, UTC).")
    status: BetStatus = Field(
        description=(
            "Bet status as known at the alert's created_at: open, won, lost or void. "
            "A bet settled after that time is shown as open."
        )
    )
    settled_at: UtcDatetime | None = Field(
        description=(
            "When the bet was settled (ISO 8601, UTC); null if it was not settled by the "
            "alert's created_at."
        )
    )
    payout_minor: int | None = Field(
        description=f"Payout in {_MINOR}; null if not settled by the alert's created_at."
    )

    @model_validator(mode="after")
    def _settlement_matches_status(self) -> Self:
        # Same rule as the DB CHECK, plus: a settled bet always has a payout (true on dev
        # for all 154,393 settled bets), so "open" is the only way to have no result.
        unsettled = self.settled_at is None and self.payout_minor is None
        settled = self.settled_at is not None and self.payout_minor is not None
        if self.status == "open" and not unsettled:
            raise ValueError("an open bet has no settled_at and no payout_minor")
        if self.status != "open" and not settled:
            raise ValueError("a settled bet (won/lost/void) has settled_at and payout_minor")
        if self.settled_at is not None and self.settled_at < self.placed_at:
            raise ValueError("settled_at is before placed_at")
        return self


class AlertSummary(_ToolModel):
    """Another alert on the same account."""

    id: uuid.UUID = Field(description="Alert ID.")
    rule: str = Field(description="Name of the rule that raised the alert, e.g. deposit_burst.")
    severity: AlertSeverity = Field(description="Severity set by the rule: low, medium or high.")
    created_at: UtcDatetime = Field(description="When the alert was raised (ISO 8601, UTC).")


# --- Capped lists --------------------------------------------------------------------------

_TOTAL = "Number of rows inside the window."
_TRUNCATED = "True if total is larger than the number of items returned."


def _check_list(total: int, truncated: bool, n_items: int, cap: int) -> None:
    if n_items > cap:
        raise ValueError(f"at most {cap} items")
    if total < n_items:
        raise ValueError("total is smaller than the number of items")
    if truncated != (total > n_items):
        raise ValueError("truncated must be true exactly when total > number of items")
    # Truncation only happens at the cap: a short list must be the whole list.
    if truncated and n_items != cap:
        raise ValueError(f"a truncated list holds exactly {cap} items")


class DepositList(_ToolModel):
    """Deposits on the account made inside the window, newest first."""

    total: int = Field(ge=0, description=_TOTAL)
    truncated: bool = Field(description=_TRUNCATED)
    items: Annotated[list[DepositItem], Field(max_length=MAX_DEPOSITS)] = Field(
        description=f"At most {MAX_DEPOSITS} deposits, newest first."
    )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        _check_list(self.total, self.truncated, len(self.items), MAX_DEPOSITS)
        return self


class BetList(_ToolModel):
    """Bets on the account placed inside the window, newest first."""

    total: int = Field(ge=0, description=_TOTAL)
    truncated: bool = Field(description=_TRUNCATED)
    items: Annotated[list[BetItem], Field(max_length=MAX_BETS)] = Field(
        description=f"At most {MAX_BETS} bets, newest first."
    )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        _check_list(self.total, self.truncated, len(self.items), MAX_BETS)
        return self


class AlertSummaryList(_ToolModel):
    """Other alerts on the account created inside the window, newest first.

    This alert is not included.
    """

    total: int = Field(ge=0, description=_TOTAL)
    truncated: bool = Field(description=_TRUNCATED)
    items: Annotated[list[AlertSummary], Field(max_length=MAX_EARLIER_ALERTS)] = Field(
        description=f"At most {MAX_EARLIER_ALERTS} alerts, newest first."
    )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        _check_list(self.total, self.truncated, len(self.items), MAX_EARLIER_ALERTS)
        return self


# --- The answer ----------------------------------------------------------------------------


def _check_rows(times: Sequence[datetime], window: Window, what: str) -> None:
    if any(t < window.start or t > window.end for t in times):
        raise ValueError(f"every {what} must lie inside the window")
    if any(a < b for a, b in zip(times, times[1:], strict=False)):
        raise ValueError(f"{what} must be newest first")


class AlertContext(_ToolModel):
    """Everything recorded about one alert's account up to the alert's created_at."""

    # No Field(description=...) here: for a field whose type is a model, Pydantic (2.14)
    # emits only {"$ref": ...} and drops the field description, so the LLM reads the
    # referenced class's docstring instead. Those docstrings are the single source.
    alert: AlertInfo
    account: AccountInfo
    window: Window
    deposits: DepositList
    bets: BetList
    earlier_alerts: AlertSummaryList

    @model_validator(mode="after")
    def _point_in_time(self) -> Self:
        alert_time = self.alert.created_at
        if self.window.end != alert_time:
            raise ValueError("window.end must equal the alert's created_at")
        age = (alert_time - self.account.created_at) // timedelta(days=1)
        if self.account.age_days != age:
            raise ValueError("age_days must be whole days from account opening to the alert")
        _check_rows([d.created_at for d in self.deposits.items], self.window, "deposit")
        _check_rows([b.placed_at for b in self.bets.items], self.window, "bet")
        _check_rows([a.created_at for a in self.earlier_alerts.items], self.window, "alert")
        if any(b.settled_at is not None and b.settled_at > alert_time for b in self.bets.items):
            raise ValueError("a bet settled after the alert must be shown as open")
        if any(a.id == self.alert.id for a in self.earlier_alerts.items):
            raise ValueError("earlier_alerts must not contain the alert itself")
        return self
