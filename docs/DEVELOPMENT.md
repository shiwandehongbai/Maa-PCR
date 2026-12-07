# 开发与验证

在包含 `pyproject.toml`、`src/`、`gui/` 和 `.github/` 的 Git checkout 根目录工作；所有命令的工作目录均为该目录。不要在安装目录开发，也不要把不同历史源码树的文件直接覆盖到一起。

## 正式发布验收

准备正式版时，在 `CHANGELOG.md` 最前面新增本版说明。写明玩家能感知的改动、需要留意的升级步骤和已知限制。将 README 的第一个二级标题和更新记录的首条标题都写成 `## v0.x.y / R修订号`。发布工作流会核对标题和说明内容，并将这条说明用于 GitHub Release。正文的链接使用完整 URL，方便在发布页直接打开。

发布前，用上一正式版的独立安装分别测试增量包和完整包，核对数据保留和回滚结果。将验收过的 CI 候选包记录在 `delivery/acceptance.json`，再推送正式标签。GitHub Actions 接手后本机即可关机，云端检查通过后会自动发布。

### 常规发布后的核对

1. GitHub Releases 的最新稳定版标签、发布说明和仓库首页显示的版本均与本次发布一致。
2. `SHA256SUMS.txt` 列出的附件齐全，GitHub 显示的附件 SHA-256 与清单一致。
3. 从公开的 `releases/latest/download/update-index.json` 读取更新索引，用上一正式版的安装清单核对选包结果。目标版本应为本次发布，选中的应是从上一正式版升级的增量包。

以上三项通过即完成常规核对。只有更新器、打包逻辑或下载流程有改动，或者玩家反馈升级失败时，才用上一正式版的独立安装从公开入口完整升级一次，验证下载、安装、重启和数据保留。

## 版本与发布边界

从 v0.2.0 起，客户端、发布标题和下载文件名统一使用公开版本号。后续修复依次发布为 v0.2.1、v0.2.2。Git 标签沿用 `v` 前缀。每次发布仍须递增清单中的整数 `revision`，供已安装的客户端检查更新和校验补丁。

v0.2.8 使用内部修订号 96。正式 v0.2.7 使用增量包 `Maa-PCR-v0.2.7-to-v0.2.8.patch.zip`。其他受支持的旧版由更新器选择完整包。

`scripts/release_baselines.py` 记录当前发布版本、上一版修订号和正式清单的 SHA-256。构建和封版使用 `--release-baseline` 读取同一份配置。Windows 工作流先核对源码版本和基线，再安装构建依赖、运行测试。

- `pyproject.toml` 是 Python 项目的版本元数据。
- `scripts/build_release.py` 的 `--version`、`--revision` 决定候选包身份；当前默认值对应上述源码版本，不代表修改后的源码已经正式验收。
- `package-manifest.json` 的 `update.version` / `update.revision` 决定玩家实际安装版本；MFAAvalonia 的 2.16.x 是上游 GUI 组件版本。
- `delivery/acceptance.json` 只证明其中修订号对应的精确提交和载荷。新改动不得借用旧验收晋级；后续正式发行需要新的修订号、候选及受影响验证。
- 已发布范围见 [发布说明](RELEASE_STATUS.md)，历史记录保留当时的版本，不批量替换。

R67 整合半截卡片、开局衔接修复和全部 11 组上游功能。新包绑定本版 CI 和升级验收；已有真实游戏验证边界保持，旧验收和跳过项不能代替本版结果。

## 当前整合范围

2026-10-22 的公会战候选已接入当前主线源码，保留 R62 启动、更新器与极难节点修复，以及 R63 运行反馈、目标摘要和保存状态。界面入口显示“公会战”，内部配置标识仍为 `pcr-agent-v1`。作业和图片首次进入或展开时才加载，切页复用已有控件。

本次发行验证使用离线夹具和隔离安装，不覆盖现用 R63 测试版或操作游戏。真实校准清单仍为空，单次模拟在执行前停止，正式出刀和补偿生产入口继续关闭。当前操作流程与待验范围见[公会战作业](PCR_AGENT_CLAN.md)。

2026-11-21 新增第四个固定配置“打轴器”，内部标识为 `pcr-axis-v1`：从训练场“魔物详情”页挑战→按保存的五人重建编队→战斗开始→暂停菜单设置开局 SET/倍速/AUTO→读回后返回战斗。2026-11-22 开放第二期战斗内轴执行：连续轮询战斗 HUD，按轴表逐行确认记录秒数上该角色的 UB 已由 AUTO／SET 自动释放（程序不点按 UB 卡片），再经暂停菜单整页读回应用该行 SET／AUTO；BOSS 行到秒后延迟约 100ms 再应用状态；轴走完后读 RESULT 页并点“下一步”返回训练场列表。战斗内执行只允许 1x／2x，4x 与剩余秒数超过 85 的步在开始前拒绝；没看到 UB 释放、读回不明或战斗提前结束都会立即暂停战斗并弹窗通知，不补点。断线恢复仍未开放；配置、校准资源、执行边界和验证见[打轴器](PCR_AXIS_RUNNER.md)，校准结论、时序测量与实机记录见[第二期记录](PCR_AXIS_RUNNER_STAGE2.md)。

2026-11-23 打轴器战斗监测热读链路提速（离线验证，待实机复验）：`native.run` 的作业完成轮询由 50ms 改为 5ms（保留 90 秒预算、检查截止时间与 stop 检查）；`MONITOR_SLEEP` 由 50ms 改为 5ms；战斗 tick 的页面标签改为 `AxisCharacters._battle_page` 用同一校准模板／ROI／阈值本地匹配，不再每次 tick 嵌套一次原生识别（结果页检查仍走原生 OCR）。UB 判定阈值、失败即停、证据字段、4x 拒绝与 85 秒上限均不变。离线回放与验证边界见[第二期记录](PCR_AXIS_RUNNER_STAGE2.md)「热读链路提速」。

2026-11-24 打轴器战斗时钟增加 NCC 灰度相关门控（`AxisCharacters._clock_seconds`）：缓存上次成功 OCR 的读数与校准时钟 ROI 内缩区域的灰度裁剪，归一化互相关 ≥0.9 时复用读数，否则重新 OCR，读取失败不写入缓存；`axis_evidence` 增加 `clock_reads.hits/misses` 计数。同日 GUI Owner 2x 四次实机跑通 12/12 步（19:12：322 ticks、平均 376.3ms、读数间隔 p50 386ms、此前 510ms；19:52 与本地公开回归并发，不能直接比较，其日志显示整 ROI 像素门控只跳过 ~4%；20:18：字形掩码门控跳过 20%；20:47：NCC 门控命中 270/375 = 72%，平均 313.9ms、读数间隔 p50 303ms、时钟 OCR 339→110 次）；dev 1x／2x 复验仍待做，详见[第二期记录](PCR_AXIS_RUNNER_STAGE2.md)「热读链路提速后的实机记录」。

2026-11-26 打轴器起始页扩展为“目标 BOSS 的魔物详情页（有‘挑战’按钮）”，训练场与公会战模拟战均可开始（离线验证，待实机复验）：起始页判定不再依赖训练场才有的“第 N 阶段”标签，改为“魔物详情”标题＋“挑战”按钮；识别到“行会模式”即走会战模拟战链路，要求编队页确认是模拟战编队后才继续——警告行“！设定为模拟战。”（允许前导警告符号并扩大 ROI）或“模拟战开始／开始模拟战”按钮任一命中即可（正式战／实战编队两个标记都读不到，直接拒绝且不发开战输入）；编队页开始按钮同时接受“战斗开始”“模拟战开始”“开始模拟战”；结果页沿用原 RESULT 页字段（会战模拟战结果页实测同版式）；点“下一步”后训练场确认训练场列表、会战模拟战确认会战页面（会战页面用会战校准的只读标签识别，点击仍只用打轴器校准）。检查覆盖真实会战模拟战保存帧上的起始页／编队页／结果页识别、会战模拟战完整流程与会战正式战拒绝；见[打轴器](PCR_AXIS_RUNNER.md)「起始页与会战模拟战」与[第二期记录](PCR_AXIS_RUNNER_STAGE2.md)「起始页扩展」。

2026-11-25 打轴器支持多配置（离线验证，待 GUI 实机核对）：页面顶部新增“配置”栏，可下拉选择、新建、重命名和确认删除；配置列表保存在 `config/axis-runner/library.json`，每个配置仍是原有的轴文档格式，位于 `config/axis-runner/<16 位编号>.json`，最多 50 个。切换配置时当前未保存的修改自动暂存为草稿（草稿不满足开始确认）；开始任务只读取当前选中的配置。旧版单个 `config/axis-runner.json` 在首次修改时原样导入为“默认配置”，旧文件保留作回滚副本。读取配置列表不写盘；保存、新建、重命名、删除和切换都沿用原摘要核对、原子替换与写后读回，其他窗口并发修改时拒绝覆盖。检查覆盖新建/重命名/切换/删除、旧文件导入、别名与编号校验、并发修改拒绝、缺失/草稿配置拒绝开始，以及页面顶部配置栏和切换自动暂存；见[打轴器](PCR_AXIS_RUNNER.md)「多配置存储」。

2026-11-27 打轴器轴表改为触发列与跳秒行（离线验证，待实机）：轴顺序编辑器改为“剩余 | UB/跳秒（触发列）| ⑤④③②① | AUTO | 操作”，每行触发格二选一——弹窗选本队五人之一（记录角色，不是号位），或选“跳秒”并填延迟毫秒（默认 200，范围 200～1000，步进 50）；开局行触发格固定“---”。号位格只显示 ○／×（SET ON／OFF，本步执行后的状态），AUTO 开/关，操作列只剩“删除”（开局行“固定项”），角色身份只在表头出现，BOSS 概念从界面移除。保存格式升为 `version: 2`：`axis` 每步新增 `delay_ms`（角色行 `null`，跳秒行 200～1000 整数）；读取旧 `version: 1` 文档时自动迁移——`unit_id` 为 0 的 BOSS 行补 `delay_ms: 200`、版本升 2，原确认摘要失效需重新“核对并保存”，旧实现固定约 100 ms 延迟改为默认 200 ms 属轻微行为变化；`library.json` 多配置结构不变。执行上跳秒行（`unit_id` 为 0 + `delay_ms`）不核对 UB，到记录秒后等待 `delay_ms`（墙钟毫秒）再暂停应用 SET／AUTO，取代原 BOSS 标记行；执行请求的轴步同步新增 `delay_ms`，执行摘要 `boss_steps` 改名 `delay_steps`；失败即停、4x 拒绝与 85 秒上限不变。延迟是墙钟时间，2x 下 1000 ms 约等于 2 游戏秒，同秒后续行可能被越过，仍按“越过即停、不补点”，建议跳秒行放在该秒最后一行。检查覆盖轴契约的 `delay_ms` 规则与 v1→v2 迁移、请求摘要 `delay_steps`、跳秒行延迟后应用状态与界面结构（触发列、○／×、开局行“---”、无 BOSS 列）；仅离线验证与 GUI 构建，未实机。见[打轴器](PCR_AXIS_RUNNER.md)「界面与保存」「保存格式」与[第二期记录](PCR_AXIS_RUNNER_STAGE2.md)「轴表改为触发列与跳秒行」。

2026-11-27 打轴器战斗内超时改为按读秒判断（离线验证，待实机）：删除 `BATTLE_BUDGET_SECONDS = 300` 墙钟预算。实机 19 步轴（每步都改 SET／AUTO）在 0:34 被该预算打断——8 次暂停占 90.3 秒、非暂停的 209.5 秒里读秒只推进 52 游戏秒（UB／技能演出停表叠加，最长一次停在 0:37 约 17 秒），而下一步正是 33 秒②号位的 UB；预算无法覆盖“每步暂停 + 演出停表”的轴。现在战斗内不设总时长上限，读秒连续 `BATTLE_STALL_SECONDS = 60` 秒没有新秒才以 `axis_runner_axis_stalled` 停止（疑似卡住或掉线），整次任务仍由 Owner 授权时限（打轴器 1800 秒）兜底；失败现场（暂停 + 弹窗）与其它失败语义不变。检查覆盖慢轴墙钟跨过旧 300 秒仍继续、读秒停滞 60 秒停止（角色行与跳秒行），以及新停止原因的玩家文案。见[打轴器](PCR_AXIS_RUNNER.md)「战斗内轴执行」与[第二期记录](PCR_AXIS_RUNNER_STAGE2.md)「关键技术事实与风险」。

