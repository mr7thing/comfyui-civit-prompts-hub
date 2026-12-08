/* Civit Prompts Hub — standalone panel page. */

const $ = (id) => document.getElementById(id);

const CIVITAI_API = "https://civitai.com/api/v1";

/**
 * Two ways to reach Civitai:
 *
 *   server  - browser -> /cph/* -> plugin route -> outbound proxy -> Civitai.
 *             Works without any browser proxy, but depends on the server's
 *             own proxy staying alive.
 *   browser - browser -> Civitai directly. The API sends
 *             `access-control-allow-origin: *`, so no CORS problem, and the
 *             images are just <img> loads. Needs the browser's own proxy on.
 *
 * The choice is remembered in localStorage so it survives a page refresh.
 */
const MODE_KEY = "cph.fetchMode";
const state = {
  mode: localStorage.getItem(MODE_KEY) || "server",
  items: [],          // items on the page currently shown
  all: new Map(),     // every item seen this session, keyed by civitai id

  selected: new Set(), // image ids
  parsed: new Map(),   // id -> normalised {prompt, negative, name, ...}
  page: 1,             // page currently shown, 1-based
  lastPage: 1,
  chunkCursors: [null], // cursors[i] starts the 200-item chunk i
  chunkCache: new Map(),// chunk index -> items, so paging back costs nothing
  hasMore: true,
  loading: false,
  userScrolled: false,
  workflow: null,
  workflowAge: null,
  workflowMeta: {},      // label / path / source of the mirrored workflow
  workflowInstances: [], // every frontend that reported in
  workflowError: "",     // last failure reported by a frontend
  workflowNodes: 0,
  workflowUpdated: 0,
  selectedInstance: "",  // the frontend the user picked ("" = automatic)
  backendHasPicker: false, // false on an old ComfyUI (no "selected" in the reply)
  config: null,
  saved: new Map(),    // civitai id -> { name, runId, savedAt }
};

const runner = {
  running: false,
  pending: [],
  inflight: new Map(), // prompt_id -> item
  done: 0,
  failed: 0,
  depth: 10,
  runId: null,
  pollTimer: null,
  base: null,          // frozen copy of the workflow this batch runs against
  baseLockedAt: 0,     // when that copy was frozen
  baseMeta: {},        // label / source of the frozen workflow
  variant: "",         // the variant name this batch counts under
  queuedCount: 0,      // ids this batch already claimed (dedupe scope)
};

/** Fetch with a hard timeout, so a stuck request cannot hang the panel forever. */
async function fetchWithTimeout(url, options = {}, timeoutMs = 60000) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, { ...options, signal: controller.signal });
  } catch (error) {
    if (error.name === "AbortError") {
      throw new Error(`请求超时（${timeoutMs / 1000}s 无响应）`);
    }
    throw error;
  } finally {
    clearTimeout(timer);
  }
}

/* ------------------------------------------------------------------ */
/* compact multi-select with type-to-filter                            */
/* ------------------------------------------------------------------ */

function createMultiSelect(host, { placeholder = "全部", onChange } = {}) {
  const state = { options: [], selected: new Set(), filtered: [] };

  const trigger = document.createElement("button");
  trigger.type = "button";
  trigger.className = "multi-trigger";

  const panel = document.createElement("div");
  panel.className = "multi-panel";
  panel.hidden = true;

  const search = document.createElement("input");
  search.type = "text";
  search.className = "multi-search";
  search.placeholder = "输入以过滤…";

  const list = document.createElement("div");
  list.className = "multi-list";

  panel.append(search, list);
  host.append(trigger, panel);

  function label() {
    if (!state.selected.size) return placeholder;
    if (state.selected.size === 1) return [...state.selected][0];
    return `${state.selected.size} 项已选`;
  }

  function paintTrigger() {
    trigger.textContent = label();
    trigger.title = [...state.selected].join(", ");
    trigger.classList.toggle("active", state.selected.size > 0);
  }

  function paintList() {
    list.textContent = "";
    if (!state.filtered.length) {
      const empty = document.createElement("div");
      empty.className = "multi-empty";
      empty.textContent = state.options.length ? "（无匹配）" : "（加载中…）";
      list.appendChild(empty);
      return;
    }
    for (const option of state.filtered) {
      const row = document.createElement("div");
      row.className = "multi-item" + (state.selected.has(option) ? " selected" : "");
      row.textContent = option;
      row.addEventListener("click", (event) => {
        event.stopPropagation();
        if (state.selected.has(option)) state.selected.delete(option);
        else state.selected.add(option);
        paintTrigger();
        paintList();
        onChange?.([...state.selected]);
      });
      list.appendChild(row);
    }
  }

  function filter(text) {
    const needle = text.trim().toLowerCase();
    state.filtered = needle
      ? state.options.filter((o) => o.toLowerCase().includes(needle))
      : state.options;
    paintList();
  }

  function open() {
    panel.hidden = false;
    filter(search.value);
    search.focus();
  }

  function close() {
    panel.hidden = true;
  }

  trigger.addEventListener("click", (event) => {
    event.stopPropagation();
    panel.hidden ? open() : close();
  });
  search.addEventListener("input", () => filter(search.value));
  search.addEventListener("keydown", (event) => {
    if (event.key === "Escape") close();
  });
  document.addEventListener("click", (event) => {
    if (!panel.hidden && !host.contains(event.target)) close();
  });

  paintTrigger();

  return {
    setOptions(options) {
      state.options = options;
      // Drop selections the new option list cannot offer, so a filter can never
      // disappear from the request behind the user's back.
      for (const value of [...state.selected]) {
        if (!options.includes(value)) state.selected.delete(value);
      }
      paintTrigger();
      if (!panel.hidden) filter(search.value);
    },
    clearSelection() {
      state.selected.clear();
      search.value = "";
      paintTrigger();
      if (!panel.hidden) filter("");
      onChange?.([]);
    },
    getSelected: () => [...state.selected],
    isOpen: () => !panel.hidden,
  };
}

const baseModelPicker = createMultiSelect($("f-baseModels"), {
  placeholder: "base model：全部",
  onChange: () => log(`base model 选择：${baseModelPicker.getSelected().join(", ") || "（全部）"}`),
});
const tagPicker = createMultiSelect($("f-tags"), {
  placeholder: "tags：全部",
  onChange: () => log(`tag 选择：${tagPicker.getSelected().join(", ") || "（全部）"}`),
});

/* ------------------------------------------------------------------ */
/* helpers                                                            */
/* ------------------------------------------------------------------ */

function setStatus(text) { $("status").textContent = text; }

/**
 * Show a persistent failure banner. The banner stays up until something works
 * again, so a proxy outage does not look like an empty gallery.
 */
function showBanner(message) {
  $("banner-text").textContent = message;
  $("banner").hidden = false;
}

function clearBanner() {
  $("banner").hidden = true;
}

function isBrowserMode() {
  return state.mode === "browser";
}

function setMode(mode) {
  state.mode = mode === "browser" ? "browser" : "server";
  localStorage.setItem(MODE_KEY, state.mode);
  renderModeDetail();
  log(`拉取方式：${isBrowserMode() ? "浏览器直连" : "服务端代理"}`);
}

/** Used by the per-card author shortcut; shows the row so the value is visible. */
function setAuthorFilter(username) {
  $("f-author").value = username;
  $("author-row").hidden = false;
  renderAuthorButton();
  fetchFirstPage();
}

function renderAuthorButton() {
  const value = $("f-author").value.trim();
  const button = $("btn-author");
  button.textContent = value ? `${/^\d+$/.test(value) ? "ID" : "作者"}：${value}` : "未设置";
  button.classList.toggle("active", Boolean(value));
}

/** The override box shadows config.json for every request, so say so on the button. */
function renderTokenButton() {
  const button = $("btn-token-edit");
  const typed = $("f-token").value.trim();
  button.textContent = typed ? "临时 token（生效中）…" : "临时 token…";
  button.classList.toggle("active", Boolean(typed));
}

function renderModeDetail() {
  const el = $("mode-detail");
  if (!el) return;

  const bits = [];
  if (isBrowserMode()) {
    bits.push("当前：浏览器直连。图库、标签、模型搜索和图片预览由浏览器直接访问 Civitai，走浏览器自己的代理；只有「保存原图」和「标签 ID 解析」仍需服务端。");
  } else {
    bits.push("当前：服务端代理。改动代理地址无需重启 ComfyUI，保存后立即生效。");
  }

  const info = state.config || {};
  if (info.has_token) {
    bits.push(`token：${$("f-token").value.trim() ? "临时输入框" : "config.json"}（${info.token_source === "env" ? "环境变量优先" : "文件"}）`);
  } else {
    bits.push("token：未配置，按匿名公开等级浏览");
  }
  if (info.browsing_level) {
    bits.push(`账号浏览等级：${info.browsing_level}（实际可见内容以此为上限，选 Mature/X 也不会更高）`);
  }

  el.textContent = bits.join(" ");
}

/** Ask the server to validate the token and report which account it belongs to. */
async function checkToken() {
  const result = $("whoami-result");
  const typed = $("f-token").value.trim();
  result.textContent = "检测中…";

  try {
    const probe = async (token) => {
      const query = token ? `?token=${encodeURIComponent(token)}` : "";
      const res = await fetchWithTimeout(`/cph/whoami${query}`);
      return { ok: res.ok, status: res.status, data: await res.json().catch(() => ({})) };
    };

    const primary = await probe(typed);

    // A transport problem or a missing route says nothing about the token.
    if (!primary.ok && primary.status !== 401) {
      const text = `检测失败：HTTP ${primary.status}${primary.data.error ? " · " + primary.data.error : ""}`;
      result.textContent = text;
      log(text + (primary.status === 404 ? "（后端尚未重启，这个接口还不存在）" : ""), "err");
      return;
    }

    if (primary.data.ok) {
      result.textContent =
        `${typed ? "输入框里的" : "配置文件里的"}token 有效 · 账号 ${primary.data.username}` +
        `（${primary.data.status}）${primary.data.isMember ? " · 会员" : " · 非会员"}`;
      log(`token 有效（${typed ? "输入框" : "配置文件"}）：${primary.data.username}`, "ok");
      return;
    }

    // The typed token failed. Check whether the stored one still works, because
    // the typed value silently overrides config.json for every request.
    if (typed) {
      const stored = await probe("");
      if (stored.data.ok) {
        result.textContent =
          `输入框里的 token 无效，但配置文件里的有效（${stored.data.username}）。` +
          "当前浏览用的却是输入框那个 —— 清空输入框即可恢复。";
        log("输入框 token 无效，配置文件 token 有效；浏览正在使用无效的那个", "err");
        return;
      }
    }

    result.textContent = `token 无效：${primary.data.reason || "未知原因"}`;
    log(`token 无效：${primary.data.reason}`, "err");
  } catch (error) {
    result.textContent = `检测失败：${error.message}`;
    log(`token 检测请求失败：${error.message}`, "err");
  }
}



