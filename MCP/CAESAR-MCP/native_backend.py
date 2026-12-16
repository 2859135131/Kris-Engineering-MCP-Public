"""安装者提供的本地CLI求解后端；不猜测CAESAR私有参数，不使用UI自动化。"""

from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import threading
import time
from uuid import uuid4

import adapter
import native_operations

_RUNNING = {}
_MUTEX = threading.RLock()
_OUTPUT_NAMES = ('MODEL.NTXT', 'MODEL.OUT')
_INPUT_NAMES = ('cards.json', 'model.cii', 'MODEL._A', 'MODEL._J')
_RETRYABLE = {'native_solver_not_configured', 'native_solver_busy', 'native_solver_configuration_error',
              'native_solver_launch_failed'}
_LIVE_STATUSES = {'native_solver_running', 'native_solver_timeout', 'native_solver_indeterminate'}


def _read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def _save(path, payload):
    """状态文件原子替换，防止另一客户端读到半个JSON。"""
    if path.is_symlink():
        raise ValueError('状态文件不能为符号链接。')
    temporary = path.with_name(path.name + '.' + uuid4().hex + '.tmp')
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)


def _utc(epoch=None):
    return datetime.fromtimestamp(time.time() if epoch is None else epoch, timezone.utc).isoformat(timespec='milliseconds')


def _fingerprint(path, job):
    """只接纳任务目录内的非空常规文件，指纹用于识别旧输出。"""
    if not path.exists():
        return {'exists': False}
    resolved = path.resolve()
    if not resolved.is_relative_to(job) or not path.is_file():
        return {'exists': True, 'valid_file': False, 'reason': '输出不是任务内常规文件'}
    stat = path.stat()
    return {'exists': True, 'valid_file': True, 'bytes': stat.st_size,
            'mtime_ns': stat.st_mtime_ns, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}


def _evidence(job, state):
    records = {}
    baseline = state.get('output_baseline', {})
    started_ns = state.get('started_epoch_ns')
    for name in _OUTPUT_NAMES:
        actual = _fingerprint(job / name, job)
        previous = baseline.get(name, {'exists': False})
        reasons = []
        if not actual.get('exists'):
            reasons.append('文件尚未生成')
        elif not actual.get('valid_file'):
            reasons.append(actual.get('reason', '输出文件无效'))
        else:
            if not actual['bytes']:
                reasons.append('文件为空')
            if started_ns is None or actual['mtime_ns'] < started_ns:
                reasons.append('输出修改时间早于本次启动，不能作为本次结果')
            if previous.get('exists') and all(actual.get(k) == previous.get(k) for k in ('mtime_ns', 'bytes', 'sha256')):
                reasons.append('与启动前文件完全相同，不能重用旧结果')
        actual.update({'fresh': not reasons, 'reasons': reasons})
        records[name] = actual
    current_input = _input_fingerprint(job)
    input_unchanged = bool(state.get('input_fingerprint')) and state['input_fingerprint'] == current_input
    return {'all_fresh': all(v['fresh'] for v in records.values()) and input_unchanged, 'files': records,
            'input_unchanged': input_unchanged, 'current_input_fingerprint': current_input}


def _input_fingerprint(job):
    """运行证据绑定启动时输入，改卡后的旧输出不能成为新模型结果。"""
    return {name: hashlib.sha256((job/name).read_bytes()).hexdigest()
            for name in _INPUT_NAMES if (job/name).is_file()}


def _base(job, status, message):
    return {'job': str(job), 'status': status, 'message': message,
            'native_output_ready': False, 'stress_analysis_verified': False,
            'ready_for_engineering_use': False, 'updated_at': _utc()}


def _settings(installer_settings):
    if not isinstance(installer_settings, dict):
        raise ValueError('安装者设置必须为对象。')
    settings = installer_settings.get('analysis', {})
    if not isinstance(settings, dict):
        raise ValueError('analysis设置必须为对象。')
    return settings