2026-11-28 打轴器 UB 发动确认改为“槽清零 + 落点重读秒 + 前 1 秒延迟接受”（实机两轮 2x 通过）：实跑出现两种被漏判的发动。其一是发动那一帧的右上角读秒来自 NCC 缓存：2026-11-28 00:09 第 6 行（45 秒、碧 134601）的槽在两次都读到 `0:46` 的帧上 `0.504→0.000`，轴记录 45 秒，程序按“两次读数必须包住记录秒”丢弃并在 44 秒停止；同一轴 00:02 那次同一序列跨 `46→45` 即通过，底层日志（`debug/maafw.log`）里 00:09 的 `0:46` 确是上一次真实 OCR 的沿用。其二是一次 31 秒行的发动跌幅小于阈值：2026-11-28 01:47／01:51 两次 2x 实跑都在第 10 行（31 秒、格蕾丝 133001）停止，两次读数逐位一致（确定性模拟）——`0:32` 时槽为 `0.218`，进入 `0:31` 的那一帧直接 `0.000` 并保持整个冻结秒，`0:30` 回充；同一帧其余槽同时抬升（TP 回复效果的形状），采样跌幅只有 0.218 < `GAUGE_RELEASE_DROP` 0.25，因此从未被当作发动。修正：`AxisCharacters.read_tick` 在任意槽位满足发动签名时绕过 NCC 缓存对同一帧重读时钟（`clock_fresh`／`drop_slot`／证据 `clock_reads.fresh`）；`_gauge_released` 新增“空槽复位”签名（当前 ≤0.08 且相对上一 tick 仍下降 ≥0.12 也算发动，原 ≥0.25 判据保留，闪光确认不变）；`_monitor_row` 把“记录秒前 1 秒、已确认、且记录秒内没有新发动”的一次接受为发动并记入 `axis_evidence.early_releases`（不是无条件放宽 `target±1`）。另新增只读探针 `scripts/axis-capture-backends.py`（输入方式 `None`，不发点击）对 Encode／RawWithGzip／RawByNetcat／MinicapStream／EmulatorExtras 做截图后端 A/B，输出每帧耗时、速度测试选中的后端、帧与时钟裁切，`--ocr` 时还用离线回放跑同一帧的 `AXBattleClock`／`AXBattleTick`。检查覆盖记录秒前 1 秒接受、记录秒内优先记录秒、落点强制重读秒、空槽复位被接受与小幅非空下降不算发动；263 个轴相关离线用例通过。实机 2x 两轮 19/19 步 complete、平均 tick 约 302 ms（`run-72926541f5a3421fac25a1e2c1c77541`、`run-08656206241e42a98d6c4a5988976bc4`），其中第一轮第 10 行的 `0.218→0.000` 在 `0:31` 被正常接受。见[打轴器](PCR_AXIS_RUNNER.md)「战斗内轴执行」与[第二期记录](PCR_AXIS_RUNNER_STAGE2.md)「记录秒前 1 秒的发动确认」。

2026-11-28 打轴器移除渠道选择并改为按输入焦点识别前台（离线验证，待 GUI 核对）：打轴器只从游戏内魔物详情页开始，不启动或导航游戏，登录界面和渠道与执行无关，因此不再判断服务器。打轴器页只保留“多显示屏映射校验”和“保存设置”；导出配置里的 `app_package` 只保留草稿值以通过格式校验，不再用于识别前台。启动时的映射读取改为从 `dumpsys activity`／`dumpsys input` 的当前输入焦点反推前台组件，再复用原有严格的前台记录、输入焦点、物理显示屏校验；日常、黎明界和公会战的渠道选择与固定包名校验不变。检查覆盖任意包名（含渠道服全限定 Activity）的前台组件反推、焦点缺失或歧义时拒绝，以及打轴器导出不带渠道历史身份；同页重复说明也已压缩：顶部设置卡不再重复操作流程，页面只保留一行用法（选择五人和轴表、核对保存后开始、开始前停在魔物详情页），载入/保存状态不再复述流程。仅离线验证与 GUI 构建，未实机。

2026-11-28 截图后端 A/B 实机完成（只读探针，未发输入；六轮覆盖 1x／2x／4x 与 cut-in 全屏闪光）：同一台 MuMu 12（实例 0、1280×720）上逐后端单独请求 Encode／RawWithGzip／RawByNetcat／MinicapStream／EmulatorExtras，并把抓到的帧交给生产打轴 pipeline（`AXBattleClock`／`AXBattleTick`）离线读数。结论：**EmulatorExtras（MuMuPlayerExtras）p50 6.2–7.0ms、无损**（与 ADB 截图在静态 UI ROI 逐像素一致，mean=0／max=0），且暂停 HUD、1x cut-in 闪光、2x、4x 下时钟与 HUD 读数全部正常；RawWithGzip 仍是 p50 171–212ms（当前产品默认），RawByNetcat 同量级且更不稳（单轮 max 695ms），MinicapStream 11.8–15.9ms 但为有损 JPEG 且有静屏旧帧风险（同区域 mean 5–7、UB 槽差 ≤0.009），Encode 最慢（265–355ms）。按 2x／4x 采样换算，换 EmulatorExtras 后 tick 可降到约 100–110ms，是 4x 的现实前提；生产入口、extras 配置与证据口径仍需另行落地。探针（`scripts/axis-capture-backends.py`）本轮修正了三处：新增 `--mumu-*` 让 EmulatorExtras 能带上厂商配置、把 50ms 轮询换成 1ms 有界轮询（否则快后端被压到 50ms 地板）、`--ocr` 改为绑定生产 axis pipeline 后再读（此前普通 resource 没有轴节点，读数恒为空）。代表性帧归档到 `tests/data/axis-capture-backends-20261128.json` 及其 PNG，完整数据与各后端说明见[截图后端 A/B](CAPTURE_BACKENDS.md)。

2026-11-28 打轴器新增 MAA 级截图方案（GUI 离线验证 + 玩家实机切换方案跑通）：截图方案属于 MAA/控制器配置，放在打轴器页面顶部的 MAA 设置卡（与“多显示屏映射校验”“保存设置”同一张卡），**不再写入轴文档**——轴文档保持 `version: 2`、执行请求不变；设置保存在 `PcrPlayerSettings` 的 `screenshotBackend`（默认 `raw-gzip`），改完点“保存设置”生效，Owner 在创建控制器前读取。四个模式：`raw-gzip` 保持原 Encode|RawWithGzip 兼容对；`emulator-extras` 是模拟器原生截图，按所选设备 adb.exe 位置与配套文件自动识别 MuMu 12／LDPlayer 9／Androws（MuMu 12 已验证；LDPlayer 9／Androws 预配置但未经本机验证），识别或解析异常在输入前停止且不回退到其它后端；`minicap-stream`／`raw-netcat` 用单方法 mask 并要求默认显示屏；`encode` 作兼容兜底。开发中间格式 `version: 3` 的旧轴文档读取时降级到 `version: 2` 并作废旧确认。截图性能 sidecar 改为记录实际请求 mask、允许方法和实际后端。后端名单、默认值、设置下拉顺序与 MaaFramework 截图掩码集中在 `src/pcr_maa/capture_backend.py` 与 `PcrCaptureBackends.cs`，后续其它配置验证后可复用同一设置。方案的后端实测与风险见[截图后端 A/B](CAPTURE_BACKENDS.md)。检查：Python 轴契约/执行器/入口 271 项通过；GUI 构建通过，`PcrProfileSwitch.Tests --axis-only` 轴执行契约 142 项、方案库 72 项、页面 122 项通过，捕获性能检查 44 项、渠道配置检查 139 项通过；完整 GUI 套件在把开发 Python 指向真实解释器时通过（`.venv/Scripts/python.exe` 的 venv 启动器会让 Agent TCP 归属检查因 PID/作业归属误判而失败，属本机环境问题）。玩家随后在实机上切换不同截图方案跑了几轮轴，未发现问题。

2026-11-28 打轴器 `axis_request_fields_invalid` 实机报错排查（构建错位 + 测试回归修复）：玩家在 14:45／14:46 连续启动打轴器，Agent 在进入任何设备输入前拒绝请求（`.runtime/alpha-agent/entry-*.json` 记录 `axis_request_fields_invalid`；`.runtime/alpha-agent/server-*/maafw.log` 里 `custom_action_param` 多出 `capture_backend`，该次只有截图读取、没有点击或滑动）。原因是正在运行的 GUI 还是 14:32 构建，它按已被撤销的“截图方案写入轴文档／执行请求”契约发送请求；14:43 的源码已把截图方案移到 MAA 设置卡、执行请求不再携带该字段，而 Python 契约要求字段集合完全一致，因此拒绝。修复：关闭旧窗口后用当前源码重建 `gui/MFAAvalonia/bin/x64/Release`（旧实例锁定该输出目录，官方 `scripts/verify.py gui` 也确实先失败在 `MFAAvalonia.Desktop-build`），并补齐上一提交遗漏的回归——`PcrAlphaOwner.Session` 新增的截图方案构造参数没有同步到 7 处测试反射构造（`PcrUpdate.Tests` 玩家日志 3 处，`PcrProfileSwitch.Tests` 的 owner／profile／shutdown／connection-monitor 4 处），测试夹具的合成 `MaaProcessor` 也缺少 `InstanceConfiguration`（`vm.PcrSettings` 懒加载时空引用，`stop_activity_reaches_real_mapping` 报“拒绝启动”）。新增检查：v3 开发期轴文档读取时降级到 v2 并清空旧确认、执行请求继续拒绝 `capture_backend`，Python 额外字段用例加入 `capture_backend`。检查：Python 轴契约／执行器／入口／截图后端 272 项通过；`scripts/verify.py gui` 通过（记录 `20261128T065902.768473Z`：轴执行契约 144、方案库 72、页面 122、通知 14，profile switch 全体 275，玩家日志 222，启动／完成动作 167，其余各组均通过）。玩家侧：旧 v3 轴配置在新构建中读成 v2 草稿，重新打开打轴器页点“核对并保存轴”后即可开始；截图方案改在页面顶部 MAA 设置卡选择并“保存设置”，本次失败没有发出游戏输入，不需要删账或换日。

2026-11-28 打轴器实时日志补全（离线验证，待实机）：玩家反馈打轴器日志几乎没有输出——18:56 两次实跑的 `events.log` 只有 8 行，编队阶段失败时只留下诊断码（`axis_runner_edit_readback_unknown`、`axis_runner_list_unchanged_no_retry`），而“自动选人”（编队页按保存的五人重建）没有任何过程记录。现在 `NativeAxisRunner` 在真实节点写入 `player_log.text`：起始页／挑战／编队页、编队复用或清空与逐号位“正在查找／已加入 ①～⑤号位角色「名称」”、五人重建完成、开战与开局暂停读回、开局设置变更项与读回、战斗内每步 `[i/总] 第 N 秒 角色「名称」UB；⑤④③②① ○××××，AUTO 开`（跳秒行为 `第 N 秒 跳秒 Nms`）、确认发动／跳秒到点、`已应用：…；读回 …`、结果页与“下一步”返回页，以及未确认到发动、错过目标秒、读秒停滞、HUD 读取失败、编队人数／列表位置／滚动／站位读回异常等停止上下文；`axis_runner.run_owned` 删除了任务结束后才打印的阶段汇总行，改由上述实时行代替。`supported_daily._axis_reason` 补充了编队修改读回、列表滚动、列表位置、候选识别、页面识别等错误码的玩家文案，成功摘要里的“BOSS 标记”改为“跳秒行”。玩家随后明确“自动选人”指开始任务时编队页判断角色是否符合、不符合则自动选人，因此再补选人识别失败的日志：`_read_team` 读不到站位角色、`_click_edit` 点选头像未识别、列表滑动未发出、查找时确认不到编组页、头像出现多个候选或被边缘截断，都会先写明号位／角色和识别原因再停止；新增 `axis_runner_team_recognition_failed` 错误码与摘要文案“编队选人时无法识别角色”（用“无法识别”而不是“失败”，避免与战败混淆）。日志只用于显示，不参与页面、UB、SET／AUTO 或结果判定，失败即停／不补点语义不变。检查：新增离线用例覆盖逐步日志（秒数、角色、○／× 模式、AUTO、应用与读回）、编队复用／逐人选择／找不到角色、编队读取与点选头像的识别失败、起始阶段与结果／返回页文案、错误码摘要映射；轴契约／执行器／入口 168 项通过，`scripts/verify.py public` 通过（记录 `20261128T115330.860912Z`：8110 passed、404 skipped、215 deselected）。见[打轴器](PCR_AXIS_RUNNER.md)「实时日志」与[日志与问题反馈](PLAYER_LOGS_AND_FEEDBACK.md)。

