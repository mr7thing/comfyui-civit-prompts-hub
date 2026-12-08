"""aiohttp routes served by ComfyUI.

These exist so the standalone panel page can reach the Civitai API without CORS
issues and without the API token ever leaving the server process.
"""

import asyncio
import json
import mimetypes
import sys
import time
from pathlib import Path

import aiohttp
from aiohttp import web

from . import civitai, config, meta, saver
from . import batch, scheduler

PANEL_DIR = Path(__file__).parent / "panel"

IMAGE_HOST_PREFIX = "https://image.civitai.com/"
PREVIEW_WIDTH = 480

# A frontend that stopped reporting for this long is treated as closed. A
# frozen background tab goes quiet exactly like this, so the panel stops
# listing it — but the mirrored workflow keeps its own age, which is where
# the staleness stays visible.
INSTANCE_TTL_SECONDS = 300

# Small hand-off buffer between the panel page and the ComfyUI page extension.
#
# The extension is loaded by every ComfyUI frontend that is open (Desktop's
# embedded browser and plain browser tabs alike), and they all push into this
# one slot. `meta` therefore records *which* workflow the mirrored graph
# belongs to, and `instances` keeps one entry per frontend so the panel can
# show that two of them are competing.
_state = {
    "workflow": None,
    "meta": {},          # label / path / source of the mirrored workflow
    "instances": {},     # instance id -> what that frontend last reported
    "selection": None,
    "updated": 0,
    "selectionUpdated": 0,  # when the panel last wrote a selection
    "error": "",         # last failure reported by a frontend
    "refresh": 0,        # bumped by the panel to ask for a fresh push
    "selected": "",      # the frontend instance the user picked ("" = automatic)
}


class MalformedBody(Exception):
    """The request body could not be parsed."""


def _json_error(message, status=400):
    return web.json_response({"error": message}, status=status)


def _error(exc):
    """Turn a CivitaiError into a response, pointing at the proxy when relevant."""
    message = str(exc)
    if "Network error" in message and config.get_proxy():
        message += "（代理可能断了，检查面板里的代理设置）"
    return _json_error(message, getattr(exc, "status", None) or 502)


async def _body(request):
    """Parse the JSON body, or report that it was unusable.

    Swallowing a malformed body used to look exactly like "the filter did not
    apply", which hides real bugs. Fail loudly instead.
    """
    raw = await request.read()
    if not raw:
        return {}
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        print(f"[cph] rejected malformed JSON body: {exc} | {raw[:200]!r}", file=sys.stderr)
        raise MalformedBody(f"请求体不是合法 JSON：{exc}") from exc


async def _json_or_error(request):
    """``(body, error_response)`` — exactly one of the two is None."""
    try:
        return await _body(request), None
    except MalformedBody as exc:
        return None, _json_error(str(exc), 400)


# --------------------------------------------------------------------------- #
# panel page
# --------------------------------------------------------------------------- #

def _panel_response(path):
    """Serve a panel file without letting the browser keep a stale copy.

    The panel is read from disk on every request, so the file on disk is
    always current — but aiohttp's FileResponse sends only Last-Modified, and
    browsers then cache heuristically. A user who reloads the panel would see
    the old script and conclude the fix did not work. The panel is a local
    tool: revalidation is cheap.
    """
    response = web.FileResponse(path)
    response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response


async def get_panel_index(request):
    return _panel_response(PANEL_DIR / "index.html")


async def get_panel_redirect(request):
    """Send /cph to /cph/.

    The panel lives at /cph/, but a bare /cph is not one of our routes:
    it falls through to ComfyUI's static file handler, which answers
    with an empty chunked 404. iOS Safari calls that an invalid response
    instead of a missing page, so the address looks broken on a phone.
    A redirect is the honest answer — the panel really is at /cph/.
    """
    raise web.HTTPMovedPermanently("/cph/")


async def get_compare_page(request):
    """The produced-artefact compare view, on its own page.

    Comparing originals against generated images needs room, so it does not
    live in the panel's 380px sidebar.
    """
    return _panel_response(PANEL_DIR / "compare.html")


async def get_panel_asset(request):
    name = request.match_info.get("name", "")
    # no path traversal: single segment, known extensions only
    if "/" in name or "\\" in name or not name.endswith((".js", ".css")):
        return _json_error("Not found", 404)
    target = PANEL_DIR / name
    if not target.is_file():
        return _json_error("Not found", 404)
    return _panel_response(target)


