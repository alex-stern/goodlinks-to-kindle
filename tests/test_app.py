#!/usr/bin/env python3
"""Unit tests for the web app: app.py over real HTTP against demo.py's pretend GoodLinks, and web/logic.js
compared with export.py's rules (needs Node; skipped without it). No API, no token, nothing in data/.

Usage: python3 tests/test_app.py
"""

from __future__ import annotations

import base64
import html
import http.client
import json
import random
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app as webapp  # noqa: E402
from app import App, Server, article_row, take_lock  # noqa: E402
from demo import CLEANUP_LOG, EXPORT_NAME, DemoAPI, fill_state  # noqa: E402
from export import Selection, load_bundle, select_links  # noqa: E402
from goodlinks import GoodLinksAPI, ToolError  # noqa: E402
from state import State  # noqa: E402

TOKEN = "token-that-must-never-leave-the-server"


class ServerCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state_file = Path(folder.name) / "state.json"
        self.api = DemoAPI()
        self.api._token = TOKEN
        self.undo_dir = Path(folder.name) / "undo"
        fill_state(State(self.state_file), self.api, self.undo_dir)
        self.out = Path(folder.name) / "out"
        self.settings = Path(folder.name) / "settings.json"
        self.app = App(self.api, self.state_file, self.out, self.undo_dir, self.settings,
                       Path(folder.name) / "tag-colors.json")
        self.server = Server(self.app)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None, key=None, **headers):
        """(status, headers, body bytes); a well-formed request from the app's own page unless overridden."""
        send = {"Host": self.server.host}
        if method == "POST":
            send.update({"Origin": self.server.origin, "Content-Type": "application/json"})
        if key:
            send["X-App-Key"] = key
        send.update({name.replace("_", "-"): value for name, value in headers.items()})
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        self.addCleanup(connection.close)
        connection.putrequest(method, path, skip_host=True)
        data = b"" if body is None else body if isinstance(body, bytes) else json.dumps(body).encode()
        if method == "POST":
            send.setdefault("Content-Length", str(len(data)))
        for name, value in send.items():
            if value is not None:
                connection.putheader(name, value)
        connection.endheaders(data)
        response = connection.getresponse()
        return response.status, response.headers, response.read()

    def json(self, *args, **kwargs):
        status, _, body = self.request(*args, **kwargs)
        return status, json.loads(body)