2026-11-28 打轴器自动选人滑动改为一行为步长（离线验证，待实机）：玩家实跑在编队页查找 ④号位「雪菲（公主）」时以“角色头像被列表边缘截断，已停止且未继续操作”停止（19:52，`.runtime/player-logs/axis/3f0246874ed240239a6f260c4852760c/`）。停止帧上目标头像匹配 box 为 `[788,126,126,126]`，候选扫描 ROI 为 `[80,153,1120,342]`——box 顶边在 ROI 上缘之上 27px，能被头像中央模板识别、但 box 不完整不能点选，所以按原设计停止。网格实测行距 147px、头像框 128px，一行“完整可见”的窗口为 342−128=214px；原滑动是 200px/250ms 且无末端按住，松手惯性使实际位移超过该窗口，一行可能被跳过完整可见的采样位置，只剩被截断的样子，就是玩家说的“拉下太多”。修正：`formation` 新增 `row_height: 147`（1280×720 归一化坐标下实测的一行角色行高），`characters_next`／`characters_top` 只保留手势起点、终点按“起点 ± 一行行高”算出，所以每次滑动正好一行；时序 700ms、末端按住 250ms、滑动后等待 350ms，`build_pipeline` 把此前丢弃的 `end_hold` 传给 Maa 滑动节点。Maa 的截图短边缩到 720、输入坐标再映射回设备真实分辨率，因此 1920×1080 等其它 16:9 分辨率下也是同样的一行，不需要另写像素。`axis_calibration` 新增 `MAX_CHARACTER_BOX=128` 并在加载时校验行高不超过“候选 ROI 高−128”（否则报 `axis_calibration_scroll_step_invalid`）、两次滑动终点都在画面内，滑动 action 不再接受固定的 `end` 字段；`_find_unit` 识别到头像被上缘截断时先记“角色头像贴到列表边缘，先回退一行重新识别。”并向上回退（一行一滑）最多两行重试，仍截断才按 `axis_runner_candidate_clipped` 停止；一行一滑需要更多复位步数，`_reset_list` 上限 24→32（32 行=256 个角色）。检查覆盖行高／时序与 214px 窗口、篡改行高（260px）与多余 `end` 字段被拒绝、滑动节点一行距离与 `end_hold` 传递、停止帧几何判为截断、回退一次成功与回退两行仍截断、24 行名单逐行复位与超预算停止；停止帧离线回放把列表下移一行后目标 box 由 126 变为 273（完整可见），验证回退一行即可解除截断；轴契约／执行器／入口离线用例 173 项通过，`scripts/verify.py public` 通过（记录 `20261128T152731.049135Z`：8115 passed、404 skipped、215 deselected）。仅离线验证，未在设备上重跑；**待实机**确认完整编队重建不再出现截断停止、日志只在真异常时出现回退行。见[打轴器](PCR_AXIS_RUNNER.md)「执行流程与边界」「实时日志」「校准资源」与[第二期记录](PCR_AXIS_RUNNER_STAGE2.md)「编队选人滚动改为一行一滑」。

2026-11-29 打轴器编队滑动改为“列间空隙 + 两步一格”（实机测量 + 离线验证，待完整实机复验）：玩家连续反馈三轮失败/太慢。①00:03 实跑在查找 ①号位时以“角色列表滑动后无法确认队伍编组页”停止：四次 `AXScrollNext`，第四次（700ms、起点 x=1100）后页面守卫 OCR 读到“角色详情”（0.997）——慢速拖动按在第 8 列角色卡上，被游戏当成**长按**（`.runtime/player-logs/axis/67164669eb394f7b9944dbb14989b2e5/`、`.runtime/alpha-agent/server-6abafa545d9942febca2bae7e019e4ea/maafw.log`）。②第一次修正把滑动列移到列表左侧空白条（x=64），00:52 实跑立即以“角色列表向下滚动后没有位移”停止（`.runtime/player-logs/axis/13801506ca4946f597f845bbc1efbf07/`）——那段白边在滚动视口之外。③改用列间空隙 + 120px 慢拖后，01:05 实跑虽然选人成功，但查找 ①号位用了 36 次下滑、约 120 秒（每步还有两次页面确认），玩家要求至少两行。为此写了临时只读测量探针（`.runtime/axis-scroll-probe/probe.py`，只截图、只发列表滑动、误开角色详情时关闭，不点编队页按钮、不开战），在本机测得真实滚动量：左侧空白条 0；角色卡列 96px/250ms→139px、147px/250ms→225px、147px/700ms→175px、200px/250ms→约 290px（旧配置，19:52 截断停止的来源）；列间空隙 x=214（约 12px 宽，在视口内且不在任何角色卡上）120px/700ms→140px、225px/700ms→267px、230px/700ms→273px、85px/700ms→±101～103px，重复测量一致，且所有空隙滑动都没有触发角色详情（报告 `.runtime/axis-scroll-probe/20261129-005718/`、`...-005841-gap/`、`20261129-011207-fast/`）。同时得到一个硬上限：扫描区高 342px，头像模板只用 128px 框内 22%～68% 的横带（59px），“可识别窗口”=342−59=283px；步长超过 283px 就会有整行从头像下方直接跳到上方、两帧都认不到（漏人），不是截断能回补的问题。玩家用截图测得“两行数据 ≈298px”（行距约 149px）；298px 比 283px 窗口大 15px，按此步长每轮约 5% 的行会整行漏认，因此步长取 228px 拖动（实测约 270px，约 1.8～1.9 行，距 283px 还有约 10～13px 余量）。最终修正：`characters_next`／`characters_top` 起点改为列间空隙 x=214，每次拖动 228px/700ms，滑动后等待 250ms；`_next_list` 直接返回滑动后的页面守卫帧，每步只做一次页面确认（原来两次）；删除 `end_hold`（AdbShell 输入执行一次 `input swipe` 后只是等待，末端按住不作用在手势上）；新增 `formation.nudge`=85px，`_scan_candidate` 区分 full／top-clip／bottom-clip／absent，贴边时用 `AXNudgeTopClip`／`AXNudgeBottomClip`把头像完整移进扫描区再点选，两次仍不完整才按 `axis_runner_candidate_clipped` 停止。`axis_calibration` 校验：按实测 1.2 倍滚动系数换算的步长 ≤283px、拖动时长 500～1000ms（250ms 快拖实测超窗）、滑动列在列间空隙、起止点在画面内、`nudge` 换算步长 40～240px、`row_height` ≥头像框宽，滑动 action 不再接受 `end`/`end_hold`。整表约 5.9k px，按 ~270px/步约 22 步，`_reset_list` 与向下查找步数上限统一 64。检查覆盖列间空隙、步长/时长/可识别窗口、篡改滑动列（1100/64）、步长（240px）、时长（250ms）、回补（250px）被拒、`_scan_candidate` 四状态、上/下贴边回补、两次回补仍失败则停止；轴契约／执行器／入口离线用例 174 项通过；按要求本轮**未跑全量验证**。**待实机**：一次完整编队重建，确认选人正常且更快、日志不再出现“角色详情”/“没有位移”。见[打轴器](PCR_AXIS_RUNNER.md)「执行流程与边界」「校准资源」与[第二期记录](PCR_AXIS_RUNNER_STAGE2.md)「编队滑动：列间空隙 + 短程慢拖」。

2026-11-29 打轴器空位识别阈值修正（实机复现 + 离线验证）：玩家 01:21／01:22 两次实跑都在“清空编队”后以“编队修改后人数读回不符（期望 0 人，读到 1 人）”停止，而画面上的队伍其实已经清空（5 个空位、总战力 0），程序因此没有继续去列表查找新角色（`.runtime/player-logs/axis/ccf1a58e843a4f6f9482d25b78e91b1d/`）。用该帧回放确认：5 个空位与共享的 `empty_slot.png` 模板相关度依次为 0.9337×4、最右位 **0.8306**（旧阈值 0.85），而有人物的空位最多约 0.17；于是 `read_formation` 把清空后的最右空位计为 1 名未知队员，清空循环最后一步、以及任何“队伍本来就空”的启动都会停在这里。修正：`formation.empty` 增加校准字段 `threshold: 0.75`，`AxisCharacters` 用该阈值判空（`empty_threshold`），不再写死 0.85；把这次失败的实机画面加入 `tests/data/axis-empty-team-20261129.png` 作回归（断言读回 0 人、0 未知），并在真实校准样本上继续核对：`formation.png`（1 名队外角色）仍读 1 人、`formation-five.png` 仍读 5 人。检查：轴契约／执行器／入口离线用例 175 项通过；按要求本轮**未跑全量验证**。**待实机**：确认空队伍或清空编队后能继续下拉查找下一名角色。

2026-11-29 打轴器滑动偶发丢步重试（实机复现 + 离线验证）：01:29:59 的实跑在清空编队后查找 ①号位时，第 4 次 `AXScrollNext` 后报“角色列表向下滚动后没有位移”并停止（`.runtime/player-logs/axis/88ade4fb9e1b4595b120f51554abb6d1/`）。`maafw.log` 显示该次 `input swipe` 已执行成功、页面守卫也读到队伍编组页；按滚动条手柄位置换算，前 3 次滑动共移动约 810～834px，第 4 次没有移动——属于输入/游戏侧的偶发丢步，不是步长、方向或页面问题。修正：新增 `_step_frame` 统一处理列表滑动：滑一次后读位置；若没动，先用新帧再确认一次（排除“迟到的滚动”），仍没动才重试同一手势一次；两次都不动才按 `axis_runner_list_unchanged_no_retry` 停止，并先写“角色列表没有滚动，重试一次。”；`_reset_list` 与向下查找共用该逻辑。重试只发生在“确认没动”之后，避免把一次真实滚动翻倍、跨过整行。检查覆盖：正常滑动不追加确认、迟到落地不重试、丢步后重试成功、两次仍不动才停止，以及原有的复位预算用例；轴契约／执行器／入口离线用例 178 项通过；按要求本轮**未跑全量验证**。**待实机**：确认自动选人阶段不再因偶发丢步停止。

2026-11-29 打轴器点选允许少量边缘截断（实机复现 + 离线验证）：01:34 的实跑已经清空编队、按站位加入了 ①②③④，在查找并点选 ⑤号位「碧（驾驶员）」时，`AXEditTeam` 的识别在 3 秒内连续失败 3 次（`ret:false`），最终以“Native input outcome unknown; no retry”停止（`.runtime/player-logs/axis/86565511193c45ad944d6fe6eedde302/`、`.runtime/supported-daily-work/run-f01290dddfa04277aa02a580224236ec/native/`）。用该次保存的帧回放：扫描帧（283）里目标头像框 top=154、完整落在候选 ROI（y 153～495）内，`_find_unit` 因此判定可点；而点选帧（284）里同一张卡 top=150——两次帧之间列表又沉降了约 4px，头像框被扫描区上缘切掉 3px。`_edit_target` 的“整框必须在 ROI 内”规则于是返回 None，节点重试 3 次都失败；而 owner 回调模式下的嵌套任务不提供输入证据，`require_native_input` 只能报“outcome unknown”，于是停止信息变成了“结果未确认”。修正：`_edit_target` 的 add 分支改为只要求**点击点（头像框中心）**落在候选 ROI 内，仍拒绝中心越界的目标（中心越界意味着点到的不是这张卡）；这样 3～4px 的沉降截断可以正常点选。检查覆盖：中心在 ROI 内的 3px 截断可以点选、中心越界仍拒绝，以及原有轴契约／执行器／入口用例；轴契约／执行器／入口离线用例 180 项通过；按要求本轮**未跑全量验证**。**待实机**：确认五人编队能完整选完并进入开战流程。

