#!/usr/bin/env python3
"""Unit tests for export.py bundle selection, naming, budget and splitting (no API, no token).

Usage: python3 tests/test_export.py
"""

from __future__ import annotations

import argparse
import contextlib
import io
import re
import subprocess
import sys
import tempfile
import unittest
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import covers  # noqa: E402
import export  # noqa: E402
from export import (Article, Selection, api_params, bundle_name, clean_attr, load_bundle, parse_budget,  # noqa: E402
                    parse_since, parse_until, proxied_original, safe_url, select_links, skip_duplicates,
                    split_parts, tag_label, unique_path, urls_from_text)

UTC = timezone.utc


def link(link_id, tags=None, added="2026-12-01T00:00:00Z", words=1100, **extra):
    return {"id": link_id, "title": f"T{link_id}", "url": f"https://x.test/{link_id}", "tags": tags,
            "addedAt": added, "wordCount": words, "starred": False, **extra}


LINKS = [
    link("old-ai", ["ai_tools"], "2026-10-01T10:00:00Z"),
    link("new-ai", ["ai_tools"], "2026-12-15T10:00:00Z"),
    link("prod", ["product", "careers"], "2026-12-10T10:00:00Z", starred=True),
    link("read-ai", ["ai_tools"], "2026-12-12T10:00:00Z", readAt="2026-12-13T00:00:00Z"),
    link("bare", None, "2026-11-20T10:00:00Z"),
    link("news", ["ai_news", "software_business"], "2026-12-05T10:00:00Z"),
]


def ids(links):
    return [l["id"] for l in links]


class SelectTests(unittest.TestCase):
    def test_tag_or_newest_first_skips_read(self):
        chosen, _ = select_links(LINKS, Selection(tags=["ai_tools", "product"]), set())
        self.assertEqual(ids(chosen), ["new-ai", "prod", "old-ai"])

    def test_skips_exported_and_counts_it(self):
        chosen, skipped = select_links(LINKS, Selection(tags=["ai_tools"]), {"new-ai"})
        self.assertEqual((ids(chosen), skipped["exported"]), (["old-ai"], 1))
        chosen, _ = select_links(LINKS, Selection(tags=["ai_tools"], include_exported=True), {"new-ai"})
        self.assertEqual(ids(chosen), ["new-ai", "old-ai"])

    def test_include_read(self):
        chosen, _ = select_links(LINKS, Selection(tags=["ai_tools"], include_read=True), set())
        self.assertEqual(ids(chosen), ["new-ai", "read-ai", "old-ai"])

    def test_dates(self):
        sel = Selection(all=True, since=datetime(2026, 12, 1, tzinfo=UTC), until=datetime(2026, 12, 11, tzinfo=UTC))
        self.assertEqual(ids(select_links(LINKS, sel, set())[0]), ["prod", "news"])

    def test_untagged_starred_exclude(self):
        self.assertEqual(ids(select_links(LINKS, Selection(untagged=True), set())[0]), ["bare"])
        self.assertEqual(ids(select_links(LINKS, Selection(all=True, starred=True), set())[0]), ["prod"])
        chosen, skipped = select_links(LINKS, Selection(all=True, exclude_tags=["software_business"]), set())
        self.assertNotIn("news", ids(chosen))
        self.assertEqual(skipped["excluded_tag"], 1)

    def test_api_params(self):
        sel = Selection(tags=["a", "b"], starred=True, since=datetime(2026, 12, 1, tzinfo=UTC))
        self.assertEqual(api_params(sel), {"tag": ["a", "b"], "starred": "true", "read": "false",
                                           "addedAfter": "2026-12-01T00:00:00Z"})
        self.assertEqual(api_params(Selection(untagged=True, include_read=True)), {"tagged": "false"})


