from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from henosis.cli.main import app
from henosis.ontology.store import default_ontology_path

runner = CliRunner()


def test_compile_succeeds_and_creates_ontology_file(sample_project_dir: Path) -> None:
    result = runner.invoke(app, ["compile", "--project", str(sample_project_dir)])
    assert result.exit_code == 0, result.output
    assert default_ontology_path(sample_project_dir).is_file()


def test_compile_on_broken_project_exits_nonzero_and_writes_nothing(
    sample_project_dir: Path,
) -> None:
    well_yaml = sample_project_dir / "models" / "well.yaml"
    well_yaml.write_text(
        well_yaml.read_text(encoding="utf-8").replace("connection: test_db", "connection: typo_db"),
        encoding="utf-8",
    )

    result = runner.invoke(app, ["compile", "--project", str(sample_project_dir)])
    assert result.exit_code == 1
    assert not default_ontology_path(sample_project_dir).exists()
