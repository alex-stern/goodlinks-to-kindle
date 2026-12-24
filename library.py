#!/usr/bin/env python3
"""Tidy the GoodLinks library with Claude: tags, archiving, and marking exported EPUBs read.

Usage:
  ./library.py dump                    # snapshot for a cleanup pass -> library.json
  ./library.py excerpt ID [ID ...]     # opening words of articles -> excerpts.md
  ./library.py snapshot ID [ID ...]    # articles exactly as GoodLinks gives them -> data/snapshots/
  ./library.py review                  # check plan.json, write plan-review.md (no token needed)
  ./library.py apply plan.json --dry-run   # show the exact changes, send nothing
  ./library.py apply plan.json         # apply an approved plan (asks first; writes an undo log)
  ./library.py undo                    # reverse the last apply (or mark-read)
  ./library.py mark-read EPUB [--except "title words"] [--dry-run]   # I read this EPUB
  ./library.py forget EPUB             # release an EPUB's articles so they can be bundled again
  ./library.py exports                 # list recorded EPUBs and whether they're marked read

The user runs every command that needs the API token (Touch ID prompt); the AI assistant reads and writes
the files. Only apply, mark-read and undo change GoodLinks, after asking (app.py uses the same functions), and
nothing is ever deleted.
The workflow is in CLAUDE.md.
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Iterable, Optional

from goodlinks import DEFAULT_API, DEFAULT_TOKEN_REF, GoodLinksAPI, ToolError
from state import DATA_DIR, State, now_iso

ROOT = Path(__file__).resolve().parent
DUMP_FILE = DATA_DIR / "library.json"
PLAN_FILE = DATA_DIR / "plan.json"
UNDO_DIR = DATA_DIR / "undo"
TAGS_FILE = DATA_DIR / "tags.md"
TAGS_EXAMPLE = ROOT / "tags.example.md"
REVIEW_FILE = DATA_DIR / "plan-review.md"
EXCERPTS_FILE = DATA_DIR / "excerpts.md"
SNAPSHOTS_DIR = DATA_DIR / "snapshots"
EXCERPT_WORDS = 300  # usually enough to tell what an article is about
ARTICLE_FIELDS = ("id", "title", "summary", "url", "author", "tags", "wordCount", "addedAt", "starred")
PROTECTED_TAGS = {"kindle-test"}  # workflow tags: kept on an article whatever the plan says


def build_dump(all_links: list, unread: list, state: State, include_read: bool = False,
               include_reviewed: bool = False, include_exported: bool = False) -> dict:
    """The snapshot Claude works from: tag counts over the whole library, plus the details of
    the articles still to review (unread, not reviewed, not exported, unless overridden)."""
    unread_ids = {link["id"] for link in unread}
    tag_counts, unread_counts = collections.Counter(), collections.Counter()
    for link in all_links:
        for tag in link.get("tags") or ["(untagged)"]:
            tag_counts[tag] += 1
            if link["id"] in unread_ids:
                unread_counts[tag] += 1

    reviewed, exported = state.reviewed_ids(), state.exported_ids()
    pool = all_links if include_read else unread
    skipped = collections.Counter()
    articles = []
    for link in pool:
        if not include_exported and link["id"] in exported:
            skipped["exported"] += 1
        elif not include_reviewed and link["id"] in reviewed:
            skipped["reviewed"] += 1
        else:
            articles.append({**{k: link.get(k) for k in ARTICLE_FIELDS}, "read": link["id"] not in unread_ids})
    articles.sort(key=lambda a: a.get("addedAt") or "", reverse=True)  # newest saved first

    return {
        "generated": now_iso(),
        "counts": {"links": len(all_links), "unread": len(unread), "to_review": len(articles),
                   "skipped_exported": skipped["exported"], "skipped_reviewed": skipped["reviewed"],
                   "included_read": include_read},
        "tags": [{"tag": t, "links": n, "unread": unread_counts[t]} for t, n in tag_counts.most_common()],
        "articles": articles,
    }


def cmd_dump(args, api: GoodLinksAPI) -> None:
    all_links = api.links()
    unread = api.links({"read": "false"})
    dump = build_dump(all_links, unread, State(), args.include_read, args.include_reviewed,
                      args.include_exported)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(dump, indent=2, ensure_ascii=False) + "\n")
    c = dump["counts"]
    print(f"Wrote {args.output}\n"
          f"  {c['links']} links ({c['unread']} unread), {len(dump['tags'])} tags\n"
          f"  {c['to_review']} articles to review"
          f" (skipped: {c['skipped_exported']} exported, {c['skipped_reviewed']} already reviewed)")


def excerpt(text: str, words: int = EXCERPT_WORDS) -> str:
    """The first `words` words, whitespace collapsed; "…" if cut."""
    parts = text.split()
    return " ".join(parts[:words]) + (" …" if len(parts) > words else "")


def cmd_excerpt(args, api: GoodLinksAPI) -> None:
    out, written = ["# Excerpts", ""], 0
    for link_id in args.ids:
        link = api.get_link(link_id)
        if link is None:
            print(f"  not found: {link_id}")
            continue
        text = api.content_text(link_id)
        body = excerpt(text, args.words) if text and text.strip() else "(no article text available)"
        out += [f"## {link.get('title') or link_id}", "", f"id: {link_id}  ", f"url: {link.get('url')}", "", body, ""]
        written += 1
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text("\n".join(out))
    print(f"Wrote {args.output} ({written} article(s), first {args.words} words each)")


def snapshot(api, ids: list, folder: Path, out=print) -> int:
    """Save articles as GoodLinks gives them (metadata + HTML), in the layout `export.py --samples`
    reads, so a formatting bug can be reproduced and fixed offline. links.json lists only this
    run's articles, so `--samples` rebuilds just those. Returns how many were saved."""
    order = []
    for link_id in ids:
        link = api.get_link(link_id)
        html = api.content_html(link_id) if link is not None else None
        if link is None or html is None:
            out(f"  {'not found' if link is None else 'no article content'}: {link_id}")
            continue
        d = folder / re.sub(r"[^A-Za-z0-9_-]", "_", link_id)
        d.mkdir(parents=True, exist_ok=True)
        (d / "meta.json").write_text(json.dumps(link, indent=2, ensure_ascii=False) + "\n")
        (d / "content.html").write_text(html)
        if not any(o["id"] == link_id for o in order):
            order.append({"id": link_id})
        out(f"  saved: {link.get('title') or link_id}")
    if order:
        (folder / "links.json").write_text(json.dumps(order, indent=2) + "\n")
    return len(order)


