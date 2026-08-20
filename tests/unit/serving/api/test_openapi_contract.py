"""The committed REST contract must match what the live route table produces.

The Canvas UI (a separate repository) pins a copy of ``contracts/openapi.json``
to generate its wire types, so a silent drift here ships a broken client. This
gate keeps the published contract honest: regenerate with
``python -m henosis.serving.api.contract --write`` whenever a route or its
request schema changes.
"""

from __future__ import annotations

from pathlib import Path

from henosis.serving.api.contract import generate_openapi, serialize

# repo root: tests/unit/serving/api/ -> parents[4]
CONTRACT = Path(__file__).resolve().parents[4] / "contracts" / "openapi.json"

_REGEN = "regenerate with `python -m henosis.serving.api.contract --write`"


def test_committed_contract_exists() -> None:
    assert CONTRACT.exists(), f"missing {CONTRACT} — {_REGEN}"


def test_committed_contract_is_current() -> None:
    assert CONTRACT.read_text(encoding="utf-8") == serialize(generate_openapi()), (
        f"{CONTRACT} is stale — {_REGEN}"
    )
