"""Isolated configuration and media storage for each screen game."""
from __future__ import annotations

import hmac
import json
import os
import re
import threading
import uuid
from pathlib import Path

from flask import abort, jsonify, request, send_from_directory
from werkzeug.utils import secure_filename

import game_catalog

_SERVER = Path(__file__).resolve().parent
_DATA_ROOT = Path(__file__).resolve().parent.parent / 'data' / 'game_assets'
_LOCK = threading.RLock()
_COLOR = re.compile(r'^#[0-9a-fA-F]{6}$')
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
}
_ASSET_NAME = re.compile(
    r'^[a-f0-9]{32}\.(?:png|jpg|jpeg|webp|gif|mp3|wav|ogg|m4a|mp4|webm)$')


def _directory(game):
    return _DATA_ROOT / game


def _config_path(game):
    return _directory(game) / 'config.json'


def _admin_denial():
    from admin_guard import ENV_TOKEN, _supplied_token, admin_open
    if admin_open():
        return None
    expected = (os.environ.get(ENV_TOKEN) or '').strip()
    supplied = _supplied_token(request)
    if not expected or not supplied or not hmac.compare_digest(supplied, expected):
        return jsonify({'error': 'admin token required'}), 401
    return None


def _asset_url(game, key, value, kind):
    value = str(value or '')
    if not value:
        return ''
    if not value.startswith('/game-assets/%s/assets/' % game):
        raise ValueError('assets must belong to this game')
    name = value.rsplit('/', 1)[-1]
    if not _ASSET_NAME.fullmatch(name):
        raise ValueError('invalid local asset URL')
    if Path(name).suffix.lower() not in _MEDIA[kind]:
        raise ValueError('asset type does not match the slot')
    return value


def _defaults(game):
    result = {
        'title': game_catalog.GAMES[game]['name'],
        'themeColor': '#5b8cff',
        'backgroundColor': '#101522',
        'duration': 60,
        'rules': '',
        'soundEffects': {},
        'characters': [],
        'items': [],
    }
    for slot in game_catalog.GAMES[game]['slots']:
        result[slot['key']] = ''
    return result


def _load(game):
    path = _config_path(game)
    try:
        with path.open(encoding='utf-8') as stream:
            data = json.load(stream)
    except FileNotFoundError:
        data = {}
    if not isinstance(data, dict) or not isinstance(data.get('settings', {}), dict):
        raise ValueError('game config has an invalid shape')
    settings = _defaults(game)
    settings.update(data.get('settings') or {})
    return {'version': int(data.get('version') or 1), 'settings': settings}


def _write(game, data):
    directory = _directory(game)
    directory.mkdir(parents=True, exist_ok=True)
    target = _config_path(game)
    temporary = directory / ('config.' + uuid.uuid4().hex + '.tmp')
    try:
        with temporary.open('w', encoding='utf-8') as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        if temporary.exists():
            temporary.unlink()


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
        return (any(content.startswith(sig) for sig in signatures[suffix])
                and (suffix != '.webp' or content[8:12] == b'WEBP'))
    if kind == 'audio':
        return {
            '.mp3': content.startswith((b'ID3', b'\xff\xfb', b'\xff\xf3', b'\xff\xf2')),
            '.wav': content.startswith(b'RIFF') and content[8:12] == b'WAVE',
            '.ogg': content.startswith(b'OggS'),
            '.m4a': len(content) >= 12 and content[4:8] == b'ftyp',
        }[suffix]
    return ((len(content) >= 12 and content[4:8] == b'ftyp')
            if suffix == '.mp4' else content.startswith(b'\x1aE\xdf\xa3'))


