"""channels/sms.py — 短信发送（阿里云 / 腾讯云，纯标准库签名）。

两家都不需要 SDK：
· 阿里云 dysmsapi（RPC 签名 v1，HMAC-SHA1）：
    StringToSign = GET&%2F&percentEncode(sorted(k=v&…))
    Signature   = base64(HMAC-SHA1(keySecret+'&', StringToSign))
    percentEncode 与 RFC3986 的差异：+ -> %20、* -> %2A、%7E -> ~
· 腾讯云 sms.tencentcloudapi.com（TC3-HMAC-SHA256）：
    CanonicalRequest = POST
/

content-type;host 头
sha256(body)
    SecretSigning = HMAC 链（key -> date -> service=tc3_request）
    Authorization: TC3-HMAC-SHA256 Credential=…/date/sms/tc3_request, …

注：两家云短信都必须用「模板 + 参数」，正文 content 仅对 mock 生效；
真实发送走模板（模板 ID 在配置里，params dict 的值按顺序填入）。
"""
import base64
import hashlib
import hmac
import json
import time
import urllib.parse
import uuid

from ._http import request as http_request
from .base import ChannelError, SmsChannel

ALIYUN_HOST = 'https://dysmsapi.aliyuncs.com/'
TENCENT_HOST = 'sms.tencentcloudapi.com'
TENCENT_URL = 'https://sms.tencentcloudapi.com'
TENCENT_SERVICE = 'sms'
TENCENT_VERSION = '2021-01-11'


def _percent_encode(s):
    out = urllib.parse.quote(str(s), safe='~')
    return out.replace('+', '%20').replace('*', '%2A').replace('%7E', '~')


class AliyunSms(SmsChannel):
    provider = 'aliyun'

    def __init__(self, params=None):
        self.params = params or {}

    def configured(self):
        missing = [f for f in ('accessKeyId', 'accessKeySecret', 'signName',
                               'templateCode')
                   if not str(self.params.get(f) or '').strip()]
        return (not missing), ('缺少 ' + ', '.join(missing)) if missing else ''

    def send(self, phone, content='', template='', params=None):
        ak_id = str(self.params.get('accessKeyId') or '').strip()
        ak_secret = str(self.params.get('accessKeySecret') or '').strip()
        sign_name = str(self.params.get('signName') or '').strip()
        tpl = str(template or self.params.get('templateCode') or '').strip()
        if not ak_id or not ak_secret or not sign_name or not tpl:
            raise ChannelError('阿里云短信未配置: 缺少 accessKeyId / '
                               'accessKeySecret / signName / templateCode',
                               code='not_configured', provider=self.provider)
        p = {
            'AccessKeyId': ak_id,
            'Action': 'SendSms',
            'Format': 'JSON',
            'PhoneNumbers': str(phone or ''),
            'RegionId': str(self.params.get('regionId')
                            or 'cn-hangzhou'),
            'SignName': sign_name,
            'SignatureMethod': 'HMAC-SHA1',
            'SignatureNonce': uuid.uuid4().hex,
            'SignatureVersion': '1.0',
            'TemplateCode': tpl,
            'TemplateParam': json.dumps(params or {}, ensure_ascii=False,
                                        separators=(',', ':')),
            'Timestamp': time.strftime('%Y-%m-%dT%H:%M:%SZ',
                                       time.gmtime()),
            'Version': '2017-05-25',
        }
        canonical = '&'.join(
            '%s=%s' % (_percent_encode(k), _percent_encode(v))
            for k, v in sorted(p.items()))
        string_to_sign = 'GET&%%2F&%s' % _percent_encode(canonical)
        digest = hmac.new((ak_secret + '&').encode('utf-8'),
                          string_to_sign.encode('utf-8'),
                          hashlib.sha1).digest()
        p['Signature'] = base64.b64encode(digest).decode('ascii')
        status, text, _ = http_request(
            'GET', ALIYUN_HOST + '?' + urllib.parse.urlencode(p))
        try:
            data = json.loads(text)
        except Exception:
            raise ChannelError('阿里云短信响应非 JSON (HTTP %s): %s'
                               % (status, text[:200]), code='bad_response',
                               provider=self.provider)
        if str(data.get('Code')) != 'OK':
            raise ChannelError('阿里云短信发送失败: %s %s' % (
                data.get('Code') or status, data.get('Message') or ''),
                code=str(data.get('Code') or ''), detail=data,
                provider=self.provider)
        return {'status': 'sent', 'messageId': str(data.get('BizId') or ''),
                'provider': self.provider, 'raw': data}


