# 本地开发环境初始化

首次在 Windows 上准备本仓库的开发与验证环境时按本文操作；日常验证范围与契约说明见[开发与验证](DEVELOPMENT.md)。Windows 是发布与验收环境；Linux 只提供 GUI 界面开发预览（见第 8 节），不生成可发布产物，也不能替代 Windows 检查。

约定：`<仓库>` 指含 `pyproject.toml`、`src/`、`gui/`、`.github/` 的 checkout 根目录。
版本以 CI 契约为准：**CPython 3.13.16**、**.NET SDK 10.0.101**（Windows x64、PowerShell 7）。

## 0. 前置

git；下文命令均在 PowerShell 7 中执行，其余环境逐节安装。

## 1. 安装 CPython 3.13.16

二选一。两种方式装出来的解释器都必须能作为**非 venv** 解释器直接运行（原因见本节末）。

### 方案 A：mise

```powershell
cd <仓库>
mise use python@3.13.16     # 生成本地 mise.toml（已在 .gitignore 中，不入库）并安装
mise ls python              # 应显示 3.13.16
```

版本不随仓库分发，每人本地自己钉住即可；更新版本时重跑 `mise use`。

### 方案 B：官方安装包单独下载安装

```powershell
cd <仓库>
$exe = '.runtime\installers\python-3.13.16-amd64.exe'
New-Item -ItemType Directory -Force (Split-Path $exe) | Out-Null
curl.exe -L -o $exe 'https://www.python.org/ftp/python/3.13.16/python-3.13.16-amd64.exe'   # 约 30 MB

# 当前用户安装并加入 PATH（不需要管理员；去掉 PrependPath=1 则不改 PATH）
Start-Process -FilePath $exe -Wait -ArgumentList '/quiet','InstallAllUsers=0','PrependPath=1','Include_test=0'
python -V                    # 新开终端后应为 3.13.16
```

官方目录 <https://www.python.org/ftp/python/3.13.16/> 同时提供 `.sigstore` / `.asc` 签名供校验。

### 装完：确认版本、准备两套解释器与依赖

```powershell
cd <仓库>
python -V                                       # 应为 3.13.16

# A) 验证用解释器
python -m pip install --require-hashes -r requirements-dev.txt

# B) GUI 运行用的 venv
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --require-hashes -r requirements-dev.txt
```

两套解释器分工不同，缺一不可：

- **A（非 venv）** 供 `scripts/verify.py` 使用。它的契约测试要求 `sys.executable` 就是 socket 的属主进程，而 venv 的 `Scripts\python.exe` 是启动器，会再派生一个子进程，导致测试失败。
- **B（`.venv`）** 是 GUI 运行时的 agent 解释器（`PcrRuntimePaths.ResolvePython` 的顺序为 `runtime/python/python.exe` → `.venv\Scripts\python.exe`）。

## 2. 安装 .NET SDK 10.0.101

`global.json` 用 `rollForward: disable` 精确锁定 SDK，同一 feature band 的其它补丁号都不满足。
下载地址：<https://builds.dotnet.microsoft.com/dotnet/Sdk/10.0.101/dotnet-sdk-10.0.101-win-x64.exe>

```powershell
cd <仓库>
$exe = '.runtime\installers\dotnet-sdk-10.0.101-win-x64.exe'
New-Item -ItemType Directory -Force (Split-Path $exe) | Out-Null
curl.exe -L -o $exe 'https://builds.dotnet.microsoft.com/dotnet/Sdk/10.0.101/dotnet-sdk-10.0.101-win-x64.exe'
(Get-FileHash $exe -Algorithm SHA512).Hash   # 见官方 release-metadata 公布的校验值

Start-Process -FilePath $exe -ArgumentList '/install','/quiet','/norestart' -Verb RunAs -Wait
dotnet --version                             # 必须输出 10.0.101
```

## 3. 填充 NuGet 缓存

