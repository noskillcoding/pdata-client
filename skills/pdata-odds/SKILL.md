---
name: pdata-odds
description: >-
  Find and cite read-only prediction-market odds, probabilities, price history,
  cross-venue price gaps, resolution rules, and settled results across 14 public
  venues (Polymarket, Kalshi, Manifold, Myriad, Limitless, Predict, Opinion,
  Gemini, Hyperliquid, MNX, Seer, XO Market, Polymarket US, Crypto.com) via
  pdata.world. Use when a user asks about market odds, implied probabilities,
  forecast calibration, or event outcomes. Do not use for placing orders,
  wallet signing, account trading, or financial advice.
metadata:
  author: pdata.world
---

# Prediction-market odds with pdata

Use pdata to retrieve read-only odds, price history, resolution rules, and
settled results across 14 public venues. Match the venue, question, outcome, and
resolution rules before quoting. Always fetch fresh data before quoting.

## MCP

Connect to `https://api.pdata.world/mcp` over Streamable HTTP. No key or
account is required. API 2.23.0 exposes 20 read-only tools. Call `tools/list`
for the input schemas.

- Find IDs with `search_suggest(q)`, then follow the hit's `event_path`.
  Use `list_events` and `list_markets` for filtered results.
- Read compact event data with `get_event_brief`. Check `outcomes_total`
  against the returned outcomes. Use `get_event` for full markets and
  `get_market` for a specific price, live `quote` (when active on hot sets,
  `price_source="hot_quote"`), or archived result.
- Use `get_markets` for up to 50 listing rows by `source:market_id`
  (REST also exposes `/events/batch` for up to 50 `source:event_id` keys).
- Use `compare_pairs` for matched prices across any two public venues
  (defaults to Polymarket and Kalshi; pass `left` and `right` for other pairs).
  Read `resolution_diff`, `match_confidence`, both sets of rules, and compare
  observation times.
- Use `get_event_history` for price and 24-hour volume by market, and
  `get_status` for venue clocks, `capabilities`, `observed_coverage`, and
  `hot_set_freshness`.
- For research, call `search(query)` for event IDs, titles, and links, then
  `fetch(id)` for a Markdown brief and its citation.

Use `page` and `page_size` on `list_events`, `list_markets`, and
`list_news_movers`. Use `limit` on `closing_soon`, `search_suggest`,
`list_countries`, `get_event_similar`, and `compare_pairs`, and `markets_limit`
on `get_event` and `get_event_history`. On `closing_soon`, `status=open`
aliases `status=closing-soon` (open within 36h) rather than arbitrary future
`active=true` markets. Event and market list tools and `closing_soon` default to
lean rows; pass `view=full` for more fields.

## REST & curl fallback

If MCP is unavailable, send GET requests to `https://api.pdata.world/api/v1`
(no auth):

```sh
curl 'https://api.pdata.world/api/v1/search/suggest?q=fed+rate+cut&limit=5'
curl 'https://api.pdata.world/api/v1/markets?closed=false&search=fed+rate+cut&page_size=5&view=lean'
curl 'https://api.pdata.world/api/v1/events/polymarket/31552/brief?format=md'
curl 'https://api.pdata.world/api/v1/events/batch?ids=polymarket:31552&include_markets=true'
curl 'https://api.pdata.world/api/v1/markets/batch?ids=polymarket:561261'
curl 'https://api.pdata.world/api/v1/compare/pairs?left=polymarket&right=kalshi&limit=5'
curl 'https://api.pdata.world/api/v1/status'
```

- `/events/{source}/{id}/brief` accepts `?format=md` (or `Accept: text/markdown`);
  the site also serves `https://pdata.world/events/{source}/{id}.md`.
- REST list endpoints default to full rows; pass `view=lean` for compact rows.
  On paged lists, `limit` aliases `page_size` (give both the same value if both
  are passed). A false `meta.total_counted` means the total was skipped.
- `/markets/batch` and `/events/batch` accept up to 50 `source:id` keys (max
  12,000 query chars) and return missing keys in `not_found`.

## Prices, clocks, and concise citation

- `probability` is a 0–1 fraction (multiply by 100 for %). Volume is in USD on
  every venue except Manifold, which uses play-money mana.
- Check `quote_tier` before quoting and label non-firm prices by tier (e.g.
  `indicative`, `thin`, `one_sided`, `stale`). Report missing prices as
  unavailable. On closed markets, read the settled result separately from the
  last recorded price.
- When `price_source` is supplied, read `quote.probability` for `hot_quote` or
  the row's `probability` for `bulk_row`.
- `_meta.as_of` is response time; `_meta.data_as_of` is stored write time when
  available; row `changed_at` dates the last material change and `checked_at`
  gives the census start time. Use `_meta.venues` or `/status` for cycle period
  and coverage.
- Keep citations concise: use `_meta.cite_as` when present, credit
  `pdata.world` (CC BY 4.0), state venue, question, outcome, price, tier (if
  non-firm), and UTC timestamp, and link `pdata_url` or `_meta.canonical_url`.

## Limits

Send a descriptive `User-Agent`. Published rate limit: 50 req/s per IP (bursts
to 100). Respect `Retry-After` on `429` or `503`. Use
[bulk files](https://api.pdata.world/bulk/) for whole tables. See
[OpenAPI](https://api.pdata.world/openapi.json) and the
[agent guide](https://pdata.world/agents.md).
