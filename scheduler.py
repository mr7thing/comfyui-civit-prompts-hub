"""Scheduled pulling of Civitai material.

The job lives inside the ComfyUI process: the panel writes a schedule and a
small task on ComfyUI's event loop fires it. No extra process, no Windows
scheduled task, no cron — but ComfyUI has to be running when the time comes.

What a run does: page through the images API under the stored filter, keep
the items that carry a prompt and were not saved before, then write them to
disk the same way the panel's "保存所选" does — the media file, the embedded
workflow, the metadata, and a line in the index that carries the prompt and
the source link.
"""

import asyncio
import re
import time
from datetime import datetime, timedelta

from . import civitai, config, meta, saver

CHECK_INTERVAL = 30          # seconds between "is it due?" checks
PAGE_LIMIT = 200             # the API refuses more than 200 items per request
MAX_PAGES = 40               # a stop for a filter that matches almost nothing
DEFAULT_COUNT = 100
MAX_LOG_LINES = 200
LOG_TAIL = 60

WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def _normalise(raw):
    """Turn whatever the panel sent into a schedule that is safe to run."""
    raw = raw or {}

    frequency = "weekly" if str(raw.get("frequency") or "").lower() == "weekly" else "daily"

    time_text = str(raw.get("time") or "09:00").strip()
    hour = minute = None
    if re.match(r"^\d{1,2}:\d{2}$", time_text):
        raw_hour, raw_minute = (int(part) for part in time_text.split(":"))
        # An impossible time is a typo, not a schedule: fall back instead of
        # silently moving it to a moment the user never asked for.
        if 0 <= raw_hour <= 23 and 0 <= raw_minute <= 59:
            hour, minute = raw_hour, raw_minute
    if hour is None:
        hour, minute = 9, 0
    time_text = f"{hour:02d}:{minute:02d}"

    try:
        weekday = int(raw.get("weekday") or 0) % 7
    except (TypeError, ValueError):
        weekday = 0

    if raw.get("count") in (None, ""):
        count = DEFAULT_COUNT
    else:
        try:
            count = int(raw.get("count"))
        except (TypeError, ValueError):
            count = DEFAULT_COUNT
    # Asking for zero is not the same as asking for the default: clamp it to
    # one instead of quietly pulling a hundred.
    count = max(1, min(1000, count))

    media = str(raw.get("media") or "both").lower()
    if media not in ("image", "video", "both"):
        media = "both"

    filters = raw.get("filters") or {}
    if not isinstance(filters, dict):
        filters = {}

    return {
        "enabled": bool(raw.get("enabled")),
        "frequency": frequency,
        "weekday": weekday,
        "time": time_text,
        "count": count,
        "media": media,
        "onlyPrompt": raw.get("onlyPrompt", True) is not False,
        "skipSaved": raw.get("skipSaved", True) is not False,
        "filters": filters,
        # Written when a scheduled run fires, so a restart in the same hour
        # does not run the job a second time.
        "lastFiredDate": str(raw.get("lastFiredDate") or ""),
    }