2026-11-29 打轴器选人改为“一次扫描、扫到即点”（玩家需求 + 离线验证，待实机复验速度）：玩家指出按号位逐个查找太慢，并进一步明确“只要扫描到的角色是需要的角色直接点击即可，因为角色加入是自动从右往左填充，点击顺序无所谓”，要求内存里记已找到的角色、避免重复判断。01:34 的实跑也印证了旧实现的代价：清空后按 ①→⑤ 逐个查找，①49 秒、②80 秒、③74 秒（④命中线索只用了 5 秒），四个角色约 4 分钟，因为每个号位都要从列表顶部重扫一次。修正：`form_team` 的选人改为 `_select_units`——**一遍下滑扫描时每一帧同时匹配所有还没加入的角色**，匹配到（贴边时先用 85px 小步回补）就立刻 `_add_unit` 点选，加入后重新取帧继续，已加入的角色从待查集合里删掉不再判断；五人全部加入即提前结束，扫到列表末尾仍未出现的角色直接报“没有找到”（一遍扫描每 270px 一步、小于 283px 可识别窗口，覆盖全表即证明列表里没有该角色，不再重扫）。同时把站位顺序解耦（玩家确认游戏自动填位、轴按角色 id 执行）：`require_slots` 与暂停菜单读回改为按角色集合核对，开局 SET/AUTO 读回改为按观测到的角色 id 逐人核对（不再假设 ⑤…① 站位顺序）；`_add_unit` 也不再校验“加入后落在第几号位”。检查覆盖：五人同帧可见时一趟加完、跨帧扫到即加且不重扫、一遍扫完仍没有则直接报告没有找到、被截断且小步回补救不回来时回退完整重扫，以及编队/暂停/开局读回的新比较方式与原有用例；轴契约／执行器／入口离线用例 **179** 项通过；按要求本轮**未跑全量验证**。**待实机**：确认五人编队能完整选完、总耗时明显低于逐个查找的约 4 分钟，且开局读回不再因站位顺序停止。

2026-11-29 打轴器同秒链与前 1 秒发动、恢复战斗读回、GUI 映射看护（实机复现 + 离线回归 + GUI 构建）：①02:10 实跑第 7 行（45 秒、千爱瑠（冬日））以 `axis_runner_miss:ub_release:45:129501` 停止（`.runtime/supported-daily-work/run-656a41ea41754737a33937be95085b99`）：前一行（45 秒、碧（驾驶员））的 UB 槽在两个读数都为 0:46 的帧上先清零再回充，旧逻辑要等记录秒 45 过去才接受前 1 秒发动，暂停因而冻结在 44 秒，同秒的下一行再也看不到自己的发动窗口。修正：`_monitor_row` 接受 `early_hold`，倒计时到达记录秒且该秒没有新发动时立即接受已确认的前 1 秒发动；`run_axis` 只在本行需要暂停应用状态、或后面 1 秒内还有行时打开该行为（否则仍保留整个记录秒给记录秒内的发动优先）。②02:30 实跑在开局设置后恢复战斗的读回以 `axis_runner_battle_set_unknown` 失败并报 `Callback scope blocked; no retry`（`run-d0a7e6c92f7d458d806294a133173778`）：恢复瞬间的 UB cut-in 让 SET 徽章有一帧读不到，而该只读节点未启用 `tolerate_failure`，15 秒重试循环没有第二次机会。修正：`AXResumeConfirmed` 改以 `tolerate_failure=True` 运行，未命中按“未发输入”重试，15 秒内仍读不到才停止。③02:26 实跑在开战点击后立即以 `PCR mapping stopped: A task was canceled.` 停止：映射看护每秒的 `dumpsys` 在开战过场超过单个 5 秒读预算。修正：GUI Owner 新增 `ReadMappingWithRetryAsync`，读取失败最多重试 3 次后再判定，真正的映射／前台变化仍会停止。检查：`tests/test_axis_runner.py` 新增同秒链与“保留整个记录秒”用例（轴执行器／入口离线 181 项通过）；GUI 桌面程序重建通过，`PcrProfileSwitch.Tests` 275 项通过（真实 CPython 解释器、无控制器／Agent／授权启动）。实机复测与 20 连测见[第二期记录](PCR_AXIS_RUNNER_STAGE2.md)「同秒链与恢复读回」。

2026-11-29 打轴器角色行 UB 未确认改为“记录并继续”（实机复现 + 离线回归 + 20 连测）：当日修复后的 20 连测第 2 轮在 03:00 于第 17 行（10 秒、碧（驾驶员）134601）以 `axis_runner_miss:ub_release:10:134601` 停止（`run-b0b89373c1ae46b99ec4132b6e2e696a`，玩家日志 `.runtime/player-logs/axis/835615b2179347d89f2f335de84a8f51/`）：停止帧 `138-ub-release-missing.json` 读 `remaining=9`、⑤号位槽 `0.908`，记录秒 10 秒时 TP 还差一点满；第 1 轮同一轴该行正常释放，说明模拟战的 TP 增长在不同轮次间有约 0.1 槽（约 1 秒）的浮动，整数记录秒会表现为晚 1～2 秒。修正：新增 `LATE_RELEASE_SECONDS = 2`，记录秒后 2 秒内（或到下一行记录秒，先到者）的发动按晚确认接受（`axis_evidence.late_releases`）；宽限后仍未确认不再抛 `axis_runner_miss:ub_release`，改为记入 `axis_evidence.unconfirmed_steps`、保存 `ub-release-unconfirmed` 帧、照常应用该行 SET／AUTO 并继续执行后续行，实时日志与完成摘要列出这些步；页面／HUD／倍速等其它错误保持停止。检查：替换两条“未发动即停止”用例，新增晚确认、宽限后继续与完成摘要用例（轴契约／执行器／入口离线 183 项通过）。实机 20 连测见[第二期记录](PCR_AXIS_RUNNER_STAGE2.md)「同秒链与恢复读回」的实机复测。

2026-11-29 打轴器暂停读回／SET 判定／单步失败继续（实机复现 + 离线回归）：团队战每日重置后，连续实跑先后以 `Callback scope stopped or blocked`（`character_error=axis_runner_paused_set_unknown`，`run-ab958cab30144a5bb229116f824b229f`）、`axis_runner_pause_unverified`、`axis_runner_switch_readback_unverified` 停止。定位到：①暂停恰逢 UB cut-in 时卡片徽章被冻住；②`ContextTasker.run_task` 在 `tolerate_failure` 下拿到 null detail 仍会 blocked，导致只读重试失效；③SET 徽章是每角色标志，而边框颜色/采样宽度随帧变化（校准 0.71、实机 0.43），旧规则把 OFF 判成未知；④游戏可开启“发动连结爆发时解除立即发动”，SET 会在 UB 后自动解除，与轴的绝对状态不一致。修正：`_read_opening` 容忍重试、`_open_pause` 先等读秒前进并在读不到时只点“返回”短暂恢复再重试、`_resume_from_pause` 重试未发出的返回点击；SET 以徽章（<.65 OFF／≥.85 ON）判定；`run_axis` 捕获单步暂停/切换失败并记入 `axis_evidence.state_skips`、恢复战斗后继续；`ContextTasker.run_task` 的容忍读取不再 blocked；完成摘要列出晚确认／未确认／状态未调整的步。检查：轴契约/执行器/入口离线 186 项通过；GUI 桌面构建通过、`PcrProfileSwitch.Tests` 275 项通过。实机 20 连测计划在稳定的训练场／团队战首领详情页完成，见[第二期记录](PCR_AXIS_RUNNER_STAGE2.md)。

2026-11-29 打轴器“只读读秒超过窗口导致执行域阻塞”（实机复现 + 离线回归）：06:10 的实跑在第 4 步暂停时分页读取返回后报 `Context deadline exceeded after synchronous return; outcome unknown`，`ContextTasker` 把它当成阻塞，随后整个业务域报 `Callback scope stopped or blocked`。修正：`ContextTasker.run_task` 对 `tolerate_failure` 的迟到返回不再判失败（由调用方的等待循环决定如何处理），并记录首个阻塞原因；`native.run` 的容忍读取在回执转换迟到时不再阻塞 owner；`_check_receipt` 对容忍读取跳过时限检查；`NativeAxisRunner.choose` 以容忍方式运行页面分类，未命中返回 `AXUnknown` 而不是抛错；`_Scope.fail` 同时把底层异常写进 facade 的阻塞原因。检查：轴契约/执行器/入口与 context backend 共 209 项通过。实机 20 连测仍在继续定位：当日 05:00 团队战重置后，暂停菜单里逐角色 SET 与全局“立即发动”开关状态会漂移（06:23 实跑暂停帧显示全队 SET 关闭、全局 SET 关闭），导致轴中的 UB 不再按时释放、逐步等待宽限后战斗提前结束；游戏战斗设定里“发动连结爆发时解除立即发动模式”当前为关闭，下一步核对是否是按钮点击坐标误触全局 SET 开关。

2026-11-29 打轴器“战斗提前结束按完成（带警告）处理”与结果页 Or 识别（实机复现 + 20 连测）：06:36 训练场实跑（滴水嘴兽、怪物血量冻结）轴执行 19/19 步后以 `axis_runner_result_unverified` 停止——游戏已显示 RESULT 页，但普通训练场魔物结果页只有“伤害报告”“下一步”，没有校准 `And` 组要求的“获得分数”，整页判不出。修正：`AXPage_result` 改为 `Or`（任一校准结果页标签命中即可）。另：06:48 起在“大家的训练场→团队战首领→第1阶段（双足飞龙，血量冻结）”连测，第 1 轮轴执行 18/19 步后战斗计时到点，程序读取结果页并确认返回列表——原先把“战斗在轴走完前结束”当停止，但它无需人工处理；现改为按完成（带警告）结束，摘要写明“战斗在轴走完前结束（已读取结果页并返回列表，无需人工处理）：轴执行 X/N 步”，只有结果页读不到或返回页确认不了时才停止。`axis_runner.run_owned`／`agent_entry` 的成功判定接受这种“提前结束且清理完成”的完成；`supported_daily.summary` 增加对应警告行。检查：轴契约/执行器/入口离线 188 项通过。实机 20 连测结果待本轮跑完后记录。

2026-11-29 打轴器实机 20 连测（无终止）完成：06:48–08:45 在“大家的训练场→团队战首领→第1阶段（双足飞龙，怪物血量不减少）”的魔物详情页连续启动 20 次，20/20 `complete`（11 次 19/19 完整执行，9 次在 16～18/19 步时战斗计时到点、按“提前结束按完成”读取结果页并返回），无暂停等待人工处理，单轮 324～366 秒；每轮的 entry、报告与逐帧日志见 `.runtime/alpha-agent/entry-*.json`、`.runtime/supported-daily-work/run-*/report.json` 与 `.runtime/player-logs/axis/*/events.log`。同日的公会战模拟战（团队战最左侧厄勒克特拉夫人）02:47–05:00 连续 16 次 19/19 完成，覆盖 02:10 停止的同秒链“前 1 秒发动”与“晚 1 秒确认”路径。结论：玩家反馈的“到记录秒未释放 UB 即暂停等待人工处理”路径已修复，20 次连续启动无终止。

2026-11-29 打轴器“每步状态晚 1～3 秒生效”定位与修复（实机 + 计时证据）：给每次状态应用加逐点计时诊断（`native/clock-diagnostics.jsonl`：释放确认计时、暂停读回、恢复后计时、菜单/应用/恢复耗时）。09:29 公会战模拟战实跑显示每步都比记录秒晚 1～3 秒生效（67→66、65→62、57→56、51→49），原因是 `_open_pause` 首次暂停前先调用了`_countdown_moving()` 等倒计时跳秒（最多约 1 秒）再点“菜单”，加上点击/菜单动画约 0.8 秒，冻结时已过 1～3 秒；轴状态按记录秒绝对值生效，晚生效让全队 TP/释放节奏漂移，累积到第 4～6 步监控一开始就越过记录秒，出现大量“未确认”并战斗提前结束。修复：首次暂停不等待计时走动，释放确认后立即冻结；只有暂停读回失败重试时才等待；恢复战斗后不再等 AUTO 读回（暂停读回已核对），读到第一个可读战斗计时即返回。09:37 实跑验证 16 步全部“恢复后计时 = 记录秒”，轴完整执行 19/19 步、仅 2 步晚 1 秒、无未确认、无 SET 调整失败。

