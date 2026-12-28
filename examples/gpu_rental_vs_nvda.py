"""GPU rental prices beside NVDA: a market about Nvidia next to your GPU rental prices.

    python examples/gpu_rental_vs_nvda.py polymarket <market_id> your_gpu_prices.csv

Your CSV: a date and a rental price (for example dollars per GPU hour that you collect or
buy). examples/data/made_up_gpu_rental.csv is a made-up sample. To find a market about
Nvidia: run with `--ticker NVDA`.
"""

import sys

from _beside import arguments, compare, list_company_markets
from _example import run


def main():
    if "--ticker" in sys.argv:
        list_company_markets(sys.argv[sys.argv.index("--ticker") + 1])
        return
    compare(arguments(__doc__, "1d").parse_args())


if __name__ == "__main__":
    run(main)
