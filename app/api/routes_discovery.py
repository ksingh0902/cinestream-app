"""Homepage Discovery API endpoints: Trending Now & Recommended for You."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException, Path, Query, Request

from ..discovery.categories import (
    DEFAULT_CATEGORY_LIMIT,
    MAX_CATEGORY_LIMIT,
    get_animation_titles,
    get_korean_titles,
)
from ..discovery.hero import (
    DEFAULT_HERO_LIMIT,
    MAX_HERO_LIMIT,
    get_hero_titles,
)
from ..discovery.popular import (
    DEFAULT_EVERGREEN_LIMIT,
    MAX_EVERGREEN_LIMIT,
    get_evergreen_titles,
)
from ..discovery.recommendations import (
    DEFAULT_REC_LIMIT,
    MAX_REC_LIMIT,
    MAX_SEED_IDS,
    get_recommended_titles,
)
from ..discovery.related import (
    DEFAULT_RELATED_LIMIT,
    MAX_RELATED_LIMIT,
    get_related_titles,
)
from ..discovery.trailers import get_official_trailer
from ..discovery.trending import (
    DEFAULT_TRENDING_LIMIT,
    MAX_TRENDING_LIMIT,
    get_trending_titles,
)

router = APIRouter()


def _parse_id_csv(raw: Optional[str]) -> list[int]:
    if not raw:
        return []
    out: list[int] = []
    for part in raw.split(","):
        part = part.strip()
        if part.isdigit():
            val = int(part)
            if val > 0:
                out.append(val)
                if len(out) >= MAX_SEED_IDS:
                    break
    return out


def _resolve_authenticated_viewer_key(request: Request) -> str:
    """
    Resolve viewer identity strictly from the server-side auth session attached by
    PrivateAccessMiddleware. Never trusts a client-supplied user_id.
    """
    session = getattr(request.state, "session", None)
    if not isinstance(session, dict):
        raise HTTPException(status_code=401, detail="Authentication required")
    username = str(session.get("username") or "").strip()
    role = str(session.get("role") or "viewer").strip()
    if not username:
        user_obj = getattr(request.state, "user", None)
        if isinstance(user_obj, dict):
            username = str(user_obj.get("username") or "").strip()
            role = str(user_obj.get("role") or role).strip()
    if not username:
        raise HTTPException(status_code=401, detail="Authentication required")
    return f"{role.lower()}:{username.lower()}"


@router.get("/api/discovery/hero")
def discovery_hero(
    limit: int = Query(default=DEFAULT_HERO_LIMIT, ge=1, le=MAX_HERO_LIMIT),
):
    """Dedicated 7-slide OTT Hero discovery showcase (daily snapshot, bounded 1..7)."""
    return get_hero_titles(limit=limit)


@router.get("/api/discovery/trending")
def discovery_trending(
    limit: int = Query(default=DEFAULT_TRENDING_LIMIT, ge=1, le=MAX_TRENDING_LIMIT),
    window_days: int = Query(default=14, ge=1, le=90),
):
    """Aggregate Trending Now discovery row (bounded 1..50, default 50)."""
    return get_trending_titles(limit=limit, window_days=window_days)


@router.get("/api/discovery/evergreen")
def discovery_evergreen(
    limit: int = Query(default=DEFAULT_EVERGREEN_LIMIT, ge=1, le=MAX_EVERGREEN_LIMIT),
    exclude_ids: Optional[str] = Query(default=None, max_length=1024),
):
    """Evergreen Picks discovery row (bounded 1..50, default 50, year-independent, excludes animation)."""
    return get_evergreen_titles(limit=limit, exclude_ids=_parse_id_csv(exclude_ids))


@router.get("/api/discovery/popular")
def discovery_popular(
    limit: int = Query(default=DEFAULT_EVERGREEN_LIMIT, ge=1, le=MAX_EVERGREEN_LIMIT),
    exclude_ids: Optional[str] = Query(default=None, max_length=1024),
):
    """Backwards-compatible alias for Evergreen Picks (bounded 1..50, default 50)."""
    return get_evergreen_titles(limit=limit, exclude_ids=_parse_id_csv(exclude_ids))


@router.get("/api/discovery/recommended")
def discovery_recommended(
    request: Request,
    limit: int = Query(default=DEFAULT_REC_LIMIT, ge=1, le=MAX_REC_LIMIT),
    seed_ids: Optional[str] = Query(default=None, max_length=512),
    exclude_ids: Optional[str] = Query(default=None, max_length=512),
):
    """
    Personalized Recommended for You discovery row scoped strictly to the
    authenticated viewer's server-side session identity.
    """
    viewer_key = _resolve_authenticated_viewer_key(request)
    return get_recommended_titles(
        viewer_key,
        limit=limit,
        seed_ids=_parse_id_csv(seed_ids),
        exclude_ids=_parse_id_csv(exclude_ids),
    )


@router.get("/api/movie/{movie_id}/related")
def movie_related(
    movie_id: int = Path(..., ge=1),
    limit: int = Query(default=DEFAULT_RELATED_LIMIT, ge=1, le=MAX_RELATED_LIMIT),
):
    """Franchise-aware related titles for a movie or series detail page."""
    result = get_related_titles(movie_id=movie_id, limit=limit)
    if result is None:
        raise HTTPException(status_code=404, detail="Movie not found")
    return result


@router.get("/api/movie/{movie_id}/trailer")
def movie_trailer(movie_id: int = Path(..., ge=1)):
    """Official YouTube trailer lookup for a movie or series detail page."""
    result = get_official_trailer(movie_id=movie_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Movie not found")
    return result


@router.get("/api/discovery/korean")
def discovery_korean(
    limit: int = Query(default=DEFAULT_CATEGORY_LIMIT, ge=1, le=MAX_CATEGORY_LIMIT),
    page: int = Query(default=1, ge=1),
    series: Optional[int] = Query(default=None, ge=0, le=1),
    sort: str = Query(default="featured", max_length=32),
):
    """Dedicated Korean discovery section & paginated See All feed (default 30/page)."""
    return get_korean_titles(limit=limit, page=page, series=series, sort=sort)


@router.get("/api/discovery/animation")
def discovery_animation(
    limit: int = Query(default=DEFAULT_CATEGORY_LIMIT, ge=1, le=MAX_CATEGORY_LIMIT),
    page: int = Query(default=1, ge=1),
    series: Optional[int] = Query(default=None, ge=0, le=1),
    subcategory: Optional[str] = Query(default=None, max_length=24),
    sort: str = Query(default="featured", max_length=32),
):
    """Dedicated Animation discovery section & paginated See All feed (default 30/page)."""
    return get_animation_titles(
        limit=limit,
        page=page,
        series=series,
        subcategory=subcategory,
        sort=sort,
    )
