# scrcpy / pyscrcpy 作为打轴器取帧链路的可行性调研

> 任务：shared task `task-5`。只读仓库 + 网络资料 + 离线实验；**未连接模拟器/游戏/ADB、未发送输入**。
> 证据清单：仓库代码 `文件:行号`；外部资料的固定 URL 见 §7（抓取到的第三方原件已于 2026-12-02 移出仓库，来源、版本与许可见 `.agents/research/axis-perf/scrcpy-sim/README.md`）；pip 依赖冲突证据 `.agents/research/axis-perf/scrcpy-sim/evidence/pip-pyscrcpy-py313.txt`。
> 结论标签：**[已验证]**（源码/元数据/本机可复现）/ **[推测]**（机制推导/估算）/ **[需实机]**（只能上 MuMu 测）。

## 0. TL;DR（给 lead 与用户的直接回答）

1. **scrcpy 不是"更优的通用替代"**。按用途拆：
   - **想要 MuMu 上更低延迟的监测帧**：MuMu 上的最优路径仍是框架自带 **EmulatorExtras（10–40ms [推测]、无损、按请求返回当前渲染帧）**；若接受有损监测帧，**Maa 自带 MinicapStream 集成成本显著低于 scrcpy**（见 §0.1）；scrcpy 的 Python 客户端实测只有 **~100–200ms** 量级（第三方实测，见 §2），比 ADB 的 ~190–208ms 提升有限，且**静屏不产帧/返回旧帧**的风险直接命中打轴的暂停菜单与 cut-in 冻结场景（§2.3）。
   - **需要无损证据/校准帧**：scrcpy 视频是 H.264/HEVC **有损**（4:2:0，默认 8Mbps，无无损模式，§3），不能替代 1280×720 无损证据帧；有损监测帧本身在 lead 的离线仿真里**大概率可接受**（槽偏差 ≤0.017 ≪ 判定阈值 0.25），但证据哈希口径必须重建。
   - **非 MuMu 设备**：scrcpy 是"通用但有损"；MinicapStream 同样通用、且已在框架内。二者都需要 AB，scrcpy 没有决定性优势。
   - **未来 4x**：需要每游戏秒（250ms）多次**新鲜**读数；scrcpy/Minocap 这类"只在画面变化时产帧"的流不能保证静屏可读，**不解决 4x 的关键矛盾**。
2. **回答 lead 的问题"既然有损监测帧可接受，为什么选 scrcpy 而不是 Maa MinicapStream？"——按目前证据，默认应先 AB MinicapStream，scrcpy 排在它后面。** 理由（细节 §3.4）：
   - MinicapStream 是 MaaFramework 5.16.1 内置 controller 级方法，**零 Python 依赖**；minicap 二进制/minicap.so 已作为**固定版本载荷**随 MaaAgentBinary 分发，来源与许可清单已存在（仓库 `docs/SOURCE_AND_LICENSES.md:25,29`），不需要新增 Python 运行时依赖、不需要新增来源审计；
   - 默认 JPEG 质量是 **Q80**（minicap 源码 `DEFAULT_JPG_QUALITY 80`；Maa 不传 `-Q`），落在 lead 仿真的"槽偏差 ≤0.0168、分类 0 变化、页面/OCR 全过"区间；
   - scrcpy 的有损质量未必更好：H.264 默认 8Mbps@720p60（≈0.145 bit/px/帧）在战斗演出/闪白/快速 cut-in 的 P 帧质量并不必然优于 Q80 帧内 JPEG，且需真实码流 AB（本机无法离线编码 H.264，lead 已确认）；
   - scrcpy 的"质量更好"只在**主动调高码率（20–50Mbps）**时才成立——但那是新依赖 + 新设备端组件 + 自写/换客户端才能拿到，成本远高于 MinicapStream。
   - scrcpy 相对 MinicapStream 的**真实独有优势**只有两个：① H.264 码率/编码器/codec 可调，可能做到更高画质；② 不经过 Maa controller，理论上可做"监测旁路"而不把**全局 controller 的截图都变成有损**。后者代价是自建读链与 OCR 环境（§4.4）。
3. **推荐排序（MuMu 12 场景）**：`EmulatorExtras 只读 AB（最快/无损，但需资格门决策）` > `MinicapStream 只读 AB（最省事的有损流，先验证静屏新鲜度）` > （仅当上面都不满足且必须有损流/跨设备时才评估）`scrcpy 外部进程旁路`。**不建议**把 scrcpy 作为生产取帧 controller，也不建议用 pyscrcpy（Python 3.13 装不上、绑 scrcpy-server 1.20、默认开控制/开 stay_awake、无 PTS）。

### 0.1 scrcpy vs Maa MinicapStream（lead 指定重点）

| 维度 | scrcpy（Python 客户端） | Maa MinicapStream |
|---|---|---|
| 形态 | 独立进程/库，adbutils 推 scrcpy-server + app_process，Socket 收 H.264 | MaaFramework 内置 `MaaAdbScreencapMethod_MinicapStream=32`，controller 选项 |
| 新依赖 | PyAV（av wheel 26.8MB）+ FFmpeg 动态库 + adbutils + 客户端库（pyscrcpy/MYScrcpy） | **0**（minicap 载荷已随 MaaAgentBinary 固定分发） |
| 证据帧影响 | 可只做监测旁路，不动 tasker 截图 | controller 级选择 → 若绑定到 tasker，**所有截图变有损**；可另建只读 controller 只做监测 |
| 编码 | H.264/HEVC，默认 8Mbps，可调高；4:2:0 | JPEG 帧内，默认 Q80；有损 |
| 帧新鲜度 | 官方 KEY_REPEAT_PREVIOUS_FRAME_AFTER=100ms 强制重复，但编码器可能忽略（#6500/#6899）；PTS 只有现代协议 `send_frame_meta=true` 才有，pyscrcpy/MYScrcpy 都没开 | Minicap 在 Android 4.2+ **只在画面变化时产帧**（README:19）；Maa `screencap()` 等 2s 后**返回缓存旧帧**（`MinicapStream.cpp:52-63`），且 speed_test 自己注明"MinicapStream 是从缓存拉数据"（`ScreencapAgent.cpp:225-226`） |
| 静屏（暂停菜单/cut-in） | 可能发重复帧（同内容新 PTS）或完全停发；无包名/display 证据 | 大概率**不产帧**，2s 超时返回旧帧（对 tick 是灾难：静屏读取阻塞 2s） |
| 集成改动 | 大：新依赖 + 新设备端组件 + CustomController/外部进程 + 证据口径 | 中：`screencap_methods=32` + 输入关闭 + sidecar/证据口径扩展（`capture_performance.py:27` 只接受 6/2/4） |
| 政策 | 高：新运行时依赖、PyAV/FFmpeg 许可、设备端执行新 jar | 低：载荷/许可已在仓库清单内 |
| 维护 | scrcpy 官方活跃（v5.0.1, 2026-10），但**Python 客户端生态老旧**（pyscrcpy 2024-01、py-scrcpy-client 2022-11；MYScrcpy 较新 2026-05 但仅 115 star） | MaaFramework 固定版本，随框架升级 |

