# OCR 文本集中配置设计

状态：已确认，按阶段实施中。本文是 OCR 文本配置的唯一设计说明；实施细节以本文为准，如有偏离先在本文修订。

## 1. 背景与现状

- 仓库没有集中的 OCR 文本配置，也没有 OCR 文本层面的 i18n；唯一的界面语言切换是 MFA 通用壳的 resx，与游戏画面文字无关。
- OCR 期望文本（`expected`）共 983 条：`assets/resource/pipeline/*.json` 377 条、Python 生成的静态字面量 115 条、校准 profile 491 条；去重后约 328 个模式，约 85% 含中文/假名。
- 此外还有约 30 个模块直接比对 OCR 原始文本（词表、风险/阻断正则、解析前缀），以及 `anchors.py` 与 `home_text.json` 的双份镜像。
- 校准 profile 的 expected 与索引/摘要被 C# 校验并用 `PcrClanCalibrationPin.g.cs` 钉死；pipeline JSON 的 expected 被大量测试与 `scripts/ocr_inventory.py` 直接读取。
- `pcr-data` 不含游戏 UI 按钮/标签文案（实测主库中 冒险/挑战/确认/关闭 精确值 0 条），只能提供角色/装备/关卡/活动标题等专有名词；台服通用 UI 文案只能来自实机截图人工标注。

## 2. 目标与非目标

目标：

1. 以一份受 Git 跟踪的 JSON 配置作为 OCR 文本的唯一事实源；节点/代码只保留 `ocrKey` 引用（pipeline JSON）或经统一解析入口取到的文本，运行期不再内联语言相关的中文。
2. 语言与渠道强绑定（现有 `cn-*` 渠道 → `zh-Hans`），用户不可见、不可配置；语言在一次会话/任务内不可变。
3. 为将来的多语言（台服繁中）保留结构、ROI 覆盖与 `shared` 机制，但本轮只启用 `zh-Hans`，不填台服文本。
4. 校验前置、失败关闭：缺 key、缺语言、正则非法、占位符不一致、未引用 key 都明确失败，不静默回退到简中、不让 OCR 节点变成通配命中。

非目标（本轮不做）：

- 台服文本填充、TW 渠道/包名接入、pcr-data 升级或区域参数化、OCR 模型替换、含渲染中文的模板图替换。
- 用户侧语言选项或运行中热切换。
- 把模板图片、OCR 模型、纯数字/符号/通配模式、ROI 几何、角色/遗物/Boss/事件等数据目录词表塞进本配置。
- 构建期生成带 `expected` 的 pipeline JSON；不改 MFA `AppendBundle`/owner Resource 加载时序。

## 3. 语言模型

- 语言 = 游戏客户端显示语言，不是工具界面语言。
- 渠道绑定：`src/pcr_maa/ocr_texts.py` 维护渠道→语言映射；当前 `labyrinth/servers.py` 中全部 `cn-*` 渠道绑定 `zh-Hans`。未知渠道或绑定语言未在配置 `languages` 中声明即报错。
- 会话语言在会话/任务开始时确定，任务内不可变。没有渠道信息的离线工具/脚本在没有歧义时（配置只声明一种语言）使用该语言；配置声明多种语言且未提供渠道/语言时直接报错（`ocr_language_required`）。
- 解析优先级：语言专有值 (`texts`/`templates`) > `shared`；没有“默认语言兜底”——某词条在当前语言下既无专有值也无 `shared` 即报错。

## 4. 配置文件

位置：`assets/ocr-texts/ocr-texts.json`（受 Git 跟踪；不放在被 `.gitignore` 忽略的 `assets/config/`，也不放进 `assets/resource/pipeline/`）。

打包：

