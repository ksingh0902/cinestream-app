"""Source adapter for MoviesDrive (https://new5.moviesdrive.cyou / https://moviesdrives.bid)."""
from __future__ import annotations

import sqlite3
from contextlib import closing
from typing import Iterator, Optional

from config import DB_PATH

from ..base import MediaItem, SourceAdapter, StreamInfo
from ..embed_helper import enrich_stream_servers, resolve_verified_tmdb_id
from . import catalog


class MoviesDriveAdapter(SourceAdapter):
    key = "moviesdrive"
    label = "md"
    player_kind = "iframe"
    homepage = f"{catalog.MOVIESDRIVE_MIRRORS[0]}/"

    def health(self) -> dict:
        try:
            with closing(sqlite3.connect(DB_PATH, timeout=5)) as conn:
                count = conn.execute(
                    "SELECT COUNT(*) FROM movies WHERE source=?", (self.key,)
                ).fetchone()[0]
            return {"ok": True, "detail": "moviesdrive adapter ready", "items": count}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "detail": str(exc)[:200], "items": 0}

    def iter_catalog(self, *, max_pages: int = 3) -> Iterator[MediaItem]:
        yield from catalog.iter_catalog(max_pages=max_pages)

    def enrich(self, item: MediaItem) -> MediaItem:
        return item

    def resolve_stream(
        self,
        detail_url: str,
        *,
        tmdb_id: Optional[int | str] = None,
        imdb_id: Optional[str] = None,
        is_series: bool = False,
        season: Optional[int | str] = None,
        episode: Optional[int | str] = None,
    ) -> StreamInfo:
        tid = str(tmdb_id) if tmdb_id else None
        iid = imdb_id
        series_detected = bool(is_series)
        row_title: Optional[str] = None
        row_year: Optional[str] = None
        playdrive_url: Optional[str] = None

        if detail_url:
            try:
                with closing(sqlite3.connect(DB_PATH, timeout=5)) as conn:
                    row = conn.execute(
                        "SELECT tmdb_id, imdb, is_series, title, year, embeds, watch_url FROM movies WHERE source='moviesdrive' AND (detail_url=? OR url=?) LIMIT 1",
                        (detail_url, detail_url),
                    ).fetchone()
                    if row:
                        if not tid and row[0]:
                            tid = str(row[0])
                        if not iid and row[1]:
                            iid = str(row[1])
                        if row[2]:
                            series_detected = True
                        row_title = row[3]
                        row_year = str(row[4]) if row[4] else None
                        if row[6] and "playdrive." in str(row[6]).lower():
                            playdrive_url = str(row[6]).strip()
                        elif row[5]:
                            import json
                            try:
                                for emb in json.loads(row[5]):
                                    u = str((emb or {}).get("url") or "").strip()
                                    if "playdrive." in u.lower():
                                        playdrive_url = u
                                        break
                            except Exception:
                                pass
            except Exception:
                pass

        # Live fetch native PlayDrive embed from MoviesDrive detail page when not cached yet
        if not playdrive_url and detail_url:
            playdrive_url = catalog.fetch_playdrive_embed(detail_url)

        if not tid:
            tid = resolve_verified_tmdb_id(
                title=row_title,
                year=row_year,
                is_series=series_detected,
                imdb_id=iid,
            )

        existing_servers = (
            [{"label": "PlayDrive - Native HD", "url": playdrive_url, "kind": "iframe"}]
            if playdrive_url
            else []
        )

        primary_url, servers = enrich_stream_servers(
            primary_url="",
            is_series=series_detected,
            existing_servers=existing_servers,
            tmdb_id=tid,
            season=str(season or 1),
            episode=str(episode or 1),
            source=self.key,
        )
        return StreamInfo(
            kind="iframe",
            url=primary_url,
            servers=servers,
            headers={"Referer": f"{catalog.MOVIESDRIVE_MIRRORS[0]}/"},
            ttl_s=86400,
        )


adapter = MoviesDriveAdapter()
