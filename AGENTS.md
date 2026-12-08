# AGENTS.md

本文件是给进入这个仓库的 AI agent 看的环境与约定说明。

## 这是什么

`comfyui-civit-prompts-hub` —— 一个 ComfyUI 自定义节点插件。功能是从 Civitai 浏览图片、
抽取 prompt、把原图/原 workflow/metadata 落盘，并批量把 prompt 提交给工作流生成。

## 开发路径

- 源码目录：`C:\Users\dream\Desktop\works\comfy-dev\comfyui-civit-prompts-hub`
- 以**目录联接（Junction）**挂到
  `C:\Users\dream\AppData\Local\Comfy-Desktop\ComfyUI-Installs\Comfyui\ComfyUI\custom_nodes\comfyui-civit-prompts-hub`
  所以改源码即时生效，不需要复制。
- 面板页面：`http://127.0.0.1:8188/cph/`
- 远程仓库：https://github.com/mr7thing/comfyui-civit-prompts-hub

## 改代码后要不要重启（重要，容易踩）

| 改了什么 | 需要做什么 |
|---|---|
| `panel/*.html`、`panel/*.js`、`panel/*.css` | **不用重启**，刷新页面即可（每次请求从磁盘现读） |
| `js/sync.js`（ComfyUI 页面侧扩展） | 刷新 **ComfyUI 页面**即可 |
| `*.py`（含 `nodes.py`、`routes.py`、`civitai.py`、`config.py`、`saver.py`） | **必须重启 ComfyUI**（路由和配置在启动时加载，且 `config.json` 在进程内有缓存） |

### 重启 ComfyUI 前必须先问（重要，2026-11-10 用户明确纠正）

用户会长时间挂着批量任务跑图。**擅自重启 ComfyUI 会直接打断在跑的任务**，
而且 ComfyUI 不会恢复被中断的队列 —— 那部分算力就白烧了。

所以：

1. **不要自己 `Stop-Process` 或重启 ComfyUI**，哪怕只是「验证一下新路由生效了」。
   验证可以用别的方式：直接读磁盘上的文件、跑单元测试级别的脚本、
   或者**只改前端**（`panel/*` 不用重启）。
2. 确实需要重启才能验证时，**先看队列**：`GET /queue`，
   `queue_running` 或 `queue_pending` 非空就**绝对不能重启**，要问用户。
3. 必须重启时，**先告诉用户**再动，说明为什么要重启。
4. 用户没发话、队列是空的，也不代表可以随便杀进程 —— 先问一句。

> **踩过的坑**：2026-11-10 为了验证 `/cph/compare` 路由，agent 连续重启了三次
> ComfyUI，还 `Stop-Process` 强杀过正在跑的实例。用户的原话：
> 「有不有随随便便给我重启 comfyui 啊？我有任务在跑的时候，你给我重启怎么办啊」
>
> **正确做法**：Python 改动先交付代码并说明「需要重启才生效」，
> 由用户自己决定何时重启；agent 需要验证时优先用不需要重启的手段。

调试面板时优先用 `panel.js` 的语法检查和 DOM id 交叉核对；Python 用 ComfyUI 自带解释器编译检查：

```
C:\Users\dream\AppData\Local\Comfy-Desktop\ComfyUI-Installs\Comfyui\ComfyUI\.venv\Scripts\python.exe -m compileall -q <repo>
node --check <file>.mjs
```

### ComfyUI Desktop 只是 GUI 启动器

Desktop 是个 Electron 外壳，真正的服务是 venv 里那个 python 进程。
**要让插件重新加载，只需要重启后端，不需要动 Desktop。**

后端原始启动方式（参数取自 Desktop 实际拉起后端的命令行，2026-10-20 重新核对过）：

```
cd C:\Users\dream\AppData\Local\Comfy-Desktop\ComfyUI-Installs\Comfyui
.\ComfyUI\.venv\Scripts\python.exe -s ComfyUI\main.py --feature-flag show_signin_button=true --feature-flag enable_telemetry=true --enable-assets --enable-manager --listen 0.0.0.0 --extra-model-paths-config "C:\Users\dream\AppData\Roaming\Comfy Desktop\instance-model-paths\inst-1790389481797.yaml" --input-directory C:\Users\dream\AppData\Local\Comfy-Desktop\ComfyUI-Shared\input --output-directory C:\Users\dream\AppData\Local\Comfy-Desktop\ComfyUI-Shared\output
```

注意：
- 一定要用 `.venv` 里那个解释器，用系统 python 起不来
- 工作目录是 `Comfyui`（不是 `ComfyUI`），因为参数里是相对路径 `ComfyUI\main.py`
- **模型路径、输入/输出目录这三个参数不能省**：省了模型就找不到、图也不落到 `ComfyUI-Shared\output`
- 启动很慢（要加载全部 custom_nodes），8188 通常 60 秒后才监听，别急着判失败
- 后端可以脱离 Desktop 独立运行，直接用浏览器开 `http://127.0.0.1:8188`
- 如果此时再打开 Desktop，它可能抢 8188 端口导致冲突
- **Desktop 不会自动拉起被杀掉的后端**：杀进程后必须自己按上面的命令重启，
  否则 8188 会一直空着（2026-10-20 踩过）

## 本机网络环境（务必先读，已踩过坑）

这台机器**没有直连外网**，任何出网请求都必须走本地代理。

- 代理软件：**v2rayN**（不是 Clash），安装于 `C:\v2rayN-windows-64`
- 内核：xray，单个 **mixed** 入站：`127.0.0.1:7890`，`noauth`，`udp=true`
- **代理地址必须写 `http://127.0.0.1:7890`**
- `socks5://127.0.0.1:7890` 也能用（同一端口是混合端口）
- **`https://127.0.0.1:7890` 一定失败**。aiohttp/curl 会理解为「用 TLS 连代理」，
  而 mixed 入站是明文，握手被重置，报错是
  `ClientProxyConnectionError: Cannot connect to host 127.0.0.1:7890 ssl:default`
  报错里的 `ssl:default` 就是关键线索。插件在 `config.py` 里会自动把环回地址的
  `https://` 纠正成 `http://`，别手动绕过去。
- Windows **系统代理是关闭的**（`SysProxyType=0` / 注册表 `ProxyEnable=0`），
  所以浏览器默认也连不上，需要手动开系统代理才能用「浏览器直连模式」。
