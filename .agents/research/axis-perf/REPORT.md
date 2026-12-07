# 打轴器性能调研：提高监测频率/降低延迟的方案（在功能完备基础上的增量路线）

> 团队调研（lead + 3 个子调研）。范围：`src/pcr_maa/axis_runner_native.py` 的战斗内监测与轴执行（第二期执行模型）。
> 证据口径：**[实测]** 本机真实日志/探针；**[离线实测]** SavedImages 回放 + 真实资源（不含 ADB 截图）；**[文档]** 仓库既有记录；**[模型]** 仿真/推导。
> 未连接设备、未发输入、未改任何已跟踪文件。分报告：
> - 读取链测量与廉价原型：`.agents/research/axis-perf/readchain/README.md`
> - 平台/能力矩阵：`.agents/research/axis-perf/platform.md`
> - 时钟模型/倍速可行性：`.agents/research/axis-perf/timing.md`
> - 截图后端方案与 AB：`.agents/research/axis-perf/capture-options.md`
> - scrcpy/pyscrcpy 专项：`.agents/research/axis-perf/scrcpy-options.md`
> - Lead 原始数据：`.agents/research/axis-perf/lead/`（bench_debug*.json、gui-owner-timeline.json）

---

## 0. 一句话结论

**"提高频率要改读取链路"这个方向是对的，但当前真正的瓶颈不是识别代码，而是 ADB 截图本身（内嵌识别/OCR 只占非截图部分的 ~30%）。**
本机实测：dev 直连 tick P50 253.4ms ≈ **真实 ADB 截图 202.4ms** + 非截图读取链 51.3ms；GUI Owner tick P50 438ms ≈ 截图 207.8ms + DebugMode 强制开启的识别开销 ~96–102ms + 反向 RPC/整帧回传 ~70ms + 引擎 ~30ms。
因此方案分三层，收益与风险递增：

| 层 | 方案 | 预计每 tick 降幅 | 风险/决策 |
|---|---|---|---|
| L0（安全、纯 Python） | 50ms 轮询→5ms、去掉/自适应 `MONITOR_SLEEP`、页面/AUTO/槽本地读、去 sha、热路径 RPC 缓存 | **dev −35~45ms；GUI −50~80ms** | 低；不改判定语义 |
| L1（需验证/owner 决策） | GUI 轴场景关闭 DebugMode（C# 侧）、tick 改为"单回调直连截图+本地读"（取消每 tick 嵌套任务） | **GUI −150~200ms 总量；dev tick → ~205–215ms** | 中；与 R53"保留 DebugMode/取证"政策冲突，需豁免口径 |
| L2（决定 4x 的唯一杠杆） | 换截图后端（EmulatorExtras / RawByNetcat / MinicapStream；EmulatorExtras 生产资格门目前阻断） | **截图 208→可能 10–40ms（[未实测]）** | 高；目标显示/包名身份、证据纪律、维护政策 |

**当前能力定位**：dev 路径 1x/2x 可用（4x 不可用）；GUI Owner 路径 1x 可用、**2x 已边缘**（实测每 tick 间隔 P50 510ms ≥ 2x 名义秒宽 500ms）。所以"提高频率"的第一现实收益是把 GUI 2x 做稳，其次才是 4x；4x 必须换截图后端 + 接受 BOSS 行迟到语义 + 改造恢复读回，单靠优化 Python 读链做不到。

> 注：游戏只有 **1x/2x/4x** 三档（`SPEED_CYCLE={1:2,2:4,4:1}`、暂停页只识别 1/2/4），"3x"只能作为需求曲线参考。

---

## 1. 实测基线（先把账算清）

### 1.1 真实链路预算