# --------------------------------------------------------------------------- #
# config
# --------------------------------------------------------------------------- #

async def get_config(request):
    body, bad = await _json_or_error(request)
    if bad:
        return bad
    state = config.public_state()
    if body.get("token"):
        state["session_token"] = True
    return web.json_response(state)


async def post_config(request):
    """Persist the settings chosen in the panel."""
    body, bad = await _json_or_error(request)
    if bad:
        return bad
    if "proxyEnabled" in body or "proxyUrl" in body:
        enabled = body.get("proxyEnabled")
        if not isinstance(enabled, bool):
            enabled = config.load_config().get("proxy_enabled", True)
        config.save_proxy(enabled, body.get("proxyUrl"))

    if "apiToken" in body:
        # Returns only whether a token is present, never the value.
        config.save_token(body.get("apiToken"))

    return web.json_response(config.public_state())


async def get_image(request):
    """Proxy a Civitai image, downscaled for the gallery.

    The browser cannot reach image.civitai.com directly when the outbound proxy
    only lives in this process. The CDN ignores ?width=, so previews are shrunk
    here with Pillow instead of shipping ~1 MB originals to the page.
    """
    url = request.query.get("url", "")
    if not url.startswith(IMAGE_HOST_PREFIX):
        return _json_error(f"只代理 {IMAGE_HOST_PREFIX} 的图片", 400)

    try:
        target_width = max(0, min(2048, int(request.query.get("w") or PREVIEW_WIDTH)))
    except ValueError:
        target_width = PREVIEW_WIDTH

    proxy = config.get_proxy()
    last_error = None

    # The local proxy occasionally drops connections, so retry before giving up.
    for _ in range(2):
        try:
            async with civitai.new_session() as session:
                async with session.get(url, proxy=proxy, allow_redirects=True) as upstream:
                    if upstream.status != 200:
                        last_error = f"图片拉取失败 ({upstream.status})"
                        continue
                    body = await upstream.read()
                    content_type = upstream.headers.get("Content-Type", "image/jpeg")
            break
        except OSError as exc:
            last_error = f"代理连接失败：{exc}"
            await asyncio.sleep(0.6)
    else:
        hint = "（代理可能断了，检查 127.0.0.1:7890）" if proxy else ""
        return _json_error(f"{last_error or '图片拉取失败'}{hint}", 502)

    if target_width:
        shrunk = _shrink(body, target_width)
        if shrunk:
            body, content_type = shrunk

    return web.Response(
        body=body,
        content_type=content_type,
        headers={"Cache-Control": "public, max-age=86400"},
    )


def _shrink(body, target_width):
    """Return (bytes, content_type) for a downscaled preview, or None."""
    try:
        import io

        from PIL import Image

        with Image.open(io.BytesIO(body)) as image:
            if image.width <= target_width:
                return None
            image = image.convert("RGB")
            height = round(image.height * target_width / image.width)
            image = image.resize((target_width, height), Image.LANCZOS)
            buffer = io.BytesIO()
            image.save(buffer, format="JPEG", quality=80, optimize=True)
            return buffer.getvalue(), "image/jpeg"
    except Exception:
        # A preview is best-effort; the original still renders if this fails.
        return None


async def get_media(request):
    """Stream a video from the CDN, Range requests included.

    The browser cannot reach image.civitai.com on its own here, and a
    <video> element cannot seek at all unless the server answers with 206,
    so the range header travels through untouched.
    """
    url = request.query.get("url", "")
    if not url.startswith(IMAGE_HOST_PREFIX):
        return _json_error(f"只代理 {IMAGE_HOST_PREFIX} 的文件", 400)

    headers = {}
    range_header = request.headers.get("Range")
    if range_header:
        headers["Range"] = range_header

    proxy = config.get_proxy()
    try:
        # A video is tens of megabytes, so this one gets a longer leash than
        # the default session timeout allows.
        timeout = aiohttp.ClientTimeout(total=None, connect=15, sock_read=120)
        async with civitai.new_session(timeout) as session:
            async with session.get(
                url, headers=headers, proxy=proxy, allow_redirects=True
            ) as upstream:
                if upstream.status not in (200, 206):
                    return _json_error(f"媒体拉取失败 ({upstream.status})", 502)

                response = web.StreamResponse(status=upstream.status)
                response.headers["Content-Type"] = upstream.headers.get(
                    "Content-Type", "video/mp4"
                )
                response.headers["Accept-Ranges"] = "bytes"
                for name in ("Content-Length", "Content-Range"):
                    value = upstream.headers.get(name)
                    if value:
                        response.headers[name] = value
                response.headers["Cache-Control"] = "public, max-age=3600"

                await response.prepare(request)
                async for chunk in upstream.content.iter_chunked(256 * 1024):
                    await response.write(chunk)
                await response.write_eof()
                return response
    except OSError as exc:
        hint = "（代理可能断了，检查 127.0.0.1:7890）" if proxy else ""
        return _json_error(f"代理连接失败：{exc}{hint}", 502)




