# GoodLinks → Kindle tools

Tools over the user's GoodLinks library (read-later app, local API at `localhost:9428`):
- `export.py` builds Kindle EPUBs: bundles chosen by rules (tags, saved date, reading time), never
  bundling an article twice.
- `library.py` tidies the library with an AI assistant (tags, archiving) and marks a read EPUB's articles read.
- `app.py` is a local web app over the same functions: choose articles, build, mark read, undo, rebuild, forget.
  Tidying the library isn't in it: do that in chat (workflow below).

This file is for any AI assistant working here (`AGENTS.md` links to it); "the assistant" means you.
Usage for people: `README.md`.

## Rules
- **Token:** The user runs every command that talks to the GoodLinks API: `./export.py` (except `--samples`)
  and `./library.py dump | excerpt | snapshot | apply | undo | mark-read`. The token comes from 1Password via `op`
  (Touch ID). The assistant never reads, prints, or stores it, and works only with the files those
  commands write. Give the user each command as one Terminal line that starts with `cd <this folder> && ...`.
  Offline, the assistant can run itself: `./library.py review`, `exports`, `forget`, tests.
  The web app (`app.py`, or its launcher) also uses the token: only the user starts it and clicks its buttons.
  The assistant may run only `./app.py --demo`, and never connects to an app the user has started.
- **Writes to GoodLinks** go only through `library.py`'s functions, only after the user approves: on the command
  line with `--dry-run` first (except `apply` when tidying: the user approves the plan in chat instead), in the web
  app through a confirmation that lists the changes.
  `export.py` never changes GoodLinks; it only records exports in `data/state.json`.
- **No deletes.** Archive = mark read (reversible with `./library.py undo`).
- **Never guess** an article's topic from a vague title or summary: have the user run
  `./library.py excerpt ID ...`, then read `data/excerpts.md`.
- **Git holds only shareable code and instructions.** The user's own files live in `data/` (ignored by
  git): never commit them, never copy their contents into tracked files.
- **Look of the web app:** Read `DESIGN.md` before changing `web/`. Use only its values; to add one, change
  `DESIGN.md` first, with the user's approval. `tests/test_design.py` checks this.
- Python 3.9 standard library only (macOS system python3); no build step or packages for `web/`. After a code
  change: run the tests, commit. When behaviour changes, update `README.md` and this file too. The user
  pushes.

## Files
| File | In git | What it is |
|---|---|---|
| `export.py`, `library.py` | yes | the two command-line tools |
| `app.py`, `web/` | yes | the web app: server (security rules in its docstring) and page. `web/logic.js` repeats `export.py`'s filter and budget rules: change both together |
| `DESIGN.md` | yes | the web app's design system, in Google's DESIGN.md format (as used by Stitch). Check it with `npx @google/design.md lint DESIGN.md` (warnings about "orphaned" colours are fine) |
| `web/fonts/` | yes | Source Serif 4 and Inter with their licences (SIL OFL) |
| `GoodLinks to Kindle.command` | yes | double-click launcher for the web app |
| `demo.py` | yes | pretend GoodLinks with invented articles, for `--demo` and tests |
| `goodlinks.py` | yes | API client: token via `op`, search/get/patch links, article content |
| `state.py` | yes | reads/writes `data/state.json`; backs up the previous version on every change |
| `docs/` | yes | the README's screenshots, taken from `./app.py --demo` |
| `tags.example.md` | yes | made-up example of a tag scheme; a fresh setup copies it to `data/tags.md` |
| `imgconv.swift` | yes | image converter, compiled into `.cache/` on first run |
| `covers.py`, `cover.swift` | yes | EPUB covers: `covers.py` picks tag colours and texts, `cover.swift` draws them (Newton fractal, one colour per listed tag). A failure is noted, and the EPUB is built without a cover |
| `tests/` | yes | unit tests, and fixtures with invented articles |
| `samples/` | no | real articles for offline testing, if the user made any with `fetch_samples.sh`. Never commit them: they aren't ours to publish |
| `fetch_samples.sh` | yes | refreshes `samples/` from links tagged `kindle-test` (the user runs it: needs the token) |
| `data/settings.json` | no | the web app's own settings (light or dark theme) |
| `data/tag-colors.json` | no | the cover colour of each of the user's tags; new tags are added by builds. A renamed tag needs its entry renamed too |
| `data/state.json` | no | the record: `exports` (EPUB file name → title, built, article ids, marked_read) and `reviewed` (article id → time). Change it only through the tools (`forget` to release an EPUB). |
| `data/backups/` | no | the previous 20 versions of `state.json` (`state-<time>.json`); restore by copying one back |
| `data/tags.md` | no | the user's approved tag scheme and its rules. Change only with the user's approval. |
| `data/library.json` | no | snapshot from `dump` |
| `data/plan.json`, `data/plan-review.md` | no | a proposed cleanup and its readable summary |
| `data/excerpts.md` | no | article openings from `excerpt` |
| `data/snapshots/` | no | articles exactly as GoodLinks gives them (`snapshot`), in `--samples` layout |
| `data/undo/` | no | one log per `apply` / `mark-read`; `undo` reverses the newest not yet undone |
| `out/` | no | built EPUBs |
| `.cache/` | no | downloaded and converted images, compiled helpers, the app's lock |

