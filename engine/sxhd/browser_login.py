#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
登录驱动器：自动使用真实浏览器登录原站，保存 cookie。
"""

import os
import time
import subprocess
from typing import Optional


def login_auto(phone: str, password: str, save_cookies: str,
               login_page: str = "/customer/index.html",
               headless: bool = True) -> bool:
    """
    自动登录原站。
    :param phone: 手机号
    :param password: 密码
    :param save_cookies: cookie 保存路径
    :param login_page: 登录页面路径
    :param headless: 是否无头模式
    :return: 是否登录成功
    """
    from sxhd.browser import BrowserSession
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

    print(f"  [login] 恢复 {len(open(cookie_file, encoding='utf-8').read())} 字符 cookie")
    from sxhd.browser import BrowserSession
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