- v2rayN 会在**自动更新核心时正常退出并重启**（日志里是 `AppExitAsync` + `start up`，
  不是崩溃）。2026-10-16 就发生过一次 7.25.2 → 7.25.6 的升级，期间十几秒端口不可用。
  遇到「毫无规律的连接失败」先排除这个。

排查代理问题时的取证命令：

```
Get-NetTCPConnection -State Listen | Where-Object LocalPort -ge 7890
Get-CimInstance Win32_Process -Filter "Name='xray.exe'" | Select ProcessId,CreationDate,ParentProcessId
Select-String -Path "C:\Users\dream\AppData\Local\Comfy-Desktop\ComfyUI-Installs\Comfyui\logs\comfyui.log" -Pattern "cph|7890"
```

## 用 aria2c 下模型（本机踩过的坑，2026-11-15）

Civitai 模型下载用 `aria2c` 走本地代理，**必须用 `--all-proxy`**：

```
aria2c --no-conf --continue=true --enable-dht=false --enable-peer-exchange=false \
  --bt-enable-lpd=false --async-dns=false --check-certificate=false \
  --connect-timeout=20 --timeout=30 --max-tries=20 --retry-wait=5 \
  --max-connection-per-server=4 --split=4 --min-split-size=10M --file-allocation=none \
  --all-proxy=http://127.0.0.1:7890 --dir="<目标目录>" --out="<文件名>" "<下载URL>"
```

- **`--http-proxy` 在本机 aria2 1.37 上不生效**：日志会显示
  `Connecting to <civitai.com 的真实IP>:443`（直连），而不是 `Connecting to 127.0.0.1:7890`。
  直连会被 DNS 污染 —— `civitai.com` 解析到 `199.59.149.237`（Twitter 的段），
  然后一直 `Timeout` 重试，**连 `.aria2` 控制文件都不会建**，看起来像"卡住不动"。
- 症状与判据：`aria2c` 进程在跑，但目标目录里既没有 `.aria2` 控制文件也没有数据文件
  → 先看 `--console-log-level=info` 里的 `Connecting to ...` 是代理地址还是目标 IP。
- **Civitai 下载必须带 token**（匿名 `GET` 返回 401）。token 在 `config.json` 的 `api_token`，
  URL 形如 `https://civitai.com/api/download/models/<versionId>?fileId=<fileId>&token=<token>`。
- **Civitai API 不接受 HEAD**（返回 403），探测链接要用 Range GET：
  `curl.exe -s -o NUL -L -r 0-0 --proxy http://127.0.0.1:7890 <url>`，期望 206。
- **更干净的做法：token 走 `Authorization` 头换签名地址，再让 aria2 直取 CDN**（2026-11-17 实测）：
  ```
  curl.exe -s -o NUL -D <hdr> --proxy http://127.0.0.1:7890 \
    -H "Authorization: Bearer $token" -r 0-0 \
    'https://civitai.com/api/download/models/<versionId>?fileId=<fileId>'
  ```
  响应是 **307**，Location 指向 `civitai-delivery-worker-prod.*.r2.cloudflarestorage.com/...`
  的 R2 预签名 URL（`X-Amz-Expires=86400`，24 小时有效）。把这条 URL 喂给 aria2，
  **token 就不出现在 aria2 的命令行和日志里**，不用事后擦日志。
  用 `?token=` 拼 URL 也能下，但 token 会进进程命令行和日志文件。
- **别把 `Authorization` 头直接交给 aria2**（`--header`）：aria2 会把自定义头带到重定向后的
  CDN 上，预签名 URL 和 `Authorization` 同时存在会被 S3/R2 拒（两种鉴权机制冲突）。
  所以走上面「先用 curl 换签名地址」那条路。
- **预签名 URL 不接受 HEAD**（403）：签名把 HTTP 方法也签进去了，探测只能用 Range GET。
- **千万别设 `--lowest-speed-limit`**（2026-11-16 踩过）：Civitai 的 CDN 实际是
  `civitai-delivery-worker-prod.*.r2.cloudflarestorage.com`，它会对**个别分片**限速到几 KB/s。
  aria2 一旦判定某个分片「太慢」就中止它，4 个分片轮着被判 → 整个任务 ERR 退出，
  日志里是 `errorCode=5 Too slow Downloading speed: 5499 <= 10240(B/s)`。
  去掉这个参数就没事（分片慢了自己会重试，`--max-tries=20 --retry-wait=5` 兜底）。
- **大文件要让 aria2 脱离 shell 管道**：用 `Start-Process aria2c.exe -ArgumentList @(...) -RedirectStandardOutput <log>`
  起，并**把日志重定向到文件**。两个原因：① 管道里 stdout 有缓冲，日志会被截断成
  「看起来像进程被外部杀死」（其实可能是被 `--lowest-speed-limit` 杀掉了，日志还没 flush）；
  ② 管道任务结束会连带杀掉 aria2 子进程，`.aria2` 控制文件留着就能续传。
- **多连接下载时磁盘文件大小是稀疏的，不能当进度看**：`--file-allocation=none` 下
  各分片并行写不同 offset，文件很快显示接近满大小。真实进度看 aria2 控制台
  `[#gid xx%/14GiB DL:xxMiB]` 或 `.aria2` 控制文件是否还在。
- 文件大小别信 Civitai 的 `sizeKB` 字段，直接以 `Get-Item` 的字节数为准；
  下完用 `Get-FileHash -Algorithm SHA256` 对账 Civitai 的 `hashes.SHA256`。
- Civitai 的 URN `urn:air:mossimage:checkpoint:civitai:<modelId>@<versionId>+<fileId>`
  里的 `+<fileId>` 指向具体文件；`GET /api/v1/models/<modelId>` 返回的
  `modelVersions[].files[].metadata.fp` 标明量化类型（`int8` / `bf16`）——但粒度很粗，看下一条。
- **判断量化格式别只看 Civitai 的 `metadata.fp`**（那个字段粒度只有 int8/bf16，
  w6a8 和 int8 都标成 `int8`）。真正的判据在 safetensors 里，两种格式：
  - **新格式**：每层的量化配置写成 `.comfy_quant` tensor（内容是 UTF-8 的 JSON），
    形如 `{"format":"w6a8_int8","group_size":32,"convrot":true,"convrot_groupsize":256}`
  - **老格式**：放在 metadata 的 `_quantization_metadata` 里（同样的 JSON，键名是 `layers`）
  ComfyUI 认的 format 名在 `comfy/quant_ops.py` 的 `QUANT_ALGOS`：
  `w6a8_int8` / `asym_w4a8_int8` 共用 `AsymW4A8Int8Layout`（6bit 与 4bit 只是码宽不同），
  `int8_tensorwise` → `TensorWiseINT8Layout`，`convrot_w4a4` → `TensorCoreConvRotW4A4Layout`。
  `comfy/ops.py` 的 `_GROUPED_INT8_FORMATS` 决定哪些走分组 INT8 GEMM。
  读法：header 前 8 字节是 little-endian u64 长度，后面是 JSON，
  `data_offsets` 相对数据区起点（数据区 = 8 + header 长度之后）。
