"""CLI: process the draft quotes file and write the routing results."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ridgeline.adapters.reporting_repository import ReportingDataError, ReportingRepository
from ridgeline.adapters.stock_client import StockClient
from ridgeline.config import PROJECT_ROOT, Settings, load_policy
from ridgeline.domain.policy import PolicyError
from ridgeline.logging_config import configure_logging
from ridgeline.services.quote_service import BatchResult, QuoteService
from ridgeline.storage.database import connect, init_schema

logger = logging.getLogger("ridgeline.cli.process_drafts")

DEFAULT_DRAFTS = PROJECT_ROOT / "data" / "draft_quotes.json"
DEFAULT_OUTPUT = PROJECT_ROOT / "outputs" / "routing_results.json"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--drafts", type=Path, default=DEFAULT_DRAFTS)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args(argv)

    configure_logging()
    settings = Settings.from_env()
    try:
        policy = load_policy(settings.rules_path)
        reporting = ReportingRepository.from_directory(settings.reporting_data_dir)
        raw_drafts = json.loads(args.drafts.read_text(encoding="utf-8"))["drafts"]
    except (PolicyError, ReportingDataError, OSError, KeyError, ValueError) as exc:
        logger.error("Cannot start processing: %s", exc)
        return 1

    conn = connect(settings.db_path)
    try:
        init_schema(conn)
        with StockClient(settings.stock_api_url) as stock:
            service = QuoteService(reporting=reporting, stock=stock, policy=policy, conn=conn)
            batch = service.process(raw_drafts, policy_time=settings.processing_time)
    finally:
        conn.close()

    write_json_atomically(args.output, build_output(batch, reporting.metadata.exported_at))
    print_summary(batch, args.output)
    return 0


def build_output(batch: BatchResult, exported_at: Any) -> dict[str, Any]:
    return {
        "processed_at": batch.processed_at.isoformat(),
        "policy_time": batch.policy_time.isoformat(),
        "reporting_export_at": exported_at.isoformat(),
        "stock_api": batch.stock_status,
        "summary": batch.summary(),
        "results": batch.results,
        "invalid_drafts": [{"draft_id": d.draft_id, "error": d.error} for d in batch.invalid],
        "already_processed": batch.already_processed,
    }


def write_json_atomically(path: Path, payload: dict[str, Any]) -> None:
    """Write to a temp file and rename, so a crash never leaves half a results file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
            handle.write("\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def print_summary(batch: BatchResult, output: Path) -> None:
    print(f"\n{'draft':<10} {'status':<24} {'tier':<17} {'approver':<9} flags")
    for result in batch.results:
        approver = result["approver"]["id"] or "-"
        if result["approver"]["delegated_from"]:
            approver += "*"
        flags = ", ".join(f["code"] for f in result["flags"]) or "-"
        if result["duplicate_of"]:
            flags = f"duplicate of {result['duplicate_of']}"
        print(
            f"{result['draft_id']:<10} {result['status']:<24} "
            f"{result['tier'] or '-':<17} {approver:<9} {flags}"
        )
    print(f"\n* backup approver (rule 7). Summary: {batch.summary()}")
    if batch.already_processed:
        print(f"Already in the database, not re-routed: {', '.join(batch.already_processed)}")
    print(f"Wrote {output}")


if __name__ == "__main__":
    sys.exit(main())