def _validate_settings(game, raw):
    if not isinstance(raw, dict):
        raise ValueError('settings must be an object')
    defaults = _defaults(game)
    if set(raw) - set(defaults):
        raise ValueError('unknown game setting')
    slot_kinds = {slot['key']: slot['kind']
                  for slot in game_catalog.GAMES[game]['slots']}
    clean = {}
    for key, value in raw.items():
        if key in slot_kinds:
            clean[key] = _asset_url(game, key, value, slot_kinds[key])
        elif key in ('title', 'rules'):
            text = str(value or '')
            limit = 80 if key == 'title' else 2000
            if len(text) > limit:
                raise ValueError('%s is too long' % key)
            clean[key] = text
        elif key in ('themeColor', 'backgroundColor'):
            if not isinstance(value, str) or not _COLOR.fullmatch(value):
                raise ValueError('%s must be a #RRGGBB color' % key)
            clean[key] = value.lower()
        elif key == 'duration':
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 3600:
                raise ValueError('duration must be between 0 and 3600 seconds')
            clean[key] = value
        elif key == 'soundEffects':
            if not isinstance(value, dict) or len(value) > 12:
                raise ValueError('soundEffects must be a map of at most 12 entries')
            clean[key] = {
                str(name)[:40]: _asset_url(game, 'soundEffects', url, 'audio')
                for name, url in value.items()
            }
        elif key in ('characters', 'items'):
            if not isinstance(value, list) or len(value) > 20:
                raise ValueError('%s must contain at most 20 entries' % key)
            rows = []
            for entry in value:
                if not isinstance(entry, dict):
                    raise ValueError('%s entries must be objects' % key)
                rows.append({
                    'name': str(entry.get('name') or '')[:40],
                    'image': _asset_url(game, key, entry.get('image'), 'image'),
                })
            clean[key] = rows
    return clean


def _game_for_pattern(code):
    """图案 code（`lamp_default`）或 hudongCode（`lamp`）→ 游戏键（最长前缀）。"""
    code = (code or '').strip()
    best = ''
    for game in game_catalog.GAMES:
        if (code == game or code.startswith(game + '_')) and len(game) > len(best):
            best = game
    return best or None


def material_overrides(code):
    """把本游戏素材库里的上传接到**原站素材体系**（大屏真正消费的地方）。

    原站大屏 `loadHudongPattern({hudongPatternList, customPatternList})` 里
    `overrideDefaultPattern` 按 patternCode 把 customPatternMaterialList 的
    `{type, src, suffix}` 覆盖到 materials（index.js 实读）；各玩法页模板读
    `materials.screen_bg.{src,suffix}`（suffix='video' 走视频）、
    `materials.screen_bgm.src`（背景音乐）。

    只接**通用且无切图配置**的两类：背景（screen_bg）与背景音乐（screen_bgm）。
    screen_spirit / screen_result 等带精灵图坐标 config，换成任意图会被错切，
    不在此接入。返回 customPatternMaterialList 行（可能为空）。
    """
    game = _game_for_pattern(code)
    if not game:
        return []
    try:
        with _LOCK:
            settings = _load(game)['settings']
    except (OSError, ValueError, TypeError):
        return []
    rows = []
    video = settings.get('backgroundVideo') or ''
    image = settings.get('backgroundImage') or ''
    # 只对实测生效的游戏注入（画布类玩法 screen_bg 走切图，换图会报错）
    if game not in game_catalog.LIVE_BG:
        video = image = ''
    if video:
        rows.append({'type': 'screen_bg', 'src': video, 'suffix': 'video'})
    elif image:
        rows.append({'type': 'screen_bg', 'src': image, 'suffix': 'default'})
    if settings.get('music') and game in game_catalog.LIVE_BGM:
        rows.append({'type': 'screen_bgm', 'src': settings['music'],
                     'suffix': 'default'})
    return rows


_NEEDS_ARCHIVE = frozenset(('tugofwar',))


def with_material_overrides(code, data):
    """在 /m/materials 应答上叠加 customPatternList（不改缓存里的原对象）。

    无图案存档（data/decrypted 不入库，全新部署即如此）时原应答是空分页，
    原站 overrideDefaultPattern 只覆盖**已存在**的图案 → 叠加无效。此时合成
    图案行：code 取请求 code 及页面实际查的 `<code>_default`（大屏 get() 用
    hudongCode + defaultPatternCodeSuffix 查图案），素材即用户上传。
    """
    if not isinstance(data, dict):
        return data
    rows = material_overrides(code)
    if not rows:
        return data
    if not data.get('hudongPatternList'):
        # 拔河：页面 init 读 screen_spirit.config 的切图尺寸，只有背景/音乐的
        # 合成图案会让它 `undefined.width` 报错（空库实测）→ 无存档时不合成
        if _game_for_pattern(code) in _NEEDS_ARCHIVE:
            return data
        codes = [code] + ([code + '_default'] if '_' not in code else [])
        return {'hudongPatternList': [
            {'id': 0, 'code': c, 'name': '自定义素材', 'screenStyle': '',
             'clientStyle': '',
             'hudongPatternMaterialList': [dict(r, config='{}') for r in rows]}
            for c in codes], 'customPatternList': []}
    out = dict(data)
    out['customPatternList'] = list(data.get('customPatternList') or []) + [
        {'patternCode': pattern.get('code'), 'screenStyle': '',
         'customPatternMaterialList': [dict(r) for r in rows]}
        for pattern in data['hudongPatternList'] if pattern.get('code')]
    return out