2026-11-29 暂停时机修复后的公会战模拟战 6 连测：09:45–10:24 从“团队战→最左侧厄勒克特拉夫人（第4阶段、等级417、模拟战、HP 满）→魔物详情”连续启动 6 次，6/6 `complete`、每轮 19/19 步完整执行（381～393 秒），3 次零警告、3 次仅“第 10 秒晚 1 秒、第 8 秒晚 1 秒”两条晚确认，无未确认步骤、无 SET 调整失败、无战斗提前结束；每轮 `native/clock-diagnostics.jsonl` 均显示“恢复后计时 = 记录秒”。记录见 `.runtime/alpha-agent/entry-*.json` 与 `.runtime/player-logs/axis/*/events.log`。

2026-11-29 末段两步偶发“晚 1 秒”核对：对 6 轮公会战模拟战（09:45–10:24）逐轮比对 `clock-diagnostics.jsonl` 与 `late_releases`，第 14／15 步（11 秒）六轮都精确命中；第 16 步（10 秒）与第 17 步（8 秒）总是一起正常或一起晚 1 秒，第 16 步的 TP 条读数在记录秒之后的显示秒才归零，属“晚确认”路径；原因是收尾段 11／10／8／6 秒四步连续释放，上一步 UB 演出被暂停冻结、恢复后剩余演出期间行动条不推进，使下一步后移约 1 秒，是否跨显示秒边界取决于冻结位置。据此在 `late_releases` 记录里附上触发帧计时/TP 条前后值，并把 `monitor_trace` 上限放宽到整场；文档补充说明，不改回“先等演出结束再暂停”（09:29 大量未确认的成因）。

2026-11-29 打轴器“假 UB 确认”定位与修复 + 公会战延长时间对话框（实机复现）：11:53 实跑第 12 步（23 秒，碧）状态应用后，第 13 步（23 秒，千爱瑠）立即被确认发动，但玩家确认当时千爱瑠 UB 槽满、未发动。定位：暂停菜单关闭的瞬间/UB 演出把整屏压暗，TP 条亮度低于阈值、五条同时读空，监控把“满→空”当成该角色复位，0.1 秒后的确认读仍在压暗画面中，于是被接受。实跑证据显示这类帧特征是 ≥3 条同时读空（12:34 那轮 12 次，drops 3-4 / dim_readings 4-5），真实复位只清空一条。修复：确认复位时检查整帧五条，≥3 条同时读空判为压暗假复位并忽略；真实复位照常接受。新增 `release_evidence`（单条下降证据）与 `artifact_evidence`（压暗帧证据）。另：12:27 实跑因“确认使用延长时间”对话框挡住队伍编组而“页面识别超时”停止；启动流程现识别该对话框并选择“不使用延长时间”（标准 90 秒战斗），清理流程也会先答掉对话框。检查：轴/入口/执行域 215 项通过；实跑 12:34 验证对话框自动通过、压暗帧被正确忽略。

2026-11-29 打轴器步骤日志加实时计时 + 战斗 HUD 识别失败不再阻塞执行域（实跑定位）：玩家把“[1/19] 第 67 秒”当成当前计时，与画面 1:13 对比认为对不上；实际那行是轴记录的目标秒。核对 13:57:18 开局暂停帧 HUD 为 1:29（89 秒），打轴器读到 90，第一步在约 20 秒后确认 67 秒，读数与游戏一致；画面停在 1:13 是玩家 13:59:15 左右卡帧冻结战斗导致（该轮以“连续无法读取战斗 HUD”停止，属冻结后必然结果）。同时定位 13:56 那轮“Callback scope blocked”真因：一次战斗 HUD 识别失败会让 ContextTasker 把执行域标记阻塞，下一次读取即报错；现在 `_tick` 以 tolerate_failure 读 AXBattleTick，识别失败按不可读帧返回，`_poll_tick` 连续多帧不可读才停止。每步日志现在带“（当前 剩余 N 秒）”。检查：轴/入口/执行域 219 项通过。

2026-11-29 打轴器口径变更：轴偏离立即暂停（不再带病继续）+ 修复压暗期间发动漏判。玩家要求“错了就是全错”，`_accept_unconfirmed` 与状态应用失败现在都记录证据后以 `axis_runner_miss:ub_release:<秒>:<角色>` / `axis_runner_state_apply_failed:<步>:<原因>` 结束，走暂停战斗等待手动处理的失败路径，不补点不重试；只保留“已确认到发动”的继续（记录秒内、同秒链前 1 秒、记录秒后 1～2 秒、压暗期间恢复）。14:08 实跑第 50 秒雪菲（公主）漏判定位：HUD 轨迹显示 51 秒满条被压暗读成 0.78/0.79，50 秒出现 0.79→0.0→0.24 的真实复位，她确实发动了；旧恢复条件要求压暗前读数 ≥0.96，0.79 不满足所以没恢复。现将阈值改为 ≥0.5（`GAUGE_DIM_FULL`），压暗解除后条保持空即按“画面压暗期间确认到发动”接受。检查：轴/入口/执行域 219 项通过（一个既有的 SDK 停止竞态用例偶发失败，单独运行通过）。

2026-11-29 压暗恢复窗口修复（14:16 实跑）：训练场实跑第 51 秒（碧）暂停，玩家确认 UB 在 51 秒释放；轨迹显示 51 秒有一帧压暗（该条 0.0 / 压暗前 0.983、3 条下降 3 条读空），压暗恢复本可在画面恢复后补确认，但同秒链下一步目标 50 秒触发“到点放弃”，监控在压暗散开前就判未确认并停车。修复：窗口用尽且仍有压暗候选时再等 DIM_SETTLE_TICKS(8) 帧：恢复后该条仍空 → 按压暗期间发动接受；回满 → 假复位继续；不散 → 未确认停车。另确认 14:05/14:16 两轮均从训练场魔物详情页启动（日志“已确认起始页（训练场魔物详情页）”），训练场节奏与轴录制目标不同，验证应从公会战模拟战详情页启动。检查：轴测试 118 项通过。

2026-11-29 压暗候选保留修复 + 训练模式实测（14:24）：玩家澄清团队战“训练模式”就是真实首领（与行会模式强度相同），打轴器日志的“训练场魔物详情页”只是分类标签。14:22 实跑第 51 秒仍误判：压暗帧后先读到褪色中的中间读数，旧逻辑丢弃候选，真到空条时已无候选；现改为候选只在条恢复原值或超出本行窗口时丢弃，窗口用尽再等 8 帧。14:24 实跑验证第 65/51/45 秒均通过“在画面压暗期间确认到发动”继续，到第 8 步（37 秒，千爱瑠）因真实偏离停下：轨迹显示她 44 秒刚放过 UB，37 秒时 TP 只到 0.86～0.89、未满槽，游戏不可能释放；轴记录的 37 秒前提是更快的回充，同轴在 02:47–05:00 与 11:49 能按 37 秒释放，说明绝对秒数在当前队伍/首领状态有几秒批次差异。检查：轴/入口/执行域 222 项通过。

2026-11-29 严格时序口径（玩家 14:45）：UB 不在记录秒释放即乱轴。`LATE_RELEASE_SECONDS` 收窄为 1（只覆盖显示秒边界与采样延迟），撤销“等到下一个轴节点”的宽限；复位区间跨过记录秒才确认，完全晚于记录秒才看到的复位直接按轴偏离暂停停车；压暗补确认也只接受压暗帧计时在记录秒 ±1 的情况。说明：截图/识别是几十毫秒级，不是瓶颈，今天的问题都在判断逻辑（压暗假确认、压暗候选阈值、放弃边界）。检查：轴/入口 201 项通过。

2026-11-29 打轴器摘要文案迁出日常模块（结构整理，行为不变）：`src/pcr_maa/supported_daily.py` 原先含打轴器的展示层——`_axis_reason`、`_axis_result_text`、`_axis_return_text`、`_axis_page_label`、`_axis_unconfirmed_label` 与 `summary()` 里的 `selected_modules == ['axis_runner']` 分支（约 190 行，并在文件顶部导入 `axis_contract.readback_words`）。打轴器的执行链本来就独立（`agent_entry` 按请求 `kind` 直接派发 `axis_runner.run_owned`，不经过日常的 `build_plan`／`validate`／`execute_supported`），但玩家文案留在日常编排模块里，既让功能模块反向依赖日常模块，也让 `summary()` 继续膨胀成按模块分支的展示中心（另有公会战模拟、正式三刀、单关试打三个分支）。现将该段整体迁到新模块 `src/pcr_maa/axis_report.py`（`summary(report, *, player=False)` 与四个私有映射，文本逐字保留），`supported_daily.summary` 删除 axis 分支与 `axis_contract` 导入，`gui_contract.result_text` 按 `selected_modules == ['axis_runner']` 分发到 `axis_report.summary`；打轴器执行、报告字段、错误码与玩家文案不变，日常链条与 CLI 路径不受影响。控制面工具（`_atomic_json` 等仍由 `supported_daily` 承载）与轴运行目录（仍在 `.runtime/supported-daily-work/`）本次未动，后续若拆需单独回归 `supported-control` 与诊断导出。检查：轴契约／执行器／入口 314 项、所有引用 `supported_daily`／`gui_contract` 的测试文件 1408 项通过（127 skipped）。见[第二期记录](PCR_AXIS_RUNNER_STAGE2.md)。

2026-11-29 打轴器 TP 条读数改为“填充边界 + 逐列颜色可信”（玩家三轮实跑验证）：16:24 实跑第 13 步（同秒，千爱瑠（冬日））被误确认发动，玩家目视该槽仍满。轨迹显示 ③ 号位在同秒连续 35 次读 0.983，随后单帧 0.655 就被当成复位（`release_evidence[12]`：gauge 0.655／previous 0.983／drops 2）。原因是旧读数用 `V≥200` 绝对亮度阈值判“亮青色”，满槽实测 B253 G221 R64（V253）只留 0.79× 余量，碧的 UB 演出泛光把条压暗/冲淡一帧，读出的“长度”就掉到 0.655，而 TP 一个像素没变；旧的“≥3 条同时读空”兜底当时只有 2 条满槽（碧刚释放 0.202、④号位 0.000、②号位 0.218），结构上够不到。修复：`_tp_fraction` 改为 `_tp_reading`，逐列分类“饱和青填充（H80-110 & S≥150 & V≥60）／中灰槽底（S≤120）／分不清”，读数=左端连续填充列数/119（1 列≈0.84% TP）；`_gauge_released` 改为**边界左移 ≥`GAUGE_RELEASE_COLUMNS`(3) 列**，删除 `GAUGE_RELEASE_DROP=0.25`、`GAUGE_RELEASE_EMPTY`、`GAUGE_DIM_*`、`DIM_SETTLE_TICKS` 与 `dim_pending` 候选机制（`0.218→0.000` 那类小跌幅复位按边界口径自然成立）；某帧“分不清”列 >6 时整帧 `gauges_trusted=false`，不参与判定也不更新基线，窗口到期仍不可信时再等 `UNTRUSTED_SETTLE_TICKS`(8) 帧；`AxisCharacters` 前置校验校准 `tp_bar` 宽度必须为 119 列。实测：整帧压暗 ×0.5～0.85 边界读数完全不变（旧口径 ×0.78 就整片归零），白闪 ≥22% 判不可信而非误读，14 张战斗帧上新旧口径最大差 0.009。检查：`tests/test_axis_runner.py` 121 项通过（新增 `_tp_reading` 回归与改写的 washed-frame 用例）；玩家手动实跑三轮无问题。见[第二期记录](PCR_AXIS_RUNNER_STAGE2.md)。

