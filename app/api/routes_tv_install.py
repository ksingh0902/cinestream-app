"""Public, narrowly scoped Android TV private installation page and APK download route."""
from __future__ import annotations

import html
from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response, StreamingResponse

from app.api.routes_tv_update import (
    ALLOWED_PACKAGE_NAME,
    APK_MIME_TYPE,
    _iter_file_range,
    _load_validated_manifest,
    _parse_range_header,
)

router = APIRouter(tags=["tv-install"])


def _format_megabytes(size_bytes: int) -> str:
    if size_bytes <= 0:
        return ""
    return f"{size_bytes / (1024.0 * 1024.0):.1f} MB"


def _render_install_page(release_info: Optional[dict]) -> str:
    escaped_pkg = html.escape(ALLOWED_PACKAGE_NAME)

    if release_info:
        ver_name = html.escape(str(release_info.get("versionName", "")))
        ver_code = int(release_info.get("versionCode", 0))
        size_label = _format_megabytes(int(release_info.get("sizeBytes", 0)))
        size_part = f" &bull; {html.escape(size_label)}" if size_label else ""
        meta_html = f"Version {ver_name} (Build {ver_code}){size_part} &bull; Package: <code>{escaped_pkg}</code>"
        download_available = True
    else:
        meta_html = f"Package: <code>{escaped_pkg}</code> &bull; Release pending upload"
        download_available = False

    if download_available:
        download_cta_html = (
            '<a class="btn btn-primary" href="/install/download">DOWNLOAD CINEMY</a>'
        )
    else:
        download_cta_html = (
            '<span class="btn btn-disabled" aria-disabled="true">DOWNLOAD UNAVAILABLE</span>'
            '<p class="subtle-note">No validated release APK is currently published on the server.</p>'
        )

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Install CINEMY on Android TV</title>
  <style>
    :root {{
      --bg: #090c12;
      --surface: #121722;
      --border: rgba(244, 241, 234, 0.14);
      --txt: #f4f1ea;
      --muted: #c8c5bd;
      --dim: #8a92a4;
      --accent: #ff5a4e;
      --accent-hover: #ff7369;
    }}
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      min-height: 100vh;
      background: radial-gradient(circle at top center, #182236 0%, var(--bg) 58%);
      color: var(--txt);
      font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 28px 20px;
      line-height: 1.5;
    }}
    .wrap {{
      width: 100%;
      max-width: 680px;
    }}
    .brand {{
      display: flex;
      align-items: center;
      gap: 12px;
      margin-bottom: 10px;
    }}
    .brand-mark {{
      color: var(--accent);
      font-size: 30px;
      font-weight: 800;
      letter-spacing: 2px;
    }}
    .pill {{
      background: rgba(255, 90, 78, 0.16);
      border: 1px solid rgba(255, 90, 78, 0.4);
      color: var(--accent);
      font-size: 12px;
      font-weight: 700;
      letter-spacing: 0.6px;
      padding: 4px 10px;
      border-radius: 999px;
      text-transform: uppercase;
    }}
    h1 {{
      font-size: clamp(26px, 4vw, 38px);
      font-weight: 700;
      margin-bottom: 8px;
    }}
    .subtitle {{
      color: var(--muted);
      font-size: clamp(15px, 2vw, 18px);
      margin-bottom: 10px;
    }}
    .meta {{
      color: var(--dim);
      font-size: 14px;
      margin-bottom: 24px;
    }}
    .meta code {{
      color: var(--muted);
      background: rgba(255, 255, 255, 0.06);
      padding: 2px 6px;
      border-radius: 6px;
    }}
    .card {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 18px;
      padding: 28px;
      display: flex;
      flex-direction: column;
      gap: 16px;
    }}
    .card h2 {{
      font-size: 22px;
      font-weight: 700;
    }}
    .card p, .card li {{
      color: var(--muted);
      font-size: 15px;
    }}
    .card ol {{
      padding-left: 20px;
      display: flex;
      flex-direction: column;
      gap: 8px;
    }}
    .btn {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      padding: 16px 28px;
      border-radius: 12px;
      font-size: 17px;
      font-weight: 700;
      letter-spacing: 0.5px;
      text-decoration: none;
      text-align: center;
      transition: transform 0.15s ease, background-color 0.15s ease, box-shadow 0.15s ease;
    }}
    .btn-primary {{
      background: var(--accent);
      color: #ffffff;
      border: 2px solid transparent;
    }}
    .btn-primary:hover,
    .btn-primary:focus-visible {{
      background: var(--accent-hover);
      transform: scale(1.02);
      outline: none;
      box-shadow: 0 0 0 4px rgba(255, 255, 255, 0.9);
    }}
    .btn-disabled {{
      background: rgba(255, 255, 255, 0.06);
      color: var(--dim);
      border: 2px solid rgba(255, 255, 255, 0.10);
      cursor: not-allowed;
    }}
    .subtle-note {{
      font-size: 13px;
      color: var(--dim);
    }}
    .footer {{
      margin-top: 20px;
      color: var(--dim);
      font-size: 13px;
      text-align: center;
    }}
  </style>
</head>
<body>
  <main class="wrap">
    <div class="brand">
      <span class="brand-mark">CINEMY</span>
      <span class="pill">Android TV App</span>
    </div>
    <h1>Install CINEMY on Android TV</h1>
    <p class="subtitle">Download the official signed CINEMY APK and install it directly on your Android TV.</p>
    <p class="meta">{meta_html}</p>

    <section class="card">
      {download_cta_html}
      <h2>How to install</h2>
      <ol>
        <li>Select <strong>DOWNLOAD CINEMY</strong> above to download the official APK.</li>
        <li>Open the downloaded file from your browser or file manager on your Android TV.</li>
        <li>If Android asks, permit installation from your browser or file manager (<em>Install unknown apps</em>).</li>
        <li>Confirm installation, open CINEMY, and sign in with your account.</li>
      </ol>
      <p class="subtle-note">Future app updates are checked automatically inside CINEMY after you sign in.</p>
    </section>

    <p class="footer">Official private Android TV release &bull; Verified checksum before download</p>
  </main>
</body>
</html>
"""


@router.get("/install", response_class=HTMLResponse)
def get_private_tv_install_page() -> HTMLResponse:
    release_info: Optional[dict] = None
    try:
        release_info, _, _ = _load_validated_manifest()
    except HTTPException:
        release_info = None
    return HTMLResponse(
        content=_render_install_page(release_info),
        headers={"Cache-Control": "no-store"},
    )


@router.get("/install/download")
def download_private_tv_install_apk(request: Request) -> Response:
    try:
        _, apk_path, published_filename = _load_validated_manifest()
    except HTTPException:
        return HTMLResponse(
            content=(
                "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
                "<title>CINEMY Download Unavailable</title></head>"
                "<body style='background:#090c12;color:#f4f1ea;font-family:system-ui,sans-serif;padding:40px;'>"
                "<h1>Download temporarily unavailable</h1>"
                "<p>No validated CINEMY Android TV release is currently available. Please check with the administrator.</p>"
                "<p><a href='/install' style='color:#ff5a4e;'>Back to download page</a></p>"
                "</body></html>"
            ),
            status_code=404,
            headers={"Cache-Control": "no-store"},
        )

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
                headers={"Content-Range": f"bytes */{file_size}", "Cache-Control": "no-store"},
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
