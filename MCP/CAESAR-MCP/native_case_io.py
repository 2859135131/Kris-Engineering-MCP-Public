"""只读回显当前已保存工况；不展开模型、不做前处理、不创建计算修订或求解。"""

from contextlib import ExitStack
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import struct
import threading
from uuid import uuid4

import adapter
from model_import import _read_lease
import native_geometry
import native_job_context
import native_load_cases
import native_operations
import native_preparation

SCHEMA = 'caesar-native-case-read/1'
PREPROCESS_FILES = ('MODEL._B', 'MODEL._C', 'MODEL._E', 'MODEL._M', 'MODEL._N',
                    'MODEL._R', 'MODEL.BND', 'MODEL.OTL')
_PREPARED_INPUTS = ('cards.json', 'model.cii', 'model.json', 'document.json', 'upstream.json',
                    'source.pdf', 'source.txt', 'installer-config-snapshot.json')
_HELD_GUARDS = {}
_RECOVERY = {}
_MUTEX = threading.RLock()


class _UnconfirmedProcess(RuntimeError):
    def __init__(self, stage, process):
        self.stage, self.process = stage, process
        super().__init__(stage + '进程树退出未确认，保留锁、作业定位事务和源保护。')


def _utc():
    return datetime.now(timezone.utc).isoformat()


def _regular(path, job=None):
    if any(part.is_symlink() or part.is_junction() for part in (path, *path.parents)):
        raise ValueError('只读工况路径不能经过链接：' + str(path))
    if not path.is_file() or (job is not None and path.resolve().parent != job):
        raise ValueError('缺少当前job的常规文件：' + str(path))
    return path


def _fingerprint(path):
    if not path.exists() and not path.is_symlink():
        return {'exists': False}
    _regular(path)
    before = path.stat()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError('取证时文件发生变化：' + str(path))
    return {'exists': True, 'sha256': digest, 'bytes': before.st_size, 'mtime_ns': before.st_mtime_ns}


