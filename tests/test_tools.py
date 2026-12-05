import asyncio
import os
import sys

import pytest

from mrouteagent.tools import ToolContext, ToolError, builtin_tools, fs, shell

posix = pytest.mark.skipif(sys.platform == "win32", reason="bash tool is POSIX only")


@pytest.fixture
def ctx(tmp_path):
    return ToolContext(cwd=str(tmp_path), settings={})


async def test_read_prefixes_line_numbers(ctx, tmp_path):
    (tmp_path / "a.txt").write_text("alpha\nbeta\ngamma\n")
    assert await fs.read({"path": "a.txt"}, ctx) == "1\talpha\n2\tbeta\n3\tgamma"


async def test_read_offset_limit_and_notice(ctx, tmp_path):
    (tmp_path / "a.txt").write_text("".join(f"line{i}\n" for i in range(1, 11)))
    out = await fs.read({"path": "a.txt", "offset": 4, "limit": 2}, ctx)
    assert out.startswith("4\tline4\n5\tline5")
    assert "[5 more lines in file. Use offset=6 to continue.]" in out


async def test_read_truncates_at_2000_lines(ctx, tmp_path):
    (tmp_path / "big.txt").write_text("".join(f"{i}\n" for i in range(3000)))
    out = await fs.read({"path": "big.txt"}, ctx)
    assert "[Showing lines 1-2000 of 3000. Use offset=2001 to continue.]" in out


async def test_read_truncates_at_50kb(ctx, tmp_path):
    (tmp_path / "wide.txt").write_text("".join("x" * 1000 + "\n" for _ in range(200)))
    out = await fs.read({"path": "wide.txt"}, ctx)
    assert "50.0KB limit" in out and len(out.encode()) < 52 * 1024


async def test_read_errors(ctx, tmp_path):
    with pytest.raises(ToolError, match="File not found"):
        await fs.read({"path": "nope.txt"}, ctx)
    (tmp_path / "a.txt").write_text("one\n")
    with pytest.raises(ToolError, match="beyond end of file"):
        await fs.read({"path": "a.txt", "offset": 9}, ctx)
    (tmp_path / "pic.png").write_bytes(b"\x89PNG")
    with pytest.raises(ToolError, match="images is not supported"):
        await fs.read({"path": "pic.png"}, ctx)
    (tmp_path / "blob.bin").write_bytes(b"ab\x00cd")
    with pytest.raises(ToolError, match="binary"):
        await fs.read({"path": "blob.bin"}, ctx)


async def test_write_creates_parent_dirs(ctx, tmp_path):
    await fs.write({"path": "deep/er/f.txt", "content": "hi"}, ctx)
    assert (tmp_path / "deep/er/f.txt").read_text() == "hi"


async def test_edit_multiple_disjoint(ctx, tmp_path):
    f = tmp_path / "a.py"
    f.write_text("a = 1\nb = 2\nc = 3\n")
    out = await fs.edit({"path": "a.py", "edits": [
        {"oldText": "a = 1", "newText": "a = 10"}, {"oldText": "c = 3", "newText": "c = 30"}]}, ctx)
    assert "replaced 2 block(s)" in out
    assert "(lines 1, 3)" in out  # the starting line of each edit, in edits-array order
    assert f.read_text() == "a = 10\nb = 2\nc = 30\n"


async def test_edit_reports_starting_lines(ctx, tmp_path):
    """The result names where every edit landed: the starting line of each
    replaced block, numbered in the original file and listed in the order of
    the edits array — so a later edit in the array can report an earlier line."""
    f = tmp_path / "a.py"
    f.write_text("a = 1\nb = 2\nc = 3\n")
    out = await fs.edit({"path": "a.py", "edits": [
        {"oldText": "c = 3", "newText": "c = 30"}, {"oldText": "a = 1", "newText": "a = 10"}]}, ctx)
    assert "(lines 3, 1)" in out
    out = await fs.edit({"path": "a.py", "edits": [{"oldText": "b = 2", "newText": "b = 22"}]}, ctx)
    assert "(line 2)" in out
    # a match that does not start at a line boundary still reports its true line
    (tmp_path / "c.txt").write_text("one two\nthree\n")
    out = await fs.edit({"path": "c.txt", "edits": [{"oldText": "two", "newText": "2"}]}, ctx)
    assert "(line 1)" in out


