"""Tests for official trailer selection and /api/movie/{id}/trailer."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from unittest.mock import patch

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
    conn.commit()
    return conn


def test_select_official_youtube_trailer_priority_and_safety():
    videos = [
        {"site": "Vimeo", "key": "123456789", "type": "Trailer", "official": True},
        {"site": "YouTube", "key": "bad key!!", "type": "Trailer", "official": True},
        {"site": "YouTube", "key": "teas12345", "type": "Teaser", "official": True, "size": 1080, "iso_639_1": "en"},
        {"site": "YouTube", "key": "fanm12345", "type": "Trailer", "official": False, "size": 1080, "iso_639_1": "en"},
        {"site": "YouTube", "key": "n9xhJrPXop4", "type": "Trailer", "official": True, "size": 1080, "iso_639_1": "en", "name": "Official Trailer"},
    ]
    picked = trailers.select_official_youtube_trailer(videos)
    assert picked is not None
    assert picked["key"] == "n9xhJrPXop4"

    # Rejects clip-only lists
    assert trailers.select_official_youtube_trailer([
        {"site": "YouTube", "key": "clip12345", "type": "Clip", "official": True}
    ]) is None


def test_trailer_endpoint_caches_and_handles_missing_and_404():
    app = FastAPI()
    app.include_router(routes_discovery.router)
    client = TestClient(app)
    conn = _build_db()
    trailers.invalidate_trailer_cache()

    class FakeRC:
        @staticmethod
        @contextmanager
        def get_db_connection():
            yield conn

    fake_videos = [
        {"site": "YouTube", "key": "n9xhJrPXop4", "type": "Trailer", "official": True, "name": "Official Trailer", "size": 1080, "iso_639_1": "en"}
    ]
    with patch.object(trailers, "_rc", return_value=FakeRC), \
         patch.object(trailers, "_get_tmdb_api_key", return_value="test-key"), \
         patch.object(trailers, "_fetch_tmdb_videos", return_value=fake_videos) as mock_fetch:
        r1 = client.get("/api/movie/1/trailer")
        assert r1.status_code == 200
        body = r1.json()
        assert body["available"] is True
        assert body["url"] == "https://www.youtube.com/watch?v=n9xhJrPXop4"

        # Second call hits cache
        r2 = client.get("/api/movie/1/trailer")
        assert r2.status_code == 200
        assert mock_fetch.call_count == 1

        # Movie without tmdb_id returns available=False safely
        r_no_tmdb = client.get("/api/movie/2/trailer")
        assert r_no_tmdb.status_code == 200
        assert r_no_tmdb.json()["available"] is False

        assert client.get("/api/movie/999/trailer").status_code == 404
        assert client.get("/api/movie/0/trailer").status_code == 422


def test_trailer_resolves_tmdb_id_when_missing_in_db():
    trailers.invalidate_trailer_cache()
    conn = _build_db()

    class FakeRC:
        @staticmethod
        @contextmanager
        def get_db_connection():
            yield conn

    fake_videos = [
        {"site": "YouTube", "key": "C0BMx-qxsP4", "type": "Trailer", "official": True, "name": "Official Trailer", "size": 1080, "iso_639_1": "en"}
    ]
    with patch.object(trailers, "_rc", return_value=FakeRC), \
         patch.object(trailers, "_get_tmdb_api_key", return_value="test-key"), \
         patch.object(trailers, "resolve_verified_tmdb_id", return_value=245891) as mock_resolve, \
         patch.object(trailers, "_fetch_tmdb_videos", return_value=fake_videos):
        res = trailers.get_official_trailer(3)
        assert res is not None
        assert res["available"] is True
        assert res["key"] == "C0BMx-qxsP4"
        assert "youtube-nocookie.com/embed/C0BMx-qxsP4" in res["embed_url"]
        assert mock_resolve.call_count == 1