| 指标 | dev 直连 | GUI Owner | 来源 |
|---|---|---|---|
| 一次 AXBattleTick | P50 253.4ms（历史探针）；文档均值 250.1ms（423 次） | P50 438ms，mean 438.3，p95 508，max 575（270 次，本机 2026-11-23 20:11–20:16 真实打轴日志） | [实测] |
| 其中 ADB 截图 | 202.4ms（探针 shot_ms P50）；连接 speed_test：RawWithGzip 191ms / Encode 308ms | 207.8ms（412 次：p50 205 / p95 256 / max 369） | [实测] `maafw` 日志 |
| tick 内页面标签 | 1.7ms（离线） | 30.0ms（DebugMode ON + RPC） | [离线实测]/[实测] |
| tick 内时钟 OCR | 14.8ms（离线） | 117.3ms（DebugMode ON + RPC） | [离线实测]/[实测] |
| 任务/回执/回调边界等 | ≈10ms | ≈70ms（含 ~55–65 次反向 RPC + 2×2.76MB 整帧回传） | [离线实测]/[实测] |
| 50ms 完成轮询 | ≈19–21ms（相位余数） | 无（`ContextTasker.run_task` 同步等待） | [离线实测] |
| 每轮循环额外 sleep | `MONITOR_SLEEP=50ms` | 同左（+逻辑开销 ~20ms） | [事实] 代码 |
| **有效读数周期 G（tick+50ms）** | ≈303ms（p50 313 / p95 355） | ≈510ms（p50 510 / p95 695，含换行暂停间隙） | [实测]/[模型] |

> 截图专项补充（2026-11-23，见 [capture-options.md](capture-options.md)）：逐帧解析三份 GUI Owner 原生日志（1340 帧）真实截图 **mean 191.2 / p50 181 / p95 236ms**；其中约 **55–76ms 是 adb 子进程地板**，其余在设备端 `screencap`+`gzip -1`+约 712KB 回传。dev 探针历史上的 202.4ms 含 50ms 轮询量化。**源分辨率已是 1280x720**，降低分辨率无收益（升 1080p 约 ×2.25 成本）；主机侧解码/缩放/哈希仅 ~10–15ms。

### 1.2 关键单点事实

- **截图是硬地板**：不换后端，tick 不可能低于 ~210ms；4x 的 250ms 秒宽要求 tick p95 ≤200ms（裸保证），**单截图 p95 256ms 已超预算**。
- **DebugMode 是 GUI 的隐形大头**：GUI 对每个 `PCRAlphaEntry`（含打轴）强制 `SetOption_DebugMode(true)+RecoImageCacheLimit(16)`（`MaaProcessor.cs:4511-4516,4542-4549`、`PcrOcrDiagnostics.cs:35-38`）。离线成对 A/B：每 tick **+96~102ms**（3 个原生识别各 +~30ms，每次识别保留整帧 raw image）。Python agent 侧关不掉（Global 是调用进程的），**必须 C# 侧改**。
- **DebugMode 不承载轴热读的判据**：关闭后 `read_receipt_nodes` 的 `all/best/filtered`、`best.detail`（读秒/槽/AUTO）仍在，`controller.cached_image` 仍可用；消失的只是"失败原帧"（`raw_image`）——轴失败取证本来就优先用 `save_frame` 的 controller 缓存帧。**但这是离线结论，真实 Adb+Owner 下需验证。**
- **回执/日志/sink 不是瓶颈**：`_receipt`+`read_receipt_nodes` 0.15ms、`player_log.observe` 0.01ms、`_InputEvidence` sink ≈0.1ms、5 路 HSV 0.4ms、AUTO 0.3ms——不要在这些地方投入。
- **50ms 轮询的代价不是 50ms**，而是 0–50ms 的相位余数（任务体 30ms 时均值 19–21ms）；改 5ms 轮询可省 ~16–21ms 且保留 90s deadline/stop 检查（`job.wait()` 无超时，不推荐裸用）。
- **时钟 OCR 是读取链里唯一的大头**（14.8ms/tick，占非截图部分 29%）；页面/AUTO/槽合计 <2.5ms，本地 cv2 全读只要 **1.7–4.2ms**（与 native tick 逐字段 7/7 一致，页面 20/20 一致）。
- **时钟数字模板只能算上限估计**：0.7ms 可切分读秒，7 帧 leave-one-out 19/19 正确，但语料缺 4/6/8、字体/渠道一致性未证，**不能直接替换生产 OCR**（失败必须 fail-closed）。

---

## 2. 方案清单（按"收益/风险"排序）

### P0：现有链路内、低风险（不改判定语义，建议立刻排期）

**P0-1 `native.run` 的 50ms 轮询 → 5ms 轮询**（`src/pcr_maa/native.py:325-328`）
- 收益：dev 每 tick −16~21ms（≈6–8%）；暂停链路里每次节点 run 也各省一次。
- 风险：低。保留 deadline/stop 检查（不要换裸 `job.wait()`，无超时）。每秒 ~200 次状态查询，CPU 可忽略。
- 验证：离线 A/B（`readchain` 已给 1/5/10ms 与 wait 的对比）+ dev 实跑 tick 分布。

