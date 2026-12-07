"""Quote and approval endpoints."""

from flask import Blueprint

bp = Blueprint("quotes", __name__, url_prefix="/quotes")
