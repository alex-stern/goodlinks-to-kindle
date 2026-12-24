#!/usr/bin/env python3
"""Export GoodLinks articles to a Kindle-ready EPUB.

Usage:
  ./export.py --tag ai_tools --dry-run    # preview a bundle
  ./export.py --tag ai_tools --tag design --since 30d --budget 2h
  ./export.py --all --since 2026-12-01 --until 2026-12-15
  ./export.py URL [URL ...]                # specific saved articles, looked up by URL
  pbpaste | ./export.py                    # URLs piped in, e.g. copied from GoodLinks (one per line)
  ./export.py --rebuild NAME.epub          # a recorded EPUB again, from the same articles
  ./export.py --samples samples/           # offline: articles saved by fetch_samples.sh

Bundles (--tag/--untagged/--all) leave out read and already-exported articles and put the newest
saved first. Every EPUB gets a cover (covers.py). Every export is recorded in state.json, so no article is bundled twice.
Read-only towards GoodLinks: it never changes tags, read state, or adds links.
The API token is read from 1Password at runtime and never printed or put in argv.
Writes to out/ and validates with EPUBCheck if installed.
"""

from __future__ import annotations

import argparse
import base64
import collections
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable, Optional, Union
from urllib.parse import parse_qsl, quote, unquote, unquote_to_bytes, urlencode, urljoin, urlsplit
from urllib.request import url2pathname

from covers import COLORS_FILE, draw_cover
from goodlinks import DEFAULT_API, DEFAULT_TOKEN_REF, TRACKING_PARAM, GoodLinksAPI, ToolError
from state import State, now_iso

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / ".cache"
IMGCONV_SRC = ROOT / "imgconv.swift"
COVER_SRC = ROOT / "cover.swift"
# GoodLinks stores some article media locally; file:// URLs are only accepted from here.
GOODLINKS_MEDIA = Path.home() / "Library/Containers/com.ngocluu.goodlinks/Data/Library/Application Support/articles"

MAX_IMAGE_WIDTH = 1600  # Scribe Colorsoft is ~1980 px wide; more adds size, not sharpness
MAX_IMAGE_HEIGHT = 2560  # ~screen height; taller images are shrunk to fit a page anyway
WIDE_IMAGE_MIN = 600  # images at least this wide are shown full-width (KDP: diagrams >= 80%)
MAX_IMAGE_PAGE_SHARE = 0.6  # ...but tall ones are narrowed to take at most ~60% of the page height
PAGE_ASPECT = 2640 / 1980  # Scribe Colorsoft screen height / width
MIN_IMAGE_WIDTH_PCT = 35  # never narrower than this; tap the image on the Kindle for full screen
TALL_IMAGE_MIN = 1200  # narrower images this tall (infographics) get the same height limit
WORDS_PER_MINUTE = 275  # matches the read time GoodLinks shows
CACHE_MAX_AGE_DAYS = 30  # cached images not used for this long are deleted at the start of a run
MAX_EPUB_MB = 180  # Send to Kindle takes ~200 MB; bigger bundles are split into parts
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.0 Safari/605.1.15"
)


# ---------------------------------------------------------------------------
# Articles: from the GoodLinks API or from samples/
# ---------------------------------------------------------------------------


@dataclass
class Article:
    meta: dict
    html: str


Progress = Callable[[str, int, int, str], None]  # (stage, how many done, of how many, current item)


def no_progress(stage: str, done: int, total: int, item: str = "") -> None:
    """The command line prints only the final report; the web app passes a function that shows progress."""


def urls_from_text(text: str) -> list[str]:
    """Every http(s) URL in pasted text (one per line, or mixed with other text), deduplicated."""
    urls = []
    for url in re.findall(r"https?://[^\s<>\"']+", text):
        while url and (url[-1] in ".,;:!?*]}" or (url[-1] == ")" and url.count("(") < url.count(")"))):
            url = url[:-1]  # "(see https://x.com/a)." -> https://x.com/a; keeps balanced parens
        urls.append(url)
    return list(dict.fromkeys(urls))


def skip_duplicates(links: list[dict], report: list[str]) -> list[dict]:
    """The same article saved twice (e.g. with different tracking parameters) is exported once:
    links with the same id, or the same site, path and query, are duplicates of the first one."""
    seen: dict = {}
    unique = []
    for link in links:
        url = link.get("url") or ""
        keys = [("id", link["id"])]
        if url:
            keys.append(("page",) + page_key(url))
        first = next((seen[k] for k in keys if k in seen), None)
        if first is not None:
            report.append(f"Skipped duplicate: {link.get('title') or link.get('url')} "
                          f"(same article as {first.get('title') or first.get('url')})")
            continue
        for k in keys:
            seen[k] = link
        unique.append(link)
    return unique


def page_key(url: str) -> tuple:
    """Same page = same site, path and query (ignoring tracking parameters like utm_*)."""
    query = sorted((k, v) for k, v in parse_qsl(urlsplit(url).query) if not TRACKING_PARAM.match(k))
    return site_name(url), urlsplit(url).path.rstrip("/"), urlencode(query)


def site_name(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")


def load_samples(samples_dir: Path) -> list[Article]:
    order = [link["id"] for link in json.loads((samples_dir / "links.json").read_text())]
    articles = []
    for link_id in order:
        d = samples_dir / re.sub(r"[^A-Za-z0-9_-]", "_", link_id)
        if (d / "content.html").exists():
            articles.append(Article(json.loads((d / "meta.json").read_text()), (d / "content.html").read_text()))
    return articles


def load_urls(api: GoodLinksAPI, urls: list[str], report: list[str]) -> list[Article]:
    """Articles for pasted URLs. You chose them, so read/exported filters don't apply."""
    links = []
    for url in urls:
        link = api.find_by_url(url)
        if link:
            links.append(link)
        else:
            report.append(f"Not found in GoodLinks: {url}")
    articles = []
    for link in skip_duplicates(links, report):
        content = api.content_html(link["id"])
        if content is None:
            report.append(f"No article content available: {link.get('title') or link['url']}")
            continue
        articles.append(Article(link, content))
    return articles


# ---------------------------------------------------------------------------
# Bundles: choose articles by rules (tags, saved date, budget), newest saved first
# ---------------------------------------------------------------------------


@dataclass
class Selection:
    tags: list = field(default_factory=list)  # any of these (OR)
    untagged: bool = False
    all: bool = False
    starred: bool = False
    exclude_tags: list = field(default_factory=list)
    since: Optional[datetime] = None  # saved at or after
    until: Optional[datetime] = None  # saved before
    include_read: bool = False
    include_exported: bool = False


def parse_since(value: str, now: Optional[datetime] = None) -> datetime:
    """YYYY-MM-DD (start of that day, local time) or a relative age: 30d, 2w."""
    now = now or datetime.now().astimezone()
    m = re.fullmatch(r"(\d+)([dw])", value.strip())
    if m:
        return now - timedelta(days=int(m.group(1)) * (7 if m.group(2) == "w" else 1))
    return local_day(value, "not a date (YYYY-MM-DD) or age (30d, 2w)")


def parse_until(value: str) -> datetime:
    """YYYY-MM-DD, inclusive: articles saved before the start of the next day (local time)."""
    return local_day(value, "not a date (YYYY-MM-DD)", plus_days=1)


def local_day(value: str, error: str, plus_days: int = 0) -> datetime:
    """Local midnight of a YYYY-MM-DD day (plus some days; added before the time zone, so DST-safe)."""
    try:
        day = datetime.strptime(value.strip(), "%Y-%m-%d")
    except ValueError:
        raise argparse.ArgumentTypeError(f"{error}: {value!r}")
    return (day + timedelta(days=plus_days)).astimezone()


def parse_budget(value: str) -> float:
    """Reading time in minutes from 2h, 90m, 1h30m or 1.5h."""
    m = re.fullmatch(r"\s*(?:(\d+(?:\.\d+)?)h)?\s*(?:(\d+)m)?\s*", value)
    if not m or not (m.group(1) or m.group(2)):
        raise argparse.ArgumentTypeError(f"not a reading time (2h, 90m, 1h30m): {value!r}")
    minutes = float(m.group(1) or 0) * 60 + int(m.group(2) or 0)
    if minutes <= 0:
        raise argparse.ArgumentTypeError(f"the budget must be more than 0: {value!r}")
    return minutes


def utc_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value: str) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None


def api_params(sel: Selection) -> dict:
    """Narrows the API search; select_links applies the same rules again locally."""
    params: dict = {}
    if sel.tags:
        params["tag"] = sel.tags  # repeated: links with any of them
    if sel.untagged:
        params["tagged"] = "false"
    if sel.starred:
        params["starred"] = "true"
    if not sel.include_read:
        params["read"] = "false"
    if sel.since:
        params["addedAfter"] = utc_iso(sel.since)
    if sel.until:
        params["addedBefore"] = utc_iso(sel.until)
    return params


def select_links(links: list[dict], sel: Selection, exported: set) -> tuple[list[dict], collections.Counter]:
    """Links matching the selection, newest saved first, plus counts of what was left out and why."""
    skipped: collections.Counter = collections.Counter()
    chosen = []
    for link in links:
        tags = link.get("tags") or []
        added = parse_iso(link.get("addedAt") or "")
        if sel.tags and not set(tags) & set(sel.tags):
            continue
        if sel.untagged and tags:
            continue
        if sel.starred and not link.get("starred"):
            continue
        if not sel.include_read and link.get("readAt"):
            continue
        if sel.since and (added is None or added < sel.since):
            continue
        if sel.until and (added is None or added >= sel.until):
            continue
        if set(tags) & set(sel.exclude_tags):
            skipped["excluded_tag"] += 1
            continue
        if not sel.include_exported and link["id"] in exported:
            skipped["exported"] += 1
            continue
        chosen.append(link)
    chosen.sort(key=lambda link: link.get("addedAt") or "", reverse=True)
    return chosen, skipped


