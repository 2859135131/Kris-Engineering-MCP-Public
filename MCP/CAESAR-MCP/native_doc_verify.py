"""只读核对文档模型的原生NTXT与OUT；分开报告已核对范围和等价性缺口。"""

import hashlib
import json
import math
from pathlib import Path
import re

from network_report import read_network_echo
from reporting import decode_text
from compare_rkr_results import normalize_case_identity

_COMPONENTS = ('fx_n', 'fy_n', 'fz_n', 'mx_nm', 'my_nm', 'mz_nm')
_OPTIONS = ('Keep/Discard', 'Display', 'Elastic Modulus', 'Friction Mult.',
            'SUS/OCC case SH', 'OCC Load Factor', 'Flg Analysis Temp')
_PSI_PER_MPA = 145.03773773
_LB_IN3_PER_KG_M3 = .000036127292
_CONFIG_SECTIONS = ('INPUT UNITS USED...', 'SETUP FILE PARAMETERS', 'EXECUTION CONTROL PARAMETERS')


def _ntxt_2019_units(text, *, material=False):
    """除版本外逐项检查相关单位标签；ENGLISH名称本身不能证明物理单位。"""
    lines = text.splitlines()
    versions = [line.split()[1:] for line in lines if line[:4] == 'VERS']
    units = [line.split()[1:] for line in lines if line[:4] == 'UN06']
    if versions != [['11.00000']] or len(units) != 1 or units[0] != ['in.', 'F', 'ENGLISH']:
        raise ValueError('此原生回读仅支持已核实的2019/11版in./F/ENGLISH回显。')
    if material:
        labels = [line for line in lines if line[:4] == 'UN03']
        expected = ['lb./sq.in.'] * 3 + ['lb./cu.in.'] * 3
        if len(labels) != 1 or [labels[0][i:i + 10].strip() for i in range(9, 69, 10)] != expected:
            raise ValueError('材料回显压力、弹性模量或密度单位未匹配已核实的psi/lb.in3格式。')
    conversions = {'UNIT': [1.] * 7 + [144.], 'UN01': [1., 1., 1., .08333, 1., 1., 1., 1.],
                   'UN02': [.08333, .08333, 1., 1., 1., 0., None, None]}
    present = [line for line in lines if line[:4] in conversions]
    if present:
        # 完整NTXT含22个转换量；标签与系数冲突时不能继续按常见英制猜测。
        if len(present) != 3 or {line[:4] for line in present} != set(conversions):
            raise ValueError('NTXT单位转换量缺行或重复。')
        for line in present:
            # UNIT/UN01/UN02与EL主卡相差一列：4字符标识、4空格、8或6个10字符数值。
            if len(line) != (68 if line[:4] == 'UN02' else 88) or line[4:8] != ' ' * 4:
                raise ValueError('NTXT单位转换量固定列长度未知。')
            cells = [line[i:i + 10].strip() for i in range(8, 88, 10)]
            values = [float(cell) if cell else None for cell in cells]
            if any(v is not None and not math.isfinite(v) for v in values):
                raise ValueError('NTXT单位转换量包含非有限值。')
            if any(a != b if b is None else a is None or abs(a - b) > .0000051
                   for a, b in zip(values, conversions[line[:4]])):
                raise ValueError('NTXT单位标签与已核实的ENGLISH转换量不一致。')


def _ntxt_cells(line):
    if len(line) != 89 or line[4:9] != ' ' * 5:
        raise ValueError('NTXT数值行不是已核实的4字符标识、5空格、8×10字符固定列。')
    result = []
    for start in range(9, 89, 10):
        raw = line[start:start + 10].strip()
        value = float(raw.replace('D', 'E').replace('d', 'e')) if raw else None
        if value is not None and not math.isfinite(value):
            raise ValueError('NTXT数值行包含非有限值。')
        result.append((value, raw))
    return result


def _print_tolerance(raw):
    """半个末位打印量用于比对；不把打印截断误判为物理输入变化。"""
    value = re.fullmatch(r'[-+]?(\d*\.?\d*)(?:[EeDd]([-+]?\d+))?', raw)
    if not value or not value[1]:
        return 0.
    decimals = len(value[1].split('.', 1)[1]) if '.' in value[1] else 0
    return .50001 * 10 ** (int(value[2] or 0) - decimals)


