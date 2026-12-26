#!/usr/bin/env python3
"""Local web app for the GoodLinks -> Kindle tools.

Usage:
  ./app.py          # the real library (or double-click "GoodLinks to Kindle.command")
  ./app.py --demo   # invented articles in a temporary folder: no token, no GoodLinks, nothing recorded

Reads the API token once at start (Touch ID), then serves web/ to this Mac only and opens it in the
browser. Only the owner runs it on the real library; AI assistants use --demo.

Security: the server holds the token, so nobody else may use it.
  - It listens on 127.0.0.1 only, on a random free port.
  - Every /api/ request needs the session key in a header. The page gets the key by handing in a one-time
    code, which arrives in the address after "#" (never sent to a server; the page removes it at once).
  - Requests naming another host (DNS rebinding) or coming from another site's page are refused.
  - The token is never part of a reply or a log line.
"""

from __future__ import annotations

import argparse
import base64
import fcntl
import hmac
import json
import os
import secrets
import select
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import zipfile
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional

from covers import COLORS_FILE
from demo import DemoAPI, fill_state
from export import (COVER_IN_EPUB, COVER_PROBLEMS, WORDS_PER_MINUTE, Article, Book, Selection, article_title, bundle_name, load_chosen,
                    load_recorded, make_chapters, make_cover, page_key, parse_iso, run_epubcheck, settle_book, settle_rebuild,
                    site_name, skip_duplicates, slugify, write_books, write_rebuild)
from goodlinks import DEFAULT_API, DEFAULT_TOKEN_REF, GoodLinksAPI, ToolError
from library import UNDO_DIR, is_read, mark_read, new_log_path, undo_last, undo_logs, write_json
from state import DATA_DIR, STATE_FILE, State

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
OUT = ROOT / "out"
SETTINGS_FILE = DATA_DIR / "settings.json"  # the page's own settings: {"theme": "light" or "dark"}
LOCK_FILE = ROOT / ".cache" / "app.lock"
CODE_LIFETIME = 300  # seconds a one-time code stays valid
MAX_BODY = 1_000_000  # bytes; requests are small
MAX_NOTE = 300  # characters shown of one note about an article (some hold whole images as addresses)
PAGES = {  # the only files served
    "/": ("index.html", "text/html"),
    "/style.css": ("style.css", "text/css"),
    "/logic.js": ("logic.js", "text/javascript"),
    "/app.js": ("app.js", "text/javascript"),
    "/fonts/Inter.woff2": ("fonts/Inter.woff2", "font/woff2"),
    "/fonts/SourceSerif4.woff2": ("fonts/SourceSerif4.woff2", "font/woff2"),
}
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                               "img-src 'self' data:; font-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Referrer-Policy": "same-origin",  # "no-referrer" can make browsers send "Origin: null"
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
}


class Refused(Exception):
    """A request the server won't serve."""

    def __init__(self, status: int, message: str, kind: str = "request"):
        super().__init__(message)
        self.status, self.kind = status, kind


