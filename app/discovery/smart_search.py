"""OTT-style smart search with punctuation normalization, multi-word token matching,
and conservative Damerau-Levenshtein fuzzy typo tolerance for SQLite (~17k titles).

Zero schema migration required; uses a compact in-memory index refreshed lazily
when the catalogue count or max(updated_at) changes.
"""
from __future__ import annotations

import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Any, Optional

DEFAULT_SEARCH_LIMIT = 10
MAX_SEARCH_LIMIT = 50
INDEX_TTL_SECONDS = 120.0

_PUNCT_RE = re.compile(r"[^a-z0-9\s]+")
_WS_RE = re.compile(r"\s+")
_YEAR_TAIL_RE = re.compile(r"\s*[\[(]?\b(?:19|20)\d{2}\b[\])]?")
_TAG_TAIL_RE = re.compile(
    r"\s*(?:\([^)]*(?:dubbed|audio|season|series|specials|netflix|hotstar|prime|zee5|sony|hindi|english|tamil|telugu|punjabi|480p|720p|1080p|2160p|4k|web-?dl|bluray|cam|hdtc)[^)]*\)"
    r"|\[[^\]]*(?:dubbed|audio|hindi|english|tamil|telugu|punjabi|480p|720p|1080p|2160p|4k|web-?dl|bluray|esub)[^\]]*\])",
    re.I,
)
_INLINE_TAG_RE = re.compile(
    r"\.{2,}\s*(?:season|s)\s*\d+.*"
    r"|\b(?:season\s*\d+(?:\s*[-–]\s*\d+)?|s\d{1,2}\s*e\d{1,3}(?:\s*[-–]\s*e?\d{1,3})?|episode\s*\d+(?:\s*[-–]\s*\d+)?|ep\.?\s*\d+)\b"
    r"|\b(?:hindi\s+dubbed|dual\s+audio|english\s+dubbed|multi\s+audio|full\s+movie|web-?dl|webrip|bluray|bdrip|hdrip|hq-?hdtc|hdtc|hdcam|camrip|480p|720p|1080p|2160p|4k)\b",
    re.I,
)
_TOKEN_STOPWORDS = frozenset({"and", "the", "of", "in", "a", "an"})


def normalize_search_text(text: Optional[str]) -> str:
    s = (text or "").lower()
    s = s.replace("&", " ")
    s = _PUNCT_RE.sub(" ", s)
    return _WS_RE.sub(" ", s).strip()


def clean_display_title(raw_title: Optional[str]) -> str:
    text = _WS_RE.sub(" ", str(raw_title or "")).strip()
    if not text:
        return ""
    cleaned = _TAG_TAIL_RE.sub("", text)
    cleaned = _YEAR_TAIL_RE.sub("", cleaned)
    cleaned = _INLINE_TAG_RE.sub("", cleaned)
    cleaned = _WS_RE.sub(" ", cleaned).strip(" -–:|")
    return cleaned or text


def tokenize(text: Optional[str], *, drop_stopwords: bool = False) -> list[str]:
    norm = normalize_search_text(text)
    if not norm:
        return []
    tokens = norm.split()
    if drop_stopwords:
        filtered = [t for t in tokens if t not in _TOKEN_STOPWORDS]
        return filtered or tokens
    return tokens


def damerau_levenshtein(a: str, b: str, max_dist: int = 2) -> int:
    """Optimal string alignment (Damerau-Levenshtein) with early abort past max_dist."""
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if abs(la - lb) > max_dist:
        return max_dist + 1
    if la == 0:
        return lb
    if lb == 0:
        return la

    prev2 = list(range(lb + 1))
    prev = list(range(lb + 1))
    curr = [0] * (lb + 1)

    for i in range(1, la + 1):
        curr[0] = i
        row_min = curr[0]
        ca = a[i - 1]
        for j in range(1, lb + 1):
            cb = b[j - 1]
            cost = 0 if ca == cb else 1
            val = min(
                prev[j] + 1,      # deletion
                curr[j - 1] + 1,  # insertion
                prev[j - 1] + cost,  # substitution
            )
            if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                val = min(val, prev2[j - 2] + cost)  # transposition (e.g. Jhon <-> John)
            curr[j] = val
            if val < row_min:
                row_min = val
        if row_min > max_dist:
            return max_dist + 1
        prev2, prev, curr = prev, curr, prev2
    return prev[lb]


