"""Trending Now discovery engine for CINEMY.

OTT-grade deterministic Trending ranking (50 titles, daily snapshot):
1. Real aggregate viewer activity (when `viewer_activity` exists and has recent events),
   weighting unique viewers, capped per-viewer plays, watch completion, and continuous time-decay.
2. Verified catalogue momentum signals (`first_added_at` time-decay, recent release year,
   1-vote-capped rating quality, print quality tier, recent quality upgrades, multi-source presence),
   with stale-classic dampening so old 2000s classics stay in Evergreen rather than Trending.
3. Controlled deterministic daily rotation with anti-repetition (prevents yesterday's #1
   from staying permanently pinned while keeping ranking score as primary authority).
4. Daily snapshot caching controlled by `TRENDING_REFRESH_INTERVAL` (read-only against DB).
"""
from __future__ import annotations

import math
import sqlite3
import time
from collections import defaultdict
from datetime import datetime
from typing import Any, Optional

from .ranking import (
    ANIMATION_EXCLUSION_SQL,
    KOLKATA_TZ,
    TRENDING_REFRESH_INTERVAL,
    RankingSnapshotCache,
    deterministic_unit,
    is_animated_row,
    is_discovery_eligible,
    is_playable_candidate,
    parse_rating,
    parse_year,
    previous_day_key,
    recency_decay_weight,
)


def _rc():
    from ..api import routes_catalog
    return routes_catalog

# Backwards-compatible aliases & constants
TRENDING_CACHE_TTL = float(TRENDING_REFRESH_INTERVAL)
TRENDING_CACHE_MAX = 32
DEFAULT_TRENDING_LIMIT = 50
MAX_TRENDING_LIMIT = 50

_is_animated_row = is_animated_row
_parse_rating = parse_rating
_parse_year = parse_year

# Repeating 10-slot pattern: 50% core strong, 30% rising discovery, 20% controlled daily rotation
_DAILY_TIER_PATTERN = (
    "core",
    "core",
    "rising",
    "core",
    "rotation",
    "rising",
    "core",
    "core",
    "rising",
    "rotation",
)

_trending_snapshot_cache = RankingSnapshotCache(
    max_entries=TRENDING_CACHE_MAX,
    ttl_seconds=TRENDING_CACHE_TTL,
)


def invalidate_trending_cache() -> None:
    _trending_snapshot_cache.clear()


def get_trending_day_key(date_override: Optional[str] = None) -> str:
    """Return the canonical YYYY-MM-DD calendar date in Asia/Kolkata for daily rotation."""
    if date_override and str(date_override).strip():
        return str(date_override).strip()
    return datetime.now(KOLKATA_TZ).strftime("%Y-%m-%d")


def _daily_rotation_unit(day_key: str, canonical_key: tuple[str, str, int]) -> float:
    """Return a deterministic float in [0.0, 1.0) seeded by Asia/Kolkata calendar date + canonical title."""
    identity = f"{canonical_key[0]}|{canonical_key[1]}|{canonical_key[2]}"
    return deterministic_unit("trending", day_key, identity)


def _quality_score(row: dict[str, Any]) -> float:
    q = f"{row.get('best_quality') or ''} {row.get('quality') or ''}".lower()
    if "4k" in q or "2160" in q:
        return 10.0
    if "bluray" in q or "bdrip" in q or "1080" in q or "fhd" in q or "web-dl" in q:
        return 8.0
    if "720" in q or "hd" in q:
        return 5.0
    if "hindi" in q or "punjabi" in q:
        return 3.0
    return 0.0


def _has_activity_table(conn: sqlite3.Connection) -> bool:
    try:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='viewer_activity'"
        ).fetchone()
        return bool(row)
    except Exception:
        return False


