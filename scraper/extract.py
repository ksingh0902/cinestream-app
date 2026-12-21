"""HTML -> dicts. Stores ABSOLUTE embed URLs so host changes are free (R3)."""
from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from app.catalogue.quality import extract_print_quality
from config import SITE_MIRRORS

# captures host + code of any embed player, whatever domain it lives on
EMBED_RE = re.compile(r'https?://([^/"\'\s]+)/embed-([a-z0-9]+)\.html', re.I)
M3U8_RE  = re.compile(r'sources\s*:\s*\[\s*\{\s*file\s*:\s*"([^"]+\.m3u8[^"]*)"')
DUR_RE   = re.compile(r'duration\s*:\s*"([\d.]+)"')
POSTER_RE= re.compile(r'image\s*:\s*"([^"]+)"')


EROTIC_REGEX = re.compile(
    r"\b("
    # Explicit Hot Series / erotic channels and app originals
    r"ullu(?:[\s_-]*originals?)?|alt\s*balaji|altbalaji|kooku|primeshots|prime\s+shots|primeplay|prime\s+play|"
    r"woow(?:[\s_-]*originals?)?|nuefliks|moodx|besharams\b|besharam\s+(?:originals?|app)|"
    r"feneo(?:movies)?|gemplex|boom\s*movies|ek\s+night\s+show|"
    r"hootzy|bamboo\s*flix|eight\s*shots|banana\s*prime|chikoo\s*flix|cinemadosti|cliff\s*movies|"
    r"flixsks\s*movies|balloons\s+(?:originals?|app)|piliflix|i-entertainment|i\s+entertainment|hothit(?:films)?|glamheart|"
    r"fliz(?:movies)?|hunters?\s+(?:originals?|app)|gupchup|gup\s*chup|primeflix|hot\s*masti|masti\s*prime|lootlo\s+(?:originals?|app)|"
    r"big\s*movie\s*zoo|11up(?:movies)?|hot\s*prime|world\s*prime|"
    r"bigshots|big\s+shots|hotx|hotshots|hot\s+shots|cineprime|cine\s+prime|"
    r"rabbit(?:[\s_-]*movies?|[\s_-]*originals?)?|mirchiapp|9redmovies|showtym(?:[\s_-]*originals?)?|chillx(?:[\s_-]*originals?)?|raangoli(?:[\s_-]*originals?)?|kangan(?:[\s_-]*originals?)?|bull(?:[\s_-]*originals?)?|ratri(?:[\s_-]*originals?)?|kaama|waah(?:[\s_-]*originals?)?|voovi|"
    r"redprime|red\s+prime|feelit|yessma|jalva|huntcinema|mastiplay|bulbulplay|kaddu|"
    r"desiprime|atrangii|jugnutv|tempt(?:\s+originals?|\s+app)?|honeymoon\s+couples|"
    r"hulchul(?:\s+originals?|\s+app|\s+exclusive)|huilchul|look\s*entertainment|lok\s*entertainment|"
    r"hot\s+series|hot\s+web\s*series|softcore|adult\s+series|adult\s+web\s*series|"
    r"erotic\s+movies?|erotic\s+web\s*series|"
    r"hotx\s+originals?\s+uncut|\(uncut\)|\[uncut\]"
    r")\b",
    re.I
)


def is_erotic_content(item: dict) -> bool:
    """Strictly checks whether an item is erotic/softcore or from erotic channels

    (Ullu, PrimePlay, WOOW, Nuefliks, MoodX, Hotshots, Fliz, Hunters, Kooku, etc.).
    Mainstream 18+ titles (Action, Drama, Thriller like Game of Thrones, Person of Interest,
    House of the Dragon, The Boys, etc.) return False (allowed).
    """
    title = str(item.get("title") or "")
    url = str(item.get("url") or item.get("detail_url") or "")
    synopsis = str(item.get("synopsis") or "")
    genres = item.get("genres") or []
    if isinstance(genres, list):
        genres_str = " ".join(str(g) for g in genres)
    else:
        genres_str = str(genres)

    # Category and URL fast-checks
    url_l = url.lower()
    genres_l = genres_str.lower()
    if "/hot-series" in url_l or "/erotic" in url_l:
        return True
    if "erotic movies" in genres_l or "hot series" in genres_l:
        return True

    full_text = f"{title} {url} {genres_str} {synopsis}"
    return bool(EROTIC_REGEX.search(full_text))


