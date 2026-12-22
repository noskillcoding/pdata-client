"""Validate the flat archive and its two venue downloads."""

import argparse
import csv
import gzip
import json
import re
from collections import Counter
from datetime import date as calendar_date
from datetime import timedelta
from itertools import zip_longest
from pathlib import Path

import pyarrow.dataset as ds
import pyarrow.parquet as pq
from build_results import (
    DAYS,
    EMAIL,
    FIELD_NAMES,
    FIELDS,
    FORMATS,
    KINDS,
    QUARANTINE_REASONS,
    SCHEMA,
    STATIC_BULK,
    VENUE_TRADE_HISTORY,
    VENUES,
    VERSION,
    WITHHELD_PRICE,
    counts_json,
    coverage_notes,
    csv_cell,
    file_hash,
    key,
    license_metadata,
    row_coverage,
    timestamp,
)


def require(condition, error):
    if not condition:
        raise ValueError(error)


def check_row(row, as_of):
    require(row["schema_version"] == VERSION, "Unexpected row schema version")
    require(
        row["source"] in VENUES and row["volume_unit"] == "USD",
        "Invalid venue or volume unit",
    )
    require(row["status"] in ("closed", "past"), "Unknown archived status")
    require(
        not row["result"] or row["status"] == "closed", "Result without closed status"
    )
    for field, value in row.items():
        if isinstance(value, str) and "@" in value and EMAIL.search(value):
            raise ValueError(f"Email address in {field}")
    for field in ("last_price", *(f"price_{day}d" for day in DAYS)):
        value = row[field]
        require(value is None or 0 <= value <= 1, f"Invalid {field}")
    require(
        (row["last_price"] is None) == (row["last_price_source"] is None),
        "Missing last-price provenance",
    )
    flags = row["quarantine_flags"].split("|") if row["quarantine_flags"] else []
    require(
        flags == sorted(set(flags)) and all(f in QUARANTINE_REASONS for f in flags),
        "Invalid quarantine flags",
    )
    require(
        all(
            row[field] is None
            for field in (
                "market_closed_at",
                "resolved_at",
                "result_observed_at",
                "outcome_names",
            )
        ),
        "Non-public close, resolution or outcome metadata",
    )
    event_close = row["event_closed_at"]
    require(
        not event_close or event_close[:-1] <= as_of[:-1], "Event close after snapshot"
    )
    require(
        row["coverage_month"] == (event_close[:7] if event_close else "unknown"),
        "Coverage month differs from event close",
    )
    exact = row["last_price_at"]
    since = row["last_price_since"]
    timing = row["last_price_timing"]
    if row["last_price"] is None:
        require(
            all(
                row[field] is None
                for field in (
                    "last_price_at",
                    "last_price_since",
                    "last_price_timing",
                )
            ),
            "Last-price metadata without a price",
        )
    if WITHHELD_PRICE.intersection(flags):
        require(
            row["last_price"] is None and row["last_price_fallback"] is None,
            "Quarantined price or fallback was retained",
        )
    require(
        row["source"] != "polymarket"
        or row["last_price"] != 0.5
        or row["result"]
        or row["last_price_source"] not in ("resolved-markets", "event_summary"),
        "Possible split payout published as a price",
    )
    ours, theirs = row["price_outcome"], row["pre_close_outcome"]
    require(
        not (ours and theirs) or ours.strip().casefold() == theirs.strip().casefold(),
        "Early price is for a different outcome",
    )
    if row["last_price"] is not None:
        if exact:
            timestamp(exact)
            require(
                exact[:-1] <= as_of[:-1]
                and (not event_close or exact[:-1] <= event_close[:-1]),
                "Exact last-price observation after close or snapshot",
            )
        require(timing == "unknown", "Timing requires a verified market close")
        if row["last_price_source"] == "legacy_last_trade":
            require(
                row["source"] == "kalshi"
                and row["record_version"] == 1
                and row["market_coverage"] == "event_summary"
                and row["notional_volume"] > 0
                and 0 < row["last_price"] < 1
                and not exact
                and not since
                and row["last_price_fallback"] is None,
                "Invalid legacy trade",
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
        require(
            row["record_version"] in (1, 2),
            "Early price without a supported capture version",
        )
        require(
            close is not None and actual is not None and actual < close,
            "Early price at or after close anchor",
        )
        require(
            not event_close or actual < timestamp(event_close),
            "Early price at or after recorded event close",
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
        require(next(reader, None) == FIELD_NAMES, "CSV columns differ")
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
                check_row(row, manifest["as_of"])
            identity = key(row["source"], row["event_id"], row["market_id"])
            require(
                previous is None or identity > previous,
                "Duplicate or unordered market key",
            )
            previous = identity
            require(
                cells == [str(csv_cell(row[field])) for field in FIELD_NAMES],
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
        market_count
        == manifest["scoped_per_market_input_rows"]
        <= manifest["inputs"]["resolved-markets"]["rows"],
        "Bulk market index row mismatch",
    )


def check_manifest(manifest, kind, date, *, static=False):
    require(kind in KINDS, "Invalid archive kind")
    venue = None if kind == "market-results" else kind.removesuffix("-results")
    require(
        manifest.get("kind") == kind
        and manifest.get("date") == date
        and calendar_date.fromisoformat(date).isoformat() == date
        and type(manifest.get("schema_version")) is int
        and manifest["schema_version"] == VERSION
        and "venue" in manifest
        and manifest["venue"] == venue,
        "Manifest identification mismatch",
    )
    require(
        isinstance(manifest.get("as_of"), str)
        and manifest["as_of"].endswith("Z")
        and timestamp(manifest["as_of"]).date().isoformat() == date,
        "Invalid snapshot timestamp",
    )
    license_metadata(manifest)
    require(
        "venue_trade_history_url" in manifest
        and manifest["venue_trade_history_url"] == VENUE_TRADE_HISTORY.get(venue),
        "Invalid venue trade history URL",
    )
    notes = coverage_notes(venue)
    require(
        isinstance(manifest.get("coverage_notes"), dict)
        and manifest["coverage_notes"] == notes
        and all(
            type(manifest["coverage_notes"][k]) is type(v) for k, v in notes.items()
        ),
        "Invalid coverage notes",
    )
    require(
        manifest.get("fields") == {k: info[1] for k, info in FIELDS.items()},
        "Invalid field descriptions",
    )
    require(
        type(manifest.get("rows")) is int and manifest["rows"] >= 0, "Invalid row count"
    )
    sources = set(VENUES) if venue is None else {venue}
    require(
        type(manifest.get("scoped_per_market_input_rows")) is int
        and 0 <= manifest["scoped_per_market_input_rows"] <= manifest["rows"],
        "Invalid scoped input count",
    )
    require(
        isinstance(manifest.get("source_counts"), dict)
        and set(manifest["source_counts"]) <= sources
        and set(manifest["source_observations"]["pre_close_venues"]) <= sources,
        "Invalid input venues",
    )
    coverage = manifest.get("coverage")
    require(
        isinstance(coverage, dict) and set(coverage) <= sources,
        "Invalid coverage venues",
    )
    reason_counts = Counter(dict.fromkeys(QUARANTINE_REASONS, 0))
    for months in coverage.values():
        require(isinstance(months, dict), "Invalid monthly coverage")
        for month, counts in months.items():
            require(
                (month == "unknown" or re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month))
                and isinstance(counts, dict)
                and all(type(n) is int and n >= 0 for n in counts.values()),
                "Invalid monthly coverage counts",
            )
            for reason in QUARANTINE_REASONS:
                reason_counts[reason] += counts.get("quarantined:" + reason, 0)
    require(
        manifest.get("quarantined_rows_by_reason") == dict(reason_counts)
        and all(
            type(n) is int for n in manifest["quarantined_rows_by_reason"].values()
        ),
        "Invalid quarantine totals",
    )
    files = manifest.get("files")
    require(
        isinstance(files, dict) and set(files) == set(FORMATS), "Invalid file formats"
    )
    for fmt, info in files.items():
        name = f"{kind}-{date}.{fmt}"
        require(
            isinstance(info, dict)
            and info.get("name") == name
            and info.get("url") == (STATIC_BULK if static else "") + name
            and type(info.get("bytes")) is int
            and info["bytes"] > 0
            and isinstance(info.get("sha256"), str)
            and re.fullmatch(r"[0-9a-f]{64}", info["sha256"]),
            "Invalid file name, URL, size or digest",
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
        check_manifest(manifest, kind, date)
        require(
            all(
                manifest[field] == flat[field]
                for field in (
                    "as_of",
                    "inputs",
                    "publisher",
                    "license",
                    "attribution",
                )
            ),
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
        reconcile(manifest)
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
