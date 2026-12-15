"""Shared stage configuration and safe local media uploads."""
from __future__ import annotations

import hmac
import json
import os
import re
import threading
import uuid
from pathlib import Path

import lottery_state as _ls
from flask import abort, jsonify, request, send_from_directory
from werkzeug.utils import secure_filename

_ROOT = Path(__file__).resolve().parent.parent
_SERVER = Path(__file__).resolve().parent
_DATA = _ROOT / 'data'
_ASSETS = _DATA / 'stage-assets'
_CONFIG = _DATA / 'stage_config.json'
_LOCK = threading.RLock()
_SCENE_KEYS = frozenset((
    'signin', 'wall', 'danmaku', 'box', 'lucky', 'pachinko',
    'points', 'ranking', 'eliminate', 'sing', 'answer', 'ccard',
    *_ls.CATEGORIES, *_ls.LOTTERY_CATEGORIES,
    # 场景键 = 大屏 hudongCode（`/screen/#/<code>` 真实路由，单数）。
    # 后台「趣味游戏」接口用复数路径（/m/activity/game/energybars），
    # 那是后台 URL，不是大屏路由 —— 曾误用复数致 21 个场景指向不存在的页面。
    'energybar', 'horizontal', 'vertical',
    'money', 'lrclick', 'lrslide', 'circletouch', 'hecombine',
    'tugofwar', 'boomy', 'lightup', 'shoot', 'slice', 'beat',
    'jumping', 'puzzle', 'rhythm', 'sport', 'cornucopia',
))
_SCENE_RE = re.compile(r'^[a-z][a-z0-9_]{0,47}$')
_COLOR_RE = re.compile(r'^#[0-9a-fA-F]{6}$')
_ASSET_RE = re.compile(r'^/stage/assets/[a-f0-9]{32}\.[a-z0-9]{2,5}$')
_MEDIA = {
    'image': {
        '.png': ('image/png', 10 * 1024 * 1024),
        '.jpg': ('image/jpeg', 10 * 1024 * 1024),
        '.jpeg': ('image/jpeg', 10 * 1024 * 1024),
        '.webp': ('image/webp', 10 * 1024 * 1024),
        '.gif': ('image/gif', 10 * 1024 * 1024),
    },
    'audio': {
        '.mp3': ('audio/mpeg', 15 * 1024 * 1024),
        '.wav': ('audio/wav', 15 * 1024 * 1024),
        '.ogg': ('audio/ogg', 15 * 1024 * 1024),
        '.m4a': ('audio/mp4', 15 * 1024 * 1024),
    },
    'video': {
        '.mp4': ('video/mp4', 100 * 1024 * 1024),
        '.webm': ('video/webm', 100 * 1024 * 1024),
    },
    'font': {
        '.woff2': ('font/woff2', 5 * 1024 * 1024),
        '.woff': ('font/woff', 5 * 1024 * 1024),
        '.ttf': ('font/ttf', 5 * 1024 * 1024),
        '.otf': ('font/otf', 5 * 1024 * 1024),
    },
}
_FIELD_KIND = {
    'backgroundImage': 'image', 'qrImage': 'image', 'music': 'audio',
    'backgroundVideo': 'video', 'font': 'font',
}
_DEFAULTS = {
    'title': '活动现场',
    'themeColor': '#5b8cff',
    'backgroundColor': '#101522',
    'backgroundImage': '',
    'backgroundVideo': '',
    'music': '',
    'soundEffects': {},
    'font': '',
    'qrImage': '',
}


def _default_scene(scene):
    settings = dict(_DEFAULTS)
    settings['route'] = ('/screen/' if scene == 'default'
                         else '/screen/index.html#/%s' % scene)
    return settings


def _scene_names():
    import game_catalog
    return {key: (game_catalog.get_game(key) or {}).get('name', key)
            for key in _SCENE_KEYS}


def _lan_ip():
    """本机局域网 IP（UDP connect 不发包，只取路由出口地址）。"""
    import socket
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(('10.255.255.255', 1))
            return sock.getsockname()[0]
        finally:
            sock.close()
    except OSError:
        return ''


def _share_url():
    """手机参与地址。舞台在本机打开（127.0.0.1）时，二维码若照抄
    127.0.0.1 手机扫了打不开 —— 换成本机局域网地址；服务只绑 127.0.0.1
    时局域网本就访问不到，如实返回 lanReachable=False 由页面提示。"""
    host = (request.host or '').strip()
    hostname, _sep, port = host.rpartition(':') if ':' in host else (host, '', '')
    port = port if _sep else ''
    bind = (os.environ.get('HOST') or '127.0.0.1').strip()
    reachable = bind not in ('127.0.0.1', 'localhost', '::1')
    if hostname in ('127.0.0.1', 'localhost', '::1', '[::1]'):
        lan = _lan_ip()
        if lan:
            hostname = lan
    origin = '%s://%s%s' % (request.scheme, hostname, (':' + port) if port else '')
    return origin + '/client/', reachable


