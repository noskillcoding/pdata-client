"""Answers as pandas data frames, with what is missing kept beside the rows.

pandas is optional: ``pip install pandas``. Nothing else in the client needs it.
"""

from __future__ import annotations

import warnings
from collections.abc import Mapping, Sequence
from typing import Any

from .live import TradeList

#: Fields of an answer that say how complete its rows are; they go to ``frame.attrs``.
KEPT = (
    "source",
    "market_id",
    "event_id",
    "question",
    "priced_outcome",
    "interval",
    "complete_until",
    "provisional_from",
    "gaps",
    "note",
    "next_cursor",
    "stopped_early",
    "open_gaps",
    "cursor",
)


class IncompleteWarning(UserWarning):
    """The rows of a frame are not the whole span: there are gaps, a note or a limit."""


def to_frame(answer: Mapping[str, Any] | Sequence[Mapping[str, Any]]) -> Any:
    """A pandas DataFrame of an answer's rows.

    - ``candles`` and ``trades``: one row per item. ``attrs`` keeps ``gaps``,
      ``note``, ``complete_until`` (and the market), and an ``IncompleteWarning``
      says when the rows are not the whole span.
    - a page of ``fresh_trades``, or a ``TradeList``: the trades with every
      correction applied; ``attrs["open_gaps"]`` and ``attrs["cursor"]``.
    - a list of dicts: one row each.

    Nested ``taker`` becomes ``taker_wallet`` and ``taker_name``. Times stay text
    in ISO 8601 UTC: ``pandas.to_datetime(frame["t"])`` turns them into times.
    pandas does not carry ``attrs`` through every operation: read them first.
    """
    try:
        import pandas
    except ImportError:
        raise ImportError(
            "to_frame needs pandas: pip install pandas. Without it, the answer's `items` "
            "are a plain list of dicts."
        ) from None
    meta: dict[str, Any] = {}
    if isinstance(answer, TradeList):
        rows: Sequence[Mapping[str, Any]] = answer.trades
        meta = {"open_gaps": answer.open_gaps, "cursor": answer.cursor}
    elif isinstance(answer, Mapping) and "entries" in answer:
        folded = TradeList(answer["entries"])
        rows = folded.trades
        meta = {"open_gaps": folded.open_gaps, "cursor": folded.cursor}
    elif isinstance(answer, Mapping):
        rows = answer.get("items") or []
        meta = {key: answer[key] for key in KEPT if key in answer}
    else:
        rows = answer
    frame = pandas.DataFrame([_flat(row) for row in rows])
    frame.attrs.update(meta)
    said = _missing(meta)
    if said:
        warnings.warn(said, IncompleteWarning, stacklevel=2)
    return frame


def _flat(row: Mapping[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in row.items() if k != "taker"}
    if "taker" in row:
        taker = row.get("taker") or {}
        out["taker_wallet"] = taker.get("wallet")
        out["taker_name"] = taker.get("name")
    return out


def _missing(meta: Mapping[str, Any]) -> str:
    said = []
    gaps = meta.get("gaps") or meta.get("open_gaps") or []
    if gaps:
        said.append(
            f"{len(gaps)} gap(s) in the span: rows inside them are missing, not without "
            "trading. See frame.attrs['gaps' or 'open_gaps']."
        )
    if meta.get("stopped_early"):
        said.append(
            "Stopped at max_items: there are more rows; pass next_cursor as cursor for them."
        )
    if meta.get("note"):
        said.append(f"Note: {meta['note']}")
    return " ".join(said)
