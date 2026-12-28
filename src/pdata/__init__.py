"""A small Python client for pdata.world, the prediction-market data API.

pdata.world collects prices, volumes and results from 14 venues and serves
them through one read-only API. No key, no signup.
The data is published under CC BY 4.0: use it, and credit pdata.world.

    >>> from pdata import Client
    >>> pd = Client()
    >>> page = pd.markets(source="kalshi", sort="-volume_24hr", page_size=5)
    >>> [m["question"] for m in page["items"]]
    >>> bars = pd.candles("polymarket", "516710", "1h", fill=True)  # prices by hour
    >>> for entry in pd.stream(source="polymarket", max_items=10):  # trades as they come
    ...     print(explain(entry))

Standard library only (urllib + json + gzip), Python 3.9+.
"""

from __future__ import annotations

from ._version import __version__
from .client import (
    API_BASE,
    BULK_BASE,
    HISTORY_BASE,
    HISTORY_DATASETS,
    USER_AGENT,
    VENUES,
    Client,
    PdataError,
)
from .errors import CursorExpired
from .frames import IncompleteWarning, to_frame
from .live import TradeList, TradeStream, explain

__all__ = [
    "API_BASE",
    "BULK_BASE",
    "HISTORY_BASE",
    "HISTORY_DATASETS",
    "USER_AGENT",
    "VENUES",
    "Client",
    "CursorExpired",
    "IncompleteWarning",
    "PdataError",
    "TradeList",
    "TradeStream",
    "__version__",
    "explain",
    "to_frame",
]
