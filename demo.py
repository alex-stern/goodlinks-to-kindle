"""A pretend GoodLinks with invented articles, for `./app.py --demo` and the tests.

It answers the same calls as goodlinks.GoodLinksAPI, but holds everything in memory: no token, no
network, nothing of the owner's. Some articles are awkward on purpose (tags in the title, a
`javascript:` address, no word count, a duplicate, no content, a broken image, markup that fails
EPUBCheck), so the app can be checked against them. `--demo` leaves out the one that fails EPUBCheck: whoever
tries the app and ticks everything should get an EPUB.
"""

from __future__ import annotations

import base64
import json
import struct
import time
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from state import State

DAY = timedelta(days=1)

LONG_SUMMARY = ("Four teams describe what they still read line by line, what they stopped reading, and what went wrong "
                "in between. The short version: tests, small changes and one person who can say no matter more than the "
                "tool. The long version has numbers, two arguments and a checklist that fits on a card.")

# (title, site, tags, days since saved, words, extra fields)
ARTICLES = [
    ("How small teams review machine-written code", "buildnotes.example", ["ai_tools"], 0.2, 2600, {"summary": LONG_SUMMARY}),
    ("A field guide to flaky tests", "buildnotes.example", ["programming"], 1, 1900, {}),
    ("The case for boring release schedules", "shipweekly.example", ["product"], 2, 1450, {"starred": True}),
    ("What a context window is really for", "modelpapers.example", ["ai_tools"], 3, 3900, {"image": "good"}),
    ("Chips, power and the next data centers", "gridreport.example", ["ai_news", "economics"], 4, 5200, {}),
    ("Why airport books all look the same", "marginalia.example", ["ideas"], 5, 1100, {}),
    ("Interviewing for judgment, not trivia", "workcraft.example", ["careers"], 6, 1750, {}),
    ("Why <img> and <b> still trip people up", "marginalia.example", [], 6.5, 800, {}),
    ("The quiet return of the desktop app", "gridreport.example", ["software_business"], 8, 2100, {"image": "broken"}),
    ("Evaluating agents without fooling yourself", "modelpapers.example", ["ai_tools"], 9, 4400, {"starred": True}),
    ("Rent, wages and the price of moving", "ledgerline.example", ["economics"], 11, 3000, {}),
    ("An editor's notes on cutting a third of every draft, and then another third, and what tends to be left "
     "on the page when the easy sentences are gone, with examples from two novels, a cookbook and a tax guide", "marginalia.example", ["ideas", "careers"], 13, 2300, {}),
    ("How bridges tell engineers they are tired", "fieldlab.example", ["science"], 15, 2700, {}),
    ("Pricing pages that explain themselves", "shipweekly.example", ["product"], 18, 1300, {}),
    ("Pricing pages that explain themselves", "shipweekly.example", ["product"], 19, 1300, {"copy": True}),
    ("SQLite in places you would not expect", "buildnotes.example", ["programming"], 22, 2900, {}),
    ("A saved page with an unusual address", "", ["software_business"], 24, 600, {"url": "javascript:alert(1)"}),
    ("Three regions, three rules for the same model", "gridreport.example", ["ai_news"], 27, 2500, {}),
    ("Learning to disagree in writing", "workcraft.example", ["careers"], 33, 1600, {}),
    ("The museum that lends out its paintings", "marginalia.example", ["ideas"], 41, 2050, {}),
    ("Notes on a slow migration", "buildnotes.example", ["programming"], 48, 5600, {}),
    ("Who pays when software is free", "ledgerline.example", ["economics", "software_business"], 63, 3300, {}),
    ("A photo page with no text to count", "fieldlab.example", ["science"], 70, None, {}),
    ("What soil remembers", "fieldlab.example", ["science"], 96, 2400, {}),
    ("A page whose markup fails the EPUB check", "fieldlab.example", ["science"], 110, 700, {"bad_markup": True}),
    ("Retrieval is a product decision", "modelpapers.example", ["ai_tools", "product"], 12, 2800, {"exported": True}),
    ("Counting tokens by hand", "modelpapers.example", ["ai_tools"], 14, 1500, {"exported": True}),
    ("The meeting that could have been a diagram", "workcraft.example", ["careers"], 16, 900, {"read": True}),
    ("A short history of the progress bar", "marginalia.example", ["ideas"], 37, 1700, {"read": True}),
]

