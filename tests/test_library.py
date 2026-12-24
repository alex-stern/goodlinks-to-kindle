#!/usr/bin/env python3
"""Unit tests for state.py and library.py (no API, no token).

Usage: python3 tests/test_library.py
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from library import (allowed_tags, apply_plan, build_dump, build_review, check_plan, excerpt, list_exports, never_together,  # noqa: E402
                     mark_read, snapshot, undo_last)
from state import State  # noqa: E402


def link(link_id, tags=None, added="2026-12-01T00:00:00Z", **extra):
    return {"id": link_id, "title": f"Title {link_id}", "summary": None, "url": f"https://x.test/{link_id}",
            "author": None, "tags": tags, "wordCount": 1000, "addedAt": added, "starred": False,
            "deeplink": "goodlinks://…", "modifiedAt": added, **extra}


class StateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "state.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_missing_file_is_empty(self):
        s = State(self.path)
        self.assertEqual((s.exports, s.reviewed), ({}, {}))
        self.assertFalse(self.path.exists())

    def test_round_trip(self):
        s = State(self.path)
        s.add_export("ai-2026-12-20.epub", "AI · Dec 20, 2026", ["a", "b"])
        s.add_export("all-2026-12-21.epub", "All · Dec 21, 2026", ["c"])
        s.mark_reviewed(["a", "z"])
        s.save()
        t = State(self.path)
        self.assertEqual(t.exported_ids(), {"a", "b", "c"})
        self.assertEqual(t.reviewed_ids(), {"a", "z"})
        self.assertIsNone(t.exports["ai-2026-12-20.epub"]["marked_read"])
        self.assertEqual(json.loads(self.path.read_text())["exports"]["all-2026-12-21.epub"]["articles"], ["c"])
        self.assertFalse(self.path.with_suffix(".tmp").exists())

    def backups(self):
        folder = self.path.parent / "backups"
        return sorted(folder.glob("state-*.json")) if folder.exists() else []

    def test_backup_only_when_content_changes(self):
        s = State(self.path)
        s.add_export("a.epub", "A", ["1"])
        s.save()
        self.assertEqual(self.backups(), [])  # first save: nothing to back up
        s.save()
        State(self.path).save()
        self.assertEqual(self.backups(), [])  # unchanged: no backup
        before = self.path.read_text()
        s.mark_reviewed(["1"])
        s.save()
        self.assertEqual(len(self.backups()), 1)
        self.assertEqual(self.backups()[0].read_text(), before)  # the backup is the previous version

    def test_backups_keep_the_newest(self):
        import state as statemod
        s = State(self.path)
        for i in range(statemod.BACKUPS_KEPT + 5):
            s.add_export(f"{i}.epub", "T", [str(i)])
            s.save()
        files = self.backups()
        self.assertEqual(len(files), statemod.BACKUPS_KEPT)
        self.assertIn('"23.epub"', State(self.path).path.read_text())
        self.assertIn('"22.epub"', files[-1].read_text())

    def test_forget_releases_articles(self):
        s = State(self.path)
        s.add_export("x.epub", "X", ["a"])
        self.assertEqual(s.forget("x.epub")["articles"], ["a"])
        self.assertEqual(s.exported_ids(), set())
        self.assertIsNone(s.forget("missing.epub"))


class DumpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = State(Path(self.tmp.name) / "state.json")
        self.links = [
            link("new", ["ai"], added="2026-12-10T00:00:00Z"),
            link("old", ["ai", "business"], added="2026-01-01T00:00:00Z"),
            link("bare", None, added="2026-06-01T00:00:00Z"),
            link("done", ["ai"], readAt="2026-12-02T00:00:00Z"),
            link("sent", ["culture"]),
            link("seen", ["business"]),
        ]
        self.unread = [l for l in self.links if l["id"] != "done"]
        self.state.add_export("e.epub", "E", ["sent"])
        self.state.mark_reviewed(["seen"])

    def tearDown(self):
        self.tmp.cleanup()

    def ids(self, dump):
        return [a["id"] for a in dump["articles"]]

    def test_defaults_skip_read_exported_reviewed_newest_first(self):
        d = build_dump(self.links, self.unread, self.state)
        self.assertEqual(self.ids(d), ["new", "bare", "old"])
        self.assertEqual(d["counts"], {"links": 6, "unread": 5, "to_review": 3, "skipped_exported": 1,
                                       "skipped_reviewed": 1, "included_read": False})

    def test_tag_counts_cover_whole_library(self):
        tags = {t["tag"]: (t["links"], t["unread"]) for t in build_dump(self.links, self.unread, self.state)["tags"]}
        self.assertEqual(tags, {"ai": (3, 2), "business": (2, 2), "culture": (1, 1), "(untagged)": (1, 1)})

    def test_overrides(self):
        d = build_dump(self.links, self.unread, self.state, include_read=True,
                       include_reviewed=True, include_exported=True)
        self.assertEqual(sorted(self.ids(d)), sorted(l["id"] for l in self.links))

    def test_article_fields_only(self):
        a = build_dump(self.links, self.unread, self.state)["articles"][0]
        self.assertEqual(set(a), {"id", "title", "summary", "url", "author", "tags", "wordCount",
                                  "addedAt", "starred", "read"})

    def test_read_flag(self):
        d = build_dump(self.links, self.unread, self.state, include_read=True)
        self.assertEqual({a["id"] for a in d["articles"] if a["read"]}, {"done"})


class FakeAPI:
    """In-memory stand-in for GoodLinksAPI's get_link/patch_link."""

    def __init__(self, links):
        self.links = {l["id"]: dict(l) for l in links}
        self.sent = []

    def get_link(self, link_id):
        return dict(self.links[link_id]) if link_id in self.links else None

    def patch_link(self, link_id, body):
        if link_id not in self.links:
            return None
        self.sent.append((link_id, body))
        link = self.links[link_id]
        if "tags" in body:
            link["tags"] = list(body["tags"])
        if "read" in body:
            link["readAt"] = "2026-12-21T00:00:00Z" if body["read"] else None
        return dict(link)


