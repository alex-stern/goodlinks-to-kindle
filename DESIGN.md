---
version: alpha
name: GoodLinks to Kindle
description: Warm, quiet pages for choosing what to read. Light first, with a matching dark theme.
colors:
  background: "#f7f4ec"
  foreground: "#2b2925"
  card: "#fdfbf6"
  muted: "#eeeadf"
  muted-foreground: "#6a655b"
  border: "#ddd7c9"
  input: "#c9c2b1"
  primary: "#3c5f6b"
  primary-foreground: "#ffffff"
  destructive: "#a13d2d"
  warning: "#855800"
  device: "#1b1c1e"
  device-edge: "#85827b"
  screen: "#f6f5f1"
  screen-foreground: "#22211e"
  screen-border: "#c4c1b6"
  dark:
    background: "#24221f"
    foreground: "#ebe6db"
    card: "#2d2b27"
    muted: "#33302b"
    muted-foreground: "#aca596"
    border: "#423f39"
    input: "#5a564d"
    primary: "#93b8c4"
    primary-foreground: "#1d1b19"
    destructive: "#e79a89"
    warning: "#d9ad58"
    device: "#1b1c1e"
    device-edge: "#85827b"
    screen: "#2e2c29"
    screen-foreground: "#d8d2c5"
    screen-border: "#4f4b44"
typography:
  display:
    fontFamily: Source Serif 4
    fontSize: 22px
    fontWeight: 600
    lineHeight: 1.2
  title:
    fontFamily: Source Serif 4
    fontSize: 17px
    fontWeight: 400
    lineHeight: 1.35
  body:
    fontFamily: Inter
    fontSize: 14px
    fontWeight: 400
    lineHeight: 1.5
  label:
    fontFamily: Inter
    fontSize: 14px
    fontWeight: 600
    lineHeight: 1.5
  screen-title:
    fontFamily: Source Serif 4
    fontSize: 17px
    fontWeight: 600
    lineHeight: 1.2
  screen:
    fontFamily: Source Serif 4
    fontSize: 12px
    fontWeight: 400
    lineHeight: 1.4
  small:
    fontFamily: Inter
    fontSize: 13px
    fontWeight: 400
    lineHeight: 1.5
rounded:
  sm: 6px
  md: 10px
  lg: 16px
spacing:
  "1": 4px
  "2": 8px
  "3": 12px
  "4": 16px
  "5": 24px
  "6": 40px
components:
  page:
    backgroundColor: "{colors.background}"
    textColor: "{colors.foreground}"
    typography: "{typography.body}"
  button:
    backgroundColor: "{colors.card}"
    textColor: "{colors.foreground}"
    typography: "{typography.body}"
    rounded: "{rounded.sm}"
    height: 32px
  button-primary:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.primary-foreground}"
    typography: "{typography.label}"
    rounded: "{rounded.sm}"
    height: 32px
  article-title:
    textColor: "{colors.foreground}"
    typography: "{typography.title}"
  article-details:
    textColor: "{colors.muted-foreground}"
    typography: "{typography.small}"
  panel:
    backgroundColor: "{colors.card}"
    textColor: "{colors.foreground}"
    rounded: "{rounded.md}"
    padding: "{spacing.4}"
  kindle-screen:
    backgroundColor: "{colors.screen}"
    textColor: "{colors.screen-foreground}"
---

# Design

The look of the web app (`web/`). The EPUB covers have their own look, in `cover.swift` and `covers.py`. Exact
values are above; `web/style.css` repeats them as CSS variables, and
`tests/test_design.py` fails if the two differ or if the page uses any other value.

## Overview

A reading room, not a dashboard. The page is a list of things worth reading beside the book being made from
them. It should feel like good stationery: warm paper, dark ink, thin lines, nothing shouting.

- **Light first.** Dark is the same room at night: warm charcoal, never blue-black.
- **Text does the work.** Hierarchy comes from typeface, size and ink, not from boxes and badges.
- **One of each.** One kind of button, one kind of tab, one kind of line. If something needs a new kind,
  change this file first.

