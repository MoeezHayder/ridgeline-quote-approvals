from datetime import datetime, timedelta, timezone

import httpx
import pytest

from ridgeline.adapters.stock_client import StockApiError, StockClient, StockUnavailableError

AS_OF = "2026-10-12T08:00:00-05:00"
UNAVAILABLE = (503, {"error": "service_unavailable", "retry_after_seconds": 2})


def item(part, **warehouses):
    return {"part_number": part, "warehouses": warehouses or {"DAL": 5}, "as_of": AS_OF}


def ok(requested, known):
    return 200, {
        "items": [item(p) for p in requested if p in known],
        "not_found": [p for p in requested if p not in known],
    }


class FakeStockApi:
    """Plays back scripted responses and records every request."""

    def __init__(self, *responses, known=("RL1", "RL2")):
        self.responses = list(responses)
        self.known = set(known)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        response = self.responses.pop(0) if self.responses else "ok"
        if isinstance(response, Exception):
            raise response
        if response == "ok":
            parts = request.url.params["part_numbers"].split(",")
            response = ok(parts, self.known)
        status, body = response
        return httpx.Response(status, json=body)


def client(api, sleeps, max_attempts=4):
    return StockClient(
        "http://stock.test",
        max_attempts=max_attempts,
        sleep=sleeps.append,
        jitter=lambda delay: 0,
        transport=httpx.MockTransport(api),
    )


def test_reads_stock_and_marks_unknown_parts_as_none():
    api, sleeps = FakeStockApi(), []

    stock = client(api, sleeps).get_stock(["RL1", "RL404"])

    assert stock["RL404"] is None
    assert stock["RL1"].warehouses == {"DAL": 5}
    assert stock["RL1"].as_of == datetime(2026, 10, 12, 8, tzinfo=timezone(timedelta(hours=-5)))
    assert sleeps == []


def test_retries_503_and_honours_retry_after():
    api, sleeps = FakeStockApi(UNAVAILABLE, UNAVAILABLE, "ok"), []

    stock = client(api, sleeps).get_stock(["RL1"])

    assert stock["RL1"] is not None
    assert len(api.requests) == 3
    assert sleeps == [2.0, 2.0]  # retry_after_seconds beats the 0.5s / 1s backoff


def test_backoff_doubles_when_server_gives_no_hint():
    api, sleeps = FakeStockApi((502, {}), (502, {}), (502, {}), "ok"), []

    client(api, sleeps).get_stock(["RL1"])

    assert sleeps == [0.5, 1.0, 2.0]


def test_gives_up_after_max_attempts():
    api, sleeps = FakeStockApi(*[UNAVAILABLE] * 5), []

    with pytest.raises(StockUnavailableError, match="after 3 attempts"):
        client(api, sleeps, max_attempts=3).get_stock(["RL1"])

    assert len(api.requests) == 3
    assert len(sleeps) == 2  # no sleep after the last attempt


def test_timeouts_and_connection_errors_are_retried():
    timeout = httpx.ReadTimeout("slow")
    refused = httpx.ConnectError("refused")
    api, sleeps = FakeStockApi(timeout, refused, "ok"), []

    assert client(api, sleeps).get_stock(["RL1"])["RL1"] is not None
    assert len(api.requests) == 3


def test_client_errors_are_not_retried():
    api, sleeps = FakeStockApi((400, {"error": "part_numbers query parameter required"})), []

    with pytest.raises(StockApiError, match="400") as info:
        client(api, sleeps).get_stock(["RL1"])

    assert not isinstance(info.value, StockUnavailableError)
    assert len(api.requests) == 1


def test_bad_payload_is_reported():
    api, sleeps = FakeStockApi((200, {"unexpected": True})), []

    with pytest.raises(StockApiError, match="payload"):
        client(api, sleeps).get_stock(["RL1"])


def test_requests_are_batched_by_50_and_deduplicated():
    parts = [f"RL{i}" for i in range(120)]
    api, sleeps = FakeStockApi(known=parts), []

    stock = client(api, sleeps).get_stock(parts + parts[:10])

    assert len(api.requests) == 3
    assert [len(r.url.params["part_numbers"].split(",")) for r in api.requests] == [50, 50, 20]
    assert len(stock) == 120


def test_no_parts_means_no_request():
    api, sleeps = FakeStockApi(), []

    assert client(api, sleeps).get_stock([]) == {}
    assert api.requests == []
