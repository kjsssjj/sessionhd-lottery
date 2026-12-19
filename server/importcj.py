"""importcj.py — 导入抽奖（importcj）原生模块（手写，不进生成器）。

来源：go.zb-j.com 的 导入抽奖 玩法（蜀乐同款，state 文件口径见
/opt/shule-go/data/activities/a-default/state/）。
数据落 lott 自己的 state.db：
  importcj_data   —— 10 万人名单（姓名/手机号/单位/工号 + 组）
  importcj_award  —— 4 个奖项（整行 JSON 存 payload）
  importcj_luck   —— 中奖记录（luckerid 自增）
  importcj_meta   —— fieldconfig / poolkey 等
接口（与 go 原版大屏同构，/screen/importcj/*）：
  initdata / ajaxdatas / getmoreuser / poolkeys / ajaxprizeluckernum
  ajaxlucker / savelucker / initonround / dellucker / delalllucker / delroundalllucker
另挂 /static /oss /attachment 到 go 的 www（大屏页用的 jQuery/require/图片等）。
"""
import hashlib
import json
import os
import random
import sqlite3
import threading
import time

from flask import Blueprint, jsonify, request, send_from_directory

import state as _state

GO_STATE = '/opt/shule-go/data/activities/a-default/state'
GO_WWW = '/opt/shule-go/www'
DATA_DIR = os.path.dirname(_state.DB)
INIT_GO_SAMPLE = os.path.join(DATA_DIR, 'importcj_go_initdata.json')

_lock = threading.RLock()
SAMPLE_LIMIT = 20000
_rng = random.SystemRandom()