def word_count(html: str) -> int:
    return len(re.sub(r"<[^>]+>", " ", html).split())


def reading_minutes(article: Article) -> float:
    return (article.meta.get("wordCount") or word_count(article.html)) / WORDS_PER_MINUTE


def load_bundle(api: GoodLinksAPI, sel: Selection, budget: Optional[float], exported: set,
                report: list[str]) -> list[Article]:
    links, skipped = select_links(api.links(api_params(sel)), sel, exported)
    if skipped["exported"]:
        report.append(f"Left out {skipped['exported']} already exported (--include-exported to include them).")
    if skipped["excluded_tag"]:
        report.append(f"Left out {skipped['excluded_tag']} with an excluded tag.")
    articles, used, over = [], 0.0, 0
    for link in skip_duplicates(links, report):
        words = link.get("wordCount") or 0
        content, fetched = None, False
        if budget is not None and not words:  # length unknown: count it from the article
            content, fetched = api.content_html(link["id"]), True
            words = word_count(content) if content else 0
        minutes = words / WORDS_PER_MINUTE
        if budget is not None and used + minutes > budget:
            over += 1
            continue
        if not fetched:
            content = api.content_html(link["id"])
        if content is None:
            report.append(f"No article content available: {link.get('title') or link['url']}")
            continue
        articles.append(Article(link, content))
        used += minutes
    if over:
        report.append(f"Left {over} for a later bundle (over the {format_minutes(budget)} budget).")
    return articles


def format_minutes(minutes: float) -> str:
    m = round(minutes)
    return f"{m // 60} h {m % 60:02d} min" if m >= 60 else f"{m} min"


def tag_label(tag: str) -> str:
    words = ["AI" if w.lower() == "ai" else w for w in tag.replace("_", " ").replace("-", " ").split()]
    label = " ".join(words)
    return label[:1].upper() + label[1:]


def bundle_name(sel: Selection, day: datetime) -> tuple[str, str]:
    """(file name stem, book title), e.g. ("ai-tools-2026-12-20", "AI tools · Dec 20, 2026")."""
    if sel.tags:
        slugs, labels = sel.tags, [tag_label(t) for t in sel.tags]
    elif sel.untagged:
        slugs, labels = ["untagged"], ["Untagged"]
    else:
        slugs, labels = ["all"], ["All articles"]
    if sel.starred:
        slugs, labels = ["starred"] + slugs, labels[:-1] + [labels[-1] + " (starred)"]
    stem = f"{slugify('-'.join(slugs))}-{day.strftime('%Y-%m-%d')}"
    return stem, f"{' + '.join(labels)} · {day.strftime('%b %-d, %Y')}"


def split_parts(text_sizes: list[int], chapter_images: list[set], limit: int, image_size) -> list[list[int]]:
    """Chapter indexes grouped, in order, into parts of at most `limit` bytes each (a single chapter
    over the limit gets a part of its own). An image shared by chapters counts once per part,
    since every part that uses it carries its own copy."""
    parts: list[list[int]] = [[]]
    total, seen = 0, set()
    for i, (text, images) in enumerate(zip(text_sizes, chapter_images)):
        size = text + sum(image_size(f) for f in images - seen)
        if parts[-1] and total + size > limit:
            parts.append([])
            total, seen = 0, set()
            size = text + sum(image_size(f) for f in images)
        parts[-1].append(i)
        total += size
        seen |= images
    return [p for p in parts if p]


def unique_path(folder: Path, stem: str, taken: set) -> Path:
    """folder/stem.epub, or stem-2, stem-3...: never overwrites a file or reuses a recorded name."""
    out, n = folder / f"{stem}.epub", 2
    while out.exists() or out.name in taken:
        out, n = folder / f"{stem}-{n}.epub", n + 1
    return out


# ---------------------------------------------------------------------------
# HTML cleanup: GoodLinks article HTML -> a small, valid XHTML tree
# ---------------------------------------------------------------------------

Node = Union["Element", str]


@dataclass(eq=False)
class Element:
    tag: str
    attrs: dict = field(default_factory=dict)
    children: list = field(default_factory=list)
    parent: Optional["Element"] = None

    def append(self, node: Node) -> None:
        if isinstance(node, Element):
            node.parent = self
        self.children.append(node)

    def iter(self):
        yield self
        for c in self.children:
            if isinstance(c, Element):
                yield from c.iter()

    def text(self) -> str:
        return "".join(c if isinstance(c, str) else c.text() for c in self.children)


HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
# Inline elements that must not contain blocks in XHTML (<a> may, so it is not listed).
PHRASING = {"strong", "b", "em", "i", "u", "s", "del", "small", "code", "kbd", "samp", "var",
            "sub", "sup", "q", "cite", "abbr"}
TABLE_PARTS = {"thead", "tbody", "tfoot", "tr", "td", "th", "caption"}
KEEP = HEADINGS | PHRASING | TABLE_PARTS | {
    "p", "div", "ul", "ol", "li", "dl", "dt", "dd", "blockquote", "pre", "a", "img",
    "figure", "figcaption", "table", "br", "hr",
}
RENAME = {"section": "div", "article": "div", "main": "div", "header": "div", "footer": "div",
          "aside": "div", "tt": "code", "strike": "s"}
DROP = {"script", "style", "noscript", "template", "form", "button", "input", "select",
        "textarea", "svg", "canvas", "object", "embed", "head", "title"}
EMBED = {"iframe", "video", "audio"}  # dropped, replaced by a link to the original
VOID = {"br", "hr", "img"}
# All HTML void elements: they never get an end tag, so they must not count as nesting.
HTML_VOID = VOID | {"area", "base", "col", "embed", "input", "link", "meta", "param", "source", "track", "wbr"}
BLOCK = HEADINGS | {"p", "div", "ul", "ol", "dl", "blockquote", "pre", "figure", "table", "hr"}
# An open <p> is closed by a new block, unless one of these sits between them.
P_SCOPE = {"li", "td", "th", "blockquote", "figure", "div"}
ALLOWED_ATTRS = {"a": {"href"}, "img": {"src", "alt"}, "td": {"colspan", "rowspan"},
                 "th": {"colspan", "rowspan", "scope"}, "ol": {"start"}}
GLOBAL_ATTRS = {"id", "dir", "lang"}
IMAGE_EXT = re.compile(r"\.(jpe?g|png|gif|webp|avif)$", re.I)
FALLBACK_ATTR = "data-gl-fallback"  # internal: inline image to use if the linked original fails
STRUCTURAL = {"ul", "ol", "dl", "table", "figure", "pre", "blockquote"}  # never flattened into text
WRAP_INSIDE = {"p", "div", "blockquote"} | HEADINGS  # blocks whose content takes pushed-down formatting
XML_INVALID = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
REMOVE_IF_EMPTY = HEADINGS | {"p", "div", "figcaption", "figure", "strong", "b", "em", "i", "u",
                              "a", "blockquote", "li", "ul", "ol", "small"}