/** Query-string builder mirroring what the server route does server-side. */
function filtersToQuery(filters, withMeta) {
  const params = new URLSearchParams();
  params.set("limit", String(filters.limit || 50));
  if (withMeta) params.set("withMeta", "true");
  for (const key of ["cursor", "username", "postId", "modelId", "modelVersionId",
                     "browsingLevel", "period", "sort", "type"]) {
    let value = filters[key];
    if (value === undefined || value === null) continue;
    // A whitespace-only field must never reach the wire as a real filter.
    if (typeof value === "string") {
      value = value.trim();
      if (!value) continue;
    }
    params.set(key, String(value));
  }
  if (filters.baseModels?.length) {
    params.set("baseModels", filters.baseModels.join(","));
  }
  if (filters.tags?.length) params.set("tags", filters.tags.join(","));
  return params;
}

/**
 * GET a Civitai JSON endpoint through whichever path is active.
 * The API sends `access-control-allow-origin: *`, so in browser mode the
 * browser can read these directly and the server is bypassed entirely.
 */
async function civitaiGet(path, params, token) {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params || {})) {
    if (value === undefined || value === null || value === "") continue;
    search.set(key, String(value));
  }
  const used = token || $("f-token").value.trim();
  if (used) search.set("token", used);

  const headers = { Accept: "application/json" };
  if (used && isBrowserMode()) headers.Authorization = `Bearer ${used}`;

  const base = isBrowserMode() ? CIVITAI_API : "/cph";
  const res = await fetchWithTimeout(`${base}${path}?${search}`, { headers });
  const body = await res.json().catch(() => null);
  if (!res.ok) throw new Error(shortApiError(body) || `HTTP ${res.status}`);
  return body;
}


/** Fetch a page of images through whichever path is active. */
async function fetchImagePage(filters, withMeta) {
  const token = $("f-token").value.trim();

  if (!isBrowserMode()) {
    return postJSON("/cph/images", { filters, withMeta, token });
  }

  const params = filtersToQuery(filters, withMeta);
  const headers = { Accept: "application/json" };
  if (token) headers.Authorization = `Bearer ${token}`;

  const res = await fetchWithTimeout(`${CIVITAI_API}/images?${params}`, { headers });
  const body = await res.json().catch(() => null);
  if (!res.ok) {
    throw new Error(shortApiError(body) || `HTTP ${res.status}`);
  }
  return {
    items: body.items || [],
    nextCursor: body.metadata?.nextCursor || null,
  };
}

/** The API's ZodError payloads are enormous; keep the first useful line. */
function shortApiError(body) {
  const raw = body?.error?.message || body?.message || body?.error;
  if (!raw) return null;

  if (typeof raw === "string") {
    // The API ships Zod issues as a JSON string inside .message; unwrap it so
    // the banner shows "Invalid option: expected one of ..." instead of JSON.
    const trimmed = raw.trim();
    if (trimmed.startsWith("[")) {
      try {
        return shortApiError({ message: JSON.parse(trimmed) });
      } catch (error) {
        /* fall through to the raw-text branch */
      }
    }
    return trimmed.split("\n")[0].slice(0, 300);
  }

  if (Array.isArray(raw)) {
    const first = raw[0] || {};
    const values = Array.isArray(first.values) ? `（可选值 ${first.values.length} 个）` : "";
    return `${first.message || "参数无效"}${values}`.slice(0, 300);
  }

  return String(raw).slice(0, 300);
}

function isNetworkFailure(message) {
  return /Network error|代理|502|timeout|Timeout|Failed to fetch|ERR_/i.test(String(message));
}



function log(text, cls) {
  const el = $("run-log");
  const line = document.createElement("div");
  if (cls) line.className = cls;
  line.textContent = `${new Date().toLocaleTimeString()}  ${text}`;
  el.appendChild(line);
  el.scrollTop = el.scrollHeight;
}