**P0-2 `MONITOR_SLEEP` 减到 5ms 或自适应**（`axis_runner_native.py:58,1149`）
- 收益：有效读数周期 −45ms（dev cycle ~303→~258，采样 +17%）；GUI 同理。
- 风险：低，但注意 CPU（可用 5ms sleep 或"下次 tick 预算"自适应）。
- 说明：这是"提高频率"里最便宜的一档，等价于 +15–20% 的采样率。

**P0-3 tick 读链本地化（保时钟 OCR，先做便宜项）**
- 页面标签、AUTO、5 槽本来/可以纯 cv2；`frame_pixel_sha256` 在轴热路径**无消费点**（仅生成），可省 2.4ms；页面标签本地化 −1.7ms 且 20/20 样本等价。
- 收益：dev −2~5ms；更重要的意义是**减少 2 次嵌套识别**，为 P1 铺路（GUI 侧这 2 次 RPC+整帧回传值 ~60–150ms）。
- 风险：低。时钟先保留原生 OCR（14.8ms），或加"ROI 哈希 0.01ms 检测秒是否变化，变化才 OCR"。

**P0-4 热路径冗余反向 RPC/事件削减（GUI 路径）**
- 实测每 tick 反向请求 ~55–65 次（`TaskerStopping≈31`、`TaskerInited≈13`、`ctx_event_sink≈8`…）。缓存 `stopping/inited`（每轮 1 次权威检查）、合并 `read_receipt_nodes` 的逐节点 `check()`、`dispatch()` marker 按需。
- 收益：估算 −20~30ms/tick（[模型]，时间戳支持频次，未逐项实测）；风险低。

**P0 小计（dev）**：tick 253→~225ms，cycle ~303→~230ms，采样 ~3.3→~4.3/s（+30%）；GUI tick 438→约 370–390ms，cycle ~510→~430–450ms。
**P0 小计（GUI，若同时做 P1-1）**：见下。

### P1：需要验证或 owner 决策（结构与平台层）

**P1-1 GUI 轴场景关闭/限定 DebugMode（C# 侧）** — 收益最大的一档"纯改开关"
- 做法：`PCRAlphaEntry` 且选中轴 profile 时不构造 `PcrOcrDiagnostics`，或在战斗监测窗口临时 `SetOption_DebugMode(false)`、结束时恢复；失败取证改用轴自己的 `save_frame`（controller 缓存帧）。
- 收益：GUI 每 tick **−96~102ms**（tick 438→~340；若已做 P0-3 本地页面，剩时钟+外层 Custom 两个识别，仍省 ~60–70ms）。
- 风险/决策：与 `docs/R53_PERFORMANCE.md:77`"生产 DebugMode 与缓存取证保持"的政策冲突，需要 owner 给"轴只读监测期"豁免口径；daily/labyrinth 的 OCR 失败诊断不受影响（只按 axis 分流）。
- 验证：同一台机、同一轴、DebugMode 开/关交替 20 对（GUI 实机 AB），比较 tick 分布、失败现场、证据完整性。

**P1-2 tick 改为"单回调长循环 + 直连 `post_screencap` + 本地读"（取消每 tick 嵌套任务）**
- 依据：外层本来就是一次长 CustomAction（本机 root task 285.9s）；`post_screencap` 在借用 Context 内可调用（仓库测试 `tests/test_context_backend.py:97` 断言 + labyrinth 生产先例 `movement_execution.py:58-67`；平台离线真 TCP Agent 原型 10/10 成功）。停止语义：每轮 checkpoint，stop 后立刻返回回调，不在回调内等 stop。
- 收益：dev tick ~205–215ms（截图 202 + 本地读 ~2 + 证据 ~1 + 直连 RPC ~10）；GUI tick ~225–240ms（截图 208 + 本地读 + 直连往返），cycle ~240ms → 采样 ~4/s。同时消掉 2 次嵌套识别、2×2.76MB 整帧回传、每 tick 一组事件 sink。
- 风险：中。需补 `bounded_screencap(deadline)`（不能裸 `wait()`）、每 N 轮 owner_source 校验、失败即停语义保持；平台原型出现过 **1 次 `access violation` 未复现**（需 soak 定位）；stop 响应最长一次截图时间。
- 验证：离线 SavedImages/Agent 原型 50 轮 soak → dev 实机 → GUI 实机只读原型（暂停页 N 帧）→ 完整轴验收。

