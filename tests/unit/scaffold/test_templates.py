"""Copying a template into a new project directory."""

from __future__ import annotations

from pathlib import Path

import pytest

from henosis.scaffold import by_slug, scaffold, template_files

HALCYON_BASIN = by_slug("halcyon-basin")
assert HALCYON_BASIN is not None


def test_scaffold_writes_every_template_file(tmp_path: Path) -> None:
    project = tmp_path / "demo"
    result = scaffold(HALCYON_BASIN, project)

    expected = template_files(HALCYON_BASIN)
    for relative in expected:
        assert (project / relative).is_file()
    assert set(result.files) == set(expected) | {Path(".gitignore")}
    assert (project / "models").is_dir(), "nested directories are recreated"


def test_scaffold_writes_a_gitignore_for_the_generated_artifacts(tmp_path: Path) -> None:
    project = tmp_path / "demo"
    scaffold(HALCYON_BASIN, project)

    ignored = (project / ".gitignore").read_text(encoding="utf-8")
    assert "data/" in ignored
    assert ".henosis/" in ignored
    assert "components/*.parquet" in ignored


def test_scaffold_refuses_a_non_empty_directory(tmp_path: Path) -> None:
    project = tmp_path / "demo"
    project.mkdir()
    (project / "my_work.yaml").write_text("keep me", encoding="utf-8")

    with pytest.raises(FileExistsError):
        scaffold(HALCYON_BASIN, project)
    assert (project / "my_work.yaml").read_text(encoding="utf-8") == "keep me"


def test_force_scaffolds_into_a_non_empty_directory(tmp_path: Path) -> None:
    project = tmp_path / "demo"
    project.mkdir()
    (project / "my_work.yaml").write_text("keep me", encoding="utf-8")

    scaffold(HALCYON_BASIN, project, force=True)
    assert (project / "henosis.yaml").is_file()
    assert (project / "my_work.yaml").is_file(), "force overwrites nothing it didn't write"


def test_scaffold_rejects_a_path_that_is_a_file(tmp_path: Path) -> None:
    target = tmp_path / "not-a-dir"
    target.write_text("", encoding="utf-8")

    with pytest.raises(NotADirectoryError):
        scaffold(HALCYON_BASIN, target)
