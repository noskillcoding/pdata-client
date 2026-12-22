"""Smoke-test the examples using trimmed December 22, 2026 public responses."""

import csv
import importlib
import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from email.message import Message
from email.utils import format_datetime
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from pdata import Client, PdataError

ROOT = Path(__file__).resolve().parents[1]
RECORDING = json.loads(
    (ROOT / "tests" / "fixtures" / "example_responses.json").read_text()
)
sys.path.insert(0, str(ROOT / "examples"))


class ExampleTest(unittest.TestCase):
    def output(self, module, *args):
        out = io.StringIO()
        with patch.object(sys, "argv", [module, *args]), redirect_stdout(out):
            importlib.import_module(module).main()
        return out.getvalue()

    def test_public_rest_examples(self):
        attempts = []

        def opener(request, *, timeout):
            self.assertGreater(timeout, 0)
            self.assertTrue(
                request.get_header("User-agent").startswith("pdata-client/")
            )
            path = urlsplit(request.full_url).path
            attempts.append(path)
            if len(attempts) == 1:
                raise HTTPError(
                    request.full_url, 429, "Retry", {"Retry-After": "0"}, None
                )
            if path == "/api/v1/markets/batch":
                keys = parse_qs(urlsplit(request.full_url).query)["ids"][0].split(",")
                payload = {
                    "items": [
                        {"source": source, "id": id_, "outcomes": ["Yes", "No"]}
                        for source, id_ in (key.split(":", 1) for key in keys)
                    ]
                }
            else:
                payload = RECORDING["rest"][path]
            return io.BytesIO(json.dumps(payload).encode())

        with (
            patch("pdata.client.urlopen", opener),
            patch("pdata.client.time.sleep") as sleep,
        ):
            odds = self.output("question_odds", "fed decision january")
            self.assertIn("Fed Decision in January?", odds)
            self.assertIn("observed", odds)
            self.assertIn("Yes: 84.5%", odds)
            sleep.assert_called_once_with(0)
            self.assertEqual(attempts[:2], ["/api/v1/search/suggest"] * 2)
            self.assertIn(
                "kalshi |", self.output("fed_odds", "770451", "KXFEDDECISION-27JAN")
            )
            rules = self.output("compare_rules")
            self.assertIn("Shrek", rules)
            self.assertIn("Yes: 11.0%", rules)
            self.assertIn("polymarket: credible-reporting", rules)
            self.assertIn("price gap alone does not establish arbitrage", rules)
            sleep.reset_mock()
            timing = self.output("venue_cycle", "kalshi", "--wait-once")
            self.assertEqual(timing.count("estimated next"), 2)
            self.assertRegex(timing, r"waiting \d+ s")
            self.assertGreater(sleep.call_args.args[0], 0)
            history = list(
                csv.DictReader(
                    io.StringIO(
                        self.output(
                            "price_history_csv", "kalshi", "KXFEDDECISION-27JAN"
                        )
                    )
                )
            )
            self.assertEqual(len(history), 2)
            self.assertEqual(history[0]["market_label"], "Hike 25bps")
            self.assertEqual(history[0]["outcome"], "Yes")
            self.assertTrue(history[0]["observed_utc"].endswith("Z"))
            moves = self.output("news_moves")
            self.assertIn("Yes: 31.0% (+20.9 pp over 24h)", moves)
            self.assertIn("feed refreshed", moves)

    def test_non_binary_quote_names_first_outcome(self):
        from _example import print_quote

        out = io.StringIO()
        event = {
            "source": "polymarket",
            "pdata_url": "https://pdata.world/events/polymarket/1",
            "_meta": {"as_of": "2026-12-22T16:00:00Z"},
        }
        market = {
            "question": "Pacers vs. Lakers",
            "outcomes": ["Pacers", "Lakers"],
            "probability": 0.62,
            "price_basis": "midpoint",
        }
        with redirect_stdout(out):
            print_quote(event, market)
        self.assertIn("Pacers: 62.0%", out.getvalue())

    def test_retry_after_date(self):
        from pdata.client import _retry_delay

        self.assertEqual(_retry_delay("Wed, 21 Oct 2015 07:28:00 GMT", 0), 0)
        self.assertEqual(_retry_delay("invalid", 1), 3)
        self.assertEqual(_retry_delay("12", 0), 12)
        now = datetime(2026, 12, 22, tzinfo=timezone.utc)
        future = datetime(2026, 12, 22, 0, 0, 25, tzinfo=timezone.utc)
        with patch("pdata.client.datetime") as clock:
            clock.now.return_value = now
            self.assertEqual(_retry_delay(format_datetime(future, usegmt=True), 0), 25)

    def test_retry_after_total_wait(self):
        for headers, expected_waits, error in (
            (["12", "18"], [12, 18], None),
            (["20", "15"], [20], "15 s.*10 s remain"),
            (["3600"], [], "3600 s.*30 s remain"),
            (["1000000000000"], [], r"1e\+12 s.*30 s remain"),
        ):
            with self.subTest(headers=headers):
                replies = [
                    HTTPError(
                        "https://example.org",
                        429,
                        "Retry",
                        {"Retry-After": value},
                        None,
                    )
                    for value in headers
                ]
                with patch("pdata.client.time.sleep") as sleep:
                    with patch(
                        "pdata.client.urlopen",
                        side_effect=[*replies, io.BytesIO(b"{}")],
                    ):
                        if error is None:
                            self.assertEqual(Client().status(), {})
                        else:
                            with self.assertRaisesRegex(PdataError, error):
                                Client().status()
                    self.assertEqual(
                        [call.args[0] for call in sleep.call_args_list], expected_waits
                    )

    def test_plain_mcp_sse(self):
        methods = []

        def opener(request, *, timeout):
            self.assertGreater(timeout, 0)
            self.assertEqual(request.get_method(), "POST")
            self.assertTrue(
                request.get_header("User-agent").startswith("pdata-client/")
            )
            payload = json.loads(request.data)
            method = payload["method"]
            methods.append(method)
            if method == "notifications/initialized":
                response = io.BytesIO()
            else:
                if method == "tools/call":
                    self.assertEqual(
                        payload["params"],
                        {
                            "name": "search_suggest",
                            "arguments": {"q": "fed", "limit": 1},
                        },
                    )
                    result = {"content": [{"type": "text", "text": "Fed result"}]}
                else:
                    result = RECORDING["mcp"][method]
                message = {"jsonrpc": "2.0", "id": payload["id"], "result": result}
                response = io.BytesIO(
                    b"event: message\ndata: " + json.dumps(message).encode() + b"\n\n"
                )
            response.headers = Message()
            if method != "notifications/initialized":
                response.headers["Content-Type"] = "text/event-stream"
            return response

        with patch("mcp_tools.urlopen", opener):
            output = self.output("mcp_tools")
            self.assertIn("get_status", output)
            self.assertIn("Fed result", output)
        self.assertEqual(
            methods,
            ["initialize", "notifications/initialized", "tools/list", "tools/call"],
        )

    def test_sample_and_calibration(self):
        archive = ROOT / "data" / "sample-market-results.csv"
        with archive.open(newline="", encoding="utf-8") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 1000)
        self.assertEqual({r["source"] for r in rows}, {"polymarket", "kalshi"})
        self.assertEqual(len({(r["source"], r["market_id"]) for r in rows}), 1000)
        try:
            import duckdb  # noqa: F401
        except ImportError:
            self.skipTest("DuckDB is optional")
        table = self.output(
            "calibrate_results", str(archive), "--as-of", "2026-12-22T04:15:09.944180Z"
        )
        self.assertIn("proves nothing about accuracy", table.splitlines()[0])
        self.assertNotIn("kalshi |", table)
        self.assertIn("polymarket |", table)
        self.assertIn("n=106", table)
        expanded = self.output(
            "calibrate_results",
            str(archive),
            "--as-of",
            "2026-12-22T04:15:09.944180Z",
            "--show-small-bins",
        )
        self.assertIn("kalshi | 90%–100%: n=19", expanded)
