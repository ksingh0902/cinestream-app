"""Tests for consistent global provider priority and deterministic selection."""
from __future__ import annotations

import itertools

from app.api.routes_catalog import (
    PROVIDER_PRIORITY_ORDER,
    _group_ordered_editions,
    _normalize_source_key,
    _source_priority,
)
from app.api.routes_stream import _prioritize_stream_servers


def _row(
    movie_id: int,
    source: str,
    *,
    title: str = "King",
    year: str = "2026",
    quality: str = "720p",
    updated_at: int = 100,
    watch_url: str | None = "https://example.com/watch",
) -> dict:
    item = {
        "id": movie_id,
        "title": title,
        "year": year,
        "source": source,
        "quality": quality,
        "updated_at": updated_at,
    }
    if watch_url is not None:
        item["watch_url"] = watch_url
    return item


def test_canonical_provider_priority_order():
    assert PROVIDER_PRIORITY_ORDER == (
        "moviesdrive",
        "yomovies",
        "prmovies",
        "movies7",
        "ask4movie",
        "dooflix",
        "flixmovie",
    )
    ranks = [_source_priority(src) for src in PROVIDER_PRIORITY_ORDER]
    assert ranks == [0, 1, 2, 3, 4, 5, 6]
    assert _source_priority("flixmovie") == 6
    assert _source_priority("unknown_provider") == 7


def test_all_six_providers_selects_moviesdrive():
    items = [
        _row(1, "dooflix", quality="4K"),
        _row(2, "ask4movie", quality="4K"),
        _row(3, "movies7", quality="4K"),
        _row(4, "prmovies", quality="1080p"),
        _row(5, "yomovies", quality="1080p"),
        _row(6, "moviesdrive", quality="720p"),
    ]
    grouped = _group_ordered_editions(items)
    assert len(grouped) == 1
    assert grouped[0]["source"] == "moviesdrive"
    assert grouped[0]["available_source_count"] == 6


def test_missing_moviesdrive_selects_yomovies():
    items = [
        _row(1, "movies7", quality="4K"),
        _row(2, "prmovies", quality="1080p"),
        _row(3, "yomovies", quality="720p"),
        _row(4, "dooflix", quality="4K"),
    ]
    grouped = _group_ordered_editions(items)
    assert grouped[0]["source"] == "yomovies"


def test_missing_moviesdrive_and_yomovies_selects_prmovies():
    items = [
        _row(1, "movies7", quality="4K"),
        _row(2, "ask4movie", quality="4K"),
        _row(3, "dooflix", quality="4K"),
        _row(4, "prmovies", quality="720p"),
    ]
    grouped = _group_ordered_editions(items)
    assert grouped[0]["source"] == "prmovies"


def test_all_preferred_missing_selects_movies7():
    items = [
        _row(1, "dooflix", quality="4K"),
        _row(2, "ask4movie", quality="4K"),
        _row(3, "movies7", quality="720p"),
    ]
    grouped = _group_ordered_editions(items)
    assert grouped[0]["source"] == "movies7"


def test_ask4movie_beats_dooflix_when_higher_tiers_missing():
    items = [
        _row(1, "dooflix", quality="4K"),
        _row(2, "ask4movie", quality="720p"),
    ]
    grouped = _group_ordered_editions(items)
    assert grouped[0]["source"] == "ask4movie"


def test_dooflix_only_selected_as_last_fallback():
    items = [_row(1, "dooflix", quality="720p")]
    grouped = _group_ordered_editions(items)
    assert grouped[0]["source"] == "dooflix"


def test_prmovies_and_provider_aliases_normalize_safely():
    for alias in ("prmovies", "PRMovies", "prmovie", "pr_movies", "pr-movies", "prm"):
        assert _normalize_source_key(alias) == "prmovies"
        assert _source_priority(alias) == 2
    assert _normalize_source_key("ask4movies") == "ask4movie"
    assert _normalize_source_key("duoflix") == "dooflix"
    assert _normalize_source_key("movies_drive") == "moviesdrive"

    # PRMovies alias must still beat Movies7 even with lower quality
    items = [
        _row(1, "movies7", quality="1080p"),
        _row(2, "PRMovies", quality="720p"),
    ]
    grouped = _group_ordered_editions(items)
    assert grouped[0]["id"] == 2


