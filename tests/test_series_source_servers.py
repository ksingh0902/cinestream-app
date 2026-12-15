"""Unit tests for source-specific series episode server resolution."""
from __future__ import annotations

import json
import unittest
from unittest import mock

import app.api.routes_stream as rs


def _fake_db_ctx(row_dict: dict):
    class _Ctx:
        def __enter__(self):
            conn = mock.MagicMock()
            conn.execute.return_value.fetchone.return_value = row_dict
            return conn
        def __exit__(self, *args):
            return False
    return _Ctx()


class TestSeriesSourceServers(unittest.TestCase):
    def setUp(self):
        rs._EPISODE_STREAM_CACHE.clear()

    def test_yomovies_series_episode_prioritizes_speedostream_hls_with_fallbacks(self):
        fake_row = {
            "id": 525,
            "source": "yomovies",
            "title": "Operation Safed Sagar (2026) Season 1",
            "year": "2026",
            "is_series": 1,
            "tmdb_id": 284753,
            "url": "https://yomovies.exchange/op-safed-sagar/",
            "detail_url": None,
            "embeds": json.dumps([{"code": "abc123", "url": "https://speedostream1.com/embed-abc123.html"}]),
            "servers_json": None,
            "player_url": None,
            "resolved_at": None,
            "player_kind": None,
        }
        fake_adapter = mock.MagicMock()
        fake_adapter._resolver.resolve.return_value = {"hls": "https://cdn.example.com/ep1.m3u8"}
        with (
            mock.patch.object(rs, "get_db_connection", return_value=_fake_db_ctx(fake_row)),
            mock.patch.object(rs.registry, "get", return_value=fake_adapter),
            mock.patch.object(
                rs,
                "enrich_stream_servers",
                return_value=(
                    "https://embed.vidsrc.si/embed/tv/284753/1/1",
                    [{"label": "Server 1 (VIP)", "url": "https://embed.vidsrc.si/embed/tv/284753/1/1", "kind": "iframe"}],
                ),
            ),
        ):
            res = rs.stream(525, season=1, episode=1)

        self.assertEqual(res["kind"], "hls")
        self.assertEqual(res["url"], "https://cdn.example.com/ep1.m3u8")
        self.assertEqual(res["servers"][0]["label"], "YoMovies (Hindi / Original)")
        self.assertEqual(len(res["servers"]), 2)

    def test_dooflix_series_episode_includes_rewritten_dooflix_servers(self):
        fake_row = {
            "id": 8816,
            "source": "dooflix",
            "title": "Operation Safed Sagar (2026) Season 1",
            "year": "2026",
            "is_series": 1,
            "tmdb_id": 284753,
            "url": "https://dooflix.app/watch/doo-series-525",
            "detail_url": None,
            "embeds": None,
            "servers_json": json.dumps([
                {"label": "DooFlix", "url": "https://player.autoembed.cc/embed/tv/525/1/1"},
                {"label": "DooFlix", "url": "/proxy/hls?u=https%3A%2F%2Fcluster.watchkar.com%2Fauto.php%3Fid%3D525%26season%3D1%26episode%3D1.m3u8"},
            ]),
            "player_url": None,
            "resolved_at": None,
            "player_kind": None,
        }
        with (
            mock.patch.object(rs, "get_db_connection", return_value=_fake_db_ctx(fake_row)),
            mock.patch.object(
                rs,
                "enrich_stream_servers",
                return_value=(
                    "https://embed.vidsrc.si/embed/tv/284753/1/2",
                    [{"label": "Server 1 (VIP)", "url": "https://embed.vidsrc.si/embed/tv/284753/1/2", "kind": "iframe"}],
                ),
            ),
        ):
            res = rs.stream(8816, season=1, episode=2)

        self.assertEqual(res["url"], "https://player.autoembed.cc/embed/tv/525/1/2")
        self.assertTrue(all("watchkar.com" not in s["url"] for s in res["servers"]))
        self.assertEqual(len(res["servers"]), 2)


if __name__ == "__main__":
    unittest.main()