## Workflow: "tidy my library"
1. The user runs `./library.py dump`: tag counts for the whole library, plus details of unread articles that
   are neither reviewed nor exported (`--include-read`, `--include-reviewed`, `--include-exported` widen it).
2. The assistant reads `data/library.json` and `data/tags.md`. If the scheme no longer fits (a new topic, a tag grown too
   big to bundle), propose changes to `data/tags.md` first and wait for approval. When a tag is renamed, rename
   it in `data/tag-colors.json` too, so that it keeps its cover colour.
3. For articles whose topic is unclear from title + summary, the user runs `./library.py excerpt ID ...`.
4. The assistant writes `data/plan.json`:
   `{"made_from": "<dump's generated>", "changes": [{"id", "title", "old_tags", "tags", "archive"?, "reason"?}]}`
   - One entry per article in the dump (each is then marked reviewed): `old_tags` copied from the dump,
     `tags` = 1-3 tags from `data/tags.md`, following its rules (`review` checks the "Never together" ones).
     The workflow tag `kindle-test` never goes in `tags` (apply keeps
     it on the article), but copy it into `old_tags` if the dump has it; otherwise apply skips the article.
   - `archive: true` plus a one-line `reason`, only for unread articles and only as suggestions:
     stale or time-sensitive (old news, past events, superseded launches, dated surveys and predictions),
     broken saves, duplicates. Age alone is not a reason; backlog reduction is a separate pass, only when
     the user asks.
   - More than ~50 articles: work in batches of about 50 (newest first) so each review stays readable.
     Articles left out of a plan aren't marked reviewed, so the next dump brings them back.
5. The assistant runs `./library.py review` (checks the plan, writes `data/plan-review.md`) and summarizes in chat:
   the proposed tags, counts per tag, archive candidates with reasons, and the calls it was least sure about.
   `apply` shows only counts, so this summary and `data/plan-review.md` are where the user checks the changes.
6. The user reviews; the assistant revises. Then the user applies and takes the snapshot for verifying in one line:
   `./library.py apply && ./library.py dump --include-read --include-reviewed`
   (add `--include-exported` if the plan covered exported articles). No separate dry run: `apply` lists
   skipped articles, shows the counts and asks before sending; `undo` reverses it. Articles whose tags changed
   in GoodLinks since the dump are skipped, not overwritten (`apply --force` overrides that; only if the user
   wants the plan to win).
7. The assistant compares live tags and read state in `data/library.json` with `data/plan.json`.