def register(app):
    @app.get('/game-assets/admin')
    def game_asset_catalog_page():
        return send_from_directory(_SERVER, 'game_assets_catalog.html',
                                   mimetype='text/html')

    @app.get('/game-assets/catalog')
    def game_asset_catalog():
        return jsonify({'games': list(game_catalog.GAMES.values())})

    @app.get('/game-assets/admin/<game>')
    def game_asset_admin(game):
        if not game_catalog.get_game(game):
            abort(404)
        return send_from_directory(_SERVER, 'game_assets_admin.html',
                                   mimetype='text/html')

    @app.get('/game-assets/<game>/config')
    def game_asset_config(game):
        definition = game_catalog.get_game(game)
        if not definition:
            abort(404)
        try:
            with _LOCK:
                saved = _load(game)
            return jsonify({'game': definition, **saved})
        except (OSError, ValueError, TypeError) as exc:
            return jsonify({'error': str(exc)}), 500

    @app.post('/game-assets/<game>/config')
    def game_asset_config_save(game):
        if not game_catalog.get_game(game):
            abort(404)
        denied = _admin_denial()
        if denied:
            return denied
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify({'error': 'JSON object required'}), 400
        try:
            values = _validate_settings(game, body.get('settings'))
            with _LOCK:
                saved = _load(game)
                saved['settings'].update(values)
                saved['version'] += 1
                _write(game, saved)
            return jsonify({'ok': True, **saved})
        except (TypeError, ValueError, OSError) as exc:
            return jsonify({'error': str(exc)}), 400

    @app.post('/game-assets/<game>/reset')
    def game_asset_reset(game):
        if not game_catalog.get_game(game):
            abort(404)
        denied = _admin_denial()
        if denied:
            return denied
        with _LOCK:
            previous = _load(game)
            saved = {'version': previous['version'] + 1, 'settings': _defaults(game)}
            _write(game, saved)
        return jsonify({'ok': True, **saved})

    @app.post('/game-assets/<game>/assets')
    def game_asset_upload(game):
        definition = game_catalog.get_game(game)
        if not definition:
            abort(404)
        denied = _admin_denial()
        if denied:
            return denied
        if request.content_length is None:
            return jsonify({'error': 'content length is required'}), 411
        if request.content_length > 101 * 1024 * 1024:
            return jsonify({'error': 'request exceeds upload size limit'}), 413
        slot = request.form.get('slot') or ''
        slot_definition = next((row for row in definition['slots']
                               if row['key'] == slot), None)
        upload = request.files.get('file')
        if not slot_definition or not upload or not upload.filename:
            return jsonify({'error': 'valid slot and file are required'}), 400
        original_name = secure_filename(upload.filename)
        suffix = Path(original_name).suffix.lower()
        spec = _MEDIA[slot_definition['kind']].get(suffix)
        if not spec:
            return jsonify({'error': 'unsupported file extension'}), 415
        mime, limit = spec
        content = upload.stream.read(limit + 1)
        if len(content) > limit:
            return jsonify({'error': 'file exceeds the size limit'}), 413
        if not _valid_asset(slot_definition['kind'], suffix, content):
            return jsonify({'error': 'file content does not match its type'}), 415
        directory = _directory(game) / 'assets'
        directory.mkdir(parents=True, exist_ok=True)
        filename = uuid.uuid4().hex + suffix
        target = directory / filename
        temporary = directory / (filename + '.tmp')
        try:
            with temporary.open('wb') as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, target)
        finally:
            if temporary.exists():
                temporary.unlink()
        return jsonify({
            'ok': True, 'slot': slot, 'kind': slot_definition['kind'],
            'mime': mime, 'size': len(content),
            'url': '/game-assets/%s/assets/%s' % (game, filename),
        })

    @app.get('/game-assets/<game>/assets/<filename>')
    def game_asset_file(game, filename):
        if not game_catalog.get_game(game) or not _ASSET_NAME.fullmatch(filename):
            abort(404)
        return send_from_directory(_directory(game) / 'assets', filename,
                                   conditional=True)
