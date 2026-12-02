"""Evergreen Picks discovery engine for CINEMY.

OTT-grade deterministic Evergreen ranking (50 titles, weekly snapshot):
- Represents long-term watch value and established popularity — distinct from Trending Now.
- Combines lifetime/repeat viewer engagement (when `viewer_activity` exists, without short-term
  spike distortion), 1-vote-capped rating quality, metadata richness, established longevity bonus,
  multi-source availability, and print quality.
- Applies soft cross-row overlap dampening against current Trending top-25 so both rows offer
  strong discovery diversity while still allowing truly iconic titles to qualify when justified.
- Supports optional editorial protection (`CINEMY_EDITORIAL_EVERGREEN_IDS` / `editorial_ids`).
- Interleaves movies and series smoothly so the visible homepage row has rich media variety.
- Weekly snapshot caching controlled by `EVERGREEN_REFRESH_INTERVAL` (read-only against DB).
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
from collections import defaultdict
from datetime import datetime
from typing import Any, Optional

from .ranking import (
    ANIMATION_EXCLUSION_SQL,
    EVERGREEN_REFRESH_INTERVAL,
    KOLKATA_TZ,
    RankingSnapshotCache,
    deterministic_unit,
    get_editorial_protected_ids,
    is_animated_row,
    is_discovery_eligible,
    is_playable_candidate,
    parse_rating,
    parse_year,
    previous_week_key,
)


def _rc():
    from ..api import routes_catalog
    return routes_catalog

# Configurable weekly snapshot cache & limits
EVERGREEN_CACHE_TTL = float(EVERGREEN_REFRESH_INTERVAL)
EVERGREEN_CACHE_MAX = 64
DEFAULT_EVERGREEN_LIMIT = 50
MAX_EVERGREEN_LIMIT = 50
EVERGREEN_ROTATION_AMPLITUDE = 3.5  # Controlled weekly nudge (±3.5 pts) so evergreen strength stays primary
TRENDING_SOFT_OVERLAP_PENALTY = 6.5  # Soft diversity nudge (not a hard ban)

# Backwards-compatible aliases
POPULAR_CACHE_TTL = EVERGREEN_CACHE_TTL
POPULAR_CACHE_MAX = EVERGREEN_CACHE_MAX
DEFAULT_POPULAR_LIMIT = DEFAULT_EVERGREEN_LIMIT
MAX_POPULAR_LIMIT = MAX_EVERGREEN_LIMIT

# Soft target proportions for 50 Evergreen Picks (Punjabi excluded per user preference; includes classic comedy diversity)
EVERGREEN_BUCKET_WEIGHTS: dict[str, float] = {
    "english_movie": 11.0 / 50.0,
    "english_comedy": 4.0 / 50.0,
    "english_series": 17.0 / 50.0,
    "hindi_movie": 10.0 / 50.0,
    "hindi_series": 6.0 / 50.0,
    "other_indian": 2.0 / 50.0,
}
MIN_BUCKET_QUALITY_SCORE = 42.0
MAX_CONSECUTIVE_SAME_TYPE = 2  # Soft diversity cap: avoid >2 consecutive movies or >2 consecutive series
MAX_DIVERSITY_SCORE_GAP = 8.0  # Never promote an opposite-type title if it trails top candidate by >8 pts

PUNJABI_EXCLUSION_SQL = (
    "LOWER(COALESCE(genres, '')) NOT LIKE '%punjabi%' "
    "AND LOWER(COALESCE(language, '')) NOT LIKE '%punjabi%' "
    "AND LOWER(COALESCE(quality, '')) NOT LIKE '%punjabi%' "
    "AND LOWER(COALESCE(title, '')) NOT LIKE '%punjabi%'"
)

_evergreen_snapshot_cache = RankingSnapshotCache(
    max_entries=EVERGREEN_CACHE_MAX,
    ttl_seconds=EVERGREEN_CACHE_TTL,
)


def invalidate_evergreen_cache() -> None:
    _evergreen_snapshot_cache.clear()


invalidate_popular_cache = invalidate_evergreen_cache


def get_evergreen_period_key(period_override: Optional[str] = None) -> str:
    """Return the canonical 7-day rotation period key (YYYY-week-WW) in Asia/Kolkata."""
    if period_override and str(period_override).strip():
        return str(period_override).strip()
    iso_year, iso_week, _ = datetime.now(KOLKATA_TZ).isocalendar()
    return f"{iso_year}-week-{iso_week:02d}"


def _evergreen_rotation_unit(period_key: str, canonical_key: tuple[str, int]) -> float:
    """Deterministic float in [0.0, 1.0) seeded by 7-day rotation period + canonical (title, is_series)."""
    identity = f"{canonical_key[0]}|{canonical_key[1]}"
    return deterministic_unit("evergreen", period_key, identity)


def _is_punjabi_row(row: dict[str, Any]) -> bool:
    blob = " ".join(
        str(row.get(k) or "").lower()
        for k in ("genres", "language", "quality", "title")
    )
    return "punjabi" in blob


def _parse_json_list(val: Any) -> list[str]:
    if not val:
        return []
    if isinstance(val, list):
        return [str(x).strip() for x in val if x and str(x).strip()]
    if isinstance(val, str):
        s = val.strip()
        if not s or s == "[]":
            return []
        if s.startswith("["):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, list):
                    return [str(x).strip() for x in parsed if x and str(x).strip()]
            except Exception:
                pass
        return [p.strip() for p in re.split(r"[,|]+", s) if p.strip()]
    return []


def _classify_evergreen_bucket(row: dict[str, Any]) -> str:
    """Classify a catalogue row into a broad language/media bucket using real catalogue metadata."""
    is_series = bool(row.get("is_series"))
    genres = " ".join(_parse_json_list(row.get("genres"))).lower()
    country = " ".join(_parse_json_list(row.get("country"))).lower()
    language = str(row.get("language") or "").lower()
    quality = str(row.get("quality") or "").lower()
    title = str(row.get("title") or "").lower()

    meta_blob = f"{genres} {language} {quality}"

    if "punjabi" in meta_blob or "punjabi" in title:
        return "punjabi"

    regional_tokens = (
        "tamil", "telugu", "malayalam", "kannada", "marathi",
        "bengali", "gujarati", "south indian", "tollywood", "kollywood",
    )
    if any(tok in meta_blob for tok in regional_tokens) or any(tok in title for tok in ("tamil", "telugu", "malayalam", "kannada")):
        return "other_indian"

    is_western_country = any(
        c in country
        for c in ("united states", "usa", "united kingdom", "uk", "canada", "australia", "new zealand", "ireland")
    )
    is_hollywood_tag = "hollywood" in genres
    is_indian = (
        ("india" in country and not is_western_country)
        or "bollywood" in genres
        or "indian" in genres
        or (language == "hindi" and not is_western_country and not is_hollywood_tag)
    )

    if is_indian:
        return "hindi_series" if is_series else "hindi_movie"

    if is_series:
        return "english_series"

    year = parse_year(row)
    if (
        1990 <= year <= 2018
        and "comedy" in genres
        and not any(g in genres for g in ("drama", "crime", "action", "thriller", "sci-fi", "fantasy", "adventure"))
    ):
        return "english_comedy"

    return "english_movie"


def _score_lifetime_activity(conn: sqlite3.Connection) -> dict[int, float]:
    """
    Compute long-term engagement bonus (up to +18.0 pts) from historical `viewer_activity` when present.
    Rewards sustained multi-day/multi-viewer engagement and high completion rather than 1-day spikes.
    """
    try:
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='viewer_activity'"
        ).fetchone()
        if not has_tbl:
            return {}
        rows = conn.execute(
            """
            SELECT movie_id, viewer_id, watched_seconds, duration_seconds, created_at
            FROM viewer_activity
            ORDER BY created_at DESC
            LIMIT 20000
            """
        ).fetchall()
    except Exception:
        return {}

    if not rows:
        return {}

    viewers_by_movie: dict[int, set[str]] = defaultdict(set)
    days_by_movie: dict[int, set[int]] = defaultdict(set)
    completions_by_movie: dict[int, list[float]] = defaultdict(list)

    for r in rows:
        mid = int(r["movie_id"])
        vid = str(r["viewer_id"] or "")
        if not vid:
            continue
        viewers_by_movie[mid].add(vid)
        day_bucket = int(r["created_at"] or 0) // 86400
        if day_bucket > 0:
            days_by_movie[mid].add(day_bucket)
        watched = float(r["watched_seconds"] or 0.0)
        duration = float(r["duration_seconds"] or 0.0)
        comp = min(1.0, watched / duration) if duration > 0 else (0.5 if watched >= 60 else 0.2)
        completions_by_movie[mid].append(comp)

    bonuses: dict[int, float] = {}
    for mid, vset in viewers_by_movie.items():
        distinct_viewers = len(vset)
        distinct_days = len(days_by_movie[mid])
        avg_comp = sum(completions_by_movie[mid]) / max(1, len(completions_by_movie[mid]))
        # Sustained multi-day popularity outranks single-day spikes
        score = (
            min(8.0, math.log1p(distinct_viewers) * 3.0)
            + min(6.0, math.log1p(distinct_days) * 3.0)
            + (avg_comp * 4.0)
        )
        bonuses[mid] = round(min(18.0, score), 4)
    return bonuses


def _evergreen_popular_score(
    row: dict[str, Any],
    distinct_sources: int,
    *,
    lifetime_activity_bonus: float = 0.0,
    is_editorial: bool = False,
) -> float:
    """
    Deterministic evergreen popularity score (favors long-term classics over short-lived spikes):
      1. Rating quality (up to 55.0 pts; >9.5 discounted to 36.0 to avoid 1-vote noise)
      2. Metadata confidence / richness (up to 22.0 pts)
      3. Lifetime / repeat viewer engagement bonus (up to 18.0 pts when activity exists)
      4. Established source & multi-source stability (up to 8.0 pts)
      5. Print quality availability (up to 8.0 pts)
      6. Longevity bonus: established titles (<=2023: +5.0, 2024: +1.5, 2025-2026: -2.0)
      7. Editorial protection stability bonus (+10.0 pts when explicitly protected)
    """
    rating = parse_rating(row)
    if rating <= 0.0:
        rating_pts = 8.0
    elif rating > 9.5:
        rating_pts = 36.0
    else:
        rating_pts = min(55.0, max(10.0, (rating / 9.5) * 55.0))

    actors = _parse_json_list(row.get("actors"))
    directors = _parse_json_list(row.get("director"))
    genres = _parse_json_list(row.get("genres"))
    synopsis = str(row.get("synopsis") or "").strip()
    is_series = bool(row.get("is_series"))

    meta_pts = 0.0
    if is_series:
        if len(actors) >= 3:
            meta_pts += 9.0
        elif len(actors) >= 1:
            meta_pts += 5.0
        if len(genres) >= 2:
            meta_pts += 6.0
        elif len(genres) >= 1:
            meta_pts += 3.0
        if len(synopsis) >= 40:
            meta_pts += 7.0
        elif len(synopsis) >= 15:
            meta_pts += 4.0
    else:
        if len(actors) >= 5:
            meta_pts += 8.0
        elif len(actors) >= 2:
            meta_pts += 5.0
        elif len(actors) >= 1:
            meta_pts += 2.0
        if len(directors) >= 1:
            meta_pts += 5.0
        if len(genres) >= 2:
            meta_pts += 5.0
        elif len(genres) >= 1:
            meta_pts += 2.0
        if len(synopsis) >= 40:
            meta_pts += 4.0
        elif len(synopsis) >= 15:
            meta_pts += 2.0

    src = str(row.get("source") or "").lower()
    if src in ("yomovies", "dooflix"):
        src_pts = 6.0
    elif src in ("moviesdrive", "ask4movie"):
        src_pts = 4.0
    else:
        src_pts = 2.0
    mirror_pts = min(2.0, max(0, distinct_sources - 1) * 0.5)

    q = f"{row.get('best_quality') or ''} {row.get('quality') or ''}".lower()
    if "4k" in q or "2160" in q:
        qual_pts = 8.0
    elif "1080" in q or "bluray" in q or "bdrip" in q or "web-dl" in q or "fhd" in q:
        qual_pts = 6.0
    elif "720" in q or "hd" in q:
        qual_pts = 4.0
    elif "hindi" in q or "punjabi" in q:
        qual_pts = 3.0
    else:
        qual_pts = 1.0

    # Longevity signal: established classics outrank brand-new 2025-2026 releases in Evergreen
    year = parse_year(row)
    if 1950 <= year <= 2023:
        longevity_pts = 5.0
    elif year == 2024:
        longevity_pts = 1.5
    elif year >= 2025:
        longevity_pts = -2.0
    else:
        longevity_pts = 0.0

    poster_val = str(row.get("poster") or row.get("poster_url") or "").lower()
    poster_nudge = 0.0
    if "m.media-amazon.com" in poster_val and "xkeyxkfqcgde" in poster_val:
        if not _rc()._get_fallback_posters(row.get("title"), row.get("is_series"), poster_val):
            poster_nudge = -4.0

    editorial_pts = 10.0 if is_editorial else 0.0

    return round(
        rating_pts
        + meta_pts
        + lifetime_activity_bonus
        + src_pts
        + mirror_pts
        + qual_pts
        + longevity_pts
        + poster_nudge
        + editorial_pts,
        4,
    )


def _apply_soft_media_diversity(
    candidates: list[tuple[float, int, dict[str, Any]]],
    limit: int,
    *,
    max_consecutive: int = MAX_CONSECUTIVE_SAME_TYPE,
    max_score_gap: float = MAX_DIVERSITY_SCORE_GAP,
) -> list[tuple[float, int, dict[str, Any]]]:
    """
    OTT-style soft Movie/Series diversity ordering:
    - Preserves Evergreen score as the primary ranking authority.
    - Avoids more than `max_consecutive` (default 2) consecutive movies or series
      ONLY when an opposite-type candidate exists within `max_score_gap` points
      of the highest-scoring remaining candidate and meets `MIN_BUCKET_QUALITY_SCORE`.
    - Never forces a weak candidate ahead of a genuinely stronger title.
    """
    remaining = sorted(
        candidates,
        key=lambda e: (-e[0], e[1], -(int(e[2].get("id") or 0))),
    )
    result: list[tuple[float, int, dict[str, Any]]] = []
    last_is_series: Optional[bool] = None
    run_len = 0

    while remaining and len(result) < limit:
        top_entry = remaining[0]
        top_is_series = bool(top_entry[2].get("is_series"))

        pick_idx = 0
        if last_is_series is not None and top_is_series == last_is_series and run_len >= max_consecutive:
            # Look for the strongest opposite-type candidate within the allowed score gap
            top_score = top_entry[0]
            for idx in range(1, len(remaining)):
                cand = remaining[idx]
                cand_is_series = bool(cand[2].get("is_series"))
                if cand_is_series != last_is_series:
                    if (top_score - cand[0]) <= max_score_gap and cand[0] >= MIN_BUCKET_QUALITY_SCORE:
                        pick_idx = idx
                    break  # Remaining is sorted descending; first opposite-type is the strongest one

        chosen_entry = remaining.pop(pick_idx)
        chosen_is_series = bool(chosen_entry[2].get("is_series"))
        if chosen_is_series == last_is_series:
            run_len += 1
        else:
            last_is_series = chosen_is_series
            run_len = 1
        result.append(chosen_entry)

    return result


def _select_balanced_evergreen(
    ordered_candidates: list[tuple[float, int, dict[str, Any]]],
    limit: int,
) -> list[dict[str, Any]]:
    """
    Select up to `limit` evergreen candidates respecting soft language/media targets
    while never forcing weak candidates (score < MIN_BUCKET_QUALITY_SCORE) into a slot.
    Orders the final selection using soft Movie/Series diversity so Evergreen score
    remains the primary authority while avoiding long same-type streaks.
    """
    if limit <= 0 or not ordered_candidates:
        return []

    bucket_pools: dict[str, list[tuple[float, int, dict[str, Any]]]] = defaultdict(list)
    for entry in ordered_candidates:
        bucket = _classify_evergreen_bucket(entry[2])
        bucket_pools[bucket].append(entry)

    targets: dict[str, int] = {}
    for bucket, weight in EVERGREEN_BUCKET_WEIGHTS.items():
        targets[bucket] = max(1, int(round(weight * limit))) if limit >= 10 else max(0, int(round(weight * limit)))

    chosen: list[tuple[float, int, dict[str, Any]]] = []
    chosen_ids: set[int] = set()

    for bucket, target_count in targets.items():
        if target_count <= 0:
            continue
        taken = 0
        for entry in bucket_pools.get(bucket, []):
            score, _, row = entry
            if score < MIN_BUCKET_QUALITY_SCORE:
                break
            rid = int(row["id"])
            if rid in chosen_ids:
                continue
            chosen.append(entry)
            chosen_ids.add(rid)
            taken += 1
            if taken >= target_count or len(chosen) >= limit:
                break

    if len(chosen) < limit:
        for entry in ordered_candidates:
            rid = int(entry[2]["id"])
            if rid in chosen_ids:
                continue
            chosen.append(entry)
            chosen_ids.add(rid)
            if len(chosen) >= limit:
                break

    soft_ordered = _apply_soft_media_diversity(chosen, limit=limit)
    rc = _rc()
    return [rc._format_row(row) for _, _, row in soft_ordered]


def _get_trending_soft_overlap_titles() -> set[str]:
    """Fetch normalized titles currently in Trending top-25 for soft cross-row diversity."""
    try:
        from .trending import get_trending_titles

        rc = _rc()
        tr = get_trending_titles(limit=25)
        return {
            rc._normalized_title(it.get("title"))
            for it in (tr.get("items") or [])
            if rc._normalized_title(it.get("title"))
        }
    except Exception:
        return set()


def get_evergreen_titles(
    limit: int = DEFAULT_EVERGREEN_LIMIT,
    exclude_ids: Optional[list[int]] = None,
    exclude_titles: Optional[set[str]] = None,
    *,
    period_key: Optional[str] = None,
    editorial_ids: Optional[set[int]] = None,
    soft_overlap_titles: Optional[set[str]] = None,
) -> dict[str, Any]:
    """
    Return up to `limit` (default 50, max 50) evergreen all-time popular titles.
    Computes and caches the full 50-title weekly snapshot (`EVERGREEN_REFRESH_INTERVAL`),
    then slices `[:limit]` so `limit=18` matches the first 18 titles of `limit=50`.
    """
    limit = min(MAX_EVERGREEN_LIMIT, max(1, int(limit)))
    clean_ex_ids = sorted({int(x) for x in (exclude_ids or []) if isinstance(x, int) and x > 0})[:100]
    clean_ex_titles = sorted({t for t in (exclude_titles or set()) if t})[:100]
    active_period = get_evergreen_period_key(period_key)
    protected_ids = get_editorial_protected_ids(editorial_ids)

    cache_key = (
        "evergreen",
        tuple(clean_ex_ids),
        tuple(clean_ex_titles),
        active_period,
        tuple(sorted(protected_ids)),
    )
    if soft_overlap_titles is None:
        cached = _evergreen_snapshot_cache.get(cache_key)
        if cached is not None:
            sliced = cached["items"][:limit]
            return {
                "items": sliced,
                "total": len(sliced),
                "mode": "evergreen_picks",
            }

    ex_id_set = set(clean_ex_ids)
    ex_title_set = set(clean_ex_titles)
    trending_soft_set = (
        set(soft_overlap_titles)
        if soft_overlap_titles is not None
        else _get_trending_soft_overlap_titles()
    )

    rc = _rc()
    with rc.get_db_connection() as conn:
        if clean_ex_ids:
            ph = ",".join("?" for _ in clean_ex_ids)
            for r in conn.execute(f"SELECT title FROM movies WHERE id IN ({ph})", clean_ex_ids).fetchall():
                nt = rc._normalized_title(r["title"])
                if nt:
                    ex_title_set.add(nt)

        lifetime_bonuses = _score_lifetime_activity(conn)

        base_where = f"""
            title IS NOT NULL AND title != ''
            AND (COALESCE(poster, poster_url, '') != '' AND poster NOT LIKE '%logo.png%')
            AND ({rc.ADULT_EXCLUSION_SQL})
            AND ({ANIMATION_EXCLUSION_SQL})
            AND ({PUNJABI_EXCLUSION_SQL})
        """
        order_clause = """
            ORDER BY
                CASE
                    WHEN COALESCE(rating, 0) BETWEEN 7.0 AND 9.5
                         AND (
                             length(COALESCE(actors, '')) > 5
                             OR length(COALESCE(synopsis, '')) > 20
                         ) THEN 0
                    WHEN COALESCE(rating, 0) BETWEEN 6.8 AND 9.5 THEN 1
                    ELSE 2
                END ASC,
                COALESCE(rating, CAST(REPLACE(REPLACE(COALESCE(imdb, ''), 'IMDb: ', ''), '★ ', '') AS REAL), 0) DESC,
                length(COALESCE(actors, '')) DESC,
                id DESC
        """

        primary_rows = conn.execute(
            f"SELECT * FROM movies WHERE {base_where} {order_clause} LIMIT 1200"
        ).fetchall()

        regional_rows = conn.execute(
            f"""
            SELECT * FROM movies
            WHERE {base_where}
              AND (
                  LOWER(COALESCE(genres, '')) LIKE '%bollywood%'
                  OR LOWER(COALESCE(country, '')) LIKE '%india%'
                  OR LOWER(COALESCE(genres, '')) LIKE '%tamil%'
                  OR LOWER(COALESCE(genres, '')) LIKE '%telugu%'
                  OR LOWER(COALESCE(genres, '')) LIKE '%malayalam%'
              )
            {order_clause}
            LIMIT 300
            """
        ).fetchall()

        comedy_rows = conn.execute(
            f"""
            SELECT * FROM movies
            WHERE {base_where}
              AND is_series = 0
              AND CAST(COALESCE(NULLIF(year, ''), '0') AS INT) BETWEEN 1990 AND 2018
              AND COALESCE(rating, 0) >= 7.5
              AND LOWER(COALESCE(genres, '')) LIKE '%comedy%'
              AND LOWER(COALESCE(genres, '')) NOT LIKE '%drama%'
              AND LOWER(COALESCE(genres, '')) NOT LIKE '%crime%'
              AND LOWER(COALESCE(genres, '')) NOT LIKE '%action%'
              AND LOWER(COALESCE(genres, '')) NOT LIKE '%thriller%'
              AND LOWER(COALESCE(genres, '')) NOT LIKE '%sci-fi%'
              AND LOWER(COALESCE(genres, '')) NOT LIKE '%fantasy%'
              AND LOWER(COALESCE(genres, '')) NOT LIKE '%adventure%'
              AND (
                  LOWER(COALESCE(country, '')) LIKE '%united states%'
                  OR LOWER(COALESCE(country, '')) LIKE '%usa%'
                  OR LOWER(COALESCE(country, '')) LIKE '%united kingdom%'
                  OR LOWER(COALESCE(genres, '')) LIKE '%hollywood%'
              )
            ORDER BY COALESCE(rating, 0) DESC, id DESC
            LIMIT 30
            """
        ).fetchall()

    merged_by_id: dict[int, dict[str, Any]] = {}
    for r in primary_rows:
        d = dict(r)
        merged_by_id[int(d["id"])] = d
    for r in regional_rows:
        d = dict(r)
        merged_by_id.setdefault(int(d["id"]), d)
    for r in comedy_rows:
        d = dict(r)
        merged_by_id.setdefault(int(d["id"]), d)

    raw_dicts = [
        d for d in merged_by_id.values()
        if is_discovery_eligible(d) and not _is_punjabi_row(d)
    ]

    # Compute previous week's top-3 keys deterministically for gentle weekly anti-repetition
    prev_period = previous_week_key(active_period)
    base_scored_by_key: dict[tuple[str, int], tuple[float, int, dict[str, Any], bool]] = {}
    dedup_overflow: dict[tuple[str, int], tuple[float, int, dict[str, Any]]] = {}

    for d in raw_dicts:
        if d.get("source") == "movies7" and rc.is_movie_available_on_primary_sources(d.get("title"), d.get("year")):
            continue
        rid = int(d["id"])
        nt = rc._normalized_title(d.get("title")) or f"id:{rid}"
        is_s = 1 if d.get("is_series") else 0
        key = (nt, is_s)
        is_ed = rid in protected_ids
        distinct_sources = rc.get_canonical_source_count(d.get("title"), is_s)
        base_score = _evergreen_popular_score(
            d,
            distinct_sources,
            lifetime_activity_bonus=lifetime_bonuses.get(rid, 0.0),
            is_editorial=is_ed,
        )
        # Soft cross-row overlap dampening against Trending top-25 (skipped for editorial picks)
        if nt in trending_soft_set and not is_ed:
            base_score = round(base_score - TRENDING_SOFT_OVERLAP_PENALTY, 4)

        prio = rc._source_priority(d.get("source"))
        is_excluded = (rid in ex_id_set) or (nt in ex_title_set)
        if is_excluded:
            prev_ov = dedup_overflow.get(key)
            if prev_ov is None or base_score > prev_ov[0] + 1.5:
                dedup_overflow[key] = (base_score, prio, d)
            continue

        existing = base_scored_by_key.get(key)
        if existing is None:
            base_scored_by_key[key] = (base_score, prio, d, is_ed)
        else:
            prev_score, prev_prio, _, prev_ed = existing
            if base_score > prev_score + 1.5 or (abs(base_score - prev_score) <= 1.5 and prio < prev_prio):
                base_scored_by_key[key] = (max(base_score, prev_score), min(prio, prev_prio), d, is_ed or prev_ed)

    # Identify previous week's top-3 (non-editorial) to prevent permanent #1 pinning
    weekly_anti_rep: dict[tuple[str, int], float] = {}
    if prev_period and len(base_scored_by_key) >= 6:
        prev_ranked = sorted(
            base_scored_by_key.items(),
            key=lambda kv: (
                -(kv[1][0] + (_evergreen_rotation_unit(prev_period, kv[0]) - 0.5) * (EVERGREEN_ROTATION_AMPLITUDE * 2.0)),
                kv[1][1],
                -(int(kv[1][2].get("id") or 0)),
            ),
        )
        if prev_ranked and not prev_ranked[0][1][3]:
            weekly_anti_rep[prev_ranked[0][0]] = 4.5
        for k_ru, v_ru in prev_ranked[1:3]:
            if not v_ru[3]:
                weekly_anti_rep[k_ru] = 2.0

    ordered_primary: list[tuple[float, int, dict[str, Any]]] = []
    for key, (base_score, prio, d, is_ed) in base_scored_by_key.items():
        rot_delta = (_evergreen_rotation_unit(active_period, key) - 0.5) * (EVERGREEN_ROTATION_AMPLITUDE * 2.0)
        anti_pen = 0.0 if is_ed else weekly_anti_rep.get(key, 0.0)
        final_score = round(base_score + rot_delta - anti_pen, 4)
        ordered_primary.append((final_score, prio, d))

    ordered_primary.sort(key=lambda e: (-e[0], e[1], -(int(e[2].get("id") or 0))))
    full_pool = _select_balanced_evergreen(ordered_primary, limit=MAX_EVERGREEN_LIMIT)

    if len(full_pool) < MAX_EVERGREEN_LIMIT and dedup_overflow:
        used_keys = {(rc._normalized_title(m.get("title")), 1 if m.get("is_series") else 0) for m in full_pool}
        ordered_overflow = sorted(
            dedup_overflow.values(),
            key=lambda e: (-e[0], e[1], -(int(e[2].get("id") or 0))),
        )
        for _, _, row in ordered_overflow:
            k = (rc._normalized_title(row.get("title")), 1 if row.get("is_series") else 0)
            if k not in used_keys:
                full_pool.append(rc._format_row(row))
                used_keys.add(k)
                if len(full_pool) >= MAX_EVERGREEN_LIMIT:
                    break

    full_result = {
        "items": full_pool[:MAX_EVERGREEN_LIMIT],
        "total": len(full_pool[:MAX_EVERGREEN_LIMIT]),
        "mode": "evergreen_picks",
    }

    if soft_overlap_titles is None:
        _evergreen_snapshot_cache.set(cache_key, full_result)

    sliced = full_result["items"][:limit]
    return {
        "items": sliced,
        "total": len(sliced),
        "mode": "evergreen_picks",
    }


# Clean aliases
get_evergreen = get_evergreen_titles
get_popular_titles = get_evergreen_titles
