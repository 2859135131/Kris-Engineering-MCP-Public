"""把有连接关系的管系写入 CAESAR II 2019 CII，所有单位换算集中在此处。"""

from collections import Counter, defaultdict, deque
from copy import deepcopy
import math

from conditions import CASE_ARRAY_FIELDS, OPTIONAL_FIELDS, _parse

PSI_PER_MPA = 145.03773773
LBM_PER_KG = 2.20462262185
DENSITY_FACTOR = 0.000036127292
NEWTONS_PER_LBF = 4.4482216152605
IN_LBF_PER_NM = 8.85074579133
N_PER_M_PER_LBF_PER_IN = NEWTONS_PER_LBF / 0.0254
FORCE_COMPONENTS = ('fx_n', 'fy_n', 'fz_n', 'mx_nm', 'my_nm', 'mz_nm')
# 2019官方2972：未指定膨胀节扭转刚度时，默认100000 in.lb/deg。
EXPJT_DEFAULT_TORSION_INLB_PER_DEG = 100000.0
# 本机2019原生往返已确认：ENGLISH的COORDS使用复合长度ft，单元增量仍为in。
GLOBAL_COORDINATE_MM_PER_UNIT = 304.8
# Rigid Type只决定原生刚性件图形分类，不代替真实重量、刚度或管件目录。
RIGID_TYPE_NAMES = {0: '未指定', 1: '阀门', 2: '单片法兰', 3: '法兰对', 4: '带法兰阀门'}
RIGID_TYPE_BY_SOURCE = {'VALV': 1, 'FLAN': 2, 'GASK': 0, 'INST': 0, 'PCOM': 0}
RESTRAINT_CODES = {
    'ANC': 1, 'X': 2, 'Y': 3, 'Z': 4, 'RX': 5, 'RY': 6, 'RZ': 7,
    'GUI': 8, 'GUIDE': 8, 'LIM': 9, '+X': 13, '+Y': 14, '+Z': 15,
    '-X': 16, '-Y': 17, '-Z': 18,
}


def numeric_lines(values, integer=False):
    """写 FORTRAN 的 2X,6G13.6 / 2X,6I13；不依赖旧直管适配器。"""
    if not integer and any(not math.isfinite(float(v)) or abs(float(v)) > 3.4028234663852886e38 for v in values):
        raise ValueError('卡片数值必须为有限值且处于2019原生单精度范围内。')
    fmt = (lambda v: f'{int(v):13d}') if integer else (lambda v: f'{float(v):13.6E}')
    return ['  ' + ''.join(fmt(v) for v in values[i:i + 6]) for i in range(0, len(values), 6)]


def _text(value, max_length=500):
    # CII 使用1252代码页；完整中文来源保留于上游快照/卡片JSON中。
    value = str(value).encode('ascii', errors='replace').decode('ascii')[:max_length]
    return f'       {len(value):5d} {value}'


def _number(value, name, minimum=None, maximum=None):
    if isinstance(value, bool):
        raise ValueError(f'{name}不能使用布尔值。')
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f'{name}必须为有限数值。') from exc
    if not math.isfinite(number) or (minimum is not None and number < minimum) or (maximum is not None and number > maximum):
        raise ValueError(f'{name}数值超出范围或不是有限值。')
    return number


def _condition_key(conditions_by_pipe, pipe, branch=None):
    if branch is not None and branch in conditions_by_pipe:
        return branch
    if pipe in conditions_by_pipe:
        return pipe
    raise ValueError(f'管线/分支{branch or pipe}缺少已解析条件。')


def _rigid_type(element):
    """显式图形类型优先；不把垫片、仪表或未知元件猜成阀门。"""
    if 'rigid_type' in element:
        value = element['rigid_type']
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not 0 <= value <= 4 or not math.isfinite(value) or value != int(value)):
            raise ValueError('rigid_type必须为0..4的整数：未指定、阀门、单片法兰、法兰对或带法兰阀门。')
        return int(value), 'explicit_override'
    source_type = str(element.get('source_type') or '').strip().upper()
    identity = element.get('native_identity') or {}
    if element.get('native_identity_verified') is True and identity.get('schema') == 'e3d-native-identity/1':
        skey = str(identity.get('raw', {}).get('skey') or '').upper()
        if source_type == 'INST' and skey == 'CVFL' and identity.get('display_kind') == 'valve':
            return 1, 'native_idf_skey_mapping'
    if source_type in RIGID_TYPE_BY_SOURCE:
        return RIGID_TYPE_BY_SOURCE[source_type], 'source_type_mapping'
    return 0, 'unspecified_default'


def element_name(element):
    """原生名称保留物理身份；图形为通用刚性段时也能辨认垫片和仪表。"""
    if element.get('source_origin') == 'document' and element.get('name') is not None:
        return str(element['name'])
    source = element.get('source', str(element['id']))
    if element.get('kind') != 'rigid':
        return source
    identity = element.get('native_identity') or {}
    skey = identity.get('raw', {}).get('skey') if element.get('native_identity_verified') is True else None
    labels = {'CVFL': 'CONTROL_VALVE', 'OP': 'ORIFICE_PLATE', 'SB': 'SPEC_BLIND'}
    label = labels.get(skey, {'VALV':'VALVE','FLAN':'FLANGE','GASK':'GASKET','INST':'INSTRUMENT',
                                'PCOM':'PIPING_COMPONENT'}.get(element.get('source_type'),'RIGID'))
    return f'{label} | {source}'


def _cards(conditions_by_pipe, pipe, branch=None):
    payload = conditions_by_pipe[_condition_key(conditions_by_pipe, pipe, branch)]
    return payload.get('cards', payload)


def _optional_cards(cards):
    """即使绕过条件工具直接调用writer，可选卡片也必须经过同样的单位/范围检查。"""
    return {field: _parse(cards[field], field, field) for field in OPTIONAL_FIELDS
            if field in cards and cards[field] is not None}


