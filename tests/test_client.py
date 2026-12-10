"""Offline tests: a fake opener stands in for the network.

Set PDATA_LIVE=1 to also run the live smoke test against api.pdata.world.
"""

from __future__ import annotations

import gzip
import importlib.util
import io
import json
import os
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pdata
from pdata import VENUES, Client, PdataError

ROOT = Path(__file__).resolve().parent.parent
POLL_WATCHLIST_PATH = ROOT / "examples" / "poll_watchlist.py"


class FakeResponse(io.BytesIO):
    def __init__(self, data: bytes, headers: dict[str, str] | None = None) -> None:
        super().__init__(data)
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


class FakeOpener:
    """Answers each URL path from a dict; records every request."""

    def __init__(self, routes):
        self.routes = routes
        self.urls = []
        self.requests = []

    def __call__(self, request, timeout=None):
        url = request.full_url
        self.urls.append(url)
        self.requests.append(request)
        answer = self.routes[urlsplit(url).path]
        if callable(answer):
            answer = answer(url)
        if isinstance(answer, HTTPError):
            raise answer
        if isinstance(answer, tuple):
            payload, headers = answer
            raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
            return FakeResponse(raw, headers=headers)
        if isinstance(answer, bytes):
            return FakeResponse(answer)
        return FakeResponse(json.dumps(answer).encode())


def page(items, page_no, total_pages):
    return {"items": items, "meta": {"page": page_no, "total_pages": total_pages}}


def query(url):
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


