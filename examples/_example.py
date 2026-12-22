"""Shared command-line error handling for the pdata.world examples."""

import sys
from urllib.error import URLError

from pdata import PdataError


def run(main):
    try:
        main()
    except (PdataError, URLError, OSError, ValueError, KeyError) as exc:
        sys.exit(f"pdata.world: {exc}")
    except KeyboardInterrupt:
        sys.exit(130)


def open_quotes(event):
    return [
        market
        for market in event["markets"]
        if market["quotable"]
        and market["probability"] is not None
        and not market.get("closed")
        and market.get("quote_tier") != "settled"
    ]


def print_quote(event, market):
    quote = market.get("quote") or {}
    observed = quote.get("observed_at")
    when = (
        f"observed {observed}"
        if observed
        else f"API snapshot {event['_meta']['as_of']}"
    )
    label = market.get("group_item_title") or market["question"]
    outcomes = market.get("outcomes")
    if not outcomes or not outcomes[0]:
        print(
            f"{event['source']} | {label}: outcome unavailable | {event['pdata_url']}"
        )
        return
    print(
        f"{event['source']} | {label} | {outcomes[0]}: {market['probability']:.1%} "
        f"({market['price_basis']}) | {when} (UTC) | {event['pdata_url']}"
    )


def first_outcomes(client, keys):
    if not keys:
        return {}
    return {
        (m["source"], m["id"]): m["outcomes"][0]
        for m in client.markets_batch([f"{source}:{id_}" for source, id_ in keys])[
            "items"
        ]
        if m.get("outcomes") and m["outcomes"][0]
    }