def _case_values(cards, optional):
    """未请求的T/P槽保持None；热E/SH/f沿用既有writer的冷E/SC/1回退。"""
    first_temperature = _parse(cards['temperature_c'], 'temperature_c', 'temperature_c')
    first_pressure = _parse(cards['pressure_mpa'], 'pressure_mpa', 'pressure_mpa')
    result = {
        'temperature_cases_c': [first_temperature] + [None] * 8,
        'pressure_cases_mpa': [first_pressure] + [None] * 8,
        'hot_elastic_modulus_mpa': [_number(cards['elastic_modulus_mpa'], '冷弹性模量', 0.000001)] * 9,
        'hot_allowable_mpa': [_number(cards['allowable_mpa'], '冷许用应力', 0.000001)] * 9,
        'stress_range_reduction_factors': [1.0] * 9,
    }
    for field in CASE_ARRAY_FIELDS:
        for i, value in enumerate(optional.get(field, [])):
            if value is not None:
                result[field][i] = value
    return result


def _node_map(model):
    nodes = {}
    for node in model['nodes']:
        number = int(node['id'])
        if number in nodes or number <= 0 or number > 32000:
            raise ValueError('节点编号重复或超出适配范围1..32000。')
        point = [_number(v, '节点坐标') for v in node['xyz_mm']]
        if len(point) != 3:
            raise ValueError('节点坐标必须有三个分量。')
        nodes[number] = point
    return nodes


def _node_number(value, name):
    number = _number(value, name, 1, 32000)
    if number != int(number):
        raise ValueError(f'{name}必须为1..32000内的整数。')
    return int(number)


def _bend_layout(model, nodes):
    """显式角度节点优先；仅旧输入未提供该字段时分配M和near节点。"""
    layouts, reserved = {}, set(nodes)
    for i, element in enumerate(model['elements']):
        if element.get('kind') != 'bend' or 'bend_intermediate_nodes' not in element:
            continue
        given = element['bend_intermediate_nodes']
        if not isinstance(given, list) or len(given) > 3:
            raise ValueError('bend_intermediate_nodes必须为最多三个角度节点的列表。')
        total = _number(element.get('bend_angle_deg', 180), '弯头总角度', 0.000001, 180)
        positions, used_angles, used_slots = [], set(), set()
        for position_index, item in enumerate(given, 1):
            if not isinstance(item, dict) or 'node' not in item or 'angle_deg' not in item:
                raise ValueError('弯头角度节点必须明确给出node和angle_deg。')
            if set(item) - {'node', 'angle_deg', 'slot', 'source', 'provenance'}:
                raise ValueError('弯头角度节点含未适配字段。')
            node = _node_number(item['node'], '弯头附加节点')
            angle = _number(item['angle_deg'], '弯头节点角度')
            slot = _number(item.get('slot', position_index), '弯头角度槽位', 1, 3)
            if slot != int(slot) or slot in used_slots:
                raise ValueError('弯头角度槽位必须为不重复的1..3整数。')
            if angle != -2.02020 and not 0 <= angle <= total:
                raise ValueError('弯头节点角度须在总角范围内，或为原生M标记-2.02020。')
            if node in reserved or angle in used_angles:
                raise ValueError('弯头附加节点与已有节点冲突，或角度位置重复。')
            reserved.add(node)
            used_angles.add(angle)
            used_slots.add(slot)
            positions.append({'node': node, 'angle_deg': angle, 'slot': int(slot)})
        layouts[i] = positions
    available = (n for n in range(max(nodes) + 1, 32001) if n not in reserved)
    for i, element in enumerate(model['elements']):
        if element.get('kind') == 'bend' and i not in layouts:
            try:
                layouts[i] = [{'node': next(available), 'angle_deg': -2.02020},
                              {'node': next(available), 'angle_deg': 0.0}]
            except StopIteration as exc:
                raise ValueError('弯头附加节点超出适配范围。') from exc
    return layouts


def _incident_elements(model, bend_layout):
    incident = defaultdict(list)
    for i, element in enumerate(model['elements']):
        for node in (int(element['n1']), int(element['n2'])):
            incident[node].append(i)
        for position in bend_layout.get(i, []):
            incident[position['node']].append(i)
    return incident


def _force_groups(model, incident):
    """2019官方1713.html/o337044：2×(node+9×FX,FY,FZ,MX,MY,MZ)。"""
    supplied = model.get('forces', [])
    if not isinstance(supplied, list):
        raise ValueError('forces必须为节点力列表。')
    for key in ('loads', 'wind_loads', 'displacements', 'accelerations'):
        if model.get(key):
            raise ValueError(f'尚未适配负荷字段{key}，不能静默省略。')
    groups, seen = defaultdict(list), set()
    metadata = {'source', 'provenance', 'implicit_zero', 'explicit_fields', 'inherited_fields'}
    for record in supplied:
        if not isinstance(record, dict) or set(record) - ({'node', 'cases', 'element_id'} | metadata):
            raise ValueError('节点力含未知字段或未适配负荷，必须使用node和cases。')
        if 'node' not in record or 'cases' not in record:
            raise ValueError('节点力必须明确给出node和cases。')
        node = _node_number(record['node'], '节点力节点')
        if node in seen:
            raise ValueError('同一节点的力必须合并为一个F1-F9记录，不能重复施加。')
        seen.add(node)
        cases = record['cases']
        if not isinstance(cases, list) or not 1 <= len(cases) <= 9 or not any(c is not None for c in cases):
            raise ValueError('节点力cases必须为F1-F9的1..9项稀疏列表，且至少请求一个向量。')
        block, slots = [node], []
        for slot in range(9):
            case = cases[slot] if slot < len(cases) else None
            if case is None:
                block += [0.0] * 6
                continue
            if not isinstance(case, dict) or set(case) != set(FORCE_COMPONENTS):
                raise ValueError('每个F向量须明确给出fx_n/fy_n/fz_n/mx_nm/my_nm/mz_nm六分量，不接受未知负荷。')
            vector = [_number(case[key], f'F{slot + 1}.{key}') for key in FORCE_COMPONENTS]
            block += [v / NEWTONS_PER_LBF for v in vector[:3]]
            block += [v * IN_LBF_PER_NM for v in vector[3:]]
            slots.append(slot + 1)
        candidates = incident.get(node, [])
        if record.get('element_id') is not None:
            element_id = _node_number(record['element_id'], '节点力关联单元')
            candidates = [i for i in candidates if int(model['elements'][i]['id']) == element_id]
        index = next((i for i in candidates if len(groups[i]) < 2), None)
        if index is None:
            raise ValueError('节点力节点没有关联单元，或每个关联单元的两个力节点槽均已占用。')
        groups[index].append({'node': node, 'requested_slots': slots, 'block': block})
    return groups


