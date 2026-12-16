"""按当前文件重算静力分析前置条件；不写模型、不启动原生程序。

准备工况与原生工况回读是两份独立证据。旧 analysis_blockers 只保留历史
说明，不能替代当前检查，也不能通过清空列表绕过检查。
"""

from collections import Counter
from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
import re

from compare_rkr_results import normalize_case_identity
from document_card_check import verify_document_cards
from native_geometry import verify_native_geometry
from native_rigids import verify_native_rigids
from network_checks import check_model
from network_report import read_network_echo
from native_doc_verify import verify_native_forces, _same_option
from reporting import decode_text


SCHEMA = 'caesar-analysis-readiness/1'
ERROR_CHECK_SCHEMA = 'caesar-native-error-check/1'
LOAD_CASE_READBACK_SCHEMA = 'caesar-native-load-cases/1'
EXECUTION_PREPARATION_SCHEMA = 'caesar-execution-preparation/1'
MODEL_INPUTS = ('cards.json', 'model.cii', 'MODEL._A')
ANALYSIS_INPUTS = (*MODEL_INPUTS, 'MODEL._J')
EVIDENCE_FILES = {'error_check': 'native-error-check.json',
                  'load_case_readback': 'native-load-cases.json',
                  'execution_preparation': 'execution-preparation.json'}
_METHODS = {'ALGEBRAIC', 'SCALAR', 'SRSS', 'ABS', 'MAX', 'MIN', 'SIGNMAX', 'SIGNMIN'}
_STRESS_TYPES = {'HYD', 'OPE', 'SUS', 'OCC', 'EXP', 'HGR', 'FAT'}
_OUTPUT_TYPES = {'DFS', 'DF', 'DS', 'FS', 'D', 'F', 'S'}
_CONTROL_FIELDS = ('alternate_sus_occ', 'exclude', 'output_status', 'output_type')


def _json(path):
    def reject(value):
        raise ValueError('JSON包含非有限值：' + value)

    def unique(pairs):
        result = {}
        for name, value in pairs:
            if name in result:
                raise ValueError('JSON包含重复字段：' + name)
            result[name] = value
        return result
    return json.loads(path.read_text(encoding='utf-8-sig'), parse_constant=reject, object_pairs_hook=unique)


def _file(job, name, *, allow_empty=False):
    """仅接受本任务内的普通文件；零警告的WRN可为空，输入不可为空。"""
    path = job / name
    if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(job):
        raise ValueError(name + '不是本任务内的常规文件。')
    content = path.read_bytes()
    if not content and not allow_empty:
        raise ValueError(name + '为空，不能作为原生输入或执行证据。')
    stat = path.stat()
    return {'sha256': hashlib.sha256(content).hexdigest(), 'bytes': len(content), 'mtime_ns': stat.st_mtime_ns}


def input_fingerprints(job, *, include_load_cases=True):
    """供后端记录同一格式的输入SHA；调用方须在真实阶段完成时记录。"""
    path = Path(job).expanduser().resolve(strict=True)
    names = ANALYSIS_INPUTS if include_load_cases else MODEL_INPUTS
    return {name: _file(path, name)['sha256'] for name in names}


def _nonnegative_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _flag(value, field):
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    raise ValueError(field + '必须为布尔值或明确的0/1。')


