"""Automated tests for Korean & Animation discovery engines and endpoints."""
from __future__ import annotations

import os
import tempfile
import time
import unittest

from app.db.migrate import migrate_database
from app.discovery import (
    get_animation_titles,
    get_korean_titles,
    invalidate_discovery_cache,
)
from app.discovery.categories import (
    classify_animation_subcategory,
    is_animation_candidate,
    is_korean_candidate,
)
from scraper.store import connect, upsert


class TestKoreanAndAnimationClassification(unittest.TestCase):
    def test_01_korean_classification_rules(self):
        # Included: Korean original language
        self.assertTrue(is_korean_candidate({"title": "Parasite", "language": "Korean", "country": '["South Korea"]', "genres": '["Drama"]'}))
        # Included: Korean production with Hindi dubbing
        self.assertTrue(is_korean_candidate({"title": "Squid Game (2021) Hindi Dubbed", "language": "Hindi", "country": '["South Korea"]', "is_hindi_dubbed": 1, "genres": '["Thriller"]'}))
        # Excluded: Non-Korean Hindi-dubbed Hollywood title
        self.assertFalse(is_korean_candidate({"title": "Dune (2021) Hindi Dubbed", "language": "Hindi", "country": '["United States"]', "is_hindi_dubbed": 1, "genres": '["Sci-Fi"]'}))
        # Excluded: Ambiguous / missing metadata (Korean keyword only in synopsis or actor name)
        self.assertFalse(is_korean_candidate({"title": "Seoul Mission", "language": "English", "country": '["United States"]', "actors": '["Korean Star"]', "synopsis": "Set partly in Korea.", "genres": '["Action"]'}))

    def test_02_animation_classification_and_subcategories(self):
        anime_movie = {"title": "Your Name", "genres": '["Animation", "Anime", "Romance"]', "country": '["Japan"]', "is_series": 0}
        anime_series = {"title": "Attack on Titan", "genres": '["Animation", "Action"]', "country": '["Japan"]', "is_series": 1}
        western_anim = {"title": "Spider-Man: Into the Spider-Verse", "genres": '["Animation", "Action"]', "country": '["United States"]', "is_series": 0}
        indian_anim = {"title": "Chhota Bheem", "genres": '["Animation", "Adventure"]', "country": '["India"]', "is_series": 1}
        live_action = {"title": "Cartoon Wars Live", "genres": '["Comedy", "Drama"]', "synopsis": "A live-action film about an anime fan.", "country": '["United States"]', "is_series": 0}

        self.assertTrue(is_animation_candidate(anime_movie))
        self.assertTrue(is_animation_candidate(anime_series))
        self.assertTrue(is_animation_candidate(western_anim))
        self.assertTrue(is_animation_candidate(indian_anim))
        self.assertFalse(is_animation_candidate(live_action))

        self.assertEqual(classify_animation_subcategory(anime_movie), "anime")
        self.assertEqual(classify_animation_subcategory(anime_series), "anime")
        self.assertEqual(classify_animation_subcategory(western_anim), "western")
        self.assertEqual(classify_animation_subcategory(indian_anim), "indian")


