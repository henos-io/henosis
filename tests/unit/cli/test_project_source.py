from __future__ import annotations

from pathlib import Path

import pytest
import typer

from henosis.cli import project_source


def test_existing_project_is_used(tmp_path: Path) -> None:
    (tmp_path / "henosis.yaml").write_text("name: x\n")
    assert project_source.resolve_project(tmp_path, None, "serve") == tmp_path


def test_missing_project_exits_with_next_steps(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(typer.Exit) as exc:
        project_source.resolve_project(tmp_path, None, "canvas")
    assert exc.value.exit_code == 1
    err = capsys.readouterr().err
    assert "no henosis project" in err
    assert "henosis canvas --example halcyon-basin" in err


def test_project_and_example_together_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(typer.BadParameter, match="not both"):
        project_source.resolve_project(tmp_path, "halcyon-basin", "serve")


def test_unknown_example_is_rejected(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HENOSIS_HOME", str(tmp_path))
    with pytest.raises(typer.BadParameter, match="known examples"):
        project_source.resolve_project(Path("."), "nope", "serve")


def test_built_example_is_reused_without_building(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HENOSIS_HOME", str(tmp_path))
    built = tmp_path / "examples" / "halcyon-basin"
    built.mkdir(parents=True)
    (built / "henosis.yaml").write_text("name: x\n")
    monkeypatch.setattr(project_source.subprocess, "Popen", lambda *a, **k: pytest.fail("rebuilt"))
    assert project_source.resolve_project(Path("."), "halcyon-basin", "serve") == built


def test_examples_home_defaults_to_user_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HENOSIS_HOME", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", "/tmp/cache")
    assert project_source.examples_home() == Path("/tmp/cache/henosis/examples")
