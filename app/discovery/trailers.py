"""Official TMDB trailer lookup with in-memory caching for CINEMY.

Uses TMDB's official /3/{movie|tv}/{tmdb_id}/videos endpoint and returns ONLY
validated official YouTube trailers/teasers. Never fabricates trailer URLs or
scrapes unauthorized video sources.
"""
from __future__ import annotations

import os
import re
import sqlite3
import threading
import time
from typing import Any, Optional

import requests

from ..adapters.embed_helper import (
    TMDB_API_KEY as DEFAULT_TMDB_API_KEY,
    resolve_verified_tmdb_id,
)
from .smart_search import clean_display_title


def _rc():
    from ..api import routes_catalog
    return routes_catalog


TRAILER_HIT_TTL = 86400.0
TRAILER_MISS_TTL = 600.0
TRAILER_CACHE_MAX = 512
YOUTUBE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{6,20}$")

_trailer_cache: dict[int, tuple[float, dict[str, Any]]] = {}
_trailer_cache_lock = threading.Lock()


def invalidate_trailer_cache() -> None:
    with _trailer_cache_lock:
        _trailer_cache.clear()


_SEASON_TAIL_RE = re.compile(r"\b(?:season\s*\d{1,2}|s\d{1,2}\s*ep?\d*)\b", re.I)


def _empty_trailer(movie_id: int) -> dict[str, Any]:
    return {
        "movie_id": int(movie_id),
        "available": False,
        "site": None,
        "key": None,
        "name": None,
        "url": None,
        "embed_url": None,
    }


def _resolve_tmdb_id_for_row(data: dict[str, Any]) -> int:
    """Use stored tmdb_id when available, else verify via TMDB search with title + year + type."""
    raw_tmdb = data.get("tmdb_id")
    if raw_tmdb:
        try:
            val = int(raw_tmdb)
            if val > 0:
                return val
        except (TypeError, ValueError):
            pass

    raw_title = str(data.get("title") or "").strip()
    if not raw_title:
        return 0
    cleaned = clean_display_title(raw_title)
    cleaned = _SEASON_TAIL_RE.sub("", cleaned).strip(" -–:|")
    if not cleaned:
        return 0

    year_val: Optional[int] = None
    raw_year = str(data.get("year") or "").strip()
    if len(raw_year) >= 4 and raw_year[:4].isdigit():
        year_val = int(raw_year[:4])

    try:
        resolved = resolve_verified_tmdb_id(
            title=cleaned,
            year=year_val,
            is_series=bool(data.get("is_series")),
            imdb_id=str(data.get("imdb") or "").strip() or None,
        )
        return int(resolved) if resolved and int(resolved) > 0 else 0
    except Exception:
        return 0


def select_official_youtube_trailer(videos: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """Pick the best official YouTube trailer (or teaser fallback) with a safe key."""
    candidates: list[tuple[tuple[int, int, int, int], dict[str, Any]]] = []
    for v in videos or []:
        if not isinstance(v, dict):
            continue
        site = str(v.get("site") or "").strip().lower()
        key = str(v.get("key") or "").strip()
        vtype = str(v.get("type") or "").strip().lower()
        if site != "youtube" or not YOUTUBE_KEY_RE.match(key):
            continue
        if vtype not in ("trailer", "teaser"):
            continue
        official_rank = 0 if v.get("official") is True else 1
        type_rank = 0 if vtype == "trailer" else 1
        size = int(v.get("size") or 0) if str(v.get("size") or "").isdigit() else 0
        lang_rank = 0 if str(v.get("iso_639_1") or "").lower() == "en" else 1
        candidates.append(((official_rank, type_rank, lang_rank, -size), v))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]


def _get_tmdb_api_key() -> str:
    return (os.getenv("TMDB_API_KEY") or DEFAULT_TMDB_API_KEY or "").strip()


def _fetch_tmdb_videos(tmdb_id: int, is_series: bool, api_key: str) -> list[dict[str, Any]]:
    media_type = "tv" if is_series else "movie"
    resp = requests.get(
        f"https://api.themoviedb.org/3/{media_type}/{int(tmdb_id)}/videos",
        params={"api_key": api_key},
        timeout=3.0,
    )
    if resp.status_code != 200:
        return []
    payload = resp.json() or {}
    results = payload.get("results")
    return results if isinstance(results, list) else []


def get_official_trailer(movie_id: int) -> Optional[dict[str, Any]]:
    """Return official YouTube trailer payload for `movie_id`, or None if movie doesn't exist."""
    now = time.monotonic()
    with _trailer_cache_lock:
        hit = _trailer_cache.get(int(movie_id))
        if hit and now < hit[0]:
            return hit[1]

    rc = _rc()
    with rc.get_db_connection() as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT id, title, year, imdb, is_series, tmdb_id FROM movies WHERE id = ? LIMIT 1",
            (int(movie_id),),
        ).fetchone()
    if row is None:
        return None

    data = dict(row)
    result = _empty_trailer(movie_id)
    ttl = TRAILER_MISS_TTL

    is_series = bool(data.get("is_series"))
    api_key = _get_tmdb_api_key()
    tmdb_id = _resolve_tmdb_id_for_row(data) if api_key else 0

    if tmdb_id > 0 and api_key:
        try:
            videos = _fetch_tmdb_videos(tmdb_id, is_series, api_key)
            picked = select_official_youtube_trailer(videos)
            if picked:
                key = str(picked["key"]).strip()
                result = {
                    "movie_id": int(movie_id),
                    "available": True,
                    "site": "YouTube",
                    "key": key,
                    "name": str(picked.get("name") or "Official Trailer").strip(),
                    "url": f"https://www.youtube.com/watch?v={key}",
                    "embed_url": f"https://www.youtube-nocookie.com/embed/{key}?autoplay=1&rel=0&modestbranding=1&playsinline=1&enablejsapi=1",
                }
                ttl = TRAILER_HIT_TTL
        except Exception:
            ttl = TRAILER_MISS_TTL

    with _trailer_cache_lock:
        if len(_trailer_cache) >= TRAILER_CACHE_MAX:
            oldest = min(_trailer_cache, key=lambda k: _trailer_cache[k][0])
            _trailer_cache.pop(oldest, None)
        _trailer_cache[int(movie_id)] = (now + ttl, result)
    return result
