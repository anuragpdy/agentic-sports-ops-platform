"""S5: the answer key. Alerts + registry -> one alert_labels row per alert.

This is the ONLY module that sees both the alerts and the registry. It runs after the
alert rules have finished, and the rules never import it (D7).

Rule (D7): an alert is `fraud` only if its account is in a fraud story (F1/F2) AND the
alert's trigger time lies inside the planted episode, both ends inclusive:
episode_start <= alert.created_at <= episode_end. Every other alert is `benign`, including
alerts on a fraud account's ordinary activity before or after its episode.

`scenario` is the account's story name ("ordinary" for unplanted accounts), whatever the
label, so M9 can split scores by story and look-alike.
"""

import uuid
from collections.abc import Iterable
from datetime import datetime
from typing import Literal, get_args

from app.schemas.create import AlertCreate, AlertLabelCreate
from app.sim.stories import PlantedStory

Scenario = Literal["F1", "L1", "F2", "L2", "ordinary"]
SCENARIOS: frozenset[str] = frozenset(get_args(Scenario))
FRAUD_STORIES: frozenset[str] = frozenset({"F1", "F2"})


def label_alerts(
    alerts: Iterable[AlertCreate],
    registry: Iterable[PlantedStory],
    labelled_at: datetime,
) -> list[AlertLabelCreate]:
    """One label per alert, in the alerts' order. `labelled_at` is a fixed time (D3)."""
    planted: dict[uuid.UUID, PlantedStory] = {}
    for entry in registry:
        if entry.account_id in planted:
            raise ValueError(f"account {entry.account_id} is in more than one planted story")
        planted[entry.account_id] = entry

    labels: list[AlertLabelCreate] = []
    for alert in alerts:
        if alert.created_at > labelled_at:
            raise ValueError(f"alert {alert.id} at {alert.created_at} is after {labelled_at}")
        story = planted.get(alert.account_id)
        scenario: Scenario = story.story if story else "ordinary"
        fraud = (
            story is not None
            and story.story in FRAUD_STORIES
            and story.episode_start <= alert.created_at <= story.episode_end
        )
        labels.append(
            AlertLabelCreate(
                alert_id=alert.id,
                label="fraud" if fraud else "benign",
                scenario=scenario,
                created_at=labelled_at,
            )
        )
    return labels