def max_typo_distance(token: str) -> int:
    n = len(token)
    if n <= 3:
        return 0
    if n <= 5:
        return 1
    return 2


def _best_token_match(
    q_tok: str,
    title_tokens: tuple[str, ...],
) -> tuple[bool, int, int, Optional[str]]:
    """Return (matched, is_fuzzy, distance, matched_token)."""
    if not title_tokens:
        return False, 0, 99, None

    # 1. Exact token match
    for tt in title_tokens:
        if tt == q_tok:
            return True, 0, 0, tt

    # 2. Prefix token match (only for >= 2 chars)
    if len(q_tok) >= 2:
        for tt in title_tokens:
            if tt.startswith(q_tok):
                return True, 0, 0, tt

    # 3. Conservative fuzzy match
    max_d = max_typo_distance(q_tok)
    if max_d <= 0:
        return False, 0, 99, None

    best_d = max_d + 1
    best_tok: Optional[str] = None
    for tt in title_tokens:
        if abs(len(tt) - len(q_tok)) > max_d:
            continue
        # Require matching first letter when token is short (len 4) to avoid noisy swaps,
        # except when it's a transposition of the first 2 letters (e.g. Jhon -> John).
        if len(q_tok) <= 4 and len(tt) >= 2 and q_tok[0] != tt[0]:
            if not (q_tok[0] == tt[1] and q_tok[1] == tt[0]):
                continue
        d = damerau_levenshtein(q_tok, tt, max_dist=max_d)
        if d < best_d:
            best_d = d
            best_tok = tt
            if d == 1:
                break

    if best_tok is not None and best_d <= max_d:
        return True, 1, best_d, best_tok
    return False, 0, 99, None


@dataclass(frozen=True)
class _IndexEntry:
    id: int
    raw_lower: str
    clean_title: str
    clean_norm: str
    tokens: tuple[str, ...]
    year_int: int
    is_series: int


