# ADB 截图 200ms 的更优方案调研与 AB 协议

> 范围：打轴器战斗监测每 tick 一帧（1280x720）的**取帧成本**。不改已跟踪代码、不连接设备/模拟器/ADB、不发输入；文中所有"本机实测"均为离线解析既有日志/配置/源码。
> 标签：**[已验证]** = 本机日志/配置/源码直接可见；**[推测]** = 由已验证事实推导；**[需实机]** = 必须 AB 才能定论。
> 相关文档：任务主报告 [REPORT.md](REPORT.md)（截图占 tick 的结论）、[platform.md](platform.md)、[timing.md](timing.md)、[readchain/README.md](readchain/README.md)。

## 0. 给用户的直接回答（TL;DR）

1. **200ms 不是 ADB 协议本身的开销，而是"每条命令起一个 `adb.exe` 子进程 + 设备端 `screencap` + 设备端 `gzip -1` + 回传 ~700KB"的总和。** 本机 3 份 GUI Owner 日志逐帧解析：单帧从 127ms 到 2000+ms，均值 184–208ms、p50 165–205ms、p95 196–256ms，gzip 流均值 **712KB**（[已验证]，见 §1）。
2. **MuMu 12 自带 renderer IPC 截图（Maa 的 `EmulatorExtras`）是目前唯一有量级优势的候选**：框架官方分级 "Very Fast / 无损"，机制是动态加载 `external_renderer_ipc.dll` 直接向渲染进程要 RGBA 帧，完全绕过 adb 子进程/设备 screencap/gzip/传输。**预期单帧 10–40ms [推测]，需 AB**；本机从未跑过（§2.1、§3）。
3. 生产入口被**资格门**主动阻断（`PcrMuMuDisplay.cs:222-225`），且现有性能 sidecar 的记录格式**不接受** `EmulatorExtras`（§2.1、§4.3）。所以第一步不是改生产，而是**只读 AB**（§4）。
4. 其余后端：`RawByNetcat` 收益小且依赖设备端 `nc`（预期 120–180ms [推测]）；`MinicapStream` 很快但是 JPEG 有损（会破坏 HSV 槽/模板/OCR 与帧哈希证据）；Win32 FramePool 抓窗口在输入/窗口身份/16:9 上不可行。**均不推荐先动**（§2、§3）。
5. 非后端手段基本没有空间：**源分辨率已经是 1280x720**（MuMu 配置 + gzip 字节比双重证据，§3.1），所以"降分辨率"收益为 0；常驻 adb shell 只能省 ~20–50ms 且需自定义 controller；ROI 截图/帧复用/降采样与打轴判定语义冲突（§3）。

**如果只改一项先改什么**：先做 **EmulatorExtras 只读 AB（零生产改动）**——它是唯一可能把单帧 200ms 降到几十 ms 的项，AB 通过后再请 owner 决策"只读监测读链"的资格门/证据替代（生产改动点收敛为：截图方法常量 + extras 配置 + 证据口径，输入仍保留 AdbShell）。若不接受资格门变更，则**没有值得单独落地的截图提速项**（其余各项 <60ms 或与证据纪律冲突）。

---

## 1. 证据基线：200ms 到底花在哪

### 1.1 逐帧实测（GUI Owner 生产路径，RawWithGzip，1280x720）

解析方法：在 `maafw.log` 中把 `ChildPipeIOStream::ChildPipeIOStream` 里的 `exec-out "screencap 2>/dev/null | gzip -1"` 行与其后同一 `[Px][Tx]` 的 `UnitBase.cpp][L60][startup_and_read_pipe] [output.size()=…] [duration=…ms]` 配对——该 duration 就是 **adb 子进程从创建到读完 gzip 流**的耗时，即"设备 screencap + 设备 gzip -1 + 回传 + 子进程退出"。

| 日志（主 checkout 构建产物，非跟踪） | 帧数 | mean | p50 | p95 | max | gzip 流字节（mean/p95/max） |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `gui/MFAAvalonia/bin/x64/Release/debug/maafw.bak.2026.11.23-20.32.22.334.log` | 416 | **207.3** | 205 | 256 | 369 | — |
| `…/maafw.bak.2026.11.23-20.11.47.199.log` | 449 | 184.2 | 182 | 212 | 249 | — |
| `…/maafw.bak.2026.11.23-00.03.58.136.log` | 475 | 183.8 | 165 | 196 | 2870 | — |
| 三份合并 | 1340 | **191.2** | 181 | 236 | 2870 | 712KB / 1.11MB / 1.23MB（min 24KB：菜单类画面） |

- 20:32 那份的 416 帧即 lead 引用的"412 次 mean 207.8 / p50 205 / p95 256 / max 369"同一窗口（[已验证]，本表为独立重算）。样例行：`maafw.bak.2026.11.23-20.11.47.199.log:1226-1227`（exec → `output.size()=685908, duration=182ms`）、`:4056`（510872 / 161ms）。
- **同一"空输出" adb shell 命令**：`output.size()=0] [duration=70~76ms]`（如 `maafw.bak.2026.11.23-20.32.22.334.log:623,1517`；`get-state`/`get-serialno` 55–61ms）。→ **只要起一个 adb 子进程并完成一次设备往返，就有 ~55–76ms 地板**；截图 184–208ms 中约 110–150ms 才是设备 screencap+gzip+712KB 传输 [已验证/推断]。
- 连接期 speed_test：`Encode 258–700ms` vs `RawWithGzip 182–191ms`（20:11 log:95501-95510 为 258/182；`.runtime/cli-f7cc…/maa/maafw.log:1048-1063` 为 308/191），框架自动选 RawWithGzip（`ScreencapAgent.cpp:208-252`，[已验证]）。

