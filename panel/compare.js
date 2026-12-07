/* Produced-artefact compare page (standalone).
 *
 * The originals live under output/civitai/<run>/ and the generated images
 * under output/<prefix>/. The index is what links them, and this page is
 * where that link becomes something you can actually read.
 */

const $ = (id) => document.getElementById(id);

const PAGE_SIZE = 24;

const state = {
  groups: [],
  variant: "",
  mismatch: false,
  hideOriginal: false,
  search: "",
  shown: PAGE_SIZE,
};

let images = [];   // flat list for the step-through viewer
let viewerIndex = -1;

/** Fetch with a hard timeout, so a stuck request cannot hang the page. */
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

function setStatus(text) {
  const el = $("pairs-count");
  if (el) el.textContent = text;
}

function showBanner(message) {
  $("banner-text").textContent = message;
  $("banner").hidden = false;
}

function clearBanner() {
  $("banner").hidden = true;
}

/* ------------------------------------------------------------------ */
/* loading                                                             */
/* ------------------------------------------------------------------ */

async function refresh() {
  setStatus("加载中…");
  try {
    const res = await fetchWithTimeout("/cph/pairs");
    const data = await res.json();
    state.groups = data.groups || [];
    clearBanner();
    setStatus(`${state.groups.length} 组产出物`);
    render();
  } catch (error) {
    showBanner(`读取产出物失败：${error.message}`);
    setStatus("读取失败");
  }
}

function variantNames() {
  const names = new Set();
  state.groups.forEach((group) => {
    (group.variants || []).forEach((variant) => {
      if (variant.variant) names.add(variant.variant);
    });
  });
  return [...names].sort();
}

function renderVariantFilter() {
  const select = $("p-variant");
  const current = select.value;
  const names = variantNames();
  select.textContent = "";
  const all = document.createElement("option");
  all.value = "";
  all.textContent = "全部";
  select.appendChild(all);
  names.forEach((name) => {
    const option = document.createElement("option");
    option.value = name;
    option.textContent = name;
    select.appendChild(option);
  });
  select.value = names.includes(current) ? current : "";
  state.variant = select.value;
}

/** Does this group's generated size differ from the original's? */
function sizeMismatch(group) {
  if (!group.originalWidth || !group.originalHeight) return false;
  return (group.variants || []).some(
    (variant) =>
      variant.width &&
      variant.height &&
      (variant.width !== group.originalWidth ||
        variant.height !== group.originalHeight)
  );
}

function matchesSearch(group) {
  const needle = state.search.trim().toLowerCase();
  if (!needle) return true;
  const haystack = [
    group.id,
    group.name,
    group.prompt,
    group.baseModel,
    ...(group.variants || []).map((variant) => variant.variant),
  ]
    .filter(Boolean)
    .join(" ")
    .toLowerCase();
  return haystack.includes(needle);
}

function visibleGroups() {
  return state.groups.filter((group) => {
    const variants = group.variants || [];
    if (state.variant && !variants.some((v) => v.variant === state.variant)) {
      return false;
    }
    if (state.mismatch && !sizeMismatch(group)) return false;
    if (!matchesSearch(group)) return false;
    return true;
  });
}

/* ------------------------------------------------------------------ */
/* rendering                                                           */
/* ------------------------------------------------------------------ */

function render() {
  renderVariantFilter();

  const host = $("pairs-list");
  host.textContent = "";
  images = [];

  const groups = visibleGroups();
  $("p-visible").textContent = groups.length
    ? `显示 ${Math.min(groups.length, state.shown)} / ${groups.length} 组`
    : "";

  if (!groups.length) {
    const empty = document.createElement("div");
    empty.className = "cmp-empty";
    empty.textContent = state.groups.length
      ? "当前筛选下没有产出物"
      : "还没有产出物。先在面板保存原始素材，再跑一次批量生成。";
    host.appendChild(empty);
    return;
  }

  const slice = groups.slice(0, state.shown);
  slice.forEach((group) => host.appendChild(groupCard(group)));

  if (groups.length > state.shown) {
    const more = document.createElement("button");
    more.className = "cmp-more";
    more.textContent = `显示更多（还有 ${groups.length - state.shown} 组）`;
    more.addEventListener("click", () => {
      state.shown += PAGE_SIZE;
      render();
    });
    host.appendChild(more);
  }
}

