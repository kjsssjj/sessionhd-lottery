#!/usr/bin/env bash
# 交付自检：五端 + 两个补充接口必须 200
BASE="${1:-http://127.0.0.1:18437}"
rc=0
for p in / /admin/ /client/ /clientapp/ /webapps/ /screen/ /m/setup /m/dictionaries; do
  code=$(curl -s -o /dev/null -w '%{http_code}' "$BASE$p")
  printf '%s %s\n' "$code" "$p"
  [ "$code" = 200 ] || rc=1
done
exit $rc
