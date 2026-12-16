"""2019原生静力计算链：同任务副本、独占定位事务、真实阶段与新输出证据。

当前执行策略仅允许原生API、文件及CLI；完整GUI后端保持关闭。
静力求解与结果的工程解释分别标记，旧结果不能充当本次计算的产物。
"""

from contextlib import ExitStack
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import threading
import time
from uuid import uuid4

import adapter
from document_card_check import verify_document_cards
import job_store
from model_import import _read_lease
import native_job_context
import native_load_cases
import native_operations
import native_preparation
from native_geometry import verify_native_geometry
from native_rigids import verify_native_rigids
from native_doc_verify import verify_native_forces
from network_checks import check_model
from network_report import read_network_echo
from reporting import decode_text


SCHEMA = 'caesar-native-analysis/1'
STATE_FILE = 'native-analysis.json'
PREPROCESS_FILES = ('MODEL._B', 'MODEL._C', 'MODEL._E', 'MODEL._M', 'MODEL._N',
                    'MODEL._R', 'MODEL.BND', 'MODEL.OTL')
_RUNNING = {}
_RECOVERY = {}
_HELD_GUARDS = {}
_MUTEX = threading.RLock()
# 最新执行范围仅允许原生API、文件和CLI；未启用GUI后端。
GUI_BACKEND_ENABLED = False


class _UnconfirmedProcess(RuntimeError):
    def __init__(self, stage, process):
        self.stage = stage
        self.process = process
        super().__init__(stage + '进程树退出未确认，保留定位事务、双锁和源保护。')


class _GuiUnavailable(RuntimeError):
    pass


def _gui_availability():
    """只读检查GUI后端能力；缺依赖时不创建修订或启动厂商程序。"""
    if not GUI_BACKEND_ENABLED:
        return {'verified': False, 'status': 'native_gui_disabled',
                'message': '当前执行范围为原生API、文件和CLI；GUI自动化后端未启用。'}
    try:
        import native_gui
        record = native_gui.availability()
        if not isinstance(record, dict):
            raise ValueError('GUI后端能力检查没有返回对象。')
        return record
    except Exception as exc:
        return {'verified': False, 'status': 'native_gui_unavailable', 'message': str(exc), 'error': repr(exc)}


def _run_gui(path, lease, plan, timeout):
    if not GUI_BACKEND_ENABLED:
        raise _GuiUnavailable('GUI自动化后端未启用。')
    import native_gui
    return native_gui.run_in_place(path, lease, plan, timeout_seconds=timeout, progress_path=path/STATE_FILE)


class _GeometryUnverified(ValueError):
    def __init__(self, validation, geometry):
        self.validation = validation
        self.geometry = geometry
        super().__init__('当前原生几何回读未匹配，不能直接启动原生分析。')


def _require_exit(process, stage):
    if (not isinstance(process, dict) or process.get('process_tree_exit_confirmed') is not True
            or process.get('owned_processes_remaining') != 0):
        raise _UnconfirmedProcess(stage, process if isinstance(process, dict) else {})


def _invoke_process(stage, callback):
    """跨进程调用意外抛错时，不能据此证明整棵子进程树已经退出。"""
    try:
        return callback()
    except _UnconfirmedProcess:
        raise
    except BaseException as exc:
        process = getattr(exc, 'process', None)
        if isinstance(process, dict):
            _require_exit(process, stage)
            raise
        raise _UnconfirmedProcess(stage, {'status': 'indeterminate',
            'process_tree_exit_confirmed': False, 'owned_processes_remaining': None,
            'error': repr(exc)}) from exc


def _utc():
    return datetime.now(timezone.utc).isoformat()


def _fingerprint(path):
    if not path.exists():
        return {'exists': False}
    if path.is_symlink() or not path.is_file():
        raise ValueError('执行证据必须为普通文件：' + str(path))
    before = path.stat()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    after = path.stat()
    if (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size):
        raise ValueError('文件在取证时发生变化：' + str(path))
    return {'exists': True, 'bytes': before.st_size, 'mtime_ns': before.st_mtime_ns, 'sha256': digest}