async def test_edit_requires_unique_match(ctx, tmp_path):
    f = tmp_path / "a.py"
    f.write_text("x = 1\nx = 1\n")
    with pytest.raises(ToolError, match="Found 2 occurrences"):
        await fs.edit({"path": "a.py", "edits": [{"oldText": "x = 1", "newText": "x = 2"}]}, ctx)
    with pytest.raises(ToolError, match="Could not find"):
        await fs.edit({"path": "a.py", "edits": [{"oldText": "y = 1", "newText": "y = 2"}]}, ctx)
    assert f.read_text() == "x = 1\nx = 1\n"


async def test_edit_rejects_overlap(ctx, tmp_path):
    (tmp_path / "a.py").write_text("one two three\n")
    with pytest.raises(ToolError, match="overlap"):
        await fs.edit({"path": "a.py", "edits": [
            {"oldText": "one two", "newText": "1 2"}, {"oldText": "two three", "newText": "2 3"}]}, ctx)


async def test_edit_fuzzy_trailing_whitespace_and_quotes(ctx, tmp_path):
    f = tmp_path / "a.py"
    f.write_text("keep  \nsay(“hi”)   \nlast\n")
    await fs.edit({"path": "a.py", "edits": [{"oldText": 'say("hi")\n', "newText": 'say("bye")\n'}]}, ctx)
    # only the matched line changes; the untouched line keeps its trailing spaces
    assert f.read_text() == 'keep  \nsay("bye")\nlast\n'


async def test_edit_keeps_crlf_and_bom(ctx, tmp_path):
    f = tmp_path / "a.txt"
    f.write_bytes(b"\xef\xbb\xbfone\r\ntwo\r\n")
    await fs.edit({"path": "a.txt", "edits": [{"oldText": "one\ntwo", "newText": "1\n2"}]}, ctx)
    assert f.read_bytes() == b"\xef\xbb\xbf1\r\n2\r\n"


