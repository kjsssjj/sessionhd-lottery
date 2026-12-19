#!/usr/bin/env bash
# =============================================================================
# sessionhd-lottery 一键部署（代码 + 素材库 + 数据 全在一个包）
#
# 用法（目标机 root）：
#   bash deploy.sh
# 可选：
#   WORK=/root/sessionhd-deploy  PORT=18437  bash deploy.sh
#   LOCAL=1 bash deploy.sh        # 分卷已在本目录时跳过下载
#
# 做 5 件事：下载分卷 → SHA256 校验 → 解包 /opt → venv+依赖 → systemd(+nginx) → 自检
# 前提：python3 (>=3.10) + python3-venv；有 nginx/systemd 更好（没有则只起服务）
# =============================================================================
set -euo pipefail

REPO="kjsssjj/sessionhd-lottery"
TAG="backup-20261215"
BASE="https://github.com/${REPO}/releases/download/${TAG}"
NAME="sessionhd-all-20261215.tar.gz"
SRC="/opt/sessionhd-lottery"
PORT="${PORT:-18437}"
WORK="${WORK:-/root/sessionhd-deploy}"

mkdir -p "$WORK"; cd "$WORK"

echo "[1/6] 取分卷（约 4.4G；断点续传，逐个校验，缺/不完整才下载）"
curl -fsSL --retry 5 --retry-delay 3 -o SHA256SUMS "$BASE/SHA256SUMS"
for p in $(awk '{print $2}' SHA256SUMS | grep "part-"); do
  if [ -s "$p" ] && grep -F "  $p" SHA256SUMS | sha256sum -c - >/dev/null 2>&1; then
    echo "     $p 已完整，跳过"
    continue
  fi
  echo "     下载/续传 $p ..."
  curl -fL --retry 5 --retry-delay 3 -C - -o "$p" "$BASE/$p"
done

echo "[2/6] 校验 SHA256"
grep "^.*  ${NAME}\.part-" SHA256SUMS | sha256sum -c -

echo "[3/6] 解包到 /opt"
if [ -d "$SRC" ]; then
  mv "$SRC" "${SRC}.old-$(date +%s)"
  echo "     旧目录已改名保留"
fi
cat ${NAME}.part-* | tar -xzf - -C /opt
[ -d "$SRC" ] || { echo "解包后没找到 $SRC" >&2; exit 1; }

echo "[3b/6] 覆盖最新代码（GitHub main：/logout 修复、importcj 导入抽奖等）"
mkdir -p "$WORK/code-main"
curl -fsSL --retry 3 "https://github.com/${REPO}/archive/refs/heads/main.tar.gz" -o "$WORK/code-main.tar.gz"
rm -rf "$WORK/code-main"; mkdir -p "$WORK/code-main"
tar -xzf "$WORK/code-main.tar.gz" --strip-components=1 -C "$WORK/code-main"
for d in server engine scripts capability sxhd deploy docs; do
  if [ -d "$WORK/code-main/$d" ]; then mkdir -p "$SRC/$d"; cp -a "$WORK/code-main/$d/." "$SRC/$d/"; fi
done
mkdir -p "$SRC/output/screen/importcj"
if [ -f "$WORK/code-main/output/screen/importcj/index.html" ]; then cp -a "$WORK/code-main/output/screen/importcj/." "$SRC/output/screen/importcj/"; fi
if [ -f "$WORK/code-main/data/importcj_go_initdata.json" ]; then cp -a "$WORK/code-main/data/importcj_go_initdata.json" "$SRC/data/"; fi
echo "     代码/脚本/importcj 页面已覆盖为 main 最新"

echo "[4/6] Python 环境"
cd "$SRC"
if ! python3 -c "import venv" 2>/dev/null; then
  echo "     缺 python3-venv，自动安装 ..."
  (apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3-venv) >/dev/null 2>&1 || true
fi
if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv
fi
./.venv/bin/pip install -q --upgrade pip
./.venv/bin/pip install -q -r requirements.txt

# 后台默认口令统一为 12345678（用户约定；首次部署/重装都一致）
python3 - <<'PY'
import json,hashlib
p='/opt/sessionhd-lottery/data/customers.json'
try:
    d=json.load(open(p))
    for c in d:
        if c.get('mobile')=='13385075162':
            c['pwdHash']=hashlib.pbkdf2_hmac('sha256',b'12345678',c['salt'].encode(),120000).hex()
            c['failCount']='0'
    json.dump(d,open(p,'w'),ensure_ascii=False)
    print('     后台默认口令已设为 12345678')
