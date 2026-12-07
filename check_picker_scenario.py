"""End-to-end walk through the picker, the way the user meets it.

Simulates the real situation: ComfyUI Desktop's embedded browser and a plain
browser tab are both open, both heart-beat, and the user picks one.

Runs the real routes.py with the disk-writing sibling stubbed out, so
nothing in output/ is touched.

Run with the ComfyUI interpreter:
  <install>\\.venv\\Scripts\\python.exe check_picker_scenario.py
"""

import asyncio
import importlib.util
import json
import sys
import types
from pathlib import Path

PKG_DIR = Path(__file__).parent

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

spec = importlib.util.spec_from_file_location("cph.routes", PKG_DIR / "routes.py")
routes = importlib.util.module_from_spec(spec)
sys.modules["cph.routes"] = routes
spec.loader.exec_module(routes)


class FakeRequest:
    def __init__(self, body, query=None):
        self._body = json.dumps(body).encode("utf-8")
        self.query = query or {}

    async def read(self):
        return self._body


def push(label, source, instance, nodes=5):
    graph = {str(i): {"class_type": "SaveImage", "inputs": {}} for i in range(nodes)}
    return asyncio.run(
        routes.post_workflow(
            FakeRequest({
                "workflow": graph,
                "label": label,
                "path": f"workflows/{label}.json",
                "source": source,
                "instance": instance,
            })
        )
    )


def beat(instance, label, source="浏览器"):
    """The 1.5s poll the page extension already makes."""
    return asyncio.run(
        routes.get_selection(
            FakeRequest({}, {
                "instance": instance,
                "label": label,
                "path": "",
                "source": source,
            })
        )
    )


def select(instance):
    return asyncio.run(routes.post_workflow_select(FakeRequest({"instance": instance})))


def state():
    return json.loads(asyncio.run(routes.get_workflow(None)).body.decode("utf-8"))


print("== Desktop 与浏览器同时开着 ==")
push("CPH-moss", "ComfyUI Desktop", "50y4", 23)
push("cph-krea2", "浏览器", "ejey", 27)
for _ in range(3):
    beat("50y4", "CPH-moss", "ComfyUI Desktop")
    beat("ejey", "cph-krea2", "浏览器")

snap = state()
for item in snap["instances"]:
    print(
        f"  {item['instance']}  《{item['label']}》  {item['source']}  "
        f"{item['nodes']} 节点  selected={item['selected']}"
    )
print("  当前：", snap["meta"]["label"], "/", snap["meta"]["instance"])
print()

print("== 用户选了浏览器的 ==")
snap = json.loads(select("ejey").body.decode("utf-8"))
print("  当前：", snap["meta"]["label"], "/", snap["meta"]["instance"], " selected=", snap["selected"])
print()

print("== 另一个前端继续心跳，不该抢 ==")
beat("50y4", "CPH-moss", "ComfyUI Desktop")
snap = state()
print("  当前仍是：", snap["meta"]["label"], "/", snap["meta"]["instance"])
print()

print("== 空标签的心跳不能抹掉已知的名字 ==")
beat("50y4", "", "ComfyUI Desktop")
snap = state()
item = [i for i in snap["instances"] if i["instance"] == "50y4"][0]
print("  50y4 的名字仍是：", repr(item["label"]))
print()

print("== 回到自动模式 ==")
snap = json.loads(select("").body.decode("utf-8"))
print("  当前：", snap["meta"]["label"], "/", snap["meta"]["instance"], " selected=", repr(snap["selected"]))