class ParseTests(unittest.TestCase):
    def test_since_relative_and_date(self):
        now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
        self.assertEqual(parse_since("30d", now), datetime(2026, 11, 20, 12, 0, tzinfo=UTC))
        self.assertEqual(parse_since("2w", now), datetime(2026, 12, 6, 12, 0, tzinfo=UTC))
        local = parse_since("2026-11-01")
        self.assertEqual((local.year, local.month, local.day, local.hour), (2026, 11, 1, 0))

    def test_until_is_inclusive(self):
        self.assertEqual(parse_until("2026-12-15") - parse_since("2026-12-15"), __import__("datetime").timedelta(days=1))

    def test_bad_values(self):
        for bad in ("yesterday", "2026-13-01"):
            with self.assertRaises(argparse.ArgumentTypeError):
                parse_since(bad)
        for bad in ("", "2 hours", "h", "0m", "0h"):
            with self.assertRaises(argparse.ArgumentTypeError):
                parse_budget(bad)

    def test_budget(self):
        self.assertEqual([parse_budget(v) for v in ("2h", "90m", "1h30m", "1.5h")], [120, 90, 90, 90])


class NamingTests(unittest.TestCase):
    day = datetime(2026, 12, 20)

    def test_names(self):
        self.assertEqual(bundle_name(Selection(tags=["ai_tools"]), self.day),
                         ("ai-tools-2026-12-20", "AI tools · Dec 20, 2026"))
        self.assertEqual(bundle_name(Selection(tags=["ai_tools", "product"]), self.day)[1],
                         "AI tools + Product · Dec 20, 2026")
        self.assertEqual(bundle_name(Selection(all=True, starred=True), self.day),
                         ("starred-all-2026-12-20", "All articles (starred) · Dec 20, 2026"))
        self.assertEqual(bundle_name(Selection(untagged=True), self.day)[0], "untagged-2026-12-20")
        self.assertEqual(tag_label("home_cooking"), "Home cooking")

    def test_unique_path_avoids_files_and_recorded_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "b.epub").write_text("x")
            self.assertEqual(unique_path(folder, "b", set()).name, "b-2.epub")
            self.assertEqual(unique_path(folder, "c", {"c.epub", "c-2.epub"}).name, "c-3.epub")


class SplitTests(unittest.TestCase):
    size = {"big": 50, "small": 5}.get

    def split(self, texts, images, limit):
        return split_parts(texts, [set(i) for i in images], limit, self.size)

    def test_split(self):
        self.assertEqual(self.split([40, 40, 40], [[], [], []], 100), [[0, 1], [2]])
        self.assertEqual(self.split([150, 10, 10], [[], [], []], 100), [[0], [1, 2]])
        self.assertEqual(self.split([10, 10], [[], []], 100), [[0, 1]])

    def test_shared_image_counts_once_per_part(self):
        # same part: "big" counted once (10+50 + 10 + 10 = 80)
        self.assertEqual(self.split([10, 10, 10], [["big"], ["big"], []], 100), [[0, 1, 2]])
        # part 1 = chapter 0 (40+50). Part 2 starts at chapter 1 (30); chapter 2 needs its own copy of
        # "big" there (30+50), which doesn't fit. Counting "big" once for the whole bundle would put
        # chapters 1 and 2 together at 110, over the limit.
        self.assertEqual(self.split([40, 30, 30], [["big"], [], ["big"]], 100), [[0], [1], [2]])