**结论**：如果"有损监测帧"被接受，**先 AB MinicapStream 是明确更省事、政策更干净的选择**；scrcpy 只作为条件候选（MinicapStream 在 MuMu12 起不来、或需要更高画质码率、或坚持不碰 controller 级全量有损）。

---

## 1. scrcpy / pyscrcpy / py-scrcpy-client / MYScrcpy 架构与 API

### 1.1 官方 scrcpy（v5.0.1，2026-10-08）

- 架构 [已验证]：client 把 `scrcpy-server` 推到 `/data/local/tmp`，`adb forward/reverse` + `app_process` 启动 server，video/audio/control 三个 socket 独立（`doc/develop.md:9-19,110-140`）。server 是 Java/APK，不需要 root、不安装 App（README:12-15,30）。
- 视频流协议 [已验证]：现代协议先发 codec id（u32），每个 capture session 有 12B session packet，之后每个 media packet 前有 12B frame header（flags+**PTS u61**+size），见 `doc/develop.md:351-430`。协议**版本严格绑定**，client/server 版本不一致 server 直接失败（`:119-126`）。
- 帧交付：官方 client 的解码线程维护"最新帧"，渲染线程只渲染最新解码帧、丢弃旧帧（README/commit `ebccb9f`：`--render-expired-frames` 才有变化）[已验证]。**新帧只在画面变化时产生**（`doc/video.md:74-76`），靠 `KEY_REPEAT_PREVIOUS_FRAME_AFTER=100ms` 强制重复帧来保证首帧/末帧质量（`doc/develop.md:174-184`；`server/.../video/SurfaceEncoder.java:32,322`）[已验证源码]。
- 只读不控：`--no-control` 可关闭 control socket（`doc/develop.md:322-329`）；standalone server 用 `raw_stream=true control=false` 可完全 headless 输出裸 H.264（`doc/develop.md:443-478`）[已验证]。
- 启动/断流成本：README 声明 ~1 秒出首帧（README:29）；server 每次启动要 push（v5.0.1 server 0.7MB）；旋转会重启编码 session（`doc/develop.md:172`）；server 退出/断连后官方 client 自退。
- 许可证：Apache-2.0（README:223-239）。

### 1.2 Python 客户端现状（本仓库 venv = CPython 3.13.16 x64，已核实）

| 包/仓库 | 版本/时间 | 许可证 | 依赖 | 关键事实 |
|---|---|---|---|---|
| `pyscrcpy`（yixinNB/pyscrcpy，PyPI） | 1.0.1，**2024-01-07**，wheel 48,998B；repo 25 star、最后 commit 2024-01-07 | MIT | av>=9,<11；adbutils>=1.0.8,<2；opencv-python；loguru | 绑 **scrcpy-server 1.20**（`pyscrcpy/core.py:25`，jar 37,139B）；**Python 3.13 下 `pip install pyscrcpy` 直接 ResolutionImpossible**（av<11 无 3.13 轮子，[已验证]，见与 `evidence/pip-pyscrcpy-py313.txt`）；默认 `stay_awake=true`（`:157`）、**control=true 硬编码**（`:154`）、display id 硬编码 `"0"`（`:155`）、`send_frame_meta=false`（`:153`）→ **拿不到 PTS**；`max_fps=0` 默认会在 `__init__` 里 `1/max_fps` **ZeroDivisionError**（`:75`） |
| `scrcpy-client`（leng-yue/py-scrcpy-client） | 0.4.7，**PyPI 2022-11-27**；repo 429 star、最后 push 2024-09-27；`requires_python>=3.7,<3.11` | MIT | av>=9,<10；adbutils>=1.0.8,<2；PySide6[ui] | **本仓库 Python 3.13 完全不可装**（requires_python 排除）；同样绑 server 1.20；升级 scrcpy 3.1 的 PR #87 至今未合并 |
| `MYScrcpy` / `mysc-core`（me2sy/MYScrcpy，PyPI） | mysc-core 1.0.1，**2026-03-10**；repo 115 star、最后 push 2026-05-24；mysc 主包 23MB（含 17MB 字体/Kivy） | MIT（LICENSE 明写 MIT；GitHub 识别 NOASSERTION） | **Python>=3.12**；av>=16.1；adbutils>=2.12；loguru；numpy | **目前唯一"现代协议 + 维护中"的 Python 客户端**：server 3.3.4（90,980B，`core/connection.py:41`），`VideoAdapter.get_ndarray()` 取最新帧（`core/video.py:280-330`）；video-only 时**自动关闭 control**（`connection.py:94-106`），但 `stay_awake=True` 默认（`:56`）；同样 `send_frame_meta=False`（`:55`）→ **无 PTS**，且用 PyAV `codec.parse` 解析裸 Annex-B（`video.py:255-271`）会重新引入"解析器需要下一帧才能切出当前帧"的 **+1 帧延迟**（官方 PR #646 正是修这个） |
| `screen-buffer-mcp`（第三方参考实现） | 2.1.0，2026-01-15 | MIT | adbutils；mcp；mysc；numpy；pillow | 文档声称用 scrcpy 帧缓冲做"最新帧环形缓冲"，"**~50ms（vs adb ~500ms）**"；要求 scrcpy 3.x、macOS/Linux——**第三方声明**，不是 Windows/MuMu 实测 |
| `scrcpy-client-def` | 0.1.17，2026-04 | 无 LICENSE 元数据 | 无 | 只有协议定义（server 3.3.2），不含视频解码，不能单独用 |

**API 语义小结**：这些 Python 客户端都是"后台解码线程 + 回调/`last_frame` 最新帧"，**没有"请求-应答式取一帧新图"的 API**；能拿到的最新帧可能已存在一段时间。PTS/帧序号：pyscrcpy 没有；MYScrcpy 只有自增 `frame_n`（`video.py:193,270`）和 `av.VideoFrame`，但裸 Annex-B 解析出来的 PTS 不可靠；**要可判定的 PTS 必须自写客户端并让 server `send_frame_meta=true`**（或者继续用 1.20 的 12B header 协议，`v1.20 ScreenEncoder.java:31,120,137-152`）。

---

## 2. 延迟与帧新鲜度（决定能否作为"新读数"）

### 2.1 官方 "35~70ms" 的准确含义 [已验证]

