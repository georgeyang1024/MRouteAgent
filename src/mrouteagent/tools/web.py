"""Web tools: web_search and web_fetch.

They are always offered. With a Tavily or Firecrawl key configured, each call
goes to one of the keyed services (picked at random when both are set), and to
the other one if it fails. The built-in way needs no key and comes last, or
alone when no key is set: search scrapes the result page of Bing, then
DuckDuckGo; fetch downloads the page itself and turns its HTML into Markdown.
It runs no JavaScript and the engines may throttle it, which is why the panel's
web-tools card suggests a key while none is set (ADR 0046) and the tool results
tell the model a key would help (see ADR 0037).
"""

from __future__ import annotations

import asyncio
import base64
import random
import re
from urllib.parse import parse_qs, urlparse

import httpx

from .base import Tool, ToolContext, ToolError
from .html2md import Node, _walk, html_to_markdown, parse

TAVILY = "https://api.tavily.com"
FIRECRAWL = "https://api.firecrawl.dev"
BING = "https://www.bing.com/search"
DUCKDUCKGO = "https://html.duckduckgo.com/html/"
MAX_CHARS = 50_000
MAX_URLS = 20
MAX_BYTES = 5_000_000  # a page bigger than this is cut off before it is converted
BUILTIN = "builtin"
KEY_HINT = ("Built-in web access needs no key but is limited (no JavaScript, may be throttled); "
            "a Tavily or Firecrawl key in the panel's system settings makes it reliable.")
# The built-in way says who it is; it does not pose as a browser.
HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; mrouteagent; +https://pypi.org/project/mrouteagent/)",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8,zh;q=0.7",
}

_transport: httpx.AsyncBaseTransport | None = None  # tests swap in a mock transport
_rng = random.Random()


def configured(settings: dict) -> list[str]:
    """The keyed services that have a key; the built-in way is not among them."""
    return [name for name in ("tavily", "firecrawl") if settings.get(f"{name}_api_key")]


def _client(timeout: float) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=10), transport=_transport,
                             follow_redirects=True, headers=HEADERS)


async def _post(service: str, url: str, body: dict, key: str, timeout: float) -> dict:
    try:
        async with httpx.AsyncClient(timeout=timeout, transport=_transport) as client:
            resp = await client.post(url, json=body, headers={"Authorization": f"Bearer {key}"})
    except httpx.HTTPError as e:
        raise ToolError(f"{service} request failed: {type(e).__name__}: {e}") from e
    if resp.status_code != 200:
        raise ToolError(f"{service} returned HTTP {resp.status_code}: {resp.text[:500]}")
    return resp.json()


# -- search: each returns [{"title", "url", "content"}] ------------------------
async def _tavily_search(query: str, n: int, key: str) -> list[dict]:
    data = await _post("Tavily", TAVILY + "/search", {"query": query, "max_results": n}, key, 60)
    return [{"title": r.get("title", ""), "url": r.get("url", ""), "content": r.get("content", "")}
            for r in data.get("results") or []]


async def _firecrawl_search(query: str, n: int, key: str) -> list[dict]:
    data = await _post("Firecrawl", FIRECRAWL + "/v2/search", {"query": query, "limit": n}, key, 60)
    rows = data.get("data") or []
    if isinstance(rows, dict):  # v2 groups results by source
        rows = rows.get("web") or []
    return [{"title": r.get("title", ""), "url": r.get("url", ""),
             "content": r.get("description") or r.get("markdown") or ""} for r in rows]


# -- fetch: each returns [{"url", "content"} | {"url", "error"}] ---------------
async def _tavily_fetch(urls: list[str], key: str) -> list[dict]:
    data = await _post("Tavily", TAVILY + "/extract", {"urls": urls, "format": "markdown"}, key, 90)
    pages = [{"url": r.get("url", ""), "content": r.get("raw_content") or ""} for r in data.get("results") or []]
    # Tavily answers 200 even when every URL failed; failures are listed separately.
    pages += [{"url": f.get("url", ""), "error": f.get("error", "unknown error")}
              for f in data.get("failed_results") or []]
    return pages


