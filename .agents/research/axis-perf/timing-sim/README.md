# axis-perf / timing-sim：监测时钟与采样模型仿真

本目录是 `../timing.md` 的配套仿真与真实数据派生脚本。全部离线运行，不连接设备、不发输入；
只读 `.runtime/axis-stage2` 下的历史产物与 `src/pcr_maa/axis_runner_native.py`。

## 环境

```
D:\Project\maa\Maa-PCR\.venv\Scripts\python.exe
```

在本 worktree 根目录下执行：

```
.venv\Scripts\python.exe .agents\research\axis-perf\timing-sim\analyze_real_data.py
.venv\Scripts\python.exe .agents\research\axis-perf\timing-sim\sim_monitor.py
.venv\Scripts\python.exe .agents\research\axis-perf\timing-sim\sim_clock.py
```

输出写入 `out/`（可重复生成）：

| 文件 | 内容 |
|---|---|
| `out/real_data.md` / `.json` | 由真实运行产物派生的 tick 分布、2x 游戏秒实测、动作链耗时 |
| `out/monitor_results.md` / `.json` | `_monitor_row` 回放仿真：不同 tick 模型/倍速/冻结/噪声下的判定结果 |
| `out/clock_results.md` / `.json` | 采样需求公式与蒙特卡洛：BOSS 精确秒漏判、廉价读边界检测、OCR 成本、外推误差 |

## 脚本说明

- `analyze_real_data.py`：只读分析，不引入任何新数据。
  - A: `.runtime/axis-stage2/probes/*/probe.json`（`probe_ticks.py` 产物）→ tick 分布、
    游戏秒实测（相邻等时钟段间隔/时钟跨越秒数）、cut-in 冻结段。
  - B: `runs/*/report.json`、`gui-*run/report.json` → 已发布的 tick mean/max/slowest。
  - C: `native/*.json` 的 mtime 差 → 暂停菜单动作链各节点真实耗时。
- `sim_monitor.py`：**复用生产代码**的判定逻辑。导入真实
  `pcr_maa.axis_runner_native.NativeAxisRunner._monitor_row`，只模拟 `_poll_tick()`
  （截图+读秒+5 槽+AUTO 的一次读，含 tick 时长分布/慢读/读失败/gauge 闪光）和
  `time.sleep()`。模拟战斗包含：按倍速线性推进的倒计时、UB 释放导致的 cut-in 冻结、
  槽回满、以及更早一次无关的 UB 释放。
- `sim_clock.py`：不依赖生产代码的解析模型，给出 p(秒内无读数) = E[(G-W)⁺]/E[G] 的
  数值表、倍速对读数周期的要求、廉价读（截图+时钟 ROI 哈希）的边界检测率、90 游戏秒
  的完整 OCR 读数成本、单调时钟外推误差。

## 主要假设（报告里逐条标注为估计）

1. 2x 时一个游戏秒 ≈ 500ms 真实时间，按 1000/speed 线性（probe 实测 507ms；另两次
   probe 测得 456ms，见 `out/real_data.md`，属未解释偏差）。
2. cut-in 冻结的动画时长按“游戏时间”恒定，因此真实冻结时长 ∝ 1/倍速（2x 取
   1.5–2.7s 实测范围，按 0.8–1.3 随机缩放）。
3. 无切镜的 UB 从“接近满槽”释放；槽按游戏时间回满（默认 3 游戏秒），相邻两次 UB
   默认间隔 4 游戏秒；另设“连发”压力场景（间隔 2 秒/回满 1.5 秒）。
4. 截图/识别成本来自 lead 提供的本机 GUI Owner 日志（screencap p50 205/p95 256ms、
   时钟 OCR 117ms、AXBattleTick 439ms、AXPage_paused 237ms、单击 70–80ms）与历史
   dev 日志（tick 250–305ms），见报告“事实与证据”。

这些脚本输出的是**模型估计**，不是设备验收数据；真实结论必须以实机为准。
