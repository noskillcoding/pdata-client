"""The client's errors."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class PdataError(Exception):
    """An error answer from the API.

    ``code`` is the API's machine-readable code (``not_found``,
    ``unknown_param``, ``invalid_source``, ...) and ``message`` its
    explanation. An ``unknown_param`` message lists every allowed parameter.
    ``detail`` holds the API's ``detail`` object when it sent one (for example
    ``cursor`` of an expired cursor).
    """

    def __init__(
        self, status: int, code: str, message: str, detail: Mapping[str, Any] | None = None
    ) -> None:
        super().__init__(f"{status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message
        self.detail: dict[str, Any] = dict(detail or {})


class CursorExpired(PdataError):
    """The cursor is older than the 72 hours of fresh trades the server keeps.

    Trades that arrived before ``snapshot_before`` are in the history files
    (``Client.history("trades", ...)``). Go on with ``since=cursor``; what lies between your
    old cursor and ``snapshot_before`` comes only from the files.
    """

    def __init__(self, cursor: str | None, snapshot_before: str | None) -> None:
        super().__init__(
            410,
            "cursor_expired",
            "The cursor has expired: the server keeps about 72 hours of fresh trades. "
            f"Trades that arrived before {snapshot_before} are in the history files. "
            f"Go on with since={cursor!r}.",
            {"cursor": cursor, "snapshot_before": snapshot_before},
        )
        self.cursor = cursor
        self.snapshot_before = snapshot_before
