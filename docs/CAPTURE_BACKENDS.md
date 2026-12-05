# 截图后端 A/B：EmulatorExtras / MinicapStream / RawByNetcat / RawWithGzip / Encode（2026-11-28）

> 范围：MaaFramework 的 ADB 截图方式（`MaaAdbScreencapMethod`）在同一台 MuMu 12 上的单帧取帧耗时与
> 帧可用性 A/B。直接服务于打轴器战斗 HUD 的热读链，也适用于后续其它界面的识别取帧选型。
> 相关文档：[打轴器](PCR_AXIS_RUNNER.md)、[打轴器第二期记录](PCR_AXIS_RUNNER_STAGE2.md)、
> [开发记录](DEVELOPMENT.md)、调研稿 [capture-options.md](../.agents/research/axis-perf/capture-options.md)。
> 证据文件：[tests/data/axis-capture-backends-20261128.json](../tests/data/axis-capture-backends-20261128.json)。

## 1. 结论摘要

| 后端 | 机制 | 有损 | 本机实测 p50 | 结论 |
|---|---|---:|---:|---|
| **EmulatorExtras（模拟器原生截图）** | 模拟器厂商渲染接口（MuMu 的 `external_renderer_ipc.dll`、LDPlayer 的 `ldopengl64.dll` 等），直接向模拟器渲染进程要 RGBA 帧；MaaFramework 支持 MuMu 12／LDPlayer 9／Androws 等 | 否 | **6.2–7.0 ms**（仅 MuMu 12 实测） | **首选**：无损、比现状快约 28 倍；1x/2x/4x 全部可读；本版接入并验证 MuMu 12（LDPlayer/Androws 预配置、未验证） |
| RawWithGzip | `adb exec-out screencap \| gzip -1` | 否 | 171.6–212.3 ms | **当前产品默认**：稳定、兼容性高，但 4x 不可行 |
| RawByNetcat | adb 管道裸帧（依赖设备端 `nc`） | 否 | 176.2–204.7 ms | 与 RawWithGzip 同量级且更不稳（单轮 max 695ms），不推荐 |
| MinicapStream | minicap 流式 JPEG | **是** | 11.8–15.9 ms | 快但有损 + 静屏可能返回旧帧；会改变槽位阈值/模板/OCR 的输入，不推荐 |
| Encode | `adb exec-out screencap -p` | 否 | 264.9–355.2 ms | 最慢（设备端 PNG 编码），仅作兼容兜底 |

一句话：**要提速就换 EmulatorExtras；不换后端时 RawWithGzip 是正确默认，其余后端没有落地价值。**
EmulatorExtras 换掉的是约 190 ms 的 ADB 子进程 + 设备端 screencap/gzip + ~700KB 回传，主机侧解码只占约 10–15 ms。

## 2. 口径与安全

- **只读探针**：[scripts/axis-capture-backends.py](../scripts/axis-capture-backends.py)。控制器输入方式为
  `MaaAdbInputMethodEnum.Null`，只发 `post_connection` / `post_screencap` / `post_inactive`，不会点击、滑动、
  按键，也不改变游戏状态；每个后端单独建控制器、单独请求一种截图方式，因此耗时归因明确。
- **与产品对齐**：同一台设备、`set_screenshot_target_short_side(720)`（帧即产品 tick 的 1280×720）、
  同一份打轴器校准（时钟 ROI `[1068,14,70,40]`）。`--ocr` 用离线回放把同一帧喂给生产 pipeline 的
  `AXBattleClock` / `AXBattleTick`（绑定生产 axis pipeline + `AxisCharacters` 回调），比较时钟文字与
  HUD 读数，而不是只看耗时。
- **测速口径修正**：探针第一版用 `native.wait_job`（50 ms 轮询）等待截图完成，快后端全部被压到 ~50.7 ms
  地板；现改为 1 ms 有界轮询（仍保留超时），下表才是真实值。历史文档里"dev 探针 202.4 ms 含 50 ms 量化"
  也是同一问题。
- **EmulatorExtras 需要厂商配置**：MaaFramework 只有在 `extras.mumu.enable=true` 时才会初始化
  MuMu renderer 截图；未配置时 `MaaAdbControllerCreate` 能创建但连接阶段报
  `cannot find any method to screencap`。探针通过 `--mumu-path/--mumu-lib/--mumu-index` 传入，例如：

  ```bash
  python scripts/axis-capture-backends.py \
    --adb "D:/Program Files/Netease/MuMu Player 12/shell/adb.exe" --serial 127.0.0.1:16384 \
    --frames 12 --warmup 2 --ocr \
    --mumu-path "D:/Program Files/Netease/MuMu Player 12" \
    --mumu-lib  "D:/Program Files/Netease/MuMu Player 12/shell/sdk/external_renderer_ipc.dll" \
    --mumu-index 0
  ```