def _case(row):
    """本次执行字段使用明确的原生目标值，不把原文缺项补成默认值。"""
    if not isinstance(row, dict):
        raise ValueError('本次工况记录必须为对象。')
    number, kind, expression = normalize_case_identity(row)
    if not 1 <= number <= 999:
        raise ValueError('静态工况编号必须在1..999内。')
    result = {'number': number, 'expression': expression}
    for field in _CONTROL_FIELDS:
        if field not in row or row[field] is None:
            raise ValueError(f'工况{number}缺少本次明确字段{field}。')
    alternate = _flag(row['alternate_sus_occ'], 'alternate_sus_occ')
    base = kind.removeprefix('ALT-')
    if base not in _STRESS_TYPES:
        raise ValueError(f'工况{number}的应力类型未适配。')
    if kind.startswith('ALT-') and not alternate:
        raise ValueError(f'工况{number}的Alt类型与独立复选值冲突。')
    if alternate and base not in ('SUS', 'OCC'):
        raise ValueError(f'工况{number}仅SUS/OCC可启用Alternate。')
    result.update(type='ALT-' + base if alternate else base, alternate_sus_occ=alternate,
                  exclude=_flag(row['exclude'], 'exclude'))
    result['output_status'] = str(row['output_status']).upper()
    result['output_type'] = str(row['output_type']).upper()
    if result['output_status'] not in ('KEEP', 'SUPPRESS') or result['output_type'] not in _OUTPUT_TYPES:
        raise ValueError(f'工况{number}输出状态或输出类型不在已适配枚举内。')
    if alternate:
        associated = row.get('associated_ope_case')
        if not _nonnegative_int(associated) or associated == 0:
            raise ValueError(f'工况{number}缺少明确关联的OPE工况。')
        result['associated_ope_case'] = associated
    dependencies = [int(value) for value in re.findall(r'\bL(\d+)\b', expression)]
    if dependencies:
        method = str(row.get('combination_method', '')).upper()
        if method not in _METHODS:
            raise ValueError(f'组合工况{number}缺少已适配的组合方法。')
        result['combination_method'] = method
    options = row.get('options', {})
    if not isinstance(options, dict):
        raise ValueError(f'工况{number}的options必须为对象。')
    # 全部显式请求选项均逐项比较；None只能表示未提供，不能变成已验证值。
    for field, value in options.items():
        if not isinstance(field, str) or not isinstance(value, (str, bool, int, float)):
            raise ValueError(f'工况{number}选项{field}缺少可比较的明确值。')
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError(f'工况{number}选项{field}不是有限值。')
    result['options'] = deepcopy(options)
    return result


def _cases(rows):
    if not isinstance(rows, list) or not rows:
        raise ValueError('必须提供非空的本次工况列表。')
    cases = [_case(row) for row in rows]
    numbers = [row['number'] for row in cases]
    if len(set(numbers)) != len(numbers):
        raise ValueError('工况编号重复，不能归并后视为完整。')
    if numbers != list(range(1, len(cases) + 1)):
        raise ValueError('工况须按原生行序连续编号，不能重排组合依赖。')
    seen, previous_ope, combination_seen = set(), None, False
    for row in cases:
        number = row['number']
        refs = [int(value) for value in re.findall(r'\bL(\d+)\b', row['expression'])]
        if any(reference not in seen for reference in refs):
            raise ValueError(f'工况{number}引用自身、后续或不存在的工况。')
        if not refs and combination_seen:
            raise ValueError('基本工况必须排在组合工况之前。')
        if row['alternate_sus_occ'] and row['associated_ope_case'] != previous_ope:
            raise ValueError(f'工况{number}的Alt关联不是此前最近的OPE工况。')
        if row['type'] == 'OPE':
            previous_ope = number
        combination_seen |= bool(refs)
        seen.add(number)
    return cases


