"""The REST API contract as a machine-readable OpenAPI document.

henosis publishes this document so out-of-repo clients can generate typed
bindings against a fixed contract instead of hand-copying response shapes.
The Canvas UI lives in a *separate repository* and pins a copy of
``contracts/openapi.json`` to generate its wire types; a unit test
(``tests/unit/serving/api/test_openapi_contract.py``) asserts the committed
copy matches what the live route table produces, so the published contract
can never silently drift from the code.

Regenerate the committed copy after any route/request-schema change::

    python -m henosis.serving.api.contract --write

Scope today: the *request* surface (paths, path/query params, request bodies,
status codes) is fully described. Route handlers still return ``dict[str, Any]``,
so response bodies are unconstrained in the schema — typing them route by route
with Pydantic ``response_model``s enriches this contract in place, and the
Canvas typegen picks the new shapes up on its next contract sync.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

# cwd-relative: the writer and CI gate both run from the engine repo root. Not on
# the installable package's runtime path — nothing imports it at serve time.
DEFAULT_CONTRACT = Path("contracts/openapi.json")


def generate_openapi() -> dict[str, Any]:
    """Build the REST OpenAPI document from the live route table.

    Constructs the app without MCP — the MCP transport is JSON-RPC, not part
    of the REST contract — and without opening a project: ``.openapi()`` reads
    the static route table only, it never runs the lifespan or touches an
    engine/ontology, so no compiled project is required to emit the contract.
    """
    from henosis.serving.api.app import create_app

    app = create_app(Path("."), with_mcp=False)
    return app.openapi()


def serialize(schema: dict[str, Any]) -> str:
    """Deterministic JSON so the committed contract diffs cleanly on drift."""
    return json.dumps(schema, indent=2, sort_keys=True) + "\n"


if __name__ == "__main__":
    import sys

    text = serialize(generate_openapi())
    if "--write" in sys.argv:
        DEFAULT_CONTRACT.parent.mkdir(parents=True, exist_ok=True)
        DEFAULT_CONTRACT.write_text(text, encoding="utf-8")
        print(f"wrote {DEFAULT_CONTRACT}")
    else:
        sys.stdout.write(text)
