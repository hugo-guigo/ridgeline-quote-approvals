"""Client for the Ridgeline stock API (read-only), batch endpoint only.

GET /v1/stock?part_numbers=A,B (max 50 per call), 2 s timeout, 3 attempts with
exponential backoff that honors retry_after_seconds. Only 503 and timeouts are
retried. When a batch cannot be read the parts come back as "unavailable";
stock is never guessed and the caller is never blocked by an exception.

Run: python -m app.stock_client RL171482 RL120374
"""
import logging
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime

import httpx

log = logging.getLogger(__name__)

STOCK_API_URL = os.environ.get("STOCK_API_URL", "http://localhost:8080")
TIMEOUT_SECONDS = 2.0
MAX_ATTEMPTS = 3
BACKOFF_BASE_SECONDS = 0.5  # waits 0.5 s, then 1 s (or retry_after_seconds if larger)
MAX_BATCH = 50

FOUND, NOT_FOUND, UNAVAILABLE = "found", "not_found", "unavailable"


@dataclass(frozen=True)
class StockResult:
    part_number: str
    status: str  # FOUND, NOT_FOUND or UNAVAILABLE
    warehouses: dict = field(default_factory=dict)
    as_of: datetime | None = None  # when the reading was taken (FOUND only)

    @property
    def total_quantity(self) -> int:
        return sum(self.warehouses.values())


class _Unavailable(Exception):
    pass


def _get_batch(client: httpx.Client, part_numbers: list, sleep) -> dict:
    """Fetch one batch (<= 50 parts) with retries. Raises _Unavailable on failure."""
    url = f"{STOCK_API_URL}/v1/stock"
    params = {"part_numbers": ",".join(part_numbers)}
    for attempt in range(1, MAX_ATTEMPTS + 1):
        wait = BACKOFF_BASE_SECONDS * 2 ** (attempt - 1)
        try:
            resp = client.get(url, params=params)
        except httpx.TimeoutException:
            reason = "timeout"
        except httpx.HTTPError as e:  # connection refused, DNS, etc.: not retried
            raise _Unavailable(f"{type(e).__name__}: {e}") from e
        else:
            if resp.status_code == 200:
                return resp.json()
            if resp.status_code != 503:  # only 503 is retried
                raise _Unavailable(f"HTTP {resp.status_code}")
            reason = "503"
            try:
                wait = max(wait, float(resp.json().get("retry_after_seconds", 0)))
            except (ValueError, TypeError, AttributeError):
                pass
        if attempt == MAX_ATTEMPTS:
            raise _Unavailable(f"{reason} after {MAX_ATTEMPTS} attempts")
        log.warning("stock API %s (attempt %d/%d), retrying in %.1fs",
                    reason, attempt, MAX_ATTEMPTS, wait)
        sleep(wait)
    raise _Unavailable("no attempts made")  # unreachable


def fetch_stock(part_numbers, client: httpx.Client | None = None,
                sleep=time.sleep) -> dict:
    """Return {part_number: StockResult} for every requested part.

    `client` and `sleep` can be injected for tests.
    """
    parts = list(dict.fromkeys(part_numbers))  # de-duplicate, keep order
    results = {}
    own_client = client is None
    if own_client:
        client = httpx.Client(timeout=TIMEOUT_SECONDS)
    try:
        for i in range(0, len(parts), MAX_BATCH):
            batch = parts[i:i + MAX_BATCH]
            try:
                body = _get_batch(client, batch, sleep)
                results.update(_parse(batch, body))
            except _Unavailable as e:
                log.warning("stock unavailable for %d part(s): %s", len(batch), e)
                results.update({p: StockResult(p, UNAVAILABLE) for p in batch})
    finally:
        if own_client:
            client.close()
    return results


def _parse(batch: list, body: dict) -> dict:
    """Turn a 200 body into results. Anything not accounted for is unavailable."""
    out = {}
    try:
        for item in body.get("items", []):
            out[item["part_number"]] = StockResult(
                item["part_number"], FOUND,
                {k: int(v) for k, v in item["warehouses"].items()},
                datetime.fromisoformat(item["as_of"]),
            )
        for p in body.get("not_found", []):
            out[p] = StockResult(p, NOT_FOUND)
    except (KeyError, ValueError, TypeError, AttributeError) as e:
        log.warning("malformed stock response: %s", e)
        return {p: StockResult(p, UNAVAILABLE) for p in batch}
    return {p: out.get(p) or StockResult(p, UNAVAILABLE) for p in batch}


def main(argv: list) -> int:
    if not argv:
        print("usage: python -m app.stock_client <part_number> [...]", file=sys.stderr)
        return 2
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    for r in fetch_stock(argv).values():
        if r.status == FOUND:
            print(f"{r.part_number}: found, {r.warehouses} (total {r.total_quantity}), "
                  f"as of {r.as_of.isoformat()}")
        else:
            print(f"{r.part_number}: {r.status}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
