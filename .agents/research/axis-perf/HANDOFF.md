# 打轴器性能调研 · 收尾交接（2026-11-23 夜）

> 用途：明天继续。调研已完成；P0 代码改动在**当前 worktree 未提交**。本文件只记录状态与下一步，不改任何已跟踪文件。

## 1. 已完成

### 调研（全部在 `.agents/research/axis-perf/`）
- `REPORT.md`：总报告（瓶颈实测、P0/P1/P2 方案、倍速可行性、验收与 owner 决策点）
- `readchain/README.md` + `bench_readchain.py`：tick 读链离线基准（DebugMode A/B、廉价读原型；可复现）
- `platform.md`：MaaFramework 5.16.1 / GUI Owner 能力矩阵与重构候选
- `timing.md` + `timing-sim/`：时钟模型、2x/4x 可行性仿真、验收判据
- `capture-options.md`：ADB 截图 200ms 拆解与后端排名（EmulatorExtras 唯一量级候选、源分辨率已 720p、AB 协议）
- `scrcpy-options.md`：scrcpy/pyscrcpy 调研（结论：不作为通用替代；pyscrcpy 在 Python 3.13 装不上；静屏不产帧是硬伤；有损监测若要做先 AB Maa MinicapStream）
- `lead/`：真实 GUI 日志解析（`gui-owner-timeline.json`）与离线基准原始数据
- `scrcpy-sim/lossy_sim.py` + `lossy_sim.json`：有损帧对页面/槽/AUTO/时钟 OCR 的敏感性仿真

### 代码（P0，工作树未提交，6 个文件）
- `src/pcr_maa/native.py`：`JOB_POLL_SECONDS=.005`，`native.run` 作业完成轮询 50ms→5ms（保留 deadline/stop 检查）
- `src/pcr_maa/axis_runner_native.py`：`MONITOR_SLEEP` 50ms→5ms；战斗 tick 页面标签改本地同模板匹配 `AxisCharacters._battle_page`（每 tick 少一次嵌套原生识别）
- `tests/test_axis_runner.py`：新增 20 张校准样本的本地页标签一致性回归
- `docs/PCR_AXIS_RUNNER_STAGE2.md` / `PCR_AXIS_RUNNER.md` / `DEVELOPMENT.md`：记录本轮改动与「待实机复验」
- 离线实测：tick 非截图部分 51.4→29.5ms（DebugMode off）、152.8→80.6ms（DebugMode on）；预计 dev tick ~215–225ms（原 ~250ms）
- 回归：`pytest -p scripts.public_test_policy -m "not private_replay"` = **8037 passed / 404 skipped / 215 deselected，exit 0**（用 `.venv`；`scripts/verify.py public` 入口要求非 venv CPython 3.13.16，本机未安装）

## 2. 未完成 / 待决定（明天按顺序）

1. **审阅并提交 P0**：`git diff` 6 个文件；确认后 commit/PR（当前分支 `dsh-39d9fdd9-369b`）。
2. **P0 实机复验**（必须）：dev 1x／dev 2x／GUI Owner 2x 各跑一次完整轴（含 BOSS 行、同秒链、失败现场），之后才能更新文档里的「待实机复验」。
3. **只读 AB（设备侧，需要用户授权/时间窗）**：
   - P0 优先：**Maa MinicapStream** 第二只读 controller（`screencap_methods=32`、`input=None`），重点测暂停菜单静止 30s / cut-in 冻结 10s 是否 2s 超时返回旧帧（scrcpy/minicap 的"静屏不产帧"是这类方案的核心风险）。
   - P1：**EmulatorExtras** 只读诊断 AB（MuMu 正解，10–40ms 无损预期；需 owner 资格门决策）。
   - P2（条件）：scrcpy 外部进程旁路（用 **MYScrcpy** 而非 pyscrcpy；`send_frame_meta=true` 拿 PTS、读侧超时 fail-closed）——仅当 MinicapStream/EmulatorExtras 都不满足且接受有损监测帧。
4. **GUI Owner 路径 P1-1**：轴场景关闭/限定 `PcrOcrDiagnostics`+DebugMode（C# 侧，需 owner 政策豁免；离线预期每 tick −96~102ms）。
5. **owner 决策清单**：轴是否豁免 DebugMode/OCR 取证政策；是否允许监测期回调内长循环；BOSS 行是否接受"≤1 游戏秒迟到"；4x 是否进路线图；有损监测帧证据口径。

## 3. 环境注意

- GUI 的运行日志在 `gui/MFAAvalonia/bin/x64/Release/debug/maafw*.log`（非跟踪；可离线解析截图/识别/反向 RPC 耗时）。
- 本机无 ffmpeg/openh264，PyPI 下载被限速 → 无法离线编码真 H.264；真码流验证建议实机 `scrcpy --record`（只读）后离线比对。
- `.venv` = CPython 3.13.16 + maafw 5.16.1（无 av/adbutils，未安装任何新依赖；`scrcpy-sim/pylibs` 为空）。
- 无后台任务/终端会话遗留；调研期间未连接设备、未发输入、未改已跟踪文件以外的生产文件（P0 改动是唯一已跟踪文件变更，未提交）。