## Colors

Names follow shadcn/ui, so the palette can move to other tools. The names at the
top level are the light theme; `dark` holds the same names.

- **background, foreground:** paper and ink.
- **muted-foreground:** everything secondary: summaries, dates, hints.
- **card:** surfaces that sit on the page: buttons, fields, menus, dialogs.
- **muted:** the row or button under the pointer.
- **border:** hairlines. **input:** the edge of things to click or type in.
- **primary:** slate teal, the only accent. For the main button, the current tab, ticks and links.
- **warning:** something to know before going on. **destructive:** something failed.
- **device, device-edge, screen, screen-foreground, screen-border:** only for the Kindle picture. Its frame is
  black in both themes, like the device, with a thin metal rim that keeps it visible on a dark page. Its screen
  follows the theme, like a Kindle's own dark mode.

Text keeps a contrast of at least 4.5:1 on every surface it sits on.

## Typography

Source Serif 4 is for what will be read: article titles, EPUB titles, the app's name. Inter is for everything
that operates the app. Both are open source (SIL OFL) and served by the app itself (`web/fonts/`).

Four sizes (22, 17, 14, 13) and two weights (400, 600). The Kindle's screen alone also uses 12, all in serif.
Numbers in columns use tabular figures.
Source Serif's optical size is set to 10 in the light theme (sturdier strokes) and 16 in the dark one (light text
on dark looks heavier), so that titles look equally strong in both.

## Layout

Up to 1200px wide. Articles: the list on the left, the EPUB being made on the right, always in view; each
scrolls by itself. Below 900px the second follows the first. My EPUBs is a catalogue: each EPUB's small cover, title and facts on the left, its
buttons on the right, 16px above and below. Its articles start folded away and open under the buttons. Space
comes from the scale: 4, 8, 12, 16, 24, 40.

## Elevation & Depth

Flat. Hairlines separate things. Only what floats over the page (menus, dialogs) and the Kindle cast a shadow.

## Shapes

Controls have 6px corners; panels, menus and dialogs 10px; only the Kindle 16px. No pills.

## Components

- **Button:** 32px high, card surface, input-coloured edge. **Primary:** filled; at most one per area.
  **Quiet:** no edge until hovered, for the top bar.
- **Tabs:** text on a hairline; the current one is in ink with a 2px primary line under it.
- **Filter sentence:** reads as a sentence, with choices in ink and the words around them muted. Tags open a menu:
  tick to include, minus to leave out.
- **Article row:** three lines that never look alike: title (serif, ink), summary (muted), details (small).
  Title and summary get two lines at most; pointing at a cut one shows all of it.
  Details are separated by a middle dot; the ones that are links are underlined, and none hide until hovered.
  A ticked row has its tick and a 2px primary edge; it isn't filled.
- **Kindle:** the EPUB being made. Tabs above it switch between its contents page, which scrolls, and its cover,
  which fills the screen and looks the same in both themes. Drawn after the 2026
  Kindle Colorsoft (7 inch): black, a thin metal rim, slim sides, a deeper lower edge, no logo; a near-white 3:4
  screen with a status bar, a bold serif title and a thin scroll line. Its text shows nothing on hover.
  One line per article, so that about ten fit. Pointing at a line shows its buttons: move up, move down, remove.
- **Moving an article:** two quiet buttons, ↑ and ↓, on its row; their tooltips say "Move up" and "Move down". The one
  that can't go further is dimmed.
- **Change:** says what was done to each article in words: "Added tag Ideas", "Marked read". It
  comes last, set apart from the title and details by 8px.
- **Panel:** a hairline box for a notice or a result.

## Do's and Don'ts

- Do write labels that say what happens: "Mark 5 read", not "OK".
- Do show state with words ("exported", "read") in the details line.
- Don't add a colour, size, weight or corner that isn't above.
- Don't use pills, coloured backgrounds for status, or icons without words.
- Don't show a control that does nothing yet.
