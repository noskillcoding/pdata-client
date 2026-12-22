"""Export daily market prices for one pdata.world event to CSV."""

import argparse
import csv
import sys

from pdata import Client

from _example import run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source")
    parser.add_argument("event_id")
    parser.add_argument("--range", choices=("7d", "30d"), default="7d")
    args = parser.parse_args()
    result = Client().event_history(
        args.source, args.event_id, range=args.range, interval="1d"
    )
    out = csv.writer(sys.stdout)
    out.writerow(
        (
            "market_id",
            "bucket_utc",
            "observed_utc",
            "probability",
            "price_basis",
            "pdata_url",
        )
    )
    url = result["_meta"]["canonical_url"]
    for series in result["series"]:
        for point in series["points"]:
            # A bucket with no observation is a gap. Its price remains blank in CSV.
            out.writerow(
                (
                    series["market_id"],
                    point["t"],
                    point.get("recorded_at"),
                    point.get("probability"),
                    point.get("price_basis"),
                    url,
                )
            )


if __name__ == "__main__":
    run(main)
