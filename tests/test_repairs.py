"""Repairs after the review of 0.4 (reports/REVIEW-CLIENT.md): each fault is one test here.

The answers are made, not recorded (see fixtures/make_made_responses.py).
"""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError

from test_new_data import MADE, Opener, Stream, http_error, query

from pdata import Client, PdataError, TradeList, explain

URL = "https://api.pdata.world/api/v1"


def trade(n, at, **more):
    row = {"kind": "trade", "n": n, "source": "hyperliquid", "market_id": "@1", "price": 0.5}
    row.update(traded_at=at, quantity=1.0, **more)
    return row


class CutFractions(unittest.TestCase):
    """B1: the live store cuts trailing zeros (`.5Z`, `.12Z`); Python 3.9 and 3.10 refuse them
    in `fromisoformat` unless the client pads them."""

    def test_trade_list_reads_cut_fractions(self):
        folded = TradeList(
            [
                trade("1", "2026-12-28T10:00:00.12Z"),
                trade("2", "2026-12-28T10:00:00.5Z"),
                trade("3", "2026-12-28T10:00:00.123456789Z"),
            ]
        )
        self.assertEqual([t["n"] for t in folded.trades], ["1", "3", "2"])
        replace = {
            "kind": "replace",
            "n": "4",
            "source": "hyperliquid",
            "from": "2026-12-28T10:00:00.2Z",
            "to": "2026-12-28T10:00:01Z",
            "trades": [],
        }
        folded.add(replace)
        self.assertEqual([t["n"] for t in folded.trades], ["1", "3"])

    def test_pages_and_index_read_cut_fractions(self):
        one, two = (json.loads(json.dumps(p)) for p in MADE["candles"])
        one["complete_until"] = "2026-12-28T00:00:00.5Z"
        two["complete_until"] = "2026-12-27T23:00:00.25Z"
        opener = Opener({"/api/v1/markets/polymarket/516710/candles": [one, two]})
        out = Client(opener=opener).candles("polymarket", "516710")
        self.assertEqual(out["complete_until"], "2026-12-27T23:00:00.25Z")
        index = json.loads(json.dumps(MADE["history_index"]))
        index["files"][0]["last_time"] = "2026-12-26T23:59:58.5+00:00"
        pd = Client(opener=Opener({"/v1/index.json": [index]}))
        self.assertEqual(len(pd.history_files("trades", start="2026-12-26T12:00:00.1Z")), 2)


class SameNumber(unittest.TestCase):
    """B2: equal or missing `n` is no reason to drop a trade; only an entry read again is."""

    def test_trades_of_one_correction_share_its_number_on_a_newest_page(self):
        page = [
            trade("40", "2026-12-28T10:00:01Z"),
            trade("40", "2026-12-28T10:00:02Z"),
            trade("41", "2026-12-28T10:00:03Z"),
        ]
        self.assertEqual(len(TradeList(page).trades), 3)

    def test_trades_without_a_number_are_all_kept(self):
        self.assertEqual(len(TradeList([trade(None, "2026-12-28T10:00:01Z")] * 2).trades), 2)

    def test_the_same_page_read_twice_counts_once(self):
        page = [trade("40", "2026-12-28T10:00:01Z"), trade("40", "2026-12-28T10:00:02Z")]
        folded = TradeList(page)
        folded.extend(page)
        self.assertEqual(len(folded.trades), 2)
        folded.add(trade("40", "2026-12-28T10:00:01Z"))
        self.assertEqual(len(folded.trades), 2)
        folded.add(trade("41", "2026-12-28T10:00:03Z"))
        self.assertEqual(len(folded.trades), 3)


class CorrectionSpan(unittest.TestCase):
    """S3 1 and 2: a correction covers `from`, not `to`."""

    def test_from_is_in_the_span_and_to_is_not(self):
        at_from = trade("1", "2026-12-28T10:00:00Z")
        at_to = trade("2", "2026-12-28T10:01:00Z")
        replace = {
            "kind": "replace",
            "n": "3",
            "source": "hyperliquid",
            "from": "2026-12-28T10:00:00Z",
            "to": "2026-12-28T10:01:00Z",
            "trades": [],
        }
        folded = TradeList([at_from, at_to, replace])
        self.assertEqual([t["n"] for t in folded.trades], ["2"])