def _uniform_groups(model):
    """完整均布变化卡按单元顺序继承，并为每个有效单元显式物化36值。

    2019官方1713给出36值/6行及UX/UY/UZ/G旗标次序；2149明确九槽及
    沿后续单元继承。源解析器先补齐局部省略值，cases中的None只表示未用槽。
    """
    supplied = model.get('uniform_loads', [])
    if not isinstance(supplied, list):
        raise ValueError('uniform_loads必须为均布变化卡列表。')
    if not supplied:
        return {}
    indices = {}
    for index, element in enumerate(model['elements']):
        value = _number(element['id'], '均布载荷关联单元', 1)
        if value != int(value) or int(value) in indices:
            raise ValueError('均布载荷关联单元编号须为不重复的正整数。')
        indices[int(value)] = index
    metadata = {'source', 'provenance', 'implicit_zero', 'explicit_fields', 'inherited_fields'}
    changes = {}
    for record in supplied:
        if not isinstance(record, dict) or set(record) - ({'element_id', 'cases'} | metadata):
            raise ValueError('均布载荷含未知字段，必须使用element_id和cases。')
        if 'element_id' not in record or 'cases' not in record:
            raise ValueError('均布载荷必须明确给出element_id和cases。')
        element_id = _number(record['element_id'], '均布载荷关联单元', 1)
        if element_id != int(element_id) or int(element_id) not in indices:
            raise ValueError('均布载荷关联单元不存在或不是正整数。')
        index = indices[int(element_id)]
        if index in changes:
            raise ValueError('同一单元的均布载荷须合并为一张完整变化卡，不能重复提供。')
        cases = record['cases']
        if not isinstance(cases, list) or not 1 <= len(cases) <= 9 or not any(c is not None for c in cases):
            raise ValueError('均布载荷cases须为U1-U9的1..9项稀疏列表；清零也须显式提供零向量。')
        block, slots = [], []
        for slot in range(9):
            case = cases[slot] if slot < len(cases) else None
            if case is None:
                block += [0.0] * 4
                continue
            if not isinstance(case, dict) or set(case) != {'x', 'y', 'z', 'g_factor'}:
                raise ValueError('每个均布向量须明确给出x/y/z/g_factor四项。')
            if type(case['g_factor']) is not bool:
                raise ValueError('均布向量g_factor须为布尔值；true为G，false为N/m。')
            vector = [_number(case[key], f'U{slot + 1}.{key}') for key in ('x', 'y', 'z')]
            # G是重力倍数，不乘重力加速度，也不作力/长度换算。
            if not case['g_factor']:
                vector = [value / N_PER_M_PER_LBF_PER_IN for value in vector]
            if any(abs(value) > 3.4028234663852886e38 for value in vector):
                raise ValueError('均布载荷超出2019原生单精度范围。')
            block += [*vector, int(case['g_factor'])]
            slots.append(slot + 1)
        changes[index] = {'block': block, 'requested_slots': slots,
                          'source_element_id': int(element_id)}
    groups, active = {}, None
    for index in range(len(model['elements'])):
        if index in changes:
            active = changes[index]
        if active is not None:
            # 不依赖CII零指针的隐式行为；显式零卡同样继承，防止旧荷载复活。
            groups[index] = {'block': active['block'][:],
                             'requested_slots': active['requested_slots'][:],
                             'source_element_id': active['source_element_id'],
                             'inherited': index not in changes}
    return groups


def _components(elements, nodes):
    adjacency = defaultdict(set)
    for e in elements:
        n1, n2 = int(e['n1']), int(e['n2'])
        if n1 == n2 or n1 not in nodes or n2 not in nodes:
            raise ValueError('单元端点未定义或两端相同。')
        adjacency[n1].add(n2)
        adjacency[n2].add(n1)
    seen, starts = set(), []
    for e in elements:
        start = int(e['n1'])
        if start in seen:
            continue
        starts.append(start)
        queue = deque([start])
        seen.add(start)
        while queue:
            for other in adjacency[queue.popleft()]:
                if other not in seen:
                    seen.add(other)
                    queue.append(other)
    return starts


def effective_restraints(restraints):
    """显式双刚度ANC展开为六个独立自由度，源记录及简单ANC均不改写。

    官方1713的RESTRANT每项只有一个刚度槽；不能将Kr静默丢弃，
    也不能把N/mm的平动刚度直接当成转动刚度使用。
    """
    if not isinstance(restraints, list):
        raise ValueError('约束必须为列表。')
    result = []
    stiffness_keys = ('stiffness_native', 'stiffness_n_per_mm', 'stiffness_nm_per_deg', 'stiffness')
    for record in restraints:
        if not isinstance(record, dict):
            raise ValueError('约束记录必须为字段对象。')
        supplied = {key for key in stiffness_keys if record.get(key) is not None}
        label = str(record.get('type', '')).strip().upper()
        dual_anchor = (label in ('ANC', 'ANCHOR')
                       and supplied == {'stiffness_n_per_mm', 'stiffness_nm_per_deg'})
        if len(supplied) > 1 and not dual_anchor:
            raise ValueError('约束刚度单位字段互斥；仅ANC可显式同时提供平动与转动SI刚度。')
        if not dual_anchor:
            result.append(deepcopy(record))
            continue
        translation = _number(record['stiffness_n_per_mm'], 'ANC平动刚度N/mm', 0)
        rotation = _number(record['stiffness_nm_per_deg'], 'ANC转动刚度N·m/deg', 0)
        if translation <= 0 or rotation <= 0:
            raise ValueError('双刚度ANC的平动和转动刚度都必须大于0。')
        if (any(_number(record.get(key, 0), '双刚度ANC的间隙或摩擦') != 0
                for key in ('gap_mm', 'gap_deg', 'friction'))
                or record.get('direction_cosines') is not None):
            raise ValueError('双刚度ANC展开尚不接受间隙、摩擦或自定义方向余弦。')
        for axis in ('X', 'Y', 'Z', 'RX', 'RY', 'RZ'):
            row = deepcopy(record)
            for key in stiffness_keys:
                row.pop(key, None)
            row['type'] = axis
            row['stiffness_nm_per_deg' if axis.startswith('R') else 'stiffness_n_per_mm'] = (
                rotation if axis.startswith('R') else translation)
            result.append(row)
    return result


