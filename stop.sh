#!/usr/bin/env bash
# 停止 ./start.sh 启动的服务。
set -euo pipefail
cd "$(dirname "$0")"

pid=$(cat logs/webfetch.pid 2>/dev/null || true)
if [ -z "$pid" ] || ! kill -0 "$pid" 2>/dev/null; then
    echo "服务没有在运行"
    rm -f logs/webfetch.pid
    exit 0
fi
kill "$pid"
for _ in $(seq 1 30); do
    kill -0 "$pid" 2>/dev/null || break
    sleep 0.5
done
if kill -0 "$pid" 2>/dev/null; then
    echo "进程 $pid 没有在 15 秒内退出，强制结束"
    kill -9 "$pid" 2>/dev/null || true
fi
rm -f logs/webfetch.pid
echo "已停止"
