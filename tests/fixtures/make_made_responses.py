"""Make ``made_responses.json``: answers of the routes that are new in API 2.29.0 and 2.30.0.

MADE, NOT RECORDED. None of these routes was public when pdata-client 0.4 was written, so
nothing could be recorded. Each answer is built with the API's own response models and its own
writer of server-sent events, so the field names, types and shapes are the API's; every value
(IDs, prices, times, wallets, names) is invented.

It needs a checkout of the API (branch ``lvl/all``). From its ``backend`` folder:

    ./venv/bin/python <path>/make_made_responses.py > <path>/made_responses.json

The tests read the JSON only; they never run this script.
"""

from __future__ import annotations

import hashlib
import json
import sys
from datetime import UTC, date, datetime

from app.api.routers.companies import (
    CompaniesOut,
    CompanyMarketOut,
    CompanyOut,
    CompanySummaryOut,
    ListingOut,
)
from app.api.routers.questions import ListedQuestionOut, ListedVenueOut, QuestionListOut
from app.api.routers.trades import TradesFeedOut, TradesMetaOut, VenueNowOut
from app.api.routers.traders import (
    HolderOut,
    MarketHoldersOut,
    MarketPartiesOut,
    OutcomeHoldersOut,
    PartyOut,
    TransactionOut,
    WalletOut,
    WalletPageOut,
)
from app.api.schemas.history_files import (
    CandleOut,
    CandlesOut,
    GapOut,
    TradeOut,
    TradesOut,
)
from app.api.schemas.meta import ResponseMetaList, ResponseMetaResource
from app.api.schemas.order_book import BookCostOut, BookLevelOut, OrderBookOut
from app.api.schemas.rewards import RewardOut, RewardSourceOut, RewardsOut
from app.history_store.index import Coverage, FileEntry, Gap, Index, _as_json
from app.live_trades.service import sse

API = "https://api.pdata.world/api/v1"
MADE = (
    "MADE, NOT RECORDED: built on 2026-12-28 with the response models of the pdata API "
    "(branch lvl/all) by make_made_responses.py. Every value is invented."
)


