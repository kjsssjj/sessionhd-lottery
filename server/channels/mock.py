"""channels/mock.py — 默认档位的三通道实现（开箱即用，不依赖任何外部服务）。

mock 不是「先凑合用」，而是本地闭环的运行档位：
  · 打款：把发放流水 pending→sent 走通，并落 data/channels_mock_payout.json
    供后台/脚本审计；通过 req['_fail']=True 或配置 failNext=true
    可以注入失败，验证 failed 分支；
  · 物流：单号确定性生成三段轨迹（同一单号永远同样结果，可写断言）；
  · 短信：不真发，落 data/sms_outbox.json —— 本地验证码 / 通知可在此查收，
    这就是「短信包收费」闸门的本地通道（REMAINING_BLOCKERS 已重判的待开发项）。
"""
import hashlib
import json
import os
import time
import uuid

from .base import ChannelError, LogisticsChannel, PayoutChannel, SmsChannel

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
_DATA = os.path.join(_ROOT, 'data')
_PAYOUT_LOG = 'channels_mock_payout.json'
_SMS_OUTBOX = 'sms_outbox.json'
_SMS_OUTBOX_MAX = 200


def _read(name, default):
    try:
        with open(os.path.join(_DATA, name), encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return default


def _write(name, obj):
    try:
        os.makedirs(_DATA, exist_ok=True)
        path = os.path.join(_DATA, name)
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except Exception:
        pass


def _now():
    return time.strftime('%Y-%m-%d %H:%M:%S')


class MockPayout(PayoutChannel):
    provider = 'mock'

    def __init__(self, params=None):
        self.params = params or {}

    def configured(self):
        return True, ''

    def transfer(self, req):
        trade_no = str(req.get('tradeNo') or '').strip()
        if not trade_no:
            raise ChannelError('缺少 tradeNo', code='bad_request',
                               provider=self.provider)
        if req.get('_fail') or self.params.get('failNext'):
            raise ChannelError('mock 注入的转账失败（failNext/_fail）',
                               code='mock_fail', provider=self.provider)
        transfer_id = 'MOCK' + uuid.uuid4().hex[:16].upper()
        row = {'tradeNo': trade_no, 'transferId': transfer_id,
               'amount': req.get('amount'), 'openid': req.get('openid') or '',
               'nickname': req.get('nickname') or '',
               'remark': req.get('remark') or '',
               'state': 'SUCCESS', 'createTime': _now()}
        rows = _read(_PAYOUT_LOG, [])
        rows = rows if isinstance(rows, list) else []
        rows.append(row)
        _write(_PAYOUT_LOG, rows)
        return {'status': 'sent', 'transferId': transfer_id,
                'state': 'SUCCESS', 'provider': self.provider, 'raw': row}

    def query(self, out_bill_no):
        rows = _read(_PAYOUT_LOG, [])
        for r in rows if isinstance(rows, list) else []:
            if r.get('tradeNo') == out_bill_no:
                return {'status': 'sent', 'transferId': r.get('transferId'),
                        'state': r.get('state'), 'provider': self.provider,
                        'raw': r}
        return {'status': 'none', 'transferId': '', 'provider': self.provider,
                'raw': None}


class MockLogistics(LogisticsChannel):
    provider = 'mock'
    _STATE_TEXT = {0: '暂无轨迹', 1: '已揽收', 2: '运输中', 3: '已签收',
                   4: '已退签', 5: '派件中', 6: '退回中', 7: '转投中',
                   14: '拒签'}

    def __init__(self, params=None):
        self.params = params or {}

    def configured(self):
        return True, ''

    def query(self, company, number, phone=''):
        company = str(company or '').strip()
        number = str(number or '').strip()
        if not company or not number:
            raise ChannelError('缺少 company / number', code='bad_request',
                               provider=self.provider)
        # 单号确定性：同一单号永远同一批时间戳（可写断言）。
        seed = int(hashlib.md5((company + number).encode()).hexdigest()[:8],
                   16)
        base = 1750000000 + seed % 4000000
        stamps = [time.strftime('%Y-%m-%d %H:%M:%S',
                                time.localtime(base + i * 7200))
                  for i in range(3)]
        traces = [
            {'time': stamps[0], 'context': '【%s】已收件，快递员已揽收' % company},
            {'time': stamps[1], 'context': '快件已到达【%s 转运中心】' % company},
            {'time': stamps[2], 'context': '快件已签收，签收人：本人'},
        ]
        return {'status': 'ok', 'company': company, 'number': number,
                'state': 3, 'stateText': self._STATE_TEXT[3],
                'traces': traces, 'provider': self.provider}


class MockSms(SmsChannel):
    provider = 'mock'

    def __init__(self, params=None):
        self.params = params or {}

    def configured(self):
        return True, ''

    def send(self, phone, content='', template='', params=None):
        phone = str(phone or '').strip()
        if not phone:
            raise ChannelError('缺少手机号', code='bad_request',
                               provider=self.provider)
        message_id = 'MOCKSMS' + uuid.uuid4().hex[:12].upper()
        row = {'messageId': message_id, 'phone': phone,
               'content': content or '', 'template': template or '',
               'params': params or {}, 'status': 'sent',
               'createTime': _now()}
        rows = _read(_SMS_OUTBOX, [])
        rows = rows if isinstance(rows, list) else []
        rows.append(row)
        _write(_SMS_OUTBOX, rows[-_SMS_OUTBOX_MAX:])
        return {'status': 'sent', 'messageId': message_id,
                'provider': self.provider, 'raw': row}