def read_native_material_echo(text):
    """只读已实证的EL06/EL07材料常数及EL01密度、公差；未知首值保持None。

    字段位置由本机2019 NTXT及原生_A对应值交叉核实；不套用CII的REL下标。
    材料ID/名称一致只证明选择记录，不证明跨版本材料曲线或许用应力等价。
    """
    _ntxt_2019_units(text, material=True)
    lines, blocks = text.splitlines(), []
    for index, line in enumerate(lines):
        if line[:4] != 'ELMT':
            continue
        rows = lines[index:index + 8]
        tags = ['ELMT'] + [f'EL{i:02d}' for i in range(1, 8)]
        if len(rows) != 8 or [row[:4] for row in rows] != tags:
            raise ValueError('材料回读要求完整、顺序一致的ELMT/EL01-EL07主卡。')
        blocks.append({tag: (_ntxt_cells(row), index + j + 1, row)
                       for j, (tag, row) in enumerate(zip(tags, rows))})
    if not blocks:
        raise ValueError('NTXT没有可识别的材料主卡。')
    # 仅列出已经交叉核实的位置；腐蚀、保温密度及独立alpha不猜列号或空值语义。
    mapping = [('material_id', 'EL06', 0, 1., '编号'),
               ('elastic_modulus_mpa', 'EL06', 1, 1 / _PSI_PER_MPA, 'MPa'),
               ('poisson_ratio', 'EL06', 2, 1., ''),
               ('pipe_density_kg_m3', 'EL06', 3, 1 / _LB_IN3_PER_KG_M3, 'kg/m3'),
               ('fluid_density_kg_m3', 'EL01', 6, 1 / _LB_IN3_PER_KG_M3, 'kg/m3'),
               ('mill_tolerance_percent', 'EL01', 4, 1., '%')]
    mapping += [(f'hot_elastic_modulus_mpa[{slot}]', 'EL06' if slot <= 3 else 'EL07',
                 slot + 3 if slot <= 3 else slot - 4, 1 / _PSI_PER_MPA, 'MPa')
                for slot in range(1, 10)]
    previous, elements = {}, []
    for index, block in enumerate(blocks, 1):
        fields = {}
        for name, tag, column, scale, unit in mapping:
            (value, raw), line_no, row = block[tag][0][column], block[tag][1], block[tag][2]
            evidence = {'tag': tag, 'column_1based': column + 1, 'line_1based': line_no,
                        'raw_row': row, 'raw_cell': raw, 'state': 'explicit' if raw else 'unresolved_initial_blank',
                        'native_unit': 'lb./sq.in.' if unit == 'MPa' else 'lb./cu.in.' if unit == 'kg/m3' else unit,
                        'material_library_curve_verified': False}
            if value is not None:
                if name == 'material_id' and (value != int(value) or not 1 <= value <= 699):
                    raise ValueError('NTXT材料库编号不是1..699整数。')
                evidence['tolerance'] = 0. if name == 'material_id' else _print_tolerance(raw) * scale
                previous[name] = (value * scale, dict(evidence), index)
            if name in previous:
                actual, origin, defined_on = previous[name]
                if not raw:
                    evidence.update(state='inherited', defined_on_element=defined_on, inherited_from=origin,
                                    tolerance=origin['tolerance'])
                fields[name] = {'value': actual, 'unit': unit, 'evidence': evidence}
            else:
                fields[name] = {'value': None, 'unit': unit, 'evidence': evidence}
        n1, n2 = [cell[0] for cell in block['ELMT'][0][:2]]
        if any(v is None or v != int(v) or not 1 <= v <= 32000 for v in (n1, n2)) or n1 == n2:
            raise ValueError('材料回显的单元节点无效，不能按输入顺序关联材料。')
        elements.append({'native_element_index': index, 'n1': int(n1), 'n2': int(n2), 'fields': fields})
    names = {}
    counts = [line for line in lines if line[:4] == 'NMAT']
    if counts:
        if len(counts) != 1 or not re.fullmatch(r'NMAT\s+\d+\s*', counts[0]):
            raise ValueError('NTXT材料库名称计数格式未知或重复。')
        for index, line in enumerate(lines):
            if line[:4] != 'MATN':
                continue
            if index + 1 >= len(lines) or lines[index + 1][:4] != 'MT01' or not line[9:].strip():
                raise ValueError('材料库名称缺少紧邻MT01编号，不能按名称猜测材料。')
            material = _ntxt_cells(lines[index + 1])[0][0]
            if material is None or material != int(material) or not 1 <= material <= 699 or int(material) in names:
                raise ValueError('材料库名称对应的MT01编号无效或重复。')
            names[int(material)] = {'value': line[9:].strip(), 'unit': '', 'evidence': {
                'tag': 'MATN/MT01', 'line_1based': index + 1, 'raw_rows': lines[index:index + 2],
                'state': 'explicit_library_name', 'material_library_curve_verified': False}}
        if len(names) != int(counts[0].split()[1]):
            raise ValueError('NMAT计数与可关联材料名称数量不同。')
        for element in elements:
            material = element['fields']['material_id']['value']
            if material in names:
                element['fields']['material_description'] = names[material]
    return {'elements': elements, 'scope': '材料ID/名称、E/EH1-9、泊松比、管材/介质密度、显式负公差及继承；不验证材料曲线。',
            'unverified_fields': ['腐蚀裕量、保温厚度/密度的空白或默认语义', '独立alpha覆盖、材料曲线与许用应力', 'Cycle Max Switch原生对应及版本语义']}


