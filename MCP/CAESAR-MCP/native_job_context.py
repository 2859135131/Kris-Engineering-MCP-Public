"""持有原生双锁时短暂切换普通作业定位；调用方持久化凭证并在进程退出后还原。"""

import json
from pathlib import Path
from uuid import uuid4

import adapter

try:
    import winreg
except ImportError:
    winreg = None


SCHEMA = 'caesar-native-job-context/1'
REGISTRY_KEY = r'Software\Intergraph CAS\CAESAR II\11.00\Settings'
VALUE_NAMES = ('Default Data Path', 'JobName')
LEASE_FIELDS = ('token', 'job', 'operation', 'root_lock', 'job_lock', 'created_at')


def check_access():
    """只检查当前进程能否取得既有键的查询/写入句柄，不写值、不创建键。"""
    result = {'schema': 'caesar-native-job-context-access/1', 'available': False,
              'registry_key': REGISTRY_KEY, 'registry_write_attempted': False}
    if winreg is None:
        return {**result, 'status': 'unsupported', 'message': '当前环境不支持Windows注册表。'}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRY_KEY, 0,
                            winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE):
            pass
    except PermissionError as exc:
        return {**result, 'status': 'job_context_access_denied', 'error': str(exc),
                'message': '当前MCP进程无权写入CAESAR作业定位；编译临时目录修复不能改变运行身份权限。'}
    except OSError as exc:
        return {**result, 'status': 'job_context_access_unavailable', 'error': str(exc)}
    return {**result, 'available': True, 'status': 'job_context_access_available',
            'message': '已取得查询/写入句柄；实际事务仍须核验定位值、双锁和还原结果。'}


class NativeJobContextError(RuntimeError):
    """激活未成功；保留可序列化的部分事务，禁止调用方继续启动原生进程。"""

    def __init__(self, message, transaction):
        self.transaction = transaction
        self.manual_recovery_required = transaction['manual_recovery_required']
        super().__init__(message)


def _directory(value):
    path = Path(value)
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('作业目录必须是无路径跳转的绝对目录。')
    for part in (path, *path.parents):
        if part.is_symlink() or part.is_junction():
            raise ValueError('作业目录及其上级不能为符号链接或目录联接。')
    path = path.resolve(strict=True)
    if not path.is_dir():
        raise ValueError('作业目录必须是真实存在的目录。')
    return path


def _validate_lease(lease):
    if not isinstance(lease, dict) or any(not isinstance(lease.get(key), str) or not lease[key] for key in LEASE_FIELDS):
        raise ValueError('必须提供native_operations.acquire返回的完整lease。')
    owned = {key: lease[key] for key in LEASE_FIELDS}
    job = _directory(owned['job'])
    if adapter.job_path(job) != job:
        raise ValueError('lease.job不是当前任务的实际目录。')
    expected = {'root_lock': _directory(adapter.ROOT) / 'native-operation.lock',
                'job_lock': job / 'native-operation.lock'}
    for key, path in expected.items():
        if Path(owned[key]) != path or path.is_symlink() or not path.is_file() or path.stat().st_size > 16384:
            raise ValueError('原生双锁路径或文件无效：' + key)
        actual = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(actual, dict) or any(actual.get(field) != owned[field] for field in LEASE_FIELDS):
            raise ValueError('原生双锁所有权已变化：' + key)
    return job, owned


def _validated_context(directory, lease, stem):
    if stem != 'MODEL':
        raise ValueError('本期只支持MODEL作业名。')
    job, owned = _validate_lease(lease)
    target = _directory(directory)
    if not target.is_relative_to(job):
        raise ValueError('作业定位只允许lease.job本身或其内部目录。')
    return target, owned


def _read_values(key):
    return {name: dict(zip(('value', 'type'), winreg.QueryValueEx(key, name))) for name in VALUE_NAMES}


def _string_values(values):
    if set(values) != set(VALUE_NAMES):
        raise ValueError('事务必须恰好包含两个已授权的普通作业定位值。')
    for value in values.values():
        if (not isinstance(value, dict) or set(value) != {'value', 'type'}
                or not isinstance(value['value'], str) or type(value['type']) is not int
                or value['type'] not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ)):
            raise ValueError('作业定位只支持既有的REG_SZ或REG_EXPAND_SZ字符串。')


def _set_and_verify(key, name, value):
    winreg.SetValueEx(key, name, 0, value['type'], value['value'])
    if winreg.QueryValueEx(key, name) != (value['value'], value['type']):
        raise ValueError('注册表写入读回不一致：' + name)


def _rollback_written(key, transaction):
    """激活失败仅收回已尝试写入且仍为己方的值，不覆盖外部修改。"""
    conflicts = []
    for name in reversed(transaction['attempted_values']):
        try:
            _validate_lease(transaction['lease'])
            current = dict(zip(('value', 'type'), winreg.QueryValueEx(key, name)))
            original = transaction['original_values'][name]
            if current != original:
                if current != transaction['installed_values'][name]:
                    raise ValueError('当前值不再属于本操作。')
                _set_and_verify(key, name, original)
            transaction['restored_values'].append(name)
        except (OSError, UnicodeError, ValueError, TypeError):
            conflicts.append(name)
    transaction['conflicting_values'] = conflicts
    transaction['manual_recovery_required'] = bool(conflicts)
    transaction['restoration_status'] = 'manual_recovery_required' if conflicts else 'restored'


