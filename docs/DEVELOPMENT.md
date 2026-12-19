# 开发与验证

在包含 `pyproject.toml`、`src/`、`gui/` 和 `.github/` 的 Git checkout 根目录工作；所有命令的工作目录均为该目录。不要在安装目录开发，也不要把不同历史源码树的文件直接覆盖到一起。

## 正式发布验收

在 `pyproject.toml` 的 `[project].version` 中设置版本，例如 `0.3.0`。将 README 的第一个二级标题和更新记录首条标题写成 `## v0.3.0`。在 `CHANGELOG.md` 中说明玩家能感知的变化、升级步骤和已知限制。发布工作流提取这一节生成 GitHub Release 说明，正文链接使用完整 URL。

发布前，用上一正式版的独立安装分别测试增量包和完整包，核对数据保留和回滚结果。将验收过的 CI 候选包记录在 `delivery/acceptance.json`，再推送正式标签。GitHub Actions 接手后本机即可关机，云端检查通过后会自动发布。

### 常规发布后的核对

1. GitHub Releases 的最新稳定版标签、发布说明和仓库首页显示的版本均与本次发布一致。
2. `SHA256SUMS.txt` 列出的附件齐全，GitHub 显示的附件 SHA-256 与清单一致。
3. 从公开的 `releases/latest/download/update-index.json` 读取更新索引，用上一正式版的安装清单核对选包结果。目标版本应为本次发布，选中的应是从上一正式版升级的增量包。

以上三项通过即完成常规核对。只有更新器、打包逻辑或下载流程有改动，或者玩家反馈升级失败时，才用上一正式版的独立安装从公开入口完整升级一次，验证下载、安装、重启和数据保留。

## 版本与发布边界

从 v0.3.0 起，只维护语义版本号。稳定标签使用 `v` 加三段十进制整数，每段范围为 0 到 999，不带多余的前导零。MFAAvalonia 的 2.16.x 仍是上游 GUI 组件版本。

旧客户端读取的 `revision` 和 `base_revision` 仍写入更新清单和补丁。新版本的兼容值按 `(主版本 × 1000 + 次版本) × 1000 + 修订版本` 自动计算。旧版沿用原始清单，不能给旧版本套用这个公式。构建、检查更新和安装时都要核对新旧版本及清单。不要手填或单独递增兼容值。

- `scripts/build_release.py --release-baseline` 从项目版本确定目标。构建和封版共用 `scripts/release_baselines.py` 中固定的补丁基线。
- 离线构建使用 `--wheelhouse` 时，目录中需包含全部哈希锁定 wheel（包括 pcr-data release wheel）；缺失会明确失败，不会悄悄联网。
- 增量包只面向已发布且清单完全匹配的稳定版。v0.3.0 的基线为 v0.2.23。v0.2.24 仅有源码标签。v0.3.1 的基线为 v0.3.0。下次升级时，将上一正式版的清单原件放入 `delivery/baselines/<标签>-package-manifest.json`，在 `PUBLISHED_MANIFESTS` 中记录标签及该文件的 SHA-256。
- 候选未通过验收前不要改写 `delivery/acceptance.json`。新记录由版本推导兼容值，须绑定已验的 CI 提交和实际载荷。源码或载荷发生变化时，重新核对受影响的项目。
- 已发布范围见 [发布说明](RELEASE_STATUS.md)，历史记录保留当时的版本，不批量替换。

R67 整合半截卡片、开局衔接修复和全部 11 组上游功能。新包绑定本版 CI 和升级验收；已有真实游戏验证边界保持，旧验收和跳过项不能代替本版结果。

## R63 时期整合范围（历史，2026-10-22）

> 现行状态以 README 的“功能与验证范围”和[公会战分项验收](CLAN_ACCEPTANCE.md)为准。本节保留 R63 当时的边界，其中“正式出刀和补偿生产入口继续关闭”已不再成立。

