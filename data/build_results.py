"""Build the pdata.world market results archive from dated exports."""

import argparse
import csv
import gzip
import hashlib
import json
import re
import sqlite3
from collections import Counter
from contextlib import ExitStack, closing
from datetime import UTC, datetime, timedelta
from heapq import merge
from io import TextIOWrapper
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

VERSION = 2
VENUE_TRADE_HISTORY = {
    "kalshi": "https://docs.kalshi.com/api-reference/historical/get-historical-trades",
    "polymarket": "https://docs.polymarket.com/market-data/public-analytics#recent-trades",
}
VENUES = tuple(VENUE_TRADE_HISTORY)
DAYS = (1, 7, 30)
FORMATS = ("parquet", "csv.gz")
KINDS = ("market-results", *(f"{venue}-results" for venue in VENUES))
STATIC_BULK = "https://api.pdata.world/bulk/"
LICENSE_URL = "https://creativecommons.org/licenses/by/4.0/"
QUARANTINE_REASONS = (
    "ambiguous_split_payout",
    "historical_payout",
    "horizon_after_close",
    "horizon_conflict",
    "last_price_after_close",
    "unverified_close",
)
WITHHELD_PRICE = frozenset(
    ("ambiguous_split_payout", "historical_payout", "last_price_after_close")
)
EMAIL = re.compile(r"(?i)[A-Z0-9.!#$%&'*+/=?^`{|}~-]+@[A-Z0-9-]+(?:\.[A-Z0-9-]+)+")
FIELDS = {
    "schema_version": (pa.int16(), "Flat archive schema version."),
    "source": (pa.string(), "Venue ID."),
    "event_id": (pa.string(), "Venue event ID, if retained."),
    "market_id": (pa.string(), "Venue market ID."),
    "event_title": (pa.string(), "Event title as archived."),
    "market_title": (pa.string(), "Market question or label as archived."),
    "pdata_url": (pa.string(), "pdata.world event page."),
    "outcome_names": (
        pa.string(),
        "Full list of outcome names. The public inputs do not supply this field.",
    ),
    "price_outcome": (
        pa.string(),
        "First outcome as exported, or the identified outcome of a legacy trade.",
    ),
    "result": (
        pa.string(),
        "Reported verdict from the full record, event summary or horizon entry, in that order.",
    ),
    "status": (
        pa.string(),
        "Closed for archived closures, or past for unresolved closures.",
    ),
    "closed_reason": (pa.string(), "Stored reason for closure."),
    "event_closed_at": (
        pa.string(),
        "Archived event close estimate (UTC). It can use a fallback.",
    ),
    "market_closed_at": (
        pa.string(),
        "Verified end of market trading (UTC). Withheld because the export cannot distinguish fallback timestamps.",
    ),
    "market_end_at": (pa.string(), "Scheduled expiry (UTC)."),
    "resolved_at": (pa.string(), "Venue resolution time (UTC), null if unavailable."),
    "result_observed_at": (
        pa.string(),
        "Recorded matching result transition (UTC), if available.",
    ),
    "pruned_at": (
        pa.string(),
        "When the record was kept (UTC). May reflect a backfill.",
    ),
    "last_price": (pa.float64(), "Last recorded price on a 0–1 scale."),
    "last_price_source": (
        pa.string(),
        "Stored price basis, or archive source when basis is absent.",
    ),
    "last_price_at": (
        pa.string(),
        "Verified observation time (UTC), if explicitly stored.",
    ),
    "last_price_since": (
        pa.string(),
        "Earliest retained observation carrying this price continuously (UTC).",
    ),
    "last_price_timing": (
        pa.string(),
        "before_close, after_close or unknown for retained prices.",
    ),
    "last_price_fallback": (
        pa.bool_(),
        "Source price-history lookup fallback even when no price is available. Cleared for a withheld price.",
    ),
    "pre_close_at": (
        pa.string(),
        "Stored close anchor actually used for the horizons (UTC).",
    ),
    "pre_close_outcome": (
        pa.string(),
        "Outcome represented by the stored horizon prices.",
    ),
    "notional_volume": (pa.float64(), "Lifetime notional volume as exported."),
    "volume_unit": (pa.string(), "USD face value, counted once per trade."),
    "coverage_month": (
        pa.string(),
        "UTC month of the verified market close if available, else the usable event close, else unknown.",
    ),
    "record_version": (pa.int16(), "Event archive capture version when available."),
    "market_coverage": (
        pa.string(),
        "Source of the market key: per_market, event_summary or pre_close_only.",
    ),
    "quarantine_flags": (pa.string(), "Pipe-separated reasons for withheld fields."),
}
for day in DAYS:
    FIELDS.update(
        {
            f"price_{day}d": (
                pa.float64(),
                f"Retained price at or before {day} days before the anchor.",
            ),
            f"observed_at_{day}d": (pa.string(), "Actual observation time (UTC)."),
            f"lag_seconds_{day}d": (
                pa.float64(),
                "Age in seconds relative to the nominal horizon.",
            ),
        }
    )