def cmd_snapshot(args, api: GoodLinksAPI) -> None:
    n = snapshot(api, args.ids, args.output)
    print(f"Saved {n} article(s) to {args.output}. Rebuild offline with: ./export.py --samples {args.output}")


# ---------------------------------------------------------------------------
# apply / undo
#
# plan.json (written by the AI assistant, reviewed by the user):
#   {"changes": [{"id": ..., "title": ..., "old_tags": [...], "tags": [...],
#                 "archive": true, "reason": "..."}]}
# "tags" replaces the article's tags (protected tags are kept); "archive" marks it read.
# "old_tags" are the tags in the dump the plan was made from: if GoodLinks now has different
# tags (changed by hand since), the article is skipped rather than overwritten.
# Every article in the plan is marked reviewed in state.json, changed or not.
# ---------------------------------------------------------------------------


def allowed_tags(path: Path = TAGS_FILE) -> set:
    """Tag names from the table in the "## Tags" section of tags.md."""
    if not path.exists():
        sys.exit(f"No tag scheme at {path}.\nStart one from the example: mkdir -p data && cp {TAGS_EXAMPLE.name} data/tags.md")
    section = re.search(r"^## Tags\n(.*?)(?=^## |\Z)", path.read_text(), re.M | re.S)
    return set(re.findall(r"^\| `([^`]+)` \|", section.group(1) if section else "", re.M))