- **落盘目录看架构，不看文件名**：只有 `model.diffusion_model.*`、不含 CLIP/VAE 的
  DiT / UNet-only 权重（MOSS Image、MiniMax H3 Image、Qwen-Image 2.1、ConvRot int8 系列）
  要放 `models\diffusion_models\`；自带 text encoder + VAE 的完整 checkpoint 才放 `models\checkpoints\`。
  放错的症状：模型在 `CheckpointLoaderSimple` 里能选到，但工作流要的是 `UNETLoader` 的
  `unet_name`，于是「模型加载不出来」。下之前先看 Civitai 的 `baseModel` 和
  safetensors 的 tensor 前缀。
- **PowerShell 里传 aria2 参数用数组，别用 `'--dir='+$dir` 这种内联拼接**：
  PS 5.1 会把它拆成 `'--dir='`、`+`、`$dir` 三个独立参数，aria2 于是把目录当成 URI 报
  `Unrecognized URI or unsupported protocol`。先 `$dirOpt = "--dir=$dir"` 再放进数组
  `& aria2c @a`。

## ComfyUI 相关路径

- 安装：`C:\Users\dream\AppData\Local\Comfy-Desktop\ComfyUI-Installs\Comfyui\ComfyUI`
- 解释器：`<install>\.venv\Scripts\python.exe`（用这个跑验证脚本）
- 日志：`<install>\logs\comfyui.log` 和 `<install>\ComfyUI\user\comfyui.log`
- 服务端口 8188；队列用 `GET /queue` 查询

## 工作流标签从哪来（前端 1.25.x，2026-11-13 实机核对）

面板要显示"当前是哪个工作流"，靠的是 ComfyUI 前端工作流 tab 的标签。
**真实 DOM（从跑着的页面上抓的，不是从包里猜的）**：

```html
<div data-state="closed" data-testid="workflow-tab" class="workflow-tab … shrink">
  <button data-slot="tabs-trigger" role="tab" type="button"
          aria-selected="false" data-state="inactive"
          id="reka-tabs-v-3-trigger-workflows/Unsaved Workflow.json"
          aria-controls="reka-tabs-v-3-content-workflows/Unsaved Workflow.json">
    <span class="workflow-label …">Unsaved Workflow</span>
  </button>
  <button data-testid="close-workflow-button" …></button>
</div>
```

要点：

- 文件名在 `<span class="workflow-label">` 里（`workflowOption.workflow.filename`）
- **活动标记在容器里面的那个 `<button role="tab">` 上**：
  `aria-selected="true"` + `data-state="active"`。
  前端自己滚到激活 tab 用的就是
  `querySelector('[role="tab"][aria-selected="true"]')`
- **容器 `div[data-testid="workflow-tab"]` 上没有活动标记**，它只有弹出层的
  `data-state="closed"`。在容器上找标记永远找不到
- tab 的 `id` 形如 `<baseId>-trigger-<工作流路径>`，**工作流路径就藏在 id 里**
  （所有 tab 共用同一个 baseId，取公共前缀即可还原路径）
- 旧版 `Legacy` 布局没有 tab 栏，工作流名在最后一个 `.p-breadcrumb-item-label`
- `Comfy.UI.TabBarLayout` 默认是 `Default`（新版 tab 栏）

> **踩过的坑（2026-11-13）**：旧代码按 PrimeVue 的 `.p-togglebutton-checked` /
> `aria-pressed` 找激活 tab，**这版前端里这两个标记一个都没有**
> （整个 assets 包 0 次命中），于是永远兜底到 `tabs[0]` ——
> 面板显示的永远是第一个打开的工作流，怎么点「重新同步」都不变。
> 同一个包里 **`data-workflow-path` 也不存在**（0 次命中）。
>
> 修的时候又差点栽一次：只看包里的压缩代码会以为 `role="tab"` 落在
> `div[data-testid="workflow-tab"]` 上（as-child 合并属性的直觉），
> **实际落在里面的 `<button>` 上**。所以
> `js/sync.js` 的 `readWorkflowTab()` 现在先在容器里找 `[role="tab"]`，
> 再看它的 `aria-selected`；**认不出激活标签时宁可留空也不猜**。
> 前端升级后先跑 `node check_sync_tabs.mjs` 复核这套契约。

`js/sync.js` 里的 `readWorkflowTab()` 按这个顺序读，读不到就留空，
**读不到标签绝不能影响同步本身**。

### 多前端抢同一个槽位（重要）

`WEB_DIRECTORY = "./js"` 意味着**每一个打开的 ComfyUI 前端都会加载这个扩展**：
Desktop 的内嵌浏览器、Edge 里的标签页，全都在往 `routes.py` 的
`_state["workflow"]` 这一个槽位里推。后推的覆盖先推的。

所以每次推送都必须带 `label` / `path` / `source`（`ComfyUI Desktop` 或 `浏览器`）
/ `instance`（页面级短 id），面板才能分辨手上这份到底是谁的。
空画布**不能**覆盖镜像（会清空节点列表、让批量无图可跑），只能报错。

> `instance` 是 `Math.random().toString(36).slice(2, 6)`，**每次页面加载都换**。
> 所以重开一次 ComfyUI 就是一个新 id，旧 id 因为不再心跳，300 秒 TTL 后自动
> 被剪掉。排查「列表里怎么多了一份」时，先看 id 和 TTL，别急着当 bug。

### 选哪个工作流（2026-11-16，第二轮）

「重新同步工作流」按钮**做不到了，已经删掉**：它靠让页面再推一次，
而页面在后台时定时器被浏览器节流到一分钟一次，等来的答复经常是假的；
再打开两个 ComfyUI 时，谁最后应答谁覆盖槽位，面板会来回跳。

现在改成**下拉选择**（`panel/index.html` 的 `#wf-select`）：

- 后端把**每个前端推来的图都存着**（`_state["instances"][id]["workflow"]`），
  所以选哪一份**不需要前端配合**