SCHEMA = pa.schema([(key, info[0]) for key, info in FIELDS.items()])
FIELD_NAMES = list(FIELDS)


def timestamp(value):
    if value is None:
        return None
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("Archive timestamp needs a UTC offset")
    return dt.astimezone(UTC)


def utc(value):
    dt = timestamp(value)
    return dt.isoformat().replace("+00:00", "Z") if dt else None


def file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_json(path, doc):
    path.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def coverage_notes(venue):
    return {
        "historical_partial_window": {"from": "2026-06-02", "through": "2026-08-11"},
        "early_price_venues": list(VENUES) if venue is None else [venue],
        "early_price_max_lag_seconds": 172800,
        "early_price_available_record_versions": [1, 2],
        "early_price_calibration_eligible_record_version": 2,
        "max_event_summary_markets": 10,
        "max_horizon_markets_per_event": 3,
        "first_horizon_prune_day": "2026-11-13",
        "first_full_market_prune_day": "2026-11-22",
    }


def license_metadata(index):
    license_ = index.get("license")
    attribution = index.get("attribution")
    if (
        index.get("publisher") != "pdata.world"
        or not isinstance(license_, dict)
        or license_.get("url") != LICENSE_URL
        or not isinstance(license_.get("name"), str)
        or not all(
            part in license_["name"].lower()
            for part in ("cc by 4.0", "aggregation", "venue", "terms")
        )
        or not isinstance(attribution, str)
        or not all(
            part in attribution.lower()
            for part in ("pdata.world", "cc by 4.0", "source data", "venue")
        )
    ):
        raise ValueError("Missing or invalid aggregation licence and attribution")
    return {name: index[name] for name in ("publisher", "license", "attribution")}


def records(path, as_of):
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        manifest = json.loads(next(stream))["_manifest"]
        if timestamp(manifest["as_of"]) != timestamp(as_of):
            raise ValueError(f"{path.name}: export timestamp differs from index")
        for line in stream:
            yield json.loads(line)


def bulk_input(index, path, kind):
    (entry,) = [entry for entry in index["files"] if entry["kind"] == kind]
    if (
        timestamp(entry["as_of"]) != timestamp(index["updated_at"])
        or path.stat().st_size != entry["bytes"]
        or file_hash(path) != entry["sha256"]
    ):
        raise ValueError(f"{kind}: file differs from the dated bulk index")
    return entry


def key(source, event_id, market_id):
    if (
        not isinstance(source, str)
        or not source
        or not isinstance(market_id, str)
        or not market_id
    ):
        raise ValueError("Missing source or market ID")
    return source, event_id or "", market_id