def verify_native_materials(payload, text, document=None):
    """分别保留源值、准备请求和原生回读；准备请求匹配不消除缺失源条件。"""
    actual = read_native_material_echo(text)
    elements = payload.get('source_model', {}).get('elements', [])
    source = {str(e['id']): e.get('conditions', {}) for e in (document or {}).get('elements', [])}
    if len(actual['elements']) != len(elements) or any(
            (a['n1'], a['n2']) != (e['n1'], e['n2']) for e, a in zip(elements, actual['elements'])):
        raise ValueError('材料回显单元数量、顺序或起终节点与当前请求不同。')

    def supplied(record, field):
        slot = re.fullmatch(r'(.+)\[(\d+)\]', field)
        if slot:
            values, index = record.get(slot[1]), int(slot[2]) - 1
            return (values[index], True) if isinstance(values, list) and index < len(values) else (None, False)
        return record.get(field), field in record

    checks, missing_source = [], []
    for element, observed in zip(elements, actual['elements']):
        record = payload.get('conditions', {}).get(element.get('branch'), {})
        prepared = {**element.get('conditions', {}), **record.get('cards', record)}
        for field, native in observed['fields'].items():
            expected, present = supplied(prepared, field)
            original, source_present = supplied(source.get(str(element['id']), {}), field)
            if not source_present:
                missing_source.append({'element_id': element['id'], 'field': field,
                                       'native_value': native['value'], 'reason': '源文档未提供此条件，原生值不补作来源。'})
            if not present or expected is None:
                continue
            value, tolerance = native['value'], native['evidence'].get('tolerance', 0.)

            def same(left):
                if value is None:
                    return False
                if isinstance(left, (int, float)) and not isinstance(left, bool) and isinstance(value, (int, float)):
                    return math.isfinite(left) and abs(left - value) <= max(tolerance, abs(left) * 1e-7)
                return type(left) is type(value) and left == value

            checks.append({'element_id': element['id'], 'field': field,
                           'source_value': original, 'source_present': source_present,
                           'requested': expected, 'actual': value, 'unit': native['unit'], 'tolerance': tolerance,
                           'matches': same(expected), 'source_matches': same(original) if source_present and original is not None else None,
                           'native_evidence': native['evidence']})
    return {'checks': checks, 'checks_total': len(checks), 'matched': sum(c['matches'] for c in checks),
            'mapped_fields_match': bool(checks) and all(c['matches'] for c in checks),
            'missing_source_fields': missing_source, 'native_elements': actual['elements'],
            'all_material_inputs_verified': False, 'scope': actual['scope'], 'unverified_fields': actual['unverified_fields']}


