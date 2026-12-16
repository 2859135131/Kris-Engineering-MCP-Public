"""已核实2019版本的工况桥接；编译自有源码，厂商程序集保持原件。

调用方持有原生双锁及作业定位事务。本模块不切换注册表，不释放锁，
也不把Analyze准备成功当作计算或应力结果已经完成。
"""

import hashlib
import json
import math
import os
from pathlib import Path
import re
from uuid import uuid4

import adapter
from compare_rkr_results import normalize_case_identity


SOURCE = Path(__file__).resolve().parent / 'native_bridge' / 'slce_worker.cs'
REQUEST_SCHEMA = 'caesar-native-load-cases-request/1'
RESULT_SCHEMA = 'caesar-native-load-cases-worker/1'
BUILD_SCHEMA = 'caesar-native-bridge-build/1'
PROFILE_PINS = {
    'SLCEData.dll': '06fa74d61a2c0297eb02d1426fdecd5e8a9b19690567b8891095fde26d3972ec',
    'SLCEDataHandler.dll': '3f6ee02a87b351f68d8a1fc041e045786e01b07a5412cade65ae554815cb5f68',
    'SLCEditor.exe': 'f6a26df3985bbd2f1de721f4566d6939c578cc050eb014f82e53baf0b1ba674d',
}
ENUM_FIELDS = ('stress_type', 'output_status', 'output_type', 'combination_method',
               'hanger_stiffness', 'elastic_modulus', 'elbow_stiffening_pressure',
               'elbow_stiffening_elastic_modulus', 'sus_occ_case_sh',
               'flange_analysis_temperature', 'limit_state_load_type')
FIELDS = ('number', 'exclude', 'name', 'definition', 'stress_type', 'alternate_sus_occ',
          'load_cycles', 'output_status', 'output_type', 'combination_method',
          'snubbers_active', 'hanger_stiffness', 'elastic_modulus',
          'elbow_stiffening_pressure', 'elbow_stiffening_elastic_modulus',
          'sus_occ_case_sh', 'friction_multiplier', 'occ_load_factor',
          'flange_analysis_temperature', 'limit_state_load_type')
# 本机11.0.0.4800程序集元数据中的公开枚举，来自runs/slce-metadata.json。
_ENUMS = {
    'stress_type': dict(zip(('EXP', 'SUS', 'OCC', 'OPE', 'HGR', 'FAT', 'HYD', 'CRP', 'K1P', 'K1SR',
                             'K2P', 'K2SA', 'K2SR', 'K2L', 'LMST'), range(15))),
    'output_status': {'Keep': 0, 'Suppress': 1},
    'output_type': dict(zip(('DFS', 'DF', 'DS', 'FS', 'D', 'F', 'S'), range(7))),
    'combination_method': dict(zip(('Algebraic', 'Scalar', 'SRSS', 'Abs', 'Max', 'Min', 'SignMax', 'SignMin'), range(8))),
    'hanger_stiffness': {'Rigid': 0, 'Ignore': 1, 'AsDesigned': 2},
    'elastic_modulus': {'EC': 0, **{f'EH{i}': i for i in range(1, 10)}},
    'elbow_stiffening_pressure': {'PMax': 0, 'None': 1, **{f'P{i}': i + 1 for i in range(1, 10)}, 'PHydro': 11},
    'sus_occ_case_sh': {'Sh_Min': 0, **{f'Sh{i}': i for i in range(1, 10)}},
    'flange_analysis_temperature': {'None': 0, **{f'T{i}': i for i in range(1, 10)}, 'TMax': 10, 'TAmb': 11},
    'limit_state_load_type': dict(zip(('None', 'Empty', 'WaterFilled', 'TestHydro', 'Operation', 'Environment'), range(6))),
}
_ENUMS['elbow_stiffening_elastic_modulus'] = dict(_ENUMS['elastic_modulus'])
_ENUMS = {field: {**values, 'UNDEFINED': -1} for field, values in _ENUMS.items()}
_FLAGS = {'exclude', 'alternate_sus_occ', 'snubbers_active'}
_OPTIONAL_NUMBERS = {'friction_multiplier', 'occ_load_factor'}
_LEASE_FIELDS = {'token', 'job', 'operation', 'root_lock', 'job_lock', 'created_at'}


