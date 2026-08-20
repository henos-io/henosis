"""`henosis init <example> <dir>` leaves a project that is seeded, compiled,
synced and servable. Runs the real seed scripts, so it belongs here rather
than in tests/unit/.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from henosis.cli.main import app
from henosis.engine.engine import HenosisEngine
from henosis.ontology.store import default_ontology_path
from henosis.scaffold import EXAMPLES

runner = CliRunner()


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda e: e.slug)
def test_init_produces_a_runnable_project(example, tmp_path: Path) -> None:
    project = tmp_path / example.slug

    result = runner.invoke(app, ["init", example.slug, str(project)])
    assert result.exit_code == 0, result.output

    assert any((project / "data").rglob("*")), "seed script produced no data"
    assert default_ontology_path(project).is_file()

    with HenosisEngine(project) as engine:
        types = engine.list_types()
        assert types, "compiled ontology exposes no entity types"
        # An abstract base (PhysicalAsset, …) binds no data source.
        concrete = [t for t in types if not t.abstract]
        assert concrete, "no concrete entity types to query"
        assert engine.list_entities(concrete[0].name, limit=1) is not None

    assert "next:" in result.output
