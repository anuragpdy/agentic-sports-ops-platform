"""M4 S3: the alert-context query layer against a real Postgres (sportsops_test).

Data: seed 42 only (never the held-out seed), plus hand-made accounts for the window edges
and the caps. Every query runs over a REAL login as agent_reader (`agent_engine`), as the
server will: this proves the four-table grants suffice, and any query touching alert_labels
would fail with permission denied. The owner connection is used only to load rows and for
positive controls.
"""

import uuid
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import Connection, Engine, insert, text

from app.db.models import Account, Alert, Bet, Deposit
from app.mcp_servers.alert_context.queries import (
    AlertNotFound,
    ContextQueryTimeout,
    fetch_alert_context,
    start_snapshot,
)
from app.schemas.alert_context import (
    MAX_BETS,
    MAX_DEPOSITS,
    MAX_EARLIER_ALERTS,
    WINDOW_DAYS,
    AccountInfo,
    AlertContext,
    AlertInfo,
    AlertSummary,
    AlertSummaryList,
    BetItem,
    BetList,
    DepositItem,
    DepositList,
    Window,
)
from app.schemas.create import AlertCreate, BetCreate, DepositCreate
from app.sim.build import SimResult, generate, insert_order
from app.sim.config import SimConfig
from app.sim.writer import TABLES, write
from tests.rows import account_row, alert_row, bet_row, deposit_row

pytestmark = pytest.mark.integration

SEED = 42
CFG = SimConfig(accounts=200, min_per_story=10)
US = timedelta(microseconds=1)
DAY = timedelta(days=1)

# Hand-made rows live far from the simulated period (and on their own accounts).
EDGE_END = datetime(2030, 6, 1, 12, 0, tzinfo=UTC)
EDGE_START = EDGE_END - timedelta(days=WINDOW_DAYS)


# --- data -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Handmade:
    edge_alert: uuid.UUID
    edge: dict[str, uuid.UUID]  # row name -> id, for the window-edge account
    over_cap_alert: uuid.UUID  # one row more than each cap
    at_cap_alert: uuid.UUID  # exactly at each cap
    over_cap_oldest: dict[str, uuid.UUID]  # the row that must be cut, per list


@pytest.fixture(scope="module")
def result() -> SimResult:
    return generate(SEED, CFG)


