"""Fed odds beside a two-year yield: a rate market's daily prices next to your yields.

    python examples/fed_vs_two_year.py polymarket <market_id> your_yields.csv

Your CSV: a date and the yield, one row a day (for example the two-year Treasury yield
that you download yourself). examples/data/made_up_two_year_yield.csv is a made-up sample.
To find a market: `Client().search("fed decision")`, then `Client().event(source, id)`
lists its markets; or run with `--event polymarket:<event_id>`.
"""

import sys

from _beside import arguments, compare
from _example import run

from pdata import Client


def main():
    if "--event" in sys.argv:
        source, event_id = sys.argv[sys.argv.index("--event") + 1].split(":", 1)
        event = Client().event(source, event_id)
        for market in event.get("markets") or []:
            print(
                f"{source} {market['id']} | {market.get('group_item_title') or market['question']}"
            )
        return
    compare(arguments(__doc__, "1d").parse_args())


if __name__ == "__main__":
    run(main)
