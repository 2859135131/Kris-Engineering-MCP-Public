"""只读核对源SI输入与已生成CII；此检查不是CAESAR原生输入回显。

下标依据本机2019官方WPFHelp/1033/1711、1712、1713、1714.html，
FORCMNT向量顺序另见1713引用的o337044.png；不调用CII writer生成期望值。
"""

from collections import Counter
import hashlib
import json
import math
from pathlib import Path


_PSI_PER_MPA = 145.03773773
_LB_PER_KG = 2.20462262185
_N_PER_LB = 4.4482216152605
_INLB_PER_NM = 8.85074579133
_DENSITY = 0.000036127292
_UNIFORM_N_M_PER_LB_IN = 175.126835246476
_FORCE_KEYS = ('fx_n', 'fy_n', 'fz_n', 'mx_nm', 'my_nm', 'mz_nm')
_REST_TYPES = {'ANC': 1, 'ANCHOR': 1, 'X': 2, 'Y': 3, 'Z': 4,
               'RX': 5, 'RY': 6, 'RZ': 7, 'GUI': 8, 'GUIDE': 8, 'LIM': 9,
               '+X': 13, '+Y': 14, '+Z': 15, '-X': 16, '-Y': 17, '-Z': 18}


def _numbers(lines):
    values = []
    for line in lines:
        if not line.startswith('  ') or (len(line) - 2) % 13:
            raise ValueError('CII数值行不是2X/13字符定宽格式。')
        for i in range(2, len(line), 13):
            cell = line[i:i + 13].strip()
            if not cell:
                raise ValueError('已生成CII数值行含空字段，不能猜其继承语义。')
            value = float(cell.replace('D', 'E').replace('d', 'e'))
            if not math.isfinite(value):
                raise ValueError('CII中含非有限数值。')
            values.append(value)
    return values


def _sections(text):
    result, current = {}, None
    for line in text.splitlines():
        if line.startswith('#$ '):
            current = line[3:].strip()
            if current in result:
                raise ValueError('CII区块重复：' + current)
            result[current] = []
        elif current is None:
            raise ValueError('CII开头缺少VERSION区块。')
        else:
            result[current].append(line)
    return result


def _blocks(section, size, count):
    values = _numbers(section)
    if len(values) != size * count:
        raise ValueError(f'CII辅助块长度不符：期望{count}×{size}，实际{len(values)}。')
    return [values[i:i + size] for i in range(0, len(values), size)]


def _integer(value, name):
    if not math.isfinite(float(value)) or value != int(value) or value < 0:
        raise ValueError(name + '必须为非负整数。')
    return int(value)


def _cards(payload, element):
    conditions = payload['conditions']
    scope = element.get('branch') if element.get('branch') in conditions else element['pipe']
    value = conditions[scope]
    return value.get('cards', value)


def _slots(cards, key, first=None, fallback=None):
    values = [first] + [fallback] * 8 if first is not None else [fallback] * 9
    supplied = cards.get(key)
    if supplied is not None:
        if not isinstance(supplied, list) or len(supplied) > 9:
            raise ValueError(key + '不是最多九槽的数组。')
        for i, value in enumerate(supplied):
            if value is not None:
                values[i] = value
    return values


def _source_number(value, name):
    if isinstance(value, bool):
        raise ValueError(name + '不能使用布尔值。')
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError(name + '必须为有限数值。') from exc
    if not math.isfinite(number):
        raise ValueError(name + '必须为有限数值。')
    return number


