"""live_toggle.py — 直播推流开关：直播间状态机 + 地址治理 + 唯一真值入口。

能力 / 判据 / 反例
------------------
能力：
  ① **状态机**（惰性判定，无定时器，适配 eventlet）：
     live_setting.json 的 phase 字段 ∈ off / preview / live / replay。
     · preview + airtime 到点 → 下一次请求自动视为 live（到点自动开播）；
     · 无 phase 字段（旧格式）按地址推断：pullAddress 非空 → live，
       replayAddress 非空 → replay，否则 off —— 向后兼容零回归。
  ② **端点响应** /weixin/guest/signin/live：
     · off：逐字原站 {"status":"warning","message":"直播未开启"}（顶层明文）；
     · live / replay：加密 data{pullAddress,platform,airtime,phase}；
     · preview：加密 data{pullAddress:'',airtime,phase:'preview'}（预告期大屏
       不拉流，setup.live=false；到点后自动翻 true）。
  ③ **setup.live**：/auth/passed/setup · /m/setup · 后台 current 三处经
     apply_hudongs 包装统一改写 = phase ∈ (live, replay)。
  ④ **地址治理**：保存入口（POST /m/activity/other/live）校验协议白名单
     （http/https/webrtc/rtmp/rtmps，长度>=10），非法拒绝并回原因；
     保存时服务端探测一次（Range GET，3s 上限）写 lastProbe{ok,status,
     latencyMs,at}，管理端可显示红绿。
判据：
  · 未配置 → 逐字「直播未开启」且 setup.live=false；
  · 保存合法 m3u8 → 端点回该地址、setup.live=true；
  · 清空 → 回到「直播未开启」；非法地址（如 "E2E0"）→ 拒绝保存；
  · phase=preview + airtime 已过 → setup.live 自动翻 true。
反例：修前 setup.live 恒 false（生成物存档值）→ 客户端永不请求 live 端点；
      修前任意字符串可保存 → 大屏拿到 "E2E0" 静默黑屏。
自检：python3 server/live_toggle.py（函数级，不依赖运行中的服务）。
"""
from __future__ import annotations

import json
import os
import time
from types import SimpleNamespace

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DATA = os.path.join(_ROOT, 'data')
_LIVE_FILE = os.path.join(_DATA, 'live_setting.json')

# 原站 off 态逐字（data/decrypted/weixin__guest__signin__live.json，【实测】）
OFF_DATA = {'status': 'warning', 'message': '直播未开启'}

PHASES = ('off', 'preview', 'live', 'replay')
_SCHEMES = ('http://', 'https://', 'webrtc://', 'rtmp://', 'rtmps://')
_PROBE_TIMEOUT = 3


def live_setting() -> dict:
    """后台保存的直播配置；文件缺失 / 坏 JSON 一律空对象（= 未开启）。"""
    try:
        with open(_LIVE_FILE, encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _airtime_reached(airtime) -> bool:
    """airtime 支持 'YYYY-MM-DD HH:MM[:SS]'（本地时区）或 epoch 秒。"""
    text = str(airtime or '').strip()
    if not text:
        return False
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M',
                '%Y/%m/%d %H:%M:%S', '%Y/%m/%d %H:%M'):
        try:
            return time.time() >= time.mktime(time.strptime(text, fmt))
        except Exception:
            continue
    try:
        return time.time() >= float(text)
    except Exception:
        return False


def effective_phase() -> str:
    """当前有效阶段（惰性判定；旧格式按地址推断，向后兼容）。"""
    cfg = live_setting()
    pull = str(cfg.get('pullAddress') or '').strip()
    replay = str(cfg.get('replayAddress') or '').strip()
    phase = str(cfg.get('phase') or '').strip().lower()
    if phase == 'preview':
        return 'live' if _airtime_reached(cfg.get('airtime')) else 'preview'
    if phase in ('live', 'replay', 'off'):
        if phase == 'live' and not pull:
            return 'off'                    # 防御：live 无地址降级
        if phase == 'replay' and not replay:
            return 'off'
        return phase
    # 无 / 非法 phase：按地址推断（旧格式兼容）
    if pull:
        return 'live'
    if replay:
        return 'replay'
    return 'off'


def live_on() -> bool:
    """直播可播（直播中或回放）= setup.live 的取值。"""
    return effective_phase() in ('live', 'replay')


