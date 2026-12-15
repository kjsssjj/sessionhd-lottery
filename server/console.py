# -*- coding: utf-8 -*-
"""抽奖游戏管理总后台（/admin/console）—— 手写层。

一页管全场：概览 · 53 个玩法（开关 / 测试就绪度 / 重置测试）· 中奖记录
（核销发放 / 作废）· 发奖中心（打款 / 物流 / 短信）· 通道配置 · 操作日志。

★ 不另起一套业务：读写全部复用已有实现 ——
  lottery_state（轮次/奖品/中奖记录/发放流水）、state.set_hudong（玩法开关，
  与原站后台「互动功能」页同一落点 data/hudongs.json）、channels.service
  （三通道派发/发货/轨迹/短信）。本模块只做聚合与鉴权。

★ 鉴权：页面与接口都在 /admin/ 下 —— admin_guard 已按口令（或无口令时
  仅本机）放行；这里再判一次（纵深，防被挂到没有 admin_guard 的 app 上）。

★ 真实发送护栏：打款/短信的 provider 不是 mock 时，请求体必须带
  `confirm` = 当前 provider 名（页面二次确认框生成），否则 409 —— 误点、
  脚本重放都不会真打款/真发短信。

★ 密钥：通道配置的密钥字段只回「已设置/未设置」，不回显；保存时留空 =
  保持原值。data/channels.json 覆盖前备份到 data/backups/。
"""
from __future__ import annotations

import hmac
import json
import os
import shutil
import sqlite3
import time

from flask import Response, jsonify, request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DATA = os.path.join(ROOT, 'data')
_AUDIT = os.path.join(_DATA, 'console_audit.json')
_AUDIT_MAX = 2000
_PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'console.html')

# ---------------------------------------------------------------- 分类

_SCENES = ('signin', 'wall')
_SINGLES = ('box', 'lucky', 'pachinko')
KIND_NAMES = {'scene': '现场', 'game': '互动游戏', 'single': '盲盒/转盘',
              'winning': '红包奖品', 'lottery': '幸运抽奖'}

# 通道字段：(key, 标签, 是否密钥)
CHANNEL_FIELDS = {
    'payout': {
        'wechat': [('mchId', '商户号', False), ('appId', 'AppID', False),
                   ('serialNo', '商户证书序列号', False),
                   ('privateKeyPath', '商户私钥文件路径', False),
                   ('apiV3Key', 'APIv3 密钥', True),
                   ('platformPublicKeyPath', '平台公钥文件路径', False),
                   ('notifyUrl', '回调地址', False),
                   ('transferSceneId', '转账场景 ID', False)],
        'alipay': [('appId', 'AppID', False),
                   ('privateKeyPath', '应用私钥文件路径', False),
                   ('alipayPublicKeyPath', '支付宝公钥文件路径', False),
                   ('gateway', '网关（留空=正式）', False),
                   ('payeeIdentityType', '收款方标识类型', False)],
    },
    'logistics': {
        'kuaidi100': [('key', '授权 key', True), ('customer', 'customer', False),
                      ('callbackUrl', '回调地址', False), ('salt', '回调签名盐', True)],
        'kdniao': [('ebusinessId', '商户 ID', False), ('appKey', 'AppKey', True),
                   ('apiUrl', '接口地址', False)],
    },
    'sms': {
        'aliyun': [('accessKeyId', 'AccessKey ID', False),
                   ('accessKeySecret', 'AccessKey Secret', True),
                   ('signName', '短信签名', False), ('templateCode', '模板 CODE', False),
                   ('regionId', '地域', False)],
        'tencent': [('secretId', 'SecretId', False), ('secretKey', 'SecretKey', True),
                    ('sdkAppId', 'SDK AppID', False), ('signName', '短信签名', False),
                    ('templateId', '模板 ID', False), ('region', '地域', False)],
    },
}
SECTION_NAMES = {'payout': '打款', 'logistics': '物流', 'sms': '短信'}
PROVIDER_NAMES = {'mock': '本地模拟（不真发）', 'wechat': '微信商家转账',
                  'alipay': '支付宝转账', 'kuaidi100': '快递100',
                  'kdniao': '快递鸟', 'aliyun': '阿里云短信', 'tencent': '腾讯云短信'}


