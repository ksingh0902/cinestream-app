# app/api/routes_stream.py
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from typing import Optional
from urllib.parse import quote, urlsplit, urlunsplit

from fastapi import APIRouter, HTTPException, Query

from scraper.extract import parse_detail

from ..adapters import registry
from ..adapters.ask4movie.config import CFG
from ..adapters.ask4movie.sync import connect as writable_connect
from ..adapters.embed_helper import (
    _is_non_embed_catalog_url,
    _is_year_like_id,
    enrich_stream_servers,
    resolve_verified_tmdb_id,
)
from ..adapters.movies7 import resolver as movies7_resolver
from .routes_catalog import _normalize_source_key, _source_priority, get_db_connection

router = APIRouter()


_EPISODE_STREAM_CACHE: dict[str, tuple[float, dict]] = {}
_MOVIE_STREAM_CACHE: dict[str, tuple[float, dict]] = {}

# Bounded, thread-safe TTL cache for parsed series episode lists keyed by canonical series URL.
SERIES_EPISODES_CACHE_TTL_SECONDS = 1800.0  # 30 minutes
SERIES_EPISODES_CACHE_MAX_SIZE = 256
_SERIES_EPISODES_CACHE: OrderedDict[str, tuple[float, list[str]]] = OrderedDict()
_SERIES_EPISODES_CACHE_LOCK = threading.Lock()


def _canonical_series_url(url: str | None) -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    parts = urlsplit(raw)
    scheme = (parts.scheme or "https").lower()
    netloc = (parts.netloc or "").lower()
    path = parts.path or ""
    return urlunsplit((scheme, netloc, path, parts.query, ""))


def _get_cached_series_episodes(series_url: str, adapter) -> list[str]:
    """Return parsed episode URLs for a series page, using a bounded thread-safe TTL cache.
    Never caches empty, partial, or failed fetch results.
    """
    canon_key = _canonical_series_url(series_url)
    if not canon_key:
        return []
    now = time.time()
    with _SERIES_EPISODES_CACHE_LOCK:
        hit = _SERIES_EPISODES_CACHE.get(canon_key)
        if hit is not None:
            exp, eps = hit
            if now < exp and eps:
                _SERIES_EPISODES_CACHE.move_to_end(canon_key)
                return list(eps)
            _SERIES_EPISODES_CACHE.pop(canon_key, None)

    html = adapter._http.get(series_url, force=False)
    d_info = parse_detail(html, series_url)
    eps = [str(u).strip() for u in (d_info.get("episodes") or []) if isinstance(u, str) and str(u).strip()]
    if eps:
        with _SERIES_EPISODES_CACHE_LOCK:
            _SERIES_EPISODES_CACHE[canon_key] = (time.time() + SERIES_EPISODES_CACHE_TTL_SECONDS, list(eps))
            _SERIES_EPISODES_CACHE.move_to_end(canon_key)
            while len(_SERIES_EPISODES_CACHE) > SERIES_EPISODES_CACHE_MAX_SIZE:
                _SERIES_EPISODES_CACHE.popitem(last=False)
    return eps


def invalidate_series_episodes_cache() -> None:
    with _SERIES_EPISODES_CACHE_LOCK:
        _SERIES_EPISODES_CACHE.clear()


def _persist_catalog_update(sql: str, params: tuple) -> None:
    """Best-effort development cache only; production catalogue is immutable."""
    if os.getenv("CATALOG_READ_ONLY", "0") == "1":
        return
    try:
        with writable_connect() as conn:
            conn.execute(sql, params)
            conn.commit()
    except sqlite3.OperationalError:
        # A failed convenience cache write must never prevent playback.
        return


def _lookup_tmdb_id(title: str, year: str | None = None, is_series: bool = False) -> str | None:
    import httpx
    import re
    clean = re.sub(r"\.{2,}\s*", " ", title or "")
    clean = re.sub(r"\s*\(\d{4}\).*", "", clean).strip()
    clean = re.sub(r"\b(?:season\s*\d+.*|s\d{1,2}\s*e\d{1,3}.*|s\d{1,2}\b.*|episode\s*\d+.*|ep\.?\s*\d+.*)", "", clean, flags=re.I).strip()
    clean = re.sub(r"\s+", " ", clean).strip(" -–—|:")
    if not clean:
        return None
    endpoint = "tv" if is_series else "movie"
    params = {"api_key": "15d2ea6d0dc1d476efbca3eba2b9bbfb", "query": clean}
    if year and str(year).isdigit() and int(year) <= 2025:
        params["year" if not is_series else "first_air_date_year"] = str(year)
    try:
        r = httpx.get(f"https://api.tmdb.org/3/search/{endpoint}", params=params, timeout=4)
        if r.status_code == 200:
            results = r.json().get("results", [])
            if results:
                return str(results[0]["id"])
    except Exception:
        pass
    return None