2026-11-29 打轴器结束设置（01暂停／结算页／全流程，离线验证 + GUI 构建，待实机）：玩家要求在“配置”栏上方添加结束设置并删除页面标题“打轴器”。`config/axis-runner/library.json` 新增页面级 `end_mode`（`pause_01`／`result`／`full`，旧文件按 `full`，未知值拒绝；新建/重命名/切换/删除时保持，并发修改按既有 IOException 拒绝），不写轴文档、不影响 `confirmed_for`；执行请求新增 `end_mode` 并在两端严格校验，GUI 的 `CreateStartRequest`／`RequireRequest` 把库里的值带进请求。执行：全流程维持原有 `wait_result` + `return_to_list`；结算页用 `wait_result(next_step=False)` 读 RESULT 后停在结果页；01暂停新增 `pause_at_01()`——轴执行完后轮询战斗倒计时（沿用读秒连续 60 秒不前进的停滞规则），到 `remaining<=1` 在同一帧读取 HUD 左上角“伤害合计”（新校准 ROI `pages.battle.fields.damage=[10,42,220,50]`、OCR `^\d{1,12}$`、只读节点 `AXBattleDamage`，读不到在同一秒内最多补读 3 帧），点一次“菜单”并确认暂停后写日志“已按结束设置‘01暂停’暂停战斗（倒计时 1 秒，伤害合计 N）”并结束（战斗保持暂停）；伤害读不到记“读不到”照常暂停，战斗先结束则回落为读 RESULT 并停在结果页。战斗在轴走完前结束时，结算页／01暂停读 RESULT 后不点“下一步”，`cleanup` 记为停在结果页，仍按“完成（带警告）”处理（`agent_entry._axis_early_end_clean` 兼容）。界面删除标题、结束设置行在配置栏上方、说明文字只解释当前选中的模式（切换时更新）、切换立即保存；GUI 检查覆盖 `library.json` 的 `end_mode`、请求字段、页面结构与切换生效。检查：Python 轴契约／执行器／入口／GUI 契约 392 项通过；`dotnet build MFAAvalonia.Desktop` 0 错误，`PcrProfileSwitch.Tests --axis-only` 轴执行契约 165、配置库 96、页面 139、通知 14 项通过；`git diff` 复核。**待实机**：01 秒窗口内点开菜单并读伤害（1x／2x）、结算页不点下一步、全流程返回列表。后续玩家反馈结束提示太长：成功结束的日志控制台只保留两行——执行步数一行、结束设置一行（01暂停的伤害合计、全流程／结算页的结果页字段合并在结束行内）；编队、HUD 冲淡帧、晚确认／未确认／SET 调整失败等细节继续写入运行报告与证据文件，不在控制台重复展示（`tests/test_axis_agent_entry.py` 230 项轴相关功能点测试通过）。见[打轴器](PCR_AXIS_RUNNER.md)「结束设置」与[第二期记录](PCR_AXIS_RUNNER_STAGE2.md)。

2026-11-29 打轴器界面两处调整（离线验证）：玩家截图指出“战斗倍速”标签与下拉框不在同一水平线。原因是这一行用 `WrapPanel`（`Buttons`）排版，面板会把子元素拉到行高，而 `TextBlock` 的文字贴顶渲染、`ComboBox` 内容居中，于是文字上下错位；现在给标签设 `VerticalAlignment=Center`，两者同一基准线。同时下拉框移除“4 倍速”选项，只保留 1／2 倍速（战斗内每游戏秒轮询无法覆盖 4 倍速，原先只能靠开始前拒绝）；旧配置里存着的 `battle_speed: 4` 在载入页面时按 2 倍速显示（`PcrAxisView.Display` 收敛到最近的可用倍速，不再落到未选中、读回 1 倍速），保存后才写成 2；轴保存与请求校验仍接受 4，兼容旧文档与手工编辑，执行入口的开始前拒绝保留。检查：`dotnet build MFAAvalonia.Desktop` 0 错误；`PcrProfileSwitch.Tests --axis-only` 轴执行契约 165、配置库 96、页面 144、通知 14 项通过（页面检查新增“下拉只有 1／2 倍速”“标签垂直居中”与“旧 4x 载入为 2”三项），渲染的 `axis-view.png` 目视确认对齐；按玩家要求只做针对性轴检查，未跑全量 public／GUI 套件。

2026-11-30 打轴器运行目录与报告骨架迁出日常模块（结构整理，行为不变；离线验证）：上一轮“摘要文案迁出”之后，`axis_runner.run_owned` 仍把报告写到 `.runtime/supported-daily-work/`、用 `supported_daily._atomic_json` 写盘，并按日常报告骨填 `daily_complete`／`selected_modules`／`rewards_final`，是打轴器执行期最后一条反向依赖。现在：①原子 JSON 写入与路径安全检查（`_atomic_json`／`_plain_file`／`_checked_directory`）迁到新模块 `src/pcr_maa/control_io.py`（`atomic_json`／`plain_file`／`checked_directory`），`supported_daily` 保留同名私有别名，公会战／引航等既有调用方与测试无需改动；②打轴器自持运行目录 `axis_runner.RUN_ROOT`（`.runtime/axis-work/`，与 `supported_daily.CONTROL_ROOT` 平级），`agent_entry` 只在轴请求时用它，其它功能仍写日常目录；③轴报告改为自带骨架 `kind=axis_runner`／`run_id`，不再写日常的三个选择／完成字段；`gui_contract.result_text` 按 `kind` 路由到 `axis_report`，`agent_entry` 的成功判定与失败摘要保留条件对轴改用轴请求判断，不再要求 `daily_complete=False`；④`player_maintenance.export_diagnostics` 同时识别 `supported-daily-work` 与 `axis-work` 两个运行族（显式 `run_id`、entry 的 `report_path`、无 entry 时回退取最新），轴报告的 `axis_runner` 步骤名只在轴报告里接受，完成判定对轴不要求 `daily_complete`。旧 `.runtime/supported-daily-work/` 里的历史运行原样保留，读取规则不变。检查：`tests/test_control_io.py` 新增 5 项；轴契约／执行器／入口与 `test_control_io` 共 362 项、诊断导出及 `gui_contract`／`supported_daily` 控制面 277 项通过；`python -X utf8 -B scripts/verify.py public --jobs 4` 通过（记录 `20261130T113545.120205Z`：10318 passed、458 skipped、512 deselected、0 失败，4 分片墙钟约 11 分钟）。见[打轴器](PCR_AXIS_RUNNER.md)。

2026-11-30 打轴器开始设置（开始页面＋场景，离线功能点验证 + GUI 构建，待实机）：玩家要求在“结束设置”左侧添加开始设置，开始页面分队伍编组页面／魔物详情页面；魔物详情页分训练模式／公会战模拟战／公会战正式战等场景（玩家只实机测试过前两个），并明确正式战“允许尝试执行（风险自负）”。`config/axis-runner/library.json` 新增页面级 `start_page`（`boss_detail`／`formation`，旧文件缺省 `boss_detail`）与 `start_scene`（`auto`／`training`／`clan_simulation`／`clan_formal`／`training_ground`，旧文件缺省 `auto`），未知值拒绝、新建/重命名/切换/删除保持、切换立即保存，不写轴文档、不参与 `confirmed_for`。执行请求新增两个必填字段并严格校验（`axis_request_start_page_invalid`／`axis_request_start_scene_invalid`，不进摘要）。执行器支持队伍编组页起点（不点“挑战”）、按场景只读核对“行会模式”/“设定为模拟战”标记，不一致时 `axis_runner_start_scene_mismatch` 且不发任何输入；`clan_formal` 跳过模拟战编队门槛，把开始按钮识别扩展为“实战／消耗挑战次数／挑战”后尝试（未实机验证、可能消耗真实挑战次数），识别不到报 `axis_runner_formal_start_unverified` 且不发开战输入。GUI 顶行开始控件位于结束设置左侧，两行说明随选择变化、正式战固定风险提示；页面静态提示、`PcrSelectionSummary` 与前台焦点报错文案同步更新。检查（按玩家要求只跑功能点、未跑全量）：Python 轴契约／执行器／入口三文件 **412 passed**；GUI 两个 `dotnet build` 0 错误，`PcrProfileSwitch.Tests --axis-only` 契约 **222**、配置库 **122**、页面 **165**、通知 **14** 项通过。待实机：队伍编组页起点、各场景核对与不一致停止、正式战开始按钮实际文案/确认框/真实次数消耗。见[打轴器](PCR_AXIS_RUNNER.md)「开始设置」与[第二期记录](PCR_AXIS_RUNNER_STAGE2.md)「开始设置：队伍编组页起点、场景核对与正式战尝试」。

2026-11-28 公开回归支持按测试文件分片并行（`scripts/verify.py public --jobs N`）：`--jobs` 只对 `public` 生效，按 `tests/` 下的 `test_*.py`／`*_test.py` 贪心分片，每个分片有独立的 `--basetemp`、TEMP／LOCALAPPDATA 和 JUnit，仍使用同一 `public_test_policy` 与 `not private_replay` 过滤；全部分片退出码为 0 才记 `passed`，分片日志与 JUnit 合并回 `public-tests.log`／`public-tests.xml`，`result.json` 增加 `public_jobs` 和各分片步骤；默认串行入口不变。分片权重优先取 `.runtime/verification/` 下最新 JUnit 的模块耗时，记录未覆盖的新模块或被 `private_replay` 全过滤的模块按该记录的“秒/字节”速率估算，完全没有记录时退回文件大小；4 分片时最大的单个测试文件仍是墙钟下限。并行第一次运行暴露 `tests/test_source_delivery.py` 依赖其他测试先把 `scripts/` 放进 `sys.path`（单跑即 `ModuleNotFoundError: release_baselines`），已改为自己加入。检查：`tests/test_verify.py` 覆盖分片覆盖全部测试文件、耗时权重、部分记录、并发执行与合并记录、`--jobs` 仅用于 public；`python -X utf8 -B scripts/verify.py public --jobs 4` 通过（记录 `20261128T143246.472996Z`：8411 passed、404 skipped、233 deselected，4 分片墙钟约 10 分 25 秒）。

2026-12-01 黎明界商店与页面等待的卡住恢复（真机）：新增共享原语 `native.bounded`／`run_bounded`／`wait_timeout`／`stall_transcript`／`retry_after_stall`，商店 `_wait_state` 与 `scene.wait_for` 的每次观察改用产品统一单帧预算（20 秒，调用方更短预算和父截止仍优先）；原生派发超时后只有 stop 完成并证明 `idle`、tasker 未被隔离时才重读一帧（只读、不重发输入，最多 1 次，30 秒总预算与业务原因码不变），并输出“阶段=单帧取图超时／原生任务=…／停止后空闲=…”诊断。真实模拟器（MuMu 12、127.0.0.1:16384）实测：识别回调阻塞 3 秒时 1 秒单帧预算超时 3.18 秒、stop idle 后同一 Tasker 读商店页 1.32 秒成功；阻塞 22 秒时 `scene.wait_for` 与商店 `_wait_state` 分别在 22.92 秒／24.09 秒内停止并重读成功，不再以 `purchase_result_unknown` 停止整批。检查：`tests/test_labyrinth_shop_read_stall.py` 5 项、`tests/test_labyrinth_scene_budgets.py` 等商店/场景相关套件通过。

2026-12-01 商店「购买完毕」场景锚点修复（真机）：录得该标题比 1920×1080 参考裁剪低约 3px，模板滑动匹配 NCC 0.796，但原精确同尺寸 ROI `[500,163,280,50]` 只在原点匹配、分数约 0.25，低于 0.7 阈值，场景分类把购买回执判成 `shop`。现将 `SHOP_PURCHASE_COMPLETE_TITLE` 的 ROI 改为可滑动搜索窗口 `[490,153,300,70]`（模板与阈值不变），并同步 `docs/LABYRINTH_SOURCES.json` 中该文件的 sha256；新增 `tests/test_labyrinth_scene_shop_dialog_titles.py` 覆盖搜索窗口、±3px 位移识别、原精确 ROI 复现和商店页不误判。真机购买炼狱战斧 1820、攻击型职能的随机印记 780 后，回执弹窗现由场景识别正确判为 `shop_complete`（默认观察与 `wait_for` 0.40 秒），商店页仍为 `shop`；扣款回商店余额核对（8,035→6,215→5,435）、角色加入弹窗识别与关闭均实测通过。检查：场景/商店相关 457 通过、43 跳过；`tests/data` 已提交的 2026-11-08 商店回执帧（同样存在约 3px 偏移）与用户原始失败帧离线回放也判为 `shop_complete`。

