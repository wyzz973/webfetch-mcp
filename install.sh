#!/usr/bin/env bash
# 一次性安装：建虚拟环境、装依赖、装浏览器，最后做一遍自检。可以重复运行。
#
#   ./install.sh                  正常安装
#   CN_MIRROR=1 ./install.sh      依赖和浏览器都从国内镜像下载
#   SKIP_BROWSER=1 ./install.sh   不下载浏览器（机器上已有 Chrome / Edge，或不打算用浏览器渲染）
#   PYTHON=/usr/bin/python3.12 ./install.sh   指定用哪个 Python 建虚拟环境（没有 uv 时）
set -euo pipefail
cd "$(dirname "$0")"

say() { printf '\n==> %s\n' "$*"; }

if [ "${CN_MIRROR:-0}" = "1" ]; then
    export PIP_INDEX_URL="${PIP_INDEX_URL:-https://pypi.tuna.tsinghua.edu.cn/simple}"
    export PLAYWRIGHT_DOWNLOAD_HOST="${PLAYWRIGHT_DOWNLOAD_HOST:-https://npmmirror.com/mirrors/playwright}"
fi

# ---------------------------------------------------------------- 虚拟环境
if [ ! -x .venv/bin/python ]; then
    if command -v uv >/dev/null 2>&1; then
        say "用 uv 建虚拟环境（没有合适的 Python 时它会自己下载一个）"
        uv venv .venv
    else
        PYTHON="${PYTHON:-python3}"
        if ! command -v "$PYTHON" >/dev/null 2>&1 || ! "$PYTHON" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'; then
            cat >&2 <<MSG
需要 Python 3.11 或更高版本，而 "$PYTHON" 不存在或版本太低。两个办法任选其一：
  1. 安装 uv，它会自己准备合适的 Python，然后重新运行本脚本：
         pip install uv      或      curl -LsSf https://astral.sh/uv/install.sh | sh
  2. 装好 Python 3.11 以上的版本后指定它：
         PYTHON=/usr/bin/python3.12 ./install.sh
MSG
            exit 1
        fi
        say "用 $("$PYTHON" --version 2>&1) 建虚拟环境"
        if ! "$PYTHON" -m venv .venv; then
            rm -rf .venv
            echo "建虚拟环境失败。Debian / Ubuntu 上先执行：apt install python3-venv" >&2
            exit 1
        fi
    fi
fi
if ! .venv/bin/python -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'; then
    echo "现有的 .venv 用的是 $(.venv/bin/python --version 2>&1)，版本太低。删除 .venv 目录后重新运行本脚本。" >&2
    exit 1
fi

# ---------------------------------------------------------------- 依赖
say "安装依赖（版本以 requirements.txt 为准）"
if command -v uv >/dev/null 2>&1; then
    uv pip install --python .venv/bin/python -r requirements.txt ${PIP_INDEX_URL:+--index-url "$PIP_INDEX_URL"}
else
    .venv/bin/python -m pip install --quiet --upgrade pip
    .venv/bin/python -m pip install -r requirements.txt
fi

# ---------------------------------------------------------------- 浏览器
is_root_linux() { [ "$(uname -s)" = "Linux" ] && [ "$(id -u)" = "0" ]; }
driver_works() { .venv/bin/python -m playwright --version >/dev/null 2>&1; }

# 控制浏览器靠的是 Playwright 自带的一个驱动程序。精简安装的 Linux 常缺它需要的 libatomic 库
# （arm64 上必需），缺了它浏览器既装不上也启动不了，所以先确认这一步。
if ! driver_works && is_root_linux; then
    say "补装 Playwright 驱动程序需要的系统库 libatomic"
    if command -v apt-get >/dev/null 2>&1; then
        export DEBIAN_FRONTEND=noninteractive
        apt-get update -qq && apt-get install -y -qq --no-install-recommends libatomic1 || true
    elif command -v dnf >/dev/null 2>&1; then
        dnf install -y -q libatomic || true
    elif command -v yum >/dev/null 2>&1; then
        yum install -y -q libatomic || true
    fi
fi
if ! driver_works; then
    cat >&2 <<MSG

Playwright 的驱动程序起不来，浏览器渲染暂时用不了：
    $(.venv/bin/python -m playwright --version 2>&1 | head -n 2)
常见原因是系统缺少 libatomic 这个库。用 root 执行下面一条后重新运行本脚本：
    Debian / Ubuntu：apt install libatomic1          CentOS / RHEL：yum install libatomic
服务可以照常启动，只是必须执行脚本才有内容的页面会抓不全。
MSG
    SKIP_BROWSER=1
fi

install_browser() {
    if is_root_linux && command -v apt-get >/dev/null 2>&1; then
        # Debian / Ubuntu 且是 root：连同 Chromium 需要的系统库一起装
        .venv/bin/python -m playwright install --with-deps chromium
    else
        .venv/bin/python -m playwright install chromium
    fi
}

if [ "${SKIP_BROWSER:-0}" = "1" ]; then
    say "跳过浏览器下载"
else
    say "安装浏览器 Chromium（用来渲染必须执行脚本才有内容的页面）"
    if ! install_browser; then
        if [ -z "${PLAYWRIGHT_DOWNLOAD_HOST:-}" ]; then
            say "下载失败，改从国内镜像重试"
            export PLAYWRIGHT_DOWNLOAD_HOST="https://npmmirror.com/mirrors/playwright"
            install_browser || echo "浏览器仍然没有装上，服务可以照常启动，但必须执行脚本才有内容的页面会抓不全。" >&2
        else
            echo "浏览器没有装上，服务可以照常启动，但必须执行脚本才有内容的页面会抓不全。" >&2
        fi
    fi
    if [ "$(uname -s)" = "Linux" ] && { ! is_root_linux || ! command -v apt-get >/dev/null 2>&1; }; then
        cat <<'MSG'

提示：这次没有安装 Chromium 需要的系统库（只有 Debian / Ubuntu 上以 root 运行本脚本时才会自动装）。
如果下面的自检报告浏览器不可用：
  Debian / Ubuntu：sudo .venv/bin/python -m playwright install-deps chromium
  其他发行版：装一个 Google Chrome 或 Microsoft Edge，服务会自动使用系统里的浏览器
MSG
    fi
fi

# ---------------------------------------------------------------- 自检
say "自检"
.venv/bin/python main.py check || true

cat <<'MSG'

安装完成。
  前台启动：python3 main.py
  后台启动：./start.sh        停止：./stop.sh
  配置：把 .env.example 复制成 .env 再改，启动时会自动读取
MSG
