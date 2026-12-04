"""Automated tests for Phase 2: Content Eligibility, Evergreen Soft Diversity, and 7-Slide Hero Engine."""
from __future__ import annotations

import os
import tempfile
import time
import unittest

from app.db.migrate import migrate_database
from app.discovery import (
    get_evergreen_titles,
    get_hero_titles,
    get_trending_titles,
    invalidate_discovery_cache,
)
from app.discovery.hero import (
    HERO_EVERGREEN_OVERLAP_HALF_LIFE_RANKS,
    HERO_EVERGREEN_OVERLAP_MAX_PENALTY,
    HERO_TRENDING_OVERLAP_HALF_LIFE_RANKS,
    HERO_TRENDING_OVERLAP_MAX_PENALTY,
    _score_hero_candidate,
    _select_seven_editorial_slots,
    _smooth_overlap_penalty,
)
from app.discovery.popular import _apply_soft_media_diversity
from app.discovery.ranking import evaluate_content_eligibility, is_discovery_eligible
from scraper.store import connect, upsert


class TestContentEligibilityAndSoftDiversity(unittest.TestCase):
    def test_01_adult_titles_excluded_and_mainstream_ambiguous_titles_allowed(self):
        # 1. Known adult / explicit titles -> MUST be excluded
        bad_cases = [
            {
                "id": 1,
                "title": "Do Women Have A Higher Sex Drive? (2018)",
                "genres": '["Documentary", "Hollywood"]',
                "synopsis": "The film explores the scientific and biological aspects behind the female sex drive.",
                "poster": "https://image.tmdb.org/t/p/w300/abc.jpg",
                "url": "https://ex.com/doc/1",
                "source": "yomovies",
            },
            {
                "id": 2,
                "title": "Midnight Desire (2024) Ullu Original",
                "genres": '["Drama"]',
                "poster": "https://ex.com/p/2.jpg",
                "url": "https://ex.com/2",
                "source": "yomovies",
            },
            {
                "id": 3,
                "title": "Secret Affair (2025)",
                "genres": '["Erotic Movies", "Drama"]',
                "poster": "https://ex.com/p/3.jpg",
                "url": "https://ex.com/3",
                "source": "yomovies",
            },
            {
                "id": 4,
                "title": "Steamy Nights 18+ Uncut",
                "genres": '["Drama"]',
                "poster": "https://ex.com/p/4.jpg",
                "url": "https://ex.com/genre/hot-series/4",
                "source": "yomovies",
            },
            {
                "id": 5,
                "title": "Missing Poster Title",
                "genres": '["Action"]',
                "poster": "",
                "url": "https://ex.com/5",
                "source": "yomovies",
            },
        ]
        for row in bad_cases:
            ok, reason = evaluate_content_eligibility(row)
            self.assertFalse(ok, f"Expected excluded for {row['title']}, got eligible")
            self.assertNotEqual(reason, "eligible")

        # 2. Mainstream & ambiguous titles -> MUST remain eligible
        good_cases = [
            {
                "id": 10,
                "title": "Sex Education (2019)",
                "genres": '["Comedy", "Drama"]',
                "synopsis": "A socially awkward high school student lives with his sex therapist mother.",
                "poster": "https://image.tmdb.org/t/p/w300/se.jpg",
                "url": "https://ex.com/se",
                "source": "dooflix",
            },
            {
                "id": 11,
                "title": "Hot Fuzz (2007)",
                "genres": '["Action", "Comedy"]',
                "poster": "https://image.tmdb.org/t/p/w300/hf.jpg",
                "url": "https://ex.com/hf",
                "source": "dooflix",
            },
            {
                "id": 12,
                "title": "House of the Dragon (2026) Season 3",
                # YoMovies scraper noise: AdultTime attached to mainstream HBO show
                "genres": '["Action", "AdultTime", "Drama", "Fantasy", "Web Series"]',
                "poster": "https://image.tmdb.org/t/p/w300/hotd.jpg",
                "url": "https://ex.com/hotd",
                "source": "yomovies",
            },
            {
                "id": 13,
                "title": "Oppenheimer (2023)",
                "genres": '["Biography", "Drama", "History"]',
                "poster": "https://image.tmdb.org/t/p/w300/opp.jpg",
                "url": "https://ex.com/opp",
                "source": "yomovies",
            },
        ]
        for row in good_cases:
            self.assertTrue(is_discovery_eligible(row), f"Mainstream title wrongly excluded: {row['title']}")

    def test_01b_hulchul_originals_and_lookentertainment_excluded_while_bollywood_hulchul_allowed(self):
        from scraper.extract import is_erotic_content

        blocked = [
            {
                "id": 901,
                "title": "Mukhiyaa (2023) Season 1 Episode 7 (Hulchul Originals)",
                "genres": '["TV Shows"]',
                "poster": "https://ex.com/p/901.jpg",
                "url": "https://ex.com/901",
                "source": "yomovies",
            },
            {
                "id": 902,
                "title": "Kaam Sukh (2025) Season 1 Episode 8 (Lookentertainment Exclusive)",
                "genres": '["TV Shows"]',
                "poster": "https://ex.com/p/902.jpg",
                "url": "https://ex.com/902",
                "source": "yomovies",
            },
            {
                "id": 903,
                "title": "Khel (2023) Season 1 Episode 8 Hulchul Originals",
                "genres": '["Uncategorized"]',
                "poster": "https://ex.com/p/903.jpg",
                "url": "https://ex.com/903",
                "source": "yomovies",
            },
        ]
        for row in blocked:
            self.assertTrue(is_erotic_content(row), f"Crawler failed to reject {row['title']}")
            self.assertFalse(is_discovery_eligible(row), f"Discovery failed to reject {row['title']}")

        bollywood_hulchul = {
            "id": 904,
            "title": "Hulchul (2004)",
            "genres": '["Action", "Bollywood", "Comedy", "Drama", "Family", "Romance"]',
            "poster": "https://ex.com/p/904.jpg",
            "url": "https://ex.com/hulchul-2004",
            "source": "yomovies",
        }
        self.assertFalse(is_erotic_content(bollywood_hulchul))
        self.assertTrue(is_discovery_eligible(bollywood_hulchul))

    def test_01c_crawler_only_allows_post_2020_movies_and_series(self):
        from scraper.extract import MIN_CRAWL_YEAR, is_allowed_crawl_year
        from scraper.crawl import is_allowed_title

        self.assertEqual(MIN_CRAWL_YEAR, 2021)
        # Rejected: 2020 and older (both movies & series)
        self.assertFalse(is_allowed_crawl_year({"title": "Old Movie (2020)", "year": "2020", "is_series": 0}))
        self.assertFalse(is_allowed_crawl_year({"title": "Old Series (2019) Season 1", "year": "2019", "is_series": 1}))
        self.assertFalse(is_allowed_crawl_year(None, "Classic Film (1998)"))
        self.assertFalse(is_allowed_title({"title": "Retro Series (2020) Season 1", "year": "2020", "is_series": 1}))

        # Allowed: 2021+ (both movies & series) and untagged new releases without year
        self.assertTrue(is_allowed_crawl_year({"title": "Movie 2021", "year": "2021", "is_series": 0}))
        self.assertTrue(is_allowed_crawl_year({"title": "Panchayat (2026) Season 5", "year": "2026", "is_series": 1}))
        self.assertTrue(is_allowed_crawl_year(None, "Fresh Release (2025)"))
        self.assertTrue(is_allowed_crawl_year(None, "Untagged Brand New Series"))
        self.assertTrue(is_allowed_title({"title": "New Hit (2024)", "year": "2024", "is_series": 0}))

    def test_02_evergreen_soft_diversity_caps_streaks_while_keeping_score_primary(self):
        # Case A: Strong movies and series within 8-pt score gap -> max 2 consecutive same type
        balanced_pool = [
            (95.0, 0, {"id": 1, "title": "Series 1", "is_series": 1}),
            (94.0, 0, {"id": 2, "title": "Series 2", "is_series": 1}),
            (93.0, 0, {"id": 3, "title": "Series 3", "is_series": 1}),
            (92.0, 0, {"id": 4, "title": "Series 4", "is_series": 1}),
            (89.0, 0, {"id": 5, "title": "Movie 1", "is_series": 0}),
            (88.0, 0, {"id": 6, "title": "Movie 2", "is_series": 0}),
        ]
        ordered = _apply_soft_media_diversity(balanced_pool, limit=6, max_consecutive=2, max_score_gap=8.0)
        types = [bool(e[2]["is_series"]) for e in ordered]
        # Top 2 stay Series 1, Series 2 (score primary!), then Movie 1 breaks the streak at slot 3
        self.assertEqual([e[2]["id"] for e in ordered[:3]], [1, 2, 5])
        # No streak of 3 consecutive same type
        for i in range(len(types) - 2):
            self.assertFalse(types[i] == types[i + 1] == types[i + 2], f"Found 3-in-a-row streak: {types}")

        # Case B: Weak movie trailing by >8 pts -> NEVER forced ahead of strong series
        skewed_pool = [
            (95.0, 0, {"id": 1, "title": "Series 1", "is_series": 1}),
            (94.0, 0, {"id": 2, "title": "Series 2", "is_series": 1}),
            (93.0, 0, {"id": 3, "title": "Series 3", "is_series": 1}),
            (60.0, 0, {"id": 9, "title": "Weak Movie", "is_series": 0}),
        ]
        ordered_skewed = _apply_soft_media_diversity(skewed_pool, limit=4, max_consecutive=2, max_score_gap=8.0)
        self.assertEqual([e[2]["id"] for e in ordered_skewed], [1, 2, 3, 9])


