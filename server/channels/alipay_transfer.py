"""channels/alipay_transfer.py — 支付宝单笔转账（alipay.fund.trans.uni.transfer）。

关键点
------
· 签名 RSA2（SHA256withRSA）：待签串 = 参数按 key 排序后 `k=v&…`，
  值不做 URL 编码；用 openssl dgst -sha256 -sign 完成（无 cryptography 依赖）。
· 响应验签对象是「响应 JSON 里业务节点那一段原文」——必须从原始文本中
  按括号配对截取，不能用 json 重序列化（会破坏字节序导致验签失败）。
· 查单走 alipay.fund.trans.common.query（同一套签名）。
"""
import json
import os
import subprocess
import time
import urllib.parse

from ._http import request as http_request
from .base import ChannelError, PayoutChannel

DEFAULT_GATEWAY = 'https://openapi.alipay.com/gateway.do'


def _openssl_sign(private_key_path, message):
    if not private_key_path or not os.path.isfile(private_key_path):
        raise ChannelError('支付宝应用私钥不存在: %r' % private_key_path,
                           code='missing_key')
    out = subprocess.run(
        ['openssl', 'dgst', '-sha256', '-sign', private_key_path],
        input=message.encode('utf-8'), capture_output=True, timeout=10)
    if out.returncode != 0:
        raise ChannelError('openssl 签名失败: %s'
                           % out.stderr.decode('utf-8', 'replace')[:200],
                           code='sign_error')
    import base64
    return base64.b64encode(out.stdout).decode('ascii')


def _openssl_verify(public_key_path, message, signature_b64):
    import base64
    import tempfile
    try:
        with open(public_key_path, encoding='utf-8') as f:
            pem = f.read()
        if 'BEGIN CERTIFICATE' in pem:
            out = subprocess.run(['openssl', 'x509', '-pubkey', '-noout'],
                                 input=pem.encode('utf-8'),
                                 capture_output=True, timeout=10)
            if out.returncode != 0:
                return False
            pem = out.stdout.decode('utf-8')
        sig = base64.b64decode(signature_b64)
        with tempfile.NamedTemporaryFile('w', suffix='.pem',
                                         delete=False) as kf:
            kf.write(pem)
            kpath = kf.name
        with tempfile.NamedTemporaryFile('wb', suffix='.sig',
                                         delete=False) as sf:
            sf.write(sig)
            spath = sf.name
        out = subprocess.run(
            ['openssl', 'dgst', '-sha256', '-verify', kpath,
             '-signature', spath],
            input=message.encode('utf-8'), capture_output=True, timeout=10)
        return out.returncode == 0
    except Exception:
        return False
    finally:
        for p in (locals().get('kpath'), locals().get('spath')):
            try:
                if p:
                    os.unlink(p)
            except OSError:
                pass


def _sign_params(params, private_key_path):
    """待签串 = 去掉 sign 后按 key 排序的 k=v&…（值不编码）。"""
    items = sorted((k, v) for k, v in params.items()
                   if k != 'sign' and v is not None and str(v) != '')
    message = '&'.join('%s=%s' % (k, v) for k, v in items)
    return _openssl_sign(private_key_path, message)


def _extract_raw_node(text, key):
    """从响应原文截取 `"key": {...}` 的 JSON 原文（验签必须用原文）。"""
    marker = '"%s"' % key
    pos = text.find(marker)
    if pos < 0:
        return ''
    pos = text.find('{', pos + len(marker))
    if pos < 0:
        return ''
    depth = 0
    in_str = False
    escaped = False
    for i in range(pos, len(text)):
        ch = text[i]
        if in_str:
            if escaped:
                escaped = False
            elif ch == '\\':
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                return text[pos:i + 1]
    return ''


