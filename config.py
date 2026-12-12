"""Central config. Everything overridable by env var."""
import os

# --- upstream site (R3: list of mirrors, first healthy one wins) ---
YOMOVIES_MIRRORS = [m.strip().rstrip("/") for m in os.getenv(
    "YOMOVIES_MIRRORS",
    "https://yomovies.irish,https://yomovies.com.im,https://yomovies.wine,https://yomovies.exchange"
).split(",") if m.strip()]

PRMOVIES_MIRRORS = [m.strip().rstrip("/") for m in os.getenv(
    "PRMOVIES_MIRRORS",
    "https://prmovies.institute,https://prmovies.style,https://prmovies.ventures,https://prmovies.mba,https://prmovies.technology"
).split(",") if m.strip()]

SITE_MIRRORS = [m.strip().rstrip("/") for m in os.getenv(
    "SITE_MIRRORS",
    ",".join([*PRMOVIES_MIRRORS[:2], *YOMOVIES_MIRRORS, *PRMOVIES_MIRRORS[2:]])
).split(",") if m.strip()]

# Preserve any non-PRMovies mirrors passed via SITE_MIRRORS env var when YOMOVIES_MIRRORS wasn't overridden
if not os.getenv("YOMOVIES_MIRRORS"):
    for _m in SITE_MIRRORS:
        if "prmovies." not in _m.lower() and _m not in YOMOVIES_MIRRORS:
            YOMOVIES_MIRRORS.append(_m)

# fallback only used if the page gives us no absolute embed URL
DEFAULT_EMBED_HOST = os.getenv("DEFAULT_EMBED_HOST", "https://speedostream1.com")

# --- timing ---
STREAM_TTL   = int(os.getenv("STREAM_TTL", "1800"))     # 30 min  (< 6h, R2)
CRAWL_DELAY  = float(os.getenv("CRAWL_DELAY", "0.6"))
HTTP_TIMEOUT = int(os.getenv("HTTP_TIMEOUT", "25"))

DB_PATH = os.getenv("DB_PATH", "yomovies.db" if os.path.exists("yomovies.db") else "cinemymovies.sqlite3")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36")

# hosts that need a player-page Referer to avoid 403 (R5)
STREAM_HOST_HINTS = ("speedostream", "ydc1wes", "ydc1", "ygsmn", "vsyshost", "watchkar")
