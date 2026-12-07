"""Regression tests for API authentication, RBAC, CORS, OpenAPI, and SSRF hardening."""
from __future__ import annotations

import asyncio
import socket
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.auth.store import AuthSystemState
from server.app import app, _validate_proxy_url, _safe_proxy_get


def _fake_addrinfo(ip: str):
    return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, 443))]


class TestSSRFProtection(unittest.TestCase):
    def test_blocks_non_http_schemes(self):
        for bad in ("file:///etc/passwd", "ftp://example.com/a", "gopher://127.0.0.1:6379/"):
            with self.assertRaises(HTTPException) as ctx:
                _validate_proxy_url(bad)
            self.assertEqual(ctx.exception.status_code, 400)

    def test_blocks_localhost_and_internal_hostnames(self):
        for bad in (
            "http://localhost:8000/api/movies",
            "http://localhost.localdomain/",
            "http://metadata.google.internal/computeMetadata/v1/",
            "http://printer.local/",
        ):
            with self.assertRaises(HTTPException) as ctx:
                _validate_proxy_url(bad)
            self.assertEqual(ctx.exception.status_code, 403)

    def test_blocks_private_loopback_and_cloud_metadata_ips(self):
        blocked_targets = [
            ("http://127.0.0.1:8000/", "127.0.0.1"),
            ("http://169.254.169.254/latest/meta-data/", "169.254.169.254"),
            ("http://10.0.0.1/secret", "10.0.0.1"),
            ("http://192.168.1.1/", "192.168.1.1"),
            ("http://172.16.0.5/", "172.16.0.5"),
            ("http://0.0.0.0/", "0.0.0.0"),
        ]
        for url, ip in blocked_targets:
            with patch("server.app.socket.getaddrinfo", return_value=_fake_addrinfo(ip)):
                with self.assertRaises(HTTPException) as ctx:
                    _validate_proxy_url(url)
                self.assertEqual(ctx.exception.status_code, 403, f"Expected 403 for {url}")

    def test_allows_public_https_url(self):
        url = "https://cdn.example.com/live/master.m3u8"
        with patch("server.app.socket.getaddrinfo", return_value=_fake_addrinfo("93.184.216.34")):
            self.assertEqual(_validate_proxy_url(url), url)

    def test_blocks_ssrf_via_http_redirect(self):
        redirect_resp = MagicMock()
        redirect_resp.status_code = 302
        redirect_resp.headers = {"location": "http://169.254.169.254/latest/meta-data/"}

        def fake_getaddrinfo(host, *args, **kwargs):
            if host == "169.254.169.254":
                return _fake_addrinfo("169.254.169.254")
            return _fake_addrinfo("93.184.216.34")

        with patch("server.app.socket.getaddrinfo", side_effect=fake_getaddrinfo):
            with patch("server.app._client.get", new=AsyncMock(return_value=redirect_resp)):
                with self.assertRaises(HTTPException) as ctx:
                    asyncio.run(_safe_proxy_get("https://cdn.example.com/start.m3u8", {}, 5))
                self.assertEqual(ctx.exception.status_code, 403)


class TestEndpointSecurity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def test_openapi_docs_disabled_by_default(self):
        route_paths = {getattr(r, "path", "") for r in app.routes}
        self.assertNotIn("/docs", route_paths)
        self.assertNotIn("/redoc", route_paths)
        self.assertNotIn("/openapi.json", route_paths)

    def test_unauthenticated_api_and_proxy_endpoints_return_401(self):
        protected_paths = [
            "/api/movies",
            "/api/discovery/trending",
            "/api/catalog/recently-added",
            "/api/stream/1",
            "/api/stats",
            "/api/health",
            "/api/sync/status",
            "/api/admin/users",
            "/proxy/hls?u=https://cdn.example.com/a.m3u8",
        ]
        with patch("app.auth.middleware.get_auth_system_state", return_value=(AuthSystemState.INITIALIZED, None)), \
             patch("app.auth.middleware.validate_session", return_value=None):
            for path in protected_paths:
                resp = self.client.get(path)
                self.assertEqual(resp.status_code, 401, f"Expected 401 for unauthenticated {path}, got {resp.status_code}")

    def test_viewer_blocked_from_sync_and_admin_endpoints(self):
        viewer_session = {"user_id": 2, "username": "viewer", "role": "viewer", "csrf_token": "tok"}
        with patch("app.auth.middleware.get_auth_system_state", return_value=(AuthSystemState.INITIALIZED, None)), \
             patch("app.auth.middleware.validate_session", return_value=viewer_session):
            for path in ("/api/sync/status", "/api/admin/users"):
                resp = self.client.get(path, cookies={"cms_session": "fake-viewer-cookie"})
                self.assertEqual(resp.status_code, 403, f"Expected 403 for viewer on {path}, got {resp.status_code}")

    def test_cors_blocks_untrusted_origin_and_allows_trusted_origin(self):
        with patch("app.auth.middleware.get_auth_system_state", return_value=(AuthSystemState.INITIALIZED, None)), \
             patch("app.auth.middleware.validate_session", return_value=None):
            evil_resp = self.client.options(
                "/api/auth/check",
                headers={
                    "Origin": "https://evil.example.com",
                    "Access-Control-Request-Method": "GET",
                },
            )
            self.assertNotEqual(evil_resp.headers.get("access-control-allow-origin"), "https://evil.example.com")
            self.assertNotEqual(evil_resp.headers.get("access-control-allow-origin"), "*")

            good_resp = self.client.options(
                "/api/auth/check",
                headers={
                    "Origin": "https://137-23-48-95.sslip.io",
                    "Access-Control-Request-Method": "GET",
                },
            )
            self.assertEqual(good_resp.headers.get("access-control-allow-origin"), "https://137-23-48-95.sslip.io")
            self.assertEqual(good_resp.headers.get("access-control-allow-credentials"), "true")


if __name__ == "__main__":
    unittest.main()
