"""Tests for parallel native/fallback resolution, FilmU probe deduplication, and episode list caching."""
from __future__ import annotations

import json
import sqlite3
import time
from types import SimpleNamespace
from unittest.mock import patch

import app.adapters.embed_helper as eh
import app.api.routes_stream as rs


def _make_fake_conn(row_dict: dict):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    cols = list(row_dict.keys())
    col_defs = ", ".join(f"{c} TEXT" if c not in ("id", "is_series", "resolved_at") else f"{c} INTEGER" for c in cols)
    conn.execute(f"CREATE TABLE movies ({col_defs})")
    ph = ", ".join("?" for _ in cols)
    conn.execute(f"INSERT INTO movies ({', '.join(cols)}) VALUES ({ph})", [row_dict[c] for c in cols])
    return conn


def _base_series_row(movie_id: int = 525, url: str = "https://yomovies.exchange/show-a/") -> dict:
    return {
        "id": movie_id,
        "title": "Test Show (2026) Season 1",
        "year": "2026",
        "source": "yomovies",
        "is_series": 1,
        "tmdb_id": "284753",
        "url": url,
        "detail_url": url,
        "embeds": json.dumps([{"code": "abc123", "url": "https://speedostream1.com/embed-abc123.html"}]),
        "player_url": None,
        "player_kind": "hls",
        "resolved_at": 0,
        "servers_json": None,
    }


def test_native_hls_does_not_wait_for_slow_fallback_probes():
    rs._EPISODE_STREAM_CACHE.clear()
    row = _base_series_row(movie_id=7001)
    conn = _make_fake_conn(row)

    fake_adapter = SimpleNamespace(
        _http=SimpleNamespace(get=lambda url, force=False: "<html></html>"),
        _resolver=SimpleNamespace(
            resolve=lambda code, url=None: {"hls": "https://cdn.example/master.m3u8"}
        ),
    )

    def slow_fallback(*args, **kwargs):
        time.sleep(0.8)
        return ("https://embed.filmu.in/tv/284753/1/1", [{"label": "FilmU - Fast HD", "url": "https://embed.filmu.in/tv/284753/1/1", "kind": "iframe"}])

    t0 = time.monotonic()
    with patch.object(rs, "get_db_connection", return_value=conn), \
         patch.object(rs.registry, "get", return_value=fake_adapter), \
         patch.object(rs, "enrich_stream_servers", side_effect=slow_fallback):
        res = rs.stream(7001, refresh=True, season=1, episode=1)
    elapsed = time.monotonic() - t0

    assert res["source_available"] is True
    assert res["external_fallback"] is False
    assert res["kind"] == "hls"
    assert res["servers"][0]["url"].startswith("/proxy/hls")
    # Must return well before the 0.8s fallback probe finishes
    assert elapsed < 0.45, f"Native HLS waited for fallback probe: {elapsed:.3f}s"


def test_native_hls_failure_returns_existing_iframe_fallbacks():
    rs._EPISODE_STREAM_CACHE.clear()
    row = _base_series_row(movie_id=7002)
    conn = _make_fake_conn(row)

    fake_adapter = SimpleNamespace(
        _http=SimpleNamespace(get=lambda url, force=False: "<html></html>"),
        _resolver=SimpleNamespace(resolve=lambda code, url=None: None),
    )
    fallback_servers = [
        {"label": "FilmU - Fast HD", "url": "https://embed.filmu.in/tv/284753/1/1", "kind": "iframe"},
        {"label": "VIP - No ADS", "url": "https://embed.vidsrc.si/embed/tv/284753/1/1", "kind": "iframe"},
    ]

    with patch.object(rs, "get_db_connection", return_value=conn), \
         patch.object(rs.registry, "get", return_value=fake_adapter), \
         patch.object(rs, "enrich_stream_servers", return_value=(fallback_servers[0]["url"], fallback_servers)):
        res = rs.stream(7002, refresh=True, season=1, episode=1)

    assert res["source_available"] is False
    assert res["external_fallback"] is True
    assert res["kind"] == "iframe"
    assert len(res["servers"]) == 2
    assert all(s["is_external_fallback"] for s in res["servers"])


