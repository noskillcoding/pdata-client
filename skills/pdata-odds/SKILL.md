---
name: pdata-odds
description: Use for questions about current odds, election forecasts, Fed decisions, event probabilities or changes in prediction markets. Fetch and cite read-only pdata.world prices, history and rules across Polymarket, Kalshi and 12 other venues. No trading.
metadata:
  author: pdata.world
---

# Prediction-market odds with pdata

Fetch fresh data before quoting odds. Match venue, question, outcome, and
resolution rules before comparing markets.

## Answer a question about odds

1. Start with `list_events(search=..., closed=false, hide_ended=true, page_size=5)`.
   Search short English entity names. For one venue use `source` here.
   `search_suggest(q=..., limit=5)` spans venues and accepts 1–20 hits.
2. Check title, year and outcome. For example, a party nomination differs
   from the general election. Ask if the intended event is ambiguous.
3. Pass the row's `source` and `id` to `get_event_brief(source, event_id)`.
   Check status and `rules_apply_to`. Use `get_event` for missing outcomes
   or rules. If no current quote is available, say so. Never average venues.

## Citation rules

- Cite **pdata.world** (CC BY 4.0 aggregation) with the UTC data time and the
  item's human `pdata_url` (e.g. `https://pdata.world/events/polymarket/31552`)
  or `_meta.cite_as` — never `api.pdata.world` URLs in user-facing answers.
- Keep the MCP tool's `Source:` line or Markdown brief citation when relaying
  results, and label any non-firm `quote_tier`.

## MCP

Connect to `https://api.pdata.world/mcp` over Streamable HTTP (no API key).
The server exposes 20 read-only tools (`tools/list` for schemas):

- **Find:** `search_suggest(q)` for event/market IDs (`event_path`), or
  `list_events` / `list_markets` / `closing_soon` / `list_countries` for
  filtered listings (default `view=lean`; pass `view=full` for rules).
- **Read:** `get_event_brief` for compact JSON, `get_event` for full markets,
  `get_market` for one market's live `quote` (`price_source="hot_quote"`) or
  archived record, and `get_markets` for up to 50 `source:market_id` keys.
- **Compare & history:** `compare_pairs` for firm-quoted pairs across any two
  public venues (`left`, `right`; read `resolution_diff` and both rules),
  `get_event_similar` for neighbors, and `get_event_history` for price/volume
  series.
- **News, map & status:** `list_news_movers`, `news_movers_by_category`,
  `map_heat`, `map_timeline`, `get_summary`, and `get_status` (venue clocks,
  `observed_coverage`, `hot_set_freshness`).
- **Research:** `search(query)` for event IDs/links and `fetch(id)` for a
  Markdown brief.

Pagination: `page`/`page_size` on `list_events`, `list_markets`,
`list_news_movers`; `limit` on `closing_soon`, `search_suggest`,
`list_countries`, `get_event_similar`, `compare_pairs`; `markets_limit` on
`get_event` and `get_event_history`.

## REST and Markdown fallback

Send GET requests to `https://api.pdata.world/api/v1`:

- Search: `/search/suggest?q=fed+rate+cut&limit=5`
- Filter: `/markets?closed=false&search=fed+rate+cut&page_size=5&view=lean`
- Brief: `/events/{source}/{id}/brief?format=md` (or `Accept: text/markdown`,
  or `https://pdata.world/events/{source}/{id}.md`)
- Batch: `/markets/batch?ids={source}:{market_id},...` and
  `/events/batch?ids={source}:{event_id},...` (up to 50 keys)
- History & clocks: `/events/{source}/{id}/history?range=7d&market_id={market_id}`
  and `/status`

## Bulk exports and read-only SQL

- Nightly exports at `https://api.pdata.world/bulk/index.json`: `.jsonl.gz`
  for all 4 datasets (`markets-open`, `events-open`, `resolved`,
  `resolved-markets`) and ZSTD `.parquet` for the 3 flat tables.
- Read-only Postgres (`pg.pdata.world`, port `6433`, db `pdata_new`, user
  `pdata_readonly`, 5s timeout): query `pdata_public.events`, `markets`,
  `source_stats`, `source_status`, `resolved_markets`, plus
  `market_snapshots`, `market_snapshots_daily`, and `market_status_log`.

## Prices and clocks

- `probability` is 0–1 (multiply by 100 for %). Volume is USD on every venue
  except Manifold (play-money mana).
- Read `quote_tier` before quoting (`firm`, `indicative`, `thin`, `one_sided`,
  `stale`, `empty`, `unknown`, `untraded`, `settled`) and label non-firm
  prices. Check `quotable`, `price_basis`, `price_source`, and read closed
  market `result` separately from last recorded price.
- `_meta.data_as_of` dates stored data; `_meta.as_of` dates the response;
  `_meta.venues` and `/status` give each venue's completed cycle and coverage.

## Limits

Send a descriptive `User-Agent`. Rate limit is 50 req/s per IP (burst 100);
respect `Retry-After` on 429/503 and use bulk files for full-table scans.
See [OpenAPI](https://api.pdata.world/openapi.json) and the
[agent guide](https://pdata.world/agents.md).