def _restraint_row(restraint):
    label = str(restraint['type']).strip().upper()
    if label == 'ANCHOR':
        label = 'ANC'
    if label not in RESTRAINT_CODES:
        raise ValueError(f'尚未适配约束类型：{label}。')
    if sum(restraint.get(key) is not None for key in
           ('stiffness_native', 'stiffness_n_per_mm', 'stiffness_nm_per_deg', 'stiffness')) > 1:
        raise ValueError('每个原生约束行只能使用一种刚度单位；双刚度ANC须先展开六个自由度。')
    rotational = label in ('RX', 'RY', 'RZ')
    stiffness = 1e12
    if restraint.get('stiffness_native') is not None:
        stiffness = _number(restraint['stiffness_native'], '原生约束刚度', 0)
    elif restraint.get('stiffness_n_per_mm') is not None or restraint.get('stiffness') is not None:
        if rotational:
            raise ValueError('转动刚度请使用明确的stiffness_nm_per_deg或stiffness_native。')
        stiffness = _number(restraint.get('stiffness_n_per_mm', restraint.get('stiffness')), '约束刚度N/mm', 0) * 5.71014716277
    elif restraint.get('stiffness_nm_per_deg') is not None:
        if not rotational:
            raise ValueError('仅转动约束接受stiffness_nm_per_deg。')
        stiffness = _number(restraint['stiffness_nm_per_deg'], '转动刚度N·m/deg', 0) * 8.85074579133
    if stiffness <= 0:
        raise ValueError('约束刚度必须大于0。')
    gap = _number(restraint.get('gap_deg' if rotational else 'gap_mm', 0), '约束间隙', 0)
    if not rotational:
        gap /= 25.4
    mu = _number(restraint.get('friction', 0), '摩擦系数', 0)
    direction = restraint.get('direction_cosines')
    if direction is None:
        direction = {'X': [1, 0, 0], 'Y': [0, 1, 0], 'Z': [0, 0, 1]}.get(label.lstrip('+-R'), [0, 0, 0])
    if len(direction) != 3:
        raise ValueError('方向余弦必须有三个分量。')
    direction = [_number(v, '方向余弦', -1, 1) for v in direction]
    norm = math.hypot(*direction)
    if norm and abs(norm - 1) > 1e-5:
        raise ValueError('方向余弦须为单位向量。')
    return [int(restraint['node']), RESTRAINT_CODES[label], stiffness, gap, mu,
            int(restraint.get('connecting_node', 0)), *direction]


def _expansion_joint_data(element):
    """有限长度金属膨胀节的五值EXPJT卡；不把未给的源字段冒充源值。"""
    properties = element.get('expansion_joint')
    fields = {'axial_stiffness_n_per_mm', 'transverse_stiffness_n_per_mm',
              'bending_stiffness_nm_per_deg', 'torsional_stiffness_nm_per_deg', 'effective_diameter_mm'}
    metadata = {'source', 'provenance', 'explicit_fields', 'inherited_fields'}
    if (not isinstance(properties, dict) or set(properties) - (fields | metadata)
            or not {'axial_stiffness_n_per_mm', 'effective_diameter_mm'} <= set(properties)):
        raise ValueError('膨胀节须给出expansion_joint的轴向刚度和有效内径，且不含未适配字段。')
    length = math.hypot(*[_number(element[key], '膨胀节长度分量') for key in ('dx', 'dy', 'dz')])
    if length <= 0:
        raise ValueError('当前仅适配有限长度膨胀节；零长度膨胀节的方向与全部刚度须另行适配。')
    axial = _number(properties['axial_stiffness_n_per_mm'], '膨胀节轴向刚度N/mm', 0)
    transverse = (_number(properties['transverse_stiffness_n_per_mm'], '膨胀节横向刚度N/mm', 0)
                  if properties.get('transverse_stiffness_n_per_mm') is not None else 0)
    bending = (_number(properties['bending_stiffness_nm_per_deg'], '膨胀节弯曲刚度N·m/deg', 0)
               if properties.get('bending_stiffness_nm_per_deg') is not None else 0)
    if axial <= 0 or (transverse > 0) == (bending > 0):
        raise ValueError('有限长度膨胀节须有正轴向刚度，横向和弯曲刚度只能给出一项正值，另一项留空或0由原生计算。')
    diameter = _number(properties['effective_diameter_mm'], '膨胀节有效内径mm', 0)
    torsion_default = properties.get('torsional_stiffness_nm_per_deg') is None
    torsion = EXPJT_DEFAULT_TORSION_INLB_PER_DEG
    if not torsion_default:
        torsion_si = _number(properties['torsional_stiffness_nm_per_deg'], '膨胀节扭转刚度N·m/deg', 0)
        if torsion_si <= 0:
            raise ValueError('显式膨胀节扭转刚度须为正；采用目标软件默认时应省略该字段。')
        torsion = torsion_si * IN_LBF_PER_NM
    block = [axial * 5.71014716277, transverse * 5.71014716277,
             bending * IN_LBF_PER_NM, torsion, diameter / 25.4]
    if any(not math.isfinite(value) or abs(value) > 3.4028234663852886e38 for value in block):
        raise ValueError('膨胀节卡片数值超出2019原生单精度范围。')
    calculated = 'bending_stiffness_nm_per_deg' if transverse > 0 else 'transverse_stiffness_n_per_mm'
    mapping = {'element_id': element['id'], 'length_mm': length,
               'source_properties': deepcopy(properties), 'native_values': block[:],
               'calculated_by_native': [calculated],
               'target_defaults': ({'torsional_stiffness': {'value': torsion, 'unit': 'in.lb./deg',
                                    'source': 'target_2019_default', 'basis': '2019官方帮助2972.html'}}
                                   if torsion_default else {}),
               'native_readback_verified': False}
    return block, mapping