`scripts/verify.py` 的 gui 检查只做**离线**锁定恢复（`NuGet.Offline.Config` 里只有本地缓存一个源），因此这一步是验证的前置条件。

```powershell
cd <仓库>
$common = '--locked-mode','--disable-parallel','-p:Platform=x64','-p:Configuration=Release','-p:UsedAvaloniaProducts=','-p:NuGetAudit=false'

dotnet restore gui\MFAAvalonia\MFAAvalonia.Desktop\MFAAvalonia.Desktop.csproj -r win-x64 @common
dotnet restore gui\MFAAvalonia\PcrUpdate.Tests\PcrUpdate.Tests.csproj -r win-x64 @common
dotnet restore gui\MFAAvalonia\PcrProfileSwitch.Tests\PcrProfileSwitch.Tests.csproj @common
dotnet restore gui\MFAAvalonia\PcrLabyrinthCredentials.Tests\PcrLabyrinthCredentials.Tests.csproj @common
dotnet restore gui\MFAAvalonia\PcrLabyrinthAccounts.Tests\PcrLabyrinthAccounts.Tests.csproj @common
dotnet restore gui\MFAAvalonia\PcrLabyrinthRatings.Tests\PcrLabyrinthRatings.Tests.csproj @common
```

- 前两个项目必须带 `-r win-x64`，否则 `--locked-mode` 报 `NU1004`（锁定文件的 RID 与项目不一致）。
- 失败可直接重跑同一条命令，已下载的包会跳过。
- 完成判据：6 条都 `Restored ...`，缓存约 130 个包、2.8 GB，位于 `%USERPROFILE%\.nuget\packages`。
- 如有必要可配置镜像源加速下载。

## 4. 验证

首次运行公开回归前，先执行 `python -X utf8 -B scripts\init-character-data.py` 生成角色数据包；需要联网，或复用已有的 `%USERPROFILE%\.pcr_data` 缓存。

```powershell
cd <仓库>
python -X utf8 -B scripts\verify.py gui      # GUI 契约，几分钟
python -X utf8 -B scripts\verify.py public   # 公开 Python 回归，20 分钟量级
python -X utf8 -B scripts\verify.py all      # 两者依次执行
```

- `python` 必须解析到**非 venv** 的 3.13.16：`python -c "import sys; print(sys.prefix == sys.base_prefix)"` 应为 `True`。
- 结果在 `.runtime/verification/<UTC时间>/result.json`，`status=passed` 才表示该范围全部通过。
- 它不等于发行验收：不打包、不连接设备，不含 CI 的 Bundled Runtime Checks 与密钥扫描。

## 5. 启动 GUI

### 首次

```powershell
cd <仓库>
$app = 'gui\MFAAvalonia\bin\x64\Release'
Set-Content "$app\pcr-repository.txt" (Get-Location).Path -NoNewline    # 绑定 checkout，标题显示「开发模式」
Copy-Item interface.json "$app\interface.json" -Force                 # 任务列表来源
New-Item -ItemType Junction -Path "$app\assets" -Target "$PWD\assets"  # 资源实时同步；只在跑任务时必需
```

### 日常开发

```powershell
cd <仓库>
dotnet build gui\MFAAvalonia\MFAAvalonia.Desktop\MFAAvalonia.Desktop.csproj -c Release -r win-x64 -p:Platform=x64 -p:UsedAvaloniaProducts= --no-restore
if ($LASTEXITCODE -ne 0) { throw 'GUI 编译失败。' }
python -X utf8 -B scripts\prepare_dev_native.py
if ($LASTEXITCODE -ne 0) { throw 'GUI 的 MaaFramework 原生库准备失败。' }
Start-Process 'gui\MFAAvalonia\bin\x64\Release\MFAAvalonia.exe'
```

