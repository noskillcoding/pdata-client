"""An earnings market beside the stock: the market's hourly prices next to your share prices.

    python examples/earnings_vs_stock.py kalshi <market_id> your_prices.csv --start 2027-02-25

Your CSV: a UTC time (or a date) and the share price. Hourly rows line up with the market's
hours; daily rows with `--interval 1d`. examples/data/made_up_stock_prices.csv is a made-up
sample. To find an earnings market of a company: run with `--ticker NVDA`.
"""

import sys

from _beside import arguments, compare, list_company_markets
from _example import run


def main():
    if "--ticker" in sys.argv:
        list_company_markets(sys.argv[sys.argv.index("--ticker") + 1], "earnings")
        return
    compare(arguments(__doc__, "1h").parse_args())


if __name__ == "__main__":
    run(main)
