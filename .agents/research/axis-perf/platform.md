# 打轴器读取链：MaaFramework 5.16.1 / GUI Owner 能力矩阵与重构可行性

> 调研范围：只读仓库 + 离线实验，不连设备、不发输入。生产版本确认：本机 GUI 运行的是 **MaaFramework v5.16.1**（`gui/MFAAvalonia/bin/x64/Release/debug/maafw.bak.2026.11.23-20.32.22.334.log:3`），与本 worktree `.venv`（maafw 5.16.1）一致；历史 delivery 基线里的 5.13.0 是旧发布包，不是本次实跑版本。
> 标注约定：**[已验证]** 有代码/测试/离线原型/日志证据；**[推测]** 由代码推断未实测；**[需实机]** 必须真机/真 GUI 验证。
> 本机日志实测数字来自 2026-11-23 20:11–20:16 一次真实 GUI 打轴运行（`Px24716`，同日志文件；lead 解析 + 本人复核）。

---

## 0. 结论速览

1. **回调内直连 `controller.post_screencap()` 并等待是可行的**：开发直连路径已有仓库测试断言（`tests/test_context_backend.py:97`）；我在离线 **真 TCP Agent + 官方 CustomController** 原型中，从 agent 侧 CustomAction 回调内连续 `post_screencap().wait().get()` **10 次全部成功**（帧序号 1..10 递增，证明每次都真的执行了主机侧截图，不是缓存），且嵌套 `run_task`/`run_recognition` 之后仍可继续截图。绑定层也已确认 `MaaAgentServer.dll` 导出 `MaaControllerPostScreencap/MaaControllerWait/MaaControllerStatus/MaaControllerCachedImage/MaaTaskerGetController`（PE 导出表，183 个导出）。**[已验证：代理可调用 + 离线原型；真实 GUI Owner + AdbController 组合仍需一次只读实机原型]**
2. **可以取消"每 tick 一个嵌套任务"**：外层回调本身就是一次极长的 CustomAction（本机日志 `PCRAlphaEntry` 单次 root task 285.9s，`PipelineTask::run | leave, 285938ms`），因此"回调里跑长循环"不是新架构，只是循环体换成"直连截图 + 本地 cv2 读"。代价是 stop 只能在回调返回后完成，循环必须每轮自查 stop/deadline。
3. **最大单笔成本仍是截图本身**：本机日志 412 次有效截图 mean **207.8ms**/p50 205/p95 256/max 369（`adb exec-out "screencap … | gzip -1"`，gzip 500KB–1.1MB）。**不换截图后端，tick 永远不可能低于 ~210ms**，3x/4x 的关键在此，而不在 Python 侧 IPC。
4. **GUI 路径每 tick 反向 RPC 约 55–65 次**（本机日志一个 tick+回执窗口内实测：`TaskerStopping≈31`、`TaskerInited≈13`、`ctx_event_sink≈8`、`ContextTaskId≈3`、`ContextRunRecognition=2`、`ContextRunTask=1`、`ContextOverridePipeline≈1.5`、`reco_agent=1`、`ControllerGetUuid=1`），另有 2 次 2,764,800 字节整帧回传（每次 ~4ms）。这是 GUI 388ms vs dev 250ms 的主要可削减部分之一。
5. **打轴 GUI 全程 DebugMode=ON**：[已验证] `MaaProcessor.TryRunTasksAsync` 对 `PCRAlphaEntry` 每次运行都构造 `PcrOcrDiagnostics`，其构造函数 `SetOption_RecoImageCacheLimit(16)` + `SetOption_DebugMode(true)`（`MaaProcessor.cs:4510-4516`、`PcrOcrDiagnostics.cs:35-38`），root task 结束才恢复（`MaaProcessor.cs:4542-4549`）。本机日志显示 20:11:46.764 开启、20:16:33.151（root task 结束后）才恢复。Lead 离线对照：关闭后 `AXBattleTick` 33.2 vs 118.7ms、`AXBattleClock` 20.9 vs 66.5ms、`AXLabel_battle_0` 5.4 vs 39.0ms。
6. **候选优先级**（详见 §6）：`P0 C0` 削减每 tick 冗余反向 RPC（纯 Python、低风险，−20~30ms）→ `P1 C2` tick 全字段本地 cv2 读（纯 Python + 校准，-50~150ms，与 C0/C1 部分重叠）→ `P1 C1` GUI 侧对 axis 场景关闭/限定 DebugMode（C# 小改 + owner 政策决策，-80~100ms）→ `P2 C3` 单回调内"直连截图 + 本地读"长循环（结构收益，依赖 C2 骨架）→ `P3 C4` 换截图后端（EmulatorExtras 只读读链，收益最大但政策/证据风险最高）。

