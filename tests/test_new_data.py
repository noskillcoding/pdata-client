"""Offline tests of the parts new in 0.4, against answers made with the API's own models.

The answers in ``fixtures/made_responses.json`` are MADE, NOT RECORDED: none of these routes
was public when 0.4 was written (see ``fixtures/make_made_responses.py``).
"""

from __future__ import annotations

import hashlib
import io
import json
import tempfile
import unittest
import warnings
from email.message import Message
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

import pdata
from pdata import Client, CursorExpired, PdataError, TradeList, explain

ROOT = Path(__file__).resolve().parent.parent
MADE = json.loads((ROOT / "tests" / "fixtures" / "made_responses.json").read_text("utf-8"))


def query(url):
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


def http_error(url, code, body=None, headers=None):
    msg = Message()
    for key, value in (headers or {}).items():
        msg[key] = value
    raw = io.BytesIO(json.dumps(body or {}).encode())
    return HTTPError(url, code, "error", msg, raw)


class Stream(io.BytesIO):
    """A response whose lines come one by one, like an open stream."""

    def __init__(self, text: str) -> None:
        super().__init__(text.encode())
        self.closed_by_client = False

    def close(self):
        self.closed_by_client = True
        super().close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


class Opener:
    """Answers in turn from a list per path; records every request."""

    def __init__(self, routes):
        self.routes = {path: list(answers) for path, answers in routes.items()}
        self.requests = []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        path = urlsplit(request.full_url).path
        answers = self.routes[path]
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if callable(answer):
            answer = answer(request)
        if isinstance(answer, BaseException):
            raise answer
        if isinstance(answer, Stream):
            return answer
        if isinstance(answer, bytes):
            return Stream(answer.decode("latin-1"))
        return Stream(json.dumps(answer))

    def urls(self, path=None):
        return [r.full_url for r in self.requests if path is None or path in r.full_url]


CANDLES = "/api/v1/markets/polymarket/516710/candles"
TRADES = "/api/v1/markets/polymarket/516710/trades"


class PagesTests(unittest.TestCase):
    def test_candles_walk_every_page_and_keep_note_gaps_and_completeness(self):
        opener = Opener({CANDLES: MADE["candles"]})
        out = Client(opener=opener).candles("polymarket", "516710", "1h", fill=True)
        self.assertEqual(len(out["items"]), 4)
        self.assertEqual([i["filled"] for i in out["items"]], [False, True, False, False])
        self.assertEqual(out["items"][0]["vwap"], 0.3163)
        self.assertEqual(out["pages"], 2)
        self.assertFalse(out["stopped_early"])
        self.assertIsNone(out["next_cursor"])
        self.assertEqual(len(out["gaps"]), 1, "the same gap on two pages is one gap")
        self.assertIn("inside a gap", out["note"])
        self.assertEqual(out["complete_until"], "2026-12-28T00:00:00Z")
        first, second = (query(u) for u in opener.urls())
        self.assertEqual(first, {"interval": "1h", "fill": "true", "limit": "5000"})
        self.assertEqual(second["cursor"], "c1.516710.1766851200")
        self.assertEqual(second["fill"], "true", "every page repeats the first page's span")

    def test_candles_stop_at_the_visible_limit_and_say_so(self):
        opener = Opener({CANDLES: MADE["candles"]})
        out = Client(opener=opener).candles("polymarket", "516710", "1h", max_items=3)
        self.assertEqual(len(out["items"]), 3)
        self.assertTrue(out["stopped_early"])
        self.assertEqual(out["next_cursor"], "c1.516710.1766851200")
        self.assertEqual(query(opener.urls()[0])["limit"], "3")
        self.assertEqual(len(opener.requests), 1)

    def test_a_cursor_that_does_not_move_ends_the_walk(self):
        page = dict(MADE["candles"][0], next_cursor="same")
        opener = Opener({CANDLES: [page]})
        out = Client(opener=opener).candles("polymarket", "516710", cursor="same")
        self.assertEqual(len(opener.requests), 1)
        self.assertTrue(out["stopped_early"])

    def test_market_trades_walk_and_keep_provisional_from(self):
        opener = Opener({TRADES: MADE["market_trades"]})
        out = Client(opener=opener).trades(
            "polymarket", "516710", start="2026-12-27", end="2026-12-28T00:00:00Z"
        )
        self.assertEqual([t["quantity"] for t in out["items"]], [250.0, 40.0, 1200.0])
        self.assertEqual(out["provisional_from"], "2026-12-27T17:00:00Z")
        self.assertEqual(len(out["gaps"]), 1, "a gap named only on page two is kept")
        q = query(opener.urls()[0])
        self.assertEqual(q["start"], "2026-12-27T00:00:00Z")
        self.assertEqual(q["end"], "2026-12-28T00:00:00Z")
        self.assertEqual(q["limit"], "1000")

    def test_dates_and_datetimes_become_utc_text(self):
        from datetime import date, datetime, timedelta, timezone

        opener = Opener({TRADES: [MADE["market_trades"][1]]})
        berlin = timezone(timedelta(hours=1))
        Client(opener=opener).trades(
            "polymarket",
            "516710",
            start=date(2026, 12, 1),
            end=datetime(2026, 12, 2, 1, tzinfo=berlin),
        )
        q = query(opener.urls()[0])
        self.assertEqual((q["start"], q["end"]), ("2026-12-01T00:00:00Z", "2026-12-02T00:00:00Z"))

    def test_questions_walk_next_cursor(self):
        opener = Opener({"/api/v1/questions": MADE["questions"]})
        client = Client(opener=opener)
        rows = list(client.iter_questions(ticker="NVDA"))
        self.assertEqual(len(rows), 3)
        self.assertEqual(query(opener.urls()[1])["cursor"], "q.2")
        self.assertEqual(query(opener.urls()[1])["ticker"], "NVDA")
        client.questions(layer="topic", limit=5)
        self.assertEqual(query(opener.urls()[2]), {"layer": "topic", "limit": "5"})


