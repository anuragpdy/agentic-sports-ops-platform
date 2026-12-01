"""S5: the answer key (alert_labels) and the D7 leakage checks that need it.

Statistical tolerances are computed here from a formula and the sample size, never typed
in as a number, so changing the run size keeps them honest. alpha is the chance that a
generator with NO leak still fails the check on a given seed; it is set low (1 in 1,000)
because a failure should mean "look at the generator", not "re-roll the seed".
"""

import bisect
import math
import uuid
from collections import Counter
from datetime import datetime, timedelta
from typing import get_args

import pytest

from app.schemas.create import AlertCreate, AlertLabelCreate
from app.sim.build import SimResult, generate
from app.sim.config import START, SimConfig
from app.sim.labels import SCENARIOS, label_alerts
from app.sim.stories import PlantedStory, Story
from tests.rows import T0

# The default run: 5,000 accounts -> 100 per fraud story, 150 per look-alike, 4,500
# ordinary (~1.5 s). Large enough for the status test to catch "fraud never suspended".
CFG = SimConfig()
FRAUD: tuple[Story, ...] = ("F1", "F2")
ALPHA = 0.001


@pytest.fixture(scope="module")
def result() -> SimResult:
    return generate(42, CFG)


def _stories(result: SimResult) -> dict[uuid.UUID, PlantedStory]:
    return {s.account_id: s for s in result.registry}


# --- one label per alert -----------------------------------------------------------------


def test_every_alert_has_exactly_one_label(result: SimResult) -> None:
    alert_ids = [a.id for a in result.alerts]
    label_ids = [label.alert_id for label in result.labels]

    assert result.alerts
    assert len(set(label_ids)) == len(label_ids)
    assert label_ids == alert_ids


def test_every_label_goes_through_alertlabelcreate(result: SimResult) -> None:
    assert all(type(label) is AlertLabelCreate for label in result.labels)


def test_both_labels_occur(result: SimResult) -> None:
    assert {label.label for label in result.labels} == {"fraud", "benign"}


def test_every_story_and_ordinary_has_labelled_alerts(result: SimResult) -> None:
    assert {label.scenario for label in result.labels} == SCENARIOS


def test_scenario_values_cover_every_story_name() -> None:
    # If a story is added to stories.Story, the labels must be able to name it.
    assert set(get_args(Story)) | {"ordinary"} == SCENARIOS


def test_scenario_is_the_accounts_story_whatever_the_label(result: SimResult) -> None:
    stories = _stories(result)
    for alert, label in zip(result.alerts, result.labels, strict=True):
        story = stories.get(alert.account_id)
        assert label.scenario == (story.story if story else "ordinary")


# --- the D7 rule: fraud story AND trigger time inside the episode ------------------------


def test_fraud_exactly_when_a_fraud_accounts_alert_is_inside_its_episode(
    result: SimResult,
) -> None:
    stories = _stories(result)
    for alert, label in zip(result.alerts, result.labels, strict=True):
        s = stories.get(alert.account_id)
        inside = s is not None and s.episode_start <= alert.created_at <= s.episode_end
        expected = "fraud" if s is not None and s.story in FRAUD and inside else "benign"
        assert label.label == expected, (alert, s)


def test_lookalike_and_ordinary_alerts_are_always_benign(result: SimResult) -> None:
    benign_only = {"L1", "L2", "ordinary"}
    assert all(lb.label == "benign" for lb in result.labels if lb.scenario in benign_only)


def test_fraud_accounts_also_raise_benign_alerts_outside_their_episode(result: SimResult) -> None:
    # Positive control for the "inside the episode" half of the rule: these alerts exist,
    # so the rule is tested on real data, not only on hand-made rows.
    outside = Counter(
        lb.scenario for lb in result.labels if lb.scenario in FRAUD and lb.label == "benign"
    )

    assert outside["F1"] > 0 and outside["F2"] > 0, outside


def test_labelled_at_is_never_before_any_alert(result: SimResult) -> None:
    latest_alert = max(a.created_at for a in result.alerts)

    assert {label.created_at for label in result.labels} == {CFG.end}
    assert latest_alert <= CFG.end


def test_same_seed_gives_identical_labels(result: SimResult) -> None:
    again = generate(42, CFG)

    assert [lb.model_dump() for lb in again.labels] == [lb.model_dump() for lb in result.labels]


def test_different_seed_gives_different_labels(result: SimResult) -> None:
    other = generate(43, CFG)

    assert [lb.model_dump() for lb in other.labels] != [lb.model_dump() for lb in result.labels]


# --- label_alerts on hand-made rows: both ends of the episode are inclusive --------------

ACCOUNT = uuid.UUID(int=1, version=4)
EP_START, EP_END = T0, T0 + timedelta(hours=2)
SECOND = timedelta(seconds=1)


