"""从已有原生_P导出结果；只调用固定版本DLL，不启动求解或界面操作。"""

from contextlib import ExitStack
from pathlib import Path
import os
import re
import threading
from uuid import uuid4

import adapter
from model_import import _read_lease
from native_case_io import (_fingerprint, _regular, _save, _existing_native,
                            _utc, _require_exit, _UnconfirmedProcess)
import native_job_context
import native_load_cases
import native_operations
import native_preparation
from native_process import run_stage
from native_xml_results import load_native_xml_results

SCHEMA = 'caesar-native-xml-export/1'
REQUEST_SCHEMA = 'caesar-native-xml-export-request/1'
RESULT_SCHEMA = 'caesar-native-xml-export-worker/1'
DLL_SHA = '4344c48dbce6344db663cb65db4e783f47546d48481d1f02912637fb156b51b3'
SOURCE = Path(__file__).resolve().parent / 'native_bridge/xml_export_worker.cs'
MAX_BYTES = 64 * 1024 * 1024
COPY_NAMES = ('MODEL._P', 'MODEL._A', 'MODEL._J', 'MODEL.c2db', 'MODEL.NTXT', 'MODEL.WRN', 'cards.json')
_HELD_GUARDS, _RECOVERY = {}, {}
_MUTEX = threading.RLock()


def _configuration(job):
    """使用原作业CFG优先级；单位文件必须是原CFG明确指定的常规文件。"""
    system = Path(os.environ.get('PROGRAMDATA', r'C:\ProgramData')) / 'Intergraph CAS/CAESAR II/11.00/System'
    cfg = job / 'caesar.cfg'
    if not cfg.exists() and not cfg.is_symlink():
        cfg = system / 'Caesar.cfg'
    _regular(cfg)
    data = cfg.read_bytes()
    if len(data) > 1024 * 1024:
        raise ValueError('CFG超过1MiB上限。')
    names = re.findall(rb'^\s*UNITS_FILE_NAME\s*=\s*([^\s]+)', data, flags=re.M | re.I)
    if len(names) != 1:
        raise ValueError('CFG必须恰好包含一个UNITS_FILE_NAME，不能猜测单位。')
    name = names[0].decode('ascii')
    if not re.fullmatch(r'[A-Za-z0-9_-]+\.FIL', name, re.I):
        raise ValueError('CFG单位文件必须是安全的.FIL文件名。')
    candidates = (job / name, cfg.parent / name, system / name)
    units = next((file for file in candidates if file.exists() or file.is_symlink()), candidates[-1])
    _regular(units)
    return cfg, units


def _preflight(job):
    for name in ('MODEL._P', 'MODEL._A', 'MODEL._J'):
        file = _regular(job / name, job)
        if not 0 < file.stat().st_size <= MAX_BYTES:
            raise ValueError('原生文件为空或超过64MiB：' + name)
    cfg, units = _configuration(job)
    dll = _regular(Path(adapter.INSTALL) / 'StressIsoProject.dll')
    if _fingerprint(dll)['sha256'] != DLL_SHA:
        raise ValueError('StressIsoProject.dll不是已验证的2019/11.0.0.4800构建。')
    protected = [_regular(file, job) for file in job.iterdir()
                 if file.name.casefold().startswith('model.') or file.name.casefold() == 'controlu']
    for name in ('cards.json', 'document.json', 'model.json', 'upstream.json', 'source.pdf', 'source.txt'):
        if (job / name).exists() or (job / name).is_symlink():
            protected.append(_regular(job / name, job))
    return list(dict.fromkeys([*protected, cfg, units, dll])), cfg, units


def _copy_view(job, token, cfg, units):
    base = job / 'native-results'
    if any(part.is_symlink() or part.is_junction() for part in (base, *base.parents)):
        raise ValueError('导出视图不能经过链接。')
    base.mkdir(exist_ok=True)
    view = base / token
    view.mkdir()
    for name in COPY_NAMES:
        if (job / name).exists():
            with (view / name).open('xb') as stream:
                stream.write(_regular(job / name, job).read_bytes())
    for file, name in ((cfg, 'caesar.cfg'), (units, units.name)):
        with (view / name).open('xb') as stream:
            stream.write(file.read_bytes())
    native_preparation.write_initial_controlu(view)
    return view