class RoutesTests(unittest.TestCase):
    def test_new_one_call_routes_ask_the_right_paths(self):
        opener = Opener(
            {
                "/api/v1/companies": [MADE["companies"]],
                "/api/v1/companies/NVDA": [MADE["company"]],
                "/api/v1/companies/AAL%3AXLON": [MADE["company"]],
                "/api/v1/rewards": [MADE["rewards"]],
                "/api/v1/markets/polymarket/516710/book": [MADE["order_book"]],
                "/api/v1/markets/polymarket/516710/holders": [MADE["holders"]],
                "/api/v1/markets/polymarket/516710/trades/parties": [MADE["trade_parties"]],
                "/api/v1/wallets/polymarket/0xabc": [MADE["wallet"]],
                "/api/v1/questions/prop_fed_2027_01_cut": [{"question_id": "x"}],
                "/api/v1/search/suggest": [{"events": []}],
                "/api/v1/history/index": [{"tables": []}],
                "/api/v1/history/volume": [{"items": []}],
                "/api/v1/markets/batch": [{"items": []}],
                "/api/v1/events/polymarket/23656/history": [{"series": []}],
            }
        )
        pd = Client(opener=opener)
        self.assertEqual(pd.companies("nvidia")["items"][0]["ticker"], "NVDA")
        self.assertEqual(pd.company("NVDA")["markets"][0]["event_type"], "earnings")
        pd.company("AAL:XLON")
        self.assertEqual(pd.rewards(source="polymarket")["items"][0]["program"], "liquidity")
        self.assertEqual(pd.order_book("polymarket", "516710", amount_usd=100)["best_ask"], 0.36)
        self.assertEqual(len(pd.holders("polymarket", "516710")["outcomes"]), 2)
        parties = pd.trade_parties("polymarket", "516710", limit=5)
        self.assertEqual(parties["transactions"][0]["parties"][1]["role"], "maker")
        pd.wallet("polymarket", "0xabc")
        pd.question("prop_fed_2027_01_cut")
        pd.search("nvidia", ticker="NVDA", closed=True)
        pd.history_index("trades", source="polymarket")
        pd.history_volume(interval="week")
        pd.markets_batch(["polymarket:1"], include_archived=True)
        pd.event_history("polymarket", "23656", range="90d", interval="1h", price="both")
        q = {urlsplit(u).path: query(u) for u in opener.urls()}
        self.assertEqual(q["/api/v1/companies"], {"query": "nvidia"})
        self.assertEqual(q["/api/v1/markets/polymarket/516710/book"], {"amount_usd": "100"})
        self.assertEqual(
            q["/api/v1/search/suggest"], {"q": "nvidia", "ticker": "NVDA", "closed": "true"}
        )
        self.assertEqual(q["/api/v1/history/index"], {"dataset": "trades", "source": "polymarket"})
        self.assertEqual(q["/api/v1/markets/batch"]["include_archived"], "true")
        self.assertEqual(q["/api/v1/events/polymarket/23656/history"]["price"], "both")

    def test_error_keeps_detail_and_reads_the_live_services_error_key(self):
        url = "https://api.pdata.world/api/v1/trades"
        opener = Opener({"/api/v1/trades": [http_error(url, 410, MADE["fresh_trades_expired"])]})
        with self.assertRaises(PdataError) as ctx:
            Client(opener=opener).fresh_trades(since="90")
        self.assertEqual(ctx.exception.code, "cursor_expired")
        self.assertEqual(ctx.exception.detail["cursor"], "90")
        self.assertEqual(
            Client._error(http_error(url, 429, {"error": "Too many"})).message, "Too many"
        )


