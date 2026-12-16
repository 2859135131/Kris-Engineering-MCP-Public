"""独立管道输入检查与原生诊断采集；不写工况、不启动求解、不操作既有窗口。"""

from contextlib import ExitStack
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import math
import os
from pathlib import Path
import re
import threading
from uuid import uuid4

import adapter
from model_import import _read_lease
import native_job_context as context
import native_load_cases as bridge
import native_operations as operations
import native_preparation as preparation
from native_check_report import MAX_REPORT_BYTES, parse_report
from native_process import run_stage

SCHEMA = 'caesar-native-model-check/1'
STATE_FILE = 'native-model-check.json'
ENGINE_SHA256 = '2c897cd315308821d61c0297f894afa97d6456704285dc088c6baeeab7248e76'
_RUNNING, _RECOVERY, _HELD = {}, {}, {}
_MUTEX = threading.RLock()


def _utc():
    return datetime.now(timezone.utc).isoformat()


def _regular(path, parent=None):
    path = Path(path)
    bridge._no_links(path)
    if not path.is_file() or (parent is not None and path.resolve().parent != parent):
        raise ValueError('检查输入/报告必须是约定目录内的常规文件：' + str(path))
    return path


def _fp(path):
    _regular(path)
    before = path.stat()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError('文件取证期间发生变化：' + str(path))
    return {'sha256': digest, 'bytes': before.st_size, 'mtime_ns': before.st_mtime_ns}


def _save(path, value):
    bridge._no_links(path)
    temporary = path.with_name(path.name + '.' + uuid4().hex + '.tmp')
    bridge._write_new(temporary, value)
    temporary.replace(path)


def _persist(job, state):
    _save(Path(state['audit_file']), state)
    _save(job / STATE_FILE, state)


def _source_inputs(job):
    inputs = [_regular(job / name, job) for name in ('cards.json', 'model.cii')]
    native = job / 'MODEL._A'
    bridge._no_links(native)
    if not native.exists():
        native = job / 'model.C2'
    inputs.append(_regular(native, job))
    if native.suffix.upper() == '._A':
        database = job / 'MODEL.c2db'
        bridge._no_links(database)
        if database.exists():
            inputs.append(_regular(database, job))
    return inputs


def _response(state, offset=0, limit=50):
    result = deepcopy(state)
    report = result.get('report')
    if report:
        messages = report['messages']
        report.update(messages=messages[offset:offset + limit], offset=offset,
                      next_offset=offset + limit if offset + limit < len(messages) else None)
        for message in report['messages']:
            if len(message['text']) > 4000:
                message['text'] = message['text'][:4000]
                message['text_truncated'] = True
        # 未解析内容完整保存在审计JSON，协议响应保持有界。
        report['unparsed_line_count'] = len(report['unparsed_lines'])
        report['unparsed_lines'] = report['unparsed_lines'][:12]
        for line in report['unparsed_lines']:
            line['text'] = line['text'][:4000]
    return result


def _read_report(path):
    _regular(path)
    if not 0 < path.stat().st_size <= MAX_REPORT_BYTES:
        raise ValueError('诊断报告为空或超过16MiB，不能解释为零错误。')
    before = _fp(path)
    parsed = parse_report(path.read_bytes())
    if _fp(path) != before:
        raise ValueError('诊断报告读取期间改变。')
    return parsed, before


def _base(job, mode):
    return {'schema': SCHEMA, 'job': str(job), 'mode': mode, 'check_id': uuid4().hex,
            'status': 'native_model_check_starting', 'started_at': _utc(),
            'success': False, 'completed': False, 'native_error_check_verified': False,
            'zero_errors_verified': False, 'analysis_complete': False, 'solver_invoked': False,
            'stress_analysis_verified': False, 'ready_for_engineering_use': False,
            'ui_input_used': False, 'report': None, 'errors': None, 'warnings': None, 'notes': None}


