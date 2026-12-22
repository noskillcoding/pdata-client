"""Smoke-test the examples using trimmed December 22, 2026 public responses."""

import csv
import importlib
import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from email.message import Message
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlsplit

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
            return io.BytesIO(json.dumps(RECORDING["rest"][path]).encode())

        with (
            patch("pdata.client.urlopen", opener),
            patch("pdata.client.time.sleep") as sleep,
        ):
            odds = self.output("question_odds", "fed decision january")
            self.assertIn("Fed Decision in January?", odds)
            self.assertIn("observed", odds)
            sleep.assert_called_once_with(0)
            self.assertEqual(attempts[:2], ["/api/v1/search/suggest"] * 2)
            self.assertIn(
                "kalshi |", self.output("fed_odds", "770451", "KXFEDDECISION-27JAN")
            )
            self.assertIn("Shrek", self.output("compare_rules"))
            sleep.reset_mock()
            timing = self.output("venue_cycle", "kalshi", "--wait-once")
            self.assertEqual(timing.count("estimated next"), 2)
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
            self.assertTrue(history[0]["observed_utc"].endswith("Z"))
            self.assertIn(" pp over ", self.output("news_moves"))

    def test_retry_after_date(self):
        from pdata.client import _retry_delay

        self.assertEqual(_retry_delay("Wed, 21 Oct 2015 07:28:00 GMT", 0), 0)
        self.assertEqual(_retry_delay("invalid", 1), 3)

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
            self.assertIn("get_status", self.output("mcp_tools"))
        self.assertEqual(
            methods, ["initialize", "notifications/initialized", "tools/list"]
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
        self.assertIn("kalshi |", table)
        self.assertIn("polymarket |", table)
        self.assertIn(" n=", table)