# Strict minimum release date for future crawler ingestion (both movies and series).
# Default "2026-05-05" -> ONLY ingest new titles released strictly AFTER May 5, 2026
# (i.e. 2026-05-06 or newer). Existing older catalogue rows in the database are
# never deleted by this filter.
from datetime import date as _date, datetime as _datetime
import json as _json
import urllib.parse as _urlparse
import urllib.request as _urlreq

MIN_CRAWL_DATE_STR = os.getenv("MIN_CRAWL_DATE", "2026-05-05").strip()


def _parse_iso_date(raw: Any) -> Optional[_date]:
    if raw is None:
        return None
    if isinstance(raw, _datetime):
        return raw.date()
    if isinstance(raw, _date):
        return raw
    s = str(raw).strip()
    if not s:
        return None
    m = re.search(r"\b((?:19|20)\d{2})-(\d{1,2})-(\d{1,2})\b", s)
    if m:
        try:
            return _date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%d %B %Y", "%d %b %Y"):
        try:
            return _datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


MIN_CRAWL_DATE: _date = _parse_iso_date(MIN_CRAWL_DATE_STR) or _date(2026, 5, 5)
MIN_CRAWL_YEAR = int(os.getenv("MIN_CRAWL_YEAR", str(MIN_CRAWL_DATE.year)))
_TITLE_YEAR_RE = re.compile(r"[\[(]\s*((?:19|20)\d{2})\s*[\])]")
_CLEAN_RELEASE_SUFFIX_RE = re.compile(
    r"\b(hindi dubbed|dual audio|full movie|hdrip|web-dl|webrip|predvd|camrip|hdts|1080p|720p|480p|season\s*\d+|s0?\d+|episode\s*\d+)\b",
    re.I,
)
_TMDB_RELEASE_DATE_CACHE: Dict[tuple, Optional[_date]] = {}


def extract_release_year(item_or_year: Any, title: Optional[str] = None) -> Optional[int]:
    """Extract a 4-digit release year from a dict/item, year string/int, or title `(YYYY)`."""
    raw_year = None
    raw_title = title
    if isinstance(item_or_year, dict):
        raw_year = item_or_year.get("year")
        if raw_title is None:
            raw_title = item_or_year.get("title")
    else:
        raw_year = item_or_year

    if raw_year is not None:
        m = re.search(r"\b((?:19|20)\d{2})\b", str(raw_year))
        if m:
            return int(m.group(1))

    if raw_title:
        m = _TITLE_YEAR_RE.search(str(raw_title))
        if m:
            return int(m.group(1))

    return None


def extract_release_date(item_or_year: Any, release_date: Any = None) -> Optional[_date]:
    """Extract a full calendar release date from an explicit argument or item dict."""
    parsed = _parse_iso_date(release_date)
    if parsed is not None:
        return parsed
    if isinstance(item_or_year, dict):
        for key in ("release_date", "first_air_date", "air_date", "published_at"):
            parsed = _parse_iso_date(item_or_year.get(key))
            if parsed is not None:
                return parsed
    return _parse_iso_date(item_or_year) if not isinstance(item_or_year, dict) else None


def lookup_tmdb_release_date(
    title: Optional[str],
    year: Optional[int] = None,
    tmdb_id: Optional[str] = None,
    is_series: bool = False,
) -> Optional[_date]:
    """Lookup exact release date from TMDB (cached in-memory). Returns None if unavailable."""
    tid = str(tmdb_id or "").strip()
    clean_title = _CLEAN_RELEASE_SUFFIX_RE.sub("", re.sub(r"\(\d{4}\)", "", str(title or ""))).strip()
    cache_key = (tid, clean_title.lower(), year, bool(is_series))
    if cache_key in _TMDB_RELEASE_DATE_CACHE:
        return _TMDB_RELEASE_DATE_CACHE[cache_key]

    try:
        from app.adapters.embed_helper import TMDB_API_KEY
        api_key = os.getenv("TMDB_API_KEY") or TMDB_API_KEY
    except Exception:
        api_key = os.getenv("TMDB_API_KEY") or ""
    if not api_key:
        _TMDB_RELEASE_DATE_CACHE[cache_key] = None
        return None

    result: Optional[_date] = None
    try:
        if tid.isdigit():
            endpoint = "tv" if is_series else "movie"
            url = f"https://api.tmdb.org/3/{endpoint}/{tid}?api_key={api_key}"
            with _urlreq.urlopen(url, timeout=8) as resp:
                data = _json.loads(resp.read().decode("utf-8"))
            result = _parse_iso_date(data.get("first_air_date" if is_series else "release_date"))
        elif clean_title:
            endpoint = "tv" if is_series else "movie"
            params: Dict[str, str] = {"api_key": api_key, "query": clean_title}
            if year:
                params["first_air_date_year" if is_series else "year"] = str(year)
            q = _urlparse.urlencode(params)
            url = f"https://api.tmdb.org/3/search/{endpoint}?{q}"
            with _urlreq.urlopen(url, timeout=8) as resp:
                data = _json.loads(resp.read().decode("utf-8"))
            for cand in data.get("results", [])[:3]:
                rd = _parse_iso_date(cand.get("first_air_date" if is_series else "release_date"))
                if rd is not None and (year is None or rd.year == year):
                    result = rd
                    break
    except Exception:
        result = None

    _TMDB_RELEASE_DATE_CACHE[cache_key] = result
    return result


