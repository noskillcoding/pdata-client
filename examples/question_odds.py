"""Find open markets for a question with pdata.world."""

import argparse

from pdata import Client

from _example import open_quotes, print_quote, run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query", help="Use a few words from the event title.")
    args = parser.parse_args()
    client = Client()
    hits = client.search(args.query, limit=10)["results"]
    hit = next(
        (row for row in hits if row["kind"] == "event" and row["status"] == "open"),
        None,
    )
    if hit is None:
        raise ValueError("No open event found. Try a shorter title query.")
    event = client.event(hit["source"], hit["id"], markets_limit=5)
    print(event["title"])
    markets = open_quotes(event)
    for market in markets:
        print_quote(event, market)
    if not markets:
        raise ValueError("This event has no usable quote in the returned markets.")


if __name__ == "__main__":
    run(main)
