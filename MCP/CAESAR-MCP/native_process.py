"""无shell的Windows阶段执行器；挂起创建后纳入自有Job，确认整棵进程树退出再返回。"""

import ctypes as ct
import math
import os
from pathlib import Path
import subprocess
import time
from types import SimpleNamespace
from uuid import uuid4


CREATE_SUSPENDED = 0x00000004
CREATE_NO_WINDOW = 0x08000000
CREATE_UNICODE_ENVIRONMENT = 0x00000400
EXTENDED_STARTUPINFO_PRESENT = 0x00080000
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002
WAIT_TIMEOUT = 258
_DWORD, _BOOL, _WORD = ct.c_uint32, ct.c_int32, ct.c_uint16
_DRAIN_SECONDS = 5.0
# 无法证实退出时保留实际句柄；调用方也必须继续持有context/lease，不能按PID重启或清锁。
_HELD = {}


def _structures(pointer=ct.c_void_p):
    """DWORD固定32位，HANDLE/SIZE_T随Python位数；不使用可能为64位的宿主c_ulong。"""
    size = ct.c_size_t if pointer is ct.c_void_p else pointer

    class BasicLimit(ct.Structure):
        _fields_ = [('PerProcessUserTimeLimit', ct.c_int64), ('PerJobUserTimeLimit', ct.c_int64),
                    ('LimitFlags', _DWORD), ('MinimumWorkingSetSize', size), ('MaximumWorkingSetSize', size),
                    ('ActiveProcessLimit', _DWORD), ('Affinity', size), ('PriorityClass', _DWORD), ('SchedulingClass', _DWORD)]

    class IoCounters(ct.Structure):
        _fields_ = [(name, ct.c_uint64) for name in ('ReadOperationCount', 'WriteOperationCount', 'OtherOperationCount',
                                                   'ReadTransferCount', 'WriteTransferCount', 'OtherTransferCount')]

    class ExtendedLimit(ct.Structure):
        _fields_ = [('BasicLimitInformation', BasicLimit), ('IoInfo', IoCounters), ('ProcessMemoryLimit', size),
                    ('JobMemoryLimit', size), ('PeakProcessMemoryUsed', size), ('PeakJobMemoryUsed', size)]

    class Accounting(ct.Structure):
        _fields_ = [(name, ct.c_int64) for name in ('TotalUserTime', 'TotalKernelTime', 'ThisPeriodTotalUserTime', 'ThisPeriodTotalKernelTime')] + [
            (name, _DWORD) for name in ('TotalPageFaultCount', 'TotalProcesses', 'ActiveProcesses', 'TotalTerminatedProcesses')]

    class Startup(ct.Structure):
        _fields_ = [('cb', _DWORD), ('lpReserved', pointer), ('lpDesktop', pointer), ('lpTitle', pointer)] + [
            (name, _DWORD) for name in ('dwX', 'dwY', 'dwXSize', 'dwYSize', 'dwXCountChars', 'dwYCountChars', 'dwFillAttribute', 'dwFlags')] + [
            ('wShowWindow', _WORD), ('cbReserved2', _WORD), ('lpReserved2', pointer),
            ('hStdInput', pointer), ('hStdOutput', pointer), ('hStdError', pointer)]

    class StartupEx(ct.Structure):
        _fields_ = [('StartupInfo', Startup), ('lpAttributeList', pointer)]

    class ProcessInfo(ct.Structure):
        _fields_ = [('hProcess', pointer), ('hThread', pointer), ('dwProcessId', _DWORD), ('dwThreadId', _DWORD)]

    return SimpleNamespace(BasicLimit=BasicLimit, ExtendedLimit=ExtendedLimit, Accounting=Accounting,
                           Startup=Startup, StartupEx=StartupEx, ProcessInfo=ProcessInfo)


_TYPES = _structures()


def _last_error():
    return ct.get_last_error() if hasattr(ct, 'get_last_error') else 0


def _check(ok, operation):
    if not ok:
        raise OSError(f'{operation}失败，Win32错误{_last_error()}。')


