"""The three worked examples, against made answers (see fixtures/make_made_responses.py)."""

import csv
import importlib
import io
import json
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
MADE = json.loads((ROOT / "tests" / "fixtures" / "made_responses.json").read_text("utf-8"))
DATA = ROOT / "examples" / "data"
sys.path.insert(0, str(ROOT / "examples"))


def daily(pages):
    """The made hourly pages as days: the same bars, a day apart."""
    out = []
    for n, page in enumerate(pages):
        page = json.loads(json.dumps(page))
        page["interval"] = "1d"
        for i, bar in enumerate(page["items"]):
            bar["t"] = f"2026-12-{25 + 3 * n + i:02d}T00:00:00Z"
        out.append(page)
    return out


class WorkedExamples(unittest.TestCase):
    def run_example(self, module, args, pages):
        asked = []
        pages = list(pages)

        def opener(request, *, timeout):
            asked.append(request.full_url)
            path = urlsplit(request.full_url).path
            if path.endswith("/candles"):
                return io.BytesIO(json.dumps(pages.pop(0)).encode())
            return io.BytesIO(json.dumps(MADE["company"]).encode())

        out, notes = io.StringIO(), io.StringIO()
        with patch("pdata.client.urlopen", opener), patch.object(sys, "argv", [module, *args]):
            with redirect_stdout(out), redirect_stderr(notes):
                importlib.import_module(module).main()
        return list(csv.DictReader(io.StringIO(out.getvalue()))), notes.getvalue(), asked

    def test_fed_odds_beside_a_two_year_yield(self):
        rows, notes, asked = self.run_example(
            "fed_vs_two_year",
            ["polymarket", "516710", str(DATA / "made_up_two_year_yield.csv")],
            daily(MADE["candles"]),
        )
        self.assertEqual(
            [r["period_utc"] for r in rows], ["2026-12-26", "2026-12-27", "2026-12-28"]
        )
        self.assertEqual(rows[0]["market_filled"], "True")
        self.assertEqual(rows[0]["yours"], "3.91")
        self.assertEqual(rows[2]["market_close"], "0.36")
        q = {k: v[0] for k, v in parse_qs(urlsplit(asked[0]).query).items()}
        self.assertEqual(
            (q["interval"], q["fill"], q["start"]), ("1d", "true", "2026-12-26T00:00:00Z")
        )
        self.assertIn("Gap in the market's trades", notes)
        self.assertIn("missing, not without trading", notes)
        self.assertIn("made-up sample", notes)
        self.assertNotIn("correlat", notes.lower())

    def test_earnings_market_beside_the_stock(self):
        rows, notes, _ = self.run_example(
            "earnings_vs_stock",
            ["polymarket", "516710", str(DATA / "made_up_stock_prices.csv")],
            MADE["candles"],
        )
        self.assertEqual(rows[0]["period_utc"], "2026-12-27T13:00:00Z")
        self.assertEqual(rows[0]["market_vwap"], "0.3163")
        self.assertEqual(rows[0]["yours"], "181.2")
        self.assertEqual(rows[-1]["period_utc"], "2026-12-27T18:00:00Z")
        self.assertIn("Periods with only your value: 0; with only the market's: 0", notes)
        listed, _, asked = self.run_example("earnings_vs_stock", ["--ticker", "NVDA"], [])
        self.assertTrue(asked[0].endswith("/companies/NVDA"))

    def test_gpu_rental_beside_nvda(self):
        rows, notes, _ = self.run_example(
            "gpu_rental_vs_nvda",
            ["polymarket", "516710", str(DATA / "made_up_gpu_rental.csv"), "--end", "2026-12-29"],
            daily(MADE["candles"]),
        )
        self.assertEqual([r["yours"] for r in rows], ["2.31", "2.29", "2.35", ""])
        self.assertEqual(rows[-1]["market_close"], "0.36")
        self.assertIn("Periods with only your value: 0; with only the market's: 1", notes)
        self.assertIn("Market: Will the Fed cut rates", notes)

    def test_samples_say_they_are_made_up(self):
        for path in DATA.glob("made_up_*.csv"):
            self.assertIn("MADE_UP", path.read_text().splitlines()[0])


if __name__ == "__main__":
    unittest.main()
