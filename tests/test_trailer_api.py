"""Tests for TMDB trailer selection, dual-host failover, caching, and /api/movie/{id}/trailer."""
from __future__ import annotations

import sqlite3
import time
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import routes_discovery
from app.discovery import trailers


def _build_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE movies (id INTEGER PRIMARY KEY, title TEXT, year TEXT, imdb TEXT, is_series INTEGER, tmdb_id INTEGER)"
    )
    conn.execute("INSERT INTO movies VALUES (1, 'Dune', '2021', 'tt1160419', 0, 438631)")
    conn.execute("INSERT INTO movies VALUES (2, 'No TMDB Movie', '2022', NULL, 0, NULL)")
    conn.execute("INSERT INTO movies VALUES (3, 'John Wick', '2014', NULL, 0, NULL)")
    conn.execute("INSERT INTO movies VALUES (4, 'Sample Series', '2025', NULL, 1, 1396)")
    conn.execute("INSERT INTO movies VALUES (5, 'Dune Duplicate', '2021', 'tt1160419', 0, 438631)")
    conn.commit()
    return conn


def _fake_rc(conn: sqlite3.Connection):
    class FakeRC:
        @staticmethod
        @contextmanager
        def get_db_connection():
            yield conn

    return FakeRC


def _mock_response(status_code: int, json_body=None, json_error: Exception | None = None):
    resp = MagicMock()
    resp.status_code = status_code
    if json_error is not None:
        resp.json.side_effect = json_error
    else:
        resp.json.return_value = json_body
    return resp


def test_select_trailer_prefers_newest_published_at_in_highest_tier():
    videos = [
        {"site": "Vimeo", "key": "123456789", "type": "Trailer", "official": True, "published_at": "2026-01-01T00:00:00Z"},
        {"site": "YouTube", "key": "bad key!!", "type": "Trailer", "official": True, "published_at": "2026-01-01T00:00:00Z"},
        {"site": "YouTube", "key": "oldOffTr1", "type": "Trailer", "official": True, "size": 2160, "iso_639_1": "en", "published_at": "2021-01-01T00:00:00Z"},
        {"site": "YouTube", "key": "newOffTr2", "type": "Trailer", "official": True, "size": 1080, "iso_639_1": "en", "published_at": "2026-05-01T12:00:00Z"},
        {"site": "YouTube", "key": "unoffTr03", "type": "Trailer", "official": False, "size": 2160, "iso_639_1": "en", "published_at": "2026-09-01T12:00:00Z"},
    ]
    picked = trailers.select_official_youtube_trailer(videos)
    assert picked is not None
    assert picked["key"] == "newOffTr2"


def test_unofficial_trailer_beats_official_teaser():
    videos = [
        {"site": "YouTube", "key": "offTeaser1", "type": "Teaser", "official": True, "size": 2160, "iso_639_1": "en", "published_at": "2026-10-01T00:00:00Z"},
        {"site": "YouTube", "key": "unoffTrail", "type": "Trailer", "official": False, "size": 720, "iso_639_1": "en", "published_at": "2024-01-01T00:00:00Z"},
    ]
    picked = trailers.select_official_youtube_trailer(videos)
    assert picked is not None
    assert picked["key"] == "unoffTrail"


def test_official_trailer_beats_unofficial_trailer():
    videos = [
        {"site": "YouTube", "key": "unoffTr11", "type": "Trailer", "official": False, "size": 2160, "iso_639_1": "en", "published_at": "2026-10-01T00:00:00Z"},
        {"site": "YouTube", "key": "offTr2222", "type": "Trailer", "official": True, "size": 720, "iso_639_1": "en", "published_at": "2025-01-01T00:00:00Z"},
    ]
    picked = trailers.select_official_youtube_trailer(videos)
    assert picked is not None
    assert picked["key"] == "offTr2222"


