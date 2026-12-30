# pdata-client

Python client, AI-assistant plugins and sample data for **[pdata.world](https://pdata.world)**,
a free, read-only API for prediction-market data from 14 venues. It covers Polymarket, Kalshi,
Manifold, Myriad, Limitless, Predict, Opinion, Gemini, Hyperliquid, MNX, Seer, XO Market,
Polymarket US and Crypto.com.

Single trades come as free Parquet files, day by day: Kalshi since June 2021, Polymarket since
November 2022, Polymarket US since 29 October 2025 and Hyperliquid since May 2026. Parlays and
price markets that repeat every 12 hours or faster are left out. Trades of Kalshi, Polymarket
and Hyperliquid also come live, on Polymarket with the wallets.

[![Connect to Claude](https://raw.githubusercontent.com/noskillcoding/pdata-client/main/.github/connect-to-claude.svg)](https://claude.ai/directory/connectors/pdata-prediction-markets)

```bash
pip install pdata-client
```

```python
from pdata import Client

pd = Client()
page = pd.markets(source=["kalshi", "polymarket"], closed=False, sort="-volume_24hr", page_size=5, view="full")
for market in page["items"]:
    outcomes = market.get("outcomes")
    if outcomes:
        print(market["source"], market["question"], outcomes[0], market.get("probability"), market.get("quote_tier"))
```

**Cite as** pdata.world, *Prediction-market prices, volumes and results*, snapshot
2026-12-10, CC BY 4.0. [Snapshot DOI 10.5281/zenodo.25050818](https://doi.org/10.5281/zenodo.25050818).
For the dataset across versions, use [concept DOI 10.5281/zenodo.23211610](https://doi.org/10.5281/zenodo.23211610).

## Install

```bash
pip install pdata-client
# or the latest commit:
pip install git+https://github.com/noskillcoding/pdata-client
```

The client uses only the standard library and runs on Python 3.9 or later. `to_frame`
needs pandas (`pip install "pdata-client[pandas]"`); nothing else does. To embed the client,
copy the files of [`src/pdata/`](https://github.com/noskillcoding/pdata-client/tree/main/src/pdata/)
into one package. It sends `pdata-client/<version> (+https://pdata.world/agents)` as
its User-Agent. Pass `user_agent=` to name your own project.

## New in 0.4

0.4 follows API 2.29.0 and 2.30.0. One line each:

```python
from pdata import Client, TradeList, explain, to_frame

pd = Client()
bars = pd.candles("polymarket", "561261", "1h", fill=True)     # prices paid, by hour, with vwap
trades = pd.trades("polymarket", "561261", start="2026-12-01")  # single trades of one market
page = pd.fresh_trades(market_id="polymarket:561261", newest=50)  # its newest trades, one page
live = pd.stream(market_id="polymarket:561261", seconds=600)    # trades as they come
pairs = pd.questions(sort="venues")                              # questions that several venues ask
nvda = pd.company("NVDA")                                        # markets about a company
book = pd.order_book("polymarket", "561261", amount_usd=500)     # what buying $500 costs now
who = pd.trade_parties("polymarket", "561261")                   # who took and who made each trade
top = pd.holders("polymarket", "561261")                         # largest holders of each outcome
pay = pd.rewards(source="polymarket")                            # rewards for waiting orders
files = pd.history("trades", source="polymarket", start="2026-12-01", end="2026-12-08")
```

Market 561261 is about the 2028 US presidential election, so these lines work until then.
Find other markets with `pd.search("fed decision")`,
`pd.event(source, event_id)["markets"]` or `pd.company("NVDA")["markets"]`.

- **Pages.** `candles` and `trades` read every page by themselves. They stop after
  `max_items` rows (100,000 candles, 10,000 trades by default). Then `stopped_early` is
  true, and `next_cursor` goes on: pass it as `cursor`.
- **What is missing stays with the rows.** `gaps` lists spans the files lack, `note` says
  what else to know, and `complete_until` says up to when the trades are complete. A gap is
  missing data, not a time without trading. `to_frame(answer)` (needs pandas) keeps these
  in `frame.attrs` and warns when the rows are not the whole span.
- **`fill=True`** gives a bar for every hour or day from the first trade to the payout. A
  bar without trades repeats the last price, has no volume and says `filled: true`. Nothing
  is filled inside a gap.
- **`vwap`** is the average price of the first outcome, weighted by contracts.
- **Fresh trades** come from Kalshi within seconds (with the buyer's side), from Polymarket
  within about 6 minutes and from Hyperliquid within seconds (its live feed does not say buy
  or sell). They are `provisional` until the venue's daily file. `_meta.live` gives each
  venue's delay and `complete_until`; `complete_except` lists the gaps before it, and trades
  that still wait for their market's name. Fresh trades reach about 72 hours back; where pdata
  began to read a venue later than that, the first page begins with a `gap` entry that says so.
- **How far back.** The first days of the files stand at the top of this page. A few days are
  incomplete or missing, most of them on Polymarket US: `index.json` and
  [Checks](https://pdata.world/data/checks) name them. The table `quotes_hourly` has the best
  bid, best offer and open interest of Kalshi's markets at the end of every hour since 11 May
  2026. Before a border day in November 2026 it holds only markets that traded 1,000 contracts
  or more over their life, with those still open or closed after it.
- **History files** are Parquet, listed in `https://data.pdata.world/v1/index.json`.
  `history()` downloads the files of a table and span, checks each one's SHA-256 against the index, and keeps
  them in `pdata-history/` with their folders. It refuses more than `max_bytes` (2 GB by
  default) before it fetches anything. Read the files in `paths`, not the whole folder, with
  DuckDB, Polars or pandas: `duckdb.sql(f"SELECT * FROM read_parquet({files['paths']})")`.
  Once the final file of a day is in the folder, `history()` deletes the provisional one if it wrote
  it itself, and lists it in `removed`. It deletes nothing else in the folder.

### Fresh trades: three kinds of entry

Every entry of `fresh_trades` and `stream` has a delivery number `n` and a `kind`:

| `kind` | What it means | What to do |
|---|---|---|
| `trade` | One trade | Add it |
| `replace` | A correction: every trade of `source` from `from` to `to` is now the list in `trades` (it may be empty) | Remove what you hold of that venue in that span, then add these. Never add them on top |
| `gap` | Trades from `from` to `to` may be missing (`open`), came after all (`filled`), or come only with the daily file (`lost`). `to: null`: it goes on | Do not read the span as "no trades". A later `gap` with the same `gap_id` closes it |

Entries come as the server sends them. `explain(entry)` gives one sentence that says the
same. `TradeList` does the work:

```python
book = TradeList()
for entry in pd.stream(source="polymarket", max_items=500):
    book.add(entry)
    if entry["kind"] != "trade":
        print(explain(entry))
book.trades     # every trade as it stands now, oldest first
book.open_gaps  # spans that may still miss trades
book.cursor     # pd.stream(since=book.cursor) goes on from here later
```

Taking the cursor first misses nothing, even if the line breaks before the first trade:
`since = pd.fresh_trades(since="now")["next"]`, then `pd.stream(since=since, ...)`.

`stream()` goes on by itself. The server ends each stream after 30 to 40 minutes; the client
reconnects with `Last-Event-ID` and misses nothing. After a network error, 429 or 503 it
waits as long as `Retry-After` says. A cursor older than about 72 hours raises
`CursorExpired`, a `PdataError` with code `cursor_expired`: go on from its `cursor`; the
trades before its `snapshot_before` are in the history files. Limits:
5 streams per address, 20 without a filter by market, event, ticker or question.

### Three sample rows per answer

Real answers of 27 and 28 December 2026, with fewer columns than you get. Only the wallets,
names and amounts under `holders`, and the last two rows under `fresh_trades`, are made up to
show the shape.

`candles("polymarket", "561261", "1h", fill=True)["items"]`

| t | open | high | low | close | vwap | volume | cash_volume | trade_count | filled |
|---|---|---|---|---|---|---|---|---|---|
| 2026-12-27T00:00:00Z | 0.151 | 0.151 | 0.151 | 0.151 | 0.151 | 1 | 0.151 | 1 | false |
| 2026-12-27T01:00:00Z | 0.151 | 0.151 | 0.151 | 0.151 | null | 0 | 0 | 0 | true |
| 2026-12-27T02:00:00Z | 0.153 | 0.153 | 0.153 | 0.153 | 0.153 | 326.7974 | 50 | 1 | false |

`trades("polymarket", "561261")["items"]`

| traded_at | seq | price | quantity | taker_side | taker_action |
|---|---|---|---|---|---|
| 2026-12-27T23:12:43Z | 1 | 0.16 | 34734.6275 | yes | buy |
| 2026-12-27T22:39:53Z | 1 | 0.159 | 6.2893 | yes | buy |
| 2026-12-27T22:17:38Z | 1 | 0.159 | 62.8931 | yes | buy |

`fresh_trades(source="polymarket")["entries"]`

| n | kind | source | traded_at | price | quantity | taker_side | status | from, to |
|---|---|---|---|---|---|---|---|---|
| 357299 | trade | polymarket | 2026-12-28T22:24:19Z | 0.171 | 10.4094 | yes | provisional | |
| 357310 | replace | polymarket | | | | | | 22:24:00 to 22:25:00, two trades |
| 357311 | gap | polymarket | | | | | | from 22:26:00, `to: null`, `open` |

`questions(sort="venues")["items"]`

| question_id | title | venues | volume_24hr_usd | tickers |
|---|---|---|---|---|
| prop_4ae740aa636c2254 | 2028 U.S. Presidential Election winner? | polymarket 60, kalshi 54, predict 49, … | 1127976 | |
| prop_65ea0870355b4665 | 2028 Democratic presidential nominee | kalshi 89, polymarket 60, predict 53, … | 2448290 | |
| prop_fc62c74c7b8f3eb0 | 2028 Republican presidential nominee | kalshi 70, polymarket 43, predict 42, … | 1686785 | |

`companies()["items"]`

| company_id | name | ticker | open_markets | volume_24hr | sources |
|---|---|---|---|---|---|
| anthropic | Anthropic PBC | ANT | 734 | 3136241 | gemini, hyperliquid, kalshi, … |
| nvidia | NVIDIA Corporation | NVDA | 1313 | 1263267 | gemini, hyperliquid, kalshi, … |
| openai | OpenAI Group PBC | null | 816 | 1148919 | gemini, kalshi, limitless, … |

`company("NVDA")["markets"]`

| source | id | question | relationship_type | match_type | confidence | event_type |
|---|---|---|---|---|---|---|
| xo | 72298 | NVIDIA restatement by March 31, 2027? | issuer | name | 0.9 | legal |
| polymarket | 7362309 | Will the average Ornn H200 rental price in December 2026 be above $5.50? | product | product | 0.75 | product |
| kalshi | KXJENSENOUT-26 | Will the CEO of NVIDIA Corporation leave in 2026? | issuer | series | 0.95 | leadership |

`order_book("polymarket", "561261")`: `bids`, `asks`, then `buy_yes` and `buy_no`

| part | price | contracts | usd | average_price |
|---|---|---|---|---|
| bids[0] | 0.166 | 20 | 3.32 | |
| asks[0] | 0.171 | 2494.1813 | 426.5 | |
| buy_yes[0] (amount_usd 500) | | 2921.48 | 500 | 0.1711 |

`holders("polymarket", "561261")["outcomes"]`

| outcome | wallet.short | wallet.name | quantity |
|---|---|---|---|
| Yes | 0x9b8a…d2c3 | made-up-name | 88000 |
| Yes | 0x1f3a…b1c2 | null | 12000 |
| No | 0x1f3a…b1c2 | null | 5000 |

`rewards(source="polymarket")["items"]`

| source | market_id | program | daily_amount_usd | max_spread | min_size |
|---|---|---|---|---|---|
| polymarket | 1107878 | liquidity | 5000 | 0.035 | 50 |
| polymarket | 1553591 | liquidity | 1500 | 0.035 | 200 |
| polymarket | 2749439 | liquidity | 1500 | 0.025 | 100 |

`history("trades", source="polymarket", start="2026-12-26", end="2026-12-28")["files"]`

| path | rows | provisional | status |
|---|---|---|---|
| trades/source=polymarket/month=2026-12/day-26-part-0-r1.parquet | 428016 | false | pass |
| trades/source=polymarket/month=2026-12/day-27-part-0-r1.parquet | 422607 | false | pass |

### Dune's column, our column

For readers of Dune's `prediction_markets` tables (`trades`, `ohlcv_hourly`,
`open_interest_hourly`, `markets`). In the first seven rows, pdata's column says what the
table in the [agent guide](https://pdata.world/agents.md) says; here "Where" names the
client's methods.

| Dune's column | pdata's column | Where |
|---|---|---|
| `trade_id` | `trade_id` (null on Polymarket, which gives none) | `fresh_trades` |
| `tx_hash` | `transaction_hash` | Polymarket: `trade_parties` |
| `trader_address` | `taker.wallet`; the makers in `trade_parties` | `fresh_trades` |
| `amount_usd` | `cash_volume` | `fresh_trades`, `candles`, history files |
| side (`BUY` or `SELL`) | `taker_action` (`buy`, `sell`); `taker_side` is the outcome the taker ended up holding (see below) | `fresh_trades`, `trades` |
| `fee_usd` | not given | |
| block time (`executed_at`) | `traded_at`; `seen_at` is when pdata read it | `fresh_trades`, `trades` |
| `venue` | `source` | everywhere |
| `market_id` | `market_id`. On Polymarket it is Polymarket's numeric market ID, not the condition ID | everywhere |
| `num_contracts` | `quantity` | `fresh_trades`, `trades` |
| `price` (probability of Yes) | `price`: price of the market's first outcome, 0 to 1 | `fresh_trades`, `trades` |
| `block_month` | the folder `month=` or `year=` of a file | history files |
| `hour` (`ohlcv_hourly`) | `t`; `hour_start` in the files | `candles(..., "1h")`, `candles_hourly` |
| `open`, `high`, `low`, `close` | the same; `open_prob` to `close_prob` in the files | `candles`, `candles_hourly`, `market_days` |
| `close` of a settled market's last candle (the settlement value) | `close` stays the last trade; that bar has `payout` | `candles` |
| `vwap` | `vwap` | `candles` |
| `volume_contracts` | `volume` | `candles`, `candles_hourly`, `market_days` |
| `volume_usd` | `cash_volume` | `candles`, `candles_hourly`, `market_days` |
| `trade_count` | `trade_count` (as the venue counts trades: do not compare across venues) | `candles` |
| `is_forward_filled` | `filled` (with `fill=True`) | `candles` |
| `market_oi_yes_contracts` (`open_interest_hourly`) | `open_interest`: at the end of every hour on Kalshi since 11 May 2026; once a day in `market_days` (contracts on Kalshi, dollars on Polymarket); each change in the table `open_interest` | `quotes_hourly`, `market_days`, `open_interest` |
| `yes_outcome_name`, `no_outcome_name` | `yes_name`, `no_name` | history file `markets` |
| `market_end_time`, `settlement_ts` | `end_date`, `settled_at` | history file `markets` |
| `resolved_outcome`, `settlement_value_usd` | `resolved_outcome`, `settlement_value` | history file `markets` |
| `floor_strike`, `cap_strike` | `strike_low`, `strike_high` | history file `markets` |
| `is_parlay` | parlays are left out; their daily totals are in `series_days` | history files |

pdata's `taker_side` is the outcome the taker ended up holding: buying the first outcome
and selling the second are both `yes`. Kalshi's trades have it live, and in the daily files
since the end of December 2026 where pdata's live record matches the day; older ones get it
about seven weeks after the trade, and it is null until then. Polymarket US never gives it.

## What the client covers

API 2.33.3 serves REST at `https://api.pdata.world/api/v1` with no API key or signup.

| Method | API operation | What it returns |
|---|---|---|
| `markets(**filters)`, `iter_markets(...)` | `GET /markets` | Markets, one page or all pages |
| `market(source, id)` | `GET /markets/{source}/{id}` | One market |
| `markets_batch(ids)` | `GET /markets/batch` | Up to 50 markets by `source:market_id`, with missing keys in `not_found`; `include_archived=True` adds final records |
| `top_movers(...)`, `closing_soon(...)` | `GET /markets/top-movers`, `/markets/closing-soon` | Large 24-hour price changes or upcoming closes |
| `events(**filters)`, `iter_events(...)` | `GET /events` | Events that group the markets of a question |
| `events_batch(ids, ...)` | `GET /events/batch` | Up to 50 events by `source:event_id`, with optional `include_markets=True` |
| `event(source, id)` | `GET /events/{source}/{id}` | One event with its markets or archived results |
| `event_brief(source, id, format="md")` | `GET /events/{source}/{id}/brief` | A compact event brief, as JSON or Markdown (`"md"` / `"markdown"`) |
| `event_history(source, id, range=...)` | `GET /events/{source}/{id}/history` | Price and 24-hour volume series for `24h` to `1y` or `all`, or `start` and `end`; `interval="1h"`; `price="trades"` |
| `similar_events(source, id)` | `GET /events/{source}/{id}/similar` | Similar events |
| `compare_pairs(left=..., right=...)` | `GET /compare/pairs` | Matched questions across any two public venues with `resolution_diff` and `match_confidence` |
| `search(q, ticker=..., closed=...)` | `GET /search/suggest` | Events and markets by title, by company, or also those that are over |
| `candles(source, id, interval, fill=...)` | `GET /markets/{source}/{id}/candles` | Prices paid by hour or day, with `vwap`, all pages |
| `trades(source, id, start=..., end=...)` | `GET /markets/{source}/{id}/trades` | Single trades of one market, all pages |
| `fresh_trades(...)`, `stream(...)` | `GET /trades`, `/trades/stream` | The newest trades of Kalshi, Polymarket and Hyperliquid, a page or as they come |
| `questions(...)`, `iter_questions(...)`, `question(id)` | `GET /questions`, `/questions/{id}` | Questions that two or more venues ask |
| `companies(query)`, `company(ticker)` | `GET /companies`, `/companies/{ticker}` | Companies and the open markets about them |
| `order_book(source, id)` | `GET /markets/{source}/{id}/book` | The order book now, and what buying an amount costs |
| `trade_parties(source, id)`, `holders(source, id)`, `wallet(source, wallet)` | `GET .../trades/parties`, `.../holders`, `/wallets/...` | Who traded and who holds, on Polymarket |
| `rewards(...)` | `GET /rewards` | Rewards that venues pay now |
| `history_index()`, `history_volume()` | `GET /history/index`, `/history/volume` | What the history files hold; volume by day, week or month |
| `history_files(table, ...)`, `history(table, ...)` | `https://data.pdata.world/v1/index.json` | The files of a table and span, listed or downloaded and checked |
| `status()` | `GET /status` | API version, clocks, `capabilities`, `observed_coverage` and `hot_set_freshness` for all 14 venues |
| `summary()` | `GET /summary` | Per-venue counts and 24-hour volume |
| `news_movers(...)` | `GET /news/movers` | Stories grouped from qualifying price moves |
| `bulk_index()`, `iter_bulk(kind)` | `/bulk/` | Nightly files, streamed without saving |

```python
status = pd.status()  # status["venues"]["kalshi"]["observed_coverage"]
batch = pd.markets_batch(["polymarket:561261"])
ev_batch = pd.events_batch(["polymarket:31552"], include_markets=True, markets_limit=5)
brief = pd.event_brief("polymarket", "31552", format="md")  # or format="markdown"
history = pd.event_history("polymarket", "31552", range="7d",
                           interval="1d", max_points=7, markets_limit=1)
pairs = pd.compare_pairs(left="polymarket", right="kalshi", limit=1)
lean = pd.markets(source="polymarket", view="lean", limit=5)
tier = lean["items"][0].get("quote_tier") if lean["items"] else None
clocks = lean["_meta"].get("venues", {})
```

REST defaults to full rows. Use `view="lean"` on market and event lists, top movers and
closing soon. `limit` aliases `page_size` on paged lists, including `news_movers`.
Give both aliases the same value if you supply both. Market rows expose `quote_tier`
when available. Label non-firm prices with their tier. Where present, `_meta.venues`
gives the latest completed cycle's `checked_at`, typical `cycle_period_s` and census
`coverage` by venue.

JSON methods return the decoded response unchanged. A Markdown brief (`format="md"` or
`format="markdown"`) returns a string. API errors raise `PdataError` with a `code` and
`message`. See the [API reference](https://api.pdata.world/docs) and
[OpenAPI](https://api.pdata.world/openapi.json).

Install with `python -m pip install pdata-client`. Run these from the repository root.
The live examples use the key-free pdata.world API.

| Script | Job | Example arguments |
|---|---|---|
| [question_odds.py](examples/question_odds.py) | Find an open event and show its current quotes | `"fed decision january"` |
| [fed_odds.py](examples/fed_odds.py) | Show quotes for one Fed meeting across two selected venue events | `770451 KXFEDDECISION-27JAN` for January 2027 |
| [compare_rules.py](examples/compare_rules.py) | Read a live matched pair and its detected rule differences | `--contains "shrek"` |
| [venue_cycle.py](examples/venue_cycle.py) | Estimate a venue's next listing scan, optionally waiting for one refresh | `kalshi` |
| [price_history_csv.py](examples/price_history_csv.py) | Write daily price observations with UTC timestamps to stdout | `kalshi KXFEDDECISION-27JAN --range 7d` |
| [news_moves.py](examples/news_moves.py) | Rank moves in the current news feed | `--limit 3` |
| [calibrate_results.py](examples/calibrate_results.py) | Compute a DuckDB calibration table from local results | `data/sample-market-results.csv --as-of 2026-12-22T04:15:09.944180Z` |
| [mcp_tools.py](examples/mcp_tools.py) | List MCP tools and call `search_suggest` | Run with no arguments |
| [fed_vs_two_year.py](examples/fed_vs_two_year.py) | A Fed market's daily prices beside your two-year yields | `polymarket <market_id> your_yields.csv` |
| [earnings_vs_stock.py](examples/earnings_vs_stock.py) | An earnings market's hourly prices beside your share prices | `kalshi <market_id> your_prices.csv`, or `--ticker NVDA` to find one |
| [gpu_rental_vs_nvda.py](examples/gpu_rental_vs_nvda.py) | A market about Nvidia beside your GPU rental prices | `polymarket <market_id> your_gpu_prices.csv`, or `--ticker NVDA` |

The Fed example IDs expire as the meeting passes. Use the question example to find current event IDs.
The last three examples put pdata's prices beside a series that you bring as a CSV: a date
or UTC time, then a number. The files in [`examples/data/`](examples/data/) are made up, to
show the format. Each example writes one row per day or hour with both sides, and says on
stderr which spans either side lacks. It does not say what the comparison shows.
For watchlist batching and incremental polling, see [poll_watchlist.py](examples/poll_watchlist.py).
For the nested historical export, see [resolved_archive.py](examples/resolved_archive.py).
The [flat results sample and build instructions](data/README.md#flat-market-results) cover offline use.

## The MCP server and the assistant plugins

pdata.world hosts a read-only MCP server with 24 tools at `https://api.pdata.world/mcp`
over Streamable HTTP. It needs no API key or sign-in. The official MCP registry lists
the server as `world.pdata/mcp`.

For a first lookup, try [election odds in English](https://pdata.world/agents).
Ask for the venue, UTC data time and pdata.world event link. Check the outcome and
rules before comparing odds. For REST, import the
[Postman collection](https://pdata.world/pdata.postman_collection.json).

- **Claude** — Open [pdata Prediction Markets](https://claude.ai/directory/connectors/pdata-prediction-markets)
  and select **Connect**. Try asking “Which markets moved the most in the last 24 hours?
  Use pdata and link to each event.”
  For manual setup, open **Customize → Connectors → + Add → Add custom connector**. Enter
  `pdata` and the server URL, select **No sign in**, then **Add**. On Team and Enterprise,
  an owner adds it under **Organization settings → Connectors → Add → Custom → Web**.
  Enable pdata from **+ → Connectors** in the chat.
- **Claude Code** — Run `claude mcp add --transport http pdata https://api.pdata.world/mcp`.
  Check with `claude mcp get pdata`.
- **ChatGPT** — In an eligible web workspace, use **Plugins → + → Add custom MCP server**,
  enter `pdata` and the server URL, choose **No authentication**, then **Create as a plugin**.
  Install it and select it with `@` in a chat. In the Developer Mode interface, use
  **Settings → Apps → Advanced settings**, then **Apps → Create → Scan Tools → Create**.
- **Cursor** — Copy [`examples/mcp.json`](https://github.com/noskillcoding/pdata-client/blob/main/examples/mcp.json) to `.cursor/mcp.json` or
  `~/.cursor/mcp.json`, or merge the `pdata` entry into an existing `mcpServers` object.
- **VS Code** — In `~/.copilot/mcp-config.json` or `$COPILOT_HOME/mcp-config.json`,
  add `"pdata": {"type":"http","url":"https://api.pdata.world/mcp","tools":["*"]}`
  under `mcpServers`. For an editor-managed setup, add the entry with `type` and `url`
  under `servers` in `.vscode/mcp.json`.

See the Connect section of the [agent guide](https://pdata.world/agents.md) for full setup instructions.

- **Claude Code plugin** — For the server and skill together, run
  `claude plugin marketplace add noskillcoding/pdata-client` followed by
  `claude plugin install pdata@pdata-world`.
- **Gemini CLI** — `gemini extensions install https://github.com/noskillcoding/pdata-client`
  adds the Streamable HTTP server (`httpUrl`) and auto-discovers `skills/prediction-market-odds/SKILL.md`.
- **Skill installer** — `npx skills add noskillcoding/pdata-client` discovers
  [`prediction-market-odds`](https://github.com/noskillcoding/pdata-client/blob/main/skills/prediction-market-odds/SKILL.md).

## What is in this repository

| Path | What it is |
|---|---|
| [`src/pdata/`](https://github.com/noskillcoding/pdata-client/tree/main/src/pdata/) | The Python client, published on PyPI as `pdata-client` |
| [`.claude-plugin/`](https://github.com/noskillcoding/pdata-client/tree/main/.claude-plugin/), [`.mcp.json`](https://github.com/noskillcoding/pdata-client/blob/main/.mcp.json), [`skills/`](https://github.com/noskillcoding/pdata-client/tree/main/skills/) | Claude Code plugin, marketplace and shared skill |
| [`gemini-extension.json`](https://github.com/noskillcoding/pdata-client/blob/main/gemini-extension.json) | Gemini CLI extension |
| [`apify/`](https://github.com/noskillcoding/pdata-client/tree/main/apify/) | Source of an Apify actor that returns events with current prices |
| [`data/`](https://github.com/noskillcoding/pdata-client/tree/main/data/) | Historical samples of the bulk files, CC BY 4.0 |
| [`examples/`](https://github.com/noskillcoding/pdata-client/tree/main/examples/) | Runnable scripts and an MCP client config |
| [`history/`](https://github.com/noskillcoding/pdata-client/tree/main/history/) | Rebuild a day of Kalshi trades from Kalshi's public files and compare it with ours |

## Other ways to get the same data

- **Nightly bulk files** include `markets-open`, `events-open`, `resolved` (archived
  events) and `resolved-markets` (archived markets) as gzipped JSON Lines. Line 1 of each
  file is a manifest with the licence and field definitions. [Bulk downloads](https://api.pdata.world/bulk/)
- **Dataset snapshot** — The 2026-12-10 Zenodo snapshot contains four Parquet exports.
  The corresponding Hugging Face tag is
  [`2026-12-10`](https://huggingface.co/datasets/lowskillcoding/pdata-prediction-markets/tree/2026-12-10).
  The dataset is also listed on [Kaggle](https://www.kaggle.com/datasets/pdpdpa/pdata-prediction-markets).
- **Read-only Postgres** — The agent guide includes connection details and supported views.
  [SQL examples](https://github.com/noskillcoding/pdata-client/blob/main/examples/postgres.sql)
- **The website** — Event pages use `https://pdata.world/events/{source}/{id}`.
  [Data downloads and access methods](https://pdata.world/data)

## Sample data

The samples from 7 October 2026 include 1,000 open markets, 500 open events and 1,000
settled events. Each file starts with the manifest for that snapshot.
[`data/`](https://github.com/noskillcoding/pdata-client/tree/main/data/)

## Units and things to know

- `probability` and market prices are on a 0–1 scale.
- Volume counts contracts that pay $1 each on most venues, not the money paid;
  `cash_volume` has the money paid where it is known. Predict, Limitless and Seer
  report the cash traded, Opinion does not define its figure, and Manifold counts
  play-money mana.
- In the `resolved` archive, `probability` records the last price pdata saw. Use
  the separate result field for the reported settlement.
- A pruned event can return `"kind": "tombstone"` with archived resolutions.
  The [agent guide](https://pdata.world/agents.md) describes history and data freshness.

## Research using this data

- [How accurate were prediction-market prices a day before the result?](https://pdata.world/research/prediction-market-accuracy)
- [How prediction-market venues count volume](https://pdata.world/research/prediction-market-volume)
- [What each prediction-market API gives you](https://pdata.world/research/prediction-market-apis)
- [Same question, different price: prediction markets across venues](https://pdata.world/research/cross-venue-prices)
- [Prediction-market coverage by category](https://pdata.world/research/prediction-market-coverage)

## Citing

Credit pdata.world and link to the source. Event detail can carry a ready-made citation in
`_meta.cite_as`. When citing a specific dataset snapshot, use
[10.5281/zenodo.25050818](https://doi.org/10.5281/zenodo.25050818) for the 2026-12-10 release.
[10.5281/zenodo.23211610](https://doi.org/10.5281/zenodo.23211610) is the stable concept
DOI for all versions. GitHub's **Cite this repository** button uses
[`CITATION.cff`](https://github.com/noskillcoding/pdata-client/blob/main/CITATION.cff).

## Licence

The code, plugin files and Apify actor are under the [MIT licence](https://github.com/noskillcoding/pdata-client/blob/main/LICENSE). The pdata.world
aggregation and samples are under [CC BY 4.0](https://github.com/noskillcoding/pdata-client/blob/main/data/LICENSE.md). The underlying market data
remains subject to each venue's own terms.

pdata.world is independent and has no affiliation with the venues it tracks.

## Releasing

Keep the version in [`src/pdata/_version.py`](https://github.com/noskillcoding/pdata-client/blob/main/src/pdata/_version.py),
[`.claude-plugin/plugin.json`](https://github.com/noskillcoding/pdata-client/blob/main/.claude-plugin/plugin.json),
[`.claude-plugin/marketplace.json`](https://github.com/noskillcoding/pdata-client/blob/main/.claude-plugin/marketplace.json) and
[`gemini-extension.json`](https://github.com/noskillcoding/pdata-client/blob/main/gemini-extension.json)
and [`CITATION.cff`](https://github.com/noskillcoding/pdata-client/blob/main/CITATION.cff) in sync.
`pyproject.toml` reads the package version from `src/pdata/_version.py`. A push of a matching
`v<version>` tag triggers [`publish.yml`](https://github.com/noskillcoding/pdata-client/blob/main/.github/workflows/publish.yml), which builds
the distributions, tests the wheel and uses PyPI trusted publishing.