class SecurityTests(ServerCase):
    def test_listens_on_this_mac_only(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

    def test_code_gives_the_key_once(self):
        code = self.app.new_code()
        self.assertEqual(self.json("POST", "/api/session", {"code": code}), (200, {"key": self.app.key}))
        status, reply = self.json("POST", "/api/session", {"code": code})
        self.assertEqual((status, reply["kind"]), (403, "session"))

    def test_wrong_or_expired_code(self):
        for code in ("", "nope", None, 5, ["x"], self.app.key):
            self.assertEqual(self.json("POST", "/api/session", {"code": code})[0], 403, code)
        code = self.app.new_code()
        late = time.monotonic() + webapp.CODE_LIFETIME + 1
        with mock.patch.object(webapp.time, "monotonic", return_value=late):
            self.assertIsNone(self.app.redeem(code))

    def test_everything_else_needs_the_key(self):
        for method, path in (("GET", "/api/library"), ("POST", "/api/quit"), ("GET", "/api/unknown")):
            for key in (None, "wrong", self.app.key + "x", self.app.key[:-1]):
                status, reply = self.json(method, path, key=key)
                self.assertEqual((status, reply["kind"]), (403, "session"), (method, path, key))
        self.assertFalse(self.app.stopped.is_set())
        self.assertEqual(self.request("GET", "/api/library", key=self.app.key)[0], 200)

    def test_wrong_host_is_refused_even_with_the_key(self):
        port = self.server.server_port
        for host in ("evil.example", f"evil.example:{port}", f"localhost:{port}", "127.0.0.1", None):
            for path in ("/", "/api/library"):
                self.assertEqual(self.request("GET", path, key=self.app.key, Host=host)[0], 403, (host, path))

    def test_wrong_origin_is_refused_even_with_the_key(self):
        for origin in ("https://evil.example", "null", "http://127.0.0.1:1", None):
            self.assertEqual(self.request("POST", "/api/quit", {}, key=self.app.key, Origin=origin)[0], 403, origin)
        self.assertEqual(self.request("GET", "/api/library", key=self.app.key, Origin="https://evil.example")[0], 403)
        self.assertFalse(self.app.stopped.is_set())

    def test_a_refused_origin_does_not_use_up_the_code(self):
        code = self.app.new_code()
        self.assertEqual(self.request("POST", "/api/session", {"code": code}, Origin="https://evil.example")[0], 403)
        self.assertEqual(self.request("POST", "/api/session", {"code": code})[0], 200)

    def test_bad_bodies(self):
        cases = [(b"{", {}, 400), (b"[]", {}, 400), (b"\xff", {}, 400), (b"{}", {"Content_Type": "text/plain"}, 415),
                 (b"", {"Content_Length": "-1"}, 413), (b"", {"Content_Length": "x"}, 413),
                 (b"", {"Content_Length": str(webapp.MAX_BODY + 1)}, 413)]
        for body, headers, status in cases:
            self.assertEqual(self.request("POST", "/api/session", body, **headers)[0], status, (body, headers))

    def test_only_the_page_files_are_served(self):
        for path in ("/", "/app.js", "/logic.js", "/style.css"):
            self.assertEqual(self.request("GET", path)[0], 200, path)
        for path in ("/app.py", "/../app.py", "/data/state.json", "//etc/passwd", "/index.html", "/%2e%2e/app.py"):
            self.assertEqual(self.request("GET", path)[0], 403, path)

    def test_no_reply_holds_the_token_or_lets_other_sites_in(self):
        replies = [self.request("GET", path, key=self.app.key) for path in [*webapp.PAGES, "/api/library", "/api/x"]]
        with mock.patch.object(self.api, "links", side_effect=RuntimeError(TOKEN)), \
                mock.patch.object(webapp.traceback, "print_exc"):
            replies.append(self.request("GET", "/api/library", key=self.app.key))
        self.assertEqual(replies[-1][0], 500)
        for _, headers, body in replies:
            self.assertNotIn(TOKEN.encode(), str(headers).encode() + body)
            self.assertIsNone(headers.get("Access-Control-Allow-Origin"))
            self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
            self.assertEqual(headers["Cache-Control"], "no-store")

    def test_page_needs_nothing_the_policy_blocks(self):
        page = (ROOT / "web" / "index.html").read_text()
        for inline in ("<style", "style=", "onclick=", "<script>", "http://", "https://"):
            self.assertNotIn(inline, page)
        self.assertNotIn("innerHTML", (ROOT / "web" / "app.js").read_text())


class LibraryTests(ServerCase):
    def library(self):
        status, reply = self.json("GET", "/api/library", key=self.app.key)
        self.assertEqual(status, 200, reply)
        return reply["articles"]

    def test_all_articles_newest_first(self):
        articles = self.library()
        self.assertEqual({a["id"] for a in articles}, set(self.api.store))
        added = [a["addedAt"] for a in articles]
        self.assertEqual(added, sorted(added, reverse=True))

    def test_exported_follows_the_record_as_it_is_now(self):
        self.assertEqual({a["id"] for a in self.library() if a["exported"]}, set(self.api.exported))
        state = State(self.state_file)
        state.exports.clear()  # e.g. `./library.py forget` while the app is running
        state.save()
        self.assertFalse(any(a["exported"] for a in self.library()))

    def test_row(self):
        row = article_row({"id": "1", "title": None, "url": "https://www.example.com/a/?utm_source=x", "tags": None,
                           "wordCount": 550, "readAt": "2026-12-01T00:00:00Z"}, [])
        self.assertEqual((row["title"], row["site"], row["tags"], row["minutes"], row["read"]),
                         ("https://www.example.com/a/?utm_source=x", "example.com", [], 2.0, True))
        same = article_row({"id": "2", "url": "https://example.com/a"}, ["Ideas"])
        self.assertEqual((row["exported"], same["exported"], same["exportedIn"]), (False, True, ["Ideas"]))
        self.assertEqual(row["page"], same["page"])
        self.assertIsNone(same["minutes"])

    def test_unusable_address_does_not_break_the_list(self):
        for url in ("http://[broken", "", None):
            row = article_row({"id": "1", "title": "T", "url": url}, [])
            self.assertEqual((row["title"], row["page"]), ("T", None))

    def test_goodlinks_problem_is_explained(self):
        with mock.patch.object(self.api, "links", side_effect=ToolError("Is GoodLinks running?")):
            self.assertEqual(self.json("GET", "/api/library", key=self.app.key),
                             (502, {"error": "Is GoodLinks running?", "kind": "goodlinks"}))

    def test_theme_is_light_until_changed_and_then_remembered(self):
        self.assertIn(b'data-theme="light"', self.request("GET", "/")[2])
        for bad in ("blue", None, ["dark"]):
            self.assertEqual(self.json("POST", "/api/theme", {"theme": bad}, key=self.app.key)[0], 400)
        self.assertFalse(self.settings.exists())
        self.assertEqual(self.json("POST", "/api/theme", {"theme": "dark"}, key=self.app.key)[0], 200)
        page = self.request("GET", "/")[2]
        self.assertIn(b'data-theme="dark"', page)
        self.assertNotIn(b'data-theme="light"', page)
        self.settings.write_text("[not json")
        self.assertIn(b'data-theme="light"', self.request("GET", "/")[2])

    def test_fonts(self):
        status, headers, body = self.request("GET", "/fonts/Inter.woff2")
        self.assertEqual((status, headers["Content-Type"], body[:4]), (200, "font/woff2", b"wOF2"))

    def test_quit(self):
        self.assertEqual(self.request("POST", "/api/quit", {}, key=self.app.key)[0], 200)
        self.assertTrue(self.app.stopped.is_set())


class BuildTests(ServerCase):
    def setUp(self):
        super().setUp()
        self.check = (True, [])  # what the pretend EPUBCheck answers
        patch = mock.patch.object(webapp, "run_epubcheck", side_effect=lambda path: self.check)
        patch.start()
        self.addCleanup(patch.stop)
        self.app.library()
        self.by_title = {link["title"]: i for i, link in self.api.store.items()}

    def build(self, ids, **body):
        """Start a build over HTTP and wait for its result."""
        status, reply = self.json("POST", "/api/build", {"ids": ids, **body}, key=self.app.key)
        self.assertEqual(status, 200, reply)
        self.app.job.join(timeout=60)
        return self.json("GET", "/api/job", key=self.app.key)[1]["job"]

    def test_hand_picked_articles_keep_their_order_and_are_recorded(self):
        job = self.build(["demo12", "demo01", "demo04"], title="  My   picks ")
        self.assertEqual((job["state"], job["error"], job["title"]), ("done", "", "My picks"))
        [book] = job["books"]
        self.assertEqual((book["name"], book["articles"], book["images"], book["check"]),
                         ("my-picks.epub", ["demo12", "demo01", "demo04"], 1, "passed"))
        entry = State(self.state_file).exports["my-picks.epub"]
        self.assertEqual((entry["title"], entry["articles"], entry["marked_read"]), ("My picks", book["articles"], None))
        with zipfile.ZipFile(self.out / "my-picks.epub") as z:
            for n, link_id in enumerate(book["articles"], 1):
                self.assertIn(html.escape(self.api.store[link_id]["title"], quote=False),
                              z.read(f"OEBPS/chapter{n:03}.xhtml").decode())
            self.assertEqual(z.read("OEBPS/cover.jpg")[:2], b"\xff\xd8")
        self.assertEqual((book["coverError"], set(json.loads(self.app.colors_file.read_text()))), ("", {"ai_tools", "ideas", "careers"}))
        exported = {a["id"] for a in self.json("GET", "/api/library", key=self.app.key)[1]["articles"] if a["exported"]}
        self.assertEqual(exported, {"demo01", "demo04", "demo12", *self.api.exported})

    def test_cover_preview_is_the_cover_the_build_gets(self):
        request = {"ids": ["demo01", "demo12", "demo14", "demo15"], "title": "My picks"}  # the last two are one article
        status, reply = self.json("POST", "/api/cover", request, key=self.app.key)
        self.assertEqual(status, 200)
        head, _, data = reply["image"].partition(",")
        self.assertEqual(head, "data:image/jpeg;base64")
        self.build(request["ids"], title="My picks")
        with zipfile.ZipFile(self.out / "my-picks.epub") as z:
            self.assertEqual(base64.b64decode(data), z.read("OEBPS/cover.jpg"))

    def test_cover_preview_problems(self):
        self.assertEqual(self.json("POST", "/api/cover", {"ids": []}, key=self.app.key)[0], 400)
        self.assertEqual(self.json("POST", "/api/cover", {"ids": ["gone"]}, key=self.app.key)[0], 404)
        self.assertEqual(self.json("POST", "/api/cover", {"ids": ["demo01"]})[0], 403)
        with mock.patch.object(webapp, "make_cover", side_effect=OSError("no fonts")):
            status, reply = self.json("POST", "/api/cover", {"ids": ["demo01"]}, key=self.app.key)
        self.assertEqual((status, reply["error"]), (502, "The cover can't be drawn: no fonts"))

    def test_title_and_file_name_follow_the_command_line(self):
        day = datetime.now()
        date, shown = day.strftime("%Y-%m-%d"), day.strftime("%b %-d, %Y")
        ai, product, ideas = "demo01", "demo03", "demo06"
        cases = [([ai], ["ai_tools"], f"ai-tools-{date}", f"AI tools · {shown}"),
                 ([ai, product], ["ai_tools", "product", "careers"], f"ai-tools-product-{date}",
                  f"AI tools + Product · {shown}"),
                 ([ai, ideas], ["ai_tools"], None, f"GoodLinks · {shown}"),  # the tag doesn't cover both
                 ([ai], [], "how-small-teams-review-machine-written-code", "How small teams review machine-written code"),
                 ([ai, product], None, None, f"GoodLinks · {shown}")]
        for ids, tags, stem, title in cases:
            got = self.app.suggest_name(ids, tags)
            self.assertEqual(got[1], title)
            if stem:
                self.assertEqual(got[0], stem)
            self.assertEqual(self.json("POST", "/api/preview", {"ids": ids, "tags": tags}, key=self.app.key)[1], {"title": title})
        for expected in (f"ai-tools-{date}.epub", f"ai-tools-{date}-2.epub"):  # never overwrites
            job = self.build([ai], tags=["ai_tools"], title=f"AI tools · {shown}")
            self.assertEqual(job["books"][0]["name"], expected)

    def test_read_and_exported_articles_can_be_built_again(self):
        again = self.api.exported[0]
        self.build([again, self.by_title["A short history of the progress bar"]], title="Again")
        state = State(self.state_file)
        self.assertIn(again, state.exports["again.epub"]["articles"])
        self.assertIn(again, state.exports["ai-tools-demo.epub"]["articles"])  # the earlier record stays
        state.forget("again.epub")
        self.assertIn(again, state.exported_ids())
        row = next(a for a in self.app.library()["articles"] if a["id"] == again)
        self.assertEqual(row["exportedIn"], ["AI tools · Demo", "Again"])

    def test_failed_check_records_nothing(self):
        self.check = (False, ["ERROR(RSC-005): something"])
        before = self.state_file.read_text()
        job = self.build(["demo01"], title="Bad")
        self.assertEqual([(b["name"], b["check"], b["messages"]) for b in job["books"]],
                         [("bad.failed.epub", "failed", ["ERROR(RSC-005): something"])])
        self.assertEqual(self.state_file.read_text(), before)
        self.assertEqual([p.name for p in self.out.iterdir()], ["bad.failed.epub"])

    def test_problems_are_reported_per_article(self):
        ids = [self.by_title[t] for t in ("The quiet return of the desktop app", "A photo page with no text to count")]
        job = self.build([*ids, "gone", "demo14", "demo15"], title="Mixed")
        self.assertEqual(len(job["books"][0]["articles"]), 2)
        self.assertEqual([n["title"] for n in job["notes"]], ["The quiet return of the desktop app"])
        self.assertIn("image unavailable", job["notes"][0]["lines"][0])
        self.assertTrue(all(len(line) <= webapp.MAX_NOTE + 1 for n in job["notes"] for line in n["lines"]))
        self.assertEqual(len(job["left_out"]), 3)  # no content, gone, second copy
        job = self.build(["gone"])
        self.assertEqual((job["state"], job["books"]), ("failed", []))

    def test_what_others_record_during_a_build_is_kept(self):
        def check(path):
            other = State(self.state_file)
            other.add_export("other.epub", "Other", ["z"])
            other.save()
            return True, []
        with mock.patch.object(webapp, "run_epubcheck", side_effect=check):
            self.build(["demo01"], title="Mine")
        self.assertLessEqual({"other.epub", "mine.epub", "ai-tools-demo.epub"}, set(State(self.state_file).exports))

    def test_big_bundles_are_split(self):
        with mock.patch("export.MAX_EPUB_MB", 0.012):
            job = self.build(["demo01", "demo02"], title="Big")
        self.assertEqual([(b["name"], b["title"], b["articles"]) for b in job["books"]],
                         [("big-part1.epub", "Big (1 of 2)", ["demo01"]), ("big-part2.epub", "Big (2 of 2)", ["demo02"])])

    def test_a_crash_names_the_article_and_leaves_no_file(self):
        self.api.contents["demo02"] = "<div>" * 3000 + "x"
        with mock.patch.object(webapp.traceback, "print_exc"):
            job = self.build(["demo01", "demo02"], title="Deep")
            self.assertEqual(job["state"], "failed")
            self.assertIn("A field guide to flaky tests", job["error"])
            with mock.patch.object(webapp, "run_epubcheck", side_effect=OSError("java")):
                self.assertEqual(self.build(["demo01"], title="Unchecked")["state"], "failed")
        self.assertEqual(list(self.out.iterdir()), [])
        self.assertEqual(set(State(self.state_file).exports), {"ai-tools-demo.epub"})

    def test_one_build_at_a_time_and_no_quitting_meanwhile(self):
        release = threading.Event()
        with mock.patch.object(webapp, "run_epubcheck", side_effect=lambda path: (release.wait(10), [])):
            self.assertEqual(self.json("POST", "/api/build", {"ids": ["demo01"]}, key=self.app.key)[0], 200)
            job = self.app.job
            self.assertEqual(self.json("POST", "/api/build", {"ids": ["demo02"]}, key=self.app.key)[0], 409)
            self.assertEqual(self.json("POST", "/api/quit", {}, key=self.app.key)[0], 409)
            self.json("POST", "/api/job/close", {}, key=self.app.key)
            self.assertIs(self.app.job, job)
            release.set()
            job.join(10)
        self.json("POST", "/api/job/close", {}, key=self.app.key)
        self.assertEqual(self.json("GET", "/api/job", key=self.app.key), (200, {"job": None}))

    def test_bad_requests(self):
        for ids in (None, [], "demo01", [1], [["demo01"]]):
            self.assertEqual(self.json("POST", "/api/build", {"ids": ids}, key=self.app.key)[0], 400, ids)
        self.assertIsNone(self.app.job)

    def test_finder_shows_only_known_files(self):
        self.build(["demo01"], title="Mine")
        (self.out / "stranger.epub").write_text("x")
        with mock.patch.object(webapp.subprocess, "run") as run:
            self.assertEqual(self.json("POST", "/api/reveal", {"name": "mine.epub"}, key=self.app.key)[0], 200)
            run.assert_called_once()
            self.assertEqual(run.call_args[0][0], ["open", "-R", str(self.out / "mine.epub")])
            for name in ("stranger.epub", "../state.json", "/etc/passwd", "", None, 3, ["mine.epub"], "ai-tools-demo.epub"):
                self.assertEqual(self.json("POST", "/api/reveal", {"name": name}, key=self.app.key)[0], 404, name)
            run.assert_called_once()


class EpubTests(ServerCase):
    """My EPUBs: mark read, undo, forget, rebuild."""

    def post(self, path, **body):
        return self.json("POST", path, body, key=self.app.key)

    def epub(self, name=EXPORT_NAME):
        epubs = self.json("GET", "/api/library", key=self.app.key)[1]["epubs"]
        return next((e for e in epubs if e["name"] == name), None)

    def history(self):
        return self.json("GET", "/api/library", key=self.app.key)[1]["history"]

    def read(self, link_id):
        return bool(self.api.store[link_id]["readAt"])

    def rebuild(self, name=EXPORT_NAME, check=(True, []), **body):
        with mock.patch.object(webapp, "run_epubcheck", return_value=check):
            status, reply = self.post("/api/rebuild", name=name, **body)
            self.assertEqual(status, 200, reply)
            self.app.job.join(60)
        return self.app.job.view()

    def test_list(self):
        epub = self.epub()
        self.assertEqual((epub["title"], epub["articles"], epub["markedRead"], epub["mb"]),
                         ("AI tools · Demo", self.api.exported, None, None))
        self.out.mkdir()
        (self.out / EXPORT_NAME).write_bytes(b"x" * 250_000)
        self.assertEqual(self.epub()["mb"], 0.2)

    def test_mark_read_changes_what_was_previewed_and_undo_reverses_it(self):
        first, second = self.api.exported
        status, preview = self.post("/api/mark-read/preview", **{"name": EXPORT_NAME, "except": [second]})
        self.assertEqual(([a["id"] for a in preview["mark"]], [a["id"] for a in preview["unread"]]), ([first], [second]))
        self.assertFalse(self.read(first))  # a preview changes nothing
        self.assertEqual(len(self.history()), 1)

        self.assertEqual(self.post("/api/mark-read", **{"name": EXPORT_NAME, "except": [second], "expect": [first]}),
                         (200, {"marked": 1}))
        self.assertEqual((self.read(first), self.read(second)), (True, False))
        self.assertTrue(self.epub()["markedRead"])
        newest = self.history()[0]
        self.assertEqual((newest["epub"], newest["undone"], len(newest["changes"])), (EXPORT_NAME, None, 1))

        self.assertEqual(self.post("/api/undo", file=newest["file"])[0], 200)
        self.assertFalse(self.read(first))
        self.assertIsNone(self.epub()["markedRead"])
        self.assertTrue(self.history()[0]["undone"])

    def test_mark_read_refuses_if_goodlinks_changed_since_the_preview(self):
        first, second = self.api.exported
        for expect in ([first], [second, first], [], None, "x"):
            status, reply = self.post("/api/mark-read", **{"name": EXPORT_NAME, "except": [], "expect": expect})
            self.assertEqual(status, 409, expect)
        self.assertFalse(self.read(first) or self.read(second))
        self.assertIsNone(self.epub()["markedRead"])
        self.assertEqual(len(self.history()), 1)

    def test_mark_read_when_all_are_read_or_gone(self):
        first, second = self.api.exported
        self.api.patch_link(first, {"read": True})
        del self.api.store[second]
        _, preview = self.post("/api/mark-read/preview", **{"name": EXPORT_NAME, "except": []})
        self.assertEqual((preview["mark"], len(preview["already"]), preview["gone"]), ([], 1, 1))
        self.assertEqual(self.post("/api/mark-read", **{"name": EXPORT_NAME, "except": [], "expect": []}),
                         (200, {"marked": 0}))
        self.assertTrue(self.epub()["markedRead"])

    def test_undo_only_the_newest_change(self):
        self.post("/api/mark-read", **{"name": EXPORT_NAME, "except": [], "expect": self.api.exported})
        status, reply = self.post("/api/undo", file=CLEANUP_LOG)  # what an out-of-date page would ask
        self.assertEqual((status, reply["kind"]), (502, "goodlinks"))
        self.assertIn("nothing was undone", reply["error"])
        self.assertEqual(self.api.store["demo06"]["tags"], ["ideas"])
        self.post("/api/undo", file=self.history()[0]["file"])
        self.assertEqual(self.post("/api/undo", file=CLEANUP_LOG)[0], 200)  # now it is the newest
        self.assertEqual(self.api.store["demo06"]["tags"], ["books", "travel"])
        self.assertFalse(self.read("demo28"))
        for file in (CLEANUP_LOG, "../state.json", ""):
            self.assertEqual(self.post("/api/undo", file=file)[0], 502, file)
        self.assertEqual(self.post("/api/undo")[0], 400)

    def test_history_says_what_undo_restores(self):
        [cleanup] = self.history()
        self.assertEqual([(c["read"], c.get("tags"), c.get("tagsBefore")) for c in cleanup["changes"]],
                         [(False, ["ideas"], ["books", "travel"]), (True, None, None)])
        self.assertIsNone(cleanup["epub"])

    def test_forget_releases_articles_and_leaves_file_and_goodlinks(self):
        self.out.mkdir()
        (self.out / EXPORT_NAME).write_text("x")
        before = json.dumps(self.api.store)
        self.assertEqual(self.post("/api/forget", name=EXPORT_NAME)[0], 200)
        self.assertIsNone(self.epub())
        self.assertFalse(any(a["exported"] for a in self.app.library()["articles"]))
        self.assertTrue((self.out / EXPORT_NAME).exists())
        self.assertEqual(json.dumps(self.api.store), before)

    def test_undo_still_works_after_forgetting(self):
        self.post("/api/mark-read", **{"name": EXPORT_NAME, "except": [], "expect": self.api.exported})
        self.post("/api/forget", name=EXPORT_NAME)
        self.assertEqual(self.post("/api/undo", file=self.history()[0]["file"])[0], 200)
        self.assertFalse(self.read(self.api.exported[0]))
        self.assertIsNone(self.epub())

    def test_rebuild_restores_a_deleted_file_and_keeps_marked_read(self):
        self.post("/api/mark-read", **{"name": EXPORT_NAME, "except": [], "expect": self.api.exported})
        job = self.rebuild()
        self.assertEqual((job["state"], job["kind"], job["books"][0]["name"]), ("done", "rebuild", EXPORT_NAME), job)
        self.assertEqual([p.name for p in self.out.iterdir()], [EXPORT_NAME])
        epub = self.epub()
        self.assertEqual((epub["articles"], bool(epub["markedRead"])), (self.api.exported, True))
        self.assertIsNotNone(epub["mb"])

    def test_failed_rebuild_keeps_the_old_file_and_record(self):
        self.out.mkdir()
        (self.out / EXPORT_NAME).write_text("old")
        before = self.state_file.read_text()
        job = self.rebuild(check=(False, ["ERROR"]))
        self.assertEqual(job["books"][0]["check"], "failed")
        self.assertEqual((self.out / EXPORT_NAME).read_text(), "old")
        self.assertEqual(self.state_file.read_text(), before)

    def test_rebuild_in_a_new_order(self):
        order = self.api.exported[::-1]
        before = self.state_file.read_text()
        self.assertEqual(self.rebuild(check=(False, ["ERROR"]), order=order)["books"][0]["check"], "failed")
        self.assertEqual(self.state_file.read_text(), before)
        job = self.rebuild(order=order)
        self.assertEqual((job["state"], job["books"][0]["articles"], self.epub()["articles"]), ("done", order, order))
        with zipfile.ZipFile(self.out / EXPORT_NAME) as z:
            for n, link_id in enumerate(order, 1):
                self.assertIn(html.escape(self.api.store[link_id]["title"], quote=False),
                              z.read(f"OEBPS/chapter{n:03}.xhtml").decode())
        self.assertEqual(self.rebuild(order=None)["books"][0]["articles"], order)  # keeps it from then on

    def test_rebuild_takes_only_a_new_order_of_the_same_articles(self):
        first, second = self.api.exported
        for order, status in (("x", 400), ([first, 2], 400), ([], 409), ([first], 409), ([first, first], 409),
                              ([first, second, "demo01"], 409)):
            self.assertEqual(self.post("/api/rebuild", name=EXPORT_NAME, order=order)[0], status, order)
        self.assertIsNone(self.app.job)

    def test_forgotten_during_a_rebuild(self):
        def check(path):
            self.app.forget({"name": EXPORT_NAME})
            return True, []
        with mock.patch.object(webapp, "run_epubcheck", side_effect=check):
            self.post("/api/rebuild", name=EXPORT_NAME)
            self.app.job.join(60)
        self.assertEqual(self.app.job.state, "failed")
        self.assertEqual(list(self.out.iterdir()), [])
        self.assertIsNone(self.epub())

    def cover(self, name=EXPORT_NAME):
        status, reply = self.post("/api/epub-cover", name=name)
        self.assertEqual(status, 200, reply)
        return base64.b64decode(reply["image"].partition(",")[2])

    def test_cover_from_the_file_or_drawn(self):
        self.app.library()
        drawn = self.cover()  # its file isn't there
        self.assertEqual(drawn[:2], b"\xff\xd8")
        self.out.mkdir()
        with zipfile.ZipFile(self.out / EXPORT_NAME, "w") as z:
            z.writestr("OEBPS/content.opf", "")
        self.assertEqual(self.cover(), drawn)  # a file from before there were covers
        with zipfile.ZipFile(self.out / EXPORT_NAME, "w") as z:
            z.writestr("OEBPS/cover.jpg", b"the one inside")
        self.assertEqual(self.cover(), b"the one inside")
        (self.out / EXPORT_NAME).write_text("not an EPUB")
        self.assertEqual(self.cover(), drawn)
        self.app.links.clear()
        self.assertEqual(self.post("/api/epub-cover", name=EXPORT_NAME)[0], 404)

    def test_unknown_epub(self):
        for path in ("/api/epub-cover", "/api/mark-read/preview", "/api/mark-read", "/api/forget", "/api/rebuild"):
            for name in ("nope.epub", "../state.json", None, [EXPORT_NAME]):
                self.assertEqual(self.post(path, **{"name": name, "except": [], "expect": []})[0], 404, (path, name))
        for excepted in (None, "x", [1]):
            self.assertEqual(self.post("/api/mark-read/preview", **{"name": EXPORT_NAME, "except": excepted})[0], 400)


class StartTests(unittest.TestCase):
    def test_the_demo_leaves_out_only_the_article_that_fails_the_check(self):
        everything, demo = DemoAPI().store, DemoAPI(bad_markup=False).store
        self.assertEqual([everything[i]["title"] for i in everything if i not in demo],
                         ["A page whose markup fails the EPUB check"])
        self.assertLessEqual(set(demo), set(everything))  # the other ids stay the same

    def test_second_copy_is_refused_until_the_first_ends(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "new" / "app.lock"
            first = take_lock(path)
            with self.assertRaises(ToolError) as caught:
                take_lock(path)
            self.assertIn("already running", str(caught.exception))
            first.close()
            take_lock(path).close()

    def test_missing_token_raises_an_error_the_command_line_prints(self):
        failed = subprocess.CompletedProcess([], 1, "", "not signed in")
        with mock.patch("goodlinks.subprocess.run", return_value=failed), self.assertRaises(SystemExit) as caught:
            GoodLinksAPI("http://localhost:1", "op://x")
        self.assertIsInstance(caught.exception, ToolError)
        self.assertIn("not signed in", str(caught.exception))
        self.assertNotIn("Files & Folders", str(caught.exception))

    def test_blocked_terminal_is_explained(self):
        failed = subprocess.CompletedProcess([], 1, "", "[ERROR] No accounts configured for use with 1Password CLI.")
        with mock.patch("goodlinks.subprocess.run", return_value=failed), self.assertRaises(ToolError) as caught:
            GoodLinksAPI("http://localhost:1", "op://x")
        self.assertIn("Files & Folders", str(caught.exception))


@unittest.skipUnless(shutil.which("node"), "Node isn't installed")
class LogicTests(unittest.TestCase):
    """web/logic.js must choose the same articles as the command line."""

    @classmethod
    def setUpClass(cls):
        rng = random.Random(7)
        now = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)
        cls.links = []
        for n in range(200):
            page = rng.randrange(170)  # some pages are saved twice
            cls.links.append({
                "id": f"a{n}", "title": f"Article {n}", "url": f"https://example.com/{page}?utm_source={n}",
                "tags": rng.sample(["ai", "ideas", "product"], rng.randrange(3)) or None,
                "addedAt": (now - timedelta(minutes=rng.randrange(60 * 24 * 90))).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "wordCount": rng.randrange(200, 6000), "starred": rng.random() < 0.3,
                "readAt": "2026-12-20T00:00:00Z" if rng.random() < 0.3 else None})
        cls.exported = {link["id"] for link in cls.links if rng.random() < 0.2}
        cls.now = now

    def node(self, script, data):
        code = f"const L = require({json.dumps(str(ROOT / 'web' / 'logic.js'))});\n" \
               "const D = JSON.parse(require('fs').readFileSync(0, 'utf8'));\n" \
               f"console.log(JSON.stringify((() => {{ {script} }})()));"
        result = subprocess.run(["node", "-e", code], input=json.dumps(data), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def rows(self):
        rows = [article_row(link, ["Earlier"] if link["id"] in self.exported else []) for link in self.links]
        return sorted(rows, key=lambda r: r["addedAt"], reverse=True)

    def filter(self, sel):
        ms = lambda when: when and when.timestamp() * 1000  # noqa: E731
        return {"search": "", "include": sel.tags + ([""] if sel.untagged else []), "exclude": sel.exclude_tags,
                "starred": sel.starred, "showRead": sel.include_read, "showExported": sel.include_exported,
                "since": ms(sel.since), "until": ms(sel.until)}

    SELECTIONS = [
        dict(all=True), dict(tags=["ai"]), dict(tags=["ai", "product"]), dict(untagged=True),
        dict(all=True, starred=True), dict(tags=["ai"], exclude_tags=["ideas"]),
        dict(all=True, include_read=True), dict(all=True, include_exported=True),
        dict(tags=["ideas"], include_read=True, include_exported=True), dict(all=True, since=30), dict(all=True, until=30),
        dict(all=True, since=60, until=10),
    ]

    def selections(self):
        for options in self.SELECTIONS:
            dates = {k: self.now - timedelta(days=v) for k, v in options.items() if k in ("since", "until")}
            yield Selection(**{**options, **dates})

    def test_filters_match_the_command_line(self):
        for sel in self.selections():
            expected = [link["id"] for link in select_links(self.links, sel, self.exported)[0]]
            got = self.node("return D.rows.filter((a) => L.matches(a, D.filter)).map((a) => a.id);",
                            {"rows": self.rows(), "filter": self.filter(sel)})
            self.assertEqual(got, expected, sel)
            self.assertTrue(expected)

    def test_tabs(self):
        got = self.node("""return Object.fromEntries(Object.entries(L.SCOPES).map(([name, scope]) =>
            [name, D.rows.filter((a) => L.matches(a, { ...D.base, ...scope })).map((a) => a.id)]));""",
                        {"rows": self.rows(), "base": self.filter(Selection(all=True))})
        rows = self.rows()
        self.assertEqual(got["todo"], [link["id"] for link in select_links(self.links, Selection(all=True), self.exported)[0]])
        self.assertEqual(got["exported"], [r["id"] for r in rows if r["exported"]])
        self.assertEqual(got["read"], [r["id"] for r in rows if r["read"]])
        self.assertEqual(got["all"], [r["id"] for r in rows])

    def test_fill_matches_budget(self):
        class API:
            links = staticmethod(lambda params: self.links)
            content_html = staticmethod(lambda link_id: "<p>x</p>")

        for sel in self.selections():
            for budget in (5, 60, 300):
                expected = [a.meta["id"] for a in load_bundle(API, sel, budget, self.exported, [])]
                got = self.node("return L.fill(D.rows.filter((a) => L.matches(a, D.filter)), [], D.budget).add;",
                                {"rows": self.rows(), "filter": self.filter(sel), "budget": budget})
                self.assertEqual(got, expected, (sel, budget))

    def test_fill_keeps_ticked_articles_and_explains_the_rest(self):
        def row(i, minutes, page=None):
            return {"id": i, "minutes": minutes, "page": page}
        shown = [row("a", 30), row("b", 50, "p"), row("c", 40), row("d", None), row("e", 10), row("f", 10, "p")]
        got = self.node("return L.fill(D.shown, D.ticked, 60);", {"shown": shown, "ticked": [shown[0]]})
        self.assertEqual(got, {"add": ["e"], "over": 2, "unknown": 1, "duplicates": 1})

    def test_the_epub_lists_articles_in_the_order_ticked(self):
        got = self.node("""
            const ticked = new Set(["c", "a", "gone", "b"]);
            ticked.delete("a");
            ticked.add("a"); // ticked again: goes to the end
            return L.inOrder(ticked, D).map((a) => a.id);""", [{"id": "a"}, {"id": "b"}, {"id": "c"}, {"id": "d"}])
        self.assertEqual(got, ["c", "b", "a"])

    def test_moving_an_article(self):
        got = self.node("""return [["b", -1], ["b", 1], ["a", -1], ["c", 1], ["gone", 1]]
            .map(([id, step]) => L.moved(new Set(D), id, step).join(""));""", ["a", "b", "c"])
        self.assertEqual(got, ["bac", "acb", "abc", "abc", "abc"])

    def test_search_counts_dates_and_times(self):
        rows = [{"id": "1", "title": "Big Ideas", "site": "example.com", "author": "", "tags": ["ideas"], "read": False,
                 "exported": False, "starred": False, "addedAt": ""},
                {"id": "2", "title": "Small", "site": "other.org", "author": "Ida Big", "tags": [], "read": True,
                 "exported": False, "starred": False, "addedAt": ""}]
        base = self.filter(Selection(all=True, include_read=True))
        got = self.node("""
            const find = (search) => D.rows.filter((a) => L.matches(a, { ...D.base, search })).map((a) => a.id).join("");
            return [find("big"), find("BIG example"), find("ida  big"), find("zebra"),
                    [...L.tagCounts(D.rows, { ...D.base, showRead: false, include: ["x"] })],
                    [L.localDay(""), L.localDay("2026-02-28", 1) === new Date(2026, 2, 1).getTime()],
                    [0.4, 59.6, 125].map(L.formatMinutes)];""", {"rows": rows, "base": base})
        self.assertEqual(got, ["12", "1", "2", "", [["ideas", 1], ["", 0]], [None, True],
                               ["0 min", "1 h 00 min", "2 h 05 min"]])


if __name__ == "__main__":
    unittest.main(verbosity=1)
