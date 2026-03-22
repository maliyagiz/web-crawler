"""
Language-native HTML parser using html.parser.HTMLParser.
Extracts links, page title, and visible text from raw HTML.
"""

from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse, parse_qs, unquote


_INVISIBLE_TAGS = frozenset({
    "script", "style", "noscript",
})

_BLOCK_TAGS = frozenset({
    "p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6",
    "tr", "td", "th", "blockquote", "pre", "hr", "section", "article",
    "header", "footer", "nav", "main", "aside", "figure", "figcaption",
})


class _PageParser(HTMLParser):
    """Single-pass parser that collects links, title, and visible text."""

    def __init__(self, base_url: str):
        super().__init__()
        self.base_url = base_url
        self.links: list[str] = []
        self.title = ""
        self._in_title = False
        self._ignore_depth = 0
        self._text_parts: list[str] = []

    # ------------------------------------------------------------------
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]):
        tag = tag.lower()

        if tag in _INVISIBLE_TAGS:
            self._ignore_depth += 1

        if tag == "title" and self._ignore_depth == 0:
            self._in_title = True

        if tag in _BLOCK_TAGS:
            self._text_parts.append(" ")

        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self._add_link(href)

    def handle_endtag(self, tag: str):
        tag = tag.lower()
        if tag in _INVISIBLE_TAGS:
            self._ignore_depth = max(0, self._ignore_depth - 1)
        if tag == "title":
            self._in_title = False

    def handle_data(self, data: str):
        if self._in_title:
            self.title += data
        if self._ignore_depth == 0:
            self._text_parts.append(data)

    # ------------------------------------------------------------------
    def _add_link(self, href: str):
        href = href.strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            return
        absolute = urljoin(self.base_url, href)
        parsed = urlparse(absolute)
        if parsed.scheme in ("http", "https"):
            if self._should_skip_link(parsed):
                return
            clean = parsed._replace(fragment="").geturl()
            self.links.append(clean)

    def _should_skip_link(self, parsed) -> bool:
        """Skip known non-content links that create crawler noise."""
        query = parse_qs(parsed.query)
        decoded_path = unquote(parsed.path).lower()

        if parsed.path.startswith("/w/index.php"):
            return True
        if any(key in query for key in ("action", "veaction", "returnto", "redlink")):
            return True
        if any(
            marker in decoded_path
            for marker in (
                "/wiki/vikipedi:",
                "/wiki/özel:",
                "/wiki/special:",
                "/wiki/help:",
                "/wiki/template:",
                "/wiki/file:",
                "/wiki/dosya:",
                "/wiki/category:",
                "/wiki/kategori:",
            )
        ):
            return True
        return False

    def get_text(self) -> str:
        raw = " ".join(self._text_parts)
        return " ".join(raw.split())


def parse_html(html: str, base_url: str) -> tuple[str, str, list[str]]:
    """
    Parse *html* fetched from *base_url*.

    Returns (title, visible_text, [absolute_links]).
    """
    parser = _PageParser(base_url)
    try:
        parser.feed(html)
    except Exception:
        pass
    return parser.title.strip(), parser.get_text(), parser.links
