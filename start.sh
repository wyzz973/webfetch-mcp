#!/usr/bin/env bash
# 后台启动服务。日志写到 logs/webfetch.log，进程号记在 logs/webfetch.pid。
# 传给本脚本的参数会原样交给服务，例如：./start.sh --port 9000
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -x .venv/bin/python ]; then
    echo "还没有安装依赖，先运行 ./install.sh" >&2
    exit 1
fi
mkdir -p logs
if [ -f logs/webfetch.pid ] && kill -0 "$(cat logs/webfetch.pid)" 2>/dev/null; then
    echo "服务已经在运行（进程 $(cat logs/webfetch.pid)）。要重启先运行 ./stop.sh"
    exit 0
fi

touch logs/webfetch.log
skip=$(wc -c < logs/webfetch.log | tr -d ' ')
nohup .venv/bin/python main.py serve "$@" >> logs/webfetch.log 2>&1 &
pid=$!
echo "$pid" > logs/webfetch.pid

# 等它真正开始监听（第一次启动要加载的东西多，最多等一分钟）
for _ in $(seq 1 120); do
    if tail -c "+$((skip + 1))" logs/webfetch.log | grep -q "Uvicorn running on"; then
        tail -c "+$((skip + 1))" logs/webfetch.log | grep -E "启动：|令牌|鉴权" || true
        echo "已在后台启动（进程 $pid），日志：logs/webfetch.log"
        exit 0
    fi
    if ! kill -0 "$pid" 2>/dev/null; then
        echo "启动失败，日志最后几行：" >&2
        tail -n 20 logs/webfetch.log >&2
        rm -f logs/webfetch.pid
        exit 1
    fi
    sleep 0.5
done
echo "进程 $pid 还在运行，但一分钟内没有开始监听，请查看 logs/webfetch.log" >&2
exit 1