def describe_mapping(model, conditions_by_pipe, restraints):
    """为报告提供实际卡片语义，特别说明真实温度与原生材料库膨胀。"""
    thermal = {}
    for e in model['elements']:
        pipe, branch = e['pipe'], e.get('branch')
        key = _condition_key(conditions_by_pipe, pipe, branch)
        if key in thermal:
            continue
        c = _cards(conditions_by_pipe, pipe, branch)
        optional = _optional_cards(c)
        cases = _case_values(c, optional)
        thermal[key] = {
            'pipe': pipe, 'branch': branch,
            'temperature_mode': 'native_library_temperature',
            'temperature_c': cases['temperature_cases_c'][0],
            'native_temperature_f': cases['temperature_cases_c'][0] * 1.8 + 32,
            **cases,
            'requested_temperature_slots': [i + 1 for i, v in enumerate(cases['temperature_cases_c']) if v is not None],
            'requested_pressure_slots': [i + 1 for i, v in enumerate(cases['pressure_cases_mpa']) if v is not None],
            'optional_fields_requested': list(optional),
            'ambient_c': c['ambient_c'], 'material_id': c.get('material_id', 1),
            'supplied_thermal_expansion_per_c': c.get('thermal_expansion_per_c'),
            'supplied_thermal_expansion_used': False,
            'note': '温度写入真实°F，膨胀量由原生材料库求取；独立alpha参数未覆盖材料库曲线，须人工确认。',
        }
    bend_layout = _bend_layout(model, _node_map(model))
    force_groups = _force_groups(model, _incident_elements(model, bend_layout))
    uniform_groups = _uniform_groups(model)
    native_restraints = effective_restraints(restraints)
    bend_nodes = []
    rigid_mapping = []
    expansion_mapping = []
    for i, e in enumerate(model['elements']):
        if e['kind'] == 'bend':
            positions = bend_layout[i]
            total = (_number(e['bend_angle_deg'], '弯头总角度', 0.000001, 180)
                     if e.get('bend_angle_deg') is not None else None)
            midpoint = next((p['node'] for p in positions if p['angle_deg'] == -2.02020
                             or (total is not None and abs(p['angle_deg'] - total / 2) < 1e-6)), None)
            near = next((p['node'] for p in positions if p['angle_deg'] == 0), None)
            bend_nodes.append({'source': e.get('source'), 'element_id': e['id'],
                               'intersection_node': e['n2'], 'midpoint_node': midpoint,
                               'near_node': near, 'positions': positions,
                               'explicit_positions': 'bend_intermediate_nodes' in e})
        elif e['kind'] == 'rigid':
            rigid_type, type_source = _rigid_type(e)
            rigid_mapping.append({'element_id': e['id'], 'source': e.get('source'),
                                  'source_type': str(e.get('source_type') or 'UNKNOWN').strip().upper(),
                                  'n1': e['n1'], 'n2': e['n2'], 'rigid_type': rigid_type,
                                  'rigid_type_name': RIGID_TYPE_NAMES[rigid_type],
                                  'type_source': type_source, 'weight_kg': e.get('weight_kg', 0),
                                  'weight_source': e.get('weight_source'), 'weight_state': e.get('weight_state'),
                                  'weight_assumed': e.get('weight_assumed'),
                                  'construction_element': e.get('weight_kg',0)==0,
                                  'native_element_name': element_name(e),
                                  'native_identity': e.get('native_identity')})
        elif e['kind'] == 'expansion_joint':
            expansion_mapping.append(_expansion_joint_data(e)[1])
    return {'writer_version': 'CII5.0/CAESAR11', 'thermal_by_scope': thermal,
            'native_coordinate_units': {'element_deltas': 'in', 'global_origins': 'ft', 'source_geometry': 'mm'},
            'bend_additional_nodes': bend_nodes,
            'force_mapping': {
                'auxiliary_group_count': len(force_groups),
                'source_units': {'force': 'N', 'moment': 'N.m'},
                'native_units': {'force': 'lb.', 'moment': 'in.lb.'},
                'nodes': [{'element_id': model['elements'][i]['id'], **record}
                          for i in sorted(force_groups) for record in force_groups[i]],
                'native_readback_verified': False,
            },
            'uniform_load_mapping': {
                'source_change_count': len(model.get('uniform_loads', [])),
                'auxiliary_group_count': len(uniform_groups),
                'source_units': {'g_factor_true': 'g', 'g_factor_false': 'N/m'},
                'native_units': {'g_factor_true': 'g', 'g_factor_false': 'lb./in.'},
                'elements': [{'element_id': model['elements'][i]['id'], **record}
                             for i, record in uniform_groups.items()],
                'native_readback_verified': False,
                'note': '每张均布变化卡替换全部九槽；沿输入单元顺序继承并逐单元物化，不将未打印新卡当作荷载消失。',
            },
            'restraint_mapping': {
                'source_record_count': len(restraints),
                'native_record_count': len(native_restraints),
                'max_records_per_auxiliary_group': 6,
                'expanded_anchors': [
                    {'source_index': index + 1, 'source_record': deepcopy(record),
                     'native_types': ['X', 'Y', 'Z', 'RX', 'RY', 'RZ'],
                     'translation_stiffness_n_per_mm': record['stiffness_n_per_mm'],
                     'rotation_stiffness_nm_per_deg': record['stiffness_nm_per_deg']}
                    for index, record in enumerate(restraints)
                    if str(record.get('type', '')).upper().strip() in ('ANC', 'ANCHOR')
                    and record.get('stiffness_n_per_mm') is not None
                    and record.get('stiffness_nm_per_deg') is not None],
                'native_readback_verified': False,
                'note': '仅显式双刚度ANC展开六个自由度；每单元最多六项，无可用关联单元则拒绝，不省略约束。',
            },
            'expansion_joint_mapping': {
                'count': len(expansion_mapping), 'elements': expansion_mapping,
                'native_readback_verified': False,
                'note': '仅有限长度金属膨胀节；未给的横向/弯曲项由原生计算，目标默认扭转刚度单列，不视为源厂家数据。',
            },
            'load_case_mapping': {
                'requested': model.get('load_cases', model.get('load_cases_to_run', [])),
                'written_to_cii': False, 'native_configuration_verified': False,
                'note': 'FORCMNT及UNIFORM只写节点向量与均布输入；CII未写入Load Case Editor荷载组合，必须单独配置及回显核对。',
            },
            'code_edition_mapping': {
                'requested': model.get('requested_code_edition', model.get('code_edition')),
                'edition_selected_by_writer': False, 'cross_version_compatibility_verified': False,
                'note': '规范编号3仅指B31.3系列，不选择规范年份；源年份须由目标安装版本支持并经原生回显核验。',
            },
            'rigid_mapping': {
                'type_names': RIGID_TYPE_NAMES,
                'counts_by_type': {str(k): sum(r['rigid_type'] == k for r in rigid_mapping) for k in RIGID_TYPE_NAMES},
                'counts_by_source_type': dict(Counter(r['source_type'] for r in rigid_mapping)),
                'unspecified_type_count': sum(r['rigid_type'] == 0 for r in rigid_mapping),
                'unknown_source_default_count': sum(r['type_source'] == 'unspecified_default' for r in rigid_mapping),
                'elements': rigid_mapping,
                'note': 'VALV映射为阀门1，FLAN为单片法兰2；GASK/INST/PCOM及未知图形用未指定0。显式rigid_type优先。图形分类不补重量，也不改变长度、坐标和连通性。',
            },
            'element_counts': {kind: sum(e['kind'] == kind for e in model['elements']) for kind in ('pipe', 'bend', 'rigid', 'reducer', 'expansion_joint')},
            'intersection_count': len(model.get('tees', [])), 'restraint_count': len(restraints),
            'native_defaults_requiring_review': ['原生负壁厚公差和零值的继承语义', '弯头与交点SIF及柔性',
                                                '零重量刚性段不计其介质和保温重量', '原生材料库膨胀曲线与工况组合']}