def is_allowed_crawl_release(
    item_or_year: Any,
    title: Optional[str] = None,
    *,
    release_date: Any = None,
    tmdb_id: Optional[str] = None,
    is_series: bool = False,
    min_date: Optional[_date] = None,
    lookup_tmdb: bool = True,
    allow_unknown_date: bool = False,
) -> bool:
    """
    Strict release-date gate for newly ingested titles across all sources.
    Returns True ONLY when the release date is strictly AFTER `min_date`
    (default `MIN_CRAWL_DATE` = 2026-05-05, i.e. 2026-05-06 or later).
    """
    cutoff = MIN_CRAWL_DATE if min_date is None else min_date
    yr = extract_release_year(item_or_year, title=title)
    if yr is not None:
        if yr < cutoff.year:
            return False
        if yr > cutoff.year:
            return True

    explicit_date = extract_release_date(item_or_year, release_date=release_date)
    if explicit_date is not None:
        return explicit_date > cutoff

    if lookup_tmdb:
        eff_title = title if title is not None else (item_or_year.get("title") if isinstance(item_or_year, dict) else None)
        eff_tid = tmdb_id if tmdb_id is not None else (item_or_year.get("tmdb_id") if isinstance(item_or_year, dict) else None)
        eff_series = is_series or (bool(item_or_year.get("is_series")) if isinstance(item_or_year, dict) else False)
        tmdb_date = lookup_tmdb_release_date(eff_title, year=yr, tmdb_id=eff_tid, is_series=eff_series)
        if tmdb_date is not None:
            return tmdb_date > cutoff

    return allow_unknown_date


def is_allowed_crawl_year(
    item_or_year: Any,
    title: Optional[str] = None,
    *,
    min_year: Optional[int] = None,
) -> bool:
    """
    Fast pre-filter for listing cards before full detail/TMDB resolution.
    Rejects any title with an explicit release date <= MIN_CRAWL_DATE or
    release year < MIN_CRAWL_YEAR (default 2026).
    """
    cutoff = MIN_CRAWL_YEAR if min_year is None else int(min_year)
    explicit_date = extract_release_date(item_or_year)
    if explicit_date is not None and min_year is None:
        return explicit_date > MIN_CRAWL_DATE
    yr = extract_release_year(item_or_year, title=title)
    if yr is None:
        return True
    return yr >= cutoff


def _t(n) -> str: return n.get_text(" ", strip=True) if n else ""