### 1.2 主机侧解码/后处理（离线微基准，真实帧 `.runtime/axis-stage2/now-2306.png` 1280x720）

| 环节 | P50 | 说明 |
| --- | ---: | --- |
| gzip 解压 774KB→3.686MB | **9.3ms** | C zlib，单线程；`ScreencapHelper.cpp:121-129` |
| `cv2.resize` 同尺寸 (=ControllerAgent 每帧都调用) | 1.9ms | `ControllerAgent.cpp:1238` 无条件 resize |
| RGBA2BGR / flip | 0.6 / 1.4ms | EmulatorExtras 自己做 cvtColor+flip（`MuMuPlayerExtras.cpp:93-99`） |
| `sha256(frame.tobytes())` 2.76MB | 2.0ms | 回调内证据哈希成本 |
| PNG 解码（对照 Encode 路径） | 12.4ms | `screencap -p` 更慢的旁证 |

→ **主机侧只占 ~10–15ms，200ms 的主体在 adb 子进程与设备端**。换后端能一次性拿掉这两块；不换后端最多只能省 adb 子进程那 55–76ms 的一部分。

### 1.3 测量陷阱（AB 必须规避）

- `native.wait_job()` 用 `time.sleep(0.05)` 轮询（HEAD `src/pcr_maa/native.py:42-48`；HEAD 的 `run()` 内部轮询同样 50ms，`:328`），所以单次截图/任务完成的检测粒度是 50ms。dev 探针 `shot_ms P50 202.4 / p95 203.1 / max 203.5`（`.runtime/axis-stage2/probes/20261122-143640/probe.json`）之所以**方差极小**，就是被 50ms 量化到"第 4 次轮询 ~200ms"；真实值更接近日志里的 184–190ms [已验证/推断]。AB 必须用 `job.wait()`（原生阻塞，`maa/job.py:38-48`）或 ≤2ms 轮询，并分别记录两种等待口径。注：本 worktree 当前已有**未提交改动**把 `run()` 改成 5ms 轮询并新增 `JOB_POLL_SECONDS`（`native.py:20-23,332`），`wait_job` 仍是 50ms；AB 与测量须以提测基线为准。
- `ScreencapAgent::speed_test` 每种方法只采 1 次（RawByNetcat/MinicapStream 还先丢一次，`ScreencapAgent.cpp:224-244`），速度样本噪声大，不能当 AB 结论。

---

## 2. 截图后端逐项评估

### 2.1 EmulatorExtras（MuMu 12 renderer IPC）——唯一量级候选

**机制 [已验证，源码]**
- 配置 `extras.mumu.{enable,path,lib,index,app_package,app_cloned_index}`；`lib` 缺省时框架依次找 `<path>/nx_main/sdk/external_renderer_ipc.dll`、`<path>/shell/sdk/external_renderer_ipc.dll`（`source/MaaAdbControlUnit/EmulatorExtras/MuMuPlayerExtras.cpp:17-55`）。
- 动态加载 DLL 后 `nemu_connect(path,index)` → `nemu_get_display_id(handle, app_package, cloned_index)` → `nemu_capture_display(handle, display_id, buf_size, &w,&h, buf)`；拿 RGBA 后 `cvtColor(RGBA2BGR)` + `flip(0)`（`MuMuPlayerExtras.cpp:396-458,460-511,71-100`）。
- **没有任何 adb 子进程、没有设备 screencap、没有 gzip、没有 700KB 级传输**。
- 框架分类 "Very Fast / Lossless（仅 MuMu12/LD9/Androws）"（本地 5.16.1 源码 `include/MaaFramework/MaaDef.h:288-323`；`docs/zh_cn/2.4-控制方式说明.md:29-47`；官方 https://github.com/MaaXYZ/MaaFramework/blob/main/docs/zh_cn/2.4-控制方式说明.md ）。
- 本机 MuMu 版本 **4.1.33.3741 / series 12.0 / engine nemux**（`D:\Program Files\Netease\MuMu Player 12\configs\install_config.json:4,8,10`），所需 DLL 存在：`D:\Program Files\Netease\MuMu Player 12\shell\sdk\external_renderer_ipc.dll`（234488B，2026-08-29）[已验证]。
- 框架自己的设备发现器对 MuMu 就**直接推荐** `screencap_methods=64`（EmulatorExtras），实测日志里可见：`gui/MFAAvalonia/bin/x64/Release/debug/maafw.bak.2026.11.22-17.05.48.654.log:12113`、`:12150`（`"screencap_methods":64`）；`AdbDeviceWin32Finder.cpp:248-268` 即该逻辑 [已验证]。同时可见 MuMuManager 版本解析失败 → `extras_input=false`（`:12062,12113`），所以发现器只推荐 Extras **截图**、输入仍非 Extras。

**预期耗时**：**[推测] 10–40ms**（机制上只剩一次跨进程 memcpy 3.7MB + cvtColor 0.6ms + flip 1.4ms + 框架 resize 1.9ms；`nemu_capture_display` 的实际 IPC 成本本机无数据）。**[需实机]** AB 定论。若成立，tick 的截图项 200ms → 十几~几十 ms，是 4x 设计的唯一现实杠杆（与 REPORT.md §P2-1 一致）。