def _uniform_changes(model):
    """从源变化卡独立恢复九槽，不调用writer生成期望值。"""
    records = model.get('uniform_loads', [])
    if not isinstance(records, list):
        raise ValueError('源uniform_loads须为列表。')
    element_ids = {int(e['id']) for e in model['elements']}
    metadata = {'source', 'provenance', 'implicit_zero', 'explicit_fields', 'inherited_fields'}
    changes = {}
    for record in records:
        if (not isinstance(record, dict) or set(record) - ({'element_id', 'cases'} | metadata)
                or not {'element_id', 'cases'} <= set(record)):
            raise ValueError('源均布卡须明确element_id和cases，且不含未适配字段。')
        eid = _source_number(record['element_id'], '均布载荷关联单元')
        if eid != int(eid) or int(eid) not in element_ids or int(eid) in changes:
            raise ValueError('源均布卡关联单元不存在、不是整数或重复。')
        cases = record['cases']
        if not isinstance(cases, list) or not 1 <= len(cases) <= 9 or not any(c is not None for c in cases):
            raise ValueError('源均布卡须有最多九槽，清零也须显式零向量。')
        normalized = [None] * 9
        for slot, case in enumerate(cases):
            if case is None:
                continue
            if (not isinstance(case, dict) or set(case) != {'x', 'y', 'z', 'g_factor'}
                    or type(case['g_factor']) is not bool):
                raise ValueError('源均布向量须有x/y/z及布尔g_factor。')
            normalized[slot] = {key: _source_number(case[key], '均布向量' + key) for key in ('x', 'y', 'z')}
            normalized[slot]['g_factor'] = case['g_factor']
        changes[int(eid)] = normalized
    return changes


def _restraint_requests(records):
    """独立展开源双刚度ANC的六个物理自由度，不复用writer转换结果。"""
    if not isinstance(records, list):
        raise ValueError('源约束须为列表。')
    result = []
    keys = {'stiffness_native', 'stiffness_n_per_mm', 'stiffness_nm_per_deg', 'stiffness'}
    for record in records:
        if not isinstance(record, dict):
            raise ValueError('源约束记录须为字段对象。')
        supplied = {key for key in keys if record.get(key) is not None}
        anchor = str(record.get('type', '')).upper().strip() in ('ANC', 'ANCHOR')
        dual = anchor and supplied == {'stiffness_n_per_mm', 'stiffness_nm_per_deg'}
        if len(supplied) > 1 and not dual:
            raise ValueError('源约束刚度单位互斥，只有ANC可显式同时提供平动和转动SI刚度。')
        if not dual:
            result.append(record)
            continue
        if any(_source_number(record[key], key) <= 0 for key in supplied):
            raise ValueError('源双刚度ANC的平动和转动刚度都必须为正。')
        if (any(_source_number(record.get(key, 0), key) != 0 for key in ('gap_mm', 'gap_deg', 'friction'))
                or record.get('direction_cosines') is not None):
            raise ValueError('源双刚度ANC含未适配的间隙、摩擦或方向余弦。')
        for axis in ('X', 'Y', 'Z', 'RX', 'RY', 'RZ'):
            row = {key: value for key, value in record.items() if key not in keys}
            row['type'] = axis
            field = 'stiffness_nm_per_deg' if axis.startswith('R') else 'stiffness_n_per_mm'
            row[field] = record[field]
            result.append(row)
    return result


def _expansion_joint_source(element):
    """按1713/2052/2972独立核对有限长度膨胀节，不自行计算缺省弯曲刚度。"""
    properties = element.get('expansion_joint')
    fields = {'axial_stiffness_n_per_mm', 'transverse_stiffness_n_per_mm',
              'bending_stiffness_nm_per_deg', 'torsional_stiffness_nm_per_deg', 'effective_diameter_mm'}
    metadata = {'source', 'provenance', 'explicit_fields', 'inherited_fields'}
    if (not isinstance(properties, dict) or set(properties) - (fields | metadata)
            or not {'axial_stiffness_n_per_mm', 'effective_diameter_mm'} <= set(properties)):
        raise ValueError('源膨胀节缺少轴向刚度/有效内径或含未适配字段。')
    if math.hypot(*[_source_number(element[k], '膨胀节长度') for k in ('dx', 'dy', 'dz')]) <= 0:
        raise ValueError('源零长度膨胀节尚未适配。')
    values = {key: _source_number(value, key) for key, value in properties.items()
              if key in fields and value is not None}
    if (values.get('axial_stiffness_n_per_mm', 0) <= 0
            or values.get('effective_diameter_mm', -1) < 0
            or any(value < 0 for value in values.values())
            or ((values.get('transverse_stiffness_n_per_mm', 0) > 0)
                == (values.get('bending_stiffness_nm_per_deg', 0) > 0))):
        raise ValueError('源有限长度膨胀节的刚度或有效内径无效；横向/弯曲须有且只有一项正值。')
    if 'torsional_stiffness_nm_per_deg' in values and values['torsional_stiffness_nm_per_deg'] <= 0:
        raise ValueError('源显式膨胀节扭转刚度须为正。')
    return values


