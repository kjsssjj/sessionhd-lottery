#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
页面验证：复刻后的页面通过浏览器验证，与原站对比。
"""

import os
import json
import time
import subprocess
from typing import Dict, List


def verify_page(url: str, expected: Dict, output_dir: str,
                name: str = "verify") -> Dict:
    """
    用浏览器验证复刻后的页面。

    :param url: 页面 URL
    :param expected: 预期值（标题、元素数量、URL 等）
    :param output_dir: 输出目录
    :param name: 输出文件名前缀
    :return: 验证结果
    """
    import subprocess

    os.makedirs(output_dir, exist_ok=True)

    # 访问页面
    subprocess.run(
        ["browser-harness", "new_tab", url],
        capture_output=True, text=True, check=True)
    time.sleep(1.5)

    # 截图
    screenshot = os.path.join(output_dir, f"{name}.png")
    subprocess.run(
        ["browser-harness", "capture_screenshot", screenshot],
        capture_output=True, text=True, check=True)

    # 标题
    title = subprocess.run(
        ["browser-harness", "js", "print(document.title)"],
        capture_output=True, text=True, check=True).stdout.strip()

    # URL
    page_url = subprocess.run(
        ["browser-harness", "js", "print(window.location.href)"],
        capture_output=True, text=True, check=True).stdout.strip()

    # 检查标题
    checks = {"title": "OK"}
    passed = True
    errors = []

    if expected.get("title") and expected["title"] != title:
        passed = False
        checks["title"] = "FAIL"
        errors.append(f"标题不匹配：期望 '{expected['title']}'，实际 '{title}'")

    result = {
        "url": page_url,
        "title": title,
        "screenshot": screenshot,
        "checks": checks,
        "passed": passed,
        "errors": errors,
    }

    # 保存结果
    result_path = os.path.join(output_dir, f"{name}.json")
    with open(result_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    return result


def verify_login_flow(phone: str, password: str,
                      expected_title: str,
                      output_dir: str) -> Dict:
    """
    验证登录流程：
    1. 访问登录页
    2. 填入手机号和密码
    3. 登录成功后检查标题和内容
    """
    os.makedirs(output_dir, exist_ok=True)
    result = {
        "logged_in": False,
        "cookie_count": 0,
        "title": "",
        "url": "",
        "expected_title": expected_title,
        "passed": False,
        "errors": [],
    }

    from . import context as _ctx
    _admin = _ctx.config().BY_NAME['admin']
    subprocess.run(
        ["browser-harness", "new_tab", f"{_admin.origin}{_admin.entry}"],
        capture_output=True, text=True, check=True)
    time.sleep(1)

    # 填入手机号
    subprocess.run(
        ["browser-harness", "js",
         "document.querySelector(\"input[name='mobile'])\".value='{phone}';".format(phone=phone)],
        capture_output=True, text=True)
    time.sleep(0.5)

    # 点击登录
    subprocess.run(
        ["browser-harness", "js",
         "document.querySelector(\"button[type='submit'])\".click();"],
        capture_output=True, text=True)
    time.sleep(1)

    # 填入密码
    subprocess.run(
        ["browser-harness", "js",
         "document.querySelector(\"input[type='password'])\".value='{password}';".format(password=password)],
        capture_output=True, text=True)
    time.sleep(0.5)

    # 提交
    subprocess.run(
        ["browser-harness", "js",
         "document.querySelector(\"button[type='submit'])\".click();"],
        capture_output=True, text=True)
    time.sleep(2)

    # 检查结果
    page_info = subprocess.run(
        ["browser-harness", "page_info"],
        capture_output=True, text=True, check=True).stdout
    cookies = subprocess.run(
        ["browser-harness", "js", "print(document.cookie)"],
        capture_output=True, text=True, check=True).stdout

    result["logged_in"] = len(cookies.strip()) > 0
    result["cookie_count"] = len(cookies.strip())
    result["title"] = subprocess.run(
        ["browser-harness", "js", "print(document.title)"],
        capture_output=True, text=True, check=True).stdout.strip()
    result["url"] = subprocess.run(
        ["browser-harness", "js", "print(window.location.href)"],
        capture_output=True, text=True, check=True).stdout.strip()

    result["passed"] = result["logged_in"] and result["title"] == expected_title
    if not result["logged_in"]:
        result["errors"].append("未登录（无 cookie）")
    if result["title"] != expected_title:
        result["errors"].append(f"标题不匹配：期望 '{expected_title}'，实际 '{result['title']}'")

    result_path = os.path.join(output_dir, "login_verify.json")
    with open(result_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    return result
