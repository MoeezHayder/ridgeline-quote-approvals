"""Quote and approval endpoints."""

from __future__ import annotations

from typing import Any

from flask import Blueprint, abort, current_app, g, request
from werkzeug.exceptions import Conflict, NotFound

from ridgeline.services.approval_service import (
    ApprovalConflict,
    ApprovalService,
    QuoteNotFound,
)
from ridgeline.storage.database import connect

bp = Blueprint("quotes", __name__, url_prefix="/quotes")


def _service() -> ApprovalService:
    if "db" not in g:
        g.db = connect(current_app.extensions["settings"].db_path)
    return ApprovalService(g.db)


@bp.teardown_app_request
def _close_db(_exc: BaseException | None) -> None:
    db = g.pop("db", None)
    if db is not None:
        db.close()


@bp.get("")
def list_quotes():
    status = request.args.get("status")
    return {"quotes": _service().list_quotes(status)}


@bp.get("/<draft_id>")
def get_quote(draft_id: str):
    try:
        return _service().get_quote(draft_id)
    except QuoteNotFound as exc:
        raise NotFound(str(exc)) from exc


@bp.post("/<draft_id>/approve")
def approve(draft_id: str):
    approver_id, comment = _decision_body()
    return _decide(lambda service: service.approve(draft_id, approver_id, comment))


@bp.post("/<draft_id>/reject")
def reject(draft_id: str):
    approver_id, comment = _decision_body()
    return _decide(lambda service: service.reject(draft_id, approver_id, comment))


def _decide(action) -> dict[str, Any]:
    try:
        return action(_service())
    except QuoteNotFound as exc:
        raise NotFound(str(exc)) from exc
    except ApprovalConflict as exc:
        raise Conflict(str(exc)) from exc


def _decision_body() -> tuple[str, str | None]:
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        abort(400, description='send a JSON body like {"approver_id": "U04"}')
    approver_id = body.get("approver_id")
    if not isinstance(approver_id, str) or not approver_id.strip():
        abort(400, description="approver_id is required")
    comment = body.get("comment")
    if comment is not None and not isinstance(comment, str):
        abort(400, description="comment must be a string")
    return approver_id.strip(), comment
