"""只读解析厂商 DRVOUT 生成的静力 XML；不运行求解器，也不填补缺失结果。"""

from __future__ import annotations

import hashlib
import math
from pathlib import Path
import re
import xml.etree.ElementTree as ET

from compare_rkr_results import FTLBF_NM, LBF_N, PSI_MPA, normalize_case_identity


SCHEMA = 'caesar-native-xml-results/1'
PARSER_VERSION = '1'
MAX_XML_BYTES = 64 * 1024 * 1024
REPORTS = {
    'DISPLACEMENT_REPORT': ('displacements', 'displacement_rows'),
    'RESTRAINT_REPORT': ('restraints', 'restraint_rows'),
    'GLOBAL_FORCE_REPORT': ('global_forces', 'global_force_rows'),
    'LOCAL_FORCE_REPORT': ('local_forces', 'local_force_rows'),
    'STRESS_REPORT': ('stresses', 'stress_rows'),
}
STRESS_TAGS = {
    'AXIAL_STRESS': 'axial_stress_mpa',
    'BENDING_STRESS': 'bending_mpa',
    'TORSION_STRESS': 'torsion_mpa',
    'HOOP_STRESS': 'hoop_stress_mpa',
    'MAX_STRESS_INTENSITY': 'max_stress_intensity_mpa',
    'CODE_STRESS': 'code_stress_mpa',
    'ALLOWABLE_STRESS': 'allowable_mpa',
    'SIF_IN_PLANE': 'sif_in_plane',
    'SIF_OUT_PLANE': 'sif_out_plane',
    'PERCENTAGE': 'ratio_percent',
}
_FACTORS = {
    'translation': {'in': 25.4, 'mm': 1.0},
    'rotation': {'deg': math.pi / 180, 'rad': 1.0},
    'force': {'lb': LBF_N, 'lbf': LBF_N, 'n': 1.0, 'kn': 1000.0},
    'moment': {
        'ft.lb': FTLBF_NM, 'ft.lbf': FTLBF_NM,
        'in.lb': LBF_N * 0.0254, 'in.lbf': LBF_N * 0.0254,
        'n.m': 1.0, 'n*m': 1.0, 'nm': 1.0,
        'n.mm': .001, 'n*mm': .001, 'nmm': .001, 'kn.m': 1000.0,
    },
    'stress': {'lb./sq.in': PSI_MPA, 'psi': PSI_MPA, 'mpa': 1.0, 'kpa': .001, 'n/sq.mm': 1.0},
}


class NativeXmlError(ValueError):
    """XML 的结构、单位或工况身份不足以可靠读取。"""


def _num(value, where):
    try:
        if value is None or isinstance(value, bool):
            raise ValueError()
        result = float(str(value).replace('D', 'E').replace('d', 'e'))
        if not math.isfinite(result):
            raise ValueError()
        return result
    except (ValueError, TypeError, OverflowError) as exc:
        raise NativeXmlError(f'{where}: missing or non-finite numeric value {value!r}') from exc


def _integer(value, where, minimum=1):
    result = _num(value, where)
    if not result.is_integer() or result < minimum:
        raise NativeXmlError(f'{where}: invalid integer {value!r}')
    return int(result)


def _scale(value, factor, where):
    return _num(value * factor, where)


def _required(element, name):
    value = element.get(name)
    if value is None or not value.strip():
        raise NativeXmlError(f'{element.tag}: missing {name}')
    return value.strip()


def _one(element, tag):
    values = element.findall(tag)
    if len(values) != 1:
        raise NativeXmlError(f'{element.tag}: expected one {tag}, found {len(values)}')
    return values[0]


def _children(element, allowed):
    unknown = sorted({child.tag for child in element} - set(allowed))
    if unknown:
        raise NativeXmlError(f'{element.tag}: unsupported child tags {unknown}')


def _unit(kind, value, units):
    if value is None:
        raise NativeXmlError(f'Missing explicit {kind} unit')
    token = value.strip().lower().rstrip('.')
    try:
        factor = _FACTORS[kind][token]
    except KeyError as exc:
        raise NativeXmlError(f'Unsupported {kind} unit: {value!r}') from exc
    units[kind].add(value.strip())
    return factor