class AutoFetch:
    """The timer and the job it fires."""

    def __init__(self):
        self.config = _normalise(config.load_config().get("auto_fetch"))
        self.state = {
            "running": False,
            "lastRun": "",
            "lastResult": {},
            "log": [],
        }
        self._task = None

    # ------------------------------------------------------------------ #
    # configuration                                                      #
    # ------------------------------------------------------------------ #

    def save_config(self, raw):
        """Store a new schedule and return the normalised version of it."""
        merged = dict(self.config)
        merged.update(raw or {})
        self.config = _normalise(merged)
        config.write_config_value("auto_fetch", self.config)
        return self.config

    # ------------------------------------------------------------------ #
    # the timer                                                          #
    # ------------------------------------------------------------------ #

    def start(self):
        """Hook the timer onto ComfyUI's event loop.

        The plugin is imported while that loop is running, so a task created
        here keeps running for as long as ComfyUI is up.
        """
        if self._task is None or self._task.done():
            try:
                self._task = asyncio.get_running_loop().create_task(self._watch())
            except RuntimeError:
                # No running loop: the package was imported outside ComfyUI.
                self._task = None
        return self._task

    async def _watch(self):
        while True:
            try:
                await asyncio.sleep(CHECK_INTERVAL)
                if self._due():
                    self._mark_fired()
                    await self.run(trigger="定时")
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # a broken timer must not kill ComfyUI
                self._log(f"定时检查出错：{exc}", "err")

    def _due(self):
        """Is the schedule due right now?"""
        cfg = self.config
        if not cfg.get("enabled"):
            return False

        now = datetime.now()
        if cfg["frequency"] == "weekly" and now.weekday() != cfg["weekday"]:
            return False

        hour, minute = (int(part) for part in cfg["time"].split(":"))
        if now.hour * 60 + now.minute < hour * 60 + minute:
            return False

        return cfg.get("lastFiredDate") != now.strftime("%Y-%m-%d")

    def _mark_fired(self):
        self.config["lastFiredDate"] = datetime.now().strftime("%Y-%m-%d")
        config.write_config_value("auto_fetch", self.config)

    def next_run(self):
        """When the schedule fires next, as a readable stamp."""
        cfg = self.config
        if not cfg.get("enabled"):
            return ""

        hour, minute = (int(part) for part in cfg["time"].split(":"))
        now = datetime.now()
        candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)

        if cfg["frequency"] == "daily":
            if candidate <= now or cfg.get("lastFiredDate") == now.strftime("%Y-%m-%d"):
                candidate += timedelta(days=1)
        else:
            candidate += timedelta(days=(cfg["weekday"] - candidate.weekday()) % 7)
            if candidate <= now or cfg.get("lastFiredDate") == candidate.strftime("%Y-%m-%d"):
                candidate += timedelta(days=7)

        return candidate.strftime("%Y-%m-%d %H:%M")

    def trigger(self):
        """Start a run right now; the panel polls the status afterwards."""
        if self.state["running"]:
            return False
        try:
            asyncio.get_running_loop().create_task(self.run(trigger="手动"))
        except RuntimeError:
            return False
        return True

    # ------------------------------------------------------------------ #
    # the job                                                            #
    # ------------------------------------------------------------------ #

    def describe(self):
        cfg = self.config
        media = {"image": "图片", "video": "视频", "both": "图片+视频"}[cfg["media"]]
        when = (
            f"每天 {cfg['time']}"
            if cfg["frequency"] == "daily"
            else f"每{['一','二','三','四','五','六','日'][cfg['weekday']]} {cfg['time']}"
        )
        extras = []
        if cfg["onlyPrompt"]:
            extras.append("只抓有 prompt 的")
        if cfg["skipSaved"]:
            extras.append("跳过已保存的")
        tail = (" · " + " · ".join(extras)) if extras else ""
        return f"{when} · {cfg['count']} 条 · {media}{tail}"

    async def _collect(self, types):
        """Page through the API until enough usable items are gathered."""
        cfg = self.config
        proxy = config.get_proxy()
        token = config.get_token()
        saved = set(saver.saved_ids()) if cfg["skipSaved"] else set()

        collected = []
        scanned = 0
        pages = 0

        async with civitai.new_session() as session:
            for media_type in types:
                filters = dict(cfg["filters"])
                # Names were resolved to ids when the schedule was saved; a
                # leftover name would silently do nothing.
                filters.pop("tagNames", None)
                filters.pop("page", None)
                filters["type"] = media_type
                filters["limit"] = PAGE_LIMIT

                cursor = None
                while len(collected) < cfg["count"] and pages < MAX_PAGES:
                    page_filters = dict(filters)
                    if cursor:
                        page_filters["cursor"] = cursor

                    params = civitai.build_params(page_filters, with_meta=True)
                    items, next_cursor, _ = await civitai.fetch_images(
                        session,
                        page_filters,
                        token=token,
                        with_meta=True,
                        proxy=proxy,
                        prepared=params,
                    )
                    pages += 1
                    scanned += len(items)

                    for item in items:
                        if cfg["onlyPrompt"] and not meta.has_prompt(item):
                            continue
                        if str(item.get("id")) in saved:
                            continue
                        collected.append(item)
                        if len(collected) >= cfg["count"]:
                            break

                    if not next_cursor:
                        break
                    cursor = next_cursor

        return collected, scanned, pages

    async def run(self, trigger="手动"):
        """Pull, save, and report. Never raises: the timer must survive."""
        if self.state["running"]:
            return {"started": False, "reason": "已经在跑了"}

        self.state["running"] = True
        self._log(f"开始执行（{trigger}）：{self.describe()}")
        started = time.time()
        result = {}

        try:
            types = (
                ["image", "video"]
                if self.config["media"] == "both"
                else [self.config["media"]]
            )
            collected, scanned, pages = await self._collect(types)
            self._log(f"筛出 {len(collected)} 条（扫过 {scanned} 条，{pages} 页）")

            if not collected:
                self._log("没有符合条件的内容，本次不落盘", "warn")
                result = {"collected": 0, "scanned": scanned, "saved": 0}
            else:
                run_id = "auto_" + saver.new_run_id()
                saved = await saver.save_items(
                    collected,
                    {"image": True, "workflow": True, "meta": True, "manifest": True},
                    run_id=run_id,
                    token=config.get_token(),
                    proxy=config.get_proxy(),
                )
                entries = saved.get("entries") or []
                errors = saved.get("errors") or []
                self._log(
                    f"已保存 {len(entries)} 条到 {saved.get('dir')}（失败 {len(errors)} 条）"
                )
                result = {
                    "collected": len(collected),
                    "scanned": scanned,
                    "saved": len(entries),
                    "errors": len(errors),
                    "dir": saved.get("dir"),
                    "runId": saved.get("run_id"),
                }

            self.state["lastRun"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        except Exception as exc:
            self._log(f"执行失败：{exc}", "err")
            result = {"error": str(exc)}
        finally:
            self.state["running"] = False
            self.state["lastResult"] = result
            self._log(f"本次用时 {time.time() - started:.0f} 秒")

        return result

    # ------------------------------------------------------------------ #
    # reporting                                                          #
    # ------------------------------------------------------------------ #

    def _log(self, text, kind=""):
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = f"{stamp}  {text}"
        self.state["log"].append(line)
        del self.state["log"][:-MAX_LOG_LINES]

        # The log also goes to disk, so a run that happened while nobody had
        # the panel open can still be explained afterwards.
        try:
            path = saver.output_root() / saver.RUN_PREFIX / "auto_fetch.log"
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError:
            pass

    def status(self):
        return {
            "config": self.config,
            "running": self.state["running"],
            "lastRun": self.state["lastRun"],
            "lastResult": self.state["lastResult"],
            "nextRun": self.next_run(),
            "describe": self.describe(),
            "log": self.state["log"][-LOG_TAIL:],
        }


auto_fetch = AutoFetch()