ALLOWED = {"ai_tools", "ai_news", "careers", "ideas"}


class ApplyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.state = State(self.dir / "state.json")
        self.api = FakeAPI([
            link("a", ["artificial_intelligence"]),
            link("b", ["careers"]),
            link("c", ["artificial_intelligence", "kindle-test"]),
            link("d", ["philosophy"], readAt="2026-01-01T00:00:00Z"),
            link("e", ["careers"]),
        ])
        self.plan = {"changes": [
            {"id": "a", "old_tags": ["artificial_intelligence"], "tags": ["ai_tools"], "archive": True},
            {"id": "b", "old_tags": ["careers"], "tags": ["careers"]},
            {"id": "c", "old_tags": ["artificial_intelligence", "kindle-test"], "tags": ["ai_news"]},
            {"id": "d", "old_tags": ["philosophy"], "tags": ["ideas"], "archive": True},
            {"id": "e", "old_tags": ["productivity"], "tags": ["ideas"]},
            {"id": "gone", "old_tags": [], "tags": ["ideas"]},
        ]}
        self.lines = []

    def tearDown(self):
        self.tmp.cleanup()

    def run_apply(self, **kw):
        kw.setdefault("confirm", lambda _: "y")
        return apply_plan(self.api, self.plan, self.state, self.dir / "undo" / "1.json", out=self.lines.append, **kw)

    def test_dry_run_sends_and_records_nothing(self):
        counts = self.run_apply(dry_run=True)
        self.assertEqual(self.api.sent, [])
        self.assertFalse((self.dir / "undo").exists())
        self.assertEqual(self.state.reviewed, {})
        self.assertEqual((counts["retag"], counts["archive"], counts["unchanged"]), (3, 1, 1))
        self.assertTrue(any(l.startswith("  PATCH /links/a ") for l in self.lines))

    def test_apply(self):
        counts = self.run_apply()
        sent = dict(self.api.sent)
        self.assertEqual(sent["a"], {"tags": ["ai_tools"], "read": True})
        self.assertNotIn("b", sent)  # already matches
        self.assertEqual(sent["c"], {"tags": ["ai_news", "kindle-test"]})  # protected tag kept
        self.assertEqual(sent["d"], {"tags": ["ideas"]})  # already read: not marked again
        self.assertNotIn("e", sent)  # tags changed since the dump: skipped
        self.assertEqual((counts["gone"], counts["changed_since_dump"], counts["sent"]), (1, 1, 3))
        self.assertEqual(State(self.dir / "state.json").reviewed_ids(), {"a", "b", "c", "d"})

    def test_force_overrides_changed_since_dump(self):
        self.run_apply(force=True)
        self.assertIn("e", dict(self.api.sent))

    def test_cancel_changes_nothing(self):
        counts = self.run_apply(confirm=lambda _: "n")
        self.assertEqual((self.api.sent, counts["cancelled"]), ([], 1))
        self.assertEqual(self.state.reviewed, {})

    def test_undo_restores_tags_read_and_review(self):
        self.run_apply()
        self.api.sent.clear()
        undo_last(self.api, self.state, self.dir / "undo", confirm=lambda _: "y", out=self.lines.append)
        self.assertEqual(self.api.links["a"]["tags"], ["artificial_intelligence"])
        self.assertIsNone(self.api.links["a"]["readAt"])
        self.assertEqual(self.api.links["c"]["tags"], ["artificial_intelligence", "kindle-test"])
        self.assertEqual(self.api.links["d"]["readAt"], "2026-01-01T00:00:00Z")  # read state never touched
        self.assertEqual(State(self.dir / "state.json").reviewed, {})
        self.assertIsNone(undo_last(self.api, self.state, self.dir / "undo", out=self.lines.append))  # once only

    def test_check_plan(self):
        bad = {"changes": [{"id": "a", "tags": []}, {"id": "a", "tags": ["nope"]}, {"tags": ["ideas"]},
                           {"id": "b", "tags": ["ideas", "careers", "ai_tools", "ai_news"]}]}
        problems = check_plan(bad, ALLOWED)
        self.assertEqual(len(problems), 5, problems)
        self.assertEqual(check_plan(self.plan, ALLOWED), [])

    def test_check_plan_more(self):
        allowed = ALLOWED | {"programming"}
        self.assertEqual(check_plan({}, allowed), ['the plan needs a "changes" list'])
        self.assertEqual(check_plan({"changes": "x"}, allowed), ['the plan needs a "changes" list'])
        problems = check_plan({"changes": [{"id": "a", "tags": ["ideas", "ideas"]}, {"id": "b", "tags": [1]},
                                           {"id": "c", "tags": ["ai_tools", "programming"]}, "junk"]}, allowed, [{"ai_tools", "programming"}])
        self.assertEqual(len(problems), 4, problems)
        self.assertIn("listed twice", problems[0])
        self.assertIn("ai_tools and programming together", problems[2])
        both = {"changes": [{"id": "c", "tags": ["ai_tools", "programming"]}]}
        self.assertEqual(check_plan(both, allowed), [])  # only a rule if tags.md says so
        self.assertEqual(check_plan(both, allowed, [{"ai_tools", "ideas"}]), [])

    def test_nothing_to_do_writes_no_undo_log(self):
        plan = {"changes": [{"id": "gone", "tags": ["ideas"]}]}
        apply_plan(self.api, plan, self.state, self.dir / "undo" / "2.json", out=self.lines.append, confirm=lambda _: "y")
        self.assertFalse((self.dir / "undo").exists())
        self.assertIn("Nothing to change.", self.lines)

    def test_undo_keeps_earlier_review_times(self):
        self.state.reviewed["a"] = "2026-01-01T00:00:00Z"  # reviewed in an earlier pass (--include-reviewed)
        self.run_apply()
        self.assertNotEqual(self.state.reviewed["a"], "2026-01-01T00:00:00Z")
        undo_last(self.api, self.state, self.dir / "undo", confirm=lambda _: "y", out=self.lines.append)
        s = State(self.dir / "state.json")
        self.assertEqual(s.reviewed, {"a": "2026-01-01T00:00:00Z"})
        self.assertTrue(any("cleanup plan (4 article(s) marked reviewed)" in l for l in self.lines))
        self.assertTrue(any("3 article(s) to restore: 2 tag change(s) only, 1 marked read" in l for l in self.lines))

    def test_allowed_tags_from_tags_md(self):
        md = self.dir / "tags.md"
        md.write_text("# x\n| `notatag` |\n## Tags\n\n| Tag | Covers |\n|---|---|\n| `ai_tools` | a |\n"
                      "| `ideas` | b |\n\n## Migration\n| `artificial_intelligence` | c |\n")
        self.assertEqual(allowed_tags(md), {"ai_tools", "ideas"})
        self.assertEqual(never_together(md), [])
        md.write_text("## Rules\n- Never together: `a`, `b`.\n- Never guess.\n- Never together: `c`, `d`, `e`\n")
        self.assertEqual(never_together(md), [{"a", "b"}, {"c", "d", "e"}])
        self.assertEqual(never_together(self.dir / "none.md"), [])

    def test_the_example_scheme_works(self):
        example = Path(__file__).resolve().parent.parent / "tags.example.md"
        self.assertGreater(len(allowed_tags(example)), 5)
        self.assertTrue(never_together(example))
        self.assertTrue(all(group <= allowed_tags(example) for group in never_together(example)))


class MarkReadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.state = State(self.dir / "state.json")
        self.state.add_export("ai-2026-12-20.epub", "AI", ["a", "b", "c"])
        self.state.mark_reviewed(["x"])
        self.state.save()
        self.api = FakeAPI([link("a", ["ai"]), link("b", ["ai"], readAt="2026-12-01T00:00:00Z"),
                            link("c", ["ai"], title="Skipped essay")])
        self.api.links["c"]["title"] = "Skipped essay"
        self.lines = []

    def tearDown(self):
        self.tmp.cleanup()

    def run_mark(self, **kw):
        kw.setdefault("confirm", lambda _: "y")
        return mark_read(self.api, self.state, kw.pop("epub", "out/ai-2026-12-20.epub"), kw.pop("excepts", []),
                         self.dir / "undo" / "m.json", out=self.lines.append, **kw)

    def test_marks_unread_articles_and_records_it(self):
        self.run_mark(excepts=["skipped", "nomatch"])
        self.assertEqual(self.api.sent, [("a", {"read": True})])  # b already read, c excepted
        self.assertTrue(any("nomatch" in l for l in self.lines))
        s = State(self.dir / "state.json")
        self.assertIsNotNone(s.exports["ai-2026-12-20.epub"]["marked_read"])
        self.assertEqual(s.reviewed_ids(), {"x"})  # mark-read doesn't touch reviews

    def test_dry_run_records_nothing(self):
        self.run_mark(dry_run=True)
        self.assertEqual(self.api.sent, [])
        self.assertIsNone(State(self.dir / "state.json").exports["ai-2026-12-20.epub"]["marked_read"])

    def test_undo_reverses_mark_read(self):
        self.run_mark()
        undo_last(self.api, self.state, self.dir / "undo", confirm=lambda _: "y", out=self.lines.append)
        self.assertIsNone(self.api.links["a"]["readAt"])
        self.assertEqual(self.api.links["b"]["readAt"], "2026-12-01T00:00:00Z")
        s = State(self.dir / "state.json")
        self.assertIsNone(s.exports["ai-2026-12-20.epub"]["marked_read"])
        self.assertEqual(s.reviewed_ids(), {"x"})

    def test_everything_excepted_marks_nothing(self):
        self.run_mark(excepts=["T", "Skipped"])
        self.assertEqual(self.api.sent, [])
        self.assertIsNone(State(self.dir / "state.json").exports["ai-2026-12-20.epub"]["marked_read"])
        self.assertFalse((self.dir / "undo").exists())

    def test_undo_prompt_names_the_epub(self):
        self.run_mark()
        undo_last(self.api, self.state, self.dir / "undo", confirm=lambda _: "n", out=self.lines.append)
        self.assertTrue(any("mark-read of ai-2026-12-20.epub" in l for l in self.lines))

    def test_list_exports(self):
        self.state.add_export("b-2026-12-21.epub", "B", ["x", "y"])
        self.state.exports["ai-2026-12-20.epub"]["built"] = "2026-12-20T10:00:00Z"
        self.state.exports["b-2026-12-21.epub"]["built"] = "2026-12-21T10:00:00Z"
        self.state.exports["ai-2026-12-20.epub"]["marked_read"] = "2026-12-22T09:00:00Z"
        lines = list_exports(self.state).splitlines()
        self.assertEqual(lines[0], "Recorded EPUBs (2):")
        self.assertIn("ai-2026-12-20.epub  built 2026-12-20    3 article(s)  marked read 2026-12-22", lines[1])
        self.assertIn("b-2026-12-21.epub   built 2026-12-21    2 article(s)  not marked read", lines[2])
        self.assertEqual(list_exports(State(self.dir / "none.json")), "No EPUBs recorded yet.")

    def test_unknown_epub_exits_with_names(self):
        with self.assertRaises(SystemExit) as e:
            self.run_mark(epub="nope.epub")
        self.assertIn("ai-2026-12-20.epub", str(e.exception))


