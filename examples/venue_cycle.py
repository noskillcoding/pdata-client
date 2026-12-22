"""Measure when to refresh a venue based on pdata.world's listing clock."""

import argparse
import math
import time
from datetime import datetime, timedelta, timezone

from pdata import VENUES, Client

from _example import run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", choices=VENUES)
    parser.add_argument(
        "--wait-once",
        action="store_true",
        help="Wait one observed cycle and refresh once.",
    )
    args = parser.parse_args()
    client = Client()
    for n in range(2 if args.wait_once else 1):
        response = client.status()
        clock = response["venues"][args.source]
        seconds = clock.get("cycle_period_s")
        checked = clock.get("checked_at")
        if not checked or not seconds or not math.isfinite(seconds) or seconds <= 0:
            raise ValueError("The venue has no measured listing clock.")
        next_check = datetime.fromisoformat(checked.replace("Z", "+00:00")) + timedelta(
            seconds=seconds
        )
        print(
            f"{args.source}: last scan {checked}, estimated next {next_check.isoformat()}, "
            f"observed cycle {seconds:.0f}s | API snapshot {response['as_of']} (UTC) | "
            f"{response['_meta']['canonical_url']}",
            flush=True,
        )
        if args.wait_once and n == 0:
            now = datetime.now(timezone.utc)
            delay = (next_check - now).total_seconds()
            wait = delay if delay > 0 else seconds
            print(f"waiting {math.ceil(wait)} s", flush=True)
            time.sleep(wait)


if __name__ == "__main__":
    run(main)