class FreshTradesTests(unittest.TestCase):
    def test_a_page_explains_corrections_and_gaps(self):
        opener = Opener({"/api/v1/trades": [MADE["fresh_trades"]]})
        page = Client(opener=opener).fresh_trades(source=["polymarket", "hyperliquid"], since=103)
        kinds = [e["kind"] for e in page["entries"]]
        self.assertEqual(kinds, ["trade", "trade", "replace", "gap"])
        self.assertIn("do not add these on top", explain(page["entries"][2]))
        self.assertIn("Missing is not zero", explain(page["entries"][3]))
        self.assertEqual(page["next"], "107")
        self.assertEqual(
            query(opener.urls()[0]), {"source": "polymarket,hyperliquid", "since": "103"}
        )

    def test_trade_list_applies_a_correction_and_closes_a_filled_gap(self):
        entries = MADE["fresh_trades"]["entries"]
        folded = TradeList(entries)
        polymarket = [t for t in folded.trades if t["source"] == "polymarket"]
        # The trade of 11:52:03 (120 contracts) is replaced by two of 100 and 20.
        self.assertEqual([t["quantity"] for t in polymarket], [100.0, 20.0])
        self.assertEqual(len(folded.trades), 3, "the hyperliquid trade is outside the correction")
        self.assertEqual([g["state"] for g in folded.open_gaps], ["open"])
        self.assertEqual(folded.cursor, "107")
        filled = dict(entries[3], n="109", state="filled", to="2026-12-28T12:01:00Z")
        folded.add(filled)
        self.assertEqual(folded.open_gaps, [])
        folded.add(entries[0])
        self.assertEqual(len(folded.trades), 3, "an entry given twice counts once")

    def test_an_empty_correction_removes_the_span(self):
        trade, _, replace, _ = MADE["fresh_trades"]["entries"]
        folded = TradeList([trade, dict(replace, trades=[])])
        self.assertEqual(folded.trades, [])
        self.assertIn("no trades", explain(dict(replace, trades=[])))
        # `taker_side` is the outcome the taker ended up holding, not the one traded.
        for side, action, words in (
            ("yes", "buy", "bought the first"),
            ("no", "sell", "sold the first"),
            ("no", "buy", "bought the second"),
            ("yes", "sell", "sold the second"),
        ):
            sale = {"kind": "trade", "taker_side": side, "taker_action": action}
            self.assertIn(words, explain(sale))
        self.assertNotIn("The taker", explain({"kind": "trade", "taker_side": "yes"}))

    def test_explain_names_lost_and_filled_gaps(self):
        gap = MADE["fresh_trades"]["entries"][3]
        self.assertIn(
            "daily history file", explain(dict(gap, state="lost", to="2026-12-28T12:00:00Z"))
        )
        self.assertIn("read after all", explain(dict(gap, state="filled")))
        self.assertIn("from 2026-12-28T11:56:00Z on", explain(gap))


def sse_opener(*answers, page=None):
    routes = {"/api/v1/trades/stream": list(answers)}
    routes["/api/v1/trades"] = [page or MADE["fresh_trades_tail"]]
    return Opener(routes)