---

## 1. 能力矩阵：CustomRecognition 回调内直连截图并等待？

| 路径 | 可调用性 | 已验证证据 | wait/超时语义 | stop 冲突 | owner_source 校验 | 出错处置 |
| --- | --- | --- | --- | --- | --- | --- |
| 开发直连 Tasker（CLI/离线） | **可以** [已验证] | `tests/test_context_backend.py:97` 在 CustomAction 回调内断言 `post_screencap().wait().succeeded`；生产先例 `src/pcr_maa/labyrinth/movement_execution.py:58-67` 在 CustomAction 回调里 `context.tasker.controller.post_screencap()` + `cached_image` + 同帧 `run_recognition` | `Job.wait()` = `MaaControllerWait`，**无超时参数**（`maa/job.py:38-48`）；本仓库用 50ms 轮询+deadline 的 `native.wait_job`（`native.py:38-44`） | 无 owner；可在同进程 `post_stop()+wait` | 不涉及 | 失败即抛错/处置由调用方；保持"失败即停"语义即可 |
| GUI Owner 借用 Context（Agent 子进程） | **绑定层可调用** [已验证] + **离线原型成功** [已验证] + **真机组合 [需实机]** | `_ContextController.post_screencap`（`context_backend.py:87-89`）；`MaaAgentServer.dll` 导出 `MaaControllerPostScreencap/Wait/Status/CachedImage`、`MaaTaskerGetController`（PE 导出解析）；离线 TCP Agent 原型 10/10 成功（见 §7 附录） | 同上无超时；`job.done` 在 agent 侧 = `MaaControllerStatus` 反向 RPC，必须自带 deadline 轮询 | **不能 wait**：`ContextTasker.post_stop()` 返回 `_StopRequest`，其 `wait()` 直接抛 RuntimeError（`context_backend.py:92-99,192-199`）；stop 只能在回调返回后由 owner 完成（`native.stop_tasker:126-162`） | **当前 `post_screencap` 不做 owner_source 实时校验**：`_check_ready()` 只查 `stop_requested`/`_blocked`/`tasker_blocked`/`inited`（`context_backend.py:162-170`）；`observation_source()` 是 live 反向探针，只在 `run_task` 与显式调用时执行（`:172-190,217-218`） | `_check_ready` 已 fail-closed；任何异常把 facade `_blocked=True`（`:238-239`），此后所有 run 都被拒 |