def _configuration_parts(section, text):
    text = text.strip()
    if section == 'SETUP FILE PARAMETERS':
        if '=' in text:
            left, right = text.split('=', 1)
            return left.strip(), right.strip()
        found = re.fullmatch(r'(.*?)\s+(YES|NO|TRUE|FALSE|DEFAULT)', text, re.I)
        return (found[1].strip(), found[2]) if found else (None, None)
    if section == 'EXECUTION CONTROL PARAMETERS':
        found = re.fullmatch(r'(.*?)\.{1,}\s+(.+)', text)
        return (found[1].strip(), found[2].strip()) if found else (None, None)
    if section == 'INPUT UNITS USED...':
        # 单位回显含多条等号；标签至两个空格，值保留整段单位与换算量。
        found = re.fullmatch(r'(\S(?:.*?\S)?)\s{2,}(.+)', text)
        return (found[1], found[2]) if found else ('UNITS', text) if text.startswith('UNITS=') else (None, None)
    return None, None


def _configuration_key(value):
    found = re.fullmatch(r'([-+]?(?:\d*\.\d+|\d+\.?\d*)(?:[EeDd][-+]?\d+)?)\s*(.*)', value)
    if found:
        number = float(found[1].replace('D', 'E').replace('d', 'e'))
        if not math.isfinite(number):
            raise ValueError('配置回显包含非有限值。')
        return number, _normal(found[2])
    return _normal(value)


def verify_native_configuration(configuration, text):
    """同节同标签逐条核对配置文字；只读证据不表示当前writer支持写入CFG。"""
    versions = set(re.findall(r'CAESAR\s+II\s+(\d{4})', text, re.I))
    if versions != {'2019'}:
        raise ValueError('配置回读只支持已核实的CAESAR II 2019 OUT。')
    sections, current = {}, None
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if stripped in _CONFIG_SECTIONS:
            current = stripped
            continue
        if (re.search(r'\bREPORT\b', stripped) or stripped == 'LOAD CASE DEFINITION') and stripped not in _CONFIG_SECTIONS:
            current = None
        if current:
            label, value = _configuration_parts(current, line)
            if label:
                sections.setdefault((current, _normal(label)), []).append({'label': label, 'value': value, 'raw': line, 'line_1based': number})
    checks = []
    for index, entry in enumerate(configuration.get('raw_entries', []), 1):
        section, source = entry.get('section'), entry.get('text', '')
        label, requested = _configuration_parts(section, source)
        candidates = sections.get((section, _normal(label)), []) if label else []
        keys = {_configuration_key(row['value']) for row in candidates}
        found = candidates[0] if len(keys) == 1 else None
        checks.append({'entry_1based': index, 'section': section, 'label': label,
                       'requested': requested, 'actual': found['value'] if found else None,
                       'source_raw': source, 'native_raw': found['raw'] if found else None,
                       'native_rows': candidates, 'matches': found is not None and _configuration_key(requested) in keys,
                       'configuration_review_only': True,
                       'reason': '原生同节同标签回显有冲突。' if len(keys) > 1 else '未识别到原生同节同标签回显。' if found is None else None})
    return {'checks': checks, 'checks_total': len(checks), 'matched': sum(c['matches'] for c in checks),
            'scope': '同节同标签及原始单位的只读文本核对，不证明CFG写入能力或跨版本设置等价。'}


