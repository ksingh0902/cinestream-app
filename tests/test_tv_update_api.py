import hashlib
import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes_tv_update import APK_MIME_TYPE, router as tv_update_router


def _build_client() -> TestClient:
    app = FastAPI()
    app.include_router(tv_update_router)
    return TestClient(app)


def _write_release(release_dir: Path, payload: bytes = b"fake-signed-apk-bytes-1234567890", **overrides):
    apk_name = overrides.pop("apk_name", "cinemy-private-v2.apk")
    apk_path = release_dir / apk_name
    apk_path.write_bytes(payload)
    sha = hashlib.sha256(payload).hexdigest()
    manifest = {
        "packageName": "com.cinemy.private.tv",
        "versionCode": 2,
        "versionName": "1.0.1",
        "apkUrl": f"https://137-23-48-95.sslip.io/api/tv-update/private/apk/{apk_name}",
        "sha256": sha,
        "sizeBytes": len(payload),
        "releaseNotes": "• Faster Home scrolling\n• Fixed iframe embed playback",
        "mandatory": False,
        "publishedAt": "2026-12-29T19:00:00Z",
    }
    manifest.update(overrides)
    (release_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return manifest, apk_path, sha


def test_manifest_returns_valid_json_and_no_store(tmp_path, monkeypatch):
    monkeypatch.setenv("TV_UPDATE_RELEASE_DIR", str(tmp_path))
    manifest, _, sha = _write_release(tmp_path)
    client = _build_client()

    resp = client.get("/api/tv-update/private/manifest")
    assert resp.status_code == 200
    assert "no-store" in resp.headers.get("cache-control", "")
    body = resp.json()
    assert body["packageName"] == "com.cinemy.private.tv"
    assert body["versionCode"] == 2
    assert body["versionName"] == "1.0.1"
    assert body["apkUrl"] == manifest["apkUrl"]
    assert body["sha256"] == sha
    assert body["sizeBytes"] == manifest["sizeBytes"]
    assert body["mandatory"] is False
    assert body["publishedAt"] == "2026-12-29T19:00:00Z"


def test_manifest_missing_returns_404_without_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("TV_UPDATE_RELEASE_DIR", str(tmp_path))
    client = _build_client()

    resp = client.get("/api/tv-update/private/manifest")
    assert resp.status_code == 404
    assert str(tmp_path) not in resp.text


def test_manifest_missing_apk_returns_404(tmp_path, monkeypatch):
    monkeypatch.setenv("TV_UPDATE_RELEASE_DIR", str(tmp_path))
    manifest, apk_path, _ = _write_release(tmp_path)
    apk_path.unlink()
    client = _build_client()

    resp = client.get("/api/tv-update/private/manifest")
    assert resp.status_code == 404
    assert str(tmp_path) not in resp.text


def test_manifest_bad_checksum_returns_404(tmp_path, monkeypatch):
    monkeypatch.setenv("TV_UPDATE_RELEASE_DIR", str(tmp_path))
    _write_release(tmp_path, sha256="0" * 64)
    client = _build_client()

    resp = client.get("/api/tv-update/private/manifest")
    assert resp.status_code == 404


def test_manifest_rejects_wrong_package_or_http_url(tmp_path, monkeypatch):
    monkeypatch.setenv("TV_UPDATE_RELEASE_DIR", str(tmp_path))
    _write_release(tmp_path, packageName="com.cinemy.tv")
    client = _build_client()
    assert client.get("/api/tv-update/private/manifest").status_code == 404

    _write_release(tmp_path, apkUrl="http://137-23-48-95.sslip.io/api/tv-update/private/apk/cinemy-private-v2.apk")
    assert client.get("/api/tv-update/private/manifest").status_code == 404


def test_apk_download_streams_with_correct_headers(tmp_path, monkeypatch):
    payload = b"CINEMY-PRIVATE-TV-APK-BINARY-" * 100
    monkeypatch.setenv("TV_UPDATE_RELEASE_DIR", str(tmp_path))
    _write_release(tmp_path, payload=payload)
    client = _build_client()

    resp = client.get("/api/tv-update/private/apk/cinemy-private-v2.apk")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == APK_MIME_TYPE
    assert resp.headers["accept-ranges"] == "bytes"
    assert resp.headers["content-length"] == str(len(payload))
    assert resp.content == payload


def test_apk_download_supports_range_requests(tmp_path, monkeypatch):
    payload = b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    monkeypatch.setenv("TV_UPDATE_RELEASE_DIR", str(tmp_path))
    _write_release(tmp_path, payload=payload)
    client = _build_client()

    resp = client.get(
        "/api/tv-update/private/apk/cinemy-private-v2.apk",
        headers={"Range": "bytes=0-9"},
    )
    assert resp.status_code == 206
    assert resp.headers["content-range"] == f"bytes 0-9/{len(payload)}"
    assert resp.content == b"0123456789"

    bad = client.get(
        "/api/tv-update/private/apk/cinemy-private-v2.apk",
        headers={"Range": "bytes=999-1000"},
    )
    assert bad.status_code == 416


def test_apk_download_rejects_unpublished_or_traversal_names(tmp_path, monkeypatch):
    monkeypatch.setenv("TV_UPDATE_RELEASE_DIR", str(tmp_path))
    _write_release(tmp_path)
    (tmp_path / "other.apk").write_bytes(b"unpublished")
    client = _build_client()

    assert client.get("/api/tv-update/private/apk/other.apk").status_code == 404
    assert client.get("/api/tv-update/private/apk/not-a-apk.txt").status_code == 404
    assert client.get("/api/tv-update/private/apk/..%2Fsecret.apk").status_code == 404
    assert client.get("/api/tv-update/private/apk/..%5Csecret.apk").status_code == 404