def never_together(path: Path = TAGS_FILE) -> list[set]:
    """Tags that exclude each other, from lines like "- Never together: `a`, `b`" in tags.md."""
    lines = re.findall(r"^- Never together: (.+)$", path.read_text(), re.M) if path.exists() else []
    return [set(re.findall(r"`([^`]+)`", line)) for line in lines]


def check_plan(plan: dict, allowed: set, exclusive: Iterable[set] = ()) -> list[str]:
    """Problems that stop a plan from being applied. `exclusive`: sets of tags of which an article gets one at most."""
    if not isinstance(plan, dict) or not isinstance(plan.get("changes"), list):
        return ['the plan needs a "changes" list']
    problems, seen = [], set()
    for i, c in enumerate(plan["changes"], 1):
        if not isinstance(c, dict):
            problems.append(f"change {i}: not an object")
            continue
        where = f"change {i} ({c.get('title') or c.get('id')})"
        if not c.get("id"):
            problems.append(f"{where}: no id")
        elif c["id"] in seen:
            problems.append(f"{where}: listed twice")
        seen.add(c.get("id"))
        if "tags" in c:
            tags = c["tags"]
            if not isinstance(tags, list) or not 1 <= len(tags) <= 3 or not all(isinstance(t, str) for t in tags):
                problems.append(f"{where}: needs 1-3 tags, got {tags!r}")
            elif len(set(tags)) != len(tags):
                problems.append(f"{where}: a tag is listed twice: {tags!r}")
            else:
                unknown = [t for t in tags if t not in allowed]
                if unknown:
                    problems.append(f"{where}: tags not in tags.md: {', '.join(unknown)}")
                for group in exclusive:
                    if len(group & set(tags)) > 1:
                        problems.append(f"{where}: {' and '.join(sorted(group & set(tags)))} together (see the rules in tags.md)")
    return problems


def is_read(link: dict) -> bool:
    return bool(link.get("readAt"))


def planned_request(change: dict, live: dict) -> dict:
    """The PATCH body that takes the live link to the planned state ({} if nothing to change)."""
    body = {}
    live_tags = live.get("tags") or []
    if "tags" in change:
        new = list(change["tags"]) + [t for t in live_tags if t in PROTECTED_TAGS and t not in change["tags"]]
        if set(new) != set(live_tags):
            body["tags"] = new
    if change.get("archive") and not is_read(live):
        body["read"] = True
    return body


