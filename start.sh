#!/usr/bin/env bash
# 抽奖系统启动脚本：需 Python 3.11 + requirements.txt 依赖
cd "$(dirname "$0")"
export REPLICA_ENGINE="$PWD/engine"
exec env -u PYTHONPATH -u VIRTUAL_ENV \
  HOST="${HOST:-127.0.0.1}" SESSIONHD_PORT="${SESSIONHD_PORT:-18437}" \
  python3 -u server/run.py