def test_invalid_watch_url_never_beats_valid_fallback():
    items = [
        _row(1, "moviesdrive", quality="1080p", watch_url=""),
        _row(2, "moviesdrive", quality="1080p", watch_url="javascript:alert(1)"),
        _row(3, "movies7", quality="720p", watch_url="https://movies7.example/king"),
    ]
    grouped = _group_ordered_editions(items)
    assert grouped[0]["source"] == "movies7"
    assert grouped[0]["id"] == 3


def test_duplicate_records_within_same_provider_rank_by_quality_updated_at_id():
    items = [
        _row(50, "moviesdrive", quality="720p", updated_at=999),
        _row(20, "moviesdrive", quality="1080p", updated_at=200),
        _row(10, "moviesdrive", quality="1080p", updated_at=500),
        _row(5, "moviesdrive", quality="1080p", updated_at=500),
    ]
    grouped = _group_ordered_editions(items)
    assert len(grouped) == 1
    assert grouped[0]["id"] == 5
    assert grouped[0]["available_source_count"] == 1


def test_ordering_is_deterministic_regardless_of_input_order():
    base = [
        _row(1, "moviesdrive", quality="720p", updated_at=100),
        _row(2, "yomovies", quality="1080p", updated_at=200),
        _row(3, "prmovies", quality="4K", updated_at=300),
        _row(4, "movies7", quality="4K", updated_at=400),
    ]
    for perm in itertools.permutations(base):
        grouped = _group_ordered_editions(list(perm))
        assert grouped[0]["id"] == 1
        assert grouped[0]["source"] == "moviesdrive"


def test_stream_priority_preserves_speedostream_hls_and_playdrive_metadata():
    hls_servers = [
        {"label": "FilmU - Fast HD", "url": "https://embed.filmu.in/movie/123", "kind": "iframe"},
        {"label": "Speedostream HLS", "url": "/proxy/hls?u=https%3A%2F%2Fcdn.example%2Fmaster.m3u8", "kind": "hls"},
        {"label": "Invalid URL", "url": "javascript:void(0)", "kind": "iframe"},
    ]
    primary_hls, ordered_hls = _prioritize_stream_servers(hls_servers, source="yomovies")
    assert primary_hls.startswith("/proxy/hls")
    assert ordered_hls[0]["kind"] == "hls"
    assert len(ordered_hls) == 2

    playdrive_servers = [
        {"label": "FilmU - Fast HD", "url": "https://embed.filmu.in/movie/123", "kind": "iframe"},
        {"label": "PlayDrive - Native HD", "url": "https://playdrive.vip/e/AQGuufQABu_25g", "kind": "iframe"},
        {"label": "VIP - No ADS", "url": "https://embed.vidsrc.si/movie/123", "kind": "iframe"},
    ]
    # Alias normalized to moviesdrive still prioritizes PlayDrive #1
    primary_md, ordered_md = _prioritize_stream_servers(playdrive_servers, source="movies_drive")
    assert primary_md == "https://playdrive.vip/e/AQGuufQABu_25g"
    assert ordered_md[0]["kind"] == "iframe"
    assert len(ordered_md) == 2
    assert all("vidsrc.si" not in s["url"] for s in ordered_md)


def test_moviesdrive_iframe_beats_movies7_direct_hls():
    servers = [
        {"label": "Direct HLS", "url": "/proxy/hls?u=https%3A%2F%2Fm7.example%2Fmaster.m3u8", "kind": "hls", "source": "movies7"},
        {"label": "PlayDrive - Native HD", "url": "https://playdrive.vip/e/abc123", "kind": "iframe", "source": "moviesdrive"},
    ]
    primary, ordered = _prioritize_stream_servers(servers, source="moviesdrive")
    assert primary == "https://playdrive.vip/e/abc123"
    assert len(ordered) == 2