def _find_tmdb_by_imdb(imdb_id: str) -> str | None:
    import httpx
    try:
        r = httpx.get(
            f"https://api.tmdb.org/3/find/{imdb_id}",
            params={"api_key": "15d2ea6d0dc1d476efbca3eba2b9bbfb", "external_source": "imdb_id"},
            timeout=5,
        )
        if r.status_code == 200:
            data = r.json()
            m_res = data.get("movie_results") or []
            if m_res:
                return str(m_res[0]["id"])
            tv_res = data.get("tv_results") or []
            if tv_res:
                return str(tv_res[0]["id"])
    except Exception:
        pass
    return None


def _lookup_dooflix_tmdb_id(title: str, year: str | None, is_series: bool) -> str | None:
    """Resolve a Doo title strictly enough to avoid playing a namesake."""
    import httpx

    clean = re.sub(r"\s*\(\d{4}\).*", "", title or "").strip()
    if not clean:
        return None
    endpoint = "tv" if is_series else "movie"
    params = {
        "api_key": "15d2ea6d0dc1d476efbca3eba2b9bbfb",
        "query": clean,
    }
    # A movie card's year is its release year. A series episode card's year is
    # often the episode year, not the show's first-air year.
    if not is_series and year and str(year).isdigit():
        params["year"] = str(year)
    try:
        response = httpx.get(
            f"https://api.tmdb.org/3/search/{endpoint}", params=params, timeout=6
        )
        response.raise_for_status()
        results = response.json().get("results", [])
        return str(results[0]["id"]) if results else None
    except Exception:
        return None


def _dooflix_embed_url(tmdb_id: str, title: str, is_series: bool, season: int | str | None = None, episode: int | str | None = None) -> str:
    if not is_series:
        return f"https://embed.filmu.in/movie/{tmdb_id}"
    season_no = str(season) if season else None
    episode_no = str(episode) if episode else None
    if not season_no:
        s_m = re.search(r"\bseason\s*(\d+)\b", title or "", re.I)
        season_no = s_m.group(1) if season_no else "1"
    if not episode_no:
        e_m = re.search(r"\bepisode\s*(\d+)\b", title or "", re.I)
        episode_no = e_m.group(1) if episode_no else "1"
    return f"https://embed.filmu.in/tv/{tmdb_id}/{season_no}/{episode_no}"


