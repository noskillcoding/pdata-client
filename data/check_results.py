"""Validate the flat archive and its two venue downloads."""

import argparse
import csv
import gzip
import json
from collections import Counter
from datetime import timedelta
from itertools import zip_longest
from pathlib import Path

import pyarrow.dataset as ds
import pyarrow.parquet as pq
from build_results import (
    DAYS,
    EMAIL,
    FORMATS,
    KINDS,
    SCHEMA,
    VENUES,
    VERSION,
    counts_json,
    csv_cell,
    file_hash,
    key,
    row_coverage,
    timestamp,
)


def require(condition, error):
    if not condition:
        raise ValueError(error)


def check_row(row):
    require(row["schema_version"] == VERSION, "Unexpected row schema version")
    require(row["status"] in ("closed", "past"), "Unknown archived status")
    require(
        not row["result"] or row["status"] == "closed", "Result without closed status"
    )
    for field, value in row.items():
        if isinstance(value, str):
            require(not EMAIL.search(value), f"Email address in {field}")
    for field in ("last_price", *(f"price_{day}d" for day in DAYS)):
        value = row[field]
        require(value is None or 0 <= value <= 1, f"Invalid {field}")
    require(
        (row["last_price"] is None) == (row["last_price_source"] is None),
        "Missing last-price provenance",
    )
    for day in DAYS:
        price, observed, lag = (
            row[f"{field}_{day}d"] for field in ("price", "observed_at", "lag_seconds")
        )
        if price is None:
            require(
                observed is None and lag is None,
                "Timestamp or lag without an early price",
            )
            continue
        close = timestamp(row["pre_close_at"])
        actual = timestamp(observed)
        market_close = timestamp(row["market_closed_at"])
        require(row["source"] in VENUES, "Early price from an excluded venue")
        require(
            close is not None and actual is not None and actual < close,
            "Early price at or after close anchor",
        )
        require(
            market_close is None or actual < market_close,
            "Early price at or after market close",
        )
        require(
            lag is not None and 0 <= lag <= 172800,
            "Early price more than 48 hours off the horizon",
        )
        expected = (close - timedelta(days=day) - actual).total_seconds()
        require(
            abs(expected - lag) < 1e-6, "Early price lag does not match its observation"
        )


def parquet_rows(path):
    parquet = pq.ParquetFile(path)
    require(parquet.schema_arrow == SCHEMA, f"{path.name}: wrong schema")
    for i in range(parquet.num_row_groups):
        group = parquet.metadata.row_group(i)
        require(
            all(
                group.column(c).compression == "ZSTD" for c in range(group.num_columns)
            ),
            f"{path.name}: not compressed with ZSTD",
        )
    for batch in parquet.iter_batches(batch_size=20000):
        yield from batch.to_pylist()


def verify_files(directory, manifest, expected_rows=None):
    paths = {}
    for fmt in FORMATS:
        info = manifest["files"][fmt]
        name = f"{manifest['kind']}-{manifest['date']}.{fmt}"
        require(
            info["name"] == name
            and info["url"] == f"https://api.pdata.world/bulk/{name}",
            "Unexpected filename or URL",
        )
        path = directory / name
        require(
            path.stat().st_size == info["bytes"] and file_hash(path) == info["sha256"],
            f"{name}: size or digest mismatch",
        )
        paths[fmt] = path

    counts, ranges = Counter(), {}
    previous = None
    total = 0
    subset = expected_rows is not None
    pairs = (
        zip_longest(parquet_rows(paths["parquet"]), expected_rows)
        if subset
        else ((row, None) for row in parquet_rows(paths["parquet"]))
    )
    with gzip.open(paths["csv.gz"], "rt", encoding="utf-8", newline="") as stream:
        reader = csv.reader(stream)
        require(next(reader, None) == SCHEMA.names, "CSV columns differ")
        for pair, cells in zip_longest(pairs, reader):
            require(
                pair is not None and cells is not None,
                "CSV and Parquet row counts differ",
            )
            row, expected = pair
            require(
                row is not None and (not subset or row == expected),
                "Venue file is not the flat table subset",
            )
            if not subset:
                check_row(row)
            identity = key(row["source"], row["event_id"], row["market_id"])
            require(
                previous is None or identity > previous,
                "Duplicate or unordered market key",
            )
            previous = identity
            require(
                cells == [str(csv_cell(row[field])) for field in SCHEMA.names],
                "CSV row differs from Parquet",
            )
            row_coverage(row, counts, ranges)
            total += 1
    require(total == manifest["rows"], "Row count differs from manifest")
    require(
        counts_json(counts) == manifest["coverage"],
        "Venue-month counts differ from manifest",
    )
    require(
        ranges == manifest["coverage_ranges_utc"], "UTC ranges differ from manifest"
    )
    return paths["parquet"]


def reconcile(manifest):
    sources = manifest["source_counts"]
    coverage = manifest["coverage"]
    market_count = 0
    for source in sources.keys() | coverage.keys():
        observed = coverage.get(source, {})
        inputs = sources.get(source, {})
        for month in observed.keys() | inputs.keys():
            i, o = inputs.get(month, {}), observed.get(month, {})
            require(
                i.get("per_market_input", 0) == o.get("per_market", 0),
                "Per-market source row mismatch",
            )
            require(
                i.get("event_summary_input", 0) - i.get("event_summary_overlap", 0)
                == o.get("event_summary", 0),
                "Event-summary source row mismatch",
            )
            require(
                i.get("pre_close_input", 0) - i.get("pre_close_overlap", 0)
                == o.get("pre_close_only", 0),
                "Early-price-only source row mismatch",
            )
            market_count += i.get("per_market_input", 0)
    require(
        market_count == manifest["inputs"]["resolved-markets"]["rows"],
        "Bulk market index row mismatch",
    )


def check(directory, date):
    manifests = {
        kind: json.loads(
            (directory / f"{kind}-{date}.json").read_text(encoding="utf-8")
        )
        for kind in KINDS
    }
    flat = manifests["market-results"]
    require(flat["venue"] is None, "Flat manifest has a venue filter")
    for kind, manifest in manifests.items():
        require(
            manifest["kind"] == kind
            and manifest["date"] == date
            and manifest["schema_version"] == VERSION,
            "Manifest identification mismatch",
        )
        require(
            manifest["as_of"] == flat["as_of"] and manifest["inputs"] == flat["inputs"],
            "Files refer to different snapshots",
        )
    reconcile(flat)
    main = verify_files(directory, flat)
    for venue in VENUES:
        manifest = manifests[f"{venue}-results"]
        require(manifest["venue"] == venue, "Venue manifest label mismatch")
        require(
            manifest["source_counts"]
            == {s: c for s, c in flat["source_counts"].items() if s == venue},
            "Venue manifest source counts differ",
        )
        scanner = ds.dataset(main, format="parquet").scanner(
            filter=ds.field("source") == venue,
            batch_size=20000,
        )
        verify_files(
            directory,
            manifest,
            (row for batch in scanner.to_batches() for row in batch.to_pylist()),
        )
    return flat


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("date")
    args = parser.parse_args()
    print(check(args.directory, args.date)["rows"])
