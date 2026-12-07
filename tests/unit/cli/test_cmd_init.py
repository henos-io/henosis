from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from henosis.cli.main import app
from henosis.scaffold import EXAMPLES

runner = CliRunner()


def test_list_names_every_example() -> None:
    result = runner.invoke(app, ["init", "--list"])
    assert result.exit_code == 0, result.output
    for example in EXAMPLES:
        assert example.slug in result.output


def test_bare_init_lists_instead_of_scaffolding_somewhere_surprising() -> None:
    result = runner.invoke(app, ["init"])
    assert result.exit_code == 0, result.output
    assert "usage: henosis init" in result.output


def test_unknown_example_exits_nonzero_and_names_the_known_ones() -> None:
    result = runner.invoke(app, ["init", "no-such-example"])
    assert result.exit_code == 1
    assert "unknown example" in result.output
    assert "halcyon-basin" in result.output


def test_scaffolds_without_seeding(tmp_path: Path) -> None:
    project = tmp_path / "demo"
    result = runner.invoke(app, ["init", "halcyon-basin", str(project), "--no-seed"])

    assert result.exit_code == 0, result.output
    assert (project / "henosis.yaml").is_file()
    assert (project / "models" / "well.yaml").is_file()
    assert (project / "components" / "deferment_attribution.py").is_file()
    # --no-seed stops before compile/sync, which need the seeded sources, and
    # says how to finish by hand.
    assert not (project / "data").exists()
    assert "seed_demo.py" in result.output


def test_refuses_a_non_empty_destination_without_force(tmp_path: Path) -> None:
    project = tmp_path / "demo"
    project.mkdir()
    (project / "existing.txt").write_text("mine", encoding="utf-8")

    result = runner.invoke(app, ["init", "halcyon-basin", str(project), "--no-seed"])
    assert result.exit_code == 1
    assert "--force" in result.output
    assert not (project / "henosis.yaml").exists()