async def test_edit_accepts_legacy_shapes(ctx, tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("abc\n")
    await fs.edit({"path": "a.txt", "oldText": "abc", "newText": "xyz"}, ctx)
    await fs.edit({"path": "a.txt", "edits": '[{"oldText": "xyz", "newText": "ok"}]'}, ctx)
    assert f.read_text() == "ok\n"


@posix
async def test_bash_runs_in_cwd_and_merges_stderr(ctx, tmp_path):
    out = await shell.bash({"command": "pwd; echo err >&2"}, ctx)
    assert os.path.realpath(out.splitlines()[0]) == os.path.realpath(tmp_path) and "err" in out


@posix
async def test_bash_nonzero_exit_is_error(ctx):
    with pytest.raises(ToolError, match="Command exited with code 3"):
        await shell.bash({"command": "echo before; exit 3"}, ctx)


@posix
async def test_bash_timeout_kills_process_tree(ctx, tmp_path):
    with pytest.raises(ToolError, match="timed out after 1 seconds"):
        await shell.bash({"command": "(sleep 30; touch survived) & sleep 30", "timeout": 1}, ctx)
    await asyncio.sleep(0.2)
    assert not (tmp_path / "survived").exists()


@posix
async def test_bash_without_a_timeout_gets_the_default(tmp_path):
    assert shell._timeout({}, ToolContext(cwd=".", settings={})) == (120.0, True)
    # An LLM-requested timeout always has an upper bound from the system
    # configuration: the built-in default cap when no setting says otherwise.
    assert shell._timeout({"timeout": 900}, ToolContext(cwd=".", settings={})) == (600.0, False)
    assert shell._timeout({"timeout": 900}, ToolContext(cwd=".",
                          settings={"command_timeout_max_s": 300})) == (300.0, False)
    # An explicit cap of 0 means no cap, and a default of 0 means no limit.
    assert shell._timeout({"timeout": 900}, ToolContext(cwd=".",
                          settings={"command_timeout_max_s": 0})) == (900.0, False)
    assert shell._timeout({}, ToolContext(cwd=".", settings={"command_timeout_s": 0})) == (None, False)
    # A broken or nonsensical setting falls back to the built-in default
    # instead of crashing, and never turns into a tiny or unlimited timeout.
    for bad in ("abc", True, False, float("nan"), float("inf")):
        assert shell._timeout({}, ToolContext(cwd=".",
                              settings={"command_timeout_s": bad})) == (120.0, True)
    # The same for the `timeout` the model passes.
    for bad in ("abc", True, float("nan"), float("inf"), 0, -1):
        with pytest.raises(ToolError):
            shell._timeout({"timeout": bad}, ToolContext(cwd=".", settings={}))
    short = ToolContext(cwd=str(tmp_path), settings={"command_timeout_s": 1})
    with pytest.raises(ToolError, match="timed out after 1 seconds \\(the default limit; pass `timeout`"):
        await shell.bash({"command": "sleep 30"}, short)
    assert (await shell.bash({"command": "sleep 1.5; echo done", "timeout": 10}, short)).strip() == "done"


@posix
async def test_bash_truncates_to_tail_and_spills(ctx):
    out = await shell.bash({"command": "seq 1 30000"}, ctx)
    lines = out.split("\n")
    assert "30000" in lines and "1" not in lines
    notice = lines[-1]
    assert "Output truncated" in notice and "Full output: " in notice
    path = notice.split("Full output: ")[1].rstrip("]")
    with open(path) as f:
        assert f.read().split("\n")[:2] == ["1", "2"]
    os.remove(path)


def test_web_tools_are_always_offered():
    # no key: the built-in way serves them; a key only changes the backend
    for settings in ({}, {"tavily_api_key": "k"}, {"firecrawl_api_key": "k"}):
        names = [t.name for t in builtin_tools(settings)]
        assert "read" in names and "write" in names and "edit" in names
        assert "web_search" in names and "web_fetch" in names


BING_PAGE = """<html><body><ol id="b_results">
<li class="b_ad"><h2><a href="https://ads.example/">An ad</a></h2></li>
<li class="b_algo"><h2><a href="https://www.bing.com/ck/a?!&amp;p=x&amp;u=a1aHR0cHM6Ly9iLmV4YW1wbGUvcGFnZQ&amp;ntb=1">From <strong>bing</strong></a></h2>
<div class="b_caption"><p class="b_lineclamp2">The first snippet</p></div></li>
<li class="b_algo"><h2><a href="https://direct.example/">Direct link</a></h2><div class="b_caption"><p>Second</p></div></li>
</ol></body></html>"""

DDG_PAGE = """<div class="result results_links result--ad"><a class="result__a" href="https://duckduckgo.com/y.js?ad=1">Ad</a></div>
<div class="result results_links"><h2><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fd.example%2Fx&amp;rut=1">From ddg</a></h2>
<a class="result__snippet" href="#">The <b>ddg</b> snippet</a></div>"""


def _web_mock(monkeypatch, tavily_ok=True, bing_ok=True, ddg_ok=True):
    import httpx

    from mrouteagent.tools import web

    seen = []

    def handler(request):
        host, path = request.url.host, request.url.path
        seen.append(host)
        if host == "api.tavily.com":
            if not tavily_ok:
                return httpx.Response(432, text="plan limit")
            if path == "/search":
                return httpx.Response(200, json={"results": [{"title": "T", "url": "http://t", "content": "from tavily"}]})
            return httpx.Response(200, json={"results": [{"url": "http://a", "raw_content": "tavily page"}],
                                             "failed_results": [{"url": "http://b", "error": "404"}]})
        if host == "api.firecrawl.dev":
            if path == "/v2/search":
                return httpx.Response(200, json={"success": True, "data": {"web": [
                    {"title": "F", "url": "http://f", "description": "from firecrawl"}]}})
            return httpx.Response(200, json={"success": True, "data": {"markdown": "firecrawl page"}})
        if host == "www.bing.com":
            return httpx.Response(200, html=BING_PAGE) if bing_ok else httpx.Response(503, text="busy")
        if host == "html.duckduckgo.com":
            return httpx.Response(200, html=DDG_PAGE) if ddg_ok else httpx.Response(202, text="anomaly")
        # any other host is a page fetched directly by the built-in way
        if path == "/missing":
            return httpx.Response(404, text="nope")
        if path == "/doc.pdf":
            return httpx.Response(200, content=b"%PDF-1.4", headers={"content-type": "application/pdf"})
        if path == "/notes.txt":
            return httpx.Response(200, text="plain   text\n  kept", headers={"content-type": "text/plain"})
        if path == "/gbk":
            body = '<html><head><meta charset="gb2312"><title>中文</title></head><body><p>你好，世界</p></body></html>'
            return httpx.Response(200, content=body.encode("gbk"), headers={"content-type": "text/html"})
        return httpx.Response(200, html=f"""<html><head><title>Page {path}</title><script>var x = "script text";</script></head>
            <body><nav><a href="/home">Home</a></nav><h1>Hello</h1><p>See <a href="/docs">the docs</a>.</p></body></html>""")

    monkeypatch.setattr(web, "_transport", httpx.MockTransport(handler))
    return web, seen


async def test_web_single_service(monkeypatch, tmp_path):
    web, seen = _web_mock(monkeypatch)
    ctx = ToolContext(cwd=str(tmp_path), settings={"firecrawl_api_key": "fc"})
    assert "from firecrawl" in await web.web_search({"query": "q"}, ctx)
    assert "firecrawl page" in await web.web_fetch({"urls": ["http://a"]}, ctx)
    assert set(seen) == {"api.firecrawl.dev"}
    ctx = ToolContext(cwd=str(tmp_path), settings={"tavily_api_key": "tv"})
    out = await web.web_fetch({"urls": ["http://a", "http://b"]}, ctx)
    assert "tavily page" in out and "Failed to fetch: 404" in out


async def test_web_picks_at_random_when_both_keys_set(monkeypatch, tmp_path):
    web, seen = _web_mock(monkeypatch)
    ctx = ToolContext(cwd=str(tmp_path), settings={"tavily_api_key": "tv", "firecrawl_api_key": "fc"})
    for _ in range(40):
        await web.web_search({"query": "q"}, ctx)
    assert set(seen) == {"api.tavily.com", "api.firecrawl.dev"} and len(seen) == 40  # one service per call


async def test_web_falls_back_to_the_other_service(monkeypatch, tmp_path):
    web, seen = _web_mock(monkeypatch, tavily_ok=False)
    ctx = ToolContext(cwd=str(tmp_path), settings={"tavily_api_key": "tv", "firecrawl_api_key": "fc"})
    for _ in range(20):
        assert "from firecrawl" in await web.web_search({"query": "q"}, ctx)
    assert "api.tavily.com" in seen and "www.bing.com" not in seen
    # the only key fails: the built-in way answers instead
    out = await web.web_search({"query": "q"}, ToolContext(cwd=str(tmp_path), settings={"tavily_api_key": "tv"}))
    assert "From bing" in out


async def test_web_search_without_a_key_uses_bing_then_duckduckgo(monkeypatch, tmp_path):
    web, seen = _web_mock(monkeypatch)
    ctx = ToolContext(cwd=str(tmp_path), settings={})
    out = await web.web_search({"query": "q"}, ctx)
    # the ad is skipped, the wrapped /ck/a link is unwrapped, the direct one kept
    assert out.startswith("1. From bing\nhttps://b.example/page\nThe first snippet")
    assert "2. Direct link\nhttps://direct.example/\nSecond" in out and "An ad" not in out
    assert set(seen) == {"www.bing.com"}

    web, seen = _web_mock(monkeypatch, bing_ok=False)
    out = await web.web_search({"query": "q"}, ctx)
    assert out == "1. From ddg\nhttps://d.example/x\nThe ddg snippet"
    assert seen == ["www.bing.com", "html.duckduckgo.com"]


async def test_web_search_failure_says_how_to_get_a_better_service(monkeypatch, tmp_path):
    web, _ = _web_mock(monkeypatch, tavily_ok=False, bing_ok=False, ddg_ok=False)
    with pytest.raises(ToolError) as e:
        await web.web_search({"query": "q"}, ToolContext(cwd=str(tmp_path), settings={}))
    assert "Bing returned HTTP 503" in str(e.value) and "DuckDuckGo returned HTTP 202" in str(e.value)
    assert "Tavily or Firecrawl key" in str(e.value)
    # with a key the error lists every attempt but needs no hint
    with pytest.raises(ToolError, match="432") as e:
        await web.web_search({"query": "q"}, ToolContext(cwd=str(tmp_path), settings={"tavily_api_key": "tv"}))
    assert web.KEY_HINT not in str(e.value)


async def test_web_fetch_without_a_key_converts_pages_itself(monkeypatch, tmp_path):
    web, seen = _web_mock(monkeypatch)
    ctx = ToolContext(cwd=str(tmp_path), settings={})
    out = await web.web_fetch({"urls": ["https://site.example/a/page", "site.example/missing", "https://site.example/doc.pdf",
                                        "https://site.example/notes.txt", "https://site.example/gbk"]}, ctx)
    page, missing, pdf, notes, gbk = out.split("\n\n---\n\n")
    assert page.startswith("# https://site.example/a/page\n\nTitle: Page /a/page\n\n# Hello")
    assert "[the docs](https://site.example/docs)" in page  # relative links made absolute
    assert "script text" not in page and "Home" not in page  # scripts and navigation dropped
    assert missing == "# https://site.example/missing\n\nFailed to fetch: HTTP 404"  # a bare host gets https://
    assert "cannot read" in pdf and "PDF" in pdf
    assert notes.endswith("plain   text\n  kept")  # non-HTML text comes back as it is
    assert "Title: 中文" in gbk and "你好，世界" in gbk  # charset from <meta>, not the header
    assert set(seen) == {"site.example"}
    # every URL failed: an error, without the key hint a missing page has nothing to do with
    with pytest.raises(ToolError, match="HTTP 404") as e:
        await web.web_fetch({"urls": ["https://site.example/missing"]}, ctx)
    assert web.KEY_HINT not in str(e.value)


# -- HTML to Markdown ---------------------------------------------------------------
def test_html_to_markdown_structure():
    from mrouteagent.tools.html2md import html_to_markdown

    title, md = html_to_markdown("""<html><head><title> The  page </title><style>p{}</style></head><body>
      <h2>Lists</h2>
      <ul><li>one<li>two <b>bold</b><ul><li>nested</li></ul></ul>
      <ol><li>first</li><li>second</li></ol>
      <p>Para with <code>code</code> and <em> emphasis </em>.<p>Second para<br>next line
      <pre class="language-python">def f():
    return  1</pre>
      <table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>x|y</td></tr></table>
      <blockquote><p>Quoted</p></blockquote>
      <div hidden>secret</div><span style="display: none">gone</span><span aria-hidden="true">icon</span>
      <a href="#top">Top</a> <a href="javascript:void(0)">JS</a>
    </body></html>""", "https://h.example/")
    assert title == "The page"
    assert md == ("## Lists\n\n- one\n- two **bold**\n\n  - nested\n\n1. first\n2. second\n\n"
                  "Para with `code` and *emphasis* .\n\nSecond para\nnext line\n\n"
                  "```python\ndef f():\n    return  1\n```\n\n| A | B |\n| --- | --- |\n| 1 | x\\|y |\n\n"
                  "> Quoted\n\nTop JS")


def test_html_to_markdown_keeps_the_main_content():
    from mrouteagent.tools.html2md import html_to_markdown

    text = "Real content. " * 30
    _, md = html_to_markdown(f"""<body><header><a href="/">Site</a></header><aside>Related</aside>
      <main><h1>Article</h1><p>{text}</p></main><footer>Copyright</footer></body>""")
    assert md.startswith("# Article") and "Site" not in md and "Related" not in md and "Copyright" not in md
    # a <main> with too little in it is not trusted to be the content
    _, md = html_to_markdown("<body><p>Outside</p><main>tiny</main></body>")
    assert "Outside" in md and "tiny" in md
    # a page nested past the depth cap still converts
    _, md = html_to_markdown("<div>" * 2000 + "deep" + "</div>" * 2000)
    assert md == "deep"


def test_masked_secrets_keep_about_their_length():
    from mrouteagent.api import keep_or_replace, mask

    key = "tvly-dev-" + "a1b2c3d4" * 4  # 41 characters
    shown = mask(key)
    assert shown == "tvly-dev" + "•" * 24 + "c3d4" and len(shown) == 36
    assert mask("fc-0123456789abcdef") == "fc-0" + "•" * 11 + "cdef"  # 19 shown as 19: a quarter, at most 8, in front
    assert mask("short-secret") == "•" * 12 and mask("abc") == "•" * 8  # short ones show nothing
    assert mask("") == ""
    # the masked value, or the old "…" form from a page loaded before, means unchanged
    assert keep_or_replace(shown, key) == key and keep_or_replace("tvl…c3d4", key) == key
    assert keep_or_replace(" new-key ", key) == "new-key" and keep_or_replace("", key) == ""
