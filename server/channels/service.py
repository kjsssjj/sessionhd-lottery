"""channels/service.py — 三通道业务装配：打款派发 / 物流查询 / 短信发送。

dispatch_payouts 是「发放流水 → 真实打款」的收口：
  1) 从 lottery_state 取 status=pending 的发放流水（money 类奖品核销后
     就停在这里，等打款）；
  2) 逐条调当前 payout provider 的 transfer()；
  3) 受理成功 settle_grant(tradeNo,'sent')；失败 settle_grant(...,'failed')；
     provider 返回中间态（如微信 WAIT_USER_CONFIRM 待用户确认）则保持
     pending，由前端拉起确认 / 后续 query 收口 —— 不把它当失败。

审计：每次派发追加 data/channels_dispatch.json（tradeNo / outBillNo /
provider / 结果 / 错误信息 / 时间），跑批对账不用翻日志平台。
"""
import json
import os
import time

from . import config as channel_config
from .alipay_transfer import AlipayTransfer
from .base import ChannelError
from .express import Kdniao, Kuaidi100
from .mock import MockLogistics, MockPayout, MockSms
from .sms import AliyunSms, TencentSms
from .wechat_transfer import WechatTransfer

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
_DATA = os.path.join(_ROOT, 'data')
_DISPATCH_LOG = 'channels_dispatch.json'
_DISPATCH_LOG_MAX = 1000

_PAYOUT_TABLE = {'mock': MockPayout, 'wechat': WechatTransfer,
                 'alipay': AlipayTransfer}
_LOGISTICS_TABLE = {'mock': MockLogistics, 'kuaidi100': Kuaidi100,
                    'kdniao': Kdniao}
_SMS_TABLE = {'mock': MockSms, 'aliyun': AliyunSms, 'tencent': TencentSms}


def _now():
    return time.strftime('%Y-%m-%d %H:%M:%S')


def _build(table, section_name, cfg):
    if cfg.get('_error'):
        raise ChannelError(
            '渠道配置无效，拒绝使用默认 mock 档位: %s' % cfg['_error'],
            code='invalid_config')
    provider, params = channel_config.section(cfg, section_name)
    cls = table.get(provider)
    if not cls:
        raise ChannelError('未知 %s provider: %r（可选: %s）'
                           % (section_name, provider,
                              ', '.join(sorted(table))),
                           code='unknown_provider')
    return cls(params)


def payout_channel(cfg=None):
    return _build(_PAYOUT_TABLE, 'payout', cfg or channel_config.load_config())


def logistics_channel(cfg=None):
    return _build(_LOGISTICS_TABLE, 'logistics',
                  cfg or channel_config.load_config())


def sms_channel(cfg=None):
    return _build(_SMS_TABLE, 'sms', cfg or channel_config.load_config())


def _append_dispatch_log(rows):
    try:
        os.makedirs(_DATA, exist_ok=True)
        path = os.path.join(_DATA, _DISPATCH_LOG)
        try:
            with open(path, encoding='utf-8') as f:
                old = json.load(f)
        except Exception:
            old = []
        old = old if isinstance(old, list) else []
        old.extend(rows)
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(old[-_DISPATCH_LOG_MAX:], f, ensure_ascii=False,
                      indent=1)
        os.replace(tmp, path)
    except Exception:
        pass


def dispatch_payouts(dry_run=False, limit=50, trade_no=''):
    """把 pending 发放流水派给当前 payout 通道。dry_run 只出计划不动状态。"""
    import lottery_state as ls

    channel = payout_channel()
    pending = ls.grants_list({'status': 'pending'})
    if trade_no:
        pending = [g for g in pending if g.get('tradeNo') == trade_no]
    money_types = getattr(ls, '_MONEY_TYPES', ())
    pending = [g for g in pending
               if str(g.get('prizeType') or '').lower() in money_types
               or float(g.get('amount') or 0) > 0]
    pending = pending[:max(1, int(limit or 50))]

    plan = [{'tradeNo': g.get('tradeNo'), 'amount': g.get('amount'),
             'prizeName': g.get('prizeName'), 'identify': g.get('identify')}
            for g in pending]
    base = {'provider': channel.provider, 'dryRun': bool(dry_run),
            'pendingTotal': len(pending), 'plan': plan}
    if dry_run:
        base.update({'attempted': 0, 'sent': 0, 'failed': 0, 'results': []})
        return base

    results = []
    sent = failed = deferred = 0
    for g in pending:
        tn = g.get('tradeNo')
        req = {'tradeNo': tn, 'amount': g.get('amount'),
               'openid': g.get('openid') or g.get('identify'),
               'nickname': g.get('nickname') or '',
               'remark': '活动奖品发放-%s' % (g.get('prizeName') or '')}
        row = {'tradeNo': tn, 'provider': channel.provider,
               'amount': g.get('amount'), 'createTime': _now()}
        try:
            r = channel.transfer(req)
            state = str(r.get('status') or '')
            row.update({'ok': True, 'state': r.get('state') or '',
                        'transferId': r.get('transferId') or '',
                        'outBillNo': r.get('outBillNo') or ''})
            if state == 'sent':
                ls.settle_grant(tn, 'sent')
                sent += 1
                row['settled'] = 'sent'
            else:
                # 通道中间态（如微信待用户确认）：流水保持 pending
                deferred += 1
                row['settled'] = 'pending'
        except ChannelError as e:
            ls.settle_grant(tn, 'failed')
            failed += 1
            row.update({'ok': False, 'code': e.code,
                        'error': e.message, 'settled': 'failed'})
        except Exception as e:                      # 通道之外的意外
            ls.settle_grant(tn, 'failed')
            failed += 1
            row.update({'ok': False, 'code': 'exception',
                        'error': str(e), 'settled': 'failed'})
        results.append(row)
    _append_dispatch_log(results)
    base.update({'attempted': len(results), 'sent': sent, 'failed': failed,
                 'deferred': deferred, 'results': results})
    return base


