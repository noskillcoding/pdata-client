"""pdata-client's stream() against the API's real live-trades service, in-process.

Not run by the tests: it needs a checkout of the API (branch lvl/all). From its backend folder:

    PYTHONPATH=.:<client>/src ./venv/bin/python <client>/tests/fixtures/e2e_live_service.py

The service app (app.live_trades.service.make_app) runs under uvicorn on 127.0.0.1:8031 with a
real LiveStore in a temp folder. Streams live 2 seconds instead of 30 to 40 minutes, so the
client has to reconnect. A thread commits trades meanwhile, on the server's loop.
"""

import asyncio
import tempfile
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import uvicorn

import app.live_trades.service as service
from app.live_trades.classes import Market, MarketMap, write_market_map
from app.live_trades.ingest import Hub
from app.live_trades.store import Batch, LiveStore, Trade, micros

from pdata import Client, CursorExpired, TradeList

PORT = 8031
T0 = micros(datetime(2026, 12, 23, 10, tzinfo=UTC).timestamp())


class Clock:
    def __init__(self):
        self.t = datetime(2026, 12, 23, 10, 1, tzinfo=UTC).timestamp()

    def __call__(self):
        return self.t


class Live:
    def __init__(self, tmp, clock):
        self.store = LiveStore(tmp / "live", clock=clock, keep_hours=1.0)
        self.store.open()
        self.hub = Hub()
        path = tmp / "market-map.sqlite"
        write_market_map(
            path,
            [
                Market("polymarket", "0xc", "501", "77", "normal", title="P"),
                Market("kalshi", "KX-A", "KX-A", "EV-1", "normal", title="A"),
            ],
            tickers=[],
            questions=[],
        )
        self.markets = MarketMap(path)

    def health(self):
        return {"ok": True}

    def add(self, key, market="501", event="77", source="polymarket", at=T0):
        trade = Trade(source, key, market, at, 0.5, 1.0, market_id=market, event_id=event)
        if self.store.commit(Batch(source, [trade])).entries:
            self.hub.notify()


def rewrite(app):
    """As nginx: /api/v1/trades/stream -> /stream, /api/v1/trades -> /trades."""

    async def wrapped(scope, receive, send):
        if scope["type"] == "http":
            path = scope["path"].removeprefix("/api/v1")
            path = "/stream" if path == "/trades/stream" else path
            scope = dict(scope, path=path, raw_path=path.encode())
        await app(scope, receive, send)

    return wrapped


def main():
    original = service.StreamReader
    service.StreamReader = lambda *a, **k: original(*a, life=2.0, **k)
    tmp = Path(tempfile.mkdtemp())
    clock = Clock()
    live = Live(tmp, clock)
    live.add("a")
    live.add("b")
    live.add("k", market="KX-A", event="EV-1", source="kalshi")
    loop = asyncio.new_event_loop()
    server = uvicorn.Server(
        uvicorn.Config(
            rewrite(service.make_app(live)),
            host="127.0.0.1",
            port=PORT,
            log_level="warning",
            loop="asyncio",
        )
    )
    thread = threading.Thread(target=lambda: loop.run_until_complete(server.serve()), daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.05)

    def later():
        for i, wait in enumerate((0.5, 2.5, 4.5)):
            time.sleep(wait - (0.5 if i == 0 else (0.5, 2.5, 4.5)[i - 1]))
            loop.call_soon_threadsafe(live.add, f"c{i}")

    threading.Thread(target=later, daemon=True).start()
    pd = Client(f"http://127.0.0.1:{PORT}/api/v1", timeout=10)
    stream = pd.stream(since="0", market_id="polymarket:501", max_items=5, seconds=20)
    folded = TradeList()
    started = time.monotonic()
    for entry in stream:
        folded.add(entry)
        print(
            f"{time.monotonic() - started:5.2f}s n={entry['n']} kind={entry['kind']} market={entry.get('market_id')}"
        )
    print(
        "cursor",
        stream.cursor,
        "reconnects",
        stream.reconnects,
        "markets",
        [m["market_id"] for m in stream.markets],
    )
    numbers = [t["n"] for t in folded.trades]
    assert numbers == ["1", "2", "4", "5", "6"], numbers
    assert stream.reconnects >= 1, stream.reconnects
    print("filtered and in order across", stream.reconnects, "reconnects: OK")

    # An expired cursor: tidy the store as the service's own test does.
    async def add(key):
        live.add(key)

    for day in (24, 25, 26):
        clock.t = datetime(2026, 12, day, 1, tzinfo=UTC).timestamp()
        asyncio.run_coroutine_threadsafe(add(f"t{day}"), loop).result(5)
    live.store.mark_compared(
        "polymarket",
        int(datetime(2026, 12, 23, tzinfo=UTC).timestamp()),
        int(datetime(2026, 12, 24, tzinfo=UTC).timestamp()),
    )
    live.store.mark_compared(
        "kalshi",
        int(datetime(2026, 12, 23, tzinfo=UTC).timestamp()),
        int(datetime(2026, 12, 24, tzinfo=UTC).timestamp()),
    )
    print("tidied", live.store.tidy())
    try:
        list(pd.stream(since="0", max_items=1, seconds=5))
    except CursorExpired as exc:
        print("expired:", exc.cursor, exc.snapshot_before)
    else:
        raise AssertionError("no CursorExpired")
    server.should_exit = True
    thread.join(5)
    print("E2E OK")


main()
