"""Tests for franchise-aware related movie recommendations (/api/movie/{id}/related)."""
from __future__ import annotations

import json
import sqlite3
import tempfile
from contextlib import contextmanager
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import routes_discovery
from app.discovery import related


def _build_test_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE movies (
            id INTEGER PRIMARY KEY,
            slug TEXT,
            url TEXT,
            title TEXT,
            year TEXT,
            quality TEXT,
            best_quality TEXT,
            imdb TEXT,
            rating REAL,
            genres TEXT,
            actors TEXT,
            director TEXT,
            poster TEXT,
            poster_url TEXT,
            synopsis TEXT,
            is_series INTEGER DEFAULT 0,
            source TEXT DEFAULT 'yomovies',
            source_id TEXT,
            language TEXT,
            language_code TEXT,
            tmdb_id INTEGER,
            is_hindi_dubbed INTEGER DEFAULT 0,
            updated_at INTEGER DEFAULT 1700000000
        )
        """
    )
    rows = [
        # Real pair: Maleficent (1 -> 2), sparse metadata
        (17959, "m1", "https://ex/m1", "Maleficent", "2014", "1080p", "1080p", None, None, '["Dual Audio"]', None, None, "https://img/m1.jpg", "https://img/m1.jpg", "", 0, "moviesdrive", "maleficent-2014", "Hindi", "hi", 102651, 1, 1700000001),
        (17958, "m2", "https://ex/m2", "Maleficent 2: Mistress of Evil", "2019", "4K", "4K", None, None, '["Dual Audio"]', None, None, "https://img/m2.jpg", "https://img/m2.jpg", "", 0, "moviesdrive", "maleficent-2-2019", "Hindi", "hi", 420809, 1, 1700000002),
        # Real pair: Dune (1 -> 2) + unrelated 1984 original/remake (must NOT match as sequel)
        (6255, "d1", "https://ex/d1", "Dune", "2021", "1080p", "1080p", "8.0", 8.0, '["Action","Adventure","Drama"]', '["Timothée Chalamet","Zendaya"]', '["Denis Villeneuve"]', "https://img/d1.jpg", "https://img/d1.jpg", "", 0, "yomovies", "d1", "English", "en", 438631, 0, 1700000003),
        (6275, "d2", "https://ex/d2", "Dune: Part Two", "2024", "4K", "4K", "8.5", 8.5, '["Action","Adventure","Drama"]', '["Timothée Chalamet","Zendaya"]', '["Denis Villeneuve"]', "https://img/d2.jpg", "https://img/d2.jpg", "", 0, "yomovies", "d2", "English", "en", 693134, 0, 1700000004),
        (15050, "d2-dup", "https://ex/d2b", "Dune: Part Two", "2024", "1080p", "1080p", "8.5", 8.5, '["Sci-Fi","Adventure"]', None, None, "https://img/d2b.jpg", "https://img/d2b.jpg", "", 0, "prmovies", "d2b", "English", "en", 693134, 0, 1700000005),
        (2175, "d84", "https://ex/d84", "Dune (1984) Hindi Dubbed", "1984", "720p", "720p", "6.3", 6.3, '["Action","Adventure","Science Fiction"]', '[]', '[]', "https://img/d84.jpg", "https://img/d84.jpg", "", 0, "yomovies", "d84", "Hindi", "hi", None, 1, 1700000006),
        # Real pair: Drishyam (2015) -> Drishyam: The Conclusion (2026)
        (987, "dr1", "https://ex/dr1", "Drishyam (2015)", "2015", "1080p", "1080p", "8.2", 8.2, '["Bollywood","Crime","Drama","Thriller"]', '[]', '[]', "https://img/dr1.jpg", "https://img/dr1.jpg", "", 0, "yomovies", "dr1", "Hindi", "hi", None, 0, 1700000007),
        (306, "dr2", "https://ex/dr2", "Drishyam: The Conclusion (2026)", "2026", "1080p", "1080p", "8.1", 8.1, '["Bollywood","Crime","Drama","Thriller"]', '["Ajay Devgn","Tabu"]', '["Abhishek Pathak"]', "https://img/dr2.jpg", "https://img/dr2.jpg", "", 0, "yomovies", "dr2", "Hindi", "hi", None, 0, 1700000008),
        # Part 2 -> Part 3 chain
        (101, "jw1", "https://ex/jw1", "John Wick", "2014", "1080p", "1080p", "7.4", 7.4, '["Action","Thriller"]', '["Keanu Reeves"]', '["Chad Stahelski"]', "https://img/jw1.jpg", "https://img/jw1.jpg", "", 0, "yomovies", "jw1", "English", "en", None, 0, 1700000010),
        (102, "jw2", "https://ex/jw2", "John Wick: Chapter 2", "2017", "1080p", "1080p", "7.4", 7.4, '["Action","Thriller"]', '["Keanu Reeves"]', '["Chad Stahelski"]', "https://img/jw2.jpg", "https://img/jw2.jpg", "", 0, "yomovies", "jw2", "English", "en", None, 0, 1700000011),
        (103, "jw3", "https://ex/jw3", "John Wick: Chapter 3", "2019", "4K", "4K", "7.4", 7.4, '["Action","Thriller"]', '["Keanu Reeves"]', '["Chad Stahelski"]', "https://img/jw3.jpg", "https://img/jw3.jpg", "", 0, "yomovies", "jw3", "English", "en", None, 0, 1700000012),
        # Generic word traps — must NOT match each other as sequels
        (201, "lv1", "https://ex/lv1", "Love", "2020", "1080p", "1080p", "6.0", 6.0, '["Romance"]', '[]', '[]', "https://img/lv1.jpg", "https://img/lv1.jpg", "", 0, "yomovies", "lv1", "English", "en", None, 0, 1700000020),
        (202, "lv2", "https://ex/lv2", "Love 2", "2021", "1080p", "1080p", "6.0", 6.0, '["Romance"]', '[]', '[]', "https://img/lv2.jpg", "https://img/lv2.jpg", "", 0, "yomovies", "lv2", "English", "en", None, 0, 1700000021),
        # Standalone movie with no sequel
        (301, "inc", "https://ex/inc", "Inception", "2010", "4K", "4K", "8.8", 8.8, '["Action","Adventure","Sci-Fi"]', '["Leonardo DiCaprio"]', '["Christopher Nolan"]', "https://img/inc.jpg", "https://img/inc.jpg", "", 0, "yomovies", "inc", "English", "en", None, 0, 1700000030),
        # Missing metadata movie
        (401, "mm", "https://ex/mm", "Mystery Film", None, "", "", None, None, None, None, None, "https://img/mm.jpg", "https://img/mm.jpg", "", 0, "yomovies", "mm", None, None, None, 0, 1700000040),
        # Similar genre filler
        (501, "sim1", "https://ex/sim1", "Arrival", "2016", "1080p", "1080p", "7.9", 7.9, '["Drama","Science Fiction"]', '["Amy Adams"]', '["Denis Villeneuve"]', "https://img/sim1.jpg", "https://img/sim1.jpg", "", 0, "yomovies", "sim1", "English", "en", None, 0, 1700000050),
    ]
    conn.executemany(
        """INSERT INTO movies VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        rows,
    )
    conn.commit()
    return conn