def read_native_coordinate_report(text, elements):
    """读取明确声明in.的2019坐标报告，并逐单元验证增量；不由缺省记录补零。"""
    versions = set(re.findall(r'CAESAR\s+II\s+(\d{4})', text, re.I))
    if versions != {'2019'}:
        raise ValueError('坐标报告回读只支持已核实的CAESAR II 2019 OUT。')
    lines = text.splitlines()
    starts = [index for index, line in enumerate(lines) if line.strip() == 'COORDINATE REPORT']
    if len(starts) != 1:
        raise ValueError('OUT缺少唯一坐标报告，不能把缺失全局坐标默认为零。')
    start = starts[0]
    header = lines[start + 1:start + 5]
    if not any(re.fullmatch(r'\s*/-+\(in\.\)-+/\s*', line) for line in header):
        raise ValueError('坐标报告未声明已适配的in.单位；不能猜测全局坐标单位。')
    nodes, began = {}, False
    number = r'[-+]?(?:\d*\.\d+|\d+\.?\d*)(?:[Ee][-+]?\d+)?'
    for index, line in enumerate(lines[start + 1:], start + 2):
        row = re.fullmatch(r'\s*(\d+)\s+(' + number + r')\s+(' + number + r')\s+(' + number + r')\s*', line)
        if row:
            began = True
            node, values = int(row[1]), [float(v) * 25.4 for v in row.group(2, 3, 4)]
            if not 1 <= node <= 32000 or not all(math.isfinite(v) for v in values):
                raise ValueError('坐标报告节点或坐标数值无效。')
            proof = {'line_1based': index, 'raw': line}
            if node in nodes:
                if math.dist(nodes[node]['xyz_mm'], values) > .00001:
                    raise ValueError('坐标报告同一节点存在冲突位置。')
                nodes[node]['evidence']['rows'].append(proof)
            else:
                nodes[node] = {'id': node, 'xyz_mm': values, 'evidence': {'rows': [proof], 'native_unit': 'in.', 'tolerance': .025401}}
        elif began and line.strip() and not line.strip().startswith(('/', 'NODE')):
            break
    expected_nodes = {int(e[key]) for e in elements for key in ('n1', 'n2')}
    if not elements or not expected_nodes.issubset(nodes):
        raise ValueError('坐标报告未覆盖当前原生几何全部节点，未采用部分全局坐标。')
    for element in elements:
        left, right = nodes[int(element['n1'])]['xyz_mm'], nodes[int(element['n2'])]['xyz_mm']
        if any(abs(b - a - element[axis]) > .051 for a, b, axis in zip(left, right, ('dx', 'dy', 'dz'))):
            raise ValueError('坐标报告与当前_A单元增量不一致，不能关闭全局坐标待办。')
    return {'nodes': list(nodes.values()), 'covered_nodes': sorted(expected_nodes),
            'scope': '当前_A节点和全部增量与OUT显式in.坐标逐项对应；未由源坐标或默认零填充。'}


def _finite(value):
    if isinstance(value, bool) or not math.isfinite(float(value)):
        raise ValueError('节点力必须为有限数值。')
    return float(value)


def read_native_force_echo(text):
    """2019 NTXT：FORC+FR01..FR17，两个节点各九行；空力分量为零。"""
    unit = [line for line in text.splitlines() if line.startswith('UN06')]
    if ('VERS      11.' not in text or not unit or unit[0].split()[1:4] != ['in.', 'F', 'ENGLISH']
            or 'in.lb.' not in text):
        raise ValueError('节点力回显仅支持已核实的2019/11版ENGLISH单位。')
    lines, actual = text.splitlines(), {}
    for index, line in enumerate(lines):
        if line[:4] != 'FORC':
            continue
        rows = lines[index:index + 18]
        if len(rows) != 18:
            raise ValueError('FORC辅助块被截断。')
        values = []
        for j, row in enumerate(rows):
            if row[:4] != ('FORC' if j == 0 else f'FR{j:02d}') or len(row) < 79:
                raise ValueError('FORC/FR01-FR17固定列顺序或长度不符。')
            data = [float(cell) if (cell := row[k:k + 10].strip()) else 0.0
                    for k in range(9, 89, 10)]
            if not all(math.isfinite(value) for value in data):
                raise ValueError('原生力回显包含非有限值。')
            values.append(data)
        for start in (0, 9):
            node = values[start][0]
            if not node:
                if any(v for row in values[start:start + 9] for v in row):
                    raise ValueError('非空节点力辅助块缺少节点。')
                continue
            if not 1 <= node <= 32000 or node != int(node) or int(node) in actual:
                raise ValueError('原生力节点无效或重复。')
            if any(values[start + j][0] for j in range(1, 9)):
                raise ValueError('节点力向量行出现未经适配的附加节点号。')
            actual[int(node)] = {'vectors': [row[1:7] for row in values[start:start + 9]],
                                 'line_1based': index + start + 1,
                                 'raw_rows': rows[start:start + 9]}
    return actual