**关键结论/风险**
- 回调内截图**不与 Owner 任务/停止死锁**：离线原型在内层反向 `run_task` 之后继续 `post_screencap` 仍成功（截图由控制器自己的 worker 执行，主机 tasker 线程正在等 agent 回调并不阻塞控制器）。**[已验证：离线代理层]**
- 但**一次 access violation 风险未排除**：v1 原型在"嵌套任务+嵌套识别之后再连发 5 次 `post_screencap`"时出现过一次 `OSError: access violation reading 0x60`（agent 侧）；v2 重跑 10 次（含嵌套任务前后、3 次连发）全部成功、不可复现。**[未确证]** 需要专门的多轮 soak 原型定位（怀疑与 agent 侧 Controller 代理/Job 对象生命周期或 GC 有关）。
- 重构必须补的封装（否则违反现有失败纪律）：
  1. `bounded_screencap(deadline)`：`post_screencap()` + 20–50ms 轮询 `job.done`（不能裸 `wait()`，会无视 `RUN_DEADLINE` 与 owner deadline）；失败 → `RuntimeError`（不重试，等价现状 `NativeInputNotSent`/page_unknown 的 fail-closed 语义）。
  2. 每轮先 `facade._check_ready()`（或 `checkpoint()`），并且每 N 轮/每次关键判定前做一次 `observation_source()`，把"实际 controller 绑定未变"补回 tick 热路径（现在 tick 的 `post_screencap` 路径没有 owner_source 证据）。
  3. `stop_requested` 为真后**立即返回外层回调**，不得在回调内等 stop 完成；已发出的截图 Job 视为"结果未知"，不重试。

---

## 2. 外层入口与"每 tick 一个嵌套任务"能否取消

### 2.1 外层回调是谁、能跑多久
- 入口：GUI root task `PCRAlphaEntry` → CustomAction `PCRAlphaExecuteSupported` → `AlphaEntry.run`（`src/pcr_maa/agent_entry.py:246-338`）。整个打轴（含战斗 300s 预算）都在这个回调栈内执行；本机日志实测一次 root task **285.9s**，所以"长回调"是现状。
- 预算：owner 回包 `remaining_seconds` → `grant.deadline = monotonic + remaining`（`alpha_owner.py:164-169`），GUI 侧 `MaxSeconds` 轴场景 = 1800s（`PcrAlphaOwner.Session.cs:42-43,312`）；`RUN_DEADLINE` 为 `min(grant.deadline, …)`（`agent_entry.py:272-275`），战斗内另有 `BATTLE_BUDGET_SECONDS=300` 与 `_check_receipt` 每次 checkpoint 校验（`axis_runner_native.py:75,1239`、`native.py:358-364`）。
- stop：owner 停止路径 = 撤权 + `MaaTaskerPostStop`（`PcrAlphaOwner.Session.cs:146-165`）；Python 侧只能轮询 `tasker.stopping`（反向 RPC）并让回调尽快返回。**回调内不能等 stop 完成**（`context_backend.py:92-99`）。

### 2.2 每 tick 请求数模型（本机日志实测 vs 重构后估算）
窗口：`20:16:12.706–20:16:13.410`（一次 tick + 其回执转换；`handle_context_override_pipeline` 起点到下一次起点），对 `AgentClient::handle_*` 计数：

| 反向请求/传输（host ← agent） | 现状/次 | 重构模型（C2+C3） | 说明 |
| --- | ---: | ---: | --- |
| `handle_tasker_stopping` | **≈31** | 1–2 | `_check_ready()`（`context_backend.py:162-170`）+ `read_receipt_nodes` 内 `check()`（`recognition_metadata.py:42-75`）反复调 `tasker.stopping`；纯冗余，可缓存 |
| `handle_tasker_inited` | ≈13 | 0–1 | 同一批 `_check_ready` 的 `tasker.inited` |
| `ctx_event_sink`（Node 事件转发到 agent） | ≈8 | 0 | Owner 路径不需要事件证据（`native.py:303-306` 明确不挂 sink），但 AgentClient 仍转发；需 owner 决策是否减少 sink 注册 |
| `handle_context_task_id` | ≈3 | 0–1 | `get_task_job()`/scope 校验 |
| `handle_context_override_pipeline`（`__PCR_AgentCallbackScope` marker） | ≈1.5 | 0 | `agent_callbacks.py:256-277` 每次 `dispatch()` 装 marker；tick 不再嵌套即消失 |
| `handle_context_run_task` | 1 | **0**（tick）/ 偶发（动作） | 现在每 tick 一次 `AXBattleTick` |
| `reco_agent`（主机→agent 自定义识别回调） | 1 | 0 | 回调里做全字段本地读则无需自定义识别节点 |
| `handle_context_run_recognition` | 2 | **0**（页面标签/时钟本地读）/ 1（保留时钟 OCR 时） | 现在 `AXLabel_battle_0` + `AXBattleClock` |
| `handle_controller_get_uuid` | 1 | 1 或摊薄 | owner_source |
| `handle_image`（2,764,800 B/次） | **2** | 0–1 | 每次嵌套识别都把整帧 agent→host；本地读之后只剩截图 host→agent 一帧 |