class App:
    """What the page can ask for, independent of HTTP."""

    def __init__(self, api, state_file: Path, out: Path, undo_dir: Path, settings_file: Path, colors_file: Path,
                 demo: bool = False):
        self.api, self.state_file, self.out, self.undo_dir = api, state_file, out, undo_dir
        self.settings_file, self.colors_file, self.demo = settings_file, colors_file, demo
        self.key = secrets.token_urlsafe(32)
        self.stopped = threading.Event()
        self._codes: dict = {}  # one-time code -> when it expires
        self._codes_lock = threading.Lock()
        self.links: dict = {}  # id -> link, as last loaded
        self.job: Optional[Job] = None  # the running build, or a finished one whose result is still shown
        self._job_lock = threading.Lock()
        self.record_lock = threading.Lock()  # one change to state.json or GoodLinks at a time

    def new_code(self) -> str:
        code = secrets.token_urlsafe(24)
        with self._codes_lock:
            self._codes[code] = time.monotonic() + CODE_LIFETIME
        return code

    def redeem(self, code) -> Optional[str]:
        """The session key for a valid code, which then stops working."""
        with self._codes_lock:
            expires = self._codes.pop(code, None) if isinstance(code, str) else None
        return self.key if expires is not None and time.monotonic() < expires else None

    def is_key(self, key: str) -> bool:
        return hmac.compare_digest(key.encode("utf-8", "replace"), self.key.encode())

    def page(self) -> bytes:
        """index.html in the chosen theme, so that it never flashes in the other one while loading. The
        browser can't remember the choice: the app's address changes with every start."""
        try:
            dark = json.loads(self.settings_file.read_text()).get("theme") == "dark"
        except (OSError, ValueError, AttributeError):  # not set yet, or unreadable
            dark = False
        html = (WEB / "index.html").read_text()
        return (html.replace('data-theme="light"', 'data-theme="dark"', 1) if dark else html).encode()

    def set_theme(self, body: dict) -> dict:
        if body.get("theme") not in ("light", "dark"):
            raise Refused(400, "No such theme.")
        write_json(self.settings_file, {"theme": body["theme"]})
        return {}

    def library(self) -> dict:
        """Everything the page shows: articles, recorded EPUBs, and the changes made to GoodLinks."""
        exports = State(self.state_file).exports  # read afresh: the command line may have changed it
        exported: dict = {}  # article id -> titles of the EPUBs it is in
        for entry in exports.values():
            for link_id in entry["articles"]:
                exported.setdefault(link_id, []).append(entry["title"])
        links = self.api.links()
        self.links = {link["id"]: link for link in links}
        articles = [article_row(link, exported.get(link["id"], [])) for link in links]
        articles.sort(key=lambda a: a["addedAt"], reverse=True)  # newest saved first, like export.py
        epubs = [self.epub_row(name, entry) for name, entry in exports.items()]
        epubs.sort(key=lambda e: e["built"], reverse=True)
        history = [history_row(path, log) for path, log in undo_logs(self.undo_dir)]
        return {"demo": self.demo, "articles": articles, "epubs": epubs, "history": history}

    def epub_row(self, name: str, entry: dict) -> dict:
        file = self.out / name
        return {"name": name, "title": entry["title"], "built": entry.get("built") or "",
                "markedRead": entry.get("marked_read"), "articles": entry["articles"],
                "mb": round(file.stat().st_size / 1e6, 1) if file.is_file() else None}

    def recorded(self, body: dict) -> tuple[str, dict]:
        """(name, record) of the EPUB a request names."""
        name, exports = body.get("name"), State(self.state_file).exports
        if not isinstance(name, str) or name not in exports:
            raise Refused(404, "This EPUB is no longer recorded. Refresh to see the current list.")
        return name, exports[name]

    def mark_read_preview(self, body: dict) -> dict:
        """What marking an EPUB read would change, looked up in GoodLinks now. `except`: ids to leave unread."""
        name, entry = self.recorded(body)
        excepted = body.get("except")
        if not isinstance(excepted, list) or not all(isinstance(i, str) for i in excepted):
            raise Refused(400, "Expected a list of articles to leave out.")
        result: dict = {"name": name, "mark": [], "already": [], "unread": [], "gone": 0}
        for link_id in entry["articles"]:
            link = self.api.get_link(link_id)
            if link is None:
                result["gone"] += 1
            else:
                kind = "already" if is_read(link) else "unread" if link_id in excepted else "mark"
                result[kind].append({"id": link_id, "title": link.get("title") or link.get("url") or link_id})
        return result

    def mark_read(self, body: dict) -> dict:
        """Mark an EPUB's articles read, but only exactly those the user saw in the preview (`expect`)."""
        with self.record_lock:
            preview = self.mark_read_preview(body)
            if [a["id"] for a in preview["mark"]] != body.get("expect"):
                raise Refused(409, "GoodLinks has changed since this list was made, so nothing was changed. "
                                   "Close this and try again.")
            leave = {a["id"] for a in preview["unread"]}
            lines: list = []
            counts = mark_read(self.api, State(self.state_file), preview["name"], [], new_log_path(self.undo_dir),
                               confirm=lambda question: "y", out=lines.append, except_ids=leave)
        return {"marked": counts["sent"]}

    def undo(self, body: dict) -> dict:
        """Undo the newest change, if it's still the one the user saw."""
        if not isinstance(body.get("file"), str):
            raise Refused(400, "No change chosen.")
        with self.record_lock:
            undo_last(self.api, State(self.state_file), self.undo_dir, confirm=lambda question: "y",
                      out=lambda line: None, expect=body["file"])
        return {}

    def forget(self, body: dict) -> dict:
        with self.record_lock:
            name, _ = self.recorded(body)
            state = State(self.state_file)
            state.forget(name)
            state.save()
        return {}

    def start_rebuild(self, body: dict) -> dict:
        """Build a recorded EPUB again. `order`: its article ids in a new order; without it, the recorded one."""
        name, entry = self.recorded(body)
        order = entry["articles"] if body.get("order") is None else body["order"]
        if not isinstance(order, list) or not all(isinstance(i, str) for i in order):
            raise Refused(400, "Expected the articles in their new order.")
        if sorted(order) != sorted(entry["articles"]):
            raise Refused(409, "This EPUB's articles have changed since this page was loaded. Refresh and try again.")
        return self.start_job(RebuildJob(self, order, entry["title"], name))

    def preview(self, body: dict) -> dict:
        """The title a build of these articles would get."""
        return {"title": self.suggest_name(chosen_ids(body), body.get("tags"))[1]}

    def suggest_name(self, ids: list, tags) -> tuple[str, str]:
        """(file name stem, title): named after the tags in the filter if they cover every article, like a
        bundle from the command line; otherwise after the only article, or just the date."""
        today = datetime.now()
        links = [self.links[i] for i in ids if i in self.links]
        tag_sets = [set(link.get("tags") or []) for link in links]
        used = [t for t in tags if any(t in s for s in tag_sets)] if isinstance(tags, list) else []
        if used and all(s & set(used) for s in tag_sets):
            return bundle_name(Selection(tags=used), today)
        title = (links[0].get("title") or "").strip() if len(links) == 1 else ""
        title = title or f"GoodLinks · {today.strftime('%b %-d, %Y')}"
        return slugify(title), title

    def cover(self, body: dict) -> dict:
        """The cover a build of these articles would get."""
        return self.draw_cover(self.chosen_name(body)[1], chosen_ids(body))

    def epub_cover(self, body: dict) -> dict:
        """The cover inside a recorded EPUB; drawn anew if the file is gone or older than covers."""
        name, entry = self.recorded(body)
        try:
            with zipfile.ZipFile(self.out / name) as epub:
                return image_reply(epub.read(COVER_IN_EPUB))
        except (OSError, KeyError, zipfile.BadZipFile):
            built = parse_iso(entry.get("built") or "")
            return self.draw_cover(entry["title"], entry["articles"], built.astimezone() if built else None)

    def draw_cover(self, title: str, ids: list, day: Optional[datetime] = None) -> dict:
        links = [self.links[i] for i in ids if i in self.links]
        if not links:
            raise Refused(404, "These articles are no longer in GoodLinks. Refresh to see the current list.")
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "cover.jpg"
            try:
                make_cover(output, title, [Article(link, "") for link in skip_duplicates(links, [])], self.colors_file, day)
            except COVER_PROBLEMS as e:
                raise ToolError(f"The cover can't be drawn: {e}")
            return image_reply(output.read_bytes())

    def chosen_name(self, body: dict) -> tuple[str, str]:
        """(file name stem, title): the title typed on the page, or the suggested one."""
        stem, title = self.suggest_name(chosen_ids(body), body.get("tags"))
        wanted = body.get("title")
        if isinstance(wanted, str) and wanted.strip() and wanted.strip() != title:
            title = " ".join(wanted.split())[:200]
            stem = slugify(title)
        return stem, title

    def start_build(self, body: dict) -> dict:
        stem, title = self.chosen_name(body)
        return self.start_job(Job(self, chosen_ids(body), title, stem))

    def start_job(self, job: Job) -> dict:
        with self._job_lock:
            if self.is_building():
                raise Refused(409, "Another EPUB is being built. Wait for it to finish.")
            self.job = job
            job.start()
        return job.view()

    def is_building(self) -> bool:
        return self.job is not None and self.job.state == "running"

    def close_job(self) -> dict:
        """The result was seen: don't show it again."""
        with self._job_lock:
            if not self.is_building():
                self.job = None
        return {}

    def reveal(self, body: dict) -> dict:
        """Show an EPUB in Finder. Only names the app knows are accepted, never paths."""
        name = body.get("name")
        known = set(State(self.state_file).exports) | {b["name"] for b in (self.job.books if self.job else [])}
        if not isinstance(name, str) or name not in known or Path(name).name != name:
            raise Refused(404, "The app doesn't know this file.")
        if not (self.out / name).is_file():
            raise Refused(404, f"{name} is no longer in the {self.out.name} folder.")
        subprocess.run(["open", "-R", str(self.out / name)], stderr=subprocess.DEVNULL)
        return {}

    def quit(self) -> dict:
        if self.is_building():
            raise Refused(409, "An EPUB is being built. Quit when it's finished.")
        self.stopped.set()
        return {"stopped": True}


