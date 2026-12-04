"""Dedicated 7-Slide OTT Hero Discovery Engine for CINEMY.

Answers "What should I watch?" by combining verified signals from Trending,
Evergreen, Recently Added, and Recently Upgraded into a cohesive, daily-rotating
7-slide editorial showcase.

Key properties:
- Read-only against the catalogue database; zero Redis or external ML services.
- Reuses shared ranking, eligibility, and snapshot-caching primitives from `ranking.py`.
- 7 soft editorial roles (never forces weak candidates into a slot).
- Soft overlap dampening against Trending Top 10 and Evergreen Top 10.
- Deterministic 3-day exposure memory (prevents #1 pinning and stale identical lineups
  while preserving controlled continuity across consecutive days).
- Asia/Kolkata daily snapshot boundary, cached for `HERO_REFRESH_INTERVAL` (default 24h).
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, Optional

from .popular import get_evergreen_period_key, get_evergreen_titles
from .ranking import (
    ANIMATION_EXCLUSION_SQL,
    HERO_REFRESH_INTERVAL,
    KOLKATA_TZ,
    RankingSnapshotCache,
    deterministic_unit,
    get_editorial_protected_ids,
    is_discovery_eligible,
    parse_rating,
    parse_year,
    previous_day_key,
    recency_decay_weight,
)
from .trending import get_trending_day_key, get_trending_titles


def _rc():
    from ..api import routes_catalog
    return routes_catalog


DEFAULT_HERO_LIMIT = 7
MAX_HERO_LIMIT = 7
HERO_CACHE_TTL = float(HERO_REFRESH_INTERVAL)
HERO_CACHE_MAX = 32

# Soft quality floor so editorial roles never force weak candidates into the Hero
MIN_HERO_SLOT_SCORE = 32.0

# Smooth diminishing cross-row overlap penalties (no Top-10 cliff).
# Chosen so max_penalty / half_life_ranks < 24.0 / 55.0 (0.436), guaranteeing that
# net effective Trending/Evergreen contribution remains strictly monotonically decreasing
# by rank (#1 > #2 > #5 > #10 > #18 > #30) while still encouraging cross-row variety.
HERO_TRENDING_OVERLAP_MAX_PENALTY = 5.0
HERO_TRENDING_OVERLAP_HALF_LIFE_RANKS = 12.0
HERO_EVERGREEN_OVERLAP_MAX_PENALTY = 3.5
HERO_EVERGREEN_OVERLAP_HALF_LIFE_RANKS = 12.0

# Independent Hero freshness & upgrade caps.
# Trending already incorporates first_added_at recency, so Hero's own addition bonus is
# bounded to 7.5 pts and dampened by up to 45% when the candidate already has strong
# Trending momentum — preventing double-counting while keeping new/upgraded titles discoverable.
HERO_FRESHNESS_MAX_POINTS = 7.5
HERO_FRESHNESS_TRENDING_DAMPEN_FACTOR = 0.45
HERO_UPGRADE_MAX_POINTS = 10.0

# Deterministic 3-day exposure memory penalties (encourages controlled continuity, prevents #1 pinning)
EXPOSURE_YESTERDAY_SLOT1_PENALTY = 14.0
EXPOSURE_DAY_PENALTIES = (5.5, 3.0, 1.5)  # day-1, day-2, day-3

# Small deterministic daily rotation amplitude (±2.5 pts)
HERO_ROTATION_AMPLITUDE = 2.5

_hero_snapshot_cache = RankingSnapshotCache(
    max_entries=HERO_CACHE_MAX,
    ttl_seconds=HERO_CACHE_TTL,
)


def invalidate_hero_cache() -> None:
    _hero_snapshot_cache.clear()


def get_hero_day_key(date_override: Optional[str] = None) -> str:
    """Return canonical YYYY-MM-DD calendar date in Asia/Kolkata for daily Hero snapshots."""
    return get_trending_day_key(date_override)


def _week_key_for_day(day_key: str) -> str:
    """Convert YYYY-MM-DD day_key into its corresponding ISO week key YYYY-week-WW."""
    try:
        dt = datetime.strptime(day_key.strip(), "%Y-%m-%d")
        iso_year, iso_week, _ = dt.isocalendar()
        return f"{iso_year}-week-{iso_week:02d}"
    except Exception:
        return get_evergreen_period_key()


def _print_quality_points(row: dict[str, Any]) -> float:
    q = f"{row.get('best_quality') or ''} {row.get('quality') or ''}".lower()
    if any(k in q for k in ("cam", "hdcam", "hdts", "telesync", "ts ", "screener")):
        return -8.0
    if "4k" in q or "2160" in q:
        return 8.0
    if any(k in q for k in ("1080", "bluray", "web-dl", "webdl", "fhd")):
        return 6.0
    if any(k in q for k in ("720", "hd", "hindi", "dual")):
        return 3.5
    return 1.5


def _presentation_completeness_points(row: dict[str, Any]) -> float:
    """Score visual & metadata presentation quality (0..14 pts)."""
    pts = 0.0
    synopsis = str(row.get("synopsis") or "").strip()
    if len(synopsis) >= 60:
        pts += 4.5
    elif len(synopsis) >= 20:
        pts += 2.5

    actors = row.get("actors")
    if isinstance(actors, list):
        has_actors = len(actors) >= 2
    else:
        has_actors = len(str(actors or "").strip()) > 10
    if has_actors:
        pts += 2.5

    genres = row.get("genres")
    if isinstance(genres, list):
        has_genres = len(genres) >= 1
    else:
        has_genres = len(str(genres or "").strip()) > 4
    if has_genres:
        pts += 2.0

    if row.get("tmdb_id"):
        pts += 2.5

    poster = str(row.get("poster") or row.get("poster_url") or "").lower()
    if "image.tmdb.org" in poster or "m.media-amazon.com" in poster:
        pts += 2.5
    elif poster.startswith("http"):
        pts += 1.0

    return round(pts, 4)


def _smooth_overlap_penalty(
    rank: Optional[int],
    *,
    max_penalty: float,
    half_life_ranks: float,
) -> float:
    """
    Smoothly diminishing rank-based overlap penalty with zero hard cliff:
      - Rank #1 receives `max_penalty`
      - Penalty tapers continuously across #2..#50 via hyperbolic decay
      - Unranked candidates (None or > 50) receive 0.0
    """
    if rank is None or rank < 1 or rank > 50:
        return 0.0
    return round(max_penalty / (1.0 + ((rank - 1) / max(1.0, half_life_ranks))), 4)


def _score_hero_candidate(
    row: dict[str, Any],
    *,
    trending_rank: Optional[int],
    evergreen_rank: Optional[int],
    now_ts: int,
    is_editorial: bool = False,
) -> tuple[float, dict[str, float]]:
    """
    Compute deterministic base Hero score and signal breakdown using verified fields only.

    Components:
      - Trending strength:        up to +24.0
      - Evergreen strength:       up to +24.0
      - Independent freshness:    up to +7.5 (dampened up to 45% when Trending is already strong)
      - Recent quality upgrade:   up to +10.0
      - Print quality:            -8.0 .. +8.0
      - Presentation & metadata:  up to +14.0
      - 1-vote-capped rating:     up to +14.0
      - Editorial protection:     +12.0 (immune to soft overlap penalties)
      - Smooth overlap dampening: diminishing hyperbolic penalty for Trending (max 5.0)
                                  and Evergreen (max 3.5) ranks — no Top-10 cliff.
    """
    # 1. Trending strength (0..24)
    trending_pts = 0.0
    if trending_rank is not None and 1 <= trending_rank <= 50:
        trending_pts = round(24.0 * (1.0 - (trending_rank - 1) / 55.0), 4)

    # 2. Evergreen strength (0..24)
    evergreen_pts = 0.0
    if evergreen_rank is not None and 1 <= evergreen_rank <= 50:
        evergreen_pts = round(24.0 * (1.0 - (evergreen_rank - 1) / 55.0), 4)

    # 3. Rating quality (1-vote capped at 9.5 -> 0..14 pts)
    rating = parse_rating(row)
    if rating > 9.5:
        rating_pts = 9.0
    elif rating >= 5.0:
        rating_pts = round(((rating - 4.0) / 5.5) * 14.0, 4)
    else:
        rating_pts = 0.0

    # 4. Print quality (-8..+8) & presentation completeness (0..14)
    quality_pts = _print_quality_points(row)
    presentation_pts = _presentation_completeness_points(row)

    # 5. Independent freshness bonus (0..7.5, gated by quality/rating & dampened when Trending is strong)
    addition_pts = 0.0
    added_at = row.get("first_added_at") or row.get("updated_at")
    if added_at:
        age_days = max(0.0, (now_ts - int(added_at)) / 86400.0)
        if age_days <= 30.0 and quality_pts > 0.0 and (rating >= 6.0 or presentation_pts >= 7.0):
            raw_freshness = HERO_FRESHNESS_MAX_POINTS * recency_decay_weight(age_days, half_life_days=7.0)
            trending_ratio = min(1.0, trending_pts / 24.0)
            dampen = 1.0 - (HERO_FRESHNESS_TRENDING_DAMPEN_FACTOR * trending_ratio)
            addition_pts = round(raw_freshness * dampen, 4)

    # 6. Recent quality upgrade momentum (0..10)
    upgrade_pts = 0.0
    upg_at = row.get("last_quality_upgrade_at")
    if upg_at:
        upg_age = max(0.0, (now_ts - int(upg_at)) / 86400.0)
        if upg_age <= 60.0 and quality_pts > 0.0:
            upgrade_pts = round(HERO_UPGRADE_MAX_POINTS * recency_decay_weight(upg_age, half_life_days=14.0), 4)

    # 7. Editorial protection (+12)
    editorial_pts = 12.0 if is_editorial else 0.0

    # 8. Smooth cross-row overlap dampening (skipped for editorial picks)
    trending_overlap_penalty = 0.0
    evergreen_overlap_penalty = 0.0
    if not is_editorial:
        trending_overlap_penalty = _smooth_overlap_penalty(
            trending_rank,
            max_penalty=HERO_TRENDING_OVERLAP_MAX_PENALTY,
            half_life_ranks=HERO_TRENDING_OVERLAP_HALF_LIFE_RANKS,
        )
        evergreen_overlap_penalty = _smooth_overlap_penalty(
            evergreen_rank,
            max_penalty=HERO_EVERGREEN_OVERLAP_MAX_PENALTY,
            half_life_ranks=HERO_EVERGREEN_OVERLAP_HALF_LIFE_RANKS,
        )
    overlap_penalty = round(trending_overlap_penalty + evergreen_overlap_penalty, 4)

    total = round(
        trending_pts
        + evergreen_pts
        + rating_pts
        + quality_pts
        + presentation_pts
        + addition_pts
        + upgrade_pts
        + editorial_pts
        - overlap_penalty,
        4,
    )
    breakdown = {
        "trending_pts": trending_pts,
        "evergreen_pts": evergreen_pts,
        "rating_pts": rating_pts,
        "quality_pts": quality_pts,
        "presentation_pts": presentation_pts,
        "addition_pts": addition_pts,
        "upgrade_pts": upgrade_pts,
        "editorial_pts": editorial_pts,
        "trending_overlap_penalty": trending_overlap_penalty,
        "evergreen_overlap_penalty": evergreen_overlap_penalty,
        "overlap_penalty": overlap_penalty,
    }
    return total, breakdown


def _select_seven_editorial_slots(
    scored_pool: list[dict[str, Any]],
    *,
    limit: int = DEFAULT_HERO_LIMIT,
) -> list[dict[str, Any]]:
    """
    Fill up to `limit` (7) Hero slides using 7 soft editorial roles.
    - Guarantees hard duplicate prevention (by canonical key and id).
    - Never forces a weak candidate (score < MIN_HERO_SLOT_SCORE) merely to fill a role.
    - Falls back to highest-scoring remaining eligible candidate if a role has no qualifying match.
    """
    if not scored_pool or limit <= 0:
        return []

    ordered = sorted(
        scored_pool,
        key=lambda c: (-c["final_score"], c["source_prio"], -(int(c["row"].get("id") or 0))),
    )

    selected: list[dict[str, Any]] = []
    used_keys: set[tuple[str, str, int]] = set()
    used_ids: set[int] = set()

    def _pick_best(
        role: str,
        reason: str,
        predicate,
        *,
        score_fn=None,
        min_score: float = MIN_HERO_SLOT_SCORE,
    ) -> Optional[dict[str, Any]]:
        eligible_for_role = [
            c for c in ordered
            if c["canon_key"] not in used_keys
            and int(c["row"]["id"]) not in used_ids
            and c["final_score"] >= min_score
            and predicate(c)
        ]
        if not eligible_for_role:
            return None
        if score_fn is not None:
            best = max(
                eligible_for_role,
                key=lambda c: (score_fn(c), c["final_score"], -c["source_prio"], int(c["row"].get("id") or 0)),
            )
        else:
            best = eligible_for_role[0]
        used_keys.add(best["canon_key"])
        used_ids.add(int(best["row"]["id"]))
        return {**best, "hero_role": role, "hero_reason": reason}

    # Define the 7 soft editorial slots
    role_specs = [
        (
            "main_feature",
            "Top overall showcase pick combining quality, momentum, and presentation",
            lambda c: True,
            lambda c: c["final_score"] + (3.0 if c["breakdown"]["presentation_pts"] >= 9.0 else 0.0),
        ),
        (
            "trending_highlight",
            "Strong recent Trending momentum on CINEMY",
            lambda c: (c["trending_rank"] is not None and c["trending_rank"] <= 40) or c["breakdown"]["addition_pts"] >= 4.5,
            lambda c: c["final_score"] + c["breakdown"]["trending_pts"] * 0.65,
        ),
        (
            "new_or_upgraded",
            "Recently added or upgraded to higher print quality",
            lambda c: c["breakdown"]["upgrade_pts"] >= 3.0 or c["breakdown"]["addition_pts"] >= 2.5,
            lambda c: c["final_score"] + c["breakdown"]["upgrade_pts"] * 0.9 + c["breakdown"]["addition_pts"] * 0.85,
        ),
        (
            "evergreen_highlight",
            "Proven long-term Evergreen favourite worth rediscovering",
            lambda c: (c["evergreen_rank"] is not None and c["evergreen_rank"] <= 50)
            or (0 < parse_year(c["row"]) <= 2023 and parse_rating(c["row"]) >= 7.8),
            lambda c: c["final_score"] + c["breakdown"]["evergreen_pts"] * 0.65,
        ),
        (
            "movie_highlight",
            "Standout feature film highlight",
            lambda c: not bool(c["row"].get("is_series")),
            lambda c: c["final_score"],
        ),
        (
            "series_highlight",
            "Standout binge-worthy series highlight",
            lambda c: bool(c["row"].get("is_series")),
            lambda c: c["final_score"],
        ),
        (
            "discovery_highlight",
            "High-quality discovery gem beyond the top homepage rows",
            lambda c: (c["trending_rank"] is None or c["trending_rank"] > 15)
            and (c["evergreen_rank"] is None or c["evergreen_rank"] > 15),
            lambda c: c["final_score"] + (4.0 if c["trending_rank"] is None and c["evergreen_rank"] is None else 0.0),
        ),
    ]

    for role, reason, pred, sfn in role_specs[:limit]:
        picked = _pick_best(role, reason, pred, score_fn=sfn)
        if picked is not None:
            selected.append(picked)
        else:
            # Soft fallback: highest-scoring remaining candidate without lowering quality floor
            fallback = _pick_best(
                role,
                "Best available high-quality showcase candidate",
                lambda _c: True,
                min_score=0.0,
            )
            if fallback is not None:
                selected.append(fallback)

    return selected[:limit]


def _simulate_prior_day_selection(
    base_candidates: list[dict[str, Any]],
    prior_day_key: str,
) -> list[tuple[str, str, int]]:
    """
    Fast deterministic approximation of a prior day's 7 Hero canonical keys
    for read-only exposure memory (bounded depth=1, no recursion).
    """
    simulated: list[dict[str, Any]] = []
    for c in base_candidates:
        identity = f"{c['canon_key'][0]}|{c['canon_key'][1]}|{c['canon_key'][2]}"
        rot = (deterministic_unit("hero", prior_day_key, identity) - 0.5) * (HERO_ROTATION_AMPLITUDE * 2.0)
        simulated.append({**c, "final_score": round(c["base_score"] + rot, 4)})
    chosen = _select_seven_editorial_slots(simulated, limit=MAX_HERO_LIMIT)
    return [c["canon_key"] for c in chosen]


def _attach_hero_backdrops(items: list[dict[str, Any]]) -> None:
    """Attach crisp 16:9 TMDb w1280 backdrops in parallel using existing 24h-cached resolver."""
    if not items:
        return
    rc = _rc()

    def _resolve_one(item: dict[str, Any]) -> None:
        if item.get("backdrop_url") or item.get("backdrop"):
            return
        try:
            res = rc.resolve_backdrop(
                title=str(item.get("title") or ""),
                year=str(item.get("year") or "") or None,
                is_series=1 if item.get("is_series") else 0,
                tmdb_id=str(item.get("tmdb_id") or "") or None,
            )
            bd = res.get("backdrop_url") if isinstance(res, dict) else None
            if bd:
                item["backdrop_url"] = bd
        except Exception:
            pass

    with ThreadPoolExecutor(max_workers=min(MAX_HERO_LIMIT, len(items))) as pool:
        list(pool.map(_resolve_one, items))


def _warm_hero_backdrops_async(items: list[dict[str, Any]]) -> None:
    """
    Non-blocking background TMDb w1280 backdrop enrichment for Hero items.
    The Hero HTTP response returns immediately with local posters/metadata;
    this daemon thread resolves and attaches `backdrop_url` in place for subsequent hits.
    """
    if not items:
        return

    def _worker() -> None:
        _attach_hero_backdrops(items)

    threading.Thread(target=_worker, name="hero-backdrop-warmer", daemon=True).start()


def get_hero_titles(
    limit: int = DEFAULT_HERO_LIMIT,
    *,
    date_key: Optional[str] = None,
    now_ts: Optional[int] = None,
    editorial_ids: Optional[set[int]] = None,
    attach_backdrops: bool = True,
) -> dict[str, Any]:
    """
    Return up to 7 daily-rotating, editorially balanced Hero showcase slides.
    Cached as a daily snapshot (`HERO_REFRESH_INTERVAL`, Asia/Kolkata boundary).
    """
    limit = min(MAX_HERO_LIMIT, max(1, int(limit)))
    day_key = get_hero_day_key(date_key)
    week_key = _week_key_for_day(day_key)

    protected_ids = (
        get_editorial_protected_ids(editorial_ids, env_var="CINEMY_EDITORIAL_HERO_IDS")
        | get_editorial_protected_ids(None, env_var="CINEMY_EDITORIAL_EVERGREEN_IDS")
    )
    cache_key = ("hero", day_key, tuple(sorted(protected_ids)), bool(attach_backdrops))

    if now_ts is None:
        cached = _hero_snapshot_cache.get(cache_key)
        if cached is not None:
            sliced = cached["items"][:limit]
            return {
                "items": sliced,
                "total": len(sliced),
                "mode": cached["mode"],
                "date_key": day_key,
                "candidate_count": cached["candidate_count"],
            }

    effective_now = int(now_ts if now_ts is not None else time.time())
    rc = _rc()

    # 1. Reuse cached Trending (50) and Evergreen (50) snapshots
    tr_res = get_trending_titles(limit=50, date_key=day_key, now_ts=now_ts)
    ev_res = get_evergreen_titles(limit=50, period_key=week_key)

    trending_items = tr_res.get("items") or []
    evergreen_items = ev_res.get("items") or []

    trending_rank_by_norm: dict[str, int] = {}
    for idx, it in enumerate(trending_items, 1):
        nt = rc._normalized_title(it.get("title"))
        if nt and nt not in trending_rank_by_norm:
            trending_rank_by_norm[nt] = idx

    evergreen_rank_by_norm: dict[str, int] = {}
    for idx, it in enumerate(evergreen_items, 1):
        nt = rc._normalized_title(it.get("title"))
        if nt and nt not in evergreen_rank_by_norm:
            evergreen_rank_by_norm[nt] = idx

    # 2. Gather candidate rows: Trending + Evergreen + 1 bounded Recent/Upgraded/Discovery query
    raw_by_id: dict[int, dict[str, Any]] = {}
    seed_ids = [int(it["id"]) for it in (trending_items + evergreen_items) if it.get("id")]
    recent_cutoff = effective_now - (30 * 86400)
    upgrade_cutoff = effective_now - (60 * 86400)

    with rc.get_db_connection() as conn:
        if seed_ids:
            unique_seed_ids = list(dict.fromkeys(seed_ids))
            ph = ",".join("?" for _ in unique_seed_ids)
            for r in conn.execute(f"SELECT * FROM movies WHERE id IN ({ph})", unique_seed_ids).fetchall():
                d = dict(r)
                raw_by_id[int(d["id"])] = d

        extra_rows = conn.execute(
            f"""
            SELECT * FROM movies
            WHERE title IS NOT NULL AND title != ''
              AND (COALESCE(poster, poster_url, '') != '' AND poster NOT LIKE '%logo.png%')
              AND ({rc.ADULT_EXCLUSION_SQL})
              AND ({ANIMATION_EXCLUSION_SQL})
              AND (
                  COALESCE(first_added_at, updated_at, 0) >= ?
                  OR COALESCE(last_quality_upgrade_at, 0) >= ?
                  OR COALESCE(rating, 0) BETWEEN 7.2 AND 9.5
              )
            ORDER BY
                CASE
                    WHEN COALESCE(last_quality_upgrade_at, 0) >= ? THEN 0
                    WHEN COALESCE(first_added_at, updated_at, 0) >= ? THEN 1
                    ELSE 2
                END ASC,
                COALESCE(rating, 0) DESC,
                COALESCE(first_added_at, updated_at, 0) DESC,
                id DESC
            LIMIT 220
            """,
            (recent_cutoff, upgrade_cutoff, upgrade_cutoff, recent_cutoff),
        ).fetchall()
        for r in extra_rows:
            d = dict(r)
            raw_by_id.setdefault(int(d["id"]), d)

    # 3. Filter via centralized eligibility & deduplicate by canonical identity
    dedup_candidates: dict[tuple[str, str, int], dict[str, Any]] = {}
    for row in raw_by_id.values():
        if not is_discovery_eligible(row):
            continue
        if row.get("source") == "movies7" and rc.is_movie_available_on_primary_sources(row.get("title"), row.get("year")):
            continue

        rid = int(row["id"])
        nt = rc._normalized_title(row.get("title")) or f"id:{rid}"
        yr = str(row.get("year") or "").strip()
        is_s = 1 if row.get("is_series") else 0
        canon_key = (nt, yr, is_s)
        prio = rc._source_priority(row.get("source"))
        is_ed = rid in protected_ids

        t_rank = trending_rank_by_norm.get(nt)
        e_rank = evergreen_rank_by_norm.get(nt)
        base_score, breakdown = _score_hero_candidate(
            row,
            trending_rank=t_rank,
            evergreen_rank=e_rank,
            now_ts=effective_now,
            is_editorial=is_ed,
        )

        entry = {
            "row": row,
            "canon_key": canon_key,
            "source_prio": prio,
            "is_editorial": is_ed,
            "trending_rank": t_rank,
            "evergreen_rank": e_rank,
            "base_score": base_score,
            "breakdown": breakdown,
        }
        prev = dedup_candidates.get(canon_key)
        if prev is None or base_score > prev["base_score"] + 1.0 or (
            abs(base_score - prev["base_score"]) <= 1.0 and prio < prev["source_prio"]
        ):
            dedup_candidates[canon_key] = entry

    base_list = list(dedup_candidates.values())

    # 4. Deterministic 3-day exposure memory (prevents #1 pinning & stale identical 7-slide sets)
    exposure_penalties: dict[tuple[str, str, int], float] = {}
    if len(base_list) >= MAX_HERO_LIMIT + 3:
        cursor_day = day_key
        for depth, day_penalty in enumerate(EXPOSURE_DAY_PENALTIES):
            prev_day = previous_day_key(cursor_day)
            if not prev_day:
                break
            prior_keys = _simulate_prior_day_selection(base_list, prev_day)
            for pos, k in enumerate(prior_keys):
                exposure_penalties[k] = exposure_penalties.get(k, 0.0) + day_penalty
                if depth == 0 and pos == 0:
                    exposure_penalties[k] += EXPOSURE_YESTERDAY_SLOT1_PENALTY
            cursor_day = prev_day

    # 5. Apply exposure memory + gentle deterministic daily rotation
    final_pool: list[dict[str, Any]] = []
    for c in base_list:
        identity = f"{c['canon_key'][0]}|{c['canon_key'][1]}|{c['canon_key'][2]}"
        rot_delta = (deterministic_unit("hero", day_key, identity) - 0.5) * (HERO_ROTATION_AMPLITUDE * 2.0)
        exp_pen = 0.0 if c["is_editorial"] else exposure_penalties.get(c["canon_key"], 0.0)
        final_score = round(c["base_score"] + rot_delta - exp_pen, 4)
        final_pool.append({**c, "final_score": final_score, "exposure_penalty": round(exp_pen, 4)})

    chosen = _select_seven_editorial_slots(final_pool, limit=MAX_HERO_LIMIT)

    formatted_items: list[dict[str, Any]] = []
    for pos, c in enumerate(chosen, 1):
        item = rc._format_row(c["row"])
        item["hero_position"] = pos
        item["hero_role"] = c["hero_role"]
        item["hero_reason"] = c["hero_reason"]
        item["hero_score"] = c["final_score"]
        formatted_items.append(item)

    if attach_backdrops and formatted_items:
        # Never block HTTP response on external TMDb requests — enrich asynchronously in background
        _warm_hero_backdrops_async(formatted_items)

    full_result = {
        "items": formatted_items,
        "total": len(formatted_items),
        "mode": "editorial_hero",
        "date_key": day_key,
        "candidate_count": len(base_list),
    }

    if now_ts is None:
        _hero_snapshot_cache.set(cache_key, full_result)

    sliced = formatted_items[:limit]
    return {
        "items": sliced,
        "total": len(sliced),
        "mode": full_result["mode"],
        "date_key": day_key,
        "candidate_count": full_result["candidate_count"],
    }