async def get_pending_queue(request):
    """The queue left behind by a previous panel session."""
    return web.json_response(config.load_pending_queue())


async def post_pending_queue(request):
    body, bad = await _json_or_error(request)
    if bad:
        return bad
    count = config.save_pending_queue(
        body.get("pending") or [], body.get("queued") or []
    )
    return web.json_response({"saved": count})


async def delete_pending_queue(request):
    config.clear_pending_queue()
    return web.json_response({"cleared": True})


async def get_batch_state(request):
    return web.json_response(batch.runner.snapshot())


async def post_batch_start(request):
    body, bad = await _json_or_error(request)
    if bad:
        return bad
    try:
        state = await batch.runner.start(
            body.get("entries") or [],
            body.get("options") or {},
            body.get("workflow") or _state.get("workflow"),
            body.get("meta") or _state.get("meta") or {},
        )
    except ValueError as exc:
        return _json_error(str(exc), 400)
    return web.json_response(state)


async def post_batch_add(request):
    body, bad = await _json_or_error(request)
    if bad:
        return bad
    try:
        # The workflow and the options travel along: the user may have
        # switched workflows in the panel, and the batch must follow — with
        # the matching variant, or the "already produced" check would skip
        # every source that the previous workflow had already rendered.
        state = await batch.runner.add(
            body.get("entries") or [],
            body.get("options") or None,
            body.get("workflow") or None,
            body.get("meta") or None,
        )
    except ValueError as exc:
        return _json_error(str(exc), 400)
    return web.json_response(state)


async def post_batch_stop(request):
    return web.json_response(await batch.runner.stop())


async def post_batch_clear(request):
    return web.json_response(await batch.runner.clear())


async def post_batch_reset(request):
    return web.json_response(await batch.runner.reset())


async def post_batch_reset_dedupe(request):
    """Release the ids this batch claimed, so they can be queued again."""
    return web.json_response(await batch.runner.reset_dedupe())


async def post_batch_resume(request):
    """Continue a batch that a restart cut short.

    The frozen workflow comes back from disk, so the batch resumes against
    the graph it started with rather than whatever the canvas shows now.
    """
    try:
        state = await batch.runner.resume()
    except ValueError as exc:
        return _json_error(str(exc), 400)
    return web.json_response(state)


async def post_batch_discard(request):
    """Throw the leftover batch away without running it."""
    return web.json_response(await batch.runner.discard())


async def get_saved(request):
    """Ids whose originals are already on disk, for batch de-duplication."""
    found = await asyncio.to_thread(saver.saved_ids)
    return web.json_response({"count": len(found), "items": found})


async def get_pairs(request):
    """Originals and generated images, grouped by source id.

    The compare view needs both halves: the original that was downloaded and
    every image generated from it, each with its own size so a mismatch is
    visible without opening anything.
    """
    # This used to run inline and block the whole event loop for minutes:
    # grouping means measuring every original on disk. The compare view must
    # never be able to stall ComfyUI (the batch runner talks to it over the
    # same loop), so the heavy part goes to a worker thread.
    groups = await asyncio.to_thread(lambda: saver.merge_scanned(saver.compare_groups()))
    return web.json_response({"count": len(groups), "groups": groups})


def _load_local_image(target, target_width):
    """Read a local image and build a preview, off the event loop.

    A multi-megabyte original plus a LANCZOS resize is slow enough to stall
    every other request, and the compare view asks for dozens of them.
    """
    body = target.read_bytes()
    content_type = "image/png"
    if target_width:
        shrunk = _shrink(body, target_width)
        if shrunk:
            body, content_type = shrunk
    else:
        guessed, _ = mimetypes.guess_type(str(target))
        if guessed:
            content_type = guessed
    return body, content_type


