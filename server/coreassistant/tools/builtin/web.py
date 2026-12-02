"""Web tools: search without API keys and page text extraction.

Ported from CrewAI Hub ``services/web_search.py`` and ``_extract_text_from_url``:
- async httpx instead of requests;
- fixed: the donor rejected any query containing , ? ! « » + & (silently returned []);
- new: SSRF guard — fetching loopback/private/link-local addresses is refused, also
  after redirects (the server sits next to Home Assistant, Postgres, the LAN);
- results are untrusted content (taint, docs/ARCHITECTURE.md D.8.2).
"""

import asyncio
import base64
import html as _html
import ipaddress
import re
import socket
import xml.etree.ElementTree as ET
from urllib.parse import unquote, urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from coreassistant.documents import pdf_text
from coreassistant.tools.spec import FunctionTool, Risk, ToolContext, ToolResult, ToolSpec

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
_TIMEOUT = httpx.Timeout(10.0, connect=5.0)
_MAX_QUERY = 300
_MAX_PAGE_CHARS = 15_000
_MAX_REDIRECTS = 5
_MAX_DOWNLOAD = 3 * 1024 * 1024
_MAX_PDF_DOWNLOAD = 15 * 1024 * 1024

# Injected in tests.
transport: httpx.AsyncBaseTransport | None = None
# Own SearXNG instance (CA_SEARXNG_URL), e.g. http://127.0.0.1:8888 — set at start-up.
searxng_url: str | None = None


def _clean(text: str) -> str:
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", " ", text)
    text = _html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


_STOP_WORDS = {
    "что", "как", "для", "это", "или", "быть", "есть", "нет", "так", "вот",
    "где", "когда", "кого", "чего", "кому", "чему", "ещё", "еще", "тоже",
}


def _query_tokens(query: str) -> set[str]:
    return {t for t in re.findall(r"[а-яёa-z0-9]{5,}", query.lower())} - _STOP_WORDS


def _relevant(results: list[dict], query: str) -> list[dict]:
    """Drop clearly irrelevant results (Bing in challenge mode returns foreign cache)."""
    tokens = _query_tokens(query)
    if not tokens:
        return results
    return [r for r in results if any(t in (r.get("title") or "").lower() for t in tokens)]


def normalize_query(query: str) -> str | None:
    """Collapse whitespace, drop control characters; None if unusable."""
    q = re.sub(r"[\x00-\x1f\x7f]", " ", query or "")
    q = re.sub(r"\s+", " ", q).strip()
    if not q or len(q) > _MAX_QUERY:
        return None
    return q


def _uddg_url(href: str) -> str:
    m = re.search(r"[?&]uddg=([^&]+)", href or "")
    return unquote(m.group(1)) if m else href


def _bing_url(href: str) -> str:
    if not href or "ck/a" not in href:
        return href
    m = re.search(r"[?&]u=([^&]+)", href)
    if not m:
        return href
    enc = unquote(m.group(1))
    if enc.startswith("a1"):
        enc = enc[2:]
    try:
        enc += "=" * (-len(enc) % 4)
        decoded = base64.urlsafe_b64decode(enc).decode("utf-8", "replace")
        if decoded.startswith(("http://", "https://")):
            return decoded
    except Exception:
        pass
    return href


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=_TIMEOUT, transport=transport,
                             headers={"User-Agent": _USER_AGENT})


async def search_duckduckgo(query: str, limit: int) -> list[dict]:
    try:
        async with _client() as c:
            resp = await c.get("https://html.duckduckgo.com/html/", params={"q": query})
            resp.raise_for_status()
    except httpx.HTTPError:
        return []
    soup = BeautifulSoup(resp.text, "html.parser")
    out = []
    for result in soup.select(".result")[: limit * 2]:
        a = result.select_one(".result__a")
        if not a:
            continue
        url, title = _uddg_url(a.get("href", "")), _clean(a.get_text())
        snip = result.select_one(".result__snippet")
        if url and title:
            out.append({"title": title, "url": url, "engine": "duckduckgo",
                        "description": _clean(snip.get_text()) if snip else ""})
            if len(out) >= limit:
                break
    return out


async def search_bing(query: str, limit: int) -> list[dict]:
    try:
        async with _client() as c:
            resp = await c.get(
                "https://www.bing.com/search",
                params={"q": query, "count": max(limit, 10), "setlang": "ru", "cc": "RU"},
                headers={"Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8"},
            )
            resp.raise_for_status()
    except httpx.HTTPError:
        return []
    soup = BeautifulSoup(resp.text, "html.parser")
    out = []
    for li in soup.select("li.b_algo")[: limit * 2]:
        h2 = li.select_one("h2 a")
        if not h2:
            continue
        url, title = _bing_url(h2.get("href", "")), _clean(h2.get_text())
        if not url or not title or title.lower().startswith(("http://", "https://")):
            continue
        cap = li.select_one(".b_caption p")
        out.append({"title": title, "url": url, "engine": "bing",
                    "description": _clean(cap.get_text()) if cap else ""})
        if len(out) >= limit:
            break
    return out


