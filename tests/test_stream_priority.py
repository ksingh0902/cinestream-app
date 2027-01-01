"""Tests verifying ad-free direct HLS/MP4/DASH streams always rank ahead of iframe embeds."""
from __future__ import annotations

from app.api.routes_stream import _prioritize_stream_servers


def test_direct_hls_always_ranks_first_across_all_sources():
    for src in ("yomovies", "ask4movie", "dooflix", "moviesdrive", "movies7"):
        servers = [
            {"label": "FilmU - Fast HD", "url": "https://embed.filmu.in/movie/123", "kind": "iframe"},
            {"label": "VIP - No ADS", "url": "https://embed.vidsrc.si/movie/123", "kind": "iframe"},
            {"label": "Native HLS", "url": "/proxy/hls?u=https%3A%2F%2Fcdn.example%2Fmaster.m3u8", "kind": "hls"},
        ]
        primary, ordered = _prioritize_stream_servers(servers, source=src)
        assert "/proxy/hls" in primary, f"Expected direct HLS first for {src}, got {primary}"
        assert ordered[0]["kind"] == "hls"
        assert len(ordered) == 3


def test_moviesdrive_playdrive_ranks_first_when_no_direct_hls():
    servers = [
        {"label": "FilmU - Fast HD", "url": "https://embed.filmu.in/movie/123", "kind": "iframe"},
        {"label": "PlayDrive - Native HD", "url": "https://playdrive.vip/e/abc123", "kind": "iframe"},
        {"label": "VIP - No ADS", "url": "https://embed.vidsrc.si/movie/123", "kind": "iframe"},
    ]
    primary, ordered = _prioritize_stream_servers(servers, source="moviesdrive")
    assert "playdrive.vip" in primary
    assert len(ordered) == 3