async def get_local_image(request):
    """Serve a file from the output directory.

    ComfyUI's own /view only serves files it knows about, and the panel needs
    to show the originals the plugin downloaded plus the generated ones.
    The path is resolved and checked against the output root, so this cannot
    be used to read anything else.
    """
    relative = request.query.get("path", "")
    if not relative:
        return _json_error("缺少 path 参数", 400)

    root = saver.output_root().resolve()
    target = (root / relative).resolve()
    if not str(target).startswith(str(root)):
        return _json_error("路径超出输出目录", 403)
    if not target.is_file():
        return _json_error("文件不存在", 404)

    try:
        target_width = max(0, min(2048, int(request.query.get("w") or 0)))
    except ValueError:
        target_width = 0

    try:
        body, content_type = await asyncio.to_thread(
            _load_local_image, target, target_width
        )
    except OSError as exc:
        return _json_error(f"读取失败：{exc}", 500)

    return web.Response(
        body=body,
        content_type=content_type,
        headers={"Cache-Control": "public, max-age=3600"},
    )


async def get_whoami(request):
    """Validate the token and report which account it belongs to."""
    token = request.query.get("token") or config.get_token()
    async with civitai.new_session() as session:
        try:
            info = await civitai.whoami(session, token, proxy=config.get_proxy())
        except civitai.CivitaiError as exc:
            return _error(exc)
    return web.json_response(info)


async def get_tags(request):
    """Tag names for the picker. The API exposes no tag ids here."""
    query = request.query.get("query", "")
    async with civitai.new_session() as session:
        try:
            tags = await civitai.search_tags(session, query, proxy=config.get_proxy())
        except civitai.CivitaiError as exc:
            return _error(str(exc))
    return web.json_response({"tags": tags})



async def post_resolve_tags(request):
    """Names -> numeric ids, since /images only accepts ids."""
    body, bad = await _json_or_error(request)
    if bad:
        return bad
    names = body.get("names") or []
    async with civitai.new_session() as session:
        try:
            mapping, unresolved = await civitai.resolve_tag_ids(
                session, names, proxy=config.get_proxy()
            )
        except civitai.CivitaiError as exc:
            return _error(exc)
    return web.json_response({"ids": mapping, "unresolved": unresolved})



# --------------------------------------------------------------------------- #
# browsing
# --------------------------------------------------------------------------- #

async def get_base_models(request):
    """The accepted baseModels values, so the panel never has to guess."""
    return web.json_response(
        {
            "all": list(civitai.BASE_MODELS),
            "image": list(civitai.IMAGE_BASE_MODELS),
        }
    )


async def get_models(request):
    """Model name -> modelId, so nobody has to type raw ids."""
    query = request.query.get("query", "")
    token = request.query.get("token") or config.get_token()
    async with civitai.new_session() as session:
        try:
            models = await civitai.search_models(
                session, query, token=token, proxy=config.get_proxy()
            )
        except civitai.CivitaiError as exc:
            return _error(exc)
    return web.json_response({"models": models})


async def get_model_versions(request):
    """Versions of one model, fetched on demand."""
    raw = request.match_info.get("model_id", "")
    if not raw.isdigit():
        return _json_error("model id 必须是数字", 400)

    async with civitai.new_session() as session:
        try:
            versions = await civitai.model_versions(
                session, int(raw), token=config.get_token(), proxy=config.get_proxy()
            )
        except civitai.CivitaiError as exc:
            return _error(exc)
    return web.json_response({"versions": versions})


async def post_images(request):
    body, bad = await _json_or_error(request)
    if bad:
        return bad
    filters = body.get("filters") or {}
    with_meta = bool(body.get("withMeta", True))
    # a token typed into the panel wins for this request only
    token = body.get("token") or config.get_token()
    proxy = config.get_proxy()

    try:
        params = civitai.build_params(filters, with_meta=with_meta)
    except ValueError as exc:
        return _json_error(str(exc), 400)

    async with civitai.new_session() as session:
        try:
            items, next_cursor, next_page = await civitai.fetch_images(
                session,
                filters,
                token=token,
                with_meta=with_meta,
                proxy=proxy,
                prepared=params,
            )
        except civitai.CursorExpired as exc:
            return _json_error(str(exc), 409)
        except civitai.CivitaiError as exc:
            message = str(exc)
            if "Network error" in message and proxy:
                message += "（代理可能断了，检查面板里的代理设置）"
            return _json_error(message, exc.status or 502)

    # Tell the panel which items really carry a prompt. The API cannot
    # filter on that, and a video often keeps its prompt inside the embedded
    # workflow rather than in meta.prompt, so the check has to look further.
    for item in items:
        if isinstance(item, dict):
            item["hasPrompt"] = meta.has_prompt(item)

    return web.json_response(
        {"items": items, "nextCursor": next_cursor, "nextPage": next_page}
    )


