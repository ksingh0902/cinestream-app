"""Regression tests for separate YoMovies and PRMovies automatic crawler execution."""
from __future__ import annotations

import importlib
import os
import sys
import unittest
from unittest import mock

import app.sync as sync_mod
import config
import sync_latest


class TestYoMoviesPRMoviesSplit(unittest.TestCase):
    def test_prmovies_mirrors_include_prmovies_institute_first(self):
        self.assertGreaterEqual(len(config.PRMOVIES_MIRRORS), 2)
        self.assertEqual(config.PRMOVIES_MIRRORS[0], "https://prmovies.institute")
        self.assertIn("https://prmovies.style", config.PRMOVIES_MIRRORS)

    def test_yomovies_mirrors_exclude_prmovies_domains_even_with_mixed_site_mirrors(self):
        with mock.patch.dict(
            os.environ,
            {
                "SITE_MIRRORS": "https://prmovies.ventures,https://yomovies.wine,https://yomovies.mom",
            },
            clear=False,
        ):
            reloaded = importlib.reload(config)
            try:
                self.assertTrue(all("prmovies." not in m for m in reloaded.YOMOVIES_MIRRORS))
                self.assertIn("https://yomovies.mom", reloaded.YOMOVIES_MIRRORS)
                self.assertEqual(reloaded.PRMOVIES_MIRRORS[0], "https://prmovies.institute")
            finally:
                importlib.reload(config)

    def test_sync_yomovies_and_sync_prmovies_use_distinct_mirror_lists(self):
        captured: list[tuple[str, list[str]]] = []

        def fake_family(base_time, *, target_bases, log_prefix, **kwargs):
            del base_time, kwargs
            captured.append((log_prefix, list(target_bases)))
            return {"added": 0, "updated": 0, "total": 0}

        with mock.patch.object(sync_mod, "_sync_yomovies_family", side_effect=fake_family):
            sync_mod.sync_yomovies(1000)
            sync_mod.sync_prmovies(1000)

        self.assertEqual(len(captured), 2)
        ym_prefix, ym_bases = captured[0]
        pr_prefix, pr_bases = captured[1]
        self.assertEqual(ym_prefix, "sync-yomovies")
        self.assertEqual(pr_prefix, "sync-prmovies")
        self.assertTrue(all("prmovies." not in b for b in ym_bases))
        self.assertEqual(pr_bases[0], "https://prmovies.institute")

    def test_run_full_sync_runs_yomovies_and_prmovies_separately(self):
        fake_notifier = mock.MagicMock()
        fake_notifier.send_sync_report.return_value = mock.MagicMock(sent=False, skipped=True, reason="disabled")

        with (
            mock.patch.object(sync_mod, "sync_yomovies", return_value={"added": 0, "updated": 0, "total": 0}) as m_ym,
            mock.patch.object(sync_mod, "sync_prmovies", return_value={"added": 4, "updated": 10, "total": 14}) as m_pr,
            mock.patch.object(sync_mod, "sync_moviesdrive", return_value={"added": 0, "updated": 0, "skipped": 0, "total": 0}),
            mock.patch.object(sync_mod, "sync_ask4movie", return_value={"added": 0, "updated": 0, "total": 0}),
            mock.patch.object(sync_mod, "sync_movies7", return_value={"added": 0, "updated": 0, "skipped": 0, "total": 0}),
            mock.patch.object(sync_mod, "sync_dooflix", return_value={"added": 0, "updated": 0, "skipped": 0, "total": 0}),
            mock.patch.object(sync_mod, "sync_flixmovie", return_value={"added": 0, "updated": 0, "skipped": 0, "total": 0}),
        ):
            summary = sync_mod.run_full_sync(notifier=fake_notifier)

        m_ym.assert_called_once()
        m_pr.assert_called_once()
        self.assertEqual(summary["total_added"], 4)
        report_sources = [s.source for s in summary["report"].sources]
        self.assertIn("YoMovies", report_sources)
        self.assertIn("PRMovies", report_sources)

    def test_cli_source_prmovies_invokes_sync_prmovies(self):
        with (
            mock.patch.object(sys, "argv", ["sync_latest.py", "--source", "prmovies"]),
            mock.patch.object(sync_latest, "sync_prmovies", return_value={"added": 2, "updated": 5, "total": 7}) as m_pr,
            mock.patch.object(sync_latest, "sync_yomovies") as m_ym,
        ):
            sync_latest.main()

        m_pr.assert_called_once()
        m_ym.assert_not_called()


if __name__ == "__main__":
    unittest.main()
