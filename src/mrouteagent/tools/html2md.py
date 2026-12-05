"""HTML to Markdown with the standard library only, for the key-free web tools.

Not a browser: no JavaScript runs, so a page that draws itself in script comes
back nearly empty. The parser is forgiving (unclosed tags, stray end tags) and
keeps what a model reads a page for: headings, paragraphs, lists, tables, code,
quotes and links. Scripts, styles, navigation, sidebars and footers are dropped,
and when the page marks its content with <main> or a single <article>, only that
part is kept.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from urllib.parse import urljoin

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param",
        "source", "track", "wbr"}
# Never rendered, contents included.
SKIP = {"script", "style", "noscript", "template", "svg", "canvas", "iframe", "object", "head",
        "button", "select", "textarea", "dialog", "math"}
# Page furniture, dropped wherever it appears.
CHROME = {"nav", "aside", "footer"}
BLOCK = {"p", "div", "section", "article", "main", "header", "figure", "figcaption", "address",
         "details", "summary", "form", "fieldset", "center", "body", "html", "dl", "caption"}
HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}
MAX_DEPTH = 150  # deeper elements are flattened into their ancestor; keeps rendering off the recursion limit
MIN_CONTENT = 200  # characters a <main>/<article> needs before the rest of the page is dropped for it

# Control characters that survive whitespace cleanup and are turned back at the
# end: list indentation, and the spaces and tabs inside <pre>.
_INDENT = "\x00"
_PRE_SPACE = "\x01"
_PRE_TAB = "\x02"


class Node:
    __slots__ = ("tag", "attrs", "children")

    def __init__(self, tag: str, attrs: dict):
        self.tag = tag
        self.attrs = attrs
        self.children: list[Node | str] = []


class _Builder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#root", {})
        self.stack = [self.root]

    def _close_to(self, tag: str, bounds: set[str]) -> None:
        """Close an open `tag` whose content a new sibling ends (<li> after <li>),
        without crossing an element in `bounds` (the list it belongs to)."""
        for i in range(len(self.stack) - 1, 0, -1):
            name = self.stack[i].tag
            if name in bounds:
                return
            if name == tag:
                del self.stack[i:]
                return

    def handle_starttag(self, tag, attrs):
        if tag == "li":
            self._close_to("li", {"ul", "ol", "menu"})
        elif tag in ("dt", "dd"):
            self._close_to("dt", {"dl"})
            self._close_to("dd", {"dl"})
        elif tag == "tr":
            self._close_to("tr", {"table"})
        elif tag in ("td", "th"):
            self._close_to("td", {"tr", "table"})
            self._close_to("th", {"tr", "table"})
        elif tag in ("thead", "tbody", "tfoot"):
            self._close_to("tr", {"table"})
        elif (tag == "p" or tag in BLOCK or tag in HEADINGS or tag in ("ul", "ol", "table", "pre", "blockquote", "hr")) \
                and self.stack[-1].tag == "p":
            self.stack.pop()
        node = Node(tag, {k: v or "" for k, v in attrs})
        self.stack[-1].children.append(node)
        if tag not in VOID and len(self.stack) < MAX_DEPTH:
            self.stack.append(node)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def parse(html: str) -> Node:
    builder = _Builder()
    try:
        builder.feed(html)
        builder.close()
    except Exception:  # HTMLParser can still trip on some malformed input; keep what was built
        pass
    return builder.root


def _hidden(node: Node) -> bool:
    a = node.attrs
    if "hidden" in a or a.get("aria-hidden") == "true" or a.get("role") in ("navigation", "banner", "contentinfo"):
        return True
    style = a.get("style", "").replace(" ", "").lower()
    return "display:none" in style or "visibility:hidden" in style


def _walk(node: Node):
    """Every element below `node`, depth first, skipping what is never rendered."""
    todo = list(reversed([c for c in node.children if isinstance(c, Node)]))
    while todo:
        n = todo.pop()
        if n.tag in SKIP or n.tag in CHROME or _hidden(n):
            continue
        yield n
        todo.extend(reversed([c for c in n.children if isinstance(c, Node)]))


def _text_len(node: Node) -> int:
    total, todo = 0, [node]
    while todo:
        n = todo.pop()
        for c in n.children:
            if isinstance(c, str):
                total += len(c.strip())
            elif c.tag not in SKIP and c.tag not in CHROME and not _hidden(c):
                todo.append(c)
    return total


def title_of(root: Node) -> str:
    todo = [root]
    while todo:
        n = todo.pop()
        for c in n.children:
            if isinstance(c, Node):
                if c.tag == "title":
                    return re.sub(r"\s+", " ", "".join(x for x in c.children if isinstance(x, str))).strip()
                if c.tag != "body":
                    todo.append(c)
    return ""


def content_root(root: Node) -> Node:
    """<main> (or role=main) when it holds the content, else a lone <article>, else the whole page."""
    mains, articles = [], []
    for n in _walk(root):
        if n.tag == "main" or n.attrs.get("role") == "main":
            mains.append(n)
        elif n.tag == "article":
            articles.append(n)
    for n in mains:
        if _text_len(n) >= MIN_CONTENT:
            return n
    if len(articles) == 1 and _text_len(articles[0]) >= MIN_CONTENT:
        return articles[0]
    return root


class _Renderer:
    def __init__(self, base_url: str):
        self.base_url = base_url

    def children(self, node: Node, pre: bool = False) -> str:
        out = []
        for c in node.children:
            if isinstance(c, str):
                out.append(c.replace("\r", "").replace(" ", _PRE_SPACE).replace("\t", _PRE_TAB) if pre
                           else re.sub(r"\s+", " ", c))
            else:
                out.append(self.node(c, pre))
        return "".join(out)

    def node(self, n: Node, pre: bool = False) -> str:
        tag = n.tag
        if tag in SKIP or tag in CHROME or _hidden(n):
            return ""
        if pre:  # inside <pre>: text only, line breaks kept
            return "\n" if tag == "br" else self.children(n, True)
        if tag == "br":
            return "\n"
        if tag == "hr":
            return "\n\n---\n\n"
        if tag == "img":
            return ""
        if tag in HEADINGS:
            text = _one_line(self.children(n))
            return f"\n\n{'#' * HEADINGS[tag]} {text}\n\n" if text else ""
        if tag == "pre":
            code = self.children(n, True).strip("\n")
            fence = "````" if "```" in code else "```"
            return f"\n\n{fence}{_language(n)}\n{code}\n{fence}\n\n" if code.strip(_PRE_SPACE + _PRE_TAB + "\n") else ""
        if tag in ("ul", "ol", "menu"):
            return self.list(n, ordered=tag == "ol")
        if tag == "li":  # outside a list
            return f"\n\n{self.children(n).strip()}\n\n"
        if tag == "table":
            return self.table(n)
        if tag == "blockquote":
            inner = _tidy(self.children(n))
            return "\n\n" + "\n".join("> " + line if line else ">" for line in inner.split("\n")) + "\n\n" if inner else ""
        if tag == "dt":
            text = _one_line(self.children(n))
            return f"\n\n**{text}**\n" if text else ""
        if tag == "dd":
            return f"\n{self.children(n).strip()}\n\n"
        if tag in BLOCK or tag in ("tr", "td", "th", "tbody", "thead", "tfoot"):
            inner = self.children(n).strip()
            return f"\n\n{inner}\n\n" if inner else ""
        if tag == "a":
            return self.link(n)
        if tag in ("strong", "b"):
            return _wrap(self.children(n), "**")
        if tag in ("em", "i"):
            return _wrap(self.children(n), "*")
        if tag == "code" or tag == "kbd" or tag == "samp":
            text = self.children(n)
            return _wrap(text, "``" if "`" in text else "`")
        return self.children(n)

    def link(self, n: Node) -> str:
        text = self.children(n)
        href = n.attrs.get("href", "").strip()
        label = _one_line(text)
        if "hreflang" in n.attrs:  # a language switcher: the same page in other languages
            return ""
        if not label or not href or href.startswith(("#", "javascript:", "mailto:", "tel:", "data:")):
            return text
        url = urljoin(self.base_url, href) if self.base_url else href
        if "\n" in text.strip():  # a link around blocks (a card): keep the blocks, put the address after them
            return f"{text.rstrip()}\n<{url}>\n\n"
        lead, trail = text[: len(text) - len(text.lstrip())], text[len(text.rstrip()):]
        return f"{lead}[{label.replace('[', '(').replace(']', ')')}]({url.replace(' ', '%20').replace(')', '%29')}){trail}"

    def list(self, n: Node, ordered: bool) -> str:
        items, number = [], 1
        for c in n.children:
            if isinstance(c, str):
                if c.strip():  # loose text directly in the list
                    items.append("- " + re.sub(r"\s+", " ", c).strip())
                continue
            if c.tag != "li":
                body = self.node(c).strip()
                if body:
                    items.append(body)
                continue
            if _hidden(c):
                continue
            body = _tidy(self.children(c))
            if not body:
                continue
            marker = f"{number}. " if ordered else "- "
            number += 1
            pad = _INDENT * len(marker)
            lines = body.split("\n") if body else [""]
            items.append(marker + lines[0] + "".join("\n" + (pad + line if line else "") for line in lines[1:]))
        return "\n\n" + "\n".join(items) + "\n\n" if items else ""

    def table(self, n: Node) -> str:
        rows: list[list[str]] = []
        nested = False
        for r in self._rows(n):
            cells = []
            for c in r.children:
                if isinstance(c, Node) and c.tag in ("td", "th") and not _hidden(c):
                    if any(d.tag == "table" for d in _walk(c)):
                        nested = True
                    cells.append(c)
            if cells:
                rows.append(cells)
        if not rows:
            return ""
        if nested or max(len(r) for r in rows) == 1:  # a layout table, not data: one block per cell
            return "\n\n".join("\n\n" + self.children(c).strip() + "\n\n" for r in rows for c in r)
        text_rows = [[_one_line(self.children(c)).replace("|", "\\|") for c in r] for r in rows]
        width = max(len(r) for r in text_rows)
        text_rows = [r + [""] * (width - len(r)) for r in text_rows]
        lines = ["| " + " | ".join(text_rows[0]) + " |", "|" + " --- |" * width]
        lines += ["| " + " | ".join(r) + " |" for r in text_rows[1:]]
        caption = next((c for c in n.children if isinstance(c, Node) and c.tag == "caption"), None)
        head = _one_line(self.children(caption)) + "\n\n" if caption is not None else ""
        return "\n\n" + head + "\n".join(lines) + "\n\n"

    def _rows(self, table: Node):
        for c in table.children:
            if not isinstance(c, Node):
                continue
            if c.tag == "tr":
                yield c
            elif c.tag in ("thead", "tbody", "tfoot"):
                yield from (r for r in c.children if isinstance(r, Node) and r.tag == "tr")


def _language(pre: Node) -> str:
    """The language a <pre> (or its <code>) names in a language-xxx / lang-xxx class."""
    for n in (pre, *(c for c in pre.children if isinstance(c, Node) and c.tag == "code")):
        m = re.search(r"\b(?:language|lang)-([\w+#-]+)", n.attrs.get("class", ""))
        if m:
            return m.group(1)
    return ""


def _one_line(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace(_INDENT, " ")).strip()


def _wrap(text: str, mark: str) -> str:
    core = text.strip()
    if not core or "\n" in core:
        return text
    lead, trail = text[: len(text) - len(text.lstrip())], text[len(text.rstrip()):]
    return f"{lead}{mark}{core}{mark}{trail}"


def _tidy(text: str) -> str:
    """Trim the spaces around line breaks and squeeze blank lines; protected indentation stays."""
    text = re.sub(r"[ \t\r\f\v]*\n[ \t\r\f\v]*", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def html_to_markdown(html: str, base_url: str = "") -> tuple[str, str]:
    """(title, markdown) of a page."""
    root = parse(html)
    content = content_root(root)
    renderer = _Renderer(base_url)
    body = _tidy(renderer.children(root) if content is root else renderer.node(content))
    body = re.sub(r"[ ]{2,}", " ", body)
    return title_of(root), body.replace(_INDENT, " ").replace(_PRE_SPACE, " ").replace(_PRE_TAB, "\t")
