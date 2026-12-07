"""Offline check for the workflow picker: several frontends, several tabs, picking one.

Runs the real routes.py (no server, no routes registered) with the
disk-writing sibling stubbed out, so nothing in output/ is touched.

Run with the ComfyUI interpreter:
  <install>\\.venv\\Scripts\\python.exe check_workflow_select.py
"""

import asyncio
import importlib.util
import json
import sys
import types
from pathlib import Path

PKG_DIR = Path(__file__).parent

# --- stub the module that writes to disk ------------------------------------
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


def push(label, source, instance, nodes=1, path=None, with_cph=False):
    graph = {str(i): {"class_type": "SaveImage", "inputs": {}} for i in range(nodes)}
    if with_cph:
        graph["cph"] = {"class_type": "CivitPromptList", "inputs": {}}
    return asyncio.run(
        routes.post_workflow(
            FakeRequest(
                {
                    "workflow": graph,
                    "label": label,
                    "path": path if path is not None else f"workflows/{label}.json",
                    "source": source,
                    "instance": instance,
                }
            )
        )
    )


def heartbeat(instance, label="", source="浏览器", path=""):
    """The 1.5s poll the page extension already makes."""
    return asyncio.run(
        routes.get_selection(
            FakeRequest({}, query={
                "instance": instance,
                "label": label,
                "path": path,
                "source": source,
            })
        )
    )


def select(key):
    return asyncio.run(routes.post_workflow_select(FakeRequest({"key": key})))


def body_of(response):
    return json.loads(response.body.decode("utf-8"))


def keys(state):
    return [item["key"] for item in state["instances"]]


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


# 1. 两个前端先后推图
push("CPH-moss", "ComfyUI Desktop", "aaa", nodes=23)
push("cph-krea2", "浏览器", "bbb", nodes=27)
state = body_of(asyncio.run(routes.get_workflow(None)))
check("列表里有两个工作流", len(state["instances"]), 2)
check("自动模式用最后推的那份", state["meta"]["label"], "cph-krea2")
check("当前就是那一份", state["meta"]["instance"], "bbb")

# 2. 选了 aaa 之后，当前就换成 aaa
state = body_of(select("aaa|workflows/CPH-moss.json"))
check("选中后当前是 aaa", state["meta"]["instance"], "aaa")
check("选中后标签是 aaa 的", state["meta"]["label"], "CPH-moss")
check("选中后图是 aaa 的", len(state["workflow"]), 23)
check("selected 记下来了", state["selected"], "aaa|workflows/CPH-moss.json")

# 3. 选完之后，别人再推图也不能抢走当前选择
push("第三个", "浏览器", "ccc", nodes=5)
state = body_of(asyncio.run(routes.get_workflow(None)))
check("别人推图不抢选择", state["meta"]["instance"], "aaa")
check("当前还是 aaa 的标签", state["meta"]["label"], "CPH-moss")
check("三个工作流都在列表里", len(state["instances"]), 3)

# 4. 回到自动模式
state = body_of(select(""))
check("回到自动模式", state["selected"], "")
check("自动模式用最新推的那份", state["meta"]["instance"], "ccc")

# 5. 选一个已经不在的 → 明确报错，不静默
routes._state["instances"].pop("aaa", None)
res = select("aaa|workflows/CPH-moss.json")
check("选不存在的实例要报错", res.status, 404)

# 6. 列表里不能带整张图（那是几十到几百 KB）
state = body_of(asyncio.run(routes.get_workflow(None)))
check("实例列表不带图", any("workflow" in item for item in state["instances"]), False)

# 7. 同一个窗口里的另一个 tab 也要在列表里
push("CPH-moss", "ComfyUI Desktop", "aaa", nodes=23,
     path="workflows/CPH-moss.json")
push("第二个流", "ComfyUI Desktop", "aaa", nodes=11,
     path="workflows/second.json")
state = body_of(asyncio.run(routes.get_workflow(None)))
check("同窗口两个 tab 都在列表里",
      "aaa|workflows/CPH-moss.json" in keys(state)
      and "aaa|workflows/second.json" in keys(state), True)