def _conversion(element, attr='CNVCON'):
    # XML 数值已经使用所标单位；CNVCON 仅作来源记录，不能再次乘入。
    if element.get(attr) is None:
        return None
    value = _num(element.get(attr), f'{element.tag}.{attr}')
    if value <= 0:
        raise NativeXmlError(f'{element.tag}.{attr}: conversion constant must be positive')
    return value


def _count(report, item_tag, count_attr):
    expected = _integer(report.get(count_attr), f'{report.tag}.{count_attr}', 0)
    items = report.findall(item_tag)
    if expected != len(items):
        raise NativeXmlError(f'{report.tag}: declared {expected} {item_tag}, found {len(items)}')
    return items


def _vectors(first, second, first_axes, second_axes, first_factor, second_factor):
    raw = {axis.lower(): _num(first.get(axis), f'{first.tag}.{axis}') for axis in first_axes}
    raw.update({axis.lower(): _num(second.get(axis), f'{second.tag}.{axis}') for axis in second_axes})
    values = [_scale(raw[axis.lower()], first_factor, axis) for axis in first_axes]
    values += [_scale(raw[axis.lower()], second_factor, axis) for axis in second_axes]
    return raw, values


def _displacements(report, units):
    _children(report, ('NODE',))
    result, seen = [], set()
    for item in _count(report, 'NODE', 'NUM_NODES'):
        _children(item, ('TRANSLATIONS', 'ROTATIONS'))
        node = _integer(item.get('NUMBER'), 'NODE.NUMBER')
        if node in seen:
            raise NativeXmlError(f'Duplicate displacement node {node}')
        seen.add(node)
        trans, rot = _one(item, 'TRANSLATIONS'), _one(item, 'ROTATIONS')
        tf, rf = _unit('translation', trans.get('UNITS'), units), _unit('rotation', rot.get('UNITS'), units)
        raw, values = _vectors(trans, rot, ('DX', 'DY', 'DZ'), ('RX', 'RY', 'RZ'), tf, rf)
        normalized = dict(zip(('dx_mm', 'dy_mm', 'dz_mm', 'rx_rad', 'ry_rad', 'rz_rad'), values))
        result.append({'node': node, 'raw': raw, 'normalized': normalized,
                       'units': {'translation': trans.get('UNITS'), 'rotation': rot.get('UNITS')},
                       'conversion_constants': {'translation': _conversion(trans), 'rotation': _conversion(rot)}})
    return result


def _restraints(report, units):
    _children(report, ('RESTRAINT',))
    result = []
    for index, item in enumerate(_count(report, 'RESTRAINT', 'NUM_RESTRAINTS'), 1):
        _children(item, ('FORCES', 'MOMENTS'))
        force, moment = _one(item, 'FORCES'), _one(item, 'MOMENTS')
        ff, mf = _unit('force', force.get('UNITS'), units), _unit('moment', moment.get('UNITS'), units)
        raw, values = _vectors(force, moment, ('FX', 'FY', 'FZ'), ('MX', 'MY', 'MZ'), ff, mf)
        raw.update(resultant_force=_num(force.get('RESULTANT'), 'FORCES.RESULTANT'),
                   resultant_moment=_num(moment.get('RESULTANT'), 'MOMENTS.RESULTANT'))
        result.append({'index': index, 'node': _integer(item.get('NODE'), 'RESTRAINT.NODE'),
                       'restraint_type': _required(item, 'TYPE'), 'tag': item.get('TAG', ''), 'guid': item.get('GUID', ''),
                       'raw': raw, 'normalized': dict(zip(('fx_N', 'fy_N', 'fz_N', 'mx_Nm', 'my_Nm', 'mz_Nm'), values)),
                       'units': {'force': force.get('UNITS'), 'moment': moment.get('UNITS')},
                       'conversion_constants': {'force': _conversion(force), 'moment': _conversion(moment)}})
    return result