def _file_handle(stream):
    import msvcrt
    return msvcrt.get_osfhandle(stream.fileno())


class _WindowsApi:
    def __init__(self, kernel=None):
        if kernel is None:
            if os.name != 'nt':
                raise OSError('原生阶段执行器仅支持Windows Job Object。')
            kernel = ct.WinDLL('kernel32', use_last_error=True)
        self.kernel, self.warnings = kernel, []
        handle, void, size = ct.c_void_p, ct.c_void_p, ct.c_size_t
        signatures = {
            'CreateJobObjectW': (handle, (void, ct.c_wchar_p)),
            'SetInformationJobObject': (_BOOL, (handle, ct.c_int, void, _DWORD)),
            'QueryInformationJobObject': (_BOOL, (handle, ct.c_int, void, _DWORD, void)),
            'AssignProcessToJobObject': (_BOOL, (handle, handle)),
            'TerminateJobObject': (_BOOL, (handle, _DWORD)),
            'TerminateProcess': (_BOOL, (handle, _DWORD)),
            'CloseHandle': (_BOOL, (handle,)),
            'GetCurrentProcess': (handle, ()),
            'DuplicateHandle': (_BOOL, (handle, handle, handle, ct.POINTER(handle), _DWORD, _BOOL, _DWORD)),
            'InitializeProcThreadAttributeList': (_BOOL, (void, _DWORD, _DWORD, ct.POINTER(size))),
            'UpdateProcThreadAttribute': (_BOOL, (void, _DWORD, size, void, size, void, void)),
            'DeleteProcThreadAttributeList': (None, (void,)),
            'CreateProcessW': (_BOOL, (ct.c_wchar_p, ct.POINTER(ct.c_wchar), void, void, _BOOL, _DWORD,
                                      void, ct.c_wchar_p, void, ct.POINTER(_TYPES.ProcessInfo))),
            'ResumeThread': (_DWORD, (handle,)),
            'WaitForSingleObject': (_DWORD, (handle, _DWORD)),
            'GetExitCodeProcess': (_BOOL, (handle, ct.POINTER(_DWORD))),
            'GetProcessTimes': (_BOOL, (handle, void, void, void, void)),
            'OpenProcess': (handle, (_DWORD, _BOOL, _DWORD)),
            'IsProcessInJob': (_BOOL, (handle, handle, ct.POINTER(_BOOL))),
            'QueryFullProcessImageNameW': (_BOOL, (handle, _DWORD, void, ct.POINTER(_DWORD))),
        }
        for name, (result, arguments) in signatures.items():
            function = getattr(kernel, name)
            function.restype, function.argtypes = result, arguments

    def close(self, handle):
        _check(self.kernel.CloseHandle(handle), 'CloseHandle')

    def _close_quietly(self, handle):
        if handle:
            try:
                self.close(handle)
            except Exception as exc:
                self.warnings.append(str(exc))

    def create_job(self):
        job = self.kernel.CreateJobObjectW(None, None)
        _check(job, 'CreateJobObjectW')
        try:
            limits = _TYPES.ExtendedLimit()
            # 不启用任一种breakaway；Job及子Job仍属于本操作。
            limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            _check(self.kernel.SetInformationJobObject(job, 9, ct.byref(limits), ct.sizeof(limits)), 'SetInformationJobObject')
            return job
        except BaseException:
            self._close_quietly(job)
            raise

    def _duplicate(self, stream):
        current = self.kernel.GetCurrentProcess()
        duplicate = ct.c_void_p()
        _check(self.kernel.DuplicateHandle(current, _file_handle(stream), current, ct.byref(duplicate), 0, True, 2), 'DuplicateHandle')
        return duplicate.value

    def create_suspended(self, argv, cwd, output, stdin, owner, visible=False, temp_directory=None):
        handles, attributes, initialized = [], None, False
        try:
            handles.append(self._duplicate(stdin))
            handles.append(self._duplicate(output))
            required = ct.c_size_t()
            first = self.kernel.InitializeProcThreadAttributeList(None, 1, 0, ct.byref(required))
            if first or _last_error() != 122 or not required.value:
                raise OSError('无法确定Windows进程属性列表大小。')
            attributes = ct.create_string_buffer(required.value)
            _check(self.kernel.InitializeProcThreadAttributeList(attributes, 1, 0, ct.byref(required)), 'InitializeProcThreadAttributeList')
            initialized = True
            inherited = (ct.c_void_p * 2)(*handles)
            _check(self.kernel.UpdateProcThreadAttribute(attributes, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
                                                        inherited, ct.sizeof(inherited), None, None), 'UpdateProcThreadAttribute')
            startup = _TYPES.StartupEx()
            startup.StartupInfo.cb = ct.sizeof(startup)
            startup.StartupInfo.dwFlags = 0x100 | 0x1  # USESTDHANDLES与USESHOWWINDOW。
            startup.StartupInfo.wShowWindow = 1 if visible else 0
            startup.StartupInfo.hStdInput = handles[0]
            startup.StartupInfo.hStdOutput = startup.StartupInfo.hStdError = handles[1]
            startup.lpAttributeList = ct.cast(attributes, ct.c_void_p).value
            process = _TYPES.ProcessInfo()
            command = ct.create_unicode_buffer(subprocess.list2cmdline(argv))
            flags = CREATE_SUSPENDED | EXTENDED_STARTUPINFO_PRESENT | (0 if visible else CREATE_NO_WINDOW)
            # 只向本次子进程传递任务内的TEMP/TMP；不修改宿主环境或系统权限。
            environment = _temporary_environment(temp_directory, cwd)
            if environment is not None:
                flags |= CREATE_UNICODE_ENVIRONMENT
            _check(self.kernel.CreateProcessW(argv[0], command, None, None, True, flags, environment, str(cwd),
                                              ct.byref(startup), ct.byref(process)), 'CreateProcessW')
            # 先登记句柄，再做其余检查；后续失败也不能丢失已创建的挂起进程。
            owner.update(created=True, process=process.hProcess, thread=process.hThread, pid=process.dwProcessId)
            if not process.hProcess or not process.hThread or not process.dwProcessId:
                raise OSError('CreateProcessW未返回完整自有进程句柄。')
        finally:
            try:
                if initialized:
                    self.kernel.DeleteProcThreadAttributeList(attributes)
            finally:
                for handle in reversed(handles):
                    self._close_quietly(handle)

    def assign(self, job, process):
        _check(self.kernel.AssignProcessToJobObject(job, process), 'AssignProcessToJobObject')

    def resume(self, thread):
        count = self.kernel.ResumeThread(thread)
        if count != 1:
            raise OSError(f'ResumeThread未按预期恢复自有挂起线程：{count}。')

    def exit_code(self, process):
        wait = self.kernel.WaitForSingleObject(process, 0)
        if wait == WAIT_TIMEOUT:
            return None
        _check(wait == 0, 'WaitForSingleObject')
        code = _DWORD()
        _check(self.kernel.GetExitCodeProcess(process, ct.byref(code)), 'GetExitCodeProcess')
        return code.value

    def active_count(self, job):
        value = _TYPES.Accounting()
        _check(self.kernel.QueryInformationJobObject(job, 1, ct.byref(value), ct.sizeof(value), None), 'QueryInformationJobObject')
        return value.ActiveProcesses

    def creation_time_filetime(self, process):
        values = [(_DWORD * 2)() for _ in range(4)]
        _check(self.kernel.GetProcessTimes(process, *(ct.byref(value) for value in values)), 'GetProcessTimes')
        return (int(values[0][1]) << 32) | int(values[0][0])

    def process_image(self, process):
        value, length = ct.create_unicode_buffer(32768), _DWORD(32768)
        _check(self.kernel.QueryFullProcessImageNameW(process, 0, value, ct.byref(length)), 'QueryFullProcessImageNameW')
        return value.value

    def is_in_job(self, process, job):
        member = _BOOL()
        _check(self.kernel.IsProcessInJob(process, job, ct.byref(member)), 'IsProcessInJob')
        return bool(member.value)

    def open_process(self, pid):
        process = self.kernel.OpenProcess(0x1000 | 0x100000, False, pid)
        if not process and _last_error() == 87:
            return None  # 已退出的已知Job成员；不查找或接管重用此PID的进程。
        _check(process, 'OpenProcess')
        return process

    def job_pids(self, job):
        capacity = 32
        while capacity <= 4096:
            buffer = ct.create_string_buffer(8 + capacity * ct.sizeof(ct.c_size_t))
            returned = _DWORD()
            ok = self.kernel.QueryInformationJobObject(job, 3, buffer, ct.sizeof(buffer), ct.byref(returned))
            assigned, count = (_DWORD * 2).from_buffer(buffer)
            if ok:
                if count > capacity or count > assigned:
                    raise OSError('自有Job成员计数无效。')
                if count < assigned:
                    capacity = max(capacity * 2, assigned)
                    continue
                return [int(pid) for pid in (ct.c_size_t * count).from_buffer(buffer, 8)]
            if _last_error() != 234:
                _check(False, 'QueryInformationJobObject成员列表')
            capacity = max(capacity * 2, assigned)
        raise OSError('自有Job成员数量超过已验证上限。')

    def terminate_job(self, job):
        _check(self.kernel.TerminateJobObject(job, 124), 'TerminateJobObject')

    def terminate_unassigned(self, process):
        # 只用于尚未Resume、且Assign失败的本次CreateProcess返回句柄。
        _check(self.kernel.TerminateProcess(process, 125), 'TerminateProcess')


