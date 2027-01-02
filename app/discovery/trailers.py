"""Official TMDB trailer lookup with dual-host failover and in-memory caching for CINEMY.

Uses TMDB's official /3/{movie|tv}/{tmdb_id}/videos endpoint and returns ONLY
validated YouTube trailers/teasers. Never fabricates trailer URLs or scrapes
unauthorized video sources.
"""
from __future__ import annotations

import os
import re
import sqlite3
import threading
import time
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

from ..adapters.embed_helper import (
    TMDB_API_KEY as DEFAULT_TMDB_API_KEY,
    resolve_verified_tmdb_id,
)
from .smart_search import clean_display_title


def _rc():
    from ..api import routes_catalog
    return routes_catalog


TRAILER_HIT_TTL = 86400.0       # 24 hours for valid trailer hits
TRAILER_EMPTY_TTL = 3600.0      # 1 hour for genuine empty TMDB responses (HTTP 200)
TRAILER_MISS_TTL = TRAILER_EMPTY_TTL  # backward-compatible alias
TRAILER_CACHE_MAX = 512
TMDB_TRAILER_CACHE_MAX = 512
TMDB_API_HOSTS = ("https://api.tmdb.org", "https://api.themoviedb.org")
TMDB_REQUEST_TIMEOUT = httpx.Timeout(connect=3.0, read=4.0, write=3.0, pool=3.0)
YOUTUBE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{6,20}$")

_trailer_cache: dict[int, tuple[float, dict[str, Any]]] = {}
_tmdb_trailer_cache: dict[tuple[int, bool], tuple[float, dict[str, Any]]] = {}
_trailer_cache_lock = threading.Lock()


def invalidate_trailer_cache() -> None:
    with _trailer_cache_lock:
        _trailer_cache.clear()
        _tmdb_trailer_cache.clear()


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


def _parse_published_timestamp(raw: Any) -> float:
    """Safely parse TMDB ISO-8601 published_at string to epoch seconds (0.0 on missing/invalid)."""
    text = str(raw or "").strip()
    if not text:
        return 0.0
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except (ValueError, TypeError, OverflowError):
        return 0.0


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
    """Pick the best YouTube trailer/teaser with a safe key.

    Priority tiers:
      0. Official YouTube Trailer
      1. Other YouTube Trailer
      2. Official YouTube Teaser
      3. Other YouTube Teaser

    Within each tier:
      - Prefer English ('en'), then Hindi ('hi'), then other/untagged languages.
      - Sort by published_at descending (newest first).
      - Tie-break by video size descending.
    """
    candidates: list[tuple[tuple[int, int, float, int], dict[str, Any]]] = []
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

        is_official = v.get("official") is True
        if vtype == "trailer":
            tier_rank = 0 if is_official else 1
        else:
            tier_rank = 2 if is_official else 3

        lang = str(v.get("iso_639_1") or "").strip().lower()
        if lang == "en":
            lang_rank = 0
        elif lang == "hi":
            lang_rank = 1
        else:
            lang_rank = 2

        published_ts = _parse_published_timestamp(v.get("published_at"))
        size = int(v.get("size") or 0) if str(v.get("size") or "").isdigit() else 0
        candidates.append(((tier_rank, lang_rank, -published_ts, -size), v))

    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]


def _get_tmdb_api_key() -> str:
    return (os.getenv("TMDB_API_KEY") or DEFAULT_TMDB_API_KEY or "").strip()


def _fetch_tmdb_videos_with_status(
    tmdb_id: int,
    is_series: bool,
    api_key: str,
) -> tuple[list[dict[str, Any]], bool]:
    """Fetch TMDB videos with dual-host failover.

    Returns (videos, ok):
      - ok=True: genuine HTTP 200 JSON response (empty list means TMDB truly has no videos).
      - ok=False: transient failure (timeout, connection error, 429, 5xx, non-200, malformed JSON).
    """
    media_type = "tv" if is_series else "movie"
    path = f"/3/{media_type}/{int(tmdb_id)}/videos"
    params = {"api_key": api_key}

    for host in TMDB_API_HOSTS:
        try:
            resp = httpx.get(
                f"{host}{path}",
                params=params,
                timeout=TMDB_REQUEST_TIMEOUT,
            )
            if resp.status_code != 200:
                continue
            payload = resp.json()
            if not isinstance(payload, dict):
                continue
            results = payload.get("results")
            if not isinstance(results, list):
                continue
            return results, True
        except Exception:
            continue

    return [], False