**P1-3 时钟混合时间源（省 OCR，不提频率上限）**
- 做法：`clock ROI 哈希`（0.01ms）检测秒显示是否变化；变化才做一次真实 OCR 重锚；槽事件/秒边界用廉价读。**判定仍只用真实 OCR 秒值**——单调时钟外推只能用于"何时去读"，不能用于"区间包住记录秒"的证据（外推误差 p95 0.41–0.87 游戏秒）。
- 收益：1x/2x 完整 OCR 次数 −39~69%（[模型]）；配合 P1-2 后 tick 里几乎不再有 14.8–117ms 的 OCR 项。
- 风险：中。哈希相同无法区分"冻结"与"运行的同一秒"，检测有 0.5–1.5 游戏秒延迟；必须保证失败重锚与 fail-closed。数字模板（0.7ms）作为候选，先补 0–9 全数字样本、字体/分辨率一致性后再评估生产化。

**P1-4 动作侧"吃游戏秒"的两段（不是频率，但决定 4x 与观感）**
- 暂停链全程 ~5.3–9.5s 真实秒但时钟冻结（不耗游戏秒）；真正耗游戏秒的是 **确认→菜单生效** 与 **恢复→AUTO 确认**。
- 可做：resume 验证只读 AUTO ROI（4x 每次恢复 1.8–2.0→~0.8 游戏秒）；战斗内暂停读回跳过 3 次倍速 OCR（每次暂停页 ~0.35s real）；同秒多行合并一次暂停（改语义，需 owner 决策）。
- 风险：读回范围/证据完整性需 owner 决策。

### P2：决定 4x 能否成立的杠杆（先做 AB，不动生产资格门）

**P2-1 截图后端 AB（唯一能把截图 208ms 降到几十 ms 的途径）**
- 候选：MaaFramework 5.16.1 支持 `EmulatorExtras`（Very Fast/Lossless，仅 MuMu12/LD9/Androws）、`RawByNetcat`（Fast/Low compat/Lossless）、`MinicapStream`（Very Fast/Lossy）、Win32（FramePool/DXGI）。
- 现状：生产固定 `Encode|RawWithGzip`（`PcrMuMuDisplay.StandardCapture`），EmulatorExtras 生产被 `PcrMuMuDisplay.RequireProductionQualification()` 直接阻断（`PcrMuMuDisplay.cs:222-225`），只在单次只读诊断 `PcrMuMuReadOnlyDiagnostic` 使用（`AdbInputMethods.None`、无 Tasker/agent）。
- AB 方案（不改生产资格门、不改配置）：复用只读诊断路径做 **N=20–30 帧** 对照：标准后端 vs EmulatorExtras（同一模拟器、同一物理显示），记录 LinkStart/Screencap/GetCachedImage 各段 P50/P95/max 与帧 SHA；证明同一显示同一画面后，再请 owner 决策"轴专用只读读链"的资格门与证据替代（失败帧仍走 ADB）。
- 若 EmulatorExtras 能到 10–40ms：tick ≈ 40–70ms（+本地读），4x 秒宽 250ms 有 3–6 次采样余量，**4x 从"不可能"变"可设计"**。若不能过资格门，退而求其次测 RawByNetcat（无损、无需改证据链，但兼容性/设备依赖需验），以及"4x 只读用 lossy 流、证据帧用 ADB"的双读链（工程量大）。
- 截图专项调研结论（[capture-options.md](capture-options.md)，2026-11-23）：本机**源分辨率已经是 1280x720**（MuMu 配置 + gzip 字节比双重证据），降分辨率收益为 0，且不应升 1080p；单帧 200ms 中约 55–76ms 是 adb 子进程地板、其余在设备端截屏+gzip+回传，主机侧仅 ~10–15ms。**EmulatorExtras 是唯一量级候选（预期 10–40ms，[推测]，无历史实测，需只读 AB）**；RawByNetcat 预期 120–180ms、依赖设备 `nc`/ARP/NAT；MinicapStream 20–60ms 但 JPEG 有损，会破坏 HSV 槽/模板/OCR/帧哈希证据；Win32 FramePool 快但窗口身份/16:9/输入链路不可行。历史 8 份 GUI 日志从未跑过 Extras/RawByNetcat/Minicap。AB 需用户确认：允许只读诊断窗口、MuMu 实例/clone 索引、保持 720p 与稳定静态画面；AB 用 dev-only Python 探针（`input_methods=0`、无 Tasker/Agent），不改生产资格门。
- scrcpy/pyscrcpy 专项（[scrcpy-options.md](scrcpy-options.md)，2026-11-23）：**不作为通用替代**。① pyscrcpy 1.0.1 在 Python 3.13 直接 `ResolutionImpossible`（依赖 `av<11` 无 3.13 轮），py-scrcpy-client 要求 Python<3.11；唯一现代可选是 MYScrcpy（Python≥3.12/av≥16，但无 PTS、需自写/包一层）。② 官方 "35–70ms" 是设备→主机渲染窗口延迟（30fps、2019 设备），Python 路径第三方实测 0.1–0.2s，只比 ADB 好一点。③ **关键风险是帧新鲜度**：scrcpy/Minimap 都"画面变化才产帧"；scrcpy 靠 `KEY_REPEAT_PREVIOUS_FRAME_AFTER=100ms` 强制重复帧但编码器可能忽略（issues #6500/#6899：静屏最长 20s 无帧/停发），Maa MinicapStream 的 `screencap()` 在 2s 超时后**返回缓存旧帧**——而暂停菜单/cut-in 冻结正是打轴静屏读 SET/AUTO 与槽突降的场景，会破坏"相邻两次新鲜读数"的 fail-closed 语义。④ 有损本身在离线仿真下可接受（槽偏差 ≤0.017 ≪ 0.25 判定阈值；页面/OCR 全过），但 H.264 无无损模式、4:2:0 不可消除。⑤ 生产 Owner 制度性阻断 CustomController（`PcrMuMuDisplay.cs:222-225,248-269`），现实形态只能是"外部进程+共享内存的监测旁路"，且需 PyAV 26.8MB+FFmpeg（x264/x265 许可审计）+adbutils+scrcpy-server push 执行，政策/体积代价高。**结论：若接受有损监测帧，先 AB Maa 自带 MinicapStream（零新依赖、载荷/许可已在仓库清单）；scrcpy 仅作条件候选（MinicapStream 起不来/需要更高画质/坚持不碰 Maa controller 证据链时，用 MYScrcpy 外部进程旁路）。**