- 现状 Owner 每 tick ≈ **55–65 次反向请求 + 2×2.76MB**；dev 直连路径同一 tick 是同进程调用（1 次 task + 2 次 recognition + 若干 metadata 查询 + 50ms 轮询），无跨进程成本 → 这是 GUI 388.4ms 与 dev 250.1ms 差距的主要来源之一（[已验证：日志计数]）。
- 重构后（tick 纯"截一帧 + agent 本地 cv2 全读"）：**1 次 `post_screencap`（约 208ms ADB + ~13ms 代理往返） + 1 次 stop/deadline 检查（可每 2–3 轮做一次） + 0 次识别/嵌套任务/整帧回传**；动作与暂停读回才走嵌套任务（每行最多 1 次）。
- 结论：**可以取消**。失败纪律的落点是"任何一轮截图/读帧失败 → 抛错停止、不补点"，与今天 `_poll_tick` 连续 6 次未确认才 stop 的宽容度需要在重构里显式保留（`axis_runner_native.py:1049-1063`）。

---

## 3. DebugMode / reco image cache / draw 图

| 问题 | 结论 | 证据 |
| --- | --- | --- |
| 默认值 | Maa 全局默认 DebugMode=false；GUI 启动按 `ShowHitDraw` 设置为 true/false | `maa/tasker.py:700-721`、`maa/define.py:219-222`；`MaaProcessor.cs:2018,4547` |
| axis 路径现状 | **每个 `PCRAlphaEntry` root task 都强制 ON**，跑完才恢复；打轴整场 ON | `MaaProcessor.cs:4510-4516,4542-4549`；`PcrOcrDiagnostics.cs:35-50`；本机日志 20:11:46.764 设 ON、20:16:33.151 恢复 |
| 是否作用于 agent 侧嵌套识别 | **是，但开关在 C# 主机进程**（Global 是调用进程的 framework 全局；识别算法在主机进程执行）。Python agent 侧 `Tasker.set_debug_mode` 无法影响 owner 侧 | `maa/tasker.py:700-721`；本机 Log `MaaGlobalSetOption [key=6]` 在 `Px24716`（C# owner 进程）；lead 离线验证 |
| tick 读取对 DebugMode 的依赖 | **不依赖**：tick `record=False` 不存 receipt（`axis_runner_native.py:1039`）；成功回执只用 raw JSON（`recognition_metadata.py:55-59` 传 `None` image/draws；lead 离线验证 DebugMode=false 时 raw 仍可读）；失败帧来自 `controller.cached_image`（`save_frame:751-761`、`player_log.capture:188-194`），不是 reco 缓存 | 已见行号 |
| 关闭后的证据损失 | 主机侧 `PcrOcrDiagnostics` 的 raw/draw/失败原帧消失（R53 未采用原因）；轴自己的证据（receipt JSON、`save_frame` 截图、`monitor_trace`、tick_times）不依赖它 | `docs/R53_PERFORMANCE.md:77`；`PcrOcrDiagnostics.cs:66-118` |
| 量化 | 离线 SavedImages：DebugMode off/on `AXBattleTick` 33.2/118.7ms、`AXBattleClock` 20.9/66.5、`AXLabel_battle_0` 5.4/39.0（lead 实测）；R53 默认读取链 P50 216.26→107.71ms，但未采用 | `docs/R53_PERFORMANCE.md:77` + lead |
| 建议 | **owner 决策项**：对 axis profile 不启用 `PcrOcrDiagnostics`（或仅在非战斗段启用），用轴现有证据链替代；与 R53"生产 DebugMode 与缓存取证保持"的政策表述冲突，需明确豁免范围 | — |

