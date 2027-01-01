"""Franchise-aware related movie/series recommendations for CINEMY.

Provides GET /api/movie/{movie_id}/related?limit=12 with tiered ranking:
  Tier 1: Direct sequels / next parts (e.g. Part 1 -> Part 2, Part 2 -> Part 3)
  Tier 2: Verified same-franchise / TMDB collection titles
  Tier 3: Existing content-affinity recommendations (genre, actor, director, language)
  Tier 4: Evergreen fallback when fewer than `limit` items remain

Never modifies /api/discovery/recommended or the database schema.
"""
from __future__ import annotations

import os
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Any, Optional

import requests

from .popular import get_evergreen_titles
from .ranking import parse_rating as _parse_rating, parse_year as _parse_year
from .recommendations import (
    _build_user_profile,
    _parse_json_list,
    _score_recommendation,
)


def _rc():
    from ..api import routes_catalog
    return routes_catalog


DEFAULT_RELATED_LIMIT = 12
MAX_RELATED_LIMIT = 30
RELATED_CACHE_TTL = 120.0
RELATED_CACHE_MAX = 256
TMDB_COLLECTION_TTL = 86400.0
TMDB_COLLECTION_FAIL_TTL = 600.0
TMDB_CACHE_MAX = 512
MAX_REMAKE_YEAR_GAP = 15

_related_cache: dict[tuple[int, int], tuple[float, dict[str, Any]]] = {}
_related_cache_lock = threading.Lock()
_tmdb_collection_cache: dict[tuple[int, int], tuple[float, Optional[int]]] = {}
_tmdb_collection_lock = threading.Lock()


def invalidate_related_cache() -> None:
    with _related_cache_lock:
        _related_cache.clear()


_GENERIC_BASE_WORDS = frozenset({
    "love", "life", "home", "dark", "hero", "king", "queen", "dead", "lost",
    "city", "girl", "boy", "man", "woman", "night", "day", "time", "fire",
    "game", "star", "war", "world", "house", "blood", "black", "white", "red",
    "blue", "gold", "last", "first", "next", "one", "two", "three", "new",
    "old", "big", "bad", "good", "evil", "super", "power", "force", "ghost",
    "agent", "killer", "hunter", "secret", "shadow", "street", "fighter",
    "road", "run", "rise", "fall", "born", "back", "again", "movie", "film",
    "show", "series", "story", "tales", "chronicles", "club", "squad", "team",
    "family", "friends", "brothers", "sisters", "final", "return", "revenge",
    "battle", "quest", "dream", "dreams", "heart", "soul", "alone", "alive",
    "broken", "hidden", "silent", "frozen", "fallen", "rising", "beyond",
})

_WORD_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}

_ROMAN_NUMBERS = {
    "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7, "viii": 8, "ix": 9, "x": 10,
}

_YEAR_TAIL_RE = re.compile(r"\s*[\[(]?\b(?:19|20)\d{2}\b[\])]?")
_TAG_TAIL_RE = re.compile(
    r"\s*(?:\([^)]*(?:dubbed|audio|season|series|specials|netflix|hotstar|prime|zee5|sony|hindi|english|tamil|telugu|punjabi|480p|720p|1080p|2160p|4k|web-?dl|bluray|cam|hdtc)[^)]*\)"
    r"|\[[^\]]*(?:dubbed|audio|hindi|english|tamil|telugu|punjabi|480p|720p|1080p|2160p|4k|web-?dl|bluray|esub)[^\]]*\])",
    re.I,
)
_INLINE_TAG_RE = re.compile(
    r"\b(?:hindi\s+dubbed|dual\s+audio|english\s+dubbed|multi\s+audio|full\s+movie|web-?dl|webrip|bluray|bdrip|hdrip|hq-?hdtc|hdtc|hdcam|camrip|480p|720p|1080p|2160p|4k)\b",
    re.I,
)
_PART_LABEL_RE = re.compile(
    r"(?:^|\s)(?:part|chapter|vol\.?|volume)\s+(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|ii|iii|iv|v|vi|vii|viii|ix|x)\b",
    re.I,
)
_TRAILING_NUM_RE = re.compile(r"\s+(\d{1,2}|ii|iii|iv|v|vi|vii|viii|ix|x)$", re.I)
_SEQUEL_SUBTITLE_RE = re.compile(
    r"\b(?:part\s*(?:2|two|ii|3|three|iii|4|four|iv)|chapter\s*(?:2|two|3|three)|conclusion|returns?|reloaded|resurrections?|revenge|strikes?\s+back|endgame|forever|reckoning|awakens|legacy|begins|origins?|rises?)\b",
    re.I,
)