def _make_fake_rc(conn: sqlite3.Connection):
    from app.api import routes_catalog

    class FakeRC:
        ADULT_EXCLUSION_SQL = "1=1"
        _normalized_title = staticmethod(routes_catalog._normalized_title)
        _source_priority = staticmethod(routes_catalog._source_priority)
        is_movie_available_on_primary_sources = staticmethod(lambda *a, **kw: False)

        @staticmethod
        @contextmanager
        def get_db_connection():
            yield conn

        @staticmethod
        def _format_row(row):
            return {
                "id": int(row["id"]),
                "title": row["title"],
                "year": row["year"],
                "quality": row["quality"],
                "poster": row["poster"],
                "is_series": int(row["is_series"] or 0),
                "source": row["source"],
                "language": row["language"],
                "imdb": row["imdb"],
                "genres": row["genres"],
            }

    return FakeRC


def _run_with_db(fn):
    related.invalidate_related_cache()
    conn = _build_test_db()
    fake_rc = _make_fake_rc(conn)
    with patch.object(related, "_rc", return_value=fake_rc), \
         patch.object(related, "_fetch_tmdb_collection_id", return_value=None), \
         patch.object(related, "get_evergreen_titles", return_value={"items": [], "total": 0}):
        return fn(conn)


def test_maleficent_part1_finds_part2_even_with_sparse_metadata():
    def run(_):
        res = related.get_related_titles(17959, limit=12)
        assert res is not None
        franchise_ids = [i["id"] for i in res["franchise_items"]]
        assert franchise_ids == [17958]
        assert 17959 not in [i["id"] for i in res["items"]]
    _run_with_db(run)