def _now():
    return time.strftime('%Y-%m-%d %H:%M:%S')


# ---------------------------------------------------------------- 鉴权 / 审计

def _authorized():
    from admin_guard import ENV_TOKEN, _supplied_token, admin_open
    if admin_open():
        return True
    token = (os.environ.get(ENV_TOKEN) or '').strip()
    if token:
        supplied = _supplied_token(request)
        return bool(supplied) and hmac.compare_digest(supplied, token)
    addr = (request.remote_addr or '').strip().lower()
    return addr in ('127.0.0.1', '::1', '::ffff:127.0.0.1')


def _audit(action, target='', detail=None):
    try:
        rows = json.load(open(_AUDIT, encoding='utf-8'))
        rows = rows if isinstance(rows, list) else []
    except Exception:
        rows = []
    rows.append({'time': _now(), 'ip': request.remote_addr or '',
                 'action': action, 'target': str(target),
                 'detail': detail or {}})
    os.makedirs(_DATA, exist_ok=True)
    tmp = _AUDIT + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(rows[-_AUDIT_MAX:], f, ensure_ascii=False, indent=1)
    os.replace(tmp, _AUDIT)


def _err(msg, code=400):
    return jsonify({'ok': False, 'error': msg}), code


def _body():
    b = request.get_json(silent=True)
    return b if isinstance(b, dict) else {}