def _score_from_activity(
    conn: sqlite3.Connection,
    window_days: int = 14,
    *,
    now_ts: Optional[int] = None,
) -> dict[int, float]:
    """
    Aggregate real viewer activity events into a deterministic Trending score per movie_id.
    Uses continuous time-decay (today=1.0, 3d=0.5, 9d=0.25) so recent momentum strongly
    outranks stale activity, while capping per-viewer plays so one user cannot dominate.
    """
    now = int(now_ts if now_ts is not None else time.time())
    cutoff = now - (max(1, window_days) * 86400)
    rows = conn.execute(
        """
        SELECT viewer_id, movie_id, watched_seconds, duration_seconds, created_at
        FROM viewer_activity
        WHERE created_at >= ?
        ORDER BY created_at DESC
        LIMIT 10000
        """,
        (cutoff,),
    ).fetchall()

    if not rows:
        return {}

    per_movie_viewers: dict[int, dict[str, dict[str, float]]] = defaultdict(dict)
    for r in rows:
        mid = int(r["movie_id"])
        vid = str(r["viewer_id"] or "")
        if not vid:
            continue
        age_days = max(0.0, (now - int(r["created_at"] or now)) / 86400.0)
        recency_weight = recency_decay_weight(age_days, half_life_days=3.0)
        watched = float(r["watched_seconds"] or 0.0)
        duration = float(r["duration_seconds"] or 0.0)
        completion = min(1.0, watched / duration) if duration > 0 else (0.5 if watched >= 60 else 0.25)

        entry = per_movie_viewers[mid].get(vid)
        if entry is None:
            per_movie_viewers[mid][vid] = {
                "plays": 1.0,
                "best_recency": recency_weight,
                "best_completion": completion,
            }
        else:
            entry["plays"] = min(3.0, entry["plays"] + 1.0)
            entry["best_recency"] = max(entry["best_recency"], recency_weight)
            entry["best_completion"] = max(entry["best_completion"], completion)

    scores: dict[int, float] = {}
    for mid, viewer_map in per_movie_viewers.items():
        unique_viewers = len(viewer_map)
        total_score = 0.0
        for stats in viewer_map.values():
            viewer_contrib = (
                4.0
                + math.log1p(stats["plays"]) * 1.5
                + stats["best_completion"] * 2.5
            ) * stats["best_recency"]
            total_score += viewer_contrib
        total_score += math.log1p(unique_viewers) * 2.0
        scores[mid] = round(total_score, 4)
    return scores


def _fallback_trending_score(row: dict[str, Any], mirror_count: int, now_ts: int) -> float:
    """
    Deterministic OTT Trending score using verified catalogue signals:
      1. Rating quality (up to 34 pts; >9.5 capped at 28 pts to guard against 1-vote noise)
      2. Release recency momentum (up to 22 pts; strongly favors 2024-2026)
      3. Recent addition momentum (`first_added_at` / `updated_at` time-decay, up to 18 pts)
      4. Print quality tier (up to 10 pts) + recent quality upgrade boost (up to 10 pts)
      5. Multi-source catalogue availability (up to 6 pts) + primary source signal (up to 3 pts)
      6. Stale-classic dampening (-10 pts for pre-2022 titles without recent addition/upgrade)
    """
    rating = parse_rating(row)
    year = parse_year(row)
    q_score = _quality_score(row)

    # 1. Rating quality with 1-vote noise cap (up to 34 pts)
    if rating <= 0.0:
        rating_pts = 10.0
    elif rating > 9.5:
        rating_pts = 28.0
    else:
        rating_pts = min(34.0, (rating / 9.5) * 34.0)

    # 2. Release recency momentum (up to 22 pts; hot/recent releases lead Trending)
    if year >= 2026:
        year_pts = 22.0
    elif year == 2025:
        year_pts = 18.0
    elif year == 2024:
        year_pts = 12.0
    elif year == 2023:
        year_pts = 6.0
    else:
        year_pts = 0.0

    # 3. Recent catalogue addition momentum with smooth time decay (half-life = 5 days, up to 18 pts)
    added_ts = int(row.get("first_added_at") or row.get("updated_at") or 0)
    addition_pts = 0.0
    if added_ts > 0 and now_ts >= added_ts:
        added_age_days = (now_ts - added_ts) / 86400.0
        if added_age_days <= 45.0:
            addition_pts = 18.0 * recency_decay_weight(added_age_days, half_life_days=5.0)

    # 4. Recent verified quality upgrade boost (up to 10 pts, decays over 60 days)
    upgrade_pts = 0.0
    upg_at = row.get("last_quality_upgrade_at")
    if upg_at:
        upg_age_days = max(0.0, (now_ts - int(upg_at)) / 86400.0)
        if upg_age_days <= 60.0:
            upgrade_pts = 10.0 * recency_decay_weight(upg_age_days, half_life_days=14.0)

    # 5. Multi-source catalogue availability boost (capped at +6 pts)
    mirror_pts = min(6.0, max(0, mirror_count - 1) * 3.0)

    # 6. Slight preference for primary streaming sources
    src_pts = max(0.0, 3.0 - _rc()._source_priority(row.get("source")) * 0.6)

    # 7. Stale-classic dampening: old pre-2022 titles without recent addition/upgrade belong in Evergreen
    stale_penalty = 0.0
    if 0 < year <= 2021 and addition_pts < 4.0 and upgrade_pts < 2.0:
        stale_penalty = -10.0

    return round(
        rating_pts + year_pts + addition_pts + q_score + upgrade_pts + mirror_pts + src_pts + stale_penalty,
        4,
    )