def t(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def meta(path: str, *, resource: bool = True) -> dict:
    kind = ResponseMetaResource if resource else ResponseMetaList
    extra = {"cite_as": f"According to pdata.world (made example). {API}{path}"} if resource else {}
    return kind(canonical_url=f"{API}{path}", as_of=t("2026-12-28T12:00:00"), **extra).model_dump(
        mode="json", exclude_none=True
    )


def dump(model) -> dict:
    return model.model_dump(mode="json", by_alias=True)


# ── candles: two pages of one market, hourly, with fill=true ─────────────────
CANDLES = "/markets/polymarket/516710/candles"
HEAD = dict(
    source="polymarket",
    market_id="516710",
    event_id="23656",
    question="Will the Fed cut rates at its January 2027 meeting?",
    interval="1h",
    first_day=date(2026, 12, 1),
    last_day=date(2026, 12, 27),
    complete_until=t("2026-12-28T00:00:00"),
)
bars_1 = [
    CandleOut(t=t("2026-12-27T13:00:00"), open=0.31, high=0.33, low=0.30, close=0.32,
              volume=4210.0, cash_volume=1331.5, trade_count=37, vwap=0.3163),
    CandleOut(t=t("2026-12-27T14:00:00"), open=0.32, high=0.32, low=0.32, close=0.32,
              volume=0.0, cash_volume=0.0, trade_count=0, filled=True),
    CandleOut(t=t("2026-12-27T15:00:00"), open=0.33, high=0.35, low=0.33, close=0.34,
              volume=1880.0, cash_volume=640.1, trade_count=12, vwap=0.3405),
]  # fmt: skip
bars_2 = [
    CandleOut(t=t("2026-12-27T18:00:00"), open=0.34, high=0.36, low=0.34, close=0.36,
              volume=950.0, cash_volume=336.2, trade_count=9, vwap=0.3539, provisional=True),
]  # fmt: skip
gap = GapOut(
    start=t("2026-12-27T16:00:00"),
    end=t("2026-12-27T18:00:00"),
    reason="Polymarket's list of trades did not answer; the day's file will have them.",
)
candles_1 = CandlesOut(**HEAD, gaps=[gap], items=bars_1, next_cursor="c1.516710.1766851200",
                       note=None, _meta=meta(CANDLES))  # fmt: skip
candles_2 = CandlesOut(
    **HEAD,
    gaps=[gap],
    items=bars_2,
    next_cursor=None,
    note="Hours without trades inside a gap of the files are not filled.",
    _meta=meta(CANDLES),
)

# ── single trades of one market, from the files: two pages ───────────────────
TRADES = "/markets/polymarket/516710/trades"
THEAD = {k: v for k, v in HEAD.items() if k != "interval"}
trades_1 = TradesOut(
    **THEAD,
    provisional_from=t("2026-12-27T17:00:00"),
    items=[
        TradeOut(traded_at=t("2026-12-27T15:58:41"), seq=0, price=0.34, quantity=250.0,
                 taker_side="yes", taker_action="buy"),
        TradeOut(traded_at=t("2026-12-27T15:58:41"), seq=1, price=0.34, quantity=40.0,
                 taker_side="no", taker_action="sell"),
    ],
    next_cursor="t1.516710.2",
    _meta=meta(TRADES),
)  # fmt: skip
trades_2 = TradesOut(
    **THEAD,
    provisional_from=t("2026-12-27T17:00:00"),
    gaps=[gap],
    items=[
        TradeOut(traded_at=t("2026-12-27T15:41:07"), seq=0, price=0.335, quantity=1200.0,
                 taker_side="no", taker_action="buy"),
    ],
    next_cursor=None,
    _meta=meta(TRADES),
)  # fmt: skip

# ── fresh trades: one page of /trades with all three kinds ───────────────────
WALLET = "0x1f3a9c2b7d5e4f60718293a4b5c6d7e8f9a0b1c2"
trade_a = {
    "n": "104", "kind": "trade", "trade_id": None, "traded_at": "2026-12-28T11:52:03Z",
    "seen_at": "2026-12-28T11:57:40Z", "source": "polymarket", "market_id": "516710",
    "event_id": "23656", "price": 0.36, "quantity": 120.0, "cash_volume": 43.2,
    "taker_side": "yes", "taker_action": "buy", "status": "provisional",
    "taker": {"wallet": WALLET, "name": None},
}  # fmt: skip
trade_b = {
    "n": "105", "kind": "trade", "trade_id": "8812734", "traded_at": "2026-12-28T11:58:10Z",
    "seen_at": "2026-12-28T11:58:11Z", "source": "hyperliquid", "market_id": "@412",
    "event_id": "@412", "price": 0.71, "quantity": 15.0, "cash_volume": 10.65,
    "taker_side": "yes", "taker_action": None, "status": "provisional", "taker": None,
}  # fmt: skip
replace = {
    "n": "106", "kind": "replace", "source": "polymarket", "from": "2026-12-28T11:52:00Z",
    "to": "2026-12-28T11:53:00Z", "revision": 2,
    "trades": [
        {k: v for k, v in trade_a.items() if k not in ("n", "seen_at", "kind")}
        | {"quantity": 100.0, "cash_volume": 36.0},
        {k: v for k, v in trade_a.items() if k not in ("n", "seen_at", "kind")}
        | {"traded_at": "2026-12-28T11:52:40Z", "quantity": 20.0, "cash_volume": 7.2},
    ],
}  # fmt: skip
gap_open = {
    "n": "107", "kind": "gap", "gap_id": "polymarket-1766923000", "source": "polymarket",
    "from": "2026-12-28T11:56:00Z", "to": None, "state": "open",
    "reason": "Polymarket's list of trades did not answer.", "noted_at": "2026-12-28T11:59:00Z",
}  # fmt: skip
gap_filled = gap_open | {
    "n": "109",
    "to": "2026-12-28T12:01:00Z",
    "state": "filled",
    "noted_at": "2026-12-28T12:03:00Z",
}
trade_c = trade_a | {
    "n": "108", "traded_at": "2026-12-28T11:59:30Z", "seen_at": "2026-12-28T12:02:10Z",
    "price": 0.37, "quantity": 10.0, "cash_volume": 3.7,
}  # fmt: skip
live_meta = TradesMetaOut(
    as_of=t("2026-12-28T12:00:00"),
    canonical_url=f"{API}/trades?source=polymarket,hyperliquid&since=103",
    data_as_of=t("2026-12-28T12:00:00"),
    live={
        "polymarket": VenueNowOut(
            complete_until=t("2026-12-28T11:56:00"),
            complete_except=[gap_open],
            newest_trade=t("2026-12-28T11:52:03"),
            delay_half_seconds=310.0,
            collected=True,
            note="Polymarket's own list of trades can be up to 5 minutes old when it is read.",
        )
    },
)
fresh = TradesFeedOut(entries=[trade_a, trade_b, replace, gap_open], next="107", _meta=live_meta)
fresh_tail = TradesFeedOut(entries=[], next="107", _meta=live_meta)
expired_page = {
    "code": "cursor_expired",
    "message": "This cursor is older than the trades kept for fresh reading (about 72 hours), or "
    "not one of ours. Go on from `detail.cursor`; trades that arrived before "
    "`detail.snapshot_before` are in the daily files (/api/v1/history/index).",
    "detail": {"cursor": "90", "snapshot_before": "2026-12-25T12:00:00Z"},
}


# ── the stream, as the live service writes it ────────────────────────────────
def markets_event(markets: list[dict]) -> str:
    body = {"all_markets": not markets, "markets": markets}
    return f"event: markets\ndata: {json.dumps(body, separators=(',', ':'))}\n\n"


market_516710 = {
    "source": "polymarket", "market_id": "516710", "event_id": "23656",
    "title": "Will the Fed cut rates at its January 2027 meeting?",
    "url": "https://pdata.world/events/polymarket/23656", "close_at": "2027-01-27T19:00:00Z",
    "last_price": 0.36, "volume_24h": 81234.5, "open_interest": 402113.0,
    "figures_at": "2026-12-28T11:55:00Z",
}  # fmt: skip
reconnect = (
    'id: 106\nevent: reconnect\nretry: 1000\ndata: {"reason": "a stream lives about half an '
    'hour; come back now"}\n\n'
)
stream_1 = (
    markets_event([market_516710])
    + sse(trade_a).decode()
    + ": still here\nid: 105\n\n"
    + sse(replace).decode()
    + reconnect
)
stream_2 = markets_event([market_516710]) + sse(gap_open).decode() + sse(trade_c).decode()
stream_3 = sse(gap_filled).decode()
stream_expired = (
    'event: expired\ndata: {"cursor": "200", "snapshot_before": "2026-12-25T12:00:00Z"}\n\n'
)
stream_410 = {
    "error": "This cursor is older than the trades kept here, or not one of ours.",
    "cursor": "200",
    "snapshot_before": "2026-12-25T12:00:00Z",
    "hint": "Trades that arrived before `snapshot_before` are in the published files. Go on from "
    "`cursor`.",
}

# ── questions: two pages ─────────────────────────────────────────────────────
Q = "/questions"
q_items = [
    ListedQuestionOut(question_id="prop_fed_2027_01_cut", layer="strict",
                      title="Fed rate cut at the January 2027 meeting", category="Economics",
                      status="open", venues=[ListedVenueOut(source="polymarket", markets=1),
                                             ListedVenueOut(source="kalshi", markets=1)],
                      markets=2, volume_24hr_usd=412000.0, open_interest_usd=3810000.0),
    ListedQuestionOut(question_id="prop_nvda_q4_beat", layer="strict",
                      title="Nvidia beats revenue estimates for Q4 FY2027", category="Business",
                      status="open", venues=[ListedVenueOut(source="kalshi", markets=1),
                                             ListedVenueOut(source="polymarket", markets=1)],
                      markets=2, volume_24hr_usd=58200.0, open_interest_usd=230500.0,
                      tickers=["NVDA"]),
    ListedQuestionOut(question_id="prop_btc_150k_2026", layer="strict",
                      title="Bitcoin above $150,000 on 31 December 2026", category="Crypto",
                      status="open", venues=[ListedVenueOut(source="polymarket", markets=1),
                                             ListedVenueOut(source="kalshi", markets=1),
                                             ListedVenueOut(source="limitless", markets=1)],
                      markets=3, volume_24hr_usd=1290000.0, open_interest_usd=None),
]  # fmt: skip
questions_1 = QuestionListOut(layer="strict", items=q_items[:2], next_cursor="q.2",
                              _meta=meta(Q, resource=False))  # fmt: skip
questions_2 = QuestionListOut(layer="strict", items=q_items[2:], next_cursor=None,
                              _meta=meta(Q, resource=False))  # fmt: skip

# ── companies ────────────────────────────────────────────────────────────────
companies = CompaniesOut(
    items=[
        CompanySummaryOut(company_id="nvidia", name="NVIDIA Corporation", ticker="NVDA",
                          mic="XNAS", listed=True, open_markets=41, volume_24hr=1882000.0,
                          sources=["kalshi", "polymarket"]),
        CompanySummaryOut(company_id="tesla", name="Tesla, Inc.", ticker="TSLA", mic="XNAS",
                          listed=True, open_markets=63, volume_24hr=954000.0,
                          sources=["kalshi", "polymarket", "manifold"]),
        CompanySummaryOut(company_id="openai", name="OpenAI", ticker=None, mic=None,
                          listed=False, open_markets=88, volume_24hr=702000.0,
                          sources=["polymarket", "kalshi", "manifold"]),
    ],
    total=3,
    _meta=meta("/companies", resource=False),
)  # fmt: skip
nvda_market = CompanyMarketOut(
    source="kalshi", id="KXNVDAREV-27FEB-T68", event_id="KXNVDAREV-27FEB", active=True,
    closed=False, updated_at=t("2026-12-28T11:50:00"), fetched_at=t("2026-12-28T11:50:00"),
    question="Nvidia Q4 revenue above $68 billion?", probability=0.62,
    relationship_type="issuer", match_type="ticker", confidence=1.0, event_type="earnings",
)  # fmt: skip
company = CompanyOut(
    company_id="nvidia", name="NVIDIA Corporation", former_names=[], listed=True,
    listings=[ListingOut(ticker="NVDA", mic="XNAS", listed_from="1999-01-22")],
    open_markets=41, by_event_type={"earnings": 6, "price": 30, "product": 5},
    by_source={"kalshi": 22, "polymarket": 19}, markets=[nvda_market],
    _meta=meta("/companies/NVDA", resource=False),
)  # fmt: skip

# ── rewards, order book, who traded, who holds ───────────────────────────────
rewards = RewardsOut(
    items=[
        RewardOut(source="polymarket", level="market", market_id="516710", event_id="23656",
                  question="Will the Fed cut rates at its January 2027 meeting?",
                  program="liquidity", daily_amount_usd=250.0, max_spread=0.035, min_size=100.0,
                  observed_at=t("2026-12-28T11:00:00"),
                  pdata_url="https://pdata.world/events/polymarket/23656"),
    ],
    sources=[RewardSourceOut(source="polymarket", settings=5120,
                             checked_at=t("2026-12-28T11:00:00"), stale=False)],
    _meta=meta("/rewards", resource=False),
)  # fmt: skip
book = OrderBookOut(
    source="polymarket", market_id="516710", event_id="23656",
    question="Will the Fed cut rates at its January 2027 meeting?", outcome="Yes",
    other_outcome="No", live=True, read_at=t("2026-12-28T11:59:58"), age_seconds=2.0,
    best_bid=0.35, best_ask=0.36, spread=0.01,
    bids=[BookLevelOut(price=0.35, contracts=5200.0, usd=1820.0)],
    asks=[BookLevelOut(price=0.36, contracts=3100.0, usd=1116.0)],
    buy_yes=[BookCostOut(amount_usd=100.0, spent_usd=100.0, contracts=277.78,
                         average_price=0.36, worst_price=0.36, complete=True)],
    buy_no=[], _meta=meta("/markets/polymarket/516710/book"),
)  # fmt: skip
wallet = WalletOut(wallet=WALLET, short="0x1f3a…b1c2", name=None,
                   profile_url=f"https://polymarket.com/profile/{WALLET}")  # fmt: skip
maker = WalletOut(wallet="0x9b8a7c6d5e4f30211203f4e5d6c7b8a9f0e1d2c3", short="0x9b8a…d2c3",
                  name="made-up-name",
                  profile_url="https://polymarket.com/profile/0x9b8a7c6d5e4f30211203f4e5d6c7b8a9f0e1d2c3")  # fmt: skip
TX = "0x" + "ab" * 32
parties = MarketPartiesOut(
    source="polymarket", market_id="516710", event_id="23656", live=True, roles_known=True,
    read_at=t("2026-12-28T12:00:00"), covered_from=t("2026-12-28T11:00:00"),
    covered_to=t("2026-12-28T11:52:03"),
    transactions=[TransactionOut(
        transaction_hash=TX, transaction_url=f"https://polygonscan.com/tx/{TX}",
        traded_at=t("2026-12-28T11:52:03"), takers=1,
        parties=[PartyOut(wallet=wallet, role="taker", side="buy", outcome="Yes",
                          outcome_index=0, price=0.36, quantity=120.0, cash_volume=43.2),
                 PartyOut(wallet=maker, role="maker", met=WALLET, side="sell", outcome="Yes",
                          outcome_index=0, price=0.36, quantity=120.0, cash_volume=43.2)])],
    _meta=meta("/markets/polymarket/516710/trades/parties"),
)  # fmt: skip
holders = MarketHoldersOut(
    source="polymarket", market_id="516710", event_id="23656", live=True,
    read_at=t("2026-12-28T12:00:00"),
    outcomes=[OutcomeHoldersOut(outcome="Yes", outcome_index=0, token_id="7123",
                                holders=[HolderOut(wallet=maker, quantity=88000.0),
                                         HolderOut(wallet=wallet, quantity=12000.0)]),
              OutcomeHoldersOut(outcome="No", outcome_index=1, token_id="7124",
                                holders=[HolderOut(wallet=wallet, quantity=5000.0)])],
    _meta=meta("/markets/polymarket/516710/holders"),
)  # fmt: skip
wallet_page = WalletPageOut(source="polymarket", wallet=wallet, profile_found=True,
                            _meta=meta(f"/wallets/polymarket/{WALLET}"))  # fmt: skip

# ── history files: the public index.json, and two small files ────────────────
BODIES = {
    "trades/source=polymarket/month=2026-12/day-26-part-0-r1.parquet": b"PAR1 made bytes 26 PAR1",
    "trades/source=polymarket/month=2026-12/day-27-part-0-p1.parquet": b"PAR1 made bytes 27 PAR1",
    "candles_hourly/source=polymarket/year=2026/month-12-part-0-r1.parquet": b"PAR1 candles PAR1",
}


def entry(path: str, dataset: str, grain: str, period: str, first: str, last: str,
          provisional: bool = False) -> FileEntry:  # fmt: skip
    body = BODIES[path]
    return FileEntry(
        path=path, dataset=dataset, source="polymarket", grain=grain, period=period, part=0,
        revision=0 if provisional else 1, origin=("polymarket-data-api",),
        days=((date.fromisoformat(first[:10]), date.fromisoformat(last[:10]),
               ("polymarket-data-api",)),),
        rows=3, bytes=len(body), sha256=hashlib.sha256(body).hexdigest(),
        first_time=first, last_time=last, min_market_id="100", max_market_id="999999",
        provisional=provisional, status="pass" if not provisional else "unchecked",
    )  # fmt: skip


index = Index(
    index_version=12,
    schema_version="1.0",
    generated_at=t("2026-12-28T06:00:00"),
    base_url="https://data.pdata.world/v1/",
    documents={"dictionary": "dictionary-v3.json", "readme": "README-v3.md"},
    lookup={},
    coverage={
        "trades": {
            "polymarket": Coverage(
                t("2026-12-27T00:00:00"),
                (Gap(t("2026-12-20T03:00:00"), t("2026-12-20T05:00:00"), "made example gap"),),
            )
        },
    },  # fmt: skip
    files=(
        entry(
            "trades/source=polymarket/month=2026-12/day-26-part-0-r1.parquet",
            "trades",
            "day",
            "2026-12-26",
            "2026-12-26T00:00:01+00:00",
            "2026-12-26T23:59:58+00:00",
        ),
        entry(
            "trades/source=polymarket/month=2026-12/day-27-part-0-p1.parquet",
            "trades",
            "day",
            "2026-12-27",
            "2026-12-27T00:00:03+00:00",
            "2026-12-27T23:59:59+00:00",
            provisional=True,
        ),
        entry(
            "candles_hourly/source=polymarket/year=2026/month-12-part-0-r1.parquet",
            "candles_hourly",
            "month",
            "2026-12",
            "2026-12-01T00:00:00+00:00",
            "2026-12-27T23:00:00+00:00",
        ),
    ),  # fmt: skip
)

out = {
    "_made": MADE,
    "candles": [dump(candles_1), dump(candles_2)],
    "market_trades": [dump(trades_1), dump(trades_2)],
    "fresh_trades": dump(fresh),
    "fresh_trades_tail": dump(fresh_tail),
    "fresh_trades_expired": expired_page,
    "stream": [stream_1, stream_2, stream_3],
    "stream_expired_event": stream_expired,
    "stream_410": stream_410,
    "questions": [dump(questions_1), dump(questions_2)],
    "companies": dump(companies),
    "company": dump(company),
    "rewards": dump(rewards),
    "order_book": dump(book),
    "trade_parties": dump(parties),
    "holders": dump(holders),
    "wallet": dump(wallet_page),
    "history_index": _as_json(index),
    "history_bodies": {path: body.decode() for path, body in BODIES.items()},
}
json.dump(out, sys.stdout, indent=1, sort_keys=False)
sys.stdout.write("\n")