# --------------------------------------------------------------------------- #
# hand-off with the ComfyUI page
# --------------------------------------------------------------------------- #

def _graph_has_cph(workflow):
    """Does this workflow contain the node the batch writes prompts into?

    The batch injects the prompt into a CivitPromptList node; without one it
    stops with "当前工作流里没有 CivitPromptList 节点". So a workflow that
    cannot be run is worth telling the user about *before* they pick it, not
    after the queue stays empty.
    """
    if not workflow:
        return False
    return any(
        isinstance(node, dict) and node.get("class_type") == "CivitPromptList"
        for node in workflow.values()
    )


def _record_instance(instance, meta, nodes=None, error="", workflow=None):
    """Remember what one frontend last reported, so the panel can list them.

    The graph itself is kept as well: the panel can then choose *which*
    frontend's workflow to run against without asking that frontend to do
    anything, which is the only way this works when the page is frozen in the
    background.
    """
    if not instance:
        return
    now = time.time()
    entry = _state["instances"].get(instance) or {}
    entry.update({
        "instance": instance,
        "label": meta.get("label", ""),
        "path": meta.get("path", ""),
        "source": meta.get("source", ""),
        "error": error,
        "updated": now,
    })
    if nodes is not None:
        entry["nodes"] = nodes
    if workflow is not None:
        entry["workflow"] = workflow
        entry["pushed"] = now
        # One frontend (one ComfyUI window) can have several workflow tabs
        # open. Keep the earlier ones: the user may want to run the same
        # batch through one of them later.
        graphs = entry.setdefault("graphs", {})
        path = meta.get("path") or ""
        if path:
            graphs[path] = {
                "path": path,
                "label": meta.get("label", ""),
                "nodes": nodes or 0,
                "workflow": workflow,
                "pushed": now,
                "source": meta.get("source", ""),
                "hasCph": _graph_has_cph(workflow),
            }
    _state["instances"][instance] = entry
    _prune_instances(now)
    _refresh_mirror_age(instance, now)


def _touch_instance(instance, meta=None):
    """A frontend says it is still here, but its graph has not changed.

    The page extension only pushes when the graph actually changed, so
    without this heartbeat the server would slowly forget every open
    frontend — and the panel's picker would empty itself while the user
    was looking at it.
    """
    if not instance:
        return
    now = time.time()
    entry = _state["instances"].get(instance)
    if entry is None:
        # A frontend we have not seen before (it just opened). Remember it,
        # but there is no graph to run against yet.
        _record_instance(instance, meta or {})
        return
    entry["updated"] = now
    if meta:
        # The tab name can change without the graph changing. Only overwrite
        # with a real value: the page cannot always read the tab name, and
        # an empty string would wipe what a previous push recorded.
        for key in ("label", "path", "source"):
            value = meta.get(key)
            if value:
                entry[key] = value
    _refresh_mirror_age(instance, now)


def _refresh_mirror_age(instance, now):
    """Keep the mirror's freshness tied to the frontend that owns it.

    The age shown in the panel means "how long ago did the frontend that
    owns this graph confirm it". A heart-beat from some other frontend must
    not make a stale graph look fresh.
    """
    if (_state["meta"] or {}).get("instance") != instance:
        return
    _state["updated"] = now


def _prune_instances(now=None):
    """Drop frontends that stopped reporting; a closed tab must not linger."""
    now = now if now is not None else time.time()
    stale = [
        key
        for key, item in _state["instances"].items()
        if now - item.get("updated", 0) > INSTANCE_TTL_SECONDS
    ]
    for key in stale:
        _state["instances"].pop(key, None)

    selected = _state.get("selected") or ""
    if selected and selected not in _slot_keys():
        # The chosen workflow is gone (its tab was closed or its window
        # closed). Fall back to automatic mode and take over from whichever
        # workflow is still alive.
        _state["selected"] = ""
        _use_newest_instance(now)