- `POST /cph/workflow/select`（body `{"key": "实例|工作流路径"}`）把当前槽位切到那一份；
  `{"instance": ""}` 回到自动模式（最后改过图的那份）
- 选定之后，**别的前端再推图也不会抢走当前选择**（`post_workflow` 里判 `selected`）
- 选中的那个工作流消失（TTL 过期）→ 自动回落到还活着的那份
- `GET /cph/workflow` 的 `instances` 列表**不带图**（图动辄几百 KB），
  只带 `key / instance / label / path / source / nodes / error / updated / pushed / selected`

> 这套要**重启 ComfyUI** 才生效（后端那半是 Python）；面板那半刷新页面就有。
>
> **踩过的坑**：旧后端上点下拉，后端返回的是 **405** 不是 404
> （aiohttp 对未注册的 POST 路径回 405，因为通配 `/cph/{name}` 只注册了 GET）。
> 面板判断「后端是旧版本」的正则必须同时认 **404 / 405 / Method Not Allowed**，
> 只认 404 会让用户看到一句没有解释的「切换失败：HTTP 405」。
> 面板另外用「响应里有没有 `selected` 字段」来判定后端新旧，
> 旧后端直接在下拉里显示「（后端未更新，重启 ComfyUI 后可选前端）」。

### 心跳：前端不说话就会被当成已关闭（重要）

`sync.js` **只在图真的变了才推**（`lastWorkflowHash` 相同就跳过），
所以一个开着但没动过的 ComfyUI 页面**根本不发请求**。
没有心跳的话，`_prune_instances()` 的 300 秒 TTL 会把**活着**的前端当过期删掉，
下拉列表会自己变空——而且用户什么都看不出来。

解法：复用 `sync.js` **本来就有**的每 1.5 秒一次的 `GET /cph/selection` 轮询，
在 query 里带上 `instance / label / path / source`，后端 `_touch_instance()` 记一次心跳。
**不新增任何请求。**

因此每个实例有**两个时间戳**，别混用：

| 字段 | 含义 | 谁在用 |
|---|---|---|
| `updated` | 最后一次**说话**（推图或心跳） | TTL 判活、列表里"还活着" |
| `pushed` | 最后一次**改图** | 自动模式选谁、列表排序 |

> **踩过的坑**：自动模式如果按 `updated` 选"最新"，那么**每个前端每 1.5 秒
> 心跳一次就会互相抢镜**，面板会来回跳。所以 `_use_newest_instance()`
> 必须按 `pushed` 选；心跳只刷 `updated`，**绝不碰 `pushed`、绝不抢当前槽位**。
>
> **踩过的坑**：`_state["updated"]` 原本既当"工作流更新时间"又当"选区更新时间"，
> 于是面板每保存一次选区就把工作流年龄重置成 0 秒。已拆成
> `updated`（工作流）和 `selectionUpdated`（选区）。

### 一个窗口里的多个工作流 tab（2026-11-16）

用户要的是「所有打开的工作流」，不只是当前激活的那一个。分两层：

- **多个窗口**（Desktop 内嵌浏览器 + 浏览器标签页）：本来就在列
- **同一窗口的多个 tab**：靠**切 tab 时自动记录**——切 tab 必然换图，
  `sync.js` 本来就会推，后端按 **(实例, 工作流路径)** 各自存一份图

所以后端 `instance["graphs"]` 是 `{路径: {workflow, label, nodes, pushed}}`，
选择的粒度也从「实例」变成 **key = `实例|路径`**。

> **不要试图去拿没激活过的 tab 的图**：前端的 `graphToPrompt(graph)` 需要
> 活着的 LiteGraph 实例（内部用 `computeExecutionOrder` / `getInnerNodes`），
> 序列化状态喂不进去；`app.workflow` 这个 store 在打包产物里是内部模块别名，
> 扩展拿不到。唯一能取到非激活 tab 的办法是**切换 tab**——那会动画面，
> 用户明确不要（「只切换执行用的工作流，不动画面」）。
>
> 所以：**切过的 tab 都在列表里，没切过的不在**。这是有意的取舍。

### 工作流列表要标出「有没有 CPH 节点」（2026-11-16）

用户要的是「所有打开的**有 cph 节点**的工作流」。批量注入 prompt 靠的是
`CivitPromptList` 节点（`batch.py` 里 `_first_node(graph, "CivitPromptList")`），
没有它就直接报「当前工作流里没有 CivitPromptList 节点」，队列看起来像没反应。

- 后端 `routes.py`：`_graph_has_cph(workflow)`，每个工作流条目带 `hasCph`
- 面板：下拉里标「有 CPH 节点」/「没有 CPH 节点（跑不了批量）」；
  当前工作流没有 CPH 节点时 `#wf-age` 直接给 ⚠ 警告

> 推上来的是 **API 格式**（`sync.js` 里 `result.output`），所以判据是
> `class_type`，不是 UI 图里的 `type`。

### 去重：变体必须跟着工作流走（2026-11-16）

用户报的现象：「撤走了所有去重打算换工作流跑同一批选中，但都被跳过」。

根因：`_append()` 的「已生成过」判定按 **variant**，而 variant 在批次
**启动时冻结**（`saver.variant_label(workflow_meta["label"], options["variant"])`）。
换工作流时 variant 没变 -> 旧变体的产出记录把同一批 ID 全拦下。

修法：

- `add()` 现在也接 `options` / `workflow` / `meta`，**换工作流时重算 variant**
- 路由 `post_batch_add` 把这三样一起传给后端
- **跳过原因分开计数**：`skipped.noPrompt` / `skipped.done` / `skipped.inBatch`，
  日志分开写。以前一句「跳过 N 条（没有 prompt，或该变体下已经生成过）」
  把两个原因混在一起，用户无从下手
- 面板也按 `result.skipped` 如实报告

> **变体的语义**：变体 = 「这批图是哪个模型/工作流产的」。
> 同变体下已生成过 -> 跳过；**换工作流 = 换变体 -> 同一批照跑**，
> 这正是跨模型对比的前提。手动填的「变体名」输入框优先于工作流名。
>
> **踩过的坑（2026-11-16）**：手填的变体名会把变体**钉死**，换工作流也不跟着变
> —— 于是「换工作流跑同一批」照样被跳过，又是同一个坑。
> 现在面板在变体输入框下面**实时显示下一批实际会用的变体**：
> 留空时显示「下一批变体「X」· 跟着工作流名走」，
> 手填时显示「下一批变体「X」· 手填的值，换工作流也不会跟着变」并标黄。
> 前端算变体名的规则必须和后端 `saver.variant_label()` 一致
> （去目录、去扩展名、非 `[\w.-]` 换 `_`、首尾去 `_.-`）。

