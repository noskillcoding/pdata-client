"""Shared code of the three worked examples: a market's prices beside your own series.

The market side comes from pdata.world (`Client.candles`). The other side is a CSV that you
bring: first column a date or a UTC time, second column a number; a header row is allowed.
The result is one CSV row per day or hour, with both sides and what is missing, on stdout.
Nothing here says what the two series show; that is your work.
"""

import argparse
import csv
import sys
from datetime import datetime, timezone

from pdata import Client

COLUMNS = (
    "period_utc",
    "market_close",
    "market_vwap",
    "market_volume",
    "market_filled",
    "yours",
)


def period(text, interval):
    """The day (`2026-12-28`) or hour (`2026-12-28T13:00:00Z`) of a time, in UTC. A time
    without a zone is taken as UTC."""
    text = text.strip()
    if len(text) == 10:
        moment = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    else:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        moment = moment.astimezone(timezone.utc)
    if interval == "1d":
        return moment.strftime("%Y-%m-%d")
    return moment.strftime("%Y-%m-%dT%H:00:00Z")


def read_yours(path, interval):
    """{period: value} from your CSV; the last value of a period wins."""
    values = {}
    with open(path, newline="", encoding="utf-8") as stream:
        for line, row in enumerate(csv.reader(stream), 1):
            if len(row) < 2 or not row[1].strip():
                continue
            try:
                values[period(row[0], interval)] = float(row[1])
            except ValueError:
                if line == 1:
                    continue  # the header
                raise ValueError(
                    f"{path}, line {line}: {row[:2]} is not a time and a number"
                ) from None
    if not values:
        raise ValueError(f"{path} has no rows of a time and a number")
    return values


def arguments(doc, interval):
    parser = argparse.ArgumentParser(description=doc)
    parser.add_argument("source", help="Venue: polymarket, kalshi or hyperliquid.")
    parser.add_argument("market_id", help="The market's ID on pdata.world.")
    parser.add_argument("yours", help="Your CSV: a date or UTC time, then a number.")
    parser.add_argument("--interval", choices=("1h", "1d"), default=interval)
    parser.add_argument("--start", help="First day or time (UTC). Default: your first row.")
    parser.add_argument("--end", help="Up to (not included). Default: after your last row.")
    return parser


def compare(args, out=None, notes=None):
    """Write the two series side by side; say on stderr what is missing on either side."""
    out = out or sys.stdout
    notes = notes or sys.stderr
    yours = read_yours(args.yours, args.interval)
    start = args.start or min(yours)
    answer = Client().candles(
        args.source, args.market_id, args.interval, start=start, end=args.end, fill=True
    )
    market = {period(bar["t"], args.interval): bar for bar in answer["items"]}
    last = max(yours) if args.end is None else None
    writer = csv.writer(out)
    writer.writerow(COLUMNS)
    only_market = only_yours = 0
    for key in sorted(set(market) | set(yours)):
        if key < period(start, args.interval) or (last is not None and key > last):
            continue
        bar = market.get(key)
        mine = yours.get(key)
        only_market += mine is None
        only_yours += bar is None
        writer.writerow(
            (
                key,
                "" if bar is None else bar["close"],
                "" if bar is None or bar.get("vwap") is None else bar["vwap"],
                "" if bar is None else bar["volume"],
                "" if bar is None else bar.get("filled", False),
                "" if mine is None else mine,
            )
        )
    say(answer, only_market, only_yours, args, notes)


def say(answer, only_market, only_yours, args, notes):
    question = answer.get("question") or args.market_id
    print(f"Market: {question} ({args.source}).", file=notes)
    print(
        "market_close and market_vwap are prices paid for the first outcome"
        f"{' (' + answer['priced_outcome'] + ')' if answer.get('priced_outcome') else ''}, 0 to 1."
        " A filled row repeats the last price: nothing traded then.",
        file=notes,
    )
    print(f"Trades complete until {answer.get('complete_until')} (UTC).", file=notes)
    for gap in answer.get("gaps") or []:
        print(
            f"Gap in the market's trades: {gap['start']} to {gap['end']}"
            f"{' (' + gap['reason'] + ')' if gap.get('reason') else ''}. Rows there are"
            " missing, not without trading.",
            file=notes,
        )
    if answer.get("note"):
        print(f"Note from pdata: {answer['note']}", file=notes)
    if answer.get("stopped_early"):
        print("Stopped at the row limit: narrow --start and --end.", file=notes)
    print(
        f"Periods with only your value: {only_yours}; with only the market's: {only_market}.",
        file=notes,
    )
    if "made_up" in str(args.yours):
        print("Your file is the made-up sample: bring your own prices.", file=notes)


def list_company_markets(ticker, event_type=None):
    company = Client().company(ticker)
    print(f"{company['name']}: {company['open_markets']} open markets", file=sys.stderr)
    for market in company["markets"]:
        if event_type and market.get("event_type") != event_type:
            continue
        print(
            f"{market['source']} {market['id']} | {market.get('event_type')} | "
            f"{market.get('question')} | confidence {market.get('confidence')}"
        )