2026-12-01 打轴器保存/切换交互精简（离线验证 + 全量回归）：页面只保留“核对保存”和“还原”两个动作——“核对并保存轴”更名为“核对保存”，“重新载入”改名为“还原”（放弃未保存修改并重读磁盘上的配置与开始／结束设置），删除“暂存草稿”按钮及其静默自动暂存路径（`SaveDraftBeforeSwitch` 删除）。切换配置、新建配置或打开导入弹窗前，如果当前编辑有未保存的修改，会弹窗询问“核对保存并继续／不保存并继续／取消”：保存走核对，轴不完整时保存失败并留在弹窗；选择不保存则丢弃内存修改，磁盘上已有的确认状态不变。导入仍立即写入本机配置（新建或覆盖），只是保持未核对，因此导入弹窗、轴卡和文档里残留的“草稿”措辞一并移除。检查：`PcrProfileSwitch.Tests --axis-only` 轴执行契约 222、配置库 122、页面 179（新增操作栏只有“核对保存／还原”和切换询问的取消、不保存、保存、保存失败四组用例）、轴文件 54、通知 14 项通过；`python -X utf8 -B scripts/verify.py all` 通过（记录 `20261201T143712.780797Z`：public 10378 passed、458 skipped、512 deselected，GUI 全部构建与套件通过，含 profile switch 275、Agent shutdown 56；本机需使用文档规定的 CPython，venv 启动器的 Python 作为子进程会让 Agent TCP 归属检查误判）。已合并当前 `upstream/main`。见[打轴器](PCR_AXIS_RUNNER.md)。

2026-12-05 打轴器正式战编队校验加固（离线验证，待实机）：Owner 复核指出 `clan_formal` 把“读不到模拟战标记”当成正式战证据，两个入口都可能先清空/重编队再在开战按钮处停止。现在队伍编组页起点与魔物详情页进入编队后共用一次只读 `_require_formal_formation()`：读到模拟战标记/按钮即按 `axis_runner_start_scene_mismatch:clan_formal:clan_simulation` 停止；只有读到正式战开始按钮（`FORMAL_START_LABEL`）才继续，其它情况（只识别到通用编队页、标记读取失败）以 `axis_runner_start_scene_unverified:clan_formal:unknown` 在改队前停止且不发任何输入；报告文案同步。检查：`tests/test_axis_runner.py` 新增两入口“只有通用编队页证据”用例，轴契约/执行器/入口/诊断导出 447 passed；原“未知标记仍继续”的用例改为必须读到正式战证据。待实机：真正式战编队需能在改队前读到正式战开始按钮；若空编队/特定状态不显示该按钮会 fail-closed 停止，需实机确认按钮可见性。

## 日常核销证据的保留

深渊和深域的维护核销会在写入终态前，将步骤报告、关联截图和原生日志一起保存到对应账本的 `result-evidence` 目录。文件按内容摘要命名，写入后刷盘；读取副本时继续核对摘要。普通 `debug` 日志和截图可以过期清理，账本及其证据目录应随私有数据保留。

历史记录和当前操作分别校验。账本顺序、前缀摘要、终态绑定和未知操作保护始终有效；当天已核销记录缺少证据时仍停止。只有早于当前游戏日的已核销记录，在原附件和长期副本均缺失时，才记录 `historical_evidence_unavailable` 并继续读取当前画面。可用附件内容变化、非法路径或恢复清单损坏仍停止，不归入附件缺失。完整历史审计仍要求全部证据，缺失文件不视为已恢复。

继续执行还须通过当前游戏日、活动身份、当前次数、报价和最终确认检查。新一期测试应覆盖旧附件缺失、当前画面读取失败、同日再次消费、旧操作仍为 `in_flight` 和证据篡改；不能靠删除账本或补成功状态恢复。

## 本地检查

开发期间先运行专项测试和必要构建。合并前按仓库规则运行回归，正式发布按本页的发布流程验收。[测试执行约束](TESTING_POLICY.md)

使用完整的 **CPython 3.13**（CI 为 3.13.16）和 `global.json` 固定的 .NET SDK。Python 开发依赖按 `requirements-dev.txt` 校验哈希安装；GUI 依赖预先准备到本地 NuGet 缓存。不要使用玩家的嵌入式 Python 做完整开发测试，它可能缺少 `venv` 或忽略子进程的 `PYTHONPATH`。首次准备环境（Python 与 .NET SDK 安装、NuGet 缓存、GUI 本地启动）见[本地开发环境初始化](DEVELOPMENT_SETUP.md)。

统一入口为 `scripts/verify.py`，默认执行公开 Python 回归：

```powershell
python -X utf8 -B scripts/verify.py public
python -X utf8 -B scripts/verify.py public --jobs 4
python -X utf8 -B scripts/verify.py gui
python -X utf8 -B scripts/verify.py all
```

- `public` 使用 `scripts.public_test_policy`，明确排除 `private_replay`，不要求 .NET。
- `gui` 校验 SDK 精确版本，依次离线锁定恢复、Release 构建桌面程序，运行 `PcrUpdate.Tests`、`PcrProfileSwitch.Tests`（包括 owner 契约）、`PcrLabyrinthCredentials.Tests`、`PcrLabyrinthAccounts.Tests` 和 `PcrLabyrinthRatings.Tests`。后两组覆盖账号迁移、隔离保存及评分窗口。每组检查使用的 Core 哈希必须与桌面构建一致。
- `all` 执行上述两组；前置条件或任一步失败就停止并返回非零退出码。`passed` 只表示所选范围的命令成功，不把跳过、未选中或缺失的私有回放计作通过。

`public` 是全量公开回归（本机最近记录约 33 分钟），入口刻意清除 `PYTEST_ADDOPTS`、不接受收窄参数，提交前必须跑完整一组。开发时可先按模块直接运行 pytest 取得快速反馈，再跑全量入口：

```powershell
python -X utf8 -B -m pytest tests/test_axis_runner.py tests/test_axis_agent_entry.py -q
python -X utf8 -B -m pytest tests/test_axis_runner.py -k "log or form_team" -q
python -X utf8 -B -m pytest tests/test_axis_runner.py::test_form_team_reuses_a_matching_team -q
```

`pyproject.toml` 的 pytest 配置已把 `src` 放进 `pythonpath`，可以直接按文件、`-k` 关键字或节点选择。这些窄范围结果只作开发反馈，不产生 `verify.py` 的整组记录，也不能代替全量 `passed` 结论；涉及 `private_replay` 标记的模块按全量入口的同一过滤运行。GUI 的轴执行契约另有 `PcrProfileSwitch.Tests --axis-only`（`verify.py gui` 会附带运行该模式）。

公开回归也支持按测试文件分片并行，用于缩短本地全量等待：`python -X utf8 -B scripts/verify.py public --jobs 4`。`--jobs N` 只对 `public` 生效：按 `tests/` 下的 `test_*.py`／`*_test.py` 做贪心分片（单个文件不会拆到两个进程），每个分片有独立的 `--basetemp`、TEMP／LOCALAPPDATA 和 JUnit，仍使用同一 `public_test_policy` 与 `not private_replay` 过滤；全部分片退出码为 0 才记 `passed`，分片日志与 JUnit 合并回 `public-tests.log`／`public-tests.xml`，`result.json` 记录 `public_jobs` 和各分片步骤。分片权重优先使用 `.runtime/verification/` 下最新 JUnit 的模块耗时，记录未覆盖的新模块或被 `private_replay` 全过滤的模块按该记录的“秒/字节”速率估算，完全没有记录时才退回文件大小。墙钟下限是最大的单个测试文件。默认 `--jobs 1` 仍是串行全量，发布记录以完整通过为准；并行不改变测试集合与过滤，只改变执行方式。

入口固定使用所在 checkout 作为源码根目录，不依赖调用方当前目录。通过 `--dotnet` 指定 SDK 可执行文件，通过 `--nuget-cache` 指定已有包缓存；不指定时分别使用 PATH 和 `NUGET_PACKAGES`（未设置则为用户 `.nuget/packages`）。入口不安装依赖、不联网恢复、不打包、不连接设备、不复制到玩家安装。缺依赖时先按锁文件单独准备环境，再重新运行。

Linux 上可运行 `public` 范围，但涉及 Windows 平台边界的用例会失败或跳过，结果不能作为发行证据；`gui` 范围明确要求 Windows（含当前用户 DPAPI）。仅需在 Linux 上预览或调整界面时，使用 `scripts/linux-gui-dev.sh` 构建 `linux-x64` 预览程序，步骤见[本地开发环境初始化](DEVELOPMENT_SETUP.md)第 8 节。该预览不启动 Agent、不连接设备，也不能替代本节的 GUI 检查和 Windows CI。

每次运行的命令、退出码、日志、公开测试 XML 和 `result.json` 保存在 `.runtime/verification/<UTC时间>/`；入口创建的合成配置和临时环境也在该目录；现有 Python 夹具仍复用 `.runtime/confirmation-timing-work` 保存原生日志和部分临时文件。GUI 编译产物使用源码工程已忽略的 `bin/obj`。凭据检查需要当前 Windows 用户的 DPAPI，使用合成凭据；若运行权限环境不支持 DPAPI，保留失败日志并在正常用户上下文重跑，不能标成通过。

启动边界测试调用真实 RequestStartAsync 和 Toggle 停止入口，覆盖映射读取期间的停止、设备/配置切换阻止、目标或配置漂移拒绝、取消后重启；断言控制器、Agent 和授权均未创建。它使用合成显示信息与配置，不覆盖已运行任务的后台 StopInternal 清理。

连接回归调用真实 ConnectPcrAdb 和 StopTask，使用合成 MaaCustomController 阻塞连接、首帧和旧预览清理。测试覆盖停止后的迟到返回、重复停止、超时、清理阻塞或异常、渲染等待、直接启动拒绝和后续重连。日志回归通过实际导出入口验证超过旧分卷阈值仍只生成一个 ZIP，并逐项核对包内字节。轮换回归调用真实界面日志入口，覆盖 64 MiB 阈值、重启后的轮换和两份保留上限；导出并发互斥及原分卷底层的文件保护检查继续保留。

测试禁止发现或构造真实 ADB 控制器。GUI 构建、离线契约检查和真实游戏验收是不同证据。此入口覆盖前两者；发行候选、内置运行时检查和实机验收仍按 [Windows 检查工作流](../.github/workflows/ci.yml) 及发行流程执行。

## 多 worktree 并行开发与 GUI 核对

同一台机器可以同时检出多个 worktree。每个 worktree 的 `gui\MFAAvalonia\bin\x64\Release` 都是独立的程序目录，配置、日志和 `pcr-alpha-v1` 都落在各自目录，不会覆盖 main 或其他 worktree 的账号与设置。开发模式下窗口标题和可见标题栏会追加 ` · <分支名>`；没有可读分支时使用 HEAD 短提交号或 checkout 目录名，因此 main 与各 worktree 的窗口可以直接区分。

### 首次准备 worktree 程序目录

在 **worktree 根目录**执行：

```powershell
$root = (Get-Location).Path
$app = Join-Path $root 'gui\MFAAvalonia\bin\x64\Release'
Set-Content (Join-Path $app 'pcr-repository.txt') $root -NoNewline
Copy-Item (Join-Path $root 'interface.json') (Join-Path $app 'interface.json') -Force
if (-not (Test-Path (Join-Path $app 'assets'))) {
    New-Item -ItemType Junction -Path (Join-Path $app 'assets') -Target (Join-Path $root 'assets') | Out-Null
}
```

`pcr-repository.txt` 决定开发模式读取哪个 checkout；`interface.json` 提供任务列表；`assets` junction 让 worktree 实时使用自己的资源。不要从 main 复制 `config`、`pcr-alpha-v1` 或 `logs`，否则会串用账号、策略和日志。

### 构建与启动