- README 的 `low latency: 35~70ms` 直接链接 **PR #646**（README:28,34）。PR #646 的测量方法是：在设备上播放 30fps 数字递增视频，对比 scrcpy 窗口与设备屏幕的**端到端显示延迟**；1080×1920 从 ~3 帧（~100ms）降到 **~2 帧（~67ms）**，448×800 约 **1 帧（~33ms）**；"packet 到达 client 后平均 12ms/8ms 渲染"；PR 里作者 2026 年补注"**这些测量非常老，新设备更好**"。
- 即：35–70ms = **设备屏幕→主机渲染窗口**的延迟，30fps、真机 USB、2019 年设备；**不是**"设备画面→Python ndarray"。

### 2.2 设备画面 → Python 解码帧的延迟构成 [推测]

1. SurfaceFlinger 合成 + MediaCodec 编码管线：~1 帧（`KEY_FRAME_RATE=60`、I 帧间隔 10s，`SurfaceEncoder.java:315,320`）。
2. server→socket→adb 传输：MuMu 是本机 loopback，接近 0（USB 才谈线缆）。
3. Python 侧：`recv` 64KB/段、PyAV parser + 解码 + `to_ndarray(bgr24)`（pyscrcpy 甚至先把 bytes 交给 `codec.parse`，每次 `recv(0x10000)`，非阻塞 + `sleep(0.01)`，`core.py:131,242-274`）。
4. **裸 Annex-B 解析使当前帧要等下一帧数据才切得出来 → +1 帧**（PR #646 正文就是这个问题）。
5. 软件解码 CPU：720p H.264 单帧软件解码 + BGR 拷贝估计几 ms 量级（lead 的主机侧 JPEG 3.9ms、mp4v 1.9ms 可作量级参考；PyAV H.264 本机未能实测，见 §7.3 限制）。
- 合成估计：**≈ 60–150ms**；第三方实测落在 100–200ms（见 §2.3）。命中 p95 时会更差。**只有自写现代客户端 + 硬件解码 + 手工拆包（send_frame_meta=true）才可能压到接近官方 35–70ms 量级**。

### 2.3 公开实测 / issue

- **py-scrcpy-client #94（2025-07，open）**：同一台有线手机、同一 30fps/1Mbps 场景，作者测到 **py-scrcpy-client 0.1–0.2s，官方 client 0.02–0.06s**；作者自己判断"PyAV 是 CPU 软解，官方是硬解"。[第三方实测]
- **scrcpy #6642（2026-01，open）**：云手机/ReDroid（软件编码）用户测到 scrcpy 自带 ~35–70ms 延迟；maintainer 回复先怀疑缺硬件编码。说明 35–70ms 是"硬件编码 + 真机"的下限，MuMu 的编码器实现与硬件加速情况未知 → [需实机]。
- **screen-buffer-mcp（2026）**：声称"scrcpy 帧缓冲 ~50ms"（第三方项目文档，非 MuMu/Windows 实测）。
- **BAAS 社区 FAQ（第三方）**：截图速度排序 `nemu（EmulatorExtras）>> scrcpy >> uiautomator2 ≈ adb`，并注明"**除 scrcpy 外均为无损截图**"、推荐 MuMu 用 nemu。与我们的判断一致：scrcpy 属于"比 adb 快一点点的有损流"。

### 2.4 静止画面 / 暂停菜单 / cut-in 冻结：编码器还会产帧吗？——**这是本次调研最关键的风险点**

- scrcpy 官方文档：帧率是**变化的，"a new frame is produced only when the screen content changes"**（`doc/video.md:74-76`）；为弥补"起始无帧/最后一帧质量差"，server 对 MediaCodec 设置 `KEY_REPEAT_PREVIOUS_FRAME_AFTER=100ms`（`doc/develop.md:174-184`；`SurfaceEncoder.java:32,322`）→ **设计上**静屏时每 ~100ms 应产生一帧"内容相同的重复帧"。
- 但**该 flag 不被所有编码器支持**：
  - scrcpy **#6500（2025-11，closed）**：1080p 真机静屏时启动最长 **20 秒无画面**；device log `CCodecConfig: no c2 equivalents for repeat-previous-frame-after`；maintainer 确认"这是设备/编码器问题"。
  - scrcpy **#6899（2026-06，open）**："Static screen stops sending frames / no periodic IDR when the screen doesn't change"——静屏完全停发；WebRTC 等前端会超时黑屏，解码器无法靠周期 IDR 恢复。
- **对打轴的含义 [推测→需实机]**：
  1. 若 MuMu 的编码器**支持** repeat：静屏时能得到"新 PTS、旧内容"的重复帧 → 可证明"这段时间画面没变"，但**不能当作新内容读数**（打轴证据需要"相邻两次新鲜读数"，重复帧本质是复用旧帧）。必须用内容 hash 区分。
  2. 若**不支持**：暂停菜单/cut-in 冻结期间流**完全停帧**，任何"读最新帧"的实现都会卡住或偷偷返回旧帧 → 对"失败即停"纪律是直接威胁（静屏恰是暂停菜单读 SET/AUTO、cut-in 确认槽突降的场景）。
  3. 因此需要设计：**读取超时（如 150–250ms）→ 无新帧则 fail-closed**，禁止静默返回旧帧；并记录 `(arrival_time, pts/frame_n, content_sha256)` 三元组。
- PTS/新鲜度可得性：现代协议有 PTS，但 **pyscrcpy 和 MYScrcpy 都设了 `send_frame_meta=false`**（PTS 丢失）；pyscrcpy 的 `last_frame` 会无限期复用（没有超时概念）；MYScrcpy 有 `frame_n` 自增但无时间戳。要用 PTS 需自写/改客户端。
- 背压/断流：
  - pyscrcpy 回调在解码线程同步执行（`core.py:263-264`），回调慢会反压解码；socket 断开 → `ConnectionError` → `self.stop()` 后抛出，**无自动重连**（`core.py:270-274`）。
  - MYScrcpy 解码线程在 `OSError` 时置 `is_running=False`（`video.py:272-274`），同样需要外层 supervisor。
  - scrcpy server 在旋转时重启 capture session（`doc/develop.md:172`），客户端必须重新吃 header；版本不匹配直接失败（`:119-126`）。
  - Maa MinicapStream 自带退避：拉流失败 10ms→1s backoff，失败时清空缓存图（`MinicapStream.cpp:190-242`）；但 `screencap()` 是 **2s 超时后返回缓存帧**（`MinicapStream.cpp:52-63`），且 speed_test 对 MinicapStream 专门"丢第一次"（`ScreencapAgent.cpp:225-226`）——框架源码自己承认"从缓存拉数据"。

---

## 3. 有损编码对打轴判定的风险（含 lead 离线仿真结论）

### 3.1 scrcpy 的编码参数与"能否足够无损"