def _save(path, record):
    if path.is_symlink():
        raise ValueError('执行状态不能覆盖符号链接。')
    temporary = path.with_name(path.name + '.' + uuid4().hex + '.tmp')
    temporary.write_text(json.dumps(record, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    temporary.replace(path)


def _preflight(path, payload):
    if payload.get('schema') != 'caesar-network/2':
        raise ValueError('原生分析仅适配已有独立卡片检查的caesar-network/2输入。')
    model = payload.get('source_model', {})
    static = check_model(model, payload.get('conditions', {}), payload.get('restraints', []))
    if static.get('summary', {}).get('static_valid') is not True:
        raise ValueError('当前模型静态检查存在错误。')
    cards = verify_document_cards(path)
    if cards.get('document_cards_match') is not True:
        raise ValueError('当前CII与请求卡片未匹配，不能开始原生分析。')
    native = path / 'MODEL._A'
    if not native.is_file():
        native = path / 'model.C2'
    geometry, rigids = verify_native_geometry(native, model), verify_native_rigids(native, model)
    if rigids.get('verified') is not True:
        raise ValueError('当前原生刚性件回读未匹配，不能开始原生分析。')
    validation = {'static_valid': True, 'document_cards_match': True, 'source_native_rigids': rigids,
            'all_input_conditions_verified': False,
            'note': '几何/卡片匹配不等同于全部材料库、边界和源规范版本工程等价。'}
    if geometry.get('verified') is not True:
        raise _GeometryUnverified(validation, geometry)
    return {**validation, 'source_native_geometry': geometry}


def _requested_match(requested, observed):
    if len(requested) != len(observed):
        return False
    for planned, actual in zip(requested, observed):
        for field, value in planned.items():
            got = actual.get(field)
            if field in native_load_cases.ENUM_FIELDS:
                try:
                    value, got = native_load_cases.enum_name(value), native_load_cases.enum_name(got)
                except ValueError:
                    return False
            if value != got:
                return False
    return True


def _worker_result(record):
    if not isinstance(record, dict):
        raise _UnconfirmedProcess('工况接口', {})
    _require_exit(record.get('process'), record.get('operation', '工况接口'))
    if record.get('success') is not True:
        process = record.get('process', {})
        raise RuntimeError('原生工况接口未完成；状态=' + str(process.get('status'))
                           + '，退出码=' + str(process.get('exit_code')))
    result = record.get('result')
    if not isinstance(result, dict):
        raise RuntimeError('原生工况接口没有返回已验证的结果对象。')
    return result


def _verify_prepared_inputs(path, state, *, include_native=True):
    expected = state.get('prepared_input_fingerprints')
    if not isinstance(expected, dict) or not expected:
        raise ValueError('执行修订缺少冻结输入指纹，不能启动厂商程序。')
    for name, digest in expected.items():
        if (not isinstance(name, str) or Path(name).name != name or name in ('.', '..')
                or not isinstance(digest, str)):
            raise ValueError('执行修订输入指纹的路径或摘要无效。')
        if not include_native and name.casefold() in ('model._a', 'model.c2db', 'model.c2'):
            continue
        if _fingerprint(path / name).get('sha256') != digest:
            raise ValueError('执行修订输入在复制后发生变化：' + name)


def _transfer_source_geometry(path, source, payload, state, failure):
    """仅在_A字节完全相同时转移本轮重新核验的源几何证据。

    不复制旧回显，也不把源回显当作执行修订的新回显。
    调用期间源文件的只读保护必须持续有效。
    """
    native_a, source_a, echo = path/'MODEL._A', source/'MODEL._A', source/'MODEL.NTXT'
    before = state.get('protected_before', {})
    if any(str(item) not in before for item in (source_a, echo, source/'cards.json')):
        raise ValueError('几何证据转移缺少持续受保护的源_A、NTXT或卡片。')
    expected = state['prepared_input_fingerprints'].get('MODEL._A')
    target_fingerprint, source_fingerprint, echo_fingerprint = map(_fingerprint, (native_a, source_a, echo))
    if (not expected or target_fingerprint.get('sha256') != expected
            or source_fingerprint.get('sha256') != expected
            or source_fingerprint != before[str(source_a)]
            or echo_fingerprint != before[str(echo)]
            or not echo_fingerprint.get('bytes')):
        raise ValueError('源_A、执行_A和复制证明摘要未严格一致，不能继承几何证据。')
    source_payload = native_load_cases._json(source/'cards.json')
    if source_payload.get('source_model') != payload.get('source_model'):
        raise ValueError('源与执行修订的模型卡片已不一致，不能转移几何证据。')
    current_source = _preflight(source, source_payload)
    geometry = current_source.get('source_native_geometry')
    if not isinstance(geometry, dict) or geometry.get('verified') is not True:
        raise ValueError('受保护源修订的本轮几何重验未通过。')
    if (source_fingerprint != _fingerprint(source_a) or echo_fingerprint != _fingerprint(echo)
            or target_fingerprint != _fingerprint(native_a)):
        raise ValueError('几何证据转移期间原生输入或NTXT发生变化。')
    proof = {'source_job': str(source), 'source_a': source_fingerprint, 'target_a': target_fingerprint,
             'cloned_a_sha256': expected, 'source_ntxt': {'path': str(echo), **echo_fingerprint},
             'source_geometry_rechecked_at': _utc(), 'inherited_identical_input': True,
             'fresh_execution_echo': False,
             'note': '仅因原生_A字节完全相同转移当前源几何重验；源NTXT不是本轮新回显。'}
    return {**failure.validation, 'source_native_geometry': geometry,
            'execution_local_geometry': failure.geometry, 'geometry_evidence_transfer': proof}


def _input_fingerprints(path, include_load_cases=False):
    names = ('cards.json', 'model.cii', 'MODEL._A') + (('MODEL._J',) if include_load_cases else ())
    result = {}
    for name in names:
        fingerprint = _fingerprint(path/name)
        if not fingerprint.get('exists') or not fingerprint.get('bytes'):
            raise ValueError('缺少当前非空输入：' + name)
        result[name] = fingerprint['sha256']
    return result


def _write_preparation_evidence(path, state, plan, after_prepare, final_read, before):
    actual = _worker_result(final_read)
    rows = actual.get('cases')
    if (actual.get('persisted_readback_verified') is not True or not isinstance(rows, list)
            or not isinstance(after_prepare, list)
            or any(not isinstance(row, dict) or set(row) != set(native_load_cases.FIELDS)
                   for row in [*rows, *after_prepare])
            or not _requested_match(after_prepare, rows) or not _requested_match(rows, after_prepare)):
        raise RuntimeError('prepare后独立进程回读的全部20字段与当前保存工况不一致。')
    fingerprints = _input_fingerprints(path, include_load_cases=True)
    if fingerprints != before:
        raise RuntimeError('prepare后独立回读期间当前输入或_J发生变化，不能生成准备凭证。')
    _write_case_evidence(path, state, plan, rows, fingerprints, scope='after_prepare',
                         request=final_read.get('request'), result_file=final_read.get('result_file'),
                         result_sha256=final_read.get('result_sha256'))


def _write_case_evidence(path, state, plan, rows, fingerprints, *, scope,
                         request=None, result_file=None, result_sha256=None):
    """由已核实的独立原生回读生成统一凭证，不将原生默认值冒充源值。"""
    canonical = native_load_cases.normalize_readback(rows)
    readback = {'schema': 'caesar-native-load-cases/1', 'job': str(path), 'recorded_at': _utc(),
                'input_fingerprint': fingerprints, 'format_verified': True,
                'reader_version': 'CAESAR II 2019/11.0.0.4800 public SLCE property reader',
                'unknown_fields': [], 'cases': canonical, 'raw_cases': rows,
                'readback_after_prepare_in_new_process': scope == 'after_prepare',
                'readback_after_gui_solve_in_new_process': scope == 'after_gui_solve',
                'readback_scope': scope,
                'worker_request': request, 'worker_result': result_file,
                'worker_result_sha256': result_sha256,
                'vendor_supported_sdk_claim': False}
    provenance = [{'number': row['number'], 'fields': {
        field: 'explicit_execution_request_or_trial_policy' if field in requested else
               'this_run_native_recommendation_or_constructor_default'
        for field in native_load_cases.FIELDS}}
        for requested, row in zip(plan['cases'], rows)]
    execution = {'schema': 'caesar-execution-preparation/1', 'job': str(path), 'recorded_at': _utc(),
                 'input_fingerprint': {name: digest for name, digest in fingerprints.items() if name != 'MODEL._J'},
                 'cases': canonical, 'requested_cases': plan['cases'], 'field_provenance': provenance,
                 'plan_provenance': plan.get('provenance'), 'unrequested_fields_are_source_evidence': False,
                 'load_case_readback': str(path/'native-load-cases.json'),
                 'native_analysis_prepared': True, 'native_solver_finished': False,
                 'analysis_complete': False, 'ready_for_engineering_use': False}
    _save(path/'native-load-cases.json', readback)
    _save(path/'execution-preparation.json', execution)
    state['load_cases'].update(cases=rows, canonical_cases=canonical,
                               input_fingerprint=fingerprints, post_prepare_readback_verified=True)
    state['load_case_readback_file'] = str(path/'native-load-cases.json')
    state['execution_preparation_file'] = str(path/'execution-preparation.json')


def _gui_bindings(path, bindings):
    required = {'cards.json', 'model.cii', 'MODEL._A', 'MODEL._J', 'MODEL.NTXT'}
    if not isinstance(bindings, dict) or not required.issubset(bindings):
        raise ValueError('GUI结果缺少当前卡片、CII、_A、_J或新NTXT的完整绑定。')
    actual = {}
    for name, expected in bindings.items():
        if (not isinstance(name, str) or Path(name).name != name or name in ('.', '..')
                or not isinstance(expected, dict)):
            raise ValueError('GUI输入绑定含无效文件名或指纹。')
        current = _fingerprint(path/name)
        if (not current.get('exists') or (name in required and not current.get('bytes'))
                or any(expected.get(key) != value for key, value in current.items())):
            raise ValueError('GUI输入绑定已不匹配当前文件：' + name)
        actual[name] = current
    return actual


def _complete_gui_analysis(path, state, plan, payload, record, dispatched_ns):
    """GUI会规范化_A，须重新核对实际输入，不能要求_A仍为旧摘要。"""
    if not isinstance(record, dict):
        raise _UnconfirmedProcess('native_gui_analysis', {})
    process = record.get('process')
    _require_exit(process, 'native_gui_analysis')
    if process.get('status') != 'completed' or process.get('exit_code') != 0:
        raise RuntimeError('GUI主程序会话未正常完成。')
    result = record.get('result')
    if not isinstance(result, dict) or result.get('native_output_ready') is not True:
        raise RuntimeError('GUI后端未报告本轮新原生结果。')
    if not isinstance(result.get('job'), str) or Path(result['job']).resolve() != path.resolve():
        raise ValueError('GUI结果未绑定当前执行修订。')
    started = result.get('analysis_started_epoch_ns')
    if type(started) is not int or started < dispatched_ns:
        raise ValueError('GUI结果缺少本轮真实Analyze启动时间。')
    bindings = _gui_bindings(path, result.get('input_bindings'))
    if bindings['MODEL.NTXT']['mtime_ns'] < dispatched_ns:
        raise ValueError('GUI未生成本轮新NTXT，不能使用旧回显。')
    _verify_prepared_inputs(path, state, include_native=False)
    output_path = path/'MODEL._P'
    if (not isinstance(result.get('native_result_file'), str)
            or Path(result['native_result_file']).resolve() != output_path.resolve()):
        raise ValueError('GUI结果路径不是当前执行修订的MODEL._P。')
    output = _fingerprint(output_path)
    reported_output = result.get('native_result_fingerprint')
    if (not output.get('exists') or not output.get('bytes') or output['mtime_ns'] < started
            or not isinstance(reported_output, dict)
            or any(reported_output.get(key) != value for key, value in output.items())):
        raise ValueError('GUI后处理未生成本轮、非空且指纹匹配的新_P。')
    state['native_output_observed'] = {'path': str(output_path), 'fingerprint': output,
                                       'analysis_started_epoch_ns': started}
    rows = result.get('cases')
    if (result.get('format_verified') is not True or result.get('persisted_readback_verified') is not True
            or not isinstance(rows, list) or not rows
            or any(not isinstance(row, dict) or set(row) != set(native_load_cases.FIELDS) for row in rows)
            or not _requested_match(plan['cases'], rows)):
        raise ValueError('GUI保存后的独立原生回读未匹配完整20字段及明确请求工况。')
    # 主程序可能重写_A；此处独立读取新的几何、刚性件和NTXT，
    # 不从源修订继承旧几何或旧回显作为GUI后的校验。
    state['gui_input_preflight'] = _preflight(path, payload)
    basic = read_network_echo(path/'MODEL.NTXT', payload)
    forces = verify_native_forces(payload.get('source_model', {}), decode_text(path/'MODEL.NTXT'))
    state['native_ntxt_readback'] = {'basic_input': basic, 'forces': forces,
                                     'input_bindings': bindings, 'fresh_execution_echo': True}
    if basic.get('mapped_fields_match') is not True or forces.get('verified') is not True:
        raise ValueError('GUI本轮NTXT的已适配几何、截面、温压或节点力与当前请求不匹配。')
    _gui_bindings(path, result['input_bindings'])
    state['load_cases'] = {'format_verified': True, 'cases': rows, 'requested_fields_match': True,
                           'unrequested_fields_are_not_source_evidence': True}
    _write_case_evidence(path, state, plan, rows, _input_fingerprints(path, include_load_cases=True),
                         scope='after_gui_solve')
    state.update(status='native_analysis_finished', native_output_ready=True, native_solver_finished=True,
                 native_analysis_prepared=True, native_result_file=str(output_path),
                 native_result_fingerprint=output, gui_input_bindings=bindings,
                 message='官方主程序GUI求解完成，新_P、当前20字段工况和新NTXT已核对；完整结果解析与规范评价另行标记。')


def _execute(path, source, lease, state, plan, timeout, prepare_only=False):
    transaction = None
    activation_failed = False
    retain_lock = False
    stack = ExitStack()
    protected = []
    persistence_errors = []

    def save_context():
        try:
            _save(path / 'native-job-context.json', transaction)
        except BaseException as exc:
            persistence_errors.append({'file': 'native-job-context.json', 'error': repr(exc)})

    def activate_context():
        nonlocal transaction, activation_failed, retain_lock
        try:
            transaction = native_job_context.activate(path, lease)
        except native_job_context.NativeJobContextError as exc:
            transaction = exc.transaction
            activation_failed = True
            retain_lock = bool(exc.manual_recovery_required)
            state['context_activation_failure'] = transaction
            save_context()
            raise
        # 首个厂商阶段开始之前，必须将定位原值及所有权凭证落盘。
        _save(path/'native-job-context.json', transaction)

    try:
        from native_process import run_stage
        # 子进程退出未确认时，这些保护句柄须与lease一起保留，
        # 不能仅因Python离开try块就关闭。
        protected = [file for file in source.iterdir() if file.is_file()]
        cfg = Path(os.environ.get('PROGRAMDATA', r'C:\ProgramData')) / 'Intergraph CAS/CAESAR II/11.00/System/Caesar.cfg'
        if cfg.is_file():
            protected.append(cfg)
        stack.enter_context(_read_lease(protected))
        state['protected_before'] = {str(file): _fingerprint(file) for file in protected}
        _verify_prepared_inputs(path, state)
        frozen = [path / name for name in state['prepared_input_fingerprints']
                  if name.casefold() not in ('model._a', 'model.c2db', 'model.c2')]
        stack.enter_context(_read_lease(frozen))
        _verify_prepared_inputs(path, state)
        profile = native_load_cases.verify_profile()
        state['native_profile'] = profile
        if not isinstance(profile, dict) or profile.get('verified') is not True:
            raise ValueError('当前安装未匹配已验证原生桥版本，未启动PIERCK或任何厂商程序。')
        preparation = native_preparation.unpack_native_model(path)
        state['native_input_preparation'] = preparation
        payload = native_load_cases._json(path / 'cards.json')
        try:
            state['execution_preflight'] = _preflight(path, payload)
        except _GeometryUnverified as exc:
            state['execution_preflight'] = _transfer_source_geometry(path, source, payload, state, exc)
        copied_plan = native_load_cases.requested_cases(payload, plan['cases'])
        if not _requested_match(plan['cases'], copied_plan['cases']):
            raise ValueError('冻结执行修订的工况与请求不匹配。')
        if not prepare_only:
            availability = _gui_availability()
            state['gui_availability'] = availability
            if availability.get('verified') is not True:
                raise _GuiUnavailable(availability.get('message') or 'GUI后端能力尚未通过校验。')
            if (path/'MODEL._P').exists() or (path/'MODEL._P').is_symlink():
                raise ValueError('GUI执行修订已有_P，不能复用或覆盖旧结果。')
            activate_context()
            state.update(status='native_solver_running', gui_phase='starting',
                         ui_input_used=True, visible_ui=True,
                         gui_progress_file=str(path/'native-gui-progress.json'))
            _save(path/STATE_FILE, state)
            dispatched_ns = time.time_ns()
            record = _invoke_process('native_gui_analysis', lambda: _run_gui(path, lease, plan, timeout))
            if not isinstance(record, dict):
                raise _UnconfirmedProcess('native_gui_analysis', {})
            state['stages'].append({'stage': 'native_gui_analysis', **record})
            _complete_gui_analysis(path, state, plan, payload, record, dispatched_ns)
            return
        original_a = _fingerprint(path / 'MODEL._A')
        state['controlu'] = native_preparation.write_initial_controlu(path)
        # 编译器不需要应用作业定位。先编译，避免编译器退出未确认时
        # 留下刚切换的应用上下文。
        build = _invoke_process('build_worker', lambda: native_load_cases.build_worker(path))
        state['bridge_build'] = build
        activate_context()
        state['status'] = 'native_preprocessing'
        _save(path / STATE_FILE, state)
        stages = state['stages']
        pre = _invoke_process('PIERCK.EXE 1', lambda: run_stage(
            [str(adapter.INSTALL / 'PIERCK.EXE'), '1'], cwd=path,
            log=path / 'native-preprocess.log', timeout_seconds=timeout))
        stages.append({'stage': 'PIERCK.EXE 1', 'process': pre})
        _require_exit(pre, 'PIERCK.EXE 1')
        if pre.get('status') != 'completed' or pre.get('exit_code') != 0:
            raise RuntimeError('原生前处理未正常退出。')
        generated = {name: _fingerprint(path / name) for name in PREPROCESS_FILES}
        if any(not file.get('exists') or not file.get('bytes')
               or file['mtime_ns'] < pre['started_epoch_ns'] for file in generated.values()):
            raise RuntimeError('本轮前处理文件缺失或沿用旧文件。')
        if _fingerprint(path / 'MODEL._A')['sha256'] != original_a['sha256']:
            raise RuntimeError('前处理意外改变物理输入，停止计算。')
        state['preprocessing'] = {'completed': True, 'files': generated,
            'physical_error_count_verified': False,
            'note': '当前仅确认原生前处理正常结束并生成新中间文件；不将退出码或文件存在当作零错误证明。'}
        state['status'] = 'native_load_cases_preparing'
        _save(path / STATE_FILE, state)
        applied = _invoke_process('apply_load_cases', lambda: native_load_cases.run_worker(
            path, lease, 'apply_cases', cases=plan['cases'], timeout_seconds=timeout, build=build))
        if not isinstance(applied, dict):
            raise _UnconfirmedProcess('apply_load_cases', {})
        stages.append({'stage': 'apply_load_cases', **applied})
        saved = _worker_result(applied)
        read = _invoke_process('read_saved_load_cases', lambda: native_load_cases.run_worker(
            path, lease, 'read', timeout_seconds=timeout, build=build))
        if not isinstance(read, dict):
            raise _UnconfirmedProcess('read_saved_load_cases', {})
        stages.append({'stage': 'read_saved_load_cases', **read})
        actual = _worker_result(read)
        if actual.get('persisted_readback_verified') is not True or not _requested_match(plan['cases'], actual['cases']):
            raise RuntimeError('已保存工况的独立进程回读未匹配全部明确请求字段。')
        state['load_cases'] = {'format_verified': True, 'cases': actual['cases'],
            'canonical_cases': native_load_cases.normalize_readback(actual['cases']),
            'requested_fields_match': True, 'field_provenance': saved.get('field_provenance'),
            'unrequested_fields_are_not_source_evidence': True}
        prepared = _invoke_process('prepare_analysis', lambda: native_load_cases.run_worker(
            path, lease, 'prepare_analysis', timeout_seconds=timeout, build=build))
        if not isinstance(prepared, dict):
            raise _UnconfirmedProcess('prepare_analysis', {})
        stages.append({'stage': 'prepare_analysis', **prepared})
        native = _worker_result(prepared)
        if native.get('analysis_prepared') is not True or native.get('chain_changed_since_prepare') is not True:
            raise RuntimeError('原生ErrorCheck/Save/Analyze准备链未全部成功。')
        after_prepare = native.get('cases_after_save') or native.get('cases')
        if not after_prepare or not _requested_match(plan['cases'], after_prepare):
            raise RuntimeError('分析准备阶段改变了明确请求工况，停止执行。')
        if _fingerprint(path / 'MODEL._A').get('sha256') != original_a.get('sha256'):
            raise RuntimeError('工况准备期间物理输入_A发生变化，不能绑定准备结果。')
        state['load_case_error_check'] = native.get('error_check_result')
        state['analysis_preparation'] = {'analysis_prepared': True, 'cases_after_save': after_prepare,
            'prepare_worker': prepared, 'solver_invoked_by_prepare_worker': False}
        state['native_analysis_prepared'] = True
        before_final_read = _input_fingerprints(path, include_load_cases=True)
        final_read = _invoke_process('read_after_prepare', lambda: native_load_cases.run_worker(
            path, lease, 'read', timeout_seconds=timeout, build=build))
        if not isinstance(final_read, dict):
            raise _UnconfirmedProcess('read_after_prepare', {})
        stages.append({'stage': 'read_after_prepare', **final_read})
        _write_preparation_evidence(path, state, plan, after_prepare, final_read, before_final_read)
        state.update(status='native_analysis_prepared_waiting_main_application',
                     native_analysis_prepared=True, native_output_ready=False, native_solver_finished=False,
                     message='同任务新修订已保存并回读工况，原生分析准备完成；等待合法主程序入口启动求解。')
    except BaseException as exc:
        if isinstance(exc, _UnconfirmedProcess):
            retain_lock = True
            state['unconfirmed_process'] = {'stage': exc.stage, 'process': exc.process}
        manual = activation_failed and retain_lock
        state.update(status='native_analysis_gui_unavailable' if isinstance(exc, _GuiUnavailable) else
                     'native_analysis_manual_recovery_required' if manual else
                     'native_analysis_indeterminate' if retain_lock else 'native_analysis_failed',
                     message=str(exc), error=repr(exc), native_output_ready=False, native_solver_finished=False,
                     native_analysis_prepared=False)
    finally:
        # 定位恢复和证据落盘分别处理：JSON写入失败不能跳过恢复，
        # 也不能释放仍有活跃子进程的lease。
        if transaction is not None:
            if activation_failed:
                state['job_context_restored'] = not retain_lock
            elif not retain_lock:
                try:
                    transaction = native_job_context.restore(transaction)
                    state['job_context_restored'] = (isinstance(transaction, dict)
                        and transaction.get('status') == 'restored'
                        and transaction.get('manual_recovery_required') is not True)
                except BaseException as exc:
                    state['job_context_restored'] = False
                    state['job_context_restore_error'] = repr(exc)
                if state['job_context_restored'] is not True:
                    retain_lock = True
                    state.update(status='native_analysis_manual_recovery_required', native_output_ready=False,
                                 native_solver_finished=False, native_analysis_prepared=False,
                                 message='普通作业定位未确认恢复，保留事务、锁和源保护供恢复。')
                save_context()
            else:
                state['job_context_restored'] = False
        if 'protected_before' in state:
            try:
                state['protected_after'] = {str(file): _fingerprint(file) for file in protected}
                state['original_files_unchanged'] = state['protected_before'] == state['protected_after']
            except BaseException as exc:
                state['original_files_unchanged'] = False
                state['source_audit_error'] = repr(exc)
            if state['original_files_unchanged'] is not True:
                state.update(status='native_analysis_indeterminate' if retain_lock else 'native_analysis_failed',
                             native_output_ready=False, native_solver_finished=False, native_analysis_prepared=False,
                             message='原始文件或全局配置未通过最终指纹核对。')
        if persistence_errors:
            state['evidence_persistence_errors'] = persistence_errors
            if state.get('status') in ('native_analysis_finished', 'native_analysis_prepared_waiting_main_application'):
                state.update(status='native_analysis_evidence_persistence_failed', native_output_ready=False,
                             native_solver_finished=False, native_analysis_prepared=False,
                             message='执行恢复已处理，但证据落盘失败，不能宣称准备或结果已就绪。')
        if retain_lock and transaction is not None:
            # 即使独立的定位证据文件写入失败，原值仍须可以恢复。
            state['context_recovery_transaction'] = transaction
        state.update(finished_at=_utc(), lock_retained=retain_lock, source_guards_retained=retain_lock,
                     analysis_complete=False, stress_analysis_verified=False, ready_for_engineering_use=False)
        saved_state = False
        try:
            _save(path / STATE_FILE, state)
            saved_state = True
        except BaseException as exc:
            state['state_persistence_error'] = repr(exc)
            if state.get('status') in ('native_analysis_finished', 'native_analysis_prepared_waiting_main_application'):
                state.update(status='native_analysis_evidence_persistence_failed', native_output_ready=False,
                             native_solver_finished=False, native_analysis_prepared=False,
                             message='最终执行证据未落盘，不能宣称准备或结果已就绪。')
        finally:
            try:
                if retain_lock:
                    with _MUTEX:
                        _HELD_GUARDS[str(path)] = stack
                else:
                    try:
                        stack.close()
                    finally:
                        native_operations.release(lease)
            finally:
                with _MUTEX:
                    try:
                        if retain_lock or not saved_state:
                            # 只保留普通JSON；轮询不操作注册表或进程。
                            _RECOVERY[str(path)] = json.loads(json.dumps(state, ensure_ascii=False, allow_nan=False))
                            if transaction is not None and (retain_lock or not saved_state):
                                _RECOVERY[str(path)]['context_recovery_transaction'] = transaction
                    finally:
                        _RUNNING.pop(str(path), None)


def start_analysis(job, load_cases=None, timeout_seconds=120):
    """请求完整求解；纯接口后端未接通时停止，不回退到界面。"""
    return _start(job, load_cases, timeout_seconds, prepare_only=False)


def prepare_analysis(job, load_cases=None, timeout_seconds=120):
    """只准备同任务新修订及已保存工况；等待合法主程序入口，不启动求解。"""
    return _start(job, load_cases, timeout_seconds, prepare_only=True)


def _start(job, load_cases, timeout_seconds, *, prepare_only):
    source = adapter.job_path(job)
    base = {'schema': SCHEMA, 'source_job': str(source), 'analysis_complete': False,
            'native_output_ready': False, 'stress_analysis_verified': False,
            'native_solver_finished': False, 'native_analysis_prepared': False,
            'ready_for_engineering_use': False, 'ui_input_used': False,
            'visible_ui': False, 'prepare_only': prepare_only, 'execution_policy': 'native_only'}
    if (isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds) or not 1 <= timeout_seconds <= 3600):
        return {**base, 'status': 'native_analysis_invalid_request', 'message': '每阶段超时须为1..3600秒。'}
    if os.name != 'nt':
        return {**base, 'status': 'native_analysis_unavailable', 'message': '此桥仅适配Windows CAESAR II 2019 x86。'}
    if not prepare_only:
        availability = _gui_availability()
        if availability.get('verified') is not True:
            if availability.get('status') == 'native_gui_disabled':
                return {**base, 'status': 'native_analysis_backend_incomplete',
                        'message': '纯原生完整求解后端尚未接通；本次未启动程序、创建修订或操作界面。'}
            return {**base, 'status': 'native_analysis_gui_unavailable', 'gui_availability': availability,
                    'message': availability.get('message') or 'GUI后端能力尚未通过校验。'}
    try:
        for name in ('PIERCK.EXE', 'INCORE.EXE', 'OUTP01.EXE', 'SLCEData.dll', 'SLCEDataHandler.dll', 'SLCEditor.exe'):
            if not (adapter.INSTALL / name).is_file():
                raise ValueError('安装目录缺少已适配原件：' + name)
        lease = native_operations.acquire(source, 'analysis_revision_preparation')
        try:
            files = [file for file in source.iterdir() if file.is_file()]
            with _read_lease(files):
                # 独占后校验并复制同一份冻结内容；未持锁的旧预检
                # 不能作为本次执行的输入凭证。
                payload = native_load_cases._json(source / 'cards.json')
                validation = _preflight(source, payload)
                plan = native_load_cases.requested_cases(payload, load_cases)
                revision = native_preparation.create_execution_revision(source)
        finally:
            native_operations.release(lease)
        if not revision.get('prepared') or not revision.get('source_input_unchanged'):
            raise ValueError('执行修订复制期间源输入改变，停止执行。')
        path = adapter.job_path(revision['job'])
        lease = native_operations.acquire(path, 'native_static_analysis')
        state = None
        worker = None
        handed_off = False
        try:
            state = {**base, **(job_store.identify_task(path) or {}), 'job': str(path),
                     'status': 'native_analysis_starting', 'started_at': _utc(), 'run_token': lease['token'],
                     'preflight': validation, 'execution_plan': plan, 'preparation_file': revision['preparation_file'],
                     'prepared_input_fingerprints': revision.get('copied_files'),
                     'stages': [], 'message': ('正在同任务新修订中保存、回读工况并准备分析；本次不启动求解。'
                                            if prepare_only else '正在同任务新修订中执行原生静力分析；请轮询此job。')}
            snapshot = json.loads(json.dumps(state, ensure_ascii=False, allow_nan=False))
            _save(path / STATE_FILE, state)
            worker = threading.Thread(target=_execute, args=(path, source, lease, state, plan, timeout_seconds, prepare_only),
                                      name='caesar-analysis-' + lease['token'][:8], daemon=True)
            with _MUTEX:
                _RUNNING[str(path)] = worker
            try:
                worker.start()
                handed_off = True
            except BaseException:
                # Thread.start可能在系统线程已经启动后被中断。
                # 一旦后台线程可能拥有原生子进程，只能由它负责释放。
                handed_off = worker.ident is not None or worker.is_alive()
                raise
        except BaseException as exc:
            if handed_off:
                if isinstance(exc, Exception):
                    return {**snapshot, 'message': '后台线程已启动；启动返回异常，请轮询执行修订确认状态。'}
                raise
            try:
                if state is not None:
                    state.update(status='native_analysis_start_failed', native_output_ready=False,
                                 native_solver_finished=False, native_analysis_prepared=False,
                                 lock_retained=False, finished_at=_utc(), error=repr(exc),
                                 message='后台执行线程未启动，未调用厂商程序。')
                    try:
                        _save(path / STATE_FILE, state)
                    except Exception as save_error:
                        state['state_persistence_error'] = repr(save_error)
                        with _MUTEX:
                            _RECOVERY[str(path)] = state.copy()
            finally:
                try:
                    native_operations.release(lease)
                finally:
                    with _MUTEX:
                        _RUNNING.pop(str(path), None)
            raise
        # 快速返回冻结视图；后台更新不会在协议序列化时改写这个对象。
        return snapshot
    except native_operations.NativeOperationBusy as exc:
        return {**base, 'status': 'native_analysis_busy', 'message': str(exc), 'lock': exc.lock_path}
    except Exception as exc:
        return {**base, 'status': 'native_analysis_preparation_failed', 'message': str(exc)}


def poll_analysis(job):
    """只读执行状态，不根据旧PID续算、抢锁或复用旧结果。"""
    path = adapter.job_path(job)
    with _MUTEX:
        recovery = _RECOVERY.get(str(path))
        worker = _RUNNING.get(str(path))
        state = json.loads(json.dumps(recovery, ensure_ascii=False, allow_nan=False)) if recovery is not None else None
    if state is None:
        state = native_load_cases._json(path / STATE_FILE)
    if state.get('schema') != SCHEMA or state.get('job') != str(path):
        raise ValueError('原生分析状态未绑定当前修订。')
    tracked = worker is not None and worker.is_alive()
    if state.get('status') in ('native_analysis_starting', 'native_preprocessing',
                               'native_load_cases_preparing', 'native_solver_running') and not tracked:
        return {**state, 'status': 'native_analysis_indeterminate', 'lock_retained': True,
                'native_output_ready': False, 'native_solver_finished': False,
                'native_analysis_prepared': False,
                'analysis_complete': False, 'stress_analysis_verified': False, 'ready_for_engineering_use': False,
                'message': '本服务实例未持有该运行线程；请核对定位事务和进程，不自动重启。'}
    return state