def _hashes(view, units):
    names = (*COPY_NAMES, 'caesar.cfg', units.name)
    return {name: _fingerprint(view / name)['sha256'] for name in names if (view / name).is_file()}


def _build(view):
    # 自有worker按当前源码编译；启动器异常与启动前配置错误分开处理。
    source = _regular(SOURCE)
    framework = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Microsoft.NET/Framework/v4.0.30319'
    compiler = _regular(framework / 'csc.exe')
    reference = _regular(framework / 'System.Web.Extensions.dll')
    directory = view / 'worker-build'
    directory.mkdir()
    executable = directory / 'xml_export_worker.exe'
    with _read_lease([source, compiler, reference]):
        source_sha = _fingerprint(source)['sha256']
        try:
            process = run_stage([str(compiler), '/nologo', '/target:exe', '/platform:x86', '/optimize+',
                                 '/reference:' + str(reference), '/out:' + str(executable), str(source)],
                                cwd=directory, log=directory / 'compile.log', timeout_seconds=30)
        except BaseException as exc:
            raise _UnconfirmedProcess('build_xml_worker', {}) from exc
        _require_exit(process, 'build_xml_worker')
        if process.get('status') != 'completed' or process.get('exit_code') != 0:
            raise native_load_cases.NativeWorkerError('XML worker编译失败。', process)
        if _fingerprint(source)['sha256'] != source_sha:
            raise ValueError('编译期间源码指纹不同。')
        return {'source': str(source), 'source_sha256': source_sha, 'compiler': str(compiler),
                'compiler_sha256': _fingerprint(compiler)['sha256'], 'executable': str(_regular(executable)),
                'executable_sha256': _fingerprint(executable)['sha256'], 'process': process}


def _run(view, lease, context_file, cfg, units, build):
    request = view / 'request.json'
    output = view / 'worker-result.json'
    data = {'schema': REQUEST_SCHEMA, 'parent_root': str(Path(adapter.ROOT).resolve()),
            'job_directory': str(view), 'source_job': lease['job'], 'lease': lease,
            'context_file': str(context_file), 'install_directory': str(adapter.INSTALL),
            'input_sha256': _fingerprint(view / 'MODEL._P')['sha256'],
            'cfg_sha256': _fingerprint(view / 'caesar.cfg')['sha256'],
            'units_file': units.name, 'units_sha256': _fingerprint(view / units.name)['sha256'],
            'output_file': str(view / 'MODEL_OUTPUT.xml'), 'result_file': str(output)}
    _save(request, data)
    with _read_lease([request, Path(build['executable'])]):
        if _fingerprint(Path(build['executable']))['sha256'] != build['executable_sha256']:
            raise ValueError('XML worker与本次编译指纹不同。')
        try:
            process = run_stage([build['executable'], str(request)], cwd=view, log=view / 'worker.log', timeout_seconds=30)
        except BaseException as exc:
            # 启动器被外部中断时，不能猜测进程树已经退出。
            raise _UnconfirmedProcess('xml_export_worker', {}) from exc
    _require_exit(process, 'xml_export_worker')
    if process.get('status') != 'completed' or process.get('exit_code') != 0:
        raise native_load_cases.NativeWorkerError('原生XML导出未完成，请检查worker.log。', process)
    result = native_load_cases._json(_regular(output, view))
    if (result.get('schema') != RESULT_SCHEMA or result.get('status') != 'native_xml_exported'
            or result.get('success') is not True or result.get('solver_invoked') is not False
            or result.get('gui_input_used') is not False):
        raise ValueError('原生XML导出worker没有返回有效成功凭证。')
    xml = _regular(view / 'MODEL_OUTPUT.xml', view)
    fingerprint = _fingerprint(xml)
    if fingerprint['sha256'] != result.get('xml_sha256') or fingerprint['bytes'] != result.get('xml_bytes'):
        raise ValueError('原生XML与worker返回的指纹不一致。')
    return {'process': process, 'result': result, 'request': str(request), 'result_file': str(output)}


