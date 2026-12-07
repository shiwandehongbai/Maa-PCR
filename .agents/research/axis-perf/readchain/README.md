# 打轴器战斗 tick 读取链离线测量与廉价读链原型

task-1 交付物。只读仓库源码：所有写入都在 `.agents/research/axis-perf/readchain/` 下。

- 基准脚本：`bench_readchain.py`（可复现，约 95–100s，30 次重复 / 5 次预热）
- 原始结果：`results.json`（脚本输出，含每个数字的 n/mean/p50/p95/max）
- 运行环境：本 worktree 的 `.venv`（Python 3.13.16，maafw 5.16.1，cv2/numpy），Windows 10，12 逻辑核；
  **不连接模拟器/游戏/ADB，不发送任何输入**。
- 复现命令（在 worktree 根目录）：

```powershell
$env:PYTHONPATH='src'
& 'D:\Project\maa\Maa-PCR\.venv\Scripts\python.exe' -X utf8 `
    .agents/research/axis-perf/readchain/bench_readchain.py --reps 30 --warmup 5 --mode both
```

脚本每次运行会在本目录重建 `maa-runtime/`（Maa 日志）和 `native-run/`（runner 目录），可随时删除。

---

## 0. 结论摘要

1. **离线 SavedImages 回放里，一次 `AXBattleTick`（生产 dev 路径：`tasker.post_task` + 50ms 轮询）P50 = 51.3ms。**
   换 `job.wait()` 后 P50 = 29.3ms；即 **50ms 轮询本身平均占 ~21ms（成对 A/B 均值 19.2ms）**。
2. **真实 dev 链路 = 真实截图 202.4ms + 离线非截图部分 51.4ms ≈ 253.8ms**，
   与真实 dev 探测 tick P50 253.4ms、文档平均 250.1ms 吻合（见 §2）。**离线测到的就是"可省引擎/识别开销"这一半**；
   另外 ~200ms 只能靠换截图后端解决，离线基准测不到、也不能声称能省。
3. **读取链里唯一的大头是时钟 OCR：14.8ms/tick**（占非截图部分约 29%）。页面标签 TemplateMatch 1.7ms、
   5 路 HSV 槽合计 0.4ms、AUTO 2 次模板 0.3ms、全帧 sha256 2.4ms。
4. **假设中列出的 `_receipt`/`read_receipt_nodes`、`player_log.observe`、`_InputEvidence` sink 都不耗时**：
   分别 0.15ms、0.01ms、sink 开/关 0.10ms，且"关掉 sink"成对 A/B 差异 ≈0（p50 -0.18ms）。不应作为优化项。
5. **DebugMode 是 GUI Owner 路径的隐藏大头：成对 A/B 测到开启后每 tick +96～102ms**（job.wait 29.3→126.5）。
   机制是每个原生识别结果都保留一整帧 raw image（debug off 时 `raw_image` 为空 `(0,0,3)`，on 时为 `(720,1280,3)`；
   一次 tick 共 3 个原生识别：外层 Custom + 页面标签 + 时钟 OCR）。dev 直连实测默认是 **off**；
   GUI 的 `PcrOcrDiagnostics` 构造会强制 on（`PcrOcrDiagnostics.cs:35-38`，而 axis 跑在 `PCRAlphaEntry` 内）。
6. **DebugMode 关闭不影响 tick 热读回执**：`read_receipt_nodes` 仍能拿到 `all/best/filtered` 与
   `best.detail`（`remaining_seconds`/`ub_fractions`/`ub_ready`/`auto` 全在），`tasker.controller.cached_image`
   也仍可用；消失的是**失败取证用的每个识别的原始帧**（`raw_image` 空 / `draws` 为 null）。
7. **廉价读链原型（一次取图后纯 cv2）走完全部读取只要 4.2ms（含 sha256）/ 1.7ms（不含 sha256）**，
   对比原生回调体 20.0ms。其中页面判定用与 pipeline 完全相同的模板+阈值+TM_CCOEFF_NORMED，
   在 20 张校准样本上 20/20 与校准页标签一致；7 张战斗帧的 page/槽/AUTO/读秒 7/7 与真实 native tick 完全一致。
   **时钟数字模板读秒只能算"上限估计"**：7 帧语料上 leave-one-out 可测数字 19/19 正确，但缺 4/6/8 三个数字、
   2 个 singleton 不可测，不能证明与 OCR 等价（详见 §6）。
8. 扣除截图后的占比、可省项与风险见 §7、§8；与 lead 假设不符的点见 §9；不确定点见 §10。

---

## 1. 测量条件与局限（重要）

| 项 | 说明 |
|---|---|
| 回放方式 | 真实 `assets/resource`（OCR 模型/模板）+ 真实 pipeline（`build_pipeline`）+ `SavedImages` CustomController（`src/pcr_maa/replay.py:5-45`），一次 tick 恰好 1 次 screencap（实测 1.0 次/tick）。 |
| **不含真实 ADB 截图** | `SavedImages.screencap()` 是**进程内回调 + numpy copy**（实测 0.7–1.0ms），真实 ADB 截图 P50 是 **202.4ms**（见 §2）。所以本文所有离线数字是"**非截图部分**"，结论定位为**占比与上限分析**，不是整链绝对值。 |
| 帧来源 | 单帧回放 `battle-ub-ready.png`（62 秒、AUTO off、4 槽满 1 槽 0.798）；精度验证用 7 张战斗帧 + 全部 20 张校准样本。 |
| DebugMode | 两种配置都显式设置并全程固定：`Tasker.set_debug_mode(True/False)` + `Tasker.set_reco_image_cache_limit(16)`（GUI 的 `PcrOcrDiagnostics` 也是这两个选项，`PcrOcrDiagnostics.cs:35-38`）。阶段顺序 off→on；关键差异另用 3 对**交替 A/B 块**重测（paired 小节），避免批次漂移。 |
| 主机负载 | 测量期间同主机还有其它 agent 的离线基准并发运行（12 逻辑核），**均值有 ±5–10ms 级抖动**；因此关键对比用同批次/交替的成对数字，表格里同时给出 p50/p95/max 与批次。 |
| 计时 | `time.perf_counter()`；回调内分解用 monkeypatch 包装 `AxisCharacters.analyze/_hit/_word/_tp_fraction/_score` 与 `same_frame_context`（不改源码）；端到端用 `NativeAxisRunner._tick()`（与生产 `_tick` 同一函数，`axis_runner_native.py:1035`）。 |
| 未覆盖 | GUI Owner 的 `ContextTasker.run_task` 嵌套路径、真实 AdbController、失败/重试路径、多帧连续回放、`set_save_draw` 影响。这些属于 task-2 范围。 |

---

## 2. 离线基准与真实链路的对应关系（先对齐口径）

真实链路证据（lead 已核实 + 本报告复核）：

- 真实设备 ADB 截图（MuMu，native log speed_test）：`RawWithGzip = 191ms`、`Encode = 308ms`，
  `.runtime/cli-f7cc3cb3d9474addafa630cd5e827b84/maa/maafw.log:1048-1061`；框架最终选最快 `RawWithGzip`（:1061）。
- 历史 dev 探针实测每帧截图 `shot_ms P50 = 202.4ms`（n=139/70）：
  `.runtime/axis-stage2/probes/20261122-143640/probe.json`、`20261122-143840/probe.json`
  （探针脚本 `.runtime/axis-stage2/probe_ticks.py:50-64`，**只读，未改动**）。
- 同一探针的 tick 本身（含自己的一次截图）P50 = 253.4ms（n=100）：
  `.runtime/axis-stage2/probes/20261122-143000/probe.json`；
  文档平均 250.1ms/423 次（dev 2x）、248.6ms/419 次（dev 1x）：`docs/PCR_AXIS_RUNNER_STAGE2.md:75,136-137`。
- GUI Owner 路径平均 388.4ms、最大 2620.6ms：同文档 `:138`。

对应关系：

```
dev tick（实测 P50 253.4ms，文档均值 250.1ms）
  = ADB 截图（202.4ms，离线测不到）
  + 非截图读取链（本基准 offline poll50 tick P50 = 51.3ms）
  253.4 ≈ 202.4 + 51.0