class NativeWorkerError(ValueError):
    """保留未确认退出的阶段记录，外层不得因异常丢失持锁判断。"""

    def __init__(self, message, process):
        super().__init__(message)
        self.process = process
        self.execution = {'success': False, 'process': process}


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _no_links(path):
    if any(part.is_symlink() or part.is_junction() for part in (path, *path.parents)):
        raise ValueError('原生桥路径不能经过符号链接或目录联接。')


def _regular(path, parent=None):
    _no_links(path)
    if not path.is_file() or (parent is not None and not path.resolve().is_relative_to(parent)):
        raise ValueError('所需文件不是约定目录内的常规文件：' + str(path))
    return path


def verify_profile(install=None):
    """只读校验已固定的程序集构建，不加载程序集；可在PIERCK前调用。"""
    install = Path(adapter.INSTALL if install is None else install)
    files, failures = [], []
    for name, expected in PROFILE_PINS.items():
        path = install / name
        try:
            _regular(path)
            actual = sha(path)
            match = actual == expected
            files.append({'name': name, 'path': str(path), 'sha256': actual,
                          'expected_sha256': expected, 'matches': match})
            if not match:
                failures.append(name + '不是已验证的2019程序集构建。')
        except (OSError, ValueError) as exc:
            files.append({'name': name, 'path': str(path), 'matches': False, 'error': str(exc)})
            failures.append(name + '缺失、不可读或经过链接。')
    return {'schema': 'caesar-native-slce-profile/1', 'profile': '2019/11.0.0.4800',
            'install_directory': str(install), 'verified': not failures, 'files': files, 'failures': failures}


