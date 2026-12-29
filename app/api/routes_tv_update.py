"""Read-only API endpoints for private Android TV app updates (com.cinemy.private.tv)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from pathlib import Path
from typing import Iterator, Optional, Tuple
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

router = APIRouter(tags=["tv-update"])

ALLOWED_PACKAGE_NAME = "com.cinemy.private.tv"
DEFAULT_RELEASE_DIR = "/home/ubuntu/cinestream-app/releases/private-tv"
APK_MIME_TYPE = "application/vnd.android.package-archive"
CHUNK_SIZE = 64 * 1024

_SAFE_APK_FILENAME_RE = re.compile(r"^[A-Za-z0-9._-]+\.apk$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")

# Cache computed APK SHA-256 by (resolved_path, mtime_ns, size) to avoid re-hashing on every poll.
_hash_cache_lock = threading.Lock()
_hash_cache: dict[Tuple[str, int, int], str] = {}


def get_release_dir() -> Path:
    raw = os.getenv("TV_UPDATE_RELEASE_DIR", DEFAULT_RELEASE_DIR).strip() or DEFAULT_RELEASE_DIR
    return Path(raw)


def _normalize_sha256(value: object) -> Optional[str]:
    if not isinstance(value, str):
        return None
    cleaned = value.replace(":", "").strip().lower()
    return cleaned if _SHA256_RE.match(cleaned) else None


def _is_safe_apk_filename(filename: str) -> bool:
    if not filename or "/" in filename or "\\" in filename or ".." in filename:
        return False
    return bool(_SAFE_APK_FILENAME_RE.match(filename))


def _resolve_release_file(release_dir: Path, filename: str) -> Optional[Path]:
    if not _is_safe_apk_filename(filename):
        return None
    try:
        base = release_dir.resolve(strict=False)
        candidate = (base / filename).resolve(strict=False)
        if candidate.parent != base:
            return None
        if not candidate.exists() or not candidate.is_file():
            return None
        return candidate
    except OSError:
        return None


def _compute_file_sha256(file_path: Path) -> str:
    stat = file_path.stat()
    cache_key = (str(file_path), stat.st_mtime_ns, stat.st_size)
    with _hash_cache_lock:
        cached = _hash_cache.get(cache_key)
        if cached is not None:
            return cached

    digest = hashlib.sha256()
    with file_path.open("rb") as fh:
        while True:
            chunk = fh.read(CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    hex_digest = digest.hexdigest().lower()

    with _hash_cache_lock:
        if len(_hash_cache) > 16:
            _hash_cache.clear()
        _hash_cache[cache_key] = hex_digest
    return hex_digest


def _extract_apk_filename_from_url(apk_url: str) -> Optional[str]:
    if not isinstance(apk_url, str):
        return None
    parsed = urlparse(apk_url.strip())
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        return None
    path_parts = [p for p in parsed.path.split("/") if p]
    if not path_parts:
        return None
    filename = path_parts[-1]
    return filename if _is_safe_apk_filename(filename) else None


def _load_validated_manifest() -> Tuple[dict, Path, str]:
    release_dir = get_release_dir()
    manifest_path = release_dir / "manifest.json"
    if not manifest_path.exists() or not manifest_path.is_file():
        raise HTTPException(status_code=404, detail="No update release published.")

    try:
        raw_data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise HTTPException(status_code=404, detail="Update manifest unavailable.")

    if not isinstance(raw_data, dict):
        raise HTTPException(status_code=404, detail="Update manifest unavailable.")

    package_name = str(raw_data.get("packageName", "")).strip()
    if package_name != ALLOWED_PACKAGE_NAME:
        raise HTTPException(status_code=404, detail="Update manifest invalid.")

    version_code = raw_data.get("versionCode")
    if not isinstance(version_code, int) or isinstance(version_code, bool) or version_code <= 0:
        raise HTTPException(status_code=404, detail="Update manifest invalid.")

    version_name = str(raw_data.get("versionName", "")).strip()
    if not version_name:
        raise HTTPException(status_code=404, detail="Update manifest invalid.")

    apk_url = str(raw_data.get("apkUrl", "")).strip()
    apk_filename = _extract_apk_filename_from_url(apk_url)
    if not apk_filename:
        raise HTTPException(status_code=404, detail="Update manifest invalid.")

    expected_sha = _normalize_sha256(raw_data.get("sha256"))
    if not expected_sha:
        raise HTTPException(status_code=404, detail="Update manifest invalid.")

    apk_path = _resolve_release_file(release_dir, apk_filename)
    if apk_path is None:
        raise HTTPException(status_code=404, detail="Published update APK not found.")

    actual_size = apk_path.stat().st_size
    declared_size = raw_data.get("sizeBytes")
    if isinstance(declared_size, int) and not isinstance(declared_size, bool) and declared_size > 0:
        if declared_size != actual_size:
            raise HTTPException(status_code=404, detail="Update integrity check failed.")

    actual_sha = _compute_file_sha256(apk_path)
    if actual_sha != expected_sha:
        raise HTTPException(status_code=404, detail="Update integrity check failed.")

    mandatory_raw = raw_data.get("mandatory", False)
    mandatory = bool(mandatory_raw) if isinstance(mandatory_raw, bool) else False
    release_notes = str(raw_data.get("releaseNotes", "")).strip()
    published_at_raw = raw_data.get("publishedAt")
    published_at = str(published_at_raw).strip() if published_at_raw not in (None, "") else None

    validated = {
        "packageName": package_name,
        "versionCode": version_code,
        "versionName": version_name,
        "apkUrl": apk_url,
        "sha256": expected_sha,
        "sizeBytes": actual_size,
        "releaseNotes": release_notes,
        "mandatory": mandatory,
        "publishedAt": published_at,
    }
    return validated, apk_path, apk_filename


def _iter_file_range(path: Path, start: int, end: int) -> Iterator[bytes]:
    remaining = end - start + 1
    with path.open("rb") as fh:
        fh.seek(start)
        while remaining > 0:
            chunk = fh.read(min(CHUNK_SIZE, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


def _parse_range_header(range_header: str, file_size: int) -> Optional[Tuple[int, int]]:
    match = _RANGE_RE.match(range_header.strip())
    if not match or file_size <= 0:
        return None
    start_s, end_s = match.groups()
    if not start_s and not end_s:
        return None
    if start_s and not end_s:
        start = int(start_s)
        end = file_size - 1
    elif not start_s and end_s:
        suffix = int(end_s)
        if suffix <= 0:
            return None
        start = max(0, file_size - suffix)
        end = file_size - 1
    else:
        start = int(start_s)
        end = min(int(end_s), file_size - 1)
    if start < 0 or start > end or start >= file_size:
        return None
    return start, end


@router.get("/api/tv-update/private/manifest")
def get_private_tv_update_manifest() -> JSONResponse:
    validated, _, _ = _load_validated_manifest()
    return JSONResponse(
        content=validated,
        headers={"Cache-Control": "no-store"},
    )


@router.get("/api/tv-update/private/apk/{filename}")
def download_private_tv_update_apk(filename: str, request: Request) -> Response:
    if not _is_safe_apk_filename(filename):
        raise HTTPException(status_code=404, detail="Update APK not found.")

    _, apk_path, published_filename = _load_validated_manifest()
    if filename != published_filename:
        raise HTTPException(status_code=404, detail="Update APK not found.")

    file_size = apk_path.stat().st_size
    base_headers = {
        "Accept-Ranges": "bytes",
        "Content-Disposition": f'attachment; filename="{published_filename}"',
        "Cache-Control": "no-store",
    }

    range_header = request.headers.get("range")
    if range_header:
        byte_range = _parse_range_header(range_header, file_size)
        if byte_range is None:
            return Response(
                status_code=416,
                headers={"Content-Range": f"bytes */{file_size}"},
            )
        start, end = byte_range
        content_length = end - start + 1
        return StreamingResponse(
            _iter_file_range(apk_path, start, end),
            status_code=206,
            media_type=APK_MIME_TYPE,
            headers={
                **base_headers,
                "Content-Range": f"bytes {start}-{end}/{file_size}",
                "Content-Length": str(content_length),
            },
        )

    return StreamingResponse(
        _iter_file_range(apk_path, 0, file_size - 1),
        status_code=200,
        media_type=APK_MIME_TYPE,
        headers={
            **base_headers,
            "Content-Length": str(file_size),
        },
    )
