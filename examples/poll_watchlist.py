"""Canonical watchlist polling and batching patterns for pdata.world.

Demonstrates two distinct, contract-accurate patterns without conflating them:

- Pattern A (Keyed Batch Refresh): discover markets, persist explicit
  ``source:market_id`` keys, refresh via ``GET /api/v1/markets/batch?ids=...``
  within the 50-key and 12,000-character limits (never sending ``updated_since``
  or ``If-None-Match`` on ``/markets/batch``), prune ``not_found`` keys, retry
  ``503`` with bounded exponential backoff, and emit ``pdata_url``,
  ``quote_tier``, and ``as_of``.
- Pattern B (Incremental List Polling): poll
  ``GET /api/v1/markets?updated_since=...`` with inclusive-watermark overlap
  and deduplication, advancing the watermark only after processing a successful
  page, sending ``If-None-Match`` only on identical cacheable requests, and
  handling ``304 Not Modified`` and legitimate empty pages normally.

Run: ``python examples/poll_watchlist.py``
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from pdata import USER_AGENT, Client, PdataError

MAX_BATCH_KEYS = 50
MAX_BATCH_IDS_CHARS = 12_000


def backoff_delay(
    attempt: int,
    retry_after: str | float | None = None,
    *,
    base: float = 1.0,
    cap: float = 30.0,
) -> float:
    """Bounded exponential backoff in seconds, honoring Retry-After when given."""
    if retry_after is not None:
        try:
            return max(0.0, min(float(retry_after), cap))
        except (TypeError, ValueError):
            pass
    return min(base * (2**attempt), cap)


def chunk_batch_keys(
    keys: Sequence[str],
    *,
    max_keys: int = MAX_BATCH_KEYS,
    max_chars: int = MAX_BATCH_IDS_CHARS,
) -> list[list[str]]:
    """Split ``source:market_id`` keys respecting 50-key and 12,000-char limits."""
    seen: set[str] = set()
    unique_keys: list[str] = []
    for raw_key in keys:
        key = raw_key.strip()
        if key and key not in seen:
            seen.add(key)
            unique_keys.append(key)

    chunks: list[list[str]] = []
    current: list[str] = []
    current_encoded_len = 0

    for key in unique_keys:
        encoded_key_len = len(quote(key, safe=""))
        # Comma becomes "%2C" (3 chars) in query-string encoding.
        added_len = encoded_key_len if not current else 3 + encoded_key_len
        if current and (len(current) >= max_keys or current_encoded_len + added_len > max_chars):
            chunks.append(current)
            current = [key]
            current_encoded_len = encoded_key_len
        else:
            if encoded_key_len > max_chars:
                raise ValueError(f"Single batch key exceeds {max_chars} chars: {key!r}")
            current.append(key)
            current_encoded_len += added_len

    if current:
        chunks.append(current)
    return chunks


# ── Pattern A: Keyed Batch Refresh ──────────────────────────────────────────


def discover_watchlist_keys(
    client: Client,
    *,
    sources: Sequence[str] = ("kalshi", "polymarket"),
    limit: int = 10,
) -> list[str]:
    """Discover open markets and persist explicit ``source:market_id`` keys."""
    page = client.markets(
        source=list(sources),
        closed=False,
        sort="-volume_24hr",
        view="lean",
        page_size=limit,
    )
    return [f"{m['source']}:{m['id']}" for m in page.get("items", [])]


def _batch_with_backoff(
    client: Client,
    chunk: Sequence[str],
    *,
    max_retries: int = 3,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Call /markets/batch with bounded exponential backoff on 503/429.

    Note: /markets/batch does NOT accept updated_since or ETag/If-None-Match.
    """
    attempt = 0
    while True:
        try:
            # Use Client.markets_batch (which sends only ?ids=..., no updated_since, no ETag).
            return dict(client.markets_batch(chunk))
        except PdataError as err:
            if err.status in (429, 503) and attempt < max_retries:
                sleep(backoff_delay(attempt))
                attempt += 1
                continue
            raise