def _empty_config():
    return {'version': 1, 'activeScene': 'signin',
            'defaults': dict(_DEFAULTS), 'scenes': {}}


def _load_config():
    try:
        with _CONFIG.open(encoding='utf-8') as stream:
            data = json.load(stream)
    except FileNotFoundError:
        return _empty_config()
    if (not isinstance(data, dict) or not isinstance(data.get('defaults'), dict)
            or not isinstance(data.get('scenes'), dict)):
        raise ValueError('stage_config.json has an invalid shape')
    data['defaults'] = {
        key: value for key, value in data['defaults'].items()
        if key in _DEFAULTS
    }
    data['scenes'] = {
        scene: {'route': override['route']}
        for scene, override in data['scenes'].items()
        if isinstance(override, dict) and isinstance(override.get('route'), str)
    }
    return data


def _save_config(data):
    _DATA.mkdir(parents=True, exist_ok=True)
    tmp = _CONFIG.with_name(_CONFIG.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        with tmp.open('w', encoding='utf-8') as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, _CONFIG)
    finally:
        if tmp.exists():
            tmp.unlink()


def _scene_key(value):
    scene = str(value or '').strip().lower()
    if scene == 'default':
        return scene
    if not _SCENE_RE.fullmatch(scene) or scene not in _SCENE_KEYS:
        raise ValueError('unknown scene')
    return scene


def _asset_url(value, expected_kind):
    value = str(value or '')
    if not value:
        return ''
    if not _ASSET_RE.fullmatch(value):
        raise ValueError('media must be an uploaded local stage asset')
    suffix = Path(value).suffix.lower()
    if suffix not in _MEDIA[expected_kind]:
        raise ValueError('media type does not match %s' % expected_kind)
    return value


def _validate_settings(raw):
    if not isinstance(raw, dict):
        raise ValueError('settings must be an object')
    allowed = set(_DEFAULTS) | {'route'}
    if set(raw) - allowed:
        raise ValueError('unknown setting field')
    out = {}
    for key, value in raw.items():
        if key in _FIELD_KIND:
            out[key] = _asset_url(value, _FIELD_KIND[key])
        elif key == 'title':
            text = str(value or '').strip()
            if len(text) > 80:
                raise ValueError('title is too long')
            out[key] = text
        elif key == 'themeColor':
            if not isinstance(value, str) or not _COLOR_RE.fullmatch(value):
                raise ValueError('themeColor must be a #RRGGBB color')
            out[key] = value.lower()
        elif key == 'backgroundColor':
            if not isinstance(value, str) or not _COLOR_RE.fullmatch(value):
                raise ValueError('backgroundColor must be a #RRGGBB color')
            out[key] = value.lower()
        elif key == 'route':
            if not isinstance(value, str) or not value.startswith('/screen/'):
                raise ValueError('route must be a local /screen/ path')
            if value.startswith('//') or '\\' in value or '..' in value or len(value) > 256:
                raise ValueError('invalid screen route')
            out[key] = value
        elif key == 'soundEffects':
            if not isinstance(value, dict) or len(value) > 12:
                raise ValueError('soundEffects must be a map of at most 12 entries')
            sounds = {}
            for name, url in value.items():
                label = str(name).strip()
                if not label or len(label) > 40:
                    raise ValueError('invalid sound effect name')
                sounds[label] = _asset_url(url, 'audio')
            out[key] = sounds
    return out


def _merged_config(data, scene):
    scene_defaults = _default_scene(scene)
    merged = dict(scene_defaults)
    merged.update(data['defaults'])
    if scene != 'default':
        override = data['scenes'].get(scene) or {}
        if set(override) - {'route'}:
            raise ValueError('scene overrides may only contain a route')
        merged.update(override)
    return merged


def _require_admin():
    from admin_guard import ENV_TOKEN, _supplied_token, admin_open
    if admin_open():
        return None
    expected = (os.environ.get(ENV_TOKEN) or '').strip()
    supplied = _supplied_token(request)
    if not expected or not supplied or not hmac.compare_digest(supplied, expected):
        return jsonify({'error': 'admin token required'}), 401
    return None


