#!/usr/bin/env bash
# 从 5 个产物分仓拼装完整可跑系统（把 output/ 与 avatar/ 合并进本仓克隆）。
# 用法：
#   git clone git@github.com:huqun845-cpu/sessionhd-lottery.git
#   cd sessionhd-lottery
#   在**同一父目录**再克隆 web/admin-ui/admin-static/admin-res-a/admin-res-b 五个仓
#   PARTS_DIR=.. ./scripts/assemble_from_parts.sh
# 之后：./start.sh（+ 可选 ./scripts/seed_demo.sh）
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
PARTS="${PARTS_DIR:?请指定 PARTS_DIR（五个分仓所在父目录）}"
need=(sessionhd-lottery-web sessionhd-lottery-admin-ui sessionhd-lottery-admin-static sessionhd-lottery-admin-res-a sessionhd-lottery-admin-res-b)
for n in "${need[@]}"; do
  [ -d "$PARTS/$n" ] || { echo "缺分仓: $PARTS/$n" >&2; exit 2; }
done

rsync -a "$PARTS/sessionhd-lottery-web/output/" "$HERE/output/"
[ -d "$PARTS/sessionhd-lottery-web/avatar" ] && rsync -a "$PARTS/sessionhd-lottery-web/avatar" "$HERE/"
mkdir -p "$HERE/output/admin"
rsync -a "$PARTS/sessionhd-lottery-admin-ui/output/admin/" "$HERE/output/admin/"
rsync -a "$PARTS/sessionhd-lottery-admin-static/output/admin/cdn-static" "$HERE/output/admin/"
mkdir -p "$HERE/output/admin/cdn-res"
rsync -a "$PARTS/sessionhd-lottery-admin-res-a/output/admin/cdn-res/" "$HERE/output/admin/cdn-res/"
rsync -a "$PARTS/sessionhd-lottery-admin-res-b/output/admin/cdn-res/" "$HERE/output/admin/cdn-res/"

echo "拼装完成：$HERE/output"
echo "自检：./verify_delivery.sh http://127.0.0.1:18437"