def activate(job_directory, lease, stem='MODEL'):
    """成功返回active事务；失败抛带部分凭证的异常，不创建注册表键或释放lease。"""
    transaction = {'schema': SCHEMA, 'transaction_id': uuid4().hex, 'registry_hive': 'HKEY_CURRENT_USER',
                   'registry_key': REGISTRY_KEY, 'status': 'unsupported', 'manual_recovery_required': False,
                   'original_values': {}, 'installed_values': {}, 'attempted_values': [],
                   'written_values': [], 'restored_values': [], 'conflicting_values': []}
    try:
        if winreg is None:
            raise ValueError('当前环境不支持Windows注册表。')
        directory, owned = _validated_context(job_directory, lease, stem)
        transaction.update(job_directory=str(directory), stem=stem, lease=owned)
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRY_KEY, 0, winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as key:
            original = _read_values(key)
            _string_values(original)
            transaction['original_values'] = original
            # GetFile拼接目录与文件名，按本机实测保留末尾反斜杠；原REG类型不变。
            transaction['installed_values'] = {
                VALUE_NAMES[0]: {'value': str(directory).rstrip('\\/') + '\\', 'type': original[VALUE_NAMES[0]]['type']},
                VALUE_NAMES[1]: {'value': stem, 'type': original[VALUE_NAMES[1]]['type']}}
            try:
                if _read_values(key) != original:
                    raise ValueError('切换前普通作业定位值已被外部修改。')
                for name in VALUE_NAMES:
                    _validated_context(directory, owned, stem)
                    if dict(zip(('value', 'type'), winreg.QueryValueEx(key, name))) != original[name]:
                        raise ValueError('切换前普通作业定位值已被外部修改：' + name)
                    if original[name] != transaction['installed_values'][name]:
                        transaction['attempted_values'].append(name)
                        _set_and_verify(key, name, transaction['installed_values'][name])
                        transaction['written_values'].append(name)
                if _read_values(key) != transaction['installed_values']:
                    raise ValueError('作业定位切换后整体读回不一致。')
                _validated_context(directory, owned, stem)
            except (OSError, UnicodeError, ValueError, TypeError) as exc:
                _rollback_written(key, transaction)
                transaction.update(status='manual_recovery_required' if transaction['manual_recovery_required'] else 'activation_failed',
                                   error=str(exc))
                raise NativeJobContextError(str(exc), transaction) from exc
        transaction['status'] = 'active'
        return transaction
    except NativeJobContextError:
        raise
    except (OSError, UnicodeError, ValueError, TypeError) as exc:
        if transaction['attempted_values'] and transaction.get('restoration_status') != 'restored':
            transaction.update(status='manual_recovery_required', manual_recovery_required=True,
                               restoration_status='manual_recovery_required')
        transaction['error'] = str(exc)
        if isinstance(exc, PermissionError) and not transaction['attempted_values']:
            transaction.update(status='activation_failed', failure_kind='job_context_access_denied',
                               error='当前MCP进程无权打开CAESAR作业定位注册表进行写入；'
                                     '这是运行身份权限问题，不是桥接编译失败。未写入定位值，未更改系统权限。'
                                     '原始错误：' + str(exc))
        raise NativeJobContextError(transaction['error'], transaction) from exc


def restore(transaction):
    """调用方确认进程结束后显式调用；冲突返回manual_recovery_required并保留凭证。"""
    try:
        result = json.loads(json.dumps(transaction, ensure_ascii=False, allow_nan=False))
        if not isinstance(result, dict) or result.get('schema') != SCHEMA:
            raise ValueError('作业定位事务格式无效。')
    except (TypeError, ValueError) as exc:
        return {'schema': SCHEMA, 'status': 'manual_recovery_required', 'manual_recovery_required': True, 'error': str(exc)}
    if result.get('status') == 'restored' or (result.get('status') in ('unsupported', 'activation_failed')
                                            and not result.get('manual_recovery_required')):
        return result
    try:
        if winreg is None or result.get('registry_hive') != 'HKEY_CURRENT_USER' or result.get('registry_key') != REGISTRY_KEY:
            raise ValueError('作业定位事务的注册表范围无效或不可用。')
        directory, _ = _validated_context(result['job_directory'], result['lease'], result['stem'])
        _string_values(result['original_values'])
        _string_values(result['installed_values'])
        if (result['installed_values'][VALUE_NAMES[0]]['value'] != str(directory).rstrip('\\/') + '\\'
                or result['installed_values'][VALUE_NAMES[1]]['value'] != 'MODEL'
                or any(result['installed_values'][name]['type'] != result['original_values'][name]['type'] for name in VALUE_NAMES)
                or not isinstance(result.get('written_values'), list)
                or any(name not in VALUE_NAMES for name in result['written_values'])):
            raise ValueError('作业定位事务的目标值或写入凭证无效。')
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRY_KEY, 0, winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as key:
            current = _read_values(key)
            conflicts = [name for name in VALUE_NAMES if current[name] != result['installed_values'][name]]
            if conflicts:
                result['conflicting_values'] = conflicts
                raise ValueError('普通作业定位值已被外部修改，未执行还原。')
            for name in reversed(result['written_values']):
                _validate_lease(result['lease'])
                if dict(zip(('value', 'type'), winreg.QueryValueEx(key, name))) != result['installed_values'][name]:
                    result['conflicting_values'] = [name]
                    raise ValueError('还原期间普通作业定位值已被外部修改：' + name)
                _set_and_verify(key, name, result['original_values'][name])
                result['restored_values'].append(name)
            if _read_values(key) != result['original_values']:
                raise ValueError('普通作业定位还原后整体读回不一致。')
        result.update(status='restored', restoration_status='restored', manual_recovery_required=False)
    except (OSError, UnicodeError, ValueError, TypeError, KeyError) as exc:
        result.update(status='manual_recovery_required', restoration_status='manual_recovery_required',
                      manual_recovery_required=True, error=str(exc))
    return result
