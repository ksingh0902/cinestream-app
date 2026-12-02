"""Comprehensive tests for CINEMY OTT Trending & Evergreen ranking, decay, rotation, and overlap control."""
from __future__ import annotations

import os
import shutil
import tempfile
import time
import unittest

from app.db.migrate import migrate_database
from app.discovery import invalidate_discovery_cache
from app.discovery.popular import get_evergreen_titles
from app.discovery.ranking import (
    EVERGREEN_REFRESH_INTERVAL,
    TRENDING_REFRESH_INTERVAL,
    RankingSnapshotCache,
    recency_decay_weight,
)
from app.discovery.trending import get_trending_titles
from scraper.store import connect, upsert


class TestOttTrendingAndEvergreenRanking(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.mkdtemp(prefix="cinemy_ott_rank_")
        cls.db_path = os.path.join(cls.temp_dir, "ott_rank.db")
        cls._prev_db_path = os.environ.get("DB_PATH")
        os.environ["DB_PATH"] = cls.db_path

        con = connect(cls.db_path)
        con.close()
        migrate_database(cls.db_path)

        now = int(time.time())
        con = connect(cls.db_path)
        cls.ids: dict[str, int] = {}

        # Seed 65 recent 2024-2026 candidates (movies & series) for Trending
        for i in range(1, 66):
            is_s = 1 if i % 3 == 0 else 0
            yr = str(2024 + (i % 3))  # 2024, 2025, 2026
            rating = round(7.2 + (i % 18) * 0.1, 1)
            url = f"https://ex.com/tr/tr-{i}"
            upsert(con, {
                "url": url,
                "title": f"Hot Release {i}",
                "year": yr,
                "genres": ["Action", "Thriller"] if i % 2 == 0 else ["Bollywood", "Drama"],
                "actors": ["Actor A", "Actor B", "Actor C"],
                "director": ["Dir A"],
                "country": ["India"] if i % 2 == 1 else ["United States"],
                "language": "Hindi" if i % 2 == 1 else "English",
                "quality": "4K" if i % 4 == 0 else "1080p",
                "rating": rating,
                "is_series": is_s,
                "source": "yomovies" if i % 2 == 0 else "moviesdrive",
                "source_id": f"tr-{i}",
                "poster": f"https://ex.com/p/tr-{i}.jpg",
                "synopsis": f"Recent hot title number {i} with strong viewer momentum.",
            })
            # Stagger first_added_at from today to 30 days ago
            added_ts = now - ((i % 30) * 86400)
            con.execute(
                "UPDATE movies SET rating=?, language=?, is_series=?, first_added_at=?, updated_at=?, tmdb_id=? WHERE url=?",
                (rating, "Hindi" if i % 2 == 1 else "English", is_s, added_ts, added_ts, 500000 + i, url),
            )
            cls.ids[f"tr-{i}"] = int(con.execute("SELECT id FROM movies WHERE url=?", (url,)).fetchone()[0])

        # Seed 65 established 1995-2021 classics (movies & series) for Evergreen
        for i in range(1, 66):
            is_s = 1 if i % 2 == 0 else 0
            yr = str(1995 + (i % 26))
            rating = round(8.3 + (i % 10) * 0.1, 1)  # 8.3..9.2
            url = f"https://ex.com/ev/ev-{i}"
            upsert(con, {
                "url": url,
                "title": f"Timeless Classic {i}",
                "year": yr,
                "genres": ["Drama", "Crime"] if i % 2 == 0 else ["Bollywood", "Drama"],
                "actors": ["Star 1", "Star 2", "Star 3", "Star 4", "Star 5"],
                "director": ["Master Dir"],
                "country": ["India"] if i % 3 == 0 else ["United States"],
                "language": "Hindi" if i % 3 == 0 else "English",
                "quality": "1080p",
                "rating": rating,
                "is_series": is_s,
                "source": "yomovies" if i % 2 == 0 else "dooflix",
                "source_id": f"ev-{i}",
                "poster": f"https://ex.com/p/ev-{i}.jpg",
                "synopsis": f"Acclaimed classic title number {i} beloved across generations.",
            })
            old_ts = now - (120 * 86400)
            con.execute(
                "UPDATE movies SET rating=?, language=?, is_series=?, first_added_at=?, updated_at=?, tmdb_id=? WHERE url=?",
                (rating, "Hindi" if i % 3 == 0 else "English", is_s, old_ts, old_ts, 600000 + i, url),
            )
            cls.ids[f"ev-{i}"] = int(con.execute("SELECT id FROM movies WHERE url=?", (url,)).fetchone()[0])

        # Seed an unplayable title (missing poster) -> must be excluded from both rows
        upsert(con, {
            "url": "https://ex.com/bad/no-poster",
            "title": "Unavailable Title",
            "year": "2026",
            "genres": ["Action"],
            "rating": 9.1,
            "is_series": 0,
            "source": "yomovies",
            "source_id": "bad-1",
            "poster": "",
        })

        con.commit()
        con.close()

    @classmethod
    def tearDownClass(cls):
        invalidate_discovery_cache()
        if cls._prev_db_path is None:
            os.environ.pop("DB_PATH", None)
        else:
            os.environ["DB_PATH"] = cls._prev_db_path
        shutil.rmtree(cls.temp_dir, ignore_errors=True)

    def setUp(self):
        invalidate_discovery_cache()
        con = connect(self.db_path)
        con.execute("DROP TABLE IF EXISTS viewer_activity")
        con.commit()
        con.close()

    def test_01_time_decay_is_monotonic_and_bounded(self):
        w_today = recency_decay_weight(0.0, half_life_days=3.0)
        w_1d = recency_decay_weight(1.0, half_life_days=3.0)
        w_3d = recency_decay_weight(3.0, half_life_days=3.0)
        w_7d = recency_decay_weight(7.0, half_life_days=3.0)
        w_30d = recency_decay_weight(30.0, half_life_days=3.0)
        self.assertEqual(w_today, 1.0)
        self.assertAlmostEqual(w_3d, 0.5, places=4)
        self.assertTrue(w_today > w_1d > w_3d > w_7d > w_30d > 0.0)

    def test_02_trending_recent_activity_outranks_stale_activity(self):
        now = int(time.time())
        con = connect(self.db_path)
        con.execute(
            """
            CREATE TABLE viewer_activity (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                viewer_id TEXT NOT NULL,
                movie_id INTEGER NOT NULL,
                watched_seconds REAL DEFAULT 0,
                duration_seconds REAL DEFAULT 0,
                created_at INTEGER NOT NULL
            )
            """
        )
        hot_id = self.ids["tr-10"]
        stale_id = self.ids["tr-20"]
        for u in range(1, 5):
            # Hot title watched today
            con.execute(
                "INSERT INTO viewer_activity (viewer_id, movie_id, watched_seconds, duration_seconds, created_at) VALUES (?, ?, ?, ?, ?)",
                (f"viewer:{u}", hot_id, 5400, 6000, now - 3600),
            )
            # Stale title watched 12 days ago by the same number of viewers
            con.execute(
                "INSERT INTO viewer_activity (viewer_id, movie_id, watched_seconds, duration_seconds, created_at) VALUES (?, ?, ?, ?, ?)",
                (f"viewer:{u}", stale_id, 5400, 6000, now - 12 * 86400),
            )
        con.commit()
        con.close()

        res = get_trending_titles(limit=50, window_days=14, date_key="2026-12-03", now_ts=now)
        ids = [it["id"] for it in res["items"]]
        self.assertIn(hot_id, ids)
        self.assertIn(stale_id, ids)
        self.assertLess(ids.index(hot_id), ids.index(stale_id))

    def test_03_trending_50_limit_no_duplicates_deterministic_and_daily_rotation(self):
        d1_a = get_trending_titles(limit=50, date_key="2026-12-01")
        invalidate_discovery_cache()
        d1_b = get_trending_titles(limit=50, date_key="2026-12-01")
        d2 = get_trending_titles(limit=50, date_key="2026-12-02")

        ids1a = [x["id"] for x in d1_a["items"]]
        ids1b = [x["id"] for x in d1_b["items"]]
        ids2 = [x["id"] for x in d2["items"]]

        self.assertEqual(len(ids1a), 50)
        self.assertEqual(len(set(ids1a)), 50)
        self.assertEqual(ids1a, ids1b)  # Deterministic
        self.assertNotEqual(ids1a, ids2)  # Controlled daily movement
        # Unavailable title must never appear
        self.assertNotIn("Unavailable Title", [x["title"] for x in d1_a["items"]])

    def test_04_evergreen_50_limit_long_term_over_spike_and_balanced_movies_series(self):
        now = int(time.time())
        con = connect(self.db_path)
        con.execute(
            """
            CREATE TABLE viewer_activity (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                viewer_id TEXT NOT NULL,
                movie_id INTEGER NOT NULL,
                watched_seconds REAL DEFAULT 0,
                duration_seconds REAL DEFAULT 0,
                created_at INTEGER NOT NULL
            )
            """
        )
        # Sustained multi-day classic engagement vs 1-day spike on a 2026 release
        classic_id = self.ids["ev-5"]
        spike_id = self.ids["tr-5"]
        for d in range(1, 9):
            con.execute(
                "INSERT INTO viewer_activity (viewer_id, movie_id, watched_seconds, duration_seconds, created_at) VALUES (?, ?, ?, ?, ?)",
                (f"viewer:loyal-{d}", classic_id, 6000, 6500, now - d * 5 * 86400),
            )
        con.execute(
            "INSERT INTO viewer_activity (viewer_id, movie_id, watched_seconds, duration_seconds, created_at) VALUES (?, ?, ?, ?, ?)",
            ("viewer:spike-1", spike_id, 600, 6000, now - 600),
        )
        con.commit()
        con.close()

        ev1 = get_evergreen_titles(limit=50, period_key="2026-week-49")
        invalidate_discovery_cache()
        ev1_repeat = get_evergreen_titles(limit=50, period_key="2026-week-49")
        ev2 = get_evergreen_titles(limit=50, period_key="2026-week-50")

        ids1 = [x["id"] for x in ev1["items"]]
        self.assertEqual(len(ids1), 50)
        self.assertEqual(len(set(ids1)), 50)
        self.assertEqual(ids1, [x["id"] for x in ev1_repeat["items"]])  # Deterministic
        self.assertNotEqual(ids1, [x["id"] for x in ev2["items"]])  # Weekly rotation

        # Top 12 visible cards must contain BOTH movies and series (balanced interleaving)
        top12 = ev1["items"][:12]
        self.assertGreater(sum(1 for x in top12 if not x.get("is_series")), 0)
        self.assertGreater(sum(1 for x in top12 if x.get("is_series")), 0)

        # Sustained classic appears in Evergreen and outranks a 1-day spike
        self.assertIn(classic_id, ids1)
        if spike_id in ids1:
            self.assertLess(ids1.index(classic_id), ids1.index(spike_id))

    def test_05_editorial_protection_and_cross_row_diversity_and_snapshot_cache(self):
        protected_id = self.ids["ev-60"]
        ev_prot = get_evergreen_titles(limit=50, period_key="2026-week-49", editorial_ids={protected_id})
        self.assertIn(protected_id, [x["id"] for x in ev_prot["items"][:25]])

        tr = get_trending_titles(limit=50, date_key="2026-12-03")
        ev = get_evergreen_titles(limit=50, period_key="2026-week-49")
        tr_ids = {x["id"] for x in tr["items"]}
        ev_ids = {x["id"] for x in ev["items"]}
        # Strong discovery diversity across rows (overlap stays low)
        self.assertLessEqual(len(tr_ids & ev_ids), 10)

        # Configurable refresh intervals & snapshot cache behavior
        self.assertGreaterEqual(TRENDING_REFRESH_INTERVAL, 60)
        self.assertGreaterEqual(EVERGREEN_REFRESH_INTERVAL, 60)
        cache = RankingSnapshotCache(max_entries=4, ttl_seconds=60.0)
        cache.set(("k1",), {"v": 1})
        self.assertEqual(cache.get(("k1",)), {"v": 1})
        cache.clear()
        self.assertIsNone(cache.get(("k1",)))


if __name__ == "__main__":
    unittest.main()

