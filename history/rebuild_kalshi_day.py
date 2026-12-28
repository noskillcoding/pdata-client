"""Rebuild one day of Kalshi trades from Kalshi's own public files.

    python -m pip install -r requirements.txt
    python rebuild_kalshi_day.py 2026-12-23

Makes three tables as pdata publishes them, in a folder named after the day: every trade,
the hourly candles and the daily figures of every market. Compares each market with the
volume Kalshi states for it, and prints one content hash per table. README.md, next to
this file, explains the steps and what the hashes prove.
"""

import argparse
import csv
import hashlib
import json
import re
import sys
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import duckdb

# Hashes are made from numbers written as text, which another version may write differently.
DUCKDB_VERSION = "1.5.6"
FILES = "https://kalshi-public-docs.s3.amazonaws.com/reporting/"
API = "https://api.elections.kalshi.com/trade-api/v2/"
USER_AGENT = "kalshi-day-rebuild/1 (+https://github.com/noskillcoding/pdata-client)"
NEW_YORK = ZoneInfo("America/New_York")
# In earlier files prices are cut to the cent (0.768 is 0.76 there).
FIRST_DAY = date(2026, 9, 3)
# Which series are left out is our decision: see "What Kalshi's files do not say" in the README.
SHORT_SERIES = Path(__file__).with_name("kalshi_short_series.csv")
SHORT_SERIES_SHA256 = "f2846a3477af2c949f898f41fd43d15e4f19b9e07560cdd54ae6c80e697b4a67"
# Days on which this list gave the same tables as pdata's own builder.
CHECKED_DAYS = (date(2026, 12, 23),)
# Kalshi ends the names of its 15-minute series like this.
QUARTER_HOUR = re.compile(r"KX[A-Z0-9]+15M")
# A market of one hour has that hour in its ticker, as in KXWTIH-26DEC2317-T84.
HOUR = r"-(\d{2}[A-Z]{3}\d{4,6})(-|$)"
TABLES = ("trades", "candles_hourly", "market_days")
PARQUET = "FORMAT parquet, COMPRESSION zstd"


class Stop(Exception):
    """The day cannot be rebuilt; the text says why."""


# ─── the parts that need the network ────────────────────────────────────────


def ask(url, method="GET"):
    request = Request(url, method=method, headers={"User-Agent": USER_AGENT})
    try:
        return urlopen(request, timeout=60)
    except HTTPError as error:
        place = url.partition("?")[0]
        if error.code == 429:
            raise Stop(
                f"{place} asks for a pause. Try again in a few minutes."
            ) from None
        if error.code in (403, 404):
            raise Stop(f"{place} is not there, or not yet.") from None
        raise


def download(day, folder):
    """The day's two files. A file that is already in the folder is not fetched again."""
    paths = [folder / f"{kind}_data_{day}.json.gz" for kind in ("market", "trade")]
    sizes = {}
    for path in paths:
        if not path.exists():
            with ask(FILES + path.name, "HEAD") as answer:
                sizes[path] = int(answer.headers["Content-Length"])
    total = sum(sizes.values()) / 1e6
    print(f"   To download: {len(sizes)} files, {total:,.0f} MB, into {folder}/")
    for path, size in sizes.items():
        print(f"   {path.name}, {size / 1e6:,.0f} MB ...", flush=True)
        part = path.with_suffix(".part")
        with ask(FILES + path.name) as answer, part.open("wb") as file:
            while block := answer.read(1 << 20):
                file.write(block)
        if part.stat().st_size != size:
            raise Stop(f"{path.name} arrived incomplete. Run this again.")
        part.rename(path)
    for path in paths:
        print(f"   {path.name}: sha256 {sha256(path)}")
    return paths


def batches(tickers):
    """At most 200 markets a call, and fewer when the address would become too long."""
    some = []
    for ticker in tickers:
        if len(some) == 200 or len(",".join([*some, ticker])) > 5000:
            yield some
            some = []
        some.append(ticker)
    if some:
        yield some