2026-10-22 的公会战候选已接入当前主线源码，保留 R62 启动、更新器与极难节点修复，以及 R63 运行反馈、目标摘要和保存状态。界面入口显示“公会战”，内部配置标识仍为 `pcr-agent-v1`。作业和图片首次进入或展开时才加载，切页复用已有控件。

本次发行验证使用离线夹具和隔离安装，不覆盖现用 R63 测试版或操作游戏。真实校准清单仍为空，单次模拟在执行前停止，正式出刀和补偿生产入口继续关闭。当前操作流程与待验范围见[公会战作业](PCR_AGENT_CLAN.md)。

## 当前整合范围

2026-11-28 公开回归支持按测试文件分片并行（`scripts/verify.py public --jobs N`）：`--jobs` 只对 `public` 生效，按 `tests/` 下的 `test_*.py`／`*_test.py` 贪心分片，每个分片有独立的 `--basetemp`、TEMP／LOCALAPPDATA 和 JUnit，仍使用同一 `public_test_policy` 与 `not private_replay` 过滤；全部分片退出码为 0 才记 `passed`，分片日志与 JUnit 合并回 `public-tests.log`／`public-tests.xml`，`result.json` 增加 `public_jobs` 和各分片步骤；默认串行入口不变。分片权重优先取 `.runtime/verification/` 下最新 JUnit 的模块耗时，记录未覆盖的新模块或被 `private_replay` 全过滤的模块按该记录的“秒/字节”速率估算，完全没有记录时退回文件大小；4 分片时最大的单个测试文件仍是墙钟下限。并行第一次运行暴露 `tests/test_source_delivery.py` 依赖其他测试先把 `scripts/` 放进 `sys.path`（单跑即 `ModuleNotFoundError: release_baselines`），已改为自己加入。检查：`tests/test_verify.py` 覆盖分片覆盖全部测试文件、耗时权重、部分记录、并发执行与合并记录、`--jobs` 仅用于 public；`python -X utf8 -B scripts/verify.py public --jobs 4` 通过（记录 `20261128T143246.472996Z`：8411 passed、404 skipped、233 deselected，4 分片墙钟约 10 分 25 秒）。

2026-12-01 黎明界商店与页面等待的卡住恢复（真机）：新增共享原语 `native.bounded`／`run_bounded`／`wait_timeout`／`stall_transcript`／`retry_after_stall`，商店 `_wait_state` 与 `scene.wait_for` 的每次观察改用产品统一单帧预算（20 秒，调用方更短预算和父截止仍优先）；原生派发超时后只有 stop 完成并证明 `idle`、tasker 未被隔离时才重读一帧（只读、不重发输入，最多 1 次，30 秒总预算与业务原因码不变），并输出“阶段=单帧取图超时／原生任务=…／停止后空闲=…”诊断。真实模拟器（MuMu 12、127.0.0.1:16384）实测：识别回调阻塞 3 秒时 1 秒单帧预算超时 3.18 秒、stop idle 后同一 Tasker 读商店页 1.32 秒成功；阻塞 22 秒时 `scene.wait_for` 与商店 `_wait_state` 分别在 22.92 秒／24.09 秒内停止并重读成功，不再以 `purchase_result_unknown` 停止整批。检查：`tests/test_labyrinth_shop_read_stall.py` 5 项、`tests/test_labyrinth_scene_budgets.py` 等商店/场景相关套件通过。

