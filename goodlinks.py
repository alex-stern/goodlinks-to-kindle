"""GoodLinks local API client, shared by export.py, library.py and app.py.

The API token is read from 1Password at runtime and never printed, written to disk, or put in argv.
API reference: https://goodlinks.app/api/
"""

from __future__ import annotations

import json
import re
import subprocess
from typing import Optional
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen


class ToolError(SystemExit):
    """A problem to show the user as it is. Uncaught, it prints its message and exits with status 1 (what
    the command line wants); the web app catches it and shows the message on the page."""


DEFAULT_API = "http://localhost:9428/api/v1"
DEFAULT_TOKEN_REF = "op://Dev/GoodLinks API/credential"
BLOCKED_HINT = """

If 1Password's command line works in another terminal app, macOS is probably blocking this one. Either use
the other one, or allow this one: System Settings > Privacy & Security > Files & Folders > this terminal app >
turn on "Data shared by 1Password...", then quit and reopen it."""


class GoodLinksAPI:
    def __init__(self, base: str, token_ref: str):
        self.base = base.rstrip("/")
        try:
            result = subprocess.run(["op", "read", token_ref], capture_output=True, text=True)
        except FileNotFoundError:
            raise ToolError("1Password CLI (op) not found. Install it with: brew install 1password-cli\n"
                            "then turn on 1Password > Settings > Developer > Integrate with 1Password CLI.")
        if result.returncode != 0:
            hint = BLOCKED_HINT if "no accounts configured" in result.stderr.lower() else ""
            raise ToolError(f"Could not read the API token from 1Password ({token_ref}):\n{result.stderr.strip()}{hint}")
        self._token = result.stdout.strip()

    def _get(self, path: str, params: Optional[dict] = None) -> bytes:
        return self._request("GET", path, params)

    def _request(self, method: str, path: str, params: Optional[dict] = None, body: Optional[dict] = None) -> bytes:
        url = self.base + path + ("?" + urlencode(params, doseq=True) if params else "")
        headers = {"Authorization": f"Bearer {self._token}"}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = Request(url, data=data, headers=headers, method=method)
        try:
            with urlopen(req, timeout=120) as resp:
                return resp.read()
        except HTTPError as e:
            if e.code == 404:  # callers handle "not found"
                raise
            raise ToolError(f"GoodLinks API: {api_error_message(e)} (HTTP {e.code})" + {
                401: "\nThe token in 1Password doesn't match GoodLinks > Settings > API."}.get(e.code, ""))
        except URLError as e:
            raise ToolError(f"Could not reach GoodLinks at {self.base} ({e.reason}). Is GoodLinks running?")

    def links(self, params: Optional[dict] = None) -> list[dict]:
        """Every link matching the search params (see the API's Search Links), all pages."""
        links, offset = [], 0
        while True:
            page = json.loads(self._get("/links", {**(params or {}), "limit": 1000, "offset": offset}))
            links += page["data"]
            if not page.get("hasMore") or not page["data"]:  # an empty page would never advance
                return links
            offset += len(page["data"])

    def find_by_url(self, url: str) -> Optional[dict]:
        for candidate in url_variants(url):
            try:
                return json.loads(self._get("/links", {"url": candidate}))
            except HTTPError as e:
                if e.code != 404:
                    raise
        return None

    def get_link(self, link_id: str) -> Optional[dict]:
        try:
            return json.loads(self._get(f"/links/{quote(link_id, safe='')}"))
        except HTTPError as e:
            if e.code == 404:
                return None
            raise

    def patch_link(self, link_id: str, changes: dict) -> Optional[dict]:
        """Change only the given fields (title, summary, starred, read, tags...). None if the link is gone."""
        try:
            return json.loads(self._request("PATCH", f"/links/{quote(link_id, safe='')}", body=changes))
        except HTTPError as e:
            if e.code == 404:
                return None
            raise

    def content_text(self, link_id: str) -> Optional[str]:
        """The article as plain text; None if the link or its content doesn't exist."""
        try:
            return self._get(f"/links/{quote(link_id, safe='')}/content", {"format": "plaintext"}).decode("utf-8")
        except HTTPError as e:
            if e.code == 404:
                return None
            raise

    def content_html(self, link_id: str) -> Optional[str]:
        try:
            return self._get(f"/links/{quote(link_id, safe='')}/content", {"format": "html"}).decode("utf-8")
        except HTTPError as e:
            if e.code == 404:
                return None
            raise


def api_error_message(e: HTTPError) -> str:
    """The API's own explanation ({"error": "..."}), or the HTTP reason if there is none."""
    try:
        return json.loads(e.read())["error"]
    except (OSError, ValueError, KeyError, TypeError):
        return e.reason or "request failed"


TRACKING_PARAM = re.compile(r"^(utm_.*|fbclid|gclid|mc_cid|mc_eid|ref|ref_src)$")


def url_variants(url: str) -> list[str]:
    """The URL as given first, then common variants GoodLinks may have saved instead."""
    url = url.strip()
    parts = urlsplit(url)
    clean_query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                             if not TRACKING_PARAM.match(k)])
    bases = [url, urlunsplit(parts._replace(fragment="")),
             urlunsplit(parts._replace(query=clean_query, fragment=""))]
    variants: list[str] = [url]  # exactly as given first
    for base in bases:
        p = urlsplit(base)
        host = p.netloc.lower()
        hosts = [host, host[4:] if host.startswith("www.") else "www." + host]
        path = p.path
        if path in ("", "/"):  # site root: with and without the slash
            paths = [path, "/" if path == "" else ""]
        else:
            paths = [path, path.rstrip("/") if path.endswith("/") else path + "/"]
        schemes = [p.scheme, "http" if p.scheme == "https" else "https"]
        for scheme in schemes:
            for h in hosts:
                for pa in paths:
                    v = urlunsplit((scheme, h, pa, p.query, p.fragment))
                    if v not in variants:
                        variants.append(v)
    return variants
