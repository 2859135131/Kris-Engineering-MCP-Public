"""显式拥有新GUI root及其Job成员；不接管既有窗口，不在等待超时时自动结束会话。"""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import math
import os
from pathlib import Path
import threading
import time
from uuid import uuid4

import native_process


_SESSIONS = {}
_FILETIME_UNIX_EPOCH = 116444736000000000


def _utc():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def _filetime_utc(value):
    if type(value) is not int or value <= _FILETIME_UNIX_EPOCH:
        raise ValueError('进程创建时间不是有效Windows FILETIME。')
    date = datetime(1601, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=value // 10)
    return date.strftime('%Y-%m-%dT%H:%M:%S') + f'.{value % 10000000:07d}Z'


def _hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _timeout(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError('会话等待时限必须是有限非负数。')
    return float(value)


class NativeGuiSessionError(RuntimeError):
    """启动失败仍携带真实拥有关系；indeterminate时调用方必须保留context/lease。"""

    def __init__(self, message, session):
        self.session = session
        self.record = session._snapshot()
        super().__init__(message)


class NativeGuiSession:
    def __init__(self, exe, model_input, log):
        self._mutex = threading.RLock()
        self._api, self._closed, self._history = None, False, {}
        self._owner = {'job': None, 'process': None, 'thread': None, 'pid': None,
                       'created': False, 'assigned': False, 'resumed': False}
        self._record = {'schema': 'caesar-native-gui-session/1', 'root_mode': 'new_process', 'new_process': True,
                        'phase': 'before_open', 'status': 'launch_failed', 'created_at_utc': _utc(),
                        'process_group_token': uuid4().hex, 'root_pid': None, 'start_time_utc': None,
                        'exe_sha256': None, 'exe': str(exe), 'model_input': str(model_input), 'log': str(log),
                        'job_path': None, 'job_directory': None, 'argv': [], 'processes': [], 'historical_processes': [],
                        'exit_code': None, 'owned_processes_remaining': 0, 'process_tree_exit_confirmed': False,
                        'started_epoch_ns': None, 'finished_epoch_ns': None, 'termination_requested': False,
                        'shell': False, 'window_visible': True}

    @property
    def root_pid(self):
        return self._record['root_pid']

    @property
    def process_group_token(self):
        return self._record['process_group_token']

    def _snapshot(self):
        return deepcopy(self._record)

    def _process_record(self, pid, handle):
        if not self._api.is_in_job(handle, self._owner['job']):
            return None
        created = self._api.creation_time_filetime(handle)
        started = _filetime_utc(created)
        image = Path(self._api.process_image(handle))
        if not image.is_absolute():
            raise OSError('自有进程image路径必须是绝对路径。')
        image = image.resolve(strict=True)
        if not image.is_file():
            raise OSError('自有进程的完整image路径无效。')
        row = {'pid': pid, 'executable_name': image.name, 'executable_path': str(image),
               'exe_sha256': _hash(image), 'started_at_utc': started, 'creation_time_filetime': created,
               'process_group_token': self.process_group_token, 'currently_in_job': True}
        if pid == self.root_pid and (image != Path(self._record['exe']) or row['exe_sha256'] != self._record['exe_sha256']):
            raise OSError('新root的实际image路径或SHA与请求入口不同。')
        return row

    def _members(self):
        rows = []
        for pid in self._api.job_pids(self._owner['job']):
            if type(pid) is not int or not 0 < pid <= 0xffffffff:
                raise OSError('自有Job返回无效PID。')
            own_root = pid == self.root_pid
            handle = self._owner['process'] if own_root else self._api.open_process(pid)
            if handle is None:
                continue
            try:
                row = self._process_record(pid, handle)
                if row is None:
                    continue  # 成员退出后PID已重用；不登记、不接管其他进程。
                identity = (pid, row['creation_time_filetime'])
                if own_root and self._record.get('creation_time_filetime') != identity[1]:
                    raise OSError('新root的精确进程创建时间发生变化。')
                self._history[identity] = row
                if self._api.exit_code(handle) is None:
                    rows.append(row)
            except OSError:
                if self._api.exit_code(handle) is None:
                    raise
            finally:
                if not own_root:
                    try:
                        self._api.close(handle)
                    except Exception as exc:
                        self._record.setdefault('handle_cleanup_warnings', []).append(str(exc))
        current = {(row['pid'], row['creation_time_filetime']) for row in rows}
        for identity, row in self._history.items():
            row['currently_in_job'] = identity in current
        self._record['processes'] = sorted(rows, key=lambda row: (row['pid'], row['creation_time_filetime']))
        self._record['historical_processes'] = sorted(self._history.values(), key=lambda row: (row['creation_time_filetime'], row['pid']))

    def _close_confirmed(self):
        if self._closed:
            return
        self._closed = True
        for key in ('thread', 'process', 'job'):
            if self._owner[key]:
                try:
                    self._api.close(self._owner[key])
                except Exception as exc:
                    self._record.setdefault('handle_cleanup_warnings', []).append(str(exc))
        _SESSIONS.pop(self.process_group_token, None)

    def poll(self):
        """非阻塞查询自有树；root退出不等于子进程全部退出。"""
        with self._mutex:
            if self._closed:
                return self._snapshot()
            try:
                if not self._owner['created']:
                    self._record.update(owned_processes_remaining=0, process_tree_exit_confirmed=True, finished_epoch_ns=time.time_ns())
                    self._close_confirmed()
                    return self._snapshot()
                finished, count, code = native_process._observe(self._api, self._owner)
                self._record.update(exit_code=code, owned_processes_remaining=count, process_tree_exit_confirmed=finished)
                if finished:
                    for row in self._history.values():
                        row['currently_in_job'] = False
                    self._record.update(status='exited', processes=[], historical_processes=list(self._history.values()),
                                        finished_epoch_ns=time.time_ns())
                    self._close_confirmed()
                else:
                    self._members()
                    self._record.update(status='running', finished_epoch_ns=None)
                self._record['updated_at_utc'] = _utc()
            except Exception as exc:
                self._record.update(status='indeterminate', process_tree_exit_confirmed=False,
                                    finished_epoch_ns=None, error=str(exc), exit_code=self._owner.get('last_exit_code'))
                if not self._record['owned_processes_remaining']:
                    self._record['owned_processes_remaining'] = None
            return self._snapshot()

    def record(self):
        """返回JSON清单；lease/source/new-copy/window证明由native_gui父控制器另行绑定。"""
        return self.poll()

    def wait_tree_exit(self, timeout_seconds=0):
        """只等待，不因超时终止GUI，也不提前关闭Job。"""
        deadline = time.monotonic() + _timeout(timeout_seconds)
        while True:
            result = self.poll()
            if result['process_tree_exit_confirmed']:
                return result
            if time.monotonic() >= deadline:
                result['wait_timed_out'] = True
                return result
            time.sleep(min(.05, max(0, deadline - time.monotonic())))

    def terminate_owned(self, timeout_seconds=5):
        """仅结束本对象的新建Job；Assign失败时仅结束自有挂起root句柄。"""
        _timeout(timeout_seconds)
        with self._mutex:
            if self._closed:
                return self._snapshot()
            try:
                if self._owner['created'] and not self._record['termination_requested']:
                    self._record['termination_requested'] = True
                    if self._owner['assigned']:
                        self._api.terminate_job(self._owner['job'])
                    else:
                        self._api.terminate_unassigned(self._owner['process'])
            except Exception as exc:
                self._record['termination_error'] = str(exc)
        return self.wait_tree_exit(timeout_seconds)


def get_session(process_group_token):
    """只找本服务仍持有的对象；不存在按既有PID附着或接管的入口。"""
    return _SESSIONS.get(process_group_token)


def start_session(exe, model_input, log):
    """仅创建新root，返回长寿命对象；不会像run_stage等待GUI自然结束。"""
    session = NativeGuiSession(exe, model_input, log)
    try:
        model = Path(model_input)
        if not model.is_absolute() or model.name.upper() != 'MODEL._A' or not model.is_file():
            raise ValueError('GUI只接受已存在的绝对MODEL._A输入路径。')
        for part in (model, *model.parents):
            if part.is_symlink() or part.is_junction():
                raise ValueError('GUI输入及上级目录不能为链接或目录联接。')
        model = model.resolve(strict=True)
        argv, directory, log_path, _ = native_process._arguments([str(exe), str(model)], model.parent, log, 60)
        session._record.update(exe=argv[0], exe_sha256=_hash(argv[0]), argv=argv,
                               model_input=str(model), job_path=str(directory), job_directory=str(directory), log=str(log_path))
        with log_path.open('xb', buffering=0) as output, open(os.devnull, 'rb', buffering=0) as stdin:
            session._api = native_process._WindowsApi()
            session._owner['job'] = session._api.create_job()
            session._api.create_suspended(argv, directory, output, stdin, session._owner, visible=True)
            session._record['root_pid'] = session._owner['pid']
            _SESSIONS[session.process_group_token] = session
            session._api.assign(session._owner['job'], session._owner['process'])
            session._owner['assigned'] = True
            row = session._process_record(session.root_pid, session._owner['process'])
            if row is None:
                raise OSError('新root未能证明属于本会话Job。')
            session._history[(row['pid'], row['creation_time_filetime'])] = row
            session._record.update(creation_time_filetime=row['creation_time_filetime'], start_time_utc=row['started_at_utc'],
                                   started_epoch_ns=(row['creation_time_filetime'] - _FILETIME_UNIX_EPOCH) * 100,
                                   processes=[row], historical_processes=[row], owned_processes_remaining=1)
            session._api.resume(session._owner['thread'])
            session._owner['resumed'] = True
        session._record['status'] = 'running'
        return session
    except Exception as exc:
        if session._owner['created']:
            session._record['root_pid'] = session._owner['pid']
            _SESSIONS[session.process_group_token] = session
            session.terminate_owned(timeout_seconds=5)
        else:
            session.poll()
        if session._record['process_tree_exit_confirmed']:
            session._record['status'] = 'launch_failed'
        else:
            session._record['status'] = 'indeterminate'
        session._record['error'] = str(exc)
        raise NativeGuiSessionError(str(exc), session) from exc