class NoMeaningKey(unittest.TestCase):
    """Less code: the server's entries are given as they are; `explain` says the sentence."""

    def test_entries_are_unchanged_and_explain_says_it(self):
        opener = Opener({"/api/v1/trades": [MADE["fresh_trades"]]})
        page = Client(opener=opener).fresh_trades(since=103)
        self.assertEqual(page, MADE["fresh_trades"])
        self.assertIn("do not add these on top", explain(page["entries"][2]))


class TimedOpener(Opener):
    def __call__(self, request, timeout=None):
        self.timeouts = getattr(self, "timeouts", []) + [timeout]
        return super().__call__(request, timeout)


class StreamRepairs(unittest.TestCase):
    def setUp(self):
        sleep = patch("pdata.live.time.sleep")
        self.sleep = sleep.start()
        self.addCleanup(sleep.stop)

    def waits(self):
        return [c.args[0] for c in self.sleep.call_args_list]

    def test_the_first_call_waits_like_the_others(self):
        """S1: a 503 with Retry-After 60 at the start is waited out, not raised."""
        refused = http_error(
            f"{URL}/trades",
            503,
            {"code": "market_map_unavailable", "message": "Tickers cannot be resolved now."},
            {"Retry-After": "60"},
        )
        opener = Opener(
            {
                "/api/v1/trades": [refused, MADE["fresh_trades_tail"]],
                "/api/v1/trades/stream": [Stream(MADE["stream"][2])],
            }
        )
        got = list(Client(opener=opener).stream(ticker="NVDA", max_items=1))
        self.assertEqual(got[0]["n"], "109")
        self.assertEqual(self.waits(), [60.0])

    def test_the_servers_sentence_is_in_the_error(self):
        def refused(request):
            return http_error(
                f"{URL}/trades/stream",
                503,
                {"code": "live_trades_unavailable", "message": "The live service is away."},
                {"Retry-After": "5"},
            )

        opener = Opener({"/api/v1/trades/stream": [refused]})
        with self.assertRaises(PdataError) as ctx:
            list(Client(opener=opener).stream(since="1", max_failures=1))
        self.assertIn("The live service is away.", ctx.exception.message)
        self.assertEqual(ctx.exception.detail["cursor"], "1")

    def test_the_retry_budget_error_keeps_the_servers_sentence(self):
        refused = http_error(
            f"{URL}/trades",
            503,
            {"code": "market_map_unavailable", "message": "Tickers cannot be resolved now."},
            {"Retry-After": "60"},
        )
        opener = Opener({"/api/v1/trades": [refused]})
        with patch("pdata.client.time.sleep"), self.assertRaises(PdataError) as ctx:
            Client(opener=opener).fresh_trades(ticker="NVDA")
        self.assertEqual(ctx.exception.code, "retry_wait_exceeded")
        self.assertIn("Tickers cannot be resolved now.", ctx.exception.message)
        self.assertEqual(ctx.exception.detail["server_code"], "market_map_unavailable")

    def test_the_cursor_moves_with_every_entry_of_the_first_page(self):
        """S2"""
        first = dict(MADE["fresh_trades_tail"], entries=MADE["fresh_trades"]["entries"][:2])
        opener = Opener({"/api/v1/trades": [first]})
        stream = Client(opener=opener).stream(source="polymarket", max_items=1)
        self.assertEqual([e["n"] for e in stream], ["104"])
        self.assertEqual(stream.cursor, "104")

    def test_a_long_retry_after_is_cut_to_15_minutes(self):
        """S3 3"""
        refused = http_error(f"{URL}/trades/stream", 503, {}, {"Retry-After": "3600"})
        opener = Opener({"/api/v1/trades/stream": [refused, Stream(MADE["stream"][2])]})
        list(Client(opener=opener).stream(since="108", max_items=1))
        self.assertEqual(self.waits(), [900.0])

    def test_a_good_block_resets_the_count_of_failures(self):
        """S3 4"""
        opener = Opener(
            {
                "/api/v1/trades/stream": [
                    URLError("down"),
                    Stream(MADE["stream"][1]),
                    URLError("down"),
                    Stream(MADE["stream"][2]),
                ]
            }
        )
        got = list(Client(opener=opener).stream(since="106", max_items=3, max_failures=2))
        self.assertEqual([e["n"] for e in got], ["107", "108", "109"])

    def test_map_unavailable_waits_and_comes_back(self):
        """S3 5"""
        gone = 'event: map-unavailable\ndata: {"reason": "away"}\n\n'
        opener = Opener({"/api/v1/trades/stream": [Stream(gone), Stream(MADE["stream"][2])]})
        got = list(Client(opener=opener).stream(since="108", ticker="NVDA", max_items=1))
        self.assertEqual(got[0]["n"], "109")
        self.assertEqual(self.waits(), [60.0])

    def test_a_read_never_waits_beyond_seconds(self):
        opener = TimedOpener({"/api/v1/trades/stream": [Stream(MADE["stream"][2])]})
        with patch("pdata.live.time.monotonic", return_value=100.0):
            list(Client(opener=opener).stream(since="108", seconds=5, max_items=1))
        self.assertLessEqual(opener.timeouts[0], 5.0)