### 批次日志要写清工作流和变体（2026-11-16）

用户抱怨「log 没有当前工作流或者切换工作流的任何信息」。现在这些都会写进日志：

- 开始执行：`开始执行：工作流《X》（来源） · 变体「Y」`
- 追加时换工作流：`工作流切换：A -> B` + `变体切换：X -> Y`
- 跳过：`跳过 N 条在变体「Y」下已经生成过，M 条没有 prompt`

面板上也有对应显示：「当前工作流：《X》 · N 个节点 · 12 秒前（下拉里选的）」
和「批量基准工作流：《X》 · 变体「Y」 · 锁定于 N 秒前」。

> **踩过的坑**：面板的 `loadWorkflow()` 原来在批次运行时**不更新**
> `state.workflow`，只显示批次冻结的那份图。结果用户在下拉里换了工作流，
> 提交给后端的还是旧图——「换工作流跑同一批」根本做不到。
> 现在 `state.workflow` 永远跟着下拉走，批次冻结的那份单独显示在
> 「批量基准工作流」那一行（`renderBatchBase()`）。
### 面板静态资源要禁缓存

`aiohttp` 的 `web.FileResponse` 只发 `Last-Modified`，浏览器会**启发式缓存**，
用户刷新面板可能拿到旧的 `panel.js` —— 于是"改了没效果"。
`routes.py` 里统一走 `_panel_response()`，加上
`Cache-Control: no-cache, must-revalidate`（本地工具，重新校验很便宜）。

### 面板的 `hidden` 属性会被 CSS 的 `display` 打败（2026-11-22）

浏览器自带的 `[hidden] { display: none }` 是 **UA 样式**，
作者样式里任何一条 `display` 规则都能盖掉它。
`.resume-box { display: flex }` 就是这么把提醒框留在页面上的：
JS 设了 `box.hidden = true`，元素**照样占着 65px 显示着**。

> **踩过的坑（2026-11-22）**：用户报「上次批量被中断了那个提醒，
> 接着跑/丢弃 两个按钮都不能正常工作」。
> 后端其实都执行了（`/cph/batch/state` 的 log 里有「已丢弃上次中断的批次记录」），
> 是**提醒框永远不消失**，所以点了像没反应。
>
> 早先是逐个元素补 `.xxx[hidden] { display: none }`
> （`.banner` / `.grid-form` / `.viewer` 都补过），漏一个就复现一次
> 这种"点了没反应"的假象。现在 `panel.css` 顶部有一条全局规则兜底：
> `[hidden] { display: none !important; }`。

排查这类问题别看源码，直接问浏览器算出来的样式：

```js
getComputedStyle(document.getElementById('resume-box')).display
// hidden 已经是 true，这里还是 "flex" 就是它
```

### 作者筛选按钮是开关，再点一次 = 取消

筛选区那个「作者」按钮同时管着输入框和筛选条件本身：

- 没有值时点它 → 展开输入框
- **已经有值时再点它 → 清空条件、收起输入框、重新拉一次**

> **踩过的坑（2026-11-22）**：老写法只是 `row.hidden = !row.hidden`，
> 输入框里的值留着，`readFilters()` 照样把它读成 `username`/`userId`——
> 用户看到的是「按钮上写着作者：某某，列表也只有那个作者，但没法取消」。
> **折叠输入框 ≠ 取消筛选**，这两件事必须一起做。

## 手机上打开面板（2026-12-08）

面板现在同时照顾桌面宽屏和手机竖屏，两边的行为**不一样**，改前端时别只盯着一边。

### `/cph` 不带斜杠 → 301 到 `/cph/`

`/cph` 和 `/cph/` 在 aiohttp 里是两个**不同**的资源
（`PlainResource._match` 是精确字符串比较，**不会自动补斜杠**）。
以前裸 `/cph` 落到 ComfyUI 核心的 `web.static('/', web_root)` 兜底路由，
回的是**空 body 的 chunked 404**（`Content-Type: application/octet-stream`）：
响应本身合法，但 iOS Safari 看到「空体 + chunked 的 404」会报
「服务器返回无效响应」（Chrome 是 ERR_INVALID_RESPONSE），
在手机上看就像「面板打不开」。

现在 `routes.py` 里显式注册了 `/cph` → **301** `/cph/`。

> **踩过的坑**：catch-all `/cph/{name}` 救不了这个 —— 它匹配的是
> 「`/cph/` + 一个名字」，裸 `/cph` 根本不够一段，只能自己注册一条。
>
> **注意**：这是**路由改动，要重启 ComfyUI 才生效**。
> 在那之前手机上只能用带斜杠的 `http://<ip>:8188/cph/`。

验证：`check_panel_redirect.py` —— 自己起一个 aiohttp 应用，把插件**真实的路由表**
挂上去，再用 HTTP 打一遍，不需要 ComfyUI 在跑。

### 窄屏：右侧 tasks 面板变成抽屉

窄屏（`@media (max-width: 760px)`）下 `main` 变成单列，`.pane.tasks` 变成
`position: fixed` 的抽屉，默认在屏幕外（`translateX(100%)` + `visibility: hidden`）：

- 顶栏的「任务面板」按钮（`.tasks-toggle`）把它拉出来
- 抽屉里的「关闭」按钮、点遮罩、按 Esc 都能关
- 抽屉是**盖在**网格上面的，不挤压网格（`body.tasks-open { overflow: hidden }`）
- 上下两套分页控件在窄屏会**换行**（`.controls-pager { width: 100% }`），不溢出

宽屏（> 760px）**完全不变**：两列网格、`.pane.tasks` 仍是 380px 的 sticky 侧栏、
抽屉按钮 `display: none`。

验证：`check_panel_mobile.py`（静态查契约）+ headless Edge 实测
（390×844 和 1920×1080 两个视口各断言一遍）。

> **踩过的坑**：拿工作树里的面板做浏览器验证时，如果把请求转发给正在跑的
> ComfyUI 并**换掉 Host**，ComfyUI 的 `origin_only_middleware` 会因为 Host 和
> Origin 对不上而回 **403**，看起来像「面板坏了」。转发时**保留浏览器发来的
> Host** 就正常。

## 产出物对比（原图 ↔ 生成图）