2026-12-01 商店「购买完毕」场景锚点修复（真机）：录得该标题比 1920×1080 参考裁剪低约 3px，模板滑动匹配 NCC 0.796，但原精确同尺寸 ROI `[500,163,280,50]` 只在原点匹配、分数约 0.25，低于 0.7 阈值，场景分类把购买回执判成 `shop`。现将 `SHOP_PURCHASE_COMPLETE_TITLE` 的 ROI 改为可滑动搜索窗口 `[490,153,300,70]`（模板与阈值不变），并同步 `docs/LABYRINTH_SOURCES.json` 中该文件的 sha256；新增 `tests/test_labyrinth_scene_shop_dialog_titles.py` 覆盖搜索窗口、±3px 位移识别、原精确 ROI 复现和商店页不误判。真机购买炼狱战斧 1820、攻击型职能的随机印记 780 后，回执弹窗现由场景识别正确判为 `shop_complete`（默认观察与 `wait_for` 0.40 秒），商店页仍为 `shop`；扣款回商店余额核对（8,035→6,215→5,435）、角色加入弹窗识别与关闭均实测通过。检查：场景/商店相关 457 通过、43 跳过；`tests/data` 已提交的 2026-11-08 商店回执帧（同样存在约 3px 偏移）与用户原始失败帧离线回放也判为 `shop_complete`。