**资格门阻断点 [已验证]**
- 生产固定 `Encode|RawWithGzip`（`gui/MFAAvalonia/MFAAvalonia/Pcr/PcrMuMuDisplay.cs:16`），`CreateController()` 第一行就 `RequireProductionQualification();`（`:248-254`），后者恒抛异常（`:222-225`），理由是"SDK 显示分辨率成功、新包名/显示身份与输入目标无法由当前 binding 证实；裸分辨率不足以证明"。
- GUI 设备发现层**显式剥离**框架推荐值：`PcrAdbDiscovery.Describe()` 对受支持目标强制 `StandardCapture`+`AdbShell`（`gui/MFAAvalonia/MFAAvalonia/Pcr/PcrAdbDiscovery.cs:55-59`）。
- 文档记录同一边界：`docs/R53_PERFORMANCE.md:79`"MuMu EmulatorExtras 正式入口仍阻断"；发布包不内含该 DLL（`docs/SOURCE_BUILD_R24.md:49`）。

**现成只读/AB 路径 [已验证]**
- `PcrMuMuReadOnlyDiagnostic`：自带 `EmulatorExtras + AdbInputMethods.None + ScreenshotUseRawSize(true)`，单次 `LinkStart`→`Screencap`→`GetCachedImage`（`gui/MFAAvalonia/MFAAvalonia/Pcr/PcrMuMuReadOnlyDiagnostic.cs:67-94`；`input None` 见 `:73,76`；单次语义 `:69`）。
- 构造入口 `PcrAlphaOwner.PrepareMuMuReadOnlyDiagnostic`（`PcrAlphaOwner.cs:67-71`，internal、无 UI 路由）；另有 `PrepareReadOnlyAsync`（`PcrAlphaOwner.cs:526-591`）会跑同样的只读诊断并把 `raw_width/raw_height/frame_sha256` 写进 GUI 日志（`:550-557`），但它**只在测试 seam `OfflineMuMuFactory != null` 时执行**（`:288,292`），且只拍 1 帧、不计时 → 可复用其构造/资格逻辑，不能直接当 AB。
- offline/preparation 工厂：`CreatePreparationController`（输入 `AdbInputMethods.None`）、`CreateOfflineController`（`PcrMuMuDisplay.cs:248-288`），extras 配置由 `Options()` 组装（`:229-246`）。
- **无需改 GUI 的等效 AB**：直接写 dev-only Python 探针（venv maa 5.16.1 `AdbController(..., MaaAdbScreencapMethodEnum.EmulatorExtras, input_methods=0, config={"extras":{"mumu":{…}}})`），与 `PcrMuMuReadOnlyDiagnostic` 语义等价（无 Tasker/无 Agent/`input_methods=0`），完全在 `.agents/` 内，不触碰生产门。

**风险 [已验证/推测]**
- 厂商私有 DLL：依赖用户本机 MuMu 安装路径/版本/实例 index/clone/包名/display id；版本升级或换模拟器即失效；不进发布包（`SOURCE_BUILD_R24.md:49`）。
- 显示身份：`nemu_get_display_id(package, cloned_index)` 决定抓到哪个 display；若游戏不在前台/多开实例/包名配置错，可能抓到桌面或错误 display（这正是 `RequireProductionQualification` 列出的理由）。
- 维护/政策：一旦把它作为生产截图，**失败帧证据、分辨率校验、输入目标**都需要新口径；当前"每个失败都保留原图 + 显示绑定校验"的纪律依赖 ADB 路径。
- 其它：同一 MuMu 可能有输入/截图复用同一 handle（`s_mumu_handle_refs_`，`MuMuPlayerExtras.cpp:484,522-527`），多控制器并存需验证。

### 2.2 RawByNetcat（省 gzip + 走 socket，不是省 adb 子进程）

**机制 [已验证，源码]**：设备端 `screencap | nc -w 3 {NETCAT_ADDRESS} {NETCAT_PORT}`，主机侧起 `ServerSockIOFactory(local,0)` 接受连接并读原始 RGBA（`source/MaaAdbControlUnit/Screencap/RawByNetcat.cpp:11-22,41-87`）；地址来自 `cat /proc/net/arp | grep :`（`:16-18,89-111`）。
**能省的**：设备端 `gzip -1`、主机端 gunzip（本机 9.3ms）、adb 管道回传；**不能省的**：仍要起 `adb.exe` 拉设备端命令（~55–76ms 地板）。
**新增成本**：回传 3.686MB 原始 RGBA（≈712KB gzip 流的 5.2 倍）；`nc` 连接超时 1s（`RawByNetcat.cpp:76-79`）；首帧慢（框架 speed_test 特意丢第一次，`ScreencapAgent.cpp:224-232`）。
**预期 [推测]**：**120–180ms**（较现状 −10~−60ms），取决于 MuMu NAT（10.0.2.x，guest 侧 ARP 的地址能否回连主机 loopback）与设备端 `nc -w` 支持；框架分级 "Fast / 兼容性低"（`MaaDef.h:305`）。**[需实机]** 且需先确认 `nc` 存在。
**风险**：MuMu 的 Android 12 是否带 `nc`、`/proc/net/arp` 是否有可用条目、1s 超时在慢帧上直接失败、RawByNetcat 失败会落到 `speed_test` 的其它方法（若同组还开了 RawWithGzip）。**结论：收益小、失败模式多，不值得先动。**

### 2.3 MinicapStream（持久流 + JPEG，快但有损）