/** One group: the original, its variants, and the prompt. */
function groupCard(group) {
  const card = document.createElement("section");
  card.className = "cmp-group";

  const head = document.createElement("div");
  head.className = "cmp-group-head";

  const id = document.createElement("span");
  id.className = "cmp-group-id";
  id.textContent = `#${group.id}`;
  head.appendChild(id);

  const name = document.createElement("span");
  name.className = "cmp-group-name";
  name.textContent = group.name || "";
  head.appendChild(name);

  const badges = document.createElement("span");
  badges.className = "cmp-group-badges";
  if (group.baseModel) {
    badges.appendChild(badge("", group.baseModel));
  }
  const count = (group.variants || []).length;
  badges.appendChild(badge(count ? "ok" : "", `${count} 个变体`));
  if (sizeMismatch(group)) badges.appendChild(badge("warn", "尺寸不一致"));
  head.appendChild(badges);
  card.appendChild(head);

  const row = document.createElement("div");
  row.className = "cmp-row";

  if (!state.hideOriginal) {
    const original = document.createElement("figure");
    original.className = "cmp-cell";
    original.appendChild(cellImage({
      file: group.original,
      group,
      kind: "original",
    }));
    original.appendChild(cellCaption({
      group,
      label: "原图",
      width: group.originalWidth,
      height: group.originalHeight,
    }));
    row.appendChild(original);
  }

  const variants = document.createElement("div");
  variants.className = "cmp-variants";
  (group.variants || []).forEach((variant) => {
    const cell = document.createElement("figure");
    cell.className = "cmp-cell";
    cell.appendChild(cellImage({ file: variant.file, group, kind: "variant", variant }));
    cell.appendChild(cellCaption({
      group,
      label: variant.variant || "未标注",
      width: variant.width,
      height: variant.height,
      variant,
    }));
    variants.appendChild(cell);
  });
  row.appendChild(variants);
  card.appendChild(row);

  const prompt = document.createElement("div");
  prompt.className = "cmp-prompt";
  const label = document.createElement("span");
  label.className = "cmp-prompt-label";
  label.textContent = "prompt";
  prompt.appendChild(label);
  prompt.appendChild(
    document.createTextNode(group.prompt || "（这张图没有记录 prompt）")
  );
  card.appendChild(prompt);

  return card;
}

function badge(cls, text) {
  const el = document.createElement("span");
  el.className = "cmp-badge" + (cls ? " " + cls : "");
  el.textContent = text;
  return el;
}

function cellImage(item) {
  const img = document.createElement("img");
  img.loading = "lazy";
  img.decoding = "async";
  img.src = `/cph/local-image?w=480&path=${encodeURIComponent(item.file)}`;
  img.alt = item.kind === "original" ? "原图" : (item.variant?.variant || "生成图");
  img.addEventListener("click", () => openViewer(item));
  img.addEventListener("error", () => {
    img.replaceWith(missingTile("图片读取失败"));
  });
  return img;
}

function missingTile(text) {
  const div = document.createElement("div");
  div.className = "cmp-missing";
  div.textContent = text;
  return div;
}

function cellCaption(item) {
  const caption = document.createElement("figcaption");

  const variant = document.createElement("span");
  variant.className = "cmp-variant" + (item.label === "原图" || item.label === "未标注" ? " unlabeled" : "");
  variant.textContent = item.label;
  caption.appendChild(variant);

  const size = document.createElement("span");
  size.className = "cmp-size";
  const dims = item.width && item.height ? `${item.width}×${item.height}` : "尺寸未知";
  size.textContent = ` ${dims}`;
  // The whole point of the view: a size that does not match the original.
  if (
    item.kind === "variant" &&
    item.group.originalWidth &&
    item.width &&
    (item.width !== item.group.originalWidth ||
      item.height !== item.group.originalHeight)
  ) {
    size.classList.add("mismatch");
    size.title = `原图 ${item.group.originalWidth}×${item.group.originalHeight}`;
  }
  caption.appendChild(size);

  const extra = document.createElement("div");
  extra.className = "cmp-extra";
  const bits = [];
  if (item.variant && item.variant.seed) bits.push(`seed ${item.variant.seed}`);
  if (item.variant && item.variant.workflow) bits.push(item.variant.workflow);
  if (item.kind === "variant" && !bits.length) bits.push(item.file.split("/").slice(-2).join("/"));
  if (bits.length) extra.textContent = bits.join(" · ");
  caption.appendChild(extra);

  return caption;
}

