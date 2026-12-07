/**
 * Civit Prompts Hub — ComfyUI page side bridge.
 *
 * Runs inside the ComfyUI frontend and does three things:
 *   1. keeps /cph/workflow up to date with the current graph (API format)
 *   2. reports *which* workflow that graph belongs to, so the panel can show
 *      what it is really looking at instead of an anonymous node list
 *   3. writes a panel selection into the CivitPromptList node widget
 *
 * The panel itself is a standalone page (/cph/) and has no access to the
 * frontend `app` object, so this bridge is what connects the two.
 *
 * More than one frontend can be open at once — ComfyUI Desktop's embedded
 * browser plus a plain browser tab — and they all push into the same server
 * slot. Every push therefore carries the source and an instance id, so a
 * stale mirror is recognisable instead of looking like the current workflow.
 */

import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

const WORKFLOW_INTERVAL_MS = 4000;
const SELECTION_INTERVAL_MS = 1500;
const NODE_TYPE = "CivitPromptList";

/** ComfyUI Desktop is an Electron shell; a normal browser tab is not. */
const SOURCE = /electron/i.test(navigator.userAgent) ? "ComfyUI Desktop" : "浏览器";
/** Short id for this page, so two open frontends can be told apart. */
const INSTANCE = Math.random().toString(36).slice(2, 6);

let lastWorkflowHash = "";
let lastSelectionApplied = null;
let lastErrorSent = null;
let lastRefreshSeen = -1;
let syncTimer = null;
/** The tab that was last read, reused for the heartbeat query string. */
let lastTab = { label: "", path: "" };

function findTargetNode() {
  return app.graph?._nodes?.find((node) => node.type === NODE_TYPE) || null;
}

function hashString(value) {
  let hash = 0;
  const text = String(value);
  for (let i = 0; i < text.length; i++) {
    hash = (hash << 5) - hash + text.charCodeAt(i);
    hash |= 0;
  }
  return String(hash);
}

/**
 * Which workflow is on screen right now?
 *
 * The frontend shows one tab per open workflow, and the tab bar is a reka-ui
 * Tabs. The real markup (verified against the running frontend) is:
 *
 *   <div data-testid="workflow-tab" class="workflow-tab …">
 *     <button data-slot="tabs-trigger" role="tab"
 *             aria-selected="true|false" data-state="active|inactive"
 *             id="<baseId>-trigger-<workflow path>">
 *       <span class="workflow-label">…file name…</span>
 *     </button>
 *     <button data-testid="close-workflow-button">…</button>
 *   </div>
 *
 * The marker sits on the trigger *inside* the tab container, and the frontend
 * itself finds the active tab with
 * querySelector('[role="tab"][aria-selected="true"]').
 *
 * The container only carries the popover's state ("closed"), so looking for
 * the marker there finds nothing — and falling back to the first tab then
 * made the panel show one and the same workflow no matter which one was
 * actually open, which looked exactly like "resyncing never picks up the
 * other workflow".
 *
 * When no tab can be identified the name is left empty on purpose: a wrong
 * name is worse than no name.
 */
function findActiveTrigger(tabs) {
  // The trigger inside the tab container carries the marker in this build.
  const inside = tabs
    .map((tab) => tab.querySelector('[role="tab"]'))
    .find(
      (trigger) => trigger && trigger.getAttribute("aria-selected") === "true"
    );
  if (inside) return inside;

  // Some builds put the marker on the container itself.
  const onTab = tabs.find(
    (tab) =>
      tab.getAttribute("aria-selected") === "true" ||
      tab.getAttribute("data-state") === "active"
  );
  if (onTab) return onTab.querySelector('[role="tab"]') || onTab;

  // Older builds marked it with PrimeVue's ToggleButton.
  const legacy = tabs.find(
    (tab) =>
      tab.getAttribute("aria-pressed") === "true" ||
      tab.classList.contains("p-togglebutton-checked") ||
      !!tab.closest(".p-togglebutton-checked")
  );
  if (legacy) return legacy.querySelector('[role="tab"]') || legacy;

  // Only one tab open: there is nothing to confuse it with.
  if (tabs.length === 1) return tabs[0].querySelector('[role="tab"]') || tabs[0];
  return null;
}

