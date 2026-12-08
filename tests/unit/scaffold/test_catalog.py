"""Catalogue invariants — break one and the wheel ships a project that
cannot compile."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

from henosis.scaffold import EXAMPLES, Example, by_slug, template_files, template_root

CATALOG_SOURCE = Path(__file__).resolve().parents[3] / "src/henosis/scaffold/catalog.py"


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda e: e.slug)
def test_every_include_pattern_matches_at_least_one_file(example: Example) -> None:
    root = template_root(example)
    unmatched = [pattern for pattern in example.include if not list(root.glob(pattern))]
    assert not unmatched, f"{example.slug}: patterns matched nothing: {unmatched}"


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda e: e.slug)
def test_template_is_a_complete_project(example: Example) -> None:
    files = template_files(example)
    assert Path("henosis.yaml") in files
    assert any(f.parent.name == "models" for f in files), "no model files in the template"
    if example.seed_script is not None:
        assert Path(example.seed_script) in files, "seed script declared but not included"
    for doc in example.docs:
        assert Path(doc) in files, f"doc {doc} pointed at but not included"


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda e: e.slug)
def test_template_carries_no_generated_artifacts(example: Example) -> None:
    """Templates are source only; everything else is regenerated."""
    for relative in template_files(example):
        assert relative.parts[0] != "data", f"{relative} is generated data"
        assert relative.suffix != ".parquet", f"{relative} is a component-owned store"
        assert "__pycache__" not in relative.parts
        assert relative.parts[0] != ".henosis"


def test_slugs_are_unique_and_hyphenated() -> None:
    slugs = [e.slug for e in EXAMPLES]
    assert len(slugs) == len(set(slugs))
    assert all("_" not in slug for slug in slugs)


def test_by_slug_accepts_the_directory_form() -> None:
    assert by_slug("oil-gas") is by_slug("oil_gas")
    assert by_slug("OIL-GAS") is by_slug("oil-gas")
    assert by_slug("nope") is None


def test_catalog_module_imports_only_the_stdlib() -> None:
    """hatch_build.py loads it in a bare build env — a third-party import
    here breaks every wheel build."""
    tree = ast.parse(CATALOG_SOURCE.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            imported.add(node.module.split(".")[0])

    non_stdlib = imported - sys.stdlib_module_names - {"__future__"}
    assert not non_stdlib, f"catalog.py must stay stdlib-only, but imports {non_stdlib}"


def test_by_slug_accepts_a_former_slug() -> None:
    example = by_slug("cooper-basin")
    assert example is not None and example.slug == "oil-gas"
    example = by_slug("halcyon-basin")
    assert example is not None and example.slug == "oil-gas"
