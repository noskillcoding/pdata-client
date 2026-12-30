"""Client for pdata.world REST endpoints and nightly bulk files.

JSON methods return the API's data as plain dicts and lists, unchanged, so
the API reference at https://api.pdata.world/docs describes the fields.
Market and event lists return ``items``, pagination details in ``meta`` and
response metadata in ``_meta``. The ``iter_*`` methods walk the pages for you.

Probability and prices are 0-1. Volume counts contracts that pay $1 each on most
venues, the cash traded on Predict, Limitless and Seer, and play-money mana on
Manifold. Opinion does not define its figure.

New in 0.4: prices by hour or day from trades (``candles``), single trades
(``trades``), fresh trades (``fresh_trades``, ``stream``), matched questions,
companies by ticker, order books, who traded and who holds, rewards, and the
history files (``history``). ``candles`` and ``trades`` walk every page by
themselves up to ``max_items`` and keep what the API says is missing (``note``,
``gaps``, ``complete_until``).
"""

from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
import time
import warnings
from collections.abc import Iterator, Mapping, Sequence
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable, Literal, TypedDict, Union, overload
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from ._version import __version__
from .errors import PdataError
from .live import TradeStream, parse_time

API_BASE = "https://api.pdata.world/api/v1"
BULK_BASE = "https://api.pdata.world/bulk"
HISTORY_BASE = "https://data.pdata.world/v1"
# Sent unless the caller passes its own; names the client and where to read
# about pdata.world's agent and API access.
USER_AGENT = f"pdata-client/{__version__} (+https://pdata.world/agents)"
VENUES = (
    "polymarket",
    "kalshi",
    "manifold",
    "myriad",
    "limitless",
    "predict",
    "opinion",
    "gemini",
    "hyperliquid",
    "mnx",
    "seer",
    "xo",
    "polymarket_us",
    "crypto_com",
)
BULK_KINDS = ("markets-open", "events-open", "resolved", "resolved-markets")
#: Tables of the history files (https://pdata.world/data/history).
HISTORY_DATASETS = (
    "trades",
    "candles_hourly",
    "market_days",
    "series_days",
    "venue_days",
    "open_interest",
    "reward_settings",
    "markets",
    "events",
    "market_changes",
)

# The API caps page_size at 200.
MAX_PAGE_SIZE = 200
# Largest pages of candles and of single trades.
MAX_CANDLES_PAGE = 5000
MAX_TRADES_PAGE = 1000
_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
_MAX_RETRY_WAIT = 30

JSON = dict[str, Any]
Venue = Literal[
    "polymarket",
    "kalshi",
    "manifold",
    "myriad",
    "limitless",
    "predict",
    "opinion",
    "gemini",
    "hyperliquid",
    "mnx",
    "seer",
    "xo",
    "polymarket_us",
    "crypto_com",
]
View = Literal["lean", "full"]
HistoryInterval = Literal["auto", "1h", "1d"]
CandleInterval = Literal["1h", "1d"]
When = Union[str, date, datetime]


class VenueCapabilities(TypedDict, total=False):
    quote_kind: str
    quote_bases: list[str]
    stores_bid_ask: bool
    stores_last_trade: bool
    per_market_volume: bool
    volume_24h_source: str
    volume_24h_unavailable: bool
    is_play_money: bool
    has_authoritative_close_time: bool


class VenueObservedCoverage(TypedDict, total=False):
    open_markets: int
    priced_pct: float | None
    book_pct: float | None
    volume_pct: float | None
    open_interest_pct: float | None
    observed_at: str | None
    stale: bool


class HotSetFreshness(TypedDict, total=False):
    p50_age_s: float | None
    p95_age_s: float | None
    published_markets: int
    target_markets: int
    observed_at: str | None


class VenueClock(TypedDict, total=False):
    checked_at: str | None
    cycle_period_s: float | None
    coverage: str | None


class _StatusVenueOptional(VenueClock, total=False):
    capabilities: VenueCapabilities | None
    observed_coverage: VenueObservedCoverage | None
    hot_set_freshness: HotSetFreshness | None


class StatusVenue(_StatusVenueOptional):
    late: bool | None
    in_totals: bool


class ResponseMeta(TypedDict, total=False):
    venues: dict[str, VenueClock]
    as_of: str
    data_as_of: str | None
    canonical_url: str
    attribution: str
    docs: str
    cite_as: str


class StatusResponse(TypedDict):
    api_version: str
    as_of: str
    venues: dict[str, StatusVenue]
    _meta: ResponseMeta


class MarketRow(TypedDict, total=False):
    """Common market listing fields. The wire row can carry additional fields."""

    source: str
    id: str
    event_id: str
    question: str
    probability: float | None
    quotable: bool
    quote_tier: str | None
    volume_24hr: float | None
    checked_at: str | None
    pdata_url: str


class EventRow(TypedDict, total=False):
    """Common event listing fields. The wire row can carry additional fields."""

    source: str
    id: str
    title: str
    volume_24hr: float | None
    end_date: str | None
    closed: bool
    pdata_url: str
    markets: list[MarketRow] | None


class MarketsBatchResponse(TypedDict):
    items: list[MarketRow]
    not_found: list[str]
    _meta: ResponseMeta


class EventsBatchResponse(TypedDict):
    items: list[EventRow]
    not_found: list[str]
    _meta: ResponseMeta


class CompareResolutionDiffItem(TypedDict, total=False):
    field: str
    by_venue: dict[str, Any]
    summary: str


class CompareResolutionDiff(TypedDict, total=False):
    has_material_diff: bool
    end_date_gap_hours: float | None
    resolution_sources: dict[str, str | None]
    diffs: list[CompareResolutionDiffItem]