- 默认视频码率 **8Mbps**（`doc/video.md:46-54`）；codec 可选 h264（默认）/h265/av1/vp8/vp9（`doc/video.md:79-93`）；可换 encoder、可传 `--video-codec-options`（`:95-114`）；可用 `--max-size/--max-fps/--crop` 调尺寸帧率裁切（`:12-44,57-69,229-247`）。
- **没有无损模式**：MediaCodec 从 Surface 取 YUV420，H.264/HEVC 必然 4:2:0 色度下采样；`--video-codec-options` 也到不了真正的 lossless（Android encoder 普遍不支持 qp=0 无损 profile），文档也没有无损 codec [已验证文档+机制；具体 MuMu 编码器能力 [需实机]]。
- 提高码率（如 20–50Mbps，loopback 带宽不是瓶颈）可把量化误差压到很小，但**消不掉 4:2:0**，也消不掉 P 帧在快速演出/闪白/转场上的瞬时劣化。
- 与 JPEG（MinicapStream）对比：JPEG 帧内、默认 Q80、无 P 帧累积；H.264 默认 8Mbps@720p60 ≈0.145 bit/px/帧，快速运动时单帧质量可能低于 Q80 JPEG；二者**同为有损**，谁"更无损"要真实码流 AB。

### 3.2 lead 离线仿真结论（本次纳入）

lead 用 7 张真实校准战斗帧（1280×720）做离线有损仿真（不连设备），指标为页面标签分数 / 5 路 UB 槽 HSV 填充比例 / 时钟 OCR / AUTO 模板：

| 降质档 | UB 槽比例最大偏差 | 分类/页面/OCR 变化 |
|---|---|---|
| 4:2:0 色度下采样 roundtrip | **0.0084**（0.84%） | 页面 7/7、AUTO/槽分类 0 变化、时钟 OCR 7/7 正确 |
| JPEG Q95–Q70 | ≤0.0168 | 无变化 |
| JPEG Q50 | ≤0.0168 | 无变化 |
| JPEG Q40 | ≤0.0252 | 无变化 |
| JPEG Q30 | ≤0.0252 | **2 处槽分类翻转 + 3 处 AUTO 分数扰动**（页面仍 7/7、OCR 7/7） |
| 视频编码代理（cv2 mp4v，PSNR≈29–31dB；I 帧/P 帧） | I 帧 ≤0.0168、P 帧 ≤0.0084 | 分类 0 变化、OCR 7/7 |

关键余量：满槽读数 0.9832，`ub_ready` 阈值 0.96 → 仅 **2.32%** 余量；但监测判定用的是 `ub_fractions` 原始值 + 降幅阈值 **0.25**，仿真噪声（0.8–2.5%）远小于 0.25，`ub_ready` 分类翻转**不影响 `_monitor_row`**。页面标签最低分 0.9708（阈值 .9）余量 ~7%；时钟 OCR 全档正确（靠亮度）。

**判读**：有损编码本身对"打轴监测判定"大概率可接受（至少在静态/高码率档）；真正未决的是**帧新鲜度/重复帧/延迟语义**（§2.4）与**集成/政策成本**（§4/§5）。**真实 H.264 编码质量仍需实机 AB**（本机无 openh264/ffmpeg，PyAV 安装被网络限速，见 §7.3）。

### 3.3 证据/帧哈希/失败证据怎么处理

- `frame_pixel_sha256` 与"1280×720 无损校准帧"**不再可比**：有损帧的 hash 每次编码都可能不同（同内容不同 QP/帧型 → 不同像素）。因此：
  - 监测帧证据：记录 `(来源=stream, 帧序号/PTS(若有), 内容 sha256, 到达时间, lossy=true, codec/bitrate)`；同一帧上多识别仍可成立（把该 numpy 帧装进 `ImageBuffer` 传给 Maa 识别，见 `src/pcr_maa/frame_recognition.py:25-63`）。
  - "新鲜"判定：**内容 hash + 帧计数/PTS + 到达时间**三者组合；静屏重复帧必须标 `duplicate_of_last_content`，不能计入"新读数"。
  - 失败证据：失败时若只有有损帧，必须同时附 ADB 无损帧（或显式标注 lossy、并保留截图来源）；否则与现有"失败原帧截图"证据纪律冲突。
  - 校准：不能把有损帧混入 1280×720 无损校准集；若要用有损帧训练/调阈值，必须单独建"stream 基线"并证明与无损基线的判定等价（lead 仿真给了第一版判据）。

### 3.4 与 MinicapStream 的有损对比（回答 lead 的问题）

- MinicapStream 的 JPEG 是**帧内编码**：单帧损坏不向后续帧传播，适合"每次读数独立判"；H.264 的 P 帧会在战斗演出/闪白/快速转场时抹掉槽边缘细节，但下一帧通常恢复。
- Minicap 上游源码默认 **Q80**（`jni/minicap/minicap.cpp:30 DEFAULT_JPG_QUALITY 80`；Maa 只传 `-P`，不传 `-Q`，`MinicapStream.cpp:133`），按 lead 仿真 Q80 落在 Q70–Q95 区间（槽偏差 ≤0.0168、分类 0 变化）→ **质量上大概率够用**；MaaAgentBinary 里固定版本 minicap 二进制的实际默认质量仍需实机确认 [需实机]。
- 因此"有损质量"不是选 scrcpy 的理由；**选 scrcpy 的唯一质量理由是主动高码率 H.264（>20Mbps）能比 Q80 JPEG 更好**，而这需要新依赖 + 自写/换客户端 + 客户端可调码率（pyscrcpy 有 `bitrate` 参数但服务器 1.20/客户端老旧；MYScrcpy 支持 `video_bit_rate`）。
- 真正的差别在**新鲜度语义与集成成本**：MinicapStream 静屏 2s 返回旧帧更危险；scrcpy 静屏可能 100ms 重复帧（若编码器支持）或停发（若忽略 flag）。**两者都必须做静屏 AB，不能靠文档下结论。**

---

## 4. 与 MaaFramework 集成

### 4.1 Maa controller 契约（Python binding + C header + framework 源码）

- `MaaCustomController` 需要实现 `connect/request_uuid/get_features/screencap/click/swipe/touch_*/click_key/input_text/key_*/shell/...`（`MaaCustomController.h:31-75`；Python 抽象类 `maa/controller.py:1437-1522`）。`screencap` 返回 numpy 图像（`controller.py:1517`）。**契约里没有"每次调用必须返回新帧"的强制要求**——框架只是调用它；"新鲜度"完全由实现负责。
- framework 在 `init_scale_info()` 里会先 `handle_screencap()` 取尺寸（MaaFramework `source/MaaFramework/Controller/ControllerAgent.cpp:1203,1321-1324`），之后按 `target_short_side/target_long_side/use_raw_size` 缩放（`:1238, :1249-1293`）→ CustomController 返回 1280×720 与现有 `set_screenshot_target_short_side(720)`（`src/pcr_maa/native.py:100-104`、`device.py:213`）口径一致时缩放≈1；`MaaControllerFeature_NoScalingTouchPoints`（`:1196`）可选。
- 现有仓库 CustomController 仅**离线/测试 seam**：`src/pcr_maa/replay.py:1-45`（SavedImages）、`tests/test_r39_readback_transport.py:23` 等；生产 GUI 不构造 CustomController。

