#!/bin/sh
# 合并版云端/服务器启动脚本（水电费 + 租赁合同 双服务）
# 绑 0.0.0.0；端口默认 8088/8000，可用环境变量覆盖：
#   PORT_ARGS="--water-port 8088 --lease-port 8000" sh run_cloud.sh
set -e
cd "$(dirname "$0")"

export HOST=0.0.0.0

# 生产模式：PROD=1 sh run_cloud.sh（water 走 waitress；线程数用 THREADS 覆盖）
PROD_ARGS=""
if [ -n "$PROD" ] && [ "$PROD" != "0" ]; then
  PROD_ARGS="--prod --threads ${THREADS:-8}"
fi

PY=python3
command -v python3 >/dev/null 2>&1 || PY=python

exec "$PY" run.py ${PROD_ARGS} ${PORT_ARGS:-}