**P2-2 BOSS/时间点行"首次 `remaining ≤ S` 即时间点（记录迟到量）"**（owner 语义决策）
- 现状：BOSS 行要求**恰好读到 `remaining == S`**（`axis_runner_native.py:1092-1097`），等价"每游戏秒至少一次读数"——这是 4x 不可行的第二硬约束。
- 模型收益：GUI 4x BOSS 行漏判 87.3%→9.4%，dev 4x 22.8%→1.9%（配合 P1 廉价读可到 0）；代价是状态可能晚 ≤1 游戏秒生效，与"错过即停"语义冲突，需 owner 接受并写入文档。

**P2-3 4x 解锁条件（全部满足再开放）**
(a) 截图 p95 ≤200ms，或接受 P2-2 迟到语义；(b) resume 验证 ≤1 次便宜读（4x ≤0.8 游戏秒）；(c) 实测 4x cut-in 冻结 ≥ open-menu 所需 0.3–0.9s，且同秒链"恢复→发动"延迟 < W 的 20%；(d) 4x 下轴行距 ≥ resume 消耗 +0.5 游戏秒；(e) 实机 ≥20 次含 BOSS+同秒链的轴：0 miss / 0 false accept。

---

## 3. 组合后的预期指标（估算，需实机验收）

| 方案组合 | dev cycle / 采样率 | GUI Owner cycle / 采样率 | 可支持倍速 | 主要代价 |
|---|---|---|---|---|
| 现状 | ~303ms / ~3.3 Hz | ~510ms / ~2.0 Hz（2x 边缘） | dev 1x/2x；GUI 1x（2x 边缘） | — |
| P0 全部 | ~230ms / ~4.3 Hz | ~430–450ms / ~2.3 Hz | 2x 更稳（dev）；GUI 2x 边际改善 | 小改动、不改语义 |
| P0 + P1-1（GUI 关 DebugMode） | ~230ms / ~4.3 Hz | ~340–360ms / ~2.8–2.9 Hz | GUI 2x 有余量 | C# 改动 + 政策豁免 |
| P0 + P1-1 + P1-2/P1-3（直连+本地读） | ~210–220ms / ~4.5–4.8 Hz | ~230–250ms / ~4.0–4.3 Hz | 2x 稳；4x 仍受截图/BOSS 语义限制 | 重构 + 校准 + 实机验证 |
| 再 + P2-1（截图后端 10–40ms） | tick ~40–70ms | tick ~40–70ms | **4x 可设计**（配合 P2-2/P1-4） | 资格门/兼容/证据政策 |

