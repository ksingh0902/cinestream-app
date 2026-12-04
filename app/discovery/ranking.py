"""Shared deterministic OTT ranking, time-decay, snapshot caching, and anti-repetition utilities.

Read-only against the catalogue database. Zero external ML/Redis dependencies.
"""
from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional


def has_activity_table(conn: sqlite3.Connection) -> bool:
    try:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='viewer_activity'"
        ).fetchone()
        return bool(row)
    except Exception:
        return False

ANIMATION_EXCLUSION_SQL = (
    "LOWER(COALESCE(genres, '')) NOT LIKE '%animation%' "
    "AND LOWER(COALESCE(genres, '')) NOT LIKE '%animated%' "
    "AND LOWER(COALESCE(genres, '')) NOT LIKE '%anime%' "
    "AND LOWER(COALESCE(genres, '')) NOT LIKE '%cartoon%'"
)


def is_animated_row(row: dict[str, Any]) -> bool:
    """Detect animated titles using catalogue metadata (genres / media_type)."""
    genres_raw = str(row.get("genres") or "").lower()
    media_type = str(row.get("media_type") or "").lower()
    combined = f"{genres_raw} {media_type}"
    return any(tok in combined for tok in ("animation", "animated", "anime", "cartoon"))


def parse_rating(row: dict[str, Any]) -> float:
    try:
        if row.get("rating") is not None:
            val = float(row["rating"])
            if 0.0 < val <= 10.0:
                return val
        imdb_str = str(row.get("imdb") or "").strip()
        if imdb_str and not re.fullmatch(r"tt\d+", imdb_str, re.I):
            m = re.search(r"(\d+(?:\.\d+)?)", imdb_str)
            if m:
                val = float(m.group(1))
                if 0.0 < val <= 10.0:
                    return val
    except Exception:
        pass
    return 0.0


def parse_year(row: dict[str, Any]) -> int:
    try:
        y = str(row.get("year") or "").strip()
        if y.isdigit() and len(y) == 4:
            return int(y)
    except Exception:
        pass
    return 0

# Configurable refresh intervals (env-overridable, no scattered magic constants)
TRENDING_REFRESH_INTERVAL = max(
    60, int(os.getenv("TRENDING_REFRESH_INTERVAL", str(86400)))
)  # Default: 24 hours (daily snapshot)

EVERGREEN_REFRESH_INTERVAL = max(
    60, int(os.getenv("EVERGREEN_REFRESH_INTERVAL", str(7 * 86400)))
)  # Default: 7 days (weekly snapshot)

HERO_REFRESH_INTERVAL = max(
    60, int(os.getenv("HERO_REFRESH_INTERVAL", str(86400)))
)  # Default: 24 hours (daily Hero snapshot)

_IST_FALLBACK_TZ = timezone(timedelta(hours=5, minutes=30))
try:
    from zoneinfo import ZoneInfo

    KOLKATA_TZ = ZoneInfo("Asia/Kolkata")
except Exception:
    KOLKATA_TZ = _IST_FALLBACK_TZ


def get_editorial_protected_ids(override: Optional[set[int]] = None, *, env_var: str = "CINEMY_EDITORIAL_EVERGREEN_IDS") -> set[int]:
    """Return optional editorially protected movie IDs (extensible hook)."""
    if override is not None:
        return {int(x) for x in override if isinstance(x, int) and x > 0}
    raw = os.getenv(env_var, "").strip()
    if not raw:
        return set()
    out: set[int] = set()
    for part in raw.split(","):
        p = part.strip()
        if p.isdigit() and int(p) > 0:
            out.add(int(p))
    return out


def recency_decay_weight(age_days: float, *, half_life_days: float = 3.0) -> float:
    """Smooth hyperbolic time-decay in (0.0, 1.0]:
      - 0 days (today)      -> 1.00
      - half_life_days ago  -> 0.50
      - 3 * half_life_days  -> 0.25
    """
    clamped_age = max(0.0, float(age_days))
    hl = max(0.25, float(half_life_days))
    return 1.0 / (1.0 + (clamped_age / hl))


def deterministic_unit(namespace: str, period_key: str, identity: str) -> float:
    """Return a deterministic float in [0.0, 1.0) using SHA-256 (never random)."""
    seed = f"cinemy:{namespace}:{period_key}:{identity}".encode("utf-8")
    digest = hashlib.sha256(seed).digest()
    return int.from_bytes(digest[:8], "big") / float(1 << 64)