async function postJSON(path, body) {
  const res = await fetchWithTimeout(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

function readFilters() {
  const baseModels = baseModelPicker.getSelected();
  const tagNames = tagPicker.getSelected();
  const f = {
    sort: $("f-sort").value,
    period: $("f-period").value,
    limit: Number($("f-limit").value) || 50,
    type: $("f-type").value,
  };
  // One box for either form: digits mean a user id, anything else a username.
  const author = $("f-author").value.trim();
  if (author) {
    if (/^\d+$/.test(author)) f.userId = author;
    else f.username = author;
  }
  if ($("f-modelId").value.trim()) f.modelId = $("f-modelId").value.trim();
  if ($("f-modelVersionId").value.trim()) f.modelVersionId = $("f-modelVersionId").value.trim();
  if ($("f-postId").value.trim()) f.postId = $("f-postId").value.trim();
  f.browsingLevel = Number($("f-level").value) || 1;
  if (baseModels.length) f.baseModels = baseModels;
  if (tagNames.length) f.tagNames = tagNames;
  for (const key of Object.keys(f)) {
    if (f[key] === "") delete f[key];
  }
  return f;
}



async function resolveTagIds(names) {
  // The numeric ids only exist inside the tag page's HTML, and that page sends
  // no CORS header, so this one step always goes through the server.
  const data = await postJSON("/cph/tags/resolve", { names });
  if (data.unresolved?.length) {
    // Never silently drop a tag: an ignored filter would look like it applied.
    throw new Error(`无法解析标签 ID：${data.unresolved.join(", ")}`);
  }
  return Object.values(data.ids || {});
}


/* ------------------------------------------------------------------ */
/* base model picker                                                  */
/* ------------------------------------------------------------------ */

const baseModelState = { all: [], image: [] };


/* ------------------------------------------------------------------ */
/* full-size viewer                                                    */
/* ------------------------------------------------------------------ */

const viewer = { index: -1 };

function fullSizeUrl(item) {
  // The route accepts a width, so the server can still hand over something
  // that is smaller than the original; the browser-mode path has no proxy.
  return isBrowserMode()
    ? item.url
    : `/cph/image?w=1600&url=${encodeURIComponent(item.url)}`;
}

function openViewer(index) {
  const item = state.items[index];
  if (!item) return;

  viewer.index = index;

  const image = $("viewer-img");
  const video = $("viewer-video");
  if (isVideoItem(item)) {
    // The mp4 is streamed through the plugin, because the browser cannot
    // reach the CDN on its own, and the route forwards Range requests so
    // the clip can be scrubbed instead of only played from the start.
    image.removeAttribute("src");
    image.hidden = true;
    video.hidden = false;
    video.src = isBrowserMode()
      ? item.url
      : `/cph/media?url=${encodeURIComponent(item.url)}`;
    const still = thumbnailOf(item) || item.url;
    video.poster = isBrowserMode()
      ? still
      : `/cph/image?w=960&url=${encodeURIComponent(still)}`;
    video.load();
  } else {
    video.pause();
    video.removeAttribute("src");
    video.hidden = true;
    image.hidden = false;
    image.src = fullSizeUrl(item);
    image.alt = `civitai ${item.id}`;
  }

  $("viewer-open").href = `${sourceHost()}/images/${item.id}`;
  $("viewer-title").textContent = `#${index + 1} / ${state.items.length} · ${item.baseModel || ""} · ${item.username || ""}`;

  const prompt = promptTextOf(item);
  const negative = (item.meta && item.meta.negativePrompt) || "";
  $("viewer-meta").textContent = "";
  const line = document.createElement("div");
  line.textContent = prompt || "（这张图没有记录 prompt）";
  $("viewer-meta").appendChild(line);
  if (negative) {
    const neg = document.createElement("div");
    neg.className = "neg";
    neg.textContent = `负向：${negative}`;
    $("viewer-meta").appendChild(neg);
  }

  $("viewer").hidden = false;
}

function closeViewer() {
  $("viewer").hidden = true;
  $("viewer-img").removeAttribute("src");
  const video = $("viewer-video");
  video.pause();
  video.removeAttribute("src");
  setZoom(false);
  viewer.index = -1;
}

/** Toggle between fitting the whole image and showing it at 1:1 pixels. */
function setZoom(zoomed) {
  const stage = $("viewer-stage");
  const button = $("viewer-zoom");
  stage.classList.toggle("zoomed", zoomed);
  button.classList.toggle("on", zoomed);
  button.title = zoomed ? "适应窗口（Z）" : "切换 1:1 原始大小（Z）";
}


function stepViewer(delta) {
  if (viewer.index < 0 || !state.items.length) return;
  const next = (viewer.index + delta + state.items.length) % state.items.length;
  openViewer(next);
}

/* ------------------------------------------------------------------ */
/* base model picker                                                  */
/* ------------------------------------------------------------------ */

async function initBaseModels() {
  try {
    const res = await fetchWithTimeout("/cph/base-models");
    const data = await res.json();
    baseModelState.all = data.all || [];
    baseModelState.image = data.image || [];
    refreshBaseModelOptions();
  } catch (error) {
    if (isNetworkFailure(error.message)) {
      showBanner(`base model 列表加载失败：${error.message}`);
    } else {
      setStatus(`base model 列表加载失败：${error.message}`);
    }
  }
}

function refreshBaseModelOptions() {
  baseModelPicker.setOptions(
    $("f-bm-all").checked ? baseModelState.all : baseModelState.image
  );
}

const tagState = { pool: [], timer: null };

async function initTags() {
  try {
    const data = await civitaiGet("/tags", { query: "", limit: 200 });
    tagState.pool = (data.tags || data.items || []).map((t) => t.name).filter(Boolean);
    tagPicker.setOptions(tagState.pool);
  } catch (error) {
    if (isNetworkFailure(error.message)) {
      showBanner(`标签列表加载失败：${error.message}`);
      setStatus("标签不可用（代理问题）");
    } else {
      setStatus(`标签列表加载失败：${error.message}`);
    }
  }
}

function searchTags(query) {
  const needle = query.trim().toLowerCase();
  if (!needle) {
    tagPicker.setOptions(tagState.pool);
    return;
  }
  // The API's fuzzy search is very noisy, so filtering the loaded names is
  // both faster and more predictable.
  tagPicker.setOptions(tagState.pool.filter((name) => name.toLowerCase().includes(needle)));
}



/* ------------------------------------------------------------------ */
/* browsing                                                           */
/* ------------------------------------------------------------------ */

/** Resolve the tag names into the numeric ids /images insists on. */
async function withResolvedTags(filters) {
  if (!filters.tagNames || !filters.tagNames.length) return filters;
  try {
    const resolved = await resolveTagIds(filters.tagNames);
    if (resolved.length) filters.tags = resolved;
  } catch (error) {
    throw new Error(`标签解析失败：${error.message}`);
  }
  delete filters.tagNames;
  return filters;
}

/** Items fetched per request while paging, and the cap on a single jump. */
const CHUNK = 200;
const MAX_JUMP_PAGES = 300;

/**
 * Fetch `count` items starting at `offset`.
 *
 * Civitai only honours `page` when filtering by modelId without a version, so
 * the general path walks cursors — but in big chunks. A 200-item chunk covers
 * four 50-item pages, and every chunk is cached, so paging through it costs one
 * request per four pages instead of one per page.
 */
async function fetchRange(offset, count) {
  const filters = await withResolvedTags(readFilters());
  const pageSize = Number($("f-limit").value) || 50;

  // Fast path: modelId without modelVersionId honours ?page= (cap page*limit<=1000).
  if (filters.modelId && !filters.modelVersionId) {
    const page = Math.floor(offset / pageSize) + 1;
    if (page * pageSize <= 1000) {
      const data = await fetchImagePage(
        { ...filters, limit: pageSize, page, cursor: undefined },
        $("f-withMeta").checked
      );
      const items = data.items || [];
      // An empty page means the offset ran past the end of the model's images,
      // even though the API still hands back a nextCursor.
      return { items, hasMore: items.length > 0 && Boolean(data.nextCursor) };
    }
  }

  const chunkIndex = Math.floor(offset / CHUNK);
  const within = offset % CHUNK;

  let items = state.chunkCache.get(chunkIndex);

  if (!items) {
    // Make sure we know which cursor starts this chunk, walking one request
    // per chunk and caching what each of those requests returned.
    while (state.chunkCursors[chunkIndex] === undefined) {
      const from = state.chunkCursors.length - 1;
      const probe = await fetchImagePage(
        { ...filters, limit: CHUNK, cursor: state.chunkCursors[from] },
        $("f-withMeta").checked
      );
      if (!probe.nextCursor) {
        state.hasMore = false;
        state.chunkCache.set(from, probe.items || []);
        return { items: probe.items || [], hasMore: false, exhausted: true };
      }
      state.chunkCache.set(from, probe.items || []);
      state.chunkCursors.push(probe.nextCursor);
    }

    // Chunk 0 has a known cursor (null = from the start) but no cached items
    // yet, so it still has to be fetched.
    const data = await fetchImagePage(
      { ...filters, limit: CHUNK, cursor: state.chunkCursors[chunkIndex] },
      $("f-withMeta").checked
    );
    items = data.items || [];
    state.chunkCache.set(chunkIndex, items);
    state.hasMore = Boolean(data.nextCursor);
  }

  return {
    items: items.slice(within, within + count),
    hasMore: Boolean(state.chunkCursors[chunkIndex + 1]) || items.length > within + count,
  };
}

/** Reset paging and show page 1. */
async function fetchFirstPage() {
  if (state.loading) return;
  state.loading = true;
  $("btn-fetch").disabled = true;
  setStatus("拉取中…");
  try {
    state.page = 1;
    state.lastPage = 1;
    state.chunkCursors = [null];
    state.chunkCache = new Map();
    state.hasMore = true;
    state.all.clear();
    const result = await fetchRange(0, pageSize());
    showPage(result.items, 1);
    clearBanner();
  } catch (error) {
    reportFetchFailure(error, null);
  } finally {
    state.loading = false;
    $("btn-fetch").disabled = false;
  }
}

function pageSize() {
  return Math.max(1, Math.min(200, Number($("f-limit").value) || 50));
}

/** Show a specific page, reusing cached chunks where possible. */
async function goToPage(pageNumber) {
  const target = Math.max(1, Math.floor(pageNumber) || 1);
  if (state.loading || target === state.page) return;
  if (!state.hasMore && target > state.lastPage) return;

  const jump = Math.abs(target - state.page);
  if (jump > MAX_JUMP_PAGES) {
    setStatus(`一次最多跳 ${MAX_JUMP_PAGES} 页（当前要跳 ${jump} 页），请分几次跳`);
    return;
  }

  state.loading = true;
  setStatus(target > state.page ? `正在翻到第 ${target} 页…` : `正在回到第 ${target} 页…`);
  try {
    const size = pageSize();
    const result = await fetchRange((target - 1) * size, size);
    state.hasMore = result.hasMore;
    showPage(result.items, result.exhausted ? Math.min(target, state.lastPage) : target);
    clearBanner();
  } catch (error) {
    reportFetchFailure(error, state.page);
  } finally {
    state.loading = false;
  }
}

function showPage(items, pageNumber) {
  const keepPromptOnly = $("f-only-prompt").checked;
  const shown = [];
  let hidden = 0;

  for (const item of items || []) {
    state.all.set(item.id, item);
    const hasPrompt = hasPromptFor(item);
    if (keepPromptOnly && !hasPrompt) {
      hidden += 1;
      continue;
    }
    shown.push(item);
  }

  state.items = shown;
  state.page = pageNumber;
  state.lastPage = Math.max(state.lastPage, pageNumber);
  render();

  const hiddenNote = hidden ? `，已隐藏 ${hidden} 张无 prompt` : "";
  setStatus(`第 ${pageNumber} 页：显示 ${shown.length} 张${hiddenNote}`);
}

/** Is this item a video? The API says so with "type". */
function isVideoItem(item) {
  return String((item && item.type) || "").toLowerCase() === "video";
}

/**
 * The site a source link should point at.
 *
 * civitai.com redirects its mature library to civitai.red, so a link that
 * goes straight to the second domain saves the user that extra hop.
 */
function sourceHost() {
  return (state.config && state.config.source_host) || "https://civitai.red";
}

/** The still frame Civitai generated for a video post. */
function thumbnailOf(item) {
  const thumb = item && item.thumbnail;
  if (thumb && typeof thumb === "object") return thumb.url || "";
  return "";
}

/**
 * The prompt text of an item, even when it only lives in the workflow.
 *
 * A video often keeps its prompt inside the embedded ComfyUI graph instead
 * of in meta.prompt, so the text is dug out of the graph as well.
 */
function promptTextOf(item) {
  const meta = (item && item.meta) || {};
  if (typeof meta.prompt === "string" && meta.prompt.trim()) return meta.prompt;

  const graph = meta.comfy || meta.workflow;
  if (graph && typeof graph === "object" && Array.isArray(graph.nodes)) {
    for (const node of graph.nodes) {
      if (!node || node.type !== "CLIPTextEncode") continue;
      const values = node.widgets_values;
      const text = Array.isArray(values) ? values[0] : values;
      if (typeof text === "string" && text.trim()) return text;
    }
  }
  return "";
}

function hasPromptFor(item) {
  // The server decides this, because a video keeps its prompt inside the
  // embedded workflow rather than in meta.prompt, and the two sides must
  // agree on what "has a prompt" means.
  if (item && typeof item.hasPrompt === "boolean") return item.hasPrompt;
  const meta = (item && item.meta) || {};
  if (typeof meta.prompt === "string" && meta.prompt.trim()) return true;
  return Boolean(meta.workflow || meta.comfy);
}

function reportFetchFailure(error, currentPage) {
  const message = String(error.message);
  if (/start again|cannot be continued/i.test(message)) {
    state.chunkCursors = [null];
    state.chunkCache = new Map();
    state.hasMore = true;
    showBanner(`翻页游标已失效：${message}`);
    setStatus("游标失效，请重新点「拉取」");
  } else if (isNetworkFailure(message)) {
    showBanner(`拉取失败：${message}`);
    setStatus("代理或网络不可用");
  } else {
    showBanner(`拉取失败：${message}`);
    setStatus("拉取失败");
  }
  if (currentPage) setStatus(`停留在第 ${currentPage} 页`);
}

/** The control bar is rendered twice — above the grid and below it — so every
 * value it shows has to reach both copies. The bottom one is a clone of the
 * top one with "-b" on its ids, which keeps the two from drifting apart. */
const BAR_SUFFIXES = ["", "-b"];

function setBarText(id, value) {
  for (const suffix of BAR_SUFFIXES) {
    const el = $(id + suffix);
    if (el) el.textContent = value;
  }
}

function setBarDisabled(id, disabled) {
  for (const suffix of BAR_SUFFIXES) {
    const el = $(id + suffix);
    if (el) el.disabled = disabled;
  }
}

/** Copy the top control bar to the bottom of the grid. */
function buildBottomControls() {
  const slot = $("controls-bottom");
  const copy = $("controls-top").cloneNode(true);
  copy.id = "controls-bottom";
  copy.classList.add("controls-bottom");
  for (const el of copy.querySelectorAll("[id]")) el.id = el.id + "-b";
  slot.replaceWith(copy);
}

function updatePager() {
  const total = String(state.hasMore ? state.lastPage + 1 : state.lastPage);
  setBarText("pg-cur", String(state.page));
  setBarText("pg-total", total);
  setBarDisabled("pg-prev", state.page <= 1);
  setBarDisabled("pg-first", state.page <= 1);
  setBarDisabled("pg-next", !state.hasMore);
  setBarDisabled("pg-last", !state.hasMore);
  for (const suffix of BAR_SUFFIXES) {
    const input = $("pg-input" + suffix);
    if (input && document.activeElement !== input) input.value = String(state.page);
  }
}


function card(item, index) {
  const el = document.createElement("div");
  el.className = "card" + (state.selected.has(item.id) ? " selected" : "");
  el.dataset.id = item.id;

  const isVideo = isVideoItem(item);
  const img = document.createElement("img");
  img.loading = "lazy";
  img.decoding = "async";
  // A video is served as an mp4, which an <img> cannot show at all, so the
  // card uses the still frame Civitai generated for it. That is a fraction
  // of the size, and the mp4 is only pulled once the clip is opened.
  const preview = isVideo ? (thumbnailOf(item) || item.url) : item.url;
  // The browser cannot reach image.civitai.com on its own here, so images are
  // streamed through the plugin, which uses the outbound proxy and downscales
  // them. Saving originals is a separate, explicit action.
  img.src = isBrowserMode()
    ? preview
    : `/cph/image?w=480&url=${encodeURIComponent(preview)}`;
  img.alt = `civitai ${item.id}`;
  img.addEventListener("error", () => {
    el.classList.add("broken");
    img.remove();
  });
  el.appendChild(img);

  if (isVideo) {
    el.classList.add("video");
    const play = document.createElement("span");
    play.className = "playbadge";
    play.textContent = "▶";
    el.appendChild(play);
  }

  const idx = document.createElement("div");
  idx.className = "idx";
  idx.textContent = `#${index + 1}`;
  el.appendChild(idx);

  // Opening the Civitai page is a manual action for the user: the public API
  // exposes reaction counters read-only, so liking has to happen on the site.
  const open = document.createElement("a");
  open.className = "openlink";
  open.href = `${sourceHost()}/images/${item.id}`;
  open.target = "_blank";
  open.rel = "noopener noreferrer";
  open.title = "在 Civitai 打开原页";
  open.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/></svg>';
  open.addEventListener("click", (event) => event.stopPropagation());
  el.appendChild(open);

  const meta = document.createElement("div");
  meta.className = "meta";
  const left = document.createElement("span");
  left.className = "who";

  const badges = document.createElement("span");
  badges.className = "badges";
  const hasPrompt = hasPromptFor(item);
  if (hasPrompt) badges.appendChild(badge("wf", "prompt"));
  else badges.appendChild(badge("noprompt", "no prompt"));
  if (item.nsfwLevel && item.nsfwLevel !== "None") badges.appendChild(badge("", item.nsfwLevel));
  left.appendChild(badges);

  const name = document.createElement("span");
  name.className = "name";
  name.textContent = item.username || "";
  if (item.username) {
    name.classList.add("clickable");
    name.title = "点击以此作者作为筛选条件";
    name.addEventListener("click", (event) => {
      event.stopPropagation();
      setAuthorFilter(item.username);
      setStatus(`已按作者 ${item.username} 筛选，点「拉取」生效`);
    });
  }
  left.appendChild(name);

  const right = document.createElement("span");
  right.className = "tag";
  right.textContent = item.baseModel || "";
  meta.append(left, right);
  el.appendChild(meta);

  el.addEventListener("click", () => {
    if (state.selected.has(item.id)) state.selected.delete(item.id);
    else state.selected.add(item.id);
    el.classList.toggle("selected");
    updateSelectedCount();
  });
  el.title = "单击选择 · 双击看原图";
  el.addEventListener("dblclick", (event) => {
    event.stopPropagation();
    openViewer(index);
  });

  return el;
}

function badge(cls, text) {
  const el = document.createElement("span");
  el.className = "badge" + (cls ? " " + cls : "");
  el.textContent = text;
  return el;
}

function render() {
  const grid = $("grid");
  grid.textContent = "";
  state.items.forEach((item, index) => grid.appendChild(card(item, index)));
  setBarText("count", `第 ${state.page} 页显示 ${state.items.length} 张`);
  updateSelectedCount();
  updatePager();
}

function refreshSelectionStyles() {
  for (const el of $("grid").children) {
    el.classList.toggle("selected", state.selected.has(Number(el.dataset.id)));
  }
  // The select buttons change the selection without re-rendering the grid,
  // so the counter has to be refreshed here or it keeps the old number.
  updateSelectedCount();
}

function updateSelectedCount() {
  setBarText("selected-count", `已选 ${state.selected.size}`);
}

/** Selection spans pages, so resolve ids through the session-wide map. */
function selectedItems() {
  return [...state.selected].map((id) => state.all.get(id)).filter(Boolean);
}

/** The server route flattens this to `file`; a direct API call keeps `files`. */
function primaryFileName(version) {
  const files = version?.files || [];
  const primary = files.find((f) => f?.primary) || files[0];
  return primary?.name || "";
}

/* ------------------------------------------------------------------ */
/* model lookup                                                       */
/* ------------------------------------------------------------------ */

async function searchModels() {
  const query = $("m-query").value.trim();
  if (!query) return;

  const results = $("m-results");
  results.textContent = "搜索中…";
  $("m-search").disabled = true;

  try {
    const data = await civitaiGet("/models", { query, limit: 20 });
    const models = data.models || data.items || [];

    results.textContent = "";
    if (!models.length) {
      results.textContent = "没有匹配的模型";
      return;
    }
    for (const model of models) {
      results.appendChild(modelRow(model));
    }
  } catch (error) {
    results.textContent = `失败：${error.message}`;
  } finally {
    $("m-search").disabled = false;
  }
}

function modelRow(model) {
  const row = document.createElement("div");
  row.className = "m-item";

  const pick = document.createElement("span");
  pick.className = "m-name";
  pick.textContent = model.name;
  pick.title = "点击填入 modelId";
  pick.addEventListener("click", () => {
    $("f-modelId").value = model.id;
    log(`已填入 modelId=${model.id}（${model.name}）`);
    loadVersions(model);
  });

  const tag = document.createElement("span");
  tag.className = "m-tag";
  tag.textContent = `${model.type} #${model.id}`;

  row.append(pick, tag);
  return row;
}

async function loadVersions(model) {
  const wrap = $("m-versions-wrap");
  const list = $("m-versions");
  wrap.hidden = false;
  $("m-versions-title").textContent = `${model.name} 的版本`;
  list.textContent = "加载中…";

  try {
    const data = await civitaiGet(`/models/${model.id}`, {});
    const versions = data.versions || data.modelVersions || [];

    list.textContent = "";
    if (!versions.length) {
      list.textContent = "该模型没有版本数据";
      return;
    }
    for (const version of versions) {
      const row = document.createElement("div");
      row.className = "m-item";

      const pick = document.createElement("span");
      pick.className = "m-name";
      pick.textContent = version.name || `#${version.id}`;
      pick.title = "点击填入 modelVersionId";
      pick.addEventListener("click", () => {
        $("f-modelVersionId").value = version.id;
        log(`已填入 modelVersionId=${version.id}（${version.name}）`);
      });

      const tag = document.createElement("span");
      tag.className = "m-tag";
      tag.textContent = version.baseModel || "";
      tag.title = version.file || primaryFileName(version) || "";

      row.append(pick, tag);
      list.appendChild(row);
    }
  } catch (error) {
    list.textContent = `加载失败：${error.message}`;
  }
}

/* ------------------------------------------------------------------ */
/* selection hand-off and saving                                      */
/* ------------------------------------------------------------------ */

async function sendSelection() {
  const items = selectedItems();
  if (!items.length) { setStatus("没有选中任何图"); return; }
  try {
    await postJSON("/cph/selection", { items });
    setStatus(`已写入 ${items.length} 条到 CPH Prompt List`);
  } catch (error) {
    // Same reason as the run button: a failing request must say so.
    setStatus(`写入失败：${error.message}`);
    log(`写入失败：${error.message}`, "err");
  }
}

async function saveSelection() {
  const items = selectedItems();
  if (!items.length) { setStatus("没有选中任何图"); return; }

  $("btn-save").disabled = true;
  $("save-result").textContent = "保存中…";
  try {
    const result = await postJSON("/cph/save", {
      items,
      options: {
        image: $("s-image").checked,
        workflow: $("s-workflow").checked,
        meta: $("s-meta").checked,
        manifest: $("s-manifest").checked,
      },
    });
    const failed = result.errors?.length || 0;
    $("save-result").textContent = `${result.dir}（${result.entries.length} 条${failed ? `，${failed} 失败` : ""}）`;
    log(`保存完成 → ${result.dir}`, "ok");
    // Newly saved ids must not be handed back to the batch runner.
    await refreshSavedIndex();

  } catch (error) {
    $("save-result").textContent = `失败：${error.message}`;
    log(`保存失败：${error.message}`, "err");
  } finally {
    $("btn-save").disabled = false;
  }
}



async function loadWorkflow(force) {
  try {
    const res = await fetchWithTimeout("/cph/workflow");
    const data = await res.json();

    state.workflowMeta = data.meta || {};
    state.workflowInstances = data.instances || [];
    state.workflowError = data.error || "";
    state.workflowUpdated = data.updated || 0;
    state.selectedInstance = data.selected || "";
    // An older ComfyUI answers without "selected" and without per-frontend
    // graphs. The picker cannot work against it, and an empty dropdown would
    // look like a broken panel rather than an outdated backend.
    state.backendHasPicker = Object.prototype.hasOwnProperty.call(data, "selected");
    renderWorkflowSelect();
    renderVariantHint();

    if (!data.workflow) {
      setStatus("画布里还没有可同步的工作流");
      state.workflowAge = null;
      state.workflowNodes = 0;
      state.workflowHasCph = undefined;
      renderWorkflowAge();
      renderWorkflowSource();
      return;
    }

    state.workflow = data.workflow;
    state.workflowAge = data.age;
    state.workflowNodes = Object.keys(data.workflow).length;
    // The batch writes the prompt into a CivitPromptList node. If the picked
    // workflow has none, the queue stays empty and the reason is not obvious,
    // so the panel says so instead of letting the user guess.
    state.workflowHasCph = Object.values(data.workflow).some(
      (node) => node && node.class_type === "CivitPromptList"
    );

    // While a batch runs, the *running* batch keeps the graph it froze, and
    // the panel has to say so. That line lives next to the batch controls
    // ("批量基准工作流"), not here: what this picker holds is what the next
    // batch will run against, and the user may well have switched it while
    // the current batch is still going.
    if (!force && runner.running && runner.baseLockedAt) {
      renderBatchBase();
    }

    populateNodePickers();
    renderWorkflowAge();
    renderWorkflowSource();
  } catch (error) {
    /* transient */
  }
}

/**
 * List every open ComfyUI frontend, so the user can say which one they mean.
 *
 * The old "resync" button asked the page to push its graph again. That only
 * works while the page is awake and in the foreground — a background tab has
 * its timers throttled to about a minute, and with several frontends open
 * the last one to answer won. Picking from a list needs nothing from the
 * page: the server already holds each frontend's graph.
 */
function renderWorkflowSelect() {
  const select = $("wf-select");
  if (!select) return;

  const items = state.workflowInstances || [];
  const current = state.selectedInstance || "";

  // The panel re-reads the list every few seconds. Rebuilding the options
  // while the dropdown is open would close it under the user's cursor, so
  // only touch the DOM when the visible content actually changed.
  const signature = JSON.stringify([
    current,
    state.backendHasPicker,
    items.map((item) => [
      item.key, item.label, item.source, item.nodes, item.error, item.pushed,
      item.hasCph,
    ]),
  ]);
  if (select.dataset.signature === signature) return;
  select.dataset.signature = signature;

  select.textContent = "";

  const auto = document.createElement("option");
  auto.value = "";
  if (!state.backendHasPicker) {
    auto.textContent = "（后端未更新，重启 ComfyUI 后可选工作流）";
    select.appendChild(auto);
    select.value = "";
    select.disabled = true;
    select.title = "重启 ComfyUI 后，这里会列出所有打开的工作流，可选择当前使用哪个";
    return;
  }

  auto.textContent = items.length
    ? "自动（用最近改过图的那份）"
    : "自动（还没有工作流同步过来）";
  select.appendChild(auto);

  for (const item of items) {
    const option = document.createElement("option");
    option.value = item.key || "";
    const parts = [`《${item.label || "未命名工作流"}》`];
    parts.push(item.source || "未知来源");
    if (item.instance) parts.push(`(${item.instance})`);
    if (item.nodes) parts.push(`${item.nodes} 个节点`);
    if (item.hasGraph) {
      // The batch needs a CivitPromptList node to write the prompt into. A
      // workflow without one is listed but marked, so the user does not pick
      // it and then wonder why the queue stayed empty.
      parts.push(item.hasCph ? "有 CPH 节点" : "没有 CPH 节点（跑不了批量）");
    }
    if (item.error) parts.push("同步失败");
    if (!item.hasGraph) parts.push("还没同步图");
    if (item.selected) parts.push("← 当前使用");
    option.textContent = parts.join(" · ");
    select.appendChild(option);
  }

  select.value = current;
  select.disabled = !items.length;
  select.title = items.length
    ? "选择批量执行用哪个工作流（不会改变 ComfyUI 画面）"
    : "还没有工作流同步过来：打开 ComfyUI 页面并切换一次工作流即可";
}

/** Work against another workflow. */
async function selectWorkflowInstance() {
  const select = $("wf-select");
  if (!select) return;
  const key = select.value || "";
  try {
    await postJSON("/cph/workflow/select", { key });
    await loadWorkflow(true);
    const label = state.workflowMeta?.label || "未命名工作流";
    setStatus(key ? `已切到《${label}》` : "已回到自动模式（用最近改过图的那份）");
  } catch (error) {
    // The picker needs the backend that keeps every frontend's graph. An
    // older ComfyUI does not have that route. aiohttp answers an unknown
    // path with 405 for POST (only GET is registered on the catch-all), so
    // 404 is not the only sign of an outdated backend.
    const stale = /Not Found|404|405|Method Not Allowed/i.test(error.message)
      ? "（后端还是旧版本，重启一次 ComfyUI 后才有这个功能）"
      : "";
    setStatus(`切换失败：${error.message}${stale}`);
    log(`切换失败：${error.message}`, "err");
    // Put the dropdown back on what the server actually holds.
    await loadWorkflow(false);
  }
}

/**
 * Show which workflow the panel is working against, and how old it is.
 *
 * The label is the name ComfyUI puts on the workflow tab. Without it the
 * panel only shows a node list, which cannot be compared with what is
 * actually on screen.
 */
/**
 * The variant name this batch will count under.
 *
 * Same rule as the backend's saver.variant_label(): the manual override wins,
 * otherwise the workflow's tab name is used, cleaned up into a short label.
 */
function effectiveVariant(label, override) {
  let text = String(override || "").trim() || String(label || "").trim();
  text = text.replace(/\\/g, "/").split("/").pop() || "";
  if (text.includes(".")) text = text.slice(0, text.lastIndexOf("."));
  text = text.replace(/[^\w.-]+/g, "_").replace(/^[._-]+|[._-]+$/g, "");
  return text || "default";
}

/**
 * Show which variant is in effect right now.
 *
 * The variant decides what "already generated" means, so a manual override
 * that pins it — across a workflow switch — is exactly what made "I changed
 * the workflow and it skipped everything" look like a bug. Say it out loud
 * instead of leaving it in an input box.
 */
function renderVariantHint() {
  const el = $("t-variant-hint");
  if (!el) return;
  const input = $("t-variant");
  const label = (state.workflowMeta && state.workflowMeta.label) || "";
  const override = input ? input.value.trim() : "";
  const variant = effectiveVariant(label, override);

  if (!label && !override) {
    el.textContent = "还没有工作流，变体名留空时默认用「default」";
    el.className = "muted";
    return;
  }
  if (override) {
    el.textContent = `下一批变体「${variant}」· 手填的值，换工作流也不会跟着变`;
    el.className = "muted warn";
    return;
  }
  el.textContent = `下一批变体「${variant}」· 跟着工作流名走`;
  el.className = "muted";
}

function renderWorkflowAge() {
  const el = $("wf-age");
  if (!el) return;
  const age = state.workflowAge;
  if (!state.workflow) {
    el.textContent = "画布工作流：未同步（ComfyUI 页面未打开或未刷新）";
    el.className = "muted warn";
    return;
  }
  const label = (state.workflowMeta && state.workflowMeta.label) || "未命名工作流";
  const nodes = state.workflowNodes ? `${state.workflowNodes} 个节点 · ` : "";
  // The server sends a float age; showing it raw reads like a bug report.
  const seconds = Math.max(0, Math.round(Number(state.workflowAge) || 0));
  // Say which workflow this is, and that it is the one the batch will use.
  // "Which workflow am I running?" was answered by nothing at all before.
  const picked = state.selectedInstance
    ? "（下拉里选的）"
    : "（自动：最近改过图的）";
  // A workflow without the CPH node cannot take a prompt. Say it here, so the
  // reason the queue stays empty is on screen instead of in the batch log.
  const noCph =
    state.workflowHasCph === false ? " · ⚠ 没有 CPH 节点，跑不了批量" : "";
  el.textContent = `当前工作流：《${label}》 · ${nodes}${seconds} 秒前 ${picked}${noCph}`;
  el.className =
    seconds > 30 || state.workflowHasCph === false ? "muted warn" : "muted";
}

/**
 * Say where the mirrored workflow came from.
 *
 * ComfyUI Desktop's embedded browser and every open browser tab run this
 * bridge, and they all push into one server slot. Naming the winner — and
 * the losers — is the only way to tell a stale mirror from the workflow
 * that is actually on screen.
 */
function renderWorkflowSource() {
  const el = $("wf-source");
  if (!el) return;

  const meta = state.workflowMeta || {};
  const parts = [];

  if (state.workflowError) parts.push(`⚠ ${state.workflowError}`);
  if (meta.source) {
    parts.push(`来源：${meta.source}${meta.instance ? ` (${meta.instance})` : ""}`);
  }

  // The workflow that is mirrored right now is not an "other" one. In auto
  // mode there is no selection to compare against, so compare against the
  // mirror itself — otherwise the current workflow gets listed as another
  // one, and the count is off by one.
  const currentKey =
    state.selectedInstance ||
    (meta.instance && meta.path ? `${meta.instance}|${meta.path}` : "");
  const others = (state.workflowInstances || []).filter(
    (item) => item.key && item.key !== currentKey
  );
  if (others.length) {
    const names = others
      .map((item) => `《${item.label || "未命名"}》${item.source ? `(${item.source})` : ""}`)
      .join("、");
    parts.push(`另有 ${others.length} 个工作流：${names} —— 用上面的下拉选当前用哪个`);
  }

  el.textContent = parts.join("　|　");
  el.className = state.workflowError || others.length ? "muted warn" : "muted";
}

/**
 * Show the workflow the batch is pinned to.
 *
 * The runner freezes one graph when the batch starts and keeps using it, so
 * a workflow changed on the canvas afterwards does not affect a running
 * batch. Without this line the panel would show the new graph while the
 * batch quietly runs the old one.
 */
function renderBatchBase() {
  const el = $("t-base");
  if (!el) return;
  const meta = runner.baseMeta || {};
  if (!runner.baseLockedAt) {
    el.textContent = "批量基准工作流：尚未锁定（开始执行时冻结当前画布）";
    el.className = "muted";
    return;
  }
  const label = meta.label || "未命名工作流";
  const ago = Math.max(0, Math.round(Date.now() / 1000 - runner.baseLockedAt));
  // The variant decides what "already generated" means, so it belongs on
  // this line: a run that skips everything usually means the variant is
  // the one that ran before.
  const variant = runner.variant ? ` · 变体「${runner.variant}」` : "";
  el.textContent = `批量基准工作流：《${label}》 · ${meta.source || "未知来源"} · 锁定于 ${ago} 秒前${variant}`;
  el.className = ago > 300 ? "muted warn" : "muted";
}

/* ------------------------------------------------------------------ */
/* the workflow picker                                                 */
/* ------------------------------------------------------------------ */

const IMAGE_TAIL_TYPES = new Set([
  "VAEDecode", "VAEDecodeTiled", "ImageScale", "ImageUpscaleWithModel", "ImageBatch",
]);

/**
 * Find the nodes that actually write the finished image to disk.
 *
 * Matching on class_type "SaveImage" misses every custom save node, so walk the
 * graph instead: take the image tail (VAEDecode and friends) and look at what
 * consumes it. A candidate counts as a saver when it declares a
 * `filename_prefix` or its class name says Save.
 */
function findSaveNodes(workflow) {
  const entries = Object.entries(workflow || {});
  const consumersOf = (sourceId) =>
    entries
      .filter(([, node]) =>
        Object.values(node.inputs || {}).some(
          (value) => isLink(value) && String(value[0]) === String(sourceId)
        )
      )
      .map(([nodeId, node]) => ({ nodeId, node }));

  const tails = entries.filter(([, node]) => IMAGE_TAIL_TYPES.has(node.class_type));
  const downstream = [];
  for (const [tailId] of tails) {
    for (const consumer of consumersOf(tailId)) {
      if (!downstream.some((d) => d.nodeId === consumer.nodeId)) downstream.push(consumer);
    }
  }

  const looksLikeSaver = ({ node }) => {
    const type = node.class_type || "";
    const inputs = node.inputs || {};
    return (
      typeof inputs.filename_prefix === "string" ||
      /^Save/.test(type) ||
      type.includes("Save") ||
      type.includes("Write")
    );
  };

  const savers = downstream.filter(looksLikeSaver).map(({ nodeId, node }) => ({
    id: nodeId,
    text: `${node.class_type}${node.inputs?.filename_prefix ? " · " + describeValue(node.inputs.filename_prefix) : ""}`,
    linked: isLink(node.inputs?.filename_prefix),
  }));

  // No tail node found (custom pipelines): fall back to any node that both
  // consumes an image and names an output file.
  if (!savers.length) {
    for (const [nodeId, node] of entries) {
      if (looksLikeSaver({ node })) {
        savers.push({
          id: nodeId,
          text: `${node.class_type}`,
          linked: isLink(node.inputs?.filename_prefix),
        });
      }
    }
  }

  return { savers, downstream: downstream.map((d) => ({ id: d.nodeId, text: d.node.class_type })) };
}

function populateNodePickers() {
  const api = state.workflow || {};
  const clips = [];
  const negatives = [];
  const saves = [];
  const seeds = [];

  for (const [nodeId, node] of Object.entries(api)) {
    const type = node.class_type || "";
    const inputs = node.inputs || {};

    if (type === "CLIPTextEncode") {
      clips.push({ id: nodeId, text: describeValue(inputs.text) });
    }
    // Many workflows zero out the positive conditioning instead of encoding a
    // real negative, so it is a valid negative target too.
    if (type === "ConditioningZeroOut" || type === "ConditioningCombine") {
      negatives.push({ id: nodeId, text: `（${type}）` });
    }
    if (SAMPLER_TYPES.has(type)) {
      for (const key of SEED_KEYS) {
        if (typeof inputs[key] === "number") {
          seeds.push({ id: nodeId, key, text: `${key}=${inputs[key]}` });
          break;
        }
      }
    }
  }

  const found = findSaveNodes(api);
  saves.push(...found.savers);

  fillSelect("t-positive", clips, 0);
  fillSelect("t-negative", dedupeById(negatives, clips), 0);
  fillSelect("t-save", saves, 0);
  fillSelect("t-seed", seeds, 0);

  const cph = firstNodeOfType(api, "CivitPromptList");
  $("t-inject").value = cph ? "cph" : clips.length ? "clip" : "";

  renderInjectionPlan();

  if (!clips.length && !cph) setStatus("当前工作流里没有 CLIPTextEncode 或 CivitPromptList 节点");
  else if (!saves.length) {
    const tail = found.downstream.length
      ? `图像链末端只有 ${found.downstream.map((d) => d.text).join("、")}，没有写入文件的节点`
      : "没有找到图像输出节点";
    log(`提示：${tail}，新图不会落盘`, "err");
  }
}

const SAMPLER_TYPES = new Set([
  "KSampler", "KSamplerAdvanced", "SamplerCustomAdvanced", "RandomNoise",
  "BasicScheduler", "KSamplerSelect", "SeedControl",
]);
const SEED_KEYS = ["seed", "noise_seed"];

/** A ComfyUI link is `[nodeId, slotIndex]`; a literal value is anything else. */
function isLink(value) {
  return Array.isArray(value) && value.length === 2 && !Number.isNaN(Number(value[0]));
}

function describeValue(value) {
  if (isLink(value)) return `← 连线 #${value[0]}`;
  return typeof value === "string" ? value : "";
}

function firstNodeOfType(api, classType) {
  const hit = Object.entries(api).find(([, n]) => n.class_type === classType);
  return hit ? hit[0] : "";
}

/** Explain, in the panel, exactly what each queued run will do. */
function renderInjectionPlan() {
  const el = $("t-plan");
  if (!el) return;
  const api = state.workflow || {};
  const mode = $("t-inject").value;
  const parts = [];

  if (mode === "cph") {
    parts.push(`每条队列项写入 #${firstNodeOfType(api, "CivitPromptList")}.selection_json（单条，index=0）`);
  } else if (mode === "clip") {
    parts.push(`每条队列项改写 #${$("t-positive").value} 的 text`);
  } else {
    parts.push("未找到可注入的节点");
  }

  const negativeId = $("t-negative").value;
  if (negativeId) parts.push(`负向 → #${negativeId}`);

  const seedId = $("t-seed").value;
  if (seedId && $("t-vary-seed").checked) parts.push(`每条换种子 #${seedId}`);

  const saveId = $("t-save").value;
  if (saveId) {
    const linked = isLink(api[saveId]?.inputs?.filename_prefix);
    parts.push(linked ? `文件名沿用工作流连线 #${saveId}` : `文件名 → #${saveId} 覆写`);
  }

  el.textContent = parts.join(" · ");
}


function dedupeById(...lists) {
  const seen = new Set();
  const out = [];
  for (const list of lists) {
    for (const item of list) {
      if (seen.has(item.id)) continue;
      seen.add(item.id);
      out.push(item);
    }
  }
  return out;
}

function fillSelect(id, options, defaultIndex) {
  const select = $(id);
  const previous = select.value;
  select.textContent = "";
  if (!options.length) {
    const empty = document.createElement("option");
    empty.value = "";
    empty.textContent = "（无）";
    select.appendChild(empty);
    return;
  }
  for (const option of options) {
    const el = document.createElement("option");
    el.value = option.id;
    const preview = (option.text || "").replace(/\s+/g, " ").slice(0, 40);
    el.textContent = `#${option.id}${preview ? " — " + preview : ""}`;
    select.appendChild(el);
  }
  const wanted = options.some((o) => o.id === previous) ? previous : options[defaultIndex || 0].id;
  select.value = wanted;
}

/* ------------------------------------------------------------------ */
/* batch runner                                                       */
/* ------------------------------------------------------------------ */

function currentRunId() {
  if (!runner.runId) {
    const now = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    runner.runId = `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}_${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}`;
  }
  return runner.runId;
}

/** Reload the "already saved" index after a save, so a later run skips them. */
async function refreshSavedIndex() {
  try {
    const res = await fetchWithTimeout("/cph/saved");
    const data = await res.json();
    state.saved = new Map(Object.entries(data.items || {}));
    $("t-saved-count").textContent = `${data.count || 0} 条`;
  } catch (error) {
    $("t-saved-count").textContent = "读取失败";
  }
}

async function parsedItems(ids) {
  const items = [...ids].map((id) => state.all.get(id)).filter(Boolean);
  if (!items.length) return [];
  const data = await postJSON("/cph/parse", { items });
  data.items.forEach((entry) => state.parsed.set(entry.id, entry));
  return data.items;
}

/** Options handed to the server-side runner. */
function batchOptions() {
  return {
    inject: $("t-inject").value,
    positiveNode: $("t-positive").value,
    negativeNode: $("t-negative").value,
    saveNode: $("t-save").value,
    seedNode: $("t-seed").value,
    varySeed: $("t-vary-seed").checked,
    prefix: $("t-prefix").value.trim() || "cph_runs",
    depth: Math.max(1, Number($("t-depth").value) || 10),
    // The variant names this run in the compare view. Empty means "use the
    // canvas workflow name", which is what most runs want.
    variant: $("t-variant").value.trim(),
    // Skipping is per variant: re-running the same sources under a different
    // model is the whole point of the compare view, so it must not be
    // blocked by the previous run.
    skipExisting: $("t-skip-saved").checked,
  };
}

/**
 * What the backend needs to start a batch.
 *
 * The workflow travels with the request so the runner freezes exactly the
 * graph the panel is showing, instead of whatever happens to sit in the
 * server slot at that moment. The label travels with it, so the panel can
 * later say which workflow the batch is still running.
 */
function batchPayload(entries) {
  return {
    entries,
    options: batchOptions(),
    workflow: state.workflow,
    meta: state.workflowMeta,
  };
}

/** Send the selection to the backend; it owns the pacing from here. */
async function enqueueSelected() {
  try {
    await runSelected();
  } catch (error) {
    // The request used to sit outside any try/catch, so a failing backend
    // rejected the click handler's promise and nothing was written anywhere:
    // the button looked dead and the panel said nothing at all.
    setStatus(`提交失败：${error.message}`);
    log(`提交失败：${error.message}`, "err");
  }
}

async function runSelected() {
  const ids = new Set(state.selected);
  const snapshot = await fetchWithTimeout("/cph/batch/state").then((r) => r.json()).catch(() => null);

  if (!ids.size) {
    // With nothing selected the button resumes a queue that is only loaded.
    if (snapshot && snapshot.pending) {
      await postJSON("/cph/batch/start", batchPayload([])).catch(() => {});
      await refreshBatchState();
    } else {
      setStatus("没有选中任何图");
    }
    return;
  }

  const picked = [...ids].map((id) => state.all.get(id)).filter(Boolean);
  let entries = (await parsedItems(ids)).filter((e) => e.prompt.trim());

  const withoutPrompt = picked.length - entries.length;
  if (withoutPrompt) log(`${withoutPrompt} 条没有 prompt，已跳过`, "err");

  if ($("t-dedupe").checked) {
    // The backend owns the list of ids this batch already claimed (waiting,
    // running or finished). Without it a second "start" re-queues the work
    // the first one already ran.
    if (!snapshot) {
      log("读不到后端队列状态，本次没有去重（可能重复执行）", "err");
    }
    const queued = new Set(((snapshot && snapshot.queuedIds) || []).map(String));
    const seen = new Set();
    const before = entries.length;
    entries = entries.filter((entry) => {
      const key = String(entry.id);
      if (queued.has(key) || seen.has(key)) return false;
      seen.add(key);
      return true;
    });
    const dropped = before - entries.length;
    if (dropped) {
      log(`${dropped} 条本批次已排队过（待发/执行中/已完成），已跳过；取消「同批次内自动去重」可重复执行`);
    }
  }

  if ($("t-skip-saved").checked && state.saved.size) {
    // The panel used to drop these here, but "already saved" says nothing
    // about the current model: the same source has to be allowed to run
    // again under a different variant, which is what the comparison needs.
    // The backend owns this decision now, because only it knows the variant.
    log("跳过判定交给后端（按当前变体），同一批源图换模型可重复执行");
  }

  if (!entries.length) {
    setStatus("没有需要执行的新条目");
    return;
  }

  try {
    const target = snapshot && (snapshot.accepting || snapshot.inflight)
      ? "/cph/batch/add"
      : "/cph/batch/start";
    // The workflow travels with the request either way: the user may have
    // picked a different one in the dropdown above, and the batch has to run
    // against that one — with its own variant, so the same sources are not
    // skipped as "already produced" under the previous workflow.
    const result = await postJSON(target, batchPayload(entries));
    // Report what the backend actually took, not what we sent. The runner
    // skips entries it already produced under this variant, and reporting our
    // own count made an empty queue look like a batch that had started.
    const added = typeof result.added === "number" ? result.added : (result.pending || 0);
    const skipped = result.skipped || {};
    const reasons = [];
    if (skipped.noPrompt) reasons.push(`${skipped.noPrompt} 条没有 prompt`);
    if (skipped.done) reasons.push(`${skipped.done} 条在变体「${result.variant || "default"}」下已生成过`);
    if (skipped.inBatch) reasons.push(`${skipped.inBatch} 条本批次已排队`);
    if (added > 0) {
      log(`已提交 ${entries.length} 条到后端队列（实际收下 ${added} 条）`);
      if (reasons.length) log(`跳过：${reasons.join("，")}`);
      setStatus(`后端已接管 ${added} 条`);
    } else {
      log(
        `后端一条都没收下：${entries.length} 条全部被跳过（${reasons.join("，") || "原因未知"}）`,
        "err"
      );
      setStatus("后端没有接收任何条目");
    }
    await refreshBatchState();
  } catch (error) {
    setStatus(`提交失败：${error.message}`);
  }
}

/** Mirror the server-side queue. The browser only displays it. */
async function refreshBatchState() {
  try {
    const res = await fetchWithTimeout("/cph/batch/state");
    const data = await res.json();
    runner.pendingCount = data.pending || 0;
    runner.inflightCount = data.inflight || 0;
    runner.done = data.done || 0;
    runner.failed = data.failed || 0;
    runner.running = Boolean(data.running);
    runner.baseMeta = data.workflowMeta || {};
    runner.baseLockedAt = data.workflowLockedAt || 0;
    runner.variant = data.variant || "";
    runner.queuedCount = (data.queuedIds || []).length;

    // The runner keeps its last error until the next batch starts, so it
    // is only news while the batch is still going. Once the batch is done the
    // log keeps the history and the idle panel stays clean.
    const batchState = data.accepting
      ? "运行中"
      : (data.inflight ? "收尾中" : (data.pending ? "待开始" : "空闲"));
    const batchError = (data.accepting || data.pending || data.inflight) && data.lastError
      ? ` · 出错：${data.lastError}`
      : "";
    $("run-state").textContent = batchState + batchError;
    updateCounts();
    renderBatchLog(data.log || []);
    renderBatchBase();
    renderInterrupted(data.interrupted);

  } catch (error) {
    /* the panel is only a display; a hiccup here must not look like a stall */
  }
}

/**
 * Show that a previous batch did not survive.
 *
 * ComfyUI does not restore its queue across a restart, so an interrupted
 * batch is only recoverable because the plugin kept a record of it.
 */
function renderInterrupted(info) {
  const box = $("resume-box");
  if (!box) return;

  if (!info || !info.waiting) {
    box.hidden = true;
    return;
  }

  box.hidden = false;
  const bits = [];
  if (info.variant) bits.push(`变体 ${info.variant}`);
  if (info.workflowLabel) bits.push(`工作流《${info.workflowLabel}》`);
  bits.push(`${info.done || 0} 条已完成，${info.waiting} 条没跑完`);
  if (info.failed) bits.push(`${info.failed} 条失败`);
  if (info.updatedAt) bits.push(`中断于 ${info.updatedAt}`);
  $("resume-detail").textContent = bits.join(" · ");
}

/** Continue the interrupted batch, using the workflow it was started with. */
async function resumeBatch() {
  $("btn-resume").disabled = true;
  try {
    const state = await postJSON("/cph/batch/resume", {});
    log("已接上上次中断的批次", "ok");
    setStatus("已接上，正在继续跑");
    await refreshBatchState();
  } catch (error) {
    log(`接不上：${error.message}`, "err");
    setStatus(`接不上：${error.message}`);
  } finally {
    $("btn-resume").disabled = false;
  }
}

async function discardBatch() {
  try {
    await postJSON("/cph/batch/discard", {});
    log("已丢弃上次中断的批次记录");
    setStatus("已丢弃");
    await refreshBatchState();
  } catch (error) {
    log(`丢弃失败：${error.message}`, "err");
  }
}

let lastLogLine = "";

function renderBatchLog(lines) {
  const latest = lines.length ? lines[lines.length - 1].text : "";
  if (latest && latest !== lastLogLine) {
    lastLogLine = latest;
    log(latest);
  }
}

async function stopBatch() {
  try {
    await postJSON("/cph/batch/stop", {});
    setStatus("已停止追加");
  } catch (error) {
    setStatus(`停止失败：${error.message}`);
    log(`停止失败：${error.message}`, "err");
  }
  await refreshBatchState();
}

async function clearBatch() {
  try {
    await postJSON("/cph/batch/clear", {});
    setStatus("已清空待发");
  } catch (error) {
    setStatus(`清空失败：${error.message}`);
    log(`清空失败：${error.message}`, "err");
  }
  await refreshBatchState();
}

/** Forget which ids this batch claimed, so the same set can run again. */
async function resetDedupe() {
  try {
    await postJSON("/cph/batch/reset-dedupe", {});
    setStatus("已重置去重记录");
  } catch (error) {
    setStatus(`重置失败：${error.message}`);
    log(`重置失败：${error.message}`, "err");
  }
  await refreshBatchState();
}

async function restoreQueue() {
  const saved = await fetchWithTimeout("/cph/queue").then((r) => r.json()).catch(() => null);
  const pending = (saved && saved.pending) || [];
  if (!pending.length) return;

  // An interrupted batch is the more important leftover: it knows what was
  // running and can be picked up again. The old stash is only a selection
  // that was never sent, so it waits until the user has dealt with that one.
  const state = await fetchWithTimeout("/cph/batch/state").then((r) => r.json()).catch(() => null);
  if (state && state.interrupted && state.interrupted.waiting) {
    log("检测到上次中断的批次，先处理它再恢复旧的暂存队列", "err");
    return;
  }

  try {
    // autoStart:false parks the batch until the user presses 开始执行.
    await postJSON("/cph/batch/start", {
      entries: pending,
      options: { ...batchOptions(), autoStart: false },
    });
    log(`已恢复上次暂存的 ${pending.length} 条待发队列，点「开始执行」即可继续`);
    await refreshBatchState();
  } catch (error) {
    log(`暂存队列恢复失败：${error.message}`, "err");
  }
}

function updateCounts() {
  const claimed = runner.queuedCount ? ` · 本批次已占 ${runner.queuedCount}` : "";
  $("run-counts").textContent =
    `待发 ${runner.pendingCount || 0} · 进行 ${runner.inflightCount || 0} · 完成 ${runner.done} · 失败 ${runner.failed}${claimed}`;
}

/* ------------------------------------------------------------------ */
/* wiring                                                             */
/* ------------------------------------------------------------------ */

async function initConfig() {
  try {
    const res = await fetchWithTimeout("/cph/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    const data = await res.json();
    state.config = data;
    $("token-state").textContent = data.has_token ? "token: 已配置" : "token: 未配置（公开等级）";
    $("token-detail").textContent = data.has_token
      ? `config.json 里有 token（来源：${data.token_source || "file"}）`
      : "配置文件里没有 token";

    $("n-proxy-enabled").checked = data.proxy_enabled !== false;
    $("n-proxy-url").value = data.proxy_configured || "";
    $("proxy-detected").textContent = data.proxy_detected
      ? `系统探测到：${data.proxy_detected}`
      : "系统未探测到代理";

    // Only complain when the schemes actually differ; matching addresses are
    // fine and warning about them was a false positive.
    const schemeOf = (url) => String(url || "").split(":")[0].toLowerCase();
    if (data.proxy_configured && data.proxy_detected &&
        data.proxy_configured !== data.proxy_detected &&
        schemeOf(data.proxy_configured) !== schemeOf(data.proxy_detected)) {
      $("proxy-detected").textContent += "（注意：协议不同，https:// 连本地代理会失败）";
    }

    const env = data.env_proxies || {};
    const envNames = Object.keys(env);
    if (envNames.length) {
      log(`进程内代理环境变量：${envNames.map((k) => `${k}=${env[k]}`).join("  ")}`);
      if (envNames.some((k) => env[k].startsWith("https://"))) {
        showBanner("进程内存在 https:// 开头的代理环境变量，aiohttp 会去和代理做 TLS 握手，这会让部分组件连不上。");
      }
    }
    updateProxyBadge(data.proxy);
  } catch (error) {
    /* ignore */
  }
}

function updateProxyBadge(activeProxy) {
  $("proxy-state").textContent = activeProxy ? "proxy: 已启用" : "proxy: 直连";
}

async function saveProxySettings() {
  const enabled = $("n-proxy-enabled").checked;
  const url = $("n-proxy-url").value.trim();
  try {
    const data = await postJSON("/cph/config", { proxyEnabled: enabled, proxyUrl: url });
    $("n-proxy-url").value = data.proxy_configured || "";
    updateProxyBadge(data.proxy);
    $("proxy-detected").textContent = data.proxy_detected
      ? `系统探测到：${data.proxy_detected}`
      : "系统未探测到代理";
    log(`代理设置已保存：${data.proxy || "直连"}`, "ok");
    setStatus("代理设置已保存");
  } catch (error) {
    log(`代理设置保存失败：${error.message}`, "err");
  }
}

async function saveToken(action) {
  const token = action === "save" ? $("f-token").value.trim() : "";
  if (action === "save" && !token) {
    log("token 输入框是空的，没有写入", "err");
    return;
  }
  try {
    const data = await postJSON("/cph/config", { apiToken: token });
    $("token-state").textContent = data.has_token ? "token: 已配置" : "token: 未配置（公开等级）";
    $("token-detail").textContent = data.has_token
      ? `已保存在 config.json（来源：${data.token_source || "file"}）`
      : "配置文件里没有 token";
    if (action === "save") {
      $("f-token").value = "";
      renderTokenButton();
      log("token 已写入配置文件", "ok");
      setStatus("token 已保存");
    } else {
      log("已清除配置文件里的 token", "ok");
      setStatus("token 已清除");
    }
  } catch (error) {
    log(`token 操作失败：${error.message}`, "err");
  }
}

/* ------------------------------------------------------------------ */
/* scheduled fetch                                                     */
/* ------------------------------------------------------------------ */

const scheduleState = { formLoaded: false, logRendered: "" };

/** A plain GET against the plugin's own routes. */
async function panelGet(path) {
  const res = await fetchWithTimeout(path);
  const data = await res.json().catch(() => null);
  if (!res.ok) throw new Error((data && data.error) || `HTTP ${res.status}`);
  return data;
}

function readSchedule() {
  return {
    enabled: $("sc-enabled").checked,
    frequency: $("sc-frequency").value,
    weekday: Number($("sc-weekday").value) || 0,
    time: $("sc-time").value || "09:00",
    count: Number($("sc-count").value) || 100,
    media: $("sc-media").value,
    onlyPrompt: $("sc-only-prompt").checked,
    skipSaved: $("sc-skip-saved").checked,
  };
}

/** Fill the form from the stored schedule. Only on load and after a save —
 * a poll must never overwrite what the user is typing. */
function applyScheduleForm(cfg) {
  if (!cfg) return;
  if (cfg.enabled !== undefined) $("sc-enabled").checked = !!cfg.enabled;
  if (cfg.frequency) $("sc-frequency").value = cfg.frequency;
  if (cfg.weekday !== undefined) $("sc-weekday").value = String(cfg.weekday);
  if (cfg.time) $("sc-time").value = cfg.time;
  if (cfg.count) $("sc-count").value = String(cfg.count);
  if (cfg.media) $("sc-media").value = cfg.media;
  if (cfg.onlyPrompt !== undefined) $("sc-only-prompt").checked = !!cfg.onlyPrompt;
  if (cfg.skipSaved !== undefined) $("sc-skip-saved").checked = !!cfg.skipSaved;
  $("sc-weekday").disabled = cfg.frequency !== "weekly";
}

/** The status line and the log; safe to call on every poll. */
function applyScheduleStatus(data) {
  if (!data) return;
  const status = $("sc-status");
  if (data.running) {
    status.textContent = "正在执行…";
  } else if (data.config && data.config.enabled) {
    status.textContent = `下次运行 ${data.nextRun || "?"}${data.lastRun ? ` · 上次 ${data.lastRun}` : ""}`;
  } else {
    status.textContent = "未启用";
  }

  const lines = data.log || [];
  const text = lines.join("\n");
  if (text === scheduleState.logRendered) return;
  scheduleState.logRendered = text;

  const host = $("sc-log");
  host.textContent = "";
  for (const line of lines) {
    const el = document.createElement("div");
    el.textContent = line;
    host.appendChild(el);
  }
  host.scrollTop = host.scrollHeight;
}

async function saveSchedule() {
  try {
    const filters = await withResolvedTags(readFilters());
    const data = await postJSON("/cph/schedule", { ...readSchedule(), filters });
    scheduleState.formLoaded = true;
    applyScheduleForm(data.config || {});
    applyScheduleStatus(data);
    setStatus("定时任务已保存");
  } catch (error) {
    setStatus(`保存定时任务失败：${error.message}`);
  }
}

async function runScheduleNow() {
  try {
    const filters = await withResolvedTags(readFilters());
    const data = await postJSON("/cph/schedule/run", {
      config: { ...readSchedule(), filters },
    });
    applyScheduleStatus(data);
    setStatus(data.started ? "已开始执行" : "已经在执行了");
  } catch (error) {
    setStatus(`执行失败：${error.message}`);
  }
}

async function pollSchedule() {
  try {
    const data = await panelGet("/cph/schedule");
    if (!scheduleState.formLoaded) {
      scheduleState.formLoaded = true;
      applyScheduleForm(data.config || {});
    }
    applyScheduleStatus(data);
  } catch (error) {
    // An older ComfyUI without the route: say so once, then stay quiet.
    if (!scheduleState.logRendered) {
      scheduleState.logRendered = "x";
      $("sc-status").textContent = "后端未更新（重启 ComfyUI 后可用）";
    }
  }
}

function initSchedule() {
  $("sc-save").addEventListener("click", saveSchedule);
  $("sc-run").addEventListener("click", runScheduleNow);
  $("sc-frequency").addEventListener("change", () => {
    $("sc-weekday").disabled = $("sc-frequency").value !== "weekly";
  });
  pollSchedule();
  setInterval(pollSchedule, 3000);
}

/* On a narrow screen the tasks pane is a drawer over the grid: a 380px
   column would take the whole screen of a phone, so it slides in from
   the right when the user asks for it, and the grid stays reachable.
   On a wide screen the button is hidden and the pane sits in the
   grid as before. */
function setupTasksDrawer() {
  const body = document.body;
  const toggle = $("btn-tasks");
  const setOpen = (open) => {
    body.classList.toggle("tasks-open", open);
    toggle.setAttribute("aria-expanded", open ? "true" : "false");
  };
  toggle.addEventListener("click", () => {
    setOpen(!body.classList.contains("tasks-open"));
  });
  $("btn-tasks-close").addEventListener("click", () => setOpen(false));
  $("tasks-backdrop").addEventListener("click", () => setOpen(false));
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && body.classList.contains("tasks-open")) {
      setOpen(false);
    }
  });
}