- **设备**：MuMu Player 12，实例 0（`127.0.0.1:16384`），1280×720，游戏为 PCR 国服会战模拟战。
  探针输出落在 `.runtime/capture-backends/<时间戳>/`（不入库），代表性帧归档在
  [tests/data](../tests/data/axis-capture-backends-20261128.json)。

## 3. 实测数据

### 3.1 六轮实机（1x / 2x / 4x，另两轮为早期基线）

每格为 p50 / p95（ms），括号内为 MaaFramework 连接期 speed_test 实际选中的方法。

| # | 场景 | frames | Encode | RawWithGzip | RawByNetcat | MinicapStream | EmulatorExtras |
|---|---|---:|---:|---:|---:|---:|---:|
| B1 | 会战页（非战斗） | 20 | 317.3 / 407.4 | 180.5 / 215.4 | 176.2 / 329.8 | 13.6 / 17.6 | 6.2 / 7.1 |
| B2 | 暂停战斗 HUD 1:30 | 15 | 303.1 / 336.5 | 185.5 / 279.5 | 182.5 / 197.9 | 13.5 / 15.4 | 6.6 / 7.6 |
| 1 | 1x 实况 cut-in 全屏闪光 | 4 | 311.5 / 312.2 | 171.6 / 175.1 | 183.4 / 186.1 | 15.9 / 16.5 | 6.7 / 6.9 |
| 2 | 1x 实况 | 12 | 330.1 / 334.0 | 185.9 / 190.9 | 185.0 / 193.4 | 14.6 / 16.2 | 7.0 / 7.2 |
| 3 | 2x 实况 | 12 | 271.1 / 344.3 | 181.9 / 195.5 | 186.3 / 192.8 | 14.4 / 16.4 | 6.5 / 6.9 |
| 4 | 2x 实况 | 12 | 324.8 / 364.4 | 185.9 / 194.1 | 204.7 / 212.0 | 13.5 / 16.4 | 6.7 / 7.1 |
| 5 | 4x 实况 | 8 | 289.1 / 337.9 | 189.9 / 214.0 | 189.4 / 196.2 | 13.7 / 20.4 | 6.4 / 7.2 |
| 6 | 4x 实况 | 8 | 264.9 / 344.8 | 188.0 / 211.2 | 201.4 / 206.1 | 11.8 / 18.0 | 6.8 / 11.7 |

汇总（10 份 report，排除第一次未配置 extras 与两次 50ms 量化轮次）：

| 后端 | p50 范围 | 均值 | 备注 |
|---|---:|---:|---|
| Encode | 264.9–355.2 ms | ~307 ms | 设备端 PNG 编码最慢 |
| RawWithGzip | 171.6–212.3 ms | ~188 ms | 当前产品实际使用 |
| RawByNetcat | 176.2–204.7 ms | ~190 ms | 方差更大 |
| MinicapStream | 11.8–15.9 ms | ~14 ms | 有损 |
| **EmulatorExtras** | **6.2–7.0 ms** | **~6.6 ms** | 无损、跨 1x/2x/4x 稳定 |

### 3.2 帧可用性（OCR / HUD 读数）

- **暂停战斗 HUD（B2，1:30）**：五个后端都读出时钟 `1:30`（score 0.976–0.985）与
  `AXBattleTick = page:battle / remaining_seconds:90 / auto:false / ub:[0,0,0,0,0]`，完全一致。
- **1x 实况 cut-in 全屏闪光（#1）**：五后端都读出 `1:01`、`page=battle`、`remaining_seconds=61`，
  UB 槽为部分填充；全屏闪光没有破坏时钟或槽位读取。
- **2x / 4x 实况（#3–#6）**：每轮五后端读到的 `page/remaining/auto` 都与各自抓帧时刻吻合；
  如 #6 读到 `1:11 → 1:07 → 1:06 → 1:05` 的推进。EmulatorExtras 的时钟 score 在 0.974–0.990。
- **像素一致性**（同一 run 内、静态 UI ROI 菜单 `[1176,21,53,28]` 与 AUTO `[1220,556,6,6]`）：
  - `Encode` / `RawWithGzip` / `RawByNetcat` / `EmulatorExtras`：**mean=0.00、max=0，逐像素相同**（1x/4x
    两轮独立复现）；即 EmulatorExtras 返回的就是同一帧、同一像素格式、无损，不会改变识别输入；
  - `MinicapStream`：同区域 mean≈5.1–7.0、max 27–40（JPEG 噪声）；
  - 少数轮次 `Encode vs RawWithGzip` 出现约 16/32 的差异，是两帧抓在不同 cut-in 演出瞬间（演出叠色），
    不是后端差异；同一瞬间的 `RawByNetcat`/`EmulatorExtras` 与 `Encode` 仍为 0。
