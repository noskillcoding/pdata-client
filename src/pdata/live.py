"""Fresh trades as they come: the live stream, and a list that applies corrections.

``Client.stream()`` returns a ``TradeStream``. Iterate over it to get the entries of
``GET /api/v1/trades/stream`` one by one, oldest first. It reconnects by itself: when the server
ends a stream (every 30 to 40 minutes), after a network error, and after 429 or 503 (it waits
as long as ``Retry-After`` says). It always goes on from the last entry it gave you, so nothing
is missed and nothing comes twice.

Every entry is a dict with ``kind``:

- ``"trade"``: one trade.
- ``"replace"``: a correction. Every trade of ``source`` from ``from`` to ``to`` is now the
  list in ``trades`` (which may be empty). Drop what you hold in that span, then add these.
- ``"gap"``: trades of ``source`` from ``from`` to ``to`` may be missing (``state="open"``),
  came after all (``"filled"``) or come only with the venue's daily file (``"lost"``). A gap
  is not a span without trades.

Entries are given as the server sends them. ``explain(entry)`` says in one plain sentence
what an entry means and what to do with it. ``TradeList`` does it for you: it keeps the
trades as they stand after every correction, and the gaps that are still open.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterable, Iterator, Mapping
from datetime import datetime, timezone
from http.client import HTTPException
from typing import TYPE_CHECKING, Any
from urllib.error import HTTPError, URLError
from urllib.request import Request

from .errors import CursorExpired, PdataError

if TYPE_CHECKING:
    from .client import Client

JSON = dict[str, Any]
ENTRY_KINDS = ("trade", "replace", "gap")
#: Seconds the server's own hints default to (it sends `Retry-After: 60` with 429 and 503).
_DEFAULT_WAIT = 60.0
#: No wait between two connections is longer than this, whatever a header says.
_LONGEST_WAIT = 900.0
#: The server sends a keep-alive line every 15 seconds; a read that waits longer than this
#: counts as a broken connection.
STREAM_READ_TIMEOUT = 60.0


_FRACTION = re.compile(r"\.(\d+)")


def parse_time(text: Any) -> datetime:
    """An ISO 8601 time of the API as an aware datetime (UTC when it names no zone).

    The API cuts trailing zeros of a fraction (``10:00:00.5Z``); Python before 3.11 reads only
    3 or 6 digits, so the fraction is brought to 6 here.
    """
    value = str(text).replace("Z", "+00:00")
    value = _FRACTION.sub(lambda m: "." + m.group(1)[:6].ljust(6, "0"), value, count=1)
    moment = datetime.fromisoformat(value)
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def explain(entry: Mapping[str, Any]) -> str:
    """One plain sentence on what an entry of fresh trades means and what to do with it."""
    kind, source = entry.get("kind"), entry.get("source")
    if kind == "trade":
        side, action = entry.get("taker_side"), entry.get("taker_action")
        first = None if side is None or action is None else (side == "yes") == (action == "buy")
        did = (
            ""
            if first is None
            else (
                f" The taker {'bought' if action == 'buy' else 'sold'} the "
                f"{'first' if first else 'second'} outcome."
            )
        )
        return (
            f"Trade on {source}, market {entry.get('market_id')}, at {entry.get('traded_at')}: "
            f"{entry.get('quantity')} contracts at {entry.get('price')} (price of the first "
            f"outcome), {entry.get('status')}.{did}"
        )
    start, end = entry.get("from"), entry.get("to")
    if kind == "replace":
        count = len(entry.get("trades") or [])
        now = f"the {count} trades in `trades`" if count else "nothing: there were no trades"
        return (
            f"Correction: every {source} trade from {start} to {end} (end not included) is "
            f"now {now}. Remove the {source} trades you hold in that span first; do not add "
            "these on top of them."
        )
    if kind == "gap":
        state, gap_id = entry.get("state"), entry.get("gap_id")
        span = f"from {start} on" if end is None else f"from {start} to {end}"
        if state == "filled":
            return (
                f"Gap {gap_id} on {source} {span} is closed: its trades were read after all "
                "and have come in this series."
            )
        if state == "lost":
            return (
                f"Gap {gap_id}: the {source} trades {span} will not come here; they will be in "
                "the venue's daily history file. Until then the span is incomplete, not empty."
            )
        why = f" ({entry.get('reason')})" if entry.get("reason") else ""
        later = (
            "A later entry with the same gap_id says when it ends"
            if end is None
            else "A later entry with the same gap_id says whether they came"
        )
        return (
            f"Gap {gap_id}: {source} trades {span} may be missing{why}. Missing is not zero. "
            f"{later}."
        )
    return f"Entry of kind {kind!r}, which this client does not know."


class TradeList:
    """Fresh trades folded as the server means them: corrections applied, gaps kept.

        trades = TradeList()
        for entry in pd.stream(market_id="polymarket:516710", max_items=100):
            trades.add(entry)
        trades.trades      # oldest first, every correction applied
        trades.open_gaps   # spans that may still miss trades: not spans without trades
        trades.cursor      # give it as since= to go on later

    It keeps every trade it is given: for a long run, read ``trades`` and start a new list.
    Trades may share a number (those of one correction on a page with ``newest``) or have
    none; each is kept. Only an entry read again in a later call, after a break or the same
    page given twice, is left out.
    """

    def __init__(self, entries: Iterable[Mapping[str, Any]] = ()) -> None:
        self._trades: list[JSON] = []
        self._sorted = True
        self._numbers: set[str] = set()
        self.gaps: dict[str, JSON] = {}
        self.cursor: str | None = None
        self.corrections = 0
        self.extend(entries)

    def extend(self, entries: Iterable[Mapping[str, Any]]) -> None:
        """Fold one page (or one call's worth) of entries, in their order."""
        new: set[str] = set()
        for entry in entries:
            self._add(entry, new)
        self._numbers |= new

    def add(self, entry: Mapping[str, Any]) -> None:
        """Fold one entry, as the stream gives them."""
        self.extend((entry,))

    def _add(self, entry: Mapping[str, Any], new: set[str]) -> None:
        kind = entry.get("kind")
        if entry.get("n") is not None:
            self.cursor = str(entry["n"])
        if kind == "trade":
            if entry.get("n") is not None:
                number = str(entry["n"])
                if number in self._numbers:
                    return  # read before, in an earlier call
                new.add(number)
            self._trades.append(dict(entry))
            self._sorted = False
        elif kind == "replace":
            source, start, end = (
                entry.get("source"),
                parse_time(entry["from"]),
                parse_time(entry["to"]),
            )
            self._trades = [
                t
                for t in self._trades
                if t.get("source") != source or not start <= parse_time(t["traded_at"]) < end
            ]
            for trade in entry.get("trades") or []:
                self._trades.append({"source": source, **trade, "n": entry.get("n")})
            self._sorted = False
            self.corrections += 1
        elif kind == "gap":
            if entry.get("state") == "filled":
                self.gaps.pop(str(entry.get("gap_id")), None)
            else:
                self.gaps[str(entry.get("gap_id"))] = dict(entry)

    @property
    def trades(self) -> list[JSON]:
        """Every trade as it stands now, oldest first."""
        if not self._sorted:
            self._trades.sort(key=lambda t: parse_time(t["traded_at"]))
            self._sorted = True
        return list(self._trades)

    @property
    def open_gaps(self) -> list[JSON]:
        """Gaps not filled: ``open`` ones, and ``lost`` ones that only the daily file closes."""
        return list(self.gaps.values())

    def __len__(self) -> int:
        return len(self._trades)


def _sse_blocks(lines: Iterator[bytes]) -> Iterator[tuple[str | None, str, str | None, str]]:
    """(id, event, retry, data) per block of server-sent events; id None when the block has
    none. Comment lines (`: ...`) are skipped; a block of only an `id:` still moves the id."""
    event_id: str | None = None
    retry: str | None = None
    data: list[str] = []
    event, seen = "message", False
    for raw in lines:
        line = raw.decode("utf-8").rstrip("\r\n")
        if not line:
            if seen:
                yield event_id, event, retry, "\n".join(data)
            event_id, event, data, retry, seen = None, "message", [], None, False
            continue
        if line.startswith(":"):
            continue
        name, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value
        seen = True
        if name == "event":
            event = value
        elif name == "data":
            data.append(value)
        elif name == "id" and "\0" not in value:
            event_id = value
        elif name == "retry" and value.isdigit():
            retry = value
    # A block cut off by the end of the connection is not dispatched (as in a browser).


class TradeStream:
    """The live stream of fresh trades; see ``Client.stream``.

    ``cursor`` is the delivery number of the last entry given (or of the server's last
    keep-alive): keep it to go on later with ``since=``. ``markets`` is the list of markets
    the filter names, as the server last sent it. ``reconnects`` counts the new connections.
    """

    def __init__(
        self,
        client: Client,
        filters: Mapping[str, Any],
        *,
        since: str | int | None,
        max_items: int | None,
        seconds: float | None,
        max_failures: int,
    ) -> None:
        self._client = client
        self._filters = dict(filters)
        self.cursor: str | None = None if since is None else str(since)
        self.max_items = max_items
        self.seconds = seconds
        self.max_failures = max_failures
        self.markets: list[JSON] = []
        self.all_markets = False
        self.reconnects = 0
        self.given = 0
        self._response: Any = None
        self._closed = False

    def __enter__(self) -> TradeStream:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        """Stop; the connection is closed. ``cursor`` stays where it was."""
        self._closed = True
        if self._response is not None:
            self._response.close()
            self._response = None

    def __iter__(self) -> Iterator[JSON]:
        ends = None if self.seconds is None else time.monotonic() + self.seconds
        failures = 0
        said = ""  # the server's last sentence, for the error when it gives up
        try:
            while not self._closed:
                if self._done(ends):
                    return
                wait: float = 0.0
                try:
                    if self.cursor is None:
                        # Where "now" is, exactly: a break before the first entry misses nothing.
                        page = self._now_page(ends)
                        for entry in page.get("entries") or []:
                            if not self._take(entry):
                                return
                            self.cursor = str(entry.get("n", self.cursor))
                            yield entry
                        self.cursor = str(page["next"])
                        failures = 0
                        continue
                    self._response = self._connect(ends)
                    for event_id, event, retry, data in _sse_blocks(iter(self._readline, b"")):
                        failures = 0
                        if event_id:
                            self.cursor = event_id
                        if event in ENTRY_KINDS:
                            entry = json.loads(data)
                            if not self._take(entry):
                                return
                            self.cursor = str(entry.get("n", self.cursor))
                            yield entry
                        elif event == "markets":
                            body = json.loads(data)
                            self.markets = list(body.get("markets") or [])
                            self.all_markets = bool(body.get("all_markets"))
                        elif event == "reconnect":
                            wait = int(retry or 1000) / 1000
                            break
                        elif event == "expired":
                            body = json.loads(data)
                            raise CursorExpired(body.get("cursor"), body.get("snapshot_before"))
                        elif event == "map-unavailable":
                            wait = _DEFAULT_WAIT
                            break
                        if self._done(ends):
                            return
                    else:  # the connection ended without a word: try again soon
                        failures += 1
                        wait = min(2.0**failures, 60.0)
                except HTTPError as err:
                    wait, said = self._refused(err)
                    failures += 1
                except (URLError, OSError, HTTPException):
                    failures += 1
                    wait = min(2.0**failures, 60.0)
                    if failures > self.max_failures:
                        raise
                finally:
                    if self._response is not None:
                        self._response.close()
                        self._response = None
                if self._closed or self._done(ends):
                    return
                if failures > self.max_failures:
                    raise PdataError(
                        0,
                        "stream_failed",
                        f"The stream broke {failures} times in a row; go on later with "
                        f"since={self.cursor!r}.{' The server said: ' + said if said else ''}",
                        {"cursor": self.cursor},
                    )
                if ends is not None and time.monotonic() + wait >= ends:
                    return
                time.sleep(wait)
                self.reconnects += 1
        finally:
            self._closed = True

    def _take(self, entry: Mapping[str, Any]) -> bool:
        """Count one entry; False when the caller's limit is already reached."""
        if self.max_items is not None and self.given >= self.max_items:
            return False
        self.given += 1
        return True

    def _done(self, ends: float | None) -> bool:
        if self.max_items is not None and self.given >= self.max_items:
            return True
        return ends is not None and time.monotonic() >= ends

    def _readline(self) -> bytes:
        response = self._response
        return b"" if response is None else response.readline()

    def _timeout(self, ends: float | None) -> float:
        """Seconds a read may wait: never past ``seconds``."""
        longest = max(self._client.timeout, STREAM_READ_TIMEOUT)
        return longest if ends is None else max(0.1, min(longest, ends - time.monotonic()))

    def _headers(self, accept: str) -> dict[str, str]:
        return {"User-Agent": self._client.user_agent, "Accept": accept}

    def _now_page(self, ends: float | None) -> JSON:
        """``/trades?since=now`` with the filters; its refusals are handled as the stream's."""
        from .client import _encode

        params = dict(self._filters, since="now", limit=1000)
        url = f"{self._client.base_url}/trades?{_encode(params)}"
        request = Request(url, headers=self._headers("application/json"))
        with self._client._opener(request, timeout=self._timeout(ends)) as resp:
            page: JSON = json.loads(resp.read().decode("utf-8"))
        return page

    def _connect(self, ends: float | None) -> Any:
        from .client import _encode

        params = dict(self._filters)
        params["since"] = self.cursor
        headers = self._headers("text/event-stream")
        headers["Cache-Control"] = "no-cache"
        if self.cursor is not None:
            headers["Last-Event-ID"] = self.cursor
        url = f"{self._client.base_url}/trades/stream?{_encode(params)}"
        return self._client._opener(Request(url, headers=headers), timeout=self._timeout(ends))

    def _refused(self, err: HTTPError) -> tuple[float, str]:
        """How long to wait after a refusal, and what the server said; raises when waiting
        does not help."""
        from .client import Client, _retry_delay

        if err.code in (429, 500, 502, 503, 504):
            header = err.headers.get("Retry-After") if err.headers else None
            body = _body(err)
            said = str(body.get("message") or body.get("error") or "")
            wait = _retry_delay(header, 0) if header else _DEFAULT_WAIT
            return min(wait, _LONGEST_WAIT), said
        if err.code == 410:
            body = _body(err)
            detail = body.get("detail") or {}
            raise CursorExpired(
                body.get("cursor") or detail.get("cursor"),
                body.get("snapshot_before") or detail.get("snapshot_before"),
            ) from None
        raise Client._error(err) from None


def _body(err: HTTPError) -> JSON:
    try:
        body = json.loads(err.read().decode("utf-8")) if err.fp is not None else {}
    except (ValueError, OSError):
        body = {}
    finally:
        if err.fp is not None:
            err.close()
    return body if isinstance(body, dict) else {}
