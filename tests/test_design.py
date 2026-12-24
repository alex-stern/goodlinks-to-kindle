#!/usr/bin/env python3
"""The page must look as DESIGN.md says: web/style.css repeats its values, and uses no others.

Usage: python3 tests/test_design.py
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CSS = re.sub(r"/\*.*?\*/", "", (ROOT / "web" / "style.css").read_text(), flags=re.S)
FALLBACKS = {"Source Serif 4": "ui-serif, Georgia, serif", "Inter": "system-ui, sans-serif"}


def front_matter(text: str) -> dict:
    """The nested `key: value` maps between the --- lines (all that DESIGN.md uses of YAML)."""
    root: dict = {}
    levels = [(-1, root)]
    for line in text.split("---\n")[1].splitlines():
        indent, (key, _, value) = len(line) - len(line.lstrip()), line.strip().partition(":")
        while levels[-1][0] >= indent:
            levels.pop()
        key, value = key.strip('"'), value.strip().strip('"')
        levels[-1][1][key] = value or {}
        if not value:
            levels.append((indent, levels[-1][1][key]))
    return root


def variables(selector: str) -> dict:
    body = re.search(re.escape(selector) + r"\s*\{(.*?)\}", CSS, re.S).group(1)
    return dict(re.findall(r"--([\w-]+):\s*(.*?);", body))


def contrast(a: str, b: str) -> float:
    def light(color):
        parts = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b = [p / 12.92 if p <= 0.03928 else ((p + 0.055) / 1.055) ** 2.4 for p in parts]
        return 0.2126 * r + 0.7152 * g + 0.0722 * b
    low, high = sorted((light(a), light(b)))
    return (high + 0.05) / (low + 0.05)


DESIGN = front_matter((ROOT / "DESIGN.md").read_text())
THEMES = {"light": {k: v for k, v in DESIGN["colors"].items() if k != "dark"}, "dark": DESIGN["colors"]["dark"]}
LIGHT, DARK = variables(":root"), variables(':root[data-theme="dark"]')
# Everything after the variables: here only var(...) may name a colour, size, weight or corner.
RULES = CSS[CSS.index("}", CSS.index(':root[data-theme="dark"]')):]


class DesignTests(unittest.TestCase):
    def test_colors_are_the_ones_in_design_md(self):
        self.assertEqual(set(THEMES["light"]), set(THEMES["dark"]))
        for theme, css in (("light", LIGHT), ("dark", DARK)):
            self.assertEqual({k: css.get(k) for k in THEMES[theme]}, THEMES[theme])
        self.assertEqual(set(DARK), set(THEMES["dark"]))

    def test_type_corners_and_heights_are_the_ones_in_design_md(self):
        for name, t in DESIGN["typography"].items():
            family = f'"{t["fontFamily"]}", {FALLBACKS[t["fontFamily"]]}'
            self.assertEqual(LIGHT[f"text-{name}"], f'{t["fontWeight"]} {t["fontSize"]}/{t["lineHeight"]} {family}')
        self.assertEqual({k: LIGHT[f"radius-{k}"] for k in DESIGN["rounded"]}, DESIGN["rounded"])
        self.assertEqual(LIGHT["control"], DESIGN["components"]["button"]["height"])
        sizes = {name: t["fontSize"] for name, t in DESIGN["typography"].items()}
        self.assertEqual(sizes.pop("screen"), "12px")  # only on the Kindle's screen
        self.assertEqual(set(sizes.values()), {"13px", "14px", "17px", "22px"})

    def test_page_uses_no_other_values(self):
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,8}\b|(?<![\w-])(?:hsla?|oklch|white|black)(?![\w-])", RULES), [])
        self.assertEqual(set(re.findall(r"rgb\([^)]*\)", RULES)) - {"rgb(0 0 0 / 0.25)", "rgb(0 0 0 / 0.4)"}, set())  # shadows
        for prop, allowed in (("font", r"var\(--text-[a-z-]+\)|inherit"), ("border-radius", r"(var\(--radius-(sm|md|lg)\)|0)( 0 0)?")):
            for value in re.findall(rf"[\s{{;]{prop}:\s*([^;}}]+)", RULES):
                self.assertRegex(value.strip(), rf"^(?:{allowed})$", prop)
        self.assertEqual(re.findall(r"font-(?:size|weight|family)|letter-spacing|text-transform", RULES), [])
        scale = {v.rstrip("px") for v in DESIGN["spacing"].values()} | {"0", "1", "2"}
        for value in re.findall(r"[\s{;](?:padding|margin|gap)[\w-]*:\s*([^;}]+)", RULES):
            self.assertLessEqual(set(re.findall(r"(\d+(?:\.\d+)?)px", value)), scale, value)

    def test_script_sets_no_looks(self):
        script = (ROOT / "web" / "app.js").read_text()
        self.assertLessEqual(set(re.findall(r"\.style\.(\w+)", script)), {"left", "top"})  # placing the menu

    def test_text_is_readable(self):
        pairs = [(text, surface) for text in ("foreground", "muted-foreground", "primary", "destructive", "warning")
                 for surface in ("background", "card", "muted")]
        pairs += [("primary-foreground", "primary"), ("screen-foreground", "screen")]
        for theme, colors in THEMES.items():
            for text, surface in pairs:
                self.assertGreaterEqual(contrast(colors[text], colors[surface]), 4.5, (theme, text, surface))


if __name__ == "__main__":
    unittest.main(verbosity=1)