class CleanupTests(unittest.TestCase):
    def test_duplicates_keep_query_routed_pages(self):
        links = [link("1", url="https://news.ycombinator.com/item?id=111"),
                 link("2", url="https://news.ycombinator.com/item?id=222"),
                 link("3", url="https://news.ycombinator.com/item?id=111&utm_source=x"),
                 link("4", url="https://www.example.com/post/"), link("5", url="https://example.com/post"),
                 link("6", url=""), link("7", url=None)]
        report = []
        self.assertEqual(ids(skip_duplicates(links, report)), ["1", "2", "4", "6", "7"])
        self.assertEqual(len(report), 2)

    def test_urls_from_text_trims_punctuation(self):
        text = "See (https://a.test/x), https://b.test/y. And https://en.wikipedia.org/wiki/Foo_(bar)!\n[l](https://c.test/z)"
        self.assertEqual(urls_from_text(text), ["https://a.test/x", "https://b.test/y",
                                                "https://en.wikipedia.org/wiki/Foo_(bar)", "https://c.test/z"])

    def test_proxied_original_any_case(self):
        for enc in ("https%3A%2F%2F", "https%3a%2f%2f"):
            self.assertEqual(proxied_original(f"https://substackcdn.com/image/fetch/w_1/{enc}s3.test%2Fa.gif"),
                             "https://s3.test/a.gif")

    def test_clean_attr(self):
        cases = [("colspan", "", None), ("colspan", "0", None), ("colspan", " 2 ", "2"), ("rowspan", "0", "0"),
                 ("rowspan", "x", None), ("start", "-3", "-3"), ("start", "a", None), ("dir", "RTL", "rtl"),
                 ("dir", "left", None), ("scope", "Col", "col"), ("scope", "left", None), ("lang", "en_US", "en-US"),
                 ("lang", "", None), ("lang", "english language", None), ("href", "kept as is", "kept as is")]
        for name, value, expected in cases:
            self.assertEqual(clean_attr(name, value), expected, (name, value))

    def test_safe_url(self):
        self.assertEqual(safe_url("https://e.test/a b/x[1]?q=a b&r=%20#f"), "https://e.test/a%20b/x%5B1%5D?q=a%20b&r=%20#f")
        self.assertEqual(safe_url("https://e.test/caf%C3%A9?a=1&b=(2)"), "https://e.test/caf%C3%A9?a=1&b=(2)")
        self.assertEqual(safe_url("https://e.test/\x07x"), "https://e.test/x")
        self.assertEqual(safe_url("https://e.test/100%-done?a=%2F&b=%zz"), "https://e.test/100%25-done?a=%2F&b=%25zz")


class FootnoteTests(unittest.TestCase):
    def body(self, html):
        b = export.TreeBuilder("https://e.test/p")
        b.feed(html)
        b.close()
        export.tidy(b.root, "Title", "https://e.test/p")
        export.drop_dangling_anchors(b.root)
        return "".join(export.to_xhtml(c) for c in b.root.children)

    def test_relinks_stripped_footnotes(self):
        out = self.body('<p>x<a href="#fn1">1</a> y<a href="#fn1">1</a></p><div><a href="#ref1">1</a> note</div>')
        self.assertEqual(out, '<p>x<sup><a href="#fn1" id="ref1" epub:type="noteref">1</a></sup> '
                              'y<sup><a href="#fn1" epub:type="noteref">1</a></sup></p>'
                              '<div id="fn1"><a href="#ref1">1</a> note</div>')  # the note block is the target

    def test_existing_anchors_and_sup_untouched(self):
        html = '<p>x<sup><a href="#n1" id="r1">1</a></sup></p><div id="n1"><a href="#r1">1</a> note</div>'
        self.assertEqual(self.body(html), html)

    def test_notes_sharing_a_block_get_ids_on_their_links(self):
        out = self.body('<p>x<a href="#n1">1</a>y<a href="#n2">2</a></p>'
                        '<div><a href="#r1">1</a> one <a href="#r2">2</a> two</div>')
        self.assertIn('<div><a href="#r1" id="n1">1</a> one <a href="#r2" id="n2">2</a> two</div>', out)

    def test_note_target_is_never_a_wrapper_around_the_text(self):
        out = self.body('<div><p>body<a href="#fn1">1</a></p><a href="#ref1">1</a> note</div>')
        self.assertIn('<div><p>body<sup><a href="#fn1" id="ref1" epub:type="noteref">1</a></sup></p>'
                      '<a href="#ref1" id="fn1">1</a> note</div>', out)

    def test_overlapping_anchor_names_never_duplicate_ids(self):
        out = self.body('<p><a href="#x">1</a><a href="#y">2</a></p><div><a href="#y">1</a></div><div><a href="#z">2</a></div>')
        ids = re.findall(r' id="([^"]+)"', out)
        self.assertEqual(len(ids), len(set(ids)), out)

    def test_sup_inside_link_not_doubled(self):
        out = self.body('<p>x<a href="#n1"><sup>1</sup></a></p><div><a href="#r1">1</a> note</div>')
        self.assertIn('<a href="#n1" id="r1" epub:type="noteref"><sup>1</sup></a>', out)
        self.assertNotIn("<sup><a", out)

    def test_skips_pairs_that_would_be_invalid(self):
        cases = ['<p>x<a href="#n 1">1</a></p><div><a href="#r 1">1</a> note</div>',     # spaces: not ids
                 '<p>x<a href="#n1" id="mine">1</a></p><div><a href="#r1">1</a> note</div>',  # has an id
                 '<p>x<a href="#n1"><div>1</div></a></p><div><a href="#r1">1</a> note</div>']  # block in link
        for html in cases:
            self.assertNotIn("noteref", self.body(html), html)

    def test_words_and_years_are_not_footnotes(self):
        for label in ("API", "2025", "[1"):
            out = self.body(f'<p><a href="#a">{label}</a></p><div><a href="#b">{label}</a></div>')
            self.assertNotIn("noteref", out, label)

    def test_leaves_ambiguous_and_ordinary_links(self):
        out = self.body('<p><a href="#a">1</a><a href="#b">1</a><a href="#c">1</a> <a href="#x">Read more</a>'
                        ' <a href="#y">Read more</a></p>')
        self.assertEqual(out, "<p>111 Read more Read more</p>")  # no guessing: links to nowhere are dropped