def verify_native_forces(model, text):
    actual = read_native_force_echo(text)
    checks, nodes = [], []
    expected_nodes = set()
    for record in model.get('forces', []):
        node = int(record['node'])
        if node in expected_nodes or not 1 <= len(record['cases']) <= 9:
            raise ValueError('源节点力重复或F向量槽位数无效。')
        expected_nodes.add(node)
        native = actual.get(node)
        requested_slots = []
        for j in range(9):
            case = record['cases'][j] if j < len(record['cases']) else None
            if case is not None:
                if not isinstance(case, dict) or set(case) != set(_COMPONENTS):
                    raise ValueError('源力向量包含未知或缺失物理分量。')
                requested_slots.append(j + 1)
            for k, key in enumerate(_COMPONENTS):
                source = _finite(case[key]) if case is not None else 0.0
                expected = source / 4.4482216152605 if k < 3 else source * 8.85074579133
                value = native['vectors'][j][k] if native is not None else None
                tolerance = max(.0000501, abs(expected) * 1e-7)
                checks.append({'node': node, 'slot': j + 1, 'component': key,
                               'source': source, 'requested_native': expected, 'actual_native': value,
                               'native_unit': 'lb.' if k < 3 else 'in.lb.', 'tolerance': tolerance,
                               'matches': value is not None and abs(value - expected) <= tolerance})
        nodes.append({'node': node, 'requested_slots': requested_slots, 'native': native})
    missing, unexpected = sorted(expected_nodes - actual.keys()), sorted(actual.keys() - expected_nodes)
    return {'verified': not missing and not unexpected and all(c['matches'] for c in checks),
            'checks': checks, 'checks_total': len(checks), 'matched': sum(c['matches'] for c in checks),
            'missing_nodes': missing, 'unexpected_nodes': unexpected, 'nodes': nodes,
            'scope': '节点力/力矩F1-F9，不代表其他输入或荷载组合已核对。'}


def read_native_load_case_report(text):
    marker = re.search(r'CAESAR\s+II\s+LOAD CASE REPORT', text, re.I)
    if not marker:
        raise ValueError('OUT缺少实际Load Case Report，不能只凭应力表标题验证组合选项。')
    section = text[marker.end():]
    end = re.search(r'WARNINGS REPORT|LISTING OF STATIC LOAD CASES', section, re.I)
    if end:
        section = section[:end.start()]
    result, current = {}, None
    for line in section.splitlines():
        if re.match(r'^\s*CASE\s+\d+\b', line, re.I):
            number, kind, expression = normalize_case_identity(line)
            if number in result:
                raise ValueError('Load Case Report重复工况序号。')
            # 对照时使用归一身份，回读记录仍保留原文表达式，便于报告定位格式差异。
            current = {'number': number, 'type': kind, 'expression': line.split(')',1)[1].strip(), 'options': {}}
            result[number] = current
        elif current is not None:
            option = re.fullmatch(r'\s*([^:]+):\s*(.*?)\s*', line)
            if option and option[1].strip() in _OPTIONS:
                name = option[1].strip()
                if name in current['options']:
                    raise ValueError('Load Case Report重复选项。')
                current['options'][name] = option[2].strip()
    if not result:
        raise ValueError('Load Case Report没有可识别的工况。')
    return result


def _normal(value):
    return re.sub(r'\s+', '', str(value)).upper()


def _same_option(source, actual):
    if actual is None:
        return False
    try:
        a, b = float(source), float(actual)
    except (ValueError, TypeError):
        return _normal(source) == _normal(actual)
    return math.isfinite(a) and math.isfinite(b) and abs(a - b) <= .0000501