---

## 4. 截图后端与政策边界

| 项 | 现状 | 证据 |
| --- | --- | --- |
| CLI 创建 controller | `AdbController(adb, serial, Encode｜RawWithGzip (=6), AdbShell, config)`；固定 `screencap -p -d {display}` / `screencap -d {display} | gzip -1`；先 raw 证明 16:9，再 `set_screenshot_target_short_side(720)` | `device.py:81-83,195-214`；`native.py:96-104` |
| GUI 创建 controller | `PcrMuMuDisplay.StandardCapture = Encode｜RawWithGzip`；自定义命令绑定物理显示；连接后 raw 首帧验证 → 关 raw → short side 720 | `PcrMuMuDisplay.cs:16,172-194,209-221`；`PcrAlphaOwner.cs:882-910` |
| 截图性能证据 | 请求集合 6 **不代表实际后端**；从连接日志 speed-test 行解析 Encode(2)/RawWithGzip(4) | `capture_performance.py:10-50`；`PcrCapturePerformance.cs:81-88`；`docs/R53_PERFORMANCE.md:79` |
| 实测截图耗时 | **本机日志实测**：412 次有效截图 mean 207.8 / p50 205 / p95 256 / max 369ms；gzip 500KB–1.1MB（单次日志示例 20:12:10.872 `output.size()=913472 duration=213ms`） | 本机 maafw 日志（lead 解析 + 复核） |
| 5.16.1 Controller 种类 | Adb / Dbg / Replay / Record / PlayCover / Win32 / KWin / Gamepad / WlRoots / Linux / AndroidNative / IOS / Custom | `maa/controller.py:21-35,842+` |
| Adb 截图方法枚举 | EncodeToFileAndPull=1, Encode=2, RawWithGzip=4, RawByNetcat=8, MinicapDirect=16, MinicapStream=32, EmulatorExtras=64 | `gui/.../TaskQueueViewModel.cs:3249-3255`；`maa/define.py`（MaaAdbScreencapMethodEnum） |
| EmulatorExtras 现状 | 仅存在于**单次只读诊断**（`PcrMuMuReadOnlyDiagnostic.cs:67-94`，`AdbInputMethods.None`、无 Tasker/agent）与 offline/preparation 工厂（`PcrMuMuDisplay.cs:256-288`）；生产被 `RequireProductionQualification()` 直接抛 `Blocked` | `PcrMuMuDisplay.cs:222-225,248-253`；`docs/R53_PERFORMANCE.md:79` |
| Blocked 原因 | "SDK 显示分辨率成功、但包名/显示标识/输入目标无法由当前 binding 证实；raw 尺寸不足以证明" | `PcrMuMuDisplay.cs:222-223` |
| 是否值得做轴专用只读读链 | **收益最大、风险最高**。若 EmulatorExtras(Very Fast) 能到 10–30ms/帧，tick 从 208ms 截图降到 ~30ms，才可能支撑 3x/4x；但目标显示身份/证据纪律、维护政策都要 owner 决策 | [需实机] 无实测数据 |