def _slot_keys():
    """Every workflow the server currently holds, as "instance|path"."""
    keys = []
    for item in _state["instances"].values():
        instance = item.get("instance", "")
        for path in (item.get("graphs") or {}):
            keys.append(_slot_key(instance, path))
    return keys


def _slot_key(instance, path):
    """Identify one workflow: which window it lives in, and which tab it is.

    A single ComfyUI window can hold several workflow tabs, so the frontend
    alone is not enough to name a workflow.
    """
    return f"{instance}|{path}"


def _use_newest_instance(now=None):
    """Point the current slot at the workflow that changed last.

    Not at the one that spoke last: a heart-beat says "I am still here, my
    graph did not change", and that must never take the mirror away from
    the workflow the user is actually looking at.
    """
    now = now if now is not None else time.time()
    best = None
    best_instance = ""
    for item in _state["instances"].values():
        for path, graph in (item.get("graphs") or {}).items():
            if not graph.get("workflow"):
                continue
            if best is None or graph.get("pushed", 0) > best.get("pushed", 0):
                best = graph
                best_instance = item.get("instance", "")

    if best is None:
        _state["workflow"] = None
        _state["meta"] = {}
        _state["updated"] = 0
        _state["error"] = ""
        return

    _state["workflow"] = best["workflow"]
    _state["meta"] = {
        "label": best.get("label", ""),
        "path": best.get("path", ""),
        "source": best.get("source", ""),
        "instance": best_instance,
    }
    _state["updated"] = best.get("pushed", now)
    _state["error"] = ""


def _workflow_state():
    """Everything the panel needs about the mirrored workflow.

    The list holds one entry per *workflow* (a tab in a window), not per
    window: the user picks a workflow, not a browser. The graphs themselves
    are left out of this payload — they are hundreds of KB each — and the
    graph of the picked one is already in "workflow".
    """
    _prune_instances()
    selected = _state.get("selected") or ""
    items = []
    for item in _state["instances"].values():
        instance = item.get("instance", "")
        graphs = item.get("graphs") or {}
        if not graphs:
            # The frontend is alive but has not pushed a graph yet.
            items.append({
                "key": _slot_key(instance, item.get("path", "")),
                "instance": instance,
                "label": item.get("label", ""),
                "path": item.get("path", ""),
                "source": item.get("source", ""),
                "nodes": item.get("nodes"),
                "error": item.get("error", ""),
                "updated": item.get("updated", 0),
                "pushed": 0,
                "selected": False,
                "hasGraph": False,
                "hasCph": False,
            })
            continue
        for path, graph in graphs.items():
            items.append({
                "key": _slot_key(instance, path),
                "instance": instance,
                "label": graph.get("label", ""),
                "path": path,
                "source": graph.get("source", "") or item.get("source", ""),
                "nodes": graph.get("nodes"),
                "error": "",
                "updated": item.get("updated", 0),
                "pushed": graph.get("pushed", 0),
                "selected": _slot_key(instance, path) == selected,
                "hasGraph": True,
                "hasCph": bool(graph.get("hasCph")),
            })
    items.sort(key=lambda entry: entry.get("pushed", 0), reverse=True)

    return {
        "workflow": _state["workflow"],
        "meta": _state["meta"],
        "instances": items,
        "selected": selected,
        "updated": _state["updated"],
        "age": time.time() - _state["updated"] if _state["updated"] else None,
        "error": _state["error"],
        "refresh": _state["refresh"],
    }


