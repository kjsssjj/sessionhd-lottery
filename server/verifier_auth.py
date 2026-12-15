"""核销授权 —— /verifier/* 核销员体系（PURPOSE §3 核销闸门）。

能力 / 判据 / 反例
------------------
能力：data/verifier_auth.json（{"status": "", "user": {...}}，''=未申请 /
      '0'=审核中 / '1'=已授权）是核销授权的唯一真值：
      ① GET  /verifier/data：回 {user,status}（原站完整信封逐字，
         message='操作成功'；前端 Become 页按 status 三态展示）；
      ② POST /verifier/become：未申请 → 落 status='0'（审核中）；已有申请 →
         原站逐字 {"status":"fail","message":"请勿重复申请"}（decrypted 实抓）；
      ③ POST /verifier/verify/do：未授权 → 原站逐字
         {"status":"error","message":"权限不足"}；授权 → issue_grant() 真落库
         （winning_record.status='1' + lottery_grants 流水），无单 → 奖品不存在；
      ④ GET  /verifier/verify/record?tradeNo=：未授权 → 权限不足；授权 →
         单信息；无单 → 原站逐字 {"status":"ok","message":""}（decrypted 实抓）；
      ⑤ POST /verifier/verify/self：自助通道（原站在未授权时也走到查单，
         回「奖品不存在」而非「权限不足」→ 不要求核销员授权）：
         无单 → 原站逐字 {"status":"fail","message":"奖品不存在"}；有单 → 真落库；
      ⑥ GET/POST /verifier/record/list：未授权 → 权限不足；授权 → 核销流水。
判据：未授权 verify/do 逐字「权限不足」且库零变化；把授权表 status 置 '1'
      后同请求真落库（库内 status='1' + 流水 +1）；become 后 status='0' 且
      再次 become 逐字「请勿重复申请」；self 未知单逐字「奖品不存在」。
反例：修前 verify/do 恒「权限不足」（生成物罐头）→ 授权后也核销不了；
      become 恒「请勿重复申请」→ 第一次申请就失败；/verifier/data 三层包装
      （外层 data 又套完整信封）→ 前端 e.user undefined，Become 页永远空白。

来源：原站 decrypted 实抓（data/decrypted/verifier__*.json）+ 前端四 chunk
实读（Become/Verify/Record 页字段与请求契约）。授权表三态与 become/self 的
成功内层形态为本地设计——原站未采集到这些态【推断】；前端只依赖外层
status=='ok' 与 data 内层为对象/数组，形态不敏感。
"""
from __future__ import annotations

import json
import os
import uuid
from types import SimpleNamespace

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_AUTH_FILE = os.path.join(_ROOT, 'data', 'verifier_auth.json')
_DB = os.path.join(_ROOT, 'data', 'state.db')

# ---- 原站逐字（data/decrypted/verifier__*.json，【实测】）----
MSG_DENIED = {'status': 'error', 'message': '权限不足'}
MSG_NOT_FOUND = {'status': 'fail', 'message': '奖品不存在'}
MSG_REPEAT = {'status': 'fail', 'message': '请勿重复申请'}
RECORD_EMPTY = {'status': 'ok', 'message': ''}
# ---- 成功内层（原站未采集，与 data 端点 message 对称）【推断】----
MSG_OK = {'status': 'ok', 'message': '操作成功'}


def auth() -> dict:
    """授权表；文件缺失时视为未申请，损坏内容显式报错。"""
    try:
        with open(_AUTH_FILE, encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}


def auth_status() -> str:
    return str(auth().get('status') or '')


def authorized() -> bool:
    """仅 '1'（后台审核通过）视为核销员。"""
    return auth_status() == '1'


def _save_auth(obj):
    os.makedirs(os.path.dirname(_AUTH_FILE), exist_ok=True)
    tmp = _AUTH_FILE + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, _AUTH_FILE)


