"""Flask application factory."""

from __future__ import annotations

from flask import Flask

from ridgeline.api import errors, health, quotes
from ridgeline.config import Settings, load_policy
from ridgeline.logging_config import configure_logging
from ridgeline.storage.database import connect, init_schema


def create_app(settings: Settings | None = None) -> Flask:
    settings = settings or Settings.from_env()
    configure_logging()

    app = Flask(__name__)
    app.config["TESTING"] = settings.testing
    app.extensions["settings"] = settings
    app.extensions["policy"] = load_policy(settings.rules_path)

    conn = connect(settings.db_path)  # make sure the tables exist before serving
    try:
        init_schema(conn)
    finally:
        conn.close()

    app.register_blueprint(health.bp)
    app.register_blueprint(quotes.bp)
    errors.register_error_handlers(app)
    return app
