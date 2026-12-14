"""HTTP client for the Ridgeline stock API."""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Any

import httpx

from ridgeline.domain.models import StockReading

logger = logging.getLogger(__name__)

BATCH_LIMIT = 50  # the API accepts at most 50 part numbers per request
RETRYABLE_STATUS = frozenset({429, 502, 503, 504})


class StockApiError(RuntimeError):
    """The stock API answered with something we cannot use (bad request, bad payload)."""


class StockUnavailableError(StockApiError):
    """The stock API kept failing after every retry."""


def _default_jitter(delay: float) -> float:
    return random.uniform(0, delay * 0.25)


class StockClient:
    """Reads stock snapshots, retrying transient failures with capped exponential backoff.

    Retries: timeouts, connection errors, 429 and 5xx gateway errors. When the API says
    how long to wait (`retry_after_seconds` or a Retry-After header), that wait is used
    if it is longer than the backoff. Other 4xx responses are not retried.
    """

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 5.0,
        max_attempts: int = 4,
        backoff_base: float = 0.5,
        max_backoff: float = 8.0,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[float], float] = _default_jitter,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        self._http = httpx.Client(base_url=base_url, timeout=timeout, transport=transport)
        self._max_attempts = max_attempts
        self._backoff_base = backoff_base
        self._max_backoff = max_backoff
        self._sleep = sleep
        self._jitter = jitter

    def __enter__(self) -> StockClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def get_stock(self, part_numbers: Iterable[str]) -> dict[str, StockReading | None]:
        """Stock for each part. A part the API does not know maps to None.

        Raises StockUnavailableError if any batch still fails after all retries.
        """
        unique = list(dict.fromkeys(part_numbers))
        result: dict[str, StockReading | None] = {}
        for start in range(0, len(unique), BATCH_LIMIT):
            batch = unique[start : start + BATCH_LIMIT]
            payload = self._get_with_retry("/v1/stock", {"part_numbers": ",".join(batch)})
            result.update(_parse_batch(payload, batch))
        return result

    def _get_with_retry(self, path: str, params: dict[str, str]) -> Any:
        last_problem = "no attempt made"
        for attempt in range(1, self._max_attempts + 1):
            retry_after: float | None = None
            try:
                response = self._http.get(path, params=params)
            except httpx.TransportError as exc:  # timeouts, refused connections, resets
                last_problem = f"{type(exc).__name__}: {exc}"
            else:
                if response.status_code == 200:
                    try:
                        return response.json()
                    except ValueError as exc:
                        raise StockApiError(f"stock API returned invalid JSON: {exc}") from exc
                if response.status_code not in RETRYABLE_STATUS:
                    raise StockApiError(
                        f"stock API returned {response.status_code}: {response.text[:200]}"
                    )
                last_problem = f"HTTP {response.status_code}"
                retry_after = _retry_after(response)

            if attempt == self._max_attempts:
                break
            delay = self._delay(attempt, retry_after)
            logger.warning(
                "Stock API attempt %d/%d failed (%s); retrying in %.2fs",
                attempt,
                self._max_attempts,
                last_problem,
                delay,
            )
            self._sleep(delay)

        raise StockUnavailableError(
            f"stock API unavailable after {self._max_attempts} attempts: {last_problem}"
        )

    def _delay(self, attempt: int, retry_after: float | None) -> float:
        backoff = self._backoff_base * 2 ** (attempt - 1)
        delay = max(backoff, retry_after or 0)
        return min(delay + self._jitter(delay), self._max_backoff)


def _retry_after(response: httpx.Response) -> float | None:
    try:
        body = response.json()
        if isinstance(body, dict) and body.get("retry_after_seconds") is not None:
            return float(body["retry_after_seconds"])
    except ValueError:
        pass
    header = response.headers.get("Retry-After")
    try:
        return float(header) if header else None
    except ValueError:
        return None


def _parse_batch(payload: Any, requested: list[str]) -> dict[str, StockReading | None]:
    try:
        readings = {
            item["part_number"]: StockReading(
                part_number=item["part_number"],
                warehouses={name: int(qty) for name, qty in item["warehouses"].items()},
                as_of=_aware(item["as_of"]),
            )
            for item in payload["items"]
        }
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise StockApiError(f"unexpected stock API payload: {exc!r}") from exc
    # Anything we asked for but did not get back is unknown to the stock API.
    return {part: readings.get(part) for part in requested}


def _aware(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError(f"as_of has no UTC offset: {value}")
    return parsed
