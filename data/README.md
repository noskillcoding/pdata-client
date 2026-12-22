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

The current nightly release covers 12 venues and includes a fourth export,
[`resolved-markets`](https://api.pdata.world/bulk/resolved-markets-latest.jsonl.gz),
with one record per archived market. Current volume is in US dollars on
every venue except Manifold, which uses play-money mana. The
[bulk index](https://api.pdata.world/bulk/index.json) lists sizes, row counts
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
It has 500 rows each from Kalshi and Polymarket across selected rates,
commodity, cryptocurrency and weather topics. It favors records with
a usable one-day observation to demonstrate the fields. Counts and
calibration from the sample do not represent all markets.

The full archive combines the dated event and market exports by venue,
event and market IDs. It distinguishes per-market, event-summary and
pre-close-only coverage. Earlier events keep up to ten markets, and
coverage is sparse from June 2 through August 11, 2026. Record version 1
selected early-price markets partly by their result. Calibration should
use version 2, matched binary outcomes and a specified horizon.

To rebuild from the public inputs, save the relevant dated files and the
matching public index. Run the builder with Python 3.11+ and PyArrow.

```sh
python -m pip install pyarrow
python data/build_results.py --index index.json \
  --resolved resolved-2026-12-22.jsonl.gz \
  --resolved-markets resolved-markets-2026-12-22.jsonl.gz results
python data/check_results.py results 2026-12-22
```

The sample was built from public bulk files. Server-side supplements, when
available, can add stored labels and price provenance. Parquet preserves
source text and nulls. CSV uses empty cells for nulls and protects
spreadsheet formula-like text with a leading apostrophe.

For an offline calibration table, install DuckDB and run the example against
the sample.

```sh
python -m pip install duckdb
python examples/calibrate_results.py data/sample-market-results.csv \
  --as-of 2026-12-22T04:15:09.944180Z
```

Find the source files and release information at the
[bulk index](https://api.pdata.world/bulk/index.json),
[Hugging Face](https://huggingface.co/datasets/lowskillcoding/pdata-prediction-markets),
and [Kaggle](https://www.kaggle.com/datasets/pdpdpa/pdata-prediction-markets).
Credit pdata.world under CC BY 4.0. Venue terms apply to the underlying records.