def _write_new(path, value):
    with path.open('x', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')


def _json(path):
    def unique(pairs):
        value = {}
        for name, item in pairs:
            if name in value:
                raise ValueError('JSON包含重复字段：' + name)
            value[name] = item
        return value
    def reject(value):
        raise ValueError('JSON包含非有限值：' + value)
    return json.loads(path.read_text(encoding='utf-8-sig'), object_pairs_hook=unique,
                      parse_constant=reject)


def _compiler():
    framework = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Microsoft.NET' / 'Framework' / 'v4.0.30319'
    return framework / 'csc.exe', [framework / 'System.Web.Extensions.dll', framework / 'System.Xaml.dll', framework / 'WPF' / 'WindowsBase.dll',
                                 framework / 'WPF' / 'PresentationCore.dll', framework / 'WPF' / 'PresentationFramework.dll']


def _source_path(source):
    original = Path(source)
    _no_links(original)
    source = original.resolve(strict=True)
    if source.parent != SOURCE.parent.resolve() or source.suffix != '.cs':
        raise ValueError('桥接源码必须来自仓库native_bridge目录。')
    return _regular(source)


def _cached_build(job, record, *, proof=None):
    if not isinstance(record, dict) or record.get('schema') != BUILD_SCHEMA:
        raise ValueError('桥接编译记录schema无效。')
    source = _source_path(record['source'])
    version = sha(source)
    directory = job / 'native-bridge' / (source.stem + '-' + version[:16])
    attempt = record.get('build_attempt')
    if attempt is not None:
        if not isinstance(attempt, str) or re.fullmatch(r'attempt-[a-f0-9]{32}', attempt) is None:
            raise ValueError('桥接编译尝试目录无效。')
        directory = directory / attempt
    expected = directory / (source.stem + '.exe')
    executable = _regular(Path(record['executable']), job)
    if (executable.resolve() != expected.resolve() or record.get('source_sha256') != version
            or sha(executable) != record.get('executable_sha256')):
        raise ValueError('现存桥接程序未绑定当前job、源码和编译产物指纹。')
    compiler, _ = _compiler()
    if Path(record.get('compiler', '')).resolve() != compiler.resolve() or sha(_regular(compiler)) != record.get('compiler_sha256'):
        raise ValueError('桥接编译器记录或当前编译器指纹不同。')
    process = record.get('process', {})
    if process.get('status') != 'completed' or type(process.get('exit_code')) is not int or process['exit_code'] != 0:
        raise ValueError('桥接程序缺少成功编译阶段记录。')
    if proof is not None and _json(_regular(proof, job)) != record:
        raise ValueError('传入build与当前job持久编译记录不同。')
    return record


def build_worker(job, *, source=SOURCE):
    """在任务内部编译x86自有桥；编译文件不是厂商程序的副本或补丁。"""
    from native_process import run_stage
    path = adapter.job_path(job)
    source = _source_path(source)
    version = sha(source)
    build = path / 'native-bridge' / (source.stem + '-' + version[:16])
    _no_links(build)
    build.mkdir(parents=True, exist_ok=True)
    _no_links(build)
    index = build / 'build.json'
    if index.exists() or index.is_symlink():
        cached = _cached_build(path, _json(_regular(index, path)))
        return _cached_build(path, cached, proof=Path(cached['executable']).parent / 'build.json')
    # 失败日志或无凭据exe保留原状，重新编译到独立目录，不能直接采信手工产物。
    attempt = 'attempt-' + uuid4().hex
    build = build / attempt
    build.mkdir()
    _no_links(build)
    temporary = build / 'temp'
    temporary.mkdir()
    executable, proof = build / (source.stem + '.exe'), build / 'build.json'
    compiler, references = _compiler()
    if not compiler.is_file() or any(not item.is_file() for item in references):
        raise ValueError('缺少本机32位.NET Framework 4编译器或WPF资源程序集。')
    for item in (compiler, *references):
        _regular(item)
    argv = [str(compiler), '/nologo', '/target:exe', '/platform:x86', '/optimize+',
            '/out:' + str(executable), *['/reference:' + str(item) for item in references], str(source)]
    process = run_stage(argv, cwd=build, log=build / 'compile.log', timeout_seconds=30,
                        temp_directory=temporary)
    if type(process.get('exit_code')) is not int or process.get('exit_code') != 0 or process.get('status') != 'completed' or not executable.is_file():
        raise NativeWorkerError('自有桥编译未完成，请检查：' + str(build / 'compile.log'), process)
    if sha(source) != version:
        raise NativeWorkerError('编译期间桥接源码已改变，不能创建有效缓存。', process)
    record = {'schema': BUILD_SCHEMA, 'source': str(source), 'source_sha256': version,
              'executable': str(executable), 'executable_sha256': sha(executable),
              'compiler': str(compiler), 'compiler_sha256': sha(compiler), 'process': process,
              'build_attempt': attempt}
    try:
        _write_new(proof, record)
        _write_new(index, record)
    except (OSError, ValueError, TypeError) as exc:
        # 产物已退出但凭据保存失败，也必须把实际进程退出记录交给外层。
        raise NativeWorkerError('桥接编译已结束，但编译凭据保存失败：' + str(exc), process) from exc
    return record


def run_worker(job, lease, operation, *, cases=None, timeout_seconds=30, build=None):
    """返回实际进程与JSON证据；独立新进程read才是已保存_J的回读。"""
    from native_process import run_stage
    if operation not in ('read', 'apply_cases', 'save_roundtrip', 'prepare_analysis'):
        raise ValueError('未知工况操作。')
    path = adapter.job_path(job)
    _check_lease(path, lease)
    profile = verify_profile()
    if profile['verified'] is not True:
        raise ValueError('当前安装不是已验证的2019工况桥构建：' + '; '.join(profile['failures']))
    native_a, native_j = path / 'MODEL._A', path / 'MODEL._J'
    a_digest = sha(_regular(native_a, path))
    if not native_a.stat().st_size:
        raise ValueError('原生_A不能为空。')
    present_j = native_j.exists() or native_j.is_symlink()
    if present_j:
        _regular(native_j, path)
    j_digest = sha(native_j) if present_j and native_j.stat().st_size else None
    if operation in ('read', 'save_roundtrip') and j_digest is None:
        raise ValueError('read/roundtrip必须读取已保存且非空的_J，不能把建议工况当已保存输入。')
    if cases is not None:
        if operation not in ('apply_cases', 'prepare_analysis'):
            raise ValueError('只读或roundtrip操作不能携带覆盖工况。')
        cases = _validate_request_rows(cases)
    elif operation == 'apply_cases' or (operation == 'prepare_analysis' and j_digest is None):
        raise ValueError('首次应用或准备工况必须有明确cases。')
    build = build or build_worker(path)
    executable = Path(build['executable'])
    _cached_build(path, build, proof=executable.parent / 'build.json')
    request = path / ('native-' + operation + '-' + uuid4().hex + '.request.json')
    output = request.with_name(request.name.replace('.request.json', '.result.json'))
    data = {'schema': REQUEST_SCHEMA, 'job_directory': str(path), 'lease': lease,
            'parent_root': str(Path(adapter.ROOT).resolve()),
            'operation': operation, 'model_a_sha256': a_digest,
            'model_j_sha256': j_digest,
            'install_directory': str(adapter.INSTALL)}
    if cases is not None:
        data['cases'] = cases
    _write_new(request, data)
    request_digest = sha(request)
    stage = run_stage([str(executable), str(request), str(output)], cwd=path,
                      log=request.with_suffix('.log'), timeout_seconds=timeout_seconds)
    result, digest, reasons = None, None, []
    try:
        if not output.exists():
            raise ValueError('worker没有生成结果JSON。')
        _regular(output, path)
        if output.stat().st_size > 16 * 1024 * 1024:
            raise ValueError('worker结果超过16MiB上限。')
        result = _json(output)
        digest = sha(output)
        reasons.extend(_validate_worker_result(path, lease, operation, data, result))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError) as exc:
        reasons.append(str(exc))
    valid = (stage.get('status') == 'completed' and type(stage.get('exit_code')) is int
             and stage['exit_code'] == 0 and not reasons)
    return {'schema': 'caesar-native-worker-execution/1', 'success': valid, 'operation': operation,
            'request': str(request), 'request_sha256': request_digest, 'result_file': str(output),
            'result_sha256': digest, 'process': stage, 'result': result, 'validation_errors': reasons}


