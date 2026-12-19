# 对应源码与第三方许可

向他人提供本版运行包时，同时提供本版匹配的源码包。玩家只需解压运行包；源码包用于查看、修改和构建，不用于启动程序。不要只给旧版源码或空白上游链接来代替本版实际修改源码。

## 许可边界

- 本项目原始 Python、pipeline 和工具代码使用根目录 `LICENSE` 的 MIT 许可。
- 修改后的 MFAAvalonia 界面遵守 GPL-3.0，原文为 `gui/MFAAvalonia/LICENSE`，对应源码在源码包 `gui/MFAAvalonia/`。
- MaaFramework 原生库和 C# binding 遵守 LGPL-3.0；MaaAgentBinary 项目与其内部各组件分别保留原许可，不能用一个许可证覆盖它们。
- 字体、OCR 模型、GUI 第三方库、Python 包和 native vendor 库保留原始许可证及版权信息。旧来源审计是历史材料；本版新增来源和 notice 以 `third_party/materials/MATERIALS.json` 为准。人工验证窗口使用 Microsoft.Web.WebView2，原始许可和 NOTICE 保留在 `docs/licenses/nuget/Microsoft.Web.WebView2/`；WebView2 Evergreen 运行时由系统单独安装，不随包分发。
- 原创替换图标、缺图占位、通知音及文件夹矢量的作者、许可、生成代码和哈希保留在匹配 GUI 源码中。它们不是游戏截图或第三方图片的改色版本。

整个压缩包不统一重许可为 MIT 或 GPL。GPL/LGPL 源码交付和哈希记录不代表游戏官方授权。

## 附带运行时

CPython 的原始许可证汇编保留在 `runtime/python/LICENSE.txt`，第三方 Python 包的许可证和 metadata 在各自 site-packages 目录。

.NET 的原始条款和第三方声明保留在 `runtime/dotnet/LICENSE.txt`、`runtime/dotnet/ThirdPartyNotices.txt`。附带的 Microsoft .NET Library 二进制和 Microsoft Visual C++ 运行库按其原始条款使用和转发，不变更所有权、不得移除声明，不将 Microsoft 的运行时源码改授项目许可。转发附带的 Microsoft 运行时须继续保留原条款，并满足其对分发者及终端用户的适用要求。此说明不限制用户依据 GPL、LGPL 或 MIT 对其他独立组件享有的权利。

## 固定版本源码

源码包附带 MaaFramework 5.16.1、对应的 MaaUtils 和 XDeviceBridge 源码。各归档的提交、下载地址和 SHA-256 见 `third_party/materials/MaaFramework-5.16.1.json`。该清单同时记录 Windows 安装轮子及 MaaDeps v3.0.2 中与轮子一致的 8 个运行库。原始许可随包提供。

源码包也保留 C# binding 5.10.0、固定 MaaAgentBinary、MaaTouch、minitouch、minicap 和所需的第三方源码。旧版 MaaFramework 的归档和来源记录供历史版本核对。

未复制未授权的模拟器 SDK 头文件或原始 SDK DLL。MaaFramework 的 LGPL 包装代码保留，编译相关模拟器接口时需要按上游说明另行取得厂商 SDK 并遵守厂商条款；运行时动态使用玩家已经安装的模拟器组件。完整 MaaDeps 工具归档未重许可或附带，原生依赖版权原文单独保留。

源代码与实际固定版本的关联、第三方声明、独立 GUI 编译及文件映射均有记录，但不宣称历史二进制已逐字节重建。18 个历史 Android29-31 minicap 文件已映射到固定 MaaAgentBinary 载荷；其更早的构建工具链关联仍未证明。OCR 的历史转换工具版本与转换日志也未重现，这些局限保留在来源报告中。

## 游戏素材和使用风险

