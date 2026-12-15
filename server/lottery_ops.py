"""Administrative lottery exports and action-history reads."""
from __future__ import annotations

import csv
import hmac
import io
import os

from flask import Response, abort, jsonify, request

import lottery_state as _lottery


def _require_admin():
    from admin_guard import ENV_TOKEN, _supplied_token, admin_open
    if admin_open():
        return None
    expected = (os.environ.get(ENV_TOKEN) or '').strip()
    supplied = _supplied_token(request)
    if not expected or not supplied or not hmac.compare_digest(supplied, expected):
        return jsonify({'error': 'admin token required'}), 401
    return None


def register(app):
    @app.get('/m/activity/guest/winning/records/export')
    def lottery_records_export():
        denied = _require_admin()
        if denied:
            return denied
        args = request.args
        filters = {
            'hudongCode': args.get('hudongCode', ''),
            'hudongId': args.get('hudongId', ''),
            'identify': args.get('identify', ''),
            'status': args.get('status', ''),
            'prizeType': args.get('prizeType', ''),
            'includeVoided': args.get('includeVoided', ''),
        }
        try:
            page = _lottery.records_page(filters, 1, 100000)
        except (TypeError, ValueError):
            return jsonify({'error': 'invalid record filter'}), 400
        output = io.StringIO(newline='')
        writer = csv.writer(output)
        writer.writerow((
            'tradeNo', 'category', 'roundId', 'identify', 'nickname',
            'prizeName', 'prizeType', 'status', 'isVoided', 'voidReason',
            'createTime', 'verifyTime',
        ))
        for record in page['dataList']:
            writer.writerow((
                record['tradeNo'], record['category'], record['roundId'],
                record['identify'], record['nickname'], record['prizeName'],
                record['prizeType'], record['status'], int(record['isVoided']),
                record['voidReason'], record['createTime'], record['verifyTime'],
            ))
        response = Response('\ufeff' + output.getvalue(),
                            mimetype='text/csv; charset=utf-8')
        response.headers['Content-Disposition'] = (
            'attachment; filename="winning_records.csv"')
        response.headers['Cache-Control'] = 'no-store'
        return response

    @app.get('/m/activity/guest/winning/actions')
    def lottery_action_history():
        denied = _require_admin()
        if denied:
            return denied
        category = (request.args.get('category') or '').strip()
        if category not in _lottery.CATEGORIES + _lottery.LOTTERY_CATEGORIES:
            abort(400, description='unknown lottery category')
        try:
            round_id = request.args.get('roundId')
            actions = _lottery.actions_for_round(
                category, int(round_id) if round_id else None)
        except (TypeError, ValueError):
            return jsonify({'error': 'invalid roundId'}), 400
        return jsonify({'category': category, 'actions': actions})