def _element_forces(report, units):
    _children(report, ('ELEMENT',))
    result = []
    for item in _count(report, 'ELEMENT', 'NUM_ELEMENTS'):
        scalars = ('AXIAL_FORCES', 'SHEAR_FORCES', 'BENDING_MOMENTS', 'TORSION_MOMENTS')
        _children(item, ('FORCES', 'MOMENTS', 'UNITS') + scalars)
        force, moment, unit = _one(item, 'FORCES'), _one(item, 'MOMENTS'), _one(item, 'UNITS')
        _children(force, ('FROM', 'TO'))
        _children(moment, ('FROM', 'TO'))
        ff, mf = _unit('force', unit.get('FORCE'), units), _unit('moment', unit.get('MOMENT'), units)
        row = {'element_from': _integer(item.get('FROM_NODE'), 'ELEMENT.FROM_NODE'),
               'element_to': _integer(item.get('TO_NODE'), 'ELEMENT.TO_NODE'), 'name': item.get('NAME', ''),
               'units': {'force': unit.get('FORCE'), 'moment': unit.get('MOMENT')}, 'ends': {},
               'conversion_constants': {'force': _conversion(unit, 'FORCE_CNVCON'), 'moment': _conversion(unit, 'MOMENT_CNVCON')}}
        for end in ('FROM', 'TO'):
            raw, values = _vectors(_one(force, end), _one(moment, end), ('FX', 'FY', 'FZ'), ('MX', 'MY', 'MZ'), ff, mf)
            row['ends'][end.lower()] = {'raw': raw, 'normalized': dict(zip(('fx_N', 'fy_N', 'fz_N', 'mx_Nm', 'my_Nm', 'mz_Nm'), values))}
        row['scalar_components'] = {}
        for tag in scalars:
            elements = item.findall(tag)
            if len(elements) > 1 or (report.tag == 'GLOBAL_FORCE_REPORT' and len(elements) != 1):
                raise NativeXmlError(f'{report.tag}: expected one {tag}, found {len(elements)}')
            if elements:
                factor = mf if 'MOMENT' in tag else ff
                values = {end.lower(): _num(elements[0].get(end), tag + '.' + end) for end in ('FROM', 'TO')}
                row['scalar_components'][tag.lower()] = {'raw': values, 'normalized': {end: _scale(value, factor, tag) for end, value in values.items()},
                                                       'unit': 'N·m' if 'MOMENT' in tag else 'N'}
        result.append(row)
    return result


def _code_check(text):
    value = re.sub(r'\s+', ' ', text).strip().upper()
    if value == 'CODE STRESS CHECK PASSED':
        return 'passed'
    if value == 'NO CODE STRESS CHECK PROCESSED':
        return 'not_processed'
    if 'CODE STRESS' in value and any(word in value for word in ('FAILED', 'FAILURE', 'EXCEEDED')):
        return 'failed'
    return 'unknown'


def _stresses(report, units, case):
    _children(report, ('ELEMENT', 'HIGHEST'))
    case['code'] = _required(report, 'CODE')
    case['code_check_raw'] = _required(report, 'CODE_CHECK')
    case['code_check_status'] = _code_check(case['code_check_raw'])
    rows, stress_units = [], set()
    for item in _count(report, 'ELEMENT', 'NUM_ELEMENTS'):
        _children(item, STRESS_TAGS)
        unit = _required(item, 'STRESS_UNITS')
        stress_units.add(unit)
        factor = _unit('stress', unit, units)
        n1, n2 = _integer(item.get('FROM_NODE'), 'ELEMENT.FROM_NODE'), _integer(item.get('TO_NODE'), 'ELEMENT.TO_NODE')
        children = {tag: _one(item, tag) for tag in STRESS_TAGS}
        for end, node in (('FROM', n1), ('TO', n2)):
            raw = {tag.lower(): _num(child.get(end), tag + '.' + end) for tag, child in children.items()}
            normalized = {field: _scale(raw[tag.lower()], factor if field.endswith('_mpa') else 1, tag)
                          for tag, field in STRESS_TAGS.items()}
            check_available = (case['code_check_status'] in ('passed', 'failed')
                               and normalized['allowable_mpa'] > 0 and normalized['ratio_percent'] >= 0)
            # OPE 的未执行规范验算和刚性端的零许用值均不能当作零利用率通过。
            if not check_available:
                normalized['ratio_percent'] = None
            rows.append({'node': node, 'element_from': n1, 'element_to': n2, 'end': end.lower(),
                         'name': item.get('NAME', ''), 'code': _required(item, 'CODE'),
                         'stress_unit': unit, 'stress_conversion_constant': _conversion(item, 'STRESS_CNVCON'),
                         'raw': raw, 'normalized': normalized, 'code_check_available': check_available})
    highest = _one(report, 'HIGHEST')
    highest_tags = set(STRESS_TAGS) - {'SIF_IN_PLANE', 'SIF_OUT_PLANE'}
    _children(highest, highest_tags)
    for tag in highest_tags:
        _one(highest, tag)
    if len(stress_units) > 1:
        raise NativeXmlError('STRESS_REPORT uses mixed units without an unambiguous HIGHEST unit')
    case['vendor_highest_stress_unit'] = next(iter(stress_units), None)
    case['vendor_highest'] = {}
    for item in highest:
        if item.tag.lower() in case['vendor_highest']:
            raise NativeXmlError(f'Duplicate HIGHEST.{item.tag}')
        case['vendor_highest'][item.tag.lower()] = {'value': _num(item.get('HIVALUE'), 'HIGHEST.' + item.tag),
                                                  'node': _integer(item.get('NODE'), 'HIGHEST.NODE', -1)}
    # 该字段在原生 HIGHEST 中是对应控制位置的许用应力，不能称作全模型最大许用值。
    case['vendor_highest_semantics'] = 'ALLOWABLE_STRESS is the vendor-selected control-location allowable; not the maximum of all allowables.'
    return rows