/** The file name shown on a workflow tab. */
function readTabLabel(tab) {
  const named = tab.querySelector(".workflow-label");
  if (named) return (named.textContent || "").trim();
  return (
    Array.from(tab.querySelectorAll("span"))
      .map((el) => (el.textContent || "").trim())
      .find((text) => text.length > 0) || ""
  );
}

/**
 * The workflow file path, as the frontend encodes it in the tab id.
 *
 * Every tab id is "<baseId>-trigger-<workflow path>" and the baseId is the
 * same for all of them, so the shared prefix gives the path back. When the
 * ids do not look like that, the raw id is kept as an opaque token — it is
 * still unique per workflow, which is all the sync needs.
 */
function readTabPath(tabs, active) {
  const tokenOf = (tab) => tab.getAttribute("id") || tab.getAttribute("aria-controls") || "";
  const id = tokenOf(active);
  if (!id) return "";

  let prefix = id;
  for (const tab of tabs) {
    const other = tokenOf(tab);
    let i = 0;
    while (i < prefix.length && i < other.length && prefix[i] === other[i]) i++;
    prefix = prefix.slice(0, i);
  }

  const marker = "-trigger-";
  const at = prefix.indexOf(marker);
  if (at < 0) return id;
  return id.slice(at + marker.length);
}

function readWorkflowTab() {
  const tabs = Array.from(document.querySelectorAll('[data-testid="workflow-tab"]'));
  if (tabs.length) {
    const active = findActiveTrigger(tabs);
    if (!active) {
      console.warn("[cph] 认不出当前活动的工作流标签，名称留空");
      lastTab = { label: "", path: "" };
      return lastTab;
    }
    // The path lives in the trigger's id, so the shared prefix has to be
    // computed over the triggers, not over the tab containers.
    const triggers = tabs.map((tab) => tab.querySelector('[role="tab"]') || tab);
    lastTab = { label: readTabLabel(active), path: readTabPath(triggers, active) };
    return lastTab;
  }

  // Legacy layout: the workflow name is the last breadcrumb.
  const crumbs = Array.from(document.querySelectorAll(".p-breadcrumb-item-label"));
  lastTab = {
    label: (crumbs[crumbs.length - 1]?.textContent || "").trim(),
    path: "",
  };
  return lastTab;
}

/**
 * Push the current graph right after an edit, debounced.
 *
 * A timer alone leaves the server holding a stale graph whenever the tab is
 * backgrounded, because browsers throttle timers on hidden tabs. Reacting to
 * the edit itself keeps the server current regardless of focus.
 */
function scheduleSync(delay = 800) {
  clearTimeout(syncTimer);
  syncTimer = setTimeout(() => {
    lastWorkflowHash = "";   // force a send on the next tick
    syncWorkflow();
  }, delay);
}

/**
 * Tell the server that this frontend cannot produce a workflow.
 *
 * The panel keeps the last good workflow, but it has to say so: a silent
 * failure looks exactly like "the panel still shows the old workflow".
 */
function reportError(message) {
  if (message === lastErrorSent) return;
  lastErrorSent = message;
  api
    .fetchApi("/cph/workflow", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ error: message, source: SOURCE, instance: INSTANCE }),
    })
    .catch(() => {
      /* the panel will fall back to the age display */
    });
}