def check_model(job, mode='run', timeout_seconds=60, report_path=None):
    """run异步检查副本；read_existing只读报告且不把历史报告当成本次检查。"""
    path = adapter.job_path(job)
    state = _base(path, mode)
    if mode not in ('run', 'read_existing'):
        raise ValueError('mode只支持run或read_existing。')
    if (isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds) or not 1 <= timeout_seconds <= 120):
        raise ValueError('检查超时必须为1..120秒。')
    if report_path is not None and mode != 'read_existing':
        raise ValueError('run不能使用已有或外部WRN冒充新报告。')
    inputs = _source_inputs(path)
    if mode == 'run':
        access = context.check_access()
        state['job_context_access'] = access
        if access.get('available') is not True:
            return {**state, 'status': 'native_model_check_access_denied',
                    'message': access.get('message', access.get('error', '当前环境无法切换作业定位。')),
                    'failure_kind': access['status'], 'retryable_without_environment_change': False}
        engine = _regular(adapter.INSTALL / 'PIERCK.EXE')
        if _fp(engine)['sha256'] != ENGINE_SHA256:
            return {**state, 'status': 'native_model_check_unsupported_engine',
                    'message': 'PIERCK不是已核实的2019构建，未启动程序。'}
        state['engine'] = {'path': str(engine), 'sha256': ENGINE_SHA256}
    try:
        lease = operations.acquire(path, 'native_model_check')
    except operations.NativeOperationBusy as exc:
        return {**state, 'status': 'native_model_check_busy', 'message': str(exc), 'lock': exc.lock_path}
    handed_off = False
    try:
        folder = path / 'model-checks' / state['check_id']
        bridge._no_links(folder)
        folder.mkdir(parents=True)
        bridge._no_links(folder)
        state.update(audit_file=str(folder / 'check.json'), operation_directory=str(folder))
        _persist(path, state)
        if mode == 'read_existing':
            report = Path(report_path).expanduser() if report_path is not None else path / 'MODEL.WRN'
            if not report.is_absolute() or report.suffix.upper() != '.WRN':
                raise ValueError('已有报告必须为绝对路径的.WRN常规文件。')
            with _read_lease([*inputs, _regular(report)]):
                before = {str(p): _fp(p) for p in inputs}
                state['report'], state['report_file'] = _read_report(report)
                state['report_file']['path'] = str(report)
                state['input_fingerprint'] = {p.name: before[str(p)]['sha256'] for p in inputs}
                state['report_input_binding'] = 'generation_input_not_proven'
                state['input_files_unchanged'] = before == {str(p): _fp(p) for p in inputs}
                state.update(errors=state['report']['reported_counts']['error'],
                             warnings=state['report']['reported_counts']['warning'],
                             notes=state['report']['reported_counts']['note'])
                state['report_freshness'] = ('older_than_input' if state['report_file']['mtime_ns']
                                             < max(p['mtime_ns'] for p in before.values()) else 'timestamp_only')
                state.update(status='native_model_check_existing_report_read',
                             success=state['input_files_unchanged'], completed=False,
                             message='已读取已有报告；计数只表示报告中的消息，未启动本次检查，未证明报告生成时使用了当前输入。')
            state['finished_at'] = _utc()
            _persist(path, state)
            return _response(state)
        worker = threading.Thread(target=_execute, args=(path, state, inputs, lease, timeout_seconds),
                                  daemon=True, name='caesar-check-' + state['check_id'][:8])
        with _MUTEX:
            _RUNNING[(str(path), state['check_id'])] = worker
        # 返回快照，不让运行线程改写本次协议响应。
        result = _response(state)
        try:
            worker.start()
            handed_off = True
        except BaseException:
            handed_off = worker.ident is not None or worker.is_alive()
            if not handed_off:
                raise
        return result
    except Exception as exc:
        state.update(status='native_model_check_failed', message=str(exc), error=repr(exc), finished_at=_utc())
        if state.get('audit_file'):
            _persist(path, state)
        return _response(state)
    finally:
        if not handed_off:
            operations.release(lease)