**不改生产资格门的 AB 测量方案（建议）**
1. 复用 `PcrMuMuReadOnlyDiagnostic`（单次只读、无 Tasker/agent、构造即销毁 controller）在实机上做 **N=20 次独立采样**，记录 `LinkStart`/`Screencap`/`GetCachedImage` 各段耗时；该类当前 single-use（`:69`），若要连续 30 帧需新增一个 test-only/诊断专用的一次连接多帧循环（仍 `AdbInputMethods.None`、不建 Tasker、不注册 agent）。
2. 对照组：同一台模拟器、同一物理显示，用标准 `Encode｜RawWithGzip` 走 `PcrMuMuReadOnlyDiagnostic` 等价路径（把 `:73/:75` 换成 StandardCapture 即可，不改生产代码，做成诊断子类/测试 seam）。
3. 输出 P50/P95/max + 帧 SHA，证明两种后端同一显示同一画面（像素是否一致）；**不写入生产配置、不改 `RequireProductionQualification`**。
4. 若数据成立，再请 owner 决策"轴专用只读读链"的资格门：需要什么替代证据（例如 ADB 首帧/每行暂停页仍用 ADB、EmulatorExtras 只用于 tick 读、失败时保留 ADB 失败帧）。

---

## 5. 同帧 / 批量识别空间

| 选项 | 一次截图后完成 页面标签+5槽+AUTO+时钟 的调用数 | 代价/限制 | 证据 |
| --- | --- | --- | --- |
| 现状 tick | 1 次截图（在嵌套任务内）+ 2 次嵌套识别（label、clock）+ 5 槽/AUTO 本地 cv2 | 2 次反向识别 + 2×2.76MB 回传 + DebugMode 成本 | `axis_runner_native.py:465-498,1035-1063`；本机日志 |
| `MaaContextRunRecognition` + `ImageBuffer` 同帧 | 同上（每次仍是一整帧 agent→host） | 避免再次截图，但每次识别仍整帧传输 ~4ms；仓库已有同帧封装 | `frame_recognition.py:25-63`；`tests/test_frame_recognition.py` |
| `MaaContextRunRecognitionDirect` | 同 `run_recognition`，可免 pipeline entry/override | 仍每次一个反向请求 + 整帧 | `context.py:153-190`；`MaaAgentServer.dll` 有导出 |
| pipeline 多节点（一个嵌套 task 内 `next` 链） | **1 次反向 `run_task`** 完成 N 个识别（host 内执行） | 每节点识别结果需 `read_receipt_nodes` 取回（JSON，无帧传输）；DebugMode 仍影响 host 识别；tick 语义（never-fail 未确认字段）难在纯 pipeline 里表达 | `axis_runner_native.py:131-199`；`recognition_metadata.py:31-76` |
| **Python 侧全本地 cv2（推荐）** | **0 次识别**：1 次截图后本机模板/HSV 读全部字段 | 时钟需要本地数字模板/分类或保留 1 次 OCR；精度需样本回归 | 本机微基准见下 |

本地 cv2 微基准（本机 venv，`battle.png` 真实校准帧，50 次）：`AXLabel_battle_0` 模板匹配 **0.44ms**（mean，p95 0.64）；5 路 UB 槽 HSV **0.26ms**；AUTO on/off 模板匹配 **0.87ms**；`sha256(image.tobytes())` **2.7ms**；整帧 `cvtColor` 1.6ms。→ **除时钟 OCR 外，本地全读 < 2ms**；当前 `AXBattleClock` OCR 生产 117.3ms（DebugMode ON）/ 离线 20.9ms（OFF）。所以"时钟本地读"或"时钟仅 1 次反向 OCR"是 C2 的关键取舍点。
- 5.16.1 **没有**"一次 native 调用返回多个 ROI 结果"的接口；最接近的是 `And`/`Or` 组合识别（只返回组合详情）或一个嵌套 task 内多节点（host 内多次识别，结果按 node/reco id 取回）。
- "resource 层直接识别"= `tasker.post_recognition` / `post_task` 的变体，在 Owner 侧只能经 `Context.run_recognition`；没有更快的旁路。

---

## 6. 重构候选排序

排序口径：预期每 tick 降幅 × 确定性 ÷（改动量 × 失败/证据风险）；"是否只动 Python"单列。

