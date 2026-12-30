# Sample data

Random samples of three pdata.world nightly bulk files, taken from the files
built at 07:58 UTC on 7 October 2026. Rows were drawn at random with an equal
share per venue where the venue had enough rows (seed 20261007).

| File | Rows | Full file |
|---|---|---|
| `sample-markets-open.jsonl` | 1,000 of 417,132 open markets | <https://api.pdata.world/bulk/markets-open-latest.jsonl.gz> |
| `sample-events-open.jsonl` | 500 of 38,356 open events | <https://api.pdata.world/bulk/events-open-latest.jsonl.gz> |
| `sample-resolved.jsonl` | 1,000 of 450,216 settled events | <https://api.pdata.world/bulk/resolved-latest.jsonl.gz> |

Line 1 of each file is a manifest (`{"_manifest": {...}}`) giving the licence
and the meaning and unit of every field at the time of the snapshot. Every
other line is one record.

The current nightly release covers 14 venues and includes a fourth export,
[`resolved-markets`](https://api.pdata.world/bulk/resolved-markets-latest.jsonl.gz),
with one record per archived market. Volume counts contracts that pay $1 each on
most venues, the cash traded on Predict, Limitless and Seer, and play-money mana on
Manifold. Opinion does not define its figure. The
bulk index linked below lists sizes, row counts
and SHA-256 hashes for all four exports.

## Cross-venue resolution-rule study snapshot

`resolution-rules-2026-12-10.json` is the frozen 779-pair dataset behind
[When the same question resolves differently across prediction markets](https://pdata.world/research/cross-venue-resolution-rules)
(row-table SHA-256 `d84a4e49a307d613416a558e8270a7fe6d05d7a9be8c3c25efc219d8cbdda686`).
Run `examples/cross_venue_rule_divergence.ipynb` offline to reproduce every
table, funnel count, facet breakdown, conditional price-gap percentile, and
audit summary in the report.

Licence: CC BY 4.0 — see [LICENSE.md](LICENSE.md).

## Flat market results

[sample-market-results.csv](sample-market-results.csv) contains 1,000 archived
markets from the December 22, 2026 UTC snapshot (04:15:09.944180 UTC).
The hand-picked sample shows the format and proves nothing about accuracy.
It has 500 rows each from Kalshi and Polymarket across selected rates,
commodity, cryptocurrency and weather topics. Of the 1,000 rows, 698 lack a
one-day price, 625 lack a result, and all 1,000 lack `outcome_names`.
The calibration filter keeps 52 Kalshi rows from 28 events and 250 Polymarket
rows from 89 events. Markets from the same event can have correlated outcomes.
The sample's one-day prices were observed about 24–51 hours before the recorded close.
The schema-version 2 sample contains 321 Kalshi trades recovered from
record version 1, with `legacy_last_trade` provenance and empty observation times.

The full archive covers Kalshi and Polymarket. Its [manifest](https://api.pdata.world/bulk/market-results-latest.json) lists the dated CSV and Parquet files with checksums. The same table is on [Hugging Face](https://huggingface.co/datasets/lowskillcoding/pdata-prediction-markets) and [Kaggle](https://www.kaggle.com/datasets/pdpdpa/pdata-prediction-markets). The [public bulk index](https://api.pdata.world/bulk/index.json) lists the source exports.

The builder combines the dated event and market exports by venue,
event and market IDs. It distinguishes per-market, event-summary and
pre-close-only coverage. Earlier events keep up to ten markets, and
coverage is sparse from June 2 through August 11, 2026. Record version 1
selected early-price markets partly by their result. Calibration should
use version 2, matched binary outcomes and a specified horizon.

The dated public inputs are kept for seven days. The December 22 input files
are no longer served, and the sampling step is absent from this repository. To
build a flat table from a retained set of same-date inputs and its matching
index, use Python 3.11+ and PyArrow.

```sh
python -m pip install pyarrow
python data/build_results.py --index index.json \
  --resolved resolved-2026-12-22.jsonl.gz \
  --resolved-markets resolved-markets-2026-12-22.jsonl.gz results
python data/check_results.py results 2026-12-22
```

The flat release covers Kalshi and Polymarket only. Use the existing public
`resolved` and `resolved-markets` exports for other venues. Parquet preserves
source text and nulls. CSV uses empty cells for nulls and prefixes
spreadsheet formula-like text with an apostrophe.
The public market-close timestamp can reflect a fallback. The flat release
withholds it and reports last-price timing relative to trading close as
unknown. The first outcome and the price-history lookup flag can be known
even where no price is available. `quarantine_flags` gives reasons for
withheld fields.

For an offline calibration table, install DuckDB and run the example against
the sample.

```sh
python -m pip install duckdb
python examples/calibrate_results.py data/sample-market-results.csv \
  --as-of 2026-12-22T04:15:09.944180Z
```

Credit pdata.world under CC BY 4.0. Venue terms apply to the underlying records.