def verify_native_load_cases(requested, text):
    actual = read_native_load_case_report(text)
    checks, missing_options, unverified = [], [], []
    identities = [normalize_case_identity(case) for case in requested]
    numbers = {case[0] for case in identities}
    if len(numbers) != len(requested):
        raise ValueError('源荷载组合序号重复。')
    for case, expected in zip(requested, identities):
        number = expected[0]
        observed = actual.get(number, {})
        observed_key = normalize_case_identity(observed) if observed else None
        for index, field in enumerate(('type', 'expression'), 1):
            checks.append({'case': number, 'field': field, 'requested': case.get(field,case.get('stress_type')),
                           'actual': observed.get(field),
                           'matches': observed_key is not None and expected[index] == observed_key[index]})
        for name in _OPTIONS:
            source = case.get('raw_options', {}).get(name)
            value = observed.get('options', {}).get(name)
            if source is None:
                missing_options.append({'case': number, 'field': name, 'reason': '源文档未提供此可对应选项。'})
                continue
            checks.append({'case': number, 'field': name, 'requested': source, 'actual': value,
                           'matches': _same_option(source, value)})
        for name, value in case.get('raw_options', {}).items():
            if name not in _OPTIONS:
                unverified.append({'case': number, 'field': name, 'requested': value,
                                   'reason': '当前2019 Load Case Report未提供此选项的已适配对应字段。'})
    return {'verified': bool(requested) and numbers == set(actual) and not missing_options and all(c['matches'] for c in checks),
            'checks': checks, 'checks_total': len(checks), 'matched': sum(c['matches'] for c in checks),
            'actual_cases': list(actual.values()), 'missing_source_options': missing_options,
            'unverified_source_options': unverified, 'all_load_case_options_verified': not unverified and not missing_options,
            'missing_cases': sorted(numbers - actual.keys()), 'unexpected_cases': sorted(actual.keys() - numbers),
            'scope': '序号、SUS/OCC等类型、精确加减表达式及七个可对应选项。'}


def _execution_value(text, label):
    pattern = re.compile(re.escape(label) + r'\s*\.*\s+([-+]?(?:\d*\.\d+|\d+))', re.I)
    found = [(float(m[1]), m.group(0)) for m in pattern.finditer(text)]
    values = {item[0] for item in found}
    if len(values) > 1:
        raise ValueError('原生输入回显中执行选项值冲突：' + label)
    return (found[0][0], found[0][1]) if found else (None, None)


