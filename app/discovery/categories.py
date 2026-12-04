"""Dedicated Korean and Animation Discovery Engines for CINEMY.

Provides deterministic, read-only, paginated discovery feeds for:
  - Korean (`/api/discovery/korean`)
  - Animation (`/api/discovery/animation`)

Reuses shared eligibility, time-decay, deterministic rotation, and snapshot caching
primitives from `ranking.py` without touching Trending, Evergreen, or Hero logic.
"""
from __future__ import annotations

import os
import re
import time
from typing import Any, Optional

from .ranking import (
    RankingSnapshotCache,
    deterministic_unit,
    is_discovery_eligible,
    parse_rating,
    parse_year,
    recency_decay_weight,
)
from .trending import get_trending_day_key


def _rc():
    from ..api import routes_catalog
    return routes_catalog


DEFAULT_CATEGORY_LIMIT = 30
MAX_CATEGORY_LIMIT = 60
CATEGORY_REFRESH_INTERVAL = max(
    60, int(os.getenv("CATEGORY_REFRESH_INTERVAL", str(86400)))
)  # Default: 24h daily snapshot
CATEGORY_ROTATION_AMPLITUDE = 3.0
CATEGORY_MAX_CONSECUTIVE_TYPE = 2
CATEGORY_MAX_DIVERSITY_GAP = 8.0

_category_snapshot_cache = RankingSnapshotCache(
    max_entries=16,
    ttl_seconds=float(CATEGORY_REFRESH_INTERVAL),
)


def invalidate_category_cache() -> None:
    _category_snapshot_cache.clear()


def _parse_tokens(raw: Any) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(x).strip().lower() for x in raw if str(x).strip()]
    s = str(raw).strip().lower()
    if not s or s == "[]":
        return []
    return [tok.strip(" []\"'") for tok in re.split(r"[,|]+", s) if tok.strip(" []\"'")]


# ---------------------------------------------------------------------------
# Conservative Metadata-First Classification
# ---------------------------------------------------------------------------

_KOREAN_COUNTRIES = {"south korea", "korea", "republic of korea", "kr"}
_KOREAN_LANGUAGES = {"korean", "ko", "kor"}
_KOREAN_GENRES = {"korean", "k-drama", "kdrama", "korean drama", "k-movie", "kmovie"}

_ANIMATION_GENRES = {"animation", "animated", "anime", "cartoon", "cgi animation", "stop motion"}
_JAPAN_COUNTRIES = {"japan", "jp"}
_JAPAN_LANGUAGES = {"japanese", "ja", "jpn"}
_INDIAN_COUNTRIES = {"india", "in"}
_INDIAN_GENRES = {"bollywood", "indian"}
_WESTERN_COUNTRIES = {
    "united states",
    "usa",
    "us",
    "united kingdom",
    "uk",
    "canada",
    "france",
    "germany",
    "australia",
    "ireland",
    "spain",
    "belgium",
    "denmark",
    "sweden",
    "italy",
    "new zealand",
}


def is_korean_candidate(row: dict[str, Any]) -> bool:
    """
    Conservative Korean production classifier using trustworthy catalogue metadata:
      1. Original language / language_code (`korean`, `ko`, `kor`).
      2. Production country (`South Korea`, `Korea`, `Republic of Korea`).
      3. Explicit genre tag (`Korean`, `K-Drama`, `KDrama`, `Korean Drama`).
    Never classifies a title as Korean merely because it has Hindi/English dubbing
    or mentions Korea casually in a synopsis or cast list.
    """
    lang = str(row.get("language") or "").strip().lower()
    lang_code = str(row.get("language_code") or "").strip().lower()
    if lang in _KOREAN_LANGUAGES or lang_code in _KOREAN_LANGUAGES:
        return True

    for c in _parse_tokens(row.get("country")):
        if c in _KOREAN_COUNTRIES or "south korea" in c:
            return True

    for g in _parse_tokens(row.get("genres")):
        if g in _KOREAN_GENRES:
            return True

    return False


def is_animation_candidate(row: dict[str, Any]) -> bool:
    """
    Conservative Animation classifier using genre and media_type metadata only.
    Covers animated movies, animated series, anime, Western animation, and Indian animation.
    Never classifies live-action titles based on title/synopsis keywords.
    """
    for g in _parse_tokens(row.get("genres")):
        if g in _ANIMATION_GENRES:
            return True
    media_type = str(row.get("media_type") or "").strip().lower()
    if media_type in _ANIMATION_GENRES:
        return True
    return False