| # | 候选 | 预期每 tick 降幅 | 改动量 | 主要风险 | 仅 Python 侧？ |
| --- | --- | --- | --- | --- | --- |
| **C0** | **削减每 tick 冗余反向 RPC/事件**：缓存 `stopping`/`inited`（每轮 1 次）、`read_receipt_nodes` 的 `check()` 合并（现每节点 4 次）、owner 路径减少/关闭 `ctx_event_sink`（需 C# 侧确认）、`dispatch()` marker 只在需要时装 | **−20~30ms**（31×stopping + 13×inited + 8×event ≈ 每 tick 0.5ms×52 [估算，日志时间戳支持]） | 小（Python；event sink 需 C# 决策） | 低：只删冗余检查会削弱"任一步 fail-closed"的及时性，需保留每轮 1 次权威检查；Reduce sink 影响 `_InputEvidence`（dev 路径）需分路径 | 大部分是 |
| **C2** | **tick 全字段本地 cv2 读**：`read_tick` 用 `argv.image` 本地做 `AXLabel_battle_0`(0.44ms)、5 槽(0.26ms)、AUTO(0.87ms)、时钟本地模板/或保留 1 次 `run_recognition`；删掉 2 次嵌套识别与对应整帧回传 | **−50~150ms**（label 30 + clock 117 生产/26 关闭；2×4ms 回传；与 C1 收益重叠，需拆分测量） | 中（Python + 校准/回归样本；时钟本地读需新证据） | 中：时钟本地读精度/等价失败即停；tick 仍要保留"读不到即未确认"语义；不做 owner_source 时需补 | **是** |
| **C1** | **GUI 侧对 axis 场景关闭/限定 DebugMode**：axis profile 不构造 `PcrOcrDiagnostics`，或战斗监测窗口内 `SetOption_DebugMode(false)` 后恢复 | **−80~100ms**（lead 离线 216.26→107.71 与 33.2/118.7 的量级） | 小（C#）；但 **owner 政策决策** | 中高：与 R53"生产 DebugMode 与缓存取证保持"冲突；轴失败帧证据靠 controller cache 可替代，但需明确豁免；需实机 AB | 否 |
| **C3** | **单回调内长循环 + 直连截图**（取消每 tick 嵌套任务）：外层 `AlphaEntry.run` 里 `_monitor_row` 循环直接 `bounded_screencap` + 本地读；动作/恢复/OCR 才嵌套 task | **−30~70ms**（日志事件/任务开销 ~70ms；离线代理 bare `nested run_task` 203ms 是上限而非生产值） | 中（Python + `context_backend` 封装 `bounded_screencap`/`observation_source` 节流） | 中：stop 响应延迟最长一次循环；一次 access violation 未确证；Owner 借用上下文 blocked 语义需保持（失败→停止不重试） | **是** |
| **C4** | **换截图后端**（EmulatorExtras/Very Fast 轴专用只读读链） | **−150~180ms**（若 208→30ms，[未确证]；决定 3x/4x 上限） | 大（C# + 资格门/政策/AB 工具） | 最高：目标显示/包名身份不可证实、证据纪律、维护政策；与多显示屏映射冲突 | 否 |

**实施草图**
- 阶段 1（可并行、低风险）：C0（Python 内先做 stopping/inited 缓存与 check 合并）→ 用离线 SavedImages + 真 GUI 各测一次 tick 分布；C1 由 owner 决策后单独 AB（同一台机、同一轴、DebugMode 开关交替 20 对）。
- 阶段 2：C2（先做 `AXLabel_battle_0`+AUTO+5 槽本地等价性，用 `assets/resource/axis-calibrations/.../samples/*.png` 与 `tests/test_axis_runner.py` 现有真实样本回归；时钟先保留 1 次反向 OCR，再评估本地数字模板/小时段混合）。
- 阶段 3：C3（在 C2 骨架之上把 tick 循环搬出嵌套任务；`bounded_screencap` + 每轮 `checkpoint()`；在离线 Agent 原型里先跑 50 轮 soak 验证无死锁/无 access violation）。
- 阶段 4：C4 仅做 AB 测量，不推进生产资格门。

