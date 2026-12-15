"""util.py — 工具函数"""

import os

def ensure_dir(path: str):
    """确保目录存在"""
    os.makedirs(path, exist_ok=True)


def ROOT():
    """项目根目录"""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


ROOT = ROOT()


def now():
    """当前时间戳"""
    import datetime
    return datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def load_json(path: str):
    """加载 JSON 文件"""
    import json
    with open(path, 'r', encoding='utf-8') as f:
        return json.load(f)


def save_json(data, path: str):
    """保存 JSON 文件"""
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