def test_only_one_filmu_availability_check_per_enrichment_execution():
    eh._FILMU_CACHE.clear()
    eh._TMDB_CACHE.clear()
    calls = []

    def fake_filmu(tid, is_series=False, season=1, episode=1):
        calls.append((tid, is_series, str(season), str(episode)))
        return False

    # Case A: TMDB returns False -> primary_url FilmU check still calls verify_filmu_availability once
    with patch.object(eh, "verify_tmdb_released", return_value=False), \
         patch.object(eh, "verify_filmu_availability", side_effect=fake_filmu):
        eh.enrich_stream_servers(
            primary_url="https://embed.filmu.in/tv/284753/1/4",
            is_series=True,
            tmdb_id="284753",
            season=1,
            episode=4,
            source="yomovies",
        )
    assert len(calls) == 1

    # Case B: TMDB returns True -> step 3A and step 4 share the single per-call result
    calls.clear()
    with patch.object(eh, "verify_tmdb_released", return_value=True), \
         patch.object(eh, "verify_filmu_availability", side_effect=fake_filmu):
        eh.enrich_stream_servers(
            primary_url="https://embed.filmu.in/tv/284753/1/5",
            is_series=True,
            tmdb_id="284753",
            season=1,
            episode=5,
            source="yomovies",
        )
    assert len(calls) == 1


def test_episode_list_fetched_once_for_consecutive_episodes_and_isolated_by_url():
    rs.invalidate_series_episodes_cache()
    fetch_counts: dict[str, int] = {}

    def fake_get(url, force=False):
        fetch_counts[url] = fetch_counts.get(url, 0) + 1
        return f"<html>{url}</html>"

    def fake_parse(html, url):
        if "show-a" in url:
            return {"episodes": ["https://yomovies.exchange/show-a/ep1", "https://yomovies.exchange/show-a/ep2"]}
        if "show-b" in url:
            return {"episodes": ["https://yomovies.exchange/show-b/ep1"]}
        return {"episodes": []}

    fake_adapter = SimpleNamespace(_http=SimpleNamespace(get=fake_get))

    with patch.object(rs, "parse_detail", side_effect=fake_parse):
        a1 = rs._get_cached_series_episodes("https://yomovies.exchange/show-a/#frag", fake_adapter)
        a2 = rs._get_cached_series_episodes("https://YoMovies.exchange/show-a/", fake_adapter)
        b1 = rs._get_cached_series_episodes("https://yomovies.exchange/show-b/", fake_adapter)

    assert a1 == a2 == ["https://yomovies.exchange/show-a/ep1", "https://yomovies.exchange/show-a/ep2"]
    assert b1 == ["https://yomovies.exchange/show-b/ep1"]
    assert fetch_counts["https://yomovies.exchange/show-a/#frag"] == 1
    assert fetch_counts["https://yomovies.exchange/show-b/"] == 1


def test_episode_list_cache_expiry_and_failed_or_empty_not_cached():
    rs.invalidate_series_episodes_cache()
    attempts = {"count": 0}

    def flaky_get(url, force=False):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise RuntimeError("transient network error")
        return f"<html>attempt-{attempts['count']}</html>"

    def fake_parse(html, url):
        if "attempt-2" in html:
            return {"episodes": []}  # empty result must not be cached
        return {"episodes": ["https://yomovies.exchange/show-c/ep1"]}

    fake_adapter = SimpleNamespace(_http=SimpleNamespace(get=flaky_get))

    with patch.object(rs, "parse_detail", side_effect=fake_parse):
        # Attempt 1 raises -> not cached
        try:
            rs._get_cached_series_episodes("https://yomovies.exchange/show-c/", fake_adapter)
            assert False, "Expected exception"
        except RuntimeError:
            pass
        # Attempt 2 returns empty -> not cached
        assert rs._get_cached_series_episodes("https://yomovies.exchange/show-c/", fake_adapter) == []
        # Attempt 3 returns valid list -> cached
        assert rs._get_cached_series_episodes("https://yomovies.exchange/show-c/", fake_adapter) == [
            "https://yomovies.exchange/show-c/ep1"
        ]
        # Attempt 4 hits cache (no fetch)
        assert rs._get_cached_series_episodes("https://yomovies.exchange/show-c/", fake_adapter) == [
            "https://yomovies.exchange/show-c/ep1"
        ]
        assert attempts["count"] == 3

        # Simulate TTL expiry -> re-fetches
        key = rs._canonical_series_url("https://yomovies.exchange/show-c/")
        with rs._SERIES_EPISODES_CACHE_LOCK:
            _, eps = rs._SERIES_EPISODES_CACHE[key]
            rs._SERIES_EPISODES_CACHE[key] = (time.time() - 1, eps)
        assert rs._get_cached_series_episodes("https://yomovies.exchange/show-c/", fake_adapter) == [
            "https://yomovies.exchange/show-c/ep1"
        ]
        assert attempts["count"] == 4
