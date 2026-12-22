"""Print current FOMC decision quotes for two explicitly selected venue events."""

import argparse

from pdata import Client

from _example import open_quotes, print_quote, run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("polymarket_id")
    parser.add_argument("kalshi_id")
    args = parser.parse_args()
    client = Client()
    for venue, event_id in (
        ("polymarket", args.polymarket_id),
        ("kalshi", args.kalshi_id),
    ):
        event = client.event(venue, event_id, markets_limit=12)
        if event.get("closed"):
            raise ValueError(
                f"{venue} event has closed. Choose an upcoming FOMC meeting."
            )
        print(event["title"])
        markets = open_quotes(event)
        if not markets:
            print(
                f"{venue}: no usable open quote | {event['_meta']['as_of']} (UTC) | {event['pdata_url']}"
            )
        for market in markets:
            print_quote(event, market)
    print(
        "Compare the meeting date and the wording of each outcome before comparing prices."
    )


if __name__ == "__main__":
    run(main)