def classify_animation_subcategory(row: dict[str, Any]) -> str:
    """Classify an animated title into `anime`, `indian`, `western`, or `other` from metadata."""
    genres = set(_parse_tokens(row.get("genres")))
    countries = set(_parse_tokens(row.get("country")))
    lang = str(row.get("language") or "").strip().lower()
    lang_code = str(row.get("language_code") or "").strip().lower()

    if "anime" in genres or (countries & _JAPAN_COUNTRIES) or lang in _JAPAN_LANGUAGES or lang_code in _JAPAN_LANGUAGES:
        return "anime"
    if (countries & _INDIAN_COUNTRIES) or (genres & _INDIAN_GENRES):
        return "indian"
    if (countries & _WESTERN_COUNTRIES) or "hollywood" in genres:
        return "western"
    return "other"


# ---------------------------------------------------------------------------
# Dedicated Scoring & Soft Diversity Ordering
# ---------------------------------------------------------------------------

def _quality_score(row: dict[str, Any]) -> float:
    q = f"{row.get('best_quality') or ''} {row.get('quality') or ''}".lower()
    if any(k in q for k in ("cam", "hdcam", "hdts", "telesync", "screener")):
        return -6.0
    if "4k" in q or "2160" in q:
        return 8.0
    if any(k in q for k in ("1080", "bluray", "web-dl", "webdl", "fhd")):
        return 6.0
    if any(k in q for k in ("720", "hd", "hindi", "dual")):
        return 3.5
    return 1.5


def _metadata_score(row: dict[str, Any]) -> float:
    pts = 0.0
    synopsis = str(row.get("synopsis") or "").strip()
    if len(synopsis) >= 60:
        pts += 3.0
    elif len(synopsis) >= 20:
        pts += 1.5
    if len(_parse_tokens(row.get("actors"))) >= 2:
        pts += 2.0
    if len(_parse_tokens(row.get("genres"))) >= 1:
        pts += 1.5
    if row.get("tmdb_id"):
        pts += 2.0
    poster = str(row.get("poster") or row.get("poster_url") or "").lower()
    if "image.tmdb.org" in poster or "m.media-amazon.com" in poster:
        pts += 1.5
    return round(pts, 4)


def _score_category_candidate(
    row: dict[str, Any],
    *,
    now_ts: int,
    source_prio: int,
) -> float:
    """
    Dedicated deterministic ranking for Korean & Animation discovery rows:
      - 1-vote-capped rating quality:  0..28 pts (ratings > 9.5 capped at 20 pts)
      - Print quality & source:       -6..11 pts
      - Metadata completeness:         0..10 pts
      - Recent addition freshness:     0..9 pts (half-life 10d, within 45d)
      - Recent quality upgrade:        0..8 pts (half-life 14d, within 60d)
      - Release recency nudge:         0..4 pts
    """
    rating = parse_rating(row)
    if rating > 9.5:
        rating_pts = 20.0
    elif rating >= 4.5:
        rating_pts = round(((rating - 4.0) / 5.5) * 28.0, 4)
    else:
        rating_pts = 0.0

    qual_pts = _quality_score(row)
    src_pts = max(0.0, 3.0 - source_prio * 0.6)
    meta_pts = _metadata_score(row)

    added_at = row.get("first_added_at") or row.get("updated_at")
    fresh_pts = 0.0
    if added_at and qual_pts > 0.0:
        age_days = max(0.0, (now_ts - int(added_at)) / 86400.0)
        if age_days <= 45.0:
            fresh_pts = round(9.0 * recency_decay_weight(age_days, half_life_days=10.0), 4)

    upg_at = row.get("last_quality_upgrade_at")
    upg_pts = 0.0
    if upg_at and qual_pts > 0.0:
        upg_age = max(0.0, (now_ts - int(upg_at)) / 86400.0)
        if upg_age <= 60.0:
            upg_pts = round(8.0 * recency_decay_weight(upg_age, half_life_days=14.0), 4)

    year = parse_year(row)
    year_pts = 4.0 if year >= 2025 else (2.5 if year >= 2022 else (1.0 if year >= 2018 else 0.0))

    return round(rating_pts + qual_pts + src_pts + meta_pts + fresh_pts + upg_pts + year_pts, 4)