def stage(db, event_path, market_path, as_of):
    db.executescript("""
        CREATE TABLE event (source TEXT, eid TEXT, data TEXT, PRIMARY KEY (source, eid)) WITHOUT ROWID;
        CREATE TABLE market (source TEXT, eid TEXT, mid TEXT, data TEXT, PRIMARY KEY (source, eid, mid)) WITHOUT ROWID;
    """)
    totals = {"resolved": 0, "resolved-markets": 0}
    scoped_markets = 0
    for event in records(event_path, as_of):
        totals["resolved"] += 1
        if event["source"] in VENUES:
            db.execute(
                "INSERT INTO event VALUES (?,?,?)",
                (event["source"], event["id"], json.dumps(event)),
            )
    for market in records(market_path, as_of):
        totals["resolved-markets"] += 1
        if market["source"] in VENUES:
            db.execute(
                "INSERT INTO market VALUES (?,?,?,?)",
                (
                    *key(market["source"], market.get("event_id"), market["id"]),
                    json.dumps(market),
                ),
            )
            scoped_markets += 1
    db.commit()
    return totals, scoped_markets


def make_row(
    source,
    eid,
    mid,
    event,
    market,
    nested,
    early,
    as_of,
    event_close,
    event_pruned,
):
    full = market is not None
    data = market if full else nested or early
    assert data is not None
    flags = set()
    pruned = utc(data["pruned_at"]) if data.get("pruned_at") else event_pruned
    status = data.get("status") or "closed"
    result = (
        data.get("result")
        or (nested or {}).get("result")
        or (early or {}).get("result")
    )
    outcome = data.get("outcome")
    if status == "past":
        result = None
    elif not full and event.get("status") == "past" and not result:
        status = "past"

    price = data.get("last_price")
    price_basis = data.get("price_basis")
    # This capture kept the price at prune, including settlement payouts.
    if (
        price is not None
        and not full
        and pruned
        and pruned[:10] == "2026-11-21"
        and source == "polymarket"
    ):
        price = None
        flags.add("historical_payout")
    if (
        price is None
        and not full
        and nested
        and source == "kalshi"
        and event.get("record_version") == 1
        and (nested.get("volume") or 0) > 0
        and 0 < (nested.get("probability") or 0) < 1
    ):
        price = nested["probability"]
        price_basis = "legacy_last_trade"
        outcome = "Yes"
    # An undecided market pays 0.5 a side. Without a verdict or a price basis the
    # public file cannot tell that payout from a price.
    if source == "polymarket" and price == 0.5 and not result and not price_basis:
        price = None
        flags.add("ambiguous_split_payout")
    legacy = price_basis == "legacy_last_trade"
    stored_close = utc(data.get("closed_time"))
    # Both feeds can populate this field with a fallback without retaining its origin.
    if stored_close:
        flags.add("unverified_close")
    close_bound = (
        stored_close if stored_close and stored_close[:-1] <= as_of[:-1] else None
    )
    if event_close and event_close[:-1] > as_of[:-1]:
        event_close = None
        flags.add("unverified_close")

    price_at = since = timing = None
    if price is not None:
        if not legacy:
            since = utc(data.get("last_price_since"))
            price_at = utc(data.get("last_price_at"))
        if price_at and (
            price_at[:-1] > as_of[:-1]
            or (close_bound and price_at[:-1] > close_bound[:-1])
            or (event_close and price_at[:-1] > event_close[:-1])
        ):
            price = price_at = since = None
            flags.add("last_price_after_close")
        else:
            timing = "unknown"

    anchor = utc(early.get("closed_at")) if early else None
    row = {
        "schema_version": VERSION,
        "source": source,
        "event_id": eid or None,
        "market_id": mid,
        "event_title": event.get("title") or data.get("event_title"),
        "market_title": data.get("question") or (early or {}).get("question"),
        "pdata_url": event.get("pdata_url")
        or (
            f"https://pdata.world/events/{quote(source, safe='')}/{quote(eid, safe='')}"
            if eid
            else None
        ),
        "outcome_names": None,
        "price_outcome": outcome,
        "result": result or None,
        "status": status,
        "closed_reason": data.get("closed_reason"),
        "event_closed_at": event_close,
        "market_closed_at": None,
        "market_end_at": utc(data.get("end_date")),
        "resolved_at": None,
        "result_observed_at": None,
        "pruned_at": pruned,
        "last_price": price,
        "last_price_source": (
            price_basis or ("resolved-markets" if full else "event_summary")
        )
        if price is not None
        else None,
        "last_price_at": price_at,
        "last_price_since": since,
        "last_price_timing": timing,
        "last_price_fallback": data.get("last_price_fallback")
        if not legacy and not flags.intersection(WITHHELD_PRICE)
        else None,
        "pre_close_at": anchor,
        "pre_close_outcome": early.get("outcome") if early else None,
        "notional_volume": data.get("volume"),
        "volume_unit": "USD",
        "coverage_month": month(event_close),
        "record_version": event.get("record_version"),
        "market_coverage": "per_market"
        if full
        else "event_summary"
        if nested
        else "pre_close_only",
    }
    conflict = early and any(
        ours and theirs and ours.strip().casefold() != theirs.strip().casefold()
        for ours, theirs in (
            (outcome, early.get("outcome")),
            (result, early.get("result")),
        )
    )
    if conflict:
        flags.add("horizon_conflict")
        row["pre_close_at"] = row["pre_close_outcome"] = None
    seen_days = set()
    for observation in (early or {}).get("prices", []) if not conflict else ():
        day = observation["days_before_close"]
        if day not in DAYS or day in seen_days:
            raise ValueError("Unknown or repeated price horizon")
        seen_days.add(day)
        observed = utc(observation["recorded_at"])
        if not observed or not anchor:
            raise ValueError("Missing horizon observation or close anchor")
        if any(
            close and observed[:-1] >= close[:-1]
            for close in (event_close, close_bound)
        ):
            flags.add("horizon_after_close")
            continue
        row[f"price_{day}d"] = observation["probability"]
        row[f"observed_at_{day}d"] = observed
        row[f"lag_seconds_{day}d"] = (
            timestamp(anchor) - timedelta(days=day) - timestamp(observed)
        ).total_seconds()
    row["quarantine_flags"] = "|".join(sorted(flags)) or None
    return row