def test_language_preference_hindi_and_other_language_fallback():
    # Hindi preferred over other languages (e.g. 'ja')
    videos = [
        {"site": "YouTube", "key": "jpTrail11", "type": "Trailer", "official": True, "iso_639_1": "ja", "published_at": "2026-10-01T00:00:00Z"},
        {"site": "YouTube", "key": "hiTrail22", "type": "Trailer", "official": True, "iso_639_1": "hi", "published_at": "2026-01-01T00:00:00Z"},
    ]
    picked = trailers.select_official_youtube_trailer(videos)
    assert picked is not None
    assert picked["key"] == "hiTrail22"

    # Other-language trailer accepted when neither English nor Hindi exists
    only_other = [
        {"site": "YouTube", "key": "koTrail33", "type": "Trailer", "official": True, "iso_639_1": "ko", "published_at": "invalid-date"},
    ]
    picked_other = trailers.select_official_youtube_trailer(only_other)
    assert picked_other is not None
    assert picked_other["key"] == "koTrail33"

    # Rejects clip-only lists and Vimeo-only lists
    assert trailers.select_official_youtube_trailer([
        {"site": "YouTube", "key": "clip12345", "type": "Clip", "official": True},
        {"site": "Vimeo", "key": "123456789", "type": "Trailer", "official": False},
    ]) is None


def test_fetch_uses_correct_movie_and_tv_endpoints_and_host_failover():
    called_urls = []

    def fake_get(url, params=None, timeout=None):
        called_urls.append(url)
        if url.startswith("https://api.tmdb.org"):
            raise httpx.ConnectTimeout("timeout on primary")
        return _mock_response(200, {"results": [{"site": "YouTube", "key": "okKey1234", "type": "Trailer"}]})

    with patch.object(trailers.httpx, "get", side_effect=fake_get):
        v_movie, ok_m = trailers._fetch_tmdb_videos_with_status(438631, False, "test-key")
        v_tv, ok_t = trailers._fetch_tmdb_videos_with_status(1396, True, "test-key")

    assert ok_m is True and len(v_movie) == 1
    assert ok_t is True and len(v_tv) == 1
    assert called_urls == [
        "https://api.tmdb.org/3/movie/438631/videos",
        "https://api.themoviedb.org/3/movie/438631/videos",
        "https://api.tmdb.org/3/tv/1396/videos",
        "https://api.themoviedb.org/3/tv/1396/videos",
    ]


def test_malformed_and_http_errors_return_not_ok():
    with patch.object(trailers.httpx, "get", return_value=_mock_response(503, None)):
        videos, ok = trailers._fetch_tmdb_videos_with_status(438631, False, "test-key")
        assert videos == [] and ok is False

    with patch.object(trailers.httpx, "get", return_value=_mock_response(429, None)):
        videos, ok = trailers._fetch_tmdb_videos_with_status(438631, False, "test-key")
        assert videos == [] and ok is False

    with patch.object(trailers.httpx, "get", return_value=_mock_response(200, json_error=ValueError("bad json"))):
        videos, ok = trailers._fetch_tmdb_videos_with_status(438631, False, "test-key")
        assert videos == [] and ok is False


def test_transient_timeout_not_cached_and_subsequent_request_succeeds():
    trailers.invalidate_trailer_cache()
    conn = _build_db()
    fake_videos = [
        {"site": "YouTube", "key": "n9xhJrPXop4", "type": "Trailer", "official": True, "name": "Official Trailer", "size": 1080, "iso_639_1": "en"}
    ]

    with patch.object(trailers, "_rc", return_value=_fake_rc(conn)), \
         patch.object(trailers, "_get_tmdb_api_key", return_value="test-key"), \
         patch.object(trailers, "_fetch_tmdb_videos_with_status", side_effect=[([], False), (fake_videos, True)]) as mock_fetch:
        r1 = trailers.get_official_trailer(1)
        assert r1 is not None and r1["available"] is False
        # Must NOT have cached transient failure
        assert 1 not in trailers._trailer_cache

        r2 = trailers.get_official_trailer(1)
        assert r2 is not None and r2["available"] is True and r2["key"] == "n9xhJrPXop4"
        assert mock_fetch.call_count == 2