class TreeBuilder(HTMLParser):
    """Lenient HTML -> Element tree. Keeps known tags, unwraps unknown ones, and closes
    an open <p> before block elements so the result is valid XHTML."""

    def __init__(self, base_url: str):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.root = Element("body")
        self.stack = [self.root]
        self.drop_tag = ""  # element being dropped (script, form, svg, ...), if any
        self.drop_stack: list[str] = []  # tags opened inside it
        self.notes: list[str] = []  # content that could not be carried over, for the report

    @property
    def current(self) -> Element:
        return self.stack[-1]

    def _close_until(self, tag: str, stop_at: set) -> None:
        for i in range(len(self.stack) - 1, 0, -1):
            t = self.stack[i].tag
            if t == tag:
                del self.stack[i:]
                return
            if t in stop_at:
                return

    def handle_starttag(self, tag, attrs):
        if self.drop_tag:
            if tag not in HTML_VOID:
                self.drop_stack.append(tag)
            return
        if tag in DROP or tag in EMBED:
            if tag == "svg":
                self.notes.append("inline SVG graphic omitted")
            if tag in EMBED:
                src = dict(attrs).get("src")
                self._add_embed_link(tag, urljoin(self.base_url, src) if src else "")
            if tag not in HTML_VOID:
                self.drop_tag, self.drop_stack = tag, []
            return
        tag = RENAME.get(tag, tag)
        if tag not in KEEP:
            return  # unwrap: children go to the current element
        if tag == "a":
            self._close_until("a", stop_at=set())  # links can't nest
        if tag in BLOCK or tag in ("li", "dt", "dd", "figcaption"):
            self._close_until("p", stop_at=P_SCOPE)
        if tag == "li":
            self._close_until("li", stop_at={"ul", "ol"})
        if tag in ("dt", "dd"):
            self._close_until("dt", stop_at={"dl"})
            self._close_until("dd", stop_at={"dl"})
        if tag in ("td", "th"):
            self._close_until("td", stop_at={"tr", "table"})
            self._close_until("th", stop_at={"tr", "table"})
        if tag == "tr":
            self._close_until("tr", stop_at={"table", "thead", "tbody", "tfoot"})
        if tag in ("thead", "tbody", "tfoot"):  # a new table section ends the previous one
            for section in ("thead", "tbody", "tfoot"):
                self._close_until(section, stop_at={"table"})
        if tag in ("td", "th") and self.current.tag in ("table", "thead", "tbody", "tfoot"):
            row = Element("tr")  # cell without a row: add the row, as browsers do
            self.current.append(row)
            self.stack.append(row)
        el = Element(tag, self._filter_attrs(tag, dict(attrs)))
        self.current.append(el)
        if tag not in VOID:
            self.stack.append(el)

    def handle_endtag(self, tag):
        if self.drop_tag:
            if tag in self.drop_stack:  # closes something opened inside the dropped element
                del self.drop_stack[len(self.drop_stack) - 1 - self.drop_stack[::-1].index(tag):]
                return
            if tag == self.drop_tag:
                self.drop_tag = ""
                return
            if RENAME.get(tag, tag) not in [el.tag for el in self.stack[1:]]:
                return  # stray end tag inside the dropped element
            self.drop_tag = ""  # dropped element was never closed: it ends with its parent
        tag = RENAME.get(tag, tag)
        if tag in VOID or tag not in KEEP:
            return
        self._close_until(tag, stop_at=set())

    def handle_data(self, data):
        if self.drop_tag:
            return
        data = XML_INVALID.sub("", data)
        if self.current.tag == "pre" and not self.current.children and data.startswith("\n"):
            data = data[1:]  # HTML ignores a newline right after <pre>; XHTML would keep it
        if data:
            self.current.append(data)

    def _add_embed_link(self, tag: str, src: str) -> None:
        """Placeholder for media the Kindle can't play. Links to the media if it is on the web,
        otherwise (local GoodLinks copy, or no src) to the original article."""
        kind = {"video": "Video", "audio": "Audio"}.get(tag, "Embedded content")
        on_web = urlsplit(src).scheme in ("http", "https")
        href = safe_url(src if on_web else self.base_url)
        label = f"{kind}: open in browser" if on_web else f"{kind} omitted: see the original article"
        p = Element("p", {"class": "gl-embed"})
        a = Element("a", {"href": href})
        a.append(label)
        p.append(a)
        self._close_until("a", stop_at=set())  # the placeholder link can't sit inside another link
        self._close_until("p", stop_at=P_SCOPE)
        self.current.append(p)
        self.notes.append(f"{kind.lower()} replaced by a link to {'it' if on_web else 'the article'}"
                          + (f": {src}" if on_web else ""))

    def _filter_attrs(self, tag: str, attrs: dict) -> dict:
        allowed = ALLOWED_ATTRS.get(tag, set()) | GLOBAL_ATTRS
        out = {k: v for k, v in attrs.items() if k in allowed and v is not None}
        if "id" in out and (not out["id"] or re.search(r"\s", out["id"])):
            del out["id"]
        for name, value in list(out.items()):
            clean = clean_attr(name, value)
            if clean is None:
                del out[name]
            else:
                out[name] = clean
        if tag == "img":
            out["src"] = best_image_src(attrs, self.base_url)
            out.setdefault("alt", "")
        return out


LANG_TAG = re.compile(r"[A-Za-z]{2,8}(-[A-Za-z0-9]{1,8})*")
ATTR_RANGES = {"colspan": (1, 1000), "rowspan": (0, 65534), "start": (-(2 ** 31), 2 ** 31 - 1)}


def clean_attr(name: str, value: str) -> Optional[str]:
    """The value if XHTML accepts it (normalized), else None: real sites write colspan="",
    dir="left", lang="en_US" and the like, and any one of them fails EPUBCheck."""
    v = value.strip()
    if name in ATTR_RANGES:
        lo, hi = ATTR_RANGES[name]
        return v if re.fullmatch(r"-?\d+", v) and lo <= int(v) <= hi else None
    if name == "dir":
        return v.lower() if v.lower() in ("ltr", "rtl", "auto") else None
    if name == "scope":
        return v.lower() if v.lower() in ("row", "col", "rowgroup", "colgroup") else None
    if name == "lang":
        v = v.replace("_", "-")
        return v if LANG_TAG.fullmatch(v) else None
    return value


def safe_url(url: str) -> str:
    """Percent-encode characters a URL can't contain (spaces, brackets, quotes...); keeps existing %XX."""
    url = re.sub(r"%(?![0-9A-Fa-f]{2})", "%25", XML_INVALID.sub("", url))  # control characters: dropped
    return quote(url, safe="%/:=&?~#+!$,;'@()*-._")


def best_image_src(attrs: dict, base_url: str) -> str:
    """Prefer a srcset candidate just above MAX_IMAGE_WIDTH, then src, then lazy-load attrs."""
    candidates = []
    for key in ("srcset", "data-srcset"):
        # Not split(","): CDN URLs (Substack, Cloudinary) contain commas.
        for url, width in re.findall(r"(?:^|,)[\s,]*([^\s,]\S*)\s+(\d+)w\b", attrs.get(key) or ""):
            candidates.append((int(width), url))
    if candidates:
        big_enough = sorted(c for c in candidates if c[0] >= MAX_IMAGE_WIDTH)
        _, url = big_enough[0] if big_enough else max(candidates)
        return urljoin(base_url, url)
    for key in ("src", "data-src", "data-original", "data-lazy-src"):
        v = attrs.get(key)
        if v and not (v.startswith("data:") and len(v) < 200):  # skip tiny placeholders
            return v if v.startswith("data:") else urljoin(base_url, v)
    return ""


def replace(node: Element, new: list) -> None:
    parent = node.parent
    i = parent.children.index(node)
    for n in new:
        if isinstance(n, Element):
            n.parent = parent
    parent.children[i:i + 1] = new


def only_child_element(el: Element, tag: str) -> Optional[Element]:
    """The single child element with `tag` if everything else is whitespace."""
    elements = [c for c in el.children if isinstance(c, Element)]
    if len(elements) != 1 or elements[0].tag != tag:
        return None
    if any(isinstance(c, str) and c.strip() for c in el.children):
        return None
    return elements[0]


def tidy(root: Element, title: str, base_url: str) -> None:
    ids: set = set()
    for el in root.iter():  # XHTML ids must be unique
        if "id" in el.attrs:
            if el.attrs["id"] in ids:
                del el.attrs["id"]
            else:
                ids.add(el.attrs["id"])

    # Links: absolute URLs and in-page anchors (checked in drop_dangling_anchors); unwrap the rest.
    for a in [el for el in root.iter() if el.tag == "a"]:
        href = (a.attrs.get("href") or "").strip()
        if href.startswith("#"):
            keep = len(href) > 1
        else:
            href = urljoin(base_url, href) if href else ""
            keep = urlsplit(href).scheme in ("http", "https", "mailto")
        if keep:
            a.attrs["href"] = href if href.startswith("#") else safe_url(href)
        else:
            replace(a, a.children)
    link_footnotes(root)

    # Images wrapped in a link: drop the link. When it points at an image file (usually the
    # full-size original), use that and keep the inline image as a fallback.
    for a in [el for el in root.iter() if el.tag == "a"]:
        img = only_child_element(a, "img")
        if img:
            href = a.attrs.get("href", "")
            if IMAGE_EXT.search(urlsplit(href).path) and href != img.attrs.get("src"):
                if img.attrs.get("src"):
                    img.attrs[FALLBACK_ATTR] = img.attrs["src"]
                img.attrs["src"] = href
            replace(a, a.children)

    fix_block_nesting(root)
    remove_empty(root)  # e.g. a stray <i></i> next to an image

    # A paragraph/div holding just an image becomes a figure.
    for el in [el for el in root.iter() if el.tag in ("p", "div")]:
        if only_child_element(el, "img"):
            el.tag = "figure"

    # Caption label like <b>FIG A</b>Text: put the label on its own line, as on the site.
    for cap in [el for el in root.iter() if el.tag == "figcaption"]:
        kids = cap.children
        if (len(kids) > 1 and isinstance(kids[0], Element) and kids[0].tag in ("b", "strong")
                and not (isinstance(kids[1], str) and kids[1][:1].isspace())):
            br = Element("br")
            br.parent = cap
            kids.insert(1, br)

    # The article's own title repeated as the first heading.
    first = next((el for el in root.iter() if el.tag in ("h1", "h2")), None)
    if first is not None and normalize(first.text()) == normalize(title):
        replace(first, [])

    # Content headings sit below the chapter's <h1>.
    for el in root.iter():
        if el.tag == "h1":
            el.tag = "h2"


def is_block(node: Node) -> bool:
    return isinstance(node, Element) and node.tag in BLOCK


def has_content(nodes: list) -> bool:
    return any(isinstance(n, Element) or n.strip() for n in nodes)


def post_order(el: Element):
    for c in list(el.children):
        if isinstance(c, Element):
            yield from post_order(c)
    yield el