class StreamTests(unittest.TestCase):
    def setUp(self):
        sleep = patch("pdata.live.time.sleep")
        self.sleep = sleep.start()
        self.addCleanup(sleep.stop)

    def headers(self, opener):
        return [
            (query(r.full_url).get("since"), r.get_header("Last-event-id"))
            for r in opener.requests
            if "/trades/stream" in r.full_url
        ]

    def test_resumes_after_reconnect_and_after_a_silent_end(self):
        s1, s2, s3 = MADE["stream"]
        opener = sse_opener(Stream(s1), Stream(s2), Stream(s3))
        stream = Client(opener=opener).stream(
            since="103", market_id="polymarket:516710", max_items=5
        )
        got = list(stream)
        self.assertEqual([e["n"] for e in got], ["104", "106", "107", "108", "109"])
        self.assertEqual([e["kind"] for e in got], ["trade", "replace", "gap", "trade", "gap"])
        # Each new connection starts after the last entry given, in the header and the query.
        self.assertEqual(self.headers(opener), [("103", "103"), ("106", "106"), ("108", "108")])
        self.assertEqual(stream.cursor, "109")
        self.assertEqual(stream.reconnects, 2)
        self.assertEqual(stream.markets[0]["market_id"], "516710")
        self.assertEqual(self.sleep.call_args_list[0].args, (1.0,), "retry: 1000 of the server")
        self.assertEqual(self.sleep.call_args_list[1].args, (2.0,), "a silent end waits a little")
        self.assertEqual(opener.requests[0].get_header("Accept"), "text/event-stream")

    def test_a_keep_alive_moves_the_cursor(self):
        text = ": still here\nid: 120\n\n"
        opener = sse_opener(Stream(text), Stream(MADE["stream"][2]))
        stream = Client(opener=opener).stream(since="110", max_items=1)
        self.assertEqual([e["n"] for e in stream], ["109"])
        self.assertEqual(self.headers(opener)[1], ("120", "120"))

    def test_without_since_it_asks_where_now_is_first(self):
        page = dict(MADE["fresh_trades_tail"], entries=[MADE["fresh_trades"]["entries"][0]])
        opener = sse_opener(Stream(MADE["stream"][2]), page=page)
        got = list(Client(opener=opener).stream(source="polymarket", max_items=2))
        self.assertEqual([e["n"] for e in got], ["104", "109"])
        first = query(opener.requests[0].full_url)
        self.assertEqual((first["since"], first["source"]), ("now", "polymarket"))
        self.assertEqual(self.headers(opener), [("107", "107")])

    def test_waits_as_429_and_503_say_then_goes_on(self):
        url = "https://api.pdata.world/api/v1/trades/stream"
        opener = sse_opener(
            http_error(url, 429, {"error": "Too many streams"}, {"Retry-After": "60"}),
            http_error(url, 503, {"code": "live_trades_unavailable"}, {"Retry-After": "7"}),
            Stream(MADE["stream"][2]),
        )
        got = list(Client(opener=opener).stream(since="108", max_items=1))
        self.assertEqual(got[0]["state"], "filled")
        self.assertEqual([c.args[0] for c in self.sleep.call_args_list], [60.0, 7.0])

    def test_network_errors_are_retried_then_raised(self):
        opener = sse_opener(URLError("down"))
        stream = Client(opener=opener).stream(since="1", max_failures=2)
        with self.assertRaises(URLError):
            list(stream)
        self.assertEqual(len(self.headers(opener)), 3)
        self.assertEqual(stream.cursor, "1")

    def test_an_expired_cursor_is_said_not_skipped(self):
        url = "https://api.pdata.world/api/v1/trades/stream"
        opener = sse_opener(http_error(url, 410, MADE["stream_410"]))
        with self.assertRaises(CursorExpired) as ctx:
            list(Client(opener=opener).stream(since="5"))
        self.assertEqual(ctx.exception.cursor, "200")
        self.assertEqual(ctx.exception.snapshot_before, "2026-12-25T12:00:00Z")
        opener = sse_opener(Stream(MADE["stream_expired_event"]))
        with self.assertRaises(CursorExpired):
            list(Client(opener=opener).stream(since="5"))

    def test_a_part_that_is_off_is_an_error_at_once(self):
        url = "https://api.pdata.world/api/v1/trades/stream"
        opener = sse_opener(http_error(url, 404, {"code": "not_found", "message": "off"}))
        with self.assertRaises(PdataError) as ctx:
            list(Client(opener=opener).stream(since="5"))
        self.assertEqual(ctx.exception.code, "not_found")
        self.sleep.assert_not_called()

    def test_close_ends_the_connection(self):
        s1 = Stream(MADE["stream"][0])
        opener = sse_opener(s1)
        with Client(opener=opener).stream(since="103") as stream:
            entry = next(iter(stream))
        self.assertEqual(entry["n"], "104")
        self.assertTrue(s1.closed_by_client)