def refresh_watchlist(
    client: Client,
    watchlist_keys: Sequence[str],
    *,
    max_retries: int = 3,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Pattern A: refresh explicit keys via /markets/batch and prune not_found.

    Returns ``(snapshots, active_keys)``.
    """
    snapshots: list[dict[str, Any]] = []
    missing: set[str] = set()

    for chunk in chunk_batch_keys(watchlist_keys):
        body = _batch_with_backoff(client, chunk, max_retries=max_retries, sleep=sleep)
        as_of = (body.get("_meta") or {}).get("as_of")
        missing.update(body.get("not_found") or [])

        for row in body.get("items") or []:
            snapshots.append(
                {
                    "key": f"{row['source']}:{row['id']}",
                    "question": row.get("question"),
                    "probability": row.get("probability"),
                    "quote_tier": row.get("quote_tier"),
                    "pdata_url": row.get("pdata_url"),
                    "as_of": as_of,
                }
            )

    active_keys = [k for k in watchlist_keys if k not in missing]
    return snapshots, active_keys


# ── Pattern B: Incremental List Polling ─────────────────────────────────────


def _row_timestamp(row: dict[str, Any]) -> str | None:
    """In view=lean, changed_at is populated when updated_at is omitted."""
    return row.get("updated_at") or row.get("changed_at")


def _get_conditional_json(
    url: str,
    *,
    etag: str | None = None,
    user_agent: str = USER_AGENT,
    timeout: float = 30.0,
    max_retries: int = 3,
    opener: Callable[..., Any] = urlopen,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[int, dict[str, Any] | None, str | None]:
    """GET a cacheable list URL with optional If-None-Match and 503 backoff."""
    headers = {"User-Agent": user_agent, "Accept": "application/json"}
    if etag:
        headers["If-None-Match"] = etag

    attempt = 0
    while True:
        req = Request(url, headers=headers)
        try:
            with opener(req, timeout=timeout) as resp:
                resp_etag = resp.headers.get("ETag") if resp.headers else None
                body = json.loads(resp.read().decode("utf-8"))
                return 200, body, resp_etag
        except HTTPError as err:
            if err.code == 304:
                resp_etag = err.headers.get("ETag") if err.headers else etag
                return 304, None, resp_etag
            if err.code in (429, 503) and attempt < max_retries:
                retry_after = err.headers.get("Retry-After") if err.headers else None
                sleep(backoff_delay(attempt, retry_after))
                attempt += 1
                continue
            raise


class IncrementalMarketPoller:
    """Pattern B: poll ``GET /api/v1/markets?updated_since=...`` safely.

    - Sends ``If-None-Match`` only when repeating the exact same cacheable URL.
    - Handles ``304 Not Modified`` and empty pages without errors.
    - Deduplicates inclusive-watermark boundary rows by ``(source:id, ts)``.
    - Advances ``updated_since`` only AFTER processing a successful page.
    """

    def __init__(
        self,
        *,
        base_url: str = "https://api.pdata.world/api/v1",
        source: str | Sequence[str] | None = None,
        initial_since: str | None = None,
        page_size: int = 50,
        overlap_seconds: int = 1,
        opener: Callable[..., Any] = urlopen,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.source = source
        self.watermark = initial_since or (
            datetime.now(timezone.utc) - timedelta(minutes=15)
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.page_size = page_size
        self.overlap_seconds = overlap_seconds
        self._opener = opener
        self._sleep = sleep

        # Cache ETag strictly per identical request URL.
        self._last_url: str | None = None
        self._last_etag: str | None = None
        # Track last-seen timestamp per market key to deduplicate inclusive overlap.
        self._seen_at: dict[str, str] = {}

    def _build_url(self, page: int = 1) -> str:
        params: list[tuple[str, str]] = [
            ("updated_since", self.watermark),
            ("sort", "updated_at"),
            ("view", "lean"),
            ("page", str(page)),
            ("page_size", str(self.page_size)),
        ]
        if isinstance(self.source, str):
            params.append(("source", self.source))
        elif self.source:
            params.append(("source", ",".join(self.source)))
        return f"{self.base_url}/markets?{urlencode(params)}"

    def poll_once(
        self,
        process_item: Callable[[dict[str, Any]], None] | None = None,
    ) -> list[dict[str, Any]]:
        """Poll one incremental page; advance watermark only after processing."""
        url = self._build_url(page=1)
        # Only reuse ETag when the exact request URL is identical.
        etag_to_send = self._last_etag if url == self._last_url else None

        status, body, new_etag = _get_conditional_json(
            url,
            etag=etag_to_send,
            opener=self._opener,
            sleep=self._sleep,
        )
        self._last_url = url
        if new_etag is not None:
            self._last_etag = new_etag

        if status == 304 or body is None:
            return []

        items = body.get("items") or []
        if not items:
            # Legitimate empty page: no updates since watermark.
            return []

        as_of = (body.get("_meta") or {}).get("as_of")
        accepted: list[dict[str, Any]] = []
        max_ts: str | None = None

        for row in items:
            key = f"{row['source']}:{row['id']}"
            ts = _row_timestamp(row)
            if ts is not None and self._seen_at.get(key) == ts:
                continue

            record = {
                "key": key,
                "question": row.get("question"),
                "probability": row.get("probability"),
                "quote_tier": row.get("quote_tier"),
                "pdata_url": row.get("pdata_url"),
                "as_of": as_of,
                "row_ts": ts,
            }
            if process_item is not None:
                process_item(record)
            accepted.append(record)

            if ts is not None:
                self._seen_at[key] = ts
                if max_ts is None or ts > max_ts:
                    max_ts = ts

        # Advance watermark ONLY after all rows on the page succeeded.
        if max_ts is not None:
            parsed = datetime.fromisoformat(max_ts.replace("Z", "+00:00"))
            next_since = parsed - timedelta(seconds=self.overlap_seconds)
            self.watermark = next_since.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        return accepted


def main() -> None:
    client = Client(retries=0)  # Let _batch_with_backoff demonstrate explicit 503 handling.

    print("=== Pattern A: Keyed Batch Refresh ===")
    keys = discover_watchlist_keys(client, limit=5)
    snapshots, active_keys = refresh_watchlist(client, keys + ["kalshi:DOES-NOT-EXIST"])
    print(f"Active keys: {len(active_keys)}/{len(keys) + 1}")
    for snap in snapshots[:5]:
        print(
            f"  {snap['key']} tier={snap['quote_tier']} "
            f"p={snap['probability']} as_of={snap['as_of']} {snap['pdata_url']}"
        )

    print("\n=== Pattern B: Incremental List Polling ===")
    poller = IncrementalMarketPoller(source=["kalshi", "polymarket"], page_size=5)
    first_batch = poller.poll_once()
    print(f"Poll 1: {len(first_batch)} new/updated rows; next watermark={poller.watermark}")
    second_batch = poller.poll_once()
    print(f"Poll 2 (304 or overlap-deduped): {len(second_batch)} rows")


if __name__ == "__main__":
    main()
