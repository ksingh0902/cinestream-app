from __future__ import annotations

from .base import SourceAdapter
from .ask4movie import adapter as ask4movie
from .dooflix import adapter as dooflix
from .flixmovie import adapter as flixmovie
from .movies7 import adapter as movies7
from .moviesdrive import adapter as moviesdrive
from .prmovies import adapter as prmovies
from .yomovies import adapter as yomovies          # EXISTING — wrap only

ADAPTERS: dict[str, SourceAdapter] = {a.key: a for a in (yomovies, moviesdrive, prmovies, ask4movie, dooflix, movies7, flixmovie)}


def get(key: str) -> SourceAdapter | None:
    return ADAPTERS.get(key)


def health() -> dict:
    out = {}
    for key, ad in ADAPTERS.items():
        try:
            out[key] = {"label": ad.label, "kind": ad.player_kind, **ad.health()}
        except Exception as exc:                                  # noqa: BLE001
            out[key] = {"label": ad.label, "kind": ad.player_kind,
                        "ok": False, "detail": str(exc)[:200], "items": 0}
    return out