class ClientTests(unittest.TestCase):
    def test_params_are_encoded(self):
        opener = FakeOpener({"/api/v1/markets": page([], 1, 1)})
        Client(opener=opener).markets(
            source=["kalshi", "polymarket"], closed=False, search=None, sort="-volume_24hr"
        )
        q = query(opener.urls[0])
        self.assertEqual(q["source"], "kalshi,polymarket")
        self.assertEqual(q["closed"], "false")
        self.assertEqual(q["sort"], "-volume_24hr")
        self.assertNotIn("search", q)

    def test_default_user_agent_names_client_version_and_agents_page(self):
        opener = FakeOpener({"/api/v1/summary": {}})
        Client(opener=opener).summary()
        Client(opener=opener, user_agent="my-project/2.0").summary()
        sent = [r.get_header("User-agent") for r in opener.requests]
        self.assertEqual(
            sent[0], f"pdata-client/{pdata.__version__} (+https://pdata.world/agents)"
        )
        self.assertEqual(sent[1], "my-project/2.0")

    def test_iter_markets_walks_pages_and_stops_at_max_items(self):
        def answer(url):
            n = int(query(url)["page"])
            return page([{"id": f"{n}-{i}"} for i in range(2)], n, 3)

        opener = FakeOpener({"/api/v1/markets": answer})
        client = Client(opener=opener)
        ids = [m["id"] for m in client.iter_markets(source="kalshi")]
        self.assertEqual(ids, ["1-0", "1-1", "2-0", "2-1", "3-0", "3-1"])
        self.assertEqual(query(opener.urls[0])["page_size"], "200")

        opener.urls.clear()
        self.assertEqual(len(list(client.iter_markets(max_items=3))), 3)
        self.assertEqual(len(opener.urls), 2)

    def test_ids_are_escaped_as_one_path_segment(self):
        opener = FakeOpener({"/api/v1/events/kalshi/A%2FB/history": {"series": []}})
        Client(opener=opener).event_history("kalshi", "A/B", range="7d")
        self.assertEqual(query(opener.urls[0]), {"range": "7d"})

    def test_lean_iterator_uses_limit_without_adding_a_conflicting_page_size(self):
        def answer(url):
            n = int(query(url)["page"])
            return {
                "items": [{"id": str(n)}] if n < 3 else [],
                "meta": {"page_size": 1, "total_pages": 0, "total_counted": False},
            }

        opener = FakeOpener({"/api/v1/events": answer})
        client = Client(opener=opener)
        self.assertEqual(
            [item["id"] for item in client.iter_events(limit=1, view="lean")], ["1", "2"]
        )
        self.assertEqual(
            [query(url) for url in opener.urls],
            [{"page": str(n), "limit": "1", "view": "lean"} for n in range(1, 4)],
        )

    def test_lean_lists_preserve_quote_tier_and_venue_clocks(self):
        payload = page([{"id": "m1", "quote_tier": "thin"}], 1, 1)
        payload["_meta"] = {
            "venues": {"kalshi": {"checked_at": "2026-11-23T17:00:00Z", "coverage": "full"}}
        }
        opener = FakeOpener({
            f"/api/v1/{route}": payload
            for route in ("events", "markets", "markets/top-movers", "markets/closing-soon")
        })
        client = Client(opener=opener)
        for method in (client.events, client.markets, client.top_movers, client.closing_soon):
            self.assertEqual(method(limit=1, view="lean"), payload)
            self.assertEqual(query(opener.urls[-1]), {"limit": "1", "view": "lean"})

    def test_status_and_batch_keep_server_fields(self):
        status = {
            "api_version": "2.18.0",
            "venues": {"xo": {"checked_at": None, "late": None, "in_totals": False}},
        }
        batch = {
            "items": [{"source": "kalshi", "id": "A/B", "quote_tier": "firm"}],
            "not_found": ["xo:missing"],
        }
        opener = FakeOpener({"/api/v1/status": status, "/api/v1/markets/batch": batch})
        client = Client(opener=opener)
        self.assertEqual(client.status(), status)
        self.assertEqual(client.markets_batch(["kalshi:A/B", "xo:missing"]), batch)
        self.assertEqual(query(opener.urls[-1]), {"ids": "kalshi:A/B,xo:missing"})
        self.assertEqual(client.markets_batch("kalshi:A/B,xo:missing"), batch)
        self.assertEqual(opener.urls[-1], opener.urls[-2])

    def test_brief_can_return_markdown_or_json(self):
        def answer(url):
            if query(url)["format"] == "md":
                return "# Question — Markdown\n".encode()
            return {"title": "Question"}

        opener = FakeOpener({"/api/v1/events/kalshi/A%2FB/brief": answer})
        client = Client(opener=opener)
        self.assertEqual(client.event_brief("kalshi", "A/B"), {"title": "Question"})
        self.assertEqual(
            client.event_brief("kalshi", "A/B", format="md"), "# Question — Markdown\n"
        )

    def test_history_compare_and_news_forward_aliases_and_options(self):
        opener = FakeOpener({
            "/api/v1/events/kalshi/X/history": {"series": []},
            "/api/v1/compare/pairs": {"pairs": []},
            "/api/v1/news/movers": {"results": []},
        })
        client = Client(opener=opener)
        client.event_history(
            "kalshi", "X", "30d", "M", 2, interval="1d", max_points=30,
            markets_limit=1, page_size=2,
        )
        client.compare_pairs("kalshi", "polymarket", page_size=5)
        client.news_movers(limit=3)
        self.assertEqual(
            [query(url) for url in opener.urls],
            [
                {
                    "range": "30d", "market_id": "M", "limit": "2", "interval": "1d",
                    "max_points": "30", "markets_limit": "1", "page_size": "2",
                },
                {"left": "kalshi", "right": "polymarket", "page_size": "5"},
                {"limit": "3"},
            ],
        )

    def test_api_error_becomes_pdata_error(self):
        body = json.dumps({"code": "not_found", "message": "Event not found: kalshi/X"})
        err = HTTPError("u", 404, "Not Found", {}, io.BytesIO(body.encode()))
        opener = FakeOpener({"/api/v1/events/kalshi/X": err})
        with self.assertRaises(PdataError) as caught:
            Client(opener=opener).event("kalshi", "X")
        self.assertEqual(caught.exception.status, 404)
        self.assertEqual(caught.exception.code, "not_found")

    def test_retries_a_503_then_succeeds(self):
        calls = []

        def answer(url):
            calls.append(url)
            if len(calls) == 1:
                return HTTPError(url, 503, "Unavailable", {"Retry-After": "0"}, io.BytesIO(b""))
            return {"ok": True}

        opener = FakeOpener({"/api/v1/summary": answer})
        self.assertEqual(Client(opener=opener).summary(), {"ok": True})
        self.assertEqual(len(calls), 2)

    def test_iter_bulk_skips_the_manifest_line(self):
        lines = [{"_manifest": {"license": "CC BY 4.0"}}, {"id": "a"}, {"id": "b"}]
        blob = gzip.compress("\n".join(json.dumps(x) for x in lines).encode())
        opener = FakeOpener({"/bulk/resolved-latest.jsonl.gz": blob})
        client = Client(opener=opener)
        self.assertEqual([r["id"] for r in client.iter_bulk("resolved")], ["a", "b"])
        first = next(client.iter_bulk("resolved", include_manifest=True))
        self.assertEqual(first["_manifest"]["license"], "CC BY 4.0")
        with self.assertRaises(ValueError):
            list(client.iter_bulk("everything"))

    def test_fourteen_public_venues(self):
        expected = {
            "crypto_com",
            "gemini",
            "hyperliquid",
            "kalshi",
            "limitless",
            "manifold",
            "mnx",
            "myriad",
            "opinion",
            "polymarket",
            "polymarket_us",
            "predict",
            "seer",
            "xo",
        }
        self.assertEqual(len(VENUES), 14)
        self.assertEqual(set(VENUES), expected)

    def test_events_batch_supports_csv_or_sequence_and_include_markets(self):
        payload = {
            "items": [{"source": "polymarket", "id": "31552", "markets": []}],
            "not_found": ["kalshi:MISSING"],
            "_meta": {"as_of": "2026-12-10T07:00:00Z"},
        }
        opener = FakeOpener({"/api/v1/events/batch": payload})
        client = Client(opener=opener)

        res1 = client.events_batch(["polymarket:31552", "kalshi:MISSING"])
        self.assertEqual(res1, payload)
        self.assertEqual(query(opener.urls[-1]), {"ids": "polymarket:31552,kalshi:MISSING"})

        res2 = client.events_batch(
            "polymarket:31552,kalshi:MISSING", include_markets=True, markets_limit=5
        )
        self.assertEqual(res2, payload)
        self.assertEqual(
            query(opener.urls[-1]),
            {
                "ids": "polymarket:31552,kalshi:MISSING",
                "include_markets": "true",
                "markets_limit": "5",
            },
        )

    def test_brief_supports_markdown_alias_identically_to_md(self):
        def answer(url):
            if query(url)["format"] in ("md", "markdown"):
                return "# Question — Markdown\n".encode()
            return {"title": "Question"}

        opener = FakeOpener({"/api/v1/events/kalshi/A%2FB/brief": answer})
        client = Client(opener=opener)
        self.assertEqual(
            client.event_brief("kalshi", "A/B", format="markdown"),
            "# Question — Markdown\n",
        )
        self.assertEqual(query(opener.urls[-1]), {"format": "markdown"})

    def test_compare_pairs_accepts_any_venue_and_keeps_new_fields(self):
        payload = {
            "left": "kalshi",
            "right": "limitless",
            "pairs": [
                {
                    "question": "Fed decision",
                    "proposition_id": "prop_123",
                    "match_confidence": 0.91,
                    "resolution_diff": {"has_material_diff": True, "diffs": []},
                }
            ],
            "total": 1,
            "matched": 1,
            "method": "auto",
            "_meta": {},
        }
        opener = FakeOpener({"/api/v1/compare/pairs": payload})
        res = Client(opener=opener).compare_pairs("kalshi", "limitless", limit=10)
        self.assertEqual(res, payload)
        self.assertEqual(
            query(opener.urls[-1]), {"left": "kalshi", "right": "limitless", "limit": "10"}
        )

    def test_status_preserves_capabilities_coverage_and_hot_set_freshness(self):
        payload = {
            "api_version": "2.23.0",
            "as_of": "2026-12-10T07:55:00Z",
            "venues": {
                "polymarket": {
                    "checked_at": "2026-12-10T07:52:00Z",
                    "late": False,
                    "in_totals": True,
                    "capabilities": {"quote_kind": "book", "is_play_money": False},
                    "observed_coverage": {"open_markets": 120000, "priced_pct": 54.6},
                    "hot_set_freshness": {"p50_age_s": 25.0, "published_markets": 1349},
                }
            },
            "_meta": {},
        }
        opener = FakeOpener({"/api/v1/status": payload})
        self.assertEqual(Client(opener=opener).status(), payload)