def flatten(db, counts, audit, as_of):
    events = db.execute("SELECT source,eid,data FROM event ORDER BY source,eid")
    markets = db.execute(
        "SELECT source,eid,mid,data FROM market ORDER BY source,eid,mid"
    )
    groups = merge(
        ((source, eid, None, data) for source, eid, data in events),
        markets,
        key=lambda item: item[:2],
    )
    for (source, eid), group in groupby(groups, key=lambda item: item[:2]):
        event, full = {}, {}
        for _, _, mid, data in group:
            if mid is None:
                event = json.loads(data)
            else:
                full[mid] = json.loads(data)
        summary = event.get("markets") or []
        horizons = event.get("pre_close") or []
        audit["max_event_markets"] = max(audit["max_event_markets"], len(summary))
        audit["max_pre_close_markets"] = max(
            audit["max_pre_close_markets"], len(horizons)
        )
        nested = by_id(summary)
        early = by_id(horizons)
        event_close = utc(event.get("closed_time"))
        event_pruned = utc(event.get("pruned_at"))
        event_month = month(
            event_close if event_close and event_close[:-1] <= as_of[:-1] else None
        )
        counts[source, event_month, "event_summary_input"] += len(nested)
        counts[source, event_month, "pre_close_input"] += len(early)
        counts[source, event_month, "event_summary_overlap"] += len(
            full.keys() & nested.keys()
        )
        counts[source, event_month, "pre_close_overlap"] += len(
            early.keys() & (nested.keys() | full.keys())
        )
        if horizons:
            audit["pre_close_venues"].add(source)
            minmax(audit, "pre_close_prune", utc(event.get("pruned_at")))
        # Public market timestamps lack provenance, so the source event supplies
        # the expected month for all keys. Count input records before building rows.
        counts[source, event_month, "per_market_input"] += len(full)
        for market in full.values():
            minmax(
                audit, "per_market_prune", utc(market.get("pruned_at")) or event_pruned
            )
        for mid in sorted(full.keys() | nested.keys() | early.keys()):
            yield make_row(
                source,
                eid,
                mid,
                event,
                full.get(mid),
                nested.get(mid),
                early.get(mid),
                as_of,
                event_close,
                event_pruned,
            )