- `scripts/build_release.py` 按 `assets` 整树复制，自动收录；
- 源码包按 `assets/**` 收录，自动收录；
- 私有便携候选 `scripts/build_pcr_player_candidate.py` 只复制 `assets/resource` 与 `assets/labyrinth`，需显式加入 `assets/ocr-texts` 的复制与 `require_player_payload` 必需项；
- 开发 GUI 的 `gui/MFAAvalonia/bin/x64/Release/assets` 是指向仓库 `assets` 的 Junction，自动可见。

结构（schemaVersion 1）：

```json
{
  "schemaVersion": 1,
  "languages": ["zh-Hans"],
  "shared": {
    "common.next": "^NEXT$",
    "common.win": "(?i)^WIN!?$"
  },
  "texts": {
    "home.tab.adventure": { "zh-Hans": "^冒险$" },
    "home.tab.schedule": { "zh-Hans": "^日程表$" }
  },
  "templates": {
    "guide.stage_label": { "zh-Hans": "^红焰深域\\s*{area}\\s*[-－—]\\s*{level}$" }
  },
  "roiOverrides": {}
}
```

规则：

- 顶层只允许 `schemaVersion`、`languages`、`shared`、`texts`、`templates`、`roiOverrides`，未知字段拒绝；JSON 重复键拒绝。
- `schemaVersion` 必须为 1；`languages` 非空、元素为字符串、无重复。
- `shared`: `key -> 正则字符串`，默认适用于所有语言。`shared` 值可含 `{name}` 占位符（等价于共享模板）。
- `texts`: `key -> {language: 正则字符串}`；键必须在 `languages` 中；静态正则不得含 `{name}` 占位符。
- `templates`: `key -> {language: 模板字符串}`；静态/模板同一 key 不得同时出现在 `texts` 与 `templates`。
- 词条 key 在 `texts`/`templates` 中出现时，对每个已声明语言都必须能解析（`shared` 提供默认值时可省略该语言）；同一 key 可在 `shared` 有默认值、在 `texts`/`templates` 中按语言覆盖。
- 每个正则必须可编译；**不强制锚定**——现有节点里存在未锚定（子串/或）模式（如 `主线关卡`、`宝石|购买|…`）与内联标志（`(?i)^WIN$`），等价迁移必须原样保留其匹配语义（仅下条标点容错例外），不擅自加 `^…$`；新增词条建议锚定。占位符统一 `{name}`（`name` 匹配 `[a-z][a-z0-9_]*`）；同一模板在所有有效取值中的占位符集合必须一致。
- OCR 标点容错：前后有中文锚点、且不参与语义/数值解析的句读标点（`、，,。.!！?？`）位置使用通配——可选标点写 `.?`，必选标点写 `.`，不再枚举 `[。.]?`、`[!！①]?` 之类的字符类；OCR 把标点认成其他字符或漏掉时无需逐次补类，整句匹配要求不变。例外：紧邻捕获组或数字的标点（如 `labyrinth.move.summary` 捕获组后的标点、`schedule_onekey.like_reward` 的 `10。`）、参与数值/字段解析的符号（`×`、`+`、`:`、`/`、`~`、千分位 `,`）以及风险/阻断词保持精确或显式字符类。
- `roiOverrides` 首版必须为空对象 `{}`（按语言覆盖 ROI 的独立几何段，待台服实机标定后启用；不挂在词条上）。
- 未引用 key 不允许（由覆盖测试阻断）；预留只用空段/未声明语言表达，不预填未使用文本。

键命名与粒度：