def live_payload():
    """live 端点成功态的内层 data；off 返回 None。"""
    cfg = live_setting()
    phase = effective_phase()
    if phase == 'off':
        return None
    if phase == 'preview':
        return {'pullAddress': '', 'platform': cfg.get('platform') or '',
                'airtime': cfg.get('airtime') or '', 'phase': 'preview'}
    addr = (cfg.get('pullAddress') if phase == 'live'
            else cfg.get('replayAddress')) or ''
    return {'pullAddress': str(addr).strip(),
            'platform': cfg.get('platform') or '',
            'airtime': cfg.get('airtime') or '',
            'phase': phase}


def valid_pull(url) -> bool:
    """拉流地址白名单：空串放行（= 清空），非空必须协议合法且长度足够。"""
    text = str(url or '').strip()
    if not text:
        return True
    return len(text) >= 10 and text.lower().startswith(_SCHEMES)


def probe_url(url, timeout=_PROBE_TIMEOUT):
    """服务端可达性探测（Range GET，3s 上限）；失败也回记录不阻塞保存。"""
    text = str(url or '').strip()
    if not text:
        return None
    from urllib.request import Request, urlopen
    started = time.time()
    status, ok = 0, False
    try:
        req = Request(text, method='GET',
                      headers={'Range': 'bytes=0-0',
                               'User-Agent': 'sessionhd-probe'})
        with urlopen(req, timeout=timeout) as resp:
            status = int(resp.status)
            ok = 200 <= status < 400
    except Exception as e:
        status = int(getattr(e, 'code', 0) or 0)
        ok = 200 <= status < 400
    return {'ok': ok, 'status': status,
            'latencyMs': int((time.time() - started) * 1000),
            'at': time.strftime('%Y-%m-%d %H:%M:%S')}


def register(app, ctx):
    """挂直播开关（ctx 需 reply / override_route / json_body / write_json）。"""
    _reply = ctx.reply
    _override_route = ctx.override_route

    # ① setup.live 统一改写：生成物 routes.py 的三处视图
    #    （/auth/passed/setup · /m/setup · /m/customer/activity/setup/current）
    #    都经 state.apply_hudongs，patch 模块属性即可全端点生效。
    #    防重入：create_app 可能被多次调用。
    import state as _state
    if not getattr(_state.apply_hudongs, '_live_toggle_patched', False):
        _orig = _state.apply_hudongs

        def _apply_hudongs_with_live(config):
            out = _orig(config)
            if isinstance(out, dict):
                out['live'] = live_on()
            return out

        _apply_hudongs_with_live._live_toggle_patched = True
        _state.apply_hudongs = _apply_hudongs_with_live

    # ② 直播信息端点覆盖（生成物是「直播未开启」罐头）。
    def _signin_live():
        data = live_payload()
        if data is None:
            return _reply(dict(OFF_DATA), '/weixin/guest/signin/live')
        return _reply({'status': 'ok', 'message': '', 'data': data},
                      '/weixin/guest/signin/live')

    _override_route('/weixin/guest/signin/live', 'GET', _signin_live)

    # ③ 保存入口治理：POST /m/activity/other/live
    #    GET 仍走 client_misc 原实现（dispatcher 的 fallback 保留）。
    _json_body = getattr(ctx, 'json_body', None)
    _write_json = getattr(ctx, 'write_json', None)

    def _save_live():
        body = _json_body() if _json_body else None
        if not isinstance(body, dict) or not body:
            return _reply({'status': 'ok', 'message': '保存成功'},
                          '/m/activity/other/live')
        pull = str(body.get('pullAddress') or '').strip()
        replay = str(body.get('replayAddress') or '').strip()
        if not valid_pull(pull):
            return _reply({'status': 'warning',
                           'message': '拉流地址格式不支持（可用 http(s)://、'
                                      'webrtc://、rtmp(s)://）'},
                          '/m/activity/other/live')
        if not valid_pull(replay):
            return _reply({'status': 'warning',
                           'message': '回放地址格式不支持（可用 http(s)://、'
                                      'webrtc://、rtmp(s)://）'},
                          '/m/activity/other/live')
        phase = str(body.get('phase') or '').strip().lower()
        if phase not in PHASES + ('',):
            return _reply({'status': 'warning',
                           'message': '阶段非法（off/preview/live/replay）'},
                          '/m/activity/other/live')
        if not phase:                        # 旧前端不带 phase：按地址推断写回
            phase = 'live' if pull else ('replay' if replay else 'off')
        if phase == 'live' and not pull:
            return _reply({'status': 'warning',
                           'message': '直播中阶段需要拉流地址'},
                          '/m/activity/other/live')
        if phase == 'preview' and not str(body.get('airtime') or '').strip():
            return _reply({'status': 'warning',
                           'message': '预告阶段需要填写开播时间'},
                          '/m/activity/other/live')
        body['phase'] = phase
        body['lastProbe'] = probe_url(pull or replay or '')
        if _write_json:
            _write_json('live_setting.json', body)
        return _reply({'status': 'ok', 'message': '保存成功'},
                      '/m/activity/other/live')

    if _write_json:
        _override_route('/m/activity/other/live', 'POST', _save_live)

    return SimpleNamespace()