v0.3.0 整合了 [Cofe 的截图方案](https://github.com/shiwandehongbai/Maa-PCR/pull/113)。[截图方案与验证](CAPTURE_SCHEMES.md)列出各控制器的可用范围、实例核对和重启流程。旧分支的默认屏限制及单独测速数据只适用于当时的实现。

2026-12-05 黎明界地图固定槽位直点（离线验收；实机记录见[可行性文档](LABYRINTH_DIRECT_POSITIONING_FEASIBILITY.md) §10.6）：协议自动跑图原先每个节点至少两次全图 16 模板扫描（目标读取与点击帧各一次），现按协议已知的 `(列内节点数, row)` 从 CN master 行槽表（`map_layout.py`，与 screen 模式共用单一真源）取下一列屏幕槽位，在 ±30px 窗口内用与全图分类器相同的 masked NCC/颜色/激活/类型证据复核；Boss 固定平台槽并以首领名牌 ±40px 局部复核；普通节点 2–7 与 Boss 都覆盖。任何不一致（未激活、类型不符、2 节点同类型成对、槽位越界、非 +1 列、非地图页）都回退原全图 `collect`/`final_boss` + `route_viewport`，读帧页面守卫收窄为 `probe_kinds=('map',)`（`_probe_scope` 仍强制 move_confirmation/battle/team/home），非地图或槽位未命中立即回退全量守卫，点击帧仍保持全量守卫并重新取帧，确认框类型校验和停止原因不变；识别 detail 新增 `scan: fixed_slot|full_scan` 与 `fixed_slot` 槽位证据随原生回执写入账本，用于验收统计。生产默认生效（内部性能改动，无新增玩家设置项），回退本身就是安全阀。检查：新增 `tests/test_labyrinth_fixed_positioning.py` 32 项（15 张真实帧逐格槽位与点击点、未激活拒绝、2 节点歧义回退、局部失败回退、`read_marks` 不触发全图扫描、点击帧换页不点击、Boss 不调用 `final_boss`、非地图页不点击）；全部 `test_labyrinth_*` 3633 passed / 187 skipped；`scripts/verify.py public --jobs 4` 通过（10033 passed / 463 skipped）。同帧离线 A/B：普通节点识别约 6.0–6.5s → 2.5–3.4s，Boss 3.3s → 2.5s；读帧页面确认实测 1113ms → 254–255ms（收窄后每节点 1672–2023ms，较最初 5677–6500ms 约 −70%）；2026-12-05 新采“移动目标确认盖地图”帧（`tests/data/labyrinth-map-move-confirm-20261205.png`）证明窄守卫识别为 `move_confirmation` 而非地图，点击帧继续保留全量守卫。实机：难度 5 两局完整通关（收窄前 `4fa0b475…`、收窄后 `009bdd28…`，各 31 次移动、30 次 `fixed_slot`、1 次回退、0 同类型错节点、31/31 确认框原生成功；2 节点列 `row2`=上/`row1`=下 同时结案）。收窄后按回调模式：`read` 2057→692ms、`read_marks` 2275→923ms、`preview` 2134→2351ms（代码未变，负载波动），每移动识别合计 4409→3274ms；完整记录见该文档 §10.6。1080p 与点击帧页面确认收窄缺口见该文档 §10.7。

2026-12-05 黎明界地图识别共用模块抽取（内部重构，行为不变；验收记录见[可行性文档](LABYRINTH_DIRECT_POSITIONING_FEASIBILITY.md) §10.1.1）：把协议自动跑图的像素分类从 `autoplay.py` 抽成 `labyrinth/node_pixels.py`（`NodePixels`、模板常量与 `_INACTIVE_NODE_SCORE` 原样迁移，`autoplay` 继续重导出；`screen_map_anchor` 改为直接引用分类器）。全图 `collect` 与固定槽位 `verify_slot` 此前是逐行复制的两套候选判定（槽位那套已遗漏全图的 EX 紫轨兜底，并把颜色门固定为 .75），现共用一组原语（`features`／`interior_of`／`masked_ncc`／`anchor_scores`／`colour_score`／`activation_evidence`／`ex_activation`／`semantic_of`／`type_support`）和同一个 `_classify` 策略；固定槽位策略成为显式子集（目标必须 active、底分 .40、颜色 .75、不接受 EX 分数兜底），`final_boss`／`verify_boss_slot` 共用 `map_layout.BOSS_ANCHOR_SPECS` 锚点表。`map_layout.py` 补齐剩余几何单一真源（active/inactive Boss 平台偏移 29/25、Boss 体框 203×141/204×119、由 `ROW_Y` 派生的槽位 y、`COLUMN_PITCH±6` 搜索窗），`screen_map_survey.py`／`screen_map_rails.py` 改为引用，不再硬编码 134/29/25/203×141/570/220。新增 `route_geometry.py` 收敛协议路由不变量（`next_node`／`edge_declared`／`can_move`／`column_nodes`），`route_viewport` 与 `locate_fixed` 不再各自实现“下一节点／同区前向边／同列节点”，各自错误码与回退保持不变。检查：新旧实现差分——20 张已提交 720p 地图/Boss 帧上 `collect`、`final_boss` 输出逐字段一致，2880 次 `verify_slot`、360 次 `verify_boss_slot` 一致；400 组随机协议图与视觉列的 `route_viewport`（含停止原因异常）、600 次 `locate_fixed` 一致。`tests/test_labyrinth_fixed_positioning.py` 新增 13 项“固定槽位只重复全图证据”用例（共 45 项）；`python -X utf8 -B scripts/verify.py public --jobs 4` 通过（记录 `20261205T124702.384097Z`：10046 passed、463 skipped，JUnit failures=0 errors=0，4 分片墙钟 628–731 秒）。抽取后用当前源码完整实跑一局难度 5（账本 `1d0d8715b6144590bfd16624e6ed589e`，`enter_id=14975`，21:05–22:00）：一次通关，31 次移动 = 30 次 `fixed_slot` + 1 次开局回退 `full_scan`，31/31 移动确认原生成功，0 同类型错节点、0 `scene_changed`、0 `map_scroll`；`recognition` 28771 / `page_wait` 2152 / `moving` 31 / `team` 30 / `swipe` 19 与重构前同条件实跑 `009bdd28…` 的 28683 / 2155 / 31 / 30 / 19 持平，玩家 `events.log` 与 `maafw.log` 无错误、异常或 traceback。

2026-12-06 黎明界固定槽位 2 节点同类型列评审修复（P1；复现与修复记录见[可行性文档](LABYRINTH_DIRECT_POSITIONING_FEASIBILITY.md) §10.8）：评审离线回放发现，2 节点列两格同为普通战斗、只有一格通过局部复核时，旧实现会把另一格坐标绑定给协议目标；移动确认框只核对类型，同类型无法纠正这次绑定。现 2 节点列先按协议整列判断目标类型是否唯一（同类型成对直接回退全图拓扑），再只验证与协议 `row` 对应的期望槽（`row2`=上/`row1`=下，2026-12-05 实跑确认），不再“两槽都验、命中唯一即绑定”；读帧/点击帧回退路径不变。按评审方法用已提交 EX 帧合成两格列（清空下一列后贴入上方暗格 inactive + 下方亮格 active，目标设为上方同类型格）：修复前 `locate_fixed` 返回下方格坐标（点击 (639,421)），修复后返回 None，读帧/点击帧均为 `scan=full_scan`、`target_detection_gap`/`target_not_visible`，native 回放不发送点击。检查：`tests/test_labyrinth_fixed_positioning.py` 49 项通过（新增 3 个行身份/离线回放 + 1 个 native 回放用例）；`python -X utf8 -B scripts/verify.py public --jobs 4` 通过（记录 `20261206T030853.769566Z`：10256 passed / 463 skipped，JUnit failures=0 errors=0）。

2026-12-10 黎明界连续自选误报 `role_reward_readback_unknown` 修复（MuMu 12 实机 + 回放）：诊断局 `cf0eb895`（v0.2.15，12-09 12:34）在料理事件选角后点「去邀请」，游戏先弹下一轮空选人页（该批次的「角色加入」弹窗只在最后一次性列出所有受邀角色），旧后继校验要求用头像识别证明“受邀卡已从重排列表消失/同视角的替换卡可信”；该帧 24 格里 3 格未识别且受邀卡落在未识别位置，两条证明都永远不成立，数据连接又把等待预算延到 60 秒，最终以 `role_reward_readback_unknown` 停下——实际邀请已生效，是假失败。修复：共用选人识别（`MaaCharacters`，`page='opening'`）新增左下角「角色 N」计数 OCR（`only_rec`，ROI `[190,628,40,26]`；实测早期局单数字 9 与两位 15/31/33/34 均可读，旧 ROI 会漏掉单数字）；`rewards.choose_free` 的后继判定抽成纯函数 `free_role_successor(current,actual,invited)`，在原有两条结构证明之后增加“角色数 == 邀请前 + 邀请人数”这条与头像识别无关的证据，角色数未涨或新列表仍显示受邀角色时仍停止；免协议识屏路径 `screen_free_roles.reconcile` 的同场景分支同步接入该证据（`observe` 把 `party_count` 放进 view）。接受与拒绝原因写入玩家日志（`黎明界连续选人已确认（角色数 33→34）…`、`黎明界选人后继校验未通过：…`）。实机：2026-12-10 料理事件（随机职能的选择印记×2）同一批次两轮自选，第一轮邀请后直接回到 0/1 选人页（角色 33→34），第二轮邀请后「角色加入」合并列出祈梨（1066）+碧（1040），角色 33→35，生产识别读回角色数正常。诊断帧与实机帧已提交为回放素材（`tests/data/labyrinth-free-role-diagnostic-20261209.png`、`labyrinth-cooking-*.png` 及真实 observation JSON）。检查：新增 `tests/test_labyrinth_free_role_replay.py`（诊断/实机帧页面与计数识别、真实 observation 后继判定：结构通过、模拟未识别替换格时计数通过）；`tests/test_labyrinth_free_role_rounds.py` 增 4 项、`tests/test_screen_free_roles.py` 增 2 项；相关 215 passed / 1 skipped，screen/event/free_role 20 个文件 378 passed / 40 skipped，引用 rewards 的 17 个文件 352 passed / 42 skipped。边界：本轮未跑 GUI 整批账本；`docs/LABYRINTH_SOURCES.json` 未逐文件同步（仓库当前另有若干与本改动无关的文件哈希已漂移，按发布步骤统一处理）。

## 日常核销证据的保留

深渊和深域的维护核销会在写入终态前，将步骤报告、关联截图和原生日志一起保存到对应账本的 `result-evidence` 目录。文件按内容摘要命名，写入后刷盘；读取副本时继续核对摘要。普通 `debug` 日志和截图可以过期清理，账本及其证据目录应随私有数据保留。

历史记录和当前操作分别校验。账本顺序、前缀摘要、终态绑定和未知操作保护始终有效；当天已核销记录缺少证据时仍停止。只有早于当前游戏日的已核销记录，在原附件和长期副本均缺失时，才记录 `historical_evidence_unavailable` 并继续读取当前画面。可用附件内容变化、非法路径或恢复清单损坏仍停止，不归入附件缺失。完整历史审计仍要求全部证据，缺失文件不视为已恢复。

继续执行还须通过当前游戏日、活动身份、当前次数、报价和最终确认检查。新一期测试应覆盖旧附件缺失、当前画面读取失败、同日再次消费、旧操作仍为 `in_flight` 和证据篡改；不能靠删除账本或补成功状态恢复。

## 本地检查

开发期间先运行专项测试和必要构建。合并前按仓库规则运行回归，正式发布按本页的发布流程验收。[测试执行约束](TESTING_POLICY.md)

角色图鉴与头像由客户端初始化，不随仓库或运行包分发。打包程序启动时会自动检查并在弹窗中初始化或更新；源码测试环境不启动 GUI，首次准备环境、切换分支或官方数据库版本变化后，先执行 `python -X utf8 -B scripts/init-character-data.py`（可用 `--data-dir` 复用已有的 pcr-data 缓存；本地已缓存官方数据库与图标时可离线完成），再运行涉及角色识别、编组或评分窗口的测试。初始化失败会保留上一次完整包，不写半成品。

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

新版提供同图回放、原生日志统计和设备对照三种测量方式。命令、指标含义、回退条件和实测范围见[性能验证指南](PERFORMANCE.md)。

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

取消一键清理及应用额外的按天清理。发行包由 `requirements-runtime.lock` 统一锁定 Python 和 GUI 使用的 MaaFramework 运行库。运行库自带日志轮换及初始化时的过期文件清理。日志规则须以最终包的原生 DLL 在隔离目录中验证。应用保留 `.runtime` 下的历史运行目录、业务账本和检查点。日志占用统计包含 `debug/on_error` 和 `debug/vision` 图片。长期排错材料需提前导出。

已有实例配置读取失败或不是 JSON 对象时，加载直接报错，保留原文件；只有文件确实不存在时才允许创建空配置。全局配置损坏时，保存和删除报告错误并保留原字节；有效配置改用已有原子写入逻辑，避免中途写断。原配置修好或占用解除后可重新加载。

Python 和 GUI 的 OCR 取证锁由操作系统持有，进程退出后自动释放。锁文件保留在原处，因此看到 `.quota-lock` 不代表仍被占用。活跃写入仍互斥，截图配额、业务输入和未知结果不重发规则保持。

回归使用合成配置、凭据字段和运行记录，覆盖文件占用、损坏 JSON、正常恢复、原子替换失败，以及子进程在持锁时直接退出。它们不替代真实设备、真实账号或游戏验收。

## R55 修复边界（历史）

黎明界导航记录同时写入相同的 `enter_id` 和 `protocol_enter_id`，恢复逻辑兼容旧字段。只有明确列出的纯客户端导航允许局号为 0；消费和协议创建后的 Stop/Start 仍要求正局号。冲突、缺失或非法字段继续阻断。程序先认证并核对同账号、同设备的服务器状态，再按原策略处理旧局；历史未知记录保留原字段和未知结果，不补成功，不重发旧操作。

日志分卷导出先检查全部目标，再独占创建新文件。同名文件或目录会使本次导出失败。Windows 导出期间持有新文件句柄，失败时只标记本次确实新建的文件删除，避免按路径误删外部替换文件。

连接与首帧准备的界面等待预算为 30 秒。停止或超时只取消等待和后续工作，原生调用没有可用的中断接口。连接会话继续监督原生调用和资源清理，全部完成后才解除隔离；清理结果无法确认时，保留资源和隔离，提示重启软件。旧会话不能发布迟到画面、复用控制器或影响新会话。真实 ADB 卡死和实机资源回收尚未验证。

## 命令行入口

源码环境统一用 `python -X utf8 -B scripts/pcr.py <子命令>`（安装后等价于 `pcr-maa`）。子命令按用途分类：

- **只读检查**：`doctor`（Maa 库/资源/Tasker 离线自检）和 `inspect-image` 只在本地读取，不连接设备；`inspect-daily`、`inspect-preset`、`inspect-schedule`、`navigate-presets` 连接设备做页面读取、菜单导航或有限滚动，均不消费、不领取（`inspect-daily` 的 version 2 配置默认只校验本地，须加 `--observe` 才连接）。
- **只读巡检与本地控制**：`schedule-settings-audit --audit` 显式许可后在设备上打开日程和设置做只读巡检，不会触发一键；`supported-control <summary|stop> --run-id <ID>` 只读本地运行摘要或写协作式停止请求，零设备操作。两者都不消费，也都没有 `--execute`。
- **执行类**：`execute-preset`、`execute-supported`、`event-hard`、`claim-rewards`、`schedule-onekey`、`schedule-house`。默认只做预检：`schedule-onekey` 必须显式 `--execute` 并逐项 `--authorize`，`execute-supported` 没有 `--execute` 时直接安全拒绝，`execute-preset` 与 `event-hard` 还可用 `--preview-confirm` 只走确认页；没有显式授权时会拒绝并提示改用只读命令。
- **日志分析**：`analyze-native-timeline --pid <PID> --start <本地时间> --end <本地时间> <日志...>`，从本地 MaaFramework 日志统计指定进程在时间窗内的阶段耗时，用于定位“哪一步慢”。只读本地文件，不连接设备、不执行游戏操作；`--include-intervals` 额外输出不重叠的毫秒区间。
- **角色数据**：`character-data <init|status>` 初始化或只读查看 `assets/character-pack`（默认仓库根；`--data-dir` 指向 pcr-data 缓存）。与 `scripts/init-character-data.py` 等价，首次测试前需要联网执行一次。

新增或修改子命令时，同时更新本节、`src/pcr_maa/cli.py` 的 `--help` 和对应测试；只写进 CHANGELOG 会让使用者找不到入口。

## 核心职责

- `schedule_onekey.py`：公开入口、当前会话观察、输入守卫与原子账本生命周期。
- `onekey_page.py`：同帧页面识别、行与设置标签、一次性输入守卫；日期校验继续使用调度模块的同一历史上下文。旧模块的类与常量导入保持兼容。
- `onekey_flow.py`：九行清点及正常日程后继顺序；只通过调用方的受保护 `send` 执行。
- `schedule_recovery.py`：历史未知状态、受限结果关闭、新周期证明；不把旧未知改成已结算。
- `PcrAlphaOwner.cs`：唯一启动 owner 与权限生命周期。
- `PcrAlphaOwner.Session.cs`：同一 owner 内的会话与子进程协议；保留原锁和释放顺序。
- `PcrStartConsent.cs`：本次启动许可的数据与校验；不创建控制器或派发输入。当前界面继续使用原有配置控件，移除的两个旧私有弹窗没有调用入口。
- `PcrPreviewConnection.cs`：独立连接的原生调用、取消和资源所有权；原生调用或清理未完成时持续隔离。
- `character/dataset.py`：`assets/character-pack` 的定位、官方库/图标初始化、摘要校验与原子替换；`overrides.json` 保存官方库缺失的别名与元素属性。`character/catalog.py` 只读取初始化后的包。
- `PcrCharacterDataOwner.cs`：启动时自动检查角色数据，缺失或版本过旧时弹出进度窗口并运行 `scripts/init-character-data.py --update --json`，失败保留旧包或给出原因。

重构保持公开入口、错误码、等待预算、阈值、账本格式，以及未知结果不改写为成功、不重放旧会话操作的语义。同局开局撤退的暂时性失败在同一次“开始”的预算内按新会话重试；交接后、不同局和无法核对的记录仍不重发。先运行受影响的错误、停止、重复启动与恢复反例，再运行公开回归和 GUI 契约检查。
