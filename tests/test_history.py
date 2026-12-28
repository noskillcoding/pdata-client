"""The open recipe in history/, on a small made-up day. Nothing here uses the network."""

import csv
import gzip
import hashlib
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

HISTORY = Path(__file__).resolve().parents[1] / "history"
sys.path.insert(0, str(HISTORY))

try:
    import duckdb
except ImportError:
    raise unittest.SkipTest(
        "history/ needs DuckDB, see history/requirements.txt"
    ) from None

import compare
import rebuild_kalshi_day as recipe

if duckdb.__version__ != recipe.DUCKDB_VERSION:
    raise unittest.SkipTest(f"history/ needs DuckDB {recipe.DUCKDB_VERSION}")

DAY = date(2026, 12, 22)
# What pdata's own builder makes of TRADES, with these events: rows and content hashes.
OWN_BUILDER = {
    "trades": (6, "59231882139820106038"),
    "candles_hourly": (5, "42573873274068538731"),
    "market_days": (3, "25126818528609716760"),
}
EVENTS = {
    "KXRAIN-27-T1": "KXRAIN-27",
    "KXRAIN-27-T2": "KXRAIN-27",
    "KXFED-27JAN-C": "KXRATES",
}


def trade(ticker, time, contracts, price, series=None, day=DAY):
    return {
        "date": day.isoformat(),
        "ticker_name": ticker,
        "report_ticker": series or ticker.split("-")[0],
        "create_ts": time,
        "contracts_traded": contracts,
        "price": price,
    }


# In the order of Kalshi's file. The last trade is on 22 December in New York only.
TRADES = [
    trade("KXRAIN-27-T1", "2026-12-22T05:00:00Z", "10.00", "0.4000"),
    trade("KXRAIN-27-T1", "2026-12-22T14:59:59.9Z", "0.10", "0.4100"),
    trade("KXRAIN-27-T1", "2026-12-22T15:00:00.5Z", "0.20", "0.4500"),
    trade("KXRAIN-27-T1", "2026-12-22T15:00:00.5Z", "5.00", "0.3950"),
    trade("KXBTC15M-26DEC221030-30", "2026-12-22T15:20:00Z", "7.00", "0.5000"),
    trade(
        "KXBTCMAXH-BTC-26DEC2210-1",
        "2026-12-22T15:21:00Z",
        "3.00",
        "0.5000",
        "KXBTCMAXH-BTC",
    ),
    trade("KXMVEANY-S1-A", "2026-12-22T15:22:00Z", "100.00", "0.0100"),
    trade("KXFED-27JAN-C", "2026-12-22T20:00:00Z", "2.00", "0.8450"),
    trade("KXRAIN-27-T2", "2026-12-23T04:59:59.999999Z", "1.50", "0.0010"),
]


def figures(trades, day=DAY):
    """The market file that belongs to these trades, and one market without a trade."""
    rows = {}
    for t in trades:
        row = rows.setdefault(
            t["ticker_name"],
            {
                "date": day.isoformat(),
                "ticker_name": t["ticker_name"],
                "report_ticker": t["report_ticker"],
                "open_interest": "250.00",
                "daily_volume": 0,
            },
        )
        row["daily_volume"] += round(float(t["contracts_traded"]) * 100)
    for row in rows.values():
        row["daily_volume"] = f"{row['daily_volume'] / 100:.2f}"
    quiet = dict(
        next(iter(rows.values())), ticker_name="KXQUIET-27", daily_volume="0.00"
    )
    return [*rows.values(), quiet]


def put(folder, trades=TRADES, markets=None, day=DAY):
    """Kalshi's two files, as if they had been downloaded already."""
    folder.mkdir(exist_ok=True)
    markets = figures(trades, day) if markets is None else markets
    for kind, rows in (("trade", trades), ("market", markets)):
        with gzip.open(folder / f"{kind}_data_{day}.json.gz", "wt") as file:
            json.dump(rows, file)
    return folder


def answer(url, method="GET"):
    """Kalshi's API, as far as it is needed. It knows the markets in EVENTS."""
    address = urlsplit(url)
    if address.path.endswith("/historical/markets"):
        return io.BytesIO(b'{"markets": [], "cursor": ""}')
    tickers = parse_qs(address.query)["tickers"][0].split(",")
    markets = [{"ticker": t, "event_ticker": EVENTS[t]} for t in tickers if t in EVENTS]
    return io.BytesIO(json.dumps({"markets": markets}).encode())