def _summary(case):
    summary = {'max_code_stress_mpa': None, 'code_stress_node': None, 'max_ratio_percent': None,
               'ratio_node': None, 'allowable_at_max_ratio_mpa': None,
               'max_translation_mm': None, 'max_translation_node': None}
    rows = case['stress_rows']
    if rows:
        maximum = max(rows, key=lambda row: row['normalized']['code_stress_mpa'])
        summary.update(max_code_stress_mpa=maximum['normalized']['code_stress_mpa'], code_stress_node=maximum['node'])
        checked = [row for row in rows if row['code_check_available']]
        if checked:
            maximum = max(checked, key=lambda row: row['normalized']['ratio_percent'])
            summary.update(max_ratio_percent=maximum['normalized']['ratio_percent'], ratio_node=maximum['node'],
                           allowable_at_max_ratio_mpa=maximum['normalized']['allowable_mpa'])
    if case['displacement_rows']:
        row = max(case['displacement_rows'], key=lambda value: math.hypot(*(value['normalized'][axis] for axis in ('dx_mm', 'dy_mm', 'dz_mm'))))
        summary.update(max_translation_mm=_num(math.hypot(*(row['normalized'][axis] for axis in ('dx_mm', 'dy_mm', 'dz_mm'))), 'translation magnitude'),
                       max_translation_node=row['node'])
    return summary


def _expected_identity(record, index):
    if not isinstance(record, dict):
        return normalize_case_identity(record, index)
    row = dict(record)
    row.setdefault('number', index)
    row.setdefault('expression', row.get('definition'))
    kind = row.get('type', row.get('stress_type'))
    if isinstance(kind, dict):
        kind = kind.get('name')
    if row.get('alternate_sus_occ') is True and isinstance(kind, str) and not kind.upper().startswith('ALT-'):
        kind = 'ALT-' + kind
    row['type'] = kind
    row.pop('stress_type', None)
    return normalize_case_identity(row)