def _compute_core_ranking(
    core_pool: list[tuple[float, int, tuple[str, str, int], dict[str, Any]]],
    day_key: str,
    anti_rep_penalties: Optional[dict[tuple[str, str, int], float]] = None,
) -> list[tuple[float, int, tuple[str, str, int], dict[str, Any]]]:
    penalties = anti_rep_penalties or {}
    return sorted(
        core_pool,
        key=lambda e: (
            -(e[0] + (_daily_rotation_unit(day_key, e[2]) - 0.5) * 6.5 - penalties.get(e[2], 0.0)),
            e[1],
            -(int(e[3].get("id") or 0)),
        ),
    )


def _apply_daily_rotation(
    ranked_entries: list[tuple[float, int, tuple[str, str, int], dict[str, Any]]],
    limit: int,
    day_key: str,
) -> list[tuple[float, int, tuple[str, str, int], dict[str, Any]]]:
    """
    Apply controlled deterministic daily rotation + anti-repetition over base-ranked candidates:
      - ~50% core strong candidates (top relevance band with gentle daily movement + anti-#1 pin)
      - ~30% rising discovery candidates (mid relevance band with stronger daily movement)
      - ~20% controlled freshness candidates (qualified discovery pool)
    Ranking score remains the primary authority; never uses random().
    """
    n = len(ranked_entries)
    if n <= 1 or limit <= 0:
        return ranked_entries[:limit]

    core_quota = max(1, round(limit * 0.50))
    rising_quota = round(limit * 0.30)

    core_pool_end = min(n, max(core_quota * 2, min(n, 40)))
    rising_pool_end = min(n, max(core_pool_end + rising_quota * 3, min(n, 140)))

    core_pool = ranked_entries[:core_pool_end]
    rising_pool = ranked_entries[core_pool_end:rising_pool_end]
    rotation_pool = ranked_entries[rising_pool_end:]

    # Anti-repetition: gently nudge yesterday's top-3 so the same title doesn't stay permanently glued at #1
    anti_rep: dict[tuple[str, str, int], float] = {}
    prev_day = previous_day_key(day_key)
    if prev_day and len(core_pool) >= 4:
        prev_core = _compute_core_ranking(core_pool, prev_day)
        if prev_core:
            anti_rep[prev_core[0][2]] = 5.5
        for runner_up in prev_core[1:3]:
            anti_rep[runner_up[2]] = 2.5

    core_ranked = _compute_core_ranking(core_pool, day_key, anti_rep_penalties=anti_rep)
    rising_ranked = sorted(
        rising_pool,
        key=lambda e: (
            -(e[0] + _daily_rotation_unit(day_key, e[2]) * 14.0),
            e[1],
            -(int(e[3].get("id") or 0)),
        ),
    )
    rotation_ranked = sorted(
        rotation_pool,
        key=lambda e: (
            -(e[0] * 0.40 + _daily_rotation_unit(day_key, e[2]) * 28.0),
            e[1],
            -(int(e[3].get("id") or 0)),
        ),
    )

    queues: dict[str, list[tuple[float, int, tuple[str, str, int], dict[str, Any]]]] = {
        "core": core_ranked,
        "rising": rising_ranked,
        "rotation": rotation_ranked,
    }
    cursors = {"core": 0, "rising": 0, "rotation": 0}
    fallback_order = ("core", "rising", "rotation")

    selected: list[tuple[float, int, tuple[str, str, int], dict[str, Any]]] = []
    slot = 0
    while len(selected) < limit:
        preferred = _DAILY_TIER_PATTERN[slot % len(_DAILY_TIER_PATTERN)]
        slot += 1
        picked = None
        if cursors[preferred] < len(queues[preferred]):
            picked = queues[preferred][cursors[preferred]]
            cursors[preferred] += 1
        else:
            for alt in fallback_order:
                if cursors[alt] < len(queues[alt]):
                    picked = queues[alt][cursors[alt]]
                    cursors[alt] += 1
                    break
        if picked is None:
            break
        selected.append(picked)

    return selected