def verify_document_cards(job):
    """返回固定列CII与cards.json的逐项比对，不写文件、不启动原生程序。"""
    path = Path(job).expanduser().resolve()
    result = {'job': str(path), 'scope': 'source SI input versus generated CII cards',
              'document_cards_match': False, 'verified': False,
              'native_input_readback_verified': False, 'analysis_complete': False,
              'checks': [], 'errors': [], 'unverified_fields': [
                  '原生NTXT回显、材料库/规范版本、Load Case Editor组合及求解结果未由此检查验证。']}
    checks = result['checks']

    def check(field, expected, actual, element_id=None, source_value=None,
              source_unit=None, native_unit=None, exact=False, minimum_tolerance=1e-7,
              relative_tolerance=6e-7):
        expected = float(expected)
        if not math.isfinite(expected):
            raise ValueError(field + '换算后的期望值不是有限数值。')
        tolerance = 0.0 if exact else max(minimum_tolerance, abs(expected) * relative_tolerance)
        matches = actual is not None and math.isfinite(float(actual)) and abs(actual - expected) <= tolerance
        checks.append({'field': field, 'element_id': element_id, 'source_value': source_value,
                       'source_unit': source_unit, 'expected_native': expected, 'actual_native': actual,
                       'native_unit': native_unit, 'tolerance': tolerance, 'matches': matches})

    def physical(field, source, actual, scale=1.0, offset=0.0, element_id=None,
                 source_unit=None, native_unit=None, minimum_tolerance=1e-7,
                 relative_tolerance=6e-7):
        check(field, float(source) * scale + offset, actual, element_id, source,
              source_unit, native_unit, minimum_tolerance=minimum_tolerance,
              relative_tolerance=relative_tolerance)

    try:
        card_file, cii_file = path / 'cards.json', path / 'model.cii'
        card_bytes, cii_bytes = card_file.read_bytes(), cii_file.read_bytes()
        payload = json.loads(card_bytes.decode('utf-8-sig'))
        model = payload['source_model']
        if model.get('units') != 'mm' or not model.get('elements'):
            raise ValueError('源模型必须声明mm并包含单元。')
        sections = _sections(cii_bytes.decode('ascii'))
        result['fingerprints'] = {'cards_json_sha256': hashlib.sha256(card_bytes).hexdigest(),
                                  'cii_sha256': hashlib.sha256(cii_bytes).hexdigest()}
        version_line = sections['VERSION'][0]
        if len(version_line) != 36 or not version_line.startswith('  '):
            raise ValueError('VERSION须使用2X,2G13.6,I8格式。')
        version = [float(version_line[a:b]) for a, b in [(2, 15), (15, 28), (28, 36)]]
        if version != [5.0, 11.0, 1252.0]:
            raise ValueError('仅核对CII5/CAESAR11/1252格式。')
        units = sections['UNITS']
        if (len(units) < 13 or units[4].strip() != 'ENGLISH'
                or [line.strip() for line in units[6:13]] != ['in.', 'lb.', 'lbm', 'in.lb.', 'ft.lb.', 'lb./sq.in.', 'F']):
            raise ValueError('CII单位标签未匹配已声明的ENGLISH输入单位。')
        control = _numbers(sections['CONTROL'])
        if len(control) != 19:
            raise ValueError('CONTROL计数须为6+13项。')
        control = [_integer(v, 'CONTROL计数') for v in control]
        elements = model['elements']
        check('element_count', len(elements), control[0], exact=True)
        if len(sections['ELEMENTS']) != control[0] * 15:
            raise ValueError('ELEMENTS每单元须有15行。')
        native_elements = []
        for i in range(control[0]):
            block = sections['ELEMENTS'][i * 15:(i + 1) * 15]
            rel, pointers = _numbers(block[:9]), _numbers(block[12:15])
            if len(rel) != 53 or len(pointers) != 15:
                raise ValueError('REL或IEL固定列长度错误。')
            native_elements.append((rel, [_integer(v, 'IEL指针') for v in pointers]))
        bends = _blocks(sections['BEND'], 14, control[6])
        rigids = _blocks(sections['RIGID'], 2, control[7])
        expansion_lines = sections['EXPJT']
        if (len(expansion_lines) != control[8]
                or any(len(_numbers([line])) != 5 for line in expansion_lines)):
            raise ValueError('EXPJT每辅助块须为一行五项。')
        expansion_joints = _blocks(expansion_lines, 5, control[8])
        force_lines = sections['FORCMNT']
        if len(force_lines) != control[11] * 20:
            raise ValueError('FORCMNT每辅助组必须为两节点、每节点10行。')
        for start in range(0, len(force_lines), 10):
            shape = [len(_numbers([line])) for line in force_lines[start:start + 10]]
            if shape != [1] + [6] * 9:
                raise ValueError('FORCMNT节点号必须独占一行，随后九行各含六个向量分量；旧55值连续打包会使原生F1/F4串位。')
        forces = _blocks(force_lines, 110, control[11])
        uniform_lines = sections['UNIFORM']
        if (len(uniform_lines) != control[12] * 6
                or any(len(_numbers([line])) != 6 for line in uniform_lines)):
            raise ValueError('UNIFORM每辅助组须有六行，每行六项，共36值。')
        uniforms = _blocks(uniform_lines, 36, control[12])
        uniform_changes = _uniform_changes(model)
        allowables = _blocks(sections['ALLOWBLS'], 153, control[15])
        tees = _blocks(sections['SIF&TEES'], 60, control[16])
        reducers = _blocks(sections['REDUCERS'], 5, control[4])
        rest_lines = sections['RESTRANT']
        if len(rest_lines) != control[9] * 24:
            raise ValueError('RESTRANT每组应有6×4行（含tag/GUID）。')
        rests = [[_numbers(rest_lines[g * 24 + j * 4:g * 24 + j * 4 + 2])
                  for j in range(6)] for g in range(control[9])]
        if any(len(row) != 9 for group in rests for row in group):
            raise ValueError('约束行应有九项。')
        material_lines = (control[0] + 5) // 6
        materials = _numbers(sections['MISCEL_1'][:material_lines])
        if len(materials) != control[0]:
            raise ValueError('材料数组长度与单元数不符。')
        execution = sections['MISCEL_1'][material_lines:]
        if len(execution) != 4:
            raise ValueError('文档CII出现未适配的喷嘴/弹簧架或执行区块。')
        from execution_options import DEFAULTS, ROWS, REAL_FIELDS, validate
        expected_execution = {**DEFAULTS, **validate(model.get('execution_options', {}))}
        actual_execution_rows = []
        for index, (row, keys) in enumerate(zip(execution, ROWS), 1):
            actual_execution = _numbers([row])
            # 不让zip静默忽略缺失/额外列，尤其首行末列的Liberal Allowable。
            if len(actual_execution) != len(keys):
                raise ValueError(f'MISCEL_1执行卡第{index}行须有{len(keys)}列，实际{len(actual_execution)}列。')
            actual_execution_rows.append(actual_execution)
            for key, value in zip(keys, actual_execution):
                if key != 'ambient_f':
                    # 当前执行实数卡保留六位小数；半个末位仅用于文本舍入，枚举仍须精确。
                    check('execution.' + key, expected_execution[key], value,
                          exact=key not in REAL_FIELDS, minimum_tolerance=5.000001e-7,
                          relative_tolerance=0)
        ambient_native = actual_execution_rows[1][2]
        owners = {'force': Counter(), 'uniform': Counter(), 'restraint': Counter(), 'bend': Counter(),
                  'expansion_joint': Counter(),
                  'rigid': Counter(), 'reducer': Counter(), 'tee': Counter()}
        sizes = {0: len(bends), 1: len(rigids), 2: len(expansion_joints), 3: len(rests), 5: len(forces),
                 6: len(uniforms), 9: len(allowables), 10: len(tees), 12: len(reducers)}
        all_bend_nodes = []
        active_uniform = None
        for e, (rel, pointers), material in zip(elements, native_elements, materials):
            eid = e['id']
            c = _cards(payload, e)
            for offset, name in [(0, 'n1'), (1, 'n2')]:
                check(name, e[name], rel[offset], eid, exact=True)
            for offset, key in [(2, 'dx'), (3, 'dy'), (4, 'dz'), (5, 'diameter_mm'), (6, 'thickness_mm')]:
                physical(key, e[key], rel[offset], 1 / 25.4, element_id=eid,
                         source_unit='mm', native_unit='in.')
            for offset, key in [(7, 'insulation_mm'), (8, 'corrosion_mm')]:
                physical(key, c[key], rel[offset], 1 / 25.4, element_id=eid,
                         source_unit='mm', native_unit='in.')
            temperature = _slots(c, 'temperature_cases_c', c['temperature_c'])
            pressure = _slots(c, 'pressure_cases_mpa', c['pressure_mpa'])
            for j in range(9):
                if temperature[j] is None:
                    check(f'T{j + 1}.unrequested', 0, rel[9 + j], eid, exact=True)
                else:
                    physical(f'T{j + 1}', temperature[j], rel[9 + j], 1.8, 32, eid, 'C', 'F')
                if pressure[j] is None:
                    check(f'P{j + 1}.unrequested', 0, rel[18 + j], eid, exact=True)
                else:
                    physical(f'P{j + 1}', pressure[j], rel[18 + j], _PSI_PER_MPA,
                             element_id=eid, source_unit='MPa', native_unit='psi')
            physical('E_cold', c['elastic_modulus_mpa'], rel[27], _PSI_PER_MPA,
                     element_id=eid, source_unit='MPa', native_unit='psi')
            physical('poisson_ratio', c['poisson_ratio'], rel[28], element_id=eid)
            for offset, key in [(29, 'pipe_density_kg_m3'), (30, 'insulation_density_kg_m3'), (31, 'fluid_density_kg_m3')]:
                physical(key, c[key], rel[offset], _DENSITY, element_id=eid,
                         source_unit='kg/m3', native_unit='lb/in3')
            physical('mill_tolerance_percent', c['mill_tolerance_percent'], rel[32], element_id=eid)
            hydro = c.get('hydrotest_pressure_mpa')
            hydro = _source_number(0 if hydro is None else hydro, '水压试验压力MPa')
            if hydro < 0:
                raise ValueError('水压试验压力不能为负。')
            physical('hydrotest_pressure_mpa', hydro, rel[35], _PSI_PER_MPA,
                     element_id=eid, source_unit='MPa', native_unit='psi')
            for j, value in enumerate(_slots(c, 'hot_elastic_modulus_mpa', fallback=c['elastic_modulus_mpa'])):
                physical(f'EH{j + 1}', value, rel[36 + j], _PSI_PER_MPA,
                         element_id=eid, source_unit='MPa', native_unit='psi')
            check('material_id', c.get('material_id', 1), material, eid, exact=True)
            physical('ambient_c', c['ambient_c'], ambient_native, 1.8, 32, eid, 'C', 'F',
                     minimum_tolerance=5.000001e-7, relative_tolerance=0)
            for j, pointer in enumerate(pointers):
                if j in sizes:
                    if pointer > sizes[j]:
                        raise ValueError('IEL指向不存在的辅助数据块。')
                elif pointer:
                    raise ValueError('文档CII含未适配的辅助指针，不能省略检查。')
            if int(eid) in uniform_changes:
                active_uniform = uniform_changes[int(eid)]
            check('uniform.pointer_present', int(active_uniform is not None), int(pointers[6] > 0), eid, exact=True)
            if pointers[6]:
                owners['uniform'][pointers[6]] += 1
            if active_uniform is not None:
                actual_uniform = uniforms[pointers[6] - 1] if pointers[6] else [None] * 36
                for slot, vector in enumerate(active_uniform):
                    g_factor = vector['g_factor'] if vector is not None else False
                    for axis, key in enumerate(('x', 'y', 'z')):
                        value = vector[key] if vector is not None else 0
                        physical(f'U{slot + 1}.{key}', value, actual_uniform[slot * 4 + axis],
                                 1 if g_factor else 1 / _UNIFORM_N_M_PER_LB_IN, element_id=eid,
                                 source_unit='g' if g_factor else 'N/m', native_unit='g' if g_factor else 'lb./in.')
                    check(f'U{slot + 1}.g_factor', int(g_factor), actual_uniform[slot * 4 + 3], eid, exact=True)
            if not pointers[9]:
                raise ValueError('单元缺少ALLOWBLS指针。')
            allowable = allowables[pointers[9] - 1]
            physical('SC', c['allowable_mpa'], allowable[0], _PSI_PER_MPA,
                     element_id=eid, source_unit='MPa', native_unit='psi')
            for j, (value, offset) in enumerate(zip(_slots(c, 'hot_allowable_mpa', fallback=c['allowable_mpa']),
                                                   [1, 2, 3, 12, 13, 14, 15, 16, 17])):
                physical(f'SH{j + 1}', value, allowable[offset], _PSI_PER_MPA,
                         element_id=eid, source_unit='MPa', native_unit='psi')
            for j, (value, offset) in enumerate(zip(_slots(c, 'stress_range_reduction_factors', fallback=1),
                                                   [4, 5, 6, 18, 19, 20, 21, 22, 23])):
                physical(f'allowable_F{j + 1}', value, allowable[offset], element_id=eid)
            physical('yield_mpa', c['yield_mpa'], allowable[8], _PSI_PER_MPA,
                     element_id=eid, source_unit='MPa', native_unit='psi')
            check('code_family_id', c.get('code_id', 3), allowable[11], eid, exact=True)
            attached = {int(rel[0]), int(rel[1])}
            kind = e['kind']
            for key, offset in [('bend', 0), ('rigid', 1), ('expansion_joint', 2), ('reducer', 12)]:
                check(key + '.pointer_present', int(kind == key), int(pointers[offset] > 0), eid, exact=True)
            if kind == 'bend' and pointers[0]:
                b = bends[pointers[0] - 1]
                owners['bend'][pointers[0]] += 1
                physical('bend.radius', e['bend_radius_mm'], b[0], 1 / 25.4, element_id=eid,
                         source_unit='mm', native_unit='in.')
                check('bend.flange_count', e.get('bend_flange_count', 0), b[1], eid, exact=True)
                physical('bend.fitting_wall', e['thickness_mm'], b[9], 1 / 25.4,
                         element_id=eid, source_unit='mm', native_unit='in.')
                if 'bend_intermediate_nodes' in e:
                    requested = {int(p.get('slot', j + 1)): p
                                 for j, p in enumerate(e['bend_intermediate_nodes'])}
                    for j in range(3):
                        position = requested.get(j + 1, {'node': 0, 'angle_deg': 0})
                        check(f'bend.angle{j + 1}', position['angle_deg'], b[2 + j * 2], eid, exact=True)
                        check(f'bend.node{j + 1}', position['node'], b[3 + j * 2], eid, exact=True)
                else:
                    result['unverified_fields'].append(f'单元{eid}未在文档显式指定弯头附加节点，仅检查唯一性与归属。')
                for j in (3, 5, 7):
                    if b[j]:
                        node = _integer(b[j], '弯头附加节点')
                        all_bend_nodes.append(node)
                        attached.add(node)
            elif kind == 'rigid' and pointers[1]:
                b = rigids[pointers[1] - 1]
                owners['rigid'][pointers[1]] += 1
                physical('rigid.weight', e.get('weight_kg', 0), b[0], _LB_PER_KG,
                         element_id=eid, source_unit='kg', native_unit='lbm')
                native_type = e.get('rigid_type', {'VALV': 1, 'FLAN': 2}.get(e.get('source_type'), 0))
                check('rigid.type', native_type, b[1], eid, exact=True)
            elif kind == 'expansion_joint' and pointers[2]:
                b = expansion_joints[pointers[2] - 1]
                owners['expansion_joint'][pointers[2]] += 1
                properties = _expansion_joint_source(e)
                for field, offset, scale, source_unit, native_unit in (
                        ('axial_stiffness_n_per_mm', 0, 5.71014716277, 'N/mm', 'lb./in.'),
                        ('transverse_stiffness_n_per_mm', 1, 5.71014716277, 'N/mm', 'lb./in.'),
                        ('bending_stiffness_nm_per_deg', 2, _INLB_PER_NM, 'N.m/deg', 'in.lb./deg'),
                        ('effective_diameter_mm', 4, 1 / 25.4, 'mm', 'in.')):
                    if field in properties:
                        physical('expansion_joint.' + field, properties[field], b[offset], scale,
                                 element_id=eid, source_unit=source_unit, native_unit=native_unit)
                    else:
                        check('expansion_joint.' + field + '.native_calculated', 0, b[offset], eid, exact=True)
                if 'torsional_stiffness_nm_per_deg' in properties:
                    physical('expansion_joint.torsional_stiffness_nm_per_deg', properties['torsional_stiffness_nm_per_deg'],
                             b[3], _INLB_PER_NM, element_id=eid, source_unit='N.m/deg', native_unit='in.lb./deg')
                else:
                    check('expansion_joint.target_default_torsion', 100000, b[3], eid, exact=True)
                    result['unverified_fields'].append(f'单元{eid}膨胀节扭转刚度未由原文给出，采用2019帮助2972的100000 in.lb/deg默认，不是源厂家参数。')
            elif kind == 'reducer' and pointers[12]:
                b = reducers[pointers[12] - 1]
                owners['reducer'][pointers[12]] += 1
                for offset, key in [(0, 'second_diameter_mm'), (1, 'second_thickness_mm')]:
                    physical(key, e[key], b[offset], 1 / 25.4, element_id=eid,
                             source_unit='mm', native_unit='in.')
                physical('reducer.alpha_deg', e.get('reducer_alpha_deg', 0), b[2], element_id=eid)
            for key, offset, groups, node_offsets in [
                    ('force', 5, forces, (0, 55)), ('restraint', 3, rests, ()), ('tee', 10, tees, (0, 30))]:
                if pointers[offset]:
                    owners[key][pointers[offset]] += 1
                    group = groups[pointers[offset] - 1]
                    group_nodes = [int(row[0]) for row in group if row[0]] if key == 'restraint' else [int(group[j]) for j in node_offsets if group[j]]
                    for node in group_nodes:
                        check(key + '.node_incident', 1, int(node in attached), eid, exact=True)
        if len(set(all_bend_nodes)) != len(all_bend_nodes) or set(all_bend_nodes) & {n['id'] for n in model['nodes']}:
            raise ValueError('CII弯头附加节点重复或与核心节点冲突。')
        for key, count in [('bend', len(bends)), ('rigid', len(rigids)), ('expansion_joint', len(expansion_joints)), ('reducer', len(reducers)),
                           ('force', len(forces)), ('uniform', len(uniforms)), ('restraint', len(rests)), ('tee', len(tees))]:
            for number in range(1, count + 1):
                check(key + '.auxiliary_reference_count', 1, owners[key][number], exact=True)
        actual_forces = {}
        for group in forces:
            for start in (0, 55):
                if group[start]:
                    node = _integer(group[start], '节点力节点')
                    if node in actual_forces:
                        raise ValueError('CII重复施加同一节点力。')
                    actual_forces[node] = group[start:start + 55]
                elif any(group[start + 1:start + 55]):
                    raise ValueError('CII力矩向量没有有效节点号。')
        requested_forces = model.get('forces', [])
        check('force_node_count', len(requested_forces), len(actual_forces), exact=True)
        result['requested_force_slots'] = []
        for record in requested_forces:
            node = int(record['node'])
            actual = actual_forces.get(node)
            check('force.node_present', 1, int(actual is not None), source_value=node, exact=True)
            slots = []
            for j in range(9):
                case = record['cases'][j] if j < len(record['cases']) else None
                if case is not None:
                    if set(case) != set(_FORCE_KEYS):
                        raise ValueError('源F向量包含缺失或未知物理分量。')
                    slots.append(j + 1)
                for k, field in enumerate(_FORCE_KEYS):
                    value = case[field] if case is not None else 0
                    physical(f'node{node}.F{j + 1}.{field}', value,
                             actual[1 + j * 6 + k] if actual is not None else None,
                             1 / _N_PER_LB if k < 3 else _INLB_PER_NM,
                             source_unit='N' if k < 3 else 'N.m', native_unit='lb.' if k < 3 else 'in.lb.')
            result['requested_force_slots'].append({'node': node, 'slots': slots})
        actual_rest = [r for group in rests for r in group if r[0]]
        source_rest = payload.get('restraints', model.get('restraints', []))
        requested_rest = _restraint_requests(source_rest)
        check('restraint_count', len(requested_rest), len(actual_rest), exact=True)
        for r in requested_rest:
            label = str(r['type']).strip().upper()
            type_id = _REST_TYPES[label]
            rotational = label in ('RX', 'RY', 'RZ')
            if r.get('stiffness_native') is not None:
                stiffness = r['stiffness_native']
            elif r.get('stiffness_n_per_mm') is not None or r.get('stiffness') is not None:
                stiffness = r.get('stiffness_n_per_mm', r.get('stiffness')) * 5.71014716277
            elif r.get('stiffness_nm_per_deg') is not None:
                stiffness = r['stiffness_nm_per_deg'] * _INLB_PER_NM
            else:
                stiffness = 1e12
            axis = label.lstrip('+-R')
            direction = r.get('direction_cosines', {'X': [1, 0, 0], 'Y': [0, 1, 0], 'Z': [0, 0, 1]}.get(axis, [0, 0, 0]))
            expected = [r['node'], type_id, stiffness,
                        r.get('gap_deg' if rotational else 'gap_mm', 0) / (1 if rotational else 25.4),
                        r.get('friction', 0), r.get('connecting_node', 0), *direction]
            index = next((i for i, row in enumerate(actual_rest) if row[0] == r['node'] and row[1] == type_id and row[5] == r.get('connecting_node', 0)), None)
            actual = actual_rest.pop(index) if index is not None else [None] * 9
            for j, field in enumerate(['node', 'type', 'stiffness', 'gap', 'friction', 'connecting_node', 'cos_x', 'cos_y', 'cos_z']):
                check(f'restraint{r["node"]}.{field}', expected[j], actual[j], exact=j in (0, 1, 5))
        actual_tees = [group[start:start + 30] for group in tees for start in (0, 30) if group[start]]
        check('sif_tee_count', len(model.get('tees', [])), len(actual_tees), exact=True)
        for tee in model.get('tees', []):
            index = next((i for i, row in enumerate(actual_tees) if row[0] == tee['node']), None)
            actual = actual_tees.pop(index) if index is not None else [None] * 30
            check(f'sif{tee["node"]}.type', tee.get('type', 3), actual[1], exact=True)
            for key, offset in [('sif_in_plane', 2), ('sif_out_plane', 3)]:
                if tee.get(key) is not None:
                    physical(f'sif{tee["node"]}.{key}', tee[key], actual[offset])
            for key, offset in [('pad_thickness_mm', 6), ('fitting_outer_radius_mm', 7), ('crotch_radius_mm', 8)]:
                physical(f'sif{tee["node"]}.{key}', tee.get(key, 0), actual[offset], 1 / 25.4,
                         source_unit='mm', native_unit='in.')
        result['counts'] = {'elements': len(elements), 'bend_blocks': len(bends), 'rigid_blocks': len(rigids),
                            'reducer_blocks': len(reducers), 'force_auxiliary_groups': len(forces),
                            'expansion_joint_blocks': len(expansion_joints),
                            'uniform_auxiliary_groups': len(uniforms), 'source_uniform_changes': len(uniform_changes),
                            'source_force_nodes': len(requested_forces), 'source_restraints': len(source_rest),
                            'native_restraint_records': len(requested_rest)}
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, IndexError) as exc:
        result['errors'].append(str(exc))
    result['matched'] = sum(c['matches'] for c in checks)
    result['mismatched'] = len(checks) - result['matched']
    result['checks_total'] = len(checks)
    result['document_cards_match'] = result['verified'] = bool(checks and not result['errors'] and not result['mismatched'])
    return result
