"""导入当前已准备修订；独立检查实际CII，保护编辑中模型和已有分析结果。"""

from contextlib import contextmanager, ExitStack
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

import adapter
from document_card_check import verify_document_cards
import job_store
import native_operations
from network_checks import check_model
from native_geometry import verify_native_geometry
from native_rigids import verify_native_rigids
from native_names import verify_native_names

SCHEMA = 'caesar-model-import/1'
PROOF = 'model-import-proof.json'
_RESULT_NAMES = {'analysis-process.json', 'analysis-proof.json', 'results.json',
                 'analysis-attempt.json', 'document-results.json', 'reference-comparison.json'}
_PREVIEW_NAMES = {'analysis-deferred.json', 'analysis-readiness.json', 'analysis-preview.json'}
_INPUT_NAMES = ('cards.json', 'model.cii', 'model.json', 'document.json', 'upstream.json',
                'installer-config-snapshot.json', 'source.pdf', 'source.txt')


def _json(path):
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError('JSON含重复字段：' + key)
            value[key] = item
        return value
    value = json.loads(path.read_text(encoding='utf-8-sig'), object_pairs_hook=unique)
    if not isinstance(value, dict):
        raise ValueError(path.name + '必须为JSON对象。')
    return value


def _file(path, job):
    if path.is_symlink() or not path.is_file() or path.resolve().parent != job:
        raise ValueError(path.name + '必须为当前修订内的常规文件，不能使用链接。')
    return path


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _fingerprint(path, job):
    _file(path, job)
    before = path.stat()
    value = {'sha256': _sha(path), 'bytes': before.st_size, 'mtime_ns': before.st_mtime_ns}
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError(path.name + '在读取时发生变化。')
    return value


def _inputs(job):
    return {name: _sha(_file(job / name, job)) for name in _INPUT_NAMES
            if (job / name).exists() or (job / name).is_symlink()}


@contextmanager
def _read_lease(paths):
    """Windows只共享读取，拒绝正在写入的输入，也防止转换期间改卡或替换文件。"""
    if os.name != 'nt':
        # 其他平台仍逐次比较指纹；Iecho只在已安装的Windows环境实际使用。
        with ExitStack() as stack:
            for path in paths:
                stack.enter_context(path.open('rb'))
            yield
        return
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL
    handles = []
    try:
        for path in paths:
            # GENERIC_READ, FILE_SHARE_READ, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL。
            handle = create(str(path), 0x80000000, 1, None, 3, 0x80, None)
            if handle == ctypes.c_void_p(-1).value:
                raise ctypes.WinError(ctypes.get_last_error())
            handles.append(handle)
        yield
    finally:
        for handle in reversed(handles):
            close(handle)