async def search_google_news(query: str, limit: int) -> list[dict]:
    try:
        async with _client() as c:
            resp = await c.get("https://news.google.com/rss/search",
                               params={"q": query, "hl": "ru", "gl": "RU", "ceid": "RU:ru"})
            resp.raise_for_status()
        root = ET.fromstring(resp.text)
    except (httpx.HTTPError, ET.ParseError):
        return []
    out = []
    for item in root.findall(".//item")[: limit * 2]:
        title, link = _clean(item.findtext("title") or ""), (item.findtext("link") or "").strip()
        if title and link:
            out.append({"title": title, "url": link, "engine": "news",
                        "description": _clean(item.findtext("description") or "")})
            if len(out) >= limit:
                break
    return out


async def search_searxng(query: str, limit: int) -> list[dict]:
    if not searxng_url:
        return []
    try:
        async with _client() as c:
            resp = await c.get(f"{searxng_url.rstrip('/')}/search",
                               params={"q": query, "format": "json"})
            resp.raise_for_status()
            data = resp.json()
    except (httpx.HTTPError, ValueError):
        return []
    out = []
    for r in data.get("results", [])[: limit * 2]:
        url, title = r.get("url") or "", _clean(r.get("title") or "")
        if url.startswith(("http://", "https://")) and title:
            out.append({"title": title, "url": url, "engine": "searxng",
                        "description": _clean(r.get("content") or "")})
            if len(out) >= limit:
                break
    return out


_ENGINES = {"searxng": search_searxng, "duckduckgo": search_duckduckgo, "bing": search_bing,
            "news": search_google_news}
# Links that can't be read as articles without a browser (redirectors, consent walls)
UNREADABLE_HOSTS = ("news.google.com", "consent.google.com", "accounts.google.com",
                    "consent.yahoo.com")