async def post_workflow(request):
    """Called by the page extension with the current graph in API format."""
    body, bad = await _json_or_error(request)
    if bad:
        return bad

    meta = {
        "label": str(body.get("label") or ""),
        "path": str(body.get("path") or ""),
        "source": str(body.get("source") or ""),
        "instance": str(body.get("instance") or ""),
    }
    error = str(body.get("error") or "")

    if error:
        # The frontend cannot produce a graph. Keep the last good workflow but
        # record the failure, so the panel says so instead of silently
        # showing an old workflow.
        _state["error"] = error
        _record_instance(meta["instance"], meta, error=error)
        return web.json_response({"ok": True, "error": error})

    workflow = body.get("workflow")
    if not workflow:
        # An empty canvas must not wipe the mirror: the panel would lose its
        # node list and the batch would have nothing left to run against.
        _state["error"] = "ComfyUI 画布是空的，没有可同步的节点"
        _record_instance(meta["instance"], meta, nodes=0, error=_state["error"])
        return web.json_response({"ok": False, "error": _state["error"]})

    selected = _state.get("selected") or ""
    slot = _slot_key(meta["instance"], meta["path"])
    if selected and selected != slot:
        # The user picked another workflow. Record this one, but do not steal
        # the current selection: the point of picking is that a push from
        # somewhere else no longer decides what runs.
        _record_instance(meta["instance"], meta, nodes=len(workflow), workflow=workflow)
        return web.json_response({"ok": True, "kept": selected})

    _state["workflow"] = workflow
    _state["meta"] = meta
    _state["updated"] = time.time()
    _state["error"] = ""
    _record_instance(meta["instance"], meta, nodes=len(workflow), workflow=workflow)
    return web.json_response({"ok": True, "updated": _state["updated"]})


async def get_workflow(request):
    return web.json_response(_workflow_state())


async def post_workflow_select(request):
    """Choose which workflow the panel and the batch work against.

    The server already holds every workflow any frontend ever pushed, so
    picking one needs no cooperation from the frontend. That is the whole
    point: the old "resync" button asked the page to push again, and a page
    that is frozen in the background simply never answered.

    Selecting only changes what the panel runs against. The ComfyUI canvas
    stays exactly where the user left it.
    """
    body, bad = await _json_or_error(request)
    if bad:
        return bad

    key = str(body.get("key") or "")
    if not key:
        # Back to automatic mode: the workflow that changed last wins again.
        _state["selected"] = ""
        _use_newest_instance()
        return web.json_response(_workflow_state())

    instance, _, path = key.partition("|")
    item = _state["instances"].get(instance)
    if not item:
        return _json_error("那个窗口已经不在了（可能关掉了）", 404)

    graph = (item.get("graphs") or {}).get(path)
    if not graph or not graph.get("workflow"):
        return _json_error("那个工作流没有同步过图（切到那个标签页就会同步）", 404)

    _state["selected"] = key
    _state["workflow"] = graph["workflow"]
    _state["meta"] = {
        "label": graph.get("label", ""),
        "path": path,
        "source": graph.get("source", "") or item.get("source", ""),
        "instance": instance,
    }
    _state["updated"] = graph.get("pushed", time.time())
    _state["error"] = ""
    return web.json_response(_workflow_state())


async def post_workflow_refresh(request):
    """Ask the ComfyUI frontend to push its current graph again, right now.

    The frontend already polls /cph/selection for the panel's selection, so
    the counter travels back on that response and no second channel is needed.
    """
    _state["refresh"] += 1
    return web.json_response({"refresh": _state["refresh"]})


async def post_selection(request):
    """The panel hands its selection here; the extension writes it into a node."""
    body, bad = await _json_or_error(request)
    if bad:
        return bad
    _state["selection"] = body.get("items") or []
    _state["selectionUpdated"] = time.time()
    return web.json_response({"ok": True, "count": len(_state["selection"])})


async def get_selection(request):
    # The page extension already polls this endpoint every 1.5s to pick up
    # the panel's selection, so it carries its instance id along and doubles
    # as the heartbeat. That keeps the frontend list alive without asking
    # the page for anything it is not already asking for.
    instance = str(request.query.get("instance") or "")
    if instance:
        _touch_instance(instance, {
            "label": str(request.query.get("label") or ""),
            "path": str(request.query.get("path") or ""),
            "source": str(request.query.get("source") or ""),
        })
    return web.json_response(
        {
            "items": _state["selection"],
            "updated": _state["selectionUpdated"],
            "refresh": _state["refresh"],
        }
    )


# --------------------------------------------------------------------------- #
# saving originals
# --------------------------------------------------------------------------- #

async def post_parse(request):
    """Normalise raw items server-side so the panel does not re-implement rules."""
    body, bad = await _json_or_error(request)
    if bad:
        return bad
    parsed = meta.parse_selection(body.get("items") or [])
    return web.json_response(
        {
            "items": [
                {
                    "id": r["id"],
                    "name": r["name"],
                    "prompt": r["prompt"],
                    "negative": r["negative"],
                    "hasWorkflow": bool(r["workflow"]),
                    "workflowKind": r["workflow_kind"],
                }
                for r in parsed
            ]
        }
    )