def test_moviesdrive_playdrive_beats_yomovies_hls_when_both_present():
    servers = [
        {"label": "Speedostream HLS", "url": "/proxy/hls?u=https%3A%2F%2Fyo.example%2Fmaster.m3u8", "kind": "hls", "source": "yomovies"},
        {"label": "PlayDrive - Native HD", "url": "https://playdrive.vip/e/abc123", "kind": "iframe", "source": "moviesdrive"},
    ]
    primary, ordered = _prioritize_stream_servers(servers, source="yomovies")
    assert primary == "https://playdrive.vip/e/abc123"
    assert ordered[1]["kind"] == "hls"
    assert len(ordered) == 2


def test_dooflix_direct_hls_never_beats_preferred_providers():
    for preferred_src, preferred_url in (
        ("moviesdrive", "https://playdrive.vip/e/md1"),
        ("yomovies", "https://embed.filmu.in/movie/101"),
        ("prmovies", "https://embed.filmu.in/movie/102"),
    ):
        servers = [
            {"label": "DooFlix Direct HLS", "url": "/proxy/hls?u=https%3A%2F%2Fdf.example%2Fmaster.m3u8", "kind": "hls", "source": "dooflix"},
            {"label": "Preferred Embed", "url": preferred_url, "kind": "iframe", "source": preferred_src},
        ]
        primary, ordered = _prioritize_stream_servers(servers, source=preferred_src)
        assert primary == preferred_url, f"DooFlix HLS should not beat {preferred_src}"
        assert len(ordered) == 2


def test_yomovies_speedostream_hls_beats_yomovies_iframe_alternatives():
    servers = [
        {"label": "VIP - No ADS", "url": "https://embed.vidsrc.si/movie/123", "kind": "iframe", "source": "yomovies"},
        {"label": "FilmU - Fast HD", "url": "https://embed.filmu.in/movie/123", "kind": "iframe", "source": "yomovies"},
        {"label": "Speedostream HLS", "url": "/proxy/hls?u=https%3A%2F%2Fyo.example%2Fmaster.m3u8", "kind": "hls", "source": "yomovies"},
    ]
    primary, ordered = _prioritize_stream_servers(servers, source="yomovies")
    assert primary.startswith("/proxy/hls")
    assert ordered[0]["kind"] == "hls"
    assert len(ordered) == 2
    assert all("vidsrc.si" not in s["url"] for s in ordered)


def test_moviesdrive_playdrive_beats_filmu_and_vip_for_same_provider():
    servers = [
        {"label": "VIP - No ADS", "url": "https://embed.vidsrc.si/movie/123", "kind": "iframe", "source": "moviesdrive"},
        {"label": "FilmU - Fast HD", "url": "https://embed.filmu.in/movie/123", "kind": "iframe", "source": "moviesdrive"},
        {"label": "PlayDrive - Native HD", "url": "https://playdrive.vip/e/md1", "kind": "iframe", "source": "moviesdrive"},
    ]
    primary, ordered = _prioritize_stream_servers(servers, source="moviesdrive")
    assert primary == "https://playdrive.vip/e/md1"
    assert len(ordered) == 2
    assert all("vidsrc.si" not in s["url"] for s in ordered)


def test_operation_safed_sagar_prefers_yomovies_over_ask4movie_and_dooflix():
    rows = [
        {
            "id": 5344,
            "title": "Operation Safed Sagar ..Season 1",
            "year": None,
            "source": "ask4movie",
            "quality": None,
            "watch_url": None,
            "url": "https://fbox.gd/watch/tv-operation-safed-sagar-the-untold-story-of-the-kargil-war-3tp59epr",
            "is_series": 1,
            "updated_at": 1792866645,
        },
        {
            "id": 8816,
            "title": "Operation Safed Sagar (2026) Season 1 (Netflix)",
            "year": "2026",
            "source": "dooflix",
            "quality": "HINDI",
            "watch_url": None,
            "url": "https://dooflix.app/watch/doo-series-525",
            "is_series": 1,
            "updated_at": 1793025015,
        },
        {
            "id": 9512,
            "title": "Operation Safed Sagar ..Season 1",
            "year": None,
            "source": "dooflix",
            "quality": "HD",
            "watch_url": None,
            "url": "https://dooflix.app/watch/doo-series-5384",
            "is_series": 1,
            "updated_at": 1793025015,
        },
        {
            "id": 525,
            "title": "Operation Safed Sagar (2026) Season 1 (Netflix)",
            "year": "2026",
            "source": "yomovies",
            "quality": "HINDI",
            "watch_url": None,
            "url": "https://yomovies.exchange/operation-safed-sagar-2026-season-1-netflix-Watch-online-full-movie/",
            "is_series": 1,
            "updated_at": 1794183610,
        },
    ]
    grouped = _group_ordered_editions(rows)
    assert len(grouped) == 1
    assert grouped[0]["id"] == 525
    assert grouped[0]["source"] == "yomovies"
    assert grouped[0]["available_source_count"] == 3
    alt_ids = {entry["id"] for entry in grouped[0]["available_source_ids"]}
    assert {525, 5344, 8816, 9512}.issubset(alt_ids)