def _observe(api, owner):
    if not owner.get('process'):
        raise OSError('无法查询本次已创建的进程句柄。')
    code = api.exit_code(owner['process'])
    if code is not None:
        owner['last_exit_code'] = code
    count = api.active_count(owner['job']) if owner['assigned'] else (1 if code is None else 0)
    return code is not None and count == 0, max(count, 1 if code is None else 0), code


def _wait_tree(api, owner, deadline):
    while True:
        finished, count, code = _observe(api, owner)
        if finished or time.monotonic() >= deadline:
            return finished, count, code
        time.sleep(min(.05, max(0, deadline - time.monotonic())))


def _stop_and_wait(api, owner, result):
    try:
        if not owner.get('termination_requested'):
            owner['termination_requested'] = True
            if owner['assigned']:
                api.terminate_job(owner['job'])
            elif owner.get('process'):
                api.terminate_unassigned(owner['process'])
    except Exception as exc:
        result['termination_error'] = str(exc)
    try:
        return _wait_tree(api, owner, time.monotonic() + _DRAIN_SECONDS)
    except Exception as exc:
        result['observation_error'] = str(exc)
        return False, None, owner.get('last_exit_code')


def _arguments(argv, cwd, log, timeout):
    if (not isinstance(argv, list) or not argv or any(not isinstance(arg, str) or '\0' in arg for arg in argv)
            or not argv[0]):
        raise ValueError('argv必须是无空字符、首项非空的字符串列表。')
    executable = Path(argv[0])
    if not executable.is_absolute() or executable.suffix.lower() != '.exe':
        raise ValueError('只允许绝对路径的.exe入口。')
    executable = executable.resolve(strict=True)
    if not executable.is_file():
        raise ValueError('exe入口必须是现有文件。')
    cwd, log = Path(cwd), Path(log)
    if not cwd.is_absolute() or not log.is_absolute() or not cwd.is_dir() or not log.parent.is_dir():
        raise ValueError('cwd与log须为绝对路径，工作目录及日志父目录必须存在。')
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError('timeout_seconds须为有限正数。')
    actual = [str(executable), *argv[1:]]
    if len(subprocess.list2cmdline(actual)) >= 32767:
        raise ValueError('Windows argv超过32767字符限制。')
    return actual, cwd.resolve(strict=True), log, float(timeout)