```powershell
dotnet build gui\MFAAvalonia\MFAAvalonia.Desktop\MFAAvalonia.Desktop.csproj -c Release -r win-x64 -p:Platform=x64 -p:UsedAvaloniaProducts= --no-restore
if ($LASTEXITCODE -ne 0) { throw 'GUI 编译失败。' }
if ((Test-Path 'runtime/python/python.exe') -or (Test-Path '.venv/Scripts/python.exe')) {
    python -X utf8 -B scripts\prepare_dev_native.py
    if ($LASTEXITCODE -ne 0) { throw 'GUI 的 MaaFramework 原生库准备失败。' }
}
Start-Process (Join-Path $app 'MFAAvalonia.exe')
```

成功时标题形如 `MFA 任务管理器 Maa-PCR（开发模式） | ... · <分支名>`。编译前先关闭当前 checkout 的 GUI，否则 DLL 被占用。

### 人工验证窗口（WebView2）

黎明界登录需要人工完成官方极验时，程序在主窗口内嵌 WebView2 显示一次性验证页；开发模式同样依赖系统安装的 WebView2 Evergreen 运行时（不随程序分发，仓库只用 NuGet 的 `Microsoft.Web.WebView2` 托管/loader 组件）。

- 内嵌窗口的用户数据目录按顺序选择：`%LOCALAPPDATA%\MaaPCR-WebView2` → `%TEMP%\MaaPCR-WebView2` → `<程序目录>\temp\WebView2`。用计划任务、代理终端或重定向 TEMP 的方式启动时，进程拿到的临时目录可能不可写，导致 WebView2 环境创建失败；上面的顺序会跳过这类目录。
- 内嵌窗口仍失败时如实回退系统浏览器，并在软件内的回退卡片上保留「在浏览器中打开」「复制验证链接」按钮；验证链接只在玩家主动点击复制时写入剪贴板，后台回退不写剪贴板。
- 日志出现 `软件内人工验证窗口不可用（阶段 …，异常类型）` 时按阶段排查：`window`=主窗口/原生句柄、`environment`=WebView2 运行时或用户数据目录、`controller`=原生子窗口创建、`show`=遮罩层显示。缺少 Evergreen 运行时只能安装运行时或走浏览器回退。
- 核对内嵌窗口时建议从资源管理器双击 Release 目录的 `MFAAvalonia.exe`（正常用户上下文），而不是从计划任务/受限终端启动；两种方式都能跑业务，但前者更接近玩家双击启动的环境。

### 并行运行限制

- 普通模式有单实例互斥锁 `PCRAlphaV1.FixedDeviceOwner`，同一 Windows 用户会话只能有一个完整 GUI；启动第二个会直接退出、不显示窗口。需要切换 worktree 时，先在正在运行的窗口中停止任务并正常关闭，再启动另一个。不要强杀正在执行任务的实例。
- 只想并行核对**设置界面**（不改 main、不跑任务）时，可用零设备的设置隔离诊断模式：
  1. 把 worktree 的 Release 输出复制到 `<worktree>\.runtime\player-win32-20260929\count-restore-fix\formal-settings\app`，再把 `assets` 作为真实目录复制进去（不能是 junction）；该目录树及其所有父目录都不能含 reparse point。
  2. 确保 app 目录有指向 worktree 根目录的 `pcr-repository.txt` 和 `interface.json`。
  3. 在 app 目录写入 `player-settings.ready`，内容严格为 `PCR PLAYER SETTINGS COUNT RESTORE WIN32 ONLY` 加一个 LF，不能带 CRLF 或 BOM。
  4. 启动：`dotnet <app>\MFAAvalonia.dll --pcr-settings-diagnostic`。该模式使用独立互斥锁 `PCRAlphaV1.PlayerSettingsDiagnostic`，可以和 main 同时运行；标题会追加 `— PCR 玩家设置隔离验收（零设备）`，只能编辑设置，不能开始任务，同一时间只允许一个诊断窗口。
  5. 检查完成后关闭窗口；隔离副本只用于界面核对，可随时删除。

  ```powershell
  $app = Join-Path (Get-Location) '.runtime\player-win32-20260929\count-restore-fix\formal-settings\app'
  robocopy 'gui\MFAAvalonia\bin\x64\Release' $app /E /XJ /NFL /NDL /NJH /NJS /NP
  robocopy 'assets' (Join-Path $app 'assets') /E /XJ /NFL /NDL /NJH /NJS /NP
  [IO.File]::WriteAllText((Join-Path $app 'player-settings.ready'),
      "PCR PLAYER SETTINGS COUNT RESTORE WIN32 ONLY`n", [Text.UTF8Encoding]::new($false))
  ```
- 不要同时在两个窗口对同一模拟器执行任务；ADB、控制器和 Agent 会话不属于并行开发支持范围。
- 仅核对 GUI 不需要 worktree 的 `.venv`；要从 worktree 真正跑任务，先按[本地开发环境初始化](DEVELOPMENT_SETUP.md)为该 worktree 准备 Python 环境，并确认没有其他实例占用同一设备。

## 性能与场景验收

性能分析复用 `src/pcr_maa/labyrinth/timing.py` 的 `Timings` 和 `PcrCapturePerformance` 报告。分别记录启动、连接准备、识别和任务执行耗时，在同一设备、相同设置与相近任务量下比较。至少收集 3 组可比样本再报告整体提速，注明冷启动或预热条件，保留慢样本。局部识别或缓存耗时不能换算成整局提速；不为取证新增常驻监控、轮询抓屏或全目录扫描。

近期识别故障优先保留修复所需且获准使用的脱敏原图和路线，补能在旧代码上失败的回归。真实使用验收关注触发场景、完整后继及新增失败；未变更的已通过检查不无故重跑。反馈内容见[贡献与反馈](../CONTRIBUTING.md)。

公会战的首个真实验收目标为：已核对的纯 AUTO 作业完成一次模拟，读到实际伤害并返回。随后分别验收正式出刀和补偿。页面整理、离线业务测试和三刀预设均不能证明真实执行可用；游戏操作仍须在明确授权的验收阶段进行。

## R58 识别、导出与版本显示边界

开局及奖励共用加入读回，原生任务、头像和姓名证据由上层同步核验。冷 OCR 在 Owner 登录和业务前准备，原 3 秒业务预算保持；Stop、超时及失败均不继续登录。规范失败证据导出只生成脱敏副本。具体实现、保存帧与压力边界见 [OCR 稳定性](OCR_STABILITY.md)。

标题与更新显示统一读取实际安装清单。发布测试应在精确候选包与隔离升级后确认新版本显示，不能仅检查 interface.json 的旧资源字段或本地编译 DLL。日常／黎明界日志按档案提供选项，全部导出继续保持文件白名单和未知记录。

## R57 整合与修复边界（历史）

本版保留 PR #3 的贡献历史，增加黎明界脱敏业务日志和五公会预置队伍界面。选人先判断是否已选：已选旧 ID 和占位项允许移除，未选占位项禁止新增。三个槽位逐项绑定移除命令；旧 `opening_rosters` 格式、未知 ID 和多候选顺序保持，全部清空后使用默认方案。占位项标为“未列入预置名单”。

普通日志目录与黎明界业务目录分别传入占用统计和导出入口，普通占用继续包含诊断截图，业务账本完整导出，链接路径继续拒绝。开发启动脚本在写入、构建及启动前检查当前 checkout 的准确程序路径；当前实例运行中或路径不可读时停止，不提权、不强杀，`-NoBuild` 同样检查。

回归覆盖有效旧 ID `1801`、未知 ID、旧候选顺序、图鉴缺失、移除后保存重载、清空恢复默认，以及虚构进程和分离日志目录。公开回归、桌面构建和离线 GUI 契约必须绑定最终源码及 CI 载荷；原生检查限时运行并确认释放后以 0 退出。本轮不操作真实安装、账号、设备或游戏。

## R56 测试修复边界（历史）

导出窗口与“关于”页共用单包导出入口，一次只写入用户选定的 ZIP。界面日志沿用 Serilog 按天分文件，单份达到 64 MiB 时轮换，最多保留两份（含当前文件）。约 128 MiB 是正常界面日志的容量规模，不是整个程序的硬上限；单条超长记录、占用导致无法删除的旧文件及独立运行记录不受这个估算保证。

取消一键清理及应用额外的按天清理。发行包由 `requirements-runtime.lock` 统一锁定 Python 和 GUI 使用的 MaaFramework 运行库；开发 GUI 的 `Maa.Framework.Runtimes`、各 `packages.lock.json` 都必须与该锁文件一致，否则 Agent 与客户端协议不匹配（`tests/test_gui_dependency_pins.py` 校验）。运行库自带日志轮换及初始化时的过期文件清理。日志规则须以最终包的原生 DLL 在隔离目录中验证。应用保留 `.runtime` 下的历史运行目录、业务账本和检查点。日志占用统计包含 `debug/on_error` 和 `debug/vision` 图片。长期排错材料需提前导出。

已有实例配置读取失败或不是 JSON 对象时，加载直接报错，保留原文件；只有文件确实不存在时才允许创建空配置。全局配置损坏时，保存和删除报告错误并保留原字节；有效配置改用已有原子写入逻辑，避免中途写断。原配置修好或占用解除后可重新加载。

Python 和 GUI 的 OCR 取证锁由操作系统持有，进程退出后自动释放。锁文件保留在原处，因此看到 `.quota-lock` 不代表仍被占用。活跃写入仍互斥，截图配额、业务输入和未知结果不重发规则保持。

回归使用合成配置、凭据字段和运行记录，覆盖文件占用、损坏 JSON、正常恢复、原子替换失败，以及子进程在持锁时直接退出。它们不替代真实设备、真实账号或游戏验收。

## R55 修复边界（历史）

黎明界导航记录同时写入相同的 `enter_id` 和 `protocol_enter_id`，恢复逻辑兼容旧字段。只有明确列出的纯客户端导航允许局号为 0；消费和协议创建后的 Stop/Start 仍要求正局号。冲突、缺失或非法字段继续阻断。程序先认证并核对同账号、同设备的服务器状态，再按原策略处理旧局；历史未知记录保留原字段和未知结果，不补成功，不重发旧操作。

日志分卷导出先检查全部目标，再独占创建新文件。同名文件或目录会使本次导出失败。Windows 导出期间持有新文件句柄，失败时只标记本次确实新建的文件删除，避免按路径误删外部替换文件。

连接与首帧准备的界面等待预算为 30 秒。停止或超时只取消等待和后续工作，原生调用没有可用的中断接口。连接会话继续监督原生调用和资源清理，全部完成后才解除隔离；清理结果无法确认时，保留资源和隔离，提示重启软件。旧会话不能发布迟到画面、复用控制器或影响新会话。真实 ADB 卡死和实机资源回收尚未验证。

## 核心职责

- `control_io.py`：各功能运行目录共用的控制面文件原语——原子写 JSON、目录／文件安全检查；不含业务字段、报告结构或设备访问，运行根目录与报告内容仍由各功能自持。
- `schedule_onekey.py`：公开入口、当前会话观察、输入守卫与原子账本生命周期。
- `onekey_page.py`：同帧页面识别、行与设置标签、一次性输入守卫；日期校验继续使用调度模块的同一历史上下文。旧模块的类与常量导入保持兼容。
- `onekey_flow.py`：九行清点及正常日程后继顺序；只通过调用方的受保护 `send` 执行。
- `schedule_recovery.py`：历史未知状态、受限结果关闭、新周期证明；不把旧未知改成已结算。
- `PcrAlphaOwner.cs`：唯一启动 owner 与权限生命周期。
- `PcrAlphaOwner.Session.cs`：同一 owner 内的会话与子进程协议；保留原锁和释放顺序。
- `PcrStartConsent.cs`：本次启动许可的数据与校验；不创建控制器或派发输入。当前界面继续使用原有配置控件，移除的两个旧私有弹窗没有调用入口。
- `PcrPreviewConnection.cs`：独立连接的原生调用、取消和资源所有权；原生调用或清理未完成时持续隔离。

重构保持公开入口、错误码、等待预算、阈值、账本格式和停止/未知结果不重发语义。先运行受影响的错误、停止、重复启动与恢复反例，再运行公开回归和 GUI 契约检查。
