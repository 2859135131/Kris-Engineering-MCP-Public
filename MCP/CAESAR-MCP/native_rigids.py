"""只读核验2019原生刚性辅助卡片及其元素指针；不核验整套输入或应力。"""

import hashlib
import json
import math
import struct
import zipfile

from cii_v2 import LBM_PER_KG, _rigid_type
import native_geometry as ng


# 2019本机样本：完整元素记录是18个IEL整数+98个REL浮点数。
# read_geometry的180是首个REL地址；对应完整记录从108开始。
ELEMENT_RECORD_OFFSET = 108
POINTER_BYTES = 72
BEND_BYTES = 60
RIGID_BYTES = 20
FORMAT = 'CAESAR II 2019 / 11.00 guarded rigid auxiliary subset'


def read_rigids(path):
    """复用几何读取器的完整签名/单位守卫，再按明确指针读取刚性卡片。"""
    data, evidence = ng._native_data(path)
    geometry = ng.read_geometry(path)
    digest = hashlib.sha256(data).hexdigest()
    if digest != geometry['evidence']['native_sha256']:
        raise ValueError('核验期间原生文件发生变化，不能组合两次读取的数据。')
    count, bends, rigids = struct.unpack_from('<3i', data, 32)
    if (count != len(geometry['elements']) or not 0 <= bends <= count
            or not 0 <= rigids <= count):
        raise ValueError('2019原生弯头/刚性辅助计数超出元素范围。')
    offset = ELEMENT_RECORD_OFFSET + count * ng.ELEMENT_BYTES + bends * BEND_BYTES
    end = offset + rigids * RIGID_BYTES
    if (end > len(data) or end > geometry['evidence']['native_unit_record_offset']
            or ELEMENT_RECORD_OFFSET + POINTER_BYTES != ng.HEADER_BYTES):
        raise ValueError('原生刚性辅助块越界、与单位记录重叠或布局不受支持。')
    blocks = []
    for index in range(rigids):
        row = struct.unpack_from('<5f', data, offset + index * RIGID_BYTES)
        if not all(math.isfinite(v) for v in row):
            raise ValueError(f'原生刚性辅助块{index + 1}包含非有限值。')
        weight, raw_type = row[0], row[2]
        weight_blank, type_blank = ng._blank(weight), ng._blank(raw_type)
        if weight < 0 and not weight_blank:
            raise ValueError(f'原生刚性辅助块{index + 1}重量为非法负值。')
        if not type_blank and (raw_type != int(raw_type) or not 0 <= raw_type <= 4):
            raise ValueError(f'原生刚性辅助块{index + 1}图形类型不是0..4整数或已知空值。')
        blocks.append({'auxiliary_index': index + 1, 'raw_values': list(row),
                       'weight_native_lb': weight, 'weight_kg': 0.0 if weight_blank else weight / LBM_PER_KG,
                       'weight_was_blank': weight_blank,
                       'weight_was_explicit_zero': not weight_blank and weight == 0,
                       'construction_element': weight_blank or weight == 0,
                       'automatic_fluid_and_insulation_weight_enabled': not weight_blank and weight > 0,
                       'weight_native_semantics': ('blank_zero_weight_construction_element' if weight_blank else
                                                   'explicit_zero_weight_construction_element' if weight == 0 else 'explicit_weight'),
                       'raw_type': raw_type, 'rigid_type': 0 if type_blank else int(raw_type),
                       'type_was_blank': type_blank,
                       'native_semantics': 'unspecified_not_explicit_zero' if type_blank else 'explicit_graphic_type'})
    elements, associations = [], []
    for index, element in enumerate(geometry['elements']):
        record = ELEMENT_RECORD_OFFSET + index * ng.ELEMENT_BYTES
        bend_pointer, pointer = struct.unpack_from('<2i', data, record)
        if not 0 <= bend_pointer <= bends or not 0 <= pointer <= rigids:
            raise ValueError(f'原生第{index + 1}元素的弯头/刚性辅助指针越界。')
        item = {'native_element_index': index + 1, 'n1': element['n1'], 'n2': element['n2'],
                'rigid_pointer': pointer}
        elements.append(item)
        if pointer:
            associations.append({**item, **blocks[pointer - 1]})
    referenced = {a['auxiliary_index'] for a in associations}
    if referenced != set(range(1, rigids + 1)):
        raise ValueError('存在没有元素指针引用的刚性辅助块，无法确认当前布局。')
    return {'format': FORMAT, 'units': 'kg', 'elements': elements, 'rigids': associations,
            'auxiliary_blocks': blocks,
            'counts': {'elements': count, 'bends': bends, 'rigid_auxiliary_blocks': rigids,
                       'rigid_elements': len(associations)},
            'evidence': {**evidence, 'native_sha256': digest, 'native_bytes': len(data),
                         'unit_guard': geometry['evidence']['version_guard'] + '及唯一ENGLISH单位记录/换算系数',
                         'element_record_offset': ELEMENT_RECORD_OFFSET, 'element_record_stride': ng.ELEMENT_BYTES,
                         'rigid_pointer_index_1based': 2, 'rigid_auxiliary_offset': offset,
                         'rigid_auxiliary_stride': RIGID_BYTES,
                         'rigid_weight_index_1based': 1, 'rigid_type_index_1based': 3,
                         'association_mode': 'IEL_rigid_pointer_and_original_element_nodes',
                         'native_layout_evidence': '本机2019模板与练习8已确认108+NUMELT*464+NBEND*60及5float32刚性块；未知版本/单位拒绝读取'}}