def apply_plan(api, plan: dict, state: State, log_path: Optional[Path], dry_run: bool = False,
               force: bool = False, confirm=input, out=print, mark_reviewed: bool = True,
               log_extra: Optional[dict] = None) -> dict:
    """Apply plan changes one by one. The undo log is rewritten after every change, so an
    interrupted run can still be undone. Returns counts."""
    counts = collections.Counter()
    pending = []  # (change, live link, request body)
    for c in plan["changes"]:
        live = api.get_link(c["id"])
        if live is None:
            out(f"  skipped (no longer in GoodLinks): {c.get('title') or c['id']}")
            counts["gone"] += 1
            continue
        if "old_tags" in c and not force and set(live.get("tags") or []) != set(c["old_tags"] or []):
            out(f"  skipped (tags changed since the dump: {live.get('tags')}): {live.get('title') or c['id']}")
            counts["changed_since_dump"] += 1
            continue
        pending.append((c, live, planned_request(c, live)))

    to_send = [(c, live, body) for c, live, body in pending if body]
    counts["retag"] = sum("tags" in body for _, _, body in to_send)
    counts["archive"] = sum("read" in body for _, _, body in to_send)
    counts["unchanged"] = len(pending) - len(to_send)
    out(f"{len(to_send)} article(s) to change: {counts['retag']} retagged, {counts['archive']} archived "
        f"(marked read); {counts['unchanged']} already match the plan.")

    if dry_run:
        for c, live, body in to_send:
            out(f"  PATCH /links/{c['id']} {json.dumps(body, ensure_ascii=False)}  # {live.get('title')}")
        out("Dry run: nothing sent, nothing recorded.")
        return counts
    if to_send and confirm("Apply these changes to GoodLinks? [y/N] ").strip().lower() not in ("y", "yes"):
        out("Cancelled: nothing changed.")
        counts["cancelled"] = 1
        return counts

    reviewed = [c["id"] for c, _, _ in pending] if mark_reviewed else []
    if not to_send and not reviewed:
        out("Nothing to change.")
        return counts
    log = {"applied": now_iso(), "undone": None, **(log_extra or {}), "reviewed": reviewed,
           "reviewed_before": {i: state.reviewed.get(i) for i in reviewed}, "changes": []}
    for c, live, body in to_send:
        if api.patch_link(c["id"], body) is None:
            out(f"  skipped (removed from GoodLinks meanwhile): {live.get('title') or c['id']}")
            continue
        log["changes"].append({"id": c["id"], "title": live.get("title"), "sent": body,
                               "before": {"tags": live.get("tags") or [], "read": is_read(live)}})
        write_json(log_path, log)
        counts["sent"] += 1
    write_json(log_path, log)
    state.reload()  # keep what other commands or the web app recorded meanwhile
    state.mark_reviewed(log["reviewed"])
    state.save()
    out(f"Done: {counts['sent']} changed" + (f", {len(log['reviewed'])} marked reviewed" if mark_reviewed else "")
        + f". Undo log: {log_path}")
    return counts


def undo_logs(undo_dir: Path = UNDO_DIR) -> list:
    """(path, log) of every change made to GoodLinks, newest first."""
    paths = sorted(undo_dir.glob("*.json"), reverse=True) if undo_dir.exists() else []
    return [(path, json.loads(path.read_text())) for path in paths]


def new_log_path(undo_dir: Path = UNDO_DIR) -> Path:
    """A log is named after its second, so that names sort by time; never reuses one."""
    while True:
        path = undo_dir / (now_iso().replace(":", "") + ".json")
        if not path.exists():
            return path
        time.sleep(0.1)


def undo_last(api, state: State, undo_dir: Path = UNDO_DIR, confirm=input, out=print,
              expect: Optional[str] = None) -> Optional[Path]:
    """Reverse the most recent apply that hasn't been undone: tags and read state go back to
    what they were, and its articles are no longer marked reviewed. `expect`: the log file the user agreed
    to undo; refuses if another one is the newest by now."""
    path, log = next(((p, entry) for p, entry in undo_logs(undo_dir) if entry.get("undone") is None), (None, None))
    if expect is not None and (path is None or path.name != expect):
        raise ToolError("This is no longer the newest change, so nothing was undone. Refresh to see the current list.")
    if path is None:
        out("Nothing to undo.")
        return None
    what = (f"mark-read of {log['marked_read_export']}" if log.get("marked_read_export")
            else f"cleanup plan ({len(log['reviewed'])} article(s) marked reviewed)")
    archived = sum(1 for ch in log["changes"] if "read" in ch["sent"])
    out(f"Undo {path.name}: {what}, applied {log['applied']}.\n"
        f"  {len(log['changes'])} article(s) to restore: {len(log['changes']) - archived} tag change(s) only, "
        f"{archived} marked read.")
    if confirm("Restore those articles? [y/N] ").strip().lower() not in ("y", "yes"):
        out("Cancelled: nothing changed.")
        return None
    for ch in log["changes"]:
        body = {}
        if "tags" in ch["sent"]:
            body["tags"] = ch["before"]["tags"]
        if "read" in ch["sent"]:
            body["read"] = ch["before"]["read"]
        if body and api.patch_link(ch["id"], body) is None:
            out(f"  skipped (no longer in GoodLinks): {ch.get('title') or ch['id']}")
    state.reload()
    before = log.get("reviewed_before", {})
    for link_id in log["reviewed"]:
        if before.get(link_id):
            state.reviewed[link_id] = before[link_id]  # reviewed in an earlier pass: keep that
        else:
            state.reviewed.pop(link_id, None)
    export = state.exports.get(log.get("marked_read_export") or "")
    if export:
        export["marked_read"] = None
    state.save()
    log["undone"] = now_iso()
    write_json(path, log)
    out(f"Restored {len(log['changes'])} article(s).")
    return path