## Workflow: bundles
The user can do this in the app (Articles). On the command line, help the user pick options; the user dry-runs first:
`./export.py --tag ai_tools [--tag design] [--since 30d|YYYY-MM-DD] [--until YYYY-MM-DD]
[--starred] [--exclude-tag TAG] [--budget 2h] --dry-run`; `--untagged` or `--all` instead of `--tag`.
- Leaves out read and already-exported articles (`--include-read`, `--include-exported` override);
  several `--tag`s mean any of them; newest saved first. (In the app: the order in which the user ticks them,
  or moves them with the arrows.)
- `--budget`: goes newest first, skipping articles that don't fit, so a short older one can fill the gap.
- Names `<tags>-<date>.epub`, title e.g. "AI tools + Design · Dec 20, 2026"; `-2` if the name is taken.
  Over 180 MB: split into `-partN` files, each recorded separately.
- A build is recorded in `data/state.json` only if it passes EPUBCheck. A failure prints a loud warning,
  records nothing, and renames the file `<name>.failed.epub`; look at the EPUBCheck messages, fix the
  cleanup code in `export.py`, add the case to `tests/fixtures/`, and have the user rebuild.
- Pasted URLs (`pbpaste | ./export.py`) bypass the rules but are still recorded.
- `--rebuild <epub>` rebuilds a recorded EPUB with exactly its articles (after a fix), replacing the file. The app can
  also rebuild it in a new order (My EPUBs, Show articles), which then becomes the recorded one.

## Workflow: "I read <EPUB>" / "I didn't send it"
The user can do all of this in the app (My EPUBs). On the command line:
- `./library.py exports` lists recorded EPUBs (date, article count, marked read or not), to find the name.
- `./library.py mark-read <epub> [--except "title words" ...] [--dry-run]`: marks its articles read
  (undo log written, so `./library.py undo` reverses it).
- `./library.py forget <epub>`: removes it from `data/state.json` so its articles can be bundled again.
- `undo` reverses only the newest change not yet undone. Running it twice reaches older changes,
  which can be a whole library cleanup; check its prompt before answering `y`.

## Workflow: "this article looks wrong in the EPUB"
1. Find the article's id: `data/state.json` (the EPUB's `articles`) or `data/library.json` (by title).
2. The user runs `./library.py snapshot ID`; the raw HTML lands in `data/snapshots/`.
3. Rebuild offline (`./export.py --samples data/snapshots -o /tmp/x`), compare the HTML with the EPUB's
   chapter, find the cause, fix it in `export.py`.
4. Add a made-up fixture with the same structure to `tests/fixtures/` (never real article text: the repo
   is public), run the unit tests and `tests/run.py --compare` (only the new fixture may differ), commit.
5. To get a fixed copy, the user runs `./export.py --rebuild <epub>`: same articles, name and title; the file
   is replaced only if the rebuild passes EPUBCheck, and the record is kept.

## Tests and environment
- `python3 tests/test_export.py`, `tests/test_library.py`, `tests/test_goodlinks.py`, `tests/test_app.py`,
  `tests/test_design.py`: unit tests (no API). `test_app.py` checks `web/logic.js` against `export.py` using Node;
  without Node it skips that.
- `./app.py --demo --no-browser` prints a one-time address for checking the page in a browser.
- `tests/run.py`: builds `tests/fixtures/` (and `samples/`, if there is one) and runs EPUBCheck on each (known failures
  are marked as expected).
  For refactors: `git show HEAD:export.py > /tmp/old.py && tests/run.py --compare /tmp/old.py`
  (output must stay byte-identical).
- Claude Code's sandbox (other assistants may have similar limits):
  - Blocks image downloads, so fixtures build without images. Comparisons still work, since both sides
    build the same way.
  - Blocks writes to `.git/`. Run git commits outside the sandbox.
  - Blocks browsers and simulated terminals. To see the page, run a headless Chrome with a temporary profile
    against `./app.py --demo --no-browser` outside the sandbox.
  - Breaks EPUBCheck on EPUBs with images: it reports every image as corrupted (PKG-021), even though the
    images are fine. Run EPUBCheck on such EPUBs outside the sandbox.
- The image cache (`.cache/`) drops images unused for 30 days; the next build downloads them again.
