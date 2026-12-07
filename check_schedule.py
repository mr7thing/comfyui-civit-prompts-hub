r"""Offline check for the scheduled fetch.

No network and no writes: only the API call is stubbed, so the script proves
the selection rules — what gets picked, what gets skipped, and when the
timer fires.

Run with the ComfyUI interpreter:
  <install>\.venv\Scripts\python.exe check_schedule.py
"""

import asyncio
import importlib.util
import sys
import types
from datetime import datetime
from pathlib import Path

PKG_DIR = Path(__file__).parent

# --- a package context, without running the plugin's __init__ --------------
pkg = types.ModuleType("cph")
pkg.__path__ = [str(PKG_DIR)]
sys.modules["cph"] = pkg


def load(name):
    spec = importlib.util.spec_from_file_location(f"cph.{name}", PKG_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[f"cph.{name}"] = module
    spec.loader.exec_module(module)
    return module


config = load("config")
civitai = load("civitai")
meta = load("meta")
saver = load("saver")
scheduler = load("scheduler")

# Keep the check hermetic: no config writes, no real output directory.
config.write_config_value = lambda *a, **k: None
config.get_proxy = lambda: None
config.get_token = lambda: None
saver.output_root = lambda: Path(".")

# --- the fake API -----------------------------------------------------------
PAGES = []      # {"type", "cursor", "items", "next"}
CALLS = []      # what the scheduler asked for
SAVED = {}      # ids the index already knows


class FakeSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


async def fake_fetch_images(session, filters, token=None, with_meta=True,
                             proxy=None, prepared=None, **k):
    CALLS.append(dict(filters))
    want = filters.get("type")
    cursor = filters.get("cursor")
    for page in PAGES:
        if page["type"] == want and (page.get("cursor") or None) == (cursor or None):
            return page["items"], page.get("next"), None
    return [], None, None


civitai.new_session = lambda *a, **k: FakeSession()
civitai.fetch_images = fake_fetch_images
saver.saved_ids = lambda: dict(SAVED)

failures = 0


def check(name, actual, expected):
    global failures
    ok = actual == expected
    if not ok:
        failures += 1
    suffix = "" if ok else f"  (got {actual!r}, want {expected!r})"
    print(("  ok   " if ok else "  FAIL ") + name + suffix)


def page(kind, cursor, items, next_cursor=None):
    PAGES.append({"type": kind, "cursor": cursor, "items": items, "next": next_cursor})


def prompt_item(id_, prompt="a cat"):
    return {"id": id_, "meta": {"prompt": prompt}}


def comfy_item(id_):
    """A video whose prompt only lives inside the embedded workflow."""
    return {
        "id": id_,
        "meta": {"comfy": {"nodes": [{"type": "CLIPTextEncode", "widgets_values": ["b"]}]}},
    }


print("schedule normalisation")
check("a broken time falls back", scheduler._normalise({"time": "99:99"})["time"], "09:00")
check("the count is capped", scheduler._normalise({"count": 99999})["count"], 1000)
check("the count has a floor", scheduler._normalise({"count": 0})["count"], 1)
check("the weekday wraps", scheduler._normalise({"weekday": 9})["weekday"], 2)
check("an unknown media falls back", scheduler._normalise({"media": "audio"})["media"], "both")
check("only-prompt is on by default", scheduler._normalise({})["onlyPrompt"], True)
check("skip-saved is on by default", scheduler._normalise({})["skipSaved"], True)

print("prompt detection")
check("a plain prompt counts", meta.has_prompt({"meta": {"prompt": "a cat"}}), True)
check("a prompt in the workflow counts", meta.has_prompt(comfy_item(1)), True)
check("no metadata does not count", meta.has_prompt({"meta": {}}), False)
check("a blank prompt does not count", meta.has_prompt({"meta": {"prompt": "  "}}), False)
check("no metadata key at all", meta.has_prompt({}), False)

print("media type and thumbnail")
parsed = meta.parse_image({
    "id": 7,
    "type": "video",
    "url": "https://image.civitai.com/x/y.mp4",
    "thumbnail": {"url": "https://image.civitai.com/x/y.jpeg", "width": 720, "height": 1280},
})
check("the media type is video", parsed["mediaType"], "video")
check("the still frame is kept", parsed["thumbnail"], "https://image.civitai.com/x/y.jpeg")
check("an mp4 keeps its extension", civitai.extension_for(parsed["url"]), "mp4")

print("collection")
PAGES.clear()
CALLS.clear()
SAVED.clear()
page("image", None, [prompt_item(1), {"id": 2, "meta": {}}, comfy_item(3)], next_cursor="c1")
page("image", "c1", [prompt_item(4), prompt_item(5)])
SAVED["5"] = {"name": "5_x"}

job = scheduler.AutoFetch()
job.config = scheduler._normalise({"count": 3, "media": "image", "filters": {"sort": "Newest"}})
collected, scanned, pages = asyncio.run(job._collect(["image"]))
check("only prompt items are kept", [i["id"] for i in collected], [1, 3, 4])
check("the saved id is skipped", 5 in [i["id"] for i in collected], False)
check("what was scanned is counted", scanned, 5)
check("both pages were walked", pages, 2)
check("the cursor moved on", CALLS[1].get("cursor"), "c1")

print("one pass per media type")
PAGES.clear()
CALLS.clear()
page("image", None, [prompt_item(10)])
page("video", None, [prompt_item(11)])
job.config = scheduler._normalise({"count": 10, "media": "both"})
collected, scanned, pages = asyncio.run(job._collect(["image", "video"]))
check("both kinds arrive", [i["id"] for i in collected], [10, 11])
check("one request per kind", len(CALLS), 2)
check("the first pass asks for images", CALLS[0].get("type"), "image")
check("the second pass asks for videos", CALLS[1].get("type"), "video")

print("the timer")


class FakeDatetime(datetime):
    fixed = None

    @classmethod
    def now(cls, tz=None):
        return cls.fixed


scheduler.datetime = FakeDatetime
job = scheduler.AutoFetch()

FakeDatetime.fixed = datetime(2026, 11, 19, 8, 59)  # a Thursday
job.config = scheduler._normalise({"enabled": True, "frequency": "daily", "time": "09:00"})
check("before the time it waits", job._due(), False)

FakeDatetime.fixed = datetime(2026, 11, 19, 9, 1)
check("after the time it fires", job._due(), True)

job.config = scheduler._normalise({"enabled": False, "time": "09:00"})
check("a disabled schedule never fires", job._due(), False)

job.config = scheduler._normalise({"enabled": True, "frequency": "weekly", "weekday": 4, "time": "09:00"})
FakeDatetime.fixed = datetime(2026, 11, 19, 9, 1)   # Thursday
check("the wrong weekday waits", job._due(), False)
FakeDatetime.fixed = datetime(2026, 11, 20, 9, 1)   # Friday
check("the chosen weekday fires", job._due(), True)

job.config = scheduler._normalise({"enabled": True, "time": "09:00", "lastFiredDate": "2026-11-19"})
FakeDatetime.fixed = datetime(2026, 11, 19, 9, 30)
check("it does not fire twice in a day", job._due(), False)
check("the next run is tomorrow", job.next_run(), "2026-11-20 09:00")

print("source links")
check("the link points at the red domain",
      saver.source_page_url(149512499), "https://civitai.red/images/149512499")

print()
if failures:
    print(f"{failures} check(s) failed")
    sys.exit(1)
print("all checks passed")