def _execute(job, state, inputs, lease, timeout):
    stack, transaction, retain = ExitStack(), None, False
    protected = list(inputs)
    cfg = Path(os.environ.get('PROGRAMDATA', r'C:\ProgramData')) / 'Intergraph CAS/CAESAR II/11.00/System/Caesar.cfg'
    state = deepcopy(state)
    try:
        protected.append(_regular(Path(state['engine']['path'])))
        if cfg.exists():
            protected.append(_regular(cfg))
        stack.enter_context(_read_lease(protected))
        state['protected_before'] = {str(p): _fp(p) for p in protected}
        if state['protected_before'][state['engine']['path']]['sha256'] != ENGINE_SHA256:
            raise ValueError('检查前PIERCK指纹已变化，未启动程序。')
        state['input_fingerprint'] = {p.name: _fp(p)['sha256'] for p in inputs}
        view = Path(state['operation_directory']) / 'input'
        view.mkdir()
        for source in inputs:
            if source.stat().st_size > preparation.MAX_CONTAINER_BYTES:
                raise ValueError('原生检查输入超过128MiB。')
            preparation._write_new(view / source.name, source.read_bytes())
        preparation.unpack_native_model(view)
        state['view'] = str(view)
        view_inputs = {p.name: _fp(view / p.name)['sha256'] for p in inputs}
        view_inputs['MODEL._A'] = _fp(view / 'MODEL._A')['sha256']
        preparation.write_initial_controlu(view)
        temporary = view / 'temp'
        temporary.mkdir()
        try:
            transaction = context.activate(view, lease)
        except context.NativeJobContextError as exc:
            transaction = exc.transaction
            retain = bool(exc.manual_recovery_required)
            state['context_activation_failed'] = True
            state['failure_kind'] = transaction.get('failure_kind', 'job_context_activation_failed')
            raise
        except BaseException:
            retain = True
            state['context_activation_state_unknown'] = True
            raise
        state['job_context'] = transaction
        _save(Path(state['operation_directory']) / 'job-context.json', transaction)
        state['status'] = 'native_model_check_running'
        _persist(job, state)
        # 原生前处理不运行INCORE/OUTP01，不调用工况编辑器的ErrorCheck。
        try:
            process = run_stage([state['engine']['path'], '1'], cwd=view,
                                log=view / 'check.log', timeout_seconds=timeout, temp_directory=temporary)
        except BaseException as exc:
            process = getattr(exc, 'process', {'status': 'indeterminate', 'process_tree_exit_confirmed': False})
            state['process'] = process
            raise
        finally:
            if 'process' in locals():
                if not isinstance(process, dict):
                    process = {'status': 'indeterminate', 'process_tree_exit_confirmed': False}
                state['process'] = process
                retain = process.get('process_tree_exit_confirmed') is not True or process.get('owned_processes_remaining') != 0
        if retain:
            raise RuntimeError('原生检查进程树退出未确认，保留定位事务、双锁和源保护。')
        state['physical_input_unchanged'] = all(_fp(view / name)['sha256'] == digest for name, digest in view_inputs.items())
        if not state['physical_input_unchanged']:
            raise ValueError('检查副本的原生输入或卡片已变化，不能绑定诊断结果。')
        if process.get('status') != 'completed' or type(process.get('exit_code')) is not int or process['exit_code'] != 0:
            raise RuntimeError('原生检查未正常完成：' + str(process.get('status')))
        state['process_completed'] = True
        wrn = view / 'MODEL.WRN'
        if not wrn.exists():
            state.update(status='native_model_check_report_unavailable',
                         message='原生前处理已退出，但未输出新的MODEL.WRN；不能据退出码或中间文件判为零错误。可只读采集由CAESAR保存的报告。')
        else:
            state['report'], state['report_file'] = _read_report(wrn)
            state['report_file']['path'] = str(wrn)
            if state['report_file']['mtime_ns'] < process['started_epoch_ns']:
                raise ValueError('诊断报告早于本轮检查，不能复用。')
            state.update(errors=state['report']['reported_counts']['error'],
                         warnings=state['report']['reported_counts']['warning'], notes=state['report']['reported_counts']['note'],
                         status='native_model_check_reported', success=True, report_freshness='generated_this_run',
                         message='已采集本轮原生诊断；未核实完整总数时仍不能宣称零错误。')
    except BaseException as exc:
        state.update(status='native_model_check_indeterminate' if retain else 'native_model_check_failed',
                     success=False, message=str(exc), error=repr(exc))
    finally:
        if transaction is not None and not retain:
            if state.get('context_activation_failed'):
                state['job_context_restored'] = not transaction.get('manual_recovery_required', False)
            else:
                try:
                    transaction = context.restore(transaction)
                    state['job_context_restored'] = transaction.get('status') == 'restored' and not transaction.get('manual_recovery_required')
                except BaseException as exc:
                    state['context_restore_error'] = repr(exc)
                    state['job_context_restored'] = False
                retain = not state['job_context_restored']
            state['job_context'] = transaction
        if state.get('protected_before'):
            try:
                state['protected_after'] = {str(p): _fp(p) for p in protected}
                state['input_files_unchanged'] = state['protected_before'] == state['protected_after']
            except BaseException as exc:
                state.update(input_files_unchanged=False, input_audit_error=repr(exc))
        verified = (state['status'] == 'native_model_check_reported' and not retain
                    and state.get('job_context_restored') is True and state.get('input_files_unchanged') is True
                    and state.get('report', {}).get('totals_verified') is True)
        state.update(completed=verified, native_error_check_verified=verified,
                     zero_errors_verified=verified and state.get('errors') == 0,
                     finished_at=_utc(), lock_retained=retain, source_guards_retained=retain)
        if retain or (state.get('protected_before') and state.get('input_files_unchanged') is not True):
            state.update(success=False, completed=False, native_error_check_verified=False, zero_errors_verified=False,
                         status='native_model_check_indeterminate' if retain else 'native_model_check_input_changed')
        try:
            _persist(job, state)
        except BaseException as exc:
            state.update(status='native_model_check_evidence_failed', success=False, completed=False,
                         native_error_check_verified=False, zero_errors_verified=False, persistence_error=repr(exc))
            with _MUTEX:
                _RECOVERY[(str(job), state['check_id'])] = deepcopy(state)
        finally:
            if retain:
                with _MUTEX:
                    _HELD[(str(job), state['check_id'])] = (stack, lease)
                    _RECOVERY[(str(job), state['check_id'])] = deepcopy(state)
            else:
                try:
                    stack.close()
                finally:
                    operations.release(lease)
            with _MUTEX:
                _RUNNING.pop((str(job), state['check_id']), None)