class RebuildTests(unittest.TestCase):
    def test_recorded_name_accepts_paths_and_lists_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = export.State(Path(tmp) / "state.json")
            st.add_export("ideas-2026-12-20.epub", "Ideas", ["a"])
            self.assertEqual(export.recorded_name(st, "out/ideas-2026-12-20.epub"), "ideas-2026-12-20.epub")
            with self.assertRaises(SystemExit) as e:
                export.recorded_name(st, "nope.epub")
            self.assertIn("ideas-2026-12-20.epub", str(e.exception))

    def finish(self, check_result, tmp):
        import types
        out = Path(tmp) / "out"
        out.mkdir()
        st = export.State(Path(tmp) / "state.json")
        st.add_export("b-2026-12-20.epub", "B · Dec 20, 2026", ["x", "y"])
        st.exports["b-2026-12-20.epub"].update(built="2026-12-20T10:00:00Z", marked_read="2026-12-21T09:00:00Z")
        st.save()
        (out / "b-2026-12-20.epub").write_text("old file")
        arts = [Article({"id": "x", "title": "X"}, "<p>x</p>")]
        chapters = [export.Chapter("X", "chapter001.xhtml", export.xhtml_page("X", "<p>x</p>", "en"))]
        real = export.epubcheck
        export.epubcheck = lambda path, prefix="": check_result(path) if callable(check_result) else check_result
        try:
            with contextlib.redirect_stdout(io.StringIO()):  # keep the test output quiet
                export.finish_rebuild("b-2026-12-20.epub", "B · Dec 20, 2026", arts, chapters, [set()], st,
                                      types.SimpleNamespace(output=out, lang="en"), [])
        finally:
            export.epubcheck = real
        return out, export.State(Path(tmp) / "state.json").exports["b-2026-12-20.epub"]

    def test_passing_rebuild_replaces_file_and_keeps_marked_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, entry = self.finish(True, tmp)
            self.assertNotEqual((out / "b-2026-12-20.epub").read_bytes(), b"old file")
            self.assertEqual(sorted(p.name for p in out.iterdir()), ["b-2026-12-20.epub"])
            self.assertEqual((entry["articles"], entry["marked_read"]), (["x"], "2026-12-21T09:00:00Z"))
            self.assertNotEqual(entry["built"], "2026-12-20T10:00:00Z")

    def test_failing_rebuild_leaves_old_file_and_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, entry = self.finish(False, tmp)
            self.assertEqual((out / "b-2026-12-20.epub").read_text(), "old file")
            self.assertEqual(sorted(p.name for p in out.iterdir()), ["b-2026-12-20.epub", "b-2026-12-20.failed.epub"])
            self.assertEqual((entry["articles"], entry["built"]), (["x", "y"], "2026-12-20T10:00:00Z"))

    def test_interrupted_check_leaves_no_temp_file(self):
        def interrupt(path):
            raise KeyboardInterrupt
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(KeyboardInterrupt):
                self.finish(interrupt, tmp)
            self.assertEqual(sorted(p.name for p in (Path(tmp) / "out").iterdir()), ["b-2026-12-20.epub"])

    def test_load_recorded_keeps_order_and_reports_gaps(self):
        class API:
            def get_link(self, i):
                return None if i == "gone" else {"id": i, "title": f"T{i}"}

            def content_html(self, i):
                return None if i == "empty" else f"<p>{i}</p>"
        report = []
        arts = export.load_recorded(API(), ["b", "gone", "a", "empty"], report)
        self.assertEqual([a.meta["id"] for a in arts], ["b", "a"])
        self.assertEqual(len(report), 2)