def parse_listing(html: str, base: str) -> List[Dict]:
    soup = BeautifulSoup(html, "lxml")
    out, seen = [], set()
    for node in soup.select("div.ml-item, a.ml-item, .ml-item, article.item, div.items .item"):
        a = node if node.name == "a" else node.find("a", href=True)
        if not a:
            continue
        url = urljoin(base, a["href"])
        if url in seen:
            continue
        seen.add(url)
        title = (_t(node.select_one(".mli-info h2, h3, h2, .entry-title"))
                 or a.get("title") or a.get_text(" ", strip=True))
        if not title:
            continue
        img = node.find("img")
        poster = urljoin(base, (img.get("data-original") or img.get("data-src")
                                or img.get("src") or "") if img else "")
        genres = [a_g.get_text(strip=True) for a_g in node.select("a[href*='/genre/']")]
        title_l = title.lower()
        genres_l = [genre.lower() for genre in genres]
        out.append({
            "title": title, "url": url, "poster": poster,
            "quality": _t(node.select_one(".mli-quality, .quality, .label")),
            "imdb": _t(node.select_one(".jt-imdb, .imdb")),
            "year": _t(node.select_one("a[href*='/release-year/']")),
            "genres": genres,
            "is_series": 1 if (
                "/series/" in url or "/episode/" in url or "web series" in genres_l or "tv shows" in genres_l
                or "season" in title_l or "episode" in title_l
                or bool(re.search(r"\bs\d+\b|\be\d+\b", title_l))
            ) else 0,
            "is_hindi_dubbed": 1 if (
                "hindi dubbed" in title_l or "dual audio" in title_l
                or any("dub" in genre or "dual" in genre for genre in genres_l)
            ) else 0,
        })
    return out


def parse_pagination(html: str, base: str) -> str | None:
    soup = BeautifulSoup(html, "lxml")
    nxt = soup.select_one("a.next, .next.page-numbers, a[rel='next']")
    if nxt and nxt.get("href"):
        return urljoin(base, nxt["href"])

    # YoMovies uses numeric links (`a.page.larger`) without a semantic Next link.
    current = 1
    current_node = soup.select_one(".wp-pagenavi .current, .pagination .current, span.current")
    if current_node:
        match = re.search(r"\d+", current_node.get_text(" ", strip=True))
        if match:
            current = int(match.group())
    numeric_links = []
    for anchor in soup.select("a.page.larger, .wp-pagenavi a.page, .pagination a"):
        text = anchor.get_text(" ", strip=True)
        href = anchor.get("href")
        if href and text.isdigit() and int(text) > current:
            numeric_links.append((int(text), urljoin(base, href)))
    return min(numeric_links, default=(0, None))[1]