**机制 [已验证，源码]**：push 设备端 minicap 二进制 + `minicap.so`，`adb forward tcp:1313 localabstract:minicap`，常驻拉流线程逐帧收 JPEG 并解码缓存；`screencap()` 只是等下一帧并 `clone()`（`MinicapStream.cpp:52-63,77-102,119-188`；`MinicapBase.cpp:12-33,37-85`）。MaaAgentBinary 自带 `minicap/x86/bin/minicap` 与 `lib/android-31/minicap.so`（本机 `.venv/Lib/site-packages/MaaAgentBinary/minicap/…`）[已验证]；默认 arch 表 `["x86","armeabi-v7a","armeabi"]`、SDK 表到 31（`MinicapBase.cpp:14-33`）。
**预期 [推测]**：稳态 **20–60ms/帧**（≈1–2 个渲染帧间隔 + JPEG 解码），依赖模拟器帧率（本机 MuMu `fps_limit_real=60`，`vms/MuMuPlayer-12.0-0/configs/shell_config.json`）。
**为什么不能用于生产判定**：
- **有损 JPEG**：框架文档明确"会显著降低模板匹配效果"（`MaaDef.h:295-298`；`docs/zh_cn/2.4-控制方式说明.md:35-37`）。打轴读 5 路 UB 槽的 HSV 填充比例、AUTO/页面模板匹配、时钟 OCR 都建在**无损帧校准**（`assets/resource/axis-calibrations/…/samples/battle*.png` 为 1280x720 无损）之上；JPEG 的色度下采样/块效应会让槽边界和阈值抖动，**必须重新校准并用 AB 证明判定零差异**。
- **帧哈希证据**：回调里 `sha256(image.tobytes())` 会因 JPEG 噪声每帧都变，若被用作回执/失败证据会破坏"同一帧"语义。
- **不可"只用于监测"而共享一帧**：一个 Maa controller 只能选一个 screencap 方法（speed_test 二选一，`ScreencapAgent.cpp:208-252`），要"监测走 Minicap、证据走无损"就得**两个 controller/自定义 controller**，等于自建混合链路；失败帧、显示一致性和资源开销都要重做。
**结论：仅当将来专门为"监测"重做读链路、且 AB 证明判定等价时才考虑；不作为当前候选。**

### 2.4 Win32 FramePool / DXGI 抓 MuMu 窗口

**机制 [已验证，枚举/文档]**：`MaaWin32ScreencapMethod_Background = FramePool | PrintWindow`，FramePool "Very Fast、支持后台、需 Win10 1903+"；`DXGI_DesktopDup_Window` "Very Fast、前台"（本地 5.16.1 `include/MaaFramework/MaaDef.h:382-423`；`docs/zh_cn/2.4-控制方式说明.md:220-248`；Python 侧 `maa/controller.py:940-975,1395-1435`）。
**主要问题**：
- **尺寸/坐标**：Win32 抓的是窗口客户区，本机 MuMu 窗口 1111x660（16:9=1.68，非 1.778），`require_frame_size` 会拒绝（`src/pcr_maa/native.py:72-76`、`PcrMuMuDisplay.cs:20-24`）；要 16:9 得强制窗口全屏/无边框，用户体验与输入映射都变。
- **输入链路完全不同**：Win32 controller 的输入是消息注入（`MaaWin32InputMethodEnum`，`MaaDef.h:424-500`），没有 ADB Shell 输入；而生产的安全证据（activity/focus/viewport 校验）全走 ADB（`PcrMuMuDisplay.cs:56-170`）。换 controller 等于放弃这些证据；用混合 controller（Win32 抓帧 + ADB 输入）需自写 `MaaCustomController`，仓库现有 CustomController 只是测试 seam（`PcrAlphaOwner.cs:46-57`）。
- **窗口身份/后台**：多开实例、DPI 缩放、窗口最小化/遮挡、MuMu 可能用独立 swapchain/Vulkan 叠层导致 WGC 黑帧——全部 [需实机]，且没有社区/本机证据。
**结论**：不适合作为业务截图；即便"只做监测"也要新链路 + 黑帧/尺寸风险，**不推荐**。

### 2.5 排除项

- `EncodeToFileAndPull` / `Encode`：本机 speed_test Encode 258–700ms，明显慢于 RawWithGzip（`MaaDef.h:301-303`；§1.1）。排除。
- 直接把 `RawWithGzip` 换成 `Raw`（无 gzip）：Maa 5.16.1 无该枚举；`Encode` 是 PNG。只能走自定义 controller。

---

## 3. 非后端手段（降单帧成本）

### 3.1 源分辨率从 1080p 降到 1280x720 —— **已经是 720p，收益 0 [已验证]**
- MuMu 实例配置：`"resolution": {"current": "1280.000000:720.000000:240.000000", "mode.choose":"resolution.mode.tablet", "custom":"1280…"}`（`D:\Program Files\Netease\MuMu Player 12\vms\MuMuPlayer-12.0-0\configs\customer_config.json:178-189`）；`shell_config.json` 的 `renderer.resolution` 同为 1280x720。
- 字节比独立佐证：720p RGBA=3.686MB，本机实测 gzip -1 后 774KB（比例 4.76，与观测均值 712KB/流一致）；若是 1080p（8.294MB）同画面 gzip -1 为 1.04MB 且真实游戏帧会更大，与观测 p95 1.11MB/max 1.23MB 不符。
- 仓库侧：`set_screenshot_target_short_side(720)`（`src/pcr_maa/native.py:96-104`）在源 720p 时是**同尺寸 resize**（仍耗 1.9ms，`ControllerAgent.cpp:1238`），不是提速点；校准帧/`read_image` 也接受 1920x1080 或 1280x720（`native.py:89-93`）。
- **反向提醒**：若有人为画质把源改成 1080p，截图成本大致按像素 ×2.25（[推测] 184ms → 350–450ms），必须保持 720p。AB 里用 `controller.resolution` 再确认一次实际 raw 尺寸。

