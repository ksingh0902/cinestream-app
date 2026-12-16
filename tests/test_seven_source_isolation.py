"""Comprehensive regression tests for 7-source crawler isolation, PRMovies identity, and playback isolation."""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

import app.adapters.registry as registry
import app.api.routes_stream as rs
import app.sync as sync_mod
from scraper.store import connect


def _create_isolated_db(db_path: str) -> sqlite3.Connection:
    conn = connect(db_path)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(movies)").fetchall()}
    extra_cols = [
        ("source", "TEXT DEFAULT 'yomovies'"),
        ("source_id", "TEXT"),
        ("poster_url", "TEXT"),
        ("rating", "REAL"),
        ("detail_url", "TEXT"),
        ("player_url", "TEXT"),
        ("tmdb_id", "INTEGER"),
        ("player_kind", "TEXT DEFAULT 'iframe'"),
        ("servers_json", "TEXT"),
        ("resolved_at", "INTEGER"),
        ("is_hindi_dubbed", "INTEGER DEFAULT 0"),
        ("first_added_at", "INTEGER"),
        ("last_checked_at", "INTEGER"),
        ("last_updated_at", "INTEGER"),
    ]
    for name, ddl in extra_cols:
        if name not in cols:
            conn.execute(f"ALTER TABLE movies ADD COLUMN {name} {ddl}")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_movies_source_source_id ON movies(source, source_id)")
    conn.commit()
    return conn


