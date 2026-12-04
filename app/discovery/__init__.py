"""CINEMY Homepage Discovery Services (Hero Showcase, Trending Now, Evergreen Picks, Recommended for You)."""
from .trending import get_trending_titles, invalidate_trending_cache
from .popular import (
    get_evergreen,
    get_evergreen_titles,
    get_popular_titles,
    invalidate_evergreen_cache,
    invalidate_popular_cache,
)
from .recommendations import get_recommended_titles, invalidate_recommendations_cache
from .hero import get_hero_titles, invalidate_hero_cache
from .categories import (
    get_animation_titles,
    get_korean_titles,
    invalidate_category_cache,
)


def invalidate_discovery_cache() -> None:
    invalidate_trending_cache()
    invalidate_evergreen_cache()
    invalidate_recommendations_cache()
    invalidate_hero_cache()
    invalidate_category_cache()
    try:
        from ..api.routes_catalog import invalidate_recently_added_cache
        invalidate_recently_added_cache()
    except Exception:
        pass


__all__ = [
    "get_hero_titles",
    "get_trending_titles",
    "get_evergreen_titles",
    "get_evergreen",
    "get_popular_titles",
    "get_recommended_titles",
    "get_korean_titles",
    "get_animation_titles",
    "invalidate_hero_cache",
    "invalidate_trending_cache",
    "invalidate_evergreen_cache",
    "invalidate_popular_cache",
    "invalidate_recommendations_cache",
    "invalidate_category_cache",
    "invalidate_discovery_cache",
]
