"""Tests for OTT-style smart search (exact, prefix, token, fuzzy, Did-you-mean, perf)."""
from __future__ import annotations

import sqlite3
import time

from app.discovery import smart_search


def _build_db() -> sqlite3.Connection:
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
            is_series INTEGER DEFAULT 0,
            source TEXT DEFAULT 'yomovies',
            genres TEXT,
            is_hindi_dubbed INTEGER DEFAULT 0,
            updated_at INTEGER DEFAULT 1700000000
        )
        """
    )
    rows = [
        (1, "Avengers: Endgame (2019) Hindi Dubbed", "2019", "p1", "4K", "8.4", 0, "yomovies", '["Action"]', 1, 1),
        (2, "The Avengers", "2012", "p2", "1080p", "8.0", 0, "yomovies", '["Action"]', 0, 2),
        (3, "Batman Begins", "2005", "p3", "1080p", "8.2", 0, "yomovies", '["Action"]', 0, 3),
        (4, "The Batman", "2022", "p4", "4K", "7.8", 0, "yomovies", '["Action"]', 0, 4),
        (5, "Harry Potter and the Chamber of Secrets", "2002", "p5", "1080p", "7.4", 0, "yomovies", '["Fantasy"]', 0, 5),
        (6, "John Wick", "2014", "p6", "4K", "7.4", 0, "yomovies", '["Action"]', 0, 6),
        (7, "John Wick: Chapter 2", "2017", "p7", "1080p", "7.4", 0, "yomovies", '["Action"]', 0, 7),
        (8, "Spider-Man: No Way Home", "2021", "p8", "4K", "8.2", 0, "yomovies", '["Action"]', 0, 8),
        (9, "Fast & Furious", "2009", "p9", "1080p", "6.5", 0, "yomovies", '["Action"]', 0, 9),
        (10, "Fast & Furious 9", "2021", "p10", "4K", "5.2", 0, "yomovies", '["Action"]', 0, 10),
        (11, "Batman", "1989", "p11", "1080p", "7.5", 0, "yomovies", '["Action"]', 0, 11),
        (12, "Cat", "2022", "p12", "1080p", "6.0", 0, "yomovies", '["Drama"]', 0, 12),
    ]
    conn.executemany("INSERT INTO movies VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
    conn.commit()
    return conn


def test_damerau_levenshtein_transposition():
    assert smart_search.damerau_levenshtein("jhon", "john") == 1
    assert smart_search.damerau_levenshtein("avngers", "avengers") == 1
    assert smart_search.damerau_levenshtein("batmn", "batman") == 1
    assert smart_search.damerau_levenshtein("furios", "furious") == 1


def test_typo_queries_find_expected_titles_and_suggest():
    smart_search.invalidate_search_index()
    conn = _build_db()

    cases = [
        ("Avngers", "Avengers"),
        ("Batmn", "Batman"),
        ("Harri Poter", "Harry Potter"),
        ("Jhon Wick", "John Wick"),
        ("Fast Furios", "Fast & Furious"),
    ]
    for query, expected_sub in cases:
        res = smart_search.search_catalog(conn, query, limit=10)
        assert res["items"], f"No results for {query}"
        assert any(expected_sub.lower() in i["title"].lower() for i in res["items"]), (
            f"Expected {expected_sub} in results for {query}, got {[i['title'] for i in res['items']]}"
        )
        assert res["match_mode"] == "fuzzy"
        assert res["suggestion"] is not None


def test_partial_and_exact_ranking():
    smart_search.invalidate_search_index()
    conn = _build_db()

    spider = smart_search.search_catalog(conn, "Spider", limit=10)
    assert any("Spider-Man" in i["title"] for i in spider["items"])
    assert spider["match_mode"] in ("prefix", "token")

    exact = smart_search.search_catalog(conn, "Batman", limit=10)
    assert exact["items"][0]["title"] == "Batman"
    assert exact["match_mode"] == "exact"
    assert exact["suggestion"] is None


def test_empty_and_short_queries_and_no_noisy_fuzzy():
    smart_search.invalidate_search_index()
    conn = _build_db()

    assert smart_search.search_catalog(conn, "", limit=10)["items"] == []
    assert smart_search.search_catalog(conn, "   ", limit=10)["items"] == []
    # 1-char query must not trigger fuzzy noise
    one = smart_search.search_catalog(conn, "z", limit=10)
    assert one["items"] == []
    assert one["match_mode"] == "empty"
    # Short unrelated word "car" must NOT fuzzily match "Cat" with len<=3 exact rule
    car = smart_search.search_catalog(conn, "car", limit=10)
    assert car["items"] == []


def test_punctuation_normalization():
    smart_search.invalidate_search_index()
    conn = _build_db()

    res = smart_search.search_catalog(conn, "Fast Furious", limit=10)
    assert any("Fast & Furious" in i["title"] for i in res["items"])


def test_real_local_catalogue_performance_and_examples():
    import os
    db_path = "yomovies.db"
    if not os.path.exists(db_path):
        return
    smart_search.invalidate_search_index()
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    # Warm index
    t0 = time.perf_counter()
    res = smart_search.search_catalog(conn, "Avngers", limit=10)
    t_warm = (time.perf_counter() - t0) * 1000
    assert any("avenger" in i["title"].lower() for i in res["items"])

    t1 = time.perf_counter()
    res2 = smart_search.search_catalog(conn, "Jhon Wick", limit=10)
    t_query = (time.perf_counter() - t1) * 1000
    assert any("john wick" in i["title"].lower() for i in res2["items"])
    assert t_query < 500.0, f"Fuzzy query too slow: {t_query:.1f}ms (warm={t_warm:.1f}ms)"
    conn.close()