- **UB 槽读数**：同一瞬间 `MinicapStream` 与 `EmulatorExtras` 的槽位差 ≤0.009（如
  `[0.361,0.000,0.361,0.387,0.697]` vs `[0.361,0.000,0.370,0.395,0.706]`），小于打轴判定阈值
  （突降 0.25 / 空槽 0.08 / 最小跌幅 0.12），但更小的裕量会压缩现场判定空间，故仍不推荐有损后端。

### 3.3 2x / 4x 的采样换算

2x 一个游戏秒 = 500 ms，4x = 250 ms。按文档实机分解，tick 内截图之外固定开销约 90–110 ms：

| 后端 | 截图 p50 | 估算 tick | 2x 每游戏秒可读 | 4x 每游戏秒可读 |
|---|---:|---:|---:|---:|
| RawWithGzip（现状） | ~190 ms | ~290–320 ms | ~1.6 次（紧） | <1 次（**不可行**） |
| MinicapStream | ~14 ms | ~115 ms | ~4.4 次 | ~2.2 次（有损/旧帧风险） |
| EmulatorExtras | ~7 ms | ~100–110 ms | **~5 次** | **~2.3–2.5 次（可设计）** |

实测 4x 下 cut-in 冻结频繁（探针运行约 10 s 真实时间，读秒只走了 5 个游戏秒），冻结窗口对打轴器
"记录秒内保持可读"有利，但这只能降低所需有效采样率，不能替代 4x 行规则与失败语义的设计验证。

## 4. 各后端说明与适用判断

### 4.1 EmulatorExtras（模拟器原生截图）

- 这是**模拟器厂商提供的截图接口**，不是 MuMu 专属：MaaFramework 的
  `MaaAdbScreencapMethod.EmulatorExtras`（`1<<6`）覆盖 MuMu 12 / LDPlayer 9 / Androws，本机框架
  5.16.1 的日志里还有 `AVDExtras`；各厂商分别动态加载自己的渲染 SDK（MuMu 用
  `external_renderer_ipc.dll`，LDPlayer 用 `ldopengl64.dll`），直接向模拟器渲染进程取 RGBA 帧。
- 本项目**已验证 MuMu 12**：controller config 走
  `extras.mumu = {enable, path, index, app_package, app_cloned_index[, lib]}`，按 ADB 端口解析 MuMu 实例。
- **LDPlayer 9 与 Androws 已预先配置但未经本机验证**：界面仍只有一个 `emulator-extras` 选项，
  选择后按所选设备的 adb.exe 位置与配套文件**自动识别**模拟器：LDPlayer 走
  `extras.ld = {enable, path, lib, index, pid}`（从 adb.exe 所在目录解析 `ldconsole.exe list2` 与
  `ldopengl64.dll`，按 ADB 串号推导实例）、Androws 走 `extras.androws = {enable, app_package}`；
  识别或解析失败都会在输入前停止，不回退其它后端。AVD 的 `extras.avd` 需要 AVD 的
  `emu screenrecord webrtc`，本版未提供入口。输入方式仍为 `AdbShell`。
- 本机产物：MuMu Player 12（新布局 `MuMu Player 12/shell/sdk/external_renderer_ipc.dll`）；交付包不附带
  厂商 DLL，运行时动态加载玩家已安装模拟器组件（见 [SOURCE_BUILD_R24.md](SOURCE_BUILD_R24.md#L49)）。
- 风险：依赖厂商 SDK 与实例/显示身份。当前 `PcrMuMuDisplay.RequireProductionQualification` 仍无条件阻断
  MuMu Extras 的**正式入口**（输入/身份口径未满足）；本次探针只证明**只读截图**可用、无损、够快。
- 适用：打轴器战斗监测（4x 的前提）、任何高频取帧的界面识别；产品化需要额外的实例解析、显示绑定校验、
  证据口径与失败即停。

### 4.2 RawWithGzip（当前产品默认）

- `adb exec-out "screencap 2>/dev/null | gzip -1"`，无损、兼容性最好；单帧 ~188 ms，主要成本是
  adb 子进程起停 + 设备端 screencap + gzip + ~700KB 回传。打轴器当前 1x/2x 实机可跑，2x 余量偏小，
  4x 不可行。**结论：保持默认，不改。**

### 4.3 RawByNetcat

- 走 adb 管道裸帧，依赖设备端 `nc`；本机实测与 RawWithGzip 同量级（176–205 ms），且单轮出现 695 ms
  离群。没有收益，不推荐。

### 4.4 MinicapStream

- minicap 流式 JPEG，本机 12–16 ms，是"不换 EmulatorExtras 时唯一快的选项"。但：
  1) 有损 JPEG：静态 ROI 像素差 mean 5–7、槽位读数偏差可达 0.009，破坏打轴器的 HSV/模板/帧哈希类证据；
  2) 静屏可能返回 2 s 前的旧帧（上游已知行为），对 250 ms 级轮询是致命问题；
  3) 需要设备端 minicap 二进制（MaaAgentBinary 自带），但跨 Android 版本兼容性低。
