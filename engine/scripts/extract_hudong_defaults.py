#!/usr/bin/env python3
"""从 admin 的编辑组件里挖出各功能的**默认配置对象**

这些组件形如：
    let n = l({patternCode:`points_default`, type:`personal`, ..., pointsPrizeList:[...]})
把这段对象字面量抽出来，转成 JSON 骨架，就是 POST /m/activity/hudong/setting 的 body。
"""
import glob
import json
import os
import re

ROOT = '/Users/mac/sessionhd-rebuild'

# 功能 code → 编辑组件文件名前缀
WANT = {
    'box': ['BoxEdit'],
    'pachinko': ['PachinkoEdit'],
    'points': ['Points-CcHPy_uR', 'Points'],
    'reward': ['RewardEdit', 'Reward'],
    'live': ['LiveEdit', 'Live'],
    'grab_packet': ['GrabPacketEdit', 'GrabPacket'],
    'lotdraw': ['LotdrawEdit'],
    'photodraw': ['PhotodrawEdit'],
    'wish': ['Wish'],
    'rush': ['RushEdit', 'Rush'],
    'sale': ['SaleEdit', 'Sale'],
    'auction': ['AuctionEdit', 'Auction'],
    'faq': ['FaqEdit', 'Faq'],
    'leave': ['LeaveEdit', 'Leave'],
    'honored': ['Honored'],
    'contract': ['ContractEdit', 'Contract'],
}


def find_obj(s, start):
    """从 start 处的 '{' 起做括号配对，返回对象字面量文本"""
    i = s.find('{', start)
    if i < 0:
        return None
    depth, j = 0, i
    in_s = None
    while j < len(s):
        c = s[j]
        if in_s:
            if c == '\\':
                j += 2
                continue
            if c == in_s:
                in_s = None
        elif c in '`"\'':
            in_s = c
        elif c == '{':
            depth += 1
        elif c == '}':
            depth -= 1
            if depth == 0:
                return s[i:j + 1]
        j += 1
    return None


def to_jsonish(txt):
    """把 JS 对象字面量粗转 JSON：反引号->双引号，去 void 0，键加引号"""
    t = txt
    t = re.sub(r'`([^`]*)`', lambda m: json.dumps(m.group(1)), t)
    t = re.sub(r'(\b[\w$]+)\s*:', lambda m: json.dumps(m.group(1)) + ':', t)
    t = t.replace('void 0', 'null').replace('!0', 'true').replace('!1', 'false')
    t = re.sub(r"'([^']*)'", lambda m: json.dumps(m.group(1)), t)
    t = re.sub(r',\s*([}\]])', r'\1', t)
    return t


out = {}
for code, prefixes in WANT.items():
    for pre in prefixes:
        hits = sorted(glob.glob(f'{ROOT}/output/admin/assets/{pre}*.js'))
        if not hits:
            continue
        s = open(hits[0], encoding='utf-8', errors='replace').read()
        # 找形如 {patternCode:`xxx_...` 的默认对象
        for m in re.finditer(r'\{[^{}]{0,80}?patternCode\s*:', s):
            obj = find_obj(s, m.start())
            if not obj or len(obj) < 60:
                continue
            try:
                j = json.loads(to_jsonish(obj))
            except Exception:
                continue
            out[code] = {'file': os.path.basename(hits[0]), 'default': j}
            break
        if code in out:
            break

for code, v in out.items():
    print("=" * 70)
    print(f"{code}   ({v['file']})")
    print(json.dumps(v['default'], ensure_ascii=False, indent=1)[:700])
    print()

json.dump(out, open(f'{ROOT}/data/real/admin__hudong_defaults.json', 'w', encoding='utf-8'),
          ensure_ascii=False, indent=1)
print(f"共 {len(out)} 个功能默认配置 → data/real/admin__hudong_defaults.json")
