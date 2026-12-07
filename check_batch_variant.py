"""Offline check for the dedupe rules and the variant that follows the workflow.

The user's complaint: "I removed every dedupe switch, wanted to run the same
batch of selected images through another workflow, and everything was skipped."

The cause: the "already produced" check is per variant, and the variant was
frozen when the batch started. Switching the workflow in the panel did not
move the variant, so the old variant's records blocked the new run.

Runs the real batch.py with the disk-writing siblings stubbed out, so nothing
in output/ is touched.

Run with the ComfyUI interpreter:
  <install>\\.venv\\Scripts\\python.exe check_batch_variant.py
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


def workflow(nodes=1):
    return {
        str(i): {"class_type": "SaveImage", "inputs": {"filename_prefix": "x"}}
        for i in range(nodes)
    }


def entries(*ids):
    return [{"id": i, "name": str(i), "prompt": "a cat", "negative": ""} for i in ids]


def start(runner, items, options=None, label="wf.json", graph=None):
    options = {"autoStart": False, "skipExisting": True, **(options or {})}
    return asyncio.run(
        runner.start(items, options, graph or workflow(), {"label": label})
    )


def add(runner, items, options=None, label="wf.json", graph=None):
    options = {"skipExisting": True, **(options or {})}
    return asyncio.run(
        runner.add(items, options, graph or workflow(), {"label": label})
    )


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


# 1. 同一个工作流：已经生成过的被跳过
PAIRS.clear()
PAIRS.append({"id": 1, "variant": "wf.json", "runId": "old"})
runner = batch.BatchRunner()
state = start(runner, entries(1, 2, 3))
check("同变体下已生成过的被跳过", state["added"], 2)
check("跳过的条数单独报出来", state["skipped"]["done"], 1)

# 2. 换个工作流跑同一批：必须照跑（用户报告的问题）
PAIRS.clear()
PAIRS.append({"id": 1, "variant": "wf.json", "runId": "old"})
PAIRS.append({"id": 2, "variant": "wf.json", "runId": "old"})
runner = batch.BatchRunner()
state = start(runner, entries(1, 2, 3), label="other.json")
check("换工作流后同批照跑", state["added"], 3)
check("换工作流后没有已生成过的跳过", state["skipped"]["done"], 0)
check("变体跟着工作流走", state["variant"], "other.json")

# 3. 批次运行中换工作流再追加：变体必须跟着换
PAIRS.clear()
PAIRS.append({"id": 1, "variant": "wf.json", "runId": "old"})
runner = batch.BatchRunner()
start(runner, entries(1, 2, 3), label="wf.json")
state = add(runner, entries(1, 2, 3), label="other.json")
check("追加时换工作流后照跑", state["added"], 3)
check("追加后变体是新的", state["variant"], "other.json")
check("追加后没有已生成过的跳过", state["skipped"]["done"], 0)

# 4. 变体没变时，已生成过的照旧跳过
PAIRS.clear()
PAIRS.append({"id": 1, "variant": "wf.json", "runId": "old"})
runner = batch.BatchRunner()
start(runner, entries(1, 2, 3), label="wf.json")
state = add(runner, entries(1, 2, 3), label="wf.json")
check("同一个工作流仍然跳过", state["added"], 2)
check("同工作流跳过了 1 条", state["skipped"]["done"], 1)

# 5. 手动指定的变体优先于工作流名
PAIRS.clear()
PAIRS.append({"id": 1, "variant": "我的变体", "runId": "old"})
runner = batch.BatchRunner()
state = start(runner, entries(1, 2), {"variant": "我的变体"}, label="wf.json")
check("手动变体优先", state["variant"], "我的变体")
check("手动变体下已生成过的被跳过", state["added"], 1)

# 6. 取消"跳过已生成过的"开关：一条都不该因为历史被跳过
PAIRS.clear()
PAIRS.append({"id": 1, "variant": "wf.json", "runId": "old"})
runner = batch.BatchRunner()
state = start(runner, entries(1, 2, 3), {"skipExisting": False})
check("关掉开关后全部收下", state["added"], 3)
check("关掉开关后没有已生成过的跳过", state["skipped"]["done"], 0)

# 7. 没有 prompt 的和已生成过的分开计数
PAIRS.clear()
PAIRS.append({"id": 1, "variant": "wf.json", "runId": "old"})
runner = batch.BatchRunner()
state = start(runner, [
    {"id": 1, "prompt": "a cat"},
    {"id": 2, "prompt": "  "},
    {"id": 3, "prompt": "a dog"},
])
check("混合情况下收下 1 条", state["added"], 1)
check("没有 prompt 的单独计数", state["skipped"]["noPrompt"], 1)
check("已生成过的单独计数", state["skipped"]["done"], 1)

# 8. 日志说清当前工作流和变体
PAIRS.clear()
runner = batch.BatchRunner()
state = start(runner, entries(1), label="CPH-moss.json")
text = " ".join(line["text"] for line in state["log"])
check("日志写了工作流名", "CPH-moss.json" in text, True)
check("日志写了变体", "变体" in text, True)

# 9. 换工作流时日志说了
PAIRS.clear()
runner = batch.BatchRunner()
start(runner, entries(1), label="wf.json")
state = add(runner, entries(2), label="other.json")
text = " ".join(line["text"] for line in state["log"])
check("日志说了工作流切换", "工作流切换" in text, True)
check("日志说了变体切换", "变体切换" in text, True)

print("\n全部通过" if not failures else f"\n{failures} 项失败")
sys.exit(1 if failures else 0)