def _apply_soft_type_diversity(
    entries: list[dict[str, Any]],
    *,
    max_consecutive: int = CATEGORY_MAX_CONSECUTIVE_TYPE,
    max_score_gap: float = CATEGORY_MAX_DIVERSITY_GAP,
) -> list[dict[str, Any]]:
    """
    Prevent either Movies or Series from dominating consecutively when strong
    opposite-type alternatives exist within `max_score_gap` points.
    """
    remaining = list(entries)
    result: list[dict[str, Any]] = []
    last_is_series: Optional[bool] = None
    run_len = 0

    while remaining:
        top = remaining[0]
        top_is_series = bool(top["row"].get("is_series"))
        pick_idx = 0
        if last_is_series is not None and top_is_series == last_is_series and run_len >= max_consecutive:
            top_score = top["score"]
            for idx in range(1, len(remaining)):
                cand = remaining[idx]
                if bool(cand["row"].get("is_series")) != last_is_series:
                    if (top_score - cand["score"]) <= max_score_gap:
                        pick_idx = idx
                    break
        chosen = remaining.pop(pick_idx)
        chosen_is_series = bool(chosen["row"].get("is_series"))
        if chosen_is_series == last_is_series:
            run_len += 1
        else:
            last_is_series = chosen_is_series
            run_len = 1
        result.append(chosen)
    return result


# ---------------------------------------------------------------------------
# Unified Pool Builder & Paginated Accessors
# ---------------------------------------------------------------------------

def _build_ranked_category_pool(
    category: str,
    *,
    day_key: str,
    now_ts: Optional[int] = None,
) -> list[dict[str, Any]]:
    """
    Build and cache the full deduplicated, eligible, ranked pool for `korean` or `animation`.
    Read-only against SQLite; one single bounded query per category per day.
    """
    cache_key = ("category_pool", category, day_key)
    if now_ts is None:
        cached = _category_snapshot_cache.get(cache_key)
        if cached is not None:
            return cached

    effective_now = int(now_ts if now_ts is not None else time.time())
    rc = _rc()

    if category == "korean":
        where_cat = (
            "(LOWER(COALESCE(country, '')) LIKE '%korea%' "
            "OR LOWER(COALESCE(language, '')) LIKE '%korean%' "
            "OR LOWER(COALESCE(language_code, '')) = 'ko' "
            "OR LOWER(COALESCE(genres, '')) LIKE '%korean%' "
            "OR LOWER(COALESCE(genres, '')) LIKE '%k-drama%' "
            "OR LOWER(COALESCE(genres, '')) LIKE '%kdrama%')"
        )
        allow_anim = False
    else:
        where_cat = (
            "(LOWER(COALESCE(genres, '')) LIKE '%animation%' "
            "OR LOWER(COALESCE(genres, '')) LIKE '%animated%' "
            "OR LOWER(COALESCE(genres, '')) LIKE '%anime%' "
            "OR LOWER(COALESCE(genres, '')) LIKE '%cartoon%')"
        )
        allow_anim = True

    with rc.get_db_connection() as conn:
        raw_rows = conn.execute(
            f"""
            SELECT * FROM movies
            WHERE title IS NOT NULL AND title != ''
              AND (COALESCE(poster, poster_url, '') != '' AND poster NOT LIKE '%logo.png%')
              AND ({rc.ADULT_EXCLUSION_SQL})
              AND {where_cat}
            ORDER BY COALESCE(rating, 0) DESC, COALESCE(first_added_at, updated_at, 0) DESC, id DESC
            """
        ).fetchall()

    dedup: dict[tuple[str, str, int], dict[str, Any]] = {}
    for r in raw_rows:
        row = dict(r)
        if not is_discovery_eligible(row, allow_animation=allow_anim):
            continue
        if category == "korean" and not is_korean_candidate(row):
            continue
        if category == "animation" and not is_animation_candidate(row):
            continue
        if row.get("source") == "movies7" and rc.is_movie_available_on_primary_sources(row.get("title"), row.get("year")):
            continue

        rid = int(row["id"])
        nt = rc._normalized_title(row.get("title")) or f"id:{rid}"
        yr = str(row.get("year") or "").strip()
        is_s = 1 if row.get("is_series") else 0
        canon_key = (nt, yr, is_s)
        prio = rc._source_priority(row.get("source"))

        base_score = _score_category_candidate(row, now_ts=effective_now, source_prio=prio)
        rot_delta = (deterministic_unit(category, day_key, f"{nt}|{yr}|{is_s}") - 0.5) * (CATEGORY_ROTATION_AMPLITUDE * 2.0)
        final_score = round(base_score + rot_delta, 4)

        entry = {
            "row": row,
            "score": final_score,
            "prio": prio,
            "subcategory": classify_animation_subcategory(row) if category == "animation" else None,
        }
        prev = dedup.get(canon_key)
        if prev is None or final_score > prev["score"] + 1.0 or (
            abs(final_score - prev["score"]) <= 1.0 and prio < prev["prio"]
        ):
            dedup[canon_key] = entry

    ordered = sorted(
        dedup.values(),
        key=lambda e: (-e["score"], e["prio"], -(int(e["row"].get("id") or 0))),
    )
    diversified = _apply_soft_type_diversity(ordered)

    # Store lightweight unformatted entries in the snapshot cache so we NEVER call
    # `_format_row()` on thousands of records when a page only needs 30 items.
    if now_ts is None:
        _category_snapshot_cache.set(cache_key, diversified)

    return diversified