async function syncWorkflow() {
  const before = readWorkflowTab();
  const meta = {
    label: before.label,
    path: before.path,
    source: SOURCE,
    instance: INSTANCE,
  };

  let apiPrompt;
  try {
    const result = await app.graphToPrompt();
    // graphToPrompt() returns { workflow: <UI graph>, output: <API prompt> }.
    // Only the `output` half is shaped like what POST /prompt expects; sending
    // the wrapper makes every node look like it has no class_type.
    apiPrompt = result.output || {};
  } catch (error) {
    reportError(`画布读取失败：${error?.message || error}`);
    return;
  }

  if (!Object.keys(apiPrompt).length) {
    // An empty canvas must not wipe the mirror: the panel would lose its node
    // list and the batch would have nothing left to run against.
    reportError("ComfyUI 画布是空的，没有可同步的节点");
    return;
  }

  // Switching tabs swaps the graph; reading the label before and after the
  // graph keeps a half-finished switch from being reported as a mismatched
  // pair (new label, old nodes).
  const after = readWorkflowTab();
  if (after.label !== before.label || after.path !== before.path) {
    // The canvas moved under us while we were reading it. Try again with the
    // new tab instead of dropping the update on the floor — the old code
    // returned here silently, which is how "the other workflow never shows
    // up" looked from the panel.
    scheduleSync(300);
    return;
  }

  const hash = hashString(JSON.stringify({ workflow: apiPrompt, meta }));
  // lastErrorSent is part of the condition: after a failure the server still
  // shows the error, so the recovered graph has to be pushed even if its
  // content is unchanged.
  if (hash === lastWorkflowHash && !lastErrorSent) return;

  lastWorkflowHash = hash;
  try {
    await api.fetchApi("/cph/workflow", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ workflow: apiPrompt, ...meta }),
    });
    lastErrorSent = null;
  } catch (error) {
    reportError(`同步失败：${error?.message || error}`);
  }
}

async function syncSelection() {
  try {
    // This poll already runs every 1.5s, so it carries the instance id along
    // and doubles as a heartbeat: the server needs to know this page is
    // still open, otherwise it drops the page from the panel's list after
    // its timeout — even though the page never stopped running.
    const query = new URLSearchParams({
      instance: INSTANCE,
      label: lastTab.label || "",
      path: lastTab.path || "",
      source: SOURCE,
    });
    const response = await fetch(`/cph/selection?${query.toString()}`);
    if (!response.ok) return;
    const data = await response.json();

    // The panel can ask for a fresh copy; the counter changes on every click.
    // This poll already runs every 1.5s, so it doubles as the command channel
    // without opening another one.
    if (typeof data.refresh === "number") {
      if (lastRefreshSeen === -1) {
        lastRefreshSeen = data.refresh;
      } else if (data.refresh !== lastRefreshSeen) {
        lastRefreshSeen = data.refresh;
        scheduleSync(0);
      }
    }

    const items = data.items || [];

    const signature = hashString(JSON.stringify(items));
    if (signature === lastSelectionApplied) return;

    const node = findTargetNode();
    if (!node) {
      // No node to write into yet; retry on the next tick.
      return;
    }

    const widget = node.widgets?.find((w) => w.name === "selection_json");
    if (!widget) return;

    const value = JSON.stringify(items);
    widget.value = value;
    widget.callback?.(value);
    app.graph.setDirtyCanvas(true, true);

    lastSelectionApplied = signature;
  } catch (error) {
    // ignore transient failures
  }
}

app.registerExtension({
  name: "civit.prompts.hub.bridge",
  setup() {
    setInterval(() => syncWorkflow(), WORKFLOW_INTERVAL_MS);
    setInterval(syncSelection, SELECTION_INTERVAL_MS);
    syncWorkflow();

    // Push immediately after the graph is edited, instead of waiting for the
    // next tick: a backgrounded tab has its timers throttled to ~1/min.
    try {
      app.graph.on?.("onGraphChanged", () => scheduleSync());
    } catch (error) {
      /* older frontends have no graph event bus */
    }
    window.addEventListener("focus", () => scheduleSync(50));
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) scheduleSync(50);
    });
  },
});