- key = 可复用的**文案词条**，不是节点；全局小写点分 `<领域>.<元素>`，领域≈所属模块/页面（`home.tab.adventure`、`preset_execution.rows.title`、`guide.stage_label`）。
- `common.*` 只放真正跨领域共用的系统词（确认/取消/关闭/返回/NEXT/WIN 等）；拿不准是否共享时按领域拆 key；同一中文在不同语境可对应不同 key。
- 英文/跨语言共用词进 `shared` 或 `common.*`，一词一 key，不把一串英文塞进一个正则。
- 纯数字/符号/通配模式（`^\d{1,3}...$`、计时器、`^.+$`）不进配置，保留为代码常量或节点内联 expected。
- raw 消费侧（直接比对 OCR 原始文本的词表、风险/阻断正则、解析前缀）也按键纳入同一份配置；消费侧内部枚举/规范化 ID 与语言解耦。
- 角色/遗物/Boss/事件目录等数据文件不属于本配置，后续按语言提供数据版本。
- 离线攻略图/视频标题 OCR（`clan_guide_source.py`）读的是中文攻略语料，不是游戏客户端 UI，不属于本配置的多语言迁移对象，保留其固定语料语义。

## 5. 解析、校验与展开

统一模块：`src/pcr_maa/ocr_texts.py`（唯一入口；任何消费方不得自行读配置 JSON）。

公开接口（实现时保持语义稳定）：

- `class OcrTextError(RuntimeError)`：配置/校验/解析错误；消息含错误码与定位信息（key、来源、语言）。
- `load_catalog(path=None) -> Catalog`：严格加载并校验配置（上述全部规则），返回不可变目录对象。
- `session_language(channel=None, *, catalog=None) -> str`：按渠道绑定或“唯一声明语言”规则解析会话语言；否则抛错。
- `begin_session(channel=None, language=None) -> ContextToken` / `end_session(token)`：设置/恢复会话语言（ContextVar）；解析函数默认使用当前会话语言。
- `text(key, *, language=None, catalog=None) -> str`：取静态词条的最终正则；若词条是模板则报错。
- `pattern(key, params=None, *, language=None, catalog=None) -> str`：取静态或模板词条；模板用 `re.escape(str(value))` 填入参数，参数缺失/多余/非法报错；纯静态词条传入 params 报错。
- `matches(key, raw, *, params=None, language=None) -> bool` / `fullmatches(...) -> bool`：raw 消费侧按当前语言用同一模式做 `re.search` / `re.fullmatch`（精确匹配/词表映射用 `fullmatches`；风险正则/子串用 `matches`）。raw 专用词条须在新配置中按原比较语义建锚定模式，不复用语义不同的 expected 键。
- `plain(key, *, language=None) -> str`：把锚定且不含正则元字符的静态 key 解析为纯文本（raw 精确比较/字典键用）；含元字符或未锚定即报错。`read_pipeline_file(path)` 是读取资源 JSON 的公共入口（重复键/编码校验）。
- 模板只做文本参数替换（`re.escape(str(value))`）。需要**正则片段组合**的既有语义（如 `relics._pattern()` 的逐字符分隔符容忍、Boss 名交替 + 等级、阶段交替、逐位 ID 的 `\s*` 拼接、多选一 alternation、`FULL_CP_PATTERN` 片段嵌入）不强行塞进模板参数：保留代码组合逻辑，但其语言相关字面片段（如「当前」「还剩」「次」「第…阶段」「剩余」等）必须来自配置的片段/词条 key，代码只保留正则运算符与动态数据。数据名（角色/遗物/Boss 名录）仍来自数据目录。
- `expand_pipeline_nodes(nodes, *, source='<pipeline>', language=None) -> dict`：遍历 pipeline 节点定义（含 And/Or 嵌套识别子树），返回可直接交给 `override_pipeline` 的载荷：
  - 顶层纯 OCR 叶：`{node: {"expected": <resolved>}}`；
  - 含嵌套 `ocrKey` 的 And/Or 节点：返回重建后的完整 `all_of`/`any_of` 子树（字段级合并对扁平 expected 静默无效）。
  - 参数来源：节点/识别项上的 `"ocrParams": {"name": "value"}`。