def image_reply(jpeg: bytes) -> dict:
    """As a data: address, since the page can't send the session key along with an ordinary image."""
    return {"image": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()}


def chosen_ids(body: dict) -> list:
    ids = body.get("ids")
    if not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids):
        raise Refused(400, "No articles chosen.")
    return list(dict.fromkeys(ids))


class Job(threading.Thread):
    """One build, with the same steps as export.py. The page asks for view() until it's finished."""

    kind = "build"

    def __init__(self, app: App, ids: list, title: str, stem: str):
        super().__init__(daemon=True)
        self.app, self.ids, self.title, self.stem = app, ids, title, stem
        self.state = "running"  # then "done" or "failed"
        self.stage, self.done, self.total, self.item = "Starting", 0, 0, ""
        self.error = ""
        self.books: list = []  # checked files: {name, title, articles (ids), images, mb, check, messages}
        self.left_out: list = []  # articles that couldn't be loaded, duplicates
        self.notes: list = []  # {title, lines}: what couldn't be carried over, per article

    def progress(self, stage: str, done: int, total: int, item: str = "") -> None:
        self.stage, self.done, self.total, self.item = stage, done, total, item

    def view(self) -> dict:
        return {name: getattr(self, name) for name in ("state", "kind", "ids", "title", "stage", "done", "total", "item", "error",
                                                       "books", "left_out", "notes")}

    def run(self) -> None:
        try:
            self.build()
            self.state = "done"
        except SystemExit as e:  # ToolError and the like: the message is meant for the user
            self.fail(str(e))
        except Exception:
            traceback.print_exc()
            self.fail(f'Something went wrong while working on "{self.item}". Untick that article to build the others. '
                      "The Terminal window has the details." if self.item else
                      f"Something went wrong ({self.stage.lower()}). The Terminal window has the details.")

    def fail(self, message: str) -> None:
        self.error = message
        self.state = "failed"

    def load(self) -> list:
        return load_chosen(self.app.api, self.ids, self.left_out, self.progress)

    def write(self, articles: list, chapters: list, chapter_images: list) -> list[Book]:
        return write_books(articles, chapters, chapter_images, self.title, self.stem, self.app.out,
                           set(State(self.app.state_file).exports), "en", self.app.colors_file)

    def settle(self, book: Book, ok: Optional[bool]) -> None:
        settle_book(book, ok, State(self.app.state_file))

    def build(self) -> None:
        articles = self.load()
        if not articles:
            raise ToolError("None of these articles could be loaded, so there is nothing to build.")
        chapters, chapter_images, notes = make_chapters(articles, "en", self.progress)
        self.notes = [{"title": article_title(a), "lines": [short(line) for line in lines]}
                      for a, lines in zip(articles, notes) if lines]
        self.progress("Writing the EPUB", 0, 0)
        books = self.write(articles, chapters, chapter_images)
        settled = 0
        try:
            for i, book in enumerate(books):
                self.progress("Checking with EPUBCheck", i, len(books))
                size = book.path.stat().st_size
                ok, messages = run_epubcheck(book.path)
                with self.app.record_lock:
                    self.settle(book, ok)
                settled += 1
                self.books.append({
                    "name": book.path.name, "title": book.title, "articles": [a.meta["id"] for a in book.articles],
                    "images": book.images, "coverError": short(book.cover_error), "mb": round(size / 1e6, 1), "messages": [short(m) for m in messages[:20]],
                    "check": {True: "passed", False: "failed", None: "not installed"}[ok]})
        except BaseException:
            for book in books[settled:]:  # not recorded: leave no file that looks finished
                book.path.unlink(missing_ok=True)
            raise


