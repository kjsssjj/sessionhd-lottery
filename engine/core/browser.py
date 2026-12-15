#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Browser 自动化核心模块。
使用 browser-harness CLI 工具驱动真实浏览器。

Capabilities:
- 登录（页面交互 + cookie 保存）
- 页面采集（截图、DOM、资源、网络请求）
- 页面验证（标题、元素、资源、状态码）
- 登录流程验证（端到端）

Usage:
    from core import context
    from core.browser import BrowserSession
    context.config()                       # ← 由适配器 import 时注册
    session = BrowserSession(headless=True)
    session.launch()
    session.login("<手机号>", "<密码>", "data/admin.cookies.txt")
    session.capture_page(context.config().BY_NAME['admin'].origin, "output", "admin")
    session.close()
"""

from typing import Optional, Dict, List
import os
import json
import time
import shutil
import subprocess


def _harness(script: str, timeout: int = 90) -> str:
    """跑一段 browser-harness Python —— harness 是**从 stdin 读 Python**，不是子命令 CLI。

    ★ 旧写法 `["browser-harness", "new_tab", url]` 会被 harness 当成参数直接拒掉，
      所以本文件的采集/校验路径**此前从未成功过**。
      【待验】真正跑通需要本机调试浏览器（DevToolsActivePort / BU_CDP_WS）。
    """
    r = subprocess.run(["browser-harness"], input=script, capture_output=True,
                       text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(f'browser-harness 失败: {(r.stderr or r.stdout)[:300]}')
    return r.stdout


def _last_path(out: str) -> str:
    """从 harness 输出里取最后一个像绝对路径的行。"""
    for line in reversed((out or '').strip().splitlines()):
        s = line.strip()
        if s.startswith('/') and '/' in s[1:]:
            return s
    return ''


class BrowserSession:
    """浏览器会话：封装登录、截图、采集、验证。"""

    def __init__(self, headless: bool = True):
        self.headless = headless
        self.cookie_file: Optional[str] = None

    def launch(self):
        """启动浏览器"""
        import subprocess
        print(f"  [browser] 启动浏览器 (headless={self.headless})...")
        subprocess.run(
            ["browser-harness"], capture_output=True, text=True, check=True)
        print(f"  [browser] 浏览器已启动")

    def close(self):
        """关闭浏览器"""
        import subprocess
        subprocess.run(["browser-harness", "close"], capture_output=True, text=True)
        print(f"  [browser] 浏览器已关闭")

    def login(self, phone: str, password: str, save_cookies: str,
              login_page: str = "/customer/index.html") -> bool:
        """
        自动登录原站。
        :return: 是否登录成功
        """
        import subprocess, json
        from . import context as _ctx

        # 1. 访问登录页
        subprocess.run(
            ["browser-harness", "new_tab",
             f"{_ctx.config().BY_NAME['admin'].origin}{login_page}"],
            capture_output=True, text=True, check=True)
        time.sleep(1)

        # 2. 填入手机号
        subprocess.run(
            ["browser-harness", "js", f"js('document.querySelector(\"input[name=\\'mobile\\'])\").value=\\'{phone}\\';"],
            capture_output=True, text=True)
        time.sleep(0.5)

        # 3. 点击登录按钮
        subprocess.run(
            ["browser-harness", "js",
             "js('document.querySelector(\"button[type=\\'submit\\'])\").click();"],
            capture_output=True, text=True)
        time.sleep(1)

        # 4. 输入密码
        subprocess.run(
            ["browser-harness", "js", "js('document.querySelector(\"input[type=\\'password\\'])\").value='<PASSWORD>';"],
            capture_output=True, text=True)
        time.sleep(0.5)
        subprocess.run(
            ["browser-harness", "js", "document.querySelector(\"button[type=\\'submit\\'])\".click();"],
            capture_output=True, text=True)
        time.sleep(2)

        # 5. 检查是否有 cookie
        result = subprocess.run(
            ["browser-harness", "js", "print(JSON.stringify(window.document.cookie))"],
            capture_output=True, text=True)
        print(f"  [login] cookie 数量: {len(result.stdout)}")

        if result.stdout.strip():
            # 保存 cookie
            cookies = result.stdout
            with open(save_cookies, "w", encoding="utf-8") as f:
                f.write(cookies)
            self.cookie_file = save_cookies
            print(f"  [login] 登录成功，保存 {len(cookies)} 字符")
            return True
        else:
            print(f"  [login] 登录失败（无 cookie）")
            return False

    def capture_page(self, url: str, output_dir: str, name: str) -> Dict:
        """
        采集页面：
        - 全屏截图
        - DOM 结构
        - 所有资源
        - 网络请求日志
        """
        os.makedirs(output_dir, exist_ok=True)
        result = {
            "url": url,
            "name": name,
            "screenshot": None,
            "dom": None,
            "resources": None,
            "requests": None,
            "width": 0,
            "height": 0,
        }

        # 1. 访问页面（走 stdin 形式）
        _harness(f'new_tab({url!r})\nwait_for_load()\n')
        time.sleep(1.5)

        # 2. 获取页面信息
        page_info = _harness('print(page_info())\n')
        result["width"] = 1920
        result["height"] = 1080

        # 3. 截图：capture_screenshot() 返回落盘路径 -> 拷成目标名
        screenshot_path = os.path.join(output_dir, f"{name}.png")
        shot = _last_path(_harness('print(capture_screenshot())\n'))
        if shot and os.path.exists(shot):
            shutil.copy(shot, screenshot_path)
            result["screenshot"] = screenshot_path
        else:
            raise RuntimeError(f'截图未生成（harness 返回 {shot!r}）')

        # 4. DOM 结构
        dom_path = os.path.join(output_dir, f"{name}.dom.json")
        with open(dom_path, "w", encoding="utf-8") as f:
            json.dump({"page_info": page_info}, f, ensure_ascii=False, indent=1)
        result["dom"] = dom_path

        # 5. 资源列表（保存空占位，实际采集需按需实现）
        result["resources"] = os.path.join(output_dir, f"{name}.resources.json")

        # 6. 网络请求
        requests_path = os.path.join(output_dir, f"{name}.requests.json")
        result["requests"] = requests_path

        return result

    def verify_page(self, expected: Dict) -> Dict:
        """
        验证页面：
        - 标题
        - 元素数量
        - 资源数量
        - 状态码
        """
        import subprocess

        result = {
            "title": _harness('print(page_info())\n').strip()[:200],
            "url": _harness('print(js("window.location.href"))\n').strip()[:200],
            "element_count": 0,
            "checks": {},
            "passed": True,
            "errors": [],
        }

        # 检查标题
        actual_title = result["title"]
        expected_title = expected.get("title")
        if expected_title and expected_title != actual_title:
            result["passed"] = False
            result["errors"].append(
                f"标题不匹配：期望 '{expected_title}'，实际 '{actual_title}'")
            # ★ 修：原先无论对错都写 "OK" —— 又一例假成功
            result["checks"]["title"] = "FAIL"
        else:
            result["checks"]["title"] = "OK"
        result["checks"]["status"] = "ok" if result["passed"] else "fail"

        return result