def verify_native_document(job):
    """读取当前修订，不修改模型；各验证域与工程等价性分别返回。"""
    path = Path(job).expanduser().resolve()
    result = {'schema': 'native-document-verification/1', 'job': str(path),
              'force_verified': False, 'load_cases_verified': False, 'basic_input_verified': False,
              'material_fields_match': False,
              'code_edition_match': False, 'execution_options_match': False,
              'native_input_readback_verified': False, 'all_native_inputs_verified': False,
              'cannot_equivalent': True, 'equivalence_blockers': [], 'errors': [],
              'unverified_fields': ['材料库曲线/许用应力及全部高级卡片未完成原生逐项回显核验。',
                                    '原生错误检查、求解执行证据及结果新鲜度由各自证据报告核验。']}
    try:
        payload = json.loads((path / 'cards.json').read_text(encoding='utf-8-sig'))
        document = json.loads((path / 'document.json').read_text(encoding='utf-8-sig'))
        ntxt = decode_text(path / 'MODEL.NTXT')
        output = decode_text(path / 'MODEL.OUT')
        result['fingerprints'] = {name: hashlib.sha256((path / name).read_bytes()).hexdigest()
                                  for name in ('cards.json', 'document.json', 'MODEL.NTXT', 'MODEL.OUT')}
        try:
            result['force_verification'] = verify_native_forces(payload['source_model'], ntxt)
            result['force_verified'] = result['force_verification']['verified']
        except (ValueError, KeyError, TypeError, IndexError) as exc:
            result['errors'].append({'scope': 'forces', 'error': str(exc)})
        try:
            result['basic_input_verification'] = read_network_echo(path / 'MODEL.NTXT', payload)
            result['basic_input_verified'] = result['basic_input_verification']['mapped_fields_match']
        except (ValueError, KeyError, TypeError, IndexError) as exc:
            result['errors'].append({'scope': 'basic_input', 'error': str(exc)})
        if payload.get('source_model', {}).get('elements'):
            try:
                result['material_verification'] = verify_native_materials(payload, ntxt, document)
                result['material_fields_match'] = result['material_verification']['mapped_fields_match']
            except (ValueError, KeyError, TypeError, IndexError) as exc:
                result['errors'].append({'scope': 'material_input', 'error': str(exc)})
        try:
            result['load_case_verification'] = verify_native_load_cases(document.get('load_cases', []), output)
            result['load_cases_verified'] = result['load_case_verification']['verified']
            result['unverified_fields'].extend(result['load_case_verification']['unverified_source_options'])
        except (ValueError, KeyError, TypeError, IndexError) as exc:
            result['errors'].append({'scope': 'load_cases', 'error': str(exc)})
        requested = payload['source_model'].get('requested_code_edition')
        requested_editions = [requested] if isinstance(requested, str) else (requested or [])
        actual_editions = sorted({'B31.3-' + m for m in re.findall(r'B31\.3\s*[- ]\s*((?:19|20)\d{2})', output, re.I)})
        expected = sorted({_normal(e) for e in requested_editions})
        result['code_editions'] = {'requested': requested_editions, 'actual': actual_editions,
                                   'scope': '实际原生OUT规范标题，不以B31.3系列编号3代替年份。'}
        result['code_edition_match'] = bool(expected) and expected == sorted(_normal(e) for e in actual_editions)
        raw_source = '\n'.join(item.get('text', '') for item in document.get('configuration', {}).get('raw_entries', []))
        source_liberal, source_row = _execution_value(raw_source, 'Liberal Allowable Flag')
        native_liberal, native_row = _execution_value(output, 'Liberal Allowable Flag')
        result['execution_options'] = {'checks': [
            {'field': 'Liberal Allowable Flag', 'requested': source_liberal, 'actual': native_liberal,
             'source_evidence': source_row, 'native_evidence': native_row,
             'matches': source_liberal is not None and native_liberal is not None and source_liberal == native_liberal}],
            'scope': '只核对本模块已适配的Liberal Allowable Flag；其他执行选项未据此全项验证。'}
        result['execution_options_match'] = result['execution_options']['checks'][0]['matches']
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, IndexError) as exc:
        result['errors'].append({'scope': 'document_files', 'error': str(exc)})
    for key, message in [('force_verified', '原生节点力回显尚未全部匹配。'),
                         ('basic_input_verified', '已适配的基本几何/截面/温压回显尚未全部匹配。'),
                         ('load_cases_verified', '实际五工况定义或可对应选项尚未全部匹配。'),
                         ('code_edition_match', '源规范与实际原生规范年份不同或未识别。'),
                         ('execution_options_match', '源执行选项与原生输入回显不同或未识别。')]:
        if not result[key]:
            result['equivalence_blockers'].append(message)
    result['equivalence_blockers'].append('全部原生输入尚未完成逐字段核验；部分字段通过不等于原报告等价复现。')
    result['cannot_equivalent'] = bool(result['equivalence_blockers'])
    return result


def verify_document_native(job):
    """MCP入口：完整核验保存为单独JSON，只返回摘要、指纹与证据路径。"""
    result = verify_native_document(job)
    target = Path(job).expanduser().resolve() / 'native-document-check.json'
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    keys = ('schema', 'job', 'force_verified', 'load_cases_verified', 'basic_input_verified',
            'material_fields_match',
            'code_edition_match', 'execution_options_match', 'native_input_readback_verified',
            'all_native_inputs_verified', 'cannot_equivalent', 'equivalence_blockers',
            'errors', 'fingerprints', 'code_editions', 'execution_options')
    summary = {key: result[key] for key in keys if key in result}
    basic = result.get('basic_input_verification', {})
    summary['counts'] = {
        'force_checks': result.get('force_verification', {}).get('checks_total', 0),
        'force_matched': result.get('force_verification', {}).get('matched', 0),
        'basic_input_checks': len(basic.get('checks', [])),
        'basic_input_matched': sum(c['matches'] for c in basic.get('checks', [])),
        'material_checks': result.get('material_verification', {}).get('checks_total', 0),
        'material_matched': result.get('material_verification', {}).get('matched', 0),
        'material_source_missing': len(result.get('material_verification', {}).get('missing_source_fields', [])),
        'load_case_checks': result.get('load_case_verification', {}).get('checks_total', 0),
        'load_case_matched': result.get('load_case_verification', {}).get('matched', 0),
        'load_case_unverified_options': len(result.get('load_case_verification', {}).get('unverified_source_options', [])),
    }
    summary['report'] = str(target)
    summary['report_sha256'] = hashlib.sha256(target.read_bytes()).hexdigest()
    return summary
