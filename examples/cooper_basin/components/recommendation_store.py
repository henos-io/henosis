"""Recommendation store: where an agent's recommendation reports land.

The `save_recommendation` action binds this component. An agent (over MCP's
`perform_action`) raises a recommendation on a subject (a well, pipeline,
compressor, defect or field) with a title, a short summary, a priority, the
action it proposes, and a self-contained HTML report. The component writes a
row to a store it owns (`recommendations.parquet`) and the report to
`recommendations/<id>.html` beside it. The Recommendation type federates both
back in, so recommendations are ordinary queryable records.

`review_recommendation` (subject: a Recommendation) records a person's decision
(accepted or dismissed) on the same store. henosis stores nothing itself; in
production these actions would route to wherever recommendations are kept.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime

from henosis.components import ComponentContext, ComponentResult

_OUTPUT_STORE = "recommendations"
_PRIORITIES = ("routine", "elevated", "urgent")
_STATUSES = ("open", "accepted", "dismissed")


def _read_existing(path) -> list[dict]:
    if not path.exists():
        return []
    import pyarrow.parquet as pq

    return [r for r in pq.read_table(path).to_pylist() if r.get("id")]


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


class RecommendationStore:
    def run(self, ctx: ComponentContext) -> ComponentResult:
        params = ctx.job.params or {}
        writer = ctx.output(_OUTPUT_STORE)
        rows = _read_existing(writer.path)
        if ctx.job.entity_type == "Recommendation":
            rows = self._review(rows, ctx.job.entity_id, params)
        else:
            rows = self._save(rows, ctx, params, writer.path.parent / "recommendations")
        writer.write(rows)
        n = writer.commit()
        return ComponentResult(
            run_id=ctx.job.run_id, status="completed", output_store=_OUTPUT_STORE, rows_written=n
        )

    def _save(self, rows: list[dict], ctx: ComponentContext, params: dict, docs) -> list[dict]:
        title = str(params.get("title") or "").strip()
        if not title:
            raise ValueError("a recommendation needs a title")
        priority = str(params.get("priority") or "routine")
        if priority not in _PRIORITIES:
            raise ValueError(f"priority must be one of {', '.join(_PRIORITIES)}")
        subject_id, subject_type = ctx.job.entity_id, ctx.job.entity_type
        # Stable per subject and title, so re-saving the same recommendation replaces it.
        rid = hashlib.sha1(f"{subject_id}|{title}".encode()).hexdigest()[:10]
        row = {
            "id": rid,
            "title": title,
            "summary": str(params.get("summary") or ""),
            "priority": priority,
            "status": "open",
            "created_at": str(params.get("created_at") or _now()),
            "author": str(params.get("author") or "agent"),
            "proposed_action": str(params.get("proposed_action") or ""),
            "subject_id": subject_id,
            "subject_type": subject_type,
        }
        html = str(params.get("report_html") or "")
        docs.mkdir(parents=True, exist_ok=True)
        (docs / f"recommendation_{rid}.html").write_text(
            html or f"<p>{row['summary'] or title}</p>", encoding="utf-8"
        )
        return [r for r in rows if r.get("id") != rid] + [row]

    def _review(self, rows: list[dict], recommendation_id: str, params: dict) -> list[dict]:
        status = str(params.get("status") or "")
        if status not in _STATUSES:
            raise ValueError(f"status must be one of {', '.join(_STATUSES)}")
        raw = recommendation_id.split(":", 1)[-1]
        if not any(r["id"] == raw for r in rows):
            raise ValueError(f"no recommendation {recommendation_id!r}")
        return [{**r, "status": status} if r["id"] == raw else r for r in rows]