def build_review(plan: dict, dump: Optional[dict]) -> str:
    """plan-review.md: tag counts, archive list with reasons, then every article grouped by first tag."""
    known = {a["id"]: a for a in (dump or {}).get("articles", [])}
    changes = []  # malformed entries are left out here; check_plan reports them
    for c in plan.get("changes", []):
        if isinstance(c, dict) and c.get("id"):
            tags = c.get("tags") if isinstance(c.get("tags"), list) else []
            changes.append({**c, "tags": [t for t in tags if isinstance(t, str)]})

    def status(c):
        if c.get("archive"):
            return "archive"
        read = known.get(c["id"], {}).get("read")
        return "read" if read else "unread" if read is False else "?"

    total = collections.Counter(t for c in changes for t in c.get("tags", []))
    left = collections.Counter(t for c in changes if status(c) == "unread" for t in c.get("tags", []))
    order = [t for t, _ in total.most_common()]
    archived = [c for c in changes if c.get("archive")]
    lines = ["# Cleanup plan: review", "",
             f"Made from the dump of {plan.get('made_from', '?')}. {len(changes)} article(s); "
             "nothing changes until `./library.py apply`.", "",
             "| Tag | Articles | Unread after archiving |", "|---|---|---|"]
    lines += [f"| `{t}` | {total[t]} | {left[t]} |" for t in order]
    lines += ["", f"## Archive (mark read): {len(archived)}", ""]
    lines += [f"- {c.get('title') or c['id']} — {c.get('reason') or '(no reason given)'}" for c in archived]
    for t in order:
        group = sorted((c for c in changes if c.get("tags") and c["tags"][0] == t), key=lambda c: status(c))
        if not group:
            continue
        lines += ["", f"## `{t}` (first tag): {len(group)}", ""]
        for c in group:
            extra = f" + {', '.join(c['tags'][1:])}" if len(c["tags"]) > 1 else ""
            was = ", ".join(c.get("old_tags") or []) or "untagged"
            lines.append(f"- {(c.get('title') or c['id'])[:90]}{extra}  _({status(c)}; was: {was})_")
    untagged = [c for c in changes if not c.get("tags")]
    if untagged:
        lines += ["", f"## No tag change: {len(untagged)}", ""] + [f"- {c.get('title') or c['id']}" for c in untagged]
    return "\n".join(lines) + "\n"