class CoverTests(unittest.TestCase):
    ARTICLES = [Article({"id": "x", "title": "X", "tags": ["ideas", "kindle-test"], "wordCount": 550}, "<p>x</p>"),
                Article({"id": "y", "title": "Y", "tags": ["ai", "ideas"], "wordCount": 1100}, "<p>y</p>")]

    def build(self, tmp, title="Two · Dec 20, 2026", colors=None):
        chapters = [export.Chapter(a.meta["title"], f"c{i}.xhtml", export.xhtml_page("T", "<p>x</p>", "en"))
                    for i, a in enumerate(self.ARTICLES)]
        [book] = export.write_books(self.ARTICLES, chapters, [set(), set()], title, "two", Path(tmp), set(), "en", colors)
        with zipfile.ZipFile(book.path) as z:
            return book, z.read("OEBPS/content.opf").decode(), z.read("OEBPS/cover.jpg") if "OEBPS/cover.jpg" in z.namelist() else None

    def test_cover_is_in_the_epub_and_the_same_every_time(self):
        with tempfile.TemporaryDirectory() as one, tempfile.TemporaryDirectory() as two:
            book, opf, cover = self.build(one)
            self.assertEqual(book.cover_error, "")
            self.assertIn('properties="cover-image"', opf)
            self.assertIn('<meta name="cover" content="cover"/>', opf)
            self.assertEqual(self.build(two)[2], cover)
            self.assertEqual(sorted(p.name for p in Path(one).iterdir()), ["two.epub"])

    def test_without_a_cover_the_book_is_still_built(self):
        for problem in (OSError("no fonts"), export.ToolError("no compiler"), subprocess.TimeoutExpired("cover", 60)):
            with tempfile.TemporaryDirectory() as tmp, mock.patch.object(export, "draw_cover", side_effect=problem):
                book, opf, cover = self.build(tmp)
                self.assertTrue(book.cover_error)
                self.assertIn("No cover", export.cover_note(book))
                self.assertIsNone(cover)
                self.assertNotIn("cover", opf)

    def test_awkward_titles_and_no_tags(self):
        binary = export.swift_binary(export.COVER_SRC)
        with tempfile.TemporaryDirectory() as tmp:
            for i, title in enumerate(["", "W" * 200, "A title that needs far more than two lines " * 5, "日本語のタイトル", 'Quote " \\ <b>']):
                out = Path(tmp) / f"{i}.jpg"
                covers.draw_cover(binary, out, title, [([], 1.0)], "s", "1 min", str, None)
                self.assertGreater(out.stat().st_size, 10_000)
            with self.assertRaises(OSError):
                covers.draw_cover(binary, Path(tmp) / "no" / "folder.jpg", "T", [(["a"], 1.0)], "s", "1 min", str, None)

    def test_tags_with_most_reading_first_without_workflow_tags(self):
        self.assertEqual(covers.tags_by_reading_time([(["b", "kindle-test"], 5), (["a"], 5), (["c", "b"], 3)]), ["b", "a", "c"])

    def test_title_and_date(self):
        now = datetime(2027, 1, 2)
        self.assertEqual(covers.title_and_date("AI · B · Dec 20, 2026", now), ("AI · B", "Dec 20, 2026"))
        self.assertEqual(covers.title_and_date("AI · Dec 20, 2026 (1 of 2)", now), ("AI (1 of 2)", "Dec 20, 2026"))
        self.assertEqual(covers.title_and_date("My picks", now), ("My picks", "Jan 2, 2027"))

    def test_tags_keep_their_colors(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "colors.json"
            first = covers.tag_colors(["a", "b"], file)
            self.assertEqual(len(set(first.values())), 2)
            again = covers.tag_colors(["c", "b", "a"], file)
            self.assertEqual({t: again[t] for t in "ab"}, first)
            self.assertNotIn(again["c"], first.values())
            many = covers.tag_colors([str(i) for i in range(40)], file)
            self.assertTrue(all(c in covers.PALETTE for c in many.values()))
            file.write_text('{"a": "#123456", "b": "blue"}')  # edited by hand, once wrongly
            self.assertEqual(covers.tag_colors(["a"], file), {"a": "#123456"})
            self.assertIn(covers.tag_colors(["b"], file)["b"], covers.PALETTE)
            file.write_text('{"a": "#123456",')  # a slip: used without colours, but not overwritten
            self.assertIn(covers.tag_colors(["a"], file)["a"], covers.PALETTE)
            self.assertEqual(file.read_text(), '{"a": "#123456",')


class WriteTests(unittest.TestCase):
    def test_failed_write_leaves_no_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "b.epub"
            chapter = export.Chapter("T", "chapter001.xhtml", export.xhtml_page("T", "<p>x</p>", "en"))
            with self.assertRaises(OSError):
                export.write_epub(out, "T", [chapter], [Path(tmp) / "missing.png"], [], "en")
            self.assertEqual(list(Path(tmp).iterdir()), [])


class FakeAPI:
    def __init__(self, links, contents):
        self._links, self.contents, self.content_calls = links, contents, []

    def links(self, params):
        return list(self._links)

    def content_html(self, link_id):
        self.content_calls.append(link_id)
        return self.contents.get(link_id)


class BudgetTests(unittest.TestCase):
    def test_budget_fills_newest_first_and_counts_unknown_lengths(self):
        links = [link("a", ["t"], "2026-12-05T00:00:00Z", words=275 * 50),   # 50 min
                 link("b", ["t"], "2026-12-04T00:00:00Z", words=275 * 60),   # 60 min: doesn't fit after a
                 link("c", ["t"], "2026-12-03T00:00:00Z", words=0),          # unknown: 30 min from content
                 link("d", ["t"], "2026-12-02T00:00:00Z", words=275 * 5)]    # 5 min
        api = FakeAPI(links, {"a": "<p>a</p>", "b": "<p>b</p>", "c": "<p>" + "w " * (275 * 30) + "</p>", "d": "<p>d</p>"})
        report = []
        arts = load_bundle(api, Selection(tags=["t"]), 90, set(), report)
        self.assertEqual([a.meta["id"] for a in arts], ["a", "c", "d"])
        self.assertNotIn("b", api.content_calls)  # not fetched: over budget
        self.assertTrue(any("Left 1 for a later bundle" in r for r in report))

    def test_missing_content_fetched_once(self):
        api = FakeAPI([link("a", ["t"], words=0)], {})
        report = []
        self.assertEqual(load_bundle(api, Selection(tags=["t"]), 60, set(), report), [])
        self.assertEqual(api.content_calls, ["a"])
        self.assertTrue(any("No article content" in r for r in report))

    def test_no_budget_takes_all(self):
        api = FakeAPI([link("a", ["t"]), link("b", ["t"], "2026-12-02T00:00:00Z")], {"a": "x", "b": "y"})
        self.assertEqual([a.meta["id"] for a in load_bundle(api, Selection(tags=["t"]), None, set(), [])], ["b", "a"])

    def test_reading_minutes_falls_back_to_content(self):
        self.assertEqual(export.reading_minutes(Article({"wordCount": 550}, "")), 2)
        self.assertEqual(export.reading_minutes(Article({}, "<p>" + "w " * 275 + "</p>")), 1)


if __name__ == "__main__":
    unittest.main(verbosity=1)