def _format_category_entry(entry: dict[str, Any], rc: Any) -> dict[str, Any]:
    """Lazily format a single selected page entry and memoize on the cached entry."""
    cached_fmt = entry.get("formatted")
    if cached_fmt is not None:
        return cached_fmt
    item = rc._format_row(entry["row"])
    if entry.get("subcategory"):
        item["animation_subcategory"] = entry["subcategory"]
    entry["formatted"] = item
    return item


def _paginate_category_pool(
    category: str,
    *,
    limit: int = DEFAULT_CATEGORY_LIMIT,
    page: int = 1,
    series: Optional[int] = None,
    subcategory: Optional[str] = None,
    sort: str = "featured",
    date_key: Optional[str] = None,
    now_ts: Optional[int] = None,
) -> dict[str, Any]:
    limit = min(MAX_CATEGORY_LIMIT, max(1, int(limit)))
    page = max(1, int(page))
    day_key = get_trending_day_key(date_key)

    pool = _build_ranked_category_pool(category, day_key=day_key, now_ts=now_ts)

    filtered = pool
    if series in (0, 1):
        want_series = bool(series == 1)
        filtered = [e for e in filtered if bool(e["row"].get("is_series")) == want_series]

    if category == "animation" and subcategory:
        sub = subcategory.strip().lower()
        if sub in ("anime", "western", "indian", "other"):
            filtered = [e for e in filtered if e.get("subcategory") == sub]

    sort_key = (sort or "featured").strip().lower()
    if sort_key in ("newest_added", "first_added", "recent"):
        filtered = sorted(
            filtered,
            key=lambda e: (-(int(e["row"].get("first_added_at") or 0)), -(int(e["row"].get("id") or 0))),
        )
    elif sort_key in ("rating", "imdb"):
        filtered = sorted(
            filtered,
            key=lambda e: (-parse_rating(e["row"]), -(int(e["row"].get("id") or 0))),
        )
    elif sort_key == "year":
        filtered = sorted(
            filtered,
            key=lambda e: (-parse_year(e["row"]), -parse_rating(e["row"]), -(int(e["row"].get("id") or 0))),
        )

    total = len(filtered)
    start = (page - 1) * limit
    end = start + limit
    rc = _rc()
    page_items = [_format_category_entry(e, rc) for e in filtered[start:end]]

    return {
        "total": total,
        "page": page,
        "per_page": limit,
        "has_more": end < total,
        "items": page_items,
        "mode": f"{category}_discovery",
        "category": category,
        "date_key": day_key,
    }


def get_korean_titles(
    *,
    limit: int = DEFAULT_CATEGORY_LIMIT,
    page: int = 1,
    series: Optional[int] = None,
    sort: str = "featured",
    date_key: Optional[str] = None,
    now_ts: Optional[int] = None,
) -> dict[str, Any]:
    """Return paginated, deterministic Korean discovery titles (default 30/page)."""
    return _paginate_category_pool(
        "korean",
        limit=limit,
        page=page,
        series=series,
        sort=sort,
        date_key=date_key,
        now_ts=now_ts,
    )


def get_animation_titles(
    *,
    limit: int = DEFAULT_CATEGORY_LIMIT,
    page: int = 1,
    series: Optional[int] = None,
    subcategory: Optional[str] = None,
    sort: str = "featured",
    date_key: Optional[str] = None,
    now_ts: Optional[int] = None,
) -> dict[str, Any]:
    """Return paginated, deterministic Animation discovery titles (default 30/page)."""
    return _paginate_category_pool(
        "animation",
        limit=limit,
        page=page,
        series=series,
        subcategory=subcategory,
        sort=sort,
        date_key=date_key,
        now_ts=now_ts,
    )
