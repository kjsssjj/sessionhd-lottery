"""
knowledge.py — 知识图谱
记录：页面 → 功能 → 接口 → 素材 的依赖关系

数据模型:
  nodes:
    - type: page | feature | api | asset | route
      id: unique
      label: 显示名
      metadata: { ... }
  edges:
    - from, to, type: links | contains | calls | renders | uses
"""

import json
import os
from datetime import datetime
from typing import Any

from sxhd.util import ensure_dir, ROOT

KG_ROOT = os.path.join(ROOT, 'output', 'knowledge')


def _now():
    return datetime.now().strftime('%Y%m%d_%H%M%S')


def add_node(graph: dict, node_type: str, node_id: str, label: str, **metadata):
    """添加节点"""
    for n in graph['nodes']:
        if n['id'] == node_id:
            return n
    node = {
        'type': node_type,
        'id': node_id,
        'label': label,
        'metadata': metadata,
    }
    graph['nodes'].append(node)
    return node


def add_edge(graph: dict, from_id: str, to_id: str, edge_type: str, **metadata):
    """添加边"""
    edge = {
        'from': from_id,
        'to': to_id,
        'type': edge_type,
        'metadata': metadata,
    }
    graph['edges'].append(edge)
    return edge


def link_page_feature(graph: dict, page_id: str, feature_id: str, **meta):
    """页面 → 功能"""
    add_edge(graph, page_id, feature_id, 'renders', **meta)


def link_feature_api(graph: dict, feature_id: str, api_id: str, **meta):
    """功能 → 接口"""
    add_edge(graph, feature_id, api_id, 'calls', **meta)


def link_page_api(graph: dict, page_id: str, api_id: str, **meta):
    """页面 → 接口（直接关系，绕过功能）"""
    add_edge(graph, page_id, api_id, 'uses', **meta)


def load_graph(app: str = None):
    """加载知识图谱"""
    if app:
        path = os.path.join(KG_ROOT, app + '.json')
    else:
        path = os.path.join(KG_ROOT, 'all.json')
    if os.path.exists(path):
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    return {'nodes': [], 'edges': []}


def save_graph(graph: dict, app: str = None):
    """保存知识图谱"""
    ensure_dir(KG_ROOT)
    path = os.path.join(KG_ROOT, (app or 'all') + '.json')
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(graph, f, ensure_ascii=False, indent=2)
    return path


def ingest_analysis(app: str, analysis: dict):
    """从分析结果 ingests 知识图谱"""
    graph: dict[str, Any] = load_graph(app)
    # 路由 → 页面节点
    for route in analysis.get('routes', []):
        page_id = f"page:{route}"
        add_node(graph, 'page', page_id, route)
    # API → API 节点
    for api in analysis.get('apis', []):
        api_id = f"api:{api}"
        add_node(graph, 'api', api_id, api)
    # WS router → 节点
    for ws in analysis.get('ws_routers', []):
        ws_id = f"ws:{ws}"
        add_node(graph, 'api', ws_id, ws, type='ws-router')
    # 页面 → API（间接）
    for page in analysis.get('pages', []):
        if page:
            page_id = f"page:{page}"
            # 简单规则：每个页面都可能调用多个 API，取前 3 个
            apis = analysis.get('apis', [])[:3]
            for api in apis:
                api_id = f"api:{api}"
                link_page_api(graph, page_id, api_id)
    # 路由 → 功能（简单规则：包含 'account' 的页面 → 账户功能）
    for route in analysis.get('routes', []):
        if 'account' in route:
            page_id = f"page:{route}"
            feat_id = f"feat:account"
            if feat_id not in [n['id'] for n in graph['nodes'] if n['type'] == 'feature']:
                add_node(graph, 'feature', 'feat:account', '账户管理')
            link_page_feature(graph, page_id, 'feat:account')
    # ★ 原实现**只建图不存图** —— return 了却从不 save_graph，
    #   所以 load_graph 永远返回空、UI 的知识页永远是空的。
    graph['ingested_at'] = _now()
    save_graph(graph, app)
    return graph


if __name__ == '__main__':
    import json
    g = {'nodes': [], 'edges': []}
    add_node(g, 'page', 'page:/login', '登录页')
    add_node(g, 'feature', 'feat:login', '登录表单')
    add_node(g, 'api', 'api:/api/login', '登录接口', method='POST')
    add_edge(g, 'page:/login', 'feat:login', 'renders')
    add_edge(g, 'feat:login', 'api:/api/login', 'calls')
    save_graph(g, 'test')
    print('✅ 知识图谱 OK')
    print(json.dumps(g, ensure_ascii=False, indent=2))