**需要 owner 决策的点**
1. axis 是否豁免 `PcrOcrDiagnostics`/DebugMode 政策（C1），以及豁免后失败证据以什么为准（轴现用 controller cached frame + receipt JSON + monitor_trace 是否足够）。
2. 是否允许战斗监测期间在回调内直连 `post_screencap` 长循环（C3），以及 stop 的验收口径（"回调返回后 ≤1 次截图时间即可停"是否可接受）。
3. `owner_source` 在 tick 热路径的节流策略：每轮、每 N 轮还是每次动作前？这直接决定 C3 的成本与安全边界。
4. 若要做 C4 AB：谁能提供实机 MuMu + 只读诊断窗口；是否需要给 `PcrMuMuReadOnlyDiagnostic` 增加"一次连接多帧"的诊断模式（仍无 input、无 Tasker）。

---

## 7. 未确证 / 需实机验证清单

1. **真实 GUI Owner + AdbController** 回调内 `post_screencap()` 未实机验证（离线代理 + CustomController 已验证；导出表证明绑定可调用）。需一次只读实机原型（无输入，可在打轴前的暂停页做 N 次截图）。
2. **一次 access violation**：v1 离线原型出现一次 `access violation reading 0x60`，v2 10 次连续截图+嵌套任务前后均正常；未复现，需 soak/隔离。
3. **C1 实机降幅**：R53 的 216.26→107.71ms 与 lead 的 off/on 对照都是离线 SavedImages，不含 ADB；真实 GUI 下关闭 DebugMode 对 tick 的净收益需 AB。
4. **时钟本地读精度/等价性**：没有本地 OCR；数字模板/分类方案在 20:9x/1:0x 边界、cut-in 帧、低对比帧上的准确率未知；需样本集 + 失败即停验收。
5. **EmulatorExtras 截图耗时**：无实测数据（R53 只有"正式入口阻断"记录）；本报告只给出 AB 方案，不给数字。
6. **`ctx_event_sink` 每 tick 8 次的来源与可否关闭**：日志计数确证频次，但 C# `AgentHelper`/binding 注册语义与关闭影响未逐个确证（需要 GUI 侧改动与回归）。
7. **离线代理里 `nested run_task` 203ms/次** 与生产日志 tick 内"事件/任务开销 ~70ms"的差异未解释（合成 CustomController/调度差异），只作为上限参考。

---

## 附录：离线代理原型（`%TEMP%\axis_probe\`，未写入仓库）

- 主机：真实 `maa` 5.16.1 `Tasker + Resource + 官方 TCP AgentClient`；controller 用官方 `CustomController` 子类（1280×720 合成帧，帧内写入递增计数器）；root task `Entry` → CustomAction `PROBE_OUTER`。
- Agent 子进程：官方 `AgentServer`（先 `import maa.agent.agent_server` 选 server 模式），回调内执行：
  1. `context.tasker.controller.post_screencap().wait().get()` ×3，再嵌套 `context.run_task('Nested')`，再截图 ×2，`context.run_recognition('Read', image)`（同帧），再截图，再嵌套任务，再 3 次连发截图，再 3 次嵌套任务。
  2. 结果：**10/10 截图成功**，主机 `caps_after=10`（`CustomController.screencap` 真实被调 10 次），帧 marker 1..10 递增；`cached_image` 与 `job.get()` 一致；synthetic 条件下单次截图代理往返 **10–18ms**；同帧嵌套识别 **18–20ms**；**bare `context.run_task('Nested')` 202–204ms**（3 次连续一致）。
- 结论口径：`MaaAgentServer.dll` 导出 + 离线原型只证明"可调用、可等待、可重复、不因嵌套任务死锁"；ADB 真实截图耗时（~208ms）与 GUI C# owner 的线程/资格门行为仍需实机验证。