def readable(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return not any(host == h or host.endswith("." + h) for h in UNREADABLE_HOSTS)


async def _engine(name: str, q: str, limit: int) -> list[dict]:
    """One engine, one retry. Network/TLS failures (e.g. ssl.SSLError raised mid-read,
    which httpx does not always wrap) must move on to the next engine, not fail the tool."""
    for attempt in range(2):
        try:
            return await _ENGINES[name](q, limit)
        except (httpx.HTTPError, OSError) as e:  # ssl.SSLError is an OSError
            last = e
            if attempt == 0:
                await asyncio.sleep(0.5)
    _log_engine_failure(name, last)
    return []


def _log_engine_failure(name: str, err: Exception) -> None:
    import logging
    logging.getLogger(__name__).warning("search engine %s failed: %s: %s", name,
                                        type(err).__name__, err)


async def search_web(query: str, limit: int = 8, engine: str = "auto") -> list[dict]:
    q = normalize_query(query)
    if q is None:
        return []
    limit = max(1, min(int(limit or 8), 20))
    if engine == "auto":
        order = [e for e in _ENGINES if e != "searxng" or searxng_url]
    else:
        order = [engine] if engine in _ENGINES else []
    for name in order:
        results = _relevant(await _engine(name, q, limit), q)
        if results:
            return results
    return []


async def search_many(query: str, limit: int = 8) -> list[dict]:
    """Research: all page engines at once, merged and de-duplicated (news links are
    redirectors that can't be read, so they are left out)."""
    q = normalize_query(query)
    if q is None:
        return []
    names = [e for e in _ENGINES if e != "news" and (e != "searxng" or searxng_url)]
    lists = await asyncio.gather(*(_engine(n, q, limit) for n in names))
    lists = [[r for r in _relevant(rows, q) if readable(r["url"])] for rows in lists]
    seen, out = set(), []
    for i in range(max((len(x) for x in lists), default=0)):
        for rows in lists:
            if i < len(rows) and rows[i]["url"] not in seen:
                seen.add(rows[i]["url"])
                out.append(rows[i])
    return out[: limit * 2]


def format_results(query: str, results: list[dict]) -> str:
    if not results:
        return f"По запросу «{query}» ничего не найдено."
    lines = [f"Результаты поиска по запросу «{query}»:"]
    for i, r in enumerate(results, 1):
        lines.append(f"{i}. {r['title']}\n   URL: {r['url']}")
        if r.get("description"):
            lines.append(f"   {r['description']}")
    return "\n".join(lines)


# --- fetch with SSRF guard ---------------------------------------------------

class BlockedAddress(ValueError):
    pass


def _is_public(ip: str) -> bool:
    addr = ipaddress.ip_address(ip)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr.is_global and not addr.is_multicast


async def assert_public_url(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise BlockedAddress(f"Разрешены только http/https URL: {url}")
    host = parts.hostname
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(
            host, parts.port or (443 if parts.scheme == "https" else 80),
            type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise BlockedAddress(f"Не удалось разрешить адрес {host}: {e}") from e
    for info in infos:
        if not _is_public(info[4][0]):
            raise BlockedAddress(f"Доступ к внутренним адресам запрещён: {host}")


def extract_text(html_text: str) -> str:
    soup = BeautifulSoup(html_text, "html.parser")
    for tag in soup(["script", "style", "meta", "noscript", "nav", "header", "footer",
                     "iframe", "aside", "form", "svg"]):
        tag.decompose()
    title = _clean(soup.title.get_text()) if soup.title else ""
    text = "\n".join(x.strip() for x in soup.get_text("\n", strip=True).split("\n") if x.strip())
    return f"{title}\n\n{text}" if title else text


async def fetch_text(url: str, *, check_address: bool = True) -> tuple[str, str]:
    """Return (final_url, text). Redirects are followed manually and re-checked."""
    final, body, ctype = await fetch_raw(url, check_address=check_address)
    if "html" in ctype or "xml" in ctype:
        body = extract_text(body)
    return final, body


async def fetch_page(url: str) -> tuple[str, str]:
    """(final_url, raw HTML or text) — for monitors that apply their own CSS selector."""
    final, body, _ = await fetch_raw(url)
    return final, body


async def fetch_raw(url: str, *, check_address: bool = True) -> tuple[str, str, str]:
    """(final_url, decoded body, content type); SSRF-checked on every redirect hop."""
    async with _client() as c:
        current = url
        for _ in range(_MAX_REDIRECTS + 1):
            if check_address:
                await assert_public_url(current)
            async with c.stream("GET", current, headers={
                    "Accept": ("text/html,application/xhtml+xml,text/plain;q=0.9,"
                               "application/pdf;q=0.8,*/*;q=0.5"),
                    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8"}) as resp:
                if resp.is_redirect and resp.headers.get("location"):
                    current = urljoin(current, resp.headers["location"])
                    continue
                resp.raise_for_status()
                ctype = resp.headers.get("content-type", "").lower()
                is_pdf = "pdf" in ctype or (urlsplit(current).path.lower().endswith(".pdf")
                                            and "octet-stream" in ctype)
                if not is_pdf and not any(t in ctype for t in (
                        "text/", "html", "xml", "json", "javascript")):
                    raise ValueError(f"Неподдерживаемый тип содержимого: {ctype or 'unknown'}")
                limit = _MAX_PDF_DOWNLOAD if is_pdf else _MAX_DOWNLOAD
                body = b""
                async for chunk in resp.aiter_bytes():
                    body += chunk
                    if len(body) > limit:
                        if is_pdf:  # a cut PDF can't be parsed: refuse instead
                            raise ValueError(f"PDF больше {limit // 1048576} МБ")
                        break
                if is_pdf:
                    text = await asyncio.to_thread(pdf_text, body)
                    if not text.strip():
                        raise ValueError("в PDF нет текстового слоя (скан)")
                    return current, text, "text/plain; source=pdf"
                text = body.decode(resp.encoding or "utf-8", errors="replace")
                return current, text, ctype
        raise ValueError("Слишком много перенаправлений")


# --- tool wrappers ------------------------------------------------------------

async def _search_tool(args: dict, ctx: ToolContext) -> ToolResult:
    query = args["query"]
    results = await search_web(query, args.get("limit") or 8, args.get("engine") or "auto")
    return ToolResult(format_results(query, results))


async def _fetch_tool(args: dict, ctx: ToolContext) -> ToolResult:
    url = args["url"]
    try:
        final_url, text = await fetch_text(url)
    except BlockedAddress as e:
        return ToolResult(f"Отказано: {e}", is_error=True)
    except (httpx.HTTPError, ValueError) as e:
        return ToolResult(f"Не удалось загрузить {url}: {e}", is_error=True)
    if len(text) > _MAX_PAGE_CHARS:
        text = text[:_MAX_PAGE_CHARS] + "\n…(обрезано)"
    return ToolResult(f"Страница: {final_url}\n\n{text}")


SEARCH_SPEC = ToolSpec(
    id="web.search", title="Поиск в интернете", risk=Risk.READ, result_trust="untrusted",
    timeout_s=40,
    description="Поиск в интернете (SearXNG/DuckDuckGo/Bing/Google News, без ключей). Возвращает "
                "заголовки, URL и описания. Чтобы прочитать страницу — web__fetch.",
    input_schema={"type": "object", "required": ["query"], "properties": {
        "query": {"type": "string", "minLength": 1, "maxLength": _MAX_QUERY},
        "limit": {"type": "integer", "minimum": 1, "maximum": 20},
        "engine": {"type": "string", "enum": ["auto", "searxng", "duckduckgo", "bing",
                                              "news"]}}},
)
FETCH_SPEC = ToolSpec(
    id="web.fetch", title="Прочитать страницу", risk=Risk.READ, result_trust="untrusted",
    timeout_s=30,
    description="Загрузить страницу по URL и вернуть её основной текст (до 15 000 символов).",
    input_schema={"type": "object", "required": ["url"], "properties": {
        "url": {"type": "string", "pattern": "^https?://"}}},
)


def tools() -> list[FunctionTool]:
    return [FunctionTool(SEARCH_SPEC, _search_tool), FunctionTool(FETCH_SPEC, _fetch_tool)]