class TestSevenSourceIsolation(unittest.TestCase):
    def setUp(self):
        rs._EPISODE_STREAM_CACHE.clear()
        rs._MOVIE_STREAM_CACHE.clear()

    def test_01_all_seven_sources_registered_independently(self):
        expected = {"yomovies", "prmovies", "dooflix", "ask4movie", "movies7", "moviesdrive", "flixmovie"}
        self.assertTrue(expected.issubset(set(registry.ADAPTERS.keys())))

    def test_02_seven_sources_coexist_for_same_canonical_movie_and_series(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            db_path = os.path.join(tmp, "test_iso.db")
            conn = _create_isolated_db(db_path)
            sources = ["yomovies", "prmovies", "dooflix", "ask4movie", "movies7", "moviesdrive", "flixmovie"]
            for idx, src in enumerate(sources, start=1):
                conn.execute(
                    "INSERT INTO movies (source, source_id, title, year, is_series, tmdb_id, url, embeds) VALUES (?, ?, ?, ?, 0, 999001, ?, ?)",
                    (src, f"mov-{src}-1", "Canonical Film (2026)", "2026", f"https://{src}.example/film-{idx}", json.dumps([{"url": f"https://{src}.example/embed"}])),
                )
                conn.execute(
                    "INSERT INTO movies (source, source_id, title, year, is_series, tmdb_id, url, embeds) VALUES (?, ?, ?, ?, 1, 284753, ?, ?)",
                    (src, f"ser-{src}-1", "Operation Safed Sagar (2026) Season 1", "2026", f"https://{src}.example/series-{idx}", json.dumps([{"url": f"https://{src}.example/s1e1"}])),
                )
            conn.commit()

            mov_count = conn.execute("SELECT COUNT(DISTINCT source) FROM movies WHERE tmdb_id=999001").fetchone()[0]
            ser_count = conn.execute("SELECT COUNT(DISTINCT source) FROM movies WHERE tmdb_id=284753").fetchone()[0]
            conn.close()
            self.assertEqual(mov_count, 7)
            self.assertEqual(ser_count, 7)

    def test_03_yomovies_and_prmovies_upsert_never_overwrite_each_other(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            db_path = os.path.join(tmp, "test_ym_pr.db")
            conn = _create_isolated_db(db_path)
            ym_item = {
                "title": "Operation Safed Sagar (2026) Season 1",
                "year": "2026",
                "url": "https://yomovies.example/safed-sagar/",
                "is_series": 1,
                "embeds": [{"code": "ym1", "url": "https://speedostream1.com/embed-ym1.html"}],
            }
            pr_item = {
                "title": "Operation Safed Sagar (2026) Season 1",
                "year": "2026",
                "url": "https://prmovies.example/safed-sagar/",
                "is_series": 1,
                "embeds": [{"code": "pr1", "url": "https://speedostream1.com/embed-pr1.html"}],
            }
            try:
                self.assertTrue(sync_mod.upsert_yomovies_item(conn, ym_item, 1700000000, source_name="yomovies"))
                self.assertTrue(sync_mod.upsert_yomovies_item(conn, pr_item, 1700000001, source_name="prmovies"))
                rows = conn.execute("SELECT source, url FROM movies ORDER BY source").fetchall()
            finally:
                conn.close()
            self.assertEqual([(r["source"], r["url"]) for r in rows], [
                ("prmovies", "https://prmovies.example/safed-sagar/"),
                ("yomovies", "https://yomovies.example/safed-sagar/"),
            ])

    def test_04_safed_sagar_ep1_native_vs_ep2_external_fallback_and_cache_isolation(self):
        ym_row = {
            "id": 525,
            "source": "yomovies",
            "title": "Operation Safed Sagar (2026) Season 1",
            "year": "2026",
            "is_series": 1,
            "tmdb_id": 284753,
            "url": "https://yomovies.example/safed-sagar/",
            "detail_url": None,
            "embeds": json.dumps([{"code": "dchoysa7f669", "url": "https://speedostream1.com/embed-dchoysa7f669.html"}]),
            "servers_json": None,
            "player_url": None,
            "resolved_at": None,
            "player_kind": None,
        }
        pr_row = {
            **ym_row,
            "id": 999,
            "source": "prmovies",
            "url": "https://prmovies.example/safed-sagar/",
            "embeds": json.dumps([{"code": "pr999", "url": "https://speedostream1.com/embed-pr999.html"}]),
        }

        class _Ctx:
            def __init__(self, row):
                self._row = row
            def __enter__(self):
                c = mock.MagicMock()
                c.execute.return_value.fetchone.return_value = self._row
                return c
            def __exit__(self, *a):
                return False

        ym_adapter = mock.MagicMock()
        ym_adapter._resolver.resolve.return_value = {"hls": "https://cdn.example.com/ym-ep1.m3u8"}
        ym_adapter._http.get.return_value = "<html></html>"

        pr_adapter = mock.MagicMock()
        pr_adapter._resolver.resolve.return_value = {"hls": "https://cdn.example.com/pr-ep1.m3u8"}
        pr_adapter._http.get.return_value = "<html></html>"

        def fake_reg(src):
            return pr_adapter if src == "prmovies" else ym_adapter

        with (
            mock.patch.object(rs.registry, "get", side_effect=fake_reg),
            mock.patch.object(
                rs,
                "enrich_stream_servers",
                return_value=(
                    "https://embed.vidsrc.si/embed/tv/284753/1/1",
                    [{"label": "VidSrc", "url": "https://embed.vidsrc.si/embed/tv/284753/1/1", "kind": "iframe"}],
                ),
            ),
        ):
            with mock.patch.object(rs, "get_db_connection", return_value=_Ctx(ym_row)):
                res_ym_ep1 = rs.stream(525, season=1, episode=1)
                res_ym_ep2 = rs.stream(525, season=1, episode=2)
            with mock.patch.object(rs, "get_db_connection", return_value=_Ctx(pr_row)):
                res_pr_ep1 = rs.stream(999, season=1, episode=1)

        self.assertTrue(res_ym_ep1["source_available"])
        self.assertFalse(res_ym_ep1["external_fallback"])
        self.assertIn("ym-ep1.m3u8", res_ym_ep1["url"])

        self.assertFalse(res_ym_ep2["source_available"])
        self.assertTrue(res_ym_ep2["external_fallback"])
        self.assertTrue(res_ym_ep2["servers"][0]["label"].startswith("External Fallback"))

        self.assertTrue(res_pr_ep1["source_available"])
        self.assertIn("pr-ep1.m3u8", res_pr_ep1["url"])
        self.assertNotEqual(res_ym_ep1["url"], res_pr_ep1["url"])

    def test_05_seven_sources_deduplicate_to_one_card_in_catalog_api(self):
        import app.api.routes_catalog as rc
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            db_path = os.path.join(tmp, "test_cat_dedup.db")
            conn = _create_isolated_db(db_path)
            sources = ["yomovies", "prmovies", "dooflix", "ask4movie", "movies7", "moviesdrive", "flixmovie"]
            for idx, src in enumerate(sources, start=1):
                conn.execute(
                    "INSERT INTO movies (source, source_id, title, year, is_series, tmdb_id, url, poster, updated_at) VALUES (?, ?, ?, ?, 0, 777001, ?, ?, ?)",
                    (src, f"cat-{src}-1", "Unified Film (2026)", "2026", f"https://{src}.example/u-{idx}", "https://img.example/p.jpg", 1700000100 - idx),
                )
            conn.commit()
            conn.close()

            def _open():
                c = sqlite3.connect(db_path)
                c.row_factory = sqlite3.Row
                return c

            with mock.patch.object(rc, "get_db_connection", side_effect=_open):
                res = rc.movies(page=1, per_page=36, sort="recent")
            matching = [it for it in res["items"] if "Unified Film" in (it.get("title") or "")]
            self.assertEqual(len(matching), 1)

    def test_06_prmovies_adapter_parses_listing_detail_and_resolves_stream(self):
        from app.adapters.prmovies import adapter as pr_adapter
        from scraper.extract import parse_detail, parse_listing

        listing_html = """
        <div class="ml-item">
          <a href="https://prmovies.institute/test-film-2026/" title="Test Film (2026)">
            <img data-original="https://img.example/test.jpg" />
            <h2>Test Film (2026)</h2>
          </a>
        </div>
        """
        detail_html = """
        <div class="mvic-desc"><h1>Test Film (2026)</h1></div>
        <div id="content-embed">
          <iframe src="https://speedostream1.com/embed-prtest99.html"></iframe>
        </div>
        """
        cards = parse_listing(listing_html, "https://prmovies.institute")
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["url"], "https://prmovies.institute/test-film-2026/")

        info = parse_detail(detail_html, "https://prmovies.institute/test-film-2026/")
        self.assertEqual(info["embeds"][0]["code"], "prtest99")

        with mock.patch.object(pr_adapter._resolver, "resolve", return_value={"hls": "https://cdn.example/pr.m3u8"}):
            with mock.patch.object(pr_adapter._http, "get", return_value=detail_html):
                stream_info = pr_adapter.resolve_stream("https://prmovies.institute/test-film-2026/")
        self.assertEqual(stream_info.kind, "hls")
        self.assertEqual(stream_info.url, "/proxy/hls?u=https%3A%2F%2Fcdn.example%2Fpr.m3u8")

    def test_07_search_endpoint_deduplicates_seven_sources_and_preserves_editions(self):
        import server.app as srv
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            db_path = os.path.join(tmp, "test_search_dedup.db")
            conn = _create_isolated_db(db_path)
            sources = ["yomovies", "prmovies", "dooflix", "ask4movie", "movies7", "moviesdrive", "flixmovie"]
            for idx, src in enumerate(sources, start=1):
                conn.execute(
                    "INSERT INTO movies (source, source_id, title, year, is_series, tmdb_id, url, poster, updated_at) VALUES (?, ?, ?, ?, 1, 284753, ?, ?, ?)",
                    (src, f"safed-{src}", "Operation Safed Sagar (2026) Season 1 (Netflix)", "2026", f"https://{src}.example/s-{idx}", "https://img.example/s.jpg", 1700000100 - idx),
                )
            # Different audio edition must NOT be merged
            conn.execute(
                "INSERT INTO movies (source, source_id, title, year, is_series, tmdb_id, url, poster, is_hindi_dubbed, updated_at) VALUES (?, ?, ?, ?, 1, 284753, ?, ?, 1, ?)",
                ("yomovies", "safed-hindi", "Operation Safed Sagar (2026) Season 1 Hindi Dubbed", "2026", "https://yomovies.example/s-hi", "https://img.example/s.jpg", 1700000000),
            )
            conn.commit()
            conn.close()

            c = sqlite3.connect(db_path)
            c.row_factory = sqlite3.Row
            try:
                with mock.patch.object(srv, "db", return_value=c):
                    res = srv.search_titles(q="Safed", limit=10)
            finally:
                c.close()

            self.assertEqual(len(res["items"]), 2)
            self.assertEqual(res["total"], 2)


if __name__ == "__main__":
    unittest.main()
