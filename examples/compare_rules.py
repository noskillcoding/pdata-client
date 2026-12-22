"""Inspect the rules of a live Polymarket/Kalshi pair found by pdata.world."""

import argparse

from pdata import Client

from _example import run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--contains", default="", help="Optional text in the matched question."
    )
    args = parser.parse_args()
    result = Client().compare_pairs("polymarket", "kalshi", limit=20)
    pair = next(
        (p for p in result["pairs"] if args.contains.lower() in p["question"].lower()),
        None,
    )
    if pair is None:
        raise ValueError("No firm matched pair found in the returned page.")
    print(pair["question"], pair.get("outcome") or "")
    for side in (pair["left"], pair["right"]):
        print(
            f"{side['source']}: {side['probability']:.1%} ({side['price_basis']}) | "
            f"API snapshot {result['_meta']['as_of']} (UTC) | {side['url']}"
        )
    differences = (pair.get("resolution_diff") or {}).get("diffs", [])
    for difference in differences:
        print(difference["summary"])
    if not differences:
        print(
            "The automated comparison found no rule differences in its checked fields."
        )


if __name__ == "__main__":
    run(main)
