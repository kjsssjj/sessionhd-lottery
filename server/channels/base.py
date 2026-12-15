"""channels/base.py — 三通道（打款/物流/短信）适配器基类。

为什么有这一层
--------------
发放流水（lottery_state.settle_grant）已有 pending→sent/failed 状态机，
缺的是「真正把钱打出去 / 查到物流 / 发出短信」的执行端。三类渠道的
共同形状是「输入一条业务请求、输出统一结果」，因此用基类收敛接口：
mock 与真实 provider 同签名互换，调用方（service.py / routes.py）零改动。

来源：PURPOSE §4.3 —— 「等有真实通道再升级」是待开发同义词。
本包把三个真实通道的请求构造 / 签名 / 返回解析全部实现，
配置齐全（env 或 data/channels.json）即可直连，mock 只是默认档位。
"""


class ChannelError(Exception):
    """渠道调用失败（网络 / 签名 / 业务拒绝 / 未配置）。

    code 对齐各 provider 的业务错误码；detail 保留原始响应便于审计。
    """

    def __init__(self, message, code='', detail=None, provider=''):
        super().__init__(message)
        self.message = str(message)
        self.code = str(code or '')
        self.detail = detail
        self.provider = provider

    def to_dict(self):
        return {'ok': False, 'provider': self.provider, 'code': self.code,
                'message': self.message, 'detail': self.detail}


class Channel:
    """渠道公共元信息。configured() 供 /m/channels/status 展示配置完成度。"""

    provider = ''

    def configured(self):
        """返回 (bool, 缺失项描述)。子类按自身必填项实现。"""
        return True, ''

    def info(self):
        ok, missing = self.configured()
        return {'provider': self.provider, 'configured': ok,
                'missing': missing}


class PayoutChannel(Channel):
    """打款通道：transfer 发起一笔转账，query 按商户单号查状态。

    transfer(req) 的 req 统一形状：
        {'tradeNo': 发放流水号, 'amount': 元（float/str）,
         'openid': 收款人 openid / 支付宝账号, 'nickname': 昵称,
         'remark': 转账备注, 'sceneId': 微信转账场景 ID（provider 相关）}
    成功返回 {'status': 'sent', 'transferId': …, 'provider': …, 'raw': …}
    失败抛 ChannelError（调用方 settle_grant(tradeNo, 'failed')）。
    """

    def transfer(self, req):
        raise NotImplementedError

    def query(self, out_bill_no):
        raise NotImplementedError

    @staticmethod
    def fen(amount):
        """元 -> 分（整数），四舍五入到分。金额非法抛 ChannelError。"""
        try:
            return int(round(float(amount) * 100))
        except (TypeError, ValueError):
            raise ChannelError('金额非法: %r' % (amount,), code='bad_amount')


class LogisticsChannel(Channel):
    """物流通道：query(company, number, phone) 返回统一轨迹。"""

    def query(self, company, number, phone=''):
        raise NotImplementedError


class SmsChannel(Channel):
    """短信通道：send(phone, content, template, params) 返回发送结果。"""

    def send(self, phone, content='', template='', params=None):
        raise NotImplementedError