def reconcile_payouts(limit=100):
    """对 pending 中间态流水主动查询收口（微信 WAIT_USER_CONFIRM / 处理中 /
    支付宝 DEALING）。只有通道回终态才 settle：sent → sent；failed → failed；
    pending / none（未发起或仍处理中）保持 pending。"""
    import lottery_state as ls

    channel = payout_channel()
    pending = ls.grants_list({'status': 'pending'})
    money_types = getattr(ls, '_MONEY_TYPES', ())
    pending = [g for g in pending
               if str(g.get('prizeType') or '').lower() in money_types
               or float(g.get('amount') or 0) > 0]
    pending = pending[:max(1, int(limit or 100))]

    results = []
    sent = failed = kept = 0
    for g in pending:
        tn = g.get('tradeNo')
        row = {'tradeNo': tn, 'provider': channel.provider,
               'createTime': _now()}
        try:
            r = channel.query(tn)
            status = str(r.get('status') or '')
            row.update({'ok': True, 'state': r.get('state') or status,
                        'transferId': r.get('transferId') or ''})
            if status == 'sent':
                ls.settle_grant(tn, 'sent')
                sent += 1
                row['settled'] = 'sent'
            elif status == 'failed':
                ls.settle_grant(tn, 'failed')
                failed += 1
                row['settled'] = 'failed'
            else:
                kept += 1
                row['settled'] = 'pending'
        except ChannelError as e:
            kept += 1
            row.update({'ok': False, 'code': e.code, 'error': e.message,
                        'settled': 'pending'})
        except Exception as e:                      # 通道之外的意外
            kept += 1
            row.update({'ok': False, 'code': 'exception', 'error': str(e),
                        'settled': 'pending'})
        results.append(row)
    _append_dispatch_log(results)
    return {'provider': channel.provider, 'checked': len(results),
            'sent': sent, 'failed': failed, 'kept': kept,
            'results': results}


def ship_grant(trade_no, company, number, phone=''):
    """实物奖品发货录入：物流单挂到发放流水上（重复发货覆盖）。"""
    import lottery_state as ls

    trade_no = str(trade_no or '').strip()
    company = str(company or '').strip()
    number = str(number or '').strip()
    if not trade_no:
        raise ChannelError('缺少 tradeNo', code='bad_request')
    if not company or not number:
        raise ChannelError('缺少 company / number', code='bad_request')
    g = ls.attach_grant_logistics(trade_no, {'company': company,
                                             'number': number,
                                             'phone': str(phone or '')})
    if not g:
        raise ChannelError('发放流水不存在: %s' % trade_no, code='not_found')
    return {'tradeNo': trade_no, 'logistics': g.get('logistics') or {},
            'shipTime': g.get('shipTime') or ''}


def query_logistics(company, number, phone='', trade_no=''):
    """物流轨迹：传 trade_no 且缺 company/number 时，自动取发货录入的单号。"""
    if trade_no and (not company or not number):
        import lottery_state as ls
        g = next(iter(ls.grants_list({'tradeNo': str(trade_no).strip()})),
                 None) or {}
        lg = g.get('logistics') or {}
        company = company or str(lg.get('company') or '')
        number = number or str(lg.get('number') or '')
        phone = phone or str(lg.get('phone') or '')
    channel = logistics_channel()
    return channel.query(company, number, phone)


def send_sms(phone, content='', template='', params=None):
    channel = sms_channel()
    return channel.send(phone, content=content, template=template,
                        params=params or {})


def status():
    """三通道当前档位与配置完成度（密钥只报有无，不回显）。"""
    cfg = channel_config.load_config()
    out = {'configFile': channel_config.CONFIG_PATH,
           'configFileExists': os.path.isfile(channel_config.CONFIG_PATH)}
    if cfg.get('_error'):
        out['configError'] = cfg['_error']
    for name, builder in (('payout', payout_channel),
                          ('logistics', logistics_channel),
                          ('sms', sms_channel)):
        try:
            ch = builder(cfg)
            ok, missing = ch.configured()
            info = ch.info()
            info['ready'] = ok
            info['missing'] = missing
        except ChannelError as e:
            info = {'provider': '', 'ready': False, 'missing': e.message}
        out[name] = info
    return out