# ======================================================================
# 自检入口：python3 server/live_toggle.py（E4：自检随能力模块走）
# ======================================================================
def _selftest():
    touched = _LIVE_FILE
    saved = open(touched, 'rb').read() if os.path.isfile(touched) else None
    passed = failed = 0

    def ok(name, cond, detail=''):
        nonlocal passed, failed
        if cond:
            passed += 1
            print('  PASS', name)
        else:
            failed += 1
            print('  FAIL', name, '|', detail)

    def write(obj):
        with open(_LIVE_FILE, 'w', encoding='utf-8') as f:
            json.dump(obj, f, ensure_ascii=False)

    try:
        print('[1] phase 状态机（旧格式兼容）')
        write({})
        ok('空配置 → off', effective_phase() == 'off')
        ok('空配置 → 不开启', live_on() is False)
        write({'pullAddress': 'https://demo.local/live/x.m3u8'})
        ok('旧格式有地址 → live', effective_phase() == 'live')
        ok('live → setup.live=true', live_on() is True)
        ok('live 载荷带地址与 phase',
           (live_payload() or {}).get('pullAddress', '').endswith('.m3u8')
           and (live_payload() or {}).get('phase') == 'live')
        write({'replayAddress': 'https://demo.local/live/r.m3u8'})
        ok('旧格式回放 → replay', effective_phase() == 'replay')
        ok('replay → setup.live=true', live_on() is True)
        write({'phase': 'live', 'pullAddress': ''})
        ok('live 无地址 → 降级 off（防御）', effective_phase() == 'off')

        print('[2] preview 到点自动开播')
        future = time.strftime('%Y-%m-%d %H:%M:%S',
                               time.localtime(time.time() + 3600))
        write({'phase': 'preview', 'pullAddress': 'https://demo.local/x.m3u8',
               'airtime': future})
        ok('未到点 → preview', effective_phase() == 'preview')
        ok('preview → setup.live=false', live_on() is False)
        ok('preview 载荷无地址',
           (live_payload() or {}).get('pullAddress') == '')
        past = time.strftime('%Y-%m-%d %H:%M:%S',
                             time.localtime(time.time() - 60))
        write({'phase': 'preview', 'pullAddress': 'https://demo.local/x.m3u8',
               'airtime': past})
        ok('已到点 → 自动 live', effective_phase() == 'live')
        ok('到点后 setup.live=true', live_on() is True)
        epoch_past = str(int(time.time()) - 60)
        write({'phase': 'preview', 'pullAddress': 'https://demo.local/x.m3u8',
               'airtime': epoch_past})
        ok('epoch 时间到点同样生效', effective_phase() == 'live')

        print('[3] 地址白名单')
        ok('m3u8 合法', valid_pull('https://a.local/live/x.m3u8'))
        ok('flv 合法', valid_pull('http://a.local/live/x.flv'))
        ok('webrtc 合法', valid_pull('webrtc://a.local/live/x'))
        ok('rtmp 合法', valid_pull('rtmp://a.local/live/x'))
        ok('空串放行（=清空）', valid_pull(''))
        ok('裸字符串拒绝（E2E0）', not valid_pull('E2E0'))
        ok('file:// 拒绝', not valid_pull('file:///etc/passwd'))
        ok('javascript: 拒绝', not valid_pull('javascript:alert(1)'))
        ok('过短拒绝', not valid_pull('http://'))

        print('[4] 探测')
        probe = probe_url('')
        ok('空地址不探测', probe is None)
        probe = probe_url('http://127.0.0.1:1/none.m3u8', timeout=1)
        ok('不可达地址回记录（ok=false 且带延迟）',
           isinstance(probe, dict) and probe.get('ok') is False
           and probe.get('latencyMs') is not None)
    finally:
        if saved is None:
            if os.path.isfile(touched):
                os.remove(touched)
        else:
            with open(touched, 'wb') as f:
                f.write(saved)
    total = passed + failed
    print('\nRESULT: %d/%d %s' % (passed, total,
                                  'ALL PASS' if failed == 0 else 'FAILED'))
    return 0 if failed == 0 else 1


if __name__ == '__main__':
    raise SystemExit(_selftest())
