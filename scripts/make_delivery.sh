#!/usr/bin/env bash
# 组装离线交付包（源码 + 五端产物 + 素材库 + 演示种子 + 部署脚本）。
# 用法： MAIN=/Users/mac/sessionhd-rebuild ./scripts/make_delivery.sh /tmp/new-delivery-dir
# 约束：OUT 必须是**尚不存在**的目录（不覆盖、不删除任何既有目录）。
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
MAIN="${MAIN:-/Users/mac/sessionhd-rebuild}"
OUT="${1:?用法: make_delivery.sh <新目录>}"
if [ -e "$OUT" ]; then
  echo "拒绝执行：$OUT 已存在（请换新路径，本脚本不删除既有目录）" >&2
  exit 2
fi
mkdir -p "$OUT"/{data,output}

rsync -a --exclude .git --exclude __pycache__ \
  "$HERE"/{server,sxhd,engine,capability,scripts,docs,README.md,start.sh,verify_delivery.sh,DELIVERY.md} \
  "$OUT"/
rsync -a "$HERE/deploy" "$OUT/deploy"
rsync -a "$HERE/data/material_cache" "$OUT/data/"

# 种子：演示态 DB + 非敏感 JSON。
# 明确排除：登录凭据(admin_login)、账号表(customers/customer_auth)、验证码、Cookie、
# 以及两个含手机号的采集快照（admin_settings_stash / live-hudong-102）。
rsync -a \
  --exclude 'admin_login.json' --exclude 'customers.json' \
  --exclude 'customer_auth.json' --exclude 'captcha_store.json' \
  --exclude '*.cookies*' --exclude 'admin_settings_stash.json' \
  --exclude 'live-hudong-102.json' \
  "$MAIN"/data/*.json "$OUT/data/"
cp "$MAIN/data/state.db" "$OUT/data/state.db"

rsync -a "$MAIN/avatar" "$OUT/avatar"
for d in admin screen client clientapp webapps; do
  rsync -a "$MAIN/output/$d" "$OUT/output/"
done
cp "$MAIN/output/assets_manifest.json" "$OUT/output/" 2>/dev/null || true

printf '{"path": "/activity/setup/hudong"}' > "$OUT/data/ui_last_path.json"
printf '{"status": "", "user": {}}' > "$OUT/data/verifier_auth.json"
printf '[]' > "$OUT/data/lottery_grants.json"
printf '[]' > "$OUT/data/channels_dispatch.json"

echo "delivery ready: $OUT"
echo "smoke: (cd $OUT && SESSIONHD_PORT=18600 ./start.sh) 再 ./verify_delivery.sh http://127.0.0.1:18600"