def write_cii(model, conditions_by_pipe, restraints):
    """复杂管系→CII。输入mm/MPa/℃/kg，输出in/psi/℉/lbm；不调用原生程序。"""
    if model.get('units') != 'mm' or not model.get('elements'):
        raise ValueError('模型必须为毫米制且包含单元。')
    elements = model['elements']
    nodes = _node_map(model)
    component_starts = _components(elements, nodes)
    bend_layout = _bend_layout(model, nodes)
    ids = [int(e['id']) for e in elements]
    if len(ids) != len(set(ids)):
        raise ValueError('单元编号重复。')
    incident = _incident_elements(model, bend_layout)
    force_groups = _force_groups(model, incident)
    force_indices = {i: j + 1 for j, i in enumerate(sorted(force_groups))}
    uniform_groups = _uniform_groups(model)
    uniform_indices = {i: j + 1 for j, i in enumerate(uniform_groups)}
    # 每组最多六项约束，每个单元只能指向一个约束组。
    rest_groups = defaultdict(list)
    for r in effective_restraints(restraints):
        node = int(r['node'])
        if node not in incident:
            raise ValueError(f'约束节点{node}没有连接单元。')
        cn = int(r.get('connecting_node', 0))
        if cn and cn not in nodes and cn not in incident:
            raise ValueError('约束连接节点不存在。')
        candidates = incident[node]
        if r.get('element_id') is not None:
            candidates = [i for i in candidates if int(elements[i]['id']) == int(r['element_id'])]
        index = next((i for i in candidates if len(rest_groups[i]) < 6), None)
        if index is None:
            raise ValueError('约束组超过六项或关联单元不含约束节点。')
        rest_groups[index].append(r)
    rest_indices = {i: j + 1 for j, i in enumerate(sorted(rest_groups))}
    tee_groups = defaultdict(list)
    for tee in model.get('tees', []):
        node = int(tee['node'])
        if node not in incident:
            raise ValueError('交点节点没有连接单元。')
        index = next((i for i in incident[node] if len(tee_groups[i]) < 2), None)
        if index is None:
            raise ValueError('每单元最多两组交点定义。')
        tee_groups[index].append(tee)
    tee_indices = {i: j + 1 for j, i in enumerate(sorted(tee_groups))}
    cards_for_elements = [_cards(conditions_by_pipe, e['pipe'], e.get('branch')) for e in elements]
    ambient = {_parse(c['ambient_c'], 'ambient_c', 'ambient_c') for c in cards_for_elements}
    if len(ambient) != 1:
        raise ValueError('同一原生模型只能使用一个安装温度；请按安装温度拆分任务。')
    ambient_c = ambient.pop()
    if abs(ambient_c * 1.8 + 32) < 0.05:
        raise ValueError('安装温度接近0°F，其原生空值语义尚未适配。')
    allowables, allowable_indices, material_ids = [], [], []
    bend_blocks, rigid_blocks, expansion_blocks, reducer_blocks, data_lines = [], [], [], [], []
    for i, (e, c) in enumerate(zip(elements, cards_for_elements)):
        optional = _optional_cards(c)
        cases = _case_values(c, optional)
        kind = e['kind']
        if kind not in ('pipe', 'bend', 'rigid', 'reducer', 'expansion_joint'):
            raise ValueError(f'尚未适配单元类型{kind}。')
        values = [0.0] * 53
        n1, n2 = int(e['n1']), int(e['n2'])
        delta = [_number(e[k], f'单元{e["id"]}增量') for k in ('dx', 'dy', 'dz')]
        if math.hypot(*delta) <= 0 or math.dist([nodes[n2][j] - nodes[n1][j] for j in range(3)], delta) > 0.1:
            raise ValueError('单元增量与节点坐标不符，或单元为零长度。')
        diameter = _number(e['diameter_mm'], '外径', 0)
        wall = _number(e['thickness_mm'], '壁厚', 0)
        if not 0 < wall < diameter / 2:
            raise ValueError('外径或壁厚无效。')
        mill = _number(c['mill_tolerance_percent'], '负壁厚公差', 0, 99.999)
        corrosion = _number(c['corrosion_mm'], '腐蚀裕量', 0)
        if wall * (1 - mill / 100) <= corrosion:
            raise ValueError('扣除腐蚀及公差后有效壁厚非正。')
        material_id = int(c.get('material_id', 1))
        if not 1 <= material_id <= 699 or material_id == 21:
            raise ValueError('此入口使用原生温度+材料库曲线，材料ID需在1..699且不能为自定义21。')
        if c.get('temperature_mode', 'library') not in ('library', 'native_library_temperature'):
            raise ValueError('当前复杂入口只接受真实温度+原生材料库曲线。')
        material_ids.append(material_id)
        values[:7] = [n1, n2, *(v / 25.4 for v in delta), diameter / 25.4, wall / 25.4]
        values[7:9] = [_number(c['insulation_mm'], '保温厚度', 0) / 25.4, corrosion / 25.4]
        values[9:18] = [v * 1.8 + 32 if v is not None else 0.0 for v in cases['temperature_cases_c']]
        values[18:27] = [v * PSI_PER_MPA if v is not None else 0.0 for v in cases['pressure_cases_mpa']]
        values[27:33] = [_number(c['elastic_modulus_mpa'], '弹性模量', 0.000001) * PSI_PER_MPA,
                         _number(c['poisson_ratio'], '泊松比', 0.000001, 0.499999),
                         _number(c['pipe_density_kg_m3'], '管材密度', 0.000001) * DENSITY_FACTOR,
                         _number(c['insulation_density_kg_m3'], '保温密度', 0) * DENSITY_FACTOR,
                         _number(c['fluid_density_kg_m3'], '介质密度', 0) * DENSITY_FACTOR, mill]
        values[33] = optional.get('positive_mill_tolerance_percent', 0.0)
        values[34] = int(optional.get('seam_welded', False))
        values[35] = optional.get('hydrotest_pressure_mpa', 0.0) * PSI_PER_MPA
        values[36:45] = [v * PSI_PER_MPA for v in cases['hot_elastic_modulus_mpa']]
        values[45:48] = [optional.get('weld_strength_reduction_factor', 1.0), 9999.99, 9999.99]
        values[48:53] = [optional.get('cladding_thickness_mm', 0.0) / 25.4,
                         optional.get('cladding_density_kg_m3', 0.0) * DENSITY_FACTOR,
                         optional.get('insulation_cladding_weight_n_per_m', 0.0) / 175.126835246476,
                         optional.get('refractory_thickness_mm', 0.0) / 25.4,
                         optional.get('refractory_density_kg_m3', 0.0) * DENSITY_FACTOR]
        refractory = optional.get('refractory_thickness_mm', 0.0)
        if refractory * 2 >= diameter - 2 * wall:
            raise ValueError('内耐火层厚度已封闭管内流通截面。')
        pointers = [0] * 15
        if kind == 'bend':
            radius = _number(e['bend_radius_mm'], '弯头半径', 0.000001)
            flange_count = _number(e.get('bend_flange_count', 0), '弯头法兰数量', 0, 2)
            if flange_count != int(flange_count):
                raise ValueError('弯头法兰数量必须为0..2的整数。')
            block = [radius / 25.4, int(flange_count)] + [0.0] * 12
            for j, position in enumerate(bend_layout[i]):
                slot = position.get('slot', j + 1) - 1
                block[2 + slot * 2:4 + slot * 2] = [position['angle_deg'], position['node']]
            block[9], block[12] = wall / 25.4, 1
            bend_blocks.append(block)
            pointers[0] = len(bend_blocks)
        elif kind == 'rigid':
            rigid_type, _ = _rigid_type(e)
            rigid_blocks.append([_number(e.get('weight_kg', 0), '刚性件重量kg', 0) * LBM_PER_KG, rigid_type])
            pointers[1] = len(rigid_blocks)
        elif kind == 'expansion_joint':
            expansion_blocks.append(_expansion_joint_data(e)[0])
            pointers[2] = len(expansion_blocks)
        elif kind == 'reducer':
            second_d = _number(e['second_diameter_mm'], '异径第二外径', 0)
            second_t = _number(e['second_thickness_mm'], '异径第二壁厚', 0)
            if not 0 < second_t < second_d / 2 or second_t * (1 - mill / 100) <= corrosion:
                raise ValueError('异径管第二截面无效。')
            if refractory * 2 >= second_d - 2 * second_t:
                raise ValueError('内耐火层厚度已封闭异径管第二截面。')
            reducer_blocks.append([second_d / 25.4, second_t / 25.4,
                                   _number(e.get('reducer_alpha_deg', 0), '异径锥角', 0, 90), 0, 0])
            pointers[12] = len(reducer_blocks)
        allowable = [0.0] * 153
        allowable[:4] = [_number(c['allowable_mpa'], '许用应力MPa', 0.000001) * PSI_PER_MPA] * 4
        allowable[4:8] = [1.0] * 4
        allowable[7] = optional.get('weld_joint_efficiency', 1.0)
        allowable[8] = _number(c['yield_mpa'], '屈服强度MPa', 0.000001) * PSI_PER_MPA
        allowable[11] = int(c.get('code_id', 3))
        if allowable[11] != 3:
            raise ValueError('复杂入口当前只验证B31.3规范编号3。')
        allowable[12:18] = [allowable[0]] * 6
        allowable[18:24] = [1.0] * 6
        for j, value in enumerate(cases['hot_allowable_mpa']):
            allowable[j + 1 if j < 3 else j + 9] = value * PSI_PER_MPA
        for j, value in enumerate(cases['stress_range_reduction_factors']):
            allowable[j + 4 if j < 3 else j + 15] = value
        if allowable not in allowables:
            allowables.append(allowable)
        allowable_indices.append(allowables.index(allowable) + 1)
        pointers[3], pointers[9], pointers[10] = rest_indices.get(i, 0), allowable_indices[-1], tee_indices.get(i, 0)
        pointers[5] = force_indices.get(i, 0)
        pointers[6] = uniform_indices.get(i, 0)
        data_lines += numeric_lines(values)
        data_lines += [_text(element_name(e)), _text(e['pipe'])]
        # 2019原生导出及已成功导入的模型均将颜色/可见性写为两个整数。
        # 这里不能把-1写成科学计数法，否则旧读取器的整数元数据路径可能拒绝。
        data_lines += numeric_lines([-1, -1], integer=True)
        data_lines += numeric_lines(pointers, integer=True)
    lines = ['#$ VERSION', '  ' + f'{5.0:13.6E}{11.0:13.6E}{1252:8d}']
    titles = ['CAESAR MCP connected piping transfer', 'Source SHA256 ' + str(model.get('sha256', ''))[:48],
              'Conditions and missing/default values: cards.json; TRIAL MODEL']
    lines += ['  ' + (titles[i] if i < len(titles) else '').ljust(75) for i in range(60)]
    lines += ['#$ CONTROL'] + numeric_lines([len(elements), 0, 0, 0, len(reducer_blocks), 0], True)
    lines += numeric_lines([len(bend_blocks), len(rigid_blocks), len(expansion_blocks), len(rest_groups), 0, len(force_groups), len(uniform_groups), 0, 0,
                            len(allowables), len(tee_groups), 0, 0], True)
    lines += ['#$ ELEMENTS'] + data_lines + ['#$ AUX_DATA', '#$ BEND']
    for block in bend_blocks:
        lines += numeric_lines(block)
    lines += ['#$ RIGID']
    for block in rigid_blocks:
        lines += numeric_lines(block)
    lines += ['#$ EXPJT']
    for block in expansion_blocks:
        lines += numeric_lines(block)
    lines += ['#$ RESTRANT']
    for index in sorted(rest_groups):
        group = rest_groups[index]
        for j in range(6):
            row = _restraint_row(group[j]) if j < len(group) else [0] * 9
            lines += numeric_lines(row)
            lines += [_text(group[j].get('tag', ''), 100) if j < len(group) else _text(''), _text('')]
    lines += ['#$ DISPLMNT', '#$ FORCMNT']
    for index in sorted(force_groups):
        group = force_groups[index]
        for j in range(2):
            block = group[j]['block'] if j < len(group) else [0.0] * 55
            # 2019 Iecho逐行读取：node独占一行，随后九行各一组六分量。
            # 不能把55值整体按每行6项打包；否则首行的F1前五分量被丢弃，
            # 后续向量串位。本机r0004的NTXT已实证此错误，空节点块也同样分行。
            lines += numeric_lines(block[:1])
            lines += numeric_lines(block[1:])
    lines += ['#$ UNIFORM']
    for group in uniform_groups.values():
        lines += numeric_lines(group['block'])
    lines += ['#$ WIND', '#$ OFFSETS', '#$ ALLOWBLS']
    for block in allowables:
        lines += numeric_lines(block)
    lines += ['#$ SIF&TEES']
    for index in sorted(tee_groups):
        tees = tee_groups[index]
        for j in range(2):
            block = [0.0] * 30
            block[22:24] = [9999.99] * 2
            if j < len(tees):
                tee = tees[j]
                block[:2] = [int(tee['node']), int(tee.get('type', 3))]
                if int(block[1]) not in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17):
                    raise ValueError('未知交点/焊缝类型。')
                for key, position in (('sif_in_plane', 2), ('sif_out_plane', 3)):
                    if tee.get(key) is not None:
                        block[position] = _number(tee[key], 'SIF', 1)
                for key, position in (('pad_thickness_mm', 6), ('fitting_outer_radius_mm', 7), ('crotch_radius_mm', 8)):
                    block[position] = _number(tee.get(key, 0), '交点尺寸', 0) / 25.4
            lines += numeric_lines(block)
    lines += ['#$ REDUCERS']
    for block in reducer_blocks:
        lines += numeric_lines(block)
    lines += ['#$ FLANGES', '#$ EQUIPMNT', '#$ MISCEL_1']
    lines += numeric_lines(material_ids)
    # 无弹簧架/柔性管嘴。第一执行参数打开刚性件内力输出，其余显式为0。
    # 混合整数/实数执行选项采用2019原生导出的十进制样式，避免旧版整数解析歧义。
    from execution_options import lines as execution_lines
    lines += execution_lines(model.get('execution_options'), ambient_c) + ['#$ UNITS']
    lines += numeric_lines([1, 1, 1, 1, 1 / 12, 1, 1, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 144, 1 / 12, 1 / 12, 1, 1])
    labels = ['ENGLISH        ', 'OFF', 'in.', 'lb.', 'lbm', 'in.lb.', 'ft.lb.', 'lb./sq.in.', 'F', ' ',
              'lb./sq.in.', 'lb./sq.in.', 'lb./cu.in.', 'lb./cu.in.', 'lb./cu.in.', 'lb./in.',
              'in.lb./deg', 'lb./in.', "g's", 'lb./sq.ft.', 'ft.', 'ft.', 'in.', 'in.']
    lines += ['  ' + label for label in labels]
    lines += ['#$ COORDS'] + numeric_lines([len(component_starts)], True)
    for start in component_starts:
        # 不能沿用单元增量的25.4换算；否则Iecho会把全局位置再放大12倍。
        lines += ['  ' + f'{start:13d}' + ''.join(f'{v / GLOBAL_COORDINATE_MM_PER_UNIT:13.4f}' for v in nodes[start])]
    return '\r\n'.join(lines) + '\r\n'
