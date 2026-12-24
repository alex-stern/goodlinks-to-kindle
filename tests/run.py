#!/usr/bin/env python3
"""Regression tests for export.py.

Usage:
  tests/run.py                          # build every fixture, report EPUBCheck status
  tests/run.py --compare OLD_EXPORT.py  # also build with an older export.py; outputs must match

Inputs are every folder in tests/fixtures/, plus samples/ if you made one with fetch_samples.sh (same
layout: links.json and <id>/content.html + <id>/meta.json). Some fixtures reference remote images that fail on
purpose. Images are cached in .cache/, so repeat runs are fast and mostly offline.

--compare is for refactors and other changes that should not alter output: every file in the
EPUB (except content.opf/toc.ncx, which hold a per-build id and date) and the printed report
must be byte-identical. The old script runs from the project root with the current
imgconv.swift. Exit status is 1 on any unexpected failure or difference.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures"
OLD_COPY = ROOT / ".tests_old_export.py"  # the old script must sit next to imgconv.swift and .cache/

# Fixtures that also fail in the current version, so they don't read as regressions.
KNOWN = {
    "deep-nesting": "crash expected: nesting deeper than ~330 levels (Python recursion limit)",
    "deep-divs": "crash expected: nesting deeper than ~330 levels (Python recursion limit)",
    "inline-pushdown": "EPUBCheck failure expected: <em><a><p> stays invalid",
    "tables-2": "EPUBCheck failure expected: <tr> after <tbody>, late <caption>",
}


def build(script: Path, fixture: Path, out: Path) -> tuple[str, dict, str]:
    """Run one export; returns (status, EPUB files without opf/ncx, normalized report)."""
    result = subprocess.run([sys.executable, str(script), "--samples", str(fixture), "-o", str(out)],
                            capture_output=True, text=True, cwd=ROOT)
    report = "\n".join(line for line in (result.stdout + result.stderr).replace(str(out), "<out>").splitlines()
                       if not line.startswith("Compiling "))
    epubs = list(out.glob("*.epub"))
    if result.returncode != 0 or not epubs:
        lines = report.strip().splitlines()
        error = lines[-1] if lines else f"exit {result.returncode}"
        return "crashed: " + error, {}, error  # compare the error only: tracebacks hold line numbers
    with zipfile.ZipFile(epubs[0]) as z:
        files = {n: z.read(n) for n in z.namelist() if not n.endswith((".opf", ".ncx"))}
    if "EPUBCheck: passed" in report:
        status = "passed"
    elif "EPUBCheck: FAILED" in report:
        status = "EPUBCheck failed"
    else:
        status = "built (EPUBCheck not installed)"
    return status, files, report


def differences(new: tuple, old: tuple) -> list[str]:
    (_, new_files, new_report), (_, old_files, old_report) = new, old
    diffs = [f"only in {'new' if n in new_files else 'old'}: {n}" for n in sorted(set(new_files) ^ set(old_files))]
    diffs += [f"differs: {n}" for n in sorted(set(new_files) & set(old_files)) if new_files[n] != old_files[n]]
    if new_report != old_report:
        diffs.append("printed report differs")
    return diffs


def main() -> None:
    ap = argparse.ArgumentParser(description="Regression tests for export.py.")
    ap.add_argument("--compare", type=Path, metavar="OLD_EXPORT.py",
                    help="older export.py to compare against (e.g. git show HEAD:export.py > /tmp/old.py)")
    args = ap.parse_args()

    inputs = [d for d in [ROOT / "samples", *sorted(FIXTURES.iterdir())] if (d / "links.json").exists()]
    if args.compare:
        shutil.copyfile(args.compare, OLD_COPY)
    unexpected = 0
    try:
        with tempfile.TemporaryDirectory() as tmp:
            for fixture in inputs:
                name = fixture.name
                new = build(ROOT / "export.py", fixture, Path(tmp) / "new" / name)
                status, line = new[0], f"{name:22s} {new[0]}"
                ok = status.startswith(("passed", "built")) or name in KNOWN
                if args.compare:
                    diffs = differences(new, build(OLD_COPY, fixture, Path(tmp) / "old" / name))
                    line += "  | identical to old" if not diffs else "  | DIFFERENT: " + "; ".join(diffs)
                    ok = ok and not diffs
                if name in KNOWN:
                    line += f"  ({KNOWN[name]})"
                if not ok:
                    unexpected += 1
                    line += "  <-- UNEXPECTED"
                print(line)
    finally:
        OLD_COPY.unlink(missing_ok=True)

    print(f"\n{len(inputs)} inputs, {unexpected} unexpected result(s)")
    sys.exit(1 if unexpected else 0)


if __name__ == "__main__":
    main()