def _guest_profile(ident):
    """从 state.db 的 guest 表取昵称/头像；查不到留空（原站 user 也无此二键）。"""
    try:
        import sqlite3
        c = sqlite3.connect(_DB)
        c.row_factory = sqlite3.Row
        row = c.execute(
            'SELECT nickname,name,avatar FROM guest'
            ' WHERE mobile=? OR nickname=? OR name=? ORDER BY id LIMIT 1',
            (ident, ident, ident)).fetchone()
        c.close()
        if row:
            return {'nickname': row['nickname'] or row['name'] or '',
                    'headimgurl': row['avatar'] or ''}
    except Exception:
        pass
    return {'nickname': '', 'headimgurl': ''}


def _user(flask_request):
    """当前核销申请人：授权表已记录则用记录值，否则按访客身份现造。"""
    u = auth().get('user')
    if isinstance(u, dict) and u.get('userid'):
        return u
    ident = ((flask_request.cookies.get('sessionhd_identify')
              if flask_request.cookies else '') or
             flask_request.args.get('identify') or '').strip()
    if not ident:
        ident = 'verifier-' + uuid.uuid4().hex[:12]
    prof = _guest_profile(ident)
    return {'userid': ident, 'thirdUserid': ident, 'sex': 'u',
            'joinType': 'pn', 'active': False, 'h5': True,
            'officeAppId': ident,
            'nickname': prof['nickname'], 'headimgurl': prof['headimgurl']}


def register(app, ctx):
    """挂核销授权（ctx 需 reply / override_route / json_body）。"""
    from flask import request as _req
    _reply = ctx.reply
    _override = ctx.override_route
    _body = ctx.json_body
    import lottery_state as _ls

    def _ok(path, data, message=''):
        return _reply({'status': 'ok', 'message': message, 'data': data}, path)

    def verifier_data():
        return _reply({'status': 'ok', 'message': '操作成功',
                       'data': {'user': _user(_req), 'status': auth_status()}},
                      '/verifier/data')

    def verifier_become():
        if auth_status():
            return _ok('/verifier/become', dict(MSG_REPEAT))
        _save_auth({'status': '0', 'user': _user(_req)})
        return _ok('/verifier/become', dict(MSG_OK))

    def _trade_no():
        # 兼容 GET query 与 POST 密文/明文 body（_json_body 已处理二次编码）
        tn = str(_req.args.get('tradeNo') or '').strip()
        if not tn:
            tn = str(_body().get('tradeNo') or '').strip()
        return tn

    def verify_do():
        if not authorized():
            return _ok('/verifier/verify/do', dict(MSG_DENIED))
        tn = _trade_no()
        rec = _ls.verify_record(tn) if tn else None
        if not rec:
            return _ok('/verifier/verify/do', dict(MSG_NOT_FOUND))
        _ls.issue_grant(tn, 'verifier')
        return _ok('/verifier/verify/do', dict(MSG_OK))

    def verify_record():
        if not authorized():
            return _ok('/verifier/verify/record', dict(MSG_DENIED))
        tn = _trade_no()
        rec = _ls.verify_record(tn) if tn else None
        return _ok('/verifier/verify/record', rec or dict(RECORD_EMPTY))

    def verify_self():
        # 自助通道：原站未授权时也回「奖品不存在」（而非权限不足），不查授权
        tn = _trade_no()
        rec = _ls.verify_record(tn) if tn else None
        ident = (_req.cookies.get('sessionhd_identify') or '').strip()
        if not rec or not ident or rec.get('identify') != ident:
            return _ok('/verifier/verify/self', dict(MSG_NOT_FOUND))
        _ls.issue_grant(tn, 'self')
        return _ok('/verifier/verify/self', dict(MSG_OK))

    def record_list():
        if not authorized():
            return _ok('/verifier/record/list', dict(MSG_DENIED))
        return _ok('/verifier/record/list', _ls.grants_list())

    _override('/verifier/data', 'GET', verifier_data)
    _override('/verifier/become', 'POST', verifier_become)
    _override('/verifier/verify/do', 'POST', verify_do)
    _override('/verifier/verify/record', 'GET', verify_record)
    _override('/verifier/verify/record', 'POST', verify_record)
    _override('/verifier/verify/self', 'POST', verify_self)
    _override('/verifier/record/list', 'GET', record_list)
    _override('/verifier/record/list', 'POST', record_list)
    return SimpleNamespace(auth=auth, auth_status=auth_status,
                           authorized=authorized)
