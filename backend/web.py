"""
Web access for Jarvis.

This is the **only** part of Jarvis that talks to the internet. Everything
else stays on the LAN; web lookups happen on the Mac when you explicitly ask
for them ("search the web for …"). Disable the whole thing with
``JARVIS_WEB=0``.

Two pieces:

* :func:`search` — pluggable search providers.
    - ``searx``  — a SearxNG instance (JSON API), if ``JARVIS_SEARX_URL`` is set
    - ``ddg``    — DuckDuckGo's HTML endpoint. No API key, no account.
* :func:`answer` — turns results into a short spoken answer.

The 0.5 B model is *not* used as an oracle. It only summarises text we actually
retrieved, and if it's unavailable (or the machine is offline) we fall back to
a deterministic summary built straight from the result snippets. So a web
answer is always grounded in something real.

Nothing here raises: every entry point returns ``[]`` or a friendly string on
failure, because a sleeping Mac / dead WiFi should never crash a task.
"""

from __future__ import annotations

import html
import json
import logging
import os
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Dict, List, Optional

log = logging.getLogger("jarvis.web")

WEB_ENABLED = os.environ.get("JARVIS_WEB", "1") == "1"
SEARX_URL = os.environ.get("JARVIS_SEARX_URL", "").rstrip("/")
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
SEARCH_TIMEOUT = float(os.environ.get("JARVIS_WEB_TIMEOUT", "10"))
MAX_RESULTS = int(os.environ.get("JARVIS_WEB_RESULTS", "6"))


@dataclass
class Result:
    title: str
    url: str
    snippet: str = ""

    def as_dict(self) -> dict:
        return {"title": self.title, "url": self.url, "snippet": self.snippet}


# ---------------------------------------------------------------------------
# DuckDuckGo HTML parsing (pure functions — unit tested against fixtures)
# ---------------------------------------------------------------------------


class _DDGParser(HTMLParser):
    """
    Tolerant parser for DuckDuckGo's HTML endpoint.

    Handles both flavours of markup DuckDuckGo serves:
        html.duckduckgo.com : <a class="result__a"> + <a class="result__snippet">
        lite.duckduckgo.com : <a class="result-link"> + <td class="result-snippet">
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.titles: List[tuple] = []  # (text, href)
        self.snippets: List[str] = []
        self._mode: Optional[str] = None
        self._buf: List[str] = []
        self._href = ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = (a.get("class") or "").lower()
        if tag == "a" and ("result__a" in cls or "result-link" in cls):
            self._mode, self._buf, self._href = "title", [], a.get("href") or ""
        elif "result__snippet" in cls or "result-snippet" in cls:
            self._mode, self._buf = "snippet", []

    def handle_data(self, data):
        if self._mode:
            self._buf.append(data)

    def handle_endtag(self, tag):
        if self._mode == "title" and tag == "a":
            text = " ".join("".join(self._buf).split())
            if text:
                self.titles.append((text, self._href))
            self._mode = None
        elif self._mode == "snippet" and tag in ("a", "td"):
            text = " ".join("".join(self._buf).split())
            if text:
                self.snippets.append(text)
            self._mode = None


def _unwrap_redirect(href: str) -> str:
    """DDG wraps links as //duckduckgo.com/l/?uddg=<encoded url>."""
    if not href:
        return ""
    if href.startswith("//"):
        href = "https:" + href
    if "duckduckgo.com/l/" in href or href.startswith("/l/"):
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
        for key in ("uddg", "u"):
            if key in qs and qs[key]:
                return urllib.parse.unquote(qs[key][0])
    return href


def parse_ddg_html(page: str, limit: int = MAX_RESULTS) -> List[Result]:
    """Extract results from DuckDuckGo HTML. Pure; never raises."""
    parser = _DDGParser()
    try:
        parser.feed(page or "")
    except Exception:  # malformed HTML
        return []

    results: List[Result] = []
    for i, (title, href) in enumerate(parser.titles[:limit]):
        url = _unwrap_redirect(href)
        snippet = parser.snippets[i] if i < len(parser.snippets) else ""
        if url:
            results.append(Result(title=html.unescape(title), url=url, snippet=snippet))
    return results


# ---------------------------------------------------------------------------
# Providers
# ---------------------------------------------------------------------------


def _http_get(url: str, timeout: float = SEARCH_TIMEOUT) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept-Language": "en-US,en;q=0.9",
            "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        charset = resp.headers.get_content_charset() or "utf-8"
        return resp.read(2_000_000).decode(charset, errors="replace")


def _search_ddg(query: str, limit: int) -> List[Result]:
    url = "https://html.duckduckgo.com/html/?q=" + urllib.parse.quote_plus(query)
    return parse_ddg_html(_http_get(url), limit=limit)