def get_status(job, check_id=None, offset=0, limit=50):
    """只读状态和分页消息；不重试、不根据旧PID接管进程或删除锁。"""
    path = adapter.job_path(job)
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 500:
        raise ValueError('offset须为非负整数，limit须为1..500整数。')
    if check_id is None:
        latest = bridge._json(_regular(path / STATE_FILE, path))
        check_id = latest.get('check_id')
    if not isinstance(check_id, str) or re.fullmatch('[a-f0-9]{32}', check_id) is None:
        raise ValueError('检查编号必须为工具返回的32位十六进制check_id。')
    key = (str(path), check_id)
    with _MUTEX:
        state = deepcopy(_RECOVERY.get(key))
        worker = _RUNNING.get(key)
    if state is None:
        state = bridge._json(_regular(path / 'model-checks' / check_id / 'check.json'))
    if state.get('schema') != SCHEMA or state.get('job') != str(path) or state.get('check_id') != check_id:
        raise ValueError('检查状态与当前任务或检查编号不匹配。')
    if state['status'] in ('native_model_check_starting', 'native_model_check_running') and not (worker and worker.is_alive()):
        state.update(status='native_model_check_indeterminate', success=False, completed=False,
                     native_error_check_verified=False, zero_errors_verified=False,
                     message='本服务未持有该运行线程，不能把旧运行视为已完成；请核对实际进程和定位事务。')
    if state.get('input_fingerprint'):
        try:
            current = {p.name: _fp(p)['sha256'] for p in _source_inputs(path)}
            state['input_matches_check'] = current == state['input_fingerprint']
        except (OSError, ValueError) as exc:
            state.update(input_matches_check=False, current_input_error=str(exc))
        if not state['input_matches_check']:
            state.update(success=False, completed=False, native_error_check_verified=False, zero_errors_verified=False)
            if state['status'] in ('native_model_check_reported', 'native_model_check_existing_report_read',
                                   'native_model_check_report_unavailable'):
                state.update(status='native_model_check_stale',
                             message='当前模型输入已变化，以下诊断仅为该次历史记录；需要重新检查。')
    return _response(state, offset, limit)