def _hmac(key, msg):
    return hmac.new(key, msg.encode('utf-8'), hashlib.sha256).digest()


class TencentSms(SmsChannel):
    provider = 'tencent'

    def __init__(self, params=None):
        self.params = params or {}

    def configured(self):
        missing = [f for f in ('secretId', 'secretKey', 'sdkAppId',
                               'signName', 'templateId')
                   if not str(self.params.get(f) or '').strip()]
        return (not missing), ('缺少 ' + ', '.join(missing)) if missing else ''

    def send(self, phone, content='', template='', params=None):
        sid = str(self.params.get('secretId') or '').strip()
        skey = str(self.params.get('secretKey') or '').strip()
        sdk_app = str(self.params.get('sdkAppId') or '').strip()
        sign_name = str(self.params.get('signName') or '').strip()
        tpl = str(template or self.params.get('templateId') or '').strip()
        if not sid or not skey or not sdk_app or not sign_name or not tpl:
            raise ChannelError('腾讯云短信未配置: 缺少 secretId / secretKey / '
                               'sdkAppId / signName / templateId',
                               code='not_configured', provider=self.provider)
        phone_set = [str(phone or '')]
        if phone_set[0] and not phone_set[0].startswith('+'):
            phone_set = ['+86' + phone_set[0]]
        body = {
            'PhoneNumberSet': phone_set,
            'SmsSdkAppId': sdk_app,
            'SignName': sign_name,
            'TemplateId': tpl,
            'TemplateParamSet': [str(v) for v in
                                 (params or {}).values()],
        }
        body_text = json.dumps(body, ensure_ascii=False, separators=(',', ':'))
        ts = int(time.time())
        date = time.strftime('%Y-%m-%d', time.gmtime(ts))
        canonical = ('POST\n/\n\ncontent-type:application/json; charset=utf-8'
                     '\nhost:%s\n\ncontent-type;host\n%s'
                     % (TENCENT_HOST, hashlib.sha256(
                         body_text.encode('utf-8')).hexdigest()))
        scope = '%s/%s/tc3_request' % (date, TENCENT_SERVICE)
        to_sign = ('TC3-HMAC-SHA256\n%d\n%s\n%s'
                   % (ts, scope, hashlib.sha256(
                       canonical.encode('utf-8')).hexdigest()))
        secret_date = _hmac(('TC3' + skey).encode('utf-8'), date)
        secret_service = _hmac(secret_date, TENCENT_SERVICE)
        secret_signing = _hmac(secret_service, 'tc3_request')
        signature = hmac.new(secret_signing, to_sign.encode('utf-8'),
                             hashlib.sha256).hexdigest()
        auth = ('TC3-HMAC-SHA256 Credential=%s/%s, '
                'SignedHeaders=content-type;host, Signature=%s'
                % (sid, scope, signature))
        headers = {'Authorization': auth, 'Host': TENCENT_HOST,
                   'X-TC-Action': 'SendSms',
                   'X-TC-Version': TENCENT_VERSION,
                   'X-TC-Timestamp': str(ts)}
        region = str(self.params.get('region') or '').strip()
        if region:
            headers['X-TC-Region'] = region
        status, text, _ = http_request('POST', TENCENT_URL, body=body,
                                       headers=headers)
        try:
            data = json.loads(text)
        except Exception:
            raise ChannelError('腾讯云短信响应非 JSON (HTTP %s): %s'
                               % (status, text[:200]), code='bad_response',
                               provider=self.provider)
        resp = data.get('Response') or {}
        if resp.get('Error'):
            err = resp['Error']
            raise ChannelError('腾讯云短信发送失败: %s %s' % (
                err.get('Code') or '', err.get('Message') or ''),
                code=str(err.get('Code') or ''), detail=resp,
                provider=self.provider)
        statuses = resp.get('SendStatusSet') or []
        first = statuses[0] if statuses else {}
        if str(first.get('Code')) != 'Ok':
            raise ChannelError('腾讯云短信发送失败: %s %s' % (
                first.get('Code') or 'empty', first.get('Message') or ''),
                code=str(first.get('Code') or ''), detail=resp,
                provider=self.provider)
        return {'status': 'sent',
                'messageId': str(first.get('SerialNo') or ''),
                'provider': self.provider, 'raw': resp}
