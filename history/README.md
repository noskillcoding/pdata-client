# Rebuild a day of pdata's history yourself

pdata publishes the trades of Polymarket, Kalshi, Hyperliquid and Polymarket US as free
Parquet files at <https://data.pdata.world/v1/>. This folder shows how a Kalshi day is made.
With two small Python scripts you build the same day from Kalshi's own public files, on a
laptop, and compare the result with ours.

```bash
git clone https://github.com/noskillcoding/pdata-client
cd pdata-client/history
python3 -m venv .venv
source .venv/bin/activate                      # Windows: .venv\Scripts\activate
python -m pip install -r requirements.txt      # DuckDB 1.5.6; on Windows also tzdata
python rebuild_kalshi_day.py 2026-12-23        # makes the folder kalshi-2026-12-23/
python compare.py kalshi-2026-12-23            # equal to pdata's files, or where not
```

You need Python 3.11 or later. Our public Kalshi days begin in June 2021. These scripts
rebuild days from 3 September 2026 on, because Kalshi's older files cut the prices.

**Daily price markets.** Our files also have the trades of the daily markets of some short
series, such as Bitcoin at 5 pm New York or the S&P 500 at the close. The scripts sort by
series and leave them out, so `compare.py` shows them as rows that are only in ours.

**Kalshi's terms** apply to its files and its API:
[data terms](https://kalshi-public-docs.s3.amazonaws.com/kalshi-data-terms-of-service.pdf),
[developer agreement](https://kalshi.com/developer-agreement). Read them before you use or
pass on the data. By default the scripts read only the files and make no call to the API. They
name themselves in their requests, as `kalshi-day-rebuild/1` with a link to this repository.

**What is downloaded, for 23 December 2026**

| By | What | How much |
|---|---|---|
| `rebuild_kalshi_day.py` | Kalshi's two files of the day | 436 MB |
| the same with `--with-events` | the event of 42,134 markets, from Kalshi's API, at most two calls a second | 287 calls |
| `compare.py` | DuckDB's extension `httpfs`, once, into `.duckdb` in your home folder | 16 MB on disk |
| | our files that hold the day | 30 to 50 MB |

While a month is running, our trades have one file a day. A finished month is one set of
larger files, and `compare.py` then reads most of it: about 0.8 GB, an estimate from one day.

The first script says what it downloads before it starts. The calculation took 23 seconds, up
to 1.5 GB of memory and 0.9 GB of disk on a Mac laptop.

## What is in the files

| Table | One row is |
|---|---|
| `trades` | one trade, as the venue counts it |
| `candles_hourly` | one market in one UTC hour with trades: first, highest, lowest and last price, contracts, trades |
| `market_days` | one market on one day, with open interest and the venue's own volume |
| `series_days` | one series that the tables above leave out, on one day: sums only |
| `venue_days` | one venue on one day, everything included |
| `open_interest`, `reward_settings`, `market_changes` | one change |
| `quotes_hourly` | one Kalshi market at the end of one hour: best bid, best offer, open interest |
| `markets`, `events` | names, terms and results |

[`index.json`](https://data.pdata.world/v1/index.json) names every current file. Its
`documents` name the README and the dictionary with every column. The scripts here make the
first three tables, for Kalshi.

## How a day is made, in six steps

The script prints these steps as it goes.

1. **Fetch Kalshi's two files of the day,** one with every trade and one with a line per
   market. Kalshi puts them up the next morning. A day runs from midnight to midnight in
   New York.
2. **Read Kalshi's own figure for each market:** contracts traded, and open interest at the
   end of the day.
3. **Read every trade and sort it by series.** A trade of another day, without a price
   between 0 and 1 or without a quantity stops the whole day.
4. **Add up each market and compare it with Kalshi's figure.** There is no tolerance: if
   one market is off by a hundredth of a contract, the day stops.
5. **The event of each market** is not asked by default: no call goes to Kalshi's API, and
   `event_id` stays empty. The option `--with-events` asks for it and keeps the answers in
   `events.csv`. Read [Kalshi's developer agreement](https://kalshi.com/developer-agreement)
   first: it restricts storing what the API gives.
6. **Write the tables.** Trades of one market at the same instant are numbered in the order
   of Kalshi's file. The hours and the day are calculated from the trades just written.

## What is left out, and why

| 23 December 2026 | Trades | Contracts | Markets |
|---|---|---|---|
| In the tables | 5,030,871 | 461,066,487.35 | 42,134 |
| Parlays: several markets combined into one bet | 3,368,709 | 2,836,019,126.86 | 1,412,232 |
| Short series: prices of coins, currencies, indexes and the like, repeated every 12 hours or faster | 10,697,555 | 692,305,175.40 | 8,812 |

Parlays and short series were 74% of that day's trades and 88% of its contracts. Their volume
is not hidden: it is in `series_days` and `venue_days`.

Our files also leave out the trades of a market whose event Kalshi's API does not name. A run
with `--with-events` does the same and says how many markets that are. A default run keeps
them, so `compare.py` can show rows that are only in yours.

## What Kalshi's files do not say

These parts of our tables cannot be made from the two files alone.

- **Which series count as short is our decision.** We go by what Kalshi says about a series,
  how often it repeats and whether it settles on a price feed, and by a short list of names
  of our own. The result is [`kalshi_short_series.csv`](kalshi_short_series.csv), as of 24
  December 2026, SHA-256 `f2846a3477af2c949f898f41fd43d15e4f19b9e07560cdd54ae6c80e697b4a67`:
  155 series that are left out, and 17 that stay in although they look alike, most of them
  hourly temperatures. A part of a series, such as `KXBTCMAXH-BTC`, goes by the longest
  beginning on the list. Parlays are the series that begin with `KXMVE`.
- **A series that is newer than the list** is missing from it. The script says when a day is
  not one of those the list was checked for. It names the series it does not know that look
  short: those ending in `15M` are left out, as in our builder; those with markets for ten or
  more different hours of the day are kept. For such a day, take the list from our files
  (below).
- **The event of a market** comes from Kalshi's API, which a default run does not ask. It
  cannot be read off the ticker.
- **The side of the taker** is in neither file. `taker_side`, `taker_action` and
  `cash_volume` are empty here. Our files have them with the day where our live record of its
  trades is whole, and otherwise once we have read the day from Kalshi's archive, about seven
  weeks after it. `compare.py` then names these columns, and anything else that differs.
- **Another version of a file.** Kalshi can replace a file. The script prints the SHA-256 of
  both files. For the content hashes below they were, on 25 December 2026:

  | File | SHA-256 |
  |---|---|
  | `market_data_2026-12-23.json.gz` | `f33e39104a9c887caef88f4ff093948e2ea053a7be3ecde499c27445981a5a79` |
  | `trade_data_2026-12-23.json.gz` | `58cba0cb7acac2f933701cd8d30594b6c6933dfd9b8fcdc1365fdbaad5cf9fd9` |

Two kinds of days are refused: before 3 September 2026, because Kalshi's files cut prices to
the cent until then, and the day in March on which New York loses an hour, because the file
then runs into the next day. On the day with 25 hours, Kalshi's file lacks the last one. The
script builds the other 24 and says so.

The list of short series for another day, from our own files, in DuckDB:

```sql
SET VARIABLE files = (
  SELECT list('https://data.pdata.world/v1/' || f.path)
  FROM (SELECT unnest(files) AS f FROM read_json('https://data.pdata.world/v1/index.json',
        columns = {files: 'STRUCT(path VARCHAR, dataset VARCHAR, source VARCHAR)[]'}))
  WHERE f.dataset = 'series_days' AND f.source = 'kalshi');
COPY (SELECT series_id, 'yes' AS left_out FROM read_parquet(getvariable('files'))
      WHERE class = 'intraday' AND day = DATE '2026-12-30'
      UNION ALL
      FROM read_csv('kalshi_short_series.csv', all_varchar = true) WHERE left_out = 'no')
TO 'short.csv';
```

Then run `python rebuild_kalshi_day.py 2026-12-30 --short-series short.csv`.

## The content hash

Each row becomes a text: its values, joined by the character 31, with the character 1 for an
empty value, and a time as microseconds since 1970. The last eight bytes of the text's MD5
are read as a number, lowest byte first, and the numbers of all rows are added up. So the
hash does not depend on the order of the rows or on how they are spread over files. One
other price in one trade changes it. It finds differences; it is no protection against
somebody who wants to deceive.

For 23 December 2026, a default run of this script and pdata's own builder, separate code for
the same rules, gave the same hashes from the same files:

| Table | Rows | Content hash |
|---|---|---|
| `trades` | 5,030,871 | `46398043235907061544228027` |
| `candles_hourly` | 139,082 | `1285819878703254292073158` |
| `market_days` | 42,134 | `388641370097255336941493` |

In this comparison `event_id` was empty in both. In our published files it is filled, so their
hashes are others; `compare.py` looks at the other columns then, and names `event_id` as empty
in yours. With events the two programs agreed as well, but on made-up event names only.

## What each check proves, and what not

| Check | Proves | Does not prove |
|---|---|---|
| Every market equals Kalshi's volume | No trade of any market is missing or doubled, by Kalshi's own count | That Kalshi's count is right. Both files come from Kalshi. It says nothing about prices and times |
| Every trade is possible | No broken rows, none of another day | That a price is the one that was traded |
| Same hash as pdata's builder | Every value in every row is the same, from two programs | That both read Kalshi's files as Kalshi means them |
| `compare.py` says equal | Our published files are what these steps give, and nobody changed them by hand | That our choice of short series is the right one. You use our list |

## What it costs

- **You:** nothing but the download. Kalshi's files need no account.
- **Us:** one rented server and storage for the files. There is no paid data source.

## Tests

They need no network and use a small made-up day whose hashes come from pdata's own builder.
With the virtual environment from above, in the repository's main folder:

```bash
python -m unittest discover -s tests -p "test_history.py"
```

## Credits and licences

The scripts are under this repository's [MIT licence](../LICENSE). pdata's compilation of the
files is CC BY 4.0: name "pdata.world" and link to it. The source data remains subject to
each venue's terms. pdata.world is independent and has no affiliation with the venues.

| Used for | Source | Licence |
|---|---|---|
| Kalshi | [Kalshi](https://kalshi.com): public daily files and API | venue terms |
| Polymarket | [Polymarket](https://polymarket.com): public API | venue terms |
| Polymarket trades 21 November 2022 to 12 December 2026, changed | [Polymarket Data](https://huggingface.co/datasets/SII-WANGZJ/Polymarket_data), Wang et al., Shanghai Innovation Institute, release v2026-12-23 | MIT, below |
| Block times of Polymarket trades to 26 October 2026 | [polymarket-onchain-trades](https://huggingface.co/datasets/ieshuaganocry/polymarket-onchain-trades), ieshuaganocry | CC BY 4.0 |
| Hyperliquid | [Hyperliquid](https://hyperliquid.xyz): public trade files and API | venue terms |
| Hyperliquid trades 2 May to 20 December 2026, changed | [Hydromancer Reservoir](https://huggingface.co/datasets/Hydromancer/hyperliquid-reservoir) | CC BY 4.0 |

The recipe for a Kalshi day uses only the first line. Citation and licence of Polymarket Data:

```text
@misc{polymarket_data_2026,
  title={Polymarket Data: Complete Data Infrastructure for Polymarket},
  author={Wang, Zhengjie and Chao, Leiyu and Bao, Yu and Cheng, Lian and Liao, Jianhan
    and Li, Yikang},
  year={2026},
  howpublished={\url{https://huggingface.co/datasets/SII-WANGZJ/Polymarket_data}},
  note={A comprehensive dataset and toolkit for Polymarket prediction markets}
}
```

```text
MIT License

Copyright (c) 2026 Polymarket Data Contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