@unittest.skipUnless(POLL_WATCHLIST_PATH.exists(), "examples/poll_watchlist.py not present")
class PollWatchlistExampleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("poll_watchlist", POLL_WATCHLIST_PATH)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        cls.mod = mod

    def test_chunk_batch_keys_respects_50_key_and_12000_char_limits(self):
        keys = [f"kalshi:M{i}" for i in range(105)]
        chunks = self.mod.chunk_batch_keys(keys)
        self.assertEqual([len(c) for c in chunks], [50, 50, 5])

        long_keys = [f"kalshi:{'x' * 3000}-{i}" for i in range(6)]
        char_chunks = self.mod.chunk_batch_keys(long_keys)
        self.assertGreater(len(char_chunks), 1)
        for chunk in char_chunks:
            self.assertLessEqual(len(chunk), 50)

    def test_pattern_a_batch_refresh_handles_not_found_and_503_without_etag(self):
        calls = []

        class BatchOpener:
            def __call__(self, request, timeout=None):
                calls.append(request)
                q = query(request.full_url)
                self.assert_no_etag_or_since(request, q)
                if len(calls) == 1:
                    raise HTTPError(request.full_url, 503, "Busy", {}, io.BytesIO(b""))
                return FakeResponse(
                    json.dumps(
                        {
                            "items": [
                                {
                                    "source": "kalshi",
                                    "id": "K1",
                                    "question": "Q1",
                                    "probability": 0.52,
                                    "quote_tier": "firm",
                                    "pdata_url": "https://pdata.world/events/kalshi/E1",
                                }
                            ],
                            "not_found": ["kalshi:MISSING"],
                            "_meta": {"as_of": "2026-12-10T08:00:00Z"},
                        }
                    ).encode()
                )

            def assert_no_etag_or_since(self, request, q):
                assert "updated_since" not in q
                assert request.get_header("If-none-match") is None

        sleeps = []
        client = Client(retries=0, opener=BatchOpener())
        snaps, active = self.mod.refresh_watchlist(
            client, ["kalshi:K1", "kalshi:MISSING"], sleep=sleeps.append
        )
        self.assertEqual(len(calls), 2)
        self.assertEqual(sleeps, [1.0])
        self.assertEqual(active, ["kalshi:K1"])
        self.assertEqual(
            snaps,
            [
                {
                    "key": "kalshi:K1",
                    "question": "Q1",
                    "probability": 0.52,
                    "quote_tier": "firm",
                    "pdata_url": "https://pdata.world/events/kalshi/E1",
                    "as_of": "2026-12-10T08:00:00Z",
                }
            ],
        )

    def test_pattern_b_incremental_poller_etag_304_empty_and_watermark(self):
        responses = [
            # Poll 1: page with two items; watermark advances only after processing.
            (
                200,
                {
                    "items": [
                        {
                            "source": "kalshi",
                            "id": "M1",
                            "question": "Q1",
                            "probability": 0.4,
                            "quote_tier": "firm",
                            "changed_at": "2026-12-10T07:50:00Z",
                            "pdata_url": "https://pdata.world/events/kalshi/E1",
                        }
                    ],
                    "_meta": {"as_of": "2026-12-10T07:51:00Z"},
                },
                {"ETag": 'W/"page1"'},
            ),
            # Poll 2 (new watermark URL -> NO If-None-Match): inclusive overlap returns M1 again + M2
            (
                200,
                {
                    "items": [
                        {
                            "source": "kalshi",
                            "id": "M1",
                            "question": "Q1",
                            "probability": 0.4,
                            "quote_tier": "firm",
                            "changed_at": "2026-12-10T07:50:00Z",
                            "pdata_url": "https://pdata.world/events/kalshi/E1",
                        },
                        {
                            "source": "kalshi",
                            "id": "M2",
                            "question": "Q2",
                            "probability": 0.6,
                            "quote_tier": "indicative",
                            "changed_at": "2026-12-10T07:50:05Z",
                            "pdata_url": "https://pdata.world/events/kalshi/E2",
                        },
                    ],
                    "_meta": {"as_of": "2026-12-10T07:52:00Z"},
                },
                {"ETag": 'W/"page2"'},
            ),
            # Poll 3: empty page -> watermark unchanged, next poll repeats URL & sends If-None-Match
            (200, {"items": [], "_meta": {"as_of": "2026-12-10T07:53:00Z"}}, {"ETag": 'W/"empty"'}),
            # Poll 4: 304 Not Modified on identical URL
            (304, None, {"ETag": 'W/"empty"'}),
        ]
        seen_headers = []

        def opener(request, timeout=None):
            seen_headers.append(
                (request.full_url, request.get_header("If-none-match"))
            )
            status, body, hdrs = responses.pop(0)
            if status == 304:
                raise HTTPError(request.full_url, 304, "Not Modified", hdrs, io.BytesIO(b""))
            return FakeResponse(json.dumps(body).encode(), headers=hdrs)

        poller = self.mod.IncrementalMarketPoller(
            source="kalshi",
            initial_since="2026-12-10T07:45:00Z",
            overlap_seconds=1,
            opener=opener,
            sleep=lambda _: None,
        )

        # If processing raises, watermark must NOT advance.
        err_poller = self.mod.IncrementalMarketPoller(
            source="kalshi",
            initial_since="2026-12-10T07:45:00Z",
            overlap_seconds=1,
            opener=lambda req, timeout=None: FakeResponse(
                json.dumps(responses[0][1]).encode(), headers=responses[0][2]
            ),
            sleep=lambda _: None,
        )
        with self.assertRaises(RuntimeError):
            err_poller.poll_once(process_item=lambda _row: (_ for _ in ()).throw(RuntimeError("boom")))
        self.assertEqual(err_poller.watermark, "2026-12-10T07:45:00Z")

        batch1 = poller.poll_once()
        self.assertEqual([r["key"] for r in batch1], ["kalshi:M1"])
        self.assertEqual(poller.watermark, "2026-12-10T07:49:59Z")
        self.assertIsNone(seen_headers[0][1])

        batch2 = poller.poll_once()
        # M1 at identical timestamp was deduplicated; only M2 emitted.
        self.assertEqual([r["key"] for r in batch2], ["kalshi:M2"])
        self.assertEqual(poller.watermark, "2026-12-10T07:50:04Z")
        # URL changed, so If-None-Match was NOT sent.
        self.assertIsNone(seen_headers[1][1])

        batch3 = poller.poll_once()
        self.assertEqual(batch3, [])
        self.assertEqual(poller.watermark, "2026-12-10T07:50:04Z")

        batch4 = poller.poll_once()
        self.assertEqual(batch4, [])
        # Identical URL repeated -> If-None-Match sent!
        self.assertEqual(seen_headers[3][1], 'W/"empty"')
        self.assertEqual(seen_headers[3][0], seen_headers[2][0])


@unittest.skipUnless(os.environ.get("PDATA_LIVE"), "set PDATA_LIVE=1 to hit the live API")
class LiveSmokeTest(unittest.TestCase):
    def test_live_endpoints_answer(self):
        client = Client()
        top = client.markets(sort="-volume_24hr", page_size=3)
        self.assertEqual(len(top["items"]), 3)
        first = top["items"][0]
        event = client.event(first["source"], first["event_id"], markets_limit=1)
        self.assertIn(event["kind"], ("live", "tombstone"))
        self.assertTrue(client.summary())
        self.assertIn("files", client.bulk_index())


if __name__ == "__main__":
    unittest.main()