### 3.2 常驻 adb shell / 更短命令链 —— 有 ~20–50ms 空间，但需自定义 controller
- 现有 `command` 覆盖机制只能替换 argv（`PcrMuMuDisplay.cs:172-194,200-207`；框架 `parse_command`），**不能把一次性子进程改成持久连接**；`Monitor` 的 `shell cat` 持久进程只用于设备监测，不用于截图。
- 当前 `exec-out "screencap 2>/dev/null | gzip -1"` 已是最短无损链：去掉 `2>/dev/null` 会让 Android 14+ 的多显示屏 stderr 污染二进制流（注释 `PcrMuMuDisplay.cs:183-186`）；`gzip -1` 已是最快档；`screencap -p`（PNG）是本机最慢方法。
- 唯一可行方式是 `MaaCustomController`（Agent 回调里自己 `adb shell` 持久会话，逐帧发 `screencap | gzip -1` 并读到分隔符）→ 省掉每次 `adb.exe` 冷启动/设备 shell fork 的一部分，**预期 150–165ms（−20~−35ms）[推测]**；代价是新链路、超时/帧拼包/死锁风险、证据口径变化。**性价比低于 EmulatorExtras，不建议作为第一项。**

### 3.3 ROI 截图 / 裁剪 —— Maa ADB 截图不支持，改链路风险高
- `screencap` 无 crop；`command` 覆盖只能换整条命令。若用 `screencap | dd skip/count` 只截垂直带，输出帧尺寸改变 → `Maa` 的 16:9 校验、识别坐标、输入映射全部失配（`native.py:72-76`；`PcrMuMuDisplay.cs:20-24`），且页面标签/时钟/槽位分布在不同区域，单条 ROI 不一定覆盖。
- 结论：**在现有 Maa 管线内不可行**；只有自定义 controller + 重新定义坐标/校准才可能，风险与工作量都高于换后端。**不推荐。**

### 3.4 每 tick 复用帧 / 降采样 —— 与打轴判定语义冲突
- 发动判定=同一号位相邻两次读数"高→低"且降幅 ≥0.25、两次读数秒区间包住记录秒、再第三次确认（`src/pcr_maa/axis_runner_native.py:455,1035-1070,1211` 附近；[REPORT.md](REPORT.md)）。复用旧帧会伪造"两次新鲜读数"的时间顺序，破坏 fail-closed；降采样会改变 HSV 槽填充比例与模板/OCR 阈值（校准来自 1280x720 无损帧）。**不可行。**

---

## 4. 候选排序与 AB 协议

### 4.1 排序表（预期截图耗时 / 改动量 / 风险 / 是否需改 GUI 或生产配置）

| 排名 | 候选 | 预期单帧 | 相对 200ms | 改动量 | 风险（资格门/证据/兼容/维护） | 需改 GUI/生产配置 | 证据 |
| ---: | --- | --- | --- | --- | --- | --- | --- |
| 1 | **EmulatorExtras**（截图 Extras + 输入仍 AdbShell） | **10–40ms** | **−160~−190ms** | 中：方法常量 + extras 配置 + 资格门/证据口径 | 高：厂商 DLL、显示/包名身份、失败证据、维护政策 | 是 | 无实测，**[需实机]** |
| 2 | RawByNetcat | 120–180ms | −20~−80ms | 小：方法位 + 命令覆盖 | 中：设备 `nc`/ARP/NAT、1s 超时、兼容性低 | 是（常量） | 无实测，**[需实机]** |
| 3 | MinicapStream（仅监测） | 20–60ms | −140~−180ms | 大：自定义/双 controller + 重新校准 | 很高：JPEG 有损破坏槽/模板/OCR/帧哈希；minicap 兼容性 | 是 | 无实测，**[需实机]** |
| 4 | Win32 FramePool/DXGI | 5–20ms | 大 | 很大：换 Controller/混合控制单元 | 极高：窗口身份、16:9、输入不可用、后台黑帧 | 是 | 无实测，**[需实机]** |
| 5 | 常驻 adb shell 自定义 screencap | 150–165ms | −20~−35ms | 中：自定义 controller | 中：超时/拼包/证据 | 是 | [推测] |
| 6 | 源分辨率降 720p | 无变化（已 720p） | 0 | 小 | 低 | 否 | **[已验证]** |
| — | ROI 裁剪 / 帧复用 / 降采样 | 不适用 | — | — | 与判定语义/校准冲突 | — | [已验证] 不可行 |

### 4.2 AB 目标与原则（不改生产资格门、不发输入）

- **目标**：同机、同 MuMu 实例、同显示、同静态画面下，量化 `标准(Encode|RawWithGzip)` vs `EmulatorExtras`（可选 `RawByNetcat`/`MinicapStream`）的单帧耗时分布，并证明 EmulatorExtras 抓到的帧与生产帧**像素一致**（同显示/同包名身份）。
- **红线**：`input_methods=0`（无任何输入）、不加载业务 Resource/Tasker/Agent、不进入战斗、不点任何按钮、单次会话失败即停（不重连、不重试、不切换）。
- **不改生产**：只写 `.agents/` 下 dev-only 探针；不碰 `PcrMuMuDisplay.StandardCapture`、不碰 `RequireProductionQualification`、不碰 `PcrCapturePerformance`/`capture_performance.py`。