def by_id(entries):
    indexed = {entry["id"]: entry for entry in entries}
    if len(indexed) != len(entries) or not all(
        isinstance(mid, str) and mid for mid in indexed
    ):
        raise ValueError("Invalid or duplicate market IDs inside event record")
    return indexed


def month(value):
    return value[:7] if value else "unknown"


def minmax(stats, name, value):
    if value is not None:
        # Compare UTC ISO text without the trailing Z so an exact second
        # sorts before a fractional observation within the same second.
        first, last = stats.get(name, (value, value))
        stats[name] = [
            first if first[:-1] <= value[:-1] else value,
            last if last[:-1] >= value[:-1] else value,
        ]


def row_coverage(row, counts, ranges):
    period = row["coverage_month"]
    source = row["source"]
    counts[source, period, "rows"] += 1
    counts[source, period, row["market_coverage"]] += 1
    counts[source, period, "with_result"] += int(row["result"] is not None)
    if provenance := row["last_price_source"]:
        counts[source, period, "last_price:" + provenance] += 1
    if flags := row["quarantine_flags"]:
        for reason in flags.split("|"):
            counts[source, period, "quarantined:" + reason] += 1
    for field in ("market_closed_at", "event_closed_at", "pruned_at", "pre_close_at"):
        minmax(ranges, source + "." + field, row[field])
    for day in DAYS:
        counts[source, period, f"with_price_{day}d"] += int(
            row.get(f"price_{day}d") is not None
        )


def counts_json(counts, venue=None):
    doc = {}
    for (source, period, stat), value in sorted(counts.items()):
        if venue is None or source == venue:
            doc.setdefault(source, {}).setdefault(period, {})[stat] = value
    return doc


def csv_cell(value):
    if isinstance(value, str) and (
        value.lstrip().startswith(("=", "+", "-", "@"))
        or value.startswith(("\t", "\r", "\n", "'"))
    ):
        return "'" + value
    return "" if value is None else value


def write_outputs(out, rows, version):
    coverage = Counter()
    ranges = {}
    totals = Counter()
    names = {kind: f"{kind}-{version}" for kind in KINDS}
    with ExitStack() as stack:
        parquet = {}
        csv_out = {}
        for kind, name in names.items():
            parquet[kind] = stack.enter_context(
                pq.ParquetWriter(out / f"{name}.parquet", SCHEMA, compression="zstd")
            )
            raw = stack.enter_context((out / f"{name}.csv.gz").open("wb"))
            compressed = stack.enter_context(
                gzip.GzipFile(
                    filename="", fileobj=raw, mode="wb", compresslevel=2, mtime=0
                )
            )
            writer = csv.writer(
                stack.enter_context(
                    TextIOWrapper(compressed, encoding="utf-8", newline="")
                )
            )
            writer.writerow(FIELD_NAMES)
            csv_out[kind] = writer
        batch = []
        for row in rows:
            row_coverage(row, coverage, ranges)
            batch.append(row)
            if len(batch) >= 20000:
                write_batch(batch, parquet, csv_out, totals)
                batch.clear()
        if batch:
            write_batch(batch, parquet, csv_out, totals)
    return coverage, ranges, totals, names