def _valid_asset(kind, suffix, content):
    if not content:
        return False
    if kind == 'image':
        signatures = {
            '.png': (b'\x89PNG\r\n\x1a\n',),
            '.jpg': (b'\xff\xd8\xff',),
            '.jpeg': (b'\xff\xd8\xff',),
            '.webp': (b'RIFF',),
            '.gif': (b'GIF87a', b'GIF89a'),
        }
        if not any(content.startswith(sig) for sig in signatures[suffix]):
            return False
        return suffix != '.webp' or content[8:12] == b'WEBP'
    if kind == 'audio':
        return {
            '.mp3': content.startswith((b'ID3', b'\xff\xfb', b'\xff\xf3', b'\xff\xf2')),
            '.wav': content.startswith(b'RIFF') and content[8:12] == b'WAVE',
            '.ogg': content.startswith(b'OggS'),
            '.m4a': len(content) >= 12 and content[4:8] == b'ftyp',
        }[suffix]
    if kind == 'video':
        return (len(content) >= 12 and content[4:8] == b'ftyp') if suffix == '.mp4' \
            else content.startswith(b'\x1aE\xdf\xa3')
    if kind == 'font':
        return content.startswith((b'\x00\x01\x00\x00', b'OTTO', b'wOFF', b'wOF2', b'true'))
    return False