def _check_lease(path, lease):
    if (not isinstance(lease, dict) or set(lease) != _LEASE_FIELDS
            or any(not isinstance(value, str) or not value for value in lease.values())):
        raise ValueError('必须提供完整native_operations六字段lease。')
    job = adapter.job_path(lease['job'])
    root = Path(adapter.ROOT).resolve()
    if (not path.is_relative_to(job) or Path(lease['root_lock']) != root / 'native-operation.lock'
            or Path(lease['job_lock']) != job / 'native-operation.lock'):
        raise ValueError('lease的当前job或软件根锁路径不匹配。')
    for field in ('root_lock', 'job_lock'):
        lock = _regular(Path(lease[field]))
        if lock.stat().st_size > 16384 or _json(lock) != lease:
            raise ValueError('native_operations锁的所有权或六字段已变化。')


def _validate_worker_result(path, lease, operation, request, result):
    _check_lease(path, lease)
    statuses = {'read': 'native_load_cases_read', 'apply_cases': 'native_load_cases_saved_pending_new_process_readback',
                'save_roundtrip': 'native_load_cases_saved_pending_new_process_readback',
                'prepare_analysis': 'native_analysis_prepared_pending_solver'}
    if (not isinstance(result, dict) or result.get('schema') != RESULT_SCHEMA
            or result.get('operation') != operation or result.get('status') != statuses[operation]
            or Path(result.get('job_directory', '')) != path
            or Path(result.get('parent_root', '')) != Path(adapter.ROOT).resolve()
            or result.get('lease_token') != lease['token']
            or result.get('cleanup_error') or result.get('final_fingerprint_error') or result.get('error')
            or result.get('unknown_fields') != [] or result.get('solver_invoked') is not False):
        raise ValueError('worker状态、schema、作业/软件根或清理证据不匹配。')
    current_a = sha(_regular(path / 'MODEL._A', path))
    current_j = sha(_regular(path / 'MODEL._J', path))
    if not (path / 'MODEL._J').stat().st_size:
        raise ValueError('worker未产生非空持久_J。')
    if (current_a != request['model_a_sha256'] or result.get('model_a_sha256') != current_a
            or result.get('final_model_a', {}).get('sha256') != current_a
            or result.get('file_sha256') != current_j
            or any(result.get(field, {}).get('sha256') != current_j for field in ('output_j', 'final_j'))):
        raise ValueError('worker结果未绑定当前且未改变的_A及实际保存_J。')
    if request['model_j_sha256'] is not None and result.get('input_j', {}).get('sha256') != request['model_j_sha256']:
        raise ValueError('worker输入_J摘要与请求不同。')
    if operation == 'read' and (current_j != request['model_j_sha256'] or result.get('format_verified') is not True
                                or result.get('persisted_readback_verified') is not True):
        raise ValueError('read没有证明当前持久_J的独立只读回显。')
    if operation == 'prepare_analysis' and result.get('analysis_prepared') is not True:
        raise ValueError('worker没有完成明确分析准备。')
    rows = result.get('cases')
    normalize_readback(rows)
    if type(result.get('case_count')) is not int or result['case_count'] != len(rows):
        raise ValueError('worker工况数量与实际20字段回显不同。')
    return []


