"""Build a 1-day calibration table for the selected binary-market archive sample."""

import argparse
from datetime import datetime, timezone
from pathlib import Path

from _example import run

URL = "https://huggingface.co/datasets/lowskillcoding/pdata-prediction-markets"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "archive", type=Path, help="Local flat results Parquet, CSV.gz or CSV."
    )
    parser.add_argument(
        "--as-of", required=True, help="UTC snapshot time from the manifest."
    )
    args = parser.parse_args()
    as_of = datetime.fromisoformat(args.as_of.replace("Z", "+00:00"))
    if as_of.tzinfo is None:
        raise ValueError("--as-of must include a UTC offset.")
    as_of = as_of.astimezone(timezone.utc).isoformat()
    try:
        import duckdb
    except ImportError:
        raise ValueError("Install DuckDB with python -m pip install duckdb.") from None

    if args.archive.suffix == ".parquet":
        reader = "read_parquet(?)"
    else:
        reader = """read_csv(?, types={'pre_close_outcome': 'VARCHAR', 'result': 'VARCHAR',
                                      'price_1d': 'DOUBLE', 'record_version': 'SMALLINT'})"""
    try:
        with duckdb.connect() as db:
            rows = db.execute(
                f"""
                WITH eligible AS (
                    SELECT source, least(9, floor(price_1d * 10))::INT AS bin,
                           price_1d, lower(result) = 'yes' AS won
                    FROM {reader}
                    WHERE record_version = 2 AND status = 'closed'
                      AND lower(pre_close_outcome) = 'yes' AND lower(result) IN ('yes', 'no')
                      AND price_1d BETWEEN 0 AND 1
                )
                SELECT source, bin, count(*), avg(price_1d), avg(won::INT)
                FROM eligible GROUP BY source, bin ORDER BY source, bin
            """,
                [str(args.archive)],
            ).fetchall()
    except duckdb.Error as exc:
        raise ValueError(f"Could not read results: {exc}") from None
    print(
        "1-day archive sample. Market selection depends on trading activity and quote quality."
    )
    for source, bin_, count, expected, observed in rows:
        print(
            f"{source} | {bin_ / 10:.0%}–{(bin_ + 1) / 10:.0%}: n={count}, "
            f"mean={expected:.1%}, yes={observed:.1%} | {as_of} (UTC) | {URL}"
        )
    if not rows:
        print("No eligible record-version-2 binary observations in this file.")


if __name__ == "__main__":
    run(main)