async def _firecrawl_fetch(urls: list[str], key: str) -> list[dict]:
    async def one(url: str) -> dict:  # Firecrawl scrapes one URL per request
        try:
            data = await _post("Firecrawl", FIRECRAWL + "/v2/scrape", {"url": url, "formats": ["markdown"]}, key, 90)
        except ToolError as e:
            return {"url": url, "error": str(e)}
        if not data.get("success", True):
            return {"url": url, "error": str(data.get("error", "unknown error"))}
        return {"url": url, "content": (data.get("data") or {}).get("markdown") or ""}

    return list(await asyncio.gather(*(one(u) for u in urls)))


# -- built-in: no key -----------------------------------------------------------
def _decode(body: bytes, content_type: str) -> str:
    """Bytes of a page as text: the charset of the header, a BOM, the page's own
    <meta charset>, UTF-8, then GB18030 (pages in Chinese often declare only in meta)."""
    candidates = []
    m = re.search(r"charset=[\"']?([\w.:-]+)", content_type, re.I)
    if m:
        candidates.append(m.group(1))
    if body.startswith(b"\xef\xbb\xbf"):
        candidates.append("utf-8-sig")
    m = re.search(rb"<meta[^>]+charset=[\"']?([\w.:-]+)", body[:4096], re.I)
    if m:
        candidates.append(m.group(1).decode("ascii", "ignore"))
    candidates += ["utf-8", "gb18030"]
    for name in candidates:
        if name.lower().replace("-", "").replace("_", "") in ("gb2312", "gbk", "xgbk"):
            name = "gb18030"  # the superset: pages labelled GB2312 often hold GBK characters
        try:
            return body.decode(name)
        except (LookupError, UnicodeDecodeError):
            continue
    return body.decode("utf-8", "replace")


async def _get(client: httpx.AsyncClient, url: str, **kw) -> tuple[httpx.Response, bytes]:
    """GET `url`, reading at most MAX_BYTES of the body."""
    async with client.stream("GET", url, **kw) as resp:
        chunks, size = [], 0
        async for chunk in resp.aiter_bytes():
            chunks.append(chunk)
            size += len(chunk)
            if size >= MAX_BYTES:
                break
        return resp, b"".join(chunks)[:MAX_BYTES]


def _classes(node: Node) -> list[str]:
    return node.attrs.get("class", "").split()


def _text(node: Node) -> str:
    out, todo = [], [node]
    while todo:
        n = todo.pop()
        if isinstance(n, str):
            out.append(n)
        else:
            todo.extend(reversed(n.children))
    return re.sub(r"\s+", " ", "".join(out)).strip()


def _bing_url(href: str) -> str:
    """The target of a Bing result link: international Bing wraps it as
    bing.com/ck/a?...&u=a1<base64url of the address>; cn.bing.com links directly."""
    parts = urlparse(href)
    if parts.netloc.endswith("bing.com") and parts.path.startswith("/ck/"):
        u = (parse_qs(parts.query).get("u") or [""])[0]
        if u.startswith("a1"):
            try:
                return base64.urlsafe_b64decode(u[2:] + "=" * (-len(u[2:]) % 4)).decode("utf-8")
            except ValueError:
                return ""
        return ""
    return href


def parse_bing(html: str) -> list[dict]:
    results = []
    for li in _walk(parse(html)):
        if li.tag != "li" or "b_algo" not in _classes(li):
            continue
        link = next((a for h in _walk(li) if h.tag == "h2" for a in _walk(h) if a.tag == "a"), None)
        if link is None:
            continue
        url = _bing_url(link.attrs.get("href", ""))
        if not url.startswith(("http://", "https://")):
            continue
        caption = next((n for n in _walk(li) if "b_caption" in _classes(n)), None)
        snippet = next((n for n in _walk(caption) if n.tag == "p"), caption) if caption is not None else None
        results.append({"title": _text(link), "url": url, "content": _text(snippet) if snippet is not None else ""})
    return results


