"""Wikipedia API integration, lxml allowlist sanitization, priority pooling, and byte-capped cache."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import time
import zlib
from collections import OrderedDict, deque
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Generic, TypeVar
from urllib.parse import quote, unquote, urlparse

import httpx
import tinycss2
from tinycss2 import ast as css_ast

from app.metrics import ArticleTiming

if TYPE_CHECKING:
    from lxml.etree import Element

APP_NAME = "WikiRace/1.0"
APP_URL = "https://github.com/GouthamSreekumar/WikiRace"
DEFAULT_WIKI_CONTACT = "contact@wikirace.local"


def build_user_agent(contact: str | None = None) -> str:
    """Build a Wikimedia-friendly User-Agent with the app name and configurable contact."""
    resolved = (
        contact if contact is not None else os.environ.get("WIKI_CONTACT", DEFAULT_WIKI_CONTACT)
    ).strip()
    if not resolved:
        resolved = DEFAULT_WIKI_CONTACT
    return f"{APP_NAME} ({APP_URL}; {resolved})"


USER_AGENT = build_user_agent()
WIKI_API_URL = "https://en.wikipedia.org/w/api.php"
WIKI_REST_HTML_URL = "https://en.wikipedia.org/api/rest_v1/page/html/{slug}"
WIKI_REST_SUMMARY_URL = "https://en.wikipedia.org/api/rest_v1/page/summary/{slug}"

DEFAULT_CACHE_MAX_BYTES = int(os.environ.get("ARTICLE_CACHE_MAX_BYTES", str(150 * 1024 * 1024)))
DEFAULT_CACHE_TTL_SECONDS = float(os.environ.get("ARTICLE_CACHE_TTL_SECONDS", str(6 * 3600)))
DEFAULT_META_CACHE_MAXSIZE = 1000
DEFAULT_WIKI_CONCURRENCY = 6
MIN_RANDOM_OUTGOING_LINKS = 15
MIN_END_INCOMING_LINKS = 5
MAX_RANDOM_ATTEMPTS = 5

NON_MAIN_NAMESPACES: frozenset[str] = frozenset(
    {
        "file",
        "image",
        "category",
        "special",
        "help",
        "wikipedia",
        "wp",
        "project",
        "template",
        "portal",
        "talk",
        "user",
        "draft",
        "module",
        "mediawiki",
        "timedtext",
        "book",
        "media",
        "gadget",
        "gadget definition",
        "education program",
        "topic",
        "mos",
    }
)

LIST_TITLE_PREFIXES: tuple[str, ...] = (
    "list of ",
    "lists of ",
    "index of ",
    "outline of ",
    "timeline of ",
)

DECOMPOSE_TAGS: frozenset[str] = frozenset(
    {
        "script",
        "noscript",
        "iframe",
        "object",
        "embed",
        "form",
        "input",
        "button",
        "textarea",
        "select",
        "option",
        "meta",
        "base",
        "canvas",
        "audio",
        "video",
        "svg",
        "map",
        "area",
    }
)

ALLOWED_TAGS: frozenset[str] = frozenset(
    {
        "a",
        "abbr",
        "article",
        "aside",
        "b",
        "bdi",
        "bdo",
        "blockquote",
        "br",
        "caption",
        "cite",
        "code",
        "col",
        "colgroup",
        "data",
        "dd",
        "del",
        "details",
        "dfn",
        "div",
        "dl",
        "dt",
        "em",
        "figcaption",
        "figure",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "hr",
        "i",
        "img",
        "ins",
        "kbd",
        "li",
        "mark",
        "ol",
        "p",
        "pre",
        "q",
        "rp",
        "rt",
        "ruby",
        "s",
        "samp",
        "section",
        "small",
        "span",
        "strong",
        "style",
        "sub",
        "summary",
        "sup",
        "table",
        "tbody",
        "td",
        "tfoot",
        "th",
        "thead",
        "time",
        "tr",
        "u",
        "ul",
        "var",
        "wbr",
    }
)

GLOBAL_ALLOWED_ATTRS: frozenset[str] = frozenset(
    {
        "class",
        "id",
        "title",
        "dir",
        "lang",
        "style",
        "role",
        "typeof",
        "aria-label",
        "aria-labelledby",
        "aria-hidden",
    }
)

TAG_ALLOWED_ATTRS: dict[str, frozenset[str]] = {
    "a": frozenset(
        {"href", "class", "title", "rel", "data-wiki-title", "data-wiki-anchor", "data-disabled", "data-link-kind"}
    ),
    "img": frozenset(
        {"src", "srcset", "alt", "title", "width", "height", "class", "loading", "decoding"}
    ),
    "style": frozenset({"data-mw-deduplicate"}),
    "td": frozenset({"colspan", "rowspan", "headers", "scope"}),
    "th": frozenset({"colspan", "rowspan", "headers", "scope"}),
    "col": frozenset({"span"}),
    "colgroup": frozenset({"span"}),
    "ol": frozenset({"start", "type", "reversed"}),
    "time": frozenset({"datetime"}),
}

_DISALLOWED_CSS_FUNCTIONS: frozenset[str] = frozenset(
    {"url", "expression", "image-set", "-webkit-image-set"}
)
_DISALLOWED_CSS_PROPERTIES: frozenset[str] = frozenset(
    {"behavior", "-moz-binding", "binding"}
)
_SAFE_CSS_AT_RULES: frozenset[str] = frozenset({"media", "supports"})
_CSS_ENDSTYLE_RE = re.compile(r"</\s*style", re.IGNORECASE)
_MW_AUTO_ID_RE = re.compile(r"^mw[A-Za-z0-9_-]{2,6}$")
_HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_DECOMPOSE_EDIT_CLASSES = frozenset({"mw-editsection", "mw-editsection-bracket", "mw-empty-elt"})
_IGNORED_TOC_ANCESTOR_CLASSES = frozenset(
    {"infobox", "navbox", "mw-collapsed", "collapsed"}
)


class WikiError(Exception):
    """Raised when Wikipedia API calls fail or return unusable data."""


class WikiInvalidNamespaceError(WikiError):
    """Raised when a title belongs to a non-main Wikipedia namespace."""


@dataclass(frozen=True, slots=True)
class CachedArticle:
    """Decompressed sanitized Wikipedia article ready for serving."""

    canonical_title: str
    html: str
    links: frozenset[str]
    stylesheets: tuple[str, ...] = ()
    toc: tuple[tuple[str, int, str], ...] = ()


@dataclass(frozen=True, slots=True)
class TargetSummary:
    """Lightweight Wikipedia REST summary metadata for a race target."""

    title: str
    description: str | None = None
    extract: str | None = None
    thumbnail_url: str | None = None


@dataclass(frozen=True, slots=True)
class _CompressedArticleEntry:
    """Compact zlib-compressed cache entry stored in ByteTTLLRUCache."""

    canonical_title: str
    compressed_html: bytes
    links: frozenset[str]
    stylesheets: tuple[str, ...]
    toc: tuple[tuple[str, int, str], ...]
    byte_size: int

    def decompress(self) -> CachedArticle:
        html = zlib.decompress(self.compressed_html).decode("utf-8")
        return CachedArticle(
            canonical_title=self.canonical_title,
            html=html,
            links=self.links,
            stylesheets=self.stylesheets,
            toc=self.toc,
        )


T = TypeVar("T")


class TTLLRUCache(Generic[T]):
    """In-memory entry-count LRU cache with TTL expiration (for redirects/backlinks)."""

    def __init__(
        self,
        maxsize: int = DEFAULT_META_CACHE_MAXSIZE,
        ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS,
    ) -> None:
        self._maxsize = maxsize
        self._ttl_seconds = ttl_seconds
        self._data: OrderedDict[str, tuple[float, T]] = OrderedDict()

    def get(self, key: str) -> T | None:
        entry = self._data.get(key)
        if entry is None:
            return None
        expires_at, value = entry
        if time.monotonic() >= expires_at:
            self._data.pop(key, None)
            return None
        self._data.move_to_end(key)
        return value

    def set(self, key: str, value: T) -> None:
        expires_at = time.monotonic() + self._ttl_seconds
        if key in self._data:
            self._data.move_to_end(key)
        self._data[key] = (expires_at, value)
        while len(self._data) > self._maxsize:
            self._data.popitem(last=False)

    def clear(self) -> None:
        self._data.clear()

    def __len__(self) -> int:
        return len(self._data)


class ByteTTLLRUCache:
    """Byte-capped LRU cache with TTL expiration storing compressed articles."""

    def __init__(
        self,
        max_bytes: int = DEFAULT_CACHE_MAX_BYTES,
        ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS,
    ) -> None:
        self.max_bytes = max(1, max_bytes)
        self.ttl_seconds = ttl_seconds
        self._data: OrderedDict[str, tuple[float, _CompressedArticleEntry]] = OrderedDict()
        self.total_bytes: int = 0

    def get_entry(self, key: str) -> _CompressedArticleEntry | None:
        """Return compressed cache entry without decompressing HTML."""
        item = self._data.get(key)
        if item is None:
            return None
        expires_at, entry = item
        if time.monotonic() >= expires_at:
            self._remove_key(key)
            return None
        self._data.move_to_end(key)
        return entry

    def get(self, key: str) -> CachedArticle | None:
        entry = self.get_entry(key)
        if entry is None:
            return None
        return entry.decompress()

    def set(self, key: str, article: CachedArticle) -> None:
        compressed = zlib.compress(article.html.encode("utf-8"), level=6)
        links_bytes = sum(len(lnk.encode("utf-8")) + 16 for lnk in article.links)
        styles_bytes = sum(len(s.encode("utf-8")) for s in article.stylesheets)
        byte_size = len(compressed) + links_bytes + styles_bytes + len(key.encode("utf-8")) + 128

        if byte_size > self.max_bytes:
            # Single entry exceeds entire cache budget; do not evict everything for it.
            return

        if key in self._data:
            self._remove_key(key)

        entry = _CompressedArticleEntry(
            canonical_title=article.canonical_title,
            compressed_html=compressed,
            links=article.links,
            stylesheets=article.stylesheets,
            toc=article.toc,
            byte_size=byte_size,
        )
        expires_at = time.monotonic() + self.ttl_seconds
        self._data[key] = (expires_at, entry)
        self.total_bytes += byte_size

        while self.total_bytes > self.max_bytes and self._data:
            _, (_, evicted) = self._data.popitem(last=False)
            self.total_bytes -= evicted.byte_size

    def _remove_key(self, key: str) -> None:
        removed = self._data.pop(key, None)
        if removed is not None:
            _, entry = removed
            self.total_bytes = max(0, self.total_bytes - entry.byte_size)

    def clear(self) -> None:
        self._data.clear()
        self.total_bytes = 0

    def __len__(self) -> int:
        return len(self._data)


class PrioritySemaphore:
    """Asyncio semaphore giving priority=True (real moves) precedence over prefetches."""

    def __init__(self, limit: int = DEFAULT_WIKI_CONCURRENCY) -> None:
        self._available = limit
        self._high_waiters: deque[asyncio.Future[None]] = deque()
        self._low_waiters: deque[asyncio.Future[None]] = deque()

    @contextlib.asynccontextmanager
    async def slot(self, priority: bool = True) -> AsyncIterator[None]:
        await self.acquire(priority=priority)
        try:
            yield
        finally:
            self.release()

    async def acquire(self, priority: bool = True) -> None:
        if self._available > 0:
            self._available -= 1
            return
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[None] = loop.create_future()
        queue = self._high_waiters if priority else self._low_waiters
        queue.append(fut)
        try:
            await fut
        except BaseException:
            if fut in queue:
                queue.remove(fut)
            if fut.done() and not fut.cancelled():
                self.release()
            raise

    def release(self) -> None:
        while self._high_waiters:
            fut = self._high_waiters.popleft()
            if not fut.done():
                fut.set_result(None)
                return
        while self._low_waiters:
            fut = self._low_waiters.popleft()
            if not fut.done():
                fut.set_result(None)
                return
        self._available += 1


def normalize_title(raw: str) -> str:
    """Normalize a Wikipedia article title consistently across the app."""
    if not raw:
        return ""
    without_fragment = raw.split("#", 1)[0]
    decoded = unquote(without_fragment)
    cleaned = " ".join(decoded.replace("_", " ").split()).strip()
    if not cleaned:
        return ""
    return cleaned[0].upper() + cleaned[1:]


def title_to_slug(title: str) -> str:
    """Convert a normalized Wikipedia title into a URL-encoded REST API slug."""
    normalized = normalize_title(title)
    slug = normalized.replace(" ", "_")
    return quote(slug, safe="")


def has_disallowed_namespace(title: str) -> bool:
    """Return True if the title uses a non-main Wikipedia namespace prefix."""
    cleaned = normalize_title(title)
    if ":" not in cleaned:
        return False
    prefix = cleaned.split(":", 1)[0].strip().lower()
    if prefix in NON_MAIN_NAMESPACES:
        return True
    if prefix.endswith(" talk"):
        return True
    return False


def is_obvious_list_title(title: str) -> bool:
    """Return True for obvious Wikipedia list/index/outline pages."""
    lowered = normalize_title(title).lower()
    return lowered.startswith(LIST_TITLE_PREFIXES)


_WIKI_MAP_HOST = "maps.wikimedia.org"
_WIKI_MAP_PATH_PREFIX = "/img/"
_SRCSET_SPLIT_RE = re.compile(r",\s+|,(?=(?:https?:)?//)")


def normalize_wiki_map_url(raw_url: str) -> str | None:
    """Validate and return a canonical https://maps.wikimedia.org/img/... URL, or None."""
    candidate = raw_url.strip()
    if not candidate or len(candidate) > 2048 or any(ch.isspace() for ch in candidate):
        return None
    parsed = urlparse(candidate)
    if (
        parsed.scheme != "https"
        or parsed.netloc.lower() != _WIKI_MAP_HOST
        or not parsed.path.startswith(_WIKI_MAP_PATH_PREFIX)
        or ".." in parsed.path
    ):
        return None
    return candidate


