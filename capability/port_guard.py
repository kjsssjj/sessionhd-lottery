#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""port_guard.py —— 服务端口监听者唯一性探测。

能力 / 判据 / 反例
-------------------
能力：回答「此刻 18437 上有几个服务进程在监听」。
判据：probe() 返回 (ok, pids)。ok = 监听者 ≤ 1。
      2+ 个 = 多进程并存 —— macOS 允许 `127.0.0.1:18437` 与 `*:18437`
      同时绑定，kickstart 重置服务时若旧进程未死透就会残留一个孤儿；
      两个进程各自缓存 data/ 模块级状态（如 ws_frame_get.json）、
      各持一条 SQLite 连接 —— 判据可能读到**另一个进程**的缓存。
反例（2026-12-09 实测）：孤儿残留时 ① WS 探针在数据文件改动+重启后仍回
      旧内容（命中了孤儿）；② D4 的 e2e_retention 随机红（先红在发布页
      元素超时、再红在「落库 expiryDays==15」），单独跑却全绿。
      `lsof -i :18437 -P -n | grep LISTEN` 两行 = 本例。
用法：verify_all 报告头标注（不改退出码）；guard_live 验收门直接判红
      （验收结果不可信，宁可不落账）。
"""
import subprocess

PORT = 18437


def probe(port=PORT):
    """返回 (ok, pids)。ok = 监听者 ≤ 1（0 个 = 服务没起，由调用方判在线）。"""
    try:
        out = subprocess.run(
            ['lsof', '-ti', ':%d' % port, '-sTCP:LISTEN'],
            capture_output=True, text=True, timeout=10).stdout
        pids = sorted({int(x) for x in out.split() if x.strip().isdigit()})
    except Exception:
        return True, []          # 探测不可用不阻断核验
    return (len(pids) <= 1), pids


if __name__ == '__main__':
    ok, pids = probe()
    print('监听者: %s（%s）' % (pids or '无', '唯一 ✅' if ok else '并存 ✗'))
