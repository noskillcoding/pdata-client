"""Export daily market prices for one pdata.world event to CSV."""

import argparse
import csv
import sys

from pdata import Client

from _example import first_outcomes, run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source")
    parser.add_argument("event_id")
    parser.add_argument("--range", choices=("7d", "30d"), default="7d")
    args = parser.parse_args()
    client = Client()
    result = client.event_history(
        args.source, args.event_id, range=args.range, interval="1d"
    )
    series_keys = [(args.source, series["market_id"]) for series in result["series"]]
    outcomes = first_outcomes(client, series_keys)
    out = csv.writer(sys.stdout)
    out.writerow(
        (
            "market_id",
            "market_label",
            "outcome",
            "bucket_utc",
            "observed_utc",
            "probability",
            "price_basis",
            "pdata_url",
        )
    )
    url = result["_meta"]["canonical_url"]
    for series in result["series"]:
        outcome = outcomes.get((args.source, series["market_id"]))
        if not outcome:
            print(
                f"Outcome unavailable for {series['market_id']}. Prices omitted.",
                file=sys.stderr,
            )
        for point in series["points"]:
            # A bucket with no observation is a gap. Its price remains blank in CSV.
            out.writerow(
                (
                    series["market_id"],
                    series.get("name"),
                    outcome,
                    point["t"],
                    point.get("recorded_at"),
                    point.get("probability") if outcome else None,
                    point.get("price_basis") if outcome else None,
                    url,
                )
            )


if __name__ == "__main__":
    run(main)