def _rewrite_image_url(raw_url: str) -> str | None:
    """Upgrade protocol-relative or Wikipedia-relative image URLs to https."""
    url = raw_url.strip()
    if not url:
        return None
    if url.startswith("//"):
        resolved = f"https:{url}"
    elif url.startswith("/"):
        resolved = f"https://en.wikipedia.org{url}"
    elif url.startswith("https://"):
        resolved = url
    elif url.startswith("http://"):
        resolved = "https://" + url[len("http://") :]
    else:
        return None
    map_url = normalize_wiki_map_url(resolved)
    if map_url is not None:
        return f"/api/wiki/map?url={quote(map_url, safe='')}"
    return resolved


def _rewrite_srcset(raw_srcset: str) -> str | None:
    """Upgrade all URLs inside an image srcset attribute while preserving URL commas."""
    rewritten: list[str] = []
    for candidate in _SRCSET_SPLIT_RE.split(raw_srcset.strip()):
        parts = candidate.strip().split()
        if not parts:
            continue
        safe_url = _rewrite_image_url(parts[0])
        if not safe_url:
            continue
        rewritten.append(" ".join([safe_url, *parts[1:]]))
    return ", ".join(rewritten) if rewritten else None


def _rewrite_stylesheet_url(raw_href: str) -> str | None:
    """Normalize Wikipedia head stylesheet URLs to absolute https://en.wikipedia.org URLs."""
    href = raw_href.strip()
    if not href:
        return None
    if href.startswith("//"):
        absolute = f"https:{href}"
    elif href.startswith("/"):
        absolute = f"https://en.wikipedia.org{href}"
    elif href.startswith("http://"):
        absolute = "https://" + href[len("http://") :]
    elif href.startswith("https://"):
        absolute = href
    else:
        return None

    parsed = urlparse(absolute)
    host = parsed.netloc.lower()
    if host == "en.wikipedia.org" or host.endswith(".wikipedia.org") or host.endswith(".wikimedia.org"):
        return absolute
    return None