def _prioritize_stream_servers(servers: list[dict], source: str = "") -> tuple[str, list[dict]]:
    """Prioritize servers based on source provider and verified reliability:
    1. FilmU - Fast HD is ALWAYS Server 1 (Default / Recommended) for Movies7, DuoFlix, Ask4Movies,
       and YoMovies iframe fallback.
    2. VIP - No ADS is ALWAYS Server 2 (Second default) across all tags.
    3. For native YoMovies Speedostream HLS: Speedostream HLS is Server 1 (Recommended),
       FilmU is Server 2, and VIP - No ADS is Server 3.
    4. Provider-native fast fallbacks (Fast UI, Cinesrc, 111Movies, Ask4 dynamic mirrors) follow.
    """
    if not servers:
        return "", []

    norm_source = _normalize_source_key(source)

    def rank(server: dict) -> tuple[int, int]:
        lbl = (server.get("label") or "").lower()
        u = (server.get("url") or "").lower()
        k = (server.get("kind") or "").lower()
        haystack = f"{lbl} {u} {k}"
        effective_source = _normalize_source_key(server.get("source") or norm_source)
        provider_rank = _source_priority(effective_source)

        is_direct_stream = (
            k in ("hls", "mp4", "dash")
            or "speedo" in haystack
            or "/proxy/hls" in u
            or ".m3u8" in u.split("?")[0]
            or ".mp4" in u.split("?")[0]
            or ".mpd" in u.split("?")[0]
        )

        # Provider priority is PRIMARY across different providers;
        # playback mode is SECONDARY within the same provider.
        if is_direct_stream:
            mode_rank = 0
        elif effective_source == "movies7":
            # Movies7 only: FilmU -> CineSrc -> VidCore -> VidZee -> Cinezo -> Vidy -> VIP -> Fast UI -> 111Movies
            if "filmu" in haystack:
                mode_rank = 1
            elif "cinesrc" in haystack:
                mode_rank = 2
            elif "vidcore" in haystack:
                mode_rank = 3
            elif "vidzee" in haystack:
                mode_rank = 4
            elif "cinezo" in haystack:
                mode_rank = 5
            elif "vidy" in haystack and "vidly" not in haystack:
                mode_rank = 6
            elif "vip" in haystack or "vidsrc.si" in haystack:
                mode_rank = 7
            elif "fast ui" in haystack or "vidfast" in haystack:
                mode_rank = 8
            elif "111movies" in haystack:
                mode_rank = 9
            else:
                mode_rank = 10
        elif effective_source == "dooflix":
            # DooFlix only: FilmU -> CineSrc -> VidCore -> VidZee -> Fast UI
            if "filmu" in haystack:
                mode_rank = 1
            elif "cinesrc" in haystack:
                mode_rank = 2
            elif "vidcore" in haystack:
                mode_rank = 3
            elif "vidzee" in haystack:
                mode_rank = 4
            elif "fast ui" in haystack or "vidfast" in haystack:
                mode_rank = 5
            elif "vip" in haystack or "vidsrc.si" in haystack:
                mode_rank = 6
            else:
                mode_rank = 10
        elif effective_source == "moviesdrive" and "playdrive" in haystack:
            mode_rank = 1
        elif "filmu" in haystack:
            mode_rank = 2
        elif "vip" in haystack or "vidsrc.si" in haystack:
            mode_rank = 3
        elif "fast ui" in haystack or "vidfast" in haystack:
            mode_rank = 4
        elif "cinesrc" in haystack:
            mode_rank = 5
        elif "111movies" in haystack:
            mode_rank = 6
        elif "123embed" in haystack:
            mode_rank = 7
        elif "vidup" in haystack:
            mode_rank = 8
        elif "vidrock" in haystack:
            mode_rank = 9
        else:
            mode_rank = 10
        return (provider_rank, mode_rank)

    ordered = sorted(servers, key=rank)
    # Hide VIP - No ADS (vidsrc.si) from the UI across all sources whenever
    # at least one other valid playable server exists.
    non_vip_ordered = [
        s for s in ordered
        if "vidsrc.si" not in (s.get("url") or "").lower()
        and "vip - no ads" not in (s.get("label") or "").lower()
        and "vip – no ads" not in (s.get("label") or "").lower()
    ]
    if non_vip_ordered:
        ordered = non_vip_ordered

    relabeled = []
    seen_urls = set()
    disallowed_hosts = (
        "vidlink.pro",
        "videasy.to",
        "vidcore.org",
        "vidsrc.pm",
        "2embed.cc",
        "primesrc.me",
        "openload.co",
        "oload.download",
        "watchkar.com",
        "autoembed.cc",
        "cluster.dooflix.live",
    )

    for srv in ordered:
        u = (srv.get("url") or "").strip()
        if not u or u in seen_urls:
            continue
        u_lower = u.lower()
        if not (u_lower.startswith("https://") or u_lower.startswith("http://") or u_lower.startswith("/proxy/")):
            continue
        if any(
            dh in u_lower
            for dh in (
                tuple(h for h in disallowed_hosts if h != "vidcore.org")
                if norm_source in ("movies7", "dooflix")
                else disallowed_hosts
            )
        ):
            continue
        seen_urls.add(u)

        lbl = srv.get("label") or ""
        lbl_lower = lbl.lower()
        k = srv.get("kind") or ("hls" if ("/proxy/hls" in u_lower or "speedo" in u_lower) else "iframe")

        if "speedo" in u_lower or "speedo" in lbl_lower or "/proxy/hls" in u_lower:
            srv_name = "Speedostream HLS"
            k = "hls"
        elif "filmu" in u_lower:
            srv_name = "FilmU - Fast HD"
            k = "iframe"
        elif "vidsrc.si" in u_lower or "vip" in lbl_lower:
            srv_name = "VIP - No ADS"
            k = "iframe"
        elif "vidfast" in u_lower or "fast ui" in lbl_lower:
            srv_name = "Fast UI - HD"
            k = "iframe"
        elif "cinesrc" in u_lower or "cinesrc" in lbl_lower:
            srv_name = "Cinesrc - HD"
            k = "iframe"
        elif "vidcore" in u_lower or "vidcore" in lbl_lower:
            srv_name = "VidCore - HD"
            k = "iframe"
        elif "vidzee" in u_lower or "vidzee" in lbl_lower:
            srv_name = "VidZee - HD"
            k = "iframe"
        elif "cinezo" in u_lower or "cinezo" in lbl_lower:
            srv_name = "Cinezo - HD"
            k = "iframe"
        elif ("vidy" in u_lower or "vidy" in lbl_lower) and "vidly" not in u_lower:
            srv_name = "Vidy - HD"
            k = "iframe"
        elif "111movies" in u_lower:
            srv_name = "111Movies - Multi"
            k = "iframe"
        elif "123embed" in u_lower:
            srv_name = "123Embed - Multi"
            k = "iframe"
        elif "vidup" in u_lower:
            srv_name = "VidUp"
            k = "iframe"
        elif "vidrock" in u_lower:
            srv_name = "VidRock"
            k = "iframe"
        elif "(" in lbl:
            clean_lbl = re.sub(r"\s*\(Recommended\)", "", lbl, flags=re.I).strip()
            srv_name = clean_lbl.split("(", 1)[-1].rstrip(")").strip()
            if ")" in srv_name:
                srv_name = srv_name.split(")")[0].strip()
        else:
            srv_name = re.sub(r"\s*\(Recommended\)", "", lbl, flags=re.I).strip() or "HD"

        idx = len(relabeled) + 1
        rec_tag = " (Recommended)" if idx == 1 else ""
        relabeled.append({
            "label": f"Server {idx} ({srv_name}){rec_tag}",
            "url": u,
            "kind": k,
        })

    main_url = relabeled[0]["url"] if relabeled else ""
    return main_url, relabeled