def _read_json(name, default):
    try:
        with open(os.path.join(_DATA, name), encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return default


# ---------------------------------------------------------------- 玩法

def _kind(game):
    import lottery_state as ls
    if game in _SCENES:
        return 'scene'
    if game in _SINGLES:
        return 'single'
    if game in ls.CATEGORIES:
        return 'winning'
    if game in ls.LOTTERY_CATEGORIES:
        return 'lottery'
    return 'game'


def _round_stats():
    """{category: {...}} —— 一次聚合，不逐玩法开连接。"""
    import lottery_state as ls
    out = {}
    with ls._lock, ls._conn() as c:
        for r in c.execute(
                "SELECT category, COUNT(*) n, SUM(status='i') live,"
                " MAX(CASE WHEN display='1' THEN name END) shown"
                " FROM winning_round GROUP BY category"):
            out[r['category']] = {'rounds': r['n'], 'live': r['live'] or 0,
                                  'shown': r['shown'] or ''}
        for r in c.execute(
                "SELECT r.category, COUNT(p.id) n, COALESCE(SUM(p.num),0) total,"
                " COALESCE(SUM(p.lastNum),0) remain FROM winning_prize p JOIN"
                " winning_round r ON p.roundId=r.id GROUP BY r.category"):
            out.setdefault(r['category'], {}).update(
                {'prizes': r['n'], 'stock': r['total'], 'left': r['remain']})
        for r in c.execute("SELECT category, COUNT(*) n FROM winning_guest"
                           " GROUP BY category"):
            out.setdefault(r['category'], {})['pool'] = r['n']
        for r in c.execute("SELECT category, COUNT(*) n FROM winning_record"
                           " WHERE isVoided=0 GROUP BY category"):
            out.setdefault(r['category'], {})['records'] = r['n']
    return out


def _single_stats(game, configs):
    if game == 'lucky':
        cfg = configs.get('lucky') if isinstance(configs.get('lucky'), dict) else {}
        prizes = cfg.get('luckyPrizeList') or []
    else:
        cfg = configs.get(game) if isinstance(configs.get(game), dict) else {}
        prizes = configs.get(game + '_prizes') or []
    prizes = [p for p in prizes if isinstance(p, dict)]
    # 盲盒/弹珠机奖品用 num（+ lastNum 余量）；幸运100% 用 stock
    def _num(p):
        return int(p.get('num') if p.get('num') is not None else p.get('stock') or 0)
    stock = sum(_num(p) for p in prizes)
    left = sum(int(p['lastNum']) if p.get('lastNum') is not None else _num(p)
               for p in prizes)
    return {'prizes': len(prizes), 'stock': stock, 'left': left,
            'singleOn': str(cfg.get('status')) == '1'}


def games_view():
    import game_catalog
    import state
    enabled = state.enabled_hudongs()
    stats = _round_stats()
    configs = _read_json('lottery_configs.json', {})
    configs = configs if isinstance(configs, dict) else {}
    rows = []
    for gid in game_catalog.GAME_IDS:
        kind = _kind(gid)
        st = dict(stats.get(gid) or {})
        if kind == 'single':
            st.update(_single_stats(gid, configs))
        on = str(enabled.get(gid, '1')) == '1'
        missing = []
        if not on:
            missing.append('未开启')
        if kind in ('winning', 'lottery', 'game'):
            if not st.get('rounds'):
                missing.append('没有轮次')
            elif not st.get('prizes'):
                missing.append('没有奖品')
            elif not st.get('left'):
                missing.append('奖品已抽完')
        elif kind == 'single':
            if not st.get('prizes'):
                missing.append('没有奖品')
            elif not st.get('left'):
                missing.append('奖品已抽完')
            if not st.get('singleOn'):
                missing.append('玩法配置未开启')
        rows.append({
            'id': gid, 'name': game_catalog.GAMES[gid]['name'],
            'kind': kind, 'kindName': KIND_NAMES[kind], 'enabled': on,
            'rounds': st.get('rounds', 0), 'live': st.get('live', 0),
            'shown': st.get('shown', ''), 'prizes': st.get('prizes', 0),
            'stock': st.get('stock', 0), 'left': st.get('left', 0),
            'pool': st.get('pool', 0), 'records': st.get('records', 0),
            'ready': not missing, 'missing': missing,
            'screen': '/screen/index.html#/' + gid,
            'assets': '/game-assets/admin/' + gid,
            'resettable': kind in ('winning', 'lottery', 'game'),
        })
    return rows


# ---------------------------------------------------------------- 通道配置

def _channels_cfg_view():
    from channels import config as cc
    from channels import service
    raw = _read_json(os.path.basename(cc.CONFIG_PATH), {})
    raw = raw if isinstance(raw, dict) else {}
    effective = cc.load_config()
    out = {}
    st = service.status()
    for sec, providers in CHANNEL_FIELDS.items():
        cur = str((effective.get(sec) or {}).get('provider') or 'mock')
        filed = raw.get(sec) if isinstance(raw.get(sec), dict) else {}
        pv = {}
        for prov, fields in providers.items():
            vals = (effective.get(sec) or {}).get(prov) or {}
            stored = filed.get(prov) if isinstance(filed.get(prov), dict) else {}
            pv[prov] = [{'key': k, 'label': label, 'secret': secret,
                         'value': '' if secret else str(vals.get(k) or ''),
                         'set': bool(str(vals.get(k) or '').strip()),
                         'fromEnv': bool(vals.get(k)) and not stored.get(k)}
                        for k, label, secret in fields]
        out[sec] = {'name': SECTION_NAMES[sec], 'provider': cur,
                    'providers': ['mock'] + list(providers),
                    'fields': pv, 'status': st.get(sec) or {}}
    out['providerNames'] = PROVIDER_NAMES
    if st.get('configError'):
        out['configError'] = st['configError']
    return out


def _save_channel(sec, provider, values):
    from channels import config as cc
    if sec not in CHANNEL_FIELDS:
        raise ValueError('未知通道')
    if provider != 'mock' and provider not in CHANNEL_FIELDS[sec]:
        raise ValueError('未知 provider')
    path = cc.CONFIG_PATH
    raw = _read_json(os.path.basename(path), {})
    if not isinstance(raw, dict):
        raise ValueError('channels.json 解析失败，请先人工检查该文件')
    if os.path.exists(path):
        bdir = os.path.join(_DATA, 'backups')
        os.makedirs(bdir, exist_ok=True)
        shutil.copy2(path, os.path.join(
            bdir, 'channels.json.%s' % time.strftime('%Y%m%d%H%M%S')))
    sec_obj = raw.setdefault(sec, {})
    sec_obj['provider'] = provider
    changed = []
    if provider != 'mock':
        prov_obj = sec_obj.setdefault(provider, {})
        for key, _label, secret in CHANNEL_FIELDS[sec][provider]:
            if key not in values:
                continue
            val = str(values.get(key) or '').strip()
            if secret and not val:
                continue                     # 留空 = 保持原密钥
            if len(val) > 2048:
                raise ValueError('%s 过长' % key)
            prov_obj[key] = val
            changed.append(key)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(raw, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return changed


def _need_confirm(section_name, body):
    """非 mock 通道的真实发送：confirm 必须等于当前 provider。"""
    from channels import config as cc
    provider = str((cc.load_config().get(section_name) or {}).get('provider')
                   or 'mock').strip().lower()
    if provider == 'mock':
        return provider, None
    if str(body.get('confirm') or '') != provider:
        return provider, _err('当前是真实通道（%s），需要二次确认后再发送'
                              % PROVIDER_NAMES.get(provider, provider), 409)
    return provider, None


def _mask_phone(p):
    p = str(p or '')
    return p[:3] + '****' + p[-4:] if len(p) >= 11 else p


# ---------------------------------------------------------------- 注册

def register(app):
    def guard(fn):
        def wrapped(*a, **kw):
            if not _authorized():
                return _err('需要管理员口令', 401)
            return fn(*a, **kw)
        wrapped.__name__ = 'console_' + fn.__name__
        return wrapped

    def route(rule, methods=('GET',)):
        def deco(fn):
            app.add_url_rule(rule, 'console_' + fn.__name__, guard(fn),
                             methods=list(methods))
            return fn
        return deco

    A = '/admin/console/api'

    @route('/admin/console')
    def page():
        with open(_PAGE, encoding='utf-8') as f:
            resp = Response(f.read(), mimetype='text/html')
        resp.headers['Cache-Control'] = 'no-store'
        return resp

    @route(A + '/overview')
    def overview():
        import lottery_state as ls
        from admin_guard import ENV_TOKEN
        from channels import service
        games = games_view()
        grants = ls.grants_list()
        by_status = {}
        for g in grants:
            by_status[g.get('status') or ''] = by_status.get(g.get('status') or '', 0) + 1
        with ls._lock, ls._conn() as c:
            rec = c.execute("SELECT COUNT(*) n, SUM(isVoided) v FROM winning_record").fetchone()
            guests = c.execute("SELECT COUNT(*) FROM guest").fetchone()[0] \
                if c.execute("SELECT name FROM sqlite_master WHERE name='guest'").fetchone() else 0
        roster = _read_json('guests_stash.json', [])
        try:
            import stage
            share, lan = stage._share_url()
        except Exception:
            share, lan = '', False
        ch = service.status()
        return jsonify({
            'time': _now(),
            'tokenConfigured': bool((os.environ.get(ENV_TOKEN) or '').strip()),
            'games': {'total': len(games), 'enabled': sum(g['enabled'] for g in games),
                      'ready': sum(g['ready'] for g in games)},
            'records': {'total': (rec['n'] or 0) - (rec['v'] or 0), 'voided': rec['v'] or 0},
            'grants': {'total': len(grants), 'byStatus': by_status},
            'people': {'roster': len(roster) if isinstance(roster, list) else 0,
                       'guests': guests},
            'channels': {k: {'provider': (ch.get(k) or {}).get('provider', ''),
                             'ready': (ch.get(k) or {}).get('ready', False)}
                         for k in ('payout', 'logistics', 'sms')},
            'shareUrl': share, 'lanReachable': lan,
        })

    @route(A + '/games')
    def games():
        return jsonify({'games': games_view(), 'kinds': KIND_NAMES})

    @route(A + '/games/<game>/enable', ('POST',))
    def game_enable(game):
        import game_catalog
        import state
        if game not in game_catalog.GAME_IDS:
            return _err('未知玩法', 404)
        on = bool(_body().get('enabled'))
        state.set_hudong(game, on)
        _audit('game.enable', game, {'enabled': on})
        return jsonify({'ok': True, 'enabled': on})

    @route(A + '/games/enable-all', ('POST',))
    def game_enable_all():
        import game_catalog
        import state
        for gid in game_catalog.GAME_IDS:
            state.set_hudong(gid, True)
        _audit('game.enableAll', '*', {'count': len(game_catalog.GAME_IDS)})
        return jsonify({'ok': True, 'count': len(game_catalog.GAME_IDS)})

    @route(A + '/games/<game>/reset', ('POST',))
    def game_reset(game):
        """测试重置：该玩法全部轮次回到未开始、奖品库存恢复、清该玩法中奖记录。"""
        import lottery_state as ls
        if _kind(game) not in ('winning', 'lottery', 'game'):
            return _err('该玩法没有轮次，不能重置', 400)
        if str(_body().get('confirm') or '') != game:
            return _err('需要确认（confirm=玩法 ID）', 409)
        ids = ls.reset_round(game)
        _audit('game.reset', game, {'rounds': ids})
        return jsonify({'ok': True, 'rounds': len(ids)})

    @route(A + '/records')
    def records():
        import lottery_state as ls
        args = request.args
        filters = {k: args.get(k, '') for k in
                   ('hudongCode', 'tradeNo', 'identify', 'status', 'includeVoided')}
        try:
            page = ls.records_page(filters, args.get('no', 1), min(int(args.get('size', 20)), 200))
        except (TypeError, ValueError):
            return _err('参数错误')
        grants = {g.get('tradeNo'): g for g in ls.grants_list()}
        for r in page['dataList']:
            g = grants.get(r.get('tradeNo'))
            r['grant'] = ({'status': g.get('status'), 'logistics': g.get('logistics') or {},
                           'shipTime': g.get('shipTime') or ''} if g else None)
        return jsonify(page)

    @route(A + '/records/<trade_no>/issue', ('POST',))
    def record_issue(trade_no):
        import lottery_state as ls
        g = ls.issue_grant(trade_no, 'console')
        if not g:
            return _err('中奖记录不存在或已作废', 404)
        _audit('record.issue', trade_no, {'status': g.get('status')})
        return jsonify({'ok': True, 'grant': g})

    @route(A + '/records/<trade_no>/void', ('POST',))
    def record_void(trade_no):
        import lottery_state as ls
        b = _body()
        reason = str(b.get('reason') or '').strip()
        if not reason:
            return _err('请填写作废原因')
        rec = ls.verify_record(trade_no)
        if not rec:
            return _err('中奖记录不存在或已作废', 404)
        try:
            out = ls.void_winner(rec['category'], trade_no, reason, actor='console')
        except ValueError as e:
            return _err(str(e))
        if not out:
            return _err('作废失败（已核销的记录不能作废）')
        _audit('record.void', trade_no, {'reason': reason})
        return jsonify({'ok': True, 'result': out})

    @route(A + '/grants')
    def grants():
        import lottery_state as ls
        rows = ls.grants_list({'status': request.args.get('status', '')})
        rows = sorted(rows, key=lambda g: int(g.get('id') or 0), reverse=True)
        return jsonify({'grants': rows[:500], 'total': len(rows)})

    @route(A + '/payout/dispatch', ('POST',))
    def payout_dispatch():
        from channels import service
        from channels.base import ChannelError
        b = _body()
        dry = bool(b.get('dryRun'))
        if not dry:
            _p, denied = _need_confirm('payout', b)
            if denied:
                return denied
        try:
            data = service.dispatch_payouts(dry_run=dry, limit=min(int(b.get('limit') or 50), 200),
                                            trade_no=str(b.get('tradeNo') or '').strip())
        except ChannelError as e:
            return _err(e.message)
        if not dry:
            _audit('payout.dispatch', b.get('tradeNo') or '*',
                   {'provider': data.get('provider'), 'sent': data.get('sent'),
                    'failed': data.get('failed')})
        return jsonify({'ok': True, 'data': data})

    @route(A + '/payout/reconcile', ('POST',))
    def payout_reconcile():
        from channels import service
        from channels.base import ChannelError
        try:
            data = service.reconcile_payouts(limit=100)
        except ChannelError as e:
            return _err(e.message)
        _audit('payout.reconcile', '*', {'checked': data.get('checked')})
        return jsonify({'ok': True, 'data': data})

    @route(A + '/logistics/ship', ('POST',))
    def logistics_ship():
        from channels import service
        from channels.base import ChannelError
        b = _body()
        try:
            data = service.ship_grant(b.get('tradeNo'), b.get('company'),
                                      b.get('number'), b.get('phone') or '')
        except ChannelError as e:
            return _err(e.message)
        _audit('logistics.ship', b.get('tradeNo'),
               {'company': b.get('company'), 'number': b.get('number')})
        return jsonify({'ok': True, 'data': data})

    @route(A + '/logistics/track')
    def logistics_track():
        from channels import service
        from channels.base import ChannelError
        a = request.args
        try:
            data = service.query_logistics(a.get('company', ''), a.get('number', ''),
                                           a.get('phone', ''), a.get('tradeNo', ''))
        except ChannelError as e:
            return _err(e.message)
        return jsonify({'ok': True, 'data': data})

    @route(A + '/sms/send', ('POST',))
    def sms_send():
        from channels import service
        from channels.base import ChannelError
        b = _body()
        phone = str(b.get('phone') or '').strip()
        if not (phone.isdigit() and 6 <= len(phone) <= 15):
            return _err('手机号格式不对')
        content = str(b.get('content') or '').strip()[:300]
        _p, denied = _need_confirm('sms', b)
        if denied:
            return denied
        try:
            data = service.send_sms(phone, content=content,
                                    template=str(b.get('template') or ''),
                                    params=b.get('params') if isinstance(b.get('params'), dict) else {})
        except ChannelError as e:
            return _err(e.message)
        _audit('sms.send', _mask_phone(phone), {'provider': data.get('provider'),
                                                 'status': data.get('status')})
        data.pop('raw', None)
        return jsonify({'ok': True, 'data': data})

    @route(A + '/channels')
    def channels_get():
        return jsonify(_channels_cfg_view())

    @route(A + '/channels/<sec>', ('POST',))
    def channels_save(sec):
        b = _body()
        provider = str(b.get('provider') or '').strip().lower()
        values = b.get('values') if isinstance(b.get('values'), dict) else {}
        try:
            changed = _save_channel(sec, provider, values)
        except ValueError as e:
            return _err(str(e))
        _audit('channels.save', sec, {'provider': provider, 'fields': changed})
        return jsonify({'ok': True, 'changed': changed, 'channels': _channels_cfg_view()})

    @route(A + '/logs')
    def logs():
        import lottery_state as ls
        audit = _read_json(os.path.basename(_AUDIT), [])
        dispatch = _read_json('channels_dispatch.json', [])
        sms = _read_json('sms_outbox.json', [])
        sms = [{'time': r.get('createTime'), 'phone': _mask_phone(r.get('phone')),
                'content': r.get('content'), 'status': r.get('status'),
                'messageId': r.get('messageId')}
               for r in (sms if isinstance(sms, list) else []) if isinstance(r, dict)]
        try:
            with ls._lock, ls._conn() as c:
                acts = [dict(r) for r in c.execute(
                    "SELECT category, roundId, action, actor, details, createTime"
                    " FROM lottery_action ORDER BY id DESC LIMIT 100")]
        except sqlite3.Error:
            acts = []
        return jsonify({
            'console': list(reversed(audit[-100:])) if isinstance(audit, list) else [],
            'dispatch': list(reversed(dispatch[-100:])) if isinstance(dispatch, list) else [],
            'sms': list(reversed(sms[-100:])),
            'lottery': acts,
        })