def refuse(url, method="GET"):
    raise AssertionError(f"asked for {url}")


class HistoryTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        for change in (
            patch.object(recipe, "ask", refuse),
            patch.object(recipe.time, "sleep"),
        ):
            change.start()
            self.addCleanup(change.stop)

    def rebuild(self, folder, day=DAY, ask=refuse, **options):
        self.said = io.StringIO()
        with patch.object(recipe, "ask", ask), redirect_stdout(self.said):
            return recipe.rebuild(day, folder, **options)

    def compare(self, folder, index):
        self.said = io.StringIO()
        with redirect_stdout(self.said):
            return compare.compare(folder, str(index))

    def rows(self, path, columns="*"):
        with duckdb.connect() as con:
            con.execute("SET TimeZone = 'UTC'")
            return con.execute(
                f"SELECT COLUMNS({columns})::VARCHAR FROM read_parquet('{path}')"
            ).fetchall()


class RebuildTest(HistoryTest):
    def test_small_day(self):
        folder = put(self.folder / "day")
        hashes = self.rebuild(folder, ask=answer, with_events=True)

        self.assertEqual(
            self.rows(folder / "trades.parquet"),
            [
                ("kalshi", market, event, at, seq, price, quantity, None, None)
                for market, event, at, seq, price, quantity in (
                    (
                        "KXFED-27JAN-C",
                        "KXRATES",
                        "2026-12-22 20:00:00+00",
                        "1",
                        "0.845",
                        "2.0",
                    ),
                    (
                        "KXRAIN-27-T1",
                        "KXRAIN-27",
                        "2026-12-22 05:00:00+00",
                        "1",
                        "0.4",
                        "10.0",
                    ),
                    (
                        "KXRAIN-27-T1",
                        "KXRAIN-27",
                        "2026-12-22 14:59:59.9+00",
                        "1",
                        "0.41",
                        "0.1",
                    ),
                    (
                        "KXRAIN-27-T1",
                        "KXRAIN-27",
                        "2026-12-22 15:00:00.5+00",
                        "1",
                        "0.45",
                        "0.2",
                    ),
                    (
                        "KXRAIN-27-T1",
                        "KXRAIN-27",
                        "2026-12-22 15:00:00.5+00",
                        "2",
                        "0.395",
                        "5.0",
                    ),
                    (
                        "KXRAIN-27-T2",
                        "KXRAIN-27",
                        "2026-12-23 04:59:59.999999+00",
                        "1",
                        "0.001",
                        "1.5",
                    ),
                )
            ],
        )
        candle = "c -> c NOT IN ('source', 'event_id', 'price_basis', 'cash_volume')"
        self.assertEqual(
            self.rows(folder / "candles_hourly.parquet", candle),
            [
                ("KXFED-27JAN-C", "2026-12-22 20:00:00+00", *["0.845"] * 4, "2.0", "1"),
                ("KXRAIN-27-T1", "2026-12-22 05:00:00+00", *["0.4"] * 4, "10.0", "1"),
                ("KXRAIN-27-T1", "2026-12-22 14:00:00+00", *["0.41"] * 4, "0.1", "1"),
                (
                    "KXRAIN-27-T1",
                    "2026-12-22 15:00:00+00",
                    "0.45",
                    "0.45",
                    "0.395",
                    "0.395",
                    "5.2",
                    "2",
                ),
                ("KXRAIN-27-T2", "2026-12-23 04:00:00+00", *["0.001"] * 4, "1.5", "1"),
            ],
        )
        self.assertEqual(
            self.rows(folder / "market_days.parquet")[1],
            (
                "2026-12-22",
                "kalshi",
                "KXRAIN-27-T1",
                "KXRAIN-27",
                "0.4",
                "0.45",
                "0.395",
                "0.395",
            )
            + ("trade", "15.3", None, "4", "250.0", "America/New_York", "15.3"),
        )
        self.assertEqual(hashes, OWN_BUILDER)
        said = self.said.getvalue()
        self.assertIn("normal: 6 trades, 18.80 contracts, 3 markets", said)
        self.assertIn(
            "intraday: 2 trades, 10.00 contracts, 2 markets, left out below", said
        )
        self.assertIn(
            "parlay: 1 trades, 100.00 contracts, 1 markets, left out below", said
        )
        self.assertIn("all markets equal", said)
        self.assertFalse((folder / "work.duckdb").exists())

    def test_content_hash_can_be_repeated_without_duckdb(self):
        folder = put(self.folder / "day")
        rows, number = self.rebuild(folder)["trades"]
        total = 0
        for row in self.rows(folder / "trades.parquet"):
            values = ["\x01" if value is None else value for value in row]
            at = datetime.fromisoformat(row[3].replace("+00", "+00:00"))
            since = at - datetime(1970, 1, 1, tzinfo=timezone.utc)
            values[3] = str(
                (since.days * 86400 + since.seconds) * 10**6 + since.microseconds
            )
            digest = hashlib.md5("\x1f".join(values).encode()).digest()
            total += int.from_bytes(digest[8:], "little")
        self.assertEqual((rows, number), (6, str(total)))

    def test_markets_without_an_event_are_left_out_and_counted(self):
        folder = put(self.folder / "day")
        with patch.dict(EVENTS):
            del EVENTS["KXFED-27JAN-C"]
            hashes = self.rebuild(folder, ask=answer, with_events=True)
        self.assertEqual([rows for rows, _ in hashes.values()], [5, 4, 2])
        self.assertIn(
            "1 markets without an answer; their trades are left out",
            self.said.getvalue(),
        )

    def test_by_default_no_event_is_asked_and_every_market_kept(self):
        hashes = self.rebuild(put(self.folder / "day"))
        self.assertEqual([rows for rows, _ in hashes.values()], [6, 5, 3])
        events = self.rows(self.folder / "day" / "trades.parquet", "'event_id'")
        self.assertEqual(set(events), {(None,)})
        self.assertIn("event_id stays empty", self.said.getvalue())

    def test_the_command_asks_the_api_only_when_told_to(self):
        folder = put(self.folder / "day")
        asked = []

        def ask(url, method="GET"):
            asked.append(url)
            return answer(url, method)

        for options, calls in (([], 0), (["--with-events"], 1)):
            command = [
                "rebuild_kalshi_day.py",
                str(DAY),
                "--folder",
                str(folder),
                *options,
            ]
            with (
                self.subTest(options),
                patch.object(recipe, "ask", ask),
                patch.object(sys, "argv", command),
                redirect_stdout(io.StringIO()),
            ):
                recipe.main()
            self.assertEqual(len(asked), calls)
            events = self.rows(folder / "trades.parquet", "'event_id'")
            self.assertEqual((None,) in events, not options)

    def test_the_help_names_the_developer_agreement(self):
        said = io.StringIO()
        with (
            patch.object(sys, "argv", ["rebuild_kalshi_day.py", "--help"]),
            redirect_stdout(said),
            self.assertRaises(SystemExit),
        ):
            recipe.main()
        words = " ".join(said.getvalue().split())
        self.assertIn("Read Kalshi's developer agreement first", words)
        self.assertIn("it restricts storing what the API gives", words)

    def listed(self, text):
        path = self.folder / "list.csv"
        path.write_text(text)
        return path

    def test_another_list_of_short_series(self):
        for text, rows in (
            ("series_id\nKXFED\nKXBTCMAXH\n", 5),
            ("series_id,left_out\nKXFED,yes\nKXBTCMAXH,yes\nKXBTCMAXH-BTC,no\n", 6),
        ):
            with self.subTest(text):
                other = self.listed(text)
                folder = put(self.folder / "day")
                hashes = self.rebuild(folder, short_series=other)
                self.assertEqual(hashes["trades"][0], rows)
                self.assertIn(f"list of short series: {other}", self.said.getvalue())
                self.assertNotIn("was checked for", self.said.getvalue())

    def test_a_list_that_cannot_be_right_stops(self):
        for text in (
            "series_id\n",
            "",
            "name\nKXFED\n",
            "series_id,left_out\nKXFED,no\n",
        ):
            with self.subTest(text), self.assertRaisesRegex(recipe.Stop, "list.csv"):
                recipe.read_series(self.listed(text))
        with self.assertRaisesRegex(recipe.Stop, "list.csv"):
            recipe.read_series(
                self.listed("series_id,left_out\nKXFED,yes\nKXA,perhaps\n")
            )
        with self.assertRaisesRegex(recipe.Stop, "none.csv"):
            recipe.read_series(self.folder / "none.csv")

    def test_the_pinned_list_is_the_one_in_the_folder(self):
        self.assertEqual(recipe.sha256(recipe.SHORT_SERIES), recipe.SHORT_SERIES_SHA256)

    def test_the_class_of_a_series(self):
        # The same answers as pdata's own builder gives for these names.
        listed = recipe.read_series(recipe.SHORT_SERIES)
        for series, expected in {
            "KXMVEANY-X": ("parlay", True),
            "KXBTCD": ("intraday", True),
            "KXBTCMAXH-BTC": ("intraday", True),  # a part of a series on the list
            "KXBTCD-B": (
                "normal",
                True,
            ),  # Kalshi's own series "Bitcoin on election day"
            "KXBTCD-B-Z": ("normal", True),
            "KXTEMPNYCH": ("normal", True),  # hourly, but the weather
            "KXNEW15M": ("intraday", False),
            "KXNEW15M-A": ("intraday", False),
            "KXNEW": ("normal", False),
            "NEW15M": ("normal", False),
        }.items():
            with self.subTest(series):
                self.assertEqual(recipe.class_of(series, listed), expected)

    def test_short_series_that_the_list_does_not_know_are_named(self):
        def hourly(series, hours):
            return [
                trade(
                    f"{series}-26DEC22{h:02}-T1",
                    f"2026-12-22T{h + 5:02}:30:00Z",
                    "1.00",
                    "0.5",
                )
                for h in range(hours)
            ]

        trades = [
            *TRADES,
            trade("KXNEW15M-26DEC221030-30", "2026-12-22T15:20:00Z", "7.00", "0.5"),
            *hourly("KXNEWH", 10),
            *hourly("KXOTHER15M", 12),
            *hourly("KXFEW", 9),
            *hourly("KXTEMPNYCH", 12),
            *hourly("KXBTCD", 12),
        ]
        hashes = self.rebuild(put(self.folder / "day", trades))
        self.assertEqual(hashes["trades"][0], 6 + 10 + 9 + 12)
        said = self.said.getvalue()
        self.assertIn(
            "not on the list, left out for their names: KXNEW15M, KXOTHER15M\n", said
        )
        self.assertRegex(said, "not on the list and kept, .*\n +KXNEWH\n")
        for known in ("KXFEW", "KXTEMP", "KXBTCD"):
            self.assertNotIn(known, said)

    def test_a_day_for_which_the_list_was_not_checked_says_so(self):
        self.rebuild(put(self.folder / "day"))
        self.assertIn(
            "NOTE: the list of short series was checked for", self.said.getvalue()
        )
        with patch.object(recipe, "CHECKED_DAYS", (DAY,)):
            self.rebuild(self.folder / "day")
        self.assertNotIn("NOTE", self.said.getvalue())

    def test_a_market_that_differs_from_kalshi_stops_the_day(self):
        cases = {
            "one hundredth": lambda m: m[0].update(daily_volume="15.31"),
            "a market only Kalshi has": lambda m: m[-1].update(daily_volume="1.00"),
            "a market only the trades have": lambda m: m.pop(0),
        }
        for name, change in cases.items():
            with self.subTest(name):
                markets = figures(TRADES)
                change(markets)
                with self.assertRaisesRegex(
                    recipe.Stop, "1 markets differ from Kalshi's"
                ):
                    self.rebuild(put(self.folder / "day", markets=markets))

    def test_an_impossible_trade_stops_the_day(self):
        for change in (
            {"create_ts": "2026-12-22T04:59:59.999Z"},
            {"create_ts": "2026-12-23T05:00:00Z"},
            {"create_ts": None},
            {"date": "2026-12-21"},
            {"price": "1.0100"},
            {"price": None},
            {"contracts_traded": "0.00"},
            {"ticker_name": None},
            {"report_ticker": None},
            {"report_ticker": ""},
            {"price": "n/a"},
        ):
            with self.subTest(change):
                trades = [{**TRADES[0], **change}, *TRADES[1:]]
                folder = put(self.folder / "day", trades, figures(TRADES))
                with self.assertRaisesRegex(recipe.Stop, "trade file, of 9 rows: 1 "):
                    self.rebuild(folder)

    def test_a_wrong_market_file_stops_the_day(self):
        markets = figures(TRADES)

        def first(**change):
            return [{**markets[0], **change}, *markets[1:]]

        for name, rows in (
            ("1 markets twice", [*markets, markets[0]]),
            ("1 of another day", first(date="2026-12-21")),
            ("1 without a market or a series", first(report_ticker=None)),
            ("1 with an unreadable volume", first(daily_volume="many")),
            ("1 with an unreadable volume", first(daily_volume=None)),
            ("1 with an unreadable open interest", first(open_interest="n/a")),
            (
                "no open interest for any market",
                [{**m, "open_interest": None} for m in markets],
            ),
            ("market file has nothing", markets[-1:]),
            ("2 markets differ", first(report_ticker="KXOTHER")),
        ):
            with self.subTest(name), self.assertRaisesRegex(recipe.Stop, name):
                self.rebuild(put(self.folder / "day", markets=rows))

    def test_one_market_without_open_interest_stays_empty(self):
        markets = figures(TRADES)
        markets[0]["open_interest"] = None
        folder = put(self.folder / "day", markets=markets)
        self.rebuild(folder)
        found = self.rows(folder / "market_days.parquet", "'open_interest'")
        self.assertEqual(found, [("250.0",), (None,), ("250.0",)])

    def test_an_empty_or_damaged_file_stops_with_advice(self):
        folder = put(self.folder / "day", [], figures(TRADES))
        with self.assertRaisesRegex(recipe.Stop, "trade file has nothing"):
            self.rebuild(folder)
        for kind in ("trade", "market"):
            put(folder)
            path = folder / f"{kind}_data_{DAY}.json.gz"
            for name, body in (("cut", path.read_bytes()[:-30]), ("other", b"<html>")):
                path.write_bytes(body)
                with (
                    self.subTest(kind=kind, file=name),
                    self.assertRaisesRegex(
                        recipe.Stop, f"{path.name} is damaged. Delete it"
                    ),
                ):
                    self.rebuild(folder)

    def test_days_that_cannot_be_rebuilt(self):
        for day, why in (
            (date(2026, 9, 2), "exact prices"),
            (date(2027, 3, 14), "loses an hour"),
        ):
            with self.subTest(day), self.assertRaisesRegex(recipe.Stop, why):
                self.rebuild(self.folder / "day", day)

    def test_the_day_with_25_hours_has_what_the_file_has(self):
        day = date(2026, 11, 1)
        trades = [trade("KXRAIN-27-T1", "2026-11-02T03:59:59Z", "1.00", "0.4", day=day)]
        hashes = self.rebuild(put(self.folder / "day", trades, day=day), day)
        self.assertEqual(hashes["trades"][0], 1)
        self.assertRegex(
            self.said.getvalue(), "from 2026-11-02 04:00 UTC on,\\s+is missing"
        )
        trades = [trade("KXRAIN-27-T1", "2026-11-02T04:00:00Z", "1.00", "0.4", day=day)]
        with self.assertRaisesRegex(recipe.Stop, "1 at an impossible time"):
            self.rebuild(put(self.folder / "day", trades, day=day), day)