def parse_duckduckgo(html: str) -> list[dict]:
    results = []
    for div in _walk(parse(html)):
        classes = _classes(div)
        if "result" not in classes or "result--ad" in classes:
            continue
        link = next((a for a in _walk(div) if a.tag == "a" and "result__a" in _classes(a)), None)
        if link is None:
            continue
        href = link.attrs.get("href", "")
        parts = urlparse(href if "://" in href else "https:" + href)
        url = (parse_qs(parts.query).get("uddg") or [href])[0] if parts.path.startswith("/l/") else href
        if not url.startswith(("http://", "https://")) or urlparse(url).netloc.endswith("duckduckgo.com"):
            continue
        snippet = next((n for n in _walk(div) if "result__snippet" in _classes(n)), None)
        results.append({"title": _text(link), "url": url, "content": _text(snippet) if snippet is not None else ""})
    return results


async def _engine(name: str, url: str, parser, n: int, pages: list[dict]) -> list[dict]:
    results: list[dict] = []
    async with _client(20) as client:
        for params in pages:
            try:
                resp, body = await _get(client, url, params=params)
            except httpx.HTTPError as e:
                if results:
                    break
                raise ToolError(f"{name} request failed: {type(e).__name__}: {e}") from e
            if resp.status_code != 200:
                if results:
                    break
                raise ToolError(f"{name} returned HTTP {resp.status_code}")
            found = parser(_decode(body, resp.headers.get("content-type", "")))
            new = [r for r in found if r["url"] not in {x["url"] for x in results}]
            results += new
            if len(results) >= n or not new:
                break
    if not results:
        raise ToolError(f"{name} returned no results (it may have asked for a captcha)")
    return results[:n]


async def _builtin_search(query: str, n: int) -> list[dict]:
    """Bing, then DuckDuckGo: Bing answers from mainland China too, DuckDuckGo does not."""
    errors = []
    for name, url, parser, pages in (
        ("Bing", BING, parse_bing, [{"q": query}, {"q": query, "first": "11"}]),
        ("DuckDuckGo", DUCKDUCKGO, parse_duckduckgo, [{"q": query}]),
    ):
        try:
            return await _engine(name, url, parser, n, pages)
        except ToolError as e:
            errors.append(str(e))
    raise ToolError("; ".join(errors))


async def _builtin_fetch(urls: list[str]) -> list[dict]:
    async def one(client: httpx.AsyncClient, url: str) -> dict:
        try:
            resp, body = await _get(client, url)
        except httpx.HTTPError as e:
            return {"url": url, "error": f"request failed: {type(e).__name__}: {e}"}
        if resp.status_code != 200:
            return {"url": url, "error": f"HTTP {resp.status_code}"}
        ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
        if "pdf" in ctype:
            return {"url": url, "error": "a PDF, which the built-in fetch cannot read; Tavily or Firecrawl can"}
        sniff = body[:512].lstrip().lower()
        is_html = "html" in ctype or (not ctype and sniff.startswith((b"<!doctype html", b"<html")))
        if not is_html and not (ctype.startswith("text/") or ctype.endswith(("json", "xml", "javascript"))
                                or ctype in ("", "application/x-yaml", "application/yaml")):
            return {"url": url, "error": f"unsupported content type {ctype}"}
        text = _decode(body, resp.headers.get("content-type", ""))
        if not is_html:
            return {"url": url, "content": text}
        # pure-Python parsing of a big page takes a while: keep it off the event loop other sessions share
        title, markdown = await asyncio.to_thread(html_to_markdown, text, str(resp.url))
        if len(markdown) < 200 and "<script" in text.lower():  # likely drawn by JavaScript, which nothing here runs
            markdown += ("\n\n[Little static text on this page; it may need JavaScript, which the built-in "
                         "fetch does not run. A Tavily or Firecrawl key renders such pages.]")
        return {"url": url, "content": f"Title: {title}\n\n{markdown}" if title else markdown}

    async with _client(30) as client:
        return list(await asyncio.gather(*(one(client, u) for u in urls)))