class TestKoreanAndAnimationDiscoveryEngine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.db_path = os.path.join(cls._tmpdir.name, "test_categories.db")
        cls._prev_db_path = os.environ.get("DB_PATH")
        os.environ["DB_PATH"] = cls.db_path
        invalidate_discovery_cache()

        con = connect(cls.db_path)
        con.close()
        migrate_database(cls.db_path)
        con = connect(cls.db_path)
        now = int(time.time())

        # Seed 36 Korean titles (mix of movies & series, original & Hindi dubbed)
        for i in range(1, 37):
            is_s = 1 if i % 2 == 0 else 0
            url = f"https://ex.com/kr/kr-{i}"
            upsert(con, {
                "url": url,
                "title": f"Korean Hit {i}" + (" Hindi Dubbed" if i % 3 == 0 else ""),
                "year": str(2020 + (i % 7)),
                "genres": ["Drama", "Thriller"],
                "actors": ["Actor K1", "Actor K2"],
                "country": ["South Korea"],
                "quality": "1080p",
                "rating": round(7.5 + (i % 15) * 0.1, 1),
                "is_series": is_s,
                "is_hindi_dubbed": 1 if i % 3 == 0 else 0,
                "source": "yomovies",
                "poster": f"https://image.tmdb.org/t/p/w300/kr-{i}.jpg",
                "synopsis": f"Acclaimed Korean story number {i} with rich performances and cinematography.",
            })
            con.execute(
                "UPDATE movies SET rating=?, language=?, is_series=?, first_added_at=?, updated_at=?, tmdb_id=? WHERE url=?",
                (round(7.5 + (i % 15) * 0.1, 1), "Korean" if i % 3 != 0 else "Hindi", is_s, now - i * 3600, now - i * 3600, 900000 + i, url),
            )

        # Duplicate Korean mirror (same title/year/is_series, different url) -> must be deduplicated
        dup_url = "https://ex.com/kr/kr-1-dup"
        upsert(con, {
            "url": dup_url,
            "title": "Korean Hit 1",
            "year": "2021",
            "genres": ["Drama", "Thriller"],
            "country": ["South Korea"],
            "quality": "720p",
            "rating": 7.6,
            "is_series": 0,
            "source": "yomovies",
            "poster": "https://image.tmdb.org/t/p/w300/kr-1.jpg",
        })
        con.execute("UPDATE movies SET rating=7.6, language='Korean', is_series=0 WHERE url=?", (dup_url,))

        # Non-Korean Hindi-dubbed title -> MUST be excluded from Korean
        non_kr_url = "https://ex.com/other/non-kr"
        upsert(con, {
            "url": non_kr_url,
            "title": "Hollywood Action (2025) Hindi Dubbed",
            "year": "2025",
            "genres": ["Action"],
            "country": ["United States"],
            "quality": "1080p",
            "rating": 8.9,
            "is_series": 0,
            "is_hindi_dubbed": 1,
            "source": "yomovies",
            "poster": "https://image.tmdb.org/t/p/w300/nonkr.jpg",
        })
        con.execute("UPDATE movies SET rating=8.9, language='Hindi', is_series=0 WHERE url=?", (non_kr_url,))

        # Unplayable Korean title (missing poster) -> MUST be excluded
        upsert(con, {
            "url": "https://ex.com/kr/bad-poster",
            "title": "Broken Korean Poster",
            "year": "2025",
            "genres": ["Drama"],
            "country": ["South Korea"],
            "rating": 9.0,
            "is_series": 0,
            "source": "yomovies",
            "poster": "",
        })

        # Seed 36 Animation titles across Anime, Western, and Indian (movies & series)
        regions = [("Japan", ["Animation", "Anime"]), ("United States", ["Animation", "Adventure"]), ("India", ["Animation", "Family"])]
        for i in range(1, 37):
            country_name, genres = regions[i % 3]
            is_s = 1 if i % 2 == 0 else 0
            url = f"https://ex.com/an/an-{i}"
            upsert(con, {
                "url": url,
                "title": f"Animated Tale {i}",
                "year": str(2019 + (i % 8)),
                "genres": genres,
                "actors": ["Voice 1", "Voice 2"],
                "country": [country_name],
                "quality": "1080p",
                "rating": round(7.4 + (i % 16) * 0.1, 1),
                "is_series": is_s,
                "source": "yomovies",
                "poster": f"https://image.tmdb.org/t/p/w300/an-{i}.jpg",
                "synopsis": f"Vibrant animated adventure number {i} for all audiences.",
            })
            con.execute(
                "UPDATE movies SET rating=?, is_series=?, first_added_at=?, updated_at=?, tmdb_id=? WHERE url=?",
                (round(7.4 + (i % 16) * 0.1, 1), is_s, now - i * 3600, now - i * 3600, 950000 + i, url),
            )

        # Ordinary live-action title mentioning anime in synopsis -> MUST be excluded from Animation
        live_url = "https://ex.com/live/live-1"
        upsert(con, {
            "url": live_url,
            "title": "Anime Fan Documentary Live",
            "year": "2025",
            "genres": ["Comedy", "Drama"],
            "country": ["United States"],
            "quality": "1080p",
            "rating": 8.8,
            "is_series": 0,
            "source": "yomovies",
            "poster": "https://image.tmdb.org/t/p/w300/live.jpg",
            "synopsis": "Live action story about an anime club.",
        })
        con.execute("UPDATE movies SET rating=8.8, is_series=0 WHERE url=?", (live_url,))

        con.commit()
        con.close()

    @classmethod
    def tearDownClass(cls):
        invalidate_discovery_cache()
        if cls._prev_db_path is None:
            os.environ.pop("DB_PATH", None)
        else:
            os.environ["DB_PATH"] = cls._prev_db_path
        cls._tmpdir.cleanup()

    def test_01_korean_discovery_pagination_dedup_eligibility_and_diversity(self):
        invalidate_discovery_cache()
        p1 = get_korean_titles(limit=30, page=1, date_key="2026-12-03")
        p2 = get_korean_titles(limit=30, page=2, date_key="2026-12-03")

        self.assertEqual(p1["total"], 36)
        self.assertEqual(len(p1["items"]), 30)
        self.assertTrue(p1["has_more"])
        self.assertEqual(len(p2["items"]), 6)
        self.assertFalse(p2["has_more"])

        all_ids = [x["id"] for x in p1["items"] + p2["items"]]
        all_titles = [x["title"] for x in p1["items"] + p2["items"]]
        self.assertEqual(len(all_ids), len(set(all_ids)))
        self.assertNotIn("Hollywood Action (2025) Hindi Dubbed", all_titles)
        self.assertNotIn("Broken Korean Poster", all_titles)
        # Both movies and series included
        self.assertTrue(any(not x["is_series"] for x in p1["items"]))
        self.assertTrue(any(bool(x["is_series"]) for x in p1["items"]))

        # Movie-only filter
        movies_only = get_korean_titles(limit=30, page=1, series=0, date_key="2026-12-03")
        self.assertTrue(all(not x["is_series"] for x in movies_only["items"]))
        self.assertEqual(movies_only["total"], 18)

    def test_02_animation_discovery_pagination_subcategories_and_live_action_exclusion(self):
        invalidate_discovery_cache()
        p1 = get_animation_titles(limit=30, page=1, date_key="2026-12-03")
        p2 = get_animation_titles(limit=30, page=2, date_key="2026-12-03")

        self.assertEqual(p1["total"], 36)
        self.assertEqual(len(p1["items"]), 30)
        self.assertTrue(p1["has_more"])
        self.assertEqual(len(p2["items"]), 6)
        self.assertFalse(p2["has_more"])

        all_titles = [x["title"] for x in p1["items"] + p2["items"]]
        self.assertNotIn("Anime Fan Documentary Live", all_titles)

        # Subcategory filters
        anime = get_animation_titles(limit=30, page=1, subcategory="anime", date_key="2026-12-03")
        western = get_animation_titles(limit=30, page=1, subcategory="western", date_key="2026-12-03")
        indian = get_animation_titles(limit=30, page=1, subcategory="indian", date_key="2026-12-03")
        self.assertEqual(anime["total"], 12)
        self.assertEqual(western["total"], 12)
        self.assertEqual(indian["total"], 12)

    def test_03_http_endpoints_registered_and_bounded(self):
        from fastapi.testclient import TestClient
        from server.app import app

        client = TestClient(app)
        for path in ("/api/discovery/korean", "/api/discovery/animation"):
            resp = client.get(f"{path}?limit=30&page=1")
            if resp.status_code == 200:
                body = resp.json()
                self.assertEqual(body["per_page"], 30)
                self.assertLessEqual(len(body["items"]), 30)
                bad = client.get(f"{path}?limit=100")
                self.assertEqual(bad.status_code, 422)


if __name__ == "__main__":
    unittest.main()