class HistoryFilesTests(unittest.TestCase):
    def opener(self, bodies=None):
        bodies = bodies or MADE["history_bodies"]
        routes = {"/v1/index.json": [MADE["history_index"]]}
        for path, body in bodies.items():
            routes[f"/v1/{path}"] = [body.encode()]
        return Opener(routes)

    def test_history_files_choose_by_table_span_and_market(self):
        pd = Client(opener=self.opener())
        files = pd.history_files(
            "trades", source="polymarket", start="2026-12-27", end="2026-12-28"
        )
        self.assertEqual([f["period"] for f in files], ["2026-12-27"])
        self.assertEqual(files[0]["url"], "https://data.pdata.world/v1/" + files[0]["path"])
        both = pd.history_files("trades", source="polymarket")
        self.assertEqual(len(both), 2)
        self.assertEqual(pd.history_files("trades", source="kalshi"), [])
        self.assertEqual(pd.history_files("trades", market_id="05"), [], "outside min/max as text")
        with self.assertRaises(ValueError):
            pd.history_files("trade")

    def test_history_downloads_checks_and_reuses_files(self):
        with tempfile.TemporaryDirectory() as folder:
            opener = self.opener()
            pd = Client(opener=opener)
            out = pd.history("trades", source="polymarket", folder=folder)
            self.assertEqual(len(out["paths"]), 2)
            for path in out["paths"]:
                self.assertTrue(Path(path).is_file())
                self.assertTrue(path.startswith(folder))
            self.assertEqual(len(out["provisional"]), 1)
            self.assertEqual(
                out["coverage"]["polymarket"]["complete_until"], "2026-12-27T00:00:00Z"
            )
            self.assertEqual(len(out["coverage"]["polymarket"]["gaps"]), 1)
            asked = len(opener.requests)
            pd.history("trades", source="polymarket", folder=folder)
            self.assertEqual(len(opener.requests), asked + 1, "only the index again")

    def test_a_file_that_differs_from_the_index_is_refused_and_removed(self):
        bad = dict(MADE["history_bodies"])
        bad["trades/source=polymarket/month=2026-12/day-26-part-0-r1.parquet"] = (
            "PAR1 changed!! PAR1"
        )
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(PdataError) as ctx:
                Client(opener=self.opener(bad)).history("trades", folder=folder, end="2026-12-27")
            self.assertEqual(ctx.exception.code, "checksum_mismatch")
            self.assertEqual([p for p in Path(folder).rglob("*") if p.is_file()], [])

    def test_too_many_bytes_are_refused_before_any_download(self):
        opener = self.opener()
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(PdataError) as ctx:
                Client(opener=opener).history("trades", folder=folder, max_bytes=10)
        self.assertEqual(ctx.exception.code, "too_large")
        self.assertEqual(len(opener.requests), 1)

    def test_a_path_outside_the_folder_is_refused(self):
        index = json.loads(json.dumps(MADE["history_index"]))
        index["files"][0]["path"] = "../escape.parquet"
        opener = Opener({"/v1/index.json": [index]})
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(PdataError):
                Client(opener=opener).history("trades", folder=folder, end="2026-12-27")


class FrameTests(unittest.TestCase):
    def test_without_pandas_the_message_says_what_to_install(self):
        with patch.dict("sys.modules", {"pandas": None}):
            with self.assertRaises(ImportError) as ctx:
                pdata.to_frame({"items": []})
        self.assertIn("pip install pandas", str(ctx.exception))

    @unittest.skipUnless(__import__("importlib").util.find_spec("pandas"), "pandas not installed")
    def test_a_frame_keeps_gaps_note_and_completeness(self):
        answer = dict(MADE["candles"][1], gaps=MADE["candles"][1]["gaps"])
        with warnings.catch_warnings(record=True) as seen:
            warnings.simplefilter("always")
            frame = pdata.to_frame(answer)
        self.assertEqual(frame.attrs["complete_until"], "2026-12-28T00:00:00Z")
        self.assertEqual(len(frame.attrs["gaps"]), 1)
        self.assertIn("gap", str(seen[0].message))
        page = MADE["fresh_trades"]
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            trades = pdata.to_frame(page)
        self.assertEqual(len(trades), 3)
        self.assertIn("taker_wallet", trades.columns)


class ReadmeTests(unittest.TestCase):
    def test_every_method_the_readme_calls_exists(self):
        import re

        text = (ROOT / "README.md").read_text("utf-8")
        called = set(re.findall(r"\bpd\.([a-z_]+)\(", text))
        self.assertGreaterEqual(len(called), 15)
        self.assertEqual(sorted(n for n in called if not hasattr(Client, n)), [])
        self.assertIn("are made up to\nshow the shape", text)
        self.assertIn("API 2.33.0", text)


class ShapeTests(unittest.TestCase):
    def test_the_made_answers_say_they_are_made(self):
        self.assertTrue(MADE["_made"].startswith("MADE, NOT RECORDED"))

    def test_the_index_checksums_match_the_made_files(self):
        sums = {f["path"]: f["sha256"] for f in MADE["history_index"]["files"]}
        for path, body in MADE["history_bodies"].items():
            self.assertEqual(hashlib.sha256(body.encode()).hexdigest(), sums[path])


if __name__ == "__main__":
    unittest.main()