- 不推荐用于打轴器；其它界面识别若用，也必须重新验证模板与 OCR 阈值，并接受静屏旧帧。

### 4.5 Encode

- `adb exec-out screencap -p`，设备端 PNG 编码，最慢（265–355 ms）。仅作兼容兜底；生产 `StandardCapture`
  同时请求它和 RawWithGzip 只是为了让 MaaFramework 测速挑选，实际几乎总是选 RawWithGzip。

## 5. 对打轴器与后续界面识图的落地建议

1. **打轴器（已落地）**：截图方案是 **MAA/控制器级设置**，放在打轴器页顶部的 MAA 设置卡（与
   “多显示屏映射校验”“保存设置”同卡），不是单个轴配置的一部分，也不写入轴文档/执行请求。下拉框默认
   `raw-gzip`，可在 `raw-gzip`／`emulator-extras`（自动识别 MuMu 12／LDPlayer 9／Androws，MuMu 已测试）／
   `minicap-stream`／`encode` 四个模式中选择，下方只读显示该模式的实测性能说明；改完点“保存设置”，
   Owner 在创建控制器前读取。4x 仍由现有规则拒绝，直到行规则与实机 AB 完成。使用说明见
   [打轴器](PCR_AXIS_RUNNER.md)「截图方案（MAA 设置）」。
2. **产品化 EmulatorExtras 的前置**：MuMu 12 已接入——按 adb serial 解析 MuMu 安装根/实例 index
   （本机新布局为 `MuMu Player 12/shell/MuMuManager.exe`，旧布局为 `nx_main/MuMuManager.exe`），核对包名与实例状态；
   LDPlayer 9／Androws 已按各自厂商 SDK 与实例表预配置（`ldconsole list2` + `ldopengl64.dll`；Androws 走其
   adb/display 通道），但**需要实机验证后**才能从“未测试”改为正式支持；
   输入仍用 `AdbShell`；非默认物理显示（`mapping.Physical != "0"`）时禁止非 `-d` 绑定后端；
   `capture_performance` 侧车允许 `EmulatorExtras` 作为"实际选中"；失败一律停止、不回退到其它后端。
3. **其它界面识别**：EmulatorExtras 无损，可安全复用同一帧语义；MinicapStream/RawByNetcat 不建议。
   若后续要做"识别加速"，优先复用本方案与同一套实测方法，而不是逐模块自证。
4. **代码结构（为后续配置复用准备）**：后端名单、默认值、设置下拉顺序和 MaaFramework 截图掩码集中在
   `src/pcr_maa/capture_backend.py` 与 `gui/MFAAvalonia/MFAAvalonia/Pcr/PcrCaptureBackends.cs`；
   打轴器只是第一个使用方（契约、执行器、页面、Owner、只读探针都从这里取配置）。在黎明界或其它配置里
   验证过某个后端后，可把这一层直接提升为全局设置项，而无需改各业务模块。

## 6. 局限与未覆盖

- 探针是开发工具：不进产品路径、不做包名/显示/输入资格校验，不能当实机验收；
- 单设备（MuMu 12 实例 0）+ PCR 国服，LDPlayer/Androws、其它分辨率、多显示未覆盖；
- 只测截图与单帧 HUD/OCR，不测输入后端、不测 4x 的轴行语义与同秒链；
- 各后端帧抓于不同瞬间，动态画面下槽位/读秒本来就会不同；像素一致性只在静态 UI ROI 有可比性；
- 证据帧为脱敏战斗 HUD（无玩家名/账号/设备标识），随 [tests/data/axis-capture-backends-20261128.json](../tests/data/axis-capture-backends-20261128.json)
  归档；逐轮 report 在 `.runtime/capture-backends/`（不入库）。