class ComparePair(TypedDict, total=False):
    """One cross-venue matched question. The wire row can carry additional fields."""

    question: str
    outcome: str | None
    kind: str
    left: JSON
    right: JSON
    gap: float
    similarity: float
    matched_outcomes: int
    proposition_id: str | None
    match_confidence: float | None
    resolution_diff: CompareResolutionDiff | None


class ComparePairsResponse(TypedDict):
    left: str
    right: str
    pairs: list[ComparePair]
    total: int
    matched: int
    method: str
    _meta: ResponseMeta


class HistoryDownload(TypedDict):
    """What ``Client.history`` did: the client's own answer, not the API's."""

    dataset: str
    paths: list[str]
    files: list[JSON]
    provisional: list[str]
    coverage: dict[str, JSON]
    index_version: int
    removed: list[str]


def _encode(params: Mapping[str, Any]) -> str:
    """Query string: None dropped, booleans as true/false, sequences comma-joined."""
    out: list[tuple[str, str]] = []
    for key, value in params.items():
        if value is None:
            continue
        if isinstance(value, bool):
            out.append((key, "true" if value else "false"))
        elif isinstance(value, (list, tuple, set, frozenset)):
            out.append((key, ",".join(str(v) for v in value)))
        else:
            out.append((key, str(value)))
    return urlencode(out)


def _seg(value: str) -> str:
    """One URL path segment (ids can hold characters that need escaping)."""
    return quote(str(value), safe="")


def _utc(value: When | None) -> str | None:
    """A time as the API reads it: ISO 8601 in UTC with ``Z``. A date is its midnight UTC; a
    datetime without a zone is taken as UTC; text is passed on as it is, except a bare date."""
    if value is None:
        return None
    if isinstance(value, str):
        if len(value) == 10 and value[4] == "-" and value[7] == "-":
            return f"{value}T00:00:00Z"
        return value
    if not isinstance(value, datetime):
        value = datetime(value.year, value.month, value.day)
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value.isoformat() + "Z"


def _moment(value: When) -> datetime:
    return parse_time(_utc(value))


def _instant(value: When | None) -> datetime | None:
    return None if value is None else _moment(value)


def _retry_delay(value: str | None, attempt: int) -> float:
    if value:
        try:
            seconds = float(value)
        except ValueError:
            try:
                retry_at = parsedate_to_datetime(value)
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
                seconds = (retry_at - datetime.now(timezone.utc)).total_seconds()
            except (TypeError, ValueError, OverflowError):
                seconds = math.nan
        if math.isfinite(seconds):
            return max(0.0, seconds)
    return 1.5 * 2**attempt


