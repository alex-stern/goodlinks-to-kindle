"""Covers for the EPUBs, drawn by cover.swift from what is in them.

Each tag keeps one colour on every cover. The colours are in data/tag-colors.json (personal, not in git): a tag
that isn't there yet gets the next free colour of PALETTE. Edit the file to change one.
"""

from __future__ import annotations

import collections
import json
import re
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Optional

from library import PROTECTED_TAGS, write_json
from state import DATA_DIR

ROOT = Path(__file__).resolve().parent
COLORS_FILE = DATA_DIR / "tag-colors.json"
PALETTE = ["#2450d6", "#74aef5", "#8e4fb8", "#efb000", "#0f8577", "#e2406a", "#f2692f", "#5fae3e", "#434d70", "#b5651d",
           "#19a7ce", "#9c2f4f", "#8a9a2b", "#f29bb2", "#6a5acd", "#c9a27a"]
DATED_TITLE = re.compile(r"(.+?) · ([A-Z][a-z]{2} \d{1,2}, \d{4})( \(\d+ of \d+\))?")  # as export.py makes them


def tag_colors(tags: list, file: Optional[Path]) -> dict:
    """A colour for each tag, remembered in `file` (None: not remembered, for test builds)."""
    known: dict = {}
    if file and file.exists():
        try:
            known = {t: c for t, c in json.loads(file.read_text()).items() if re.fullmatch("#[0-9a-fA-F]{6}", str(c))}
        except (OSError, ValueError, AttributeError):
            file = None  # a slip in editing it by hand: leave it for the owner to repair
    new = [t for t in tags if t not in known]
    for tag in new:
        free = [c for c in PALETTE if c not in known.values()]
        known[tag] = free[0] if free else PALETTE[len(known) % len(PALETTE)]
    if new and file:
        write_json(file, known)
    return {t: known[t] for t in tags}


def tags_by_reading_time(articles: list) -> list:
    """The tags of (tags, minutes) pairs, those with the most reading first."""
    minutes: collections.Counter = collections.Counter()
    for tags, length in articles:
        for tag in set(tags) - PROTECTED_TAGS:
            minutes[tag] += length
    return sorted(minutes, key=lambda t: (-minutes[t], t))


def title_and_date(book_title: str, today: datetime) -> tuple[str, str]:
    """"AI tools · Dec 23, 2026" has its date on a line of its own; other titles get today's."""
    match = DATED_TITLE.fullmatch(book_title)
    if match:
        return match.group(1) + (match.group(3) or ""), match.group(2)
    return book_title, today.strftime("%b %-d, %Y")


def draw_cover(binary: Path, output: Path, book_title: str, articles: list, seed: str, reading_time: str, label,
               colors_file: Optional[Path], day: Optional[datetime] = None) -> None:
    """`articles`: (tags, minutes) pairs. `label`: turns a tag into the text shown. `day`: the date for a title
    without one (default: today). Raises OSError if it fails."""
    tags = tags_by_reading_time(articles)
    colors = tag_colors(tags, colors_file)
    title, date = title_and_date(book_title, day or datetime.now())
    description = {
        "title": title, "date": date, "seed": seed, "fonts": str(ROOT / "web" / "fonts"),
        "left": f"{len(articles)} article{'' if len(articles) == 1 else 's'}", "right": reading_time,
        "tags": [{"name": label(t), "color": colors[t]} for t in tags],
    }
    result = subprocess.run([str(binary), str(output)], input=json.dumps(description), capture_output=True, text=True, timeout=60)
    if result.returncode != 0 or not output.exists():
        raise OSError(result.stderr.strip() or f"the cover helper stopped (status {result.returncode})")