def _command(job, settings):
    command = settings.get('command')
    if not isinstance(command, list) or not command or not all(isinstance(arg, str) and arg for arg in command):
        raise ValueError('analysis.command必须为非空字符串argv列表，不能使用整条shell命令。')
    substitutions = {'{job_dir}': str(job), '{model}': str(job / 'model.C2'), '{cii}': str(job / 'model.cii')}
    if not (job / 'model.C2').is_file() and (job / 'MODEL._A').is_file():
        substitutions['{model}'] = str(job / 'MODEL._A')
    argv = []
    for argument in command:
        if '\0' in argument:
            raise ValueError('命令参数不能包含空字符。')
        for placeholder, value in substitutions.items():
            argument = argument.replace(placeholder, value)
        argv.append(argument)
    executable = Path(argv[0])
    if not executable.is_absolute() or executable.suffix.lower() != '.exe':
        raise ValueError('求解入口必须是绝对路径的本地.exe文件。')
    executable = executable.resolve(strict=True)
    if not executable.is_file():
        raise ValueError('求解入口不是文件。')
    argv[0] = str(executable)
    return argv


def _timeout(settings):
    value = settings.get('timeout_seconds', 300)
    if isinstance(value, bool):
        raise ValueError('timeout_seconds必须是正数。')
    value = float(value)
    if not math.isfinite(value) or not 0 < value <= 86400:
        raise ValueError('timeout_seconds须在0至86400秒之间。')
    return value


def _release_lock(record):
    """仅清理本服务实例创建且所有权标记仍匹配的锁。"""
    lock_path = record['lock_path']
    try:
        if not lock_path.is_symlink():
            owner = _read(lock_path)
            if isinstance(owner, dict) and owner.get('token') == record['token']:
                lock_path.unlink()
    except (OSError, UnicodeError, ValueError):
        pass
    finally:
        if record.get('native_operation_lease') is not None:
            native_operations.release(record['native_operation_lease'])


def _finish(job, state, record):
    state['updated_at'] = _utc()
    try:
        _save(job / 'analysis-process.json', state)
        _save(job / 'analysis-proof.json', {
            'job': str(job),
            'run_token': state.get('run_token'), 'status': state['status'], 'exit_code': state.get('exit_code'),
            'started_at': state.get('started_at'), 'finished_at': state.get('finished_at'),
            'output_evidence': state.get('output_evidence'), 'native_output_ready': state['native_output_ready'],
            'input_fingerprint': state.get('input_fingerprint'),
            'stress_analysis_verified': False, 'ready_for_engineering_use': False,
        })
    finally:
        # 已通过自有句柄确认退出；状态落盘失败也不能遗留自有运行锁。
        try:
            record['log'].close()
        finally:
            _release_lock(record)
            _RUNNING.pop(str(job), None)
    return state


