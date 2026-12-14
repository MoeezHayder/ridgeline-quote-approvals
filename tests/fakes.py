"""Test doubles shared across test modules."""

import json
from datetime import datetime

from ridgeline.config import PROJECT_ROOT
from ridgeline.domain.models import StockReading


class FixtureStock:
    """The stock API's own fixture (data/stock_fixture.json), served without HTTP."""

    def __init__(self):
        raw = json.loads((PROJECT_ROOT / "data" / "stock_fixture.json").read_text())
        self.items = {
            part: StockReading(part, item["warehouses"], datetime.fromisoformat(item["as_of"]))
            for part, item in raw.items()
        }
        self.calls = 0

    def get_stock(self, part_numbers):
        self.calls += 1
        return {part: self.items.get(part) for part in part_numbers}