class RebuildJob(Job):
    """Builds a recorded EPUB again with exactly its articles, in the order of `ids`; `stem` is its file name."""

    kind = "rebuild"

    def load(self) -> list:
        return load_recorded(self.app.api, self.ids, self.left_out, self.progress)

    def write(self, articles: list, chapters: list, chapter_images: list) -> list[Book]:
        return [write_rebuild(self.stem, self.title, articles, chapters, chapter_images, self.app.out, "en",
                              self.app.colors_file)]

    def settle(self, book: Book, ok: Optional[bool]) -> None:
        state = State(self.app.state_file)
        if self.stem not in state.exports:
            raise ToolError(f"{self.stem} was forgotten during the rebuild, so the new file wasn't kept.")
        settle_rebuild(self.stem, book, ok, state)


def history_row(path: Path, log: dict) -> dict:
    """One change made to GoodLinks, from its undo log: what it did, and what undoing it would restore."""
    changes = []
    for change in log["changes"]:
        row = {"id": change["id"], "title": change.get("title") or change["id"], "read": "read" in change["sent"]}
        if "tags" in change["sent"]:
            row["tags"], row["tagsBefore"] = change["sent"]["tags"], change["before"]["tags"]
        changes.append(row)
    return {"file": path.name, "applied": log["applied"], "undone": log.get("undone"),
            "epub": log.get("marked_read_export"), "changes": changes}


