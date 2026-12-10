from __future__ import annotations

from pathlib import Path

import pytest

from henosis.engine.engine import HenosisEngine
from henosis.serving.mcp import agent


@pytest.fixture
def engine(project_dir: Path):
    with HenosisEngine(project_dir) as eng:
        yield eng


def test_observations_latest_resolves_names_and_is_null_without_data(
    engine: HenosisEngine,
) -> None:
    out = agent.observations(engine, ["Well A", "well:2"], "water_cut")
    assert [(r["id"], r["value"]) for r in out["items"]] == [("well:1", None), ("well:2", None)]


@pytest.mark.parametrize(("window", "days"), [("30d", 30), ("2w", 14), ("1y", 365)])
def test_window_accepts_days_weeks_and_years(window: str, days: int) -> None:
    frm, to = agent._window(window, None, None)
    assert round((to - frm).total_seconds() / 86400) == days


@pytest.mark.parametrize("window", ["all", None, ""])
def test_window_all_spans_everything(window: str | None) -> None:
    assert agent._window(window, None, None) == agent._ALL_TIME


def test_find_compact_rows_and_counts(engine: HenosisEngine) -> None:
    rows = agent.find(engine, "entity.type == 'Well'")
    assert {r["name"] for r in rows["items"]} == {"Well A", "Well B"}
    assert set(rows["items"][0]) == {"id", "type", "name"}
    assert agent.find(engine, "entity.type == 'Well'", count_only=True)["count"] == 2


def test_bad_window_is_a_structured_error(engine: HenosisEngine) -> None:
    out = agent.observations(engine, ["Well A"], "tubing_pressure", mode="series", window="soon")
    assert out["error"] == "SelectionError"


def test_find_names_resolve_within_the_given_types(engine: HenosisEngine) -> None:
    # "Well A" exists only as a Well; asking for it among Fields finds nothing.
    assert agent.find(engine, names=["Well A"], types=["Well"])["items"][0]["id"] == "well:1"
    assert agent.find(engine, names=["Well A"], types=["Field"])["error"] == "EntityNotFound"