def enum_name(value):
    if (isinstance(value, dict) and set(value) == {'name', 'code'}
            and isinstance(value['name'], str) and value['name'] and type(value['code']) is int):
        return value['name']
    if isinstance(value, str) and value:
        return value
    raise ValueError('原生枚举缺少明确name/code。')


def _enum(value, field):
    supplied = enum_name(value)
    names = [name for name in _ENUMS[field] if name.casefold() == supplied.casefold()]
    if len(names) != 1 or (isinstance(value, dict) and value['code'] != _ENUMS[field][names[0]]):
        raise ValueError(field + '不是已核实的原生枚举，或name/code冲突。')
    return names[0]


def _fields(row):
    result = {}
    for field, value in row.items():
        if field not in FIELDS:
            raise ValueError('工况包含未适配字段：' + field)
        if field in ENUM_FIELDS:
            value = _enum(value, field)
        elif field in _FLAGS:
            if type(value) is not bool:
                raise ValueError(field + '必须为明确布尔值。')
        elif field == 'number':
            if type(value) is not int or not 1 <= value <= 999:
                raise ValueError('工况编号必须为1..999整数，不能使用布尔值。')
        elif field == 'load_cycles':
            if value is not None and (type(value) is not int or not 0 <= value <= 2147483647):
                raise ValueError('load_cycles须为非负Int32或null。')
        elif field in _OPTIONAL_NUMBERS:
            if value is not None:
                try:
                    valid = type(value) in (int, float) and math.isfinite(value)
                except OverflowError:
                    valid = False
                if not valid:
                    raise ValueError(field + '须为有限数值或null。')
        elif field == 'name':
            if value is not None and not isinstance(value, str):
                raise ValueError('name须为字符串或null。')
        elif not isinstance(value, str) or not value:
            raise ValueError('definition须为非空字符串。')
        result[field] = value
    return result


def _references(expression, number):
    matches = list(re.finditer(r'([+-]?)(\d+(?:\.\d*)?|\.\d+)?([A-Z]+\d*)', expression))
    end, refs = 0, []
    for index, term in enumerate(matches):
        if term.start() != end or (index and not term[1]):
            raise ValueError('工况表达式含未适配语法或缺少运算符。')
        end = term.end()
        if term[2] and not math.isfinite(float(term[2])):
            raise ValueError('工况系数不是有限值。')
        if re.fullmatch(r'L\d+', term[3]):
            reference = int(term[3][1:])
            if not 1 <= reference < number:
                raise ValueError('组合工况只能引用此前已存在的工况。')
            refs.append(reference)
    if not matches or end != len(expression):
        raise ValueError('工况表达式含未适配字符。')
    return refs


