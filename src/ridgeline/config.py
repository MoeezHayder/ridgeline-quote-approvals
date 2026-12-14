"""Settings loaded from environment variables (and a local .env file)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import yaml
from dotenv import load_dotenv

from ridgeline.domain.policy import ApprovalPolicy, PolicyError

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _path(name: str, default: Path) -> Path:
    raw = os.environ.get(name)
    if not raw:
        return default
    path = Path(raw)
    return path if path.is_absolute() else PROJECT_ROOT / path


@dataclass(frozen=True)
class Settings:
    stock_api_url: str
    reporting_data_dir: Path
    db_path: Path
    rules_path: Path
    processing_time: datetime | None = None
    testing: bool = False

    @classmethod
    def from_env(cls) -> Settings:
        load_dotenv(PROJECT_ROOT / ".env")
        processing_time = os.environ.get("PROCESSING_TIME")
        return cls(
            stock_api_url=os.environ.get("STOCK_API_URL") or "http://localhost:8080",
            reporting_data_dir=_path("REPORTING_DATA_DIR", PROJECT_ROOT / "data" / "reporting_db"),
            db_path=_path("DB_PATH", PROJECT_ROOT / "ridgeline.db"),
            rules_path=_path("RULES_PATH", PROJECT_ROOT / "config" / "rules.yaml"),
            processing_time=datetime.fromisoformat(processing_time) if processing_time else None,
        )


def load_policy(path: Path) -> ApprovalPolicy:
    """Read the approval rules YAML file and validate it."""
    try:
        raw = yaml.safe_load(path.read_text())
    except FileNotFoundError as exc:
        raise PolicyError(f"rules file not found: {path}") from exc
    except yaml.YAMLError as exc:
        raise PolicyError(f"rules file is not valid YAML: {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise PolicyError(f"rules file must contain a mapping: {path}")
    return ApprovalPolicy.from_dict(raw)