class Client:
    """pdata.world API client.

    Args:
        base_url: API root, default ``https://api.pdata.world/api/v1``.
        bulk_url: bulk-file root, default ``https://api.pdata.world/bulk``.
        history_url: root of the history files, default ``https://data.pdata.world/v1``.
        timeout: seconds per request.
        retries: extra attempts on 429/5xx and network errors, with up to 30
            seconds of total retry sleep per request.
        user_agent: sent on every request instead of ``USER_AGENT``; if you
            set one, name your project in it.
        opener: a ``urlopen``-compatible callable, for tests or a custom
            transport.
    """

    def __init__(
        self,
        base_url: str = API_BASE,
        *,
        bulk_url: str = BULK_BASE,
        history_url: str = HISTORY_BASE,
        timeout: float = 30.0,
        retries: int = 2,
        user_agent: str | None = None,
        opener: Callable[..., Any] | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.bulk_url = bulk_url.rstrip("/")
        self.history_url = history_url.rstrip("/")
        self.timeout = timeout
        self.retries = retries
        self.user_agent = user_agent or USER_AGENT
        self._opener = opener or urlopen

    # ── transport ────────────────────────────────────────────────────────

    def _open(self, url: str) -> Any:
        request = Request(url, headers={"User-Agent": self.user_agent, "Accept": "*/*"})
        attempt = 0
        remaining_wait: float = _MAX_RETRY_WAIT
        while True:
            try:
                return self._opener(request, timeout=self.timeout)
            except HTTPError as err:
                if err.code in _RETRY_STATUSES and attempt < self.retries:
                    retry_after = err.headers.get("Retry-After") if err.headers else None
                    delay = _retry_delay(retry_after, attempt)
                    if delay > remaining_wait:
                        said = self._error(err)
                        raise PdataError(
                            err.code,
                            "retry_wait_exceeded",
                            f"{said.message} Retry requires a wait of {delay:g} s. "
                            f"{remaining_wait:g} s remain of the {_MAX_RETRY_WAIT} s retry budget.",
                            {**said.detail, "server_code": said.code},
                        ) from None
                    if err.fp is not None:
                        err.close()
                    time.sleep(delay)
                    remaining_wait -= delay
                    attempt += 1
                    continue
                raise self._error(err) from None
            except URLError:
                delay = _retry_delay(None, attempt)
                if attempt < self.retries and delay <= remaining_wait:
                    time.sleep(delay)
                    remaining_wait -= delay
                    attempt += 1
                    continue
                raise

    @staticmethod
    def _error(err: HTTPError) -> PdataError:
        try:
            body = json.loads(err.read().decode("utf-8")) if err.fp is not None else {}
        except (ValueError, OSError):
            body = {}
        finally:
            if err.fp is not None:
                err.close()
        if not isinstance(body, dict):
            body = {}
        code = body.get("code") or "http_error"
        message = body.get("message") or body.get("error")  # the live trades service: `error`
        detail = body.get("detail")
        if message is None and detail is not None:  # request validation errors
            message = json.dumps(detail)
        return PdataError(
            err.code,
            code,
            message or str(err.reason),
            detail if isinstance(detail, dict) else None,
        )

    def get(self, path: str, **params: Any) -> Any:
        """GET ``base_url + path`` with ``params``; returns the decoded JSON."""
        return json.loads(self._get_text(path, **params))

    def _get_text(self, path: str, **params: Any) -> str:
        query = _encode(params)
        url = f"{self.base_url}{path}" + (f"?{query}" if query else "")
        with self._open(url) as resp:
            return resp.read().decode("utf-8")

    def _iterate(self, path: str, max_items: int | None, params: dict[str, Any]) -> Iterator[JSON]:
        if params.get("limit") is None:
            params.setdefault("page_size", MAX_PAGE_SIZE)
        page = int(params.pop("page", 1))
        seen = 0
        while True:
            body = self.get(path, page=page, **params)
            items = body.get("items", [])
            for item in items:
                yield item
                seen += 1
                if max_items is not None and seen >= max_items:
                    return
            meta = body.get("meta") or {}
            if meta.get("total_counted") is False:
                if len(items) < int(meta.get("page_size") or MAX_PAGE_SIZE):
                    return
            elif page >= int(meta.get("total_pages") or page):
                return
            page += 1

    # ── markets ──────────────────────────────────────────────────────────

    def markets(
        self, *, limit: int | None = None, view: View | None = None, **filters: Any
    ) -> JSON:
        """One page of markets (``GET /markets``).

        Common filters: ``source`` (a venue or a list), ``search``,
        ``categories``, ``closed``, ``probability_min``/``_max``,
        ``volume_24hr_min``, ``ends_before``/``ends_after`` (ISO 8601),
        ``sort`` (e.g. ``"-volume_24hr"``, ``"-prob_24h_change"``), ``page``,
        ``page_size`` or ``limit`` (max 200). Set ``view="lean"`` for smaller
        rows. Market rows include quote quality in ``quote_tier`` when
        available. Venue clocks are under ``_meta.venues``.
        """
        return self.get("/markets", limit=limit, view=view, **filters)

    def iter_markets(
        self,
        max_items: int | None = None,
        *,
        limit: int | None = None,
        view: View | None = None,
        **filters: Any,
    ) -> Iterator[JSON]:
        """Every market matching ``filters``, page by page."""
        return self._iterate("/markets", max_items, dict(filters, limit=limit, view=view))

    def market(self, source: str, market_id: str) -> JSON:
        """One market by venue and id (``GET /markets/{source}/{market_id}``)."""
        return self.get(f"/markets/{_seg(source)}/{_seg(market_id)}")

    def markets_batch(
        self, ids: str | Sequence[str], *, include_archived: bool | None = None
    ) -> MarketsBatchResponse:
        """Fetch up to 50 ``source:market_id`` keys as a sequence or CSV string.

        Rows follow input order, with duplicates removed. Missing keys are
        reported in ``not_found``. With ``include_archived=True``, markets that
        are no longer listed come back as short final records in ``archived``.
        """
        return self.get(
            "/markets/batch",
            ids=ids if isinstance(ids, str) else ",".join(ids),
            include_archived=include_archived,
        )

    def top_movers(
        self, limit: int | None = None, *, view: View | None = None, **filters: Any
    ) -> JSON:
        """Markets with the largest probability change over 24 hours."""
        return self.get("/markets/top-movers", limit=limit, view=view, **filters)

    def closing_soon(
        self, limit: int | None = None, *, view: View | None = None, **filters: Any
    ) -> JSON:
        """Markets closing soon, with optional status and sort filters."""
        return self.get("/markets/closing-soon", limit=limit, view=view, **filters)

    # ── events ───────────────────────────────────────────────────────────

    def events(
        self, *, limit: int | None = None, view: View | None = None, **filters: Any
    ) -> JSON:
        """One page of events. Use ``page_size`` or ``limit`` and optionally ``view="lean"``."""
        return self.get("/events", limit=limit, view=view, **filters)

    def iter_events(
        self,
        max_items: int | None = None,
        *,
        limit: int | None = None,
        view: View | None = None,
        **filters: Any,
    ) -> Iterator[JSON]:
        """Every event matching ``filters``, page by page."""
        return self._iterate("/events", max_items, dict(filters, limit=limit, view=view))

    def events_batch(
        self,
        ids: str | Sequence[str],
        *,
        include_markets: bool | None = None,
        markets_limit: int | None = None,
    ) -> EventsBatchResponse:
        """Fetch up to 50 ``source:event_id`` keys as a sequence or CSV string.

        Rows follow input order, with duplicates removed. Missing keys are
        reported in ``not_found``. Set ``include_markets=True`` to attach each
        event's child markets (bounded per event by ``markets_limit``).
        """
        return self.get(
            "/events/batch",
            ids=ids if isinstance(ids, str) else ",".join(ids),
            include_markets=include_markets,
            markets_limit=markets_limit,
        )

    def event(self, source: str, event_id: str, markets_limit: int | None = None) -> JSON:
        """One event with its markets.

        Events closed more than 10 days ago come back as
        ``{"kind": "tombstone", ...}`` with each top market's final result;
        live ones as ``{"kind": "live", ...}``. Check ``kind`` first.
        ``_meta.cite_as`` holds a ready-made citation sentence.
        """
        return self.get(
            f"/events/{_seg(source)}/{_seg(event_id)}", markets_limit=markets_limit
        )

    @overload
    def event_brief(
        self, source: str, event_id: str, *, format: Literal["md", "markdown"]
    ) -> str: ...

    @overload
    def event_brief(
        self, source: str, event_id: str, *, format: Literal["json"] = "json"
    ) -> JSON: ...

    def event_brief(
        self, source: str, event_id: str, *, format: Literal["md", "markdown", "json"] = "json"
    ) -> JSON | str:
        """A compact event brief, as JSON by default or Markdown with ``format="md"`` / ``"markdown"``."""
        path = f"/events/{_seg(source)}/{_seg(event_id)}/brief"
        if format in ("md", "markdown"):
            return self._get_text(path, format=format)
        return self.get(path, format=format)

    def event_history(
        self,
        source: str,
        event_id: str,
        range: str = "24h",
        market_id: str | None = None,
        limit: int | None = None,
        *,
        interval: HistoryInterval | None = None,
        max_points: int | None = None,
        markets_limit: int | None = None,
        page_size: int | None = None,
        start: When | None = None,
        end: When | None = None,
        price: Literal["quotes", "trades", "both"] | None = None,
    ) -> JSON:
        """Price and 24h-volume series for an event's top markets.

        ``range`` is ``"24h"``, ``"7d"``, ``"30d"``, ``"90d"``, ``"1y"`` or ``"all"``,
        or give ``start`` and ``end``. ``interval="1d"`` gives daily buckets,
        ``"1h"`` hourly ones (at most 31 days a call); ``max_points`` targets a
        smaller series. ``price`` chooses ``"quotes"``, ``"trades"`` or ``"both"``;
        they are never mixed in one series. ``markets_limit`` caps the number of
        series and takes precedence over ``limit`` or its alias ``page_size``.
        ``history_status``, ``complete_until`` and ``gaps`` say how complete the
        trades are. For one market's whole life use ``candles``.
        """
        return self.get(
            f"/events/{_seg(source)}/{_seg(event_id)}/history",
            range=range,
            market_id=market_id,
            limit=limit,
            interval=interval,
            max_points=max_points,
            markets_limit=markets_limit,
            page_size=page_size,
            start=_utc(start),
            end=_utc(end),
            price=price,
        )

    def similar_events(
        self, source: str, event_id: str, limit: int | None = None, *, page_size: int | None = None
    ) -> JSON:
        """Events on other venues (and the same one) asking a similar question."""
        return self.get(
            f"/events/{_seg(source)}/{_seg(event_id)}/similar", limit=limit, page_size=page_size
        )

    def compare_pairs(
        self,
        left: Venue | str = "polymarket",
        right: Venue | str = "kalshi",
        limit: int | None = None,
        *,
        page_size: int | None = None,
    ) -> ComparePairsResponse:
        """Matched questions across any two public venues, largest gaps first.

        Pairs include ``proposition_id``, ``match_confidence`` and
        ``resolution_diff`` when available.
        """
        return self.get("/compare/pairs", left=left, right=right, limit=limit, page_size=page_size)

    # ── prices and trades of one market, from the history files ─────────

    def candles(
        self,
        source: str,
        market_id: str,
        interval: CandleInterval = "1d",
        *,
        start: When | None = None,
        end: When | None = None,
        fill: bool | None = None,
        max_items: int | None = 100_000,
        cursor: str | None = None,
    ) -> JSON:
        """Prices paid for one market by hour (``"1h"``) or UTC day (``"1d"``).

        Built from trades: ``open``, ``high``, ``low``, ``close`` and ``vwap``
        (the average price weighted by contracts) are of the first outcome,
        0-1; ``volume`` counts contracts, ``cash_volume`` dollars. An hour
        without trades has no row unless ``fill=True``: then it repeats the
        last price with ``filled: True`` and no volume, from the first trade
        to the payout, never inside a gap. The bar in which the market paid
        out has ``payout``; its ``close`` stays the last trade.

        Walks every page by itself and stops after ``max_items`` candles;
        ``stopped_early`` then is true and ``next_cursor`` goes on (pass it
        as ``cursor``). ``gaps``, ``note`` and ``complete_until`` say what is
        missing; ``to_frame`` keeps them. Venues: Polymarket, Kalshi and
        Hyperliquid.
        """
        return self._walk(
            f"/markets/{_seg(source)}/{_seg(market_id)}/candles",
            MAX_CANDLES_PAGE,
            max_items,
            cursor,
            {"interval": interval, "start": _utc(start), "end": _utc(end), "fill": fill},
        )

    def trades(
        self,
        source: str,
        market_id: str,
        *,
        start: When | None = None,
        end: When | None = None,
        order: Literal["asc", "desc"] | None = None,
        max_items: int | None = 10_000,
        cursor: str | None = None,
    ) -> JSON:
        """Single trades of one market, from the history files.

        Without ``start`` and ``end``: the last 7 days with trades. ``order``
        is ``"desc"`` (newest first, the API's default) or ``"asc"``. Walks
        every page by itself and stops after ``max_items`` trades (see
        ``candles``). ``provisional_from`` says from when trades can still
        change. For the newest trades as they come, use ``fresh_trades`` or
        ``stream``; for whole months, ``history("trades", ...)``.
        """
        return self._walk(
            f"/markets/{_seg(source)}/{_seg(market_id)}/trades",
            MAX_TRADES_PAGE,
            max_items,
            cursor,
            {"start": _utc(start), "end": _utc(end), "order": order},
        )

    def _walk(
        self,
        path: str,
        page_limit: int,
        max_items: int | None,
        cursor: str | None,
        params: dict[str, Any],
    ) -> Any:
        """Every page of a route with ``next_cursor``, as one answer.

        ``items`` of all pages; ``gaps`` of all pages, each once; every
        different ``note``; the earliest ``complete_until`` and
        ``provisional_from``. ``pages`` counts the calls.
        """
        items: list[JSON] = []
        gaps: list[JSON] = []
        notes: list[str] = []
        first: JSON | None = None
        last: JSON = {}
        pages = 0
        earliest: dict[str, str] = {}
        while True:
            limit = page_limit
            if max_items is not None:
                limit = max(1, min(page_limit, max_items - len(items)))
            last = self.get(path, cursor=cursor, limit=limit, **params)
            pages += 1
            first = first or last
            items.extend(last.get("items") or [])
            for gap in last.get("gaps") or []:
                if gap not in gaps:
                    gaps.append(gap)
            if last.get("note") and last["note"] not in notes:
                notes.append(last["note"])
            for key in ("complete_until", "provisional_from"):
                value = last.get(key)
                if value and (key not in earliest or _moment(value) < _moment(earliest[key])):
                    earliest[key] = value
            following = last.get("next_cursor")
            if not following or following == cursor:
                break
            cursor = following
            if max_items is not None and len(items) >= max_items:
                break
        out = dict(first or {})
        out.update(
            items=items,
            gaps=gaps,
            note=" ".join(notes) or None,
            next_cursor=last.get("next_cursor"),
            pages=pages,
            stopped_early=bool(last.get("next_cursor")),
        )
        for key in ("complete_until", "provisional_from"):
            if key in out:
                out[key] = earliest.get(key)
        return out

    # ── fresh trades ────────────────────────────────────────────────────

    def fresh_trades(
        self,
        *,
        since: str | int | None = None,
        source: str | Sequence[str] | None = None,
        market_id: str | Sequence[str] | None = None,
        event_id: str | Sequence[str] | None = None,
        ticker: str | Sequence[str] | None = None,
        question_id: str | Sequence[str] | None = None,
        limit: int | None = None,
        newest: int | None = None,
    ) -> JSON:
        """One page of fresh trades (``GET /trades``), oldest first.

        Kalshi's arrive within seconds (with the buyer's side), Polymarket's
        within about 6 minutes, Hyperliquid's within seconds (without buy or
        sell); ``_meta.live`` gives each venue's delay
        and ``complete_until``. Keep ``next`` and ask again with ``since=``:
        nothing passes unseen for about 72 hours. Without ``since`` the page
        starts at the oldest entry kept, with a ``gap`` entry for a venue that
        pdata began to read later than that. ``since="now"`` starts at the
        newest entry. IDs may carry their venue (``"polymarket:516710"``);
        each filter takes a list.

        ``newest=N`` (with ``market_id`` or ``event_id``, without ``since``)
        gives the newest N trades at once and the ``next`` to follow on from.

        Entries have ``kind`` ``"trade"``, ``"replace"`` (a correction) or
        ``"gap"``, as the server sends them; ``explain(entry)`` says in one
        sentence what each means. ``TradeList`` applies them for you. An expired cursor
        raises ``PdataError`` with code ``cursor_expired`` and ``detail["cursor"]``.
        """
        return self.get(
            "/trades",
            since=since,
            source=source,
            market_id=market_id,
            event_id=event_id,
            ticker=ticker,
            question_id=question_id,
            limit=limit,
            newest=newest,
        )

    def stream(
        self,
        *,
        since: str | int | None = None,
        source: str | Sequence[str] | None = None,
        market_id: str | Sequence[str] | None = None,
        event_id: str | Sequence[str] | None = None,
        ticker: str | Sequence[str] | None = None,
        question_id: str | Sequence[str] | None = None,
        max_items: int | None = None,
        seconds: float | None = None,
        max_failures: int = 8,
    ) -> TradeStream:
        """Fresh trades as they come (``GET /trades/stream``), one entry at a time.

            for entry in pd.stream(market_id="polymarket:516710", seconds=600):
                print(explain(entry))

        It reconnects by itself and goes on from the last entry: when the server
        ends a stream (every 30 to 40 minutes), after a network error, and after
        429 or 503, waiting as long as ``Retry-After`` says (at most 15 minutes).
        Without ``since`` it starts at the newest entry. It stops after
        ``max_items`` entries, after ``seconds`` (no read waits longer), or when
        you break out of the loop. ``stream.cursor`` moves with every entry
        given: it is where to go on later. ``max_failures`` failed connections in
        a row raise ``PdataError`` (``stream_failed``) with the server's last
        sentence and ``detail["cursor"]``. A filter by ticker or question needs
        the server's map of markets: while it stays away, each try is refused
        with ``Retry-After: 60``, so the stream gives up after about
        ``max_failures`` minutes. A cursor older than 72 hours raises
        ``CursorExpired``: what lies before ``snapshot_before`` is in the
        history files. Entries are as in ``fresh_trades``. Limits: 5 streams per
        address, 20 without a filter.
        """
        filters = {
            "source": source,
            "market_id": market_id,
            "event_id": event_id,
            "ticker": ticker,
            "question_id": question_id,
        }
        return TradeStream(
            self,
            {k: v for k, v in filters.items() if v is not None},
            since=since,
            max_items=max_items,
            seconds=seconds,
            max_failures=max_failures,
        )

    # ── questions, companies, books, traders, rewards ────────────────────

    def questions(
        self,
        layer: Literal["strict", "topic"] | None = None,
        *,
        source: str | None = None,
        ticker: str | None = None,
        category: str | None = None,
        status: Literal["open", "closed", "all"] | None = None,
        sort: Literal["volume", "new", "venues"] | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> JSON:
        """One page of questions that two or more venues ask (``GET /questions``).

        ``layer="strict"`` (default): the same question; ``"topic"``: markets
        on one subject whose strike or deadline differs, never the same price.
        Each row has its venues with counts of markets, 24-hour volume and
        open interest in dollars (real money only) and tickers. Pass
        ``next_cursor`` as ``cursor`` for the next page, or use ``iter_questions``.
        """
        return self.get(
            "/questions",
            layer=layer,
            source=source,
            ticker=ticker,
            category=category,
            status=status,
            sort=sort,
            limit=limit,
            cursor=cursor,
        )

    def iter_questions(self, max_items: int | None = None, **filters: Any) -> Iterator[JSON]:
        """Every question matching ``filters`` (as ``questions``), page by page."""
        seen = 0
        cursor = filters.pop("cursor", None)
        while True:
            body = self.questions(cursor=cursor, **filters)
            for item in body.get("items") or []:
                yield item
                seen += 1
                if max_items is not None and seen >= max_items:
                    return
            following = body.get("next_cursor")
            if not following or following == cursor:
                return
            cursor = following

    def question(self, question_id: str, *, outcomes_limit: int | None = None) -> JSON:
        """One question (``prop_...`` or a member event as ``source:event_id``) with
        the price of each outcome on each venue and the rules side by side."""
        return self.get(f"/questions/{_seg(question_id)}", outcomes_limit=outcomes_limit)

    def companies(
        self,
        query: str | None = None,
        *,
        sort: Literal["volume", "markets", "name"] | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> JSON:
        """Companies that open markets are about (``GET /companies``).

        ``query`` matches a name, ticker, company ID or alias (``"Nvidia"``,
        ``"NVDA"``, ``"H100"``). Without it, only companies with an open market.
        """
        return self.get("/companies", query=query, sort=sort, limit=limit, offset=offset)

    def company(self, ticker: str, *, limit: int | None = None) -> JSON:
        """One company and its open markets, most 24-hour volume first.

        ``ticker`` is any of its tickers (``"NVDA"``, ``"GOOGL"``), ``"AAL:XLON"``
        for a listing abroad, or a company ID (``"openai"``). Each market says
        how it relates to the company (``relationship_type``), how it was found
        (``match_type``) and how sure that is (``confidence``, 0.5-1). The
        ``ticker=`` filter of ``markets``, ``events``, ``search`` and
        ``fresh_trades`` takes the same values.
        """
        return self.get(f"/companies/{_seg(ticker)}", limit=limit)

    def order_book(
        self,
        source: str,
        market_id: str,
        *,
        depth: int | None = None,
        amount_usd: float | None = None,
    ) -> JSON:
        """A market's order book, read from the venue now (kept 5 seconds).

        ``buy_yes`` and ``buy_no`` say what buying for an amount would cost
        (default $100, $1,000 and $10,000), before fees. ``live: False`` means
        the venue did not answer: then only pdata's stored best bid and ask,
        with their time. pdata keeps no past books.
        """
        return self.get(
            f"/markets/{_seg(source)}/{_seg(market_id)}/book", depth=depth, amount_usd=amount_usd
        )

    def trade_parties(self, source: str, market_id: str, *, limit: int | None = None) -> JSON:
        """The latest trades of a Polymarket market with who took and who made each:
        wallets, public names and the transaction. ``live: False``: Polymarket
        did not answer. Kalshi publishes no traders."""
        return self.get(
            f"/markets/{_seg(source)}/{_seg(market_id)}/trades/parties", limit=limit
        )

    def holders(self, source: str, market_id: str) -> JSON:
        """The largest holders of each outcome of a Polymarket market, read now."""
        return self.get(f"/markets/{_seg(source)}/{_seg(market_id)}/holders")

    def wallet(self, source: str, wallet: str) -> JSON:
        """One Polymarket wallet: its public name, latest trades and largest positions.
        Names are text chosen by strangers: escape them before you show them."""
        return self.get(f"/wallets/{_seg(source)}/{_seg(wallet)}")

    def rewards(
        self,
        *,
        source: str | None = None,
        market_id: str | None = None,
        event_id: str | None = None,
        active: bool | None = None,
        limit: int | None = None,
    ) -> JSON:
        """Rewards that venues pay now, largest daily amount first.

        ``program`` is ``"liquidity"`` (for orders waiting in the book) or
        ``"volume"`` (for trading); the amount is shared by everybody who
        qualifies. ``sources`` says when each venue's list was read.
        """
        return self.get(
            "/rewards",
            source=source,
            market_id=market_id,
            event_id=event_id,
            active=active,
            limit=limit,
        )

    # ── search, summary, news ───────────────────────────────────────────

    def search(
        self,
        q: str,
        limit: int | None = None,
        *,
        page_size: int | None = None,
        ticker: str | None = None,
        closed: bool | None = None,
    ) -> JSON:
        """Events and markets whose titles match ``q``.

        ``ticker="NVDA"`` keeps the markets about that company; the answer then
        carries a ``company`` object. ``closed=True`` also finds events that are
        over, by the titles in the history files (they have ``closed_year``).
        """
        return self.get(
            "/search/suggest", q=q, limit=limit, page_size=page_size, ticker=ticker, closed=closed
        )

    def status(self) -> StatusResponse:
        """API version, completed-cycle clocks, capabilities, coverage and hot-set freshness."""
        return self.get("/status")

    def summary(self) -> JSON:
        """Per-venue totals: open markets, events and 24h volume."""
        return self.get("/summary")

    def news_movers(self, *, limit: int | None = None, **filters: Any) -> JSON:
        """The /news feed: markets whose price moved most, scored by move and volume."""
        return self.get("/news/movers", limit=limit, **filters)

    # ── bulk files ───────────────────────────────────────────────────────

    def bulk_index(self) -> JSON:
        """The bulk-file index: each file's URL, row count, size, sha256 and time."""
        with self._open(f"{self.bulk_url}/index.json") as resp:
            return json.loads(resp.read().decode("utf-8"))

    def iter_bulk(self, kind: str, *, include_manifest: bool = False) -> Iterator[JSON]:
        """Stream a nightly bulk file, one record at a time.

        ``kind`` is ``"markets-open"``, ``"events-open"``, ``"resolved"`` or
        ``"resolved-markets"``.
        Line 1 of each file is a manifest (``{"_manifest": {...}}``) giving
        the licence and every field's meaning and unit; it is skipped unless
        ``include_manifest`` is true. Nothing is written to disk.
        """
        if kind not in BULK_KINDS:
            raise ValueError(f"kind must be one of {BULK_KINDS}, not {kind!r}")
        url = f"{self.bulk_url}/{kind}-latest.jsonl.gz"
        with self._open(url) as resp, gzip.GzipFile(fileobj=resp) as lines:
            for i, line in enumerate(lines):
                row = json.loads(line)
                if i == 0 and "_manifest" in row and not include_manifest:
                    continue
                yield row

    # ── history files ────────────────────────────────────────────────────

    def history_index(self, dataset: str | None = None, *, source: str | None = None) -> JSON:
        """What history pdata publishes as files and how far each table is complete
        (``GET /history/index``); with ``dataset``, its files too."""
        return self.get("/history/index", dataset=dataset, source=source)

    def history_volume(
        self,
        *,
        source: str | Sequence[str] | None = None,
        interval: Literal["day", "week", "month"] | None = None,
        start: When | None = None,
        end: When | None = None,
        sort: str | None = None,
        limit: int | None = None,
    ) -> JSON:
        """What each venue traded in total by day, week or month, in contracts and
        dollars. A period with missing days has ``partial: True``."""
        return self.get(
            "/history/volume",
            source=source,
            interval=interval,
            start=None if start is None else str(_utc(start))[:10],
            end=None if end is None else str(_utc(end))[:10],
            sort=sort,
            limit=limit,
        )

    def history_files(
        self,
        dataset: str,
        *,
        source: str | None = None,
        start: When | None = None,
        end: When | None = None,
        market_id: str | None = None,
    ) -> list[JSON]:
        """The published files of a table that can hold rows of this venue, span
        (``end`` not included) and market, as ``index.json`` lists them.

        Each entry has ``path``, ``url``, ``rows``, ``bytes``, ``sha256``,
        ``provisional`` (a file the final day will replace) and ``status``
        (``pass``, ``warn`` or ``unchecked``). Nothing is downloaded.
        """
        return self._history_files(self._history_index(), dataset, source, start, end, market_id)

    def history(
        self,
        dataset: str,
        *,
        source: str | None = None,
        start: When | None = None,
        end: When | None = None,
        market_id: str | None = None,
        folder: str | os.PathLike[str] = "pdata-history",
        max_bytes: int = 2_000_000_000,
    ) -> HistoryDownload:
        """Download the history files of a table into ``folder`` and check each one.

            got = pd.history("trades", source="polymarket", start="2026-12-01", end="2026-12-08")
            # duckdb.sql(f"SELECT * FROM read_parquet({got['paths']})")

        Read ``paths``, not the whole folder. Files keep their folders
        (``trades/source=polymarket/month=2026-12/...``), so DuckDB, Polars and
        pyarrow read them as one table. A file already in ``folder`` with the
        right SHA-256 is not fetched again; a download whose size or SHA-256
        differs from the index is deleted and raises. More than ``max_bytes`` in
        all raises before anything is fetched.

        When a newer file replaces an older one (the final file of a day its
        provisional one), both in the folder would count the day twice. So each call
        deletes a file that this method itself wrote into ``folder`` (it lists them
        in ``folder/.pdata-history.json``) once newer files in the folder have all
        its days, and says which in ``removed``. It deletes nothing else: a file it
        did not write, or one changed since, stays, with a warning.

        Returns ``paths`` (local files), ``files`` (their index entries),
        ``provisional`` (paths of files that the final day will replace),
        ``removed`` and ``coverage``: per venue, ``complete_until`` and the known
        ``gaps`` of the table. A span without files is missing, not without
        trading.
        """
        index = self._history_index()
        files = self._history_files(index, dataset, source, start, end, market_id)
        total = sum(int(f.get("bytes") or 0) for f in files)
        if total > max_bytes:
            raise PdataError(
                0,
                "too_large",
                f"{len(files)} files of {total:,} bytes; max_bytes is {max_bytes:,}. Narrow "
                "start, end, source or market_id, or raise max_bytes.",
            )
        root = Path(folder)
        ours = _Written(root)
        paths = []
        for file in files:
            paths.append(str(self._fetch_file(file, root)))
            ours.add(file)
        removed = ours.tidy(index, dataset)
        coverage = index.get("coverage", {}).get(dataset, {})
        return {
            "dataset": dataset,
            "paths": paths,
            "files": files,
            "provisional": [p for p, f in zip(paths, files) if f.get("provisional")],
            "coverage": {k: v for k, v in coverage.items() if source in (None, k)},
            "index_version": int(index.get("index_version") or 0),
            "removed": removed,
        }

    def _history_index(self) -> JSON:
        with self._open(f"{self.history_url}/index.json") as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _history_files(
        self,
        index: Mapping[str, Any],
        dataset: str,
        source: str | None,
        start: When | None,
        end: When | None,
        market_id: str | None,
    ) -> list[JSON]:
        tables = {str(f.get("dataset")) for f in index.get("files") or []}
        if dataset not in HISTORY_DATASETS and dataset not in tables:
            known = sorted(tables.union(HISTORY_DATASETS))
            raise ValueError(f"dataset must be one of {known}, not {dataset!r}")
        first, last = _instant(start), _instant(end)
        chosen = []
        for file in index.get("files") or []:
            if file.get("dataset") != dataset:
                continue
            if source is not None and file.get("source") not in (source, "all"):
                continue
            if market_id is not None:
                low, high = file.get("min_market_id"), file.get("max_market_id")
                if low is not None and high is not None and not low <= market_id <= high:
                    continue
            if not _overlaps(file, first, last):
                continue
            chosen.append(dict(file, url=f"{self.history_url}/{file['path']}"))
        return chosen

    def _fetch_file(self, file: Mapping[str, Any], root: Path) -> Path:
        path = str(file["path"])
        parts = path.split("/")
        unsafe = any(p in ("", ".", "..") or "\\" in p or ":" in p for p in parts)
        if path.startswith("/") or unsafe:
            raise PdataError(0, "unsafe_path", f"The index names a file outside the folder: {path}")
        target = root.joinpath(*parts)
        want, size = str(file["sha256"]), int(file["bytes"])
        if target.is_file() and target.stat().st_size == size and _sha256(target) == want:
            return target
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(target.name + ".part")
        digest = hashlib.sha256()
        try:
            with self._open(f"{self.history_url}/{path}") as resp, open(part, "wb") as out:
                for chunk in iter(lambda: resp.read(1 << 20), b""):
                    digest.update(chunk)
                    out.write(chunk)
            if part.stat().st_size != size or digest.hexdigest() != want:
                raise PdataError(
                    0,
                    "checksum_mismatch",
                    f"{path}: the download differs from the index (size or SHA-256). It was "
                    "deleted; try again later, a newer index may have replaced the file.",
                )
            part.replace(target)
        finally:
            if part.exists():
                part.unlink()
        return target


def _days_of(file: Mapping[str, Any]) -> set[date]:
    """The days that an entry of the history index has (``days``: first, last, origins)."""
    days = set()
    for first, last, *_ in file.get("days") or []:
        day = date.fromisoformat(first)
        while day <= date.fromisoformat(last):
            days.add(day)
            day += timedelta(days=1)
    return days


class _Written:
    """The files that ``Client.history`` wrote into a folder, kept in ``.pdata-history.json``
    there with their SHA-256 and their days: only these may it delete."""

    NAME = ".pdata-history.json"

    def __init__(self, root: Path) -> None:
        self.root = root
        self.list = root / self.NAME
        try:
            self.files: dict[str, dict[str, Any]] = dict(
                json.loads(self.list.read_text("utf-8"))["files"]
            )
        except (OSError, ValueError, KeyError, TypeError):
            self.files = {}

    def add(self, file: Mapping[str, Any]) -> None:
        kept = {k: file.get(k) for k in ("sha256", "dataset", "source", "days")}
        self.files[str(file["path"])] = kept
        self._save()

    def _replaced(self, old: Mapping[str, Any], index: Mapping[str, Any]) -> bool:
        """Whether every day of ``old`` is in files of the index that are here too. An index
        that is empty or cut short replaces nothing, nor does a file not yet fetched."""
        days, there = _days_of(old), set()
        for file in index.get("files") or []:
            if any(file.get(k) != old.get(k) for k in ("dataset", "source")):
                continue
            both = days & _days_of(file)
            if both and not (file["path"] in self.files and self._local(file["path"]).is_file()):
                return False
            there |= both
        return bool(days) and days == there

    def _local(self, path: str) -> Path:
        return self.root.joinpath(*path.split("/"))

    def tidy(self, index: Mapping[str, Any], dataset: str) -> list[str]:
        """Delete our files that newer ones here replace; warn of what stays."""
        named = {str(f.get("path")) for f in index.get("files") or []}
        removed, changed = [], []
        for path, old in sorted(self.files.items()):
            target = self._local(path)
            if path in named or not self._replaced(old, index):
                continue
            if target.is_file():
                if _sha256(target) != old.get("sha256"):
                    changed.append(path)
                    continue
                target.unlink()
                removed.append(str(target))
            del self.files[path]
        self._save()
        if changed:
            warnings.warn(
                f"{len(changed)} file(s) that pdata-client downloaded were changed since, and "
                f"newer files have their days; left in place: {', '.join(changed)}. Read "
                "`paths`, or delete them, before you read the folder as a whole.",
                stacklevel=3,
            )
        table = self.root / dataset
        found = (p.relative_to(self.root).as_posix() for p in table.rglob("*.parquet"))
        foreign = sorted(p for p in found if p not in self.files and p not in named)
        if foreign:
            warnings.warn(
                f"{len(foreign)} file(s) in {table} were not written by pdata-client and are "
                f"not in the index; left in place: {', '.join(foreign[:5])}. Reading the folder "
                "as a whole can count days twice: read `paths`.",
                stacklevel=3,
            )
        return removed

    def _save(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        part = self.list.with_name(self.NAME + ".part")
        part.write_text(json.dumps({"files": self.files}, indent=0, sort_keys=True), "utf-8")
        part.replace(self.list)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _overlaps(file: Mapping[str, Any], start: datetime | None, end: datetime | None) -> bool:
    """Whether a file can hold rows from ``start`` up to ``end`` (not included), as the API
    chooses them. A day of the index is taken with a day to spare on each side, since a
    Kalshi day runs in New York time."""
    if file.get("first_time") and file.get("last_time"):
        first, last = _moment(file["first_time"]), _moment(file["last_time"])
        return (start is None or last >= start) and (end is None or first < end)
    days = file.get("days") or []
    if not days:  # names and terms: no time
        return True
    spare = timedelta(days=1)
    for low, high, *_ in days:
        begins, ends = _moment(low), _moment(high)
        if (start is None or ends + 2 * spare > start) and (end is None or begins - spare < end):
            return True
    return False
