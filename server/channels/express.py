"""channels/express.py — 物流轨迹查询（快递100 / 快递鸟，双 provider）。

两家都只需要纯标准库（md5 + urllib），签名逻辑如下：
· 快递100 实时查询（poll.kuaidi100.com/poll/query.do）：
    sign = MD5(param + customer + key).upper()
    param = {"com": 快递公司编码, "num": 单号, "phone": 收件人手机后四位,
             "resultv2": "4"}（resultv2=4 返回带状态位的轨迹）
· 快递鸟即时查询（api.kdniao.com/Ebusiness/EbusinessOrderHandle.aspx）：
    RequestData = URLEncode({"ShipperCode","LogisticCode","CustomerName"})
    DataSign = base64(MD5(RequestData + appKey))
    POST form: EBusinessID / RequestType=8001 / RequestData / DataSign / DataType=2

统一出参（routes 直接透传）：
  {status:'ok', company, number, state:0-14, stateText, traces:[{time,context}]}
状态码 0 无轨迹 / 1 已揽收 / 2 在途 / 3 签收 / 4 退签 / 5 派件 / 6 退回 /
7 转投 / 14 拒签（两家通用口径，见快递100 resultv2 文档）。
"""
import base64
import hashlib
import json
import urllib.parse

from ._http import request as http_request
from .base import ChannelError, LogisticsChannel

STATE_TEXT = {0: '暂无轨迹', 1: '已揽收', 2: '运输中', 3: '已签收',
              4: '已退签', 5: '派件中', 6: '退回中', 7: '转投中', 14: '拒签'}

KUAIDI100_URL = 'https://poll.kuaidi100.com/poll/query.do'
KDNIAO_URL = 'https://api.kdniao.com/Ebusiness/EbusinessOrderHandle.aspx'


class Kuaidi100(LogisticsChannel):
    provider = 'kuaidi100'

    def __init__(self, params=None):
        self.params = params or {}

    def configured(self):
        missing = [f for f in ('key', 'customer')
                   if not str(self.params.get(f) or '').strip()]
        return (not missing), ('缺少 ' + ', '.join(missing)) if missing else ''

    def query(self, company, number, phone=''):
        key = str(self.params.get('key') or '').strip()
        customer = str(self.params.get('customer') or '').strip()
        if not key or not customer:
            raise ChannelError('快递100未配置: 缺少 key / customer',
                               code='not_configured', provider=self.provider)
        param = {'com': str(company or ''), 'num': str(number or ''),
                 'resultv2': '4'}
        if phone:
            param['phone'] = str(phone)
        param_text = json.dumps(param, ensure_ascii=False,
                                separators=(',', ':'))
        sign = hashlib.md5(
            (param_text + customer + key).encode('utf-8')).hexdigest().upper()
        status, text, _ = http_request(
            'POST', KUAIDI100_URL,
            form={'customer': customer, 'sign': sign, 'param': param_text})
        try:
            data = json.loads(text)
        except Exception:
            raise ChannelError('快递100响应非 JSON (HTTP %s): %s'
                               % (status, text[:200]), code='bad_response',
                               provider=self.provider)
        # 快递100 业务码：200 正常，其它为错误（message 带原因）
        if str(data.get('status')) not in ('200', '201'):
            raise ChannelError('快递100查询失败: %s %s' % (
                data.get('returnCode') or data.get('status'),
                data.get('message') or ''),
                code=str(data.get('returnCode') or data.get('status') or ''),
                detail=data, provider=self.provider)
        rows = data.get('data') or []
        traces = []
        for r in rows if isinstance(rows, list) else []:
            traces.append({'time': str(r.get('time') or ''),
                           'context': str(r.get('context') or ''),
                           'status': str(r.get('status') or '')})
        state = int(data.get('state') or 0)
        return {'status': 'ok', 'company': str(company or ''),
                'number': str(number or ''), 'state': state,
                'stateText': STATE_TEXT.get(state, '未知'),
                'isSigned': bool(data.get('issign')), 'traces': traces,
                'provider': self.provider}


class Kdniao(LogisticsChannel):
    provider = 'kdniao'

    def __init__(self, params=None):
        self.params = params or {}

    def configured(self):
        missing = [f for f in ('ebusinessId', 'appKey')
                   if not str(self.params.get(f) or '').strip()]
        return (not missing), ('缺少 ' + ', '.join(missing)) if missing else ''

    def query(self, company, number, phone=''):
        eid = str(self.params.get('ebusinessId') or '').strip()
        app_key = str(self.params.get('appKey') or '').strip()
        if not eid or not app_key:
            raise ChannelError('快递鸟未配置: 缺少 ebusinessId / appKey',
                               code='not_configured', provider=self.provider)
        req = {'OrderCode': '', 'ShipperCode': str(company or ''),
               'LogisticCode': str(number or '')}
        if phone:
            req['CustomerName'] = str(phone)
        request_data = urllib.parse.urlencode(req)
        data_sign = base64.b64encode(hashlib.md5(
            (request_data + app_key).encode('utf-8')).digest()).decode('ascii')
        status, text, _ = http_request(
            'POST', str(self.params.get('apiUrl') or KDNIAO_URL),
            form={'RequestData': request_data, 'EBusinessID': eid,
                  'RequestType': '8001', 'DataSign': data_sign,
                  'DataType': '2'})
        try:
            data = json.loads(text)
        except Exception:
            raise ChannelError('快递鸟响应非 JSON (HTTP %s): %s'
                               % (status, text[:200]), code='bad_response',
                               provider=self.provider)
        if not data.get('Success'):
            raise ChannelError('快递鸟查询失败: %s %s' % (
                data.get('ResultCode') or '', data.get('Reason') or ''),
                code=str(data.get('ResultCode') or ''),
                detail=data, provider=self.provider)
        traces = [{'time': str(t.get('AcceptTime') or ''),
                   'context': str(t.get('AcceptStation') or ''),
                   'status': ''}
                  for t in (data.get('Traces') or []) if isinstance(t, dict)]
        state = int(data.get('State') or 0)
        return {'status': 'ok', 'company': str(company or ''),
                'number': str(number or ''), 'state': state,
                'stateText': STATE_TEXT.get(state, '未知'),
                'isSigned': state == 3, 'traces': traces,
                'provider': self.provider}