def _deduplicate_and_rank(
    scored_rows: list[tuple[float, dict[str, Any]]],
    limit: int,
    day_key: Optional[str] = None,
) -> list[dict[str, Any]]:
    """
    Deduplicate across all sources by canonical normalized (title, year, is_series).
    Excludes animated and unplayable rows.
    Applies controlled deterministic daily rotation when `day_key` is provided.
    """
    rc = _rc()
    dedup: dict[tuple[str, str, int], tuple[float, int, tuple[str, str, int], dict[str, Any]]] = {}
    for score, row in scored_rows:
        if not is_discovery_eligible(row):
            continue
        if row.get("source") == "movies7" and rc.is_movie_available_on_primary_sources(row.get("title"), row.get("year")):
            continue
        nt = rc._normalized_title(row.get("title")) or f"id:{row.get('id')}"
        yr = str(row.get("year") or "").strip()
        is_s = 1 if row.get("is_series") else 0
        key = (nt, yr, is_s)
        prio = rc._source_priority(row.get("source"))

        existing = dedup.get(key)
        if existing is None:
            dedup[key] = (score, prio, key, row)
        else:
            prev_score, prev_prio, _, _ = existing
            if score > prev_score + 1.5 or (abs(score - prev_score) <= 1.5 and prio < prev_prio):
                dedup[key] = (max(score, prev_score), min(prio, prev_prio), key, row)

    ordered = sorted(
        dedup.values(),
        key=lambda e: (-e[0], e[1], -(int(e[3].get("id") or 0))),
    )
    if day_key:
        ordered = _apply_daily_rotation(ordered, limit=limit, day_key=day_key)
    else:
        ordered = ordered[:limit]
    return [rc._format_row(row) for _, _, _, row in ordered]