def extract_article_title_from_href(href: str) -> tuple[str | None, str | None]:
    """Parse an HTML anchor href into a normalized main-namespace title."""
    if not href:
        return None, "empty"
    href_stripped = href.strip()
    if not href_stripped or href_stripped.startswith("#"):
        return None, "anchor"

    lowered = href_stripped.lower()
    if lowered.startswith(("javascript:", "mailto:", "tel:", "data:")):
        return None, "scheme"

    if "action=edit" in lowered or "veaction=edit" in lowered or "redlink=1" in lowered:
        return None, "edit_or_redlink"

    path_part = ""
    if href_stripped.startswith("./"):
        path_part = href_stripped[2:]
    elif href_stripped.startswith("/wiki/"):
        path_part = href_stripped[len("/wiki/") :]
    else:
        parsed = urlparse(href_stripped)
        if parsed.scheme in ("http", "https", "") and parsed.netloc:
            if parsed.netloc.lower() != "en.wikipedia.org":
                return None, "external"
            if not parsed.path.startswith("/wiki/"):
                return None, "non_wiki_path"
            path_part = parsed.path[len("/wiki/") :]
        else:
            return None, "external"

    if "?" in path_part:
        path_part, query_part = path_part.split("?", 1)
        if "redlink=1" in query_part.lower() or "action=edit" in query_part.lower():
            return None, "edit_or_redlink"

    title = normalize_title(path_part)
    if not title:
        return None, "empty"
    if has_disallowed_namespace(title):
        return None, "invalid_namespace"
    return title, None