> 表中 cycle = tick + MONITOR_SLEEP；采样率 = 1/cycle。数字来自本报告 §1 实测分项，属**分项相加的估算**，实施后必须用真机 AB 替换。

---

## 4. 明确不建议做的（本次实测否定了这些假设）

1. **不要优化回执/日志/事件 sink**：`_receipt`+`read_receipt_nodes` 0.15ms、`player_log.observe` 0.01ms、`_InputEvidence` sink 0.1ms，收益 <1ms，且可能削弱证据纪律。
2. **不要用裸 `job.wait()` 替代轮询**：无超时会丢失 90s deadline/stop 检查；用 5ms 轮询。
3. **不要让单调时钟外推参与判定**：误差 p95 0.41–0.87 游戏秒，会破坏"区间包住记录秒"的可证性与 fail-closed。
4. **不要跳过确认读、不要放宽 UB 区间条件**：仿真显示"无 cut-in 冻结时"现有区间条件已有 ~16%/行的误接受风险，安全实际依赖"UB 必有 cut-in + 确认读"。
5. **不要指望只把 Encode 换成别的 ADB 方法提速**：框架已在 `Encode|RawWithGzip` 中自动选最快 RawWithGzip（191ms vs 308ms）；ADB 系无损上限就在这里。
6. **不要在单帧上做并行识别**：5 槽/AUTO/页面合计 <1ms，并行无意义；真正的并行空间是"截图与上一帧处理重叠"（P1-2 的双缓冲，收益 ~10–30ms）。

---

## 5. 验证与验收方案（可直接复用）

**离线（无设备，当前即可跑）**
1. `readchain` 基准：`.agents/research/axis-perf/readchain/bench_readchain.py`（SavedImages + 真实资源，30 次/5 预热；测 tick 等待策略、分项、DebugMode A/B、廉价读等价性）。
2. `timing` 仿真：`.agents/research/axis-perf/timing-sim/`（直接回放生产 `_monitor_row`，覆盖 1x/2x/4x、冻结、读失败/闪光、负例 fail-closed；判定逻辑一改就把它当回归）。
3. 真实日志解析：本机 GUI 原生日志（`gui/MFAAvalonia/bin/x64/Release/debug/maafw*.log`）可解析 screenshot duration、嵌套识别 duration、反向 RPC 计数、tick 间隔——已用于本报告的 [实测] 数字，实施后应作为常规基准。

**实机 AB（每个开关/后端都要）**
1. DebugMode：同机同轴、开/关交替 ≥20 对；比 tick p50/p95、失败现场、证据完整性。
2. 截图后端：只读诊断路径 N=20–30 帧对照（标准 vs EmulatorExtras / RawByNetcat），记录各段耗时与帧 SHA；**不动生产资格门**。
3. 直连截图长循环：先离线 Agent 原型 50 轮 soak（无死锁/无 access violation），再 GUI 只读原型（暂停页 N 帧），最后完整轴。
4. 倍速验收：每个开放倍速实机 ≥20 次（含 BOSS 行、同秒链、连续 SET 变化），0 miss / 0 false accept；人工制造 miss 验证失败现场；记录 tick gap p50/p95/p99、运行秒实测、暂停周期、resume 确认 tick 数。

---

## 6. 需要 owner 决策 / 未确证事项

**决策**
1. 轴是否豁免"DebugMode/OCR 诊断取证"政策（P1-1），豁免后失败证据以什么为准。
2. 是否允许监测期回调内直连 `post_screencap` 长循环（P1-2）及 stop 验收口径。
3. BOSS 行是否接受"≤1 游戏秒迟到"（P2-2）；4x 是否进入路线图。
4. 是否批准 EmulatorExtras 只读 AB，以及若收益成立如何定义轴专用资格门（P2-1）。
5. 恢复读回/暂停读回的字段范围是否可裁剪（P1-4）。

