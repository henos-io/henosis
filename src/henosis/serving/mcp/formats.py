"""Generic ``json | tsv | md`` serializer for the engine's homogeneous-list
tool results.

The point is token economy: a list of N entities in JSON repeats every field
name N times; the same rows as TSV or a Markdown table name the columns once.
The serializer is GENERIC over result *shape* — it finds the single row-list in
a result dict and flattens each row to dotted columns. It never branches on an
EntityType or field name: the only classification is structural ("is this a
homogeneous list of rows?"), which is henosis-specific but domain-agnostic.

Applicability is decided by shape, so an inapplicable result (a single entity,
or a nested/graph result with more than one list — `get_entity`, `traverse`,
`network_graph`) transparently falls back to JSON with a ``format_note``.
Passing no format at all leaves the result byte-identical.
"""

from __future__ import annotations

import csv
import io
import json
from typing import Any

_JSON = "json"
_TSV = "tsv"
_MD = "md"
FORMATS = (_JSON, _TSV, _MD)


def apply_format(result: Any, fmt: str) -> Any:
    """Return ``result`` re-serialized as ``fmt``. ``json`` (or anything not a
    row-shaped dict) returns the input unchanged / falls back with a note."""
    if fmt == _JSON or not isinstance(result, dict):
        return result
    if "error" in result:  # structured error dicts pass through untouched
        return result
    extracted = _extract_rows(result)
    if extracted is None:
        return _fallback(result, fmt)
    list_key, rows = extracted
    columns = _columns(rows)
    flattened = [_flatten(r) for r in rows]
    body = _to_tsv(columns, flattened) if fmt == _TSV else _to_md(columns, flattened)
    scalars = {k: v for k, v in result.items() if k != list_key}
    return {**scalars, "format": fmt, "row_key": list_key, "columns": columns, "rows": body}


# --- shape classification ----------------------------------------------------


def _extract_rows(result: dict[str, Any]) -> tuple[str, list[dict[str, Any]]] | None:
    """A result is row-shaped iff it has EXACTLY ONE key whose value is a list.
    Returns (key, rows) or None. Two lists (nodes+edges) or zero lists are not
    row-shaped and fall back to JSON."""
    list_keys = [k for k, v in result.items() if isinstance(v, list)]
    if len(list_keys) != 1:
        return None
    key = list_keys[0]
    rows = result[key]
    # An empty list is still a (0-row) table; a list of non-dict scalars is
    # wrapped into a single "value" column.
    if rows and not all(isinstance(r, dict) for r in rows):
        rows = [{"value": r} for r in rows]
    return key, rows


# --- flattening --------------------------------------------------------------


def _flatten(row: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in row.items():
        col = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_flatten(v, prefix=f"{col}."))
        elif isinstance(v, (list, tuple)):
            out[col] = json.dumps(v, default=str, separators=(",", ":"))
        else:
            out[col] = v
    return out


def _columns(rows: list[dict[str, Any]]) -> list[str]:
    """Union of every row's flattened keys, in first-seen order (stable)."""
    seen: dict[str, None] = {}
    for r in rows:
        for k in _flatten(r):
            seen.setdefault(k, None)
    return list(seen)


# Decimal places kept for float cells in the compact (tsv/md) formats, which
# trim a long float tail (82.45678913… → 82.4568). The json path is byte-exact
# and never passes through _cell.
_COMPACT_DECIMALS = 4


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return _round_float(value)
    return str(value)


def _round_float(x: float) -> str:
    """Trim a float to `_COMPACT_DECIMALS` places for a compact cell, dropping a
    trailing `.0` and trailing zeros, and passing NaN/inf through as-is."""
    if x != x or x in (float("inf"), float("-inf")):
        return str(x)
    r = round(x, _COMPACT_DECIMALS)
    if r == int(r):
        return str(int(r))
    return f"{r:.{_COMPACT_DECIMALS}f}".rstrip("0").rstrip(".")


# --- writers -----------------------------------------------------------------


def _to_tsv(columns: list[str], rows: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, dialect="excel-tab", lineterminator="\n")
    writer.writerow(columns)
    for r in rows:
        writer.writerow([_cell(r.get(c)) for c in columns])
    return buf.getvalue().rstrip("\n")


def _to_md(columns: list[str], rows: list[dict[str, Any]]) -> str:
    # Unpadded: no per-column width alignment — just single spaces.
    def line(cells: list[str]) -> str:
        return "| " + " | ".join(cells) + " |"

    out = [line(columns), line(["---"] * len(columns))]
    for r in rows:
        out.append(line([_md_escape(_cell(r.get(c))) for c in columns]))
    return "\n".join(out)


def _md_escape(text: str) -> str:
    # A literal pipe would break the column split; escape it. Newlines become
    # spaces so a cell stays on one row.
    return text.replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ")


def _fallback(result: dict[str, Any], fmt: str) -> dict[str, Any]:
    return {
        **result,
        "format_note": (
            f"format={fmt} applies only to homogeneous-list results; this result "
            "is nested/graph/single-valued, so JSON is returned unchanged."
        ),
    }