class _SearchIndex:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: list[_IndexEntry] = []
        self._by_id: dict[int, _IndexEntry] = {}
        self._token_to_ids: dict[str, set[int]] = {}
        self._vocab_by_len: dict[int, list[str]] = {}
        self._stamp: tuple[int, int] = (-1, -1)
        self._built_at: float = 0.0

    def ensure_loaded(self, conn: sqlite3.Connection) -> None:
        now = time.monotonic()
        if self._entries and (now - self._built_at) < INDEX_TTL_SECONDS:
            return
        row = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(updated_at), 0) FROM movies"
        ).fetchone()
        stamp = (int(row[0] or 0), int(row[1] or 0))
        with self._lock:
            if self._entries and stamp == self._stamp:
                self._built_at = now
                return
            raw_rows = conn.execute(
                "SELECT id, title, year, is_series FROM movies WHERE title IS NOT NULL AND title != ''"
            ).fetchall()
            entries: list[_IndexEntry] = []
            by_id: dict[int, _IndexEntry] = {}
            token_to_ids: dict[str, set[int]] = {}
            vocab: set[str] = set()
            for r in raw_rows:
                mid = int(r[0])
                raw_t = str(r[1] or "")
                clean_t = clean_display_title(raw_t)
                clean_n = normalize_search_text(clean_t)
                toks = tuple(dict.fromkeys(clean_n.split()))
                try:
                    yr = int(str(r[2] or "").strip()[:4])
                except ValueError:
                    yr = 0
                ent = _IndexEntry(
                    id=mid,
                    raw_lower=raw_t.strip().lower(),
                    clean_title=clean_t,
                    clean_norm=clean_n,
                    tokens=toks,
                    year_int=yr,
                    is_series=1 if r[3] else 0,
                )
                entries.append(ent)
                by_id[mid] = ent
                for tok in toks:
                    vocab.add(tok)
                    bucket = token_to_ids.get(tok)
                    if bucket is None:
                        token_to_ids[tok] = {mid}
                    else:
                        bucket.add(mid)
            vocab_by_len: dict[int, list[str]] = {}
            for tok in vocab:
                vocab_by_len.setdefault(len(tok), []).append(tok)
            self._entries = entries
            self._by_id = by_id
            self._token_to_ids = token_to_ids
            self._vocab_by_len = vocab_by_len
            self._stamp = stamp
            self._built_at = now

    def invalidate(self) -> None:
        with self._lock:
            self._stamp = (-1, -1)
            self._built_at = 0.0

    def _expand_token_candidates(self, q_tok: str) -> set[int]:
        """Return movie IDs whose title contains q_tok (exact, prefix, or conservative fuzzy)."""
        hits: set[int] = set()
        # Exact
        exact_ids = self._token_to_ids.get(q_tok)
        if exact_ids:
            hits.update(exact_ids)
        # Prefix (only for >= 2 chars)
        if len(q_tok) >= 2:
            for length in range(len(q_tok), len(q_tok) + 12):
                for vt in self._vocab_by_len.get(length, ()):
                    if vt.startswith(q_tok):
                        ids = self._token_to_ids.get(vt)
                        if ids:
                            hits.update(ids)
        # Fuzzy
        max_d = max_typo_distance(q_tok)
        if max_d > 0:
            for length in range(max(2, len(q_tok) - max_d), len(q_tok) + max_d + 1):
                for vt in self._vocab_by_len.get(length, ()):
                    if vt == q_tok:
                        continue
                    if len(q_tok) <= 4 and len(vt) >= 2 and q_tok[0] != vt[0]:
                        if not (q_tok[0] == vt[1] and q_tok[1] == vt[0]):
                            continue
                    if damerau_levenshtein(q_tok, vt, max_dist=max_d) <= max_d:
                        ids = self._token_to_ids.get(vt)
                        if ids:
                            hits.update(ids)
        return hits

    def rank_matches(
        self,
        q_raw: str,
        *,
        candidate_cap: int = 200,
    ) -> tuple[list[tuple[int, int, int, int]], Optional[str], str]:
        """
        Return (ranked_ids, did_you_mean_suggestion, match_mode).
        Each ranked tuple is (tier, total_edit_dist, -year, -id).
        Tiers:
          0 = exact raw title
          1 = exact normalized clean title
          2 = prefix match
          3 = all-token exact/prefix match
          4 = conservative fuzzy token match
        """
        q_lower = (q_raw or "").strip().lower()
        q_norm = normalize_search_text(q_lower)
        if not q_norm:
            return [], None, "empty"

        q_tokens = tokenize(q_lower, drop_stopwords=True)
        if not q_tokens:
            return [], None, "empty"

        # Fast exact/prefix/all-token pass
        direct_scored: dict[int, tuple[int, int, int, int]] = {}
        exact_token_sets = [self._token_to_ids.get(qt, set()) for qt in q_tokens]
        if len(q_norm) >= 2:
            for ent in self._entries:
                if ent.raw_lower == q_lower:
                    direct_scored[ent.id] = (0, 0, -ent.year_int, -ent.id)
                elif ent.clean_norm == q_norm:
                    direct_scored[ent.id] = (1, 0, -ent.year_int, -ent.id)
                elif ent.clean_norm.startswith(q_norm) or ent.raw_lower.startswith(q_lower):
                    direct_scored[ent.id] = (2, 0, -ent.year_int, -ent.id)
                elif all(qt in ent.clean_norm for qt in q_tokens):
                    direct_scored[ent.id] = (3, 0, -ent.year_int, -ent.id)
        elif exact_token_sets:
            # 1-char query: exact token/prefix only, never fuzzy
            for ent in self._entries:
                if ent.clean_norm.startswith(q_norm):
                    direct_scored[ent.id] = (2, 0, -ent.year_int, -ent.id)

        ranked_direct = sorted(
            ((v[0], v[1], v[2], v[3], mid) for mid, v in direct_scored.items())
        )
        if ranked_direct:
            out = [(t, d, yr, nid) for (t, d, yr, nid, _) in ranked_direct[:candidate_cap]]
            best_tier = out[0][0]
            mode = "exact" if best_tier <= 1 else ("prefix" if best_tier == 2 else "token")
            return [(t, d, yr, -nid) for (t, d, yr, nid) in out], None, mode

        # Single-char query: never run fuzzy matching
        if len(q_norm) < 2:
            return [], None, "empty"

        # Tier 4: Conservative multi-word fuzzy matching
        # Intersect expanded candidate sets across every query token so unrelated
        # single-word matches don't flood results.
        token_sets = [self._expand_token_candidates(qt) for qt in q_tokens]
        if any(not s for s in token_sets):
            return [], None, "empty"

        candidate_ids = set.intersection(*token_sets)
        fuzzy_scored: list[tuple[int, int, int, int, int, _IndexEntry]] = []
        for mid in candidate_ids:
            ent = self._by_id.get(mid)
            if ent is None:
                continue
            total_dist = 0
            all_matched = True
            for qt in q_tokens:
                ok, _, dist, _ = _best_token_match(qt, ent.tokens)
                if not ok:
                    all_matched = False
                    break
                total_dist += dist
            if not all_matched:
                continue
            # Prefer titles whose token count is close to the query (avoids long noisy titles beating exact ones)
            extra_tokens = max(0, len(ent.tokens) - len(q_tokens))
            # Check whole-title similarity lightly via extra_tokens penalty
            fuzzy_scored.append((4, total_dist, extra_tokens, -ent.year_int, -ent.id, ent))

        if not fuzzy_scored:
            return [], None, "empty"

        fuzzy_scored.sort(key=lambda x: (x[0], x[1], x[2], x[3], x[4]))
        top_entries = fuzzy_scored[:candidate_cap]
        best_ent = top_entries[0][5]
        suggestion: Optional[str] = None
        if best_ent.clean_norm != q_norm and best_ent.clean_title:
            suggestion = best_ent.clean_title

        out_ids = [(t, d, yr, -nid) for (t, d, _, yr, nid, _) in top_entries]
        return out_ids, suggestion, "fuzzy"