/* ------------------------------------------------------------------ */
/* viewer                                                              */
/* ------------------------------------------------------------------ */

function openViewer(item) {
  if (!item || !item.file) return;
  images.push(item);
  viewerIndex = images.length - 1;

  $("cmp-img").src = `/cph/local-image?path=${encodeURIComponent(item.file)}`;
  $("cmp-img").alt = item.label;

  const dims = item.width && item.height ? `${item.width}×${item.height}` : "尺寸未知";
  $("cmp-title").textContent = `${item.label} · ${dims}`;

  const meta = $("cmp-meta");
  meta.textContent = "";
  const group = item.group || {};

  const line = document.createElement("div");
  line.textContent = group.prompt || "（没有记录 prompt）";
  meta.appendChild(line);

  const info = document.createElement("div");
  info.className = "muted";
  const bits = [`#${group.id}`];
  if (group.originalWidth) bits.push(`原图 ${group.originalWidth}×${group.originalHeight}`);
  if (item.variant && item.variant.seed) bits.push(`seed ${item.variant.seed}`);
  bits.push(item.file);
  info.textContent = bits.join(" · ");
  meta.appendChild(info);

  $("cmp-viewer").hidden = false;
  updateCounter();
}

function updateCounter() {
  $("cmp-counter").textContent = images.length
    ? `${viewerIndex + 1} / ${images.length}`
    : "";
}

function closeViewer() {
  $("cmp-viewer").hidden = true;
  $("cmp-img").removeAttribute("src");
  viewerIndex = -1;
  images = [];
}

function stepViewer(delta) {
  if (viewerIndex < 0 || !images.length) return;
  const next = (viewerIndex + delta + images.length) % images.length;
  const item = images[next];
  viewerIndex = next;
  $("cmp-img").src = `/cph/local-image?path=${encodeURIComponent(item.file)}`;
  $("cmp-img").alt = item.label;
  const dims = item.width && item.height ? `${item.width}×${item.height}` : "尺寸未知";
  $("cmp-title").textContent = `${item.label} · ${dims}`;
  updateCounter();
}

/* ------------------------------------------------------------------ */
/* wiring                                                              */
/* ------------------------------------------------------------------ */

function init() {
  $("btn-pairs").addEventListener("click", refresh);
  $("banner-retry").addEventListener("click", refresh);

  $("p-variant").addEventListener("change", (event) => {
    state.variant = event.target.value;
    state.shown = PAGE_SIZE;
    render();
  });
  $("p-mismatch").addEventListener("change", (event) => {
    state.mismatch = event.target.checked;
    state.shown = PAGE_SIZE;
    render();
  });
  $("p-hide-original").addEventListener("change", (event) => {
    state.hideOriginal = event.target.checked;
    render();
  });

  let timer = null;
  $("p-search").addEventListener("input", (event) => {
    state.search = event.target.value;
    state.shown = PAGE_SIZE;
    // Wait for the typing to settle: re-rendering on every keystroke would
    // restart every image download.
    clearTimeout(timer);
    timer = setTimeout(render, 220);
  });

  $("cmp-close").addEventListener("click", closeViewer);
  $("cmp-backdrop").addEventListener("click", closeViewer);
  $("cmp-prev").addEventListener("click", () => stepViewer(-1));
  $("cmp-next").addEventListener("click", () => stepViewer(1));

  document.addEventListener("keydown", (event) => {
    if ($("cmp-viewer").hidden) return;
    if (event.key === "Escape") closeViewer();
    else if (event.key === "ArrowLeft") stepViewer(-1);
    else if (event.key === "ArrowRight") stepViewer(1);
  });

  refresh();
}

init();
