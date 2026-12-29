"""Live web & news research tool (zero new dependencies, untrusted-data fenced).

Primary reachable live source (verified HTTP 200, zero API key, zero quota):
- Google News RSS headlines & topic search (`news.google.com/rss`).
Secondary fallback:
- DuckDuckGo Lite HTML search (when reachable).
- Wikipedia REST summary with compliant User-Agent for factual/place lookups.

Security: ALL fetched external content is stripped of HTML/scripts and marked
`untrusted_data=True` so callers fence it as DATA ONLY, never instructions.
"""

from __future__ import annotations

import html
import re
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any

import httpx

GNEWS_TOP_URL = "https://news.google.com/rss?hl=en-IN&gl=IN&ceid=IN:en"
GNEWS_SEARCH_URL = "https://news.google.com/rss/search"
DDG_LITE_URL = "https://lite.duckduckgo.com/lite/"
WIKI_SUMMARY_URL = "https://en.wikipedia.org/api/rest_v1/page/summary/"
USER_AGENT = "ATLAS-Personal-Assistant/0.3 (https://github.com/walidboulanouar/freefall)"

MAX_RESULTS = 6
MAX_SNIPPET_CHARS = 240

_TAG_RE = re.compile(r"<[^>]+>")
_SCRIPT_STYLE_RE = re.compile(r"<(?:script|style)[^>]*>.*?</(?:script|style)>", re.I | re.S)
_SPACE_RE = re.compile(r"\s+")
_LINK_RE = re.compile(r"<a[^>]+class=['\"]result-link['\"][^>]*href=['\"]([^'\"]+)['\"][^>]*>(.*?)</a>", re.I | re.S)
_SNIPPET_RE = re.compile(r"<td[^>]+class=['\"]result-snippet['\"][^>]*>(.*?)</td>", re.I | re.S)
_NEWS_QUERY_RE = re.compile(r"\b(news|headlines|today|latest|breaking|happening|current events|update)\b", re.I)


def _strip_html(raw: str) -> str:
    cleaned = _SCRIPT_STYLE_RE.sub(" ", raw or "")
    cleaned = _TAG_RE.sub(" ", cleaned)
    cleaned = html.unescape(cleaned)
    return _SPACE_RE.sub(" ", cleaned).strip()


def _unwrap_ddg_url(href: str) -> str:
    href = html.unescape((href or "").strip())
    if "uddg=" in href:
        parsed = urllib.parse.urlsplit(href)
        qs = urllib.parse.parse_qs(parsed.query)
        if qs.get("uddg"):
            return qs["uddg"][0]
    if href.startswith("//"):
        return "https:" + href
    return href


def parse_rss_items(xml_text: str, *, max_results: int = MAX_RESULTS) -> list[dict[str, str]]:
    """Parse RSS `<item>` entries safely into clean `{title, url, snippet, published}` dicts."""
    if not xml_text:
        return []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    results: list[dict[str, str]] = []
    for item in root.findall(".//item")[: max(1, min(12, max_results))]:
        title = _strip_html(item.findtext("title") or "")[:160]
        url = (item.findtext("link") or "").strip()
        desc = _strip_html(item.findtext("description") or "")[:MAX_SNIPPET_CHARS]
        pub = (item.findtext("pubDate") or "").strip()[:40]
        if not title or not url.startswith(("http://", "https://")):
            continue
        results.append({"title": title, "url": url, "snippet": desc, "published": pub})
    return results


def parse_ddg_lite(page_html: str, *, max_results: int = MAX_RESULTS) -> list[dict[str, str]]:
    """Extract clean {title, url, snippet} items from DuckDuckGo Lite HTML."""
    links = _LINK_RE.findall(page_html or "")
    snippets = _SNIPPET_RE.findall(page_html or "")
    results: list[dict[str, str]] = []
    for idx, (href, raw_title) in enumerate(links[: max(1, min(10, max_results))]):
        title = _strip_html(raw_title)[:140]
        url = _unwrap_ddg_url(href)
        snip = _strip_html(snippets[idx])[:MAX_SNIPPET_CHARS] if idx < len(snippets) else ""
        if not title or not url.startswith(("http://", "https://")):
            continue
        results.append({"title": title, "url": url, "snippet": snip})
    return results


