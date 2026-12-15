"""
factory.py — 工程工作流引擎
把所有能力组织成可编排的任务流：

  任务: analysis → collect → recreate → verify
  每个任务有状态: pending → running → done → failed
  每个任务产出: 证据 + 知识图谱 + 报告

Web UI 通过 /api/workflow 查询任务状态。
"""

import os
import json
import shlex
import subprocess
import time
import threading
import uuid
from datetime import datetime
from enum import Enum

from sxhd.util import ensure_dir, ROOT
from sxhd.factory import evidence, knowledge, visual

WORKFLOW_ROOT = os.path.join(ROOT, 'output', 'workflow')
_PIPELINE = 'python3 scripts/sessionhd.py'


class TaskStatus(Enum):
    PENDING = 'pending'
    RUNNING = 'running'
    DONE = 'done'
    FAILED = 'failed'


class WorkflowEngine:
    # 真实流水线入口（唯一）：scripts/sessionhd.py
    PIPELINE = _PIPELINE
    APPS = ['admin', 'client', 'screen']
    ALLOWED_COMMANDS = {
        '%s %s' % (_PIPELINE, step)
        for step in ('analyze', 'collect', 'recreate')
    }

    def __init__(self):
        ensure_dir(WORKFLOW_ROOT)
        self.tasks = {}
        self._lock = threading.Lock()

    def _now(self):
        return datetime.now().strftime('%H:%M:%S')

    def _task_path(self, task_id: str):
        return os.path.join(WORKFLOW_ROOT, task_id + '.json')

    def _save_task(self, task_id: str, task: dict):
        with self._lock:
            with open(self._task_path(task_id), 'w', encoding='utf-8') as f:
                json.dump(task, f, ensure_ascii=False, indent=2)

    def _load_task(self, task_id: str) -> dict:
        fd = self._task_path(task_id)
        if os.path.exists(fd):
            with open(fd, 'r', encoding='utf-8') as f:
                return json.load(f)
        return None

    def create_task(self, name: str, app: str, command: str) -> str:
        """创建任务"""
        if command not in self.ALLOWED_COMMANDS:
            raise ValueError('不允许的工作流命令')
        task_id = 't_' + uuid.uuid4().hex
        task = {
            'id': task_id,
            'name': str(name)[:80],
            'app': str(app)[:32],
            'command': command,
            'status': TaskStatus.PENDING.value,
            'progress': 0,
            'started': None,
            'finished': None,
            'elapsed': 0,
            'result': {},
            'errors': [],
            'created': self._now(),
        }
        self._save_task(task_id, task)
        return task_id

    def run_task(self, task_id: str):
        """运行任务（异步）"""
        task = self._load_task(task_id)
        if not task:
            return None
        task['status'] = TaskStatus.RUNNING.value
        task['started'] = self._now()
        self._save_task(task_id, task)
        started = time.monotonic()

        try:
            result = subprocess.run(
                shlex.split(task['command']), shell=False,
                capture_output=True, text=True, timeout=600)
            task['elapsed'] = round(time.monotonic() - started, 3)
            task['result'] = {
                'success': result.returncode == 0,
                'returncode': result.returncode,
                'stdout': result.stdout[-2000:],
                'stderr': result.stderr[-500:],
            }
            if result.returncode == 0:
                task['status'] = TaskStatus.DONE.value
                task['progress'] = 100
            else:
                task['status'] = TaskStatus.FAILED.value
                task['errors'].append(result.stderr[:500])
        except subprocess.TimeoutExpired:
            task['elapsed'] = round(time.monotonic() - started, 3)
            task['status'] = TaskStatus.FAILED.value
            task['errors'].append('命令超时（600s）')
        except Exception as e:
            task['elapsed'] = round(time.monotonic() - started, 3)
            task['status'] = TaskStatus.FAILED.value
            task['errors'].append(str(e))

        task['finished'] = self._now()
        self._save_task(task_id, task)
        return task

    def list_tasks(self) -> list:
        """列出所有任务"""
        tasks = []
        if os.path.exists(WORKFLOW_ROOT):
            for fn in os.listdir(WORKFLOW_ROOT):
                if fn.endswith('.json'):
                    t = self._load_task(fn[:-5])
                    if t:
                        tasks.append(t)
        tasks.sort(key=lambda x: x.get('created', ''), reverse=True)
        return tasks

    def get_task(self, task_id: str) -> dict:
        """获取任务详情"""
        return self._load_task(task_id)

    def run_all(self):
        """运行完整工作流（analyze → collect → recreate）。

        ★ 修正：原实现调 `python3 sxhd/analyze.py` / `sxhd/collect.py` / `sxhd/recreate.py {app}`
          —— `sxhd/analyze.py` **没有 __main__**（跑它什么都不发生），`sxhd/recreate.py`
          已改成 shim（同样没有 __main__）。也就是这条"工作流"**从来没真的跑过**。
          现在统一走真实入口 `scripts/sessionhd.py`。
        """
        for step in ('analyze', 'collect'):
            for app in self.APPS:
                tid = self.create_task(f'{step}_{app}', app, f'{self.PIPELINE} {step}')
                self.run_task(tid)
        for app in self.APPS:
            tid = self.create_task(f'recreate_{app}', app, f'{self.PIPELINE} recreate')
            self.run_task(tid)
        return self.list_tasks()


if __name__ == '__main__':
    engine = WorkflowEngine()
    tasks = engine.run_all()
    print(f"✅ 工作流执行完成，共 {len(tasks)} 个任务")
    for t in tasks:
        print(f"  [{t['status']}] {t['name']}/{t['app']}: {t['result'].get('success', '—')}")
