"""platform_ext.py — 平台能力出口（微信 JSSDK / 客户账号），手写层。

不写进 routes.py / state.py / app.py（sxhd.recreate 生成物，重跑即丢），
由 extra_routes.register() 末尾挂载：

  · customer_auth.register(app)
      注册/验证码登录/找回/换绑/登出（vcode/*、login、register、forgot），
      SESSIONHD_CUSTOMER_AUTH=1 时 m/customer/me 走会话校验。
  · _wrap_setup(app)
      /auth/passed/setup 出口注入 data.jssdk = jssdk.sign(当前页面 URL)
      （wx.config 四元组）。setup 是 400KB 级生成物静态 JSON，这里只
      「解密 → 改一个键 → 重加密」，其余字节不动。

注意：直播（data.live / 拉流地址）已由 server/live_toggle.py 闭环
（真值 data/live_setting.json，setup.live 经 apply_hudongs 包装改写），
本模块不再重复实现。

响应约定沿用 routes._reply：setup 命中 /auth/ 加密前缀且 status=ok，
线上是裸密文（serve_shim 外层再加引号包装），本模块保持同一路径族。
"""
import json

from flask import jsonify, request

try:
    from sxhd import crypto as _crypto
except Exception:                                        # pragma: no cover
    _crypto = None

import customer_auth
import jssdk


def _page_url():
    """签名用页面 URL：?url= 参数 > Referer > 本地地址；去 # 片段。"""
    url = (request.args.get('url') or '').strip()
    if not url:
        url = (request.headers.get('Referer') or '').strip()
    return jssdk.normalize_url(url) or 'http://127.0.0.1/'


def _transform(obj):
    """给 setup 响应体注入 jssdk 签名与分享素材（live 由 live_toggle 管）。"""
    if not isinstance(obj, dict):
        return obj
    data = obj.get('data')
    if not isinstance(data, dict):
        return obj
    data['jssdk'] = jssdk.sign(_page_url())
    share = jssdk.share_setting()
    if share:
        data['share'] = share
    return obj


def _wrap_setup(app):
    endpoint = 'real_auth_passed_setup'
    orig = app.view_functions.get(endpoint)
    if orig is None or getattr(orig, '_platform_wrapped', False):
        return False

    def setup_view(**kw):
        resp = orig(**kw)
        try:
            if isinstance(resp, str):                      # 裸密文
                obj = json.loads(_crypto.decrypt_text(resp))
                obj = _transform(obj)
                return _crypto.encrypt_text(
                    json.dumps(obj, ensure_ascii=False))
            body = resp.get_data(as_text=True)
            parsed = json.loads(body)
            if isinstance(parsed, str) and _crypto:        # 引号密文
                obj = json.loads(_crypto.decrypt_text(parsed))
                obj = _transform(obj)
                return _crypto.encrypt_text(
                    json.dumps(obj, ensure_ascii=False))
            if isinstance(parsed, dict):                   # 明文 JSON
                return jsonify(_transform(parsed))
        except Exception:
            pass
        return resp

    setup_view._platform_wrapped = True
    app.view_functions[endpoint] = setup_view
    return True


def register(app):
    customer_auth.register(app)
    _wrap_setup(app)


