"""Compare a rebuilt day with the files pdata has published.

    python compare.py kalshi-2026-12-22

Reads pdata's public index, takes the rows of that day from the files it names, and says for
each table: equal, or how many rows differ and where the first difference is.
"""

import argparse
import json
import sys
from pathlib import Path

from rebuild_kalshi_day import TABLES, Stop, ask, connect, content_hash, one, text

INDEX = "https://data.pdata.world/v1/index.json"
#: For each table: what names one row, and the New York day a row belongs to.
KEYS = {
    "trades": ("market_id", "traded_at", "seq"),
    "candles_hourly": ("market_id", "hour_start"),
    "market_days": ("market_id",),
}
DAYS = {
    "trades": "timezone('America/New_York', traded_at)::DATE",
    "candles_hourly": "timezone('America/New_York', hour_start)::DATE",
    "market_days": "day",
}


def read_index(place):
    if place.startswith(("https://", "http://")):
        with ask(place) as answer:
            return json.load(answer)
    return json.loads(Path(place).read_text(encoding="utf-8"))


def files_of(index, table, day):
    """The published Kalshi files of a table that hold the day, as the index lists them."""
    return [
        file
        for file in index["files"]
        if file["dataset"] == table
        and file["source"] == "kalshi"
        and not file["provisional"]
        and any(first <= day.isoformat() <= last for first, last, _ in file["days"])
    ]


def compare_table(con, table):
    """The tables `ours` and `yours` against each other. True when nothing speaks against it."""
    ours, yours = (
        [row[:2] for row in con.execute(f"DESCRIBE {side}").fetchall()]
        for side in ("ours", "yours")
    )
    if ours != yours:
        print("   DIFFERENT columns, types or order of columns")
        print(f"   only in ours: {[c for c in ours if c not in yours]}")
        print(f"   only in yours: {[c for c in yours if c not in ours]}")
        return False
    columns = [name for name, _ in ours]
    keys = ", ".join(KEYS[table])
    ours, yours = content_hash(con, "ours"), content_hash(con, "yours")
    if not ours[0] or not yours[0]:
        raise Stop(
            f"nothing to compare: ours has {ours[0]:,} rows of the day, yours {yours[0]:,}"
        )
    twice = False
    for side in ("ours", "yours"):
        count, example = one(
            con,
            f"""SELECT count(*), min(key)::VARCHAR FROM
            (SELECT row({keys}) AS key FROM {side} GROUP BY ALL HAVING count(*) > 1)""",
        )
        if count:
            twice = True
            print(
                f"   DIFFERENT. In {side}, {count:,} rows are there more than once, such as"
            )
            print(f"   {keys} = {example}")
    if twice:
        return False
    if ours == yours:
        print(f"   EQUAL, {ours[0]:,} rows, content hash {ours[1]}")
        return True

    rest = [column for column in columns if column not in KEYS[table]]
    con.execute(
        f"""CREATE OR REPLACE TEMP TABLE pairs AS
        SELECT {keys},
               CASE WHEN y.source IS NULL THEN 'ours' WHEN o.source IS NULL THEN 'yours'
                    ELSE 'both' END AS found_in,
               {", ".join(f"o.{c} IS DISTINCT FROM y.{c} AS {c}_differs" for c in rest)}
        FROM ours o FULL JOIN yours y USING ({keys})"""
    )
    wanted = [f"found_in = '{place}'" for place in ("ours", "yours", "both")]
    wanted += [f"found_in = 'both' AND {c}_differs" for c in rest]
    counts = ", ".join(f"count(*) FILTER (WHERE {what})" for what in wanted)
    only_ours, only_yours, both, *changed = one(con, f"SELECT {counts} FROM pairs")
    filled = one(con, f"SELECT {', '.join(f'count({c})' for c in rest)} FROM yours")
    differing = {c: n for c, n in zip(rest, changed) if n}
    empty = [c for c, n in zip(rest, filled) if not n and c in differing]
    wrong = {c: n for c, n in differing.items() if c not in empty}
    if ours[0] == yours[0] == both and empty and not wrong:
        print(
            f"   EQUAL in all {both:,} rows, except what your rebuild leaves empty: ",
            end="",
        )
        print(", ".join(empty))
        if "event_id" in empty:
            print(
                "   event_id stays empty unless the day is rebuilt with --with-events."
            )
        return True

    print(f"   DIFFERENT. Ours: {ours[0]:,} rows, content hash {ours[1]}")
    print(f"             Yours: {yours[0]:,} rows, content hash {yours[1]}")
    print(
        f"   rows only in ours: {only_ours:,}, only in yours: {only_yours:,}, in both: {both:,}"
    )
    for column, count in wrong.items():
        print(f"   {column} differs in {count:,} rows")
    if empty:
        print(f"   empty in yours: {', '.join(empty)}")
    if "event_id" in empty and only_yours:
        print(
            "   Without --with-events, yours also has the markets whose event Kalshi does not"
        )
        print("   name. Ours leaves them out.")
    first = " OR ".join(["found_in <> 'both'", *(f"{c}_differs" for c in wrong)])
    con.execute(
        f"""CREATE OR REPLACE TEMP TABLE first AS
        SELECT {keys} FROM pairs WHERE {first} ORDER BY ALL LIMIT 1"""
    )
    print("   the first difference:")
    for side in ("ours", "yours"):
        # As text: for times, Python would need one more package.
        row = con.execute(
            f"SELECT COLUMNS(*)::VARCHAR FROM {side} SEMI JOIN first USING ({keys})"
        ).fetchone()
        shown = row and ", ".join(
            f"{c} {v}" for c, v in zip(columns, row) if v is not None
        )
        print(f"   {side}: {shown or 'no such row'}")
    return False


def compare(folder, place=INDEX):
    index, base = read_index(place), place.rpartition("/")[0]
    con = connect(folder)
    try:
        days = con.execute(
            f"SELECT DISTINCT day FROM read_parquet({text(folder / 'market_days.parquet')})"
        ).fetchall()
        if len(days) != 1:
            raise Stop(f"{folder} does not hold one rebuilt day")
        day = days[0][0]
        print(
            f"Kalshi, {day}, against index version {index['index_version']} of {place}"
        )
        equal = True
        for table in TABLES:
            files = files_of(index, table, day)
            if not files:
                raise Stop(f"the index has no {table} of Kalshi for {day}")
            origins = sorted({origin for file in files for origin in file["origin"]})
            print(
                f"{table}, published in {len(files)} file(s), from {', '.join(origins)}"
            )
            paths = ", ".join(text(f"{base}/{file['path']}") for file in files)
            # A copy, so that the files are read over the network only once.
            con.execute(
                f"""CREATE OR REPLACE TABLE ours AS
                SELECT * FROM read_parquet([{paths}], hive_partitioning = false)
                WHERE {DAYS[table]} = DATE '{day}'"""
            )
            con.execute(
                f"""CREATE OR REPLACE TEMP VIEW yours AS
                SELECT * FROM read_parquet({text(folder / f"{table}.parquet")})"""
            )
            equal &= compare_table(con, table)
    finally:
        con.close()
        (folder / "work.duckdb").unlink(missing_ok=True)
    return equal


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("folder", type=Path, help="made by rebuild_kalshi_day.py")
    parser.add_argument("--index", default=INDEX, help="address or path of the index")
    args = parser.parse_args()
    try:
        sys.exit(0 if compare(args.folder, args.index) else 1)
    except Stop as why:
        sys.exit(f"Stopped: {why}")


if __name__ == "__main__":
    main()