def fix_block_nesting(root: Element) -> None:
    """Make block-in-inline and block-in-heading markup valid XHTML without changing text.
    Runs innermost-first so blocks exposed by one fix are handled by the next."""
    for el in list(post_order(root)):
        if el is root:
            continue
        has_block = any(is_block(c) for c in el.children)
        if el.tag in PHRASING and has_block:
            if el.attrs.get("id", "").startswith("docs-internal-guid"):
                replace(el, el.children)  # Google Docs wrapper: renders as normal weight
            else:
                replace(el, push_inline_down(el))
        elif el.tag in HEADINGS and has_block:
            flatten_heading(el)
        elif el.tag == "figcaption" and el.parent.tag != "figure":
            parent = el.parent
            siblings = [c for c in parent.children if isinstance(c, Element)]
            if (parent.tag == "div" and any(d.tag == "img" for d in parent.iter())
                    and el in (siblings[0], siblings[-1])):
                parent.tag = "figure"
            else:
                el.tag = "p"
        elif el.tag == "li" and el.parent.tag not in ("ul", "ol"):
            el.tag = "p"
        elif el.tag in ("dt", "dd") and el.parent.tag != "dl":
            el.tag = "p"
        elif el.tag in TABLE_PARTS and not in_table(el):
            replace(el, el.children)  # leftover of a layout table (e.g. paulgraham.com)


def in_table(el: Element) -> bool:
    parent = el.parent
    while parent is not None:
        if parent.tag == "table":
            return True
        parent = parent.parent
    return False


def push_inline_down(el: Element) -> list:
    """<b>x<p>y</p></b> -> <b>x</b><p><b>y</b></p>: valid, and the formatting is kept."""
    pending_id = [el.attrs.get("id")]  # ids must stay unique: only the first copy gets it

    def copy_of(nodes: list) -> Element:
        attrs = {k: v for k, v in el.attrs.items() if k != "id"}
        if pending_id[0]:
            attrs["id"], pending_id[0] = pending_id[0], None
        copy = Element(el.tag, attrs)
        for n in nodes:
            copy.append(n)
        return copy

    def wrap(nodes: list) -> list:
        out, run = [], []
        for n in nodes + [None]:
            if n is None or is_block(n):
                out.extend([copy_of(run)] if has_content(run) else run)
                run = []
                if n is not None:
                    if n.tag in WRAP_INSIDE:
                        inner, n.children = wrap(n.children), []
                        for m in inner:
                            n.append(m)
                    out.append(n)
            else:
                run.append(n)
        return out

    return wrap(el.children)


def flatten_heading(h: Element) -> None:
    """Blocks inside a heading: keep the text as lines of the heading (<br/> between them),
    or, if they carry structure (lists, tables, figures), turn the heading into a div."""
    while any(is_block(c) for c in h.children):
        if any(is_block(c) and c.tag in STRUCTURAL for c in h.children):
            h.tag = "div"
            return
        segments, run = [], []
        for c in h.children:
            if is_block(c):
                segments.append(run)
                run = []
                if c.tag != "hr":
                    if "id" in c.attrs:
                        h.attrs.setdefault("id", c.attrs["id"])
                    segments.append(list(c.children))
            else:
                run.append(c)
        segments.append(run)
        h.children = []
        for i, seg in enumerate(s for s in segments if has_content(s)):
            if i:
                h.append(Element("br"))
            for n in seg:
                h.append(n)


def repair_structure(root: Element) -> None:
    """Final pass for invalid nesting that real sites produce (or earlier steps leave behind)."""
    for el in list(post_order(root)):
        if el is root:
            continue
        if el.tag == "p" and any(is_block(c) for c in el.children):
            el.tag = "div"  # a paragraph can't hold blocks; a div can
        elif el.tag == "pre":  # e.g. <pre><p><code>..</code></p></pre>: keep the lines, drop the blocks
            blocks = [c for c in el.children if is_block(c)]
            for i, c in enumerate(blocks):
                replace(c, c.children + (["\n"] if i < len(blocks) - 1 else []))
        elif el.tag == "figure":
            fix_figure(el)
        elif el.tag in ("ul", "ol"):
            adopt_stray_children(el, allowed={"li"}, wrapper="li")
        elif el.tag in ("table", "thead", "tbody", "tfoot", "tr"):
            foster_stray_children(el)
        if el.tag == "dl":
            fix_dl(el)


def fix_dl(dl: Element) -> None:
    """A definition list holds only groups of <dt>s followed by <dd>s. Content before the first <dt>
    (including a leading <dd>) moves out to just before the list; anything else stray joins the
    previous <dd>; every <dt> group gets a <dd>, even if the site left it empty."""
    first_dt = next((i for i, c in enumerate(dl.children) if isinstance(c, Element) and c.tag == "dt"), None)
    lead = dl.children[:first_dt] if first_dt is not None else list(dl.children)
    if any(isinstance(c, Element) or c.strip() for c in lead):
        dl.children = dl.children[len(lead):]
        parent = dl.parent
        i = parent.children.index(dl)
        for n in lead:
            if isinstance(n, Element):
                n.parent = parent
                if n.tag == "dd":
                    n.tag = "div"
        parent.children[i:i] = lead
        if first_dt is None:  # nothing left: drop the empty list
            parent.children.remove(dl)
            return
    adopt_stray_children(dl, allowed={"dt", "dd"}, wrapper="dd")
    kids = [c for c in dl.children if isinstance(c, Element)]
    for i, c in enumerate(kids):
        if c.tag == "dt" and (i + 1 == len(kids) or kids[i + 1].tag not in ("dt", "dd")):
            dd = Element("dd")
            dd.parent = dl
            dl.children.insert(dl.children.index(c) + 1, dd)


def adopt_stray_children(el: Element, allowed: set, wrapper: str) -> None:
    """Text and elements a list can't hold directly (<ul><ul>…, <ul>text…, <dl><p>…) move into the
    previous item (<li>/<dd>), or a new one if there is none, as browsers display them."""
    kids, el.children, item = el.children, [], None
    for c in kids:
        if (isinstance(c, Element) and c.tag in allowed) or (isinstance(c, str) and not c.strip()):
            el.children.append(c)
            if isinstance(c, Element):
                item = c if c.tag == wrapper else None
            continue
        if item is None:
            item = Element(wrapper)
            item.parent = el
            el.children.append(item)
        item.append(c)


TABLE_CHILDREN = {"table": {"caption", "thead", "tbody", "tfoot", "tr"}, "thead": {"tr"}, "tbody": {"tr"},
                  "tfoot": {"tr"}, "tr": {"td", "th"}}


def foster_stray_children(el: Element) -> None:
    """Content directly inside a table or row (not in a cell) moves to just before the table,
    which is where browsers show it."""
    allowed = TABLE_CHILDREN[el.tag]
    stray = [c for c in el.children if (isinstance(c, Element) and c.tag not in allowed)
             or (isinstance(c, str) and c.strip())]
    if not stray:
        return
    table = el
    while table.tag != "table" and table.parent is not None:
        table = table.parent
    el.children = [c for c in el.children if not any(c is s for s in stray)]
    parent = table.parent if table.tag == "table" else None
    if parent is None:
        return
    i = parent.children.index(table)
    for n in stray:
        if isinstance(n, Element):
            n.parent = parent
    parent.children[i:i] = stray


def fix_figure(fig: Element) -> None:
    """A figcaption must be a figure's first or last child: content after a caption in the
    middle moves out to just after the figure; any extra captions become divs."""
    elements = [c for c in fig.children if isinstance(c, Element) or c.strip()]  # text counts too
    captions = [c for c in elements if isinstance(c, Element) and c.tag == "figcaption"]
    for extra in captions[1:]:
        extra.tag = "div"
    if not captions or any(captions[0] is e for e in (elements[0], elements[-1])):
        return
    i = fig.children.index(captions[0])
    tail, fig.children = fig.children[i + 1:], fig.children[:i + 1]
    parent = fig.parent
    j = parent.children.index(fig)
    for n in tail:
        if isinstance(n, Element):
            n.parent = parent
    parent.children[j + 1:j + 1] = tail


# Footnote labels: 1-3 digits, one letter, or note symbols, optionally in matching brackets.
FOOTNOTE_LABEL = re.compile(r"(\[)?(?:[0-9]{1,3}|[a-zA-Z]|[*†‡§¶]{1,3})(?(1)\])")
NOTE_BLOCKS = {"div", "p", "li", "dd", "blockquote"}


def link_footnotes(root: Element) -> None:
    """Restore footnotes whose anchors were stripped (GoodLinks drops ids, e.g. on Substack).
    A reference ("1" -> #footnote-1) and its note's back link ("1" -> #footnote-anchor-1) point at
    each other, so two links with the same short label and missing targets give each other's
    anchor: the reference (the earlier one) gets id footnote-anchor-1; the note gets footnote-1, on
    the block holding it when that block holds just this note (pop-up readers then show the note's
    text), else on the back link. References become superscript, marked as note references."""
    ids = {el.attrs["id"] for el in root.iter() if "id" in el.attrs}
    groups: dict = {}  # label -> {href: [links in document order]}
    for a in root.iter():
        if a.tag != "a" or not a.attrs.get("href", "").startswith("#"):
            continue
        label = a.text().strip()
        if a.attrs["href"][1:] not in ids and FOOTNOTE_LABEL.fullmatch(label):
            groups.setdefault(label, {}).setdefault(a.attrs["href"], []).append(a)
    pairs = []
    for by_href in groups.values():
        if len(by_href) != 2:  # exactly two distinct targets: reference(s) and back link
            continue
        (ref_href, refs), (back_href, backs) = by_href.items()  # dict keeps document order
        ref_id, back_id = back_href[1:], ref_href[1:]
        if (len(backs) != 1 or ref_id == back_id or {ref_id, back_id} & ids
                or re.search(r"\s", ref_id + back_id)  # not valid as ids
                or "id" in refs[0].attrs or "id" in backs[0].attrs
                or any(is_block(d) for a in refs for d in a.iter())):  # a block can't go in <sup>
            continue
        pairs.append((refs, backs[0], ref_id, back_id))
        ids |= {ref_id, back_id}  # reserved now, so a later pair can't claim the same anchor
    back_links = [back for _, back, _, _ in pairs]
    for refs, back, ref_id, back_id in pairs:
        refs[0].attrs["id"] = ref_id
        note = back.parent
        inside = list(note.iter())
        holds_one_note = (note.tag in NOTE_BLOCKS and note.parent is not None and "id" not in note.attrs
                          and sum(1 for d in inside if any(d is b for b in back_links)) == 1
                          and not any(d is r for d in inside for r in refs))  # not a wrapper around the text
        (note if holds_one_note else back).attrs["id"] = back_id
        for a in refs:
            a.attrs["epub:type"] = "noteref"
            if a.parent.tag != "sup" and not any(d.tag == "sup" for d in a.iter()):
                sup = Element("sup")
                replace(a, [sup])
                sup.append(a)


