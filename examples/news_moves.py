"""Show the biggest recent probability changes in pdata.world's news feed."""

import argparse

from pdata import Client

from _example import first_outcomes, run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--limit", type=int, choices=range(1, 21), default=5, metavar="1–20"
    )
    args = parser.parse_args()
    client = Client()
    response = client.news_movers(limit=20)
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
    top = moves[: args.limit]
    outcomes = first_outcomes(client, [(m["source"], m["market_id"]) for m in top])
    for market in top:
        outcome = outcomes.get((market["source"], market["market_id"]))
        if not outcome:
            print(f"{market['question']} | outcome unavailable | {market['pdata_url']}")
            continue
        observed = market.get("observed_at")
        when = (
            f"observed {observed}"
            if observed
            else f"feed refreshed {response['last_refreshed_at']}"
        )
        print(
            f"{market['question']} | {outcome}: {market['prob']:.1f}% "
            f"({market['d_prob']:+.1f} pp over {market['window_hours']}h) | "
            f"{when} (UTC) | {market['pdata_url']}"
        )
    if not moves:
        print("No moves were returned in the current news feed.")


if __name__ == "__main__":
    run(main)