def _fetch_tmdb_videos(tmdb_id: int, is_series: bool, api_key: str) -> list[dict[str, Any]]:
    """Backward-compatible helper returning only the video list."""
    videos, _ = _fetch_tmdb_videos_with_status(tmdb_id, is_series, api_key)
    return videos


def _store_cache_entry(
    cache: dict[Any, tuple[float, dict[str, Any]]],
    key: Any,
    expires_at: float,
    value: dict[str, Any],
    max_size: int,
) -> None:
    if len(cache) >= max_size:
        oldest = min(cache, key=lambda k: cache[k][0])
        cache.pop(oldest, None)
    cache[key] = (expires_at, value)


def get_official_trailer(movie_id: int) -> Optional[dict[str, Any]]:
    """Return YouTube trailer payload for `movie_id`, or None if movie doesn't exist."""
    mid = int(movie_id)
    now = time.monotonic()
    with _trailer_cache_lock:
        hit = _trailer_cache.get(mid)
        if hit and now < hit[0]:
            return hit[1]

    rc = _rc()
    with rc.get_db_connection() as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT id, title, year, imdb, is_series, tmdb_id FROM movies WHERE id = ? LIMIT 1",
            (mid,),
        ).fetchone()
    if row is None:
        return None

    data = dict(row)
    result = _empty_trailer(mid)
    should_cache = False
    ttl = 0.0

    is_series = bool(data.get("is_series"))
    api_key = _get_tmdb_api_key()
    tmdb_id = _resolve_tmdb_id_for_row(data) if api_key else 0

    if tmdb_id <= 0 or not api_key:
        # No verified TMDB ID available -> cache empty result briefly to avoid repeated searches
        should_cache = True
        ttl = TRAILER_EMPTY_TTL
    else:
        tmdb_key = (tmdb_id, is_series)
        cached_tmdb: Optional[dict[str, Any]] = None
        with _trailer_cache_lock:
            t_hit = _tmdb_trailer_cache.get(tmdb_key)
            if t_hit and now < t_hit[0]:
                cached_tmdb = t_hit[1]

        if cached_tmdb is not None:
            result = {**cached_tmdb, "movie_id": mid}
            should_cache = True
            ttl = TRAILER_HIT_TTL if result.get("available") else TRAILER_EMPTY_TTL
        else:
            videos, ok = _fetch_tmdb_videos_with_status(tmdb_id, is_series, api_key)
            if ok:
                picked = select_official_youtube_trailer(videos)
                if picked:
                    key = str(picked["key"]).strip()
                    result = {
                        "movie_id": mid,
                        "available": True,
                        "site": "YouTube",
                        "key": key,
                        "name": str(picked.get("name") or "Official Trailer").strip(),
                        "url": f"https://www.youtube.com/watch?v={key}",
                        "embed_url": f"https://www.youtube-nocookie.com/embed/{key}?autoplay=1&rel=0&modestbranding=1&playsinline=1&enablejsapi=1",
                    }
                    ttl = TRAILER_HIT_TTL
                else:
                    ttl = TRAILER_EMPTY_TTL
                should_cache = True
                with _trailer_cache_lock:
                    _store_cache_entry(
                        _tmdb_trailer_cache,
                        tmdb_key,
                        time.monotonic() + ttl,
                        dict(result),
                        TMDB_TRAILER_CACHE_MAX,
                    )
            else:
                # Transient network/API error: do NOT cache as a genuine missing trailer!
                should_cache = False

    if should_cache:
        with _trailer_cache_lock:
            _store_cache_entry(
                _trailer_cache,
                mid,
                time.monotonic() + ttl,
                result,
                TRAILER_CACHE_MAX,
            )
    return result