### 4.3 能否复用现有诊断/证据管线？

| 现有件 | 能复用 | 限制 [已验证] |
| --- | --- | --- |
| `PcrMuMuReadOnlyDiagnostic.Capture()` | 构造语义/选项/单次纪律 | 单次单帧、无计时、internal 无 UI 路由（`PcrMuMuReadOnlyDiagnostic.cs:11-13,67-94`；`PcrAlphaOwner.cs:67-71`） |
| `PcrAlphaOwner.PrepareReadOnlyAsync` | 只读诊断流程与结果字段（raw_width/height/frame_sha256） | 仅在测试 seam `OfflineMuMuFactory != null` 时执行（`PcrAlphaOwner.cs:288,292`）；1 帧、无耗时 |
| `PcrCapturePerformance.cs`（GUI sidecar） | 日志指纹/选项哈希思路 | 写死 `screencap_methods=6`、`input_methods=1`（`:83,117`）→ **无法记录 input=0 或 methods=64** |
| `capture_performance.py` | `scope="read_only_ab"` 字段已存在（`:69`） | `selected_backend` 白名单只有 (6,1)/(2,0)/(4,0)（`:27`），`_SELECTED` 只认 Encode/RawWithGzip（`:10`）→ Extras 会被判 unknown |
| `ScreencapAgent::speed_test` 日志 | 选型与单次耗时 | 只采 1 次且日志里 Extras 名为 `MuMuPlayerExtras`（`ScreencapAgent.h:14-27, cpp:251`），不是 "EmulatorExtras" |

→ **结论**：AB 证据用"原始 `maafw.log` 片段 + 自算统计 + 帧 SHA/PNG"独立留档；若 owner 要求走正式 sidecar，需后续单独扩展（本次不做）。

### 4.4 AB 步骤（建议 N=25，预热 5）

准备（只读）：
1. 固定 MuMu 实例与窗口：index=0、clone=0、包名 `com.bilibili.priconne`、游戏停在**稳定静态画面**（主界面/暂停页，不进战斗）；AB 期间用户不操作窗口、不切前台。
2. 记录环境：`install_config.json` 版本、`external_renderer_ipc.dll` 存在性、`controller.resolution`（首帧后）、`screencap_methods`、`input_methods`、agent_path、显示器映射（物理显示 id 与逻辑 display id，来自 `PcrMuMuDisplay.ParseMapping` 同格式的只读 shell 输出；若不方便，至少记录 serial）。
3. 记录设备能力（可选，仅只读 shell）：`which nc`、`cat /proc/net/arp`、`getprop ro.build.version.sdk`、`wm size`。

分组：**主测量**按 A→B 顺序各跑一个独立进程（每组预热 5 + 测量 N=25）；若需排除温漂/负载漂移，可另做一轮 A/B 交替（每 5 帧切换）作为对照——交替轮需要两个 controller 并存，若 EmulatorExtras handle 或 adb 连接冲突则放弃交替轮，只保留顺序轮（顺序轮的结果即为主结论）。
- **A 组（对照，镜像生产）**：`AdbController(adb, serial, Encode|RawWithGzip=6, AdbInputMethods.AdbShell=1, config=PcrMuMuDisplay.StandardOptions 等价 JSON)`；`set_screenshot_target_short_side(720)`。
- **B 组（实验）**：`AdbController(adb, serial, EmulatorExtras=64, input_methods=0, config={"extras":{"mumu":{"enable":true,"path":"D:\\Program Files\\Netease\\MuMu Player 12","lib":"D:\\…\\shell\\sdk\\external_renderer_ipc.dll","index":0,"app_package":"com.bilibili.priconne","app_cloned_index":0}}})`；**注意 raw-size 开关与缩放开关独立**（`ControllerAgent.cpp:1389-1402`，raw 优先见 `:1249-1253`）：先 `set_screenshot_use_raw_size(True)` 拍 1 帧记录 raw 尺寸/SHA，再必须 `set_screenshot_use_raw_size(False)` + `set_screenshot_target_short_side(720)` 才与 A 组同缩放口径（否则会一直返回 raw 帧）。
- **C 组（条件，RawByNetcat）**：仅当 `nc` 可用；`screencap_methods=RawByNetcat=8`，`command.ScreencapRawByNetcat` 用默认（即 `screencap | nc -w 3 {NETCAT_ADDRESS} {NETCAT_PORT}`），`input_methods=0`。
- **D 组（条件，MinicapStream）**：仅当 x86/Android-31 minicap 能起流；`screencap_methods=32`，`input_methods=0`；额外记录与 A 的 HSV 槽数值差 / 模板分数差 / 时钟 OCR 一致性。

每帧记录字段（建议 JSONL，每组 1 文件 + 汇总）：