def _alert(n: int, when: datetime, account: uuid.UUID = ACCOUNT) -> AlertCreate:
    return AlertCreate(
        id=uuid.UUID(int=100 + n, version=4),
        account_id=account,
        case_id=None,
        rule="large_stake",
        severity="medium",
        details={"stake_minor": 500_00},
        created_at=when,
    )


def _planted(story: Story, account: uuid.UUID = ACCOUNT) -> PlantedStory:
    return PlantedStory(account, story, EP_START, EP_END, frozenset())


@pytest.mark.parametrize("story", FRAUD)
def test_episode_bounds_are_inclusive(story: Story) -> None:
    times = [EP_START - SECOND, EP_START, EP_START + timedelta(hours=1), EP_END, EP_END + SECOND]
    alerts = [_alert(i, t) for i, t in enumerate(times)]

    labels = label_alerts(alerts, [_planted(story)], labelled_at=EP_END + timedelta(days=1))

    assert [lb.label for lb in labels] == ["benign", "fraud", "fraud", "fraud", "benign"]
    assert {lb.scenario for lb in labels} == {story}


@pytest.mark.parametrize("story", ["L1", "L2"])
def test_a_lookalike_alert_inside_its_episode_is_benign(story: Story) -> None:
    labels = label_alerts([_alert(0, EP_START)], [_planted(story)], labelled_at=EP_END)

    assert (labels[0].label, labels[0].scenario) == ("benign", story)


def test_an_unplanted_account_is_ordinary_and_benign() -> None:
    other = uuid.UUID(int=2, version=4)
    labels = label_alerts([_alert(0, EP_START, other)], [_planted("F1")], labelled_at=EP_END)

    assert (labels[0].label, labels[0].scenario) == ("benign", "ordinary")


def test_an_alert_after_labelled_at_is_refused() -> None:
    with pytest.raises(ValueError, match="is after"):
        label_alerts([_alert(0, EP_END + SECOND)], [_planted("F1")], labelled_at=EP_END)


def test_an_account_in_two_stories_is_refused() -> None:
    with pytest.raises(ValueError, match="more than one planted story"):
        label_alerts([], [_planted("F1"), _planted("L1")], labelled_at=EP_END)


# --- D7 leakage: no clustering by created_at or id; status independent of the label -------


def _ks_c(alpha: float) -> float:
    """Asymptotic Kolmogorov-Smirnov constant c(alpha) = sqrt(-ln(alpha/2) / 2)."""
    return math.sqrt(-math.log(alpha / 2) / 2)


def _ks_critical(n: int, alpha: float) -> float:
    """One-sample KS critical D: c(alpha) / sqrt(n).

    Ranks are drawn without replacement from a finite population, which makes the true
    spread slightly smaller, so this bound is a little conservative (less likely to fail).
    """
    return _ks_c(alpha) / math.sqrt(n)


def _ks_statistic(u: list[float]) -> float:
    """Largest gap between the empirical CDF of `u` (values in (0, 1)) and Uniform(0, 1)."""
    u = sorted(u)
    n = len(u)
    return max(max((i + 1) / n - x, x - i / n) for i, x in enumerate(u))


def _ks_two_sample(a: list[datetime], b: list[datetime]) -> float:
    """Largest gap between the two empirical CDFs."""
    xa, xb = sorted(a), sorted(b)
    return max(
        abs(bisect.bisect_right(xa, x) / len(xa) - bisect.bisect_right(xb, x) / len(xb))
        for x in xa + xb
    )


def _ks_two_sample_critical(n: int, m: int, alpha: float) -> float:
    """Two-sample KS critical D: c(alpha) * sqrt((n + m) / (n * m))."""
    return _ks_c(alpha) * math.sqrt((n + m) / (n * m))


@pytest.mark.parametrize("story", FRAUD)
def test_fraud_accounts_are_spread_evenly_by_id(result: SimResult, story: Story) -> None:
    """Sort ALL accounts by id; a fraud story's positions should look uniform.

    Statistic: KS distance between the story's normalized ranks (rank + 0.5) / N and
    Uniform(0, 1). Catches both a shift (all first / all last) and a block in the middle.
    """
    planted = {s.account_id for s in result.registry if s.story == story}
    ordered = sorted(result.population.accounts, key=lambda a: a.id)
    n_all = len(ordered)
    u = [(i + 0.5) / n_all for i, a in enumerate(ordered) if a.id in planted]

    d, d_max = _ks_statistic(u), _ks_critical(len(u), ALPHA)
    assert d <= d_max, f"{story} by id: KS D={d:.3f} > {d_max:.3f} (n={len(u)}, N={n_all})"