class AskingTest(HistoryTest):
    def events(self, tickers, ask):
        with patch.object(recipe, "ask", ask), redirect_stdout(io.StringIO()):
            return recipe.ask_events(tickers, self.folder / "events.csv")

    def test_events_are_asked_once_and_in_batches(self):
        tickers = [f"KXLONG-27-{n}" for n in range(450)] + ["Y" * 3000, "Z" * 3000]
        asked = []

        def ask(url, method="GET"):
            some = parse_qs(urlsplit(url).query)["tickers"][0].split(",")
            asked.append((urlsplit(url).path.rpartition("/v2/")[2], some))
            markets = [
                {"ticker": t, "event_ticker": f"E{t}"}
                for t in some
                if t != "KXLONG-27-7"
            ]
            return io.BytesIO(json.dumps({"markets": markets}).encode())

        events = self.events(tickers, ask)
        self.assertEqual(events, {t: f"E{t}" for t in tickers if t != "KXLONG-27-7"})
        self.assertEqual([len(some) for _, some in asked], [200, 200, 51, 1, 1])
        self.assertEqual(asked[-1], ("historical/markets", ["KXLONG-27-7"]))
        self.assertLess(max(len(",".join(some)) for _, some in asked), 5001)

        asked.clear()
        self.assertEqual(self.events(tickers, ask), events)
        self.assertEqual([some for _, some in asked], [["KXLONG-27-7"]] * 2)

    def test_a_pause_keeps_what_was_answered(self):
        def ask(url, method="GET"):
            if self.calls:
                raise recipe.Stop("a pause")
            self.calls += 1
            some = parse_qs(urlsplit(url).query)["tickers"][0].split(",")
            return io.BytesIO(
                json.dumps(
                    {"markets": [{"ticker": t, "event_ticker": "E"} for t in some]}
                ).encode()
            )

        self.calls = 0
        with self.assertRaises(recipe.Stop):
            self.events([f"KX-{n}" for n in range(300)], ask)
        with (self.folder / "events.csv").open(newline="") as file:
            self.assertEqual(len(list(csv.DictReader(file))), 200)

    def test_refusals_have_words(self):
        for code, why in (
            (429, "^https://x asks for a pause"),
            (403, "^https://x is not there"),
            (404, "not yet"),
        ):
            error = HTTPError("https://x", code, "no", {}, None)
            real = self.real_ask()
            with (
                self.subTest(code),
                patch.object(recipe, "urlopen", side_effect=error) as opened,
                self.assertRaisesRegex(recipe.Stop, why),
            ):
                real("https://x?tickers=A,B")
            opened.assert_called_once()

    def test_a_torn_last_line_is_asked_again(self):
        saved = self.folder / "events.csv"
        saved.write_bytes(
            b"market_id,event_id\r\nKXFED-27JAN-C,KXRATES\r\nKXRAIN-27-T1,KXR"
        )
        events = self.events(sorted(EVENTS), answer)
        self.assertEqual(events, EVENTS)
        with saved.open(newline="") as file:
            self.assertEqual(
                {r["market_id"]: r["event_id"] for r in csv.DictReader(file)}, EVENTS
            )

    def test_every_request_carries_the_name_of_the_recipe(self):
        with patch.object(recipe, "urlopen") as opened:
            self.real_ask()("https://x", "HEAD")
        request = opened.call_args.args[0]
        self.assertEqual(request.get_method(), "HEAD")
        self.assertEqual(
            request.headers,
            {
                "User-agent": "kalshi-day-rebuild/1 (+https://github.com/noskillcoding/pdata-client)"
            },
        )

    @staticmethod
    def real_ask():
        # `ask` itself is replaced in every test, so take it from a fresh copy of the module.
        from importlib.util import module_from_spec, spec_from_file_location

        spec = spec_from_file_location("fresh_recipe", recipe.__file__)
        fresh = module_from_spec(spec)
        spec.loader.exec_module(fresh)
        fresh.urlopen, fresh.Stop = lambda *a, **k: recipe.urlopen(*a, **k), recipe.Stop
        return fresh.ask

    def test_download_says_first_what_it_fetches(self):
        files = {
            f"{kind}_data_{DAY}.json.gz": kind.encode() * 1000
            for kind in ("market", "trade")
        }
        cut = {}
        log = []
        said = io.StringIO()

        class Answer(io.BytesIO):
            """A body that can carry `headers`."""

        def ask(url, method="GET"):
            self.assertTrue(url.startswith(recipe.FILES))
            name = url.rpartition("/")[2]
            log.append((method, name, said.getvalue()))
            body = Answer(b"" if method == "HEAD" else files[name][: cut.get(name)])
            body.headers = {"Content-Length": str(len(files[name]))}
            return body

        with patch.object(recipe, "ask", ask), redirect_stdout(said):
            cut[f"trade_data_{DAY}.json.gz"] = 10
            with self.assertRaisesRegex(recipe.Stop, "incomplete"):
                recipe.download(DAY, self.folder)
            self.assertEqual(
                [method for method, *_ in log], ["HEAD", "HEAD", "GET", "GET"]
            )
            self.assertIn("To download: 2 files", log[2][2])
            self.assertFalse((self.folder / f"trade_data_{DAY}.json.gz").exists())
            cut.clear()
            log.clear()
            paths = recipe.download(DAY, self.folder)
        self.assertEqual(
            [name for _, name, _ in log], [f"trade_data_{DAY}.json.gz"] * 2
        )
        self.assertEqual([path.read_bytes() for path in paths], list(files.values()))