def parse_native_xml(data, source='<xml>', expected_cases=None):
    """返回带原单位及 SI 数值的报告；缺席报告为 None，工况身份不靠列表位置。"""
    if not isinstance(data, (str, bytes)):
        raise NativeXmlError('XML input must be text or bytes')
    raw = data.encode('utf-8') if isinstance(data, str) else data
    if len(raw) > MAX_XML_BYTES:
        raise NativeXmlError('XML exceeds the supported size limit')
    # 禁止实体声明，避免本地报告解析引入外部资源或实体展开。
    probe = raw.replace(b'\x00', b'').upper()
    if b'<!DOCTYPE' in probe or b'<!ENTITY' in probe:
        raise NativeXmlError('DTD and entity declarations are not supported')
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise NativeXmlError(f'Invalid or incomplete native XML: {exc}') from exc
    if root.tag != 'CAESARII' or root.get('XML_TYPE') != 'Output':
        raise NativeXmlError('Expected CAESARII XML_TYPE="Output"')
    _children(root, ('PIPINGMODEL',))
    model = _one(root, 'PIPINGMODEL')
    _children(model, REPORTS)
    units = {key: set() for key in _FACTORS}
    cases, identities = {}, {}
    for report in model:
        label = _required(report, 'LOADCASE')
        try:
            identity = normalize_case_identity(label)
        except ValueError as exc:
            raise NativeXmlError(str(exc)) from exc
        number, kind, expression = identity
        if number in identities and identities[number] != identity:
            raise NativeXmlError(f'Conflicting identities for case {number}')
        identities[number] = identity
        if number not in cases:
            case = {'number': number, 'stress_type': kind, 'expression': expression, 'label': label,
                    'reports_available': {value[0]: False for value in REPORTS.values()},
                    'code_check_status': 'unavailable', 'code_check_raw': None, 'code': None, 'vendor_highest': None}
            case.update({value[1]: None for value in REPORTS.values()})
            cases[number] = case
        case = cases[number]
        available, field = REPORTS[report.tag]
        if case['reports_available'][available]:
            raise NativeXmlError(f'Duplicate {report.tag} for case {number}')
        if report.tag == 'STRESS_REPORT':
            rows = _stresses(report, units, case)
        elif report.tag == 'DISPLACEMENT_REPORT':
            rows = _displacements(report, units)
        elif report.tag == 'RESTRAINT_REPORT':
            rows = _restraints(report, units)
        else:
            rows = _element_forces(report, units)
        case[field], case['reports_available'][available] = rows, True
    if not cases:
        raise NativeXmlError('Native XML contains no result reports')
    expected_verified = None
    if expected_cases is not None:
        expected = [_expected_identity(record, index) for index, record in enumerate(expected_cases, 1)]
        if not expected or len(set(expected)) != len(expected) or {value[0] for value in expected} != set(identities):
            raise NativeXmlError('Expected load-case set is empty, duplicate, missing or extra')
        if set(expected) != set(identities.values()):
            raise NativeXmlError('Native XML load-case definitions differ from expected cases')
        expected_verified = True
    for case in cases.values():
        case['summary'] = _summary(case)
        case['unavailable_reports'] = [name for name, available in case['reports_available'].items() if not available]
    return {'schema': SCHEMA, 'parser_version': PARSER_VERSION, 'format_verified': True, 'parsed_complete': True,
            'expected_cases_verified': expected_verified, 'native_version': _required(root, 'VERSION'),
            'job_name': _required(model, 'JOBNAME'), 'issue_no': model.get('ISSUE_NO', ''),
            'sources': [{'source': str(source), 'format': 'native_xml', 'sha256': hashlib.sha256(raw).hexdigest(), 'bytes': len(raw)}],
            'units': {kind: sorted(values) for kind, values in units.items()},
            'normalized_units': {'stress': 'MPa', 'translation': 'mm', 'rotation': 'rad', 'force': 'N', 'moment': 'N·m'},
            'cases': [cases[number] for number in sorted(cases)],
            'precision_note': 'Values retain vendor XML decimal precision and any vendor zero suppression; CNVCON is not applied twice.',
            'run_verification_note': 'Parsing verifies XML structure and optional expected-case identities; solver freshness and _P/input bindings require separate run evidence.'}


def load_native_xml_results(path, expected_cases=None):
    """读取稳定的常规 XML 文件；不修改该文件及任何原生输入。"""
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise NativeXmlError(f'Native XML file does not exist: {path}')
    before = path.stat()
    if before.st_size > MAX_XML_BYTES:
        raise NativeXmlError('XML exceeds the supported size limit')
    raw = path.read_bytes()
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or len(raw) != after.st_size:
        raise NativeXmlError('Native XML changed while being read')
    result = parse_native_xml(raw, source=str(path), expected_cases=expected_cases)
    result['sources'][0]['mtime_ns'] = after.st_mtime_ns
    return result