def export_native_results(job):
    """保护现有模型及结果，在同job隔离视图导出并解析；成功也不代表本次重新求解。"""
    path = adapter.job_path(job)
    state = {'schema': SCHEMA, 'job': str(path), 'status': 'native_xml_export_not_started',
             'success': False, 'created_at': _utc(), 'solver_invoked': False, 'ui_input_used': False,
             'analysis_complete': False, 'ready_for_engineering_use': False,
             'scope': 'export_existing_native_result', 'new_solver_run_verified': False}
    try:
        lease = native_operations.acquire(path, 'export_native_results')
    except native_operations.NativeOperationBusy as exc:
        return {**state, 'status': 'native_xml_export_busy', 'message': str(exc), 'lock': exc.lock_path}
    stack, transaction, view = ExitStack(), None, None
    retain, activation_failed = False, False
    audit = path / ('native-xml-export-' + lease['token'] + '.json')
    context_file = audit.with_suffix('.context.json')
    state.update(lease=lease, audit_file=str(audit), context_file=str(context_file))
    try:
        protected, cfg, units = _preflight(path)
        stack.enter_context(_read_lease(protected))
        _preflight(path)
        state['protected_before'] = {str(file): _fingerprint(file) for file in protected}
        state['native_before'] = _existing_native(path)
        state['source_result_fingerprint'] = _fingerprint(path / 'MODEL._P')
        state['input_fingerprint'] = {name: _fingerprint(path / name)['sha256'] for name in ('cards.json', 'model.cii', 'MODEL._A', 'MODEL._J', 'MODEL.NTXT') if (path / name).is_file()}
        view = _copy_view(path, lease['token'], cfg, units)
        state.update(export_directory=str(view), configuration_source=str(cfg), units_source=str(units))
        before = _hashes(view, units)
        for name in COPY_NAMES:
            if name in before and before[name] != _fingerprint(path / name)['sha256']:
                raise ValueError('导出副本与原件指纹不一致：' + name)
        for original, name in ((cfg, 'caesar.cfg'), (units, units.name)):
            if before[name] != _fingerprint(original)['sha256']:
                raise ValueError('配置或单位副本与原件指纹不一致：' + name)
        state['view_fingerprints_before'] = before
        state['status'] = 'native_xml_export_building'
        _save(audit, state)
        build = _build(view)
        _require_exit(build.get('process'), 'build_xml_worker')
        state['bridge_build'] = build
        try:
            transaction = native_job_context.activate(view, lease)
        except native_job_context.NativeJobContextError as exc:
            transaction, activation_failed = exc.transaction, True
            retain = bool(exc.manual_recovery_required)
            _save(context_file, transaction)
            raise
        except BaseException:
            retain = True
            state['context_activation_state_unknown'] = True
            raise
        if not isinstance(transaction, dict) or transaction.get('status') != 'active':
            retain = True
            raise ValueError('作业定位没有明确active事务。')
        _save(context_file, transaction)
        state['status'] = 'native_xml_export_running'
        _save(audit, state)
        state['worker'] = _run(view, lease, context_file, cfg, units, build)
        state['parsed_results'] = load_native_xml_results(view / 'MODEL_OUTPUT.xml')
        if state['parsed_results']['native_version'] not in ('11.00.00.4800', '11.00.00.4800,  (Build 190424)'):
            raise ValueError('XML版本与已验证的DLL构建不同。')
        state.update(status='native_xml_export_completed', xml_file=str(view / 'MODEL_OUTPUT.xml'),
                     xml_fingerprint=_fingerprint(view / 'MODEL_OUTPUT.xml'))
    except BaseException as exc:
        process = getattr(exc, 'process', None)
        if isinstance(exc, _UnconfirmedProcess):
            retain = True
            state['unconfirmed_process'] = {'stage': exc.stage, 'process': exc.process}
        elif isinstance(process, dict):
            state['failed_process'] = process
            try:
                _require_exit(process, 'export')
            except _UnconfirmedProcess:
                retain = True
        state.update(status='native_xml_export_indeterminate' if retain else 'native_xml_export_failed', message=str(exc), error=repr(exc))
    finally:
        if transaction is not None and not activation_failed and not retain:
            try:
                transaction = native_job_context.restore(transaction)
                state['job_context_restored'] = (transaction.get('status') == 'restored' and transaction.get('manual_recovery_required') is not True)
            except BaseException as exc:
                state.update(job_context_restored=False, context_restore_error=repr(exc))
            if state.get('job_context_restored') is not True:
                retain = True
                state.update(status='native_xml_export_manual_recovery_required', message='作业定位未确认恢复，保留锁及源拒写保护。')
        else:
            state['job_context_restored'] = not retain
        state['context_transaction'] = transaction
        if transaction is not None:
            try:
                _save(context_file, transaction)
            except BaseException as exc:
                state.update(status='native_xml_export_evidence_failed', context_persistence_error=repr(exc))
        if 'protected_before' in state:
            try:
                state['protected_after'] = {str(file): _fingerprint(file) for file in protected}
                state['native_after'] = _existing_native(path)
                state['source_files_unchanged'] = state['protected_before'] == state['protected_after'] and state['native_before'] == state['native_after']
                if view is not None and 'view_fingerprints_before' in state:
                    state['view_fingerprints_after'] = _hashes(view, units)
                    state['view_inputs_unchanged'] = state['view_fingerprints_before'] == state['view_fingerprints_after']
                if not state['source_files_unchanged'] or state.get('view_inputs_unchanged') is not True:
                    state['status'] = 'native_xml_export_input_changed'
            except BaseException as exc:
                state.update(status='native_xml_export_input_audit_failed', input_audit_error=repr(exc))
        if retain:
            # 输入审计的附加异常不能盖掉尚有进程/定位待恢复这一主状态。
            state['failure_stage_status'] = state['status']
            manual = (state.get('context_activation_state_unknown') is True
                      or isinstance(transaction, dict) and transaction.get('manual_recovery_required') is True
                      or state.get('context_restore_error') is not None
                      or state['status'] == 'native_xml_export_manual_recovery_required')
            state['status'] = 'native_xml_export_manual_recovery_required' if manual else 'native_xml_export_indeterminate'
        state.update(success=(state['status'] == 'native_xml_export_completed' and not retain and state.get('job_context_restored') is True),
                     lock_retained=retain, source_guards_retained=retain, finished_at=_utc())
        if state['success']:
            state['message'] = '已通过原生DLL导出现有_P并校验XML、原件未变及定位恢复；没有运行新求解。'
            state['parsed_results_file'] = str(view / 'parsed-results.json')
        try:
            if state['success']:
                _save(view / 'parsed-results.json', state['parsed_results'])
                state['parsed_results_fingerprint'] = _fingerprint(view / 'parsed-results.json')
            # 完整行单独存储；审计及MCP返回使用有单位的工况摘要。
            parsed = state.pop('parsed_results', None)
            if parsed is not None:
                state['case_summaries'] = [{key: row[key] for key in ('number', 'stress_type', 'expression', 'reports_available', 'code_check_status', 'summary')} for row in parsed['cases']]
                state['result_units'] = parsed['normalized_units']
            _save(audit, state)
            if state['success']:
                _save(path / 'native-results.json', state)
        except BaseException as exc:
            state.update(success=False, evidence_persistence_failed=True, audit_persistence_error=repr(exc))
            if not retain:
                state['status'] = 'native_xml_export_evidence_failed'
            # 若仅最终pointer发布失败，已存在的审计也应反映这次失败。
            try:
                _save(audit, state)
            except BaseException as audit_exc:
                state['audit_retry_error'] = repr(audit_exc)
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
