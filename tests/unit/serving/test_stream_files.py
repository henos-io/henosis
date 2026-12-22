import json
import os
from pathlib import Path

import duckdb

from henosis.engine.engine import FileWatch
from henosis.serving.api.routes.stream import _FileWatcher


def _write(path: Path, rows: list[tuple[str, float]]) -> None:
    values = ", ".join(f"(TIMESTAMP '{t}', {v})" for t, v in rows)
    duckdb.sql(f"COPY (SELECT * FROM (VALUES {values}) AS t(ts, v)) TO '{path}' (FORMAT parquet)")


def _events(lines: list[str]) -> list[dict]:
    return [json.loads(x.removeprefix("data: ")) for x in lines]


def test_file_watcher_sends_newest_then_only_new_rows(tmp_path: Path) -> None:
    path = tmp_path / "price.parquet"
    _write(path, [("2026-12-19 00:00:00", 10.0), ("2026-12-19 00:05:00", 12.0)])
    w = _FileWatcher([FileWatch("price", "float", "ts", "v", {str(path): "region:SA1"})])

    first = _events(w.scan())
    assert [(e["id"], e["at"], e["value"]) for e in first] == [
        ("region:SA1", "2026-12-19T00:05:00", 12.0)
    ]
    assert w.scan() == []  # unchanged file: nothing read

    _write(
        path,
        [
            ("2026-12-19 00:00:00", 10.0),
            ("2026-12-19 00:05:00", 12.0),
            ("2026-12-19 00:10:00", 9.5),
        ],
    )
    st = os.stat(path)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    assert [(e["at"], e["value"]) for e in _events(w.scan())] == [("2026-12-19T00:10:00", 9.5)]


def test_file_watcher_skips_missing_files(tmp_path: Path) -> None:
    w = _FileWatcher([FileWatch("price", "float", "ts", "v", {str(tmp_path / "no.parquet"): "x"})])
    assert w.scan() == []