# 8. 选中同窗口的另一个 tab
state = body_of(select("aaa|workflows/second.json"))
check("切到同窗口另一个 tab", state["meta"]["label"], "第二个流")
check("切过去后图也是那张", len(state["workflow"]), 11)
check("切过去后路径也是那张", state["meta"]["path"], "workflows/second.json")

# 9. 自动模式下，最后改过图的那份胜出
# 先回到自动模式，否则"选中的优先"会让这次推送只记录不换当前。
select("")
push("第三个流", "浏览器", "zzz", nodes=9, path="workflows/third.json")
state = body_of(asyncio.run(routes.get_workflow(None)))
check("自动模式用最后改过图的", state["meta"]["label"], "第三个流")

# 9b. 选中了之后，前端推别的图也不抢：选中才是"当前使用"的含义
select("zzz|workflows/third.json")
push("抢镜的", "浏览器", "yyy", nodes=3, path="workflows/steal.json")
state = body_of(asyncio.run(routes.get_workflow(None)))
check("选中的不被人抢走", state["meta"]["label"], "第三个流")
check("抢镜的那份只是进了列表",
      "yyy|workflows/steal.json" in keys(state), True)
select("")

# 10. 心跳：前端只说"我还在"，不推图
before = body_of(asyncio.run(routes.get_workflow(None)))
heartbeat("ddd2", "心跳测试", path="workflows/beat.json")
after = body_of(asyncio.run(routes.get_workflow(None)))
check("心跳后还在列表里", "ddd2" in [i["instance"] for i in after["instances"]], True)
check("心跳不换当前工作流", after["meta"]["instance"], before["meta"]["instance"])

# 11. 心跳保活：一直心跳的实例不会被 TTL 清掉
routes._state["instances"]["ddd2"]["updated"] = routes.time.time() - 10000
heartbeat("ddd2", "心跳测试", path="workflows/beat.json")
state = body_of(asyncio.run(routes.get_workflow(None)))
check("心跳过期的实例还活着", "ddd2" in [i["instance"] for i in state["instances"]], True)

# 12. 真的不再说话的实例会被清掉
routes._state["instances"]["bbb"]["updated"] = routes.time.time() - 10000
state = body_of(asyncio.run(routes.get_workflow(None)))
check("不说话的实例被清掉", "bbb" in [i["instance"] for i in state["instances"]], False)

# 13. 保存选区不会把工作流的更新时间冲掉
push("年龄测试", "浏览器", "ggg", nodes=2, path="workflows/age.json")
age_before = body_of(asyncio.run(routes.get_workflow(None)))["age"]
routes.time.sleep(1.1)
asyncio.run(routes.post_selection(FakeRequest({"items": [{"id": 1}]})))
age_after = body_of(asyncio.run(routes.get_workflow(None)))["age"]
check("保存选区不重置工作流年龄", age_after > age_before, True)

# 14. 选中的工作流消失 → 自动回落
select("zzz|workflows/third.json")
routes._state["instances"]["zzz"]["updated"] = routes.time.time() - 10000
state = body_of(asyncio.run(routes.get_workflow(None)))
check("选中的没了就回到自动模式", state["selected"], "")

# 15. 有没有 CPH 节点：批量要靠它注入 prompt，面板得提前说出来
push("带节点的", "浏览器", "ccc1", nodes=3, path="workflows/withcph.json", with_cph=True)
push("没节点的", "浏览器", "ccc2", nodes=3, path="workflows/nocph.json")
state = body_of(asyncio.run(routes.get_workflow(None)))
by_key = {item["key"]: item for item in state["instances"]}
check(
    "含 CPH 节点的工作流被认出来",
    by_key.get("ccc1|workflows/withcph.json", {}).get("hasCph"),
    True,
)
check(
    "不含 CPH 节点的工作流也被认出来",
    by_key.get("ccc2|workflows/nocph.json", {}).get("hasCph"),
    False,
)
check(
    "还没同步图的条目不算有 CPH 节点",
    [i["hasCph"] for i in state["instances"] if not i["hasGraph"]],
    [False] * len([i for i in state["instances"] if not i["hasGraph"]]),
)

print("\n全部通过" if not failures else f"\n{failures} 项失败")
sys.exit(1 if failures else 0)