# Shared cinematic universe patterns so franchise rows can surface related universe
# titles (e.g. Avengers -> other Avengers parts first, then Marvel/MCU movies).
_UNIVERSE_PATTERNS: dict[str, re.Pattern[str]] = {
    "marvel": re.compile(
        r"\b(?:"
        r"avengers|iron\s*man|captain\s*america|thor|spider[\s-]*man|doctor\s*strange|"
        r"guardians\s+of\s+the\s+galaxy|black\s*panther|ant[\s-]*man|captain\s*marvel|"
        r"black\s*widow|shang[\s-]*chi|eternals|incredible\s+hulk|deadpool|wolverine|"
        r"thunderbolts|fantastic\s*four|x[\s-]*men|marvels|venom|morbius|blade"
        r")\b",
        re.I,
    ),
}
_UNIVERSE_NOISE_RE = re.compile(r"\b(?:lego|motu\s+patlu|world\s+premiere|making\s+of|spidey\s+and)\b", re.I)

_UNIVERSE_SQL_TERMS: dict[str, tuple[str, ...]] = {
    "marvel": (
        "avengers", "iron man", "captain america", "thor", "spider-man", "spiderman",
        "doctor strange", "guardians of the galaxy", "black panther", "ant-man",
        "captain marvel", "black widow", "shang-chi", "eternals", "incredible hulk",
        "deadpool", "wolverine", "thunderbolts", "fantastic four", "x-men", "venom",
    ),
}


def _detect_universe(title: Optional[str]) -> Optional[str]:
    text = str(title or "")
    if not text or _UNIVERSE_NOISE_RE.search(text):
        return None
    for name, pat in _UNIVERSE_PATTERNS.items():
        if pat.search(text):
            return name
    return None


@dataclass(frozen=True)
class FranchiseSignature:
    base_key: str
    part_num: Optional[int]
    has_explicit_part: bool
    has_subtitle: bool
    subtitle: str
    is_valid_base: bool


def _parse_part_token(token: str) -> Optional[int]:
    t = (token or "").strip().lower()
    if t.isdigit():
        val = int(t)
        return val if 1 <= val <= 20 else None
    if t in _WORD_NUMBERS:
        return _WORD_NUMBERS[t]
    if t in _ROMAN_NUMBERS:
        return _ROMAN_NUMBERS[t]
    return None


def _clean_base_key(raw: str) -> str:
    s = (raw or "").lower()
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if s.startswith("the ") and len(s) > 7:
        s = s[4:]
    return s


def _is_valid_franchise_base(base_key: str) -> bool:
    if not base_key or len(base_key) < 4:
        return False
    tokens = base_key.split()
    if not tokens:
        return False
    if len(tokens) == 1 and tokens[0] in _GENERIC_BASE_WORDS:
        return False
    if all(t in _GENERIC_BASE_WORDS for t in tokens):
        return False
    return True


