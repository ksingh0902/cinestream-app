"""Sync & ingestion engine for MoviesDrive (https://new5.moviesdrive.cyou / https://moviesdrives.bid)."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import time
from typing import Any, Dict, List, Optional, Sequence

import requests

from app.catalogue.quality import extract_print_quality, is_quality_downgrade, is_quality_upgrade
from ..base import MediaItem
from ..embed_helper import enrich_stream_servers, resolve_verified_tmdb_id
from . import catalog

logger = logging.getLogger("moviesdrive.sync")


def get_target_db_paths() -> List[str]:
    paths: List[str] = []
    if os.path.exists("cinemymovies.sqlite3"):
        paths.append("cinemymovies.sqlite3")
    if os.path.exists("yomovies.db"):
        paths.append("yomovies.db")
    if not paths:
        paths.append("cinemymovies.sqlite3")
    return paths


def _slugify(text: str) -> str:
    s = (text or "").lower()
    s = re.sub(r"[^\w\s-]", "", s)
    s = re.sub(r"[\s_-]+", "-", s).strip("-")
    return s or "title"


def upsert_item(
    conn: sqlite3.Connection,
    item: MediaItem,
    *,
    updated_at: Optional[int] = None,
    imdb_id: Optional[str] = None,
    watch_url: Optional[str] = None,
    embeds: Optional[List[Dict[str, Any]]] = None,
) -> bool:
    """Upsert a MoviesDrive item into movies. Returns True if newly inserted, False if refreshed."""
    now = int(updated_at or time.time())
    columns = {r[1] for r in conn.execute("PRAGMA table_info(movies)").fetchall()}

    prev_factory = conn.row_factory
    conn.row_factory = sqlite3.Row
    try:
        existing_row = conn.execute(
            "SELECT * FROM movies WHERE source = 'moviesdrive' AND source_id = ? LIMIT 1",
            (item.source_id,),
        ).fetchone()
        existing = dict(existing_row) if existing_row else None
    finally:
        conn.row_factory = prev_factory

    is_new = existing is None
    incoming_q = str(getattr(item, "quality", "") or "").strip()
    old_q = str((existing or {}).get("best_quality") or (existing or {}).get("quality") or "").strip() if existing else ""

    # Never downgrade an existing better print quality
    final_quality = incoming_q
    if existing and old_q and is_quality_downgrade(extract_print_quality(old_q), extract_print_quality(incoming_q)):
        final_quality = old_q

    existing_servers = (
        [{"label": "PlayDrive - Native HD", "url": watch_url, "kind": "iframe"}]
        if watch_url
        else []
    )
    primary_url, servers = enrich_stream_servers(
        primary_url="",
        is_series=bool(item.is_series),
        existing_servers=existing_servers,
        tmdb_id=str(item.tmdb_id) if item.tmdb_id else None,
        season="1",
        episode="1",
        embeds=embeds,
        source="moviesdrive",
    )

    genres_val = item.genres or "[]"
    if isinstance(genres_val, list):
        genres_val = json.dumps(genres_val)

    sid_raw = str(item.source_id or "")
    sid_hash = hashlib.sha1(sid_raw.encode("utf-8")).hexdigest()[:8]
    slug = f"md-{_slugify(item.title)}-{sid_raw[:32]}-{sid_hash}"
    if is_new:
        slug_conflict = conn.execute(
            "SELECT 1 FROM movies WHERE slug = ? LIMIT 1",
            (slug,),
        ).fetchone()
        if slug_conflict is not None:
            slug = f"md-{_slugify(item.title)[:32]}-{hashlib.sha1(f'{sid_raw}:{item.detail_url}'.encode('utf-8')).hexdigest()[:12]}"
    is_dub = 1 if (getattr(item, "is_hindi_dubbed", False) or item.language_code == "hi") else 0

    data: Dict[str, Any] = {
        "source": "moviesdrive",
        "source_id": item.source_id,
        "slug": slug,
        "title": item.title,
        "year": str(item.year) if item.year else None,
        "quality": final_quality,
        "imdb": imdb_id,
        "language": item.language,
        "language_code": item.language_code,
        "poster_url": item.poster_url,
        "poster": item.poster_url,
        "rating": item.rating,
        "genres": genres_val,
        "synopsis": item.synopsis or "",
        "tmdb_id": item.tmdb_id,
        "is_series": 1 if item.is_series else 0,
        "detail_url": item.detail_url,
        "url": item.detail_url,
        "watch_url": watch_url or None,
        "embeds": json.dumps(embeds) if embeds else None,
        "player_kind": item.player_kind or "iframe",
        "player_url": primary_url or None,
        "servers_json": json.dumps(servers) if servers else None,
        "resolved_at": now if servers else 0,
        "updated_at": now,
        "is_hindi_dubbed": is_dub,
    }
    if "first_added_at" in columns and is_new:
        data["first_added_at"] = now
    if "last_checked_at" in columns:
        data["last_checked_at"] = now
    if "last_updated_at" in columns:
        data["last_updated_at"] = now
    if "best_quality" in columns:
        data["best_quality"] = final_quality or None

    if existing and is_quality_upgrade(extract_print_quality(old_q), extract_print_quality(incoming_q))[0]:
        if "last_quality_upgrade_at" in columns:
            data["last_quality_upgrade_at"] = now

    filtered = {k: v for k, v in data.items() if k in columns}
    cols = ", ".join(filtered.keys())
    placeholders = ", ".join(f":{k}" for k in filtered.keys())

    preserve_if_null = {
        "imdb", "tmdb_id", "poster_url", "poster", "rating", "year",
        "language", "language_code", "watch_url", "embeds", "player_url", "servers_json", "best_quality",
    }
    update_parts: List[str] = []
    for k in filtered.keys():
        if k in ("source", "source_id", "slug", "first_added_at"):
            continue
        if k in preserve_if_null:
            update_parts.append(f"{k}=COALESCE(excluded.{k}, movies.{k})")
        elif k == "synopsis":
            update_parts.append("synopsis=CASE WHEN excluded.synopsis != '' THEN excluded.synopsis ELSE movies.synopsis END")
        else:
            update_parts.append(f"{k}=excluded.{k}")
    update_clause = ", ".join(update_parts)

    conn.execute(
        f"INSERT INTO movies ({cols}) VALUES ({placeholders}) "
        f"ON CONFLICT(source, source_id) DO UPDATE SET {update_clause}",
        filtered,
    )
    return is_new


def sync_moviesdrive(
    base_time: Optional[int] = None,
    *,
    pages_per_mirror: int = 3,
    mirrors: Sequence[str] = catalog.MOVIESDRIVE_MIRRORS,
    enrich_details: bool = True,
    max_detail_enriches: int = 40,
    db_paths: Optional[List[str]] = None,
    session: Optional[requests.Session] = None,
) -> Dict[str, Any]:
    """Sync latest movies & web series from MoviesDrive mirrors with cross-source dedup."""
    now = int(base_time or time.time())
    target_dbs = db_paths if db_paths is not None else get_target_db_paths()
    print(f"[sync-moviesdrive] Scraping latest items from {', '.join(mirrors)}...", flush=True)

    owns_session = session is None
    sess = session if session is not None else requests.Session()
    headers = {"User-Agent": catalog.DEFAULT_UA, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}

    added = 0
    updated = 0
    skipped = 0
    enriched = 0

    try:
        items = list(catalog.iter_catalog(max_pages=pages_per_mirror, mirrors=mirrors, session=sess))
        print(f"[sync-moviesdrive] Discovered {len(items)} unique items from MoviesDrive.", flush=True)

        conns = [sqlite3.connect(p, timeout=30) for p in target_dbs]
        try:
            for c in conns:
                c.execute("PRAGMA journal_mode=WAL")

            for idx, it in enumerate(items):
                exists_any = any(
                    c.execute(
                        "SELECT 1 FROM movies WHERE source='moviesdrive' AND source_id=? LIMIT 1",
                        (it.source_id,),
                    ).fetchone() is not None
                    for c in conns
                )

                if not exists_any:
                    try:
                        from scraper.extract import is_allowed_crawl_release, is_erotic_content
                        if not is_allowed_crawl_release(it.year, it.title, tmdb_id=getattr(it, "tmdb_id", None), is_series=bool(it.is_series)) or is_erotic_content({"title": it.title, "url": it.detail_url}):
                            skipped += 1
                            continue
                    except Exception:
                        skipped += 1
                        continue

                imdb_id: Optional[str] = None
                watch_url: Optional[str] = None
                embeds: Optional[List[Dict[str, Any]]] = None
                if enrich_details and not exists_any and enriched < max_detail_enriches and it.detail_url:
                    try:
                        rd = sess.get(it.detail_url, headers=headers, timeout=12, allow_redirects=True)
                        if rd.status_code == 200:
                            dinfo = catalog.parse_detail(rd.text, it.detail_url)
                            imdb_id = dinfo.get("imdb")
                            watch_url = dinfo.get("watch_url")
                            embeds = dinfo.get("embeds") or None
                            if dinfo.get("tmdb_id") and not it.tmdb_id:
                                it.tmdb_id = dinfo["tmdb_id"]
                            if dinfo.get("synopsis") and not it.synopsis:
                                it.synopsis = dinfo["synopsis"]
                            if dinfo.get("poster_url") and not it.poster_url:
                                it.poster_url = dinfo["poster_url"]
                            if dinfo.get("quality") and not getattr(it, "quality", ""):
                                setattr(it, "quality", dinfo["quality"])
                            if not it.tmdb_id:
                                resolved_tid = resolve_verified_tmdb_id(
                                    title=it.title,
                                    year=it.year,
                                    is_series=bool(it.is_series),
                                    imdb_id=imdb_id,
                                )
                                if resolved_tid and resolved_tid.isdigit():
                                    it.tmdb_id = int(resolved_tid)
                            enriched += 1
                    except Exception as exc:
                        logger.debug("MoviesDrive detail enrich failed for %s: %s", it.detail_url, exc)

                recency_ts = now - idx
                was_new_overall = False
                for c in conns:
                    if upsert_item(c, it, updated_at=recency_ts, imdb_id=imdb_id, watch_url=watch_url, embeds=embeds):
                        was_new_overall = True
                if was_new_overall:
                    added += 1
                else:
                    updated += 1

            for c in conns:
                c.commit()
        finally:
            for c in conns:
                c.close()
    finally:
        if owns_session:
            sess.close()

    print(
        f"[sync-moviesdrive] Finished: {added} added, {updated} refreshed, {skipped} duplicates skipped (total={len(items)}).",
        flush=True,
    )
    return {
        "status": "success",
        "source": "moviesdrive",
        "added": added,
        "updated": updated,
        "skipped": skipped,
        "total": len(items),
    }