原图落在 `output/civitai/<run_id>/`，生成图落在 `output/<前缀>/`，**两者故意分开存放**。
把它们连起来的是索引，不是文件位置：

- `output/civitai/index.jsonl`：每个原始素材一行，记 `id / name / runId / imageFile / prompt / 尺寸`
- `output/civitai/pairs.jsonl`：每张生成图一行，记 `id / variant / workflow / file / seed / at`
- `GET /cph/pairs` 把两边按 `id` 分组返回；对比页 `GET /cph/compare` 渲染它

**对比页是独立页面，不在面板里**：对比要横向摆多张图，面板侧栏只有 380px 摆不下。
面板右侧只留一个链接按钮。新增页面文件放 `panel/compare.{html,js,css}`，
`routes.py` 里 `/cph/compare` 必须注册在通配 `/cph/{name}` **之前**（通配只放行 .js/.css）。

### 变体（variant）是什么

一次批量 = 一个变体 = 一个模型/工作流。标签默认取画布工作流 tab 名（`saver.variant_label()`），
可以在面板的「变体名」输入框手填覆盖。**跳过已生成过的 ID 是按变体判定的**，
所以同一批源图换模型重跑不会被拦 —— 这是跨模型对比的前提。

### 种子必须按源图派生

`saver.derive_seed(id)` 只依赖源图 id，所以同一张原图在任何模型下拿到同一个种子。
用时间戳派生种子的话，跨模型对比看到的就是噪声而不是模型差异。

### 兜底：按文件名反查

`saver.scan_generated()` 靠文件名把生成物认领回分组：生成图叫 `<stem>_00001_.png`，
去掉尾部计数器就是原图的 stem。历史数据（老版本跑的批次、手工跑的工作流、
别的工具写进输出目录的）因此也能出现在对比视图里，只是没有变体名（显示「未标注」）。

**踩过的坑**：Civitai 的 `hash` 字段现在是空的，stem 实际是 `<id>_nohash`；
而历史生成文件名是 `<id>_00001_.png`（没有 hash 段）。两边对不上时匹配要同时认
`<id>_<hash>` 和裸 `<id>`。

**踩过的坑**：读 JSONL 一律用 `utf-8-sig`。用 `utf-8` 读一个带 BOM 的索引文件，
第一行会解析失败被**静默跳过**，表现就是「插件好像忘了这件事」，极难查。

### 原图尺寸要缓存（2026-11-22）

`GET /cph/pairs` 要量每一张原图的实际尺寸（`saver.image_size()`）——
Civitai 报的尺寸是上传尺寸，不一定等于下载到本地的尺寸，只有量文件本身才诚实。

**但打开一个文件很贵**：本机实测**冷读一张原图约 45ms**（3096 张 = 152 秒），
**同一批文件第二次打开只要 0.1ms**。所以别在每次请求里重新量。

现在 `saver.image_info()` 把量到的尺寸缓存在 `output/civitai/sizes.json`
（key = 相对输出目录的路径，value = `[宽, 高, mtime_ns, 字节数]`），
文件变了（mtime/大小对不上）才重量。实测：**152s → 0.4s**。

> **踩过的坑**：一开始以为慢的是 PIL 解析头，实测不是——同一批文件
> PIL 冷读 45ms、手工读头 3.8ms，但**第二遍都是 0.1ms**。
> 也就是说慢的是"第一次打开"这件事本身（磁盘/杀软），
> 不是解析方式。**换成更快的解析器没用，缓存才有用。**
>
> 缓存是 Python 侧的，**要重启 ComfyUI 才生效**；缓存文件本身已经生成好了，
> 所以重启后第一次打开对比页就是快的。

跑 `bench_pairs.py` 可以看分段耗时，也能顺手把缓存填上。

### 别在异步路由里干重活（2026-11-22）

`aiohttp` 是**单线程事件循环**。路由函数里同步做重活 = 整个 ComfyUI 卡住：
面板轮询、批次提交、队列接口全排在后面。

`GET /cph/pairs` 就是这么把服务器堵了 **150 秒**的（分组要量每一张原图的尺寸）；
`GET /cph/local-image` 更狠——读几 MB 原图再 LANCZOS 缩图，一次几百毫秒，
对比页一次要几十张。**在批量跑图时，这会直接卡住批次提交。**

现在重活都用 `asyncio.to_thread()` 挪出去：

```python
groups = await asyncio.to_thread(lambda: saver.merge_scanned(saver.compare_groups()))
```

> **踩过的坑**：写成 `asyncio.to_thread(saver.merge_scanned, saver.compare_groups())`
> 是**没用的**——参数在调用方线程里就求值了，`compare_groups()` 还在事件循环里跑。
> 要用 lambda 把整个调用包进去。

## 配置与密钥

`config.json` 放在插件目录里，**已在 .gitignore 中，永不提交**。里面存：

- `api_token`：Civitai API token（面板上的临时 token 不落盘）
- `proxy` / `proxy_enabled`：代理设置，实时读取，改完立即生效，**不需要重启**

对外暴露状态一律走 `config.public_state()`，它只返回布尔值和代理地址，**绝不返回 token 明文**。
新增字段时保持这个约束。

## 批量队列的去重语义

批量执行已经搬到后端（`batch.py` 的 `BatchRunner`），**队列里「哪些 ID 跑过」只有后端知道**：
`BatchRunner.claimed_ids` 记录进过队列的所有 ID（待发 / 执行中 / 已完成），
通过 `snapshot()` 的 `queuedIds` 字段回给面板，面板按它过滤重复项。

规则：

- 去重范围 = **当前批次**（ComfyUI 进程内存态），重启 ComfyUI 即失效
- 「清空待发」只释放**还没跑**的 ID；已执行完的仍然算占用，不会被再次排队
- 面板上的「重置去重」按钮 → `POST /cph/batch/reset-dedupe`，清空占用记录但不动队列
- 面板上取消勾选「同批次内自动去重」= 显式允许重复执行，后端不会拦

**踩过的坑**：面板去重曾经读 `snapshot.queuedIds`，但后端 `snapshot()` 从来没返回过这个字段，
去重集合恒为空，于是「加选再执行」会把上一批跑过的图重新排进队列。
改后端字段时必须同步检查面板读了哪些 key，别让两边各说各话。

### 批量的错误不能一直挂在状态栏上

后端的 `last_error` 一直保留到下一次 `start()`/`resume()` 为止。
面板以前每 2 秒把它写进顶栏状态，于是批次早就跑完了，状态栏还挂着
「批量执行：TimeoutError:」，看起来像面板坏了。

