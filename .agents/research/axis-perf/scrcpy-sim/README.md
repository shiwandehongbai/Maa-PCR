# scrcpy-sim：scrcpy 调研的离线仿真与自写证据

本目录只放**自写的离线分析**与可核对结果，不连设备、不发输入。主报告与逐条证据链接：`../scrcpy-options.md`（§7 公开资料、§8 未确证项）。

## 保留内容（自写、可复现）

- `lossy_sim.py`：打轴器战斗 HUD 读数的有损帧敏感性仿真（4:2:0 色度下采样、JPEG 质量档；PyAV 可用时加 H.264 码率档）。输入是仓库内已校准的战斗样本帧，不联网。
- `lossy_sim.json`：上述仿真的结果（每档的页面标签命中、5 路 UB 槽填充比例最大偏差、AUTO 模板与时钟 OCR 一致性）。
- `evidence/pip-pyscrcpy-py313.txt`：本机 CPython 3.13 下 `pip install --dry-run --only-binary :all: pyscrcpy` 的 ResolutionImpossible 输出（`pyscrcpy 1.0.1 depends on av<11,>=9`，3.13 无对应 av wheel）。

复跑：在仓库根目录用带 cv2/numpy/maafw 的运行时执行 `python -X utf8 -B .agents/research/axis-perf/scrcpy-sim/lossy_sim.py`（需要本地校准样本帧，无网络）。

## 已移出仓库的第三方原件（2026-12-02）

本目录此前随调研提交了 65 个第三方原件。为避免第三方网页、完整上游源码与内嵌服务端的 wheel 进入公开 Git 历史（且 scrcpy 副本没有随附 Apache-2.0 许可文本），这些文件已从仓库删除，只保留固定上游链接：

- `raw/`（64 个文件）—— 已删除：
  - scrcpy 官方文档/源码快照：`scrcpy-README.md`、`scrcpy-doc-*.md`、`scrcpy-FAQ.md`、`scrcpy-SurfaceEncoder-master.java`、`scrcpy-v1.20-*.java`；
  - 第三方客户端源码：`pyscrcpy-*.py`（yixinNB/pyscrcpy）、`scrcpyclient-*.py`（leng-yue/py-scrcpy-client）、`mysc-*.py` 与 `mysc-LICENSE`（me2sy/MYScrcpy）；
  - MaaFramework 源码：`maa-*.cpp`／`maa-*.h`（v5.16.1）；
  - minicap 源码/README：`minicap-*.cpp`、`minicap-README.md`；
  - GitHub issue JSON 与 PyPI 元数据 JSON：`issue-*.json`、`pypi-*.json`；
  - 第三方网页快照：`baas-faq.html`、`csdn-scrcpyclient-av.html`、`bilibili-minicap-scrcpy-latency.html`。
- `wheels/pyscrcpy-1.0.1-py3-none-any.whl` —— 已删除：PyPI 发布物，内含 `scrcpy-server.jar`（服务端 1.20）。

这些材料不是本项目的成果，也不随本仓库分发。需要复核时按下方固定来源自行获取；任何第三方原件都不应再随功能 PR 提交。

## 固定来源与许可

| 上游 | 调研使用的版本/材料 | 许可 | 获取位置 |
|---|---|---|---|
| scrcpy（Genymobile） | v5.0.1 文档、`server/.../SurfaceEncoder.java`、server 0.7MB | Apache-2.0 | https://github.com/Genymobile/scrcpy |
| pyscrcpy（yixinNB） | 1.0.1 wheel、`core.py`、绑定 scrcpy-server 1.20 | MIT | https://pypi.org/project/pyscrcpy/ ；https://github.com/yixinNB/pyscrcpy |
| py-scrcpy-client（leng-yue） | 0.4.7 源码片段、issue/PR | MIT | https://pypi.org/project/scrcpy-client/ ；https://github.com/leng-yue/py-scrcpy-client |
| MYScrcpy（me2sy） | mysc-core 1.0.1、scrcpy 3.3.4 客户端源码 | MIT（LICENSE；GitHub 识别 NOASSERTION） | https://pypi.org/project/mysc-core/ ；https://github.com/me2sy/MYScrcpy |
| minicap（DeviceFarmer） | `minicap.cpp`、README | Apache-2.0 | https://github.com/DeviceFarmer/minicap |
| MaaFramework（MaaXYZ） | v5.16.1 `MinicapStream.cpp`／`ScreencapAgent.cpp`／`MaaDef.h` | LGPL-3.0（仓库 `docs/licenses/MaaFramework-LICENSE.md`） | https://github.com/MaaXYZ/MaaFramework |
| PyAV | 19.0.2 PyPI 元数据 | BSD-3（wheel 内 FFmpeg/x264/x265 许可另计） | https://pypi.org/project/av/ |
| BAAS wiki 等第三方文章 | FAQ 截图速度排序（仅引用结论，不复制原文） | 未审计 | https://baas.wiki/usage_doc/faq.html |

各条结论对应的精确文件/行号 URL 见 `../scrcpy-options.md` §7；本表只固定项目来源与许可，不复制原文。

## 未完成事项（限制说明）

- PyAV（`av` 19.0.2, win_amd64 cp312-abi3, 26.8MB）从 files.pythonhosted 直连下载被限速（13 分钟仅 3.8/26.8MB），**本机离线 H.264 解码基准未完成**；报告中的主机解码成本用 lead 的 JPEG/mp4v 实测作量级参考，标 [推测]。
- 未连接任何模拟器/游戏/ADB，**没有** scrcpy/MinicapStream 的实机延迟/静屏数据；这些在报告里标 [需实机]，并给出 AB 计划（`../scrcpy-options.md` §6.4）。

## 待维护者决定

- 若维护者认为 `raw/` 中的第三方材料必须随 PR 保留作证据，需要先确认再分发许可与归属（scrcpy Apache-2.0 需保留 LICENSE/notice；minicap Apache-2.0；MaaFramework LGPL-3.0；第三方网页与 issue 内容还有引用条款），并作为固定来源登记。当前策略是「仓库只保留链接与自写结论」。
- `evidence/pip-pyscrcpy-py313.txt` 是本机 pip 输出（含本机工程路径 `.venv`），作为可核对证据保留；若维护者认为不应公开本机路径，可删除该文件，在报告中以文字复述同样的 ResolutionImpossible 结论。
