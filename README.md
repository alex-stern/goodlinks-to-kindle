# GoodLinks to Kindle

Turns saved articles into a book for your Kindle.

It works with [GoodLinks](https://goodlinks.app), an app for saving articles to read later. Choose articles yourself, or
have the app fill a book with, say, two hours of reading. You get one EPUB (an e-book file you can send to your Kindle)
with a cover, a table of contents and a chapter per article. The app runs on your Mac and opens in your browser.

![The Articles screen: a list of saved articles, and a Kindle showing what will be in the EPUB](docs/articles.png)

> **A personal tool, shared as is.** I built this for myself, with AI assistants, and use it with my own library. It's
> here as an example of personal software. Clone it and make it yours. I don't offer support or take contributions.

## Why

I save long articles in GoodLinks and like to read them on a Kindle. This tool connects the two. It remembers what I've
already sent, so no article is bundled twice by accident. When I've finished a book, it can mark its articles read in
GoodLinks.

## What it looks like

**Every EPUB gets its own cover:** a pattern called a Newton fractal, with one colour per topic (up to six). Its shape
depends on the articles, so the same book always gets the same picture.

![The app in its dark theme, with the cover shown on the Kindle](docs/cover-dark.png)

**My EPUBs** keeps the record: what was in each book, whether you've marked it read, and every change
this tool made to GoodLinks.

![My EPUBs: built books with their covers, and the changes made to GoodLinks](docs/my-epubs.png)

## Try it

The demo runs on invented articles. It needs a Mac with Apple's command line tools (`xcode-select --install`). You don't
need GoodLinks or a Kindle:

```sh
git clone https://github.com/alex-stern/goodlinks-to-kindle.git
cd goodlinks-to-kindle
./app.py --demo
```

The page opens in your browser. You can choose articles, build an EPUB, mark it read and undo that. The first build takes
longer, because two small helper programs are compiled. Your changes and EPUBs are gone when you quit, so copy an EPUB
elsewhere if you want to keep it.

## How it's made

- **No packages, no build step:** Python's standard library and plain HTML, CSS and JavaScript. Two small Swift programs
  convert images and draw covers with what macOS already has.
- **A locked-down local server:** the app holds the token that gives access to your GoodLinks library, so it can be
  reached only from this Mac, on a random port. Every request for data needs a key that only the page it opened gets,
  and requests from other websites are refused. The token is never sent to the page or written to disk. The rules are at
  the top of [`app.py`](app.py).
- **Careful with the library:** nothing is ever deleted. Nothing in GoodLinks changes until you confirm it. Every change
  is logged and can be undone, newest first.
- **Checked output:** if [EPUBCheck](https://www.w3.org/publishing/epubcheck/), the standard validator for EPUB files, is
  installed, every book goes through it. If a book fails, the app says so and doesn't count its articles as exported.
- **Tested on awkward articles:** real articles come with broken markup, missing footnote links and odd image formats. The
  made-up articles in [`tests/fixtures/`](tests/fixtures) test cases like these.

## Building it with AI

AI assistants worked on this in small steps, and I tried each part of the app on my own library before the next one
started. What keeps them on track is in the repo:

- **Rules in writing:** [`CLAUDE.md`](CLAUDE.md) says what an assistant may and may not do. It never reads the token
  and never runs a command that needs it. I run those myself.
- **A design system with a test:** [`DESIGN.md`](DESIGN.md) holds the colours, type and spacing.
  [`tests/test_design.py`](tests/test_design.py) fails if the page uses any other value.
- **Proof that a cleanup changed nothing:** `tests/run.py --compare` builds every test article with the old and the new
  code. The chapters and images must match byte for byte.
- **A demo they can use:** invented articles let an assistant try every button without seeing my library.

If you're here to read, not to run it, start with those files and the security rules at the top of [`app.py`](app.py).

## Tidying tags with an AI assistant

An assistant can also sort a messy library, without getting access to GoodLinks. It works on files, and you decide what is
applied. Open Claude Code (or another assistant) in this folder and say "tidy my library":

1. You run `./library.py dump`, which saves a list of your unread articles.
2. The assistant proposes tags for each one, and suggests stale articles to mark read. It follows your tag scheme, and
   has to read the start of an article when the title is vague, not guess.
3. You review the proposal and ask for changes.
4. You run `./library.py apply`, which shows how many articles will change and asks before changing them.
   (`./library.py apply --dry-run` lists each change without sending anything.)

`./library.py undo` reverses the whole change. The full steps are in [`CLAUDE.md`](CLAUDE.md).

## Using it with your own library

You need GoodLinks on a Mac, and 1Password. The tool reads the GoodLinks API token from 1Password and has no other way to
get it.

<details>
<summary>Setup</summary>

1. GoodLinks → Settings → API: turn on **API Server**.
2. Save the API token in 1Password as an **API Credential** item named `GoodLinks API` in a vault named `Dev`
   (field `credential`). For another place, change `DEFAULT_TOKEN_REF` in `goodlinks.py`, or set `GOODLINKS_TOKEN_REF`.
3. Install the 1Password CLI (`brew install 1password-cli`) and turn on 1Password → Settings → Developer →
   **Integrate with 1Password CLI**.
4. Optional: `brew install epubcheck` to validate every EPUB automatically.
5. Optional, for tidying tags: start your tag scheme with `mkdir -p data && cp tags.example.md data/tags.md`, then edit it.

Then double-click **`GoodLinks to Kindle.command`**, or run `./app.py`. Approve the 1Password prompt once; the page
opens in your browser. Keep the Terminal window open while you use it.

**If something doesn't work:**
- "No accounts configured": macOS is keeping this terminal app from 1Password's data. Use a terminal app where `op`
  works (Finder: select the launcher, Cmd-I, **Open with**), or allow this one in System Settings → Privacy & Security →
  Files & Folders → "Data shared by 1Password…".
- No Touch ID (e.g. over Screen Sharing): in 1Password → Settings → Security, allow unlocking with your Mac password. If
  the prompt offers only Touch ID, click it and press Return: a password field opens.

</details>

<details>
<summary>Using the app</summary>

1. **Articles:** pick a tab (To read, Exported, Read, All), narrow it down by tags, saved date, star or search,
   and tick what you want. **Fill to 2 hours** (or any number) adds the newest articles that fit.
   The Kindle on the right shows what will be in the EPUB, or its cover. Articles go into the EPUB in the order you tick
   them; the arrows on the Kindle (point at an article) move one up or down.
2. **Build EPUB:** the file lands in `out/`, is checked with EPUBCheck, and its articles count as exported. If the
   check fails, nothing is recorded and the file is renamed `….failed.epub`.
3. **Send it:** "Show in Finder", then drag it onto
   [amazon.com/sendtokindle](https://www.amazon.com/sendtokindle) (or into the Send to Kindle app).
4. **My EPUBs,** when you've read it: "Mark read" marks its articles read in GoodLinks, except the ones you
   untick. You see the list before anything changes.

Also in My EPUBs:
- **Show articles** unfolds what is in an EPUB, or what a change did. In an EPUB, the arrows change the order of its
  articles; "Rebuild in this order" then puts that order in the file.
- **Rebuild** makes the file again from the same articles, for example after you deleted it. Articles you deleted from
  GoodLinks since are left out; the app tells you before it starts.
- **Forget** lets its articles go into a new EPUB. It changes neither GoodLinks nor the file.
- **Changes made to GoodLinks** lists every change made with this tool, with Undo for the newest one.

**Your files.** Built EPUBs are in `out/`. You can delete one once it's on the Kindle: the record doesn't depend on it.
Everything personal is in `data/`, which git ignores: the record of exported EPUBs (`state.json`), your tag scheme
(`tags.md`), cover colours (`tag-colors.json`) and undo logs. The last 20 versions of `state.json` are kept in
`data/backups/`; to go back, copy one over `data/state.json`. [`CLAUDE.md`](CLAUDE.md) lists every file.

</details>

## Command line

The app covers everyday use. The command line does the same, and can also build an EPUB from the addresses
of articles saved in GoodLinks.

<details>
<summary>Commands and options</summary>

Run in Terminal, in this folder (approve the 1Password prompt for the token). For example:

```sh
./export.py --tag ai_tools --budget 2h --dry-run   # preview: which articles, how long
./export.py --tag ai_tools --budget 2h             # build it
./library.py exports                               # what has been built
./library.py mark-read ai-tools-2026-12-20.epub    # finished reading it
```

**Bundles.** Choose with one of `--tag` (repeat for any of several), `--untagged` or `--all`. Read and
already-exported articles are left out; the newest saved come first. Tag names: `data/tags.md`.

```sh
./export.py --tag ai_tools --tag design --since 30d       # either tag, saved in the last 30 days
./export.py --all --since 2026-12-01 --until 2026-12-15   # everything saved in that range
./export.py --tag ai_news --exclude-tag money --budget 90m
./export.py --untagged --dry-run
```

| Bundle option | |
|---|---|
| `--since DATE\|30d\|2w` / `--until DATE` | saved on/after, on/before (dates are `YYYY-MM-DD`, inclusive) |
| `--starred` | only starred articles |
| `--exclude-tag TAG` | leave out articles with this tag (repeatable) |
| `--budget 2h` | about this much reading: goes newest first and skips an article that doesn't fit, so a shorter, older one can fill the gap; the rest wait for the next bundle |
| `--include-read`, `--include-exported` | also read articles, also articles from earlier bundles |

Names: `<tags>-<date>.epub`, titled e.g. "AI tools + Design · Dec 20, 2026" (what the Kindle
shows). Bundles over ~180 MB are split into parts (`-part1`, "(1 of 2)").

**Rebuilding an EPUB** (e.g. after a fix): `./export.py --rebuild history-2026-12-20.epub` rebuilds
exactly that EPUB's articles with the same name and title, replaces the file in `out/` and keeps its
record (including "marked read"). If the rebuild fails EPUBCheck, the old file and record stay as they
were. Add `--dry-run` to preview.

**One-off articles.** URLs bypass the bundle rules (you picked them), but are still recorded:

```sh
pbpaste | ./export.py --title "Weekend reads"  # URLs copied from GoodLinks, one per line
./export.py 'https://example.com/post' …       # URLs as arguments (quote them)
```

**Options for any export** (bundles and URLs):

| Option | Default | |
|---|---|---|
| `--dry-run` | | list the articles and reading time; build and record nothing |
| `--title` | generated | book title shown on the Kindle |
| `-o DIR` | `out/` | output folder; existing files are never overwritten (`-2`, `-3` …) |
| `--lang` | `en` | book language |
| `--samples DIR` | | instead of GoodLinks: build from a folder saved by `fetch_samples.sh` (not recorded) |

The run prints a report: per article, any images that couldn't be included, embedded videos replaced
by links, animated images reduced to one frame, duplicates skipped, and the EPUBCheck result.

**Library (`library.py`).** Only this tool and the app (which uses its code) change GoodLinks, and only when you
confirm:

```sh
./library.py exports              # recorded EPUBs: date, articles, marked read or not
./library.py mark-read EPUB [--except "title words"] [--dry-run]   # mark that bundle's articles read
./library.py forget EPUB          # built it but didn't send it: its articles can be bundled again
./library.py undo                 # reverse the last apply or mark-read (shows what, asks first)
./library.py snapshot ID          # an article exactly as GoodLinks gives it, to debug how it looks
```

`EPUB` can be the file name or a path like `out/ai-tools-2026-12-20.epub` (tab completion works).
`--except` can be repeated; it matches part of a title, ignoring case.

</details>

## How articles are converted

<details>
<summary>What is kept, repaired and left out</summary>

- Fetches each article's cleaned HTML from the GoodLinks API (`localhost:9428`); URLs are matched
  even with tracking parameters, `www.`, or a trailing slash. The same article saved twice is exported once.
- Cleans the HTML into valid XHTML: keeps text, headings, lists, tables, code, figures and captions;
  drops scripts and forms; repairs broken markup that real sites produce.
- Downloads every image (with the article as referrer; falls back to the inline image or, for Substack,
  the original), converts it with `imgconv.swift`: last frame of animations, upright EXIF orientation,
  sRGB, max 1600×2560, JPEG for photos and PNG for diagrams.
- Sizes images for the page: landscape images full width, tall ones narrowed to ~60% of the page
  height (tap an image on the Kindle for full screen).
- Draws a cover: title, date, tags, and a fractal with one colour per tag (up to six, those with the
  most reading time). The articles decide its shape, so rebuilding gives the same picture. Each tag keeps its colour, stored in
  `data/tag-colors.json`; edit that file to change one. If a cover can't be drawn, the EPUB is built without it.
- Leaves fonts, margins and paragraph spacing to the Kindle's settings.
- Videos and other embeds become links; inline SVG drawings are omitted (listed in the report).

Settings worth knowing are constants at the top of `export.py` (`MAX_IMAGE_PAGE_SHARE`, `MAX_EPUB_MB`,
`WORDS_PER_MINUTE`, `CACHE_MAX_AGE_DAYS`, …) and `goodlinks.py` (`DEFAULT_TOKEN_REF`, `DEFAULT_API`).

</details>

## Tests

<details>
<summary>Running the tests</summary>

```sh
tests/run.py                                  # build every tests/fixtures/ article (and samples/, if you made one)
tests/run.py --compare path/to/old_export.py  # refactors: output must be byte-identical
python3 tests/test_library.py                 # unit tests for the record (state.py) and library.py
python3 tests/test_export.py                  # unit tests for selection, naming, budget, splitting, cleanup, rebuilds, covers
python3 tests/test_app.py                     # unit tests for the app, against a pretend GoodLinks (part needs Node)
python3 tests/test_design.py                  # the page's styles match DESIGN.md
python3 tests/test_goodlinks.py               # unit tests for the API client (URL variants, paging, errors)
```

Each fixture is a small article covering a case the exporter must handle (broken markup, image
failures, control characters, …). Four are known to fail, and `tests/run.py` expects them to: two
are nested deeper than about 330 levels, which I haven't seen in a real article, and two keep markup that EPUBCheck
rejects. To add a case, copy a folder from `tests/fixtures/` and edit its `content.html`.

</details>

## Limits

- Send to Kindle accepts files up to roughly 200 MB (50 MB by email), so a book over about 180 MB is split into parts.
- Images that are gone from the web can't be recovered. They show as "[Image unavailable]".

## License

[MIT](LICENSE). The fonts in `web/fonts/` (Source Serif 4 and Inter) keep their own license, the SIL Open Font License.
