import pytest

from ridgeline.app import create_app
from ridgeline.config import PROJECT_ROOT, Settings


@pytest.fixture
def settings(tmp_path):
    return Settings(
        stock_api_url="http://stock.test",
        reporting_data_dir=PROJECT_ROOT / "data" / "reporting_db",
        db_path=tmp_path / "test.db",
        rules_path=PROJECT_ROOT / "config" / "rules.yaml",
        testing=True,
    )


@pytest.fixture
def app(settings):
    return create_app(settings)


@pytest.fixture
def client(app):
    return app.test_client()