成功标志：标题 `MFA 任务管理器 Maa-PCR（开发模式） | PCR Alpha <版本>`。编译前必须先关 GUI，否则 DLL 被占用。开发模式标题还会追加 ` · <分支名>`；多 worktree 并行开发、单实例限制和零设备设置诊断模式见[开发与验证](DEVELOPMENT.md)的「多 worktree 并行开发与 GUI 核对」。

每次编译后、启动任务前运行 `prepare_dev_native.py`。它从开发 GUI 实际使用的 Python 环境读取锁定的 `maafw`，将同一份原生库复制到 GUI。只使用 NuGet 编译输出时，窗口能打开，但启动任务可能因 GUI 与 Agent 使用不同的协议而失败。只检查界面且未安装 Agent 的工作树可直接打开窗口。

### 可选：生成一条命令启动的本地脚本

把上面两段合成一个本地脚本（含运行状态检查、首次装配和增量编译）。脚本发现当前 checkout 的程序仍在运行时会退出，需先手动关闭；其他目录的同名程序不受影响。`.runtime/` 已 gitignore，脚本只存在于本机：

```powershell
cd <仓库>
New-Item -ItemType Directory -Force .runtime | Out-Null
@'
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $PSCommandPath)   # 本脚本需放在 <仓库>\.runtime\
$app  = Join-Path $root 'gui\MFAAvalonia\bin\x64\Release'

$exe = [IO.Path]::GetFullPath((Join-Path $app 'MFAAvalonia.exe'))
foreach ($candidate in @(Get-Process MFAAvalonia -ErrorAction SilentlyContinue)) {
    try { $candidatePath = [IO.Path]::GetFullPath($candidate.Path) }
    catch { throw "无法确认进程 $($candidate.Id) 的程序路径，本次未修改文件或启动程序。" }
    if ([string]::Equals($candidatePath, $exe, [StringComparison]::OrdinalIgnoreCase)) {
        throw '当前开发程序仍在运行，请先在程序中停止任务并正常关闭窗口。'
    }
}

Set-Content (Join-Path $app 'pcr-repository.txt') $root -NoNewline
Copy-Item (Join-Path $root 'interface.json') (Join-Path $app 'interface.json') -Force
if (-not (Test-Path (Join-Path $app 'assets'))) {
    New-Item -ItemType Junction -Path (Join-Path $app 'assets') -Target (Join-Path $root 'assets') | Out-Null
}

if ($args -notcontains '-NoBuild') {
    dotnet build (Join-Path $root 'gui\MFAAvalonia\MFAAvalonia.Desktop\MFAAvalonia.Desktop.csproj') `
        -c Release -r win-x64 -p:Platform=x64 -p:UsedAvaloniaProducts= --no-restore -v:minimal
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}
if ((Test-Path (Join-Path $root 'runtime/python/python.exe')) -or (Test-Path (Join-Path $root '.venv/Scripts/python.exe'))) {
    python -X utf8 -B (Join-Path $root 'scripts/prepare_dev_native.py')
    if ($LASTEXITCODE -ne 0) { throw 'GUI 的 MaaFramework 原生库准备失败。' }
}
Start-Process (Join-Path $app 'MFAAvalonia.exe')
'@ | Set-Content -Encoding utf8 .runtime\run-gui.ps1
```

之后：

```powershell
.\.runtime\run-gui.ps1            # 编译 + 启动
.\.runtime\run-gui.ps1 -NoBuild   # 只启动
```

## 6. 改了哪里要重启

| 改了 | 要做什么 |
|---|---|
| `gui/MFAAvalonia/**` | 关 GUI → `dotnet build` → 启动 |
| `interface.json` | 重新拷到 exe 目录 → 重启 GUI |
| `assets/**` | 重启 GUI（junction 已同步，无需拷贝） |
| `src/pcr_maa/**`、`scripts/**` | 重启任务即可，不用重启 GUI |

运行数据与日志在 exe 目录：`config\`、`pcr-alpha-v1\`、`logs\log-YYYYMMDD.log`、`temp\`。

## 7. 常见问题

1. **`Owned Agent TCP connection is absent`**：`verify.py` 用了 venv 解释器。venv 的 `python.exe` 是启动器，会再派生一个子进程，契约测试因此匹配不到 socket。改用非 venv 的解释器。
2. **`A compatible .NET SDK was not found`**：SDK 不是 10.0.101。
3. **GUI 能开但任务列表为空**：exe 目录缺 `interface.json`，程序会静默生成空模板。
4. **开始任务报「Python 运行环境缺失」**：`.venv` 被删除。

日志里的 `PluginMgr ... native/plugins ... could not be found` 是 MaaFramework 的正常噪音，不影响运行。

## 8. Linux GUI 界面开发（预览，不用于发布）

本节只解决在 Linux 桌面上修改 `gui/MFAAvalonia/**` 后快速查看界面的问题。预览程序不启动 Python Agent、不连接设备、不执行任务，也不生成可发布产物；发行构建、GUI 契约检查和真机验收仍在 Windows 上执行。

### 前提

- Linux x86_64 桌面；本次只在 X11 下验证，Wayland 会话需能通过 XWayland 运行；
- `rsync`、`curl`；
- Avalonia 运行库：Debian/Ubuntu/Mint 上的 `libx11-6`、`libice6`、`libsm6`、`libfontconfig1`（桌面版通常已安装）；
- 首次构建需要网络：脚本按 `global.json` 下载对应版本的 .NET SDK，并从 NuGet 还原包。

### 命令

```bash
bash scripts/linux-gui-dev.sh          # 增量构建并启动（默认）
bash scripts/linux-gui-dev.sh build    # 只构建
bash scripts/linux-gui-dev.sh run      # 只启动
bash scripts/linux-gui-dev.sh setup    # 只检查环境并安装 SDK
bash scripts/linux-gui-dev.sh check-running  # 只检查预览是否在运行（自检用）
```

脚本只写 `.runtime/`：

- SDK 安装到 `.runtime/tools-dotnet/<global.json 版本>`；
- 源码先复制到 `.runtime/linux-build/gui` 再发布，避免改写仓库中的 `packages.lock.json`；
- 产物在 `.runtime/linux-gui`，脚本在其中生成指向仓库根的 `pcr-repository.txt`，并链接 `interface.json` 与 `assets`；
- 构建或启动前会检查同一产物目录的程序是否仍在运行；单实例模式下须先正常关闭旧窗口。

建议用当前桌面用户运行；以 root 构建或启动会让 `.runtime` 下的 SDK、配置和日志归属 root，之后普通用户可能无法覆盖。

成功标志：标题 `MFA 任务管理器 Maa-PCR（开发模式） | ...`。

### 可用范围与已知限制

主窗口、配置页、设置页和静态日志面板可用于界面调整。以下操作在 Linux 上不可用，属于预期：

- 「开始任务」依赖 Windows Job Object 管理 Agent，会抛 `PlatformNotSupportedException`；
- 账号凭据的保存与读取依赖当前 Windows 用户 DPAPI；
- 内嵌验证码窗口依赖 WebView2，只能回退系统浏览器或不可用；
- 检查更新和安装更新使用 Windows PowerShell 链路。

启动日志中的 `PluginMgr ... native/plugins` 和「跨平台数据解密失败」是正常噪音。运行数据在 `.runtime/linux-gui/pcr-alpha-v1/config`、`.runtime/linux-gui/logs`，与 Windows 安装隔离。

### 改动生效

- `gui/MFAAvalonia/**`：重新执行 `build`，关闭旧窗口后重新启动；
- `interface.json`、`assets/**`：产物中是链接，通常只需重启 GUI；
- `src/pcr_maa/**`、`scripts/**`：界面预览不加载 Python，改这些不需要重启预览。

Linux 预览不能替代 Windows 上的 GUI 契约检查、发行构建或真机验收；`scripts/verify.py gui` 在非 Windows 上会直接拒绝。