def _temporary_environment(directory, cwd):
    if directory is None:
        return None
    path, parent = Path(directory), Path(cwd).resolve(strict=True)
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('子进程临时目录必须是任务内部的绝对目录。')
    if any(part.is_symlink() or part.is_junction() for part in (path, *path.parents)):
        raise ValueError('子进程临时目录不能经过链接或目录联接。')
    if not path.is_dir() or not path.resolve(strict=True).is_relative_to(parent):
        raise ValueError('子进程临时目录必须已存在且位于本次工作目录内。')
    # Windows环境变量名不区分大小写，避免同一变量留下两个不同值。
    values = {name.upper(): value for name, value in os.environ.items()}
    values.update(TEMP=str(path), TMP=str(path))
    # create_unicode_buffer自动补最后一个NUL，环境块以两个NUL结束。
    return ct.create_unicode_buffer('\0'.join(name + '=' + values[name] for name in sorted(values)) + '\0')


def run_stage(argv, cwd, log, timeout_seconds=60, *, temp_directory=None):
    """返回JSON记录；indeterminate时不得还原应用context或释放外层lease。"""
    result = {'status': 'launch_failed', 'pid': None, 'exit_code': None, 'timed_out': False,
              'owned_processes_remaining': 0, 'started_epoch_ns': None, 'finished_epoch_ns': None,
              'log': str(log), 'argv': argv if isinstance(argv, list) and all(isinstance(arg, str) for arg in argv) else [],
              'shell': False, 'window_hidden': True, 'process_tree_exit_confirmed': False,
              'ownership_token': uuid4().hex}
    owner = {'job': None, 'process': None, 'thread': None, 'pid': None, 'created': False,
             'assigned': False, 'resumed': False}
    api, confirmed = None, False
    try:
        actual, directory, log_path, timeout = _arguments(argv, cwd, log, timeout_seconds)
        result.update(argv=actual, cwd=str(directory), log=str(log_path))
        if temp_directory is not None:
            _temporary_environment(temp_directory, directory)  # 启动任何进程之前校验路径。
            result['temporary_directory'] = str(Path(temp_directory))
        # xb不覆盖旧日志；原生stdout/stderr直接落字节，不经过文本解码或shell。
        with log_path.open('xb', buffering=0) as output, open(os.devnull, 'rb', buffering=0) as stdin:
            api = _WindowsApi()
            owner['job'] = api.create_job()
            result['started_epoch_ns'] = time.time_ns()
            deadline = time.monotonic() + timeout
            if temp_directory is None:
                api.create_suspended(actual, directory, output, stdin, owner)
            else:
                api.create_suspended(actual, directory, output, stdin, owner, temp_directory=temp_directory)
            result['pid'] = owner['pid']
            api.assign(owner['job'], owner['process'])
            owner['assigned'] = True
            if time.monotonic() < deadline:
                api.resume(owner['thread'])
                owner['resumed'] = True
                confirmed, count, code = _wait_tree(api, owner, deadline)
            else:
                confirmed, count, code = False, 1, None
            if not confirmed:
                result['timed_out'] = True
                confirmed, count, code = _stop_and_wait(api, owner, result)
            result.update(exit_code=code, owned_processes_remaining=count,
                          status='indeterminate' if not confirmed else 'timed_out' if result['timed_out'] else 'completed' if code == 0 else 'failed')
    except Exception as exc:
        result['error'] = str(exc)
        result['pid'] = owner['pid']
        if owner['created']:
            confirmed, count, code = _stop_and_wait(api, owner, result)
            result.update(exit_code=code, owned_processes_remaining=count,
                          status='indeterminate' if not confirmed else 'failed' if owner['resumed'] else 'launch_failed')
    finally:
        if owner['created'] and not confirmed:
            result['status'] = 'indeterminate'
            if result['owned_processes_remaining'] == 0:
                result['owned_processes_remaining'] = None
            _HELD[result['ownership_token']] = {'api': api, 'owner': owner}
        else:
            result['process_tree_exit_confirmed'] = True
            result['finished_epoch_ns'] = time.time_ns()
            if api:
                for key in ('thread', 'process', 'job'):
                    if owner[key]:
                        try:
                            api.close(owner[key])
                        except Exception as exc:
                            result.setdefault('cleanup_errors', []).append(str(exc))
        if api and api.warnings:
            result['handle_cleanup_warnings'] = list(api.warnings)
    return result