### 4.2 三条集成路径的可行性（按工作量/风险排序）

**路径 A：CustomController 把 scrcpy 最新帧当 `screencap()`（CLI/dev 可行，生产不可行）**
- 技术上：dev 路径 Python 自己 `Tasker().bind(resource, CustomController)`（`native.py:100-108` 就是 Tasker.bind 的用法）→ 可行原型。
- 但要把输入也搬进 CustomController：`click/swipe/key/shell` 需自实现，并复刻 repo 的显示映射（`input -d {logical}`、`screencap -d {physical}`，`PcrMuMuDisplay.cs:172-194`）与 `ParseMapping` 证据（`:56-130`）→ 工作量高、输入证据纪律风险大。
- GUI Owner 生产**制度性阻断**：`PcrMuMuDisplay.CreateController()` 的第一步就是 `RequireProductionQualification()` 抛错（`PcrMuMuDisplay.cs:222-225,248-254`）；CustomController 只用于 offline/preparation，注释明确"No configuration flag or UI entry can install this factory"（`:256-269`）；`PcrAlphaOwner` 的注入 seam 也只接受 official CustomController、不能返回 ADB/Win32（`PcrAlphaOwner.cs:46-57,832-860`），raw 校验走 `controller.Screencap()`（`:882-905`）。**结论：生产 Owner 路径无法用 scrcpy 替换截图。**

**路径 B：混合控制（截图 scrcpy + 输入 AdbShell）**
- Maa 一个 Tasker 只绑定一个 controller，没有"截图来自 A、输入来自 B"的官方接口；只能在 CustomController 内自实现输入（回到路径 A），或**保留 AdbController 不动、把 scrcpy 只做外部监测旁路**（不参与 Maa 任务）。
- 外部监测旁路的代价：读链要自己实现（页面/槽/AUTO/时钟），无法直接用 Maa 的模板/OCR（除非借 `Tasker.post_recognition(reco_type, reco_param, image)`（`maa/tasker.py:142-167`）或 callback 内 `context.run_recognition(entry, image)`（`maa/context.py:65-105`）——这些需要 Tasker/Context 环境，生产 Owner 路径只有借用上下文，受限且是新证据链）。→ 与 platform/readchain 任务的工作重叠，工作量应按"新读链"计，不是"换个后端"。

**路径 C：外部进程 + 共享内存/命名管道（若必须用 scrcpy，推荐这个形态）**
- 独立 Python 进程跑 MYScrcpy/pyscrcpy，维护 `latest frame + content hash + arrival_time + frame_n`，通过 `multiprocessing.shared_memory`/命名管道给 Maa 侧读（IPC <1ms），**进程隔离**（av 依赖不进 agent venv；崩溃不拖死 Maa）。
- 代价：多一个进程要守护/杀软可见/部署体积；监测帧仍不能直接进 Maa 证据/任务链（同路径 B 的限制）；断流/重启/证据归属要新增纪律。
- 比路径 A 风险低：不碰 controller/输入/显示身份证据；但**仍然只是"监测旁路"**，且需要新读链。

**路径 D（不推荐）：GUI 侧 scrcpy 客户端**
- 没有成熟 C# scrcpy 客户端库；scrcpy 官方不提供库形态（只有 C client）。要 P/Invoke/自建，成本最大、收益最低。

### 4.3 对现有纪律的影响

- **失败即停**：流断/静屏超时/解码错误必须让 tick fail-closed；不能沿用"返回上一帧"。
- **证据**：帧哈希口径变化 + 失败截图有损（§3.3）；`same_frame` 仍可在"一次解码帧"内成立，但"新鲜读数"证据要新增三元组。
- **显示身份**：scrcpy 只抓"某个 display 的像素"，不证明包名/前台 Activity；minicap 同理（只按默认 display 分辨率）。仓库现有 `PcrMuMuDisplay.ParseMapping` 用 dumpsys 证明 `topResumedActivity`/focused display 与截图/输入显示一致（`PcrMuMuDisplay.cs:56-130`），**流方案本身提供不了这个证据**，只能额外保留 ADB 侧身份读回。多开/多显示时 `--display-id`（现代 scrcpy，`doc/video.md:249-266`）需要与 repo 的 `Mapping(logical, physical)` 对齐，而 pyscrcpy 把 display 硬编码为 0。

### 4.4 更简单的替代（相对于 CustomController）

| 替代 | 代价 | 评价 |
|---|---|---|
| 外部进程 + 共享内存/命名管道（scrcpy 旁路） | 中（新进程 + 新读链） | 若必须 scrcpy，最稳；但监测帧无法直接复用 Maa OCR |
| GUI 侧 scrcpy 客户端 | 大（无 C# 库） | 不推荐 |
| 直接用 Maa MinicapStream（只读 controller） | 小（controller 选项 + 证据口径） | **先做这个 AB**（§0.1） |
| 直接用 Maa EmulatorExtras（只读 diagnostic） | 小（已有 diagnostic 代码） | MuMu 上最优，等资格门决策 |

---

## 5. 运行 / 维护 / 政策

### 5.1 新增依赖与体积

- 已核实本 venv：CPython **3.13.16 x64**，cv2 5.0.0、numpy 2.4.6、maafw 5.16.1；**没有 av / adbutils**（`import` 失败）。
- PyAV `av` 19.0.2（2026-10）：Windows **win_amd64 cp312-abi3 wheel 26.8MB**，`requires_python>=3.12` → Python 3.13 可装 [已验证 PyPI 元数据]；**本会话从 files.pythonhosted 下载被限速（13 分钟只下到 3.8/26.8MB）**，离线安装/解码基准未能完成（不是装不上，是网络慢；见 §7.3）。
- `adbutils` 2.12.0（2025-11，MIT）：win_amd64 wheel 3.3MB，依赖 requests/retry2/Pillow。
- `mysc-core` 1.0.1：246KB（+ av/adbutils/loguru/numpy）；`pyscrcpy` wheel 49KB（含 37KB scrcpy-server 1.20）；官方 `scrcpy-server` v5.0.1 发布物 **0.7MB**；MYScrcpy 内置 server 3.3.4 **90,980B**。
- 安装后新增体积估计 **40–80MB**（含 FFmpeg DLL）[推测]，且要进内置 CPython 运行时/便携包清单。

### 5.2 许可证、来源与"固定版本"纪律