def previous_day_key(day_key: str) -> Optional[str]:
    """Return YYYY-MM-DD for the day immediately before `day_key`."""
    try:
        dt = datetime.strptime(day_key.strip(), "%Y-%m-%d")
        return (dt - timedelta(days=1)).strftime("%Y-%m-%d")
    except Exception:
        return None


def previous_week_key(period_key: str) -> Optional[str]:
    """Return YYYY-week-WW for the ISO week immediately before `period_key`."""
    try:
        parts = period_key.strip().split("-week-")
        if len(parts) != 2:
            return None
        iso_year, iso_week = int(parts[0]), int(parts[1])
        monday = datetime.fromisocalendar(iso_year, iso_week, 1)
        prev_year, prev_week, _ = (monday - timedelta(days=7)).isocalendar()
        return f"{prev_year}-week-{prev_week:02d}"
    except Exception:
        return None


def is_playable_candidate(row: dict[str, Any]) -> bool:
    """Read-only availability check ensuring discovery rows only surface playable/valid titles."""
    title = str(row.get("title") or "").strip()
    if not title:
        return False
    poster = str(row.get("poster") or row.get("poster_url") or "").strip().lower()
    if not poster or "logo.png" in poster or poster in ("none", "null"):
        return False

    source = str(row.get("source") or "").strip().lower()
    # Explicitly reject rows whose only player_url is a known dead/unplayable placeholder
    player_url = str(row.get("player_url") or "").strip().lower()
    embeds = str(row.get("embeds") or "").strip()
    detail_url = str(row.get("detail_url") or row.get("url") or "").strip()
    tmdb_id = row.get("tmdb_id")
    imdb = str(row.get("imdb") or "").strip()

    if source in ("moviesdrive", "flixmovie"):
        # Must have either a valid detail_url, watch_url, embeds, tmdb_id, or imdb
        has_signal = bool(
            detail_url
            or row.get("watch_url")
            or (embeds and embeds != "[]")
            or tmdb_id
            or imdb
        )
        if not has_signal:
            return False
    elif not (player_url or (embeds and embeds != "[]") or detail_url or tmdb_id):
        return False

    return True


# ---------------------------------------------------------------------------
# Centralized Homepage Discovery Content Eligibility (Trending / Evergreen / Hero)
# ---------------------------------------------------------------------------

# Explicit adult/erotic genre tags (deliberately excludes noisy scraper tag "AdultTime"
# which YoMovies attaches to mainstream HBO/Disney+/Netflix shows like House of the Dragon).
_EXPLICIT_GENRE_TOKENS = (
    "erotic",
    "erotic movies",
    "hot series",
    "hot web series",
    "porn",
    "pornography",
    "xxx",
    "hentai",
    "softcore",
    "18+",
    "adult only",
    "adult video",
    "adult movies",
    "uncut",
)

# Known adult/erotic regional OTT platform brands (aligned with ADULT_EXCLUSION_SQL)
_ADULT_PLATFORM_RE = re.compile(
    r"\b("
    r"ullu|altbalaji|alt\s+balaji|primeplay|prime\s+play|nuefliks|moodx|"
    r"besharams|feneomovies|feneo|gemplex|boommovies|boom\s+movies|"
    r"hootzy|bambooflix|eightshots|eight\s+shots|bananaprime|banana\s+prime|"
    r"chikooflix|cinemadosti|cliffmovies|flixsksmovies|piliflix|kooku|"
    r"atrangii|hotshots|voovi|rabbitmovies|hunters\s+originals|woow\s+originals|"
    r"hulchul\s+(?:originals?|app|exclusive)|huilchul|look\s*entertainment|lok\s*entertainment|"
    r"i-entertainment"
    r")\b",
    re.IGNORECASE,
)

# Adult URL path segments
_ADULT_URL_MARKERS = (
    "/genre/erotic-movies/",
    "/genre/hot-series/",
    "/hot-series/",
    "/18-plus/",
    "/adult-movies/",
    "/erotic-movies/",
)

# Unambiguous explicit/pornographic title phrases (word-boundary guarded so mainstream
# titles like "Sex Education", "Hot Fuzz", "The Sixth Sense" remain eligible).
_EXPLICIT_TITLE_RE = re.compile(
    r"\b("
    r"porn|porno|pornography|pornographic|xxx|hentai|softcore|hardcore\s+sex|"
    r"erotic|erotica|hot\s+web\s*series|hot\s+series|uncensored\s+hot|"
    r"sex\s+drive|sex\s+tape|sex\s+stories|sex\s+toy|sex\s+worker|"
    r"savita\s+bhabhi|sexy\s+bhabhi|kamwali\s+bai|nude\s+scenes|strip\s+tease|"
    r"orgasm|masturbat\w*"
    r")\b|(?:^|\s)18\+(?:\s|$)",
    re.IGNORECASE,
)