class ReviewTests(unittest.TestCase):
    def test_review(self):
        plan = {"made_from": "T", "changes": [
            {"id": "a", "title": "Alpha", "old_tags": ["x"], "tags": ["ideas", "careers"]},
            {"id": "b", "title": "Beta", "old_tags": [], "tags": ["ideas"], "archive": True, "reason": "stale"},
            {"id": "c", "title": "Gamma", "old_tags": ["y"], "tags": ["careers"]}]}
        dump = {"articles": [{"id": "a", "read": False}, {"id": "b", "read": False}, {"id": "c", "read": True}]}
        md = build_review(plan, dump)
        self.assertIn("| `ideas` | 2 | 1 |", md)
        self.assertIn("| `careers` | 2 | 1 |", md)
        self.assertIn("- Beta — stale", md)
        self.assertIn("- Alpha + careers  _(unread; was: x)_", md)
        self.assertIn("- Gamma  _(read; was: y)_", md)
        self.assertNotIn("(first tag): 0", md)  # careers is also a first tag; no empty sections

    def test_review_skips_malformed_entries(self):
        md = build_review({"changes": ["junk", {"id": "b", "tags": [1]}, {"id": "c", "tags": ["ideas"]}]}, None)
        self.assertIn("| `ideas` | 1 | 0 |", md)

    def test_review_without_dump(self):
        plan = {"changes": [{"id": "a", "title": "Alpha", "old_tags": [], "tags": ["ideas", "careers"]}]}
        md = build_review(plan, None)
        self.assertIn("| `ideas` | 1 | 0 |", md)
        self.assertIn("_(?; was: untagged)_", md)
        self.assertNotIn("`careers` (first tag)", md)