def test_global_title_normalization_handles_season_and_episode_suffixes():
    from app.api.routes_catalog import _normalized_title

    expected = "operation safed sagar"
    variants = [
        "Operation Safed Sagar (2026) Season 1 (Netflix)",
        "Operation Safed Sagar ..Season 1",
        "Operation Safed Sagar Season 2",
        "Operation Safed Sagar S1",
        "Operation Safed Sagar S01",
        "Operation Safed Sagar S01E01",
        "Operation  Safed:  Sagar - Episode 1-8",
    ]
    for v in variants:
        assert _normalized_title(v) == expected, f"Failed for: {v!r}"

    # Distinct movies with similar words must NOT normalize to the same title
    assert _normalized_title("The Dark Knight") != _normalized_title("The Dark Knight Rises")
    assert _normalized_title("King") != _normalized_title("King Kong")


def test_search_catalog_groups_suffixes_and_prefers_higher_priority_even_when_later_in_db():
    import sqlite3
    from app.api.routes_catalog import _group_ordered_editions
    from app.discovery.smart_search import _SearchIndex, search_catalog

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE movies (
            id INTEGER PRIMARY KEY,
            title TEXT,
            year TEXT,
            poster TEXT,
            quality TEXT,
            imdb TEXT,
            is_series INTEGER,
            source TEXT,
            genres TEXT,
            is_hindi_dubbed INTEGER,
            updated_at INTEGER,
            url TEXT,
            watch_url TEXT,
            tmdb_id INTEGER,
            language TEXT,
            language_code TEXT
        )
        """
    )
    rows = [
        # Lower-priority DooFlix and Movies7 inserted first with higher quality / newer updated_at
        (1, "Alpha Ops ..Season 1", None, "", "4K", "", 1, "dooflix", "[]", 0, 900, "https://dooflix.app/watch/1", None, None, "Hindi", "hi"),
        (2, "Alpha Ops S01E01", "2026", "", "1080p", "", 1, "movies7", "[]", 0, 800, "https://movies7.example/2", None, None, "Hindi", "hi"),
        # Preferred YoMovies inserted later with lower quality
        (3, "Alpha Ops (2026) Season 1 (Netflix)", "2026", "", "720p", "", 1, "yomovies", "[]", 0, 100, "https://yomovies.exchange/alpha-ops/", None, 999001, "Hindi", "hi"),
        # Unrelated similar title must remain separate
        (4, "Alpha Ops Returns", "2026", "", "1080p", "", 1, "yomovies", "[]", 0, 200, "https://yomovies.exchange/alpha-ops-returns/", None, 999002, "Hindi", "hi"),
    ]
    conn.executemany(
        "INSERT INTO movies VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        rows,
    )
    # Use a fresh index inside search_catalog by invalidating module cache
    import app.discovery.smart_search as ss
    ss.invalidate_search_index()
    try:
        res = search_catalog(conn, "Alpha Ops", limit=10, group_editions_fn=_group_ordered_editions)
    finally:
        ss.invalidate_search_index()
        conn.close()

    assert len(res["items"]) == 2
    primary = next(it for it in res["items"] if it["id"] == 3)
    assert primary["source"] == "yomovies"
    assert primary["available_source_count"] == 3
    alt_ids = {a["id"] for a in primary["available_source_ids"]}
    assert alt_ids == {1, 2, 3}
    # Distinct title remains visible
    assert any(it["id"] == 4 for it in res["items"])