class HistoryRepairs(unittest.TestCase):
    P1 = "trades/source=polymarket/month=2026-12/day-27-part-0-p1.parquet"
    R1 = "trades/source=polymarket/month=2026-12/day-27-part-0-r1.parquet"

    def opener(self, index, bodies):
        routes = {"/v1/index.json": [index]}
        for path, body in bodies.items():
            routes[f"/v1/{path}"] = [body.encode()]
        return Opener(routes)

    def final_index(self):
        """Index v13: day 27 is final now; its provisional file is gone from the list."""
        index = json.loads(json.dumps(MADE["history_index"]))
        body = "PAR1 final 27 PAR1"
        for file in index["files"]:
            if file["path"] == self.P1:
                file.update(
                    path=self.R1,
                    provisional=False,
                    status="pass",
                    bytes=len(body),
                    sha256=hashlib.sha256(body.encode()).hexdigest(),
                )
        index["index_version"] = 13
        bodies = {p: b for p, b in MADE["history_bodies"].items() if p != self.P1}
        bodies[self.R1] = body
        return index, bodies

    def test_a_replaced_provisional_file_leaves_the_folder(self):
        """B3: a folder read as a whole counts a day once."""
        with tempfile.TemporaryDirectory() as folder:
            pd = Client(opener=self.opener(MADE["history_index"], MADE["history_bodies"]))
            first = pd.history("trades", source="polymarket", folder=folder)
            self.assertEqual(first["removed"], [])
            foreign = Path(folder, "trades", "source=polymarket", "mine.parquet")
            foreign.write_bytes(b"not ours")
            pd = Client(opener=self.opener(*self.final_index()))
            with warnings.catch_warnings(record=True) as seen:
                warnings.simplefilter("always")
                second = pd.history("trades", source="polymarket", folder=folder)
            self.assertEqual(second["removed"], [str(Path(folder, self.P1))])
            self.assertFalse(Path(folder, self.P1).exists())
            self.assertTrue(Path(folder, self.R1).exists())
            self.assertTrue(foreign.exists(), "a file the client did not write stays")
            self.assertTrue(any("mine.parquet" in str(w.message) for w in seen))
            files = sorted(p for p in Path(folder).rglob("*.parquet"))
            self.assertEqual(len(files), 3)

    def test_nothing_goes_without_its_replacement_in_the_folder(self):
        """An index that is empty or cut short, or a call for other days, deletes nothing."""
        empty = dict(MADE["history_index"], files=[], index_version=13)
        final, bodies = self.final_index()
        short = dict(final, files=[f for f in final["files"] if f["path"] != self.R1])
        with tempfile.TemporaryDirectory() as folder:
            pd = Client(opener=self.opener(MADE["history_index"], MADE["history_bodies"]))
            before = pd.history("trades", source="polymarket", folder=folder)["paths"]
            for index, end in ((empty, None), (short, None), (final, "2026-12-27")):
                pd = Client(opener=self.opener(index, bodies))
                got = pd.history("trades", source="polymarket", folder=folder, end=end)
                self.assertEqual(got["removed"], [])
                self.assertTrue(all(Path(p).exists() for p in before))
            # The next call that brings the final file takes the old one away.
            got = pd.history("trades", source="polymarket", folder=folder)
            self.assertEqual(got["removed"], [str(Path(folder, self.P1))])

    def test_a_file_of_ours_changed_by_hand_stays_and_is_named(self):
        with tempfile.TemporaryDirectory() as folder:
            pd = Client(opener=self.opener(MADE["history_index"], MADE["history_bodies"]))
            pd.history("trades", source="polymarket", folder=folder)
            Path(folder, self.P1).write_bytes(b"edited by hand")
            pd = Client(opener=self.opener(*self.final_index()))
            with warnings.catch_warnings(record=True) as seen:
                warnings.simplefilter("always")
                second = pd.history("trades", source="polymarket", folder=folder)
            self.assertEqual(second["removed"], [])
            self.assertTrue(Path(folder, self.P1).exists())
            self.assertTrue(any("day-27-part-0-p1" in str(w.message) for w in seen))

    def test_a_local_file_with_the_wrong_sum_is_fetched_again(self):
        """S3 6"""
        with tempfile.TemporaryDirectory() as folder:
            opener = self.opener(MADE["history_index"], MADE["history_bodies"])
            pd = Client(opener=opener)
            pd.history("trades", source="polymarket", folder=folder, end="2026-12-27")
            path = Path(folder, "trades/source=polymarket/month=2026-12/day-26-part-0-r1.parquet")
            path.write_bytes(b"x" * path.stat().st_size)
            asked = len(opener.requests)
            pd.history("trades", source="polymarket", folder=folder, end="2026-12-27")
            self.assertEqual(len(opener.requests), asked + 2)
            self.assertEqual(path.read_bytes(), b"PAR1 made bytes 26 PAR1")

    def test_a_file_of_all_venues_is_kept_with_a_venue_asked(self):
        """S3 8"""
        index = json.loads(json.dumps(MADE["history_index"]))
        index["files"].append(
            dict(
                index["files"][0],
                path="venue_days/venue_days-2026-12-26-r1.parquet",
                dataset="venue_days",
                source="all",
            )  # fmt: skip
        )
        pd = Client(opener=Opener({"/v1/index.json": [index]}))
        self.assertEqual(len(pd.history_files("venue_days", source="polymarket")), 1)

    def test_a_new_york_day_reaches_into_the_next_utc_day(self):
        """S3 9: Kalshi's day of 27 December runs to 28 December 05:00 UTC."""
        index = json.loads(json.dumps(MADE["history_index"]))
        index["files"] = [
            dict(
                index["files"][0],
                source="kalshi",
                first_time=None,
                last_time=None,
                days=[["2026-12-27", "2026-12-27", ["kalshi-files"]]],
            )  # fmt: skip
        ]
        pd = Client(opener=Opener({"/v1/index.json": [index]}))
        self.assertEqual(len(pd.history_files("trades", start="2026-12-28T02:00:00Z")), 1)
        self.assertEqual(len(pd.history_files("trades", start="2026-12-29T06:00:00Z")), 0)

    def test_a_path_part_with_a_colon_is_refused(self):
        index = json.loads(json.dumps(MADE["history_index"]))
        index["files"][0]["path"] = "trades/C:x/escape.parquet"
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(PdataError) as ctx:
                Client(opener=Opener({"/v1/index.json": [index]})).history(
                    "trades", folder=folder, end="2026-12-27"
                )
        self.assertEqual(ctx.exception.code, "unsafe_path")


class EarliestComplete(unittest.TestCase):
    def test_the_earliest_complete_until_of_all_pages_stands(self):
        """S3 7"""
        one, two = (json.loads(json.dumps(p)) for p in MADE["candles"])
        two["complete_until"] = "2026-12-27T20:00:00Z"
        opener = Opener({"/api/v1/markets/polymarket/516710/candles": [two, one]})
        two["next_cursor"], one["next_cursor"] = "c2", None
        out = Client(opener=opener).candles("polymarket", "516710")
        self.assertEqual(out["complete_until"], "2026-12-27T20:00:00Z")
        self.assertEqual(query(opener.requests[1].full_url)["cursor"], "c2")


if __name__ == "__main__":
    unittest.main()
