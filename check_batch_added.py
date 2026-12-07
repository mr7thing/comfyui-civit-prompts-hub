"""Offline check for the batch runner's "how many did it actually take" count.

Runs the real batch.py with the disk-writing siblings stubbed out, so nothing
in output/ is touched.

Run with the ComfyUI interpreter:
  <install>\\.venv\\Scripts\\python.exe check_batch_added.py
"""

import asyncio
import importlib.util
import sys
import types
from pathlib import Path

PKG_DIR = Path(__file__).parent

# --- stub the two siblings that touch the disk ------------------------------
pkg = types.ModuleType("cph")
pkg.__path__ = [str(PKG_DIR)]
sys.modules["cph"] = pkg

batchstate = types.ModuleType("cph.batchstate")
batchstate.save = lambda *a, **k: True
batchstate.clear = lambda *a, **k: None
batchstate.save_graph = lambda *a, **k: True
batchstate.clear_interrupted = lambda *a, **k: None
batchstate.load = lambda: None
batchstate.load_interrupted = lambda: None
batchstate.load_interrupted_graph = lambda: None
batchstate.pending_entries = lambda state: []
batchstate.adopt_interrupted = lambda: False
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

WORKFLOW = {"1": {"class_type": "SaveImage", "inputs": {"filename_prefix": "x"}}}


def entries(*ids):
    return [{"id": i, "name": str(i), "prompt": "a cat", "negative": ""} for i in ids]


def start(runner, items, options=None):
    options = {"autoStart": False, "skipExisting": True, **(options or {})}
    return asyncio.run(runner.start(items, options, WORKFLOW, {"label": "wf.json"}))


failures = 0


def check(name, actual, expected):
    global failures
    ok = actual == expected
    if not ok:
        failures += 1
    print(f"  {'ok  ' if ok else 'FAIL'} {name}: {actual!r}" + ("" if ok else f" (期望 {expected!r})"))


# 1. 全新的一批：全部收下
PAIRS.clear()
runner = batch.BatchRunner()
state = start(runner, entries(1, 2, 3))
check("全新批次 added", state["added"], 3)
check("全新批次 pending", state["pending"], 3)

# 2. 同一变体下已经生成过：后端全部跳过，added 必须是 0
PAIRS.clear()
PAIRS.append({"id": 1, "variant": "wf.json", "runId": "old"})
PAIRS.append({"id": 2, "variant": "wf.json", "runId": "old"})
runner = batch.BatchRunner()
state = start(runner, entries(1, 2, 3))
check("已生成过的条目被跳过 added", state["added"], 1)
check("已生成过的条目被跳过 pending", state["pending"], 1)
check("跳过原因写进了日志", any("跳过 2 条" in line["text"] for line in state["log"]), True)

# 3. 换个变体：同样的源图必须照跑（跨模型对比的前提）
PAIRS.clear()
PAIRS.append({"id": 1, "variant": "另一个模型", "runId": "old"})
runner = batch.BatchRunner()
state = start(runner, entries(1, 2), {"variant": "wf.json"})
check("换变体后照跑 added", state["added"], 2)

# 4. 没有 prompt 的条目不算数
PAIRS.clear()
runner = batch.BatchRunner()
state = start(runner, [{"id": 9, "prompt": "   "}, {"id": 10, "prompt": "ok"}])
check("没有 prompt 的条目被跳过 added", state["added"], 1)

print("\n全部通过" if not failures else f"\n{failures} 项失败")
sys.exit(1 if failures else 0)