def parse_detail(html: str, url: str) -> Dict:
    soup = BeautifulSoup(html, "lxml")
    title = (
        _t(soup.select_one(".mvic-desc h3, .mvic-desc h1, .mvic-desc h2, h1.entry-title, .entry-title"))
        or _t(soup.select_one(".breadcrumb li:last-child"))
        or _t(soup.select_one("h1"))
    )
    is_series = 1 if (
        "/series/" in url or "/episode/" in url or "season" in title.lower() or "episode" in title.lower()
    ) else 0

    ep_links = [urljoin(url, a["href"]) for a in soup.select("a[href*='/episode/']") if a.get("href")]
    if ep_links:
        is_series = 1

    info: Dict = {"url": url, "title": title,
                  "poster": "", "synopsis": _t(soup.select_one(".mvic-desc .desc p, .f-desc")),
                  "genres": [], "actors": [], "director": [], "country": [],
                  "year": None, "duration": None, "quality": None, "imdb": None,
                  "is_series": is_series, "episodes": ep_links,
                  "embeds": [], "downloads": []}

    og = soup.select_one("meta[property='og:image']")
    if og and og.get("content"):
        info["poster"] = og["content"]

    for p in soup.select(".mvic-info p, .mvici-left p, .mvici-right p"):
        lab = p.find("strong") or p.find("b")
        if not lab:
            continue
        key = lab.get_text(strip=True).rstrip(":").lower()
        links = [a.get_text(strip=True) for a in p.select("a")]
        val = p.get_text(" ", strip=True).split(":", 1)[-1].strip()
        if key.startswith("genre"):            info["genres"] = links or [val]
        elif key.startswith(("actor", "star")):info["actors"] = links or [val]
        elif key.startswith("director"):       info["director"] = links or [val]
        elif key.startswith("country"):        info["country"] = links or [val]
        elif key.startswith(("release","year")):info["year"] = links[0] if links else val
        elif key.startswith("duration"):       info["duration"] = val
        elif key.startswith("quality"):        info["quality"] = val
        elif key.startswith("imdb"):           info["imdb"] = val

    # R3: absolute embed URLs (Speedostream + Vidsrc / player iframes)
    seen = set()
    for m in EMBED_RE.finditer(html):
        host, code = m.group(1), m.group(2)
        if code in seen:
            continue
        seen.add(code)
        info["embeds"].append({"code": code, "host": host, "url": m.group(0), "type": "speedo"})

    for ifr in soup.select("#content-embed iframe, .movieplay iframe, #player2 iframe, iframe"):
        src = (ifr.get("src") or ifr.get("data-src") or "").strip()
        if not src or "youtube.com" in src or "youtu.be" in src:
            continue
        bad_domains = ["twitter.com", "x.com", "facebook.com", "instagram.com", "disqus.com", "histats.com", "doubleclick", "googletag"]
        if any(b in src.lower() for b in bad_domains):
            continue
        if src.startswith("//"):
            src = "https:" + src
        m_speedo = EMBED_RE.search(src)
        if m_speedo:
            code = m_speedo.group(2)
            if code not in seen:
                seen.add(code)
                info["embeds"].append({"code": code, "host": m_speedo.group(1), "url": src, "type": "speedo"})
            continue
        if src in seen:
            continue
        seen.add(src)
        host = src.split("/")[2] if "://" in src else "vidsrc"
        m_imdb = re.search(r'(?:imdb=|/)(tt\d+)', src)
        code = m_imdb.group(1) if m_imdb else "embed"
        info["embeds"].append({"code": code, "host": host, "url": src, "type": "embed"})

    # Fallback to IMDb ID if present in page text/meta
    m_page_imdb = re.search(r'tt\d{6,}', html)
    if m_page_imdb and not any(e.get("code", "").startswith("tt") for e in info["embeds"]):
        imdb_code = m_page_imdb.group(0)
        info["embeds"].append({
            "code": imdb_code,
            "host": "vidsrc.sh",
            "url": f"https://vidsrc.sh/embed/movie?imdb={imdb_code}",
            "type": "embed"
        })

    # Fallback to TMDB ID if present in embeds or page text
    m_tmdb = re.search(r'(?:tmdb=|/tv/|/movie/)(\d+)', html)
    if m_tmdb:
        info["tmdb_id"] = m_tmdb.group(1)

    for a in soup.select("#list-dl a.lnk-lnk"):
        info["downloads"].append({
            "url": a.get("href"),
            "server": _t(a.select_one(".serv_tit")) or None,
            "language": _t(a.select_one(".lang_tit")) or None,
        })

    # Extract optional YoMovies version/date evidence safely (never fragile if absent)
    mod_meta = soup.select_one("meta[property='article:modified_time'], meta[name='article:modified_time']")
    if mod_meta and mod_meta.get("content"):
        info["article_modified_time"] = str(mod_meta["content"]).strip()

    pub_meta = soup.select_one("meta[property='article:published_time'], meta[name='article:published_time']")
    if pub_meta and pub_meta.get("content"):
        info["article_published_time"] = str(pub_meta["content"]).strip()

    jsonld_modified: Optional[str] = None
    for script_tag in soup.select("script[type='application/ld+json']"):
        raw_ld = (script_tag.string or script_tag.get_text() or "").strip()
        if not raw_ld:
            continue
        try:
            parsed_ld = json.loads(raw_ld)
        except Exception:
            continue
        nodes = parsed_ld if isinstance(parsed_ld, list) else [parsed_ld]
        for node in nodes:
            if not isinstance(node, dict):
                continue
            graph = node.get("@graph")
            sub_nodes = graph if isinstance(graph, list) else [node]
            for sub in sub_nodes:
                if isinstance(sub, dict) and sub.get("dateModified"):
                    jsonld_modified = str(sub["dateModified"]).strip()
                    break
            if jsonld_modified:
                break
        if jsonld_modified:
            break
    if jsonld_modified:
        info["jsonld_date_modified"] = jsonld_modified

    # Extract genuine print-quality evidence from quality field, title, and page tags
    # (explicitly ignores language descriptors like 'HINDI' and never trusts download server 'HD')
    tag_texts = [_t(t) for t in soup.select("a[rel='tag'], .mvic-info .quality, .mli-quality")]
    detected_print_quality = extract_print_quality(
        info.get("quality"),
        info.get("title"),
        *tag_texts,
    )
    if detected_print_quality:
        info["print_quality"] = detected_print_quality

    return info


def parse_embed(html: str) -> Dict | None:
    """Signed master playlist + duration from an embed page."""
    m = M3U8_RE.search(html)
    if not m:
        return None
    d, p = DUR_RE.search(html), POSTER_RE.search(html)
    return {"hls": m.group(1).replace("\\/", "/"),
            "duration_s": float(d.group(1)) if d else None,
            "poster": p.group(1) if p else None}