def _validate_request_rows(rows):
    if not isinstance(rows, list) or not 1 <= len(rows) <= 999:
        raise ValueError('工况必须为1..999条记录。')
    result, previous, combination = [], None, False
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict) or not {'number', 'definition', 'stress_type'}.issubset(row):
            raise ValueError('每个工况须明确number/definition/stress_type。')
        row = _fields(row)
        number, kind, expression = normalize_case_identity({'number': row['number'], 'type': row['stress_type'],
                                                            'expression': row['definition']})
        if number != index or kind == 'UNDEFINED':
            raise ValueError('工况须从1连续编号且明确应力类型。')
        refs = _references(expression, number)
        if combination and not refs:
            raise ValueError('基本工况必须排在组合工况前。')
        combination |= bool(refs)
        if row.get('alternate_sus_occ', False) and (kind not in ('SUS', 'OCC') or previous != 'OPE'):
            raise ValueError('Alt-SUS/OCC必须紧邻此前OPE。')
        if refs and row.get('combination_method') == 'UNDEFINED':
            raise ValueError('组合工况不能使用UNDEFINED组合算法。')
        row['definition'] = expression
        result.append(row); previous = kind
    return result


def normalize_readback(rows):
    """保留全部20字段作选项证据，另提供统一身份供分析检查使用。"""
    if not isinstance(rows, list) or not rows or len(rows) > 999:
        raise ValueError('原生工况回读为空。')
    result, last_ope = [], None
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict) or set(row) != set(FIELDS) or row.get('number') != index:
            raise ValueError('原生工况字段或顺序不完整。')
        flat = _fields(row)
        if flat['stress_type'] == 'UNDEFINED' or flat['output_status'] == 'UNDEFINED' or flat['output_type'] == 'UNDEFINED':
            raise ValueError('原生物理工况的类型和输出控制必须明确。')
        kind = flat['stress_type'].upper()
        if flat['alternate_sus_occ']:
            kind = 'ALT-' + kind
        number, kind, expression = normalize_case_identity({'number': index, 'type': kind, 'expression': flat['definition']})
        case = {'number': number, 'type': kind, 'expression': expression,
                'alternate_sus_occ': flat['alternate_sus_occ'], 'exclude': flat['exclude'],
                'output_status': flat['output_status'].upper(), 'output_type': flat['output_type'].upper(),
                'options': {key: value for key, value in flat.items()
                            if key not in ('number', 'definition', 'stress_type', 'alternate_sus_occ',
                                           'exclude', 'output_status', 'output_type', 'combination_method')
                            and value is not None}}
        if kind == 'OPE':
            last_ope = number
        if flat['alternate_sus_occ']:
            if last_ope != number - 1:
                raise ValueError('Alt-SUS/OCC没有紧邻的OPE关联工况。')
            case['associated_ope_case'] = last_ope
        if flat['combination_method'] != 'UNDEFINED':
            case['combination_method'] = flat['combination_method'].upper()
        result.append(case)
    _validate_request_rows([_fields(row) for row in rows])
    return result