def register(app):
    @app.get('/stage/share')
    def stage_share():
        url, reachable = _share_url()
        return jsonify({'url': url, 'lanReachable': reachable})

    @app.get('/stage/qr.svg')
    def stage_qr():
        """手机参与入口二维码（未上传二维码图片时舞台自动用它）。

        只编码服务端算出的 /client/ 地址，不接受任意文本 —— 避免被当成
        任意内容的二维码生成器。"""
        import io
        import segno
        url, _reachable = _share_url()
        buf = io.BytesIO()
        segno.make(url, error='m').save(buf, kind='svg', scale=8, border=2,
                                        dark='#000000', light='#ffffff')
        resp = app.response_class(buf.getvalue(), mimetype='image/svg+xml')
        resp.headers['Cache-Control'] = 'no-store'
        return resp

    @app.get('/stage/admin')
    def stage_admin_page():
        return send_from_directory(_SERVER, 'stage_admin.html',
                                   mimetype='text/html')

    @app.get('/screen/stage/')
    def shared_stage_page():
        return send_from_directory(_SERVER, 'stage_display.html',
                                   mimetype='text/html')

    @app.get('/stage/config')
    def stage_config_get():
        try:
            with _LOCK:
                data = _load_config()
            scene = _scene_key(request.args.get('scene') or data['activeScene'])
            return jsonify({
                'version': int(data.get('version') or 1),
                'activeScene': data['activeScene'],
                'scene': scene,
                'defaults': data['defaults'],
                'override': data['scenes'].get(scene, {}) if scene != 'default' else {},
                'config': _merged_config(data, scene),
                'scenes': sorted(_SCENE_KEYS),
                'sceneNames': _scene_names(),
                'roundScenes': sorted(_ls.CATEGORIES + _ls.LOTTERY_CATEGORIES),
            })
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400

    @app.post('/stage/config')
    def stage_config_save():
        denied = _require_admin()
        if denied:
            return denied
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify({'error': 'JSON object required'}), 400
        try:
            scene = _scene_key(body.get('scene'))
            raw_settings = body.get('settings')
            if not isinstance(raw_settings, dict):
                raise ValueError('settings must be an object')
            if scene == 'default' and 'route' in raw_settings:
                raise ValueError('scene routes are separate from stage appearance')
            if scene != 'default' and set(raw_settings) - {'route'}:
                raise ValueError('stage appearance is global; scene overrides only select routes')
            remove = {key for key, value in raw_settings.items()
                      if value is None and key in _DEFAULTS}
            settings = _validate_settings({
                key: value for key, value in raw_settings.items()
                if value is not None})
            with _LOCK:
                data = _load_config()
                if scene == 'default':
                    if remove:
                        raise ValueError('global defaults cannot inherit fields')
                    data['defaults'].update(settings)
                else:
                    override = data['scenes'].setdefault(scene, {})
                    for key in remove:
                        override.pop(key, None)
                    override.update(settings)
                data['version'] = int(data.get('version') or 1) + 1
                _save_config(data)
            return jsonify({'ok': True, 'version': data['version'],
                            'config': _merged_config(data, scene)})
        except (TypeError, ValueError) as exc:
            return jsonify({'error': str(exc)}), 400

    @app.post('/stage/reset')
    def stage_config_reset():
        denied = _require_admin()
        if denied:
            return denied
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify({'error': 'JSON object required'}), 400
        try:
            scene = _scene_key(body.get('scene'))
            with _LOCK:
                data = _load_config()
                if scene == 'default':
                    data['defaults'] = dict(_DEFAULTS)
                    data['scenes'] = {}
                else:
                    data['scenes'].pop(scene, None)
                data['version'] = int(data.get('version') or 1) + 1
                _save_config(data)
            return jsonify({'ok': True, 'version': data['version']})
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400

    @app.post('/stage/active')
    def stage_set_active():
        denied = _require_admin()
        if denied:
            return denied
        body = request.get_json(silent=True)
        try:
            scene = _scene_key((body or {}).get('scene'))
            with _LOCK:
                data = _load_config()
                data['activeScene'] = scene
                data['version'] = int(data.get('version') or 1) + 1
                _save_config(data)
            return jsonify({'ok': True, 'activeScene': scene,
                            'version': data['version']})
        except (AttributeError, TypeError, ValueError) as exc:
            return jsonify({'error': str(exc)}), 400

    @app.post('/stage/control')
    def stage_control():
        denied = _require_admin()
        if denied:
            return denied
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify({'error': 'JSON object required'}), 400
        try:
            scene = _scene_key(body.get('scene'))
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400
        action = body.get('action')
        if scene not in _ls.CATEGORIES and not _ls.is_lottery(scene):
            return jsonify({'error': 'this scene has no server-controlled round'}), 422
        import ws_extra
        if action == 'start':
            ok, view = ws_extra.start_round(scene, actor='stage-admin')
        elif action == 'over':
            ok, view = ws_extra.over_round(scene, actor='stage-admin')
        elif action == 'void':
            ok, view = ws_extra.void_and_redraw(
                scene, body.get('tradeNo'), body.get('reason'),
                actor='stage-admin')
        else:
            return jsonify({'error': 'action must be start, over, or void'}), 400
        if not ok:
            return jsonify({'error': 'round is missing or not in a controllable state'}), 409
        with _LOCK:
            data = _load_config()
            data['activeScene'] = scene
            data['version'] = int(data.get('version') or 1) + 1
            _save_config(data)
        round_id = (view.get('round', {}).get('id')
                    if action == 'void' and isinstance(view, dict)
                    else view.get('id') if isinstance(view, dict) else None)
        return jsonify({'ok': True, 'activeScene': scene,
                        'version': data['version'],
                        'roundId': round_id})

    @app.get('/stage/actions')
    def stage_actions():
        denied = _require_admin()
        if denied:
            return denied
        try:
            scene = _scene_key(request.args.get('scene'))
            if scene not in _ls.CATEGORIES and not _ls.is_lottery(scene):
                raise ValueError('scene has no lottery action log')
            raw_round = request.args.get('roundId')
            actions = _ls.actions_for_round(
                scene, int(raw_round) if raw_round else None)
            return jsonify({'scene': scene, 'actions': actions})
        except (TypeError, ValueError) as exc:
            return jsonify({'error': str(exc)}), 400

    @app.post('/stage/assets')
    def stage_asset_upload():
        denied = _require_admin()
        if denied:
            return denied
        max_request_size = max(
            limit for allowed in _MEDIA.values()
            for _mime, limit in allowed.values()) + 1024 * 1024
        if request.content_length is None:
            return jsonify({'error': 'content length is required'}), 411
        if request.content_length > max_request_size:
            return jsonify({'error': 'request exceeds the upload size limit'}), 413
        kind = (request.form.get('kind') or '').strip()
        upload = request.files.get('file')
        if kind not in _MEDIA or not upload or not upload.filename:
            return jsonify({'error': 'file and valid kind are required'}), 400
        original_name = secure_filename(upload.filename)
        suffix = Path(original_name).suffix.lower()
        spec = _MEDIA[kind].get(suffix)
        if not spec:
            return jsonify({'error': 'unsupported file extension'}), 415
        mime, limit = spec
        if request.content_length and request.content_length > limit + 1024 * 1024:
            return jsonify({'error': 'file exceeds the size limit'}), 413
        content = upload.stream.read(limit + 1)
        if len(content) > limit:
            return jsonify({'error': 'file exceeds the size limit'}), 413
        if not _valid_asset(kind, suffix, content):
            return jsonify({'error': 'file content does not match its type'}), 415
        _ASSETS.mkdir(parents=True, exist_ok=True)
        filename = uuid.uuid4().hex + suffix
        target = _ASSETS / filename
        tmp = _ASSETS / (filename + '.tmp')
        try:
            with tmp.open('wb') as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, target)
        finally:
            if tmp.exists():
                tmp.unlink()
        return jsonify({'ok': True, 'url': '/stage/assets/' + filename,
                        'kind': kind, 'mime': mime, 'size': len(content)})

    @app.get('/stage/assets/<path:filename>')
    def stage_asset_get(filename):
        safe = secure_filename(filename)
        if safe != filename or not re.fullmatch(
                r'[a-f0-9]{32}\.(?:png|jpg|jpeg|webp|gif|mp3|wav|ogg|m4a|mp4|webm|woff2|woff|ttf|otf)',
                filename):
            abort(404)
        return send_from_directory(_ASSETS, filename, conditional=True)