**未确证（实施前必须补测）**
1. 真实 GUI Owner + AdbController 下回调内截图（离线代理已验证可调用，真机组合未验；1 次 access violation 未复现）。
2. GUI 关闭 DebugMode 的真实净降幅（96–102ms 来自离线 SavedImages；R53 216→108ms 为同量级旁证）。
3. `cached_image`/失败帧在 DebugMode off + 真实 Adb 下是否仍可用。
4. 时钟数字模板等价性（缺 4/6/8，字体/分辨率/渠道一致性）。
5. EmulatorExtras / RawByNetcat 实际截图耗时与显示绑定行为。
6. 2x 游戏秒实测 507ms vs 456ms 的差异（影响 4x 余量 ~9%）；4x cut-in 冻结真实时长是否按倍速缩放；同秒链"恢复→发动"延迟。
7. 本机 GUI 的 p95 tick 间隔含换行暂停间隙，不能直接当监控周期；实施后需按"纯监测段"重测。

---

## 7. 建议排期（最小闭环）

1. **第 1 周（零风险）**：P0-1（5ms 轮询）+ P0-2（自适应 sleep）+ P0-3（本地页面/AUTO/去 sha）→ 离线回归 + dev 实机 tick 分布；预期 dev 采样 +30%。
2. **第 2 周（决策+AB）**：P1-1 的 GUI DebugMode AB（不动生产默认，先 AB 验证）；P2-1 只读诊断截图后端 AB（EmulatorExtras vs 标准）。两个 AB 决定后续是否值得投入。
3. **第 3 周起（有条件）**：若 AB 收益成立→P1-2（直连长循环 + 本地读）+ P1-3（时钟门控）实现与 soak；随后按 §5 做完整轴验收。若 EmulatorExtras 通过资格门 → 排 P2-2/P2-3 的 4x 设计；否则明确维持"最高 2x"并向用户说明 4x 的硬约束。

---

## 附录 A：证据索引

| 主题 | 位置 |
|---|---|
| tick 入口/等待/判定 | `src/pcr_maa/axis_runner_native.py:1035-1149` |
| tick 读取体/分项 | `:465-498`（时钟 OCR `:143`、页面 `:299-301`、槽 `:455-463`、AUTO `:336-343`、sha `:493`） |
| 监控循环与 sleep | `:58,1149`；`MONITOR_SLEEP=50ms` |
| BOSS 行精确秒 | `:1081-1101`（尤其 `:1092-1097`） |
| 暂停/状态应用链 | `_open_pause :1193`、`_apply_step_state :1211`、`_resume_from_pause :1256`、`_apply_state :941` |
| `native.run` 50ms 轮询 | `src/pcr_maa/native.py:323-328` |
| 借用 Context 直连截图 | `src/pcr_maa/context_backend.py:78-90`；测试 `tests/test_context_backend.py:97`；先例 `src/pcr_maa/labyrinth/movement_execution.py:58-67` |
| GUI DebugMode 强制开启 | `gui/MFAAvalonia/MFAAvalonia/Extensions/MaaFW/MaaProcessor.cs:4511-4516,4542-4549`；`gui/MFAAvalonia/MFAAvalonia/Pcr/PcrOcrDiagnostics.cs:35-38` |
| 截图后端/资格门 | `gui/MFAAvalonia/MFAAvalonia/Pcr/PcrMuMuDisplay.cs:16,172-225,248-288`；`PcrMuMuReadOnlyDiagnostic.cs:67-77` |
| 截图方法枚举 | `maa/define.py`（`MaaAdbScreencapMethodEnum`：Encode=2、RawWithGzip=4、RawByNetcat=8、MinicapStream=32、EmulatorExtras=64） |
| 真实耗时证据 | `docs/PCR_AXIS_RUNNER_STAGE2.md:75,136-138`；`docs/R53_PERFORMANCE.md:9,77,79`；`.runtime/axis-stage2/probes/*/probe.json`；本机 GUI `maafw.bak.2026.11.23-20.32.22.334.log` |
| 分报告 | `readchain/README.md`、`platform.md`、`timing.md`、`timing-sim/`、`lead/bench_debug2.json`、`lead/gui-owner-timeline.json` |
