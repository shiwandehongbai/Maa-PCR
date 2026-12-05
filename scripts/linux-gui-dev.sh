#!/usr/bin/env bash
# Linux GUI 界面开发预览：构建并启动 linux-x64 版本。
#
# 只写 .runtime/：不启动 Python Agent、不连接设备、不执行任务，也不生成可发布产物。
# Windows 仍是唯一发布与验收环境；GUI 契约检查必须继续在 Windows 上运行。
set -euo pipefail

# 解析实际路径：从符号链接或别名 checkout 调用时，/proc/<pid>/exe 的比较
# 也必须落在同一物理路径上，否则运行中的预览挡不住重新构建。
SCRIPT=$(readlink -f "${BASH_SOURCE[0]}")
ROOT=$(cd "$(dirname "$SCRIPT")/.." && pwd -P)
RID=linux-x64
PLATFORM=x64
BUILD="$ROOT/.runtime/linux-build"
APP="$ROOT/.runtime/linux-gui"
TOOLS="$ROOT/.runtime/tools-dotnet"
PROJECT_REL=gui/MFAAvalonia/MFAAvalonia.Desktop/MFAAvalonia.Desktop.csproj
APP_EXE="$APP/MFAAvalonia"

info() { printf '==> %s\n' "$*"; }
warn() { printf '警告：%s\n' "$*" >&2; }
die() { printf '错误：%s\n' "$*" >&2; exit 1; }

warn_if_root() {
    if [ "$(id -u)" -eq 0 ]; then
        warn "以 root 运行会把 .runtime 下的文件写成 root 所有；建议用当前桌面用户。"
    fi
}

usage() {
    cat <<'EOF'
用法：bash scripts/linux-gui-dev.sh [命令]

  all      构建后启动（默认）
  build    只增量构建并装配 .runtime/linux-gui
  run      只启动已构建的程序
  setup    只检查环境并安装固定版本的 .NET SDK
  check-running  只检查预览是否在运行（自检/测试用；运行中退出码 1）
  -h, --help  显示本说明

约束：
  - 仅支持 Linux x86_64 桌面；
  - 构建前必须先关闭同一 .runtime/linux-gui 下的旧窗口；
  - 产物和 SDK 都在 .runtime/，仓库的 packages.lock.json 不会被改写。
EOF
}

check_arch() {
    [ "$(uname -s)" = Linux ] || die "本脚本只支持 Linux"
    [ "$(uname -m)" = x86_64 ] || die "当前只验证了 x86_64；其他架构需要补充 RID 与 Platform"
}

sdk_version() {
    sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$ROOT/global.json" | head -n 1
}

check_deps() {
    command -v rsync >/dev/null 2>&1 || die "缺少 rsync（Debian/Ubuntu/Mint：sudo apt install rsync）"
    command -v curl >/dev/null 2>&1 || die "缺少 curl（Debian/Ubuntu/Mint：sudo apt install curl）"
    local missing=() lib
    for lib in libX11.so.6 libICE.so.6 libSM.so.6 libfontconfig.so.1; do
        ldconfig -p 2>/dev/null | grep -q "$lib" || missing+=("$lib")
    done
    if [ "${#missing[@]}" -gt 0 ]; then
        warn "缺少 Avalonia 依赖：${missing[*]}"
        warn "Debian/Ubuntu/Mint 可安装：sudo apt install libx11-6 libice6 libsm6 libfontconfig1"
    fi
}

ensure_sdk() {
    local version
    version=$(sdk_version)
    [ -n "$version" ] || die "无法从 global.json 读取 SDK 版本"
    SDK_DIR="$TOOLS/$version"
    if [ ! -x "$SDK_DIR/dotnet" ]; then
        info "安装 .NET SDK $version 到 $SDK_DIR"
        mkdir -p "$TOOLS"
        local installer="$TOOLS/dotnet-install.sh"
        [ -s "$installer" ] || curl -fsSL https://dot.net/v1/dotnet-install.sh -o "$installer"
        bash "$installer" --version "$version" --install-dir "$SDK_DIR" --no-path
    fi
    [ -x "$SDK_DIR/dotnet" ] || die "SDK 不可用：$SDK_DIR"
}

running_pid() {
    local pid exe expected
    expected=$(readlink -f "$APP_EXE" 2>/dev/null || true)
    [ -n "$expected" ] || expected=$APP_EXE
    for pid in $(pgrep -x MFAAvalonia 2>/dev/null || true); do
        exe=$(readlink -f "/proc/$pid/exe" 2>/dev/null || true)
        if [ "$exe" = "$expected" ]; then
            echo "$pid"
            return 0
        fi
    done
    return 1
}

require_not_running() {
    local pid
    if pid=$(running_pid); then
        die "当前 checkout 的 GUI 仍在运行（PID $pid）；请先在程序中停止任务并正常关闭窗口"
    fi
}

build() {
    require_not_running
    ensure_sdk
    info "同步 gui/ 到 $BUILD/gui"
    mkdir -p "$BUILD/gui"
    rsync -a --delete --exclude bin --exclude obj "$ROOT/gui/" "$BUILD/gui/"
    info "发布 $RID 到 $APP"
    (
        cd "$BUILD"
        DOTNET_ROOT="$SDK_DIR" "$SDK_DIR/dotnet" publish "$PROJECT_REL" \
            -c Release -r "$RID" -p:Platform="$PLATFORM" \
            -p:RestoreLockedMode=false -p:UsedAvaloniaProducts= \
            -o "$APP" --nologo
    )
    ln -sfn ../../interface.json "$APP/interface.json"
    ln -sfn ../../assets "$APP/assets"
    printf '%s\n' "$ROOT" > "$APP/pcr-repository.txt"
    info "构建完成：$APP"
    info "运行数据在 $APP/{pcr-alpha-v1/config,logs}，与 Windows 安装互不影响"
}

run() {
    ensure_sdk
    require_not_running
    if [ -z "${DISPLAY:-}" ] && [ -z "${WAYLAND_DISPLAY:-}" ]; then
        die "没有图形会话（DISPLAY/WAYLAND_DISPLAY 为空）；请在桌面终端中运行"
    fi
    [ -x "$APP_EXE" ] || die "未找到 $APP_EXE；请先执行 bash scripts/linux-gui-dev.sh build"
    info "启动 $APP_EXE"
    exec env DOTNET_ROOT="$SDK_DIR" "$APP_EXE"
}

main() {
    case "${1:-all}" in
        all)
            warn_if_root
            check_arch
            check_deps
            build
            run
            ;;
        build)
            warn_if_root
            check_arch
            check_deps
            build
            ;;
        run)
            warn_if_root
            check_arch
            run
            ;;
        setup)
            warn_if_root
            check_arch
            check_deps
            ensure_sdk
            info "环境就绪：$SDK_DIR"
            ;;
        check-running)
            check_arch
            if pid=$(running_pid); then
                printf 'running %s\n' "$pid"
                exit 1
            fi
            printf 'idle\n'
            ;;
        -h | --help)
            usage
            ;;
        *)
            usage >&2
            exit 2
            ;;
    esac
}

main "$@"