@router.get("/api/stream/{movie_id}")
def stream(
    movie_id: int,
    refresh: bool = False,
    fresh: Optional[int] = 0,
    season: Optional[int] = None,
    episode: Optional[int] = None,
    s: Optional[int] = None,
    e: Optional[int] = None,
):
    target_season = season if season is not None else s
    target_episode = episode if episode is not None else e
    has_ep_params = (target_season is not None) or (target_episode is not None)
    force_refresh = bool(refresh or fresh)

    with get_db_connection() as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM movies WHERE id = ?", (movie_id,)).fetchone()

    if not row:
        raise HTTPException(404, "not found")

    source = row["source"] or "yomovies"
    adapter = registry.get(source)
    if adapter is None:
        raise HTTPException(500, f"no adapter for source {source}")

    is_series_record = bool(row["is_series"]) or bool(re.search(r"\b(?:season\s*\d+|s\d+\s*e\d+)\b", row["title"] or "", re.I))
    if has_ep_params and not is_series_record:
        # Ignore client-passed season/episode parameters for movies so they are never resolved as TV series
        has_ep_params = False
        target_season = None
        target_episode = None

    if has_ep_params:
        s_num = target_season or 1
        e_num = target_episode or 1
        ep_cache_key = f"{movie_id}:s{s_num}:e{e_num}"

        if not force_refresh and ep_cache_key in _EPISODE_STREAM_CACHE:
            exp, cached_res = _EPISODE_STREAM_CACHE[ep_cache_key]
            if time.time() < exp:
                return {**cached_res, "cached": True}

        tmdb_id = row["tmdb_id"]
        if not tmdb_id:
            tmdb_id = _lookup_tmdb_id(row["title"], row["year"], is_series=True)
            if tmdb_id:
                _persist_catalog_update("UPDATE movies SET tmdb_id=? WHERE id=?", (tmdb_id, movie_id))

        if source == "movies7":
            try:
                info = movies7_resolver.resolve(
                    row["detail_url"] or row["url"] or "",
                    tmdb_id=tmdb_id,
                    is_series=True,
                    season=s_num,
                    episode=e_num,
                )
                res = {
                    "kind": info.kind,
                    "url": info.url,
                    "servers": info.servers,
                    "headers": info.headers,
                    "cached": False,
                    "type": info.kind,
                    "play": info.url,
                    "movie_id": movie_id,
                    "season": s_num,
                    "episode": e_num,
                }
                _EPISODE_STREAM_CACHE[ep_cache_key] = (time.time() + 3600, res)
                return res
            except Exception:
                pass

        if tmdb_id:
            dummy_url = f"https://embed.filmu.in/tv/{tmdb_id}/{s_num}/{e_num}"

            def _resolve_fallback() -> tuple[str, list[dict]]:
                return enrich_stream_servers(
                    dummy_url,
                    is_series=True,
                    tmdb_id=str(tmdb_id),
                    season=s_num,
                    episode=e_num,
                    source=source,
                )

            def _resolve_native_hls() -> list[dict]:
                if source not in ("yomovies", "prmovies"):
                    return []
                resolved_servers: list[dict] = []
                try:
                    ep_embeds = []
                    if e_num == 1 and row["embeds"]:
                        ep_embeds = json.loads(row["embeds"])
                    elif row["url"]:
                        eps = _get_cached_series_episodes(row["url"], adapter)
                        if 1 <= e_num <= len(eps):
                            ep_html = adapter._http.get(eps[e_num - 1], force=False)
                            ep_embeds = parse_detail(ep_html, eps[e_num - 1]).get("embeds") or []
                        elif e_num == 1:
                            html = adapter._http.get(row["url"], force=False)
                            ep_embeds = parse_detail(html, row["url"]).get("embeds") or []
                    src_tag = "PR" if source == "prmovies" else "YM"
                    for emb in ep_embeds:
                        if not isinstance(emb, dict):
                            continue
                        resolved = adapter._resolver.resolve(emb.get("code", ""), emb.get("url"))
                        if resolved and resolved.get("hls"):
                            raw_hls = resolved["hls"]
                            proxied_hls = raw_hls if raw_hls.startswith("/proxy/") else f"/proxy/hls?u={quote(raw_hls, safe='')}"
                            resolved_servers.append({
                                "label": f"{src_tag} (Hindi / Original)",
                                "url": proxied_hls,
                                "kind": "hls",
                                "is_external_fallback": False,
                            })
                            break
                except Exception:
                    return []
                return resolved_servers

            source_servers: list[dict] = []
            main_url = dummy_url
            servers: list[dict] = []

            if source in ("yomovies", "prmovies"):
                # Run independent native HLS resolution (adapter._http/_resolver) and
                # stateless fallback verification (enrich_stream_servers / httpx) concurrently.
                # If native HLS succeeds, return it immediately without waiting for slow fallback probes.
                executor = ThreadPoolExecutor(max_workers=2)
                try:
                    native_future = executor.submit(_resolve_native_hls)
                    fallback_future = executor.submit(_resolve_fallback)
                    source_servers = native_future.result()
                    if source_servers:
                        if fallback_future.done():
                            try:
                                main_url, servers = fallback_future.result()
                            except Exception:
                                servers = []
                        else:
                            fallback_future.cancel()
                            servers = []
                    else:
                        try:
                            main_url, servers = fallback_future.result()
                        except Exception:
                            servers = []
                finally:
                    executor.shutdown(wait=False, cancel_futures=True)
            else:
                main_url, servers = _resolve_fallback()

            if source_servers:
                seen_urls = {s["url"] for s in source_servers}
                fallback_servers = [
                    {**s, "label": f"External Fallback ({s.get('label', 'Stream')})", "is_external_fallback": True}
                    for s in servers
                    if s.get("url") not in seen_urls
                ]
                servers = list(source_servers) + fallback_servers
                main_url = servers[0]["url"]
                has_native_ep = True
                is_ext_fallback = False
            else:
                servers = [
                    {**s, "label": f"External Fallback ({s.get('label', 'Stream')})", "is_external_fallback": True}
                    for s in servers
                ]
                main_url = servers[0]["url"] if servers else main_url
                has_native_ep = False
                is_ext_fallback = bool(servers)

            res_kind = servers[0].get("kind", "iframe") if servers else "hls"
            res = {
                "kind": res_kind,
                "url": main_url,
                "servers": servers,
                "headers": {},
                "cached": False,
                "type": res_kind,
                "play": main_url,
                "movie_id": movie_id,
                "season": s_num,
                "episode": e_num,
                "source_available": has_native_ep,
                "external_fallback": is_ext_fallback,
            }
            _EPISODE_STREAM_CACHE[ep_cache_key] = (time.time() + 3600, res)
            return res

    m_cache_key = str(movie_id)
    if not force_refresh and m_cache_key in _MOVIE_STREAM_CACHE:
        exp, cached_res = _MOVIE_STREAM_CACHE[m_cache_key]
        if time.time() < exp:
            return {**cached_res, "cached": True}

    row_embeds = []
    if row["embeds"]:
        try:
            row_embeds = json.loads(row["embeds"])
        except Exception:
            pass

    is_fresh = bool(
        row["player_url"]
        and row["resolved_at"]
        and (time.time() - row["resolved_at"] < CFG.player_ttl_s)
        and "watchkar.com" not in (row["player_url"] or "")
        and "autoembed.cc" not in (row["player_url"] or "")
        and "cluster.dooflix.live" not in (row["player_url"] or "")
    )
    # Older Movies7 responses were accidentally rewritten to the generic
    # VidSrc server list.  Re-resolve those once so the adapter's native
    # Movies7 player/servers are restored; valid Movies7 Videasy caches remain
    # usable without another upstream request.
    if is_fresh and source == "movies7":
        cached_urls = [(row["player_url"] or "").lower()]
        if row["servers_json"]:
            try:
                cached_urls.extend(
                    str(server.get("url") or "").lower()
                    for server in json.loads(row["servers_json"])
                    if isinstance(server, dict)
                )
            except Exception:
                pass
        # Re-resolve movies7 cache so FilmU is primary
        if "embed.filmu.in" not in (row["player_url"] or "").lower():
            is_fresh = False
    # Invalidate stale /tv/ player_url or servers cached on a movie
    if is_fresh and not is_series_record and ("/tv/" in (row["player_url"] or "") or (row["servers_json"] and "/tv/" in row["servers_json"])):
        is_fresh = False
    # Invalidate stale speedostream iframe embeds which show Embeds disabled3
    if is_fresh and "speedostream" in (row["player_url"] or "").lower() and row["player_kind"] == "iframe":
        is_fresh = False
    # Invalidate stale/corrupted MoviesDrive or FlixMovie caches (e.g. year extracted as TMDb ID like /movie/2026 or raw catalog HTML URLs)
    if is_fresh and source in ("moviesdrive", "flixmovie"):
        cached_blob = f"{row['player_url'] or ''} {row['servers_json'] or ''}".lower()
        if (
            _is_non_embed_catalog_url(row["player_url"])
            or any(h in cached_blob for h in ("moviesdrive", "moviesdrives", "flixmovie.cc"))
            or (source == "moviesdrive" and "playdrive." not in cached_blob)
            or (source == "flixmovie" and (not row["tmdb_id"] or _is_year_like_id(row["tmdb_id"]) or "vidfast.pro" not in cached_blob))
            or re.search(r"/(?:movie|tv)/(?:19\d{2}|20\d{2})(?:[/?\"'&]|$)", cached_blob)
        ):
            is_fresh = False

    if is_fresh and not force_refresh:
        servers = []
        if row["servers_json"]:
            try:
                servers = json.loads(row["servers_json"])
            except Exception:
                pass

        p_kind = row["player_kind"] or adapter.player_kind
        p_url = row["player_url"]
        if p_kind == "iframe" and source != "movies7":
            p_url, servers = enrich_stream_servers(
                p_url,
                is_series=is_series_record,
                existing_servers=servers,
                tmdb_id=str(row["tmdb_id"] or ""),
                embeds=row_embeds,
                source=source,
            )
        p_url, servers = _prioritize_stream_servers(servers or ([{"label": "Server 1", "url": p_url, "kind": p_kind}] if p_url else []), source=source)

        res = {
            "kind": p_kind,
            "url": p_url,
            "servers": servers,
            "headers": {},
            "cached": True,
            # Compatibility fields for legacy frontend
            "type": p_kind,
            "play": p_url,
            "movie_id": movie_id,
        }
        _MOVIE_STREAM_CACHE[m_cache_key] = (time.time() + (1800 if p_kind == "hls" else 3600), res)
        return res

    detail_url = row["detail_url"] or row["url"]
    tmdb_id = row["tmdb_id"]
    doo_is_series = bool(row["is_series"]) or bool(
        re.search(r"\b(?:season|episode|s\d{1,2}e\d{1,3})\b", row["title"] or "", re.I)
    )

    # DooFlix: resolve strictly from its own record / TMDB ID (never proxy through YoMovies)
    if source == "dooflix":
        sid = str(row["source_id"] or "")
        if not tmdb_id and sid.startswith("tt"):
            tmdb_id = _find_tmdb_by_imdb(sid)
            if tmdb_id:
                _persist_catalog_update("UPDATE movies SET tmdb_id=? WHERE id=?", (tmdb_id, movie_id))

        if not tmdb_id:
            tmdb_id = _lookup_dooflix_tmdb_id(row["title"], row["year"], doo_is_series)
            if tmdb_id:
                _persist_catalog_update(
                    "UPDATE movies SET tmdb_id=?, is_series=? WHERE id=?", (tmdb_id, int(doo_is_series), movie_id)
                )

        if tmdb_id:
            dummy_url = _dooflix_embed_url(str(tmdb_id), row["title"], doo_is_series)
            main_url, servers = enrich_stream_servers(dummy_url, is_series=doo_is_series, tmdb_id=str(tmdb_id), embeds=row_embeds, source="dooflix")
            main_url, servers = _prioritize_stream_servers(servers, source="dooflix")
            now = int(time.time())
            _persist_catalog_update(
                "UPDATE movies SET player_url=?, player_kind='iframe', servers_json=?, resolved_at=? WHERE id=?",
                (main_url, json.dumps(servers), now, movie_id),
            )
            res = {
                "kind": "iframe",
                "url": main_url,
                "servers": servers,
                "headers": {},
                "cached": False,
                "type": "iframe",
                "play": main_url,
                "movie_id": movie_id,
            }
            _MOVIE_STREAM_CACHE[m_cache_key] = (time.time() + 3600, res)
            return res

    if tmdb_id and _is_year_like_id(tmdb_id) and source in ("moviesdrive", "flixmovie"):
        tmdb_id = None

    if not tmdb_id and source in ("moviesdrive", "flixmovie"):
        tmdb_id = resolve_verified_tmdb_id(
            title=row["title"],
            year=row["year"],
            is_series=bool(row["is_series"]),
            imdb_id=row["imdb"],
        )
        if tmdb_id:
            _persist_catalog_update("UPDATE movies SET tmdb_id=? WHERE id=?", (tmdb_id, movie_id))
        elif source == "flixmovie":
            raise HTTPException(404, "No verified playable stream available for this title across supported servers")

    if not tmdb_id and detail_url and source not in ("moviesdrive", "flixmovie"):
        m_tid = re.search(r"-(\d+)/?$", detail_url)
        if m_tid:
            cand = m_tid.group(1)
            # If it's a 4-digit year (19xx or 20xx), it's a release year slug, not a TMDB ID
            if not (len(cand) == 4 and (cand.startswith("19") or cand.startswith("20"))):
                tmdb_id = cand

    if not tmdb_id and (source == "ask4movie" or row["player_kind"] == "iframe"):
        tmdb_id = _lookup_tmdb_id(row["title"], row["year"], bool(row["is_series"]))
        if tmdb_id:
            _persist_catalog_update("UPDATE movies SET tmdb_id=? WHERE id=?", (tmdb_id, movie_id))

    if not detail_url and not tmdb_id:
        raise HTTPException(502, "no detail url available for stream resolution")

    try:
        info = None
        if source == "moviesdrive" and detail_url:
            info = adapter.resolve_stream(
                detail_url,
                tmdb_id=tmdb_id,
                imdb_id=row["imdb"],
                is_series=bool(row["is_series"]),
                season=season,
                episode=episode,
            )
        elif tmdb_id and source != "movies7" and (source == "ask4movie" or row["player_kind"] == "iframe"):
            is_series = doo_is_series if source == "dooflix" else bool(row["is_series"])
            dummy_url = f"https://embed.filmu.in/{'tv' if is_series else 'movie'}/{tmdb_id}" + ("/1/1" if is_series else "")
            main_url, servers = enrich_stream_servers(dummy_url, is_series=is_series, tmdb_id=str(tmdb_id), embeds=row_embeds, source=source)
            main_url, servers = _prioritize_stream_servers(servers, source=source)
            from ..adapters.base import StreamInfo
            info = StreamInfo(kind="iframe", url=main_url, servers=servers)
        elif source == "ask4movie" and detail_url:
            try:
                up_info = adapter.resolve_stream(detail_url)
                if up_info and up_info.url:
                    is_series = bool(row["is_series"])
                    main_url, servers = enrich_stream_servers(
                        up_info.url,
                        is_series=is_series,
                        existing_servers=up_info.servers,
                        tmdb_id=str(tmdb_id) if tmdb_id else None,
                        embeds=row_embeds,
                        source=source,
                    )
                    from ..adapters.base import StreamInfo
                    info = StreamInfo(kind="iframe", url=main_url, servers=servers)
            except Exception:
                info = None

        if not info:
            if source == "movies7":
                info = movies7_resolver.resolve(
                    detail_url,
                    tmdb_id=tmdb_id,
                    is_series=bool(row["is_series"]),
                    season=season,
                    episode=episode,
                )
            else:
                info = adapter.resolve_stream(detail_url)
    except Exception as exc:                                      # noqa: BLE001
        if tmdb_id:
            is_series = doo_is_series if source == "dooflix" else bool(row["is_series"])
            dummy_url = (
                _dooflix_embed_url(str(tmdb_id), row["title"], is_series)
                if source == "dooflix"
                else f"https://embed.filmu.in/{'tv' if is_series else 'movie'}/{tmdb_id}" + ("/1/1" if is_series else "")
            )
            main_url, servers = enrich_stream_servers(dummy_url, is_series=is_series, tmdb_id=str(tmdb_id), embeds=row_embeds, source=source)
            main_url, servers = _prioritize_stream_servers(servers, source=source)
            now = int(time.time())
            _persist_catalog_update(
                "UPDATE movies SET player_url=?, player_kind=?, servers_json=?, resolved_at=? WHERE id=?",
                (main_url, "iframe", json.dumps(servers), now, movie_id),
            )
            res = {
                "kind": "iframe",
                "url": main_url,
                "servers": servers,
                "headers": {},
                "cached": False,
                "type": "iframe",
                "play": main_url,
                "movie_id": movie_id,
            }
            _MOVIE_STREAM_CACHE[m_cache_key] = (time.time() + 3600, res)
            return res
        if row["player_url"]:
            servers = []
            if row["servers_json"]:
                try:
                    servers = json.loads(row["servers_json"])
                except Exception:
                    pass
            p_kind = row["player_kind"] or adapter.player_kind
            p_url = row["player_url"]
            if p_kind == "iframe" and source != "movies7":
                p_url, servers = enrich_stream_servers(
                    p_url,
                    is_series=doo_is_series if source == "dooflix" else is_series_record,
                    existing_servers=servers,
                    tmdb_id=str(tmdb_id or row["tmdb_id"] or "") or None,
                    embeds=row_embeds,
                    source=source,
                )
            p_url, servers = _prioritize_stream_servers(servers or ([{"label": "Server 1", "url": p_url, "kind": p_kind}] if p_url else []), source=source)
            res = {
                "kind": p_kind,
                "url": p_url,
                "servers": servers,
                "headers": {},
                "cached": True,
                "warning": str(exc)[:200],
                "type": p_kind,
                "play": p_url,
                "movie_id": movie_id,
            }
            _MOVIE_STREAM_CACHE[m_cache_key] = (time.time() + (1800 if p_kind == "hls" else 3600), res)
            return res
        raise HTTPException(502, str(exc)[:200])

    if info.kind == "iframe" and source != "movies7":
        info.url, info.servers = enrich_stream_servers(
            info.url,
            is_series=doo_is_series if source == "dooflix" else is_series_record,
            existing_servers=info.servers,
            tmdb_id=str(tmdb_id or row["tmdb_id"] or "") or None,
            embeds=row_embeds,
            source=source,
        )
    info.url, info.servers = _prioritize_stream_servers(info.servers or ([{"label": "Server 1", "url": info.url, "kind": info.kind}] if info.url else []), source=source)

    if source in ("moviesdrive", "flixmovie") and not info.servers:
        raise HTTPException(404, "No verified playable stream available for this title across supported servers")

    now = int(time.time())
    _persist_catalog_update(
        "UPDATE movies SET player_url=?, player_kind=?, servers_json=?, resolved_at=? WHERE id=?",
        (info.url, info.kind, json.dumps(info.servers), now, movie_id),
    )

    res = {
        "kind": info.kind,
        "url": info.url,
        "servers": info.servers,
        "headers": info.headers,
        "cached": False,
        "type": info.kind,
        "play": info.url,
        "movie_id": movie_id,
    }
    _MOVIE_STREAM_CACHE[m_cache_key] = (time.time() + (1800 if info.kind == "hls" else 3600), res)
    return res