def requested_cases(payload, overrides=None):
    """源工况身份覆盖原生建议值；缺失高级项由原生默认并记录，不冒充PDF值。"""
    planned = payload['load_cases_to_run'] if 'load_cases_to_run' in payload else payload.get('source_model', {}).get('load_cases')
    if not isinstance(planned, list) or not planned:
        raise ValueError('模型没有明确静态工况，不能猜测分析组合。')
    source = []
    for i, original in enumerate(planned, 1):
        record = dict(original) if isinstance(original, dict) else original
        if isinstance(record, dict) and 'expression' not in record:
            record['expression'] = record.get('definition')
        identity = normalize_case_identity(record, index=i)
        if isinstance(original, dict) and 'definition' in original:
            check = normalize_case_identity({'number': identity[0], 'type': identity[1], 'expression': original['definition']})
            if check != identity:
                raise ValueError('源工况expression/definition有冲突。')
        source.append(identity)
    if [row[0] for row in source] != list(range(1, len(source) + 1)):
        raise ValueError('静态工况必须连续编号并保持源文顺序。')
    rows, provenance, unmapped = [], [], []
    for original, (number, kind, expression) in zip(planned, source):
        alternate = kind.startswith('ALT-')
        supplied = {key: value for key, value in original.items() if key in FIELDS} if isinstance(original, dict) else {}
        nested = original.get('options', {}) if isinstance(original, dict) else {}
        if not isinstance(nested, dict) or set(nested) - (set(FIELDS) - {'number', 'definition', 'stress_type'}):
            raise ValueError('源工况options含未适配字段。')
        for key, value in nested.items():
            if key in supplied and _fields({key: value}) != _fields({key: supplied[key]}):
                raise ValueError('源工况同名选项存在冲突：' + key)
            supplied[key] = value
        if 'alternate_sus_occ' in supplied:
            flag = _fields({'alternate_sus_occ': supplied['alternate_sus_occ']})['alternate_sus_occ']
            if alternate and not flag:
                raise ValueError('源Alt类型与alternate_sus_occ冲突。')
            alternate = flag
        row = {'number': number, 'definition': expression, 'stress_type': kind.removeprefix('ALT-'),
               'alternate_sus_occ': alternate, 'exclude': False, 'output_status': 'Keep',
               'output_type': 'S' if alternate else 'DFS'}
        if _references(expression, number):
            # 这是本次试算的明确策略，PDF没有组合算法时仍须列为待核验。
            row['combination_method'] = 'Algebraic'
        choices = {field: 'current_cards_plan' if field in ('number', 'definition', 'stress_type', 'alternate_sus_occ')
                   else 'trial_execution_policy' for field in row}
        for key, value in supplied.items():
            if key not in ('number', 'definition', 'stress_type', 'alternate_sus_occ'):
                row[key] = value
                choices[key] = 'current_cards_plan'
        rows.append(row)
        provenance.append({'number': number, 'identity': 'current_cards_plan',
                           'fields': choices,
                           'exclude_output_and_unspecified_combination_method': 'trial_execution_policy',
                           'unrequested_fields': 'native_recommendation_or_constructor_default'})
        if isinstance(original, dict) and original.get('raw_options'):
            unmapped.append({'number': number, 'raw_options': original['raw_options'],
                            'note': '源文字选项尚未映射为20字段请求，不得认定与实际原生默认等价。'})
    rows = _validate_request_rows(rows)
    identities = [(row['number'], ('ALT-' if row['alternate_sus_occ'] else '') + row['stress_type'], row['definition']) for row in rows]
    if overrides is not None:
        if not isinstance(overrides, list) or len(overrides) != len(rows):
            raise ValueError('工况覆盖必须逐行提供当前全部工况。')
        merged = []
        for index, (base, item) in enumerate(zip(rows, overrides)):
            if not isinstance(item, dict) or set(item) - set(FIELDS):
                raise ValueError('工况覆盖含未适配字段。')
            row = _fields({**base, **item})
            actual = normalize_case_identity({'number': row['number'],
                'type': enum_name(row['stress_type']), 'expression': row['definition']})
            actual = (actual[0], ('ALT-' if row['alternate_sus_occ'] else '') + actual[1], actual[2])
            if actual != identities[index]:
                raise ValueError('分析工具不能改变源工况身份；请先修改模型计划。')
            merged.append(row)
            provenance[index]['fields'].update({key: 'call_override' for key in item})
        rows = _validate_request_rows(merged)
    return {'cases': rows, 'provenance': provenance,
            'unmapped_source_options': unmapped,
            'note': '未指定高级工况选项采用原生建议或默认，另存实际20字段回读供核查；不表示与源PDF设置完全相同。'}