def cmd_review(args, api) -> None:
    if not args.plan.exists():
        sys.exit(f"No plan at {args.plan}.")
    plan = json.loads(args.plan.read_text())
    dump = json.loads(DUMP_FILE.read_text()) if DUMP_FILE.exists() else None
    problems = check_plan(plan, allowed_tags(), never_together())
    if problems and problems[0].startswith("the plan needs"):
        sys.exit("Plan problems: " + problems[0])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(build_review(plan, dump))
    ids = {c.get("id") for c in plan["changes"] if isinstance(c, dict)}
    if dump is None:
        print(f"Note: no {DUMP_FILE.name}, so read state is unknown ('?') and 'Unread after archiving' shows 0.")
    else:
        missing = ids - {a["id"] for a in dump.get("articles", [])}
        if dump.get("generated") != plan.get("made_from"):
            print(f"Note: plan was made from the dump of {plan.get('made_from')}, but {DUMP_FILE.name} is from "
                  f"{dump.get('generated')}.")
        if missing:
            print(f"Note: {len(missing)} plan article(s) aren't in {DUMP_FILE.name}; their read state shows '?'.")
        left_out = {a["id"] for a in dump.get("articles", [])} - ids
        if left_out:
            print(f"Note: {len(left_out)} article(s) in {DUMP_FILE.name} aren't in the plan (they won't be marked reviewed).")
    archived = sum(1 for c in plan["changes"] if isinstance(c, dict) and c.get("archive"))
    print(f"Wrote {args.output}: {len(plan.get('changes', []))} article(s), {archived} to archive.")
    if problems:
        sys.exit("Plan problems (fix before applying):\n  " + "\n  ".join(problems))
    print("Plan check: OK (1-3 tags each, all in tags.md).")


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def cmd_apply(args, api: GoodLinksAPI) -> None:
    if not args.plan.exists():
        sys.exit(f"No plan at {args.plan}.")
    plan = json.loads(args.plan.read_text())
    problems = check_plan(plan, allowed_tags(), never_together())
    if problems:
        sys.exit("Plan not applied:\n  " + "\n  ".join(problems))
    apply_plan(api, plan, State(), new_log_path(), dry_run=args.dry_run, force=args.force)


def cmd_undo(args, api: GoodLinksAPI) -> None:
    undo_last(api, State())


def find_export(state: State, epub: str) -> str:
    """The recorded EPUB name for a file name or path; exits with the known names if there is none."""
    name = Path(epub).name
    if name not in state.exports:
        known = "\n  ".join(sorted(state.exports)) or "(none yet)"
        sys.exit(f"{name} is not in state.json. Recorded EPUBs:\n  {known}")
    return name


def mark_read(api, state: State, epub: str, excepts: list, log_path: Optional[Path], dry_run: bool = False,
              confirm=input, out=print, except_ids=()) -> dict:
    """Mark every article of a recorded EPUB read, except `except_ids` and titles containing any `excepts` text."""
    name = find_export(state, epub)
    changes, kept = [], []
    for link_id in state.exports[name]["articles"]:
        link = api.get_link(link_id)
        title = (link or {}).get("title") or link_id
        if link_id in except_ids or any(e.lower() in title.lower() for e in excepts):
            kept.append(title)
        else:
            changes.append({"id": link_id, "title": title, "archive": True})
    for e in excepts:
        if not any(e.lower() in t.lower() for t in kept):
            out(f"  note: --except {e!r} matched no article in {name}")
    for t in kept:
        out(f"  left unread: {t}")
    if not changes:
        out(f"Every article in {name} was excepted: nothing to mark read, and the EPUB isn't recorded as read.")
        return collections.Counter()
    counts = apply_plan(api, {"changes": changes}, state, log_path, dry_run=dry_run, confirm=confirm, out=out,
                        mark_reviewed=False, log_extra={"marked_read_export": name})
    if not dry_run and not counts["cancelled"]:
        state.reload()
        if name in state.exports:  # not forgotten meanwhile
            state.exports[name]["marked_read"] = now_iso()
            state.save()
    return counts


def cmd_mark_read(args, api: GoodLinksAPI) -> None:
    mark_read(api, State(), args.epub, args.excepts, new_log_path(), dry_run=args.dry_run)


def list_exports(state: State) -> str:
    """Recorded EPUBs, oldest first: name, build date, article count, read status."""
    if not state.exports:
        return "No EPUBs recorded yet."
    rows = sorted(state.exports.items(), key=lambda kv: kv[1].get("built") or "")
    width = max(len(name) for name, _ in rows)
    lines = [f"Recorded EPUBs ({len(rows)}):"]
    for name, e in rows:
        read = f"marked read {e['marked_read'][:10]}" if e.get("marked_read") else "not marked read"
        lines.append(f"  {name:{width}s}  built {(e.get('built') or '?')[:10]}  {len(e['articles']):3d} article(s)  {read}")
    return "\n".join(lines)


