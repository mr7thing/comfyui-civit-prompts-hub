"""Server-side batch runner.

Pacing lives here rather than in the panel, because browsers throttle and
eventually freeze timers on hidden tabs: a queue driven by setInterval in the
page would stall the moment you switch to ComfyUI to watch the progress. The
panel now only submits the plan and displays the state.

The runner lives inside the ComfyUI process and talks to ComfyUI's own REST
API on loopback, so it needs no extra process and no port.
"""

import asyncio
import copy
import json
import time
from collections import deque

import aiohttp

from . import batchstate, saver

COMFY = "http://127.0.0.1:8188"
POLL_INTERVAL = 1.0
IDLE_INTERVAL = 4.0
LOG_LIMIT = 200

SEED_KEYS = ("seed", "noise_seed")
IMAGE_TAIL_TYPES = frozenset({
    "VAEDecode", "VAEDecodeTiled", "ImageScale", "ImageUpscaleWithModel", "ImageBatch",
})


def _is_link(value):
    """A ComfyUI link is [node_id, slot]; a literal value is anything else."""
    return (
        isinstance(value, (list, tuple))
        and len(value) == 2
        and str(value[0]).lstrip("-").isdigit()
    )


def _looks_like_saver(node):
    """Custom save nodes are everywhere, so judge on behaviour, not on name."""
    node_type = node.get("class_type") or ""
    inputs = node.get("inputs") or {}
    return (
        isinstance(inputs.get("filename_prefix"), str)
        or node_type.startswith("Save")
        or "Save" in node_type
        or "Write" in node_type
    )


def find_save_nodes(workflow):
    """Nodes that write the finished image to disk.

    Walking the graph beats matching class_type "SaveImage", which misses every
    custom save node: start from the image tail (VAEDecode and friends) and look
    at whatever consumes it.
    """
    entries = list((workflow or {}).items())

    def consumers_of(source_id):
        found = []
        for node_id, node in entries:
            if any(
                _is_link(value) and str(value[0]) == str(source_id)
                for value in (node.get("inputs") or {}).values()
            ):
                found.append(node_id)
        return found

    downstream = []
    for tail_id, tail in entries:
        if tail.get("class_type") in IMAGE_TAIL_TYPES:
            for consumer in consumers_of(tail_id):
                if consumer not in downstream:
                    downstream.append(consumer)

    savers = [nid for nid in downstream if _looks_like_saver((workflow or {})[nid])]
    if not savers:
        savers = [nid for nid, node in entries if _looks_like_saver(node)]
    return savers



def _first_node(workflow, class_type):
    for node_id, node in (workflow or {}).items():
        if node.get("class_type") == class_type:
            return node_id
    return ""


def _id_key(value):
    """A stable string key for an id, so 123 and "123" mean the same entry."""
    if value is None:
        return ""
    return str(value).strip()