def _save(path, value):
    if path.is_symlink():
        raise ValueError('导入证据不能写入符号链接。')
    temporary = path.with_name(path.name + '.' + uuid4().hex + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    temporary.replace(path)


def _base(job):
    return {'schema': SCHEMA, **(job_store.identify_task(job) or {}), 'job': str(job),
            'input': str(job / 'model.cii'), 'native_model': None, 'import_started': False,
            'native_import_verified': False, 'all_input_conditions_verified': False,
            'native_error_check_verified': False, 'analysis_complete': False,
            'ready_for_engineering_use': False}


def _protected(job):
    results, editing = [], []
    for path in job.iterdir():
        name = path.name.lower()
        if name in _RESULT_NAMES or name.startswith('native-solver.'):
            results.append(path.name)
        elif name.startswith('analysis-') and name not in _PREVIEW_NAMES:
            editing.append(path.name)
        elif name.startswith('model.') and name not in ('model.cii', 'model.json', 'model.c2'):
            editing.append(path.name)
        elif name.endswith(('.lck', '.lock')) and name != 'native-operation.lock':
            editing.append(path.name)
    return sorted(results), sorted(editing)


def _preflight(job, payload):
    if payload.get('schema') != 'caesar-network/2':
        return {'status': 'unsupported_input_schema', 'message': '当前安全导入支持caesar-network/2文档/复杂管系；旧无schema输入尚无独立卡片审计。'}
    model = payload.get('source_model', {})
    if (job / 'model.json').exists() and _json(_file(job / 'model.json', job)) != model:
        raise ValueError('model.json与cards.json内的当前source_model不同。')
    if payload.get('document_input'):
        document = _json(_file(job / 'document.json', job))
        snapshots = [job / name for name in ('source.pdf', 'source.txt') if (job / name).exists()]
        if len(snapshots) != 1 or not payload.get('sha256') or document.get('sha256') != payload['sha256']:
            raise ValueError('文档输入必须保留唯一来源快照及一致的源SHA。')
        if _sha(_file(snapshots[0], job)) != payload['sha256']:
            raise ValueError('当前来源快照SHA与文档/请求不同，拒绝混入其他来源。')
    static = check_model(model, payload.get('conditions', {}), payload.get('restraints', []))
    card = verify_document_cards(job)
    summary = {key: value for key, value in card.items() if key != 'checks'}
    summary['mismatches'] = [row for row in card.get('checks', []) if not row['matches']][:12]
    result = {'static_check': static, 'document_card_check': summary}
    if static.get('summary', {}).get('static_valid') is not True:
        result.update(status='static_validation_failed', message='当前输入未通过重新执行的静态检查，未启动Iecho。')
    elif card.get('verified') is not True:
        result.update(status='document_card_validation_failed', message='当前model.cii与cards.json独立核对失败，未启动Iecho。')
    return result


def _read_native(job, model):
    native = _file(job / 'model.C2', job)
    geometry = verify_native_geometry(native, model)
    rigids = verify_native_rigids(native, model)
    names = verify_native_names(native, model)
    return {'geometry': geometry, 'rigids': rigids, 'names': names}


def _native_summary(checks):
    return {'native_geometry': adapter.geometry_summary(checks['geometry']),
            'native_rigids': adapter.rigid_summary(checks['rigids']),
            'native_names': adapter.names_summary(checks['names']),
            'native_geometry_verified': checks['geometry'].get('verified') is True,
            'native_rigids_verified': checks['rigids'].get('verified') is True,
            'native_names_verified': checks['names'].get('verified') is True}


def import_current_model(job):
    """直接导入当前准备修订；有求解/编辑产物时只返回状态，不覆盖或自动新建job。"""
    path = adapter.job_path(job)
    result = _base(path)
    result['requested_job'] = str(job)
    try:
        lease = native_operations.acquire(str(path), 'model_import')
    except native_operations.NativeOperationBusy as exc:
        return {**result, 'status': 'native_import_busy', 'message': str(exc), 'lock': exc.lock_path}
    release_lock = True
    try:
        protected, editing = _protected(path)
        if protected:
            return {**result, 'status': 'current_revision_has_results', 'message': '当前修订已有分析记录或结果，不能重导覆盖；请在同一任务内明确建立新修订。', 'protected_files': protected}
        if editing:
            return {**result, 'status': 'current_native_model_in_use', 'message': '当前修订含解包、错误检查、编辑或占用产物，不能重导；请保留当前修订并在同一任务内建立新修订。', 'protected_files': editing}
        _file(path / 'cards.json', path)
        _file(path / 'model.cii', path)
        inputs = [_file(path / name, path) for name in _INPUT_NAMES
                  if (path / name).exists() or (path / name).is_symlink()]
        with _read_lease(inputs):
            fingerprint = _inputs(path)
            payload = _json(path / 'cards.json')
            preflight = _preflight(path, payload)
            result.update(preflight)
            if 'status' in preflight:
                return result
            if _inputs(path) != fingerprint or adapter.job_path(job) != path:
                return {**result, 'status': 'native_import_input_changed', 'message': '独立检查期间输入或任务当前修订已改变，未启动Iecho。'}
            native = path / 'model.C2'
            prior = path / PROOF
            if native.exists() or (path / 'native-import.json').exists() or prior.exists() or (path / 'native-import.log').exists():
                proof = _json(_file(prior, path)) if prior.exists() else {}
                if (proof.get('schema') != SCHEMA or proof.get('job') != str(path)
                        or proof.get('native_import_verified') is not True
                        or proof.get('input_fingerprint') != fingerprint or not native.is_file()):
                    return {**result, 'status': 'current_native_model_in_use', 'message': '已有原生模型/导入记录未与本工具的当前输入和未编辑C2证据完整绑定，不能复用或覆盖。'}
                with _read_lease([_file(native, path)]):
                    if proof.get('native_model_fingerprint') != _fingerprint(native, path):
                        return {**result, 'status': 'current_native_model_in_use', 'message': '当前C2指纹或修改时间已改变，不能复用旧导入证据或覆盖。'}
                    checks = _read_native(path, payload['source_model'])
                    result.update(_native_summary(checks))
                    verified = result['native_geometry_verified'] and result['native_rigids_verified']
                    if (proof.get('native_model_fingerprint') != _fingerprint(native, path)
                            or _inputs(path) != fingerprint or adapter.job_path(job) != path or any(_protected(path))):
                        return {**result, 'status': 'current_native_model_in_use', 'message': '回读期间输入、原生模型或编辑/分析状态已改变，不能复用旧导入证据。'}
                    return {**result, 'status': 'already_imported' if verified else 'native_input_readback_mismatch',
                            'message': '已回读当前C2，无需重复转换。' if verified else '现存C2回读未通过，保留原文件且不重导。',
                            'native_import_verified': verified, 'native_model': str(native),
                            'input_fingerprint': fingerprint, 'proof': str(prior)}
            executable = adapter.INSTALL / 'Iecho.exe'
            if not executable.is_file():
                return {**result, 'status': 'native_import_not_available', 'message': '当前安装目录未找到Iecho.exe，未启动导入。', 'executable': str(executable)}
            result.update(import_attempted=True, input_fingerprint=fingerprint,
                          run_token=lease['token'], created_at=datetime.now(timezone.utc).isoformat(),
                          converter_executable=str(executable), converter_sha256=_sha(executable))
            try:
                conversion = adapter.convert_neutral_file(str(path))
            except BaseException as exc:
                if getattr(exc, 'native_converter_running', False):
                    release_lock = False
                raise
            result.update(conversion)
            result['import_started'] = conversion.get('pid') is not None
            if conversion.get('process_still_running'):
                release_lock = False
                result.update(status='native_import_indeterminate', message='本次Iecho尚未确认退出，保留公共锁；请核对自有进程和日志。', lock=lease['root_lock'])
            elif (_inputs(path) != fingerprint or adapter.job_path(job) != path
                  or conversion.get('cii_sha256') != fingerprint['model.cii']):
                result.update(status='native_import_input_changed', message='转换期间输入指纹变化；保留新产物，但不能把它认定为当前输入的已验证导入。')
            elif conversion.get('converter_accepted') is not True:
                result.update(status='native_import_failed', message='本次Iecho未正常生成完整C2，保留日志与产物供核查。')
            elif any(_protected(path)):
                result.update(status='current_native_model_in_use', message='转换期间出现编辑或分析产物，保留文件，不能认定仍为未编辑的导入模型。')
            else:
                with _read_lease([_file(native, path)]):
                    checks = _read_native(path, payload['source_model'])
                    result.update(_native_summary(checks))
                    result['native_model_fingerprint'] = _fingerprint(native, path)
                    if _inputs(path) != fingerprint or adapter.job_path(job) != path or any(_protected(path)):
                        result.update(status='current_native_model_in_use',
                                      message='原生回读期间出现输入、编辑或分析状态变化，保留产物而不认定已验证导入。')
                        _save(path / PROOF, result)
                        _save(path / 'native-import.json', result)
                        return {**result, 'proof': str(path / PROOF)}
                    for key, name in (('geometry', 'native-geometry.json'), ('rigids', 'native-rigids.json'), ('names', 'native-names.json')):
                        _save(path / name, checks[key])
                    verified = result['native_geometry_verified'] and result['native_rigids_verified']
                    result.update(status='native_model_created' if verified else 'native_input_readback_mismatch',
                                  native_import_verified=verified,
                                  message='已将当前model.cii导入并回读几何/刚性件；尚未进行错误检查或求解。' if verified else '转换器已生成C2，但独立原生回读未通过；保留产物，不重复覆盖。')
            _save(path / PROOF, result)
            _save(path / 'native-import.json', result)
            return {**result, 'proof': str(path / PROOF)}
    except (OSError, UnicodeError, ValueError, KeyError, TypeError) as exc:
        status = 'current_native_model_in_use' if isinstance(exc, OSError) and getattr(exc, 'winerror', None) in (32, 33) else 'native_import_failed' if result.get('import_attempted') else 'input_validation_failed'
        return {**result, 'status': status, 'message': str(exc), 'native_import_verified': False}
    finally:
        if release_lock:
            native_operations.release(lease)
