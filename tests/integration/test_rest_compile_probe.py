"""T011 [US1]: `henosis compile` (validate) catches an unreachable endpoint and
a mapped field the response never returns (SC-005)."""

from __future__ import annotations

from pathlib import Path

import pytest
from _rest_project import compile_dir, page_number_block, validate, write_project
from _rest_server import rest_server


def test_unreachable_endpoint_surfaces_a_probe_diagnostic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # One attempt: dlt's retry backoff would spend ~15 s on a port meant to be down.
    monkeypatch.setenv("RUNTIME__REQUEST_MAX_ATTEMPTS", "1")
    # Point at a port with nothing listening — reachability fails.
    write_project(tmp_path, "http://127.0.0.1:9", page_number_block())
    result = validate(tmp_path)
    rest_issues = [i for i in result.issues if "rest source probe" in i.message]
    assert rest_issues, "expected an unreachable-endpoint probe diagnostic"
    # Network flakiness is a warning (best-effort tier), not a hard compile error.
    assert rest_issues[0].severity == "warning"


def test_missing_mapped_field_is_a_compile_error(tmp_path: Path) -> None:
    # The API omits `status`, but the binding maps identity.status -> status.
    with rest_server(style="page_number", root="data", drop_fields=("status",)) as (base_url, _c):
        write_project(tmp_path, base_url, page_number_block())
        result = validate(tmp_path)

    errors = [i for i in result.errors if "missing mapped field" in i.message]
    assert errors, [f"{i.severity} {i.message}" for i in result.issues]
    assert not result.ok  # a real config bug blocks compilation


def test_reachable_with_all_fields_present_validates_clean(tmp_path: Path) -> None:
    with rest_server(style="page_number", root="data") as (base_url, _c):
        write_project(tmp_path, base_url, page_number_block())
        compile_dir(tmp_path)  # asserts result.ok internally
