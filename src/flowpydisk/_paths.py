"""Path helpers the data clients share."""

from __future__ import annotations

from urllib.parse import quote


def seg(value: str) -> str:
    """One path segment, fully quoted (an external_id may hold ``/``)."""
    return quote(str(value), safe="")