def _truncate(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {', '.join(t.name for t in TABLES)}"))


def _add_edge_account(conn: Connection) -> tuple[uuid.UUID, dict[str, uuid.UUID]]:
    acc = account_row(created_at=EDGE_START - 400 * DAY)
    conn.execute(insert(Account), acc)
    a = acc["id"]
    times = {
        "before": EDGE_START - US,
        "start": EDGE_START,
        "end": EDGE_END,
        "after": EDGE_END + US,
    }
    ids: dict[str, uuid.UUID] = {}
    for name, t in times.items():
        d = deposit_row(a, created_at=t)
        conn.execute(insert(Deposit), d)
        ids[f"deposit_{name}"] = d["id"]
    bets = {
        "before": bet_row(a, placed_at=times["before"]),
        # Placed at the window start, settled EXACTLY at the alert: the result is known.
        "start": bet_row(
            a, placed_at=times["start"], status="won", settled_at=EDGE_END, payout_minor=21500
        ),
        # Placed at the alert time, settled 1 µs later: must be shown as open.
        "end": bet_row(
            a, placed_at=times["end"], status="lost", settled_at=EDGE_END + US, payout_minor=0
        ),
        "after": bet_row(a, placed_at=times["after"]),
    }
    for name, b in bets.items():
        conn.execute(insert(Bet), b)
        ids[f"bet_{name}"] = b["id"]
    alert = alert_row(a, created_at=EDGE_END, details={"deposits_24h": 7})
    conn.execute(insert(Alert), alert)
    for name, t in times.items():
        other = alert_row(a, created_at=t)
        conn.execute(insert(Alert), other)
        ids[f"alert_{name}"] = other["id"]
    alert_id: uuid.UUID = alert["id"]
    return alert_id, ids


def _add_capped_account(conn: Connection, extra: int) -> tuple[uuid.UUID, dict[str, uuid.UUID]]:
    """An account with cap + `extra` rows in each list, one minute apart, all in the window."""
    acc = account_row(created_at=EDGE_START - 400 * DAY)
    conn.execute(insert(Account), acc)
    a = acc["id"]
    minute = timedelta(minutes=1)
    deposits = [
        deposit_row(a, created_at=EDGE_END - k * minute) for k in range(MAX_DEPOSITS + extra)
    ]
    bets = [bet_row(a, placed_at=EDGE_END - k * minute) for k in range(MAX_BETS + extra)]
    # k = 0 is at the same instant as the alert: included (same-time alerts count).
    others = [
        alert_row(a, created_at=EDGE_END - k * minute) for k in range(MAX_EARLIER_ALERTS + extra)
    ]
    alert = alert_row(a, created_at=EDGE_END)
    conn.execute(insert(Deposit), deposits)
    conn.execute(insert(Bet), bets)
    conn.execute(insert(Alert), [alert, *others])
    oldest = {"deposits": deposits[-1]["id"], "bets": bets[-1]["id"], "alerts": others[-1]["id"]}
    alert_id: uuid.UUID = alert["id"]
    return alert_id, oldest


@pytest.fixture(scope="module")
def seeded(migrated_db: Engine, result: SimResult) -> Iterator[Handmade]:
    _truncate(migrated_db)
    write(migrated_db, insert_order(result, SEED))
    with migrated_db.begin() as conn:
        edge_alert, edge = _add_edge_account(conn)
        over_alert, oldest = _add_capped_account(conn, extra=1)
        at_alert, _ = _add_capped_account(conn, extra=0)
    yield Handmade(edge_alert, edge, over_alert, at_alert, oldest)
    _truncate(migrated_db)


@pytest.fixture
def agent(agent_engine: Engine, seeded: Handmade) -> Iterator[Connection]:
    """A fresh real-login agent_reader connection (NullPool: closed after the test)."""
    with agent_engine.connect() as conn:
        yield conn


# --- the oracle -------------------------------------------------------------------------------


class Oracle:
    """The expected answer, recomputed in plain Python from the in-memory SimResult.

    Independent of the SQL (no database, no shared code beyond the answer models).
    Limit: written from the same spec, so a shared misunderstanding of the spec passes both.
    """

    def __init__(self, result: SimResult) -> None:
        pop = result.population
        self.accounts = {a.id: a for a in pop.accounts}
        self.deposits: dict[uuid.UUID, list[DepositCreate]] = defaultdict(list)
        self.bets: dict[uuid.UUID, list[BetCreate]] = defaultdict(list)
        self.alerts: dict[uuid.UUID, list[AlertCreate]] = defaultdict(list)
        for d in pop.deposits:
            self.deposits[d.account_id].append(d)
        for b in pop.bets:
            self.bets[b.account_id].append(b)
        for al in result.alerts:
            self.alerts[al.account_id].append(al)

    def answer(self, alert: AlertCreate) -> AlertContext:
        end = alert.created_at
        start = end - timedelta(days=WINDOW_DAYS)
        acc = self.accounts[alert.account_id]

        def inside(t: datetime) -> bool:
            return start <= t <= end

        deposits = sorted(
            (d for d in self.deposits[acc.id] if inside(d.created_at)),
            key=lambda d: (d.created_at, d.id),
            reverse=True,
        )
        bets = sorted(
            (b for b in self.bets[acc.id] if inside(b.placed_at)),
            key=lambda b: (b.placed_at, b.id),
            reverse=True,
        )
        others = sorted(
            (o for o in self.alerts[acc.id] if inside(o.created_at) and o.id != alert.id),
            key=lambda o: (o.created_at, o.id),
            reverse=True,
        )

        def bet_item(b: BetCreate) -> BetItem:
            known = b.settled_at is not None and b.settled_at <= end
            return BetItem(
                id=b.id,
                event_ref=b.event_ref,
                market=b.market,
                selection=b.selection,
                stake_minor=b.stake_minor,
                currency=b.currency,
                odds=f"{b.odds:.3f}",
                placed_at=b.placed_at,
                status=b.status if known else "open",
                settled_at=b.settled_at if known else None,
                payout_minor=b.payout_minor if known else None,
            )

        return AlertContext(
            alert=AlertInfo(
                id=alert.id,
                rule=alert.rule,
                severity=alert.severity,
                created_at=end,
                details=alert.details,
            ),
            account=AccountInfo(
                id=acc.id,
                country=acc.country,
                currency=acc.currency,
                created_at=acc.created_at,
                age_days=(end - acc.created_at) // DAY,
            ),
            window=Window(start=start, end=end),
            deposits=DepositList(
                total=len(deposits),
                truncated=len(deposits) > MAX_DEPOSITS,
                items=[
                    DepositItem(
                        id=d.id,
                        amount_minor=d.amount_minor,
                        currency=d.currency,
                        method=d.method,
                        created_at=d.created_at,
                    )
                    for d in deposits[:MAX_DEPOSITS]
                ],
            ),
            bets=BetList(
                total=len(bets),
                truncated=len(bets) > MAX_BETS,
                items=[bet_item(b) for b in bets[:MAX_BETS]],
            ),
            earlier_alerts=AlertSummaryList(
                total=len(others),
                truncated=len(others) > MAX_EARLIER_ALERTS,
                items=[
                    AlertSummary(id=o.id, rule=o.rule, severity=o.severity, created_at=o.created_at)
                    for o in others[:MAX_EARLIER_ALERTS]
                ],
            ),
        )


@pytest.fixture(scope="module")
def oracle(result: SimResult) -> Oracle:
    return Oracle(result)


def _f1_alerts(result: SimResult, rule: str) -> list[AlertCreate]:
    """The first `rule` alert of each F1 account (test side only; the tool never sees this)."""
    f1 = {s.account_id for s in result.registry if s.story == "F1"}
    first: dict[uuid.UUID, AlertCreate] = {}
    for al in sorted(result.alerts, key=lambda a: a.created_at):
        if al.account_id in f1 and al.rule == rule:
            first.setdefault(al.account_id, al)
    return list(first.values())


def _big_bet(result: SimResult, large: AlertCreate) -> BetCreate:
    """The bet that raised a large_stake alert: same account, placed at the alert's instant."""
    found = [
        b
        for b in result.population.bets
        if b.account_id == large.account_id and b.placed_at == large.created_at
    ]
    assert len(found) == 1, found
    return found[0]


def _ids(items: Any) -> set[uuid.UUID]:
    return {i.id for i in items}


# --- who is asking ----------------------------------------------------------------------------


def test_queries_run_as_agent_reader(agent: Connection) -> None:
    assert agent.execute(text("SELECT current_user")).scalar_one() == "agent_reader"


# --- 1. every seed-42 alert matches the oracle ------------------------------------------------


def test_every_seed_42_alert_matches_the_oracle(
    agent: Connection, result: SimResult, oracle: Oracle
) -> None:
    mismatched = [
        al.id for al in result.alerts if fetch_alert_context(agent, al.id) != oracle.answer(al)
    ]
    assert mismatched == []


def test_positive_control_the_oracle_comparison_has_something_to_compare(
    result: SimResult, oracle: Oracle
) -> None:
    # Equality of two empty answers proves nothing: the seed must exercise every list,
    # including bets whose result is masked.
    answers = [oracle.answer(al) for al in result.alerts]
    assert len(answers) > 100
    assert sum(a.deposits.total for a in answers) > 0
    assert sum(a.bets.total for a in answers) > 0
    assert sum(a.earlier_alerts.total for a in answers) > 0
    masked = sum(
        1
        for al in result.alerts
        for b in oracle.bets[al.account_id]
        if al.created_at - timedelta(days=WINDOW_DAYS) <= b.placed_at <= al.created_at
        and b.settled_at is not None
        and b.settled_at > al.created_at
    )
    assert masked > 0


# --- 2. F1 burst alert ------------------------------------------------------------------------


def test_f1_burst_alert_shows_the_burst_and_no_bets_yet(
    agent: Connection, result: SimResult
) -> None:
    stories = {s.account_id: s for s in result.registry if s.story == "F1"}
    bursts = _f1_alerts(result, "deposit_burst")
    assert len(bursts) == len(stories) == 10
    # Some F1 accounts place small bets before the burst; the spec's example has none.
    quiet = [
        (al, ctx) for al in bursts if (ctx := fetch_alert_context(agent, al.id)).bets.total == 0
    ]
    assert quiet, "seed 42 has no F1 burst without earlier bets"
    al, ctx = quiet[0]
    story = stories[al.account_id]
    burst_ids = {
        d.id
        for d in result.population.deposits
        if d.account_id == al.account_id and story.episode_start <= d.created_at <= al.created_at
    }
    assert len(burst_ids) >= 3  # the deposit_burst rule's threshold
    assert burst_ids <= _ids(ctx.deposits.items)
    account = next(a for a in result.population.accounts if a.id == al.account_id)
    assert ctx.account.age_days == (al.created_at - account.created_at) // DAY
    assert ctx.bets.items == [] and ctx.bets.truncated is False


def test_f1_burst_answer_never_contains_the_later_big_bet(
    agent: Connection, result: SimResult
) -> None:
    larges = {al.account_id: al for al in _f1_alerts(result, "large_stake")}
    for burst in _f1_alerts(result, "deposit_burst"):
        big = _big_bet(result, larges[burst.account_id])
        assert big.placed_at > burst.created_at  # positive control: it IS later
        ctx = fetch_alert_context(agent, burst.id)
        assert big.id not in _ids(ctx.bets.items)


# --- 3. large_stake alert: the big bet, masked ------------------------------------------------


def test_f1_large_stake_shows_the_big_bet_as_open(
    agent: Connection, migrated_db: Engine, result: SimResult
) -> None:
    larges = _f1_alerts(result, "large_stake")
    assert len(larges) == 10
    for large in larges:
        big = _big_bet(result, large)
        # Positive control, from the database itself (owner): the bet IS settled, later.
        with migrated_db.connect() as owner:
            row = owner.execute(
                text("SELECT status, settled_at FROM bets WHERE id = :id"), {"id": big.id}
            ).one()
        assert row.status != "open"
        assert row.settled_at > large.created_at

        ctx = fetch_alert_context(agent, large.id)
        shown = next(b for b in ctx.bets.items if b.id == big.id)
        assert (shown.status, shown.settled_at, shown.payout_minor) == ("open", None, None)
        assert shown.stake_minor == big.stake_minor


# --- 4. an ordinary alert ---------------------------------------------------------------------


def test_an_ordinary_alert(agent: Connection, result: SimResult, oracle: Oracle) -> None:
    ordinary = {lab.alert_id for lab in result.labels if lab.scenario == "ordinary"}
    al = next(a for a in result.alerts if a.id in ordinary)
    ctx = fetch_alert_context(agent, al.id)
    assert ctx == oracle.answer(al)
    assert ctx.alert.id == al.id and ctx.account.id == al.account_id


# --- 5. window edges --------------------------------------------------------------------------


def test_window_edges(agent: Connection, seeded: Handmade) -> None:
    e = seeded.edge
    ctx = fetch_alert_context(agent, seeded.edge_alert)
    assert (ctx.window.start, ctx.window.end) == (EDGE_START, EDGE_END)
    # Exactly -30 d and exactly the alert time are in; 1 µs outside either end is out.
    assert [d.id for d in ctx.deposits.items] == [e["deposit_end"], e["deposit_start"]]
    assert [b.id for b in ctx.bets.items] == [e["bet_end"], e["bet_start"]]
    assert [a.id for a in ctx.earlier_alerts.items] == [e["alert_end"], e["alert_start"]]
    assert (ctx.deposits.total, ctx.bets.total, ctx.earlier_alerts.total) == (2, 2, 2)
    assert seeded.edge_alert not in _ids(ctx.earlier_alerts.items)


def test_window_edges_for_settlement(agent: Connection, seeded: Handmade) -> None:
    ctx = fetch_alert_context(agent, seeded.edge_alert)
    by_id = {b.id: b for b in ctx.bets.items}
    settled_at_alert = by_id[seeded.edge["bet_start"]]
    settled_later = by_id[seeded.edge["bet_end"]]
    assert (settled_at_alert.status, settled_at_alert.settled_at) == ("won", EDGE_END)
    assert settled_at_alert.payout_minor == 21500
    assert (settled_later.status, settled_later.settled_at, settled_later.payout_minor) == (
        "open",
        None,
        None,
    )


# --- 6. caps ----------------------------------------------------------------------------------


def test_lists_over_the_cap_are_cut_at_the_oldest(agent: Connection, seeded: Handmade) -> None:
    ctx = fetch_alert_context(agent, seeded.over_cap_alert)
    for lst, cap, key in (
        (ctx.deposits, MAX_DEPOSITS, "deposits"),
        (ctx.bets, MAX_BETS, "bets"),
        (ctx.earlier_alerts, MAX_EARLIER_ALERTS, "alerts"),
    ):
        assert (lst.total, len(lst.items), lst.truncated) == (cap + 1, cap, True), key
        assert seeded.over_cap_oldest[key] not in _ids(lst.items), key


def test_lists_exactly_at_the_cap_are_not_truncated(agent: Connection, seeded: Handmade) -> None:
    ctx = fetch_alert_context(agent, seeded.at_cap_alert)
    for lst, cap in (
        (ctx.deposits, MAX_DEPOSITS),
        (ctx.bets, MAX_BETS),
        (ctx.earlier_alerts, MAX_EARLIER_ALERTS),
    ):
        assert (lst.total, len(lst.items), lst.truncated) == (cap, cap, False)


# --- 7. unknown id ----------------------------------------------------------------------------


def test_unknown_alert_id(agent: Connection) -> None:
    with pytest.raises(AlertNotFound) as exc:
        fetch_alert_context(agent, uuid.uuid4())
    assert str(exc.value) == "alert not found"


# --- 8. timeout -------------------------------------------------------------------------------


def test_timeout_becomes_a_clean_error(
    agent: Connection, migrated_db: Engine, result: SimResult
) -> None:
    # The owner holds the strongest lock on deposits, so the agent's deposit query waits;
    # statement_timeout counts lock waits. 200 ms here; S1 already proved the role's own 5 s.
    agent.execute(text("SET statement_timeout = '200ms'"))
    agent.commit()
    with migrated_db.connect() as owner:
        owner.execute(text("LOCK TABLE deposits IN ACCESS EXCLUSIVE MODE"))
        with pytest.raises(ContextQueryTimeout) as exc:
            fetch_alert_context(agent, result.alerts[0].id)
        owner.rollback()
    err = exc.value
    assert str(err) == "query timed out"
    assert err.__cause__ is None and err.__suppress_context__ is True
    # The connection is usable again afterwards (the failed transaction was rolled back).
    agent.execute(text("SET statement_timeout = '5s'"))
    agent.commit()
    assert fetch_alert_context(agent, result.alerts[0].id).alert.id == result.alerts[0].id


# --- 9. one snapshot --------------------------------------------------------------------------


def test_the_transaction_is_one_read_only_utc_snapshot(agent: Connection) -> None:
    with agent.begin():
        start_snapshot(agent)
        shown = {
            name: agent.execute(text(f"SHOW {name}")).scalar_one()
            for name in ("transaction_isolation", "transaction_read_only", "TimeZone")
        }
    assert shown == {
        "transaction_isolation": "repeatable read",
        "transaction_read_only": "on",
        "TimeZone": "UTC",
    }
