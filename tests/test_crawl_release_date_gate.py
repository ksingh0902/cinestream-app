import sqlite3
import unittest
from datetime import date
from unittest.mock import patch

from scraper.extract import (
    MIN_CRAWL_DATE,
    is_allowed_crawl_release,
    is_allowed_crawl_year,
)
from scraper.store import upsert


class CrawlReleaseDateGateTest(unittest.TestCase):
    def test_default_cutoff_is_may_5_2026(self):
        self.assertEqual(date(2026, 5, 5), MIN_CRAWL_DATE)

    def test_strict_boundary_may_5_rejected_may_6_allowed(self):
        self.assertFalse(is_allowed_crawl_release({"title": "Old (2025)", "year": "2025"}, lookup_tmdb=False))
        self.assertFalse(is_allowed_crawl_release({"title": "May 4 (2026)", "year": "2026", "release_date": "2026-05-04"}, lookup_tmdb=False))
        self.assertFalse(is_allowed_crawl_release({"title": "May 5 (2026)", "year": "2026", "release_date": "2026-05-05"}, lookup_tmdb=False))
        self.assertTrue(is_allowed_crawl_release({"title": "May 6 (2026)", "year": "2026", "release_date": "2026-05-06"}, lookup_tmdb=False))
        self.assertTrue(is_allowed_crawl_release({"title": "Dec (2026)", "year": "2026", "release_date": "2026-12-16"}, lookup_tmdb=False))
        self.assertTrue(is_allowed_crawl_release({"title": "Future (2027)", "year": "2027"}, lookup_tmdb=False))

    def test_unknown_date_fails_closed(self):
        self.assertFalse(is_allowed_crawl_release({"title": "No Date (2026)", "year": "2026"}, lookup_tmdb=False))
        self.assertFalse(is_allowed_crawl_release({"title": "No Year"}, lookup_tmdb=False))

    def test_tmdb_fallback_enforces_exact_date(self):
        with patch("scraper.extract.lookup_tmdb_release_date", return_value=date(2026, 5, 5)):
            self.assertFalse(is_allowed_crawl_release("2026", "Boundary Movie (2026)"))
        with patch("scraper.extract.lookup_tmdb_release_date", return_value=date(2026, 5, 6)):
            self.assertTrue(is_allowed_crawl_release("2026", "Allowed Movie (2026)"))
        with patch("scraper.extract.lookup_tmdb_release_date", return_value=None):
            self.assertFalse(is_allowed_crawl_release("2026", "Unknown Movie (2026)"))

    def test_is_allowed_crawl_year_rejects_pre_2026_and_pre_cutoff_dates(self):
        self.assertFalse(is_allowed_crawl_year("2025", "Old (2025)"))
        self.assertFalse(is_allowed_crawl_year({"title": "May 5 (2026)", "year": "2026", "release_date": "2026-05-05"}))
        self.assertTrue(is_allowed_crawl_year({"title": "May 6 (2026)", "year": "2026", "release_date": "2026-05-06"}))

    def test_store_upsert_blocks_new_pre_cutoff_insert(self):
        con = sqlite3.connect(":memory:")
        con.execute(
            "CREATE TABLE movies (id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT, source_id TEXT, url TEXT UNIQUE, title TEXT, year TEXT, is_series INTEGER, updated_at INTEGER, quality TEXT, best_quality TEXT, first_added_at INTEGER, UNIQUE(source, source_id))"
        )
        upsert(
            con,
            {
                "source": "yomovies",
                "source_id": "old-1",
                "url": "https://example.com/old",
                "title": "Old Movie (2025)",
                "year": "2025",
                "is_series": 0,
            },
        )
        self.assertEqual(0, con.execute("SELECT COUNT(*) FROM movies").fetchone()[0])

        with patch("scraper.extract.lookup_tmdb_release_date", return_value=date(2026, 5, 6)):
            upsert(
                con,
                {
                    "source": "yomovies",
                    "source_id": "new-1",
                    "url": "https://example.com/new",
                    "title": "New Movie (2026)",
                    "year": "2026",
                    "is_series": 0,
                },
            )
        self.assertEqual(1, con.execute("SELECT COUNT(*) FROM movies").fetchone()[0])
        con.close()


if __name__ == "__main__":
    unittest.main()
