#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
页面采集驱动器：用浏览器自动化采集页面内容。
"""

import os
import json
import time
import subprocess
from typing import Optional, Dict


def capture_page(url: str, output_dir: str, name: str,
                 screenshot: bool = True,
                 capture_dom: bool = True,
                 capture_resources: bool = True,
                 capture_requests: bool = True) -> Dict:
    """
    采集页面内容。

    :param url: 要访问的页面 URL
    :param output_dir: 输出目录
    :param name: 输出文件名前缀
    :param screenshot: 是否截图
    :param capture_dom: 是否采集 DOM
    :param capture_resources: 是否采集资源
    :param capture_requests: 是否采集网络请求日志
    :return: 采集结果摘要
    """
    from sxhd.browser import BrowserSession

    session = BrowserSession(headless=True)
    try:
        session.launch()
        return session.capture_page(url, output_dir, name)
    finally:
        session.close()


def capture_login_page(phone: str, password: str,
                       output_dir: str, name: str = "login") -> Dict:
    """
    登录页面采集：
    - 截图登录页
    - 输出登录表单结构
    """
    from . import context as _ctx
    from .browser import BrowserSession

    session = BrowserSession(headless=True)
    try:
        session.launch()

        _admin = _ctx.config().BY_NAME['admin']
        # 访问登录页
        subprocess.run(
            ["browser-harness", "new_tab", f"{_admin.origin}{_admin.entry}"],
            capture_output=True, text=True, check=True)
        time.sleep(1)

        # 截图登录页
        login_screenshot = os.path.join(output_dir, f"{name}_login.png")
        subprocess.run(
            ["browser-harness", "capture_screenshot", login_screenshot],
            capture_output=True, text=True, check=True)

        # 输出登录页 DOM
        dom_path = os.path.join(output_dir, f"{name}_login.dom.json")
        js_code = """
        const tree = document.documentElement.outerHTML;
        fs = require('fs');
        fs.writeFileSync('/dev/stdout', tree);
        """
        subprocess.run(
            ["browser-harness", "js", js_code],
            capture_output=True, text=True)

        # 填入手机号
        subprocess.run(
            ["browser-harness", "js",
             "document.querySelector(\"input[name='mobile'])\".value='<PHONE>';"],
            capture_output=True, text=True)
        time.sleep(0.5)

        # 点击登录
        subprocess.run(
            ["browser-harness", "js",
             "document.querySelector(\"button[type='submit'])\".click();"],
            capture_output=True, text=True)
        time.sleep(0.5)

        # 填入密码
        subprocess.run(
            ["browser-harness", "js",
             "document.querySelector(\"input[type='password'])\".value='<PASSWORD>';"],
            capture_output=True, text=True)
        time.sleep(0.5)

        # 提交
        subprocess.run(
            ["browser-harness", "js",
             "document.querySelector(\"button[type='submit'])\".click();"],
            capture_output=True, text=True)
        time.sleep(2)

        # 截图登录成功后的页面
        login_success_screenshot = os.path.join(output_dir, f"{name}_success.png")
        subprocess.run(
            ["browser-harness", "capture_screenshot", login_success_screenshot],
            capture_output=True, text=True)

        return {
            "screenshot": login_screenshot,
            "dom": dom_path,
            "success_screenshot": login_success_screenshot,
        }
    finally:
        session.close()