- `expand_pipeline_files(resource_dir, *, language=None) -> dict`：读取 `<resource_dir>/pipeline/*.json` 并调用上一函数。
- `install_json_overrides(resource, resource_dir, *, language=None) -> dict`：调用 `expand_pipeline_files` 后 `resource.override_pipeline(payload)`；失败抛错。
- `evidence(key, params=None, *, language=None) -> dict`：诊断证据用，返回 `{"ocrKey": key, "language": lang, "expected": resolved}`；供 Python/C# 诊断记录适配。
- `remember_evidence(name, key, *, params=None, language=None)` / `evidence_for(name)` / `all_evidence()` / `clear_evidence()`：按节点名登记与读取解析后的证据（`expand_pipeline_nodes` 自动登记 pipeline 键节点；Python 工厂在构建节点处尽量调用 `remember_evidence`）。诊断失败快照保留原字段并补充 `ocrKey`/`language`/`expected`（多键节点用 `ocrKeys`/`expectedList` 列表结构）；C# 诊断按 manifest 合并 Python 会话写出的证据。
- 常量：`PLACEHOLDER_EXPECTED`（失败关闭占位，经实测选定的永假模式）；`RAW_OCR_NODES = frozenset({"OptionalSweepWords"})`（显式 raw 豁免；节点也可写 `"ocrRaw": true`）。

展开与失败关闭：

1. base pipeline JSON 中，语言相关的 OCR 节点保留 `recognition`/`roi` 等几何字段，`expected` 写成 `PLACEHOLDER_EXPECTED`（不是文案），并写 `"ocrKey": "<key>"`（模板另写 `"ocrParams": {...}`）。Maa 5.16.1 容忍未知字段并丢弃 `ocrKey`；缺 expected 会变成“任一识别词即命中”的通配节点，所以必须用占位而不是省略 expected。
2. 展开前校验每个 OCR 叶：有 `ocrKey`（且当前语言可解析）→ 进入展开；有真实 `expected`（非占位）且无 `ocrKey` → 视为语言无关模式，保留；两者都没有且不在 `RAW_OCR_NODES`/`ocrRaw` → 报错；`expected` 等于占位却没有 `ocrKey` → 报错。
3. 展开后断言所有 OCR 叶都已得到非占位 `expected`（或显式 raw），7 个含嵌套 OCR 的 And/Or 节点整树覆盖。
4. 校验发生在会话起始、资源装配/任务开始前；任何失败中止任务并给出中文错误（含错误码、key、来源、语言），不静默回退、不跳过节点。

## 6. 接缝（A 方案）

- 钩子一：`agent_entry.py` 的 `AlphaEntry.run` 开头（任何 `context.run_task`/业务逻辑之前）设置会话语言并调用 `context.override_pipeline(expand_pipeline_files(...))`，覆盖 GUI 日常/会战/打轴（MFA owner Resource 先加载 base bundle、Python agent 后启动；`PCRAlphaEntry` 是 DirectHit，此前无 OCR 节点执行）。
- 钩子二：`native.load_resource` 在 `post_bundle` 成功后对自身 Resource 调用 `install_json_overrides(resource, path)`，覆盖 CLI/黎明界/脚本。
- 4 处直接读 pipeline JSON 的代码改走统一解析器：`labyrinth/session.py`、`labyrinth/game_session.py`、`schedule_house.py`、`schedule_quick.py`。
- 注意 Maa `get_node_data()` 返回的是规范化高级形态（`recognition: {"type": "OCR", "param": {"expected": [...]}}`，且未知字段 `ocrKey` 已被丢弃），不是平面创作形态；不可把它传给 `expand_pipeline_nodes`。经 `native.load_resource` 加载的 owner Resource 已由钩子二解析，复制 owner 节点时只需识别该形态、确认不含占位 `(?!)` 并原样传回；仅对平面形态（测试/夹具）调用展开。
- `anchors.py` 与 `home_text.json` 双份镜像由配置统一（anchors 经 `text()`/`ocrKey` 取文本）。
- Python 生成的节点在构建时经 `text()`/`pattern()` 取最终文本（字符串 key 引用，靠覆盖测试保证存在）；pipeline JSON 节点写 `"ocrKey"`。
- C# 只做两类最小适配：① 校准 profile 只留几何与 `ocrKey` 引用后，同步 `PcrClanCalibration.cs`、`PcrClanConsumptionConsent.cs` 的校验与 `PcrClanCalibrationPin.g.cs`/`_clan_calibration_pin.py` 的哈希/Pin 及相关测试；② 诊断证据记录 `ocrKey`、语言、解析后的 `expected`（owner Resource 仍是基节点，不改加载时序）。
- 不改 `AppendBundle`/owner Resource 加载时序。