_SEARCH = {"tavily": _tavily_search, "firecrawl": _firecrawl_search,
           BUILTIN: lambda query, n, key: _builtin_search(query, n)}
_FETCH = {"tavily": _tavily_fetch, "firecrawl": _firecrawl_fetch,
          BUILTIN: lambda urls, key: _builtin_fetch(urls)}


async def _with_fallback(ctx: ToolContext, call, hint: bool = True):
    """Run `call(service, key)` on a randomly chosen keyed service; if it fails
    outright, try the other keyed service, then the built-in way. `hint` adds,
    when no key is set, that a key would help (not for a page that is simply gone)."""
    services = configured(ctx.settings)
    _rng.shuffle(services)
    errors = []
    for service in [*services, BUILTIN]:
        try:
            return await call(service, ctx.settings.get(f"{service}_api_key"))
        except ToolError as e:
            errors.append(str(e))
    if hint and not services:
        errors.append(KEY_HINT)
    raise ToolError("; ".join(errors))


async def web_search(args: dict, ctx: ToolContext) -> str:
    n = max(1, min(int(args.get("max_results") or 5), 20))
    results = await _with_fallback(ctx, lambda service, key: _SEARCH[service](args["query"], n, key))
    if not results:
        return "No results."
    return "\n\n".join(f"{i}. {r['title']}\n{r['url']}\n{r['content']}" for i, r in enumerate(results, 1))


async def web_fetch(args: dict, ctx: ToolContext) -> str:
    urls = args.get("urls") or args.get("url")
    if isinstance(urls, str):
        urls = [urls]
    if not urls:
        raise ToolError("urls must be a non-empty array of URLs.")
    # A bare host ("example.com/x") gets https://; the services accept it, a plain GET would not.
    urls = [u if re.match(r"^[a-z][a-z0-9+.-]*://", u.strip(), re.I) else "https://" + u.strip()
            for u in urls[:MAX_URLS]]

    async def call(service: str, key: str) -> list[dict]:
        pages = await _FETCH[service](urls, key)
        if pages and all("error" in p for p in pages):  # nothing came back: let the other service try
            raise ToolError("; ".join(f"{p['url']}: {p['error']}" for p in pages))
        return pages

    pages = await _with_fallback(ctx, call, hint=False)  # a PDF or script page says so in its own error
    if not pages:
        raise ToolError("The web service returned no content.")
    budget = MAX_CHARS // len(pages)
    parts = []
    for p in pages:
        if "error" in p:
            parts.append(f"# {p['url']}\n\nFailed to fetch: {p['error']}")
            continue
        text = p["content"]
        if len(text) > budget:
            text = text[:budget] + f"\n\n[Content truncated: showing {budget} of {len(text)} characters.]"
        parts.append(f"# {p['url']}\n\n{text}")
    return "\n\n---\n\n".join(parts)


TOOLS = [
    Tool(
        name="web_search",
        description="Search the web. Returns titles, URLs and short content snippets of the top results.",
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query"},
                "max_results": {"type": "number", "description": "Number of results, 1-20 (default 5)"},
            },
            "required": ["query"],
        },
        handler=web_search,
    ),
    Tool(
        name="web_fetch",
        description=(
            "Fetch web pages and return their content as Markdown. Accepts up to 20 URLs per "
            "call. Long pages are truncated."
        ),
        parameters={
            "type": "object",
            "properties": {
                "urls": {"type": "array", "items": {"type": "string"}, "description": "URLs to fetch"},
            },
            "required": ["urls"],
        },
        handler=web_fetch,
    ),
]
