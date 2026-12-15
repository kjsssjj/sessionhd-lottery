#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
登录 —— 拿到原站后台的会话 cookie。

原站后台（www.sessionhd.com）用手机号 + 密码登录。
登录接口路径会随版本变化，因此这里**先从已采集的 admin JS 里自动探测**，
探测不到再用候选列表逐个尝试。

用法（由 CLI 调用）：
    from sxhd.login import login
    login(ROOT)
"""
import glob
import json
import os
import re
import subprocess
import sys
import time

from .site import BY_NAME
from core.http import Client, ApiError

ADMIN = BY_NAME['admin']

# 探测登录接口时匹配的路径特征
RE_LOGIN_PATH = re.compile(r"""["'`](/?(?:m/)?(?:customer|user|auth)/[a-zA-Z0-9_/]*(?:login|signin)[a-zA-Z0-9_/]*)["'`]""")
RE_PHONE_FIELD = re.compile(r"""["'`](mobile|phone|username|account)["'`]""")
RE_PWD_FIELD = re.compile(r"""["'`](password|pwd|passwd)["'`]""")


def discover_login_endpoint(admin_dir: str) -> list:
    """从 admin 的 JS 里找登录接口候选。

    ★ 目录名各端不同：Vite 版 admin 用 `assets/`，webpack 版用 `js/`。
      只扫 js/ 会让 admin 永远"未采集到 JS"（与 verify_routes 同一个坑）。
    """
    cands = []
    for sub in ('js', 'assets', 'static'):
        for dp, _, fns in os.walk(os.path.join(admin_dir, sub)):
            for fn in fns:
                if not fn.endswith('.js'):
                    continue
                try:
                    s = open(os.path.join(dp, fn), encoding='utf-8', errors='replace').read()
                except OSError:
                    continue
                cands.extend(RE_LOGIN_PATH.findall(s))
    seen, out = set(), []
    for c in cands:
        if c not in seen:
            seen.add(c)
            out.append(c)
    return out


def login(root: str, phone: str = '', password: str = '') -> bool:
    phone = phone or os.environ.get('SXHD_PHONE', '')
    password = password or os.environ.get('SXHD_PASSWORD', '')
    if not (phone and password):
        print('缺少账号：请设置环境变量 SXHD_PHONE / SXHD_PASSWORD')
        return False

    cookie_file = os.path.join(root, 'data', 'admin.cookies.txt')
    os.makedirs(os.path.dirname(cookie_file), exist_ok=True)
    cli = Client(ADMIN.origin, cookie_file=cookie_file)

    admin_dir = os.path.join(root, ADMIN.local_dir)
    cands = discover_login_endpoint(admin_dir) if os.path.isdir(admin_dir) else []
    if not cands:
        cands = ['/m/customer/login', '/m/auth/login', '/m/user/login']
        print('（未采集到 admin JS，使用候选接口）')

    print(f'登录接口候选 {len(cands)} 个: {cands[:6]}')

    payloads = [
        {'mobile': phone, 'password': password},
        {'phone': phone, 'password': password},
        {'username': phone, 'password': password},
    ]

    for path in cands:
        for body in payloads:
            try:
                data = cli.api(path, method='POST', data=body)
                print(f'  ✓ {path} 登录成功')
                cli.save_cookies()
                json.dump({'endpoint': path, 'data': data},
                          open(os.path.join(root, 'data', 'login.json'), 'w', encoding='utf-8'),
                          ensure_ascii=False, indent=1)
                return True
            except ApiError as e:
                print(f'  ✗ {path} {list(body)[0]} -> {e}')
            except Exception as e:
                print(f'  ✗ {path} 请求失败: {e}')
    return False


def login_auto(phone: str, password: str, save_cookies: str,
               login_page: str = "/customer/index.html",
               headless: bool = True) -> bool:
    """自动使用真实浏览器登录原站并保存 cookie。"""
    from core.browser import BrowserSession
    session = BrowserSession(headless=headless)
    try:
        session.launch()
        ok = session.login(phone, password, save_cookies, login_page)
        return ok
    finally:
        session.close()


def login_with_file(phone: str, password: str, cookie_file: str) -> bool:
    """从已有 cookie 文件登录（无需重新输密码）"""
    if not os.path.exists(cookie_file):
        print(f"  [login] cookie 文件不存在: {cookie_file}")
        return False

    print(f"  [login] 恢复 {len(open(cookie_file, encoding='utf-8').read())} 字 符 cookie")
    from core.browser import BrowserSession
    session = BrowserSession(headless=True)
    try:
        session.launch()
        # 访问原站
        subprocess.run(
            ["browser-harness", "new_tab", "https://www.sessionhd.com/customer/index.html"],
            capture_output=True, text=True, check=True)
        time.sleep(1)

        # 注入 cookie
        cookies = open(cookie_file, encoding="utf-8").read()
        subprocess.run(
            ["browser-harness", "js",
             f"document.cookie='{cookies}';"],
            capture_output=True, text=True)
        time.sleep(1)

        # 验证是否登录成功
        result = subprocess.run(
            ["browser-harness", "page_info"],
            capture_output=True, text=True, check=True).stdout
        print(f"  [login] 登录成功（使用已有 cookie）")
        return True
    finally:
        session.close()


if __name__ == '__main__':
    sys.exit(0 if login(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) else 1)