def test_dune_part1_finds_deduped_part2_and_excludes_1984_remake():
    def run(_):
        res = related.get_related_titles(6255, limit=12)
        franchise_ids = [i["id"] for i in res["franchise_items"]]
        # Part 2 included exactly once (yomovies preferred over prmovies)
        assert franchise_ids == [6275]
        assert 15050 not in [i["id"] for i in res["items"]]
        # 1984 version (37 year gap, no cast/director overlap) excluded from franchise row
        assert 2175 not in franchise_ids
    _run_with_db(run)


def test_drishyam_subtitle_conclusion_matched():
    def run(_):
        res = related.get_related_titles(987, limit=12)
        assert [i["id"] for i in res["franchise_items"]] == [306]
    _run_with_db(run)


def test_part2_prioritizes_part3_and_includes_part1_in_franchise():
    def run(_):
        res = related.get_related_titles(102, limit=12)
        franchise_ids = [i["id"] for i in res["franchise_items"]]
        assert franchise_ids == [103, 101]
        assert 102 not in [i["id"] for i in res["items"]]
    _run_with_db(run)


def test_generic_word_titles_do_not_match_as_sequels():
    def run(_):
        res = related.get_related_titles(201, limit=12)
        assert res["franchise_items"] == []
    _run_with_db(run)


def test_standalone_movie_has_empty_franchise_and_uses_content_affinity():
    def run(_):
        res = related.get_related_titles(301, limit=12)
        assert res["franchise_items"] == []
        assert len(res["more_like_this"]) >= 1
        assert res["mode"] == "content_affinity"
        assert 301 not in [i["id"] for i in res["items"]]
    _run_with_db(run)


def test_no_overlap_between_franchise_and_more_like_this_and_missing_metadata_safe():
    def run(_):
        res_dune = related.get_related_titles(6255, limit=12)
        f_ids = {i["id"] for i in res_dune["franchise_items"]}
        m_ids = {i["id"] for i in res_dune["more_like_this"]}
        assert f_ids.isdisjoint(m_ids)

        res_missing = related.get_related_titles(401, limit=12)
        assert res_missing is not None
        assert res_missing["franchise_items"] == []
    _run_with_db(run)


def test_endpoint_validation_and_404():
    app = FastAPI()
    app.include_router(routes_discovery.router)
    client = TestClient(app)

    related.invalidate_related_cache()
    conn = _build_test_db()
    fake_rc = _make_fake_rc(conn)
    with patch.object(related, "_rc", return_value=fake_rc), \
         patch.object(related, "_fetch_tmdb_collection_id", return_value=None), \
         patch.object(related, "get_evergreen_titles", return_value={"items": [], "total": 0}):
        r_ok = client.get("/api/movie/17959/related?limit=12")
        assert r_ok.status_code == 200
        body = r_ok.json()
        assert body["movie_id"] == 17959
        assert [i["id"] for i in body["franchise_items"]] == [17958]

        assert client.get("/api/movie/999999/related?limit=12").status_code == 404
        assert client.get("/api/movie/0/related?limit=12").status_code == 422
        assert client.get("/api/movie/17959/related?limit=0").status_code == 422
        assert client.get("/api/movie/17959/related?limit=99").status_code == 422


def test_avengers_returns_other_avengers_parts_and_marvel_universe():
    related.invalidate_related_cache()
    res = related.get_related_titles(97, limit=12)
    assert res is not None
    franchise = res["franchise_items"]
    assert len(franchise) >= 6
    titles_lower = [it["title"].lower() for it in franchise]
    assert any("the avengers" in t for t in titles_lower[:5])
    assert any("age of ultron" in t for t in titles_lower[:5])
    assert any("infinity war" in t for t in titles_lower[:5])
    for t in titles_lower:
        assert any(k in t for k in (
            "avengers", "spider-man", "spiderman", "doctor strange", "iron man",
            "captain america", "thor", "guardians of the galaxy", "black panther",
            "ant-man", "captain marvel", "black widow", "shang-chi", "eternals",
            "hulk", "deadpool", "wolverine", "thunderbolts", "x-men", "venom",
            "fantastic four", "morbius", "blade",
        )), f"Unexpected non-Marvel item in Avengers franchise row: {t}"