现在错误只在**批次还在跑的时候**显示，而且放在批量区自己的 `#run-state`
上（「运行中 · 出错：…」），不跟顶栏那条共享状态栏抢。
批次结束后错误只剩在批量日志里（后端本来就会打「批量执行出错：…」）。

> **踩过的坑**：一开始把错误留在顶栏状态栏里，结果它跟"拉取中…"每隔 2 秒
> 互相覆盖，两个消息来回闪。**共享状态栏只能放一条消息**，
> 批量的信息就该待在批量区。

## 批量任务持久化与恢复

ComfyUI 重启后**队列不恢复**，在跑的批次会直接消失：prompt 没了，算力也白烧了。
`batchstate.py` 把批次留在磁盘上，插件加载时发现「还有活没干完」的记录，
就把它挪进「中断」槽位，面板顶部随即出现「上次批量被中断了 / 接着跑 / 丢弃这批」。

四个文件，都在 `output/civitai/`（跟产出物放一起）：

| 文件 | 含义 |
|---|---|
| `batch_state.json` | **当前批次**：本进程正在跑的那批，状态一变就重写 |
| `batch_graph.json` | 当前批次**冻结的工作流**（约 200KB，单独存，不跟着每次状态重写） |
| `batch_interrupted.json` | **中断的批次**：上次没跑完、等着接上的那批 |
| `batch_interrupted_graph.json` | 中断批次冻结的工作流 |

槽位是分开的，**这不是冗余**：

- 进程启动时 `batchstate.adopt_interrupted()` 把 live 槽里「还有 pending/inflight」的记录挪进 interrupted 槽
- 之后新批次只写 live 槽，**不会覆盖中断的批次**——用户可以先跑新的，回头再接上次那批
- `resume()` 只在 live 槽空着的时候才能做，否则报错「当前还有批次在跑……先停下来再接上」

恢复的三个硬约束：

1. **必须用存下来的冻结工作流**，不能用画布当前的工作流 —— 否则接上出来的就不是原来那批
2. **必须按批次去重**：`pairs.jsonl` 每条记录带 `runId`（批次号），
   恢复时只跳过 `runId` 相同的那些 ID；别的模型跑过的同一张源图**照跑**（跨模型对比的前提）
3. **恢复前两个半都在才能搬**：工作流文件缺失时只报错、不搬记录，
   否则会把唯一一份「还剩什么没跑」弄丢

写盘用「临时文件 + `os.fsync` + `os.replace`」，所以崩溃时磁盘上要么是旧记录、
要么是新记录，不会是半截的。批次跑完（pending 和 inflight 都空）会**删掉记录**——
没有东西可接，就不该留一条假线索。

**踩过的坑**：恢复时的去重一开始写成「按变体名匹配」，
于是「批次中途改了变体名」的场景会把已完成的条目重跑一遍；
又写成「跨所有变体匹配」则反过来，会把别的模型跑过的图也跳过、对比少一列。
现在按 `runId` 精确判定，老数据（没有 `runId`）才退回保守的旧逻辑。

## Civitai 翻页的三层限制

面板翻页受三层约束，缺一层就会出现「跳页后内容不变」：

1. **单次跳转距离**：面板 `MAX_JUMP_PAGES = 300`，一次最多跳 300 页（不是页码上限）。
2. **`page` 只在特定条件下有效**：Civitai 的 `/images` **只有按 `modelId` 过滤且不带 `modelVersionId` 时才认 `page`**；
   其他情况一律忽略（返回的还是第一页），所以通用路径必须走 `cursor` 链（每块 200 条）。
3. **`page × limit ≤ 1000`**：超过就是 **HTTP 429（body 为空）**。实测 limit=50 → 最多第 20 页，
   limit=20 → 第 50 页，limit=200 → 第 5 页。面板的快路径靠 `page * pageSize <= 1000` 判断，
   越界就自动退回 cursor 路径。

**踩过的坑**：`civitai.py` 的 `PARAM_KEYS` 白名单里一度**没有 `page`**，
`build_params()` 只保留白名单里的键，于是后端把 `page` 吞了——面板明明请求第 7 页，
Civitai 收到的却是无 `page` 的请求，返回第一页，看起来就像「翻页翻不动」。
加白名单键时记得同步检查面板读了哪些 query 参数。

## 离线自检脚本（改前端契约或批量语义后跑一遍）

```
node check_sync_tabs.mjs          # 工作流标签读取契约（对着真实前端 DOM 结构）
<install>\.venv\Scripts\python.exe check_workflow_select.py  # 多前端 + 选哪一份
<install>\.venv\Scripts\python.exe check_picker_scenario.py   # 端到端走一遍下拉的选择流程
<install>\.venv\Scripts\python.exe check_batch_variant.py     # 去重/变体：换工作流跑同一批
<install>\.venv\Scripts\python.exe check_batch_added.py   # 批量"实际收下几条 / 跳过原因"
<install>\.venv\Scripts\python.exe check_schedule.py    # 定时抓取：选谁 / 什么时候触发
<install>\.venv\Scripts\python.exe check_batch_resume.py   # 中断提醒：接着跑 / 丢弃这批
<install>\.venv\Scripts\python.exe check_panel_redirect.py  # /cph 不带斜杠时的跳转
<install>\.venv\Scripts\python.exe check_panel_mobile.py    # 窄屏抽屉 + 宽屏布局不回归
<install>\.venv\Scripts\python.exe bench_pairs.py    # 对比页分段耗时（顺便把尺寸缓存填上）
<install>\.venv\Scripts\python.exe bench_images.py   # 打开一张原图到底多贵（缓存的理由）
```

`check_sync_tabs.mjs` 用从前端包里扒出来的真实标记（`role="tab"` +
`aria-selected`、`id="<base>-trigger-<路径>"`）驱动 `js/sync.js` 里的
`readWorkflowTab()`；**前端升级后第一件事就是跑它**，标签结构一变就会红。
`check_batch_added.py` 把 `batchstate` / `saver` 换成桩，不会碰 `output/`。
`check_workflow_select.py` 把 `batchstate` 换成桩，验证「推图 → 选实例 →
别人再推也不抢选择 → 回到自动模式 → **心跳保活但心跳不抢镜** → 保存选区
不污染工作流年龄」这条链。
`check_picker_scenario.py` 是同一件事的可读版本：模拟 Desktop 与浏览器同时开着，
把下拉里会看到的东西按面板的文案打印出来，改文案时先跑它看效果。
`check_schedule.py` 只桩掉 API 调用（`civitai.fetch_images`）和配置写入，
验证「只留有 prompt 的、跳过已保存的、攒够条数就停、每种媒体类型各跑一轮、
定时该触发时才触发」这条链，不碰 `output/` 和 `config.json`。
`check_batch_resume.py` 把 `batchstate` 换成内存桩，验证「有 leftover 时提醒能出来 →
接着跑能把批次接回来且提醒消失 → 缺冻结工作流时报错但**不毁掉记录** →
丢弃能清干净 → 同批次已完成的 ID 不重跑、别的模型的同一张照跑」。

