"""Principle-I guard: the `rest` connector uses dlt's RESTClient CLIENT-ONLY.

dlt is an extract-and-**load** framework; its pipeline/destination path
*persists* data — exactly what henosis federation forbids (constitution
Principle I). This test fails the build if any module under
`src/henosis/connectors/` imports from dlt's pipeline/destination/load surface,
keeping dlt confined to `dlt.sources.helpers.rest_client`.

See specs/006-rest-connector-actions/plan.md § Complexity Tracking and
research.md D1.
"""

from __future__ import annotations

import ast
from pathlib import Path

_CONNECTORS_DIR = Path(__file__).resolve().parents[2] / "src" / "henosis" / "connectors"

# Any dlt import path starting with one of these is a Principle-I breach.
_FORBIDDEN_PREFIXES = ("dlt.pipeline", "dlt.destinations", "dlt.load", "dlt.common.destination")

# The only dlt surface the connector layer is allowed to touch.
_ALLOWED_PREFIX = "dlt.sources.helpers.rest_client"


def _dlt_imports(tree: ast.AST) -> list[str]:
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.append(node.module)
    return [n for n in names if n == "dlt" or n.startswith("dlt.")]


def test_connectors_never_import_dlt_pipeline_or_destination() -> None:
    offenders: list[str] = []
    for py in _CONNECTORS_DIR.rglob("*.py"):
        tree = ast.parse(py.read_text(), filename=str(py))
        for imported in _dlt_imports(tree):
            if any(imported.startswith(p) for p in _FORBIDDEN_PREFIXES):
                offenders.append(f"{py.name}: {imported}")
            elif imported != "dlt" and not imported.startswith(_ALLOWED_PREFIX):
                # A bare `import dlt` is tolerated (namespace only); any other
                # dlt submodule outside the rest_client slice is suspect.
                offenders.append(f"{py.name}: {imported} (outside {_ALLOWED_PREFIX})")

    assert not offenders, (
        "connectors/ may only import dlt.sources.helpers.rest_client (Principle I); "
        f"forbidden dlt imports found: {offenders}"
    )