- 仓库要求逐组件来源/许可/固定版本：`docs/SOURCE_AND_LICENSES.md:9-17,21-29`（MaaFramework、MaaAgentBinary、minicap 等固定载荷与许可）；`docs/SOURCE_BUILD_R24.md:47-49`（9 个固定源码归档 + 106 份 notice；EmulatorExtras 需要的厂商 SDK 头文件不随包）；发布验收绑定精确载荷（`docs/R39_ACCEPTANCE.md:25`、`docs/RELEASE_STATUS.md:504`）。
- scrcpy 本体 Apache-2.0（兼容），但需新增固定源码归档/notice；PyAV 本体 BSD-3，**官方 wheel 内嵌 FFmpeg 动态库**——第三方审计称 wheel 同时打包 x264/x265、FFmpeg 为 LGPL-3/GPL-3 组合（[VoiceStudio 的 pyav-15.1.0 审计](https://github.com/debpalash/VoiceStudio/blob/main/docs/licensing/pyav-15.1.0-audit.md)）→ 许可证义务需 owner/法务确认，不能默认"BSD 包随便塞"。
- pyscrcpy MIT、MYScrcpy MIT（LICENSE 文件；GitHub 识别为 NOASSERTION）、adbutils MIT、minicap Apache-2.0（已有清单）。
- **minicap 的载荷/许可已在仓库内**（`docs/SOURCE_AND_LICENSES.md:25,29` 记录 18 个 Android29–31 minicap 文件已映射到 MaaAgentBinary 固定载荷；本机 `.venv/.../MaaAgentBinary/minicap/` 里 x86/x86_64/arm64 二进制与 `android-31/minicap.so` 均在）→ MinicapStream 的**政策增量几乎为 0**，这是它相对 scrcpy 的最大优势。

### 5.3 设备端执行与"不操作未验证组件"

- scrcpy 需要把 `scrcpy-server` push 到 `/data/local/tmp` 并 `app_process` 执行（`doc/develop.md:110-140`）→ 这是"在玩家设备上运行一个新的第三方组件"，仓库交付纪律要求固定版本+源码+许可+验证后才可生产；只读 AB 阶段可作为研究行为，但生产必须先过 owner 决策。
- pyscrcpy 默认 `stay_awake=true`（`core.py:157`）会改设备状态；`control=true` 硬编码（`:154`）；display id 硬编码 0（`:155`）。MYScrcpy 也默认 `stay_awake=True`（`connection.py:56`），但 video-only 自动关 control（`:94-106`）。生产必须显式 `stay_awake=false, control=false` 并留配置证据。
- adb 版本/路径冲突：pyscrcpy/MYScrcpy 走 `adbutils`（默认 PATH 上的 adb / `ADBUTILS_ADB_PATH`），而仓库固定使用 MuMu 自带 `adb.exe` 绝对路径（`src/pcr_maa/device.py:8-39`；GUI `PcrMuMuDisplay.cs:213-220`）；scrcpy FAQ 明确多 adb 版本会互杀 server。多开时必须显式 serial（pyscrcpy 默认取 `adb.device_list()[0]`，`core.py:77-83` → **会取错实例**）。
- 杀软/兼容：FFmpeg DLL + 额外的 adb 二进制容易触发误报 [推测]；Windows x64 有 PyAV 轮子、MYScrcpy 声称支持 Windows；MuMu 12 = Android 12（API 31/32），scrcpy 在 Android 12 上的崩溃问题（secure flag）自 **1.18** 起修复（issue #2129，https://github.com/Genymobile/scrcpy/issues/2129 ；pyscrcpy 的 1.20 server、现代 5.x 都应可用）[需实机]；minicap 上游 README 注明 SDK>30 没有官方 .so（`minicap/README.md:106`），MaaAgentBinary 的 `android-31` .so 是 Maa 固定载荷 → MuMu12 能否起流 **[需实机]**；Maa 默认 minicap arch 列表只有 `x86/armeabi-v7a/armeabi`（`MinicapBase.cpp:14-18`），**不含 x86_64/arm64-v8a**，MuMu12 x86_64 需要 32-bit x86 兼容层或通过 controller config 覆盖 `prebuilt.minicap.arch=["x86_64"]`（Maa 配置允许，`MinicapBase.cpp:19-24`）。
- 多开/多显示屏：每个 MuMu 实例独立 adb 端口（MuMu12: 16384+32×index），需显式绑定；多显示屏时 repo 要求 `logical/physical` 双显示证据（`PcrMuMuDisplay.cs:56-130`），流方案（scrcpy 仅 logical display-id；minicap 只按默认 display 分辨率）都**没有**对应证据 → 若生产要支持多显示屏，流方案必须补 ADB 身份读回。

---

## 6. 对比结论与推荐路线

### 6.1 对比表

| 方案 | 预期单帧等待（新鲜帧） | 静屏（暂停/cut-in） | 无损? | 集成改动量 | 证据风险 | 兼容性 | 政策风险 | 维护成本 |
|---|---|---|---|---|---|---|---|---|
| **ADB RawWithGzip（现状）** | **190–208ms** mean/p95 236ms（lead 日志）；每次请求都是当前 framebuffer | ✅ 请求-应答，静屏也返回当前帧 | ✅ | 基线 | 低（现有证据链） | 高（通用 ADB） | 低 | 低 |
| **EmulatorExtras** | **10–40ms [推测]**，按请求抓渲染进程帧 | ✅（按请求） | ✅ | 中（资格门/证据口径） | 中（厂商 DLL、身份证明） | 仅 MuMu12/LD9/AVD/应用宝 | 中高（资格门，`PcrMuMuDisplay.cs:222-225`） | 中 |
| **Maa MinicapStream** | **20–60ms [推测]**（帧变化时≈帧间隔+JPEG 解码 ~4ms） | ⚠️ **只在画面变化时产帧**；`screencap()` 2s 超时后返回缓存旧帧（`MinicapStream.cpp:52-63`） | ❌ JPEG Q80 | 中（controller 选项 + sidecar/证据口径；`capture_performance.py:27` 目前只接受 6/2/4） | 中高（有损证据 + 旧帧风险） | 低（x86/arm32；MuMu12 需实机；无 display-id） | 低（载荷/许可已固定） | 中 |
| **scrcpy** | **60–150ms [推测]**；第三方 Python 实测 100–200ms；官方 35–70ms 是"渲染窗口"延迟 | ⚠️ 编码器支持 repeat 时 ~100ms 重复同内容帧；不支持时完全停发（#6500/#6899） | ❌ H.264 4:2:0，默认 8Mbps | 大（av/FFmpeg/adbutils + server jar + 自写/换客户端 + CustomController 或外部进程） | 高（有损证据、无 PTS、无包名/display 证据） | 高（通用 ADB/真机） | 高（新运行时依赖+设备端执行新组件+FFmpeg 许可） | 中高（Python 客户端生态老旧） |

### 6.2 "是否更优"——分场景

- **只想要低延迟监测（MuMu）**：**不更优**。EmulatorExtras 是唯一有量级优势且无损的候选；若接受有损，MinicapStream 更省事。scrcpy 的 60–150ms 只比 ADB 好一点，且引入最多新风险。
- **需要无损证据/1280×720 校准**：**不更优**（有损，直接出局）。
- **非 MuMu 设备**：**不一定**。ADB RawWithGzip 通用；MinicapStream 也是通用 ADB 方法且框架内；scrcpy 唯一好处是码率可调，但代价是新依赖/新组件。除非 MinicapStream 在目标设备不可用且 EmulatorExtras 不支持，否则没有理由先上 scrcpy。
- **未来 4x**：**不解决问题**。4x 要 ≤~几十 ms 的**静屏也能新鲜读到**的帧源；scrcpy/Minocap 的"变化才产帧"是方向性冲突；要继续走 4x，应优先 EmulatorExtras（按请求、无损）或"请求-应答式 + 更低 adb 成本"的改造（见 capture/platform 任务）。
- **什么时候 scrcpy 才有意义**：① MinicapStream 在 MuMu12 起不来或静屏行为更差；② 需要 **>Q80 JPEG 的监测画质**（高码率 H.264/HEVC）且 owner 接受新依赖；③ 非 MuMu、非 LD 的设备上既想要流式低延迟又只有 scrcpy 可用（例如某些真机/云机）。

### 6.3 推荐路线（2–3 条）

- **P0（先做，最省事，不改生产）**：MuMu 上做 **MinicapStream 只读 AB**（第二只读 controller：`screencap_methods=32`、`input_methods=None/0`、必要时 config 覆盖 `prebuilt.minicap.arch/sdk/port`；不改 production 资格门、不发输入），**重点测静屏场景**（暂停菜单 30s、cut-in 冻结 10s）看是否会 2s 超时返回旧帧；同时对比 lead 仿真判据（槽偏差/分类/OCR/模板）与单帧等待 p50/p95。
- **P1（MuMu 正解，需 owner 决策）**：EmulatorExtras 只读 AB（capture 任务已在设计）；它是唯一"无损 + 按请求 + 10–40ms"的候选。scrcpy 不作为 P1。
- **P2（条件评估，仅当 P0/P1 都不满足且必须有损流）**：scrcpy **外部进程旁路**（路径 C），用 **MYScrcpy/mysc-core**（现代协议、MIT、Python 3.12+、av>=16.1）而不是 pyscrcpy；**必须自己改/包一层让 server `send_frame_meta=true` 拿 PTS**，读侧超时 fail-closed，`stay_awake=false/control=false`，显式 serial/display，帧哈希口径重建。预期 60–150ms，先过只读 AB 再讨论生产。

### 6.4 AB / 验证计划

**离线（无设备）**
1. 真 H.264 码流：本机无法离线编码（lead 已确认无 openh264/ffmpeg；PyAV 下载被限速）→ 建议用 **scrcpy 只读实机 `--record`** 录一段真实 H.264/HEVC（不接游戏也可用系统界面/暂停画面），离线与同时刻 ADB 无损帧比对；或 CI 侧用 x264 生成 1280×720/8Mbps/4:2:0 序列（判据与 lead 仿真一致）。
2. 判据：UB 槽比例最大绝对偏差 ≤**0.02**（0.25 阈值的 8%，且远小于 confirm 0.15）、5 路槽分类/AUTO/页面/OCR **100% 一致**、满槽边界样本（≈0.92/0.96）不得翻转、帧哈希不可与无损基线比对（另建 stream 基线）。

**实机只读 AB（不发输入、不改生产资格门）**
- 分组：A=`ADB Encode|RawWithGzip`（现状复现，预期 190–208ms）；B=`EmulatorExtras` 只读 diagnostic（需 owner/用户授权，预期 10–40ms）；C=`MinicapStream` 只读第二 controller（input None）；D=scrcpy 只读外部进程（`control=false, stay_awake=false`，8/20/50Mbps 三档，video-only）。
- 场景（每组 N=25、预热 5，记录 p50/p95/max + 原始 JSONL/帧 PNG）：
  1. 战斗 HUD 动画（画面持续变化）60s；
  2. **暂停菜单静止 30s**（关键：验证静屏是否 2s 旧帧/停发）；
  3. **cut-in 冻结 10s**（HUD 基本静止但可能有演出动画）；
  4. 页面切换/结果页等低变化场景。
- 指标：单帧等待（post→新鲜帧）、**帧到达间隔分布**、静屏新帧率/旧帧次数/超时失败率、内容变化→Python 可见延迟（用已知秒表/倒计时或帧内容与 ADB 帧对齐）、槽值/模板分数/OCR 与 A 组差异、CPU（各进程）、丢帧/背压、断流恢复时间、证据 hash 一致性、失败截图是否可作证据。
- 需要用户/owner 提供：MuMu 版本 + 实例索引/clone、adb 路径 + serial、当前分辨率、是否允许只读诊断与把 minicap/scrcpy-server 推到 `/data/local/tmp`、是否允许新进程（只读）、是否接受有损监测帧口径。

---

## 7. 公开资料与实测（区分官方声明 / 第三方）

### 7.1 官方 scrcpy
- README（v5.0.1；低延迟 35~70ms、~1s 启动、Apache-2.0）：https://github.com/Genymobile/scrcpy/blob/master/README.md
- PR #646（35~70ms 的实测来源；1 帧≈33ms@30fps；2026 补注"测量很老"）：https://github.com/Genymobile/scrcpy/pull/646
- 视频参数/帧率"变化才产帧"/display-id/`--no-playback`：https://github.com/Genymobile/scrcpy/blob/master/doc/video.md
- 开发者文档（协议/PTS 12B header/`--no-control`/重复帧 KEY_REPEAT/standalone raw_stream）：https://github.com/Genymobile/scrcpy/blob/master/doc/develop.md
- `SurfaceEncoder.java`（`REPEAT_FRAME_DELAY_US=100_000`、8Mbps 由参数、60fps、I 帧 10s）：https://github.com/Genymobile/scrcpy/blob/master/server/src/main/java/com/genymobile/scrcpy/video/SurfaceEncoder.java
- 通道/多设备选择（`-s`/`ANDROID_SERIAL`）：https://github.com/Genymobile/scrcpy/blob/master/doc/connection.md
- Windows 支持：https://github.com/Genymobile/scrcpy/blob/master/doc/windows.md

### 7.2 官方 issue / 第三方实测
- **#6500 静屏启动最长 20s 无帧；`no c2 equivalents for repeat-previous-frame-after`**：https://github.com/Genymobile/scrcpy/issues/6500
- **#6899 静屏完全停发帧 / 无周期 IDR（open）**：https://github.com/Genymobile/scrcpy/issues/6899
- #6642 云手机 ~35–70ms 延迟讨论：https://github.com/Genymobile/scrcpy/issues/6642
- #2129 Android 12 Developer Preview 崩溃（secure flag），scrcpy ≥1.18 修复：https://github.com/Genymobile/scrcpy/issues/2129
- **py-scrcpy-client #94：实测 py-scrcpy-client 0.1–0.2s vs 官方 client 0.02–0.06s**：https://github.com/leng-yue/py-scrcpy-client/issues/94
- py-scrcpy-client 维护/安装：#85（av 安装失败）https://github.com/leng-yue/py-scrcpy-client/issues/85；#66 https://github.com/leng-yue/py-scrcpy-client/issues/66；#81（要求升 scrcpy>2.1）https://github.com/leng-yue/py-scrcpy-client/issues/81；PR #87（升级到 3.1，未合并）https://github.com/leng-yue/py-scrcpy-client/pull/87
- pyscrcpy 依赖 pin 问题 #2（`av<11` 导致装 av 10 失败；放开后功能正常）：https://github.com/yixinNB/pyscrcpy/issues/2
- minicap 官方 README（Android 4.2+ **只在画面变化时发帧**；`-P` 参数；SDK>30 无官方 .so）：https://github.com/DeviceFarmer/minicap/blob/master/README.md
- minicap 默认 JPEG 质量 80：https://github.com/DeviceFarmer/minicap/blob/master/jni/minicap/minicap.cpp
- 第三方截图速度排序（nemu >> scrcpy >> uiautomator2 ≈ adb；"除 scrcpy 均为无损"）：https://baas.wiki/usage_doc/faq.html
- screen-buffer-mcp（~50ms scrcpy 帧缓冲，第三方声明）：https://pypi.org/project/screen-buffer-mcp/
- MYScrcpy（Python scrcpy 3.3 客户端，MIT，2026-05 仍在更新）：https://github.com/me2sy/MYScrcpy ／ https://pypi.org/project/mysc-core/
- PyAV（要求 Python 3.12+，wheel 内嵌 FFmpeg）：https://github.com/PyAV-Org/PyAV ；wheel 内 x264/x265 的第三方许可审计：https://github.com/debpalash/VoiceStudio/blob/main/docs/licensing/pyav-15.1.0-audit.md
- MaaFramework：`MaaDef.h`（MinicapStream=32 极快/低/有损；EmulatorExtras=64 极快/低/无损；默认排除 Minicap）：https://github.com/MaaXYZ/MaaFramework/blob/v5.16.1/include/MaaFramework/MaaDef.h ；控制方式文档：https://github.com/MaaXYZ/MaaFramework/blob/v5.16.1/docs/zh_cn/2.4-控制方式说明.md
- MaaFramework MinicapStream 源码（2s 等待后返回缓存、退避、无 display-id）：https://github.com/MaaXYZ/MaaFramework/blob/v5.16.1/source/MaaAdbControlUnit/Screencap/Minicap/MinicapStream.cpp ；ScreencapAgent"MinicapStream 从缓存拉数据"：https://github.com/MaaXYZ/MaaFramework/blob/v5.16.1/source/MaaAdbControlUnit/Manager/ScreencapAgent.cpp

### 7.3 本机可复现/未完成事项
- [已验证] Python 3.13.16 x64、cv2 5.0.0、numpy 2.4.6、maafw 5.16.1；`import av/adbutils` 失败（`.venv` 未装）。
- [已验证] `pip install --dry-run --only-binary :all: pyscrcpy` → **ResolutionImpossible**（`pyscrcpy 1.0.1 depends on av<11,>=9`，Python 3.13 无对应 av 轮子）；证据：`.agents/research/axis-perf/scrcpy-sim/evidence/pip-pyscrcpy-py313.txt`。
- [已验证] PyPI 元数据：av 19.0.2 win_amd64 cp312-abi3 **26.8MB**；adbutils 2.12 win_amd64 3.3MB；pyscrcpy 1.0.1 wheel 48,998B（内含 scrcpy-server.jar 37,139B，`pyscrcpy/core.py:25 VERSION="1.20"`）。
- [未完成/受限] PyAV 本机安装与 720p H.264 软件解码基准：files.pythonhosted 下载被限速（13 分钟仅 3.8/26.8MB），已放弃；H.264 解码耗时暂无本机实测，报告用 lead 的 JPEG/mp4v 数据作量级参考并标 [推测]。本次抓取的 64 个第三方原件（README/源码/issue JSON/三方文档）已移出仓库，固定来源、版本与许可见 `.agents/research/axis-perf/scrcpy-sim/README.md`；逐条 URL 见 §7。

---

## 8. 未确证项 / 需实机验证（按优先级）

1. **MuMu12 编码器是否遵守 `KEY_REPEAT_PREVIOUS_FRAME_AFTER`**：静屏（暂停菜单/cut-in）时是否每 ~100ms 有重复帧；若忽略（#6500/#6899 的先例），scrcpy 不能做 tick 帧源。
2. **MinicapStream 在 MuMu12（Android 12/API31，x86_64）能否起流**：Maa 默认 arch=x86（32-bit）；MaaAgentBinary 有 x86/x86_64 的 android-31 .so，但 Maa 默认不选 x86_64；需 `getprop ro.product.cpu.abilist` 与实跑验证。
3. **Maa MinicapStream 静屏行为**：`screencap()` 2s 超时返回旧帧（源码已确认）；在真实暂停菜单/cut-in 上测量超时次数与旧帧返回次数。
4. **scrcpy 在 MuMu 上的真实单帧等待/CPU**（Python 解码路径）：60–150ms 只是推测；需 A/C/D 组 AB。
5. **真实 H.264/HEVC 8Mbps 对槽/AUTO/页面/OCR 的影响**：lead 只有 4:2:0/JPEG/mp4v 代理；需要真实码流（建议 scrcpy `--record` 只读抓取后离线比对）。
6. **scrcpy 的 display-id 与 repo `Mapping(logical, physical)` 对齐**：多显示屏/多开时显示身份证据如何补。
7. **PyAV 在目标便携 Python 运行时（内置 CPython）上的可安装性/杀软误报/体积**：仓库运行时是固定清单，需构建侧验证。
8. **MYScrcpy 在 Windows/MuMu 的可用性与其 MIT/来源审计**（GitHub 识别 NOASSERTION，README 有免责声明）；以及 `send_frame_meta=true` 改造后 PTS 语义（PTS 起点/旋转重置/重复帧 PTS 是否前进）。
9. **MinicapStream 作为"第二只读 controller"在 GUI Owner 路径的可行性**：Owner 只允许其工厂创建 controller（`PcrAlphaOwner.cs:832-860`），Python agent 侧自建第二个 controller 是否被允许需 owner 决策。
10. **有损帧证据口径**：owner 是否接受"monitor-only lossy frame + ADB lossless evidence"的双口径，还是要求全链路无损（后者直接排除 scrcpy/minicap）。