EXPORT_NAME = "ai-tools-demo.epub"
CLEANUP_LOG = "2026-12-01T090000Z.json"


class DemoAPI:
    def __init__(self, delay: float = 0, bad_markup: bool = True):
        now = datetime.now(timezone.utc)
        self.delay = delay  # seconds per article, so --demo shows progress like a real build
        self.store: dict = {}
        self.contents: dict = {}
        self.exported: list = []
        for n, (title, site, tags, age, words, extra) in enumerate(ARTICLES, 1):
            if extra.get("bad_markup") and not bad_markup:
                continue
            link_id = f"demo{n:02d}"
            slug = "-".join(title.lower().split()[:6])
            url = extra.get("url") or f"https://{site}/{slug}" + ("?utm_source=newsletter" if extra.get("copy") else "")
            self.store[link_id] = {
                "id": link_id, "title": title, "url": url, "author": None, "tags": list(tags) or None,
                "summary": extra.get("summary") or f"An invented article from {site or 'nowhere'}, used to try out the app.",
                "wordCount": words, "starred": bool(extra.get("starred")), "addedAt": iso(now - age * DAY),
                "readAt": iso(now - age * DAY / 2) if extra.get("read") else None,
            }
            self.contents[link_id] = content(title, words, extra) if words else None
            if extra.get("exported"):
                self.exported.append(link_id)

    def links(self, params: Optional[dict] = None) -> list[dict]:
        """Every link. The app asks for the whole library, so search params aren't imitated."""
        if params:
            raise NotImplementedError("DemoAPI has no search")
        return [dict(link) for link in self.store.values()]

    def get_link(self, link_id: str) -> Optional[dict]:
        time.sleep(self.delay)
        return dict(self.store[link_id]) if link_id in self.store else None

    def patch_link(self, link_id: str, changes: dict) -> Optional[dict]:
        time.sleep(self.delay)
        if link_id not in self.store:
            return None
        link = self.store[link_id]
        if "tags" in changes:
            link["tags"] = list(changes["tags"]) or None
        if "read" in changes:
            link["readAt"] = iso(datetime.now(timezone.utc)) if changes["read"] else None
        return dict(link)

    def content_html(self, link_id: str) -> Optional[str]:
        return self.contents.get(link_id)


def content(title: str, words: int, extra: dict) -> str:
    sentence = "This sentence is here only to give the invented article some length. "
    html = f"<p>{sentence * 4}</p><h2>A heading</h2>" + f"<p>{sentence * 6}</p>" * (words // 70)
    if extra.get("image") == "good":
        html += f'<figure><img src="{png(900, 500)}" alt="A plain square"><figcaption>A caption</figcaption></figure>'
    if extra.get("image") == "broken":
        html += '<p><img src="data:image/png;base64,bm90IGFuIGltYWdl" alt="A chart"></p>'
    if extra.get("bad_markup"):
        html += '<em><a href="https://fieldlab.example/"><p>A paragraph inside emphasis</p></a></em>'
    return html


def png(width: int, height: int) -> str:
    """A plain blue-grey image as a data: address."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = (b"\0" + b"\x7c\x93\xa6" * width) * height
    data = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
    return "data:image/png;base64," + base64.b64encode(data).decode()


def iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def fill_state(state: State, api: DemoAPI, undo_dir: Path) -> None:
    """A record with one earlier EPUB and one earlier library cleanup, so every screen has something to show."""
    state.add_export(EXPORT_NAME, "AI tools · Demo", api.exported)
    state.save()
    changes = [{"id": "demo06", "title": api.store["demo06"]["title"], "sent": {"tags": ["ideas"]},
                "before": {"tags": ["books", "travel"], "read": False}},
               {"id": "demo28", "title": api.store["demo28"]["title"], "sent": {"read": True},
                "before": {"tags": ["careers"], "read": False}}]
    undo_dir.mkdir(parents=True, exist_ok=True)
    (undo_dir / CLEANUP_LOG).write_text(json.dumps(
        {"applied": "2026-12-01T09:00:00Z", "undone": None, "reviewed": [], "reviewed_before": {}, "changes": changes}))