def _signups(result: SimResult, group: str) -> list[datetime]:
    """created_at of the accounts in a comparison group."""
    planted = {s.account_id: s for s in result.registry}
    created = {a.id: a.created_at for a in result.population.accounts}
    ordinary = [t for i, t in created.items() if i not in planted]
    match group:
        case "F1" | "F2" | "L2":
            return [created[s.account_id] for s in result.registry if s.story == group]
        case "L1 new":  # the L1 customers that borrowed signal N
            return [
                created[s.account_id]
                for s in result.registry
                if s.story == "L1" and "new_account" in s.signals
            ]
        case "ordinary in window":
            return [t for t in ordinary if t >= START]
        case "ordinary old enough to wake up":
            return [t for t in ordinary if t < latest_wake_signup(CFG)]
    raise ValueError(group)


def latest_wake_signup(cfg: SimConfig) -> datetime:
    """The latest signup an F2/L2 account can have (from stories.plant_wake): the episode
    starts before START + (days - 3) d + 12 h, the silence lasts at least wake_gap_days[0],
    and the account exists wake_min_history_days before the silence."""
    latest_start = START + timedelta(days=cfg.days - 3, hours=12)
    gap = timedelta(days=cfg.wake_gap_days[0] + cfg.wake_min_history_days)
    return latest_start - gap


def test_no_wake_up_account_signs_up_after_the_computed_cutoff(result: SimResult) -> None:
    # Keeps latest_wake_signup in step with the generator it mirrors.
    cutoff = latest_wake_signup(CFG)
    wake = [s.account_id for s in result.registry if s.story in ("F2", "L2")]
    created = {a.id: a.created_at for a in result.population.accounts}

    assert all(created[i] < cutoff for i in wake)


@pytest.mark.parametrize(
    ("story", "other"),
    [
        # N ("new account") is an allowed signal, so F1 is compared with accounts that are
        # also new: the L1s that borrowed N, and ordinary customers who signed up in the window.
        ("F1", "L1 new"),
        ("F1", "ordinary in window"),
        # W ("wake-up") needs history and a silence before the episode, so F2 can't sign up
        # late; it is compared with its look-alike and with ordinary customers who could wake.
        ("F2", "L2"),
        ("F2", "ordinary old enough to wake up"),
    ],
)
def test_fraud_signups_look_like_the_comparison_group(
    result: SimResult, story: Story, other: str
) -> None:
    """Two-sample KS on created_at, alpha = 0.001:
    D <= c(alpha) * sqrt((n + m) / (n * m)),  c(alpha) = sqrt(-ln(alpha/2) / 2).

    Power limit: F1 vs "L1 new" has only m = 30 at the default size (the L1s that borrowed
    N are a fifth of 150), so its limit is ~0.41: it catches F1 signups clustered on a
    date, not a modest shift. The other comparisons have m >= 150 (limit ~0.20-0.25).
    """
    a, b = _signups(result, story), _signups(result, other)

    d, d_max = _ks_two_sample(a, b), _ks_two_sample_critical(len(a), len(b), ALPHA)
    assert d <= d_max, (
        f"{story} vs {other} by created_at: KS D={d:.3f} > {d_max:.3f} (n={len(a)}, m={len(b)})"
    )


def _binomial_bounds(n: int, p: float, alpha: float) -> tuple[int, int]:
    """Exact two-sided acceptance range [lo, hi] for K ~ Binomial(n, p):
    P(K < lo) <= alpha/2 and P(K > hi) <= alpha/2."""
    pmf = [math.comb(n, k) * p**k * (1 - p) ** (n - k) for k in range(n + 1)]
    lo, below = 0, 0.0
    while below + pmf[lo] <= alpha / 2:
        below += pmf[lo]
        lo += 1
    hi, above = n, 0.0
    while above + pmf[hi] <= alpha / 2:
        above += pmf[hi]
        hi -= 1
    return lo, hi


def test_account_status_does_not_depend_on_the_label(result: SimResult) -> None:
    """Non-active (suspended or closed) fraud accounts ~ Binomial(n, configured share).

    F1 and F2 pooled (n = 200 at the default size), so the range is two-sided: it catches
    fraud accounts that are mostly suspended AND fraud accounts that are never suspended.
    """
    planted = {s.account_id for s in result.registry if s.story in FRAUD}
    statuses = [a.status for a in result.population.accounts if a.id in planted]
    weights = CFG.status_weights
    p = 1 - weights["active"] / sum(weights.values())
    k = sum(status != "active" for status in statuses)

    lo, hi = _binomial_bounds(len(statuses), p, ALPHA)
    assert lo <= k <= hi, f"F1+F2: {k}/{len(statuses)} non-active, allowed [{lo}, {hi}]"