_INDEX = _SearchIndex()


def invalidate_search_index() -> None:
    _INDEX.invalidate()


def search_catalog(
    conn: sqlite3.Connection,
    q: str,
    *,
    limit: int = DEFAULT_SEARCH_LIMIT,
    adult_exclusion_sql: str = "1=1",
    group_editions_fn=None,
) -> dict[str, Any]:
    """Execute OTT-style smart search returning items + optional Did-you-mean suggestion."""
    q_str = (q or "").strip()
    requested_limit = min(max(1, int(limit or DEFAULT_SEARCH_LIMIT)), MAX_SEARCH_LIMIT)
    if not q_str:
        return {"total": 0, "has_more": False, "suggestion": None, "match_mode": "empty", "items": []}

    _INDEX.ensure_loaded(conn)
    candidate_cap = min(800, max(128, requested_limit * 16))
    ranked, suggestion, match_mode = _INDEX.rank_matches(q_str, candidate_cap=candidate_cap)
    if not ranked:
        return {"total": 0, "has_more": False, "suggestion": None, "match_mode": "empty", "items": []}

    rank_pos = {mid: (tier, dist, pos) for pos, (tier, dist, _, mid) in enumerate(ranked)}
    ids = [mid for (_, _, _, mid) in ranked]
    ph = ",".join("?" for _ in ids)
    existing_cols = {
        str(r[1]) for r in conn.execute("PRAGMA table_info(movies)").fetchall()
    }
    base_cols = [
        "id", "title", "year", "poster", "quality", "imdb",
        "is_series", "source", "genres", "is_hindi_dubbed", "updated_at",
    ]
    opt_cols = ["url", "watch_url", "tmdb_id", "language", "language_code"]
    select_cols = ", ".join(base_cols + [c for c in opt_cols if c in existing_cols])
    rows = conn.execute(
        f"""
        SELECT {select_cols}
        FROM movies
        WHERE id IN ({ph}) AND ({adult_exclusion_sql})
        """,
        ids,
    ).fetchall()

    row_dicts = [dict(r) for r in rows]
    # Sort fetched rows into their smart-search rank order before edition grouping
    row_dicts.sort(key=lambda r: rank_pos.get(int(r["id"]), (99, 99, 9999)))

    if group_editions_fn is not None:
        from app.api.routes_catalog import _source_priority
        deduped = group_editions_fn(row_dicts)
        # Keep match relevance tier primary, then provider priority, then original rank order
        deduped.sort(
            key=lambda r: (
                rank_pos.get(int(r["id"]), (99, 99, 9999))[0],
                rank_pos.get(int(r["id"]), (99, 99, 9999))[1],
                _source_priority(r.get("source")),
                rank_pos.get(int(r["id"]), (99, 99, 9999))[2],
            )
        )
    else:
        deduped = row_dicts

    has_more = len(deduped) > requested_limit
    items = deduped[:requested_limit]
    return {
        "total": len(items),
        "has_more": has_more,
        "suggestion": suggestion,
        "match_mode": match_mode,
        "items": items,
    }