def ask_events(tickers, saved):
    """Market -> event, as Kalshi's API says. Answers are kept in the file `saved`."""
    events = {}
    if saved.exists():
        whole = saved.read_bytes()
        # A run that was stopped may have left half a line.
        saved.write_bytes(whole[: whole.rfind(b"\n") + 1])
        with saved.open(newline="", encoding="utf-8") as file:
            events = {row["market_id"]: row["event_id"] for row in csv.DictReader(file)}
    missing = [ticker for ticker in tickers if ticker not in events]
    calls = len(list(batches(missing)))
    print(
        f"   {len(missing):,} markets to ask Kalshi's API about, in {calls} calls",
        flush=True,
    )
    with saved.open("a", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        if not file.tell():
            writer.writerow(["market_id", "event_id"])
        # Markets that were settled long ago are only in the second list.
        for path in ("markets", "historical/markets"):
            for some in batches([ticker for ticker in missing if ticker not in events]):
                query = urlencode({"tickers": ",".join(some), "limit": 1000})
                with ask(f"{API}{path}?{query}") as answer:
                    markets = json.load(answer).get("markets") or []
                for market in markets:
                    if market["ticker"] in some and market.get("event_ticker"):
                        events[market["ticker"]] = market["event_ticker"]
                        writer.writerow([market["ticker"], market["event_ticker"]])
                time.sleep(0.5)
    return events


# ─── the parts that calculate ───────────────────────────────────────────────


def one(con, sql):
    return con.execute(sql).fetchone()


def text(value):
    return "'" + str(value).replace("'", "''") + "'"


def read_json(path, *fields):
    """One of Kalshi's files: a long JSON array. Every field is read as text."""
    columns = ", ".join(f"{field}: 'VARCHAR'" for field in fields)
    return f"read_json({text(path)}, format = 'array', columns = {{{columns}}})"


@contextmanager
def reading(path):
    """A file that DuckDB cannot read ends in advice, not in a traceback."""
    try:
        yield
    except duckdb.Error as error:
        reason = str(error).splitlines()[0]
        raise Stop(
            f"{path} is damaged. Delete it and run this again. ({reason})"
        ) from None


def check_rows(con, table, rules, what):
    """Number of rows. Stops when there are none, or when one breaks a rule."""
    # IS NOT TRUE, because a rule about an empty value is neither true nor false.
    broken = ", ".join(
        f"count(*) FILTER (WHERE ({rule}) IS NOT TRUE)" for rule in rules
    )
    rows, *counts = one(con, f"SELECT count(*), {broken} FROM {table}")
    if not rows:
        raise Stop(f"the {what} file has nothing for this day")
    problems = [f"{n:,} {why}" for n, why in zip(counts, rules.values()) if n]
    if problems:
        raise Stop(f"{what} file, of {rows:,} rows: {'; '.join(problems)}")
    return rows


def read_figures(con, path, day):
    """What Kalshi says of each market that traded: volume and open interest."""
    fields = ("date", "ticker_name", "report_ticker", "daily_volume", "open_interest")
    with reading(path):
        con.execute(
            f"""CREATE TABLE figures AS
            SELECT date AS stated_day, ticker_name AS market_id, report_ticker AS series_id,
                   TRY_CAST(daily_volume AS DECIMAL(18, 6)) AS volume,
                   open_interest AS stated, TRY_CAST(open_interest AS DECIMAL(18, 6)) AS open_interest
            FROM {read_json(path, *fields)}
            WHERE TRY_CAST(daily_volume AS DECIMAL(18, 6)) IS DISTINCT FROM 0"""
        )
    rules = {
        f"stated_day = '{day}'": "of another day",
        "market_id <> '' AND series_id <> ''": "without a market or a series",
        "volume > 0": "with an unreadable volume",
        "stated IS NULL OR open_interest >= 0": "with an unreadable open interest",
    }
    rows = check_rows(con, "figures", rules, "market")
    markets, known = one(
        con, "SELECT count(DISTINCT market_id), count(open_interest) FROM figures"
    )
    if rows != markets:
        raise Stop(f"market file: {rows - markets} markets twice")
    if not known:
        raise Stop("market file: no open interest for any market")
    return markets


def read_trades(con, path, day):
    """Every trade of the file, numbered in the file's own order."""
    begins, _, ends = hours(day)
    fields = (
        "date",
        "ticker_name",
        "report_ticker",
        "create_ts",
        "contracts_traded",
        "price",
    )
    with reading(path):
        con.execute(
            f"""CREATE TABLE all_trades AS
            SELECT position, date AS stated_day, ticker_name AS market_id,
                   report_ticker AS series_id, TRY_CAST(create_ts AS TIMESTAMPTZ) AS traded_at,
                   TRY_CAST(price AS DOUBLE) AS price,
                   TRY_CAST(contracts_traded AS DECIMAL(18, 6)) AS quantity
            FROM (SELECT row_number() OVER () AS position, * FROM {read_json(path, *fields)})"""
        )
    rules = {
        f"stated_day = '{day}'": "of another day",
        "market_id <> '' AND series_id <> ''": "without a market or a series",
        f"traded_at >= TIMESTAMPTZ '{begins}' AND traded_at < TIMESTAMPTZ '{ends}'": (
            "at an impossible time"
        ),
        "quantity > 0": "with an impossible quantity",
        "price BETWEEN 0 AND 1": "with a price outside 0 to 1",
    }
    return check_rows(con, "all_trades", rules, "trade")


def compare_with_kalshi(con):
    """Our sum for each market against Kalshi's figure. Not one may differ."""
    unequal, example = one(
        con,
        """SELECT count(*), min(market_id) FROM figures
        FULL JOIN (SELECT market_id, series_id, sum(quantity) AS ours
                   FROM all_trades GROUP BY ALL) USING (market_id, series_id)
        WHERE volume IS DISTINCT FROM ours""",
    )
    if unequal:
        raise Stop(
            f"{unequal} markets differ from Kalshi's own volume, such as {example}"
        )


def read_series(path):
    """Series -> whether it is left out. Without a column `left_out`, all of them are."""
    try:
        with open(path, newline="", encoding="utf-8") as file:
            listed = {
                row["series_id"]: row.get("left_out", "yes")
                for row in csv.DictReader(file)
            }
    except (OSError, KeyError) as error:
        raise Stop(f"{path} is no list with a column series_id ({error!r})") from None
    if "yes" not in listed.values() or set(listed.values()) - {"yes", "no"}:
        raise Stop(
            f"{path} names no series to leave out, or has another word than yes and no"
        )
    return {series: word == "yes" for series, word in listed.items()}


def class_of(series, listed):
    """`parlay`, `intraday` or `normal`, and whether the list knows the series.

    Kalshi's files name parts of a series too, such as KXBTCMAXH-BTC. The longest beginning
    that is on the list decides.
    """
    if series.startswith("KXMVE"):
        return "parlay", True
    parts = series.split("-")
    family = ["-".join(parts[:n]) for n in range(len(parts), 0, -1)]
    for name in family:
        if name in listed:
            return "intraday" if listed[name] else "normal", True
    short = any(QUARTER_HOUR.fullmatch(name) for name in family)
    return "intraday" if short else "normal", False


def sort_series(con, day, path):
    """The class of every series of the day, and words about what the list does not know."""
    listed = read_series(path)
    if sha256(path) != SHORT_SERIES_SHA256:
        print(f"   list of short series: {path}")
    elif day not in CHECKED_DAYS:
        checked = ", ".join(map(str, CHECKED_DAYS))
        print(f"   NOTE: the list of short series was checked for {checked} only.")
        print(
            "   A newer one would be missing. README.md says how to get the list for this day."
        )
    names = [
        row[0]
        for row in con.execute("SELECT DISTINCT series_id FROM all_trades").fetchall()
    ]
    classes = {name: class_of(name, listed) for name in names}
    con.execute(
        "CREATE TABLE classes AS SELECT unnest($1) AS series_id, unnest($2) AS class",
        [names, [word for word, _ in classes.values()]],
    )
    unknown = sorted(name for name, (_, known) in classes.items() if not known)
    by_name = [name for name in unknown if classes[name][0] == "intraday"]
    if by_name:
        print(
            f"   NOTE: not on the list, left out for their names: {', '.join(by_name)}"
        )
    hourly = con.execute(
        f"""SELECT series_id FROM all_trades
        WHERE series_id IN (SELECT unnest($1)) AND regexp_matches(market_id, '{HOUR}')
        GROUP BY series_id HAVING count(DISTINCT regexp_extract(market_id, '{HOUR}', 1)) >= 10
        ORDER BY series_id""",
        [[name for name in unknown if name not in by_name]],
    ).fetchall()
    if hourly:
        print(
            "   NOTE: not on the list and kept, though their markets look like one an hour:"
        )
        print(f"   {', '.join(name for (name,) in hourly)}")


# Columns of a candle, for an hour or a day of one market. Volumes are added up as decimals,
# because a sum of floating-point numbers depends on the order of the rows. Kalshi's files do
# not say which side the taker was on, so the money paid (`cash_volume`) is not known.
CANDLE = """arg_min(price, (traded_at, seq)) AS open_prob, max(price) AS high_prob,
    min(price) AS low_prob, arg_max(price, (traded_at, seq)) AS close_prob,
    'trade' AS price_basis, sum(quantity::DECIMAL(38, 6))::DOUBLE AS volume,
    NULL::DOUBLE AS cash_volume, count(*) AS trade_count"""


def write_tables(con, folder, day, events):
    """The three tables. `events` None: all markets, with an empty `event_id`."""
    con.execute("CREATE TABLE events (market_id VARCHAR, event_id VARCHAR)")
    if events is not None:
        names = folder / "events.csv"
        con.execute(
            f"INSERT INTO events SELECT DISTINCT * FROM read_csv({text(names)}, all_varchar = true)"
        )
    join = "LEFT JOIN" if events is None else "JOIN"
    queries = {
        # Trades of one market at one instant are numbered as they stand in Kalshi's file.
        "trades": f"""SELECT 'kalshi' AS source, market_id, event_id, traded_at,
                (row_number() OVER (PARTITION BY market_id, traded_at ORDER BY position))::INTEGER
                    AS seq,
                price, quantity::DOUBLE AS quantity,
                NULL::VARCHAR AS taker_side, NULL::VARCHAR AS taker_action
            FROM all_trades JOIN classes USING (series_id) {join} events USING (market_id)
            WHERE class = 'normal'
            ORDER BY market_id, traded_at, seq""",
        "candles_hourly": f"""SELECT source, market_id, any_value(event_id) AS event_id,
                date_trunc('hour', traded_at) AS hour_start, {CANDLE}
            FROM trades GROUP BY source, market_id, hour_start
            ORDER BY market_id, hour_start""",
        "market_days": f"""SELECT DATE '{day}' AS day, t.*, open_interest::DOUBLE AS open_interest,
                'America/New_York' AS day_timezone, f.volume::DOUBLE AS venue_volume
            FROM (SELECT source, market_id, any_value(event_id) AS event_id, {CANDLE}
                  FROM trades GROUP BY source, market_id) t
            JOIN figures f USING (market_id) ORDER BY market_id""",
    }
    for name, sql in queries.items():
        path = folder / f"{name}.parquet"
        con.execute(f"COPY ({sql}) TO {text(path)} ({PARQUET})")
        con.execute(f"CREATE VIEW {name} AS SELECT * FROM read_parquet({text(path)})")


def content_hash(con, table):
    """Rows of a table, and one number for their content.

    Each row becomes a text and its MD5 a number; the numbers are added up. So the same rows
    give the same hash in any order and in any number of files.
    """
    texts = []
    for name, kind, *_ in con.execute(f"DESCRIBE {table}").fetchall():
        # A time as text would depend on the time zone of the computer.
        value = f"epoch_us({name})" if kind == "TIMESTAMP WITH TIME ZONE" else name
        texts.append(f"coalesce({value}::VARCHAR, chr(1))")
    row = f"concat_ws(chr(31), {', '.join(texts)})"
    return one(
        con, f"SELECT count(*), sum(md5_number_lower({row}))::VARCHAR FROM {table}"
    )


# ─── the day ────────────────────────────────────────────────────────────────


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        while block := file.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def connect(folder):
    """A DuckDB that keeps its tables on disk and never uses more than 1 GB for itself."""
    if duckdb.__version__ != DUCKDB_VERSION:
        raise Stop(f"this needs DuckDB {DUCKDB_VERSION}, not {duckdb.__version__}")
    database = folder / "work.duckdb"
    database.unlink(missing_ok=True)
    con = duckdb.connect(str(database), config={"memory_limit": "1GB", "threads": 2})
    con.execute("SET TimeZone = 'UTC'")
    return con


def hours(day):
    """Midnight to midnight in New York, and the end of Kalshi's file, which has 24 hours."""
    begins, ends = (
        datetime(d.year, d.month, d.day, tzinfo=NEW_YORK).astimezone(timezone.utc)
        for d in (day, day + timedelta(days=1))
    )
    return begins, ends, begins + timedelta(days=1)


def check_day(day):
    if day < FIRST_DAY:
        raise Stop(f"Kalshi's files before {FIRST_DAY} do not hold exact prices.")
    _, ends, file_ends = hours(day)
    if file_ends > ends:
        raise Stop(
            "On this day New York loses an hour, and Kalshi's file runs into the next day."
        )
    if file_ends < ends:
        print(
            f"NOTE: this day has 25 hours. Its last one, from {file_ends:%Y-%m-%d %H:%M} UTC on,"
        )
        print("is missing in Kalshi's file, and so in the tables.")


def rebuild(day, folder, with_events=False, short_series=SHORT_SERIES):
    print(f"Kalshi, {day}, midnight to midnight in New York")
    check_day(day)
    folder.mkdir(parents=True, exist_ok=True)
    print("1. Kalshi's two public files, which appear the next morning")
    market_file, trade_file = download(day, folder)
    con = connect(folder)
    try:
        print("2. Kalshi's own figure for each market", flush=True)
        print(f"   {read_figures(con, market_file, day):,} markets traded")
        print("3. Every trade", flush=True)
        print(f"   {read_trades(con, trade_file, day):,} trades")
        sort_series(con, day, short_series)
        for name, markets, trades, volume in con.execute(
            """SELECT class, count(DISTINCT market_id), count(*), sum(quantity)::DECIMAL(38, 2)
            FROM all_trades JOIN classes USING (series_id)
            GROUP BY class ORDER BY class = 'normal' DESC, class"""
        ).fetchall():
            kept = "" if name == "normal" else ", left out below"
            print(
                f"   {name}: {trades:,} trades, {volume:,} contracts, {markets:,} markets{kept}"
            )
        print("4. Our sums against Kalshi's figures", flush=True)
        compare_with_kalshi(con)
        print("   all markets equal, to the hundredth of a contract")
        print("5. The event of each market", flush=True)
        events = None
        if with_events:
            normal = con.execute(
                """SELECT DISTINCT market_id FROM all_trades JOIN classes USING (series_id)
                WHERE class = 'normal' ORDER BY ALL"""
            ).fetchall()
            events = ask_events([row[0] for row in normal], folder / "events.csv")
            unknown = sum(row[0] not in events for row in normal)
            print(
                f"   {unknown:,} markets without an answer; their trades are left out"
            )
        else:
            print("   not asked: event_id stays empty (see --with-events)")
        print("6. The tables", flush=True)
        write_tables(con, folder, day, events)
        hashes = {name: content_hash(con, name) for name in TABLES}
        for name, (rows, number) in hashes.items():
            print(f"   {name:<15}{rows:>12,} rows   content hash {number}")
    finally:
        con.close()
        (folder / "work.duckdb").unlink(missing_ok=True)
    return hashes


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("day", type=date.fromisoformat, help="such as 2026-12-23")
    parser.add_argument("--folder", type=Path, help="default: kalshi-<day>")
    parser.add_argument(
        "--with-events",
        action="store_true",
        help="also ask Kalshi's API which event each market belongs to. Read Kalshi's developer "
        "agreement first (https://kalshi.com/developer-agreement): it restricts storing what "
        "the API gives",
    )
    parser.add_argument(
        "--short-series",
        type=Path,
        default=SHORT_SERIES,
        help="another list of the series to leave out (README.md says where to get one)",
    )
    args = parser.parse_args()
    folder = args.folder or Path(f"kalshi-{args.day}")
    try:
        rebuild(args.day, folder, args.with_events, args.short_series)
    except Stop as why:
        sys.exit(f"Stopped: {why}")


if __name__ == "__main__":
    main()