except Exception as e:
    print('     口令预置跳过:', e)
PY

echo "[5/6] 管理口令 + 服务"
TOKEN_FILE=/root/.sessionhd-admin-token
if [ ! -s "$TOKEN_FILE" ]; then
  head -c 10 /dev/urandom | od -An -tx1 | tr -d ' \n' > "$TOKEN_FILE"
  chmod 600 "$TOKEN_FILE"
  echo "     已生成口令 → $TOKEN_FILE"
fi
TOKEN="$(cat "$TOKEN_FILE")"

if command -v systemctl >/dev/null 2>&1; then
  cat > /etc/systemd/system/sessionhd.service <<EOF
[Unit]
Description=sessionhd lottery replica (lott.zb-j.com)
After=network.target

[Service]
Type=simple
WorkingDirectory=$SRC
Environment=REPLICA_ENGINE=$SRC/engine
Environment=HOST=127.0.0.1
Environment=SESSIONHD_PORT=$PORT
Environment=SESSIONHD_ADMIN_TOKEN=$TOKEN
Environment=PYTHONUNBUFFERED=1
ExecStart=$SRC/.venv/bin/python -u server/run.py
Restart=always
RestartSec=5
StandardOutput=append:/var/log/sessionhd.log
StandardError=append:/var/log/sessionhd.log

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  systemctl enable --now sessionhd
  systemctl restart sessionhd || true
  sleep 3
  systemctl is-active --quiet sessionhd || {
    echo "服务没起来，看日志：journalctl -u sessionhd -n 50 --no-pager" >&2; exit 1; }
else
  echo "     没 systemd，直接后台起：nohup $SRC/.venv/bin/python server/run.py &"
  (cd "$SRC" && SESSIONHD_PORT="$PORT" SESSIONHD_ADMIN_TOKEN="$TOKEN" REPLICA_ENGINE="$SRC/engine" \
     nohup ./.venv/bin/python -u server/run.py >>/var/log/sessionhd.log 2>&1 &)
  sleep 3
fi

if command -v nginx >/dev/null 2>&1; then
  if [ ! -f /etc/nginx/sites-enabled/lott-zbj ]; then
    if [ -f /etc/nginx/ssl/zbj-wild/fullchain.pem ] && [ -f "$SRC/conf/nginx-lott-https.conf" ]; then
      cp "$SRC/conf/nginx-lott-https.conf" /etc/nginx/sites-enabled/lott-zbj
    else
      cat > /etc/nginx/sites-enabled/lott-zbj <<EOF
server {
    listen 80;
    server_name _;
    client_max_body_size 200m;
    location / {
        proxy_pass http://127.0.0.1:$PORT;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_set_header Upgrade \$http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_read_timeout 300s;
    }
}
EOF
    fi
    nginx -t && (systemctl reload nginx || nginx -s reload) || true
  fi
fi

echo "[6/6] 自检"
ok=0; bad=0
for p in / /admin/ /admin/signin.html /screen/ /client/ /clientapp/ /webapps/ /m/setup /m/dictionaries /m/activity/game/beats; do
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 8 "http://127.0.0.1:${PORT}${p}" || echo 000)
  if [ "$code" = "200" ] || [ "$code" = "302" ]; then
    ok=$((ok+1)); printf '  ✅ %-24s %s\n' "$p" "$code"
  else
    bad=$((bad+1)); printf '  ❌ %-24s %s\n' "$p" "$code"
  fi
done

python3 - "$SRC/data/state.db" <<'PY'
import sqlite3, sys
cats = ['answer','beat','boomy','circletouch','cornucopia','energybar','hecombine','horizontal',
        'jumping','lightup','lrclick','lrslide','money','rhythm','shake3d','shoot','slice',
        'sport','tugofwar','vertical','lotdraw','welfare']
c = sqlite3.connect(sys.argv[1])
rows = dict(c.execute("select category, count(*) from winning_round group by category"))
miss = [k for k in cats if rows.get(k, 0) < 1]
print(f"  互动列表数据: {len(cats)-len(miss)}/{len(cats)} 有记录" + ("" if not miss else f" 缺: {miss}"))
sys.exit(1 if miss else 0)
PY

echo
echo "完成：$ok 条正常，$bad 条异常"
echo "后台   http://<本机IP>:$PORT/admin/   （账号 13385075162 / 12345678）"
echo "大屏   http://<本机IP>:$PORT/screen/"
echo "口令   $TOKEN  （/root/.sessionhd-admin-token）"
[ "$bad" = "0" ] || exit 2