def _css_tokens_are_safe(tokens: list[css_ast.Node]) -> bool:
    """Recursively verify tinycss2 component tokens contain no url(), scripts, or parse errors."""
    for node in tokens:
        if isinstance(node, css_ast.ParseError):
            return False
        if isinstance(node, css_ast.URLToken):
            return False
        if isinstance(node, css_ast.FunctionBlock):
            if node.lower_name in _DISALLOWED_CSS_FUNCTIONS or "url" in node.lower_name:
                return False
            if not _css_tokens_are_safe(node.arguments):
                return False
            continue
        if isinstance(
            node,
            (css_ast.ParenthesesBlock, css_ast.SquareBracketsBlock, css_ast.CurlyBracketsBlock),
        ):
            if not _css_tokens_are_safe(node.content):
                return False
            continue
        if isinstance(node, (css_ast.StringToken, css_ast.IdentToken)):
            val = node.value.lower()
            if (
                "javascript:" in val
                or "vbscript:" in val
                or "expression(" in val
                or _CSS_ENDSTYLE_RE.search(val)
            ):
                return False
    return True


def _sanitize_css_declaration_list(tokens: list[css_ast.Node] | str) -> str:
    """Parse declarations with tinycss2 and drop unsafe properties, values, and parse errors."""
    parsed = tinycss2.parse_declaration_list(
        tokens, skip_comments=True, skip_whitespace=True
    )
    safe_parts: list[str] = []
    for item in parsed:
        if not isinstance(item, css_ast.Declaration):
            continue
        if item.lower_name in _DISALLOWED_CSS_PROPERTIES:
            continue
        if not _css_tokens_are_safe(item.value):
            continue
        serialized = tinycss2.serialize([item]).strip().rstrip(";").strip()
        if not serialized or _CSS_ENDSTYLE_RE.search(serialized):
            continue
        safe_parts.append(serialized)
    return ";".join(safe_parts)


def _sanitize_css_rule_nodes(rules: list[css_ast.Node]) -> str:
    """Recursively sanitize qualified CSS rules and safe @media/@supports blocks."""
    safe_rules: list[str] = []
    for rule in rules:
        if isinstance(rule, css_ast.QualifiedRule):
            if not _css_tokens_are_safe(rule.prelude):
                continue
            prelude = tinycss2.serialize(rule.prelude).strip()
            body = _sanitize_css_declaration_list(rule.content)
            if prelude and body and not _CSS_ENDSTYLE_RE.search(prelude):
                safe_rules.append(f"{prelude}{{{body}}}")
        elif isinstance(rule, css_ast.AtRule):
            if rule.lower_at_keyword not in _SAFE_CSS_AT_RULES or rule.content is None:
                continue
            if not _css_tokens_are_safe(rule.prelude):
                continue
            prelude = tinycss2.serialize(rule.prelude).strip()
            inner_nodes = tinycss2.parse_rule_list(
                rule.content, skip_comments=True, skip_whitespace=True
            )
            inner_css = _sanitize_css_rule_nodes(inner_nodes)
            if prelude and inner_css and not _CSS_ENDSTYLE_RE.search(prelude):
                safe_rules.append(f"@{rule.lower_at_keyword} {prelude}{{{inner_css}}}")
    return "\n".join(safe_rules)


def _sanitize_css(css_text: str) -> str:
    """Parse and sanitize a <style> block via tinycss2, blocking @import, url(), and expressions."""
    if not css_text or not css_text.strip():
        return ""
    rules = tinycss2.parse_stylesheet(
        css_text, skip_comments=True, skip_whitespace=True
    )
    return _sanitize_css_rule_nodes(rules)


def _sanitize_inline_style(style_text: str) -> str:
    """Parse and sanitize an inline style attribute via tinycss2 while preserving safe layout rules."""
    if not style_text or not style_text.strip():
        return ""
    return _sanitize_css_declaration_list(style_text)


def _filter_lxml_attributes(el: Element) -> None:
    """Strip disallowed, empty, and unused Parsoid auto-id attributes on an lxml element."""
    tag = el.tag
    if tag == "style":
        allowed = TAG_ALLOWED_ATTRS["style"]
        for attr_name in list(el.attrib.keys()):
            if attr_name not in allowed or not el.attrib[attr_name]:
                del el.attrib[attr_name]
        return

    extra = TAG_ALLOWED_ATTRS.get(tag, ())
    for attr_name in list(el.attrib.keys()):
        if attr_name not in GLOBAL_ALLOWED_ATTRS and attr_name not in extra:
            del el.attrib[attr_name]
            continue
        val = el.attrib[attr_name]
        if not val or not val.strip():
            del el.attrib[attr_name]
            continue
        if attr_name == "id" and tag not in _HEADING_TAGS and _MW_AUTO_ID_RE.match(val):
            del el.attrib[attr_name]
            continue
        if attr_name == "style":
            safe_style = _sanitize_inline_style(val)
            if safe_style:
                el.attrib["style"] = safe_style
            else:
                del el.attrib["style"]


def _has_ancestor_with_class(el: Element, class_names: frozenset[str], also_table: bool = False) -> bool:
    """Walk parent pointers to check if an element sits inside a given container."""
    parent = el.getparent()
    while parent is not None:
        if also_table and parent.tag == "table":
            return True
        cls_attr = parent.get("class")
        if cls_attr:
            for c in cls_attr.split():
                if c in class_names:
                    return True
        parent = parent.getparent()
    return False


