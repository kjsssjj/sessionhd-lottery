# -*- coding: utf-8 -*-
"""write_lock.py — 写者互斥锁（flock）：消除「判据撞上并行写盘」的污染窗口。

能力 / 判据 / 反例
-------------------
能力：把「写 data/ 与 output/ 的慢操作」（采集器、素材清单、修复器）串行化。
      判据脚本（verify_all）起跑时**非阻塞试锁**：拿不到就把「污染窗口」
      写进报告头 —— 本轮红不必然归因于代码。锁只管这些慢写者；
      生成器产物是 server/*.py 且 c2 每次现场重生成比对，毫秒级幂等，不在射程内。

判据（WL：两态可证伪）
  · 持锁进程存活期间，另一进程 probe() 返回 (False, info)，info 含 PID/操作/起始时间；
  · 持锁进程退出后，probe() 返回 (True, None)，窗口干净；
  · 父→子进程树用环境变量 SXHD_WRITE_LOCK 继承同一写窗口（不重复拿锁、不死锁）——
    sync_admin.py 持锁调用 collect_admin_vite.py 时即此形态。
反例（2026-12-09 之前的真实事故）：
  · 两进程并行写 assets_manifest：一个 fetch 产出 4339 条，被另一个重写成 4271 条，
    同一判据两次跑出不同数字（AGENTS.md「并行写者留档」）；
  · 本模块上线后：写者持锁与 verify_all 同跑，verify_all 报告头必须出现
    「⚠ 污染窗口」标注 —— 同一场景两态。

用法：
    from capability.write_lock import WriteLock, probe

    with WriteLock('collect_admin_vite'):      # 写者侧
        ...写盘...

    clean, info = probe()                      # 判据侧：clean=False 即窗口被占

    python3 capability/write_lock.py           # 打印当前锁状态（调试）
"""
from __future__ import annotations

import fcntl
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOCK = os.path.join(ROOT, 'data', '.write.lock')
ENV = 'SXHD_WRITE_LOCK'          # 持锁进程导出；子进程继承 -> 同一写窗口，不重复拿锁


class LockBusy(RuntimeError):
    """锁已被占：info 是持有者的元数据（pid/op/start/argv），可能为 None。"""

    def __init__(self, info):
        self.info = info or {}
        super().__init__('写锁被占：%s' % json.dumps(self.info, ensure_ascii=False))


def _read_info(path=LOCK):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return None


class WriteLock:
    """写者侧上下文管理器。同进程/同进程树可重入（ENV 标记）。"""

    def __init__(self, op, path=LOCK):
        self.op = op
        self.path = path
        self.fd = None
        self.reentrant = False

    def __enter__(self):
        if os.environ.get(ENV) == self.path:
            self.reentrant = True        # 父进程已持锁（如 sync_admin -> 采集器子进程）
            return self
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            holder = _read_info(self.path)
            os.close(fd)
            raise LockBusy(holder)
        self.fd = fd
        os.environ[ENV] = self.path      # 子进程继承：同一写窗口
        info = {
            'pid': os.getpid(),
            'op': self.op,
            'start': time.strftime('%Y-%m-%d %H:%M:%S'),
            'argv': ' '.join(sys.argv)[:300],
        }
        os.ftruncate(fd, 0)
        os.write(fd, json.dumps(info, ensure_ascii=False).encode('utf-8'))
        os.fsync(fd)
        return self

    def __exit__(self, *exc):
        if self.reentrant or self.fd is None:
            return False
        try:
            os.ftruncate(self.fd, 0)     # 退出即清元数据：不持有 = 无写者
            fcntl.flock(self.fd, fcntl.LOCK_UN)
        finally:
            os.close(self.fd)
        os.environ.pop(ENV, None)
        return False


def probe(path=LOCK):
    """判据侧非阻塞试锁。返回 (clean, info)。

    clean=True  ：当前无写者，盘面可信；
    clean=False ：写者持有中，info 为持有者元数据（可能 None）；
                  本进程自身处于写窗口内（ENV 继承）也算 clean ——
                  锁已保证无并发写者，只是自己在写窗口里跑判据。
    """
    if os.environ.get(ENV) == path:
        return True, {'note': 'held-by-self'}     # 同一写窗口，无并发写者
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        holder = _read_info(path)
        os.close(fd)
        return False, holder
    fcntl.flock(fd, fcntl.LOCK_UN)
    os.close(fd)
    return True, None


def main():
    clean, info = probe()
    if clean:
        print('WL：干净（无写者持锁）')
        return 0
    print('WL：被占 —— %s' % json.dumps(info, ensure_ascii=False))
    return 1


if __name__ == '__main__':
    sys.exit(main())
