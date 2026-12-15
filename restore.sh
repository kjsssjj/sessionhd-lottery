#!/usr/bin/env bash
# =============================================================================
# sessionhd-lottery 复刻站 —— 一键复原
#
# 用法（在目标机 root 下）：
#   chmod +x restore.sh
#   ./restore.sh /path/to/backup-sessionhd.tar.gz
#
# 做的事：
#   1. 解包到 /opt（若已存在先备份成 .old-<时间戳>）
#   2. 建/复用 venv 与依赖
#   3. 装 systemd 单元并启动
#   4. 写 nginx 反代（可选，需 --nginx）
#   5. 自检 8 条主路径
#
# 前提：目标机已装 python3.11+、nginx（可选）。数据、素材、token 全部在包里，
# 不依赖任何外部 CDN（已本地化 650M+85M）。
# =============================================================================
set -euo pipefail

TARBALL="${1:-}"
WITH_NGINX="${WITH_NGINX:-0}"
[[ "$2" == "--nginx" ]] && WITH_NGINX=1
SRC=/opt/sessionhd-lottery
PORT="${PORT:-18437}"

if [[ -z "$TARBALL" || ! -f "$TARBALL" ]]; then
  echo "用法: $0 <backup-sessionhd.tar.gz> [--nginx]" >&2
  exit 1
fi

echo "[1/6] 解包"
if [[ -d "$SRC" ]]; then
  mv "$SRC" "${SRC}.old-$(date +%s)"
  echo "     旧目录已改名保留"
fi
tar -xzf "$TARBALL" -C /opt
[[ -d "$SRC" ]] || { echo "解包后没找到 $SRC" >&2; exit 1; }

echo "[2/6] Python 依赖"
cd "$SRC"
if [[ ! -x .venv/bin/python ]]; then
  python3 -m venv .venv
fi
./.venv/bin/pip install -q --upgrade pip
if [[ -f requirements.txt ]]; then
  ./.venv/bin/pip install -q -r requirements.txt
fi

echo "[3/6] 管理口令"
TOKEN_FILE=/root/.sessionhd-admin-token
if [[ ! -s "$TOKEN_FILE" ]]; then
  head -c 10 /dev/urandom | xxd -p > "$TOKEN_FILE"
  chmod 600 "$TOKEN_FILE"
  echo "     已生成新口令 → $TOKEN_FILE"
else
  echo "     复用已有口令 $TOKEN_FILE"
fi
TOKEN=$(cat "$TOKEN_FILE")

echo "[4/6] systemd"
UNIT=/etc/systemd/system/sessionhd.service
if [[ ! -f "$UNIT" ]]; then
  cat > "$UNIT" <<EOF
[Unit]
Description=SessionHD lottery replica
After=network.target

[Service]
Type=simple
WorkingDirectory=$SRC
Environment=SESSIONHD_ADMIN_TOKEN=$TOKEN
Environment=SESSIONHD_PORT=$PORT
ExecStart=$SRC/.venv/bin/python server/run.py
Restart=always
RestartSec=3
StandardOutput=append:/var/log/sessionhd.log
StandardError=append:/var/log/sessionhd.log

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
fi
systemctl enable --now sessionhd
sleep 3
systemctl is-active --quiet sessionhd || {
  echo "服务没起来，看日志：journalctl -u sessionhd -n 50 --no-pager" >&2
  exit 1
}

echo "[5/6] nginx"
if [[ "$WITH_NGINX" == "1" ]]; then
  CONF=/etc/nginx/sites-enabled/lott-zbj
  [[ -f "$CONF" ]] || cat > "$CONF" <<EOF
server {
    listen 80;
    server_name lott.zb-j.com;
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
  nginx -t && systemctl reload nginx
  echo "     注意：HTTPS 证书需自行补（acme.sh / 已有证书）"
else
  echo "     跳过（要装反代加 --nginx）"
fi

echo "[6/6] 自检"
ok=0; bad=0
for p in / /admin/ /screen/ /client/ /clientapp/ /webapps/ /m/setup /m/dictionaries; do
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 8 "http://127.0.0.1:$PORT$p" || echo 000)
  # /admin/ 未登录返回 302 属正常
  if [[ "$code" == "200" || ( "$p" == "/admin/" && "$code" == "302" ) ]]; then
    ok=$((ok+1)); printf '  ✅ %-16s %s\n' "$p" "$code"
  else
    bad=$((bad+1)); printf '  ❌ %-16s %s\n' "$p" "$code"
  fi
done

echo
echo "完成：$ok 条正常，$bad 条异常"
echo "后台   http://127.0.0.1:$PORT/admin/   （未登录会跳 signin.html）"
echo "大屏   http://127.0.0.1:$PORT/screen/"
echo "口令   $TOKEN"
[[ "$bad" == "0" ]] || exit 2
