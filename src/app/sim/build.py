"""Top-level entry: seed + config -> all rows (incl. labels), in memory; then insert order.

The ONLY place a Random is created (D3):
- the generation stream, `random.Random(seed)`, passed to every generator function;
- the insert-order stream, `random.Random(f"{seed}:insert-order")`, created only after
  generation has finished and used only to shuffle copies of the rows. Generation never
  sees it, so the shuffle can't change the data, and the same seed gives the same order.
"""

import random
from dataclasses import dataclass

from app.schemas.create import (
    AccountCreate,
    AlertCreate,
    AlertLabelCreate,
    BetCreate,
    DepositCreate,
)
from app.sim.config import SimConfig
from app.sim.fixtures import build_calendar
from app.sim.labels import label_alerts
from app.sim.population import FixtureIndex, Population, build_ordinary
from app.sim.rules import evaluate_rules
from app.sim.stories import PlantedStory, plant_stories, story_counts


@dataclass
class SimResult:
    population: Population
    # In memory only: the source of alert_labels (S5); never given to the alert rules (D7).
    registry: list[PlantedStory]
    alerts: list[AlertCreate]
    labels: list[AlertLabelCreate]  # one per alert, same order as `alerts`


def generate(seed: int, cfg: SimConfig) -> SimResult:
    counts = story_counts(cfg)  # fail fast, before any work, if accounts is too small
    rng = random.Random(seed)
    fixtures = FixtureIndex(build_calendar(rng, cfg))
    population = build_ordinary(rng, cfg, fixtures, cfg.accounts - counts.planted)
    registry = plant_stories(rng, cfg, fixtures, population)
    # D7: the rules get deposits and bets only, never the registry.
    alerts = evaluate_rules(rng, population.deposits, population.bets)
    # Separate step, after the rules have finished (D7). Fixed time, never now() (D3).
    labels = label_alerts(alerts, registry, labelled_at=cfg.end)
    return SimResult(population, registry, alerts, labels)


@dataclass(frozen=True)
class InsertOrder:
    """The rows of each table in the order they are inserted (D7: planted accounts are
    generated last, so without a shuffle they would sit together at the end of the table)."""

    accounts: list[AccountCreate]
    deposits: list[DepositCreate]
    bets: list[BetCreate]
    alerts: list[AlertCreate]
    labels: list[AlertLabelCreate]


def insert_order(result: SimResult, seed: int) -> InsertOrder:
    """Shuffled copies of every table's rows; `result` itself is left untouched."""
    rng = random.Random(f"{seed}:insert-order")  # str seeds hash via SHA-512: stable

    def shuffled[T](rows: list[T]) -> list[T]:
        copy = list(rows)
        rng.shuffle(copy)
        return copy

    pop = result.population
    return InsertOrder(
        accounts=shuffled(pop.accounts),
        deposits=shuffled(pop.deposits),
        bets=shuffled(pop.bets),
        alerts=shuffled(result.alerts),
        labels=shuffled(result.labels),
    )