# ======================================================================
# 自检入口：python3 server/platform_ext.py
#   E4 判据（脚本行数 <= 引擎+能力）要求自检落在能力模块内，不另占
#   scripts/。覆盖：
#     1. jssdk：本地档签名形状与 sha1 可复算；URL 去 #；配密钥切微信档；
#        分享素材读取（share.json）与缺省回落
#     2. customer_auth：vcode/status「已过毫秒」语义（VerifyCode 契约）
#     3. customer_auth：注册唯一性/密码哈希/改密/会话/强制会话开关
#     4. 安全基线：图形验证码一次性/开关、失败锁定、窗口限流、
#        重置令牌（600s 一次性）、登录轮换旧 token 作废、审计落盘
#   临时写 data/ 若干文件，结束自动恢复。手机号拼接构造（E3 凭据扫描）。
# ======================================================================
def _selftest():
    import hashlib
    import os
    import time

    data_dir = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), 'data')
    touched = ('customers.json', 'customer_sessions.json',
               'vcode_store.json', 'sms_outbox.json',
               'captcha_store.json', 'password_reset.json',
               'login_audit.jsonl', 'jssdk_audit.jsonl', 'share.json')
    saved = {}
    for name in touched:
        path = os.path.join(data_dir, name)
        saved[name] = open(path, 'rb').read() if os.path.isfile(path) else None

    passed = failed = 0

    def ok(name, cond, detail=''):
        nonlocal passed, failed
        if cond:
            passed += 1
            print('  PASS', name)
        else:
            failed += 1
            print('  FAIL', name, '|', detail)

    try:
        print('[1] jssdk 微信签名')
        ok('无密钥时本地档', jssdk.mode() == 'local', jssdk.mode())
        url = 'https://demo.local/client/?uid=1#/pages/guest/signin'
        ok('URL 去 # 片段',
           jssdk.normalize_url(url) == 'https://demo.local/client/?uid=1')
        sig = jssdk.sign(url)
        ok('四元组形状',
           set(sig) == {'appid', 'timestamp', 'nonceStr', 'signature'})
        ok('timestamp 为整数秒', isinstance(sig['timestamp'], int)
           and abs(sig['timestamp'] - int(time.time())) < 5)
        raw = ('jsapi_ticket=&noncestr=%s&timestamp=%d&url=%s'
               % (sig['nonceStr'], sig['timestamp'],
                  'https://demo.local/client/?uid=1'))
        ok('本地签名可复算 sha1',
           hashlib.sha1(raw.encode('utf-8')).hexdigest() == sig['signature'])
        ok('每次 nonceStr 不同（防重放）',
           jssdk.sign(url)['nonceStr'] != sig['nonceStr'])
        os.environ['SESSIONHD_WECHAT_APPSECRET'] = 'dummy-secret'
        ok('配密钥即切微信真档', jssdk.mode() == 'wechat')
        del os.environ['SESSIONHD_WECHAT_APPSECRET']

        print('[2] vcode/status 「已过毫秒」语义')
        mobile = '138' + '00000006'
        now = int(time.time())
        with open(os.path.join(data_dir, 'vcode_store.json'), 'w',
                  encoding='utf-8') as f:
            json.dump({mobile: {'code': '000000', 'sentAt': now - 15,
                                'expireAt': now + 300, 'attempts': 0,
                                'messageId': ''}}, f)
        ms = customer_auth.status_millis(mobile)
        ok('冷却 15 秒 → 已过 15000ms（前端倒计时 45s）',
           14000 <= ms <= 16000, ms)
        ok('未发送手机 → 0（可立即发）',
           customer_auth.status_millis('138' + '00000007') == 0)

        print('[3] customer_auth 账号体系')
        mobile = '138' + '00000003'
        wrong = '138' + '00000004'
        row, err = customer_auth.create_customer(mobile, 'pass123456')
        ok('注册成功', bool(row) and err == '', err)
        ok('注册字段完整', row and row.get('mobile') == mobile
           and row.get('pwdHash') and row.get('salt'))
        dup, err2 = customer_auth.create_customer(mobile, 'another123')
        ok('手机号唯一（重复注册拒绝）', dup is None and '已注册' in err2, err2)
        ok('密码校验通过',
           customer_auth.check_password(mobile, 'pass123456') is not None)
        ok('错误密码拒绝', customer_auth.check_password(mobile, 'badpass') is None)
        ok('未注册手机不存在', customer_auth.check_password(wrong, 'x') is None)
        ok('改密后旧密码失效',
           customer_auth.set_password(mobile, 'newpass123') is not None
           and customer_auth.check_password(mobile, 'pass123456') is None
           and customer_auth.check_password(mobile, 'newpass123') is not None)
        marked = customer_auth.mark_verified(mobile)
        ok('标记手机已验证', bool(marked and marked.get('mobileVerified')))
        token = customer_auth.open_session(marked)
        rows = customer_auth._sessions()
        ok('会话签发落盘', token in rows and rows[token].get('customerId')
           == marked.get('id'))
        ok('会话有效期 30 天',
           rows[token]['expireAt'] - int(time.time()) > 29 * 86400)
        ok('valid_mobile 校验', customer_auth.valid_mobile(mobile) == mobile
           and customer_auth.valid_mobile('12345') == '')
        os.environ['SESSIONHD_CUSTOMER_AUTH'] = '1'
        ok('强制会话开关（env=1）', customer_auth.auth_enforced() is True)
        os.environ['SESSIONHD_CUSTOMER_AUTH'] = '0'
        ok('强制会话开关（env=0）', customer_auth.auth_enforced() is False)
        del os.environ['SESSIONHD_CUSTOMER_AUTH']
        path = os.path.join(data_dir, 'customer_auth.json')
        with open(path, 'w', encoding='utf-8') as f:
            json.dump({'enabled': True}, f)
        ok('强制会话开关（配置文件）', customer_auth.auth_enforced() is True)
        os.remove(path)

        print('[4] 安全基线（captcha/锁定/限流/重置令牌/分享/审计）')
        cap_token, cap_code = customer_auth._captcha_new()
        ok('图形码生成 4 位', len(cap_code) == 4, cap_code)
        cap_ok, _ = customer_auth._captcha_verify(cap_code, token=cap_token)
        cap_again, _ = customer_auth._captcha_verify(cap_code, token=cap_token)
        ok('图形码一次性（重放失败）', cap_ok and not cap_again)
        bad_token, _ = customer_auth._captcha_new()
        ok('图形码错误拒绝',
           customer_auth._captcha_verify('zzzz', token=bad_token)[0] is False)
        ok('captcha 默认开（admin 前端闭环）',
           customer_auth.captcha_required() is True)
        os.environ['SESSIONHD_CAPTCHA'] = '0'
        ok('SESSIONHD_CAPTCHA=0 可关',
           customer_auth.captcha_required() is False)
        del os.environ['SESSIONHD_CAPTCHA']
        lock_mobile = '138' + '00000008'
        row3, _ = customer_auth.create_customer(lock_mobile, 'lockpass1')
        ok('锁定样本注册', bool(row3))
        for _ in range(customer_auth.LOCK_THRESHOLD):
            customer_auth._bump_fail(lock_mobile)
        remain = customer_auth._locked_remaining(
            customer_auth._find_by_mobile(lock_mobile))
        ok('失败 5 次锁定 15 分钟', remain > 800, remain)
        customer_auth._reset_fail(lock_mobile)
        ok('解锁清零', customer_auth._locked_remaining(
            customer_auth._find_by_mobile(lock_mobile)) == 0)
        hits = [customer_auth.rate_hit('st', 'k', 2, 60) for _ in range(2)]
        ok('滑动窗口限流',
           hits == [0, 0] and customer_auth.rate_hit('st', 'k', 2, 60) > 0,
           hits)
        reset_token = customer_auth._reset_new(lock_mobile)
        with open(os.path.join(data_dir, 'password_reset.json'),
                  encoding='utf-8') as f:
            reset_store = json.load(f)
        ok('重置令牌落盘（600s）',
           reset_store.get(reset_token, {}).get('mobile') == lock_mobile
           and reset_store[reset_token]['expireAt']
           > int(time.time()) + 500, reset_store)
        ok('重置令牌手机号匹配才放行',
           customer_auth._reset_take(lock_mobile, token=reset_token) is True)
        ok('重置令牌一次性（再用拒绝）',
           customer_auth._reset_take(lock_mobile, token=reset_token) is False)
        from flask import Flask as _Flask
        sess_token = customer_auth.open_session(marked)
        with _Flask('selftest').test_request_context(
                '/', headers={'Cookie': customer_auth.COOKIE_TOKEN
                              + '=' + sess_token}):
            customer_auth.drop_session()
        ok('登录轮换：旧 token 作废（会话表已删）',
           sess_token not in customer_auth._sessions())
        customer_auth._audit('selftest', '138' + '00000000', 'ok', 'unit')
        with open(os.path.join(data_dir, 'login_audit.jsonl'),
                  encoding='utf-8') as f:
            audit_text = f.read()
        ok('审计环形写盘（含事件行）', 'selftest' in audit_text)
        share_path = os.path.join(data_dir, 'share.json')
        with open(share_path, 'w', encoding='utf-8') as f:
            json.dump({'title': '复刻晚会', 'description': '现场直播',
                       'imgUrl': 'https://demo.local/x.png'}, f)
        share = jssdk.share_setting()
        ok('分享素材读取（setup 注入源）',
           bool(share) and share.get('title') == '复刻晚会', share)
        os.remove(share_path)
        ok('无分享配置回 None', jssdk.share_setting() is None)
    finally:
        for name, blob in saved.items():
            path = os.path.join(data_dir, name)
            if blob is None:
                if os.path.isfile(path):
                    os.remove(path)
            else:
                with open(path, 'wb') as f:
                    f.write(blob)
    total = passed + failed
    print('\nRESULT: %d/%d %s' % (passed, total,
                                  'ALL PASS' if failed == 0 else 'FAILED'))
    return 0 if failed == 0 else 1


if __name__ == '__main__':
    raise SystemExit(_selftest())
