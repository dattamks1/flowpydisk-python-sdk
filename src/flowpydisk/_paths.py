"""Path helpers the data clients share."""

from __future__ import annotations

from urllib.parse import quote


def seg(value: str) -> str:
    """One path segment, fully quoted (an external_id may hold ``/``).

    An empty one, ``.`` and ``..`` are refused: no quoting keeps them in their place, so the call would go to another
    address than the one meant."""
    text = str(value)
    if text in ("", ".", ".."):
        raise ValueError(f"{text!r} can't be used as an id or a name in a request.")
    return quote(text, safe="")
