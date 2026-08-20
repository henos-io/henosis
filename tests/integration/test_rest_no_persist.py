"""T012 [US1]: no REST rows persisted in ontology.duckdb, and no resolved token
in logs (SC-008, Principle I). Also confirms the bearer token is applied at call
time (SRC-4)."""

from __future__ import annotations

import logging
from pathlib import Path

import duckdb
from _rest_project import compile_dir, page_number_block, write_project
from _rest_server import rest_server

from henosis.engine.engine import HenosisEngine
from henosis.ontology import store

_TOKEN = "s3cr3t-bearer-value-xyz"


def test_rows_are_not_persisted_and_token_not_logged(
    tmp_path: Path, monkeypatch, caplog
) -> None:
    monkeypatch.setenv("API_TOKEN", _TOKEN)
    with rest_server(style="page_number", root="data") as (base_url, cfg):
        write_project(
            tmp_path,
            base_url,
            page_number_block(),
            auth="bearer",
            connection_extra={"token": "${API_TOKEN}"},
        )
        compile_dir(tmp_path)
        with caplog.at_level(logging.DEBUG):
            with HenosisEngine(tmp_path) as eng:
                result = eng.list_entities("Well", limit=100)

    assert result.total == 25
    # SRC-4: the bearer token reached the source as an Authorization header,
    # resolved from ${API_TOKEN} at call time.
    assert cfg.last_auth_header == f"Bearer {_TOKEN}"
    # SC-008: the resolved secret never appears in logs.
    assert _TOKEN not in caplog.text

    # Principle I: nothing was written to ontology.duckdb — reopening the file
    # shows only the compiled ontology (schema/routing), no well instance rows
    # and no leftover in-memory REST view.
    onto_path = store.default_ontology_path(tmp_path)
    con = duckdb.connect(str(onto_path), read_only=True)
    try:
        tables = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
        assert not any(t.startswith("rest_view") for t in tables)
        # entity_data_sources holds exactly the routing binding, not 25 rows.
        binding_count = con.execute(
            "SELECT count(*) FROM entity_data_sources WHERE entity_type_name = 'Well'"
        ).fetchone()[0]
        assert binding_count == 1
        # No persisted table anywhere holds the fetched well names.
        for t in tables:
            cols = {c[1] for c in con.execute(f'PRAGMA table_info("{t}")').fetchall()}
            if "name" in cols:
                names = {r[0] for r in con.execute(f'SELECT "name" FROM "{t}"').fetchall()}
                assert "Well 1" not in names
    finally:
        con.close()