def drop_dangling_anchors(root: Element) -> None:
    """Unwrap in-page links whose target was removed during cleanup (EPUBCheck RSC-012)."""
    ids = {el.attrs["id"] for el in root.iter() if "id" in el.attrs}
    for a in [el for el in root.iter() if el.tag == "a"]:
        href = a.attrs.get("href", "")
        if href.startswith("#") and href[1:] not in ids:
            replace(a, a.children)


def normalize(s: str) -> str:
    return re.sub(r"\W+", " ", s).strip().lower()


def remove_empty(el: Element) -> None:
    for c in list(el.children):
        if isinstance(c, Element):
            remove_empty(c)
            has_media = any(d.tag in ("img", "br", "hr") for d in c.iter())
            if c.tag in REMOVE_IF_EMPTY and not c.text().strip() and not has_media and "id" not in c.attrs:
                # Keep the space of e.g. <strong> </strong>: it separates two words.
                i = el.children.index(c)
                el.children[i:i + 1] = [" "] if c.tag in PHRASING | {"a"} and c.text() else []


def esc(s: str, quote_marks: bool = False) -> str:
    s = XML_INVALID.sub("", s)  # control characters are illegal anywhere in XML
    s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return s.replace('"', "&quot;") if quote_marks else s


def to_xhtml(node: Node) -> str:
    if isinstance(node, str):
        return esc(node)
    attrs = "".join(f' {k}="{esc(str(v), True)}"' for k, v in node.attrs.items())
    if node.tag in VOID:
        return f"<{node.tag}{attrs}/>"
    inner = "".join(to_xhtml(c) for c in node.children)
    return f"<{node.tag}{attrs}>{inner}</{node.tag}>"


# ---------------------------------------------------------------------------
# Images: download, convert to Kindle-safe PNG/JPEG
# ---------------------------------------------------------------------------


@dataclass
class ImageResult:
    url: str
    file: Optional[Path] = None
    width: int = 0
    height: int = 0
    frames: int = 1
    error: str = ""


def swift_binary(src: Path) -> Path:
    """A helper program, compiled again whenever its source changed."""
    binary = CACHE / src.stem
    if not binary.exists() or binary.stat().st_mtime < src.stat().st_mtime:
        print(f"Compiling {src.name} (first run only)...", file=sys.stderr)
        CACHE.mkdir(exist_ok=True)
        new = binary.with_name(f"{src.stem}.{os.getpid()}.new")  # renamed when finished: another build may be waiting for it
        # The compiler's module cache is large (~130 MB) and only needed while compiling.
        with tempfile.TemporaryDirectory() as modules:
            env = dict(os.environ, CLANG_MODULE_CACHE_PATH=modules)
            result = subprocess.run(
                ["swiftc", "-O", "-module-cache-path", modules, str(src), "-o", str(new)],
                capture_output=True, text=True, env=env)
        if result.returncode != 0:
            raise ToolError(f"Failed to compile {src.name}:\n{result.stderr}")
        os.replace(new, binary)
    return binary


def converted_dir() -> Path:
    """Converted images depend on the converter, so its source hash is part of the cache path."""
    version = hashlib.sha1(IMGCONV_SRC.read_bytes()).hexdigest()[:8]
    return CACHE / f"img-{MAX_IMAGE_WIDTH}x{MAX_IMAGE_HEIGHT}-{version}"


def proxied_original(url: Optional[str]) -> Optional[str]:
    """The original image behind a proxy URL like
    https://substackcdn.com/image/fetch/w_1272,.../https%3A%2F%2Fsubstack-post-media...gif"""
    match = re.search(r"/(https?%3A%2F%2F[^/?#]+)$", urlsplit(url).path, re.I) if url else None
    return unquote(match.group(1)) if match else None


def prune_cache() -> None:
    """Delete cached images not used in the last CACHE_MAX_AGE_DAYS (mtime is bumped on each use)."""
    cutoff = datetime.now().timestamp() - CACHE_MAX_AGE_DAYS * 86400
    for d in CACHE.glob("img-*"):
        for f in d.iterdir():
            if f.is_file() and f.stat().st_mtime < cutoff:
                f.unlink()


def download(url: str, referer: str, dest: Path) -> str:
    """Save url to dest; returns "" on success or an error message.
    Uses curl: urllib's HTTP/1.1 downloads were truncated by some CDNs."""
    tmp = dest.with_suffix(".part")  # written fully, then renamed, so the cache never holds partial files
    if url.startswith("data:"):
        header, _, data = url.partition(",")
        tmp.write_bytes(base64.b64decode(data) if ";base64" in header else unquote_to_bytes(data))
        tmp.rename(dest)
        return ""
    scheme = urlsplit(url).scheme
    if scheme == "file":  # media GoodLinks saved locally
        path = Path(url2pathname(urlsplit(url).path)).resolve()
        if GOODLINKS_MEDIA.resolve() not in path.parents:
            return "local file outside GoodLinks' media folder; not included"
        shutil.copyfile(path, tmp)
        tmp.rename(dest)
        return ""
    if scheme not in ("http", "https"):
        return f"unsupported URL scheme: {scheme or '(none)'}"
    base = ["curl", "-sS", "-L", "-g", "--fail", "--retry", "2", "--max-time", "60", "-A", USER_AGENT,
            "-H", "Accept: image/avif,image/webp,image/png,image/*;q=0.8", "-o", str(tmp)]
    result = subprocess.run(base + ["-e", referer, url], capture_output=True, text=True)
    if result.returncode == 22 and re.search(r"\b40[13]\b", result.stderr):
        result = subprocess.run(base + [url], capture_output=True, text=True)  # some CDNs reject any Referer
    if result.returncode != 0:
        tmp.unlink(missing_ok=True)
        lines = result.stderr.strip().splitlines()  # retries add lines; the last one is the outcome
        return lines[-1].replace("curl: ", "") if lines else f"curl exit {result.returncode}"
    tmp.rename(dest)
    return ""


_key_locks: dict = {}
_key_locks_guard = threading.Lock()


def process_image(url: str, referer: str, binary: Path, out_dir: Path) -> ImageResult:
    key = hashlib.sha1(url.encode()).hexdigest()
    with _key_locks_guard:  # the same URL can be a primary in one job and a fallback in another
        lock = _key_locks.setdefault(key, threading.Lock())
    with lock:
        return _process_image(url, referer, binary, out_dir, key)


def _process_image(url: str, referer: str, binary: Path, out_dir: Path, key: str) -> ImageResult:
    src_dir = CACHE / "img-src"
    src_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    meta_file = out_dir / f"{key}.json"
    src_file = src_dir / key
    try:
        cached = image_result(url, meta_file.read_text(), out_dir)
    except (OSError, ValueError, KeyError, TypeError):  # missing or corrupt: process again
        cached = None
    if cached is not None and cached.file.exists():
        for f in (meta_file, cached.file, src_file):  # mark as recently used
            if f.exists():
                os.utime(f)
        return cached
    if not src_file.exists():
        try:
            error = download(url, referer, src_file)
        except (OSError, ValueError) as e:
            error = repr(e)
        if error:
            return ImageResult(url, error=f"download failed: {error}")
    result = subprocess.run([str(binary), str(src_file), str(out_dir / key), str(MAX_IMAGE_WIDTH),
                             str(MAX_IMAGE_HEIGHT)],
                            capture_output=True, text=True)
    if result.returncode != 0:
        src_file.unlink(missing_ok=True)  # often an HTML error page; download again next run
        return ImageResult(url, error=f"conversion failed: {result.stderr.strip()}")
    tmp = meta_file.with_suffix(".tmp")
    tmp.write_text(result.stdout)
    tmp.replace(meta_file)
    return image_result(url, result.stdout, out_dir)


def image_result(url: str, imgconv_json: str, out_dir: Path) -> ImageResult:
    """ImageResult from imgconv's output line (also stored as the cache's .json file)."""
    info = json.loads(imgconv_json)
    file = out_dir / Path(info["path"]).name  # the cache may have been synced from another Mac
    return ImageResult(url, file, int(info["width"]), int(info["height"]), int(info["frames"]))


