#!/usr/bin/env bash
# 一键种演示数据：先等本地服务就绪，再用 config_games_default 建轮次/奖品/池。
#   坑 1：config_games_default 走 HTTP 调服务 —— 服务必须先起着。
#   坑 2：它要 import adapters —— 必须带 PYTHONPATH=<repo>/engine。
# 用法： BASE=http://127.0.0.1:18437 ./scripts/seed_demo.sh
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
cd "$HERE"
BASE="${BASE:-http://127.0.0.1:${SESSIONHD_PORT:-18437}}"

echo "[seed] 等待服务: $BASE/m/setup"
ok=0
for _ in $(seq 1 60); do
  if curl -sf "$BASE/m/setup" >/dev/null 2>&1; then ok=1; break; fi
  sleep 1
done
if [ "$ok" != 1 ]; then
  echo "[seed] 服务未就绪：请另开终端先跑 ./start.sh（或 SESSIONHD_PORT=18437 ./start.sh）" >&2
  exit 2
fi

export REPLICA_ENGINE="${REPLICA_ENGINE:-$HERE/engine}"
export PYTHONPATH="$HERE/engine${PYTHONPATH:+:$PYTHONPATH}"
python3 scripts/config_games_default.py
python3 scripts/config_games_default.py --verify-only
echo "[seed] 完成（轮次/奖品/参与池已就绪）"
