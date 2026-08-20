"""Shared pytest fixtures.

The sample_project fixture's sqlite file is never checked in (binary,
poor for review/diff) — this builds it fresh at test time via plain
CREATE TABLE/INSERT statements against a tmp_path copy of the fixture tree.
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _build_sample_project_db(db_path: Path) -> None:
    con = sqlite3.connect(db_path)
    con.executescript(
        """
        CREATE TABLE wells (
            id INTEGER PRIMARY KEY,
            name TEXT,
            total_depth_ft REAL,
            field_id INTEGER
        );
        INSERT INTO wells (id, name, total_depth_ft, field_id) VALUES
            (1, 'Test Well 1', 1000.0, 1),
            (2, 'Test Well 2', 2500.5, 2);

        CREATE TABLE maintenance_events (
            id INTEGER PRIMARY KEY,
            occurred_at TEXT,
            description TEXT,
            well_id INTEGER
        );
        INSERT INTO maintenance_events (id, occurred_at, description, well_id) VALUES
            (1, '2024-01-01T00:00:00', 'Routine inspection', 1);
        """
    )
    con.commit()
    con.close()


@pytest.fixture
def sample_project_dir(tmp_path: Path) -> Path:
    """Copies tests/fixtures/sample_project into tmp_path and builds its
    sqlite fixture data alongside it, so tests never mutate the checked-in
    fixture tree or depend on a pre-generated binary artifact.
    """
    dest = tmp_path / "sample_project"
    shutil.copytree(FIXTURES_DIR / "sample_project", dest)
    _build_sample_project_db(dest / "test_data.db")
    return dest