def short(text: str) -> str:
    text = text.strip()
    return text if len(text) <= MAX_NOTE else text[:MAX_NOTE] + "…"


def article_row(link: dict, exported_in: list) -> dict:
    """The fields the page needs. `page` is equal for links to the same page (see skip_duplicates)."""
    url = link.get("url") or ""
    try:
        site, page = site_name(url), json.dumps(page_key(url)) if url else None
    except ValueError:  # an address Python can't parse
        site, page = "", None
    words = link.get("wordCount")
    return {
        "id": link["id"], "title": (link.get("title") or url or "Untitled").strip(), "url": url, "site": site,
        "page": page, "author": (link.get("author") or "").strip(), "summary": (link.get("summary") or "").strip(),
        "tags": link.get("tags") or [], "addedAt": link.get("addedAt") or "", "starred": bool(link.get("starred")),
        "read": bool(link.get("readAt")), "exported": bool(exported_in), "exportedIn": exported_in,
        "minutes": words / WORDS_PER_MINUTE if words else None,
    }


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, app: App, port: int = 0):
        self.app = app
        super().__init__(("127.0.0.1", port), Handler)
        self.host = f"127.0.0.1:{self.server_port}"
        self.origin = f"http://{self.host}"

    def page_url(self) -> str:
        return f"{self.origin}/#code={self.app.new_code()}"


class Handler(BaseHTTPRequestHandler):
    server: Server
    server_version, sys_version = "GoodLinksToKindle", ""
    timeout = 30  # seconds a silent connection may stay open

    def do_GET(self) -> None:
        self.handle_request({
            "/api/library": lambda app, body: app.library(),
            "/api/job": lambda app, body: {"job": app.job.view() if app.job else None},
        })

    def do_POST(self) -> None:
        self.handle_request({
            "/api/session": self.start_session,
            "/api/preview": lambda app, body: app.preview(body),
            "/api/cover": lambda app, body: app.cover(body),
            "/api/epub-cover": lambda app, body: app.epub_cover(body),
            "/api/build": lambda app, body: app.start_build(body),
            "/api/job/close": lambda app, body: app.close_job(),
            "/api/mark-read/preview": lambda app, body: app.mark_read_preview(body),
            "/api/mark-read": lambda app, body: app.mark_read(body),
            "/api/undo": lambda app, body: app.undo(body),
            "/api/forget": lambda app, body: app.forget(body),
            "/api/rebuild": lambda app, body: app.start_rebuild(body),
            "/api/reveal": lambda app, body: app.reveal(body),
            "/api/theme": lambda app, body: app.set_theme(body),
            "/api/quit": lambda app, body: app.quit(),
        })

    def handle_request(self, routes: dict) -> None:
        app = self.server.app
        try:
            self.check_source()
            if self.command == "GET" and self.path in PAGES:
                name, content_type = PAGES[self.path]
                self.reply(200, app.page() if self.path == "/" else (WEB / name).read_bytes(), content_type)
                return
            body = self.read_body() if self.command == "POST" else None  # an unread body could cut off the reply
            if self.path != "/api/session" and not app.is_key(self.headers.get("X-App-Key") or ""):
                raise Refused(403, "This tab isn't connected to the app.", "session")
            if self.path not in routes:
                raise Refused(404, "No such address.")
            self.reply_json(200, routes[self.path](app, body))
        except Refused as e:
            self.reply_json(e.status, {"error": str(e), "kind": e.kind})
        except ToolError as e:  # its message is meant for the user, e.g. "Is GoodLinks running?"
            self.reply_json(502, {"error": str(e), "kind": "goodlinks"})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True  # the tab was closed or reloaded meanwhile
        except Exception:
            traceback.print_exc()
            self.reply_json(500, {"error": "Something went wrong in the app. The Terminal window has the details.",
                                  "kind": "bug"})

    def check_source(self) -> None:
        """Only this app's own page may talk to the server, even before the key is checked."""
        if self.headers.get("Host") != self.server.host:
            raise Refused(403, "Wrong host.")
        origin = self.headers.get("Origin")
        if origin is None and self.command == "GET":
            return  # browsers leave it out of a page's own GET requests
        if origin != self.server.origin:
            raise Refused(403, "Wrong origin.")

    def read_body(self) -> dict:
        if (self.headers.get("Content-Type") or "").split(";")[0].strip() != "application/json":
            raise Refused(415, "Expected JSON.")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if not 0 <= length <= MAX_BODY:
            raise Refused(413, "Request too large.")
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise Refused(400, "Expected a JSON object.")
        return body

    def start_session(self, app: App, body: dict) -> dict:
        key = app.redeem(body.get("code"))
        if key is None:
            raise Refused(403, "This link was already used or has expired.", "session")
        return {"key": key}

    def reply_json(self, status: int, data: dict) -> None:
        self.reply(status, json.dumps(data, ensure_ascii=False).encode("utf-8", "replace"), "application/json")

    def reply(self, status: int, content: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type + ("" if content_type.startswith("font/") else "; charset=utf-8"))
        self.send_header("Content-Length", str(len(content)))
        for name, value in SECURITY_HEADERS.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, format: str, *args) -> None:
        pass  # keep the Terminal window readable