def _extract_head_metadata(doc: Element, fallback_title: str) -> tuple[str, tuple[str, ...]]:
    """Extract canonical title and absolute Wikipedia stylesheet URLs from <head>."""
    canonical = ""
    stylesheets: list[str] = []
    seen_css: set[str] = set()

    head = doc.find("head")
    if head is not None:
        for link in head.iter("link"):
            rels = {r.lower() for r in (link.get("rel") or "").split()}
            href = link.get("href") or ""
            if "dc:isversionof" in rels and "/wiki/" in href:
                slug = href.split("/wiki/", 1)[1]
                parsed = normalize_title(slug)
                if parsed:
                    canonical = parsed
            elif "stylesheet" in rels and href:
                safe_url = _rewrite_stylesheet_url(href)
                if safe_url and safe_url not in seen_css:
                    seen_css.add(safe_url)
                    stylesheets.append(safe_url)
        if not canonical:
            title_el = head.find("title")
            if title_el is not None and title_el.text:
                canonical = normalize_title(title_el.text)

    if not canonical:
        canonical = normalize_title(fallback_title)
    return canonical, tuple(stylesheets)


def sanitize_article_document(
    raw_html: str,
    fallback_title: str = "",
    timing: ArticleTiming | None = None,
) -> tuple[str, str, frozenset[str], tuple[str, ...]]:
    """Sanitize Wikipedia REST HTML with lxml, preserving navboxes and TemplateStyles."""
    from lxml import html as lxml_html

    t_parse_start = time.perf_counter()
    parser = lxml_html.HTMLParser(encoding="utf-8", remove_comments=True)
    raw_bytes = raw_html.encode("utf-8") if isinstance(raw_html, str) else raw_html
    if not raw_bytes.strip():
        return normalize_title(fallback_title), "", frozenset(), ()

    doc = lxml_html.fromstring(raw_bytes, parser=parser)
    canonical_title, stylesheets = _extract_head_metadata(doc, fallback_title)

    body = doc.find("body")
    root = body if body is not None else doc

    # 1. Drop unsafe elements and edit/empty markers.
    to_drop: list[Element] = []
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        if el.tag in DECOMPOSE_TAGS:
            to_drop.append(el)
            continue
        cls_attr = el.get("class")
        if cls_attr and any(c in _DECOMPOSE_EDIT_CLASSES for c in cls_attr.split()):
            to_drop.append(el)
    for el in to_drop:
        if el.getparent() is not None:
            el.drop_tree()

    # 2. Sanitize <style> tags and resolve Parsoid TemplateStyles <link> tags.
    dedup_styles: dict[str, str] = {}
    for style_el in list(root.iter("style")):
        clean_css = _sanitize_css(style_el.text or "")
        style_el.text = clean_css
        dedup_key = style_el.get("data-mw-deduplicate")
        if dedup_key and dedup_key not in dedup_styles:
            dedup_styles[dedup_key] = clean_css
        _filter_lxml_attributes(style_el)

    for link_el in list(root.iter("link")):
        if link_el.getparent() is None:
            continue
        rels = {r.lower() for r in (link_el.get("rel") or "").split()}
        href = link_el.get("href") or ""
        if "mw-deduplicated-inline-style" in rels and href.startswith("mw-data:"):
            key_str = href[len("mw-data:") :]
            if key_str in dedup_styles:
                cloned = lxml_html.Element("style")
                cloned.set("data-mw-deduplicate", key_str)
                cloned.text = dedup_styles[key_str]
                link_el.getparent().replace(link_el, cloned)
                continue
        link_el.drop_tree()

    # 3. Walk elements to unwrap disallowed tags, rewrite links/images, and filter attributes.
    # Snapshot list because drop_tag() mutates tree structure.
    non_infobox_img_count = 0
    for el in list(root.iter()):
        if el is root or not isinstance(el.tag, str) or el.getparent() is None:
            continue

        if el.tag not in ALLOWED_TAGS:
            el.drop_tag()
            continue

        if el.tag == "a":
            cls_attr = el.get("class") or ""
            classes = set(cls_attr.split()) if cls_attr else set()
            href = el.get("href") or ""
            is_redlink = "new" in classes or "redlink=1" in href.lower()
            is_external = "external" in classes or "extiw" in classes

            el.attrib.clear()
            stripped_href = href.strip()
            if stripped_href.startswith("#") and not is_redlink and not is_external:
                el.set("href", stripped_href)
                el.set("class", "wiki-anchor-link")
                el.set("data-wiki-anchor", stripped_href[1:])
                continue

            if is_redlink or is_external:
                target_title = None
                reason = "external" if is_external else "redlink"
            else:
                target_title, reason = extract_article_title_from_href(href)

            if target_title:
                el.set("href", "#w")
                el.set("class", "wiki-link")
                el.set("data-wiki-title", target_title)
            elif reason in ("external", "scheme"):
                el.set("href", "#external")
                el.set("class", "wiki-disabled-link wiki-external-link")
                el.set("data-disabled", "true")
                el.set("data-link-kind", "external")
                el.set("title", "External links are disabled during a race")
            else:
                el.set("class", "wiki-disabled-link new" if is_redlink else "wiki-disabled-link")
                el.set("data-disabled", "true")
            continue

        if el.tag == "img":
            safe_src = _rewrite_image_url(el.get("src") or "")
            if not safe_src:
                el.drop_tree()
                continue
            el.set("src", safe_src)
            srcset = el.get("srcset")
            if srcset:
                safe_srcset = _rewrite_srcset(srcset)
                if safe_srcset:
                    el.set("srcset", safe_srcset)
                elif "srcset" in el.attrib:
                    del el.attrib["srcset"]

            in_infobox = _has_ancestor_with_class(el, frozenset({"infobox"}))
            if in_infobox or non_infobox_img_count == 0:
                el.set("loading", "eager")
            else:
                el.set("loading", "lazy")
            if not in_infobox:
                non_infobox_img_count += 1
            el.set("decoding", "async")
            _filter_lxml_attributes(el)
            continue

        _filter_lxml_attributes(el)

    t_parse_end = time.perf_counter()

    # 4. Extract allowed-link set strictly from surviving sanitized links.
    t_links_start = time.perf_counter()
    allowed_links = frozenset(
        title
        for a_el in root.iter("a")
        if (title := a_el.get("data-wiki-title"))
    )
    t_links_end = time.perf_counter()

    # 5. Extract TOC heading metadata for instrumentation & diagnostics.
    t_toc_start = time.perf_counter()
    _toc_count = 0
    for h_el in root.iter("h2", "h3"):
        if not _has_ancestor_with_class(h_el, _IGNORED_TOC_ANCESTOR_CLASSES, also_table=True):
            if "".join(h_el.itertext()).strip():
                _toc_count += 1
    t_toc_end = time.perf_counter()

    if body is not None:
        parts: list[str] = []
        if body.text:
            parts.append(body.text)
        for child in body:
            parts.append(lxml_html.tostring(child, encoding="unicode", method="html"))
        sanitized_html = "".join(parts)
    else:
        sanitized_html = lxml_html.tostring(root, encoding="unicode", method="html")

    if timing is not None:
        timing.parse_sanitize_ms = (t_parse_end - t_parse_start) * 1000.0
        timing.link_extract_ms = (t_links_end - t_links_start) * 1000.0
        timing.toc_extract_ms = (t_toc_end - t_toc_start) * 1000.0

    return canonical_title, sanitized_html, allowed_links, stylesheets


