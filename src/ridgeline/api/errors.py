"""JSON error handlers so every error response is JSON, never HTML."""

import logging

from flask import Flask, jsonify
from werkzeug.exceptions import HTTPException, InternalServerError

logger = logging.getLogger(__name__)


def _error_response(exc: HTTPException):
    code = exc.code or 500
    body = {"error": (exc.name or "error").lower().replace(" ", "_"), "message": exc.description}
    return jsonify(body), code


def register_error_handlers(app: Flask) -> None:
    @app.errorhandler(HTTPException)
    def handle_http_exception(exc: HTTPException):
        return _error_response(exc)

    @app.errorhandler(Exception)
    def handle_unexpected(exc: Exception):
        logger.exception("Unhandled error")
        return _error_response(InternalServerError())