def _conn():
    c = sqlite3.connect(_state.DB, check_same_thread=False, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def _init_schema():
    with _lock, _conn() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS importcj_data(
            id INTEGER PRIMARY KEY, groupid INTEGER DEFAULT 0, groupname TEXT DEFAULT '',
            datafield1 TEXT DEFAULT '', datafield2 TEXT DEFAULT '',
            datafield3 TEXT DEFAULT '', datafield4 TEXT DEFAULT '');
        CREATE TABLE IF NOT EXISTS importcj_award(
            id INTEGER PRIMARY KEY, sort INTEGER DEFAULT 0, payload TEXT);
        CREATE TABLE IF NOT EXISTS importcj_luck(
            luckerid INTEGER PRIMARY KEY AUTOINCREMENT, prizeid INTEGER, dataid INTEGER,
            datafield1 TEXT DEFAULT '', datafield2 TEXT DEFAULT '',
            datafield3 TEXT DEFAULT '', datafield4 TEXT DEFAULT '', wintime TEXT);
        CREATE TABLE IF NOT EXISTS importcj_meta(k TEXT PRIMARY KEY, v TEXT);
        CREATE INDEX IF NOT EXISTS idx_importcj_luck_prize ON importcj_luck(prizeid);
        """)


def _meta_get(k, default=None):
    with _lock, _conn() as c:
        row = c.execute("SELECT v FROM importcj_meta WHERE k=?", (k,)).fetchone()
    if not row:
        return default
    try:
        return json.loads(row['v'])
    except Exception:
        return default


def _meta_set(k, v):
    with _lock, _conn() as c:
        c.execute("INSERT INTO importcj_meta(k,v) VALUES(?,?) "
                  "ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                  (k, json.dumps(v, ensure_ascii=False)))
        c.commit()


def load_from_go(force=False):
    """从 go 的 state 文件一次性导入（幂等）。"""
    _init_schema()
    with _lock, _conn() as c:
        n = c.execute("SELECT COUNT(*) AS n FROM importcj_data").fetchone()['n']
    if n > 0 and not force:
        return {'skipped': True, 'data': n}

    if os.path.exists(os.path.join(GO_STATE, 'importcj_datas.json')):
        rows = json.load(open(os.path.join(GO_STATE, 'importcj_datas.json')))['rows']
        awards = json.load(open(os.path.join(GO_STATE, 'awards_importcj.json')))['rows']
        lucks = json.load(open(os.path.join(GO_STATE, 'lucks_importcj.json')))
    else:
        # 新机器没有同机的 go 站点：退化为包里自带的 initdata 样本（2 万人 + 4 奖，只读示例）
        _msg = json.load(open(INIT_GO_SAMPLE))['msg']
        rows = [{'id': x.get('dataid'), 'datafield1': x.get('datafield1') or '',
                 'datafield2': x.get('datafield2') or '', 'datafield3': x.get('datafield3') or '',
                 'datafield4': x.get('datafield4') or ''} for x in (_msg.get('datas') or [])]
        awards = _msg.get('prizelist') or []
        lucks = {}

    with _lock, _conn() as c:
        if force:
            c.execute("DELETE FROM importcj_data")
            c.execute("DELETE FROM importcj_award")
            c.execute("DELETE FROM importcj_luck")
        c.executemany(
            "INSERT OR REPLACE INTO importcj_data(id,groupid,groupname,datafield1,datafield2,datafield3,datafield4)"
            " VALUES(?,?,?,?,?,?,?)",
            [(int(r.get('id') or 0), int(r.get('groupid') or 0), r.get('groupname') or '',
              r.get('datafield1') or '', r.get('datafield2') or '',
              r.get('datafield3') or '', r.get('datafield4') or '') for r in rows])
        for i, a in enumerate(awards):
            c.execute("INSERT OR REPLACE INTO importcj_award(id,sort,payload) VALUES(?,?,?)",
                      (int(a['id']), i, json.dumps(a, ensure_ascii=False)))
        luck_rows = []
        for pid, arr in (lucks or {}).items():
            for w in arr or []:
                luck_rows.append((int(pid), int(w.get('dataid') or 0),
                                  w.get('datafield1') or '', w.get('datafield2') or '',
                                  w.get('datafield3') or '', w.get('datafield4') or '',
                                  w.get('wintime') or ''))
        c.executemany(
            "INSERT INTO importcj_luck(prizeid,dataid,datafield1,datafield2,datafield3,datafield4,wintime)"
            " VALUES(?,?,?,?,?,?,?)", luck_rows)
        c.commit()

    # fieldconfig：取 go initdata 原样（4 列：姓名/手机号/单位/工号）
    fc = None
    try:
        fc = json.load(open(INIT_GO_SAMPLE))['msg'].get('fieldconfig')
    except Exception:
        fc = [{"fieldcolor": "#ffff00", "fieldname": "姓名", "fieldsecret": "1", "lefthand": "1", "righthand": "1"}]
    _meta_set('fieldconfig', fc)
    _bump_poolkey()
    return {'data': len(rows), 'awards': len(awards), 'lucks': len(luck_rows)}


def _bump_poolkey():
    key = hashlib.md5(f"{time.time()}-{_rng.random()}".encode()).hexdigest()[:16]
    _meta_set('datas_poolkey', key)
    return key


def _datas_poolkey():
    return _meta_get('datas_poolkey') or _bump_poolkey()


def _prize_key(pid):
    return hashlib.md5(f"prize-{pid}-{_datas_poolkey()}".encode()).hexdigest()[:16]


def _rows_as_data(r):
    return {'datafield1': r['datafield1'], 'datafield2': r['datafield2'],
            'datafield3': r['datafield3'], 'datafield4': r['datafield4'],
            'dataid': r['id']}


def _fmt(x):
    return x.form.get('prizeid') or x.args.get('prizeid') or ''


def register(app):
    bp = Blueprint('importcj', __name__, url_prefix='/screen/importcj')
    try:
        load_from_go()
    except Exception as e:  # pragma: no cover
        print(f'  ! importcj 数据导入失败: {e}')

    @bp.get('/')
    @bp.get('/index.html')
    def page():
        return send_from_directory(os.path.join(os.path.dirname(DATA_DIR), 'output', 'screen', 'importcj'), 'index.html')

    @bp.route('/initdata', methods=['GET', 'POST'])
    def initdata():
        with _lock, _conn() as c:
            total = c.execute("SELECT COUNT(*) AS n FROM importcj_data").fetchone()['n']
            step = max(1, total // SAMPLE_LIMIT) if total > SAMPLE_LIMIT else 1
            cur = c.execute("SELECT * FROM importcj_data WHERE (id % ?)=0 ORDER BY id LIMIT ?",
                            (step, SAMPLE_LIMIT))
            datas = [_rows_as_data(r) for r in cur.fetchall()]
            awards = [json.loads(r['payload']) for r in
                      c.execute("SELECT payload FROM importcj_award ORDER BY sort, id").fetchall()]
            won = {r['prizeid']: r['n'] for r in
                   c.execute("SELECT prizeid, COUNT(*) AS n FROM importcj_luck GROUP BY prizeid").fetchall()}
        prizelist = []
        for a in awards:
            a = dict(a)
            a['outnum'] = won.get(int(a['id']), 0)
            a['poolkey'] = _prize_key(a['id'])
            for k in ('bindmodule', 'create_time', 'dbs', 'huodong_id', 'ndcount', 'nduser',
                      'prizelibid', 'prizetype', 'prizetypetxt', 'questionid', 'rosterlib', 'groupnames', 'grouptypename'):
                a.pop(k, None)
            prizelist.append(a)
        return jsonify({'code': 0, 'msg': {
            'datas': datas, 'datas_poolkey': _datas_poolkey(), 'datas_total': total,
            'fieldconfig': _meta_get('fieldconfig') or [], 'prizelist': prizelist}})

    @bp.route('/ajaxdatas', methods=['GET', 'POST'])
    def ajaxdatas():
        with _lock, _conn() as c:
            total = c.execute("SELECT COUNT(*) AS n FROM importcj_data").fetchone()['n']
            step = max(1, total // SAMPLE_LIMIT) if total > SAMPLE_LIMIT else 1
            cur = c.execute("SELECT * FROM importcj_data WHERE (id % ?)=0 ORDER BY id LIMIT ?",
                            (step, SAMPLE_LIMIT))
            rows = []
            for r in cur.fetchall():
                d = _rows_as_data(r)
                d['id'] = r['id']
                rows.append(d)
        return jsonify({'code': 0, 'msg': rows})

    @bp.route('/getmoreuser', methods=['GET', 'POST'])
    def getmoreuser():
        maxid = int((request.form.get('maxid') or request.args.get('maxid') or 0))
        with _lock, _conn() as c:
            cur = c.execute("SELECT * FROM importcj_data WHERE id > ? ORDER BY id DESC LIMIT 500", (maxid,))
            rows = []
            for r in cur.fetchall():
                d = _rows_as_data(r)
                d['id'] = r['id']
                rows.append(d)
        return jsonify({'code': 0, 'msg': rows})

    @bp.route('/poolkeys', methods=['GET', 'POST'])
    def poolkeys():
        with _lock, _conn() as c:
            ids = [r['id'] for r in c.execute("SELECT id FROM importcj_award").fetchall()]
        return jsonify({'code': 0, 'msg': {
            'at': int(time.time()), 'datas': _datas_poolkey(), 'hasdatas': True,
            'prizes': {str(i): _prize_key(i) for i in ids}}})

    @bp.route('/ajaxprizeluckernum', methods=['GET', 'POST'])
    def ajaxprizeluckernum():
        pid = _fmt(request)
        with _lock, _conn() as c:
            row = c.execute("SELECT payload FROM importcj_award WHERE id=?", (pid,)).fetchone()
            pnum = json.loads(row['payload']).get('prizenum', 0) if row else 0
            ln = c.execute("SELECT COUNT(*) AS n FROM importcj_luck WHERE prizeid=?", (pid,)).fetchone()['n']
            total = c.execute("SELECT COUNT(*) AS n FROM importcj_data").fetchone()['n']
        return jsonify({'code': 0, 'msg': {'prizenum': pnum, 'luckernum': ln, 'eligible': total}})

    @bp.route('/ajaxlucker', methods=['GET', 'POST'])
    def ajaxlucker():
        pid = _fmt(request)
        with _lock, _conn() as c:
            rows = [dict(r) for r in c.execute(
                "SELECT dataid, datafield1, datafield2, datafield3, datafield4, luckerid, wintime"
                " FROM importcj_luck WHERE prizeid=? ORDER BY luckerid", (pid,)).fetchall()]
        return jsonify({'code': 0, 'msg': rows})

    @bp.route('/savelucker', methods=['GET', 'POST'])
    def savelucker():
        pid = _fmt(request)
        try:
            onceout = int(float(request.form.get('onceout') or request.args.get('onceout') or 1))
        except Exception:
            onceout = 1
        onceout = max(1, onceout)
        with _lock, _conn() as c:
            arow = c.execute("SELECT payload FROM importcj_award WHERE id=?", (pid,)).fetchone()
            if not arow:
                return jsonify({'code': -1, 'msg': '奖品不存在'})
            award = json.loads(arow['payload'])
            pnum = int(award.get('prizenum') or 0)
            won_rows = c.execute("SELECT dataid FROM importcj_luck WHERE prizeid=?", (pid,)).fetchall()
            won_ids = {r['dataid'] for r in won_rows}
            remaining = pnum - len(won_rows)
            if remaining <= 0:
                return jsonify({'code': -1, 'msg': '该奖品已抽取完'})
            n = min(onceout, remaining)
            rows = c.execute("SELECT * FROM importcj_data").fetchall()
            pool = [r for r in rows if r['id'] not in won_ids] if int(award.get('canrepeat') or 2) == 2 else rows
            if not pool:
                return jsonify({'code': -1, 'msg': '没有可抽取的数据'})
            picks = _rng.sample(pool, min(n, len(pool)))
            now = time.strftime('%Y-%m-%d %H:%M:%S')
            out = []
            for r in picks:
                cur = c.execute(
                    "INSERT INTO importcj_luck(prizeid,dataid,datafield1,datafield2,datafield3,datafield4,wintime)"
                    " VALUES(?,?,?,?,?,?,?)",
                    (int(pid), r['id'], r['datafield1'], r['datafield2'], r['datafield3'], r['datafield4'], now))
                out.append({'dataid': r['id'], 'datafield1': r['datafield1'], 'datafield2': r['datafield2'],
                            'datafield3': r['datafield3'], 'datafield4': r['datafield4'],
                            'luckerid': cur.lastrowid, 'wintime': now})
            c.commit()
        return jsonify({'code': 0, 'msg': {'list': out}})

    @bp.route('/prizeimg', methods=['GET'])
    def prizeimg():
        src = (request.args.get('src') or '').lstrip('/')
        if not src:
            return ('', 404)
        return send_from_directory(GO_WWW, src)

    @bp.route('/initoneround', methods=['GET', 'POST'])
    def initoneround():
        return jsonify({'code': 0, 'msg': {}})

    @bp.route('/dellucker', methods=['GET', 'POST'])
    def dellucker():
        lid = request.form.get('luckerid') or request.args.get('luckerid') or ''
        with _lock, _conn() as c:
            if str(lid).isdigit():
                c.execute("DELETE FROM importcj_luck WHERE luckerid=?", (int(lid),))
            c.commit()
        return jsonify({'code': 0, 'msg': {}})

    @bp.route('/delalllucker', methods=['GET', 'POST'])
    def delalllucker():
        pid = _fmt(request)
        with _lock, _conn() as c:
            c.execute("DELETE FROM importcj_luck WHERE prizeid=?", (pid,))
            c.commit()
        return jsonify({'code': 0, 'msg': {}})

    @bp.route('/delroundalllucker', methods=['GET', 'POST'])
    def delroundalllucker():
        with _lock, _conn() as c:
            c.execute("DELETE FROM importcj_luck")
            c.commit()
        return jsonify({'code': 0, 'msg': {}})

    app.register_blueprint(bp)

    # go 的静态资源（jQuery / require / 动画图 / 奖品图）：/static /oss /attachment
    for pfx in ('static', 'oss', 'attachment'):
        pb = Blueprint('go_' + pfx, __name__, url_prefix='/' + pfx)

        def _mk(pfx=pfx):
            def serve(sub, _pfx=pfx):
                return send_from_directory(os.path.join(GO_WWW, _pfx), sub)
            return serve
        pb.add_url_rule('/<path:sub>', 'asset', _mk())
        app.register_blueprint(pb)