def cmd_exports(args, api) -> None:
    print(list_exports(State()))


def cmd_forget(args, api) -> None:
    state = State()
    name = find_export(state, args.epub)
    entry = state.forget(name)
    state.save()
    print(f"Forgot {name}: its {len(entry['articles'])} article(s) can be bundled again. "
          f"(The file itself, if any, is untouched.)")


def main() -> None:
    ap = argparse.ArgumentParser(description="Tidy the GoodLinks library with Claude.")
    ap.add_argument("--api", default=os.environ.get("GOODLINKS_API", DEFAULT_API))
    ap.add_argument("--token-ref", default=os.environ.get("GOODLINKS_TOKEN_REF", DEFAULT_TOKEN_REF))
    sub = ap.add_subparsers(dest="command", required=True)

    dump = sub.add_parser("dump", help="snapshot the library for a cleanup pass (library.json)")
    dump.add_argument("-o", "--output", type=Path, default=DUMP_FILE)
    dump.add_argument("--include-read", action="store_true", help="also review read articles")
    dump.add_argument("--include-reviewed", action="store_true", help="also articles reviewed before")
    dump.add_argument("--include-exported", action="store_true", help="also articles already exported")
    dump.set_defaults(func=cmd_dump)

    snap = sub.add_parser("snapshot", help="save articles exactly as GoodLinks gives them, to debug formatting")
    snap.add_argument("ids", nargs="+", help="GoodLinks link ids (from library.json or state.json)")
    snap.add_argument("-o", "--output", type=Path, default=SNAPSHOTS_DIR)
    snap.set_defaults(func=cmd_snapshot)

    exc = sub.add_parser("excerpt", help="opening words of articles whose topic is unclear (excerpts.md)")
    exc.add_argument("ids", nargs="+", help="GoodLinks link ids (from library.json)")
    exc.add_argument("--words", type=int, default=EXCERPT_WORDS)
    exc.add_argument("-o", "--output", type=Path, default=EXCERPTS_FILE)
    exc.set_defaults(func=cmd_excerpt)

    rv = sub.add_parser("review", help="check plan.json against tags.md and write plan-review.md")
    rv.add_argument("plan", type=Path, nargs="?", default=PLAN_FILE)
    rv.add_argument("-o", "--output", type=Path, default=REVIEW_FILE)
    rv.set_defaults(func=cmd_review, offline=True)

    apply = sub.add_parser("apply", help="apply an approved plan (asks first, writes an undo log)")
    apply.add_argument("plan", type=Path, nargs="?", default=PLAN_FILE)
    apply.add_argument("--dry-run", action="store_true", help="show the exact changes; send nothing")
    apply.add_argument("--force", action="store_true", help="also change articles whose tags changed since the dump")
    apply.set_defaults(func=cmd_apply)

    undo = sub.add_parser("undo", help="reverse the last apply or mark-read")
    undo.set_defaults(func=cmd_undo)

    mr = sub.add_parser("mark-read", help="mark every article of an exported EPUB read")
    mr.add_argument("epub", help="EPUB file name (or path) as recorded in state.json")
    mr.add_argument("--except", dest="excepts", action="append", default=[], metavar="TITLE WORDS",
                    help="leave articles whose title contains this unread (repeatable)")
    mr.add_argument("--dry-run", action="store_true", help="show the exact changes; send nothing")
    mr.set_defaults(func=cmd_mark_read)

    ex = sub.add_parser("exports", help="list recorded EPUBs and whether they're marked read")
    ex.set_defaults(func=cmd_exports, offline=True)

    fg = sub.add_parser("forget", help="release an EPUB's articles so they can be bundled again")
    fg.add_argument("epub")
    fg.set_defaults(func=cmd_forget, offline=True)

    args = ap.parse_args()
    args.func(args, None if getattr(args, "offline", False) else GoodLinksAPI(args.api, args.token_ref))


if __name__ == "__main__":
    main()
