"""页面验收公共段 —— 结果累加 / 控制台错误分层 / 服务就绪等待（唯一实现）。

能力 / 判据 / 反例
------------------
能力：verify_* 页面验收脚本的公共段：
      · check/note —— 验收结果与观测累加（RESULTS/SEEN 模块级单例）
      · js_contract_errors / media_layer_errors —— Chrome 控制台错误的两层
        分类（契约层 TypeError/ReferenceError；媒体层 NotSupportedError/空源）
      · wait_http —— 独立服务就绪轮询
      · dec —— 密文 WS 帧解码（heart 原样透传）
判据：三个消费脚本（verify_lottery_pages / verify_winning_pages /
      verify_lottery_screen）删掉本地实现后 import 本模块，`--help` 与
      主流程行为不变；对同一组控制台错误输入，分类结果与迁前逐字节一致。
反例：本模块不存在时，js_contract_errors 曾有 3 份副本、dec 有 6 份 ——
      改一处不同步，「同一个 TypeError 算不算契约错误」在不同验收脚本里
      答案不同（漂移即静默假绿/假红）。

来源：从上述三个脚本抽出（2026-12-06，E4 能力沉淀）。调用方通过
`from capability.page_checks import (...)` 使用同名符号，调用点零改动；
唯一签名变化：wait_http(base, timeout)（原 lottery_pages/screen 版用闭包
全局 BASE，现显式传参）。
"""
import json
import time
import urllib.request

from sxhd import crypto

RESULTS = []   # (page, ok, label, detail)
SEEN = []      # 观测发现（不影响退出码）


def check(ok, page, label, detail=''):
    RESULTS.append((page, bool(ok), label, detail))
    print(('  ✓ ' if ok else '  ✗ ') + '[%s] %s%s'
          % (page, label, (' | ' + str(detail)[:140]) if detail else ''), flush=True)


def note(page, msg):
    SEEN.append('[%s] %s' % (page, msg))
    print('    [观测] [%s] %s' % (page, msg), flush=True)


def js_contract_errors(errs):
    signs = ('TypeError', 'ReferenceError', 'is not a function', 'Cannot read')
    return [e for e in errs if any(s in e for s in signs)]


def media_layer_errors(errs):
    return [e for e in errs if 'no supported sources' in e
            or 'MEDIA_ELEMENT_ERROR' in e or 'NotSupportedError' in e]


def wait_http(base, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        try:
            with urllib.request.urlopen(base + '/', timeout=2) as r:
                if r.status == 200:
                    return True
        except Exception:
            time.sleep(0.3)
    return False


def dec(raw):
    try:
        if raw == 'heart':
            return {'router': 'heart'}
        return json.loads(crypto.decrypt_text(raw))
    except Exception:
        return {'raw': str(raw)[:120]}