```

也就是说：**离线基准可以解释真实 dev tick 的"另一半"，并用于计算各环节占比与优化上限；
不能把截图那 200ms 记到读取链优化账上**——那只能换截图后端（MuMu EmulatorExtras 正式入口目前被阻断，
见 `docs/R53_PERFORMANCE.md:79`；`docs/R53_PERFORMANCE.md:9` 的 TCP 场景 160–190ms 亦同量级）。

---

## 3. (a) 整次 `AXBattleTick` 往返与等待策略（DebugMode off）

生产 dev 路径：`_tick()`（`axis_runner_native.py:1035`）→ `self.run('AXBattleTick')`（`:708`）→
`native.run()`（`native.py:285`）→ `tasker.post_task`（:323）+ `while not job.done: time.sleep(0.05)`（:325-328）。

单位 ms，n=30，预热 5：

| 等待策略 | mean | p50 | p95 | max | 说明 |
|---|---|---|---|---|---|
| **poll50（生产 dev 路径）** | 51.4 | 51.3 | 52.1 | 52.2 | 50ms 轮询，任务完成后最多再等 50ms |
| `job.wait()` | 30.0 | 29.3 | 34.4 | 35.4 | 原生阻塞等待；**丢失 90s deadline/stop 检查**（见 §8） |
| 轮询 1ms | 33.7 | 33.2 | 42.9 | 47.6 | 保留 deadline，每秒 1000 次唤醒（离线开销可忽略） |
| 轮询 5ms | 35.0 | 34.9 | 46.0 | 47.1 | 推荐折中：保留 deadline，单 tick ~5–20 次状态查询 |
| 轮询 10ms | 33.3 | 32.8 | 43.0 | 43.5 | 同上 |
| 忙等（native 任务时长下界） | 32.6 | 31.8 | 38.3 | 39.8 | 直接反映任务体时长 |
| 关掉 `_InputEvidence` sink | 51.6 | 51.6 | 52.2 | 53.1 | 与 poll50 无差异（paired 见 §5.4） |

成对 A/B（3 对交替块，每块 5 次，排除批次漂移）：`job.wait() - poll50`：
mean **-19.2ms**、p50 **-27.1ms**、范围 -31.5 ~ +0.9ms。轮询代价 = 任务完成时刻相对 50ms 边界的余数，
**不是固定 50ms**；本机任务体约 30ms 时平均 ~19–21ms。

DebugMode on 时同样对比（见 §5.5）：poll50 152.8 / job.wait 128.2。

> 关键交叉验证：离线 poll50 tick 51.3ms + 真实截图 202.4ms = 253.7ms ≈ 真实 tick P50 253.4ms。
> 说明 dev 路径上没有隐藏的额外大开销；`native.run` 的回执转换、事件 sink、player_log 等都很便宜（§5）。

---

## 4. (b) 组件分解（DebugMode off，生产 dev 路径）

### 4.1 回调内分解（`AxisCharacters.analyze`，n=30，单位 ms）

生产回调入口 `analyze`（`axis_runner_native.py:536`），tick 分支 `:609-612` → `read_tick`（`:465-498`）。
以下用 monkeypatch 包装同名方法得到（不改源码）：

| 阶段 | 代码位置 | mean | p50 | p95 | 每 tick 次数 |
|---|---|---|---|---|---|
| `same_frame_context`（建同帧 `ImageBuffer`） | `frame_recognition.py:25-48` | 0.01 | 0.01 | 0.01 | 1 |
| 页面标签 `AXLabel_battle_0` TemplateMatch | `axis_runner_native.py:299-301`（`read_tick:472`） | 1.68 | 1.59 | 2.44 | 1 |
| **时钟 OCR `AXBattleClock`** | `:309-318`（`read_tick:474`） | **14.80** | **14.29** | **17.63** | 1 |
| 5 路 UB 槽 HSV `_tp_fraction` | `:455-463`（`read_tick:478-479`） | 0.08×5 = 0.40 | — | — | 5 |
| AUTO 模板 `_score` | `:336-343`（`read_tick:487-489`） | 0.15×2 = 0.30 | — | — | 2 |
| `hashlib.sha256(image.tobytes())` | `read_tick:493` | 2.38† | 2.28 | 2.71 | 1 |
| 其余（参数 json、dict、结果序列化） | — | ≈0.5（推算） | — | — | — |
| **`analyze` 合计** | — | **20.0** | **19.3** | **23.3** | 1 |

† sha256 无法在回调内单独打点（是内联表达式），用同一帧独立微基准（§4.3）的 2.38ms 代入；
上面分项之和 19.6ms 与 `analyze` 实测 20.0ms 吻合，说明**回调内没有遗漏的大项**。

所有嵌套识别都走同帧路径：`_FrameContext.run_recognition` 调 `MaaContextRunRecognition` + `ImageBuffer`
（`frame_recognition.py:40-62`），**不会每识别一次重新截图**（实测 screencap/tick = 1.0）。

### 4.2 端到端组件探针（BenchProbe，job.wait 口径，n=30）

用注册的基准专用 CustomRecognition，在一次真实嵌套任务里只执行一个候选步骤，端到端均值（含
任务调度/回执）；"增量"= 该项 − `noop`（一个立即返回的空 Custom 回调）：

| 操作 | 端到端 mean | 增量 vs noop | 回调内 mean |
|---|---|---|---|
| `noop`（Custom 回调基座） | 9.0 | — | 0 |
| `frame_ctx`（只建同帧 buffer） | 8.0 | ≈0 | 0 |
| `page`（同帧页面标签） | 10.6 | +1.6 | 2.3 |
| `clock`（同帧时钟 OCR） | 26.9 | +17.9 | 19.1 |
| `slots`（5×HSV） | 7.2 | ≈0 | 0.3 |
| `auto`（2×模板） | 8.9 | ≈0 | 0.4 |
| `sha256` | 10.9 | +1.9 | 2.4 |
| `local_all`（slots+auto+sha） | 11.5 | +2.5 | 3.2 |
| `tick_body`（page+clock+slots+auto+sha） | 29.2 | +20.2 | 21.3 |
| DirectHit 任务地板（无 Custom 回调） | 2.2 | — | — |

读法：一次普通任务的"地板"约 2ms；Custom 回调基座约 9ms（≈2ms 地板 + 7ms 回调边界/回执/事件）；
`tick_body` ≈ 9 + 20 ≈ 29ms，而真实 tick job.wait 30–35ms——各项可加性成立。

### 4.3 固定开销与单次原语（独立微基准，n≥30，单位 ms）

| 项 | mean | p50 | 结论 |
|---|---|---|---|
| SavedImages screencap（python 回调本体） | 0.74 | 0.71 | 进程内内存 copy，≈1ms；**真实 ADB 截图 ~202ms 不在这个数里** |
| `controller.post_screencap().wait()`（Python 主动发起 controller job） | 5.64 | 5.22 | 仅说明独立 Python 发起截图 job 的框架开销；生产 tick 不这样取图 |
| `hashlib.sha256(frame.tobytes())`（1280×720×3） | 2.38 | 2.28 | 每 tick 一次，可省但属回执证据字段（§7） |
| 5 路 HSV 槽 | 0.19 | 0.15 | 便宜 |
| AUTO 2 次模板 | 0.23 | 0.25 | 便宜 |
| 页面标签本地匹配（模板+ROI+TM_CCOEFF_NORMED） | 0.08 | 0.07 | 与 pipeline 同模板同阈值，得分 0.9928 |
| clock ROI sha256（变更检测用） | 0.01 | 0.01 | 可做"秒是否变化"的廉价检测 |
| 时钟数字模板读秒 | 0.68 | 0.68 | 可行性原型，非等价（§6） |
| **`native._receipt` 转换**（成功路径，含 `read_receipt_nodes`） | **0.15** | 0.14 | **不是瓶颈**（`native.py:367-383`、`recognition_metadata.py:31-76`） |
| `_receipt` + `_check_receipt` | 0.15 | 0.15 | 同上 |
| **`player_log.observe`**（未配置 / 配置了 emit 回调） | 0.00 / 0.01 | 0.00 | **不是瓶颈**（`player_log.py:105-152`；emit 在独立 pump 线程） |
| **`_InputEvidence` open+close** | **0.10** | 0.08 | **不是瓶颈**（`native.py:165-263`） |
| tick detail JSON 往返 | 0.02 | 0.02 | 便宜 |

### 4.4 事件与回执证据

- 每 tick 原生事件：**15 条**（tasker sink 2 条 Task 事件；context sink 13 条 Node.*：
  `Node.Recognition.Starting/Succeeded` 各 3、`RecognitionNode` 各 2、`NextList` 各 1、`Action` 各 1、`PipelineNode` 各 1）。
  事件回调都很快，端到端可测差异 ≈0（§5.4）。
- `_InputEvidence` 在每次 `native.run` 都开两个 sink（`native.py:321`、`222-240`），`player_log.observe` 每 tick 都跑（`native.py:346`）——
  实测它们合计 <0.2ms，**不需要为它们做改造**。

---

## 5. DebugMode on/off（GUI Owner 路径的关键实验）

### 5.1 为什么测

GUI 的 `PcrOcrDiagnostics` 构造（`gui/MFAAvalonia/MFAAvalonia/Pcr/PcrOcrDiagnostics.cs:35-38`）会
`SetOption_RecoImageCacheLimit(16) + SetOption_DebugMode(true)`；`MaaProcessor.cs:4511-4515` 在
`task == "PCRAlphaEntry"` 时创建它，axis 整个执行都跑在这个任务内部，结束时才恢复
`ShowHitDraw`（`MaaProcessor.cs:4547`）。`docs/R53_PERFORMANCE.md:77` 记录过关闭 DebugMode 后
默认读取链 P50 216.26→107.71ms（保存画面、隔离进程实验）。

### 5.2 结果（n=30，`set_reco_image_cache_limit(16)` 两种模式都设）

| 指标 | DebugMode off | DebugMode on | 差值 |
|---|---|---|---|
| tick poll50（生产 dev 路径） | 51.4 | **152.8** | **+101.4** |
| tick `job.wait()` | 30.0 | **128.2** | **+98.2** |
| busy-poll（任务体） | 32.6 | 127.5 | +94.9 |
| 回调内 `analyze` | 20.0 | **81.4** | **+61.4** |
| 　页面标签 | 1.68 | 31.57 | +29.9 |
| 　时钟 OCR | 14.80 | 46.06 | +31.3 |
| 　HSV 槽 / AUTO / sha256 | 0.4 / 0.3 / 2.4 | 0.4 / 0.15 / 2.1–2.4 | ≈0（纯本地不受影响） |
| BenchProbe `noop`（Custom 回调基座） | 9.0 | 36.1 | +27.1 |
| 回执转换 / player_log / sink | 0.15 / 0.01 / 0.10 | 0.18 / 0.01 / 0.17 | ≈0 |

**成对 A/B（3 对交替块，job.wait）**：`on - off` mean **+102.0ms**、p50 **+95.6ms**（范围 94.9–115.4），
与上表一致。也就是每次"原生识别"（外层 Custom、页面标签、时钟 OCR 各一次）在 DebugMode on 时
多 ~30ms，3 次合计 ~100ms/tick。

### 5.3 证据影响（DebugMode 关闭安全性的核心）

对一次 tick 里 3 个识别分别调 `tasker.get_recognition_detail(reco_id)`：

| 字段 | off | on |
|---|---|---|
| `raw_detail` 键 | `all/best/filtered` | `all/best/filtered`（相同） |
| `best.detail`（tick 读到的秒/槽/AUTO） | 完整可用 | 完整可用 |
| `read_receipt_nodes` 回执节点 | 正常（`native.py:371-372`、`recognition_metadata.py:57-64`） | 正常 |
| `detail.raw_image` | **(0,0,3) 空** | **(720,1280,3) 整帧** |
| `detail.draws` | null | null（本配置下两种模式都为空；`set_save_draw` 未单独实验） |
| `tasker.controller.cached_image` | **[720,1280,3] 可用** | 可用 |

结论（针对 tick 热读，离线已验证）：
- **热读完整性不受影响**：`_detail`/`read_receipt_nodes` 在 off 下仍拿到全部需要字段，回执 JSON 字段集相同。
- **失败取证受影响**：每个识别缓存的原始帧（`raw_image`）在 off 下为空。仓库的失败取证依赖它：
  `FailureDiagnostics.capture` 读 `detail.raw_image` 存失败原帧（`src/pcr_maa/ocr_diagnostics.py:98-102`），
  且 `FailureDiagnostics.attach` 自己也强制 `set_debug_mode(True)`（`ocr_diagnostics.py:67`）；
  GUI 侧 `PcrOcrDiagnostics` 也是靠 debug 缓存取失败帧（`PcrOcrDiagnostics.cs:37,85-105`）。
- tick 读失败时的 `save_frame('tick-unreadable')` 用的是 `tasker.controller.cached_image`（`axis_runner_native.py:751-761`），
  离线 SavedImages 下 off 模式仍可用；**真实 AdbController/Owner 下是否同样可用未验证**（task-2）。
- 因此"热读关闭 DebugMode"对 dev 直连路径是 **已测可行**；对 GUI 路径需要同时改造 C# 诊断器
  （只在失败时开关，或放弃失败帧证据），属于平台/策略决策，本报告不代替评审。

---

## 6. (c) 廉价读链原型

### 6.1 原型设计

一次取图（真实链路里就是那 ~202ms 的截图，离线用 SavedImages 1 次 copy）后，全部在 Python/cv2 完成：

| 读取项 | 原型做法 | 与生产语义关系 |
|---|---|---|
| 页面判定 | `AXLabel_battle_0` 同模板 + 同 ROI + 同阈值 .9 + `cv2.TM_CCOEFF_NORMED`（`calibration.pages.battle.labels[0]`；生产 `axis_runner_native.py:299-301` + `build_pipeline:140-145`） | **等价**（同模板/同阈值；见 6.3 验证）。结果页在 pipeline 里是 OCR（`pages.result.labels` 为 OCR），原型不做，只区分"战斗/非战斗"，命中失败回退原链路 |
| 5 路 UB 槽 | 复用生产 `_tp_fraction`（`axis_runner_native.py:455-463`，纯本地 HSV） | **完全相同代码** |
| AUTO | 复用生产 `_score` + `battle_auto` 模板（`:336-343`、`read_tick:487-489`） | **完全相同代码** |
| 读秒 | 时钟 ROI 内二值化+列投影切 4 个字形（`M:SS`），按数字模板 IoU 分类；失败返回 None | **上限估计**（非等价，见 6.4） |
| 帧哈希 | `sha256(image.tobytes())` | 与生产一致；可省略（§7） |

实现位置：`bench_readchain.py` 的 `ClockDigits`、`local_page`、`cheap_chain_read`、`page_templates_from`。

### 6.2 耗时（n=30，DebugMode off，单位 ms）

| 组合 | mean | p50 | p95 | max |
|---|---|---|---|---|
| 全链（页面+5 槽+AUTO+读秒+sha256） | **4.29** | 4.22 | 5.05 | 5.19 |
| 全链去掉 sha256 | **1.74** | 1.68 | 2.53 | 2.83 |
| 页面+5 槽+AUTO（不读秒） | 0.79 | 0.68 | 1.37 | 1.73 |
| SavedImages 单次取图（copy） | 1.00 | 0.91 | 1.71 | 1.98 |

对照生产（§4）：回调体 `analyze` 20.0ms（其中时钟 OCR 14.8、页面 1.7、sha 2.4）；
即**"回调内本地化"最多可把 20.0ms 压到 ~1–4ms**（时钟模板成立的前提下）。
注意这 1–4ms **不含**每 tick 任务调度/回执/轮询（§4.2 的 ~7–10ms 与 §3 的 ~19–21ms 仍要另算）。

### 6.3 等价性验证

- **页面判定**：全部 20 张校准样本（7 battle / 2 result / 11 其它）上，本地"战斗/非战斗"判定
  与校准页标签 **20/20 一致**（战斗帧全部命中，非战斗帧全部未命中；页面标签模板得分 0.9928）。
- **战斗帧完整读取**：7 张战斗帧上，原型的 `page` / `ub_ready` / `auto` / `remaining_seconds`
  与真实 `AXBattleTick` 输出 **7/7 完全一致**：

| 帧 | native 秒 | 原型秒 | native ready | 原型 ready | native auto | 原型 auto |
|---|---|---|---|---|---|---|
| battle.png | 69 | 69 | 00000 | 00000 | True | True |
| battle-five.png | 83 | 83 | 00000 | 00000 | True | True |
| battle-start.png | 83 | 83 | 00000 | 00000 | False | False |
| battle-ub-ready.png | 62 | 62 | 11110 | 11110 | False | False |
| battle-cutin.png | 59 | 59 | 11111 | 11111 | False | False |
| battle-ub-fired.png | 70 | 70 | 00000 | 00000 | False | False |
| battle-auto-on.png | 67 | 67 | 00000 | 00000 | True | True |

（真实 native tick 的读秒与 `tests/test_axis_runner.py:334-344` 的 5 帧期望及另 2 帧一致。）

### 6.4 时钟数字模板：只能定位为"上限估计"

- 字形切分：7 帧全部稳定切成 4 段（1 个分钟位 + 冒号 + 2 个秒位），字形盒坐标见 `results.json`
  的 `cheap.segmentation`。
- 数字模板覆盖：`{0,1,2,3,5,7,9}`；**语料里从未出现 4/6/8**，也没有 1:29~1:49 等数字组合。
- leave-one-out（用其余帧模板判 held-out 帧）：**可测数字实例 19/19 正确**；
  `battle-cutin` 的 5、`battle-auto-on` 的 7 在 held-out 时无模板 → 无法测（整串读成 `0:09`/`1:02` 属预期失败）。
- 因此：**"时钟可以用数字模板 ~0.7ms 读"是上限估计，不是生产结论**。生产等价需要：
  覆盖 0–9 的真实帧、字体/分辨率/B服渲染一致性证据、失败阈值标定（同 OCR 的 threshold/expected 语义）；
  失败时必须 fail-closed 返回 None（本原型已是如此）。风险清单见 §8。
- 替代折中（未单独实现，只给了成本）：`clock ROI sha256 = 0.01ms` 可做"秒是否变化"检测，
  秒变化时才调一次真实 OCR（14.8ms）→ 平均可摊薄；但"中间秒用单调时钟推算"的语义正确性属于 task-3。

---

## 7. 扣除截图后的占比表与每个环节的节省空间

### 7.1 dev 直连 tick 预算（真实 P50 253.4ms；文档均值 250.1ms）

| 环节 | 实测/推导 ms | 占 253.4 | 来源 |
|---|---|---|---|
| **ADB 截图（真实设备）** | **202.4** | **79.9%** | 真实探针 shot_ms P50（§2），离线测不到 |
| 时钟 OCR（AXBattleClock） | 14.8 | 5.8% | 离线回调内实测 |
| 页面标签 TemplateMatch | 1.7 | 0.7% | 离线回调内实测 |
| 5 路 HSV 槽 | 0.4 | 0.2% | 离线回调内实测 |
| AUTO 2 路模板 | 0.3 | 0.1% | 离线回调内实测 |
| 全帧 sha256 | 2.4 | 0.9% | 离线微基准 |
| 任务调度/回执/回调边界/证据 sink 等共用开销 | 10.0 | 3.9% | 推导：job.wait 30.0 − analyze 20.0 |
| 50ms 轮询等待 | 21.4 | 8.4% | 实测：poll50 51.4 − job.wait 30.0（成对均值 19.2） |
| 合计 | 253.4 | 100% | 与真实 tick P50 253.4、文档均值 250.1 吻合 |

**结论：在 dev 直连路径里，非截图部分只有 ~51ms；其中"能大幅优化"的只有时钟 OCR（14.8ms）、
轮询（~21ms）、任务/回执底座（~10ms）和 sha256（2.4ms）；截图 202.4ms 只能换后端。**

### 7.2 GUI Owner tick 预算（实测均值 388.4ms）

| 环节 | 估计 ms | 占 388.4 | 依据 |
|---|---|---|---|
| ADB 截图 | 202.4 | 52.1% | 同上 |
| DebugMode 强制开启的额外识别开销 | ~96–102 | ~25% | 离线成对 A/B（§5.2） |
| 非截图、非-debug 的读取链（离线 job.wait） | 30.0 | 7.7% | §3 |
| Owner 嵌套任务/上下文/IPC/诊断事件等剩余 | ~54 | ~14% | 推导：388.4 − 202.4 − 102 − 30.0（**未离线复现**） |

> GUI 路径用的是 `ContextTasker.run_task`（`context_backend.py:201-230`，同步 `context.run_task`，
> 注释明确 "No post_task, wait, retry…"），**没有 50ms 轮询项**；
> 但 Owner 嵌套/事件/上下文开销更大。上面最后一行是差值推导，不是实测，需 task-2 验证。

### 7.3 可省项、预计降幅与风险

| # | 措施 | 离线实测可省（每 tick） | 对真实 dev tick 的预计 | 风险/前提 |
|---|---|---|---|---|
| 1 | **GUI 热读关闭 DebugMode**（或只在失败时开） | **96–102ms**（成对） | GUI 388.4 → ~286（若 Owner 开销不变） | 失败原帧证据丢失（`raw_image` 空）；GUI `PcrOcrDiagnostics` 依赖它取帧（`PcrOcrDiagnostics.cs:37,85-105`）；成功回执不受影响（§5.3）。需 Owner/C# 决策 |
| 2 | **50ms 轮询 → `job.wait()`** | **19–21ms**（成对均值 19.2，p50 27.1） | dev 250 → ~231 | `job.wait()` 是无限阻塞（`maa/job.py:38-48`），会丢失 `native.py:325-328` 的 90s deadline 与 stop 检查；若采用，需外部看门狗或保留轮询但降到 1–5ms |
| 3 | **轮询 5ms（保留 deadline）** | ~16ms（51.4→35.0，单批次） | dev 250 → ~235 | 每秒 ~200 次状态查询（本机开销可忽略）；对 2x/1x 的收益小于 2 |
| 4 | **时钟 OCR → 数字模板/ROI 差分** | 上限 **~14.1ms**（14.8 OCR − 0.7 模板；完全本地化）/ 摊薄后可更多 | dev 250 → ~236 | **未证明等价**：语料仅 7 帧、缺 4/6/8、字体/分辨率变化、失败语义需重标定（§6.4） |
| 5 | **页面标签 → 本地同模板匹配** | 1.7ms | dev 250 → ~248（与 4 可叠加） | 低：同模板同阈值，20/20 样本一致；长期仍依赖 Maa TemplateMatch 与 cv2 行为一致 |
| 6 | **热读去掉 `frame_pixel_sha256`** | 2.4ms | dev 250 → ~248 | `frame_pixel_sha256` 在 `axis_runner_native.py:493,496,498` 只生成；当前 axis_runner 无消费点（grep 仅生成处），但它是回执证据约定的一部分，需确认外部审计/失败对账不依赖 |
| 7 | **取消每 tick 一个嵌套任务**（长循环内直接取图+本地读，必要时才嵌套任务做动作/OCR） | 共用开销 10.0 + 轮询 21.4 = **~31ms**；叠加 4/5 后非截图部分 51.4 → ~4.3ms（时钟模板成立时）/ ~15.6ms（时钟仍用 OCR 时） | dev 250 → ~205–210（全部本地化，**估算**）/ ~218（保留时钟 OCR）；GUI 收益更大（同时绕开 Owner 嵌套和 debug 开销，需 task-2 可行性和失败语义设计） | 高：重构执行器/失败即停语义/证据链/停止响应；属 task-2/owner 决策 |

> 注意：表中"对真实 dev tick 的预计"= 250.1ms − 可省项，**截图 202.4ms 保持不变**。
> 各措施收益可叠加但不可与截图后端改造混算；也不能把这里的局部节省当成整链实测结果。

### 7.4 截图这一半（离线不可省）

- 框架已在 `Encode|RawWithGzip` 里自动选最快 `RawWithGzip`（`maafw.log:1061`），**不要**改成只用 Encode
  （speed_test 308ms vs 191ms）。
- 真实 `shot_ms` P50 202.4ms 里已含 ADB shell/管道/解码，离线 SavedImages 的 screencap 只有 ~1ms。
- 想动这部分只能换截图后端（Win32/AndroidNative/EmulatorExtras 等），MuMu EmulatorExtras 正式入口目前被阻断
  （`docs/R53_PERFORMANCE.md:79`），属 task-2 范围。

---

## 8. 与 lead 假设不符 / 需要修正的点

1. **`_receipt`→`read_receipt_nodes` 的转换不是耗时项**（0.15ms/次，含 check 0.15ms）。假设里把它列为
   "每 tick 组件"之一，实测比任何优化目标小两个数量级。
2. **`player_log.observe` 不是耗时项**（未配置 0.00ms；配置 emit 回调 0.01ms，真正写 stdout 在独立 pump 线程）。
3. **`_InputEvidence` sink 开/关对整 tick 无可测影响**：成对 A/B `无 sink − 有 sink` 均值 0.0ms、p50 -0.18ms；
   开/关本体 0.10ms。事件量 15 条/tick 也几乎不要钱。
4. **"一次 tick ≈ 250ms"里，dev 直连 ~200ms 是截图，不是读取链**：离线非截图部分 51.4ms 与
   `250.1 − 202.4 = 47.7ms` 同量级。优化读取链的上限就是这 ~50ms（截图不动的话）。
5. **DebugMode 不是"只在失败时写盘"**：它在运行时让每个原生识别都保留整帧 raw image，
   GUI 强制开启时每 tick 多 ~100ms（3 个识别 × ~30ms）。dev 直连默认实测为 off。
6. **50ms 轮询的代价不是 50ms**，而是 0–50ms 的相位余数；本机任务体 ~30ms 时平均 ~19–21ms。
7. **5 路 HSV 槽与 AUTO 模板远小于 1ms**（合计 0.6ms），不是优化重点；真正的"读"大头是时钟 OCR。
8. **`frame_pixel_sha256` 在当前 axis 热路径没有消费点**（只在 `axis_runner_native.py` 生成）；
   若外部审计不依赖，它是可省的 2.4ms。

---

## 9. 未解决 / 不确定点

1. **时钟数字模板的等价性未证明**：7 帧语料、缺数字 4/6/8、字体/分辨率/渠道差异未覆盖；需要更多真实帧
   （建议至少覆盖 0–9 每个数字 ≥3 次、含 cut-in 冻结帧与不同战斗速度）再谈生产化。
2. **DebugMode +100ms 的机制未细拆**：`set_reco_image_cache_limit(16)` 与 `set_debug_mode` 的各自贡献未分离；
   `draws` 在两种模式下都是 null（可能受 `set_save_draw` 默认影响），失败取证到底需要 raw 还是 draw 需平台确认。
3. **GUI Owner 的 ~54ms 剩余开销是推导值**，离线无 Owner 上下文可复现；`ContextTasker.run_task` 是否还有额外
   polling/事件转发开销由 task-2 验证。
4. **真实 AdbController 下 debug off 时 `cached_image` / `save_frame` 是否可用未验证**（离线 CustomController 可用）；
   它决定 tick 读失败证据链能否在 debug off 下保持。
5. **失败路径未测**：本基准只跑成功 tick；native task 失败时 `_receipt` 走 SDK 全量回执（`native.py:373-379`），
   debug off 下失败原帧缺失的影响需另测。
6. **主机并发负载**：测量期间同机有其它离线基准，均值 ±5–10ms 抖动；成对 A/B 只有 3 对，结论方向可信，
   但"毫秒级精确值"应视为 ±10%。
7. **数字模板的失败语义**：OCR 有 `expected` 正则 + threshold（`axis_runner_native.py:143-144`），
   模板方案必须自定阈值并在模糊帧 fail-closed；本原型未做阈值标定。
8. **未测 `record=True` 的 save_receipt 磁盘 IO**（tick 恒为 `record=False`，`axis_runner_native.py:1039`），
   只在失败/点击节点写盘，不影响热读。

---

## 10. 关键代码引用

| 主题 | 位置 |
|---|---|
| 战斗 tick 入口 / 计时 | `src/pcr_maa/axis_runner_native.py:1035-1047` |
| 轮询可用性判定 | `src/pcr_maa/axis_runner_native.py:1049-1063` |
| tick 读取体（页面/时钟/槽/AUTO/sha） | `src/pcr_maa/axis_runner_native.py:465-498` |
| 页面标签 TemplateMatch / 时钟 OCR / AUTO 本地匹配 | `:299-301` / `:309-318` / `:336-343` |
| 5 路 HSV 槽 | `:455-463` |
| 回调分发 | `:536-619`（tick 分支 `:609-612`） |
| tick pipeline 节点 / 超时 | `:109-118` / `:169` |
| runner.run → native.run | `:708-739` |
| `native.run`（post_task + 50ms 轮询 + 回执 + sink + observe） | `src/pcr_maa/native.py:285-355`；轮询 `:325-328`；sink `:321`；observe `:346` |
| `_receipt` / `read_receipt_nodes` | `native.py:367-383`；`recognition_metadata.py:31-76` |
| `_InputEvidence` | `native.py:165-263`（open `:222-240`，close `:242-247`） |
| 同帧识别 | `src/pcr_maa/frame_recognition.py:25-28`、`:40-62`（`MaaContextRunRecognition` `:51`） |
| SavedImages 回放 | `src/pcr_maa/replay.py:5-45`（screencap `:23-27`） |
| player_log | `src/pcr_maa/player_log.py:19-44`（configure）、`:105-152`（observe） |
| debug 逐识别缓存（失败帧） | `src/pcr_maa/ocr_diagnostics.py:59-77`、`:79-107` |
| GUI 强制 DebugMode | `gui/MFAAvalonia/MFAAvalonia/Pcr/PcrOcrDiagnostics.cs:35-38`；`gui/MFAAvalonia/MFAAvalonia/Extensions/MaaFW/MaaProcessor.cs:4511-4515`、`:4547` |
| `job.wait()` 实现（无超时） | `.venv/Lib/site-packages/maa/job.py:38-48` |
| 真实耗时证据 | `docs/PCR_AXIS_RUNNER_STAGE2.md:75,136-138`；`docs/R53_PERFORMANCE.md:9,77,79` |
| 离线校准样本/帧 | `assets/resource/axis-calibrations/cn-bilibili-20261121/samples/`；`tests/test_axis_runner.py:314-344` |
| 真实截图耗时证据 | `.runtime/cli-f7cc3cb3d9474addafa630cd5e827b84/maa/maafw.log:1048-1061`；`.runtime/axis-stage2/probes/20261122-143640|143840|143000/probe.json` |

---

## 11. results.json 字段速查

- `phases[off|on].tick.<等待策略>`：端到端 tick（`wait` 统计、`pages`、`screencaps_per_tick`、`screencap`）
- `phases[].probe.<op>`：组件探针（`end_to_end` / `in_callback`）
- `phases[].in_callback.<函数>`：回调内分解；`in_callback_per_tick` 是每 tick 汇总
- `phases[].parts`：单次原语微基准（screencap/HSV/AUTO/sha/receipt/observe/sink…）
- `phases[].evidence`：两种 DebugMode 下的 `raw_image`/`draws`/回执字段/cached_image
- `phases[].events_per_tick`、`node_floor`：事件数与任务地板
- `paired`：交替 A/B（poll vs wait、sink on/off、debug on/off）
- `cheap`：原型验证（逐帧对拍、页面 20 样本分类、数字 leave-one-out、计时）