def get_trending_titles(
    limit: int = DEFAULT_TRENDING_LIMIT,
    window_days: int = 14,
    *,
    date_key: Optional[str] = None,
    now_ts: Optional[int] = None,
) -> dict[str, Any]:
    """
    Return bounded daily-rotating Trending Now items (1..50), cached as a daily snapshot
    (`TRENDING_REFRESH_INTERVAL`). Always computes the full 50-title daily snapshot first,
    then slices `[:limit]` so `limit=18` matches the first 18 items of `limit=50`.
    """
    limit = min(MAX_TRENDING_LIMIT, max(1, int(limit)))
    window_days = min(90, max(1, int(window_days)))
    day_key = get_trending_day_key(date_key)
    cache_key = ("trending", window_days, day_key)

    if now_ts is None:
        cached = _trending_snapshot_cache.get(cache_key)
        if cached is not None:
            sliced = cached["items"][:limit]
            return {
                "items": sliced,
                "total": len(sliced),
                "mode": cached["mode"],
                "is_fallback": cached["is_fallback"],
            }

    effective_now = int(now_ts if now_ts is not None else time.time())
    mode = "fallback_trending"
    is_fallback = True
    items: list[dict[str, Any]] = []
    pool_limit = MAX_TRENDING_LIMIT

    rc = _rc()
    with rc.get_db_connection() as conn:
        # 1. Real aggregate viewer activity (when viewer_activity table exists and has events)
        activity_scores: dict[int, float] = {}
        if _has_activity_table(conn):
            activity_scores = _score_from_activity(conn, window_days=window_days, now_ts=effective_now)

        if activity_scores:
            top_ids = [
                mid for mid, _ in sorted(activity_scores.items(), key=lambda kv: -kv[1])[: pool_limit * 4]
            ]
            placeholders = ",".join("?" for _ in top_ids)
            rows = conn.execute(
                f"""
                SELECT * FROM movies
                WHERE id IN ({placeholders})
                  AND title IS NOT NULL AND title != ''
                  AND (COALESCE(poster, poster_url, '') != '' AND poster NOT LIKE '%logo.png%')
                  AND ({rc.ADULT_EXCLUSION_SQL})
                  AND ({ANIMATION_EXCLUSION_SQL})
                """,
                top_ids,
            ).fetchall()
            scored_act = [(activity_scores[int(r["id"])], dict(r)) for r in rows]
            # Keep activity-driven order primary (do not scramble small activity sets)
            items = _deduplicate_and_rank(scored_act, limit=pool_limit, day_key=None)
            if len(items) >= min(limit, 4):
                mode = "activity"
                is_fallback = False

        # 2. Deterministic catalogue-signal trending (bounded queries, recent releases + fresh additions)
        if len(items) < pool_limit:
            existing_keys = {
                (rc._normalized_title(m.get("title")), str(m.get("year") or "").strip(), 1 if m.get("is_series") else 0)
                for m in items
            }
            recent_cutoff = effective_now - (45 * 86400)
            candidate_rows = conn.execute(
                f"""
                SELECT * FROM movies
                WHERE title IS NOT NULL AND title != ''
                  AND (COALESCE(poster, poster_url, '') != '' AND poster NOT LIKE '%logo.png%')
                  AND ({rc.ADULT_EXCLUSION_SQL})
                  AND ({ANIMATION_EXCLUSION_SQL})
                  AND (
                      CAST(COALESCE(NULLIF(year, ''), '0') AS INT) >= 2023
                      OR COALESCE(first_added_at, updated_at, 0) >= ?
                      OR last_quality_upgrade_at IS NOT NULL
                      OR COALESCE(rating, 0) >= 7.0
                  )
                ORDER BY
                    CASE
                        WHEN CAST(COALESCE(NULLIF(year, ''), '0') AS INT) >= 2024 THEN 0
                        WHEN COALESCE(first_added_at, updated_at, 0) >= ? THEN 1
                        WHEN last_quality_upgrade_at IS NOT NULL THEN 2
                        ELSE 3
                    END ASC,
                    COALESCE(rating, CAST(REPLACE(REPLACE(COALESCE(imdb, ''), 'IMDb: ', ''), '★ ', '') AS REAL), 0) DESC,
                    COALESCE(first_added_at, updated_at, 0) DESC,
                    id DESC
                LIMIT 500
                """,
                (recent_cutoff, recent_cutoff),
            ).fetchall()

            mirror_counts: dict[tuple[str, str], int] = defaultdict(int)
            raw_dicts = [dict(r) for r in candidate_rows]
            for d in raw_dicts:
                mirror_counts[(rc._normalized_title(d.get("title")), str(d.get("year") or "").strip())] += 1

            scored_fb: list[tuple[float, dict[str, Any]]] = []
            for d in raw_dicts:
                nt = rc._normalized_title(d.get("title"))
                yr = str(d.get("year") or "").strip()
                is_s = 1 if d.get("is_series") else 0
                if (nt, yr, is_s) in existing_keys:
                    continue
                mc = mirror_counts[(nt, yr)]
                scored_fb.append((_fallback_trending_score(d, mc, effective_now), d))

            needed = pool_limit - len(items)
            fb_items = _deduplicate_and_rank(scored_fb, limit=needed, day_key=day_key)
            items.extend(fb_items)

    full_result = {
        "items": items[:pool_limit],
        "total": len(items[:pool_limit]),
        "mode": mode,
        "is_fallback": is_fallback,
    }

    if now_ts is None:
        _trending_snapshot_cache.set(cache_key, full_result)

    sliced = full_result["items"][:limit]
    return {
        "items": sliced,
        "total": len(sliced),
        "mode": mode,
        "is_fallback": is_fallback,
    }
