import hashlib
import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.auth.middleware as auth_middleware
from app.api.routes_tv_install import router as tv_install_router
from app.api.routes_tv_update import APK_MIME_TYPE, router as tv_update_router
from app.auth.store import AuthSystemState


def _build_client(with_middleware: bool = False) -> TestClient:
    app = FastAPI()
    if with_middleware:
        app.add_middleware(auth_middleware.PrivateAccessMiddleware)
    app.include_router(tv_update_router)
    app.include_router(tv_install_router)
    return TestClient(app)


def _write_release(release_dir: Path, payload: bytes = b"signed-cinemy-private-v1-apk", **overrides):
    apk_name = overrides.pop("apk_name", "cinemy-private-v1.apk")
    apk_path = release_dir / apk_name
    apk_path.write_bytes(payload)
    sha = hashlib.sha256(payload).hexdigest()
    manifest = {
        "packageName": "com.cinemy.private.tv",
        "versionCode": 1,
        "versionName": "0.1.0-mock",
        "apkUrl": f"https://137-23-48-95.sslip.io/api/tv-update/private/apk/{apk_name}",
        "sha256": sha,
        "sizeBytes": len(payload),
        "releaseNotes": "Initial private Android TV release.",
        "mandatory": False,
        "publishedAt": "2026-12-30T02:18:00Z",
    }
    manifest.update(overrides)
    (release_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return manifest, apk_path, sha


def test_install_page_loads_without_google_authorization(tmp_path, monkeypatch):
    monkeypatch.setenv("TV_UPDATE_RELEASE_DIR", str(tmp_path))
    monkeypatch.delenv("CINEMY_PRIVATE_DEVICE_INVITE_URL", raising=False)
    _write_release(tmp_path)
    client = _build_client()

    resp = client.get("/install")
    assert resp.status_code == 200
    assert "no-store" in resp.headers.get("cache-control", "")
    assert "DOWNLOAD CINEMY" in resp.text
    assert 'href="/install/download"' in resp.text
    assert "Install unknown apps" in resp.text
    assert "browser or file manager" in resp.text

    # No Google device authorization UI/instructions remain
    assert "AUTHORIZE THIS TV" not in resp.text
    assert "device authorization code" not in resp.text.lower()
    assert "android.google.com/developerconsole/device-invite" not in resp.text
    assert "CINEMY_PRIVATE_DEVICE_INVITE_URL" not in resp.text


def test_install_page_shows_unavailable_when_no_release_published(tmp_path, monkeypatch):
    monkeypatch.setenv("TV_UPDATE_RELEASE_DIR", str(tmp_path))
    client = _build_client()

    resp = client.get("/install")
    assert resp.status_code == 200
    assert "DOWNLOAD UNAVAILABLE" in resp.text
    assert str(tmp_path) not in resp.text


def test_install_download_serves_only_validated_apk(tmp_path, monkeypatch):
    payload = b"CINEMY-PRIVATE-V1-BINARY-" * 50
    monkeypatch.setenv("TV_UPDATE_RELEASE_DIR", str(tmp_path))
    _write_release(tmp_path, payload=payload)
    client = _build_client()

    resp = client.get("/install/download")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == APK_MIME_TYPE
    assert 'filename="cinemy-private-v1.apk"' in resp.headers["content-disposition"]
    assert resp.headers["accept-ranges"] == "bytes"
    assert resp.content == payload

    partial = client.get("/install/download", headers={"Range": "bytes=0-9"})
    assert partial.status_code == 206
    assert partial.content == payload[:10]


def test_install_download_returns_safe_404_when_missing_or_tampered(tmp_path, monkeypatch):
    monkeypatch.setenv("TV_UPDATE_RELEASE_DIR", str(tmp_path))
    client = _build_client()

    missing = client.get("/install/download")
    assert missing.status_code == 404
    assert str(tmp_path) not in missing.text

    _write_release(tmp_path, sha256="0" * 64)
    tampered = client.get("/install/download")
    assert tampered.status_code == 404
    assert str(tmp_path) not in tampered.text


def test_middleware_allows_only_install_routes_and_keeps_updater_api_protected(tmp_path, monkeypatch):
    monkeypatch.setenv("TV_UPDATE_RELEASE_DIR", str(tmp_path))
    monkeypatch.setattr(auth_middleware, "get_auth_system_state", lambda: (AuthSystemState.INITIALIZED, None))
    payload = b"VALIDATED-APK"
    _write_release(tmp_path, payload=payload)
    client = _build_client(with_middleware=True)

    assert client.get("/install").status_code == 200
    assert client.get("/install/download").status_code == 200
    assert client.get("/install/download").content == payload

    # Existing updater endpoints MUST remain protected behind auth
    assert client.get("/api/tv-update/private/manifest").status_code == 401
    assert client.get("/api/tv-update/private/apk/cinemy-private-v1.apk").status_code == 401


def test_head_requests_behavior(tmp_path, monkeypatch):
    monkeypatch.setenv("TV_UPDATE_RELEASE_DIR", str(tmp_path))
    monkeypatch.setattr(auth_middleware, "get_auth_system_state", lambda: (AuthSystemState.INITIALIZED, None))
    _write_release(tmp_path, payload=b"CINEMY-HEAD-TEST-PAYLOAD")
    client = _build_client(with_middleware=True)

    head_page = client.head("/install")
    head_dl = client.head("/install/download")
    # HEAD is not implemented on @router.get routes and is excluded from the public allowlist
    assert head_page.status_code == 401
    assert head_dl.status_code == 401
    assert head_dl.content == b""