def parse_franchise_signature(title: Optional[str]) -> FranchiseSignature:
    """Conservatively parse a title into (base_key, part_num, subtitle) for sequel matching."""
    text = re.sub(r"\s+", " ", str(title or "")).strip()
    if not text:
        return FranchiseSignature("", None, False, False, "", False)

    # Remove parenthesized/bracketed release tags and year markers first
    cleaned = _TAG_TAIL_RE.sub("", text)
    cleaned = _YEAR_TAIL_RE.sub("", cleaned)
    cleaned = _INLINE_TAG_RE.sub("", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -–:|")

    # Separate main title and optional subtitle (e.g. "Dune: Part Two", "Drishyam: The Conclusion")
    parts = re.split(r"\s*(?::|\s+[-–]\s+)\s*", cleaned, maxsplit=1)
    head = parts[0].strip()
    subtitle = parts[1].strip() if len(parts) > 1 else ""

    part_num: Optional[int] = None
    has_explicit_part = False

    # 1. Explicit "Part / Chapter / Vol." in head or subtitle
    for segment, strip_from_head in ((head, True), (subtitle, False)):
        if not segment:
            continue
        m_part = _PART_LABEL_RE.search(segment)
        if m_part:
            parsed = _parse_part_token(m_part.group(1))
            if parsed is not None:
                part_num = parsed
                has_explicit_part = True
                if strip_from_head:
                    head = segment[: m_part.start()].strip(" -–:|")
                break

    # 2. Trailing number or Roman numeral on head (e.g. "Maleficent 2", "Iron Man 3", "Rocky II")
    if part_num is None:
        m_num = _TRAILING_NUM_RE.search(head)
        if m_num:
            candidate_head = head[: m_num.start()].strip(" -–:|")
            parsed = _parse_part_token(m_num.group(1))
            if parsed is not None and len(candidate_head) >= 3:
                part_num = parsed
                has_explicit_part = True
                head = candidate_head

    base_key = _clean_base_key(head)
    return FranchiseSignature(
        base_key=base_key,
        part_num=part_num,
        has_explicit_part=has_explicit_part,
        has_subtitle=bool(subtitle),
        subtitle=subtitle,
        is_valid_base=_is_valid_franchise_base(base_key),
    )


def _fetch_tmdb_collection_id(tmdb_id: int, is_series: bool) -> Optional[int]:
    """Optional, cached TMDB belongs_to_collection lookup. Never raises or blocks repeatedly."""
    if is_series or tmdb_id <= 0:
        return None
    api_key = (os.getenv("TMDB_API_KEY") or "").strip()
    if not api_key:
        return None

    cache_key = (tmdb_id, 0)
    now = time.monotonic()
    with _tmdb_collection_lock:
        hit = _tmdb_collection_cache.get(cache_key)
        if hit and now < hit[0]:
            return hit[1]

    collection_id: Optional[int] = None
    ttl = TMDB_COLLECTION_FAIL_TTL
    try:
        resp = requests.get(
            f"https://api.themoviedb.org/3/movie/{tmdb_id}",
            params={"api_key": api_key},
            timeout=2.5,
        )
        if resp.status_code == 200:
            data = resp.json() or {}
            btc = data.get("belongs_to_collection")
            if isinstance(btc, dict) and btc.get("id"):
                collection_id = int(btc["id"])
            ttl = TMDB_COLLECTION_TTL
    except Exception:
        ttl = TMDB_COLLECTION_FAIL_TTL

    with _tmdb_collection_lock:
        if len(_tmdb_collection_cache) >= TMDB_CACHE_MAX:
            oldest = min(_tmdb_collection_cache, key=lambda k: _tmdb_collection_cache[k][0])
            _tmdb_collection_cache.pop(oldest, None)
        _tmdb_collection_cache[cache_key] = (now + ttl, collection_id)
    return collection_id


def _has_people_overlap(seed: dict[str, Any], cand: dict[str, Any]) -> bool:
    seed_actors = {a.lower() for a in _parse_json_list(seed.get("actors"))}
    cand_actors = {a.lower() for a in _parse_json_list(cand.get("actors"))}
    if seed_actors and cand_actors and (seed_actors & cand_actors):
        return True
    seed_dirs = {d.lower() for d in _parse_json_list(seed.get("director"))}
    cand_dirs = {d.lower() for d in _parse_json_list(cand.get("director"))}
    if seed_dirs and cand_dirs and (seed_dirs & cand_dirs):
        return True
    return False


def classify_franchise_relation(
    seed: dict[str, Any],
    cand: dict[str, Any],
    *,
    seed_sig: Optional[FranchiseSignature] = None,
    cand_sig: Optional[FranchiseSignature] = None,
    same_tmdb_collection: bool = False,
) -> Optional[str]:
    """Return 'direct_sequel', 'franchise', or None if not safely related."""
    if int(seed.get("id") or 0) == int(cand.get("id") or 0):
        return None
    if bool(seed.get("is_series")) != bool(cand.get("is_series")):
        return None

    rc = _rc()
    seed_norm = rc._normalized_title(seed.get("title"))
    cand_norm = rc._normalized_title(cand.get("title"))
    if not cand_norm or cand_norm == seed_norm:
        return None

    s_sig = seed_sig or parse_franchise_signature(seed.get("title"))
    c_sig = cand_sig or parse_franchise_signature(cand.get("title"))
    s_year = _parse_year(seed)
    c_year = _parse_year(cand)
    s_part = s_sig.part_num if s_sig.part_num is not None else 1
    c_part = c_sig.part_num if c_sig.part_num is not None else (1 if not c_sig.has_subtitle else None)

    if same_tmdb_collection:
        if c_part is not None and s_sig.part_num is not None and c_part == s_sig.part_num + 1:
            return "direct_sequel"
        if c_sig.part_num == 2 and s_sig.part_num in (None, 1):
            return "direct_sequel"
        if s_year > 0 and c_year > s_year and c_part is not None and c_part > s_part:
            return "direct_sequel"
        return "franchise"

    # Title-based matching must pass conservative guards
    if not s_sig.is_valid_base or s_sig.base_key != c_sig.base_key:
        return None

    # Remake/reboot guard: large year gap without cast/director overlap is rejected
    if s_year > 0 and c_year > 0 and abs(c_year - s_year) > MAX_REMAKE_YEAR_GAP:
        if not _has_people_overlap(seed, cand):
            return None

    # Same title with no part or subtitle difference (likely remake/duplicate)
    if not s_sig.has_explicit_part and not c_sig.has_explicit_part and not s_sig.has_subtitle and not c_sig.has_subtitle:
        return None

    # Explicit next part (e.g. 1 -> 2, 2 -> 3) or matching Part 1 when seed is Part 2+
    if c_sig.part_num is not None or (s_sig.has_explicit_part and not c_sig.has_subtitle):
        c_part_resolved = c_sig.part_num if c_sig.part_num is not None else 1
        if c_part_resolved == s_part + 1:
            return "direct_sequel"
        if c_part_resolved != s_part:
            return "franchise"
        # Same explicit part number (e.g. remake of Part 1)
        return None

    # Subtitle sequel / conclusion (e.g. "Drishyam (2015)" -> "Drishyam: The Conclusion (2026)")
    # Also support the reverse direction ("Avengers: Endgame" -> "The Avengers (2012)")
    if s_sig.has_subtitle and not c_sig.has_subtitle and not c_sig.has_explicit_part:
        if s_year == 0 or c_year == 0 or c_year <= s_year:
            return "franchise"
    if c_sig.has_subtitle and c_sig.subtitle.lower() != s_sig.subtitle.lower():
        if _SEQUEL_SUBTITLE_RE.search(c_sig.subtitle) and (s_year == 0 or c_year == 0 or c_year >= s_year):
            return "direct_sequel"
        if _has_people_overlap(seed, cand) or (s_year > 0 and c_year > 0 and abs(c_year - s_year) <= 10):
            return "franchise"

    return None


def _franchise_sort_key(entry: tuple[str, FranchiseSignature, int, dict[str, Any]]) -> tuple[int, int, int, int, int]:
    relation, sig, prio, row = entry
    rel_rank = 0 if relation == "direct_sequel" else (1 if relation == "franchise" else 2)
    part_rank = sig.part_num if sig.part_num is not None else 99
    year = _parse_year(row)
    return (rel_rank, part_rank, year if year > 0 else 9999, prio, -(int(row.get("id") or 0)))


def get_related_titles(movie_id: int, limit: int = DEFAULT_RELATED_LIMIT) -> Optional[dict[str, Any]]:
    """Return franchise-aware related titles for `movie_id`, or None if `movie_id` doesn't exist."""
    limit = max(1, min(MAX_RELATED_LIMIT, int(limit or DEFAULT_RELATED_LIMIT)))
    cache_key = (int(movie_id), limit)
    now_mono = time.monotonic()

    with _related_cache_lock:
        cached = _related_cache.get(cache_key)
        if cached and (now_mono - cached[0]) < RELATED_CACHE_TTL:
            return cached[1]

    rc = _rc()
    with rc.get_db_connection() as conn:
        conn.row_factory = sqlite3.Row
        seed_row = conn.execute("SELECT * FROM movies WHERE id = ? LIMIT 1", (int(movie_id),)).fetchone()
        if seed_row is None:
            return None
        seed = dict(seed_row)
        seed_norm = rc._normalized_title(seed.get("title"))
        seed_sig = parse_franchise_signature(seed.get("title"))
        seed_is_series = 1 if seed.get("is_series") else 0

        # Optional cached TMDB collection id
        seed_tmdb = int(seed["tmdb_id"]) if seed.get("tmdb_id") else 0
        seed_collection_id = _fetch_tmdb_collection_id(seed_tmdb, bool(seed_is_series)) if seed_tmdb else None

        # Tier 1 & Tier 2: Gather candidate rows sharing the franchise base title prefix
        franchise_dedup: dict[tuple[str, str, int], tuple[str, FranchiseSignature, int, dict[str, Any]]] = {}
        if seed_sig.is_valid_base:
            first_token = seed_sig.base_key.split()[0]
            if len(first_token) >= 3:
                prefix_rows = conn.execute(
                    f"""
                    SELECT * FROM movies
                    WHERE id != ?
                      AND COALESCE(is_series, 0) = ?
                      AND title IS NOT NULL AND title != ''
                      AND lower(title) LIKE ?
                      AND ({rc.ADULT_EXCLUSION_SQL})
                    LIMIT 120
                    """,
                    (int(movie_id), seed_is_series, f"%{first_token}%"),
                ).fetchall()
                for pr in prefix_rows:
                    cand = dict(pr)
                    if cand.get("source") == "movies7" and rc.is_movie_available_on_primary_sources(
                        cand.get("title"), cand.get("year")
                    ):
                        continue
                    c_sig = parse_franchise_signature(cand.get("title"))
                    same_coll = False
                    if seed_collection_id and cand.get("tmdb_id"):
                        c_coll = _fetch_tmdb_collection_id(int(cand["tmdb_id"]), bool(seed_is_series))
                        same_coll = c_coll is not None and c_coll == seed_collection_id

                    relation = classify_franchise_relation(
                        seed,
                        cand,
                        seed_sig=seed_sig,
                        cand_sig=c_sig,
                        same_tmdb_collection=same_coll,
                    )
                    if not relation:
                        continue

                    nt = rc._normalized_title(cand.get("title"))
                    key = (nt, str(cand.get("year") or "").strip(), seed_is_series)
                    prio = rc._source_priority(cand.get("source"))
                    existing = franchise_dedup.get(key)
                    if existing is None:
                        franchise_dedup[key] = (relation, c_sig, prio, cand)
                    else:
                        prev_rel, _, prev_prio, _ = existing
                        if (relation == "direct_sequel" and prev_rel != "direct_sequel") or (
                            relation == prev_rel and prio < prev_prio
                        ):
                            franchise_dedup[key] = (relation, c_sig, prio, cand)

        ordered_franchise = sorted(franchise_dedup.values(), key=_franchise_sort_key)

        # Tier 2B: Same cinematic universe (e.g. Avengers -> other Marvel/MCU titles)
        # placed after direct franchise entries and before generic content-affinity rows.
        seed_universe = _detect_universe(seed.get("title"))
        universe_items: list[dict[str, Any]] = []
        seen_franchise_norms: set[str] = {seed_norm} if seed_norm else set()
        for _, _, _, frow in ordered_franchise:
            fnt = rc._normalized_title(frow.get("title"))
            if fnt:
                seen_franchise_norms.add(fnt)

        if seed_universe and len(ordered_franchise) < limit:
            terms = _UNIVERSE_SQL_TERMS.get(seed_universe, ())
            if terms:
                u_clauses = " OR ".join("LOWER(title) LIKE ?" for _ in terms)
                u_params = [f"%{t}%" for t in terms]
                u_rows = conn.execute(
                    f"""
                    SELECT * FROM movies
                    WHERE id != ?
                      AND COALESCE(is_series, 0) = ?
                      AND title IS NOT NULL AND title != ''
                      AND (COALESCE(poster, poster_url, '') != '' AND COALESCE(poster, '') NOT LIKE '%logo.png%')
                      AND ({rc.ADULT_EXCLUSION_SQL})
                      AND ({u_clauses})
                    LIMIT 160
                    """,
                    [int(movie_id), seed_is_series, *u_params],
                ).fetchall()
                u_dedup: dict[str, tuple[int, int, dict[str, Any]]] = {}
                for ur in u_rows:
                    ud = dict(ur)
                    if ud.get("source") == "movies7" and rc.is_movie_available_on_primary_sources(
                        ud.get("title"), ud.get("year")
                    ):
                        continue
                    if _detect_universe(ud.get("title")) != seed_universe:
                        continue
                    unt = rc._normalized_title(ud.get("title"))
                    if not unt or unt in seen_franchise_norms:
                        continue
                    prio = rc._source_priority(ud.get("source"))
                    yr = _parse_year(ud)
                    existing = u_dedup.get(unt)
                    if existing is None or prio < existing[0] or (prio == existing[0] and yr > existing[1]):
                        u_dedup[unt] = (prio, yr, ud)
                ordered_u = sorted(
                    u_dedup.values(),
                    key=lambda e: (e[0], -(e[1] or 0), -(int(e[2].get("id") or 0))),
                )
                need = max(0, limit - len(ordered_franchise))
                universe_items = [rc._format_row(r) for _, _, r in ordered_u[:need]]

        franchise_items = (
            [rc._format_row(row) for _, _, _, row in ordered_franchise[:limit]]
            + universe_items
        )[:limit]

        # Track exclusions so More Like This never duplicates seed or franchise_items
        excluded_ids: set[int] = {int(movie_id)}
        excluded_titles: set[str] = {seed_norm} if seed_norm else set()
        for item in franchise_items:
            if item.get("id"):
                excluded_ids.add(int(item["id"]))
            nt = rc._normalized_title(item.get("title"))
            if nt:
                excluded_titles.add(nt)

        remaining = max(0, limit - len(franchise_items))
        more_like_this: list[dict[str, Any]] = []

        # Tier 3: Existing content-affinity scoring seeded strictly with this title
        if remaining > 0:
            profile = _build_user_profile([seed], {int(movie_id): 1.0})
            affinity_clauses: list[str] = []
            affinity_args: list[Any] = []
            for g in profile["top_genres"]:
                affinity_clauses.append("genres LIKE ?")
                affinity_args.append(f"%{g}%")
            for a in profile["top_actors"]:
                affinity_clauses.append("actors LIKE ?")
                affinity_args.append(f"%{a}%")
            for d in profile["top_directors"]:
                affinity_clauses.append("director LIKE ?")
                affinity_args.append(f"%{d}%")

            if affinity_clauses:
                ex_list = list(excluded_ids)[:100]
                ex_sql = f"AND id NOT IN ({','.join('?' for _ in ex_list)})" if ex_list else ""
                candidate_rows = conn.execute(
                    f"""
                    SELECT * FROM movies
                    WHERE title IS NOT NULL AND title != ''
                      AND (COALESCE(poster, poster_url, '') != '' AND COALESCE(poster, '') NOT LIKE '%logo.png%')
                      AND ({rc.ADULT_EXCLUSION_SQL})
                      AND ({' OR '.join(affinity_clauses)})
                      {ex_sql}
                    ORDER BY
                        COALESCE(rating, CAST(REPLACE(REPLACE(COALESCE(imdb, ''), 'IMDb: ', ''), '★ ', '') AS REAL), 0) DESC,
                        CAST(COALESCE(NULLIF(year, ''), '0') AS INT) DESC,
                        id DESC
                    LIMIT 250
                    """,
                    affinity_args + ex_list,
                ).fetchall()

                sim_dedup: dict[tuple[str, str, int], tuple[float, int, dict[str, Any]]] = {}
                for r in candidate_rows:
                    d = dict(r)
                    if d.get("source") == "movies7" and rc.is_movie_available_on_primary_sources(
                        d.get("title"), d.get("year")
                    ):
                        continue
                    nt = rc._normalized_title(d.get("title"))
                    if not nt or nt in excluded_titles:
                        continue
                    score = _score_recommendation(d, profile)
                    if score <= 0.0:
                        continue
                    key = (nt, str(d.get("year") or "").strip(), 1 if d.get("is_series") else 0)
                    prio = rc._source_priority(d.get("source"))
                    existing = sim_dedup.get(key)
                    if existing is None or score > existing[0] + 1.5 or (
                        abs(score - existing[0]) <= 1.5 and prio < existing[1]
                    ):
                        sim_dedup[key] = (score, prio, d)

                ordered_sim = sorted(
                    sim_dedup.values(),
                    key=lambda e: (-e[0], e[1], -(int(e[2].get("id") or 0))),
                )
                for _, _, row in ordered_sim[:remaining]:
                    formatted = rc._format_row(row)
                    more_like_this.append(formatted)
                    if formatted.get("id"):
                        excluded_ids.add(int(formatted["id"]))
                    nt = rc._normalized_title(formatted.get("title"))
                    if nt:
                        excluded_titles.add(nt)

        # Tier 4: Evergreen fallback if still fewer than `limit` items
        remaining = max(0, limit - len(franchise_items) - len(more_like_this))
        if remaining > 0:
            ev = get_evergreen_titles(
                limit=remaining,
                exclude_ids=list(excluded_ids),
                exclude_titles=excluded_titles,
            )
            more_like_this.extend(ev["items"][:remaining])

    items = (franchise_items + more_like_this)[:limit]
    if franchise_items and more_like_this:
        mode = "franchise_and_similar"
    elif franchise_items:
        mode = "franchise_only"
    elif more_like_this:
        mode = "content_affinity"
    else:
        mode = "empty"

    result = {
        "movie_id": int(movie_id),
        "items": items,
        "franchise_items": franchise_items,
        "more_like_this": more_like_this,
        "total": len(items),
        "mode": mode,
    }

    with _related_cache_lock:
        if len(_related_cache) >= RELATED_CACHE_MAX:
            oldest = min(_related_cache, key=lambda k: _related_cache[k][0])
            _related_cache.pop(oldest, None)
        _related_cache[cache_key] = (now_mono, result)

    return result