function init() {
  buildBottomControls();
  setupTasksDrawer();
  $("f-bm-all").addEventListener("change", refreshBaseModelOptions);
  $("f-bm-none").addEventListener("change", (event) => {
    if (!event.target.checked) return;
    baseModelPicker.clearSelection();
    event.target.checked = false;
  });

  $("n-browser-mode").addEventListener("change", (event) => {
    setMode(event.target.checked ? "browser" : "server");
    fetchFirstPage();
  });
  $("n-proxy-enabled").checked = true;
  $("n-browser-mode").checked = isBrowserMode();
  renderTokenButton();
  renderAuthorButton();
  renderModeDetail();

  for (const id of ["t-inject", "t-positive", "t-negative", "t-save", "t-seed", "t-vary-seed"]) {
    $(id).addEventListener("change", renderInjectionPlan);
  }
  $("t-variant").addEventListener("input", renderVariantHint);

  $("btn-fetch").addEventListener("click", () => fetchFirstPage());
  $("banner-retry").addEventListener("click", () => {
    $("banner-retry").disabled = true;
    const job = state.items.length ? goToPage(state.page) : fetchFirstPage();
    job.finally(() => {
      $("banner-retry").disabled = false;
    });
  });

  for (const suffix of BAR_SUFFIXES) {
    $("pg-first" + suffix).addEventListener("click", () => goToPage(1));
    $("pg-prev" + suffix).addEventListener("click", () => goToPage(state.page - 1));
    $("pg-next" + suffix).addEventListener("click", () => goToPage(state.page + 1));
    $("pg-last" + suffix).addEventListener("click", () => goToPage(state.lastPage + 1));
    $("pg-go" + suffix).addEventListener("click", () => goToPage(Number($("pg-input" + suffix).value)));
    $("pg-input" + suffix).addEventListener("keydown", (event) => {
      if (event.key === "Enter") goToPage(Number($("pg-input" + suffix).value));
    });
  }
  $("f-only-prompt").addEventListener("change", () => {
    if (state.items.length) showPage(state.items, state.page);
  });
  $("m-search").addEventListener("click", searchModels);
  $("m-query").addEventListener("keydown", (event) => {
    if (event.key === "Enter") searchModels();
  });
  $("m-versions-close").addEventListener("click", () => {
    $("m-versions-wrap").hidden = true;
  });
  for (const suffix of BAR_SUFFIXES) {
    $("btn-select-all" + suffix).addEventListener("click", () => {
      state.items.forEach((item) => state.selected.add(item.id));
      refreshSelectionStyles();
    });
    $("btn-select-none" + suffix).addEventListener("click", () => {
      state.selected.clear();
      refreshSelectionStyles();
    });
  }
  $("btn-send").addEventListener("click", sendSelection);
  $("btn-save").addEventListener("click", saveSelection);
  $("btn-proxy-save").addEventListener("click", saveProxySettings);
  $("btn-whoami").addEventListener("click", checkToken);
  $("btn-token-edit").addEventListener("click", () => {
    const row = $("token-row");
    row.hidden = !row.hidden;
    if (!row.hidden) $("f-token").focus();
    renderTokenButton();
  });
  $("f-token").addEventListener("input", renderTokenButton);
  $("viewer-close").addEventListener("click", closeViewer);
  $("viewer-zoom").addEventListener("click", () => {
    setZoom(!$("viewer-stage").classList.contains("zoomed"));
  });
  $("viewer-img").addEventListener("click", () => {
    setZoom(!$("viewer-stage").classList.contains("zoomed"));
  });
  $("viewer-prev").addEventListener("click", () => stepViewer(-1));
  $("viewer-next").addEventListener("click", () => stepViewer(1));
  $("viewer-backdrop").addEventListener("click", closeViewer);
  document.addEventListener("keydown", (event) => {
    if ($("viewer").hidden) return;
    if (event.key === "Escape") closeViewer();
    else if (event.key === "ArrowLeft") stepViewer(-1);
    else if (event.key === "ArrowRight") stepViewer(1);
    else if (event.key === "z" || event.key === "Z") {
      setZoom(!$("viewer-stage").classList.contains("zoomed"));
    }
  });
  // The button is the switch for the author filter: with a value set, a
  // second click cancels it. Folding the input away while the filter stays
  // applied is the trap — the list keeps coming from that author, the button
  // keeps saying who, and there is nothing left to undo it with.
  $("btn-author").addEventListener("click", () => {
    const row = $("author-row");
    const input = $("f-author");
    if (row.hidden) {
      row.hidden = false;
      input.focus();
      return;
    }
    const wasSet = Boolean(input.value.trim());
    input.value = "";
    row.hidden = true;
    renderAuthorButton();
    if (wasSet) {
      setStatus("已取消作者筛选");
      fetchFirstPage();
    }
  });
  $("f-author").addEventListener("input", renderAuthorButton);

  $("btn-token-save").addEventListener("click", () => saveToken("save"));
  $("btn-token-clear").addEventListener("click", () => saveToken("clear"));
  $("btn-run").addEventListener("click", enqueueSelected);
  $("wf-select").addEventListener("change", selectWorkflowInstance);
  $("btn-stop").addEventListener("click", stopBatch);
  $("btn-clear-queue").addEventListener("click", clearBatch);
  $("btn-reset-dedupe").addEventListener("click", resetDedupe);
  $("btn-resume").addEventListener("click", resumeBatch);
  $("btn-discard").addEventListener("click", discardBatch);

  // Paging is explicit now: no scroll-triggered loading.
  initConfig();
  initSchedule();
  initBaseModels();
  initTags();
  refreshSavedIndex();
  restoreQueue();
  refreshBatchState();
  // Display only. Pacing happens in the backend, so a backgrounded or closed
  // tab cannot stall the queue; throttling here just makes the mirror coarser.
  setInterval(refreshBatchState, 2000);
  fetchFirstPage();

  loadWorkflow(true);
  setInterval(() => loadWorkflow(false), 5000);
}

init();