# Explicit sexual-topic documentary/non-fiction combination check (e.g. sex-topic documentaries)
_SEXUAL_DOC_SYNOPSIS_RE = re.compile(
    r"\b(female\s+sex\s+drive|male\s+sex\s+drive|porn\s+industry|adult\s+film\s+star|sex\s+workers?)\b",
    re.IGNORECASE,
)


def evaluate_content_eligibility(
    row: dict[str, Any],
    *,
    allow_animation: bool = False,
) -> tuple[bool, str]:
    """
    Centralized, explainable eligibility check for CINEMY homepage discovery rows
    (Trending, Evergreen, Hero).

    Returns `(is_eligible, reason_code)`:
      - `(True, "eligible")` when the row passes all checks.
      - `(False, "<reason>")` when excluded for playability, animation policy,
        or explicit adult/pornographic classification.

    Conservative design:
      - Uses multi-signal metadata (genres, URL, known adult OTT platforms,
        word-boundary explicit phrases, and documentary+explicit-synopsis check).
      - Does NOT reject mainstream titles merely for noisy scraper tags (such as
        YoMovies's erroneous "AdultTime" genre on House of the Dragon / VisionQuest)
        or ambiguous mainstream words (e.g. "Sex Education", "Hot Fuzz").
    """
    if not is_playable_candidate(row):
        return False, "unplayable_or_missing_poster"

    if not allow_animation and is_animated_row(row):
        return False, "excluded_animation"

    genres_raw = str(row.get("genres") or "").lower()
    title_raw = str(row.get("title") or "").strip()
    url_raw = str(row.get("url") or row.get("detail_url") or "").lower()
    synopsis_raw = str(row.get("synopsis") or "").strip()

    # 1. Explicit adult genre tags (parse tokens cleanly so substrings don't false-positive)
    genre_tokens = [
        tok.strip(" []\"'")
        for tok in re.split(r"[,|]+", genres_raw)
        if tok.strip(" []\"'")
    ]
    for tok in genre_tokens:
        if tok in _EXPLICIT_GENRE_TOKENS:
            return False, f"explicit_genre:{tok}"

    # 2. Adult URL path markers
    for marker in _ADULT_URL_MARKERS:
        if marker in url_raw:
            return False, "explicit_url_path"

    # 3. Known adult OTT platforms in title or genres
    if _ADULT_PLATFORM_RE.search(title_raw) or _ADULT_PLATFORM_RE.search(genres_raw):
        return False, "adult_platform_brand"

    # 4. Unambiguous explicit/pornographic title phrases
    if _EXPLICIT_TITLE_RE.search(title_raw):
        return False, "explicit_title_phrase"

    # 5. Sexual-topic documentary check (requires Documentary genre + explicit synopsis)
    if "documentary" in genre_tokens and synopsis_raw and _SEXUAL_DOC_SYNOPSIS_RE.search(synopsis_raw):
        return False, "explicit_sexual_documentary"

    return True, "eligible"


def is_discovery_eligible(row: dict[str, Any], *, allow_animation: bool = False) -> bool:
    """Boolean convenience wrapper around `evaluate_content_eligibility`."""
    ok, _ = evaluate_content_eligibility(row, allow_animation=allow_animation)
    return ok


class RankingSnapshotCache:
    """Thread-safe in-memory snapshot cache with configurable TTL and bounded size."""

    def __init__(self, *, max_entries: int = 64, ttl_seconds: float = 86400.0) -> None:
        self._max_entries = max(4, int(max_entries))
        self._ttl_seconds = max(1.0, float(ttl_seconds))
        self._store: dict[tuple, tuple[float, Any]] = {}
        self._lock = threading.Lock()

    def get(self, key: tuple, *, ttl_override: Optional[float] = None) -> Optional[Any]:
        ttl = self._ttl_seconds if ttl_override is None else max(1.0, float(ttl_override))
        now = time.monotonic()
        with self._lock:
            entry = self._store.get(key)
            if entry and (now - entry[0] < ttl):
                return entry[1]
        return None

    def set(self, key: tuple, value: Any) -> None:
        now = time.monotonic()
        with self._lock:
            if len(self._store) >= self._max_entries and key not in self._store:
                oldest = min(self._store, key=lambda k: self._store[k][0])
                self._store.pop(oldest, None)
            self._store[key] = (now, value)

    def clear(self) -> None:
        with self._lock:
            self._store.clear()