def sanitize_and_extract_html(raw_html: str, fallback_title: str = "") -> tuple[str, str, frozenset[str]]:
    """Sanitize Wikipedia REST HTML and return (canonical_title, html, allowed_links)."""
    canonical_title, sanitized_html, allowed_links, _ = sanitize_article_document(
        raw_html, fallback_title=fallback_title
    )
    return canonical_title, sanitized_html, allowed_links


class WikiClient:
    """Async HTTP/2 Wikipedia client with priority semaphore, single-flight, and zlib byte cache."""

    def __init__(
        self,
        http_client: httpx.AsyncClient | None = None,
        cache_max_bytes: int = DEFAULT_CACHE_MAX_BYTES,
        cache_ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS,
        max_concurrency: int = DEFAULT_WIKI_CONCURRENCY,
        contact: str | None = None,
    ) -> None:
        self.user_agent = build_user_agent(contact)
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            http2=True,
            headers={
                "User-Agent": self.user_agent,
                "Accept-Encoding": "gzip, deflate",
            },
            limits=httpx.Limits(
                max_keepalive_connections=20,
                max_connections=40,
                keepalive_expiry=30.0,
            ),
            timeout=httpx.Timeout(8.0, connect=3.0),
            follow_redirects=True,
        )
        existing_ua = (self._client.headers.get("user-agent") or "").strip()
        if not existing_ua or existing_ua.lower().startswith("python-httpx/"):
            self._client.headers["User-Agent"] = self.user_agent
        self._semaphore = PrioritySemaphore(limit=max_concurrency)
        self._article_cache = ByteTTLLRUCache(
            max_bytes=cache_max_bytes, ttl_seconds=cache_ttl_seconds
        )
        self._redirect_cache: TTLLRUCache[str] = TTLLRUCache(
            maxsize=DEFAULT_META_CACHE_MAXSIZE, ttl_seconds=cache_ttl_seconds
        )
        self._backlink_cache: TTLLRUCache[int] = TTLLRUCache(
            maxsize=DEFAULT_META_CACHE_MAXSIZE, ttl_seconds=cache_ttl_seconds
        )
        self._summary_cache: TTLLRUCache[TargetSummary] = TTLLRUCache(
            maxsize=DEFAULT_META_CACHE_MAXSIZE, ttl_seconds=cache_ttl_seconds
        )
        self._in_flight: dict[str, asyncio.Future[CachedArticle]] = {}
        self.cache_hits: int = 0
        self.cache_misses: int = 0

    @property
    def in_flight_fetches(self) -> int:
        return len(self._in_flight)

    def cache_bytes(self) -> int:
        return self._article_cache.total_bytes

    def stats(self) -> dict[str, int | float]:
        """Return cache hit rate, compressed cache bytes, and in-flight fetch counts."""
        total = self.cache_hits + self.cache_misses
        return {
            "cache_hits": self.cache_hits,
            "cache_misses": self.cache_misses,
            "cache_hit_rate": round(self.cache_hits / total, 4) if total else 0.0,
            "cache_entries": len(self._article_cache),
            "cache_bytes": self._article_cache.total_bytes,
            "cache_max_bytes": self._article_cache.max_bytes,
            "in_flight_fetches": len(self._in_flight),
        }

    async def close(self) -> None:
        """Close the owned httpx client on application shutdown."""
        if self._owns_client:
            await self._client.aclose()

    async def _request(
        self,
        method: str,
        url: str,
        params: dict[str, str | int] | None = None,
        priority: bool = True,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        """Perform an HTTP request under the priority semaphore, retrying once on timeout/5xx."""
        last_error: Exception | None = None
        async with self._semaphore.slot(priority=priority):
            for attempt in range(2):
                try:
                    req_headers = dict(headers) if headers else {}
                    if not (self._client.headers.get("user-agent") or "").strip():
                        req_headers.setdefault("User-Agent", self.user_agent)
                    response = await self._client.request(
                        method,
                        url,
                        params=params,
                        headers=req_headers or None,
                    )
                    if response.status_code in (429, 500, 502, 503, 504):
                        if attempt == 0:
                            retry_after = response.headers.get("Retry-After")
                            delay = 0.25
                            if retry_after and retry_after.isdigit():
                                delay = min(float(retry_after), 1.5)
                            await asyncio.sleep(delay)
                            continue
                        raise WikiError(
                            f"Wikipedia returned HTTP {response.status_code}. Please try again shortly."
                        )
                    if response.status_code == 404:
                        raise WikiError("Wikipedia article not found.")
                    response.raise_for_status()
                    return response
                except WikiError:
                    raise
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    last_error = exc
                    if attempt == 0:
                        await asyncio.sleep(0.25)
                        continue
                except httpx.HTTPStatusError as exc:
                    raise WikiError(
                        f"Wikipedia request failed (HTTP {exc.response.status_code})."
                    ) from exc

        raise WikiError("Timed out contacting Wikipedia. Please try again.") from last_error

    async def search_articles(self, query: str, limit: int = 8) -> list[str]:
        """Search Wikipedia article titles using the opensearch API."""
        cleaned = " ".join(query.split()).strip()
        if not cleaned:
            return []
        resp = await self._request(
            "GET",
            WIKI_API_URL,
            params={
                "action": "opensearch",
                "search": cleaned,
                "namespace": 0,
                "limit": limit,
                "redirects": "resolve",
                "format": "json",
            },
            priority=True,
        )
        data = resp.json()
        if not isinstance(data, list) or len(data) < 2 or not isinstance(data[1], list):
            return []
        results: list[str] = []
        seen: set[str] = set()
        for raw_title in data[1]:
            if not isinstance(raw_title, str):
                continue
            normalized = normalize_title(raw_title)
            if not normalized or has_disallowed_namespace(normalized) or normalized in seen:
                continue
            seen.add(normalized)
            results.append(normalized)
        return results

    async def _fetch_page_info(self, title: str, resolve_redirects: bool = True) -> dict:
        """Fetch MediaWiki page metadata (missing, redirect, disambiguation)."""
        params: dict[str, str | int] = {
            "action": "query",
            "titles": normalize_title(title),
            "prop": "info|pageprops",
            "ppprop": "disambiguation",
            "format": "json",
            "formatversion": 2,
        }
        if resolve_redirects:
            params["redirects"] = 1
        resp = await self._request("GET", WIKI_API_URL, params=params, priority=True)
        payload = resp.json()
        pages = payload.get("query", {}).get("pages", [])
        if not pages:
            raise WikiError(f"Article '{title}' could not be found on Wikipedia.")
        return pages[0]

    async def resolve_title(self, title: str) -> str:
        """Resolve redirects and return canonical title; reject missing or disambiguation pages."""
        normalized = normalize_title(title)
        if not normalized:
            raise WikiError("Article title cannot be empty.")
        if has_disallowed_namespace(normalized):
            raise WikiInvalidNamespaceError(f"'{normalized}' is not a main-namespace article.")

        cached = self._redirect_cache.get(normalized)
        if cached is not None:
            return cached

        page = await self._fetch_page_info(normalized, resolve_redirects=True)
        if page.get("missing"):
            raise WikiError(f"Article '{normalized}' does not exist on Wikipedia.")
        if "disambiguation" in (page.get("pageprops") or {}):
            raise WikiError(f"'{normalized}' is a disambiguation page. Please pick a specific article.")

        canonical = normalize_title(str(page.get("title") or normalized))
        self._redirect_cache.set(normalized, canonical)
        self._redirect_cache.set(canonical, canonical)
        return canonical

    async def count_incoming_links(self, title: str, min_links: int = MIN_END_INCOMING_LINKS) -> int:
        """Count incoming main-namespace backlinks up to min_links."""
        canonical = normalize_title(title)
        cached = self._backlink_cache.get(canonical)
        if cached is not None:
            return cached

        resp = await self._request(
            "GET",
            WIKI_API_URL,
            params={
                "action": "query",
                "list": "backlinks",
                "bltitle": canonical,
                "blnamespace": 0,
                "bllimit": min_links,
                "format": "json",
            },
            priority=True,
        )
        backlinks = resp.json().get("query", {}).get("backlinks", [])
        count = len(backlinks) if isinstance(backlinks, list) else 0
        self._backlink_cache.set(canonical, count)
        return count

    async def get_article_with_timing(
        self, title: str, priority: bool = True
    ) -> tuple[CachedArticle, ArticleTiming]:
        """Fetch, sanitize (in thread), single-flight dedupe, and cache an article."""
        timing = ArticleTiming()
        normalized = normalize_title(title)
        if not normalized:
            raise WikiError("Article title cannot be empty.")
        if has_disallowed_namespace(normalized):
            raise WikiInvalidNamespaceError(f"'{normalized}' is not a main-namespace article.")

        lookup_key = self._redirect_cache.get(normalized) or normalized
        cached = self._article_cache.get(lookup_key)
        if cached is not None:
            self.cache_hits += 1
            timing.cache_hit = True
            return cached, timing

        existing_fut = self._in_flight.get(lookup_key)
        if existing_fut is not None:
            self.cache_hits += 1
            t_wait = time.perf_counter()
            article = await asyncio.shield(existing_fut)
            timing.wiki_fetch_ms = (time.perf_counter() - t_wait) * 1000.0
            timing.cache_hit = False
            return article, timing

        self.cache_misses += 1
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[CachedArticle] = loop.create_future()
        self._in_flight[lookup_key] = fut
        if normalized != lookup_key:
            self._in_flight[normalized] = fut

        try:
            slug = title_to_slug(normalized)
            t_fetch = time.perf_counter()
            resp = await self._request(
                "GET", WIKI_REST_HTML_URL.format(slug=slug), priority=priority
            )
            timing.wiki_fetch_ms = (time.perf_counter() - t_fetch) * 1000.0

            url_slug = ""
            final_path = str(resp.url.path)
            if "/page/html/" in final_path:
                url_slug = final_path.split("/page/html/", 1)[1]
            fallback = normalize_title(url_slug) or normalized

            canonical_title, sanitized_html, links, stylesheets = await asyncio.to_thread(
                sanitize_article_document, resp.text, fallback, timing
            )

            article = CachedArticle(
                canonical_title=canonical_title,
                html=sanitized_html,
                links=links,
                stylesheets=stylesheets,
            )
            self._article_cache.set(canonical_title, article)
            self._redirect_cache.set(normalized, canonical_title)
            self._redirect_cache.set(canonical_title, canonical_title)
            if not fut.done():
                fut.set_result(article)
            return article, timing
        except BaseException as exc:
            if not fut.done():
                fut.set_exception(exc)
            raise
        finally:
            self._in_flight.pop(lookup_key, None)
            self._in_flight.pop(normalized, None)

    async def get_article_links(self, title: str) -> frozenset[str]:
        """Return allowed outgoing link set without decompressing cached HTML."""
        normalized = normalize_title(title)
        if not normalized:
            return frozenset()
        lookup_key = self._redirect_cache.get(normalized) or normalized
        entry = self._article_cache.get_entry(lookup_key)
        if entry is not None:
            return entry.links
        article = await self.get_article(normalized, priority=True)
        return article.links

    async def get_article(self, title: str, priority: bool = True) -> CachedArticle:
        """Fetch, sanitize, and cache a Wikipedia article and its outgoing links."""
        article, _ = await self.get_article_with_timing(title, priority=priority)
        return article

    async def fetch_stylesheet_bundle(self, url: str) -> bytes | None:
        """Fetch a Wikipedia stylesheet URL for local self-hosted serving."""
        try:
            resp = await self._request("GET", url, priority=False)
            return resp.content
        except WikiError:
            return None

    async def fetch_map_image(self, raw_url: str) -> tuple[bytes, str]:
        """Fetch a validated Wikimedia Kartographer map image with Wikipedia Referer."""
        map_url = normalize_wiki_map_url(raw_url)
        if map_url is None:
            raise WikiError("Invalid Wikimedia map URL.")
        resp = await self._request(
            "GET",
            map_url,
            priority=False,
            headers={"Referer": "https://en.wikipedia.org/"},
        )
        content_type = resp.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if not content_type.startswith("image/"):
            raise WikiError("Wikimedia map response was not an image.")
        return resp.content, content_type

    async def get_article_summary(
        self, title: str, priority: bool = False
    ) -> TargetSummary | None:
        """Fetch and cache the Wikipedia REST summary for a target article."""
        normalized = normalize_title(title)
        if not normalized or has_disallowed_namespace(normalized):
            return None

        cached = self._summary_cache.get(normalized)
        if cached is not None:
            return cached

        slug = title_to_slug(normalized)
        try:
            resp = await self._request(
                "GET", WIKI_REST_SUMMARY_URL.format(slug=slug), priority=priority
            )
            data = resp.json()
        except (WikiError, ValueError):
            return None

        if not isinstance(data, dict):
            return None

        canonical = normalize_title(str(data.get("title") or normalized)) or normalized
        raw_desc = data.get("description")
        description = str(raw_desc).strip() if isinstance(raw_desc, str) and raw_desc.strip() else None
        raw_extract = data.get("extract")
        extract = str(raw_extract).strip() if isinstance(raw_extract, str) and raw_extract.strip() else None
        thumb = data.get("thumbnail")
        thumbnail_url: str | None = None
        if isinstance(thumb, dict) and isinstance(thumb.get("source"), str):
            thumbnail_url = _rewrite_image_url(thumb["source"])

        summary = TargetSummary(
            title=canonical,
            description=description,
            extract=extract,
            thumbnail_url=thumbnail_url,
        )
        self._summary_cache.set(normalized, summary)
        self._summary_cache.set(canonical, summary)
        return summary

    async def validate_manual_article(self, title: str, is_end: bool = False) -> str:
        """Validate a manually picked start/end article and return its canonical title."""
        canonical = await self.resolve_title(title)
        if is_end:
            incoming = await self.count_incoming_links(canonical, min_links=MIN_END_INCOMING_LINKS)
            if incoming < MIN_END_INCOMING_LINKS:
                raise WikiError(
                    f"'{canonical}' has too few incoming Wikipedia links to be a fair target."
                )
        return canonical

    async def get_random_article(self, is_end: bool = False) -> str:
        """Pick and validate a random Wikipedia article (up to 5 attempts)."""
        for _ in range(MAX_RANDOM_ATTEMPTS):
            resp = await self._request(
                "GET",
                WIKI_API_URL,
                params={
                    "action": "query",
                    "list": "random",
                    "rnnamespace": 0,
                    "rnlimit": 1,
                    "format": "json",
                },
                priority=True,
            )
            items = resp.json().get("query", {}).get("random", [])
            if not items:
                continue
            candidate = normalize_title(str(items[0].get("title") or ""))
            if not candidate or is_obvious_list_title(candidate):
                continue

            try:
                page = await self._fetch_page_info(candidate, resolve_redirects=False)
            except WikiError:
                continue

            if page.get("missing") or page.get("redirect"):
                continue
            if "disambiguation" in (page.get("pageprops") or {}):
                continue

            try:
                article = await self.get_article(candidate, priority=True)
            except WikiError:
                continue

            if len(article.links) < MIN_RANDOM_OUTGOING_LINKS:
                continue

            if is_end:
                try:
                    incoming = await self.count_incoming_links(
                        article.canonical_title, min_links=MIN_END_INCOMING_LINKS
                    )
                except WikiError:
                    continue
                if incoming < MIN_END_INCOMING_LINKS:
                    continue

            return article.canonical_title

        raise WikiError("Could not find a suitable random Wikipedia article after 5 tries. Please try again.")