class AlipayTransfer(PayoutChannel):
    provider = 'alipay'

    def __init__(self, params=None):
        self.params = params or {}

    def _need(self, *fields):
        missing = [f for f in fields
                   if not str(self.params.get(f) or '').strip()]
        if missing:
            raise ChannelError('支付宝转账未配置: 缺少 %s' % ', '.join(missing),
                               code='not_configured', provider=self.provider)

    def configured(self):
        required = ('appId', 'privateKeyPath')
        missing = [f for f in required
                   if not str(self.params.get(f) or '').strip()]
        if self.params.get('privateKeyPath') \
                and not os.path.isfile(str(self.params['privateKeyPath'])):
            missing.append('privateKeyPath(文件不存在)')
        return (not missing), ('缺少 ' + ', '.join(missing)) if missing else ''

    def _call(self, method, biz_content):
        self._need('appId', 'privateKeyPath')
        params = {
            'app_id': str(self.params['appId']),
            'method': method,
            'format': 'JSON',
            'charset': 'utf-8',
            'sign_type': 'RSA2',
            'timestamp': time.strftime('%Y-%m-%d %H:%M:%S'),
            'version': '1.0',
            'biz_content': json.dumps(biz_content, ensure_ascii=False,
                                      separators=(',', ':')),
        }
        params['sign'] = _sign_params(params,
                                     str(self.params['privateKeyPath']))
        gateway = str(self.params.get('gateway') or DEFAULT_GATEWAY)
        status, text, _ = http_request('POST', gateway, form=params)
        try:
            data = json.loads(text)
        except Exception:
            raise ChannelError('支付宝响应非 JSON (HTTP %s): %s'
                               % (status, text[:200]), code='bad_response',
                               provider=self.provider)
        node_key = method.replace('.', '_') + '_response'
        node = data.get(node_key) or {}
        verified = None
        pub_path = str(self.params.get('alipayPublicKeyPath') or '')
        sign = data.get('sign')
        if pub_path and os.path.isfile(pub_path) and sign:
            raw_node = _extract_raw_node(text, node_key)
            if raw_node:
                verified = _openssl_verify(pub_path, raw_node, sign)
        if str(node.get('code')) != '10000':
            raise ChannelError(
                '支付宝业务失败: %s %s' % (
                    node.get('sub_code') or node.get('code'),
                    node.get('sub_msg') or node.get('msg') or ''),
                code=str(node.get('sub_code') or node.get('code') or ''),
                detail=node, provider=self.provider)
        return node, verified

    def transfer(self, req):
        trade_no = str(req.get('tradeNo') or '').strip()
        identity = str(req.get('openid') or req.get('account') or '').strip()
        if not trade_no:
            raise ChannelError('缺少 tradeNo', code='bad_request',
                               provider=self.provider)
        if not identity:
            raise ChannelError('支付宝转账缺少收款账号（发放留水的 identify '
                               '需为支付宝登录号或用户 ID）',
                               code='bad_payee', provider=self.provider)
        biz = {
            'out_biz_no': trade_no[:64],
            'trans_amount': '%.2f' % float(req.get('amount') or 0),
            'product_code': 'TRANS_ACCOUNT_NO_PWD',
            'biz_scene': 'DIRECT_TRANSFER',
            'order_title': '活动奖品发放',
            'payee_info': {
                'identity': identity,
                'identity_type': str(self.params.get(
                    'payeeIdentityType') or 'ALIPAY_LOGON_ID'),
            },
        }
        content = str(req.get('remark') or '')
        if content:
            biz['remark'] = content[:100]
        node, verified = self._call('alipay.fund.trans.uni.transfer', biz)
        return {'status': 'sent',
                'transferId': str(node.get('order_id') or ''),
                'outBizNo': biz['out_biz_no'],
                'state': str(node.get('status') or 'SUCCESS'),
                'provider': self.provider, 'sigVerified': verified,
                'raw': node}

    def query(self, out_biz_no):
        biz = {
            'out_biz_no': str(out_biz_no or '')[:64],
            'product_code': 'TRANS_ACCOUNT_NO_PWD',
            'biz_scene': 'DIRECT_TRANSFER',
        }
        node, verified = self._call('alipay.fund.trans.common.query', biz)
        state = str(node.get('status') or '')
        # 只有 SUCCESS 是终态；DEALING（银行处理中）保持 pending，
        # 否则会把未到账当已到账。
        return {'status': 'sent' if state == 'SUCCESS' else
                ('failed' if state in ('FAIL', 'REFUND') else 'pending'),
                'transferId': str(node.get('order_id') or ''),
                'state': state, 'provider': self.provider,
                'sigVerified': verified, 'raw': node}