class BatchRunner:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.pending = deque()
        self.inflight = {}
        # Every id this batch has claimed: waiting, running or already done.
        # The panel reads it back to keep a second "start" from re-queueing
        # what this batch already ran.
        self.claimed_ids = set()
        self.done = 0
        self.failed = 0
        self.workflow = None
        self.workflow_meta = {}   # label / source of the frozen workflow
        self.workflow_locked_at = 0
        self.options = {}
        self.variant = ""         # which model/workflow produced this batch
        self.run_id = ""          # identifies one batch across restarts
        self.accepting = False
        self.log = []
        self.task = None
        self.submitted = 0
        self.last_error = ""
        # How many entries the last start/add actually took. The panel shows
        # this instead of its own count: the runner skips entries it already
        # produced under this variant, and a panel that reports its own
        # number makes an empty queue look like a batch that started.
        self.added = 0
        # Why the last start/add dropped entries, counted apart.
        self.skipped_no_prompt = 0
        self.skipped_done = 0
        self.skipped_in_batch = 0

    # ---------------------------------------------------------------- state

    def snapshot(self):
        return {
            "accepting": self.accepting,
            "running": bool(self.inflight) or self.accepting,
            "pending": len(self.pending),
            "inflight": len(self.inflight),
            "done": self.done,
            "failed": self.failed,
            "submitted": self.submitted,
            "hasWorkflow": bool(self.workflow),
            "workflowMeta": self.workflow_meta,
            "workflowLockedAt": self.workflow_locked_at,
            "queuedIds": sorted(self.claimed_ids),
            "added": self.added,
            "skipped": {
                "noPrompt": self.skipped_no_prompt,
                "done": self.skipped_done,
                "inBatch": self.skipped_in_batch,
            },
            "variant": self.variant,
            "lastError": self.last_error,
            "log": self.log[-60:],
            "interrupted": self.interrupted_summary(),
        }

    def interrupted_summary(self):
        """What was left over from a run that did not survive.

        Read from disk rather than from memory, because the whole point is
        the case where this process never saw that batch at all.
        """
        state = batchstate.load_interrupted()
        if not state:
            return None
        waiting = batchstate.pending_entries(state)
        if not waiting:
            return None
        return {
            "runId": state.get("runId"),
            "variant": state.get("variant") or "",
            "workflowLabel": state.get("workflowLabel") or "",
            "done": state.get("done", 0),
            "failed": state.get("failed", 0),
            "waiting": len(waiting),
            "updatedAt": state.get("updatedAt") or "",
        }

    # ----------------------------------------------------------- durability

    def persist(self):
        """Write the current batch state to disk.

        Called whenever the batch actually changes, not on every poll: the
        frozen graph alone is a few hundred KB, and rewriting that constantly
        would be pointless churn.

        A batch with nothing left to run leaves no record behind — there is
        nothing to resume, and a stale record would only offer the user a
        batch that is already finished.
        """
        if not self.pending and not self.inflight:
            batchstate.clear()
            return

        state = {
            "runId": self.run_id,
            "variant": self.variant,
            "workflowLabel": self.workflow_meta.get("label") or "",
            "options": self.options,
            "pending": list(self.pending),
            "inflight": list(self.inflight.values()),
            "done": self.done,
            "failed": self.failed,
            "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        batchstate.save(state)

    def persist_graph(self):
        """Store the frozen workflow so a resume does not need the canvas."""
        if self.workflow:
            batchstate.save_graph(self.workflow, self.workflow_meta)

    def clear_persisted(self):
        """Forget every batch record: the running one and the leftover."""
        batchstate.clear()
        batchstate.clear_interrupted()

    def add_log(self, text):
        self.log.append({"t": time.strftime("%H:%M:%S"), "text": text})
        if len(self.log) > LOG_LIMIT:
            del self.log[: len(self.log) - LOG_LIMIT]

    # -------------------------------------------------------------- control

    async def start(self, entries, options, workflow, meta=None):
        """Begin (or resume) a batch. Entries are appended to whatever is queued."""
        async with self.lock:
            if workflow:
                self.workflow = workflow
                # Freeze the label together with the graph: a batch that keeps
                # running the old graph must say so.
                self.workflow_meta = dict(meta or {})
                self.workflow_locked_at = time.time()
            if options:
                self.options = options
            if self.workflow is None:
                raise ValueError(
                    "没有可用的工作流。先在浏览器打开 ComfyUI 画布，"
                    "插件的页面桥接会把当前图同步过来。"
                )
            # The variant names this run in the compare view. The canvas tab
            # name is the honest label; the user may override it.
            previous_variant = self.variant
            self.variant = saver.variant_label(
                self.workflow_meta.get("label"),
                self.options.get("variant"),
            )
            if previous_variant and previous_variant != self.variant:
                self.add_log(
                    f"变体切换：{previous_variant} → {self.variant}"
                    f"（工作流《{self.workflow_meta.get('label') or '未命名'}》）"
                )
            previous_run_id = self.run_id
            if not self.run_id or not (self.pending or self.inflight):
                # A new batch gets a new id; one that is still going keeps it,
                # so an interrupted run can be told apart from a later one.
                self.run_id = time.strftime("%Y%m%d_%H%M%S")
                if self.run_id == previous_run_id:
                    self.run_id = f"{self.run_id}_2"
            label = self.workflow_meta.get("label") or "未命名工作流"
            source = self.workflow_meta.get("source") or ""
            self.add_log(
                f"开始执行：工作流《{label}》"
                + (f"（{source}）" if source else "")
                + f" · 变体「{self.variant}」"
            )
            if self.options.get("autoStart") is False:
                added = self._append(entries)
                self.add_log(f"已载入 {len(entries or [])} 条待发，等待开始")
                self._log_skipped(entries, added)
                self.persist_graph()
                self.persist()
                return self.snapshot()

            self._append(entries)
            self.accepting = True
            self.last_error = ""
            self._ensure_task()
            # Freeze the graph on disk: a resume must use the workflow this
            # batch started with, not whatever the canvas shows later.
            self.persist_graph()
            self.persist()
            return self.snapshot()

    async def add(self, entries, options=None, workflow=None, meta=None):
        """Append entries to the running batch.

        The workflow and the variant travel with the request, because the
        user may have switched to another workflow in the panel and wants
        the same sources run through it. Keeping the old variant would make
        the "already produced" check skip every one of them: the images
        exist, but under the *previous* workflow, which is exactly the case
        the comparison view is for.
        """
        async with self.lock:
            if not self.workflow and not workflow:
                raise ValueError("没有可用的工作流，无法追加")
            if workflow:
                previous_label = self.workflow_meta.get("label") or ""
                self.workflow = workflow
                self.workflow_meta = dict(meta or {})
                self.workflow_locked_at = time.time()
                label = self.workflow_meta.get("label") or "未命名工作流"
                if label and label != previous_label:
                    self.add_log(f"工作流切换：{previous_label or '（无）'} → {label}")
            if options:
                self.options = options
            previous_variant = self.variant
            self.variant = saver.variant_label(
                self.workflow_meta.get("label"),
                self.options.get("variant"),
            )
            if previous_variant and previous_variant != self.variant:
                self.add_log(f"变体切换：{previous_variant} → {self.variant}")
            count = self._append(entries)
            self.accepting = True
            self._ensure_task()
            self.add_log(f"追加 {count} 条")
            self._log_skipped(entries, count)
            self.persist()
            return self.snapshot()

    async def stop(self):
        """Stop appending and submitting; already queued work still finishes."""
        async with self.lock:
            self.accepting = False
            self.add_log("已停止追加，已提交的会继续跑完")
            return self.snapshot()

    async def clear(self):
        async with self.lock:
            dropped = len(self.pending)
            # Dropping a waiting entry releases its id, so it can be queued
            # again. Anything already running or finished stays claimed.
            running = {_id_key(e.get("id")) for e in self.inflight.values()}
            for entry in self.pending:
                key = _id_key(entry.get("id"))
                if key and key not in running:
                    self.claimed_ids.discard(key)
            self.pending.clear()
            self.add_log(f"已清空待发 {dropped} 条")
            # The record on disk still lists the dropped entries, so a resume
            # would queue them again. Shrink it with the queue.
            self.persist()
            return self.snapshot()

    async def reset(self):
        """Forget everything, including in-flight bookkeeping."""
        async with self.lock:
            self.pending.clear()
            self.inflight.clear()
            self.claimed_ids.clear()
            self.done = 0
            self.failed = 0
            self.submitted = 0
            self.accepting = False
            self.run_id = ""
            self.add_log("已重置")
            self.clear_persisted()
            return self.snapshot()

    async def resume(self):
        """Pick up a batch that a restart cut short.

        The workflow comes from the file, not from the canvas: the batch that
        was interrupted ran against a particular graph, and resuming it against
        a different one would quietly change what gets generated.
        """
        async with self.lock:
            if self.pending or self.inflight:
                raise ValueError(
                    f"当前还有批次在跑（待发 {len(self.pending)} · 进行中 "
                    f"{len(self.inflight)}），先停下来再接上中断的批次"
                )

            state = batchstate.load_interrupted()
            if not state:
                raise ValueError("没有可恢复的批次记录")

            waiting = batchstate.pending_entries(state)
            if not waiting:
                raise ValueError("那个批次已经跑完了，没有需要接上的内容")

            graph = batchstate.load_interrupted_graph()
            if not graph or not graph.get("graph"):
                raise ValueError(
                    "找不到当时冻结的工作流，无法接上。"
                    "请在画布里打开那个工作流后重新提交。"
                )

            # Only now is it safe to move the record: both halves are there.
            batchstate.promote_interrupted()

            self.workflow = graph["graph"]
            self.workflow_meta = graph.get("meta") or state.get("workflowMeta") or {}
            self.workflow_locked_at = time.time()
            self.options = state.get("options") or {}
            self.variant = state.get("variant") or saver.variant_label(
                self.workflow_meta.get("label"), self.options.get("variant")
            )
            self.run_id = state.get("runId") or time.strftime("%Y%m%d_%H%M%S")
            self.done = state.get("done", 0)
            self.failed = state.get("failed", 0)

            self.pending.clear()
            self.inflight.clear()
            self.claimed_ids.clear()

            # The entries that already ran are recorded in the pairs index,
            # so the normal per-variant skip would catch them — but only if
            # the variant name matches. Compare the ids directly instead, so
            # a resume never runs the same source twice.
            already = self._resume_done_ids()
            fresh = [e for e in waiting if _id_key(e.get("id")) not in already]

            added = self._append(fresh)
            self.accepting = True
            self.last_error = ""
            self._ensure_task()

            label = self.workflow_meta.get("label") or "未命名工作流"
            self.add_log(f"接上上次中断的批次：{added} 条待跑（工作流《{label}》）")
            self.persist()
            return self.snapshot()

    async def discard(self):
        """Throw away the leftover batch without running it."""
        async with self.lock:
            batchstate.clear_interrupted()
            self.add_log("已丢弃上次中断的批次记录")
            return self.snapshot()

    async def reset_dedupe(self):
        """Release the claimed ids without touching the queue itself."""
        async with self.lock:
            count = len(self.claimed_ids)
            self.claimed_ids.clear()
            self.add_log(f"已重置去重记录（{count} 个 ID 可再次执行）")
            return self.snapshot()

    def _append(self, entries):
        added = 0
        skip_existing = bool(self.options.get("skipExisting"))
        done = self._done_ids() if skip_existing else set()
        # Why entries were dropped, counted apart. "no prompt" and "already
        # produced" are different problems, and the user cannot act on a
        # message that mixes them.
        self.skipped_no_prompt = 0
        self.skipped_done = 0
        self.skipped_in_batch = 0

        for entry in entries or []:
            if not isinstance(entry, dict):
                continue
            if not str(entry.get("prompt", "")).strip():
                self.skipped_no_prompt += 1
                continue
            key = _id_key(entry.get("id"))
            # Skipping is per variant: the same source image must be allowed
            # to run again under a different model, which is exactly what the
            # comparison needs.
            if skip_existing and key and key in done:
                self.skipped_done += 1
                continue
            self.pending.append(entry)
            if key:
                self.claimed_ids.add(key)
            added += 1
        self.added = added
        return added

    def _log_skipped(self, entries, added):
        """Say out loud what did not make it into the queue.

        Skipping silently is what made "the queue stayed empty" look like a
        broken button: the panel counted its own entries, the runner had
        already produced those images under this variant and dropped them.

        The reasons are listed apart, because they call for different
        actions: a missing prompt needs a different source image, while
        "already produced" means the variant is the one that ran before.
        """
        parts = []
        if self.skipped_no_prompt:
            parts.append(f"{self.skipped_no_prompt} 条没有 prompt")
        if self.skipped_done:
            parts.append(
                f"{self.skipped_done} 条在变体「{self.variant or 'default'}」下已经生成过"
            )
        if self.skipped_in_batch:
            parts.append(f"{self.skipped_in_batch} 条本批次已排队")
        if parts:
            self.add_log("跳过 " + "，".join(parts))

    def _done_ids(self):
        """Ids that already produced an image under this batch's variant."""
        variant = self.variant or "default"
        done = set()
        for pair in saver.read_pairs():
            if (pair.get("variant") or "default") != variant:
                continue
            key = _id_key(pair.get("id"))
            if key:
                done.add(key)
        return done

    def _finished_ids(self):
        """Ids that produced an image under any variant.

        A resume continues one specific batch, so it must not repeat work
        that batch already did — whatever the variant was called.
        """
        done = set()
        for pair in saver.read_pairs():
            key = _id_key(pair.get("id"))
            if key:
                done.add(key)
        return done

    def _resume_done_ids(self):
        """Ids this batch must not run again.

        The run id is the precise marker: it survives a restart and tells
        this batch apart from another run of the same source image, which is
        exactly the case the comparison feature depends on. Records written
        before the run id existed carry no marker, so those fall back to the
        variant and then to any variant at all.
        """
        pairs = saver.read_pairs()
        if not pairs:
            return set()

        same_run = {
            _id_key(p.get("id"))
            for p in pairs
            if p.get("runId") and p.get("runId") == self.run_id
        }
        if same_run:
            # The variant covers images this batch produced before the run id
            # was written, and never covers another model's work.
            return same_run | self._done_ids()

        if any(p.get("runId") for p in pairs):
            # The index knows about run ids, but not about this one: this
            # batch never wrote anything yet, so nothing of its is done.
            return set()

        # Legacy index, no run ids at all. Be conservative and assume the
        # interrupted batch already produced these images.
        return self._finished_ids()

    def _ensure_task(self):
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self._loop())

    # ---------------------------------------------------------------- loop

    async def _loop(self):
        timeout = aiohttp.ClientTimeout(total=30)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            while True:
                try:
                    async with self.lock:
                        idle = not self.pending and not self.inflight
                        if not idle:
                            await self._tick(session)
                            # A healthy tick means the problem is over. The
                            # log keeps the history; last_error only says
                            # what is wrong right now.
                            self.last_error = ""
                    await asyncio.sleep(IDLE_INTERVAL if idle else POLL_INTERVAL)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # keep the runner alive
                    self.last_error = f"{type(exc).__name__}: {exc}"
                    self.add_log(f"批量执行出错：{self.last_error}")
                    await asyncio.sleep(2)

    async def _tick(self, session):
        await self._reap(session)

        depth = max(1, min(100, int(self.options.get("depth", 10) or 10)))
        submitted = False
        while self.accepting and self.pending and len(self.inflight) < depth:
            entry = self.pending.popleft()
            index = self.submitted + 1
            try:
                graph = self._build(entry, index)
            except Exception as exc:
                self.failed += 1
                self.add_log(f"构建工作流失败 #{entry.get('id')}：{exc}")
                submitted = True
                continue

            prompt_id = await self._submit(session, graph)
            if prompt_id is None:
                self.failed += 1
                submitted = True
                continue

            self.inflight[prompt_id] = entry
            self.submitted += 1
            submitted = True
            preview = " ".join(str(entry.get("prompt", "")).split())[:44]
            self.add_log(f"队列#{index}  源图#{entry.get('id')}  {preview}")

        if submitted:
            # The entry moved from waiting to running, so the record of what
            # still has to run changed.
            self.persist()

    async def _submit(self, session, graph):
        payload = json.dumps({"prompt": graph, "client_id": "cph-batch"}).encode()
        try:
            async with session.post(
                f"{COMFY}/prompt", data=payload,
                headers={"Content-Type": "application/json"},
            ) as resp:
                body = await resp.json(content_type=None)
                if resp.status != 200:
                    message = (body.get("error") or {}).get("message") or f"HTTP {resp.status}"
                    self.last_error = str(message)
                    self.add_log(f"提交失败 #{self.pending[0].get('id') if self.pending else '?'}：{message}")
                    return None
                return body.get("prompt_id")
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            self.add_log(f"提交请求异常：{self.last_error}")
            return None

    async def _reap(self, session):
        """Drop finished jobs from the in-flight set so the next one can start."""
        if not self.inflight:
            return
        try:
            async with session.get(f"{COMFY}/queue") as resp:
                queue = await resp.json(content_type=None)
        except Exception:
            return

        active = set()
        for row in (queue.get("queue_running") or []) + (queue.get("queue_pending") or []):
            if len(row) > 1:
                active.add(row[1])

        changed = False
        for prompt_id in [p for p in self.inflight if p not in active]:
            entry = self.inflight.pop(prompt_id)
            reason = await self._failure_reason(session, prompt_id)
            if reason:
                self.failed += 1
                self.add_log(f"执行失败 #{entry.get('id')}：{reason}")
            else:
                self.done += 1
                self.add_log(f"完成 #{entry.get('id')}")
                await self._record_outputs(session, prompt_id, entry)
            changed = True

        if changed:
            # A finished entry is no longer waiting, so the resume record has
            # to shrink with it — otherwise a restart would run it twice.
            self.persist()

    async def _record_outputs(self, session, prompt_id, entry):
        """Note down what this job wrote to disk.

        ComfyUI's history knows the final file names, which is the only
        reliable link between a finished image and the source it came from —
        the name prefix is not under our control when the save node's
        filename_prefix is wired up to something else.
        """
        try:
            async with session.get(f"{COMFY}/history/{prompt_id}") as resp:
                body = await resp.json(content_type=None)
        except Exception:
            return

        record = body.get(prompt_id) or {}
        outputs = record.get("outputs") or {}

        files = []
        for node_output in outputs.values():
            for image in (node_output or {}).get("images") or []:
                filename = image.get("filename")
                if not filename:
                    continue
                subfolder = image.get("subfolder") or ""
                relative = f"{subfolder}/{filename}" if subfolder else filename
                files.append(relative)

        if not files:
            return

        variant = self.variant or "default"
        workflow_label = self.workflow_meta.get("label") or ""
        for relative in files:
            try:
                saver.append_pair({
                    "id": entry.get("id"),
                    "name": entry.get("name"),
                    "runId": self.run_id,
                    "variant": variant,
                    "workflow": workflow_label,
                    "file": relative,
                    "seed": entry.get("seed"),
                    "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                })
            except OSError as exc:
                self.last_error = f"写入产出物索引失败：{exc}"
                self.add_log(self.last_error)
                return

    async def _failure_reason(self, session, prompt_id):
        try:
            async with session.get(f"{COMFY}/history/{prompt_id}") as resp:
                body = await resp.json(content_type=None)
        except Exception:
            return None

        record = body.get(prompt_id) or {}
        status = (record.get("status") or {}).get("status_str")
        if not status or status == "success":
            return None

        for message in (record.get("status") or {}).get("messages") or []:
            if message and message[0] == "execution_error":
                detail = message[1] or {}
                return str(detail.get("exception_message") or "执行出错")
        return str(status)

    # -------------------------------------------------------------- build

    def _build(self, entry, index):
        graph = copy.deepcopy(self.workflow)
        options = self.options
        mode = options.get("inject") or "cph"

        if mode == "cph":
            node_id = options.get("promptNode") or _first_node(graph, "CivitPromptList")
            if not node_id:
                raise ValueError("当前工作流里没有 CivitPromptList 节点")
            graph[node_id]["inputs"]["selection_json"] = json.dumps([{
                "id": entry.get("id", 0),
                "hash": "",
                "meta": {
                    "prompt": entry.get("prompt", ""),
                    "negativePrompt": entry.get("negative", ""),
                },
            }], ensure_ascii=False)
            graph[node_id]["inputs"]["index"] = 0
        else:
            positive = options.get("positiveNode")
            if not positive or positive not in graph:
                raise ValueError("没有指定正向 CLIPTextEncode 节点")
            graph[positive]["inputs"]["text"] = entry.get("prompt", "")
            negative = options.get("negativeNode")
            if negative and negative in graph and "text" in graph[negative]["inputs"]:
                graph[negative]["inputs"]["text"] = entry.get("negative", "")

        # A fixed seed plus a fixed prompt yields byte-identical images.
        if options.get("varySeed", True):
            seed_node = options.get("seedNode") or ""
            if seed_node and seed_node in graph:
                inputs = graph[seed_node].get("inputs", {})
                key = next((k for k in SEED_KEYS if isinstance(inputs.get(k), int)), None)
                if key:
                    # The seed is derived from the source image, not from the
                    # clock. Two models asked for the same picture then get the
                    # same seed, and the difference you see is the model's
                    # doing rather than noise.
                    inputs[key] = saver.derive_seed(entry.get("id"))
                    entry["seed"] = inputs[key]

        # Only override a plain text prefix; a wired one already points at the
        # plugin's source id and must not be clobbered.
        save_node = options.get("saveNode")
        if save_node not in (graph or {}):
            found = find_save_nodes(graph)
            save_node = found[0] if found else ""
        if save_node and save_node in graph:
            current = graph[save_node].get("inputs", {}).get("filename_prefix")
            if not _is_link(current):
                prefix = options.get("prefix") or "cph_runs"
                graph[save_node]["inputs"]["filename_prefix"] = f"{prefix}/{entry.get('name') or entry.get('id')}"

        return graph



runner = BatchRunner()

# A record left on disk means the process that wrote it died with work still
# in it. Move it aside once, when the plugin loads, so it stays resumable
# while this process runs its own batch.
batchstate.adopt_interrupted()