def verify_native_rigids(path, model):
    """比较源rigid元素的指针关联、起终节点、重量和图形类型；保留厂商空值归一证据。"""
    result = {'verified': False, 'checks': [], 'failures': [], 'counts': {}, 'evidence': {},
              'source_sha256': None, 'native_sha256': None, 'native_rigids': [],
              'engineering_ready': False, 'native_solver_verified': False, 'all_input_conditions_verified': False,
              'verification_scope': ['rigid元素的IEL指针归属及原始起终节点', '刚性辅助重量及0重量空值归一',
                                     '刚性图形类型及未指定0的原生空值归一'],
              'unverified_fields': ['刚性件真实厂家重量与柔性', '零重量段介质/保温重量及物理适用性',
                                    '弯头、异径、交点/SIF及其他辅助卡片', '全部材料/温压/支吊架/荷载组合', '原生错误检查及应力结果'],
              'note': '本核验只证明请求的刚性辅助卡片与原生存储一致。2019可把请求type0存成空值，表示未指定，不能称其保存了显式0；请求weight0也可归一为空值，须人工确认构造刚性件及介质/保温重量省略的物理含义。'}

    def checked(scope, field, requested, actual, tolerance=0, **details):
        matches = (requested == actual) if not tolerance else (
            actual is not None and math.isfinite(actual) and abs(requested - actual) <= tolerance)
        item = {'scope': scope, 'field': field, 'requested': requested, 'actual': actual,
                'tolerance': tolerance, 'matches': matches, **details}
        result['checks'].append(item)
        if not matches:
            result['failures'].append(item)

    try:
        if not isinstance(model, dict) or model.get('units') != 'mm':
            raise ValueError('源模型必须为毫米制对象。')
        elements = model['elements']
        if not isinstance(elements, list) or not elements:
            raise ValueError('源模型必须包含非空元素列表。')
        result['source_sha256'] = model.get('sha256') or hashlib.sha256(
            json.dumps(model, sort_keys=True, ensure_ascii=False, allow_nan=False).encode('utf-8')).hexdigest()
        expected_rigids = [e for e in elements if e['kind'] == 'rigid']
        native = read_rigids(path)
        result['evidence'] = native['evidence']
        result['native_sha256'] = native['evidence']['native_sha256']
        result['native_rigids'] = native['rigids']
        checked('count', 'elements', len(elements), len(native['elements']))
        checked('count', 'rigid_elements', len(expected_rigids), len(native['rigids']))
        by_element = {r['native_element_index']: r for r in native['rigids']}
        for index, (expected, actual) in enumerate(zip(elements, native['elements']), 1):
            identity = {'element_index': index, 'element_id': expected.get('id'),
                        'source': expected.get('source'), 'source_type': expected.get('source_type')}
            is_rigid = expected['kind'] == 'rigid'
            checked('pointer', 'is_rigid_element', is_rigid, bool(actual['rigid_pointer']), **identity)
            if not is_rigid:
                continue
            for field in ('n1', 'n2'):
                value = expected[field]
                if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value) or not 1 <= value <= 32000:
                    raise ValueError('源rigid起终节点编号无效。')
                checked('rigid_element', field, int(value), actual[field], **identity)
            rigid = by_element.get(index)
            expected_type, type_source = _rigid_type(expected)
            weight = expected.get('weight_kg', 0.0)
            if isinstance(weight, bool):
                raise ValueError('源刚性件重量不能使用布尔值。')
            weight = float(weight)
            if not math.isfinite(weight) or weight < 0:
                raise ValueError('源刚性件重量必须为非负有限值。')
            # 0会改变构造刚性段的物理语义，不能靠数值容差把微小正重量判成0。
            tolerance = (0 if weight == 0 or (rigid and rigid['weight_kg'] == 0)
                         else max(1e-5, weight * 1e-6))
            checked('rigid_auxiliary', 'weight_kg', weight, rigid['weight_kg'] if rigid else None,
                    tolerance, **identity,
                    raw_actual=rigid['weight_native_lb'] if rigid else None,
                    native_blank=rigid['weight_was_blank'] if rigid else None,
                    native_semantics=rigid['weight_native_semantics'] if rigid else None)
            checked('rigid_auxiliary', 'rigid_type', expected_type, rigid['rigid_type'] if rigid else None,
                    **identity, requested_type_source=type_source,
                    raw_actual=rigid['raw_type'] if rigid else None,
                    native_blank=rigid['type_was_blank'] if rigid else None,
                    native_semantics=rigid['native_semantics'] if rigid else None)
        result['counts'] = {'rigid_elements_expected': len(expected_rigids),
                            'rigid_elements_actual': len(native['rigids']),
                            'rigid_auxiliary_blocks_actual': len(native['auxiliary_blocks']),
                            'native_types': {str(i): sum(r['rigid_type'] == i for r in native['rigids']) for i in range(5)},
                            'types_stored_blank': sum(r['type_was_blank'] for r in native['rigids']),
                            'weights_stored_blank': sum(r['weight_was_blank'] for r in native['rigids']),
                            'weights_stored_explicit_zero': sum(r['weight_was_explicit_zero'] for r in native['rigids']),
                            'construction_elements': sum(r['construction_element'] for r in native['rigids']),
                            'pointer_and_node_associations_checked': sum(r['field'] == 'n1' for r in result['checks'])}
        result['verified'] = bool(result['checks']) and not result['failures']
    except (ValueError, KeyError, TypeError, IndexError, OverflowError, OSError, struct.error, zipfile.BadZipFile) as exc:
        result['failures'].append({'scope': 'format', 'field': 'native_rigid_read',
                                   'requested': '受支持且完整的2019原生刚性辅助卡片', 'actual': str(exc), 'matches': False})
    result['counts'].update({'checks': len(result['checks']), 'matched': sum(c['matches'] for c in result['checks']),
                             'failures': len(result['failures'])})
    return result
