"""导入和分析共用的原生操作锁；未知锁必须人工核对，不能按旧PID抢占。"""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
from uuid import uuid4

import adapter


class NativeOperationBusy(RuntimeError):
    """已有操作或无法确认所有权的锁，调用方不得启动原生程序。"""

    def __init__(self, lock_path):
        self.lock_path = str(lock_path)
        super().__init__('已有原生操作锁，请等待或人工核对，不能强行覆盖：' + self.lock_path)


def _create(path, lease):
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as exc:
        raise NativeOperationBusy(path) from exc
    # 持久化失败留下的未知锁也不强行删除，防止误删另一进程替换的锁。
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        json.dump(lease, stream, ensure_ascii=False)


def release(lease):
    """仅释放owner token仍匹配的自有锁；异步分析须等进程真实结束后调用。"""
    for key in ('job_lock', 'root_lock'):
        path = Path(lease[key])
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 16384:
                continue
            value = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(value, dict) and value.get('token') == lease['token']:
                path.unlink()
        except (OSError, UnicodeError, ValueError):
            # 锁已移除或被替换时，不能删除另一调用留下的文件。
            continue


def acquire(job, operation):
    """返回可跨轮询持有的lease字典；同时锁软件实例和具体job。"""
    if not isinstance(operation, str) or not operation.strip():
        raise ValueError('原生操作名称必须为非空字符串。')
    path = adapter.job_path(job)
    root = Path(adapter.ROOT).resolve(strict=True)
    legacy = root / 'analysis-backend.lock'
    if legacy.exists() or legacy.is_symlink():
        raise NativeOperationBusy(legacy)
    lease = {'token': uuid4().hex, 'job': str(path), 'operation': operation,
             'root_lock': str(root / 'native-operation.lock'),
             'job_lock': str(path / 'native-operation.lock'),
             'created_at': datetime.now(timezone.utc).isoformat()}
    _create(Path(lease['root_lock']), lease)
    try:
        _create(Path(lease['job_lock']), lease)
        # 兼容仍使用旧求解锁的入口；其锁一旦出现，本调用不启动任何原生进程。
        if legacy.exists() or legacy.is_symlink():
            raise NativeOperationBusy(legacy)
    except BaseException:
        release(lease)
        raise
    return lease