def evaluate_analysis_readiness(job, *, error_check=None, load_case_readback=None, execution_preparation=None):
    """返回可计算的分析前置状态；可传入后端刚生成的证据，或读取同名JSON。

    三种证据均须声明schema/job/input_fingerprint。错误检查和执行准备绑定
    MODEL_INPUTS，工况回读绑定ANALYSIS_INPUTS。错误检查另须completed/errors/
    warnings和files中的MODEL.NTXT/MODEL.WRN指纹；原生工况须format_verified、
    reader_version、cases及空unknown_fields。本次准备数据须有完整执行cases。
    ready只表示允许进入分析，不表示已求解、源规范等价或工程合格。
    """
    result = {'schema': SCHEMA, 'job': str(Path(job).expanduser().resolve()), 'ready': False,
              'analysis_complete': False, 'ready_for_engineering_use': False,
              'checks': [], 'blockers': [], 'notes': [], 'current_fingerprints': {},
              'legacy_analysis_blockers': [], 'scope': '当前卡片/原生输入及静态工况的分析前置条件',
              'unverified_fields': ['材料库曲线、全部高级原生输入与源规范年份的工程等价性须另行核验。']}

    def checked(code, passed, message, **details):
        row = {'code': code, 'passed': passed is True, 'message': message, **details}
        result['checks'].append(row)
        if not row['passed']:
            result['blockers'].append({'code': code, 'message': message})
        return row['passed']

    try:
        original = Path(job).expanduser()
        if original.is_symlink():
            raise ValueError('任务目录不能为符号链接。')
        path = original.resolve(strict=True)
        if not path.is_dir():
            raise ValueError('任务路径不是目录。')
        # 各文件分别检查，避免缺_J时掩盖卡片或错误检查的真实状态。
        for name in ANALYSIS_INPUTS:
            try:
                result['current_fingerprints'][name] = _file(path, name)['sha256']
            except (OSError, ValueError) as exc:
                checked('input_file:' + name, False, str(exc))
        payload = _json(path / 'cards.json')
        if not isinstance(payload, dict) or payload.get('schema') != 'caesar-network/2':
            raise ValueError('当前分析前置检查只适配caesar-network/2模型。')
        result['legacy_analysis_blockers'] = deepcopy(payload.get('analysis_blockers', []))
        model = payload.get('source_model', {})
        static = check_model(model, payload.get('conditions', {}), payload.get('restraints', []))
        checked('static_model', static.get('summary', {}).get('static_valid') is True,
                '当前源模型静态检验必须无错误。', summary=static.get('summary'))
        card = verify_document_cards(path)
        checked('generated_cards', card.get('document_cards_match') is True,
                '当前cards.json与CII全部已适配卡片必须匹配。',
                mismatched=card.get('mismatched'), errors=card.get('errors', []))
        for name, verifier in (('native_geometry', verify_native_geometry), ('native_rigids', verify_native_rigids)):
            record = verifier(path / 'MODEL._A', model)
            checked(name, record.get('verified') is True, '当前原生' + ('几何' if name == 'native_geometry' else '刚性件') + '必须与请求匹配。',
                    failures=record.get('failures', []))
        try:
            # 原生_A的几何正确仍不能证明T/P或F卡正确，须独立读取本次NTXT。
            native_echo = read_network_echo(path / 'MODEL.NTXT', payload)
            native_forces = verify_native_forces(model, decode_text(path / 'MODEL.NTXT'))
            checked('native_input_echo', native_echo.get('mapped_fields_match') is True and native_forces.get('verified') is True,
                    '原生NTXT的已适配主卡温压与F1-F9须与当前请求匹配。',
                    basic_checks=len(native_echo.get('checks', [])), force_checks=native_forces.get('checks_total'))
        except (OSError, ValueError, TypeError, KeyError, IndexError) as exc:
            checked('native_input_echo', False, '原生NTXT回读未完成：' + str(exc))

        def evidence(record, kind, schema, names):
            if record is None:
                location = path / EVIDENCE_FILES[kind]
                try:
                    _file(path, EVIDENCE_FILES[kind])
                    record = _json(location)
                except (OSError, ValueError, TypeError) as exc:
                    checked(kind + '_unavailable', False, '缺少可核对的' + kind + '证据：' + str(exc))
                    return None
            if not isinstance(record, dict):
                checked(kind + '_invalid', False, kind + '证据必须为对象。')
                return None
            try:
                identity = record.get('job')
                bound = isinstance(identity, str) and Path(identity).expanduser().resolve() == path
                expected = {name: result['current_fingerprints'].get(name) for name in names}
                fingerprints = record.get('input_fingerprint')
                valid = record.get('schema') == schema and bound and all(expected.values()) and isinstance(fingerprints, dict)
                valid = valid and all(fingerprints.get(name) == digest for name, digest in expected.items())
                # 后端若声明了CFG等额外任务内依赖，也必须核对，不能只看四个标准名字。
                if valid:
                    valid = all(isinstance(name, str) and _file(path, name)['sha256'] == digest
                                for name, digest in fingerprints.items())
            except (OSError, ValueError, TypeError):
                valid = False
            if not checked(kind + '_bound', bool(valid), kind + '证据必须绑定当前任务、schema及全部对应输入SHA。'):
                return None
            return record

        error = evidence(error_check, 'error_check', ERROR_CHECK_SCHEMA, MODEL_INPUTS)
        if error is not None:
            valid = (error.get('completed') is True and _nonnegative_int(error.get('errors'))
                     and error.get('errors') == 0 and _nonnegative_int(error.get('warnings')))
            files = error.get('files', {})
            for name in ('MODEL.NTXT', 'MODEL.WRN'):
                try:
                    actual, recorded = _file(path, name, allow_empty=name == 'MODEL.WRN'), files.get(name, {})
                    valid = valid and isinstance(recorded, dict) and all(recorded.get(key) == actual[key] for key in actual)
                except (OSError, ValueError, AttributeError):
                    valid = False
            checked('native_error_check', bool(valid), '原生错误检查必须真实完成且零错误，NTXT/WRN须与当前文件指纹一致。',
                    errors=error.get('errors'), warnings=error.get('warnings'))
            if _nonnegative_int(error.get('warnings')) and error['warnings']:
                result['notes'].append(f"原生检查记录{error['warnings']}项警告；允许进入分析不表示工程审签通过。")

        prepared = evidence(execution_preparation, 'execution_preparation', EXECUTION_PREPARATION_SCHEMA, MODEL_INPUTS)
        actual = evidence(load_case_readback, 'load_case_readback', LOAD_CASE_READBACK_SCHEMA, ANALYSIS_INPUTS)
        expected_cases, actual_cases = None, None
        if prepared is not None:
            try:
                expected_cases = _cases(prepared.get('cases'))
                source = payload.get('load_cases_to_run')
                if not isinstance(source, list) or not source:
                    raise ValueError('当前卡片缺少明确计划工况。')
                planned = [normalize_case_identity(row, index=i) for i, row in enumerate(source, 1)]
                expected = [normalize_case_identity(row) for row in expected_cases]
                if len({row[0] for row in planned}) != len(planned) or Counter(planned) != Counter(expected):
                    raise ValueError('本次执行准备与当前计划的编号、类型或精确表达式不一致。')
                if any(row['exclude'] or row['output_status'] != 'KEEP' for row in expected_cases):
                    raise ValueError('当前计划的全部工况须执行并保留输出，不能Exclude或Suppress后声称计划完整。')
                checked('execution_cases', True, '本次执行要求与当前全部计划身份匹配。', cases=expected_cases)
            except (ValueError, TypeError, KeyError, OverflowError) as exc:
                expected_cases = None
                checked('execution_cases', False, str(exc))
        if actual is not None:
            available = (actual.get('format_verified') is True and isinstance(actual.get('reader_version'), str)
                         and bool(actual['reader_version'].strip()) and actual.get('unknown_fields') == [])
            if checked('native_load_cases_available', bool(available), '须由已适配原生读取器实际回读当前_J，未知格式或字段不得称已写入。'):
                try:
                    actual_cases = _cases(actual.get('cases'))
                except (ValueError, TypeError, KeyError, OverflowError) as exc:
                    checked('native_load_cases', False, str(exc))
        if expected_cases is not None and actual_cases is not None:
            # 实际读取器可返回更多高级选项；只对全部明确请求逐项核对，不宣称未请求项匹配。
            core = lambda row: {key: value for key, value in row.items() if key != 'options'}
            matches = [core(row) for row in expected_cases] == [core(row) for row in actual_cases]
            matches = matches and all(_same_option(value, observed['options'].get(name))
                                      for requested, observed in zip(expected_cases, actual_cases)
                                      for name, value in requested['options'].items())
            checked('native_load_cases', matches,
                    '原生回读须逐工况匹配全部明确执行字段、顺序及选项。', expected=expected_cases, actual=actual_cases)

        current = result['current_fingerprints']
        stable = all(_file(path, name)['sha256'] == digest for name, digest in current.items())
        checked('inputs_unchanged_during_check', stable, '检查期间输入不得变化。')
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError) as exc:
        checked('readiness_invalid', False, '分析前置检查未完整完成：' + str(exc))
    result['ready'] = bool(result['checks']) and not result['blockers']
    return result