日常部分沿用有页面约束的文字、颜色和形状识别。公共锚点模块 `src/pcr_maa/anchors.py` 的图标兜底模板位于 `assets/resource/image/anchors/home/icons/`，是维护者从已安装游戏客户端 via adb 拉取的主页 UI 图标，透明区域垫白后按 1280×720 1:1 入库；原始文件名、sha256、变换与权利记录在 `assets/resource/image/anchors/home/icons/SOURCE_NOTICE.json`，游戏图像权利保留，不并入项目 MIT 许可。日常流程目前仍不启用该兜底（`tests/test_pixel_free_resources.py` 断言日常 pipeline 不声明模板），只有黎明界首页交接守卫 `HomeAnchorLayout` 使用它。黎明界集成新增上游识别模板、角色图像和社区数据，分别按 `docs/LABYRINTH_SOURCES.json`、`licenses/labyrinth/` 与各资源包的声明记录来源及许可；不将游戏图像授予项目许可证。维护者的实际日志、证据截图、账号设置和账本不进入交付包。

维护者在玩家授权的国服实机测试中保存了游戏画面。黎明界使用第一区入口的左右立柱和第三区入口平台上、下两处背景识别地图位置。菈比莉丝塔的领队模板和第五区首领龙的左脚模板也裁自国服画面。游戏画面的权利归原权利人。各模板的原帧、裁切坐标和 SHA-256 校验值见[第一区立柱记录](../assets/resource/image/labyrinth/map_survey/SOURCE_NOTICE.json)、[第三区入口背景记录](../assets/resource/image/labyrinth/map_entry_gate/SOURCE_NOTICE.json)和[领队和首领图像记录](../assets/resource/image/labyrinth/map_anchor/SOURCE_NOTICE.json)。

源码包中的首领桥面回放图由 5 张国服实机画面的局部裁图拼成，用于检验怪物遮挡桥面时的连通判断。图像权利归游戏权利人。各原帧的校验值和裁切位置见[桥面识别测试](../tests/test_labyrinth_screen_map_rails.py)。

国服第五区的地图计数测试图只保留三处画面，分别是金币、角色与遗物计数、地图底部按钮。其余区域填黑。测试用它核对 36 名角色、11 件遗物和 5960 金币。图像权利归游戏权利人。[查看源码包中的测试图](../tests/data/labyrinth-map-inventory-r511.png)

本软件非官方产品，不代表游戏权利人认可。是否使用账号自动化由玩家自行评估游戏规则和风险。源码开放不会自动赋予第三方图片、商标或游戏内容的权利。


## 黎明界移植

公会战试刀调用国服兼容的 PCRCalculator v2.11.0。黎明界识屏候选调用 Lanly109 的 PCR Labyrinth Decision System。两者作为本机独立程序运行。计算器采用 MZQ 非商业与源码共享许可证，决策器采用 AGPL-3.0。固定版本源码、原始许可证和校验值见[独立组件清单](../licenses/local-services/SOURCES.json)。适配器源码随 Maa-PCR 相同版本的源码包提供。各上游所用模型和游戏素材沿用各自的许可与来源说明。

上游 `wbero/limingjie-assistant` 固定版本与逐文件关联见 `docs/LABYRINTH_SOURCES.json`。其移植代码保留 CC BY-NC-SA 4.0；协议客户端、Maa、角色数据与各资源保留各自条款，不统一改授 MIT。当前集成供本机候选验证，许可文本与来源记录不推定整体公共分发授权。

角色图鉴与角色头像不再随源码包或运行包分发：客户端通过 `pyproject.toml` 声明、`requirements-runtime.lock` 哈希锁定的 `pcr-data` 依赖（上游 `cofedream/pcr-data` `v0.2.0` release 附件 `pcr_data-0.2.0-py3-none-any.whl`，AGPL-3.0-only；构建运行包时安装到运行时 site-packages，许可与 NOTICE 随该包分发，传递依赖同样以哈希锁定 wheel 提供）在运行时从官方国服数据库与客户端资源包初始化 `assets/character-pack`，该缓存不进入交付包。`src/pcr_maa/character/overrides.json` 仅保留官方库没有的别名与元素属性，字段取自此前已核对的 LandosolRoster 派生图鉴；该派生数据沿用 GPL-3.0，许可文本见 `licenses/labyrinth/GPL-3.0.txt`。
