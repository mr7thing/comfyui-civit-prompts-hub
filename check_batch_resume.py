"""Offline check for the interrupted-batch reminder ("接着跑" / "丢弃这批").

The user's complaint: "the persisted task reminder shows up, and neither of
the two buttons works."

Two separate things have to hold for the reminder to be usable:

  * the panel must actually hide the box once the leftover is handled (that
    was a CSS bug: .resume-box set "display: flex", which beats the browser's
    own hidden rule, so the box stayed on screen forever and every click on
    it looked like a no-op -- checked in the browser)
  * the backend flow must work: a resume has to pick the batch up, a discard
    has to make the reminder disappear, and a resume without the frozen
    workflow must fail *without* destroying the only copy of what is left

Runs the real batch.py against an in-memory batchstate, so nothing in
output/ is touched and no prompt is submitted to ComfyUI.

Run with the ComfyUI interpreter:
  <install>\\.venv\\Scripts\\python.exe check_batch_resume.py
"""

import asyncio
import importlib.util
import sys
import types
from pathlib import Path

PKG_DIR = Path(__file__).parent

# --- stub the siblings that touch the disk ---------------------------------
pkg = types.ModuleType("cph")
pkg.__path__ = [str(PKG_DIR)]
sys.modules["cph"] = pkg

# The two slots the real batchstate keeps, in memory.
STORE = {
    "live": None,
    "live_graph": None,
    "interrupted": None,
    "interrupted_graph": None,
}


def _promote_interrupted():
    """Move the leftover into the live slot, like the real one does."""
    state = STORE["interrupted"]
    if state is None:
        return None
    STORE["live"] = state
    STORE["live_graph"] = STORE["interrupted_graph"]
    STORE["interrupted"] = None
    STORE["interrupted_graph"] = None
    return state


def _clear_interrupted():
    STORE["interrupted"] = None
    STORE["interrupted_graph"] = None


batchstate = types.ModuleType("cph.batchstate")
batchstate.save = lambda state: STORE.__setitem__("live", state) or True
batchstate.clear = lambda: (STORE.__setitem__("live", None), STORE.__setitem__("live_graph", None))
batchstate.save_graph = lambda graph, meta=None: STORE.__setitem__(
    "live_graph", {"graph": graph, "meta": meta or {}}
) or True
batchstate.clear_interrupted = _clear_interrupted
batchstate.load = lambda: STORE["live"]
batchstate.load_graph = lambda: STORE["live_graph"]
batchstate.load_interrupted = lambda: STORE["interrupted"]
batchstate.load_interrupted_graph = lambda: STORE["interrupted_graph"]
batchstate.pending_entries = lambda state: list((state or {}).get("pending") or []) + list(
    (state or {}).get("inflight") or []
)
batchstate.adopt_interrupted = lambda: False
batchstate.promote_interrupted = _promote_interrupted
sys.modules["cph.batchstate"] = batchstate

PAIRS = []  # filled per case

saver = types.ModuleType("cph.saver")
saver.output_root = lambda: Path(".")
saver.RUN_PREFIX = "civitai"
saver.read_pairs = lambda: list(PAIRS)
saver.variant_label = lambda label, override: (override or label or "default")
saver.append_pair = lambda *a, **k: None
sys.modules["cph.saver"] = saver

spec = importlib.util.spec_from_file_location("cph.batch", PKG_DIR / "batch.py")
batch = importlib.util.module_from_spec(spec)
sys.modules["cph.batch"] = batch
spec.loader.exec_module(batch)


def graph():
    return {"1": {"class_type": "SaveImage", "inputs": {"filename_prefix": "x"}}}


def entry(i):
    return {"id": i, "name": str(i), "prompt": "a cat", "negative": ""}


def seed_interrupted(run_id="r1", ids=(1, 2), with_graph=True, done=3):
    """Put a leftover batch into the interrupted slot, the way a crash does."""
    # A fresh scenario: the live slot starts empty, like after a restart.
    STORE["live"] = None
    STORE["live_graph"] = None
    STORE["interrupted"] = {
        "runId": run_id,
        "variant": "wf",
        "workflowLabel": "wf",
        "options": {"depth": 5},
        "pending": [entry(i) for i in ids],
        "inflight": [],
        "done": done,
        "failed": 0,
        "updatedAt": "2026-11-22 10:00:00",
    }
    STORE["interrupted_graph"] = (
        {"graph": graph(), "meta": {"label": "wf", "source": "浏览器"}} if with_graph else None
    )


def new_runner():
    runner = batch.BatchRunner()
    # The real runner would start submitting to ComfyUI; this check must not.
    runner._ensure_task = lambda: None
    return runner


failures = 0


def check(name, actual, expected):
    global failures
    ok = actual == expected
    if not ok:
        failures += 1
    print(
        f"  {'ok  ' if ok else 'FAIL'} {name}: {actual!r}"
        + ("" if ok else f" (期望 {expected!r})")
    )


# 1. 有 leftover 时，面板能看到提醒
PAIRS.clear()
seed_interrupted()
runner = new_runner()
summary = runner.interrupted_summary()
check("提醒显示待跑条数", summary["waiting"], 2)
check("提醒显示已完成条数", summary["done"], 3)
check("提醒带上变体", summary["variant"], "wf")

# 2. 接着跑：把批次接回来，提醒随之消失
state = asyncio.run(runner.resume())
check("接上后待发 2 条", state["pending"], 2)
check("接上后变体还在", state["variant"], "wf")
check("接上后工作流还在", state["workflowMeta"]["label"], "wf")
check("接上后开始接收新条目", state["accepting"], True)
text = " ".join(line["text"] for line in state["log"])
check("日志写了接上", "接上上次中断的批次" in text, True)
check("接上后提醒消失", runner.interrupted_summary(), None)
check("记录搬进了 live 槽", STORE["live"] is not None, True)

# 3. 冻结工作流缺失：必须报错，而且不能把记录弄丢
seed_interrupted(with_graph=False)
runner = new_runner()
try:
    asyncio.run(runner.resume())
    check("缺工作流时报错", "no error", "ValueError")
except ValueError as exc:
    check("缺工作流时报错", "冻结的工作流" in str(exc), True)
check("报错后记录还在", STORE["interrupted"] is not None, True)
check("报错后没有搬走记录", STORE["live"], None)

# 4. 丢弃这批：提醒消失，记录清掉
seed_interrupted()
runner = new_runner()
state = asyncio.run(runner.discard())
check("丢弃后提醒消失", runner.interrupted_summary(), None)
check("丢弃后记录没了", STORE["interrupted"], None)
check("丢弃后工作流也没了", STORE["interrupted_graph"], None)

# 5. 恢复时，这一批已经跑完的 ID 不再跑一遍
PAIRS.clear()
PAIRS.append({"id": 1, "variant": "wf", "runId": "r1"})
seed_interrupted(run_id="r1", ids=(1, 2))
runner = new_runner()
state = asyncio.run(runner.resume())
check("同批次已完成的被跳过", state["pending"], 1)

# 6. 别的模型跑过的同一张源图，恢复时照跑（跨模型对比的前提）
PAIRS.clear()
PAIRS.append({"id": 1, "variant": "other", "runId": "other-run"})
seed_interrupted(run_id="r1", ids=(1, 2))
runner = new_runner()
state = asyncio.run(runner.resume())
check("别的批次的同一张照跑", state["pending"], 2)

print("\n全部通过" if not failures else f"\n{failures} 项失败")
sys.exit(1 if failures else 0)