async def post_save(request):
    body, bad = await _json_or_error(request)
    if bad:
        return bad
    items = body.get("items") or []
    if not items:
        return _json_error("No items to save", 400)

    parsed = meta.parse_selection(items)
    result = await saver.save_items(
        parsed,
        body.get("options") or {},
        run_id=body.get("runId"),
        proxy=config.get_proxy(),
    )
    return web.json_response(result)


async def get_schedule(request):
    """The stored schedule plus what the last run did."""
    return web.json_response(scheduler.auto_fetch.status())


async def post_schedule(request):
    """Store a new schedule."""
    body, bad = await _json_or_error(request)
    if bad:
        return bad
    scheduler.auto_fetch.save_config(body)
    return web.json_response(scheduler.auto_fetch.status())


async def post_schedule_run(request):
    """Run the job now. It runs in the background; the panel polls the state."""
    body, bad = await _json_or_error(request)
    if bad:
        return bad
    if isinstance(body.get("config"), dict):
        scheduler.auto_fetch.save_config(body["config"])
    started = scheduler.auto_fetch.trigger()
    return web.json_response({"started": started, **scheduler.auto_fetch.status()})


def register():
    """Attach routes to the running ComfyUI server, if there is one."""
    try:
        from server import PromptServer
    except ImportError:
        return False

    # The MCP server runs outside this process and cannot import folder_paths,
    # so publish the output directory for it to read.
    saver.cache_output_dir()

    routes = PromptServer.instance.routes

    # Order matters: the catch-all /cph/{name} must be registered last so that
    # /cph/config and friends are not swallowed by it.
    routes.get("/cph/")(get_panel_index)
    # The bare /cph has to be a route of its own: the catch-all below
    # matches /cph/<name> and would never see a bare /cph.
    routes.get("/cph")(get_panel_redirect)
    # Must come before the catch-all below, which only serves .js/.css.
    routes.get("/cph/compare")(get_compare_page)
    routes.get("/cph/config")(get_config)
    routes.post("/cph/config")(post_config)
    routes.get("/cph/base-models")(get_base_models)
    routes.get("/cph/whoami")(get_whoami)
    routes.get("/cph/saved")(get_saved)
    routes.get("/cph/pairs")(get_pairs)
    routes.get("/cph/local-image")(get_local_image)
    routes.get("/cph/batch/state")(get_batch_state)
    routes.post("/cph/batch/start")(post_batch_start)
    routes.post("/cph/batch/add")(post_batch_add)
    routes.post("/cph/batch/stop")(post_batch_stop)
    routes.post("/cph/batch/clear")(post_batch_clear)
    routes.post("/cph/batch/reset")(post_batch_reset)
    routes.post("/cph/batch/reset-dedupe")(post_batch_reset_dedupe)
    routes.post("/cph/batch/resume")(post_batch_resume)
    routes.post("/cph/batch/discard")(post_batch_discard)

    routes.get("/cph/queue")(get_pending_queue)
    routes.post("/cph/queue")(post_pending_queue)
    routes.delete("/cph/queue")(delete_pending_queue)



    routes.get("/cph/image")(get_image)
    routes.get("/cph/media")(get_media)
    routes.get("/cph/tags")(get_tags)
    routes.post("/cph/tags/resolve")(post_resolve_tags)
    routes.get("/cph/models")(get_models)
    routes.get("/cph/models/{model_id}/versions")(get_model_versions)
    routes.post("/cph/images")(post_images)
    routes.post("/cph/workflow")(post_workflow)
    routes.get("/cph/workflow")(get_workflow)
    routes.post("/cph/workflow/refresh")(post_workflow_refresh)
    routes.post("/cph/workflow/select")(post_workflow_select)
    routes.post("/cph/selection")(post_selection)
    routes.get("/cph/selection")(get_selection)
    routes.post("/cph/parse")(post_parse)
    routes.post("/cph/save")(post_save)
    routes.get("/cph/schedule")(get_schedule)
    routes.post("/cph/schedule")(post_schedule)
    routes.post("/cph/schedule/run")(post_schedule_run)
    routes.get("/cph/{name}")(get_panel_asset)

    # The scheduled fetch rides on ComfyUI's event loop, which is running
    # while the custom nodes are imported.
    scheduler.auto_fetch.start()
    return True
