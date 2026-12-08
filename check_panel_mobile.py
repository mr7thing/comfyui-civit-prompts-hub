"""Offline check for the narrow-screen layout of the panel.

On a phone the tasks pane used to sit next to the grid as a 380px column,
which leaves the grid almost no room. It now becomes a drawer that the
user opens from the top bar, and the control bar wraps instead of
overflowing.

Static only: it parses panel/index.html, panel/panel.css and panel/panel.js,
so it needs no browser and no running ComfyUI.

Run with the ComfyUI interpreter:
  <install>\\.venv\\Scripts\\python.exe check_panel_mobile.py
"""

import re
import sys
from html.parser import HTMLParser
from pathlib import Path

PKG_DIR = Path(__file__).parent
PANEL = PKG_DIR / "panel"

failures = []


def check(ok, message):
    print(("PASS  " if ok else "FAIL  ") + message)
    if not ok:
        failures.append(message)


class Ids(HTMLParser):
    """Collect the ids and the class names of the markup."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.ids = {}
        self.classes = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("id"):
            self.ids[attrs["id"]] = attrs
        if attrs.get("class"):
            self.classes.setdefault(attrs["class"], []).append(attrs.get("id"))


def media_block(css, query):
    """Return the body of the first media query that starts with query."""
    index = css.find(query)
    if index < 0:
        return ""
    start = css.index("{", index)
    depth = 0
    for pos in range(start, len(css)):
        if css[pos] == "{":
            depth += 1
        elif css[pos] == "}":
            depth -= 1
            if depth == 0:
                return css[start + 1:pos]
    return ""


html = (PANEL / "index.html").read_text(encoding="utf-8")
js = (PANEL / "panel.js").read_text(encoding="utf-8")
css = (PANEL / "panel.css").read_text(encoding="utf-8")

dom = Ids()
dom.feed(html)

# --- the markup -----------------------------------------------------------
for element in ("btn-tasks", "btn-tasks-close", "tasks-backdrop", "tasks-pane"):
    check(element in dom.ids, f"index.html has #{element}")

check(dom.ids.get("btn-tasks", {}).get("class", "") == "tasks-toggle",
      "the drawer button carries the tasks-toggle class")
pane_class = dom.ids.get("tasks-pane", {}).get("class", "")
check("pane" in pane_class.split() and "tasks" in pane_class.split(),
      "the tasks pane keeps its pane/tasks classes")

# --- the script -----------------------------------------------------------
check(re.search(r"function\s+setupTasksDrawer\s*\(", js) is not None,
      "panel.js has setupTasksDrawer()")
check(re.search(r"setupTasksDrawer\s*\(\s*\)\s*;", js) is not None,
      "the drawer is wired up at startup")
for element in ("btn-tasks", "btn-tasks-close", "tasks-backdrop"):
    check(re.search(r"\$\(\"%s\"\)" % re.escape(element), js) is not None,
          f"the drawer script drives #{element}")

# --- the stylesheet -------------------------------------------------------
narrow = media_block(css, "@media (max-width:")
check(bool(narrow), "panel.css has a narrow-screen media query")

wide = css.replace(narrow, "") if narrow else css

def has(text, pattern, flags=0):
    return re.search(pattern, text, flags) is not None


check(has(narrow, r"\.pane\.tasks\s*\{[^}]*position\s*:\s*fixed", re.S),
      "narrow: the tasks pane leaves the grid and becomes an overlay")
check(has(narrow, r"body\.tasks-open\s+\.pane\.tasks\s*\{[^}]*visibility\s*:\s*visible", re.S),
      "narrow: the pane shows up when the drawer is opened")
check(has(narrow, r"\.tasks-toggle\s*\{[^}]*display\s*:\s*inline-flex", re.S),
      "narrow: the drawer button is visible")
check(has(narrow, r"main\s*\{[^}]*grid-template-columns\s*:\s*minmax\(0,\s*1fr\)\s*;", re.S),
      "narrow: the grid is a single column, so the pane cannot squeeze it")
check(has(narrow, r"\.controls-pager\s*\{[^}]*width\s*:\s*100%", re.S),
      "narrow: the pager takes its own line instead of overflowing")

check(has(wide, r"\.tasks-toggle\s*\{[^}]*display\s*:\s*none", re.S),
      "wide: the drawer button stays hidden")
check(has(wide, r"main\s*\{[^}]*grid-template-columns\s*:\s*minmax\(0,\s*1fr\)\s*380px", re.S),
      "wide: the two-column layout is untouched")
check(has(wide, r"\.pane\.tasks\s*\{[^}]*position\s*:\s*sticky", re.S),
      "wide: the tasks pane still sticks to the top of its column")

print()
if failures:
    print(f"{len(failures)} check(s) failed")
    sys.exit(1)
print("all checks passed")