class SnapshotTests(unittest.TestCase):
    def test_snapshot_layout_matches_samples(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        import export

        class API:
            content_calls = []

            def get_link(self, i):
                return {"id": i, "title": f"T{i}", "url": "https://e.test/" + i} if i != "gone" else None

            def content_html(self, i):
                self.content_calls.append(i)
                return f"<p>body {i}</p>"
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "snaps"
            lines, api = [], API()
            self.assertEqual(snapshot(api, ["a", "gone", "b", "a"], folder, out=lines.append), 2)
            arts = export.load_samples(folder)
            self.assertEqual([a.meta["id"] for a in arts], ["a", "b"])
            self.assertEqual(arts[1].html, "<p>body b</p>")
            self.assertTrue(any("not found: gone" in l for l in lines))
            self.assertNotIn("gone", api.content_calls)  # no content request for a missing link
            snapshot(api, ["b"], folder, out=lines.append)  # a new run lists only its own articles
            self.assertEqual([a.meta["id"] for a in export.load_samples(folder)], ["b"])
            empty = Path(tmp) / "empty"
            self.assertEqual(snapshot(api, ["gone"], empty, out=lines.append), 0)
            self.assertFalse(empty.exists())  # nothing saved: no files


class ExcerptTests(unittest.TestCase):
    def test_excerpt(self):
        self.assertEqual(excerpt("one  two\n\nthree four", 3), "one two three …")
        self.assertEqual(excerpt("one two", 3), "one two")


if __name__ == "__main__":
    unittest.main(verbosity=2)