def write_batch(batch, parquet, csv_out, totals):
    table = pa.Table.from_pylist(batch, schema=SCHEMA)
    for kind, writer in parquet.items():
        part = (
            table
            if kind == "market-results"
            else table.filter(pc.equal(table["source"], kind.removesuffix("-results")))
        )
        if part.num_rows:
            writer.write_table(part)
        totals[kind] += part.num_rows
    for row in batch:
        cells = [csv_cell(row.get(field)) for field in FIELD_NAMES]
        csv_out["market-results"].writerow(cells)
        if writer := csv_out.get(f"{row['source']}-results"):
            writer.writerow(cells)


def build(index_path, event_path, market_path, out):
    index = json.loads(index_path.read_text(encoding="utf-8"))
    rights = license_metadata(index)
    event_input = bulk_input(index, event_path, "resolved")
    market_input = bulk_input(index, market_path, "resolved-markets")
    as_of = utc(index["updated_at"])
    version = as_of[:10]
    out.mkdir(parents=True, exist_ok=False)
    counts = Counter()
    audit = {
        "pre_close_venues": set(),
        "max_event_markets": 0,
        "max_pre_close_markets": 0,
    }
    with (
        TemporaryDirectory(prefix="join-", dir=out) as tmp,
        closing(sqlite3.connect(Path(tmp) / "join.sqlite")) as db,
    ):
        input_totals, scoped_markets = stage(db, event_path, market_path, as_of)
        if input_totals != {
            "resolved": event_input["rows"],
            "resolved-markets": market_input["rows"],
        }:
            raise ValueError("Input row counts differ from bulk index")
        coverage, ranges, totals, names = write_outputs(
            out, flatten(db, counts, audit, as_of), version
        )
    audit["pre_close_venues"] = sorted(audit["pre_close_venues"])
    manifests = {}
    for kind, name in names.items():
        venue = None if kind == "market-results" else kind.removesuffix("-results")
        manifest = {
            "kind": kind,
            "venue": venue,
            "venue_trade_history_url": VENUE_TRADE_HISTORY.get(venue),
            "schema_version": VERSION,
            "as_of": as_of,
            "date": version,
            **rights,
            "rows": totals[kind],
            "coverage": counts_json(coverage, venue),
            "coverage_notes": coverage_notes(venue),
            "quarantined_rows_by_reason": {
                reason: sum(
                    n
                    for (source, _, field), n in coverage.items()
                    if (venue is None or source == venue)
                    and field == "quarantined:" + reason
                )
                for reason in QUARANTINE_REASONS
            },
            "coverage_ranges_utc": {
                k: v
                for k, v in ranges.items()
                if not venue or k.startswith(f"{venue}.")
            },
            "source_counts": counts_json(counts, venue),
            "source_observations": {
                **{k: v for k, v in audit.items() if k != "pre_close_venues"},
                "pre_close_venues": [
                    s for s in audit["pre_close_venues"] if venue in (None, s)
                ],
            },
            "inputs": {
                e["kind"]: {k: e[k] for k in ("rows", "sha256", "name")}
                for e in (event_input, market_input)
            },
            "scoped_per_market_input_rows": scoped_markets
            if venue is None
            else sum(
                n
                for (source, _, stat), n in counts.items()
                if source == venue and stat == "per_market_input"
            ),
            "fields": {k: info[1] for k, info in FIELDS.items()},
            "files": {},
        }
        for fmt in FORMATS:
            path = out / f"{name}.{fmt}"
            manifest["files"][fmt] = {
                "name": path.name,
                "url": path.name,
                "bytes": path.stat().st_size,
                "sha256": file_hash(path),
            }
        path = out / f"{name}.json"
        write_json(path, manifest)
        manifests[kind] = path
    return manifests


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--resolved", type=Path, required=True)
    parser.add_argument("--resolved-markets", type=Path, required=True)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    build(
        args.index,
        args.resolved,
        args.resolved_markets,
        args.out,
    )


if __name__ == "__main__":
    main()