| 字段 | 含义 / 口径 |
| --- | --- |
| `group` | A/B/C/D |
| `i` | 样本序号（预热样本标记 `warmup=true`，不计入统计） |
| `resolution` | `controller.resolution`（raw，仅首帧后有效；`maa/controller.py:439-462`） |
| `post_to_done_wait_ms` | `perf_counter`：`post_screencap()` → `job.wait()` 返回（原生阻塞，避免 50ms 量化；`maa/job.py:38-48`） |
| `post_to_done_poll_ms` | 同上，但用 ≤2ms 轮询 `job.done`（与生产 `native.wait_job` 口径对照，量化其 50ms 代价） |
| `cached_image_ms` | `controller.cached_image` 取 numpy（含缩放/resize；`maa/controller.py:325-347`） |
| `frame_shape/dtype` | 应为 720x1280x3 uint8（BGR） |
| `frame_sha256` | `sha256(image.tobytes())`；用于 A/B 同静态帧逐字节对齐 |
| 可选 `raw_png` | A/B 各存 3 帧 PNG（无损）用于离线 `cv2.absdiff` / 人工比对 |
| `native_log` | 该帧对应的 `maafw.log` 行（`startup_and_read_pipe … duration/size`、`speed_test … duration`、`The fastest method is …`）及其文件 SHA |

判据：
1. **分辨率一致**：A、B 的 `resolution` 均应为 1280x720（若不是，先修方向/配置再测）。
2. **像素一致**：同一静态画面上 A/B 帧 `frame_sha256` 相等（EmulatorExtras 在返回前做 `RGBA2BGR+flip`，与 ADB 解码链应等价，`MuMuPlayerExtras.cpp:93-99` vs `ScreencapHelper.cpp:88-119`）；若不等，退而记录 `max|cv2.absdiff|` 与差异区域，判断是方向/通道还是不同显示。
3. **性能**：B 组 `post_to_done_wait_ms` 的 p50/p95 显著低于 A 组（预期 A 复现 mean 184–208ms；B 若落在 10–40ms，则"换后端"成立；若 B 只有 100ms+，收益不足以支撑资格门变更）。
4. **无输入/无副作用**：全程无 click/swipe/key 调用；A/B 前后游戏画面允许因动画变化，但不得出现 UI 操作结果。
5. **失败处理**：任一组构造/连接/截图失败，记录 `reason` 后**立即结束，不重试、不换方法、不重连**（与生产"失败即停"一致）。

产出：
- `.agents/research/axis-perf/capture-ab/` 下：`probe_capture_ab.py`（dev-only，可后置交付）、每组 JSONL、汇总表（p50/p95/max）、A/B 帧 PNG、`maafw.log` 片段+sha、结论一页。
- 汇报模板：`方法 | N | mean/p50/p95/max | raw 分辨率 | 帧 SHA 是否一致 | speed_test 选型行 | 失败原因`。

### 4.5 需要用户/owner 提供或确认的信息

1. **MuMu 版本与安装根**：本机已核实 **MuMu Player 12，product 4.1.33.3741，engine nemux**（`configs/install_config.json:4,8`）、根目录 `D:\Program Files\Netease\MuMu Player 12`；请确认 AB 期间不升级/不换安装路径。
2. **实例 index / clone 索引**：实例 0（`vms/MuMuPlayer-12.0-0/configs/shell_config.json` 的 `vm_name=MuMuPlayer-12.0-0`；框架发现日志 `index=0`）；**clone 索引需 owner 确认**（Pcr 绑定里的 `mumu.app_cloned_index`，通常 0）。
3. **`external_renderer_ipc.dll` 路径**：本机存在 `D:\Program Files\Netease\MuMu Player 12\shell\sdk\external_renderer_ipc.dll`（234488B）；若 owner 的配置里显式写了 `mumu.lib`，以配置为准。
4. **当前模拟器分辨率**：配置显示 **1280x720@240**（`vms/MuMuPlayer-12.0-0/configs/customer_config.json:178-189`）；请允许用 `controller.resolution`/`wm size` 只读确认，并确认 AB 期间不改分辨率。
5. **是否允许只读诊断**：是否允许一次/多次"连接本机 ADB + 只读截图、不发输入、不加载业务资源、不操作游戏"的 dev 探针运行（含失败的只读 shell 读命令 `which nc`/`cat /proc/net/arp`/`getprop`/`wm size`）；以及允许的时间窗。
6. 游戏当前状态（静态画面/包名 `com.bilibili.priconne`/是否前台）与 MuMu 窗口是否可保持前台不被最小化。
7. 若还要测 `RawByNetcat`：是否接受额外只读命令与可能 1s 超时；若测 `MinicapStream`：是否接受 push minicap 二进制/`adb forward` 与 JPEG 有损帧（仅离线比对，不用于判定）。

---

## 5. 未确证项 / 历史尝试记录

