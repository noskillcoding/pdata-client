"""Show the biggest recent probability changes in pdata.world's news feed."""

import argparse

from pdata import Client

from _example import run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--limit", type=int, choices=range(1, 21), default=5, metavar="1–20"
    )
    args = parser.parse_args()
    response = Client().news_movers(limit=20)
    events = {}
    for row in response["results"]:
        for event in row["events"] if row["kind"] == "cluster" else (row,):
            for market in (event, *event.get("children", [])):
                events[market["source"], market["market_id"]] = market
    moves = sorted(
        (m for m in events.values() if m.get("d_prob") is not None),
        key=lambda m: abs(m["d_prob"]),
        reverse=True,
    )
    for market in moves[: args.limit]:
        when = market.get("observed_at") or response["last_refreshed_at"]
        print(
            f"{market['d_prob']:+.1f} pp over {market['window_hours']}h | "
            f"{market['question']} | {when} (UTC) | {market['pdata_url']}"
        )
    if not moves:
        print("No moves were returned in the current news feed.")


if __name__ == "__main__":
    run(main)