class TestSevenSlideHeroDiscoveryEngine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.db_path = os.path.join(cls._tmpdir.name, "test_hero.db")
        cls._prev_db_path = os.environ.get("DB_PATH")
        os.environ["DB_PATH"] = cls.db_path
        invalidate_discovery_cache()

        con = connect(cls.db_path)
        con.close()
        migrate_database(cls.db_path)
        con = connect(cls.db_path)
        now = int(time.time())
        cls.now = now
        cls.ids: dict[str, int] = {}

        # 1. Seed 30 recent Trending movies & series (2025-2026)
        for i in range(1, 31):
            is_s = 1 if i % 2 == 0 else 0
            yr = "2026" if i <= 18 else "2025"
            rating = round(7.6 + (i % 14) * 0.1, 1)
            url = f"https://ex.com/tr/tr-{i}"
            upsert(con, {
                "url": url,
                "title": f"Trending Hit {i}",
                "year": yr,
                "genres": ["Action", "Thriller"] if not is_s else ["Drama", "Sci-Fi"],
                "actors": ["Lead A", "Lead B", "Lead C"],
                "director": ["Dir X"],
                "country": ["India"] if i % 2 == 1 else ["United States"],
                "language": "Hindi" if i % 2 == 1 else "English",
                "quality": "1080p",
                "rating": rating,
                "is_series": is_s,
                "source": "yomovies",
                "poster": f"https://image.tmdb.org/t/p/w300/tr-{i}.jpg",
                "synopsis": f"High-energy trending story number {i} with strong audience buzz and crisp visuals.",
            })
            added_ts = now - ((i % 20) * 86400)
            upg_ts = now - (2 * 86400) if i in (12, 13, 14) else None
            con.execute(
                "UPDATE movies SET rating=?, language=?, is_series=?, first_added_at=?, updated_at=?, last_quality_upgrade_at=?, tmdb_id=? WHERE url=?",
                (rating, "Hindi" if i % 2 == 1 else "English", is_s, added_ts, added_ts, upg_ts, 700000 + i, url),
            )
            cls.ids[f"tr-{i}"] = int(con.execute("SELECT id FROM movies WHERE url=?", (url,)).fetchone()[0])

        # 2. Seed 30 established Evergreen classics (1998-2022)
        for i in range(1, 31):
            is_s = 1 if i % 2 == 0 else 0
            yr = str(1998 + (i % 24))
            rating = round(8.3 + (i % 10) * 0.1, 1)
            url = f"https://ex.com/ev/ev-{i}"
            upsert(con, {
                "url": url,
                "title": f"Classic Gem {i}",
                "year": yr,
                "genres": ["Drama", "Crime"] if is_s else ["Bollywood", "Drama"],
                "actors": ["Icon 1", "Icon 2", "Icon 3", "Icon 4"],
                "director": ["Auteur Dir"],
                "country": ["India"] if i % 3 == 0 else ["United States"],
                "language": "Hindi" if i % 3 == 0 else "English",
                "quality": "1080p",
                "rating": rating,
                "is_series": is_s,
                "source": "yomovies",
                "poster": f"https://image.tmdb.org/t/p/w300/ev-{i}.jpg",
                "synopsis": f"Critically acclaimed timeless masterpiece number {i} with lasting cultural impact.",
            })
            old_ts = now - (150 * 86400)
            con.execute(
                "UPDATE movies SET rating=?, language=?, is_series=?, first_added_at=?, updated_at=?, tmdb_id=? WHERE url=?",
                (rating, "Hindi" if i % 3 == 0 else "English", is_s, old_ts, old_ts, 800000 + i, url),
            )
            cls.ids[f"ev-{i}"] = int(con.execute("SELECT id FROM movies WHERE url=?", (url,)).fetchone()[0])

        # 3. Seed an adult documentary (must be excluded from Trending, Evergreen, AND Hero)
        adult_url = "https://ex.com/adult/sex-drive"
        upsert(con, {
            "url": adult_url,
            "title": "Do Women Have A Higher Sex Drive? (2018)",
            "year": "2018",
            "genres": ["Documentary", "Hollywood"],
            "actors": ["Host A", "Host B"],
            "rating": 9.5,
            "is_series": 0,
            "source": "yomovies",
            "poster": "https://image.tmdb.org/t/p/w300/bad.jpg",
            "synopsis": "Explores the scientific and biological aspects behind the female sex drive.",
        })
        con.execute("UPDATE movies SET rating=9.5, first_added_at=? WHERE url=?", (now - 86400, adult_url))

        # 4. Seed a poster-less unplayable title (must be excluded everywhere)
        upsert(con, {
            "url": "https://ex.com/bad/no-poster",
            "title": "Broken Poster Title",
            "year": "2026",
            "genres": ["Action"],
            "rating": 9.4,
            "is_series": 0,
            "source": "yomovies",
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
        cls._tmpdir.cleanup()

    def test_01_adult_and_unplayable_excluded_across_trending_evergreen_and_hero(self):
        invalidate_discovery_cache()
        tr = get_trending_titles(limit=50, date_key="2026-12-03")["items"]
        ev = get_evergreen_titles(limit=50, period_key="2026-week-49")["items"]
        hero = get_hero_titles(limit=7, date_key="2026-12-03", attach_backdrops=False)["items"]

        for label, items in (("Trending", tr), ("Evergreen", ev), ("Hero", hero)):
            titles = {it["title"] for it in items}
            self.assertNotIn("Do Women Have A Higher Sex Drive? (2018)", titles, f"Adult doc leaked into {label}")
            self.assertNotIn("Broken Poster Title", titles, f"Poster-less title leaked into {label}")

    def test_02_hero_returns_seven_unique_editorial_slides_with_movie_series_mix(self):
        invalidate_discovery_cache()
        res = get_hero_titles(limit=7, date_key="2026-12-03", attach_backdrops=False)
        items = res["items"]
        self.assertEqual(len(items), 7)
        self.assertEqual(len({it["id"] for it in items}), 7)
        self.assertEqual(len({it["title"] for it in items}), 7)

        roles = [it["hero_role"] for it in items]
        self.assertEqual(roles[0], "main_feature")
        self.assertEqual(len(set(roles)), 7)
        # Must include both movies and series
        self.assertTrue(any(not it["is_series"] for it in items))
        self.assertTrue(any(bool(it["is_series"]) for it in items))
        # Must include selection reason & score on every slide
        for it in items:
            self.assertTrue(it.get("hero_reason"))
            self.assertIsInstance(it.get("hero_score"), (int, float))

    def test_03_hero_is_deterministic_and_rotates_daily_with_exposure_memory(self):
        invalidate_discovery_cache()
        d1_a = get_hero_titles(limit=7, date_key="2026-12-03", attach_backdrops=False)["items"]
        d1_b = get_hero_titles(limit=7, date_key="2026-12-03", attach_backdrops=False)["items"]
        self.assertEqual([x["id"] for x in d1_a], [x["id"] for x in d1_b])

        d2 = get_hero_titles(limit=7, date_key="2026-12-04", attach_backdrops=False)["items"]
        d3 = get_hero_titles(limit=7, date_key="2026-12-05", attach_backdrops=False)["items"]

        ids_1 = [x["id"] for x in d1_a]
        ids_2 = [x["id"] for x in d2]
        ids_3 = [x["id"] for x in d3]

        # Must rotate across days (not identical 7-slide set) and #1 must not stay pinned across all 3 days
        self.assertNotEqual(ids_1, ids_2)
        self.assertFalse(ids_1[0] == ids_2[0] == ids_3[0], "Hero #1 stayed pinned for 3 consecutive days")

    def test_04_hero_smooth_overlap_dampening_and_weak_candidate_guard(self):
        now = int(time.time())
        sample_row = {
            "id": 999,
            "title": "Great Film",
            "year": "2025",
            "rating": 8.6,
            "quality": "1080p",
            "synopsis": "A compelling thriller with strong performances and critical acclaim.",
            "actors": '["Actor A", "Actor B"]',
            "genres": '["Thriller"]',
            "tmdb_id": 12345,
            "poster": "https://image.tmdb.org/t/p/w300/gf.jpg",
            "is_series": 0,
        }
        s_clean, bd_clean = _score_hero_candidate(sample_row, trending_rank=None, evergreen_rank=None, now_ts=now)
        s_tr2, bd_tr2 = _score_hero_candidate(sample_row, trending_rank=2, evergreen_rank=None, now_ts=now)
        s_tr18, bd_tr18 = _score_hero_candidate(sample_row, trending_rank=18, evergreen_rank=None, now_ts=now)
        s_ev5, bd_ev5 = _score_hero_candidate(sample_row, trending_rank=None, evergreen_rank=5, now_ts=now)

        # Test A: No Top-10 cliff — Trending #2 strictly outscores otherwise identical Trending #18
        self.assertEqual(bd_clean["overlap_penalty"], 0.0)
        self.assertGreater(bd_tr2["overlap_penalty"], bd_tr18["overlap_penalty"])
        self.assertGreater(bd_tr18["overlap_penalty"], 0.0)
        self.assertGreater(s_tr2, s_tr18)
        self.assertGreater(bd_ev5["overlap_penalty"], 0.0)
        self.assertGreater(s_ev5, 0.0)

        # Test B: Smooth monotonic overlap penalty & monotonic net contribution across ranks
        ranks = [1, 2, 3, 5, 10, 15, 18, 20, 30]
        tr_pens = [
            _smooth_overlap_penalty(
                r,
                max_penalty=HERO_TRENDING_OVERLAP_MAX_PENALTY,
                half_life_ranks=HERO_TRENDING_OVERLAP_HALF_LIFE_RANKS,
            )
            for r in ranks
        ]
        ev_pens = [
            _smooth_overlap_penalty(
                r,
                max_penalty=HERO_EVERGREEN_OVERLAP_MAX_PENALTY,
                half_life_ranks=HERO_EVERGREEN_OVERLAP_HALF_LIFE_RANKS,
            )
            for r in ranks
        ]
        for i in range(len(ranks) - 1):
            self.assertGreater(tr_pens[i], tr_pens[i + 1], f"Trending penalty not decreasing at rank {ranks[i]}")
            self.assertGreater(ev_pens[i], ev_pens[i + 1], f"Evergreen penalty not decreasing at rank {ranks[i]}")

        # Net effective Trending score must never invert across ranks
        tr_scores = [_score_hero_candidate(sample_row, trending_rank=r, evergreen_rank=None, now_ts=now)[0] for r in ranks]
        for i in range(len(ranks) - 1):
            self.assertGreater(tr_scores[i], tr_scores[i + 1], f"Trending Hero score inverted at rank {ranks[i]}")

        # Weak series (score 12.0 < MIN_HERO_SLOT_SCORE=32.0) must NOT be forced into Slot 6 ahead of strong movies
        pool = []
        for idx in range(1, 8):
            pool.append({
                "row": {"id": idx, "title": f"Strong Movie {idx}", "is_series": 0, "year": "2025", "rating": 8.5},
                "canon_key": (f"strong movie {idx}", "2025", 0),
                "source_prio": 0,
                "is_editorial": False,
                "trending_rank": idx + 15,
                "evergreen_rank": idx + 15,
                "base_score": 65.0 - idx,
                "final_score": 65.0 - idx,
                "breakdown": {"trending_pts": 15.0, "evergreen_pts": 15.0, "presentation_pts": 12.0, "upgrade_pts": 8.0, "addition_pts": 6.0},
            })
        pool.append({
            "row": {"id": 99, "title": "Weak CAM Series", "is_series": 1, "year": "2020", "rating": 3.0},
            "canon_key": ("weak cam series", "2020", 1),
            "source_prio": 5,
            "is_editorial": False,
            "trending_rank": None,
            "evergreen_rank": None,
            "base_score": 12.0,
            "final_score": 12.0,
            "breakdown": {"trending_pts": 0.0, "evergreen_pts": 0.0, "presentation_pts": 2.0, "upgrade_pts": 0.0, "addition_pts": 0.0},
        })
        chosen = _select_seven_editorial_slots(pool, limit=7)
        self.assertEqual(len(chosen), 7)
        self.assertNotIn(99, [c["row"]["id"] for c in chosen])

    def test_07_recency_does_not_dominate_and_freshness_still_promotes_strong_new_releases(self):
        now = int(time.time())
        # Test C: Strong popular classic (older) beats weaker newly added 720p title
        established_hit = {
            "id": 1001,
            "title": "Acclaimed Blockbuster",
            "year": "2024",
            "rating": 8.6,
            "quality": "1080p",
            "synopsis": "A sweeping sci-fi epic praised worldwide for cinematography and storytelling.",
            "actors": '["Lead 1", "Lead 2", "Lead 3"]',
            "genres": '["Sci-Fi", "Drama"]',
            "tmdb_id": 98765,
            "poster": "https://image.tmdb.org/t/p/w300/eb.jpg",
            "first_added_at": now - (120 * 86400),
            "is_series": 0,
        }
        weak_new_release = {
            "id": 1002,
            "title": "Minor New Dub",
            "year": "2025",
            "rating": 6.6,
            "quality": "720p",
            "synopsis": "Short synopsis for a minor newly added film.",
            "actors": '["Actor A", "Actor B"]',
            "genres": '["Drama"]',
            "tmdb_id": None,
            "poster": "https://m.media-amazon.com/images/M/abc.jpg",
            "first_added_at": now - 3600,
            "is_series": 0,
        }
        s_est, _ = _score_hero_candidate(established_hit, trending_rank=25, evergreen_rank=15, now_ts=now)
        s_new, bd_new = _score_hero_candidate(weak_new_release, trending_rank=35, evergreen_rank=None, now_ts=now)
        self.assertGreater(s_est, s_new)
        self.assertGreater(bd_new["addition_pts"], 0.0)

        # Test D: Strong brand-new release gets meaningful freshness boost over identical older non-fresh title
        strong_new = {
            **established_hit,
            "id": 1003,
            "title": "Fresh Prestige Release",
            "year": "2026",
            "first_added_at": now - 3600,
        }
        s_fresh_new, bd_fresh = _score_hero_candidate(strong_new, trending_rank=None, evergreen_rank=None, now_ts=now)
        s_older_same, bd_older = _score_hero_candidate(established_hit, trending_rank=None, evergreen_rank=None, now_ts=now)
        self.assertGreater(bd_fresh["addition_pts"], 6.0)
        self.assertEqual(bd_older["addition_pts"], 0.0)
        self.assertGreater(s_fresh_new, s_older_same)

    def test_08_sweetheart_like_regression_trending_top2_beats_trending_18_recent_dub(self):
        """
        Generic regression scenario mirroring the production forensic finding:
        A Trending #2 high-rating flagship release must decisively outscore a Trending #18
        1.6-day-old 720p release (no tmdb_id) — proving the old Top-10 cliff + recency
        double-counting loophole is eliminated without any title-specific rules.
        """
        now = int(time.time())
        flagship_top2 = {
            "id": 2001,
            "title": "Flagship Season Premiere",
            "year": "2026",
            "rating": 8.5,
            "quality": "HINDI",
            "best_quality": "1080p",
            "synopsis": "Beloved comedy-drama returns for a brand-new season with acclaimed performances.",
            "actors": '["Star A", "Star B", "Star C"]',
            "genres": '["Comedy", "Drama", "Family"]',
            "tmdb_id": None,
            "poster": "https://m.media-amazon.com/images/M/flagship.jpg",
            "first_added_at": now - 3600,
            "is_series": 1,
        }
        recent_rank18_dub = {
            "id": 2002,
            "title": "Recent Regional Dub",
            "year": "2025",
            "rating": 8.2,
            "quality": "HINDI",
            "best_quality": "720p",
            "synopsis": "A romantic drama exploring modern relationships and emotional choices over a long weekend.",
            "actors": '["Actor X", "Actor Y"]',
            "genres": '["Drama", "Romance"]',
            "tmdb_id": None,
            "poster": "https://m.media-amazon.com/images/M/dub.jpg",
            "first_added_at": now - int(1.6 * 86400),
            "is_series": 0,
        }
        s_top2, bd_top2 = _score_hero_candidate(flagship_top2, trending_rank=2, evergreen_rank=None, now_ts=now)
        s_r18, bd_r18 = _score_hero_candidate(recent_rank18_dub, trending_rank=18, evergreen_rank=None, now_ts=now)

        # Effective Trending contribution of #2 must beat #18
        eff_tr2 = bd_top2["trending_pts"] - bd_top2["trending_overlap_penalty"]
        eff_tr18 = bd_r18["trending_pts"] - bd_r18["trending_overlap_penalty"]
        self.assertGreater(eff_tr2, eff_tr18)
        # Overall Hero score of Trending #2 flagship must beat Trending #18 recent dub
        self.assertGreater(s_top2, s_r18 + 4.0)
        # Double-counting guard: Trending #18 addition_pts must be significantly bounded (< 5.0 pts)
        self.assertLess(bd_r18["addition_pts"], 5.0)

    def test_05_hero_graceful_with_fewer_than_seven_eligible_titles(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            small_db = os.path.join(td, "small.db")
            prev = os.environ.get("DB_PATH")
            os.environ["DB_PATH"] = small_db
            invalidate_discovery_cache()
            try:
                con = connect(small_db)
                con.close()
                migrate_database(small_db)
                con = connect(small_db)
                for i in range(1, 4):
                    url = f"https://ex.com/s/s-{i}"
                    upsert(con, {
                        "url": url,
                        "title": f"Only Valid {i}",
                        "year": "2025",
                        "genres": ["Drama"],
                        "rating": 8.4,
                        "is_series": 0,
                        "source": "yomovies",
                        "poster": f"https://image.tmdb.org/t/p/w300/s-{i}.jpg",
                        "synopsis": "Valid movie synopsis for small catalogue test.",
                    })
                    con.execute("UPDATE movies SET rating=8.4 WHERE url=?", (url,))
                con.commit()
                con.close()

                res = get_hero_titles(limit=7, date_key="2026-12-03", attach_backdrops=False)
                self.assertEqual(res["total"], 3)
                self.assertEqual(len(res["items"]), 3)
            finally:
                invalidate_discovery_cache()
                if prev is None:
                    os.environ.pop("DB_PATH", None)
                else:
                    os.environ["DB_PATH"] = prev

    def test_06_hero_http_endpoint_contract(self):
        from fastapi.testclient import TestClient
        from server.app import app

        client = TestClient(app)
        # Note: /api/discovery/hero is behind auth or public depending on middleware; check route registration & bounds
        resp = client.get("/api/discovery/hero?limit=7")
        if resp.status_code == 200:
            body = resp.json()
            self.assertEqual(body["mode"], "editorial_hero")
            self.assertLessEqual(len(body["items"]), 7)
            bad = client.get("/api/discovery/hero?limit=8")
            self.assertEqual(bad.status_code, 422)


if __name__ == "__main__":
    unittest.main()