- **历史尝试：无。** ① 本机全部 GUI `maafw*.log`（8 个文件）中 ScreencapAgent 只出现过两种方法集合：`["Encode","RawWithGzip"]`（21 个会话）与 `["Encode"]`（1 个会话，2026-11-10），**从未出现 EmulatorExtras / RawByNetcat / Minicap** [已验证]；② `.runtime` 的 8130 个 `maafw*.log` 中抽样到的 `speed_test` 记录均为 Encode/RawWithGzip（合成 fixture + dev `cli-*` 的 mask=6 运行；含 `.venv`/`axis-runner/maa-src` 的源码镜像，未发现其它方法的运行痕迹）；③ `PrepareMuMuReadOnlyDiagnostic` 无任何调用方（只有定义 + internal 入口），`PrepareReadOnlyAsync` 只在测试 seam 下执行 → **无 EmulatorExtras 运行记录**；④ `RawByNetcat`/`Minicap` 无任何日志或文档尝试记录；`docs/R53_PERFORMANCE.md:79` 只记录"正式入口仍阻断"。→ 所有后端耗时结论一律 **[需实机]/[推测]**，必须 AB。
- **EmulatorExtras**：本机 DLL 版本/ABI 与前向兼容性未知；`nemu_get_display_id` 在多开/前台切换下的行为未知；`get_features()` 声明会改变上层用 touch_down/up（`MuMuPlayerExtras.cpp:102-115`），若将来连输入也用 Extras，会改变输入证据语义。
- **RawByNetcat**：MuMu Android 12 是否带 `nc`、`/proc/net/arp` 内容、guest→host 回连是否被 NAT 允许，均未知。
- **MinicapStream**：x86 minicap 在 MuMu 12（Android 12/13）能否起流未知；JPEG 对 5 槽 HSV/模板/OCR 的实际影响未知，需要专门校准实验。
- **Win32**：MuMu 窗口是否可被 WGC/FramePool 抓到（Vulkan 叠层/黑帧）、窗口客户区尺寸、后台行为，均未知。
- **测量口径**：`native.wait_job` 的 50ms 轮询会把"截图完成"量化；AB 的 `job.wait()` 口径可能比生产快 0–50ms，解释时必须分开报。

## 6. 参考

- 本机日志/配置（非跟踪）：`gui/MFAAvalonia/bin/x64/Release/debug/maafw*.log`（主 checkout 构建产物）；`D:\Program Files\Netease\MuMu Player 12\configs\install_config.json`、`vms\MuMuPlayer-12.0-0\configs\{customer_config,shell_config}.json`；`.venv/Lib/site-packages/MaaAgentBinary/`。
- 仓库代码：`gui/MFAAvalonia/MFAAvalonia/Pcr/{PcrMuMuDisplay,PcrMuMuReadOnlyDiagnostic,PcrAdbDiscovery,PcrCapturePerformance,PcrAlphaOwner}.cs`；`src/pcr_maa/{native,device,capture_performance}.py`；`src/pcr_maa/axis_runner_native.py`。
- MaaFramework 5.16.1 源码/文档快照（主 checkout `.runtime/axis-runner/maa-src/framework5161/MaaXYZ-MaaFramework-ea944bd/`）：`include/MaaFramework/MaaDef.h`、`docs/zh_cn/2.4-控制方式说明.md`、`source/MaaAdbControlUnit/{Manager/ScreencapAgent.cpp, Screencap/*, EmulatorExtras/MuMuPlayerExtras.cpp}`、`source/MaaToolkit/AdbDevice/AdbDeviceWin32Finder.cpp`、`source/MaaFramework/Controller/ControllerAgent.cpp`；Python binding `.venv/Lib/site-packages/maa/{define.py,controller.py,job.py}`。
- 官方文档（同版本口径）：https://github.com/MaaXYZ/MaaFramework/blob/main/docs/zh_cn/2.4-控制方式说明.md 、https://github.com/MaaXYZ/MaaFramework/blob/main/include/MaaFramework/MaaDef.h
- 仓库文档：`docs/R53_PERFORMANCE.md:73-79`、`docs/SOURCE_BUILD_R24.md:47-51`。

## 7. 实机回填（2026-11-28）

本文此前"所有后端结论 [需实机]/[推测]"的缺口已由只读探针 `scripts/axis-capture-backends.py` 补齐。
设备 MuMu Player 12 实例 0（`127.0.0.1:16384`，1280×720），六轮 1x／2x／4x 实机（含 cut-in 全屏闪光），
输入方式全程 `None`，未改变游戏状态。完整数据、各后端说明与复现命令见
[`docs/CAPTURE_BACKENDS.md`](../../../docs/CAPTURE_BACKENDS.md)；代表性帧归档在
`tests/data/axis-capture-backends-20261128.json`。

- **EmulatorExtras 可用且有量级收益**：p50 **6.2–7.0 ms**、p95 ≤7.6 ms（4x 轮次一次 11.7 ms 离群），
  与 ADB 截图在静态 UI ROI **逐像素一致**（菜单/AUTO mean=0/max=0）→ 无损；此前"预期 10–40 ms [推测]"
  被实测超越。
- **RawWithGzip** p50 171–212 ms（与 §1 日志口径 184–208 ms 一致）；**RawByNetcat** 176–205 ms 且方差更大
  （单轮 695 ms 离群），无收益；**MinicapStream** 12–16 ms 但 JPEG 有损（静态 ROI mean 5–7）且静屏旧帧
  风险未解决，不推荐；**Encode** 265–355 ms 最慢。
- **测量口径**：探针改用 1 ms 有界轮询（`native.wait_job` 的 50 ms 量化会把快后端压在 50.7 ms 地板）；
  50 ms 量化问题至此关闭。
- **`--ocr` 读帧**：原先普通 resource 没有 `AXBattleClock`/`AXBattleTick` 节点、读数恒为空；已改为绑定
  生产 axis pipeline + `AxisCharacters` 回调后在抓到的同一帧上离线读数。暂停 HUD、1x cut-in 闪光、
  2x、4x 五后端均能读出正确时钟与 HUD。
- **仍未覆盖**：EmulatorExtras 输入（本次仍用 AdbShell）、厂商 SDK 版本/前向兼容、多开与前台切换、
  LDPlayer/Androws、4x 轴行语义与同秒链；生产入口仍受 `PcrMuMuDisplay.RequireProductionQualification` 阻断。
