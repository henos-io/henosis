"""Dispatch a declared write action against its source system. A thin
FastAPI wrapper around `serving/mcp/handlers.py`'s `perform_action`, the
same function the MCP tool calls (the Canvas's Approve button drives this
endpoint so a recommendation can execute its action without an agent
round-trip).

Actions are addressed by name (`POST /v1/actions/{action}`, subject in the
body). An entity-scoped URL `POST /v1/entities/{type}/{id}/actions/{action}`
is also served as a shim (the path `type` is vestigial — the subject type
is inferred from the id prefix).

Kept in its own route file, not folded into `entities.py`, because it is
the one *write* path in the REST surface. henosis stores nothing itself:
the effect lives in the source DB.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from henosis.engine.engine import HenosisEngine
from henosis.serving.api.deps import get_engine, unwrap
from henosis.serving.mcp import handlers

router = APIRouter(tags=["actions"])


@router.get("/actions")
def list_actions(
    subject_type: str | None = None,
    engine: HenosisEngine = Depends(get_engine),
) -> dict[str, Any]:
    """List declared actions and their parameter schema (for a form) plus each
    action's subject binding. Optional `?subject_type=` filters to actions
    runnable on that EntityType. Read-only — no routing target is returned."""
    return unwrap(handlers.list_actions(engine, subject_type))


@router.get("/actions/{action}")
def describe_action(
    action: str,
    engine: HenosisEngine = Depends(get_engine),
) -> dict[str, Any]:
    """Describe one declared action's caller-facing schema (subject + params)."""
    return unwrap(handlers.describe_action(engine, action))


class ActionBody(BaseModel):
    """The subject entity id the action acts on (omit for a subject-less
    action) plus optional `{name: value}` params substituted into the
    action's `execute` statement (mirrors the MCP tool)."""

    subject: str | None = None
    params: dict[str, Any] | None = None


@router.post("/actions/{action}")
def perform_action(
    action: str,
    body: ActionBody | None = None,
    engine: HenosisEngine = Depends(get_engine),
) -> dict[str, Any]:
    subject = body.subject if body is not None else None
    params = body.params if body is not None else None
    return unwrap(handlers.perform_action(engine, action, subject, params))


@router.get("/action-requests")
def list_action_requests(
    status: str | None = None,
    subject: str | None = None,
    limit: int = 100,
    engine: HenosisEngine = Depends(get_engine),
) -> dict[str, Any]:
    """Action requests newest first: pending approvals and the audit record of
    every dispatch."""
    return unwrap(handlers.list_action_requests(engine, status, subject, limit))


class DecisionBody(BaseModel):
    decided_by: str | None = None
    note: str | None = None


@router.post("/action-requests/{request_id}/approve")
def approve_action_request(
    request_id: str,
    body: DecisionBody | None = None,
    engine: HenosisEngine = Depends(get_engine),
) -> dict[str, Any]:
    """Approve a pending request; the action runs and the outcome is recorded."""
    body = body or DecisionBody()
    return unwrap(
        handlers.decide_action_request(
            engine, request_id, True, body.decided_by or "canvas", body.note
        )
    )


@router.post("/action-requests/{request_id}/reject")
def reject_action_request(
    request_id: str,
    body: DecisionBody | None = None,
    engine: HenosisEngine = Depends(get_engine),
) -> dict[str, Any]:
    body = body or DecisionBody()
    return unwrap(
        handlers.decide_action_request(
            engine, request_id, False, body.decided_by or "canvas", body.note
        )
    )


@router.post("/entities/{type}/{id}/actions/{action}")
def perform_action_on_entity(
    type: str,
    id: str,
    action: str,
    body: ActionBody | None = None,
    engine: HenosisEngine = Depends(get_engine),
) -> dict[str, Any]:
    """Legacy entity-scoped shim: `{id}` is the subject; `{type}` is ignored
    (the subject type is inferred from the id prefix)."""
    params = body.params if body is not None else None
    return unwrap(handlers.perform_action(engine, action, id, params))