def _save(path, value):
    if path.is_symlink() or path.is_junction():
        raise ValueError('审计JSON不能覆盖链接。')
    temporary = path.with_name(path.name + '.' + uuid4().hex + '.tmp')
    with temporary.open('x', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')
    temporary.replace(path)


def _existing_native(path):
    return {file.name: _fingerprint(file) for file in path.iterdir()
            if file.name.casefold().startswith('model.')}


def _preflight(path):
    required = ('MODEL._A', 'MODEL._J', *PREPROCESS_FILES)
    for name in required:
        file = _regular(path / name, path)
        if not 0 < file.stat().st_size <= native_geometry.MAX_BYTES:
            raise ValueError('当前原生输入为空或超过64MiB：' + name)
    with (path / 'MODEL._A').open('rb') as stream:
        if stream.read(32) != native_geometry.SIGNATURE:
            raise ValueError('当前_A不是已适配的CAESAR II 2019/11输入。')
    with (path / 'MODEL._J').open('rb') as stream:
        header = stream.read(7)
    if len(header) != 7 or header[:3] != b'VER' or struct.unpack_from('<f', header, 3)[0] != 11.:
        raise ValueError('当前_J没有已核实的VER/11持久工况文件头。')
    protected = [_regular(file, path) for file in path.iterdir()
                 if file.name.casefold().startswith('model.')]
    if (path / 'CONTROLU').exists() or (path / 'CONTROLU').is_symlink():
        protected.append(_regular(path / 'CONTROLU', path))
    for name in _PREPARED_INPUTS:
        file = path / name
        if (file.exists() or file.is_symlink()) and file not in protected:
            protected.append(_regular(file, path))
    cfg = Path(os.environ.get('PROGRAMDATA', r'C:\ProgramData')) / 'Intergraph CAS/CAESAR II/11.00/System/Caesar.cfg'
    if cfg.exists() or cfg.is_symlink():
        protected.append(_regular(cfg))
    return protected, cfg


def _create_read_view(source, token):
    """同job内部的读回视图：源保持拒写，厂商可按其要求以读写模式打开副本。"""
    base = source / 'readback'
    for part in (base, *base.parents):
        if part.is_symlink() or part.is_junction():
            raise ValueError('只读视图目录不能经过链接。')
    base.mkdir(exist_ok=True)
    view = base / token
    view.mkdir()
    copied = {}
    names = ('cards.json', 'model.cii', 'MODEL._A', 'MODEL._J', *PREPROCESS_FILES, 'MODEL.c2db')
    for name in names:
        file = source / name
        if not file.exists() and not file.is_symlink():
            continue
        raw = _regular(file, source).read_bytes()
        with (view / name).open('xb') as output:
            output.write(raw)
        copied[name] = hashlib.sha256(raw).hexdigest()
    control = native_preparation.write_initial_controlu(view)
    return view, {'job': str(view), 'source_job': str(source), 'copied_files': copied,
                  'controlu': control, 'calculation_revision_created': False,
                  'note': '仅用于读取已保存_J的同job内部视图，不复制_P或任何旧求解结果。'}


def _require_exit(process, stage):
    if (not isinstance(process, dict) or process.get('process_tree_exit_confirmed') is not True
            or type(process.get('owned_processes_remaining')) is not int or process['owned_processes_remaining'] != 0):
        raise _UnconfirmedProcess(stage, process if isinstance(process, dict) else {})


def _invoke(stage, callback):
    try:
        return callback()
    except BaseException as exc:
        process = getattr(exc, 'process', None)
        exc.native_case_stage = stage
        _require_exit(process, stage)
        raise


def _input_fingerprint(path):
    names = ('cards.json', 'model.cii', 'MODEL._A', 'MODEL._J')
    return {name: _fingerprint(path / name)['sha256'] for name in names if (path / name).is_file()}


def read_load_cases(job):
    """在当前已展开、已预处理job中独立read，CAS恢复后返回全部20字段及规范化身份。"""
    path = adapter.job_path(job)
    state = {'schema': SCHEMA, 'job': str(path), 'requested_job': str(job), 'read_id': uuid4().hex,
             'status': 'native_case_read_not_started', 'success': False, 'readback_verified': False,
             'format_verified': False, 'persisted_readback_verified': False,
             'analysis_complete': False, 'native_output_ready': False, 'stress_analysis_verified': False,
             'ready_for_engineering_use': False, 'solver_invoked': False, 'ui_input_used': False,
             'cases': [], 'normalized_cases': [], 'created_at': _utc(), 'stages': []}
    try:
        lease = native_operations.acquire(str(path), 'read_load_cases')
    except native_operations.NativeOperationBusy as exc:
        return {**state, 'status': 'native_case_read_busy', 'message': str(exc), 'lock': exc.lock_path}
    stack, transaction, activation_failed = ExitStack(), None, False
    view = None
    retain, protected, persistence_errors = False, [], []
    audit = path / ('native-case-read-' + state['read_id'] + '.json')
    context_file = audit.with_suffix('.context.json')
    state.update(audit_file=str(audit), context_file=str(context_file), lease=lease)
    try:
        protected, cfg = _preflight(path)
        stack.enter_context(_read_lease(protected))
        # 拒写句柄必须覆盖前置核验、编译、原生read及定位恢复全过程。
        _preflight(path)
        state['protected_before'] = {str(file): _fingerprint(file) for file in protected}
        state['native_files_before'] = _existing_native(path)
        state['global_cfg_before'] = _fingerprint(cfg)
        state['source_controlu_before'] = _fingerprint(path / 'CONTROLU')
        state['input_fingerprint'] = _input_fingerprint(path)
        profile = native_load_cases.verify_profile()
        state['native_profile'] = profile
        if not isinstance(profile, dict) or profile.get('verified') is not True:
            raise ValueError('当前安装未匹配已验证的2019工况读回profile。')
        view, state['read_view'] = _create_read_view(path, lease['token'])
        state['reader_job'] = str(view)
        state['view_input_fingerprint_before'] = _input_fingerprint(view)
        if state['view_input_fingerprint_before'] != state['input_fingerprint']:
            raise ValueError('只读视图与冻结源的_A/_J及准备输入指纹不同。')
        state['controlu_before'] = _fingerprint(view / 'CONTROLU')
        state['status'] = 'native_case_read_building'
        _save(audit, state)
        build = _invoke('build_worker', lambda: native_load_cases.build_worker(view))
        if not isinstance(build, dict):
            raise _UnconfirmedProcess('build_worker', {})
        _require_exit(build.get('process'), 'build_worker')
        state['bridge_build'] = build
        try:
            transaction = native_job_context.activate(view, lease)
        except native_job_context.NativeJobContextError as exc:
            transaction, activation_failed = exc.transaction, True
            retain = bool(exc.manual_recovery_required)
            _save(context_file, transaction)
            raise
        except BaseException:
            # 激活异常没有事务凭证，无法推断注册表是否已经写入。
            retain = True
            state['context_activation_state_unknown'] = True
            raise
        if not isinstance(transaction, dict) or transaction.get('status') != 'active':
            retain = True
            raise ValueError('作业定位没有返回明确active事务。')
        # 两个定位原值及六字段锁凭证必须先落盘，才能启动厂商read。
        _save(context_file, transaction)
        state.update(status='native_case_read_running', context_transaction=transaction)
        _save(audit, state)
        record = _invoke('read_load_cases', lambda: native_load_cases.run_worker(view, lease, 'read', build=build))
        if not isinstance(record, dict):
            raise _UnconfirmedProcess('read_load_cases', {})
        state['stages'].append({'stage': 'read_load_cases', **record})
        _require_exit(record.get('process'), 'read_load_cases')
        result = record.get('result')
        if (record.get('success') is not True or not isinstance(result, dict)
                or result.get('schema') != native_load_cases.RESULT_SCHEMA
                or result.get('status') != 'native_load_cases_read' or result.get('operation') != 'read'
                or result.get('persisted_readback_verified') is not True or result.get('format_verified') is not True
                or result.get('solver_invoked') is not False):
            raise ValueError('独立worker未完成已保存_J的只读回显。')
        rows = result.get('cases')
        canonical = native_load_cases.normalize_readback(rows)
        state.update(cases=rows, normalized_cases=canonical, status='native_case_read_completed',
                     reader_version='CAESAR II 2019/11.0.0.4800 public SLCE property reader',
                     worker_request=record.get('request'), worker_result=record.get('result_file'),
                     worker_result_sha256=record.get('result_sha256'))
    except BaseException as exc:
        if isinstance(exc, _UnconfirmedProcess):
            retain = True
            state['unconfirmed_process'] = {'stage': exc.stage, 'process': exc.process}
        elif isinstance(getattr(exc, 'process', None), dict):
            state['failed_stage'] = {'stage': getattr(exc, 'native_case_stage', 'worker'), 'process': exc.process}
        manual = retain and (activation_failed or state.get('context_activation_state_unknown'))
        state.update(status='native_case_read_manual_recovery_required' if manual else
                     'native_case_read_indeterminate' if retain else 'native_case_read_failed',
                     message=str(exc), error=repr(exc))
    finally:
        if transaction is not None:
            if activation_failed:
                state['job_context_restored'] = not retain
            elif not retain:
                try:
                    transaction = native_job_context.restore(transaction)
                    state['job_context_restored'] = (isinstance(transaction, dict)
                        and transaction.get('status') == 'restored' and transaction.get('manual_recovery_required') is not True)
                except BaseException as exc:
                    state['job_context_restored'] = False
                    state['context_restore_error'] = repr(exc)
                if state['job_context_restored'] is not True:
                    retain = True
                    state.update(status='native_case_read_manual_recovery_required',
                                 message='作业定位未确认恢复，保留锁、事务和源拒写句柄。')
            else:
                state['job_context_restored'] = False
            state['context_transaction'] = transaction
            try:
                _save(context_file, transaction)
            except BaseException as exc:
                persistence_errors.append({'file': str(context_file), 'error': repr(exc)})
        else:
            state['job_context_restored'] = not state.get('context_activation_state_unknown', False)
        if 'protected_before' in state:
            try:
                state['protected_after'] = {str(file): _fingerprint(file) for file in protected}
                state['native_files_after'] = _existing_native(path)
                state['global_cfg_after'] = _fingerprint(cfg)
                state['input_fingerprint_after'] = _input_fingerprint(path)
                state['source_files_unchanged'] = (state['protected_before'] == state['protected_after']
                    and state['native_files_before'] == state['native_files_after']
                    and state['global_cfg_before'] == state['global_cfg_after']
                    and state['input_fingerprint'] == state['input_fingerprint_after'])
                state['source_controlu_after'] = _fingerprint(path / 'CONTROLU')
                view_matches = True
                if view is not None:
                    state['view_input_fingerprint_after'] = _input_fingerprint(view)
                    view_matches = (state['view_input_fingerprint_before'] == state['view_input_fingerprint_after']
                                    == state['input_fingerprint_after'])
                    if (view / 'MODEL._P').exists() or (view / 'MODEL._P').is_symlink():
                        view_matches = False
                    state['view_inputs_match_source'] = view_matches
                    state['controlu_after'] = _fingerprint(view / 'CONTROLU')
                    state['controlu_changed'] = state['controlu_before'] != state['controlu_after']
                    state['controlu_scope'] = '同job只读视图的运行控制工件；原生Init/read可更新，不改源job的CONTROLU。'
                state['input_files_unchanged'] = state['source_files_unchanged'] and view_matches
            except BaseException as exc:
                state['input_files_unchanged'] = False
                state['input_audit_error'] = repr(exc)
            if state['input_files_unchanged'] is not True:
                state.update(status='native_case_read_indeterminate' if retain else 'native_case_read_input_changed',
                             message='物理输入、预处理输入、已有结果或全局CFG未通过前后指纹核对。')
        if persistence_errors:
            state['evidence_persistence_errors'] = persistence_errors
            if state['status'] == 'native_case_read_completed':
                state['status'] = 'native_case_read_evidence_persistence_failed'
        verified = (state['status'] == 'native_case_read_completed' and state.get('input_files_unchanged') is True
                    and state.get('job_context_restored') is True and not retain)
        state.update(success=verified, readback_verified=verified, format_verified=verified,
                     persisted_readback_verified=verified, finished_at=_utc(),
                     lock_retained=retain, source_guards_retained=retain)
        if verified:
            state['message'] = '已只读回显当前已保存工况的全部20字段，并核对输入未变、定位已还原；未运行求解。'
            state['readback_evidence'] = {'schema': 'caesar-native-load-cases/1', 'job': str(path),
                'input_fingerprint': state['input_fingerprint'], 'format_verified': True,
                'reader_version': state['reader_version'], 'unknown_fields': [],
                'cases': state['normalized_cases'], 'raw_cases': state['cases'],
                'reader_job': state.get('reader_job'), 'source_and_view_input_fingerprints_match': True,
                'readback_scope': 'existing_native_J_read_only', 'worker_request': state.get('worker_request'),
                'worker_result': state.get('worker_result'), 'worker_result_sha256': state.get('worker_result_sha256'),
                'vendor_supported_sdk_claim': False}
        if retain:
            state['context_recovery_transaction'] = transaction
        try:
            _save(audit, state)
        except BaseException as exc:
            state.update(audit_persistence_error=repr(exc), success=False, readback_verified=False,
                         format_verified=False, persisted_readback_verified=False)
            if state['status'] == 'native_case_read_completed':
                state['status'] = 'native_case_read_evidence_persistence_failed'
        finally:
            if retain:
                with _MUTEX:
                    _HELD_GUARDS[lease['token']] = stack
                    _RECOVERY[lease['token']] = state
            else:
                try:
                    stack.close()
                finally:
                    native_operations.release(lease)
    return state
