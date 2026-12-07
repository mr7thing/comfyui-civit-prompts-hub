// Offline check for the workflow-tab reader in js/sync.js.
//
// The markup below is the shape the RUNNING frontend actually renders
// (copied out of the live DOM, not out of the bundle):
//
//   <div data-state="closed" data-testid="workflow-tab" class="workflow-tab … shrink">
//     <button data-slot="tabs-trigger" role="tab" type="button"
//             aria-selected="false" data-state="inactive"
//             id="reka-tabs-v-3-trigger-workflows/Unsaved Workflow.json"
//             aria-controls="reka-tabs-v-3-content-workflows/Unsaved Workflow.json">
//       <span class="workflow-label …">Unsaved Workflow</span>
//     </button>
//     <button data-testid="close-workflow-button" …></button>
//   </div>
//
// Run: node check_sync_tabs.mjs [path-to-sync.js]
import { readFileSync } from "node:fs";
import vm from "node:vm";

const target = process.argv[2] || new URL("./js/sync.js", import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, "$1");
const src = readFileSync(target, "utf8");

const NAMES = ["findActiveTrigger", "readTabLabel", "readTabPath", "readWorkflowTab"];
const code = NAMES.map((name) => {
  // \r? before the newline: a checkout with core.autocrlf=true writes CRLF,
  // and "}\n" would never match there.
  const match = src.match(new RegExp(`^function ${name}\\([\\s\\S]*?^}\\r?\\n`, "m"));
  if (!match) return "";
  return match[0];
}).filter(Boolean).join("\n");

if (!/function readWorkflowTab/.test(code)) {
  throw new Error(`${target} 里找不到 readWorkflowTab`);
}

function makeTab({ path, filename, selected, id }) {
  const triggerAttrs = {
    "data-slot": "tabs-trigger",
    role: "tab",
    "aria-selected": selected ? "true" : "false",
    "data-state": selected ? "active" : "inactive",
    id: id ?? `reka-tabs-v-3-trigger-${path}`,
    "aria-controls": `reka-tabs-v-3-content-${path}`,
  };
  const labelSpan = { textContent: filename };
  const trigger = {
    getAttribute: (name) => triggerAttrs[name] ?? null,
    querySelector: (selector) => (selector === ".workflow-label" ? labelSpan : null),
    querySelectorAll: (selector) => (selector === "span" ? [labelSpan] : []),
    classList: { contains: () => false },
    closest: () => null,
  };
  // The tab container only carries the popover state, never the marker.
  return {
    getAttribute: (name) =>
      name === "data-testid"
        ? "workflow-tab"
        : name === "data-state"
          ? "closed"
          : null,
    querySelector: (selector) => (selector === '[role="tab"]' ? trigger : null),
    querySelectorAll: (selector) => (selector === "span" ? [labelSpan] : []),
    classList: { contains: () => false },
    closest: () => null,
  };
}

function run({ tabs = [], crumbs = [] }) {
  const context = vm.createContext({
    document: {
      querySelectorAll: (selector) => {
        if (selector === '[data-testid="workflow-tab"]') return tabs;
        if (selector === ".p-breadcrumb-item-label") return crumbs;
        return [];
      },
    },
    console,
  });
  vm.runInContext(code, context);
  return context.readWorkflowTab();
}

const checks = [];
const check = (name, actual, expected) => {
  const ok = JSON.stringify(actual) === JSON.stringify(expected);
  checks.push({ name, ok, actual, expected });
};

// 1. 三个工作流打开，第二个是当前活动页 —— 旧代码这里会返回第一个。
check(
  "活动标签 = 第二个",
  run({
    tabs: [
      makeTab({ path: "workflows/a.json", filename: "a.json", selected: false }),
      makeTab({ path: "workflows/b.json", filename: "b.json", selected: true }),
      makeTab({ path: "workflows/c.json", filename: "c.json", selected: false }),
    ],
  }),
  { label: "b.json", path: "workflows/b.json" }
);

// 2. 只开了一个工作流。
check(
  "只有一个工作流",
  run({ tabs: [makeTab({ path: "workflows/only.json", filename: "only.json", selected: true })] }),
  { label: "only.json", path: "workflows/only.json" }
);

// 3. 路径里带 "-trigger-" 也不能被截断。
check(
  "路径含 -trigger-",
  run({ tabs: [makeTab({ path: "my-trigger-wf.json", filename: "my-trigger-wf.json", selected: true })] }),
  { label: "my-trigger-wf.json", path: "my-trigger-wf.json" }
);

// 4. 认不出活动标签时不猜名字。
check(
  "多个标签但都没标活动",
  run({
    tabs: [
      makeTab({ path: "workflows/a.json", filename: "a.json", selected: false }),
      makeTab({ path: "workflows/b.json", filename: "b.json", selected: false }),
    ],
  }),
  { label: "", path: "" }
);

// 5. 旧版布局没有标签栏，走面包屑。
check(
  "旧版布局的面包屑",
  run({ crumbs: [{ textContent: "legacy-wf.json" }] }),
  { label: "legacy-wf.json", path: "" }
);

let failed = 0;
for (const item of checks) {
  if (item.ok) {
    console.log(`  ok   ${item.name}`);
  } else {
    failed++;
    console.log(`  FAIL ${item.name}\n       期望 ${JSON.stringify(item.expected)}\n       实际 ${JSON.stringify(item.actual)}`);
  }
}
console.log(failed ? `\n${failed} 项失败` : `\n全部 ${checks.length} 项通过`);
process.exit(failed ? 1 : 0);
