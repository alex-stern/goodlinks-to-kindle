#!/usr/bin/env python3
"""Unit tests for goodlinks.py (no API, no token).

Usage: python3 tests/test_goodlinks.py
"""

from __future__ import annotations

import io
import json
import sys
import unittest
from pathlib import Path
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from goodlinks import GoodLinksAPI, api_error_message, url_variants  # noqa: E402


class UrlVariantTests(unittest.TestCase):
    def test_as_given_first_then_variants(self):
        v = url_variants("https://example.com/post?utm_source=x#top")
        self.assertEqual(v[0], "https://example.com/post?utm_source=x#top")
        for expected in ("https://www.example.com/post/", "http://example.com/post", "https://example.com/post"):
            self.assertIn(expected, v)

    def test_site_root_with_and_without_slash(self):
        self.assertEqual(url_variants("https://example.com")[:2], ["https://example.com", "https://example.com/"])
        self.assertIn("https://example.com", url_variants("https://example.com/"))

    def test_host_case(self):
        v = url_variants("https://WWW.Example.com/a")
        self.assertIn("https://example.com/a", v)
        self.assertFalse(any("www.www." in u for u in v))


class PagingTests(unittest.TestCase):
    def api(self, pages):
        a = GoodLinksAPI.__new__(GoodLinksAPI)
        a.calls = []

        def fake_get(path, params=None):
            a.calls.append(params["offset"])
            return json.dumps(pages[len(a.calls) - 1]).encode()
        a._get = fake_get
        return a

    def test_follows_pages(self):
        a = self.api([{"data": [{"id": 1}, {"id": 2}], "hasMore": True}, {"data": [{"id": 3}], "hasMore": False}])
        self.assertEqual([l["id"] for l in a.links()], [1, 2, 3])
        self.assertEqual(a.calls, [0, 2])

    def test_stops_on_empty_page(self):
        a = self.api([{"data": [{"id": 1}], "hasMore": True}, {"data": [], "hasMore": True}])
        self.assertEqual(len(a.links()), 1)


class ErrorMessageTests(unittest.TestCase):
    def err(self, body):
        return HTTPError("http://x", 403, "Forbidden", {}, io.BytesIO(body))

    def test_api_message_or_reason(self):
        self.assertEqual(api_error_message(self.err(b'{"error": "API is not enabled"}')), "API is not enabled")
        self.assertEqual(api_error_message(self.err(b"oops")), "Forbidden")


if __name__ == "__main__":
    unittest.main(verbosity=1)