def test_genuine_empty_and_vimeo_only_cached_for_empty_ttl_and_shared_tmdb_cache():
    trailers.invalidate_trailer_cache()
    conn = _build_db()
    vimeo_only = [{"site": "Vimeo", "key": "987654321", "type": "Trailer", "official": False}]

    t_before = time.monotonic()
    with patch.object(trailers, "_rc", return_value=_fake_rc(conn)), \
         patch.object(trailers, "_get_tmdb_api_key", return_value="test-key"), \
         patch.object(trailers, "_fetch_tmdb_videos_with_status", return_value=(vimeo_only, True)) as mock_fetch:
        r1 = trailers.get_official_trailer(4)
        assert r1 is not None and r1["available"] is False
        # Cached with TRAILER_EMPTY_TTL (1 hour)
        exp, _ = trailers._trailer_cache[4]
        assert (exp - t_before) >= trailers.TRAILER_EMPTY_TTL - 5

        r2 = trailers.get_official_trailer(4)
        assert r2 is not None and r2["available"] is False
        assert mock_fetch.call_count == 1

    # Shared TMDB ID cache avoids duplicate TMDB calls across duplicate catalogue rows (1 and 5)
    trailers.invalidate_trailer_cache()
    fake_videos = [{"site": "YouTube", "key": "n9xhJrPXop4", "type": "Trailer", "official": True, "iso_639_1": "en"}]
    with patch.object(trailers, "_rc", return_value=_fake_rc(conn)), \
         patch.object(trailers, "_get_tmdb_api_key", return_value="test-key"), \
         patch.object(trailers, "_fetch_tmdb_videos_with_status", return_value=(fake_videos, True)) as mock_fetch:
        d1 = trailers.get_official_trailer(1)
        d5 = trailers.get_official_trailer(5)
        assert d1 is not None and d1["available"] is True and d1["movie_id"] == 1
        assert d5 is not None and d5["available"] is True and d5["movie_id"] == 5
        assert mock_fetch.call_count == 1


def test_trailer_endpoint_preserves_response_structure_and_validation():
    app = FastAPI()
    app.include_router(routes_discovery.router)
    client = TestClient(app)
    conn = _build_db()
    trailers.invalidate_trailer_cache()

    fake_videos = [
        {"site": "YouTube", "key": "n9xhJrPXop4", "type": "Trailer", "official": True, "name": "Official Trailer", "size": 1080, "iso_639_1": "en"}
    ]
    with patch.object(trailers, "_rc", return_value=_fake_rc(conn)), \
         patch.object(trailers, "_get_tmdb_api_key", return_value="test-key"), \
         patch.object(trailers, "_fetch_tmdb_videos_with_status", return_value=(fake_videos, True)) as mock_fetch:
        r1 = client.get("/api/movie/1/trailer")
        assert r1.status_code == 200
        body = r1.json()
        assert set(body.keys()) == {"movie_id", "available", "site", "key", "name", "url", "embed_url"}
        assert body["available"] is True
        assert body["url"] == "https://www.youtube.com/watch?v=n9xhJrPXop4"
        assert "youtube-nocookie.com/embed/n9xhJrPXop4" in body["embed_url"]

        r2 = client.get("/api/movie/1/trailer")
        assert r2.status_code == 200
        assert mock_fetch.call_count == 1

        r_no_tmdb = client.get("/api/movie/2/trailer")
        assert r_no_tmdb.status_code == 200
        assert r_no_tmdb.json()["available"] is False

        assert client.get("/api/movie/999/trailer").status_code == 404
        assert client.get("/api/movie/0/trailer").status_code == 422


def test_trailer_resolves_tmdb_id_when_missing_in_db():
    trailers.invalidate_trailer_cache()
    conn = _build_db()
    fake_videos = [
        {"site": "YouTube", "key": "C0BMx-qxsP4", "type": "Trailer", "official": True, "name": "Official Trailer", "size": 1080, "iso_639_1": "en"}
    ]
    with patch.object(trailers, "_rc", return_value=_fake_rc(conn)), \
         patch.object(trailers, "_get_tmdb_api_key", return_value="test-key"), \
         patch.object(trailers, "resolve_verified_tmdb_id", return_value=245891) as mock_resolve, \
         patch.object(trailers, "_fetch_tmdb_videos_with_status", return_value=(fake_videos, True)):
        res = trailers.get_official_trailer(3)
        assert res is not None
        assert res["available"] is True
        assert res["key"] == "C0BMx-qxsP4"
        assert "youtube-nocookie.com/embed/C0BMx-qxsP4" in res["embed_url"]
        assert mock_resolve.call_count == 1
