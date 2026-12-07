"""Offline check for the panel control bar: the pager and the selection
buttons are shown twice, above and below the grid, and both copies show the
same state.

Static only: it parses panel/index.html, panel/panel.js and panel/panel.css,
so it needs no browser and no running ComfyUI.

Run with the ComfyUI interpreter:
  <install>\\.venv\\Scripts\\python.exe check_panel_controls.py
"""

import re
import sys
from html.parser import HTMLParser
from pathlib import Path

PKG_DIR = Path(__file__).parent
PANEL = PKG_DIR / "panel"

CONTROL_IDS = [
    "count",
    "btn-select-all",
    "btn-select-none",
    "selected-count",
    "pg-first",
    "pg-prev",
    "pg-cur",
    "pg-total",
    "pg-next",
    "pg-last",
    "pg-input",
    "pg-go",
]

VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
}

failures = []


def check(ok, message):
    print(("PASS  " if ok else "FAIL  ") + message)
    if not ok:
        failures.append(message)


class Dom(HTMLParser):
    """A small element tree, enough to ask which ids live inside which."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = [None, []]
        self.stack = [self.root]
        self.all_ids = []

    def _open(self, attrs):
        node = [dict(attrs).get("id"), []]
        self.stack[-1][1].append(node)
        if node[0]:
            self.all_ids.append(node[0])
        if node[0] is not None:
            self.stack.append(node)
        else:
            self.stack.append(node)
        return node

    def handle_starttag(self, tag, attrs):
        node = self._open(attrs)
        if tag in VOID_TAGS:
            self.stack.pop()

    def handle_startendtag(self, tag, attrs):
        self._open(attrs)
        self.stack.pop()

    def handle_endtag(self, tag):
        if len(self.stack) > 1:
            self.stack.pop()

    def find(self, node, wanted):
        if node[0] == wanted:
            return node
        for child in node[1]:
            found = self.find(child, wanted)
            if found:
                return found
        return None

    def ids_inside(self, node):
        found = set()
        stack = list(node[1])
        while stack:
            current = stack.pop()
            if current[0]:
                found.add(current[0])
            stack.extend(current[1])
        return found


html = (PANEL / "index.html").read_text(encoding="utf-8")
js = (PANEL / "panel.js").read_text(encoding="utf-8")
css = (PANEL / "panel.css").read_text(encoding="utf-8")

dom = Dom()
dom.feed(html)

# --- the markup -----------------------------------------------------------
duplicates = sorted({i for i in dom.all_ids if dom.all_ids.count(i) > 1})
check(not duplicates, "no duplicated id in index.html" + (f" (dupes: {duplicates})" if duplicates else ""))

top = dom.find(dom.root, "controls-top")
check(top is not None, "index.html has the top control bar (#controls-top)")
check(dom.find(dom.root, "controls-bottom") is not None, "index.html has a slot for the bottom copy (#controls-bottom)")

inside = dom.ids_inside(top) if top else set()
missing = [i for i in CONTROL_IDS if i not in inside]
check(not missing, "the top bar carries every control" + (f" (missing: {missing})" if missing else ""))

# --- the script -----------------------------------------------------------
check(re.search(r'BAR_SUFFIXES\s*=\s*\[""\s*,\s*"-b"\]', js) is not None,
      "panel.js keeps both copies in one list (BAR_SUFFIXES)")
check(re.search(r'\.id\s*=\s*\w+\.id\s*\+\s*"-b"', js) is not None,
      "the bottom copy is a clone whose ids get the -b suffix")
check(re.search(r'function\s+buildBottomControls\s*\(', js) is not None
      and re.search(r'buildBottomControls\s*\(\s*\)\s*;', js) is not None,
      "the bottom copy is built at startup")

for field in ("count", "selected-count", "pg-cur", "pg-total"):
    check(re.search(r'setBarText\(\s*"%s"' % re.escape(field), js) is not None,
          f"both copies show the same {field}")
for button in ("pg-first", "pg-prev", "pg-next", "pg-last"):
    check(re.search(r'setBarDisabled\(\s*"%s"' % re.escape(button), js) is not None,
          f"both copies disable {button} the same way")

direct = [i for i in CONTROL_IDS if re.search(r'\$\("%s"\)\.textContent' % re.escape(i), js)]
check(not direct, "no control writes to a single copy only" + (f" (still direct: {direct})" if direct else ""))

# Every id the script looks up has to exist, either in the markup or as the
# "-b" twin of an id in the markup.
markup_ids = set(dom.all_ids)
looked_up = set(re.findall(r'\$\("([^"]+)"\)', js))
unknown = sorted(
    i for i in looked_up
    if i not in markup_ids and not (i.endswith("-b") and i[:-2] in markup_ids)
)
check(not unknown, "every id panel.js looks up exists" + (f" (unknown: {unknown})" if unknown else ""))

refresh = re.search(r"function\s+refreshSelectionStyles\s*\(\s*\)\s*\{(.*?)\n\}", js, re.S)
check(refresh is not None and "updateSelectedCount()" in refresh.group(1),
      "the select buttons refresh the counter they sit next to")

# --- the stylesheet -------------------------------------------------------
block = re.search(r"\.controls-bottom\s*\{(.*?)\}", css, re.S)
check(block is not None, "panel.css styles the bottom copy")
body = block.group(1) if block else ""
check("position: sticky" in body, "the bottom copy sticks while the grid scrolls")
check(re.search(r"bottom\s*:\s*0", body) is not None, "the bottom copy sticks to the bottom edge")
check(re.search(r"\.controls-bottom\s*\{[^}]*\}", css) is not None
      and "background:" in body, "the bottom copy is opaque so cards do not bleed through")

print()
if failures:
    print(f"{len(failures)} check(s) failed")
    sys.exit(1)
print("all checks passed")