def _search_searx(query: str, limit: int) -> List[Result]:
    url = f"{SEARX_URL}/search?format=json&q=" + urllib.parse.quote_plus(query)
    data = json.loads(_http_get(url))
    out = []
    for item in data.get("results", [])[:limit]:
        url_ = item.get("url", "")
        if url_:
            out.append(
                Result(
                    title=(item.get("title") or "").strip(),
                    url=url_,
                    snippet=(item.get("content") or "").strip(),
                )
            )
    return out


def search(query: str, limit: int = MAX_RESULTS) -> List[Result]:
    """
    Search the web. Returns [] (never raises) if disabled or offline.

    Provider order: SearxNG (if configured) -> DuckDuckGo.
    """
    query = (query or "").strip()
    if not query or not WEB_ENABLED:
        if not WEB_ENABLED:
            log.info("web disabled (JARVIS_WEB=0) — skipping search")
        return []

    providers = []
    if SEARX_URL:
        providers.append(("searx", _search_searx))
    providers.append(("duckduckgo", _search_ddg))

    for name, fn in providers:
        try:
            results = fn(query, limit)
            if results:
                log.info("web: %s returned %d results for %r", name, len(results), query)
                return results
            log.info("web: %s returned no results for %r", name, query)
        except Exception as exc:
            log.warning("web: %s search failed (%s)", name, exc)
    return []


# ---------------------------------------------------------------------------
# Page fetching (used when a snippet isn't enough)
# ---------------------------------------------------------------------------


class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "head", "nav", "footer", "form"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip_depth += 1
        elif tag in ("p", "div", "br", "li", "h1", "h2", "h3", "tr"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip_depth:
            self._skip_depth -= 1

    def handle_data(self, data):
        if not self._skip_depth:
            self.parts.append(data)


def html_to_text(page: str) -> str:
    parser = _TextExtractor()
    try:
        parser.feed(page or "")
    except Exception:
        return ""
    text = "".join(parser.parts)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    return text.strip()


def fetch_text(url: str, max_chars: int = 4000) -> str:
    """Download a page and return readable text ('' on any failure)."""
    if not WEB_ENABLED or not url:
        return ""
    try:
        return html_to_text(_http_get(url))[:max_chars]
    except Exception as exc:
        log.warning("web: fetch failed for %s (%s)", url, exc)
        return ""


# ---------------------------------------------------------------------------
# Turning results into something Jarvis can say
# ---------------------------------------------------------------------------


def _snippet_block(results: List[Result], limit: int = 5, width: int = 350) -> str:
    lines = []
    for i, r in enumerate(results[:limit], 1):
        snippet = (r.snippet or "")[:width]
        lines.append(f"[{i}] {r.title}\n{snippet}")
    return "\n\n".join(lines)


def _deterministic_report(question: str, results: List[Result]) -> str:
    """No-LLM summary: the top results, read out plainly."""
    if not results:
        return ""
    first = results[0]
    head = first.snippet or first.title
    report = head.strip()
    if len(results) > 1 and results[1].snippet:
        report += " " + results[1].snippet.strip()
    # Keep it speakable.
    if len(report) > 700:
        report = report[:700].rsplit(" ", 1)[0] + "…"
    return report


def answer(question: str, results: List[Result], ollama=None) -> Dict[str, object]:
    """
    Summarise search *results* into an answer for *question*.

    Returns ``{"text": str, "grounded": bool, "source": "ollama"|"snippets"}``.
    The LLM only ever sees retrieved snippets — it never answers from memory.
    """
    if not results:
        return {"text": "", "grounded": False, "source": "none"}

    if ollama is not None:
        prompt = (
            "Using ONLY the search results below, answer the user's question in "
            "2-3 short sentences. Be concrete and name things. If the results do "
            "not answer it, say so plainly.\n\n"
            f"Question: {question}\n\n"
            f"Search results:\n{_snippet_block(results)}\n\n"
            "Answer:"
        )
        try:
            text = ollama.generate(prompt)
            text = re.sub(r"^\s*answer\s*:\s*", "", text or "", flags=re.IGNORECASE).strip()
            if text:
                return {"text": text, "grounded": True, "source": "ollama"}
        except Exception as exc:
            log.warning("web: summarise failed (%s) — using snippet report", exc)

    fallback = _deterministic_report(question, results)
    return {"text": fallback, "grounded": bool(fallback), "source": "snippets"}


def status() -> str:
    if not WEB_ENABLED:
        return "off (JARVIS_WEB=0)"
    provider = "searx" if SEARX_URL else "duckduckgo"
    return f"ready ({provider})"