# ---------------------------------------------------------------------------
# Starting and stopping
# ---------------------------------------------------------------------------


def take_lock(path: Path = LOCK_FILE):
    """An open file that marks the app as running; macOS releases it when the app ends, however it ends."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = open(path, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        raise ToolError("The app is already running. Go to its Terminal window and press Enter to open its page.")
    return lock


def open_page(server: Server) -> None:
    url = server.page_url()
    if subprocess.run(["open", url], stderr=subprocess.DEVNULL).returncode != 0:
        print(f"Couldn't open the browser. Open this address yourself (it works once):\n  {url}")


def run(server: Server, browser: bool) -> None:
    """Serve until the page's Quit button or Ctrl-C. Enter opens the page again."""
    threading.Thread(target=server.serve_forever, daemon=True).start()
    if browser:
        open_page(server)
        print("The app is open in your browser. Keep this window open while you use it.\n"
              "  Enter: open the page again    Ctrl-C (or Quit on the page): stop")
    else:
        print(server.page_url(), flush=True)
    watch_keys = browser and sys.stdin.isatty()
    try:
        while not server.app.stopped.is_set():
            if not watch_keys:
                server.app.stopped.wait(0.5)
            elif select.select([sys.stdin], [], [], 0.5)[0]:
                if sys.stdin.readline():
                    open_page(server)
                else:
                    watch_keys = False  # end of input: nothing more to read
    except KeyboardInterrupt:
        print()
    server.shutdown()
    server.server_close()
    if server.app.is_building():
        print("Stopped during a build. If its EPUB isn't recorded yet, its articles stay available.")
    print("Stopped. You can close this window.")


def main() -> None:
    ap = argparse.ArgumentParser(description="Local web app for the GoodLinks -> Kindle tools.")
    ap.add_argument("--demo", action="store_true", help="invented articles; no token, nothing recorded")
    ap.add_argument("--no-browser", action="store_true", help="with --demo: print the address instead of opening it")
    ap.add_argument("--api", default=os.environ.get("GOODLINKS_API", DEFAULT_API))
    ap.add_argument("--token-ref", default=os.environ.get("GOODLINKS_TOKEN_REF", DEFAULT_TOKEN_REF))
    args = ap.parse_args()
    if args.no_browser and not args.demo:
        ap.error("--no-browser works only with --demo")

    if args.demo:
        with tempfile.TemporaryDirectory() as folder:
            api, state_file, undo_dir = DemoAPI(delay=0.1, bad_markup=False), Path(folder) / "state.json", Path(folder) / "undo"
            fill_state(State(state_file), api, undo_dir)
            app = App(api, state_file, Path(folder) / "out", undo_dir, Path(folder) / "settings.json",
                      Path(folder) / "tag-colors.json", demo=True)
            run(Server(app), browser=not args.no_browser)
        return
    lock = take_lock()  # held until the app ends
    print("Asking 1Password for the GoodLinks token...")
    app = App(GoodLinksAPI(args.api, args.token_ref), STATE_FILE, OUT, UNDO_DIR, SETTINGS_FILE, COLORS_FILE)
    run(Server(app), browser=True)
    lock.close()


if __name__ == "__main__":
    main()