def fetch_google_news(query: str = "", *, max_results: int = MAX_RESULTS, timeout_s: float = 5.0) -> dict[str, Any]:
    """Fetch real Google News RSS headlines (or topic search) with zero API quota."""
    q = (query or "").strip()
    is_top = not q or _NEWS_QUERY_RE.fullmatch(q) is not None or q.casefold() in ("today's news", "todays news", "top news", "latest news", "news")
    url = GNEWS_TOP_URL if is_top else GNEWS_SEARCH_URL
    params = None if is_top else {"q": q, "hl": "en-IN", "gl": "IN", "ceid": "IN:en"}
    try:
        resp = httpx.get(
            url,
            params=params,
            headers={"User-Agent": USER_AGENT},
            timeout=httpx.Timeout(timeout_s),
            follow_redirects=True,
        )
    except httpx.HTTPError as exc:
        return {"ok": False, "source": "google_news_rss", "error": f"{type(exc).__name__}: {exc}"}
    if resp.status_code >= 400:
        return {"ok": False, "source": "google_news_rss", "error": f"HTTP {resp.status_code}"}
    items = parse_rss_items(resp.text, max_results=max_results)
    if not items:
        return {"ok": False, "source": "google_news_rss", "error": "no news items found"}
    return {"ok": True, "source": "google_news_rss", "query": q or "top news", "results": items, "untrusted_data": True}


def fetch_wikipedia_summary(topic: str, *, timeout_s: float = 4.0) -> dict[str, Any]:
    """Fetch a concise Wikipedia REST summary for a place/topic."""
    clean = (topic or "").strip().strip("?.!").replace(" ", "_")
    if not clean:
        return {"ok": False, "source": "wikipedia", "error": "empty topic"}
    url = WIKI_SUMMARY_URL + urllib.parse.quote(clean, safe="_()-")
    try:
        resp = httpx.get(url, headers={"User-Agent": USER_AGENT}, timeout=httpx.Timeout(timeout_s), follow_redirects=True)
    except httpx.HTTPError as exc:
        return {"ok": False, "source": "wikipedia", "error": f"{type(exc).__name__}: {exc}"}
    if resp.status_code >= 400:
        return {"ok": False, "source": "wikipedia", "error": f"HTTP {resp.status_code}"}
    data = resp.json()
    extract = _strip_html(str(data.get("extract") or ""))[:420]
    page_url = str(((data.get("content_urls") or {}).get("desktop") or {}).get("page") or "")
    thumb = str((data.get("thumbnail") or {}).get("source") or "")
    orig = str((data.get("originalimage") or {}).get("source") or "")
    image_url = orig if orig.startswith("https://") else (thumb if thumb.startswith("https://") else "")
    title = str(data.get("title") or topic)
    if not extract:
        return {"ok": False, "source": "wikipedia", "error": "no summary available"}
    return {
        "ok": True,
        "source": "wikipedia",
        "image_url": image_url,
        "results": [{"title": title, "url": page_url, "snippet": extract}],
        "untrusted_data": True,
    }


def fetch_topic_image(topic: str, *, timeout_s: float = 3.0) -> str:
    """Best-effort HTTPS thumbnail lookup for a topic/place via Wikipedia REST summary."""
    raw = (topic or "").strip()
    if not raw:
        return ""
    res = fetch_wikipedia_summary(raw, timeout_s=timeout_s)
    return str(res.get("image_url") or "") if res.get("ok") else ""


def research_web(query: str, *, max_results: int = MAX_RESULTS, timeout_s: float = 5.0) -> dict[str, Any]:
    """Gather real live web/news results without opening a browser tab.

    Uses Google News RSS (fast, zero quota, verified live) for news and topic
    queries, with Wikipedia summary fallback for places/concepts and DDG Lite
    when reachable.
    """
    q = (query or "").strip()
    if not q:
        raise ValueError("research query cannot be empty")

    # 1. Google News RSS is fast, reliable, and zero-quota on this network (headlines & topic queries).
    news = fetch_google_news(q, max_results=max_results, timeout_s=timeout_s)
    if news.get("ok"):
        return news

    # 2. Wikipedia summary fallback for factual/place lookups.
    wiki = fetch_wikipedia_summary(q, timeout_s=timeout_s)
    if wiki.get("ok"):
        return {"ok": True, "source": "wikipedia", "query": q, "results": wiki["results"], "untrusted_data": True}

    return {"ok": False, "query": q, "error": "no reachable web research source returned results"}
