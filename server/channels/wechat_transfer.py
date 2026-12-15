"""channels/wechat_transfer.py — 微信「商家转账」APIv3（2025-01-15 上线版）。

背景
----
旧「企业付款到零钱 / 商家转账到零钱」接口已逐步下线，现行接口是
  POST /v3/fund-app/mch-transfer/transfer-bills          发起转账
  GET  /v3/fund-app/mch-transfer/transfer-bills/out-bill-no/{no}  查单
新版多了一步用户确认（响应 state=WAIT_USER_CONFIRM + package_info），
前端在小程序/JSAPI 里拉起确认后资金才到账。本实现把 state 与
package_info 原样透传，复刻前端可以直接接确认流程。

签名（不需要 cryptography 库）
-----------------------------
项目实测 cryptography 不可用（ModuleNotFoundError），这里用 macOS 自带
openssl 命令行做 RSA-SHA256（PKCS#8/PKCS#1 私钥均可）：
  Authorization: WECHATPAY2-SHA256-RSA2048 mchid="..",nonce_str="..",
                 signature="..",timestamp="..",serial_no=".."
  待签串 = METHOD
URL(含query)
timestamp
nonce
body

平台应答验签同样用 openssl dgst -verify（证书先 x509 -pubkey 转公钥）。
"""
import base64
import json
import os
import re
import subprocess
import tempfile
import time
import uuid

from ._http import request as http_request
from .base import ChannelError, PayoutChannel

API_BASE = 'https://api.mch.weixin.qq.com'
TRANSFER_PATH = '/v3/fund-app/mch-transfer/transfer-bills'


def _openssl_sign(private_key_path, message):
    """RSA-SHA256 签名 -> base64。失败抛 ChannelError。"""
    if not private_key_path or not os.path.isfile(private_key_path):
        raise ChannelError('微信商户私钥不存在: %r' % private_key_path,
                           code='missing_key')
    try:
        out = subprocess.run(
            ['openssl', 'dgst', '-sha256', '-sign', private_key_path],
            input=message.encode('utf-8'), capture_output=True, timeout=10)
    except Exception as e:
        raise ChannelError('openssl 签名执行失败: %s' % e, code='sign_error')
    if out.returncode != 0:
        raise ChannelError('openssl 签名失败: %s'
                           % out.stderr.decode('utf-8', 'replace')[:200],
                           code='sign_error')
    return base64.b64encode(out.stdout).decode('ascii')


def _pubkey_pem_from(cert_or_key_path):
    """读取公钥 PEM；若给的是证书 PEM 则先转出公钥。"""
    with open(cert_or_key_path, encoding='utf-8') as f:
        pem = f.read()
    if 'BEGIN CERTIFICATE' not in pem:
        return pem
    out = subprocess.run(
        ['openssl', 'x509', '-pubkey', '-noout'],
        input=pem.encode('utf-8'), capture_output=True, timeout=10)
    if out.returncode != 0:
        raise ChannelError('平台证书转公钥失败', code='verify_error')
    return out.stdout.decode('utf-8')


def _openssl_verify(public_pem, message, signature_b64):
    """RSA-SHA256 验签；返回 bool（不抛业务错）。"""
    try:
        sig = base64.b64decode(signature_b64)
        with tempfile.NamedTemporaryFile('w', suffix='.pem',
                                         delete=False) as kf:
            kf.write(public_pem)
            key_path = kf.name
        with tempfile.NamedTemporaryFile('wb', suffix='.sig',
                                         delete=False) as sf:
            sf.write(sig)
            sig_path = sf.name
        out = subprocess.run(
            ['openssl', 'dgst', '-sha256', '-verify', key_path,
             '-signature', sig_path],
            input=message.encode('utf-8'), capture_output=True, timeout=10)
        return out.returncode == 0
    except Exception:
        return False
    finally:
        for p in (locals().get('key_path'), locals().get('sig_path')):
            try:
                if p:
                    os.unlink(p)
            except OSError:
                pass


def out_bill_no_of(trade_no):
    """微信 out_bill_no 只允许 6-32 位字母数字下划线；由 tradeNo 归一化。

    归一化是确定性的（同一 tradeNo 永远同一 out_bill_no），
    查单/对账用同一个号；dispatch 日志里同时记 tradeNo 与 outBillNo。
    """
    raw = re.sub(r'[^A-Za-z0-9_]', '_', str(trade_no or ''))
    if len(raw) < 6:
        raw = ('SH' + raw) + '_' * (6 - len('SH' + raw))
    return raw[:32]