## 7. 分阶段迁移与验收

所有阶段只做等价搬迁：配置展开出的 `expected` 与原字面量逐字节一致；每个阶段结束时现有测试全绿、行为零变化。

- **阶段① 机制**：配置骨架（结构/语言清单/空或少量初始词条，不改任何现有节点与内联中文）、`ocr_texts.py`、解析/校验/展开、两处钩子（无 `ocrKey` 时零行为变化）、失败关闭与 raw 豁免、配置自检/覆盖测试、打包清单（`build_pcr_player_candidate.py` 等）。可独立评审与回滚。
- **阶段② pipeline JSON**：19 个 pipeline JSON 的语言相关 `expected`（377 条中的语言相关项）迁入配置，节点写 `ocrKey`+占位；7 个嵌套节点整树展开；`anchors.py`/`home_text.json` 统一；测试与工具（`ocr_inventory.py` 等）改走统一解析入口；语言无关模式保留内联 expected。
- **阶段③ Python 生成节点与校准**：Python 生成节点的静态 expected 与动态模板改走 `text()`/`pattern()`；axis/clan 活跃校准 profile 的 expected 外置为 `ocrKey`/配置（profile 只留几何与引用）；同步 index/摘要哈希、C# 校验、Pin 与相关测试；`ocr_diagnostics` 证据补全。
- **阶段④ raw 消费侧**：30 个模块直接比对 OCR 原始文本的词表、风险/阻断正则、解析前缀按 key 读取；内部枚举/规范化 ID 与语言解耦；清理残余内联中文；覆盖测试确认配置无未引用 key、源码无遗漏的语言相关 OCR 字面量。
- **集成验证**：各阶段回归；最终全量公开测试（`-m "not private_replay"`）；打包检查（`build_release.py`、`build_pcr_player_candidate.py`、源码交付）；确认 CHANGELOG 未改动。
- **code-review**：以本轮开始前 `HEAD ec857f9a` 为固定起点，按 code-review 技能从代码标准与规格（本共识）两轴并行评审并修复必要问题。

## 8. 测试策略

- 保留现有中文回归断言（行为回归钉），但改为经统一解析入口展开后的最终值/实际识别行为断言；测试不再直接读原始 JSON 的 `expected`（需要先走统一展开 helper）。
- 新增配置自检：schema/版本/未知字段/重复键、锚定且可编译、语言块对齐与 `shared` 覆盖优先级、模板占位符集合一致、`re.escape` 参数渲染、key 引用完整（引用缺失与未引用都失败）、raw 豁免与失败关闭占位校验。
- 不修改 `CHANGELOG`。

## 9. 风险与未决

- 现有 Maa 5.16.1 容忍未知字段并丢弃 `ocrKey`；未来升级若变严格需重测（占位 `expected` 保留可加载性）。
- 失败关闭占位的具体永假模式需实测选定并写进常量。
- context-only override 不改 owner Resource；诊断证据需按上述补全，避免快照失真。
- 开发 GUI 的 `Release/interface.json` 是旧副本，本文不依赖 interface 的 languages 字段。
- 台服启用前置（另行项目）：繁体 OCR 识别率（现有模型 `keys.txt` 不含常用假名/繁体字）、约 70–90 张含渲染中文的模板图、实机 ROI 校准、TW UI 文案人工标注、渠道接入。