def start_analysis(job, installer_settings):
    """异步启动安装者配置的CLI；缺少配置时明确返回未分析，不运行猜测命令。"""
    path = adapter.job_path(job)
    state_path = path / 'analysis-process.json'
    with _MUTEX:
        # 清理由本实例追踪且已经退出的任务，避免忘记轮询造成永久占锁。
        for key in list(_RUNNING):
            poll_analysis(key)
        if state_path.exists():
            previous = _read(state_path)
            if previous.get('status') not in _RETRYABLE:
                return poll_analysis(str(path))
        try:
            settings = _settings(installer_settings)
            if not settings.get('command'):
                state = _base(path, 'native_solver_not_configured',
                              '安装者未提供analysis.command，尚未执行原生求解；本服务没有经验证的2019默认无界面求解入口。')
                state.update({'backend_verified': False, 'command': [], 'pid': None})
                _save(state_path, state)
                return state
            argv = _command(path, settings)
            timeout = _timeout(settings)
        except (TypeError, ValueError, OSError) as exc:
            state = _base(path, 'native_solver_configuration_error', str(exc))
            _save(state_path, state)
            return state
        try:
            # 共用锁会检查旧锁，必须先取lease再创建旧锁，避免自己阻塞自己。
            lease = native_operations.acquire(path, 'legacy_cli_analysis')
        except native_operations.NativeOperationBusy as exc:
            state = _base(path, 'native_solver_busy', str(exc))
            _save(state_path, state)
            return state
        token = uuid4().hex
        lock_path = adapter.ROOT / 'analysis-backend.lock'
        record = {'token': token, 'lock_path': lock_path, 'native_operation_lease': lease,
                  'timed_out': False, 'termination_requested': False, 'kill_requested': False}
        state = _base(path, 'native_solver_running', '已启动安装者配置的本地CLI；尚未确认输出或应力结果。')
        log = None
        try:
            try:
                lock_fd = os.open(lock_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                # 获取lease之后仍可能遇到其他旧版进程；仅释放新取的自有lease。
                native_operations.release(lease)
                state = _base(path, 'native_solver_busy',
                              '本项目已有原生求解锁；需等待现有任务结束。未知锁需人工核对，不能强行抢锁。')
                _save(state_path, state)
                return state
            with os.fdopen(lock_fd, 'w', encoding='utf-8') as lock:
                json.dump({'token': token, 'job': str(path), 'created_at': _utc()}, lock, ensure_ascii=False)
            output_baseline = {name: _fingerprint(path / name, path) for name in _OUTPUT_NAMES}
            started_ns = time.time_ns()
            state.update({'run_token': token, 'command': argv, 'pid': None,
                          'started_at': _utc(started_ns / 1e9), 'started_epoch_ns': started_ns,
                          'timeout_seconds': timeout, 'output_baseline': output_baseline,
                          'input_fingerprint': _input_fingerprint(path),
                          'backend_verified': settings.get('backend_verified') is True,
                          'backend_verification_source': '安装者声明；本模块不把该标记作为求解验证证据',
                          'log': str(path / 'native-solver.log'), 'exit_code': None})
            record['started_monotonic'] = time.monotonic()
            log_path = path / 'native-solver.log'
            if log_path.is_symlink():
                raise ValueError('求解日志不能为符号链接。')
            log = log_path.open('ab', buffering=0)
            log.write((json.dumps({'run_token': token, 'started_at': state['started_at'], 'command': argv}, ensure_ascii=False) + '\n').encode('utf-8'))
            kwargs = {'cwd': str(path), 'shell': False, 'stdin': subprocess.DEVNULL,
                      'stdout': log, 'stderr': subprocess.STDOUT}
            if os.name == 'nt':
                startup = subprocess.STARTUPINFO()
                startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                startup.wShowWindow = subprocess.SW_HIDE
                kwargs.update({'startupinfo': startup, 'creationflags': subprocess.CREATE_NO_WINDOW})
            _save(state_path, state)
            process = subprocess.Popen(argv, **kwargs)
            record.update({'process': process, 'log': log})
            _RUNNING[str(path)] = record
            state['pid'] = process.pid
            _save(state_path, state)
            return state
        except Exception as exc:
            # 如果进程已成功启动但持久化失败，仍保留句柄与锁，不在异常路径抢锁再启动。
            if str(path) in _RUNNING:
                state['status'] = 'native_solver_indeterminate'
                state['message'] = 'CLI已启动但状态持久化异常，需核对日志：' + str(exc)
                return state
            if log is not None:
                log.close()
            _release_lock(record)
            state.update({'status': 'native_solver_launch_failed', 'message': str(exc)})
            _save(state_path, state)
            return state


def poll_analysis(job):
    """轮询自有进程及新输出；退出码0和文件存在本身都不能当作应力验证通过。"""
    path = adapter.job_path(job)
    state_path = path / 'analysis-process.json'
    with _MUTEX:
        if not state_path.exists():
            return _base(path, 'native_solver_not_started', '此任务没有后台原生求解记录。')
        state = _read(state_path)
        record = _RUNNING.get(str(path))
        if record is None:
            active_unknown = state.get('status') in _LIVE_STATUSES
            if state.get('status') == 'native_solver_timeout' and state.get('process_still_running') is False:
                active_unknown = False
            if active_unknown:
                state.update({'status': 'native_solver_indeterminate', 'updated_at': _utc(),
                              'message': '缺少本服务持有的进程句柄，无法确认退出码或终止旧PID；可能发生过服务重启。',
                              'output_evidence': _evidence(path, state), 'native_output_ready': False,
                              'stress_analysis_verified': False, 'ready_for_engineering_use': False})
                _save(state_path, state)
            elif state.get('native_output_ready') is True:
                # 输出被删除或替换后，不继续重用先前的ready状态。
                current = _evidence(path, state)
                recorded = state.get('output_evidence', {}).get('files', {})
                unchanged = all(current['files'][name].get('sha256') == recorded.get(name, {}).get('sha256')
                                for name in _OUTPUT_NAMES)
                if not current['all_fresh'] or not unchanged:
                    state.update({'status': 'native_solver_outputs_changed', 'updated_at': _utc(),
                                  'message': '已验证的新输出后来被删除或替换，先前ready记录不能代表当前文件。',
                                  'output_evidence': current, 'native_output_ready': False,
                                  'stress_analysis_verified': False, 'ready_for_engineering_use': False})
                    _save(state_path, state)
            return state
        process = record['process']
        state['pid'] = process.pid
        code = process.poll()
        if code is None:
            elapsed = time.monotonic() - record['started_monotonic']
            state.update({'elapsed_seconds': round(elapsed, 3), 'updated_at': _utc(), 'exit_code': None})
            if elapsed >= state['timeout_seconds']:
                record['timed_out'] = True
                state.update({'status': 'native_solver_timeout', 'message': '原生求解超过安装者配置的时限；只终止本服务登记的进程实例。',
                              'native_output_ready': False, 'process_still_running': True})
                try:
                    if not record['termination_requested']:
                        process.terminate()
                        record['termination_requested'] = True
                        record['terminated_at_monotonic'] = time.monotonic()
                    elif not record['kill_requested'] and time.monotonic() - record['terminated_at_monotonic'] >= 2:
                        process.kill()
                        record['kill_requested'] = True
                except OSError as exc:
                    state['termination_error'] = str(exc)
            _save(state_path, state)
            return state
        try:
            evidence = _evidence(path, state)
        except BaseException:
            # 自有句柄已确认退出；输出读取失败也不能遗留自有运行锁。
            try:
                record['log'].close()
            finally:
                _release_lock(record)
                _RUNNING.pop(str(path), None)
            raise
        state.update({'exit_code': code, 'finished_at': _utc(), 'process_still_running': False,
                      'output_evidence': evidence})
        if record['timed_out']:
            state.update({'status': 'native_solver_timeout', 'native_output_ready': False,
                          'message': '任务已因超时结束，不能把可能残留的输出当作完整结果。'})
        elif code != 0:
            state.update({'status': 'native_solver_failed', 'native_output_ready': False,
                          'message': f'原生CLI退出码为{code}，请检查native-solver.log。'})
        elif not evidence['all_fresh']:
            state.update({'status': 'native_solver_missing_outputs', 'native_output_ready': False,
                          'message': 'CLI已退出0，但缺少本次新生成的完整MODEL.NTXT与MODEL.OUT，不能标记已得到原生结果。'})
        else:
            state.update({'status': 'native_output_ready', 'native_output_ready': True,
                          'message': 'CLI退出0并生成两份新鲜输出；仍需解析输入回显、工况、Warnings及应力结果，尚未判定工程合格。'})
        return _finish(path, state, record)