def fetch_images(articles: list[Article], parsed: list, progress: Progress = no_progress) -> dict:
    """Download and convert every image of every article in parallel.
    Returns {(image URL, fallback URL or None): ImageResult}, the key build_chapter looks up."""
    prune_cache()
    binary, out_dir = swift_binary(IMGCONV_SRC), converted_dir()
    jobs: dict = {}  # (image URL, fallback URL or None) -> referer
    for a, (root, _) in zip(articles, parsed):
        for el in root.iter():
            if el.tag == "img" and el.attrs.get("src"):
                jobs.setdefault((el.attrs["src"], el.attrs.get(FALLBACK_ATTR)), a.meta.get("url", ""))

    def fetch(job: tuple) -> ImageResult:
        (src, fallback), referer = job
        # In order: the image (or linked full-size original), the inline image, and for image
        # proxies such as Substack's CDN the original URL embedded in the proxy URL.
        candidates = [src, fallback, proxied_original(src), proxied_original(fallback)]
        tried, errors = [], []
        for url in candidates:
            if not url or url in tried:
                continue
            tried.append(url)
            res = process_image(url, referer, binary, out_dir)
            if not res.error:
                return res
            errors.append(res.error if not errors else f"also tried {url}: {res.error}")
        return ImageResult(src, error="; ".join(errors))

    results = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        for result in pool.map(fetch, jobs.items()):
            results.append(result)
            progress("Getting images", len(results), len(jobs), "")
    return dict(zip(jobs, results))


# ---------------------------------------------------------------------------
# EPUB assembly
# ---------------------------------------------------------------------------

CSS = """\
/* Minimal on purpose: the Kindle supplies fonts, size, margins, alignment and paragraph spacing. */
p { margin-top: 0; margin-bottom: 0; }  /* default 1em margins double up with Kindle's spacing setting */
h1.gl-title { font-size: 1.6em; line-height: 1.2; margin: 0 0 0.4em 0; }
p.gl-meta { font-size: 0.85em; color: #555555; margin: 0 0 0.2em 0; }
p.gl-source { font-size: 0.75em; color: #555555; margin: 0 0 1.8em 0; word-wrap: break-word; }
h2, h3, h4, h5, h6 { line-height: 1.25; margin: 1.4em 0 0.5em 0; page-break-after: avoid; }
figure { margin: 1.2em 0; padding: 0; page-break-inside: avoid; }
img { max-width: 100%; height: auto; }
figure img { display: block; margin: 0 auto; }
img.wide { width: 100%; object-fit: contain; }
figcaption { font-size: 0.8em; text-align: center; margin-top: 0.4em; color: #444444; }
blockquote { margin: 1em 1.5em; }
pre { white-space: pre-wrap; font-family: monospace; font-size: 0.8em; margin: 1em 0; }
code { font-family: monospace; }
table { border-collapse: collapse; margin: 1em 0; font-size: 0.9em; }
th, td { border: 1px solid #999999; padding: 0.2em 0.4em; vertical-align: top; }
p.img-missing { font-size: 0.85em; font-style: italic; text-align: center; color: #555555; }
p.gl-embed { font-size: 0.85em; font-style: italic; }
p.gl-end { text-align: center; font-size: 0.85em; color: #555555; margin-top: 2.5em; }
"""


def xhtml_page(title: str, body: str, lang: str) -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
        f'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" '
        f'xml:lang="{esc(lang, True)}" lang="{esc(lang, True)}">\n'
        f'<head>\n<meta charset="utf-8"/>\n<title>{esc(title)}</title>\n'
        '<link rel="stylesheet" type="text/css" href="style.css"/>\n</head>\n'
        f"<body>\n{body}\n</body>\n</html>\n"
    )




@dataclass
class Chapter:
    title: str
    filename: str
    xhtml: str


def article_title(article: Article) -> str:
    return (article.meta.get("title") or article.meta.get("url") or "Untitled").strip()


def parse_article(article: Article) -> tuple[Element, list[str]]:
    """Cleaned content tree, plus notes on content that could not be carried over."""
    url = article.meta.get("url", "")
    builder = TreeBuilder(url)
    builder.feed(article.html)
    builder.close()
    tidy(builder.root, article_title(article), url)
    return builder.root, builder.notes


def build_chapter(index: int, article: Article, root: Element, notes: list[str], images: dict,
                  used: set, lang: str, report: list[str]) -> Chapter:
    meta = article.meta
    title = article_title(article)
    url = meta.get("url", "")

    for img in [el for el in root.iter() if el.tag == "img"]:
        res = images.get((img.attrs["src"], img.attrs.pop(FALLBACK_ATTR, None)))
        if res is None or res.error:
            src = img.attrs["src"]
            report.append(f"  image unavailable: {src}\n    {res.error if res else 'not downloaded'}" if src
                          else "  image unavailable: it has no usable address")
            alt = img.attrs.get("alt", "").strip()
            label = f"[Image unavailable{': ' + alt if alt else ''}]"
            if img.parent.tag == "figure":
                note = Element("p", {"class": "img-missing"})
                note.append(label)
                replace(img, [note])
            else:  # inline image inside running text
                replace(img, [label])
        elif res.width <= 2 or res.height <= 2:
            replace(img, [])  # tracking pixel
        else:
            if res.frames > 1:
                report.append(f"  animated image ({res.frames} frames) reduced to its last frame: {res.url}")
            img.attrs["src"] = "images/" + res.file.name
            used.add(res.file)
            if res.width >= WIDE_IMAGE_MIN:
                img.attrs["class"] = "wide"
            if res.width >= WIDE_IMAGE_MIN or res.height >= TALL_IMAGE_MIN:
                pct = round(100 * MAX_IMAGE_PAGE_SHARE * PAGE_ASPECT * res.width / res.height)
                if pct < 100:  # portrait/tall image: full width would fill the whole page
                    img.attrs["style"] = f"width: {max(pct, MIN_IMAGE_WIDTH_PCT)}%"
    remove_empty(root)
    repair_structure(root)
    drop_dangling_anchors(root)

    details = [site_name(url), (meta.get("author") or "").strip()]
    words = meta.get("wordCount") or word_count(article.html)
    if words:
        details.append(f"{max(1, round(words / WORDS_PER_MINUTE))} min read")
    header = (f'<h1 class="gl-title">{esc(title)}</h1>\n'
              f'<p class="gl-meta">{esc(" • ".join(d for d in details if d))}</p>\n')
    if url:
        header += f'<p class="gl-source"><a href="{esc(safe_url(url), True)}">{esc(url)}</a></p>\n'
    # Each chapter starts on a new page; this marks where the article itself stops.
    footer = '\n<p class="gl-end">\u2014 End of article \u2014</p>'
    body = header + "".join(to_xhtml(c) for c in root.children) + footer
    for note, count in collections.Counter(notes).items():  # e.g. 60 omitted SVGs -> one line
        report.append(f"  {note}" + (f" (x{count})" if count > 1 else ""))
    return Chapter(title, f"chapter{index:03d}.xhtml", xhtml_page(title, body, lang))


def write_epub(path: Path, book_title: str, chapters: list[Chapter], image_files: list[Path],
               authors: list[str], lang: str, cover: Optional[Path] = None) -> None:
    book_id = f"urn:uuid:{uuid.uuid4()}"
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    media_types = {".png": "image/png", ".jpg": "image/jpeg"}

    nav_items = "\n".join(f'<li><a href="{c.filename}">{esc(c.title)}</a></li>' for c in chapters)
    nav = xhtml_page("Contents", '<nav epub:type="toc" id="toc">\n<h1>Contents</h1>\n'
                     f"<ol>\n{nav_items}\n</ol>\n</nav>", lang)
    nav_points = "\n".join(
        f'<navPoint id="np{i}" playOrder="{i}"><navLabel><text>{esc(c.title)}</text></navLabel>'
        f'<content src="{c.filename}"/></navPoint>' for i, c in enumerate(chapters, 1))
    ncx = ('<?xml version="1.0" encoding="utf-8"?>\n'
           '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">\n'
           f'<head><meta name="dtb:uid" content="{book_id}"/></head>\n'
           f"<docTitle><text>{esc(book_title)}</text></docTitle>\n<navMap>\n{nav_points}\n</navMap>\n</ncx>\n")

    manifest = ['<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
                '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>',
                '<item id="css" href="style.css" media-type="text/css"/>']
    manifest += [f'<item id="c{i}" href="{c.filename}" media-type="application/xhtml+xml"/>'
                 for i, c in enumerate(chapters, 1)]
    manifest += [f'<item id="img-{f.stem[:16]}" href="images/{f.name}" media-type="{media_types[f.suffix]}"/>'
                 for f in image_files]
    if cover:  # only declared, not a page of its own: the Kindle shows it by itself
        manifest.append('<item id="cover" href="cover.jpg" media-type="image/jpeg" properties="cover-image"/>')
    cover_meta = '<meta name="cover" content="cover"/>\n' if cover else ""
    spine = ['<itemref idref="nav"/>'] if len(chapters) > 1 else []
    spine += [f'<itemref idref="c{i}"/>' for i in range(1, len(chapters) + 1)]
    creators = "\n".join(f"<dc:creator>{esc(a)}</dc:creator>" for a in authors) or "<dc:creator>GoodLinks</dc:creator>"
    opf = ('<?xml version="1.0" encoding="utf-8"?>\n'
           f'<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid" xml:lang="{esc(lang, True)}">\n'
           '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
           f'<dc:identifier id="bookid">{book_id}</dc:identifier>\n'
           f"<dc:title>{esc(book_title)}</dc:title>\n<dc:language>{esc(lang)}</dc:language>\n{creators}\n"
           f"<dc:date>{now[:10]}</dc:date>\n<meta property=\"dcterms:modified\">{now}</meta>\n{cover_meta}</metadata>\n"
           "<manifest>\n" + "\n".join(manifest) + "\n</manifest>\n"
           '<spine toc="ncx">\n' + "\n".join(spine) + "\n</spine>\n</package>\n")
    container = ('<?xml version="1.0" encoding="utf-8"?>\n'
                 '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
                 '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
                 "</rootfiles>\n</container>\n")

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    try:
        _write_zip(tmp, container, opf, nav, ncx, chapters, image_files, cover)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    os.replace(tmp, path)