## 视频：怎么做到「能播 + 数据小」（2026-11-19）

Civitai 的 `/images` 对视频条目返回三个关键字段（实测，不是猜的）：

| 字段 | 内容 | 体积 |
|---|---|---|
| `type` | `"video"` | - |
| `url` | `image.civitai.com/....mp4`（**原片**） | 几 MB ~ 几十 MB |
| `thumbnail.url` | `.../anim=false,transcode=true,optimized=true/xxx.jpeg`（第一帧） | ~400 KB |

- `thumbnail` **只有视频条目有**，图片条目的 `thumbnail` 是 `null`
- mp4 **支持 Range 分段请求**（实测 `206 Partial Content`），所以 `<video>` 能拖进度
- 面板网格用 thumbnail、弹窗才拉 mp4：40 条视频的流量从上百 MB 降到十几 MB
- `type` 筛选项的取值是**小写** `image`/`video`/`audio`，传 `Video` 会 400

**播放必须走 `/cph/media`**：浏览器够不到 image.civitai.com（代理只在服务端进程里），
而 `<video>` 没有 206 响应就没法 seek。`routes.py` 的 `get_media()` 把 `Range` 头
原样转发，回 `Content-Range` / `Accept-Ranges`。

> **踩过的坑**：mp4 直接塞进 `<img>` 只会得到破图。现在卡片用 thumbnail，
> 查看器用 `<video>`（`panel.js` 的 `openViewer()` 会切换两个元素）。

### 「有没有 prompt」由后端判定

视频的 prompt 常常**不在** `meta.prompt` 里，而是藏在内嵌的 ComfyUI 工作流
（`meta.comfy`）里。只看 `meta.prompt || meta.workflow` 会把一批**有 prompt** 的
视频误判成「无 prompt」，于是「不显示没有 prompt 的图」把它们全藏了。

所以判定统一放在后端 `meta.has_prompt(record)`：`/cph/images` 给每个 item 补一个
`hasPrompt` 布尔值，面板直接读它（`hasPromptFor()`）。前端保留本地兜底，
但**两边必须是同一个定义**，否则「隐藏无 prompt」和「保存时抽到的 prompt」会打架。

`has_prompt` 先看 metadata 键在不在，**只有键存在才去解析工作流** —— ComfyUI 图很大，
每页全解析一遍太慢。

> **踩过的坑**：纯空白的 prompt（`"   "`）会被 `bool()` 判成 True，
> 于是「有 prompt」的条目存下来却什么 prompt 都没有。现在 `has_prompt` 用 `.strip()`，
> `parse_image` 也把纯空白的 `meta.prompt` 当成「没有」，好让工作流里的真 prompt 顶上来。

## 定时抓取（插件内定时器，2026-11-19）

`scheduler.py` 是**插件内**的定时任务：面板写一份计划，`AutoFetch` 挂在
**ComfyUI 自己的事件循环**上，到点自己跑。

- 定时器能挂上，是因为 ComfyUI 在**运行中的事件循环里**导入自定义节点
  （`main.py`：`asyncio_loop.run_until_complete(nodes.init_extra_nodes(...))`），
  所以 `routes.register()` 里 `asyncio.get_running_loop()` 拿得到
- 计划存在 `config.json` 的 `auto_fetch` 里：
  `enabled / frequency(daily|weekly) / weekday / time / count / media(image|video|both) /
  onlyPrompt / skipSaved / filters`
- `filters` 是**保存那一刻**对左侧「筛选」区的快照（标签名在保存时解析成数字 ID）
- `lastFiredDate` 也存在配置里：**重启后同一天不会重复触发**
- 抓取走 cursor 分页（`limit=200`），按 `meta.has_prompt` 和「已保存」过滤，攒够条数就停
- `media=both` 时**分两轮**跑（先 image 后 video）—— API 的 `type` 只认单值，
  不写 `type` 会把音频也带进来
- 落盘走 `saver.save_items()`，和面板「保存所选」完全同一条路径：
  媒体文件 + workflow + metadata + manifest + `index.jsonl`
- 日志同时进内存（面板显示）和 `output/civitai/auto_fetch.log`
- 「立即执行一次」是**后台任务**，接口立刻返回，面板轮询 `/cph/schedule` 看进度

> **踩过的坑**：
> - 时间写错（`99:99`）不能悄悄改成 23:59 —— 那是用户从没要求过的时间，现在回落到 09:00
> - 条数写 0 不能变成默认的 100（用户要的是 0 条不是 100 条），现在钳到 1

### 源链接用 civitai.red

Civitai 把成人内容拆到了独立域名 **civitai.red**（2026-04 拆分），主站会再跳一次过去。
所以保存下来的源链接直接指 `https://civitai.red/images/<id>`（`saver.source_page_url()`），
域名由 `config.get_source_host()` 决定（`config.json` 的 `source_host` 可改）。
CDN 直链仍单独记在 `url` 字段里，两者不混。

## 代码约定

- 节点只声明和搬运数据，不在节点里发网络请求；网络请求集中在 `civitai.py`
- 所有出网请求都要显式传 `proxy=`，不依赖进程环境变量
- 任何筛选项都不能被静默丢弃：解析失败要明确报错，不能悄悄少筛一个条件
- 出错信息要能让人直接看懂原因（中文），不要把裸的 ZodError 抛给用户
- 保持小而标准：能复用标准库就别自己造轮子
- **面板的每个点击处理函数都要自己兜住异常**：事件回调返回的 Promise 一旦 reject
  就是 unhandled rejection，界面上一行字都不会出现，看起来像按钮坏了。
  `postJSON()` 会抛，调用它的每一处都得在 `try/catch` 里（`enqueueSelected` /
  `sendSelection` / `stopBatch` / `clearBatch` / `resetDedupe` 现在都兜住了）。
