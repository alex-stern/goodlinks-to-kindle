"""The persistent record shared by export.py, library.py and app.py: state.json.

  exports:  EPUB file name -> {title, built, articles: [GoodLinks ids], marked_read}
  reviewed: GoodLinks id -> time its tags were last reviewed

"Exported" is derived from `exports`, so there is only one record to keep correct.
It lives in data/ (personal, not in git). Writes are atomic (temp file, then rename), and every save
that changes the file first copies the previous version to data/backups/ (the newest BACKUPS_KEPT).
"""

from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional

DATA_DIR = Path(__file__).resolve().parent / "data"  # the owner's own files; ignored by git
STATE_FILE = DATA_DIR / "state.json"
BACKUPS_KEPT = 20


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class State:
    def __init__(self, path: Path = STATE_FILE):
        self.path = path
        self.reload()

    def reload(self) -> None:
        """Take over the file's current content. Before changing the record after a long task, so that
        nothing written meanwhile (by another command or the web app) is lost."""
        data = json.loads(self.path.read_text()) if self.path.exists() else {}
        self.exports: dict = data.get("exports", {})
        self.reviewed: dict = data.get("reviewed", {})

    def save(self) -> None:
        text = json.dumps({"exports": self.exports, "reviewed": self.reviewed}, indent=2, ensure_ascii=False) + "\n"
        if self.path.exists():
            if self.path.read_text() == text:
                return  # nothing changed: no write, no backup
            self._backup()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(text)
        os.replace(tmp, self.path)

    def _backup(self) -> None:
        """Copy the current file to backups/state-<time>.json; keep the newest BACKUPS_KEPT."""
        folder = self.path.parent / "backups"
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        shutil.copy2(self.path, folder / f"{self.path.stem}-{stamp}.json")
        for old in sorted(folder.glob(f"{self.path.stem}-*.json"))[:-BACKUPS_KEPT]:
            old.unlink()

    def exported_ids(self) -> set:
        return {link_id for e in self.exports.values() for link_id in e["articles"]}

    def reviewed_ids(self) -> set:
        return set(self.reviewed)

    def add_export(self, filename: str, title: str, article_ids: list) -> None:
        self.exports[filename] = {"title": title, "built": now_iso(), "articles": list(article_ids),
                                  "marked_read": None}

    def forget(self, filename: str) -> Optional[dict]:
        """Remove an EPUB from the record so its articles can be bundled again."""
        return self.exports.pop(filename, None)

    def mark_reviewed(self, article_ids: Iterable[str]) -> None:
        when = now_iso()
        for link_id in article_ids:
            self.reviewed[link_id] = when
