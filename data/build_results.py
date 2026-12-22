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
EXPIRY_CLOSE_PROXIES = {"myriad", "polymarket_us"}
RESOLUTION_IN_CLOSE = {"manifold", "opinion", "xo"}
QUARANTINE_REASONS = (
    "conflict",
    "historical_payout",
    "horizon_after_close",
    "last_price_after_close",
    "unverified_close",
    "unverified_price_outcome",
    "unverified_resolution",
)
NON_OUTCOME_RESULTS = {
    "cancel",
    "cancelled",
    "canceled",
    "invalid",
    "void",
    "mkt",
    "scalar",
    "voided",
    "refund",
    "refunded",
    "push",
    "draw",
    "tie",
    "unknown",
}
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
        "JSON array of outcome names captured at close, if retained.",
    ),
    "price_outcome": (pa.string(), "Outcome represented by the last price when known."),
    "result": (
        pa.string(),
        "Reported result, including cancellation, scalar and named results.",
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
    "market_closed_at": (pa.string(), "Stored venue market close (UTC)."),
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
    "last_price_fallback": (pa.bool_(), "Price history lookup fallback, if known."),
    "pre_close_at": (
        pa.string(),
        "Stored close anchor actually used for the horizons (UTC).",
    ),
    "pre_close_outcome": (
        pa.string(),
        "Outcome represented by the stored horizon prices.",
    ),
    "notional_volume": (pa.float64(), "Lifetime notional volume as exported."),
    "volume_unit": (pa.string(), "USD or Manifold play-money mana."),
    "coverage_month": (
        pa.string(),
        "UTC month from the usable public market close, else event close, else unknown.",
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
        "early_price_eligible_record_version": 2,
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


def enrichment_shards(inventory_path, as_of, inputs):
    if inventory_path is None:
        return ()
    inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
    if (
        inventory.get("version") != 1
        or utc(inventory.get("as_of")) != as_of
        or inventory.get("inputs") != inputs
        or not isinstance(inventory.get("shards"), dict)
        or not inventory["shards"]
    ):
        raise ValueError("Enrichment inventory differs from the pinned bulk inputs")
    shards = []
    for name, expected in sorted(inventory["shards"].items()):
        path = inventory_path.parent / name
        kind, day = expected["kind"], expected["day"]
        if (
            kind not in ("tombstone-details", "close-details")
            or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day)
            or name != f"{kind}-{day}.jsonl.gz"
            or not path.is_file()
            or file_hash(path) != expected["sha256"]
            or type(expected["rows"]) is not int
            or expected["rows"] < 0
        ):
            raise ValueError(
                f"Enrichment shard differs from reviewed inventory: {name}"
            )
        with gzip.open(path, "rt", encoding="utf-8") as stream:
            header = json.loads(next(stream))["_manifest"]
        if (
            utc(header.get("as_of")) != as_of
            or header.get("kind") != kind
            or header.get("day") != day
        ):
            raise ValueError(
                f"Enrichment shard has a different export timestamp or scope: {name}"
            )
        shards.append((path, expected))
    return shards


def key(source, event_id, market_id):
    if (
        not isinstance(source, str)
        or not source
        or not isinstance(market_id, str)
        or not market_id
    ):
        raise ValueError("Missing source or market ID")
    return source, event_id or "", market_id


def stage(db, event_path, market_path, as_of, enrichments):
    db.executescript("""
        CREATE TABLE event (source TEXT, eid TEXT, data TEXT, PRIMARY KEY (source, eid)) WITHOUT ROWID;
        CREATE TABLE market (source TEXT, eid TEXT, mid TEXT, data TEXT, PRIMARY KEY (source, eid, mid)) WITHOUT ROWID;
        CREATE TABLE enrichment (source TEXT, eid TEXT, mid TEXT, data TEXT, PRIMARY KEY (source, eid, mid)) WITHOUT ROWID;
        CREATE TABLE close_meta (source TEXT, eid TEXT, mid TEXT, recorded TEXT, data TEXT,
                                 PRIMARY KEY (source, eid, mid)) WITHOUT ROWID;
    """)
    event_count = 0
    for event in records(event_path, as_of):
        db.execute(
            "INSERT INTO event VALUES (?,?,?)",
            (event["source"], event["id"], json.dumps(event)),
        )
        event_count += 1
    market_count = 0
    for market in records(market_path, as_of):
        db.execute(
            "INSERT INTO market VALUES (?,?,?,?)",
            (
                *key(market["source"], market.get("event_id"), market["id"]),
                json.dumps(market),
            ),
        )
        market_count += 1
    for path, expected in enrichments:
        shard_rows = 0
        for entry in records(path, as_of):
            shard_rows += 1
            identity = key(entry["source"], entry.get("event_id"), entry["market_id"])
            if entry.get("archive_at"):
                recorded = timestamp(entry["archive_at"])
                if recorded is None or recorded > timestamp(as_of):
                    raise ValueError(
                        "Close archive record is newer than the bulk export"
                    )
                db.execute(
                    "INSERT INTO close_meta VALUES (?,?,?,?,?) ON CONFLICT (source,eid,mid) "
                    "DO UPDATE SET recorded=excluded.recorded,data=excluded.data "
                    "WHERE excluded.recorded > close_meta.recorded",
                    (
                        *identity,
                        recorded.isoformat(timespec="microseconds"),
                        json.dumps(entry),
                    ),
                )
            else:
                db.execute(
                    "INSERT INTO enrichment VALUES (?,?,?,?)",
                    (*identity, json.dumps(entry)),
                )
        if shard_rows != expected["rows"]:
            raise ValueError(
                f"Enrichment shard row count differs from reviewed inventory: {path.name}"
            )
    db.commit()
    return event_count, market_count


def label(value):
    return value.strip().casefold() if value else None


def result_matches_names(result, names):
    result = label(result)
    if not result or result in names or result in NON_OUTCOME_RESULTS:
        return True
    # Some venues return percentages or scalar payouts instead of a label.
    try:
        float(result.removesuffix("%"))
    except ValueError:
        return False
    return True


def outcome_metadata(source, data, nested, early, extra, close_meta, event_pruned):
    records = (data, nested or {}, extra, early or {}, close_meta)
    verdicts = [record for record in records if record.get("result")]
    distinct = {label(record["result"]) for record in verdicts}
    result = verdicts[0]["result"] if verdicts else None
    if len(distinct) > 1:
        newest = max(
            verdicts,
            key=lambda record: (
                utc(record.get("pruned_at") or record.get("archive_at") or event_pruned)
                or ""
            )[:-1],
        )
        result = newest["result"]
    names = close_meta.get("outcome_names")
    known = {label(name) for name in names} if names else set()
    outcome = data.get("outcome") or extra.get("outcome")
    early_outcome = early.get("outcome") if early else None
    if source == "myriad":
        # Retention stores outcomes[0], while Myriad's binary probability is Yes.
        if known == {"yes", "no"} and len(names) == 2:
            outcome = next(name for name in names if label(name) == "yes")
        else:
            outcome = None
    labels = {label(outcome), label(early_outcome)} - {None}
    conflict = (
        len(distinct) > 1
        or len(labels) > 1
        or (known and (not labels <= known or not result_matches_names(result, known)))
    )
    if conflict:
        return result, None, None, None, True
    return result, names, outcome, early_outcome, False


def make_row(
    source,
    eid,
    mid,
    event,
    market,
    nested,
    early,
    extra,
    close_meta,
    as_of,
    event_close,
    event_pruned,
):
    full = market is not None
    data = market if full else nested or early
    assert data is not None
    flags = set()
    pruned = utc(data["pruned_at"]) if data.get("pruned_at") else event_pruned
    if extra and utc(extra.get("pruned_at")) != event_pruned:
        raise ValueError("Enrichment record has a different prune timestamp")

    status = data.get("status") or "closed"
    if extra or close_meta or early or (full and nested):
        result, names, outcome, early_outcome, conflict = outcome_metadata(
            source, data, nested, early, extra, close_meta, event_pruned
        )
        if conflict:
            flags.add("conflict")
    else:
        result, names, outcome, early_outcome = (
            data.get("result"),
            None,
            data.get("outcome"),
            None,
        )
        if source == "myriad":
            outcome = None
    if status == "past":
        result = None
    elif not full and event.get("status") == "past" and not result:
        status = "past"

    price = data.get("last_price")
    price_basis = data.get("price_basis")
    if not full and price is not None and extra.get("last_price") == price:
        price_basis = extra.get("last_price_basis")
    # This capture kept the price at prune, including settlement payouts.
    if (
        price is not None
        and not full
        and pruned
        and pruned[:10] == "2026-11-21"
        and (
            source in ("polymarket", "predict")
            or (source in ("limitless", "manifold") and price in (0, 1))
        )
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
        outcome = None if "conflict" in flags else "Yes"
    legacy = price_basis == "legacy_last_trade"
    stored_close = utc(data.get("closed_time"))
    archive_close = utc(close_meta.get("market_closed_at"))
    end = utc(data.get("end_date") or close_meta.get("market_end_at"))
    public_close = stored_close
    market_close = stored_close or archive_close
    resolved_at = None
    if result:
        for metadata in (extra, close_meta):
            if label(metadata.get("result")) == label(result) and metadata.get(
                "resolved_at"
            ):
                resolved_at = utc(metadata["resolved_at"])
                break
        if source in RESOLUTION_IN_CLOSE:
            if not resolved_at and label(data.get("result")) == label(result):
                if source == "manifold" and eid != mid:
                    if stored_close:
                        flags.add("unverified_resolution")
                else:
                    resolved_at = stored_close
            if market_close:
                market_close = public_close = None
    if market_close and (
        source in EXPIRY_CLOSE_PROXIES or market_close[:-1] > as_of[:-1]
    ):
        market_close = public_close = None
        flags.add("unverified_close")
    if resolved_at and resolved_at[:-1] > as_of[:-1]:
        resolved_at = None
        flags.add("unverified_close")
    if event_close and event_close[:-1] > as_of[:-1]:
        event_close = None
        flags.add("unverified_close")

    price_at = since = timing = None
    if price is not None:
        if not legacy:
            since = utc(data.get("last_price_since"))
            price_at = utc(data.get("last_price_at"))
            if not price_at and extra.get("last_price") == price:
                price_at = utc(extra.get("last_price_at"))
        if price_at and (
            price_at[:-1] > as_of[:-1]
            or (market_close and price_at[:-1] > market_close[:-1])
            or (event_close and price_at[:-1] > event_close[:-1])
        ):
            price = price_at = since = None
            flags.add("last_price_after_close")
        else:
            timing = "unknown"
            if market_close:
                if since and since[:-1] > market_close[:-1]:
                    timing = "after_close"
                elif price_at and price_at[:-1] < market_close[:-1]:
                    timing = "before_close"
    if (
        price is not None
        and source == "myriad"
        and outcome is None
        and "conflict" not in flags
    ):
        flags.add("unverified_price_outcome")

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
        "outcome_names": json.dumps(names, ensure_ascii=False) if names else None,
        "price_outcome": outcome if price is not None else None,
        "result": result or None,
        "status": status,
        "closed_reason": data.get("closed_reason"),
        "event_closed_at": event_close,
        "market_closed_at": market_close,
        "market_end_at": end,
        "resolved_at": resolved_at,
        "result_observed_at": utc(extra.get("result_observed_at"))
        if result and label(extra.get("result")) == label(result)
        else None,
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
        if price is not None and not legacy
        else None,
        "pre_close_at": anchor,
        "pre_close_outcome": early_outcome,
        "notional_volume": data.get("volume"),
        "volume_unit": "mana" if source == "manifold" else "USD",
        "coverage_month": month(public_close or event_close),
        "record_version": event.get("record_version"),
        "market_coverage": "per_market"
        if full
        else "event_summary"
        if nested
        else "pre_close_only",
    }
    seen_days = set()
    for observation in (early or {}).get("prices", []):
        day = observation["days_before_close"]
        if day not in DAYS or day in seen_days:
            raise ValueError("Unknown or repeated price horizon")
        seen_days.add(day)
        observed = utc(observation["recorded_at"])
        if not observed or not anchor:
            raise ValueError("Missing horizon observation or close anchor")
        if any(
            close and observed[:-1] >= close[:-1]
            for close in (event_close, market_close)
        ):
            flags.add("horizon_after_close")
            continue
        if "conflict" in flags:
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
    extras = db.execute(
        "SELECT source,eid,mid,data FROM enrichment ORDER BY source,eid,mid"
    )

    close = db.execute(
        "SELECT source,eid,mid,data FROM close_meta ORDER BY source,eid,mid"
    )
    groups = merge(
        ((source, eid, 0, None, data) for source, eid, data in events),
        ((source, eid, 1, mid, data) for source, eid, mid, data in markets),
        ((source, eid, 2, mid, data) for source, eid, mid, data in extras),
        ((source, eid, 3, mid, data) for source, eid, mid, data in close),
        key=lambda item: item[:2],
    )
    for (source, eid), group in groupby(groups, key=lambda item: item[:2]):
        event, full, extra, close_meta = {}, {}, {}, {}
        by_kind = {1: full, 2: extra, 3: close_meta}
        for _, _, kind, mid, data in group:
            if kind == 0:
                event = json.loads(data)
            else:
                by_kind[kind][mid] = json.loads(data)
        summary = event.get("markets") or []
        horizons = event.get("pre_close") or []
        audit["max_event_markets"] = max(audit["max_event_markets"], len(summary))
        audit["max_pre_close_markets"] = max(
            audit["max_pre_close_markets"], len(horizons)
        )
        nested = by_id(summary)
        early = by_id(horizons) if source in VENUES else {}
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
        for mid in sorted(full.keys() | nested.keys() | early.keys()):
            data = full.get(mid)
            row = make_row(
                source,
                eid,
                mid,
                event,
                data,
                nested.get(mid),
                early.get(mid),
                extra.get(mid, {}),
                close_meta.get(mid, {}),
                as_of,
                event_close,
                event_pruned,
            )
            if data:
                minmax(audit, "per_market_prune", row["pruned_at"])
                counts[source, row["coverage_month"], "per_market_input"] += 1
            yield row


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


def build(index_path, event_path, market_path, out, enrichment_inventory=None):
    index = json.loads(index_path.read_text(encoding="utf-8"))
    rights = license_metadata(index)
    event_input = bulk_input(index, event_path, "resolved")
    market_input = bulk_input(index, market_path, "resolved-markets")
    as_of = utc(index["updated_at"])
    input_digests = {e["kind"]: e["sha256"] for e in (event_input, market_input)}
    enrichments = enrichment_shards(enrichment_inventory, as_of, input_digests)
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
        if stage(db, event_path, market_path, as_of, enrichments) != (
            event_input["rows"],
            market_input["rows"],
        ):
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
            "source_observations": audit,
            "inputs": {
                e["kind"]: {k: e[k] for k in ("rows", "sha256", "name")}
                for e in (event_input, market_input)
            },
            "enrichment_sha256": [expected["sha256"] for _, expected in enrichments],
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
    parser.add_argument("--enrichment-inventory", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    build(
        args.index,
        args.resolved,
        args.resolved_markets,
        args.out,
        args.enrichment_inventory,
    )


if __name__ == "__main__":
    main()
