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
        assert len(ordered) == 2
        assert all("vidsrc.si" not in s["url"] for s in ordered)


def test_moviesdrive_playdrive_ranks_first_when_no_direct_hls():
    servers = [
        {"label": "FilmU - Fast HD", "url": "https://embed.filmu.in/movie/123", "kind": "iframe"},
        {"label": "PlayDrive - Native HD", "url": "https://playdrive.vip/e/abc123", "kind": "iframe"},
        {"label": "VIP - No ADS", "url": "https://embed.vidsrc.si/movie/123", "kind": "iframe"},
    ]
    primary, ordered = _prioritize_stream_servers(servers, source="moviesdrive")
    assert "playdrive.vip" in primary
    assert len(ordered) == 2
    assert all("vidsrc.si" not in s["url"] for s in ordered)


def test_movies7_orders_filmu_then_cinesrc_then_cinezo_then_vidy_then_vip():
    servers = [
        {"label": "VIP - No ADS", "url": "https://embed.vidsrc.si/movie/299536", "kind": "iframe"},
        {"label": "Vidy - HD", "url": "https://vidy.example/embed/movie/299536", "kind": "iframe"},
        {"label": "Cinezo - HD", "url": "https://cinezo.example/embed/movie/299536", "kind": "iframe"},
        {"label": "VidZee - HD", "url": "https://player.vidzee.wtf/embed/movie/299536", "kind": "iframe"},
        {"label": "VidCore - HD", "url": "https://vidcore.org/embed/movie/299536", "kind": "iframe"},
        {"label": "Cinesrc - HD", "url": "https://cinesrc.st/embed/movie/299536", "kind": "iframe"},
        {"label": "FilmU - Fast HD", "url": "https://embed.filmu.in/movie/299536", "kind": "iframe"},
    ]
    primary, ordered = _prioritize_stream_servers(servers, source="movies7")
    assert primary == "https://embed.filmu.in/movie/299536"
    assert [s["url"] for s in ordered] == [
        "https://embed.filmu.in/movie/299536",
        "https://cinesrc.st/embed/movie/299536",
        "https://vidcore.org/embed/movie/299536",
        "https://player.vidzee.wtf/embed/movie/299536",
        "https://cinezo.example/embed/movie/299536",
        "https://vidy.example/embed/movie/299536",
    ]


def test_vip_removed_for_all_sources_when_other_servers_exist():
    servers = [
        {"label": "VIP - No ADS", "url": "https://embed.vidsrc.si/movie/123", "kind": "iframe"},
        {"label": "FilmU - Fast HD", "url": "https://embed.filmu.in/movie/123", "kind": "iframe"},
    ]
    for src in ("moviesdrive", "yomovies", "prmovies", "movies7", "ask4movie", "dooflix", "flixmovie"):
        _, ordered = _prioritize_stream_servers(servers, source=src)
        assert all("vidsrc.si" not in s["url"] for s in ordered), f"VIP leaked for {src}"
        assert len(ordered) == 1

    # Kept only as last-resort fallback if zero other servers exist
    _, sole = _prioritize_stream_servers([servers[0]], source="movies7")
    assert len(sole) == 1
    assert "vidsrc.si" in sole[0]["url"]


def test_other_sources_keep_existing_order_ahead_of_cinesrc():
    servers = [
        {"label": "Cinesrc - HD", "url": "https://cinesrc.st/embed/movie/299536", "kind": "iframe"},
        {"label": "VIP - No ADS", "url": "https://embed.vidsrc.si/movie/299536", "kind": "iframe"},
        {"label": "FilmU - Fast HD", "url": "https://embed.filmu.in/movie/299536", "kind": "iframe"},
    ]
    for src in ("yomovies", "prmovies", "ask4movie", "dooflix"):
        primary, _ = _prioritize_stream_servers(servers, source=src)
        assert "embed.filmu.in" in primary, f"Expected FilmU first for {src}, got {primary}"


def test_dooflix_orders_filmu_cinesrc_vidcore_vidzee_fast_ui():
    servers = [
        {"label": "Fast UI - HD", "url": "https://vidfast.pro/movie/299536?autoPlay=true", "kind": "iframe"},
        {"label": "VidZee - HD", "url": "https://player.vidzee.wtf/embed/movie/299536", "kind": "iframe"},
        {"label": "VidCore - HD", "url": "https://vidcore.org/embed/movie/299536", "kind": "iframe"},
        {"label": "Cinesrc - HD", "url": "https://cinesrc.st/embed/movie/299536", "kind": "iframe"},
        {"label": "FilmU - Fast HD", "url": "https://embed.filmu.in/movie/299536", "kind": "iframe"},
    ]
    primary, ordered = _prioritize_stream_servers(servers, source="dooflix")
    assert primary == "https://embed.filmu.in/movie/299536"
    assert [s["url"] for s in ordered] == [
        "https://embed.filmu.in/movie/299536",
        "https://cinesrc.st/embed/movie/299536",
        "https://vidcore.org/embed/movie/299536",
        "https://player.vidzee.wtf/embed/movie/299536",
        "https://vidfast.pro/movie/299536?autoPlay=true",
    ]