class WechatTransfer(PayoutChannel):
    provider = 'wechat'
    _OK_STATES = ('SUCCESS', 'ACCEPTED', 'PROCESSING', 'TRANSFERING',
                  'WAIT_USER_CONFIRM')

    def __init__(self, params=None):
        self.params = params or {}

    # ------------------------------------------------------------- 配置
    def _need(self, *fields):
        missing = [f for f in fields if not str(self.params.get(f) or '').strip()]
        if missing:
            raise ChannelError('微信转账未配置: 缺少 %s' % ', '.join(missing),
                               code='not_configured', provider=self.provider)

    def configured(self):
        required = ('mchId', 'appId', 'serialNo', 'privateKeyPath',
                    'transferSceneId')
        missing = [f for f in required
                   if not str(self.params.get(f) or '').strip()]
        if self.params.get('privateKeyPath') \
                and not os.path.isfile(str(self.params['privateKeyPath'])):
            missing.append('privateKeyPath(文件不存在)')
        return (not missing), ('缺少 ' + ', '.join(missing)) if missing else ''

    # ------------------------------------------------------------- 请求
    def _call(self, method, path, body=None):
        self._need('mchId', 'serialNo', 'privateKeyPath')
        body_text = json.dumps(body, ensure_ascii=False) if body is not None \
            else ''
        ts = str(int(time.time()))
        nonce = uuid.uuid4().hex.upper()
        message = '%s\n%s\n%s\n%s\n%s\n' % (method.upper(), path, ts, nonce,
                                            body_text)
        signature = _openssl_sign(self.params['privateKeyPath'], message)
        auth = ('WECHATPAY2-SHA256-RSA2048 mchid="%s",nonce_str="%s",'
                'signature="%s",timestamp="%s",serial_no="%s"'
                % (self.params['mchId'], nonce, signature, ts,
                   self.params['serialNo']))
        headers = {'Authorization': auth, 'Accept': 'application/json',
                   'Wechatpay-Serial': str(
                       self.params.get('platformSerialNo') or '')}
        status, text, resp_headers = http_request(
            method, API_BASE + path,
            body=body if body is not None else None, headers=headers)
        try:
            data = json.loads(text) if text else {}
        except Exception:
            data = {'_raw': text}
        if status not in (200, 201, 202):
            raise ChannelError(
                '微信转账接口错误 HTTP %s: %s' % (
                    status, data.get('message') or text[:300]),
                code=str(data.get('code') or status),
                detail=data, provider=self.provider)
        # 平台应答验签（配置了公钥/证书才做；结果写进返回，不静默）
        verified = None
        pub_path = str(self.params.get('platformPublicKeyPath') or '')
        sig = resp_headers.get('Wechatpay-Signature') or \
            resp_headers.get('wechatpay-signature')
        if pub_path and os.path.isfile(pub_path) and sig:
            msg = '%s\n%s\n%s\n' % (
                resp_headers.get('Wechatpay-Timestamp')
                or resp_headers.get('wechatpay-timestamp') or '',
                resp_headers.get('Wechatpay-Nonce')
                or resp_headers.get('wechatpay-nonce') or '', text)
            try:
                verified = _openssl_verify(_pubkey_pem_from(pub_path), msg,
                                           sig)
            except ChannelError:
                verified = False
        return data, verified

    # ------------------------------------------------------------- 业务
    def transfer(self, req):
        self._need('mchId', 'appId', 'serialNo', 'privateKeyPath',
                   'transferSceneId')
        trade_no = str(req.get('tradeNo') or '').strip()
        openid = str(req.get('openid') or '').strip()
        if not trade_no:
            raise ChannelError('缺少 tradeNo', code='bad_request',
                               provider=self.provider)
        if not openid:
            raise ChannelError('微信转账收款人缺少 openid（发放流水的 '
                               'identify 需为 openid）', code='bad_openid',
                               provider=self.provider)
        bill_no = out_bill_no_of(trade_no)
        body = {
            'appid': str(self.params['appId']),
            'out_bill_no': bill_no,
            'transfer_scene_id': str(self.params['transferSceneId']),
            'openid': openid,
            'transfer_amount': self.fen(req.get('amount')),
            'transfer_remark': str(req.get('remark') or '活动奖品发放')[:32],
        }
        notify = str(self.params.get('notifyUrl') or '').strip()
        if notify:
            body['notify_url'] = notify
        infos = self.params.get('transferSceneReportInfos')
        if isinstance(infos, list) and infos:
            body['transfer_scene_report_infos'] = infos
        data, verified = self._call('POST', TRANSFER_PATH, body)
        state = str(data.get('state') or '')
        result = {
            'status': 'sent' if state in self._OK_STATES else 'pending',
            'transferId': str(data.get('transfer_bill_no') or ''),
            'outBillNo': bill_no, 'state': state,
            'packageInfo': data.get('package_info') or '',
            'provider': self.provider, 'sigVerified': verified, 'raw': data,
        }
        # 资金确认前的中间态（WAIT_USER_CONFIRM 等）不算失败：
        # 流水保持 pending，前端拿到 packageInfo 拉起确认后再查单收口。
        if state not in self._OK_STATES and state:
            raise ChannelError('微信转账未受理: state=%s' % state,
                               code=state, detail=data,
                               provider=self.provider)
        return result

    def query(self, out_bill_no):
        bill_no = out_bill_no_of(out_bill_no)
        data, verified = self._call(
            'GET', TRANSFER_PATH + '/out-bill-no/' + bill_no)
        state = str(data.get('state') or '')
        return {'status': 'sent' if state in self._OK_STATES else
                ('failed' if state in ('FAIL', 'CANCELLED') else 'pending'),
                'transferId': str(data.get('transfer_bill_no') or ''),
                'outBillNo': bill_no, 'state': state,
                'provider': self.provider, 'sigVerified': verified,
                'raw': data}