def _write_zip(tmp: Path, container: str, opf: str, nav: str, ncx: str, chapters: list, image_files: list,
               cover: Optional[Path]) -> None:
    with zipfile.ZipFile(tmp, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        deflate = {"compress_type": zipfile.ZIP_DEFLATED}
        z.writestr("META-INF/container.xml", container, **deflate)
        z.writestr("OEBPS/content.opf", opf, **deflate)
        z.writestr("OEBPS/nav.xhtml", nav, **deflate)
        z.writestr("OEBPS/toc.ncx", ncx, **deflate)
        z.writestr("OEBPS/style.css", CSS, **deflate)
        for c in chapters:
            z.writestr(f"OEBPS/{c.filename}", c.xhtml, **deflate)
        for f in image_files:
            z.write(f, f"OEBPS/images/{f.name}", **deflate)
        if cover:
            z.write(cover, COVER_IN_EPUB, **deflate)


def slugify(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-").lower()[:60] or "goodlinks"


# ---------------------------------------------------------------------------
# Building: articles -> chapters -> EPUB files -> checked and recorded (used by main() and app.py)
# ---------------------------------------------------------------------------


@dataclass
class Book:
    """One written EPUB file; `path` changes if it fails EPUBCheck."""
    path: Path
    title: str
    articles: list
    images: int
    cover_error: str = ""  # why it has no cover


def make_chapters(articles: list[Article], lang: str, progress: Progress = no_progress) -> tuple[list, list, list]:
    """Per article: its chapter, the image files it uses, and notes on what couldn't be carried over."""
    parsed = []
    for i, a in enumerate(articles):
        progress("Preparing articles", i, len(articles), article_title(a))
        parsed.append(parse_article(a))
    images = fetch_images(articles, parsed, progress)
    chapters, chapter_images, chapter_notes = [], [], []
    for i, (a, (root, notes)) in enumerate(zip(articles, parsed), 1):
        progress("Making chapters", i - 1, len(articles), article_title(a))
        used, report = set(), []
        chapters.append(build_chapter(i, a, root, notes, images, used, lang, report))
        chapter_images.append(used)
        chapter_notes.append(report)
    return chapters, chapter_images, chapter_notes


def make_cover(output: Path, title: str, articles: list[Article], colors_file: Optional[Path],
               day: Optional[datetime] = None) -> None:
    """Draw the cover of an EPUB with this title and these articles. Raises if it can't."""
    minutes = [reading_minutes(a) for a in articles]
    draw_cover(swift_binary(COVER_SRC), output, title, [(a.meta.get("tags") or [], m) for a, m in zip(articles, minutes)],
               " ".join(sorted(str(a.meta.get("id")) for a in articles)), format_minutes(sum(minutes)), tag_label, colors_file, day)


COVER_IN_EPUB = "OEBPS/cover.jpg"
COVER_PROBLEMS = (ToolError, OSError, subprocess.SubprocessError)  # what make_cover raises


def write_book(path: Path, title: str, articles: list[Article], chapters: list[Chapter], images: set, lang: str,
               colors_file: Optional[Path]) -> Book:
    """One EPUB with its cover. Without a cover it is still a good book, so a failure is only noted."""
    image_files = sorted(images, key=lambda f: f.name)
    authors = ([a.meta["author"].strip() for a in articles if (a.meta.get("author") or "").strip()]
               if len(articles) == 1 else [])
    book = Book(path, title, articles, len(image_files))
    with tempfile.TemporaryDirectory() as folder:
        cover: Optional[Path] = Path(folder) / "cover.jpg"
        try:
            make_cover(cover, title, articles, colors_file)
        except COVER_PROBLEMS as e:
            cover, book.cover_error = None, str(e)
        write_epub(path, title, chapters, image_files, authors, lang, cover)
    return book


def write_books(articles: list[Article], chapters: list[Chapter], chapter_images: list[set], book_title: str, stem: str,
                folder: Path, taken: set, lang: str, colors_file: Optional[Path] = None) -> list[Book]:
    """Write one EPUB, or several parts if it would be too big for Send to Kindle. Never overwrites a file
    or reuses a name in `taken`."""
    parts = split_parts([len(c.xhtml.encode()) for c in chapters], chapter_images, MAX_EPUB_MB * 1_000_000,
                        lambda f: f.stat().st_size)
    books: list[Book] = []
    for k, part in enumerate(parts, 1):
        title, part_stem = book_title, stem
        if len(parts) > 1:
            title, part_stem = f"{book_title} ({k} of {len(parts)})", f"{stem}-part{k}"
        books.append(write_book(unique_path(folder, part_stem, taken), title, [articles[i] for i in part],
                                [chapters[i] for i in part], set().union(*(chapter_images[i] for i in part)), lang, colors_file))
    return books


def settle_book(book: Book, ok: Optional[bool], state: State) -> None:
    """After EPUBCheck: record the book as exported, or, if it failed, only rename the file: its articles
    stay available, since Send to Kindle may reject it."""
    if ok is False:
        failed = book.path.with_name(book.path.stem + ".failed.epub")
        os.replace(book.path, failed)
        book.path = failed
        return
    state.reload()  # building takes a while; keep what other commands recorded meanwhile
    state.add_export(book.path.name, book.title, [a.meta["id"] for a in book.articles])
    state.save()


def write_rebuild(name: str, title: str, articles: list, chapters: list, chapter_images: list, folder: Path,
                  lang: str, colors_file: Optional[Path] = None) -> Book:
    """Write a recorded EPUB again, next to the old file; settle_rebuild then replaces the old one."""
    if len(split_parts([len(c.xhtml.encode()) for c in chapters], chapter_images, MAX_EPUB_MB * 1_000_000,
                       lambda f: f.stat().st_size)) > 1:
        raise ToolError(f"Rebuilt, {name} would exceed Send to Kindle's size limit (~{MAX_EPUB_MB} MB). Nothing written; "
                        "forget it (./library.py forget) and make a new bundle instead.")
    return write_book(folder / f"{Path(name).stem}.rebuild.epub", title, articles, chapters, set().union(*chapter_images),
                      lang, colors_file)


def settle_rebuild(name: str, book: Book, ok: Optional[bool], state: State) -> None:
    """After EPUBCheck: replace the old file and update its record, or, if the rebuild failed, only rename it."""
    if ok is False:
        failed = book.path.with_name(Path(name).stem + ".failed.epub")
        os.replace(book.path, failed)
        book.path = failed
        return
    final = book.path.with_name(name)
    os.replace(book.path, final)
    book.path = final
    old_entry = state.exports[name]
    state.reload()  # rebuilding takes a while; keep what other commands recorded meanwhile
    entry = state.exports.setdefault(name, old_entry)
    entry.update(built=now_iso(), articles=[a.meta["id"] for a in book.articles])  # marked_read is kept
    state.save()


def load_chosen(api: GoodLinksAPI, ids: list, report: list[str], progress: Progress = no_progress) -> list[Article]:
    """Hand-picked articles: newest saved first, the same article only once. Read/exported filters don't apply."""
    articles = load_recorded(api, ids, report, progress)
    articles.sort(key=lambda a: a.meta.get("addedAt") or "", reverse=True)
    unique = {link["id"] for link in skip_duplicates([a.meta for a in articles], report)}
    return [a for a in articles if a.meta["id"] in unique]


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Export GoodLinks articles to a Kindle-ready EPUB. Bundles skip read and already-exported "
                    "articles and list the newest saved first.")
    ap.add_argument("urls", nargs="*", help="URLs of saved GoodLinks articles (or pipe them in, one per line)")
    src = ap.add_argument_group("bundle: choose articles (one of)")
    src.add_argument("--tag", action="append", default=[], help="articles with this tag; repeat for any of several")
    src.add_argument("--untagged", action="store_true", help="articles without tags")
    src.add_argument("--all", action="store_true", help="all articles")
    flt = ap.add_argument_group("bundle: filters")
    flt.add_argument("--since", type=parse_since, help="saved on/after a date (YYYY-MM-DD) or within an age (30d, 2w)")
    flt.add_argument("--until", type=parse_until, help="saved on/before a date (YYYY-MM-DD)")
    flt.add_argument("--starred", action="store_true", help="only starred articles")
    flt.add_argument("--exclude-tag", action="append", default=[], help="leave out articles with this tag (repeatable)")
    flt.add_argument("--budget", type=parse_budget, help="newest articles that fit this reading time (2h, 90m)")
    flt.add_argument("--include-read", action="store_true", help="also articles already read")
    flt.add_argument("--include-exported", action="store_true", help="also articles in earlier bundles")
    ap.add_argument("--rebuild", metavar="EPUB", help="rebuild a recorded EPUB with exactly its articles, same name "
                    "and title (e.g. after a fix); replaces the file and keeps the record")
    ap.add_argument("--dry-run", action="store_true", help="list the articles; build and record nothing")
    ap.add_argument("--samples", type=Path, help="offline mode: folder written by fetch_samples.sh")
    ap.add_argument("--title", help="book title (default: generated from the bundle or the article)")
    ap.add_argument("--lang", default="en", help="book language code (default: en)")
    ap.add_argument("-o", "--output", type=Path, default=ROOT / "out", help="output folder (default: out/)")
    ap.add_argument("--api", default=os.environ.get("GOODLINKS_API", DEFAULT_API))
    ap.add_argument("--token-ref", default=os.environ.get("GOODLINKS_TOKEN_REF", DEFAULT_TOKEN_REF))
    args = ap.parse_args()
    bundle = bool(args.tag or args.untagged or args.all)
    if not (args.urls or bundle or args.samples or args.rebuild) and not sys.stdin.isatty():
        args.urls = urls_from_text(sys.stdin.read())  # e.g. pbpaste | ./export.py
        if not args.urls:
            ap.error("no URLs found in the piped input")
    if sum(bool(x) for x in (args.urls, args.tag, args.untagged, args.all, args.samples, args.rebuild)) != 1:
        ap.error("give exactly one of: URLs, --tag, --untagged, --all, --rebuild, or --samples")
    if args.rebuild and args.title:
        ap.error("--rebuild keeps the recorded title; --title can't be used with it")
    filters = [n for n in ("since", "until", "starred", "exclude_tag", "budget", "include_read", "include_exported")
               if getattr(args, n) not in (None, False, [])]
    if filters and not bundle:
        ap.error(f"--{filters[0].replace('_', '-')} works only with --tag, --untagged or --all")

    report: list[str] = []
    state = State()
    args.tag = list(dict.fromkeys(args.tag))  # --tag x --tag x: once
    sel = Selection(args.tag, args.untagged, args.all, args.starred, args.exclude_tag, args.since, args.until,
                    args.include_read, args.include_exported)
    rebuild = recorded_name(state, args.rebuild) if args.rebuild else None
    if args.samples:
        articles = load_samples(args.samples)
    else:
        api = GoodLinksAPI(args.api, args.token_ref)
        if rebuild:
            articles = load_recorded(api, state.exports[rebuild]["articles"], report)
        elif bundle:
            articles = load_bundle(api, sel, args.budget, state.exported_ids(), report)
        else:
            articles = load_urls(api, args.urls, report)
    if not articles:
        print("\n".join(report) or "Nothing to export.")
        sys.exit(1)

    today = datetime.now()
    if rebuild:
        book_title, stem = state.exports[rebuild]["title"], Path(rebuild).stem
    elif args.title:
        book_title, stem = args.title, slugify(args.title)
    elif bundle:
        stem, book_title = bundle_name(sel, today)
    elif len(articles) == 1:
        book_title = article_title(articles[0])
        stem = slugify(book_title)
    else:
        book_title = f"GoodLinks · {today.strftime('%b %-d, %Y')}"
        stem = slugify(book_title)

    if args.dry_run:
        name = rebuild or unique_path(args.output, stem, set() if args.samples else set(state.exports)).name
        print_dry_run(book_title, name, articles, [parse_article(a) for a in articles], report)
        return
    chapters, chapter_images, notes = make_chapters(articles, args.lang)
    for a, lines in zip(articles, notes):
        report += [article_title(a)] + lines
    if rebuild:
        finish_rebuild(rebuild, book_title, articles, chapters, chapter_images, state, args, report)
        return
    record = not args.samples
    books = write_books(articles, chapters, chapter_images, book_title, stem, args.output,
                        set(state.exports) if record else set(), args.lang, COLORS_FILE if record else None)

    for book in books:
        print(f"\nWrote {book.path}  ({book.path.stat().st_size / 1e6:.1f} MB, {len(book.articles)} article(s), "
              f"{book.images} image(s))" + cover_note(book))
    if len(books) > 1:
        print(f"Split into {len(books)} parts to stay under Send to Kindle's size limit (~{MAX_EPUB_MB} MB each).")
    print("\n".join(report))

    failed = []
    for book in books:
        ok = epubcheck(book.path, prefix=f"{book.path.name}: " if len(books) > 1 else "")
        if not record:
            continue
        settle_book(book, ok, state)
        if ok is False:
            failed.append(book.path)
            continue
        print(f"Recorded in state.json as exported: {book.path.name}"
              + ("" if ok else " (not validated: EPUBCheck isn't installed)")
              + f"\n  (built it but won't send it? ./library.py forget {book.path.name})")
    for path in failed:
        print(failed_warning(path))


def recorded_name(state: State, epub: str) -> str:
    """The recorded EPUB name for a file name or path; exits with the recorded names if there is none."""
    name = Path(epub).name
    if name not in state.exports:
        known = "\n  ".join(sorted(state.exports)) or "(none yet)"
        sys.exit(f"{name} is not recorded in data/state.json. Recorded EPUBs:\n  {known}")
    return name


def load_recorded(api: GoodLinksAPI, ids: list, report: list[str], progress: Progress = no_progress) -> list[Article]:
    """The articles of a recorded EPUB, in their recorded order (gone ones are reported and left out)."""
    articles = []
    for i, link_id in enumerate(ids):
        progress("Loading articles", i, len(ids), "")
        link = api.get_link(link_id)
        content = api.content_html(link_id) if link else None
        if link is None:
            report.append(f"No longer in GoodLinks, left out: {link_id}")
        elif content is None:
            report.append(f"No article content available, left out: {link.get('title') or link_id}")
        else:
            articles.append(Article(link, content))
    return articles


def finish_rebuild(name: str, title: str, articles: list, chapters: list, chapter_images: list, state: State,
                   args, report: list[str]) -> None:
    """Write a rebuilt EPUB under its recorded name. It replaces the old file only if it passes EPUBCheck
    (or EPUBCheck isn't installed); otherwise the old file and its record stay as they were."""
    book = write_rebuild(name, title, articles, chapters, chapter_images, args.output, args.lang, COLORS_FILE)
    print(f"\nBuilt {name}  ({book.path.stat().st_size / 1e6:.1f} MB, {len(articles)} article(s), {book.images} image(s))"
          + cover_note(book))
    print("\n".join(report))
    try:
        ok = epubcheck(book.path)
    except BaseException:  # interrupted (Ctrl-C) or crashed: leave no half-checked file behind
        book.path.unlink(missing_ok=True)
        raise
    settle_rebuild(name, book, ok, state)
    if ok is False:
        bar = "!" * 72
        print(f"\n{bar}\n!!  WARNING: the rebuild FAILED EPUBCheck (details above). Saved as {book.path.name}\n"
              f"!!  {name} and its record are unchanged. Ask your AI assistant to fix the problem, then rebuild again.\n{bar}")
        return
    print(f"Replaced {book.path} and updated its record" + ("" if ok else " (not validated: EPUBCheck isn't installed)")
          + ".\n  Send the new file to your Kindle (and delete the old copy there if it shows up twice).")


def cover_note(book: Book) -> str:
    return f"\n  No cover: {book.cover_error}" if book.cover_error else ""


def failed_warning(path: Path) -> str:
    bar = "!" * 72
    return (f"\n{bar}\n!!  WARNING: the bundle FAILED EPUBCheck (details above). Saved as {path.name}\n"
            "!!  It was NOT recorded as exported: its articles stay available for the next bundle.\n"
            "!!  Send to Kindle may reject this file. Ask your AI assistant to fix the problem, then rebuild.\n"
            f"{bar}")


def print_dry_run(book_title: str, filename: str, articles: list[Article], parsed: list, report: list[str]) -> None:
    minutes = [reading_minutes(a) for a in articles]
    n_images = sum(1 for root, _ in parsed for el in root.iter() if el.tag == "img" and el.attrs.get("src"))
    print(f"\n{book_title}  ->  {filename}\n"
          f"{len(articles)} article(s), ~{format_minutes(sum(minutes))} of reading, {n_images} image(s) to download\n")
    for a, m in zip(articles, minutes):
        tags = ", ".join(a.meta.get("tags") or []) or "untagged"
        print(f"  {(a.meta.get('addedAt') or '')[:10]:10s}  {format_minutes(m):>12s}  {article_title(a)}  [{tags}]")
    if report:
        print("\n" + "\n".join(report))
    print("\nDry run: nothing built, nothing recorded. (File size is known after the build.)")


def epubcheck(out: Path, prefix: str = "") -> Optional[bool]:
    """run_epubcheck, printing the result."""
    ok, lines = run_epubcheck(out)
    if ok is None:
        print("EPUBCheck not installed; skipped validation.")
    else:
        print(prefix + ("EPUBCheck: passed" if ok else "EPUBCheck: FAILED\n" + "\n".join(lines)))
    return ok


def run_epubcheck(out: Path) -> tuple[Optional[bool], list[str]]:
    """(True if the file passes, False if it fails, None if EPUBCheck isn't installed; its messages)."""
    if not shutil.which("epubcheck"):
        return None, []
    # Java's image reader needs a writable temp dir; set it explicitly so sandboxed runs work too.
    java_opts = (os.environ.get("JAVA_TOOL_OPTIONS", "") + f" -Djava.io.tmpdir={tempfile.gettempdir()}").strip()
    check = subprocess.run(["epubcheck", "--quiet", str(out)], capture_output=True, text=True,
                           env=dict(os.environ, JAVA_TOOL_OPTIONS=java_opts))
    lines = [l for l in (check.stdout + check.stderr).splitlines() if "JAVA_TOOL_OPTIONS" not in l]
    return check.returncode == 0, lines


if __name__ == "__main__":
    main()