class CompareTest(HistoryTest):
    def publish(self, folder, change="", more="", days=(DAY, DAY), **entry):
        """An index as pdata's, with the tables of `folder` as its published files."""
        public = self.folder / "v1"
        files = []
        for table in recipe.TABLES:
            path = f"{table}/source=kalshi/month=2026-12/part-0-r1.parquet"
            (public / path).parent.mkdir(parents=True, exist_ok=True)
            rows = f"FROM read_parquet('{folder}/{table}.parquet')"
            sql = f"SELECT * {rows}"
            if table == "trades":
                sql = f"SELECT * {change} {rows} {more.format(rows=rows)}"
            with duckdb.connect() as con:
                con.execute(f"COPY ({sql}) TO '{public / path}'")
            files.append(
                {
                    "path": path,
                    "dataset": table,
                    "source": "kalshi",
                    "provisional": False,
                    "origin": ["kalshi-daily-file"],
                    "days": [[*map(str, days), ["kalshi-daily-file"]]],
                    **entry,
                }
            )
        index = public / "index.json"
        index.write_text(json.dumps({"index_version": 7, "files": files}))
        return index

    def built(self, name="day", **options):
        folder = put(self.folder / name)
        self.rebuild(folder, **{"ask": answer, "with_events": True, **options})
        return folder

    def test_equal(self):
        folder = self.built()
        self.assertTrue(self.compare(folder, self.publish(folder)))
        self.assertEqual(self.said.getvalue().count("EQUAL, "), 3)
        self.assertIn("against index version 7", self.said.getvalue())

    def test_other_days_in_the_same_files_do_not_count(self):
        folder = self.built()
        index = self.publish(folder, days=(date(2026, 12, 1), date(2026, 12, 31)))
        public = index.parent / "trades/source=kalshi/month=2026-12/part-0-r1.parquet"
        with duckdb.connect() as con:
            con.execute(
                f"CREATE TABLE t AS FROM read_parquet('{public}', hive_partitioning = false)"
            )
            con.execute(
                "INSERT INTO t SELECT * REPLACE (traded_at + INTERVAL 1 DAY AS traded_at) FROM t"
            )
            con.execute(f"COPY t TO '{public}'")
        self.assertTrue(self.compare(folder, index))

    def test_the_first_price_that_differs_is_shown(self):
        folder = self.built()
        index = self.publish(
            folder,
            "REPLACE (CASE price WHEN 0.395 THEN 0.39 WHEN 0.001 THEN 0 ELSE price END AS price)",
        )
        self.assertFalse(self.compare(folder, index))
        said = self.said.getvalue()
        self.assertIn("DIFFERENT", said)
        self.assertIn("price differs in 2 rows", said)
        first = said[said.index("the first difference") :].splitlines()
        self.assertIn(
            "traded_at 2026-12-22 15:00:00.5+00, seq 2, price 0.39,", first[1]
        )
        self.assertIn(
            "traded_at 2026-12-22 15:00:00.5+00, seq 2, price 0.395,", first[2]
        )
        self.assertEqual(said.count("EQUAL, "), 2)

    def test_a_missing_trade_is_found(self):
        folder = self.built()
        index = self.publish(folder)
        with patch.dict(EVENTS):
            del EVENTS["KXFED-27JAN-C"]
            fewer = self.built("fewer")
        self.assertFalse(self.compare(fewer, index))
        self.assertIn(
            "rows only in ours: 1, only in yours: 0, in both: 5", self.said.getvalue()
        )
        self.assertIn("yours: no such row", self.said.getvalue())

    def test_rows_that_are_there_twice_are_never_equal(self):
        folder = self.built()
        doubled = (
            "UNION ALL (SELECT * {rows} ORDER BY market_id, traded_at, seq LIMIT 1)"
        )
        index = self.publish(folder, more=doubled)
        self.assertFalse(self.compare(folder, index))
        self.assertIn(
            "DIFFERENT. In ours, 1 rows are there more than once", self.said.getvalue()
        )
        self.assertIn("KXFED-27JAN-C", self.said.getvalue())

        listed = json.loads(index.read_text())
        self.publish(folder)
        listed["files"] *= 2
        index.write_text(json.dumps(listed))
        self.assertFalse(self.compare(folder, index))
        self.assertEqual(self.said.getvalue().count("DIFFERENT. In ours, "), 3)
        self.assertNotIn("EQUAL", self.said.getvalue())

        index = self.publish(folder)
        twice = self.folder / "twice.parquet"
        for path in (
            folder / "trades.parquet",
            index.parent / json.loads(index.read_text())["files"][0]["path"],
        ):
            with duckdb.connect() as con:
                con.execute(
                    f"COPY (FROM read_parquet('{path}', hive_partitioning = false)) TO '{twice}'"
                )
                con.execute(
                    f"COPY (FROM read_parquet(['{twice}', '{twice}'])) TO '{path}'"
                )
            # First only in yours, then on both sides alike.
            self.assertFalse(self.compare(folder, index))
            self.assertIn("DIFFERENT. In yours, 6 rows", self.said.getvalue())

    def test_tables_without_rows_stop(self):
        folder = self.built()
        index = self.publish(folder, more="LIMIT 0")
        with self.assertRaisesRegex(recipe.Stop, "ours has 0 rows of the day, yours 6"):
            self.compare(folder, index)
        with duckdb.connect() as con:
            public = index.parent / json.loads(index.read_text())["files"][0]["path"]
            con.execute(
                f"COPY (FROM read_parquet('{public}', hive_partitioning = false)) "
                f"TO '{folder / 'trades.parquet'}'"
            )
        with self.assertRaisesRegex(recipe.Stop, "ours has 0 rows of the day, yours 0"):
            self.compare(folder, index)
        full = self.publish(self.built("full"))
        with self.assertRaisesRegex(recipe.Stop, "ours has 6 rows of the day, yours 0"):
            self.compare(folder, full)
        with duckdb.connect() as con:
            con.execute(
                f"COPY (SELECT DATE '2026-12-22' AS day LIMIT 0) TO '{folder}/market_days.parquet'"
            )
        with self.assertRaisesRegex(recipe.Stop, "does not hold one rebuilt day"):
            self.compare(folder, index)

    def test_other_types_are_not_equal(self):
        folder = self.built()
        index = self.publish(folder, "REPLACE (price::DECIMAL(9, 4) AS price)")
        self.assertFalse(self.compare(folder, index))
        self.assertIn("only in ours: [('price', 'DECIMAL(9,4)')]", self.said.getvalue())

    def test_what_the_rebuild_leaves_empty_is_named(self):
        index = self.publish(self.built(), "REPLACE ('yes' AS taker_side)")
        self.assertTrue(self.compare(self.built("bare", with_events=False), index))
        said = self.said.getvalue()
        self.assertIn(
            "except what your rebuild leaves empty: event_id, taker_side", said
        )
        self.assertNotIn("EQUAL, ", said)
        self.assertEqual(said.count("event_id stays empty unless"), 3)

    def test_markets_that_ours_leaves_out_are_explained(self):
        with patch.dict(EVENTS):
            del EVENTS["KXFED-27JAN-C"]
            index = self.publish(self.built("fewer"))
        self.assertFalse(self.compare(self.built("bare", with_events=False), index))
        said = self.said.getvalue()
        self.assertIn("rows only in ours: 0, only in yours: 1, in both: 5", said)
        self.assertEqual(said.count("Ours leaves them out."), 3)

    def test_a_row_too_many_is_no_empty_column(self):
        change = "REPLACE ('yes' AS taker_side)"
        for more, found in (
            (
                "WHERE market_id <> 'KXFED-27JAN-C'",
                "only in ours: 0, only in yours: 1, in both: 5",
            ),
            (
                "UNION ALL SELECT * REPLACE (9 AS seq, 'yes' AS taker_side) {rows} WHERE price = 0.4",
                "only in ours: 1, only in yours: 0, in both: 6",
            ),
        ):
            with self.subTest(more):
                folder = self.built()
                index = self.publish(folder, change, more)
                self.assertFalse(self.compare(folder, index))
                self.assertIn(found, self.said.getvalue())
                self.assertIn("empty in yours: taker_side", self.said.getvalue())

    def test_a_day_that_is_not_published(self):
        folder = self.built()
        for name, entry in (
            ("another day", {"days": (date(2026, 12, 23), date(2026, 12, 31))}),
            ("provisional", {"provisional": True}),
            ("another venue", {"source": "polymarket"}),
        ):
            with (
                self.subTest(name),
                self.assertRaisesRegex(recipe.Stop, "has no trades of Kalshi"),
            ):
                self.compare(folder, self.publish(folder, **entry))


if __name__ == "__main__":
    unittest.main()
