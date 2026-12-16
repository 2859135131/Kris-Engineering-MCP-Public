"""TXT/PDF 输入回显直接建卡、建模和出具报告；保留文档与实际求解的区别。"""

from collections import Counter, defaultdict, deque
from copy import deepcopy
from datetime import datetime
import hashlib
from html import escape
import json
import math
from pathlib import Path
import re

import adapter
import cii_v2
import conditions
import job_store
from network_checks import check_model


def _dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def inspect_document(path, page_range=None):
    """只读解析，返回可建模性、实际字段、缺项和证据，不执行文档内容。"""
    from document_input import parse_document
    return parse_document(path) if page_range is None else parse_document(path, page_range=page_range)


def _coordinates(elements, supplied):
    if supplied:
        nodes = {int(n['id']): list(n['xyz_mm']) for n in supplied}
        required = {int(e[k]) for e in elements for k in ('n1', 'n2')}
        if not required.issubset(nodes):
            raise ValueError('文档坐标表缺少核心单元端点，不能猜补。')
        return [{'id': n, 'xyz_mm': nodes[n]} for n in sorted(required)]
    positions = {}
    pending = list(elements)
    while pending:
        if not positions or not any(e['n1'] in positions or e['n2'] in positions for e in pending):
            positions[pending[0]['n1']] = [0.0, 0.0, 0.0]
        changed = False
        for e in list(pending):
            delta = [e[k] for k in ('dx', 'dy', 'dz')]
            if e['n1'] in positions:
                point = [a+b for a,b in zip(positions[e['n1']], delta)]
                if e['n2'] in positions and max(abs(a-b) for a,b in zip(positions[e['n2']],point)) > .05:
                    raise ValueError('文档单元形成不闭合回路，不能强行移动节点。')
                positions[e['n2']] = point
            elif e['n2'] in positions:
                positions[e['n1']] = [a-b for a,b in zip(positions[e['n2']],delta)]
            else:
                continue
            pending.remove(e)
            changed = True
        if not changed:
            raise ValueError('不能重建文档的节点连接。')
    return [{'id': n, 'xyz_mm': p} for n,p in sorted(positions.items())]


def _groups(elements):
    adjacency = defaultdict(set)
    for e in elements:
        adjacency[e['n1']].add(e['n2'])
        adjacency[e['n2']].add(e['n1'])
    result, seen = [], set()
    for node in sorted(adjacency):
        if node in seen:
            continue
        group, queue = [], deque([node])
        seen.add(node)
        while queue:
            current = queue.popleft()
            group.append(current)
            for other in adjacency[current] - seen:
                seen.add(other)
                queue.append(other)
        result.append(sorted(group))
    return result


DOCUMENT_AUXILIARY_FIELDS = {
    'bend': {'bend_radius_mm', 'bend_flange_count', 'bend_intermediate_nodes'},
    'rigid': {'weight_kg', 'rigid_type'},
    'reducer': {'second_diameter_mm', 'second_thickness_mm', 'reducer_alpha_deg'},
    'restraints': {'node', 'type', 'stiffness_n_per_mm', 'stiffness_nm_per_deg',
                   'stiffness_native', 'gap_mm', 'gap_deg', 'friction', 'connecting_node',
                   'direction_cosines', 'tag'},
    'forces': {'node', 'cases'},
    'tees': {'node', 'type', 'sif_in_plane', 'sif_out_plane', 'pad_thickness_mm',
             'fitting_outer_radius_mm', 'crotch_radius_mm'},
}
DOCUMENT_FORCE_FIELDS = {'fx_n', 'fy_n', 'fz_n', 'mx_nm', 'my_nm', 'mz_nm'}


def _number(value, label, minimum=None, maximum=None):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(label + '必须为明确的有限SI数值。')
    if (minimum is not None and value < minimum) or (maximum is not None and value > maximum):
        raise ValueError(label + '数值超出允许范围。')
    return float(value)


def _integer(value, label, minimum=1, maximum=32000):
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f'{label}必须为{minimum}..{maximum}范围的整数。')
    return value


def _selections(elements, overrides, label):
    """统一ID与From-To选择；同一单元的两种别名不能互相覆盖。"""
    if overrides is None:
        return {}
    if not isinstance(overrides, dict):
        raise ValueError(label + '必须按单元ID或From-To给出对象。')
    lookup = {key: str(e['id']) for e in elements
              for key in (str(e['id']), f"{e['n1']}-{e['n2']}")}
    result = {}
    for key, value in overrides.items():
        if not isinstance(key, str) or key not in lookup:
            raise ValueError(f'{label}未匹配单元：{key!r}。')
        canonical = lookup[key]
        if canonical in result:
            raise ValueError(f'{label}对单元{canonical}重复选择，不能静默覆盖。')
        if not isinstance(value, dict) or not value:
            raise ValueError(f'{label}[{key}]必须为非空字段对象。')
        result[canonical] = deepcopy(value)
    return result


def _owned_nodes(element):
    return {element['n1'], element['n2']} | {
        p['node'] for p in element.get('bend_intermediate_nodes', [])}


def _auxiliary_row(row, module, element):
    if not isinstance(row, dict) or set(row) - DOCUMENT_AUXILIARY_FIELDS[module]:
        raise ValueError(f'{module}记录含未知字段或不是对象。')
    result = deepcopy(row)
    result['node'] = _integer(row.get('node'), module + '.node')
    if result['node'] not in _owned_nodes(element):
        raise ValueError(f'{module}节点{result["node"]}不属于选定单元{element["id"]}。')
    if module == 'forces':
        cases = row.get('cases')
        if not isinstance(cases, list) or not 1 <= len(cases) <= 9:
            raise ValueError('forces.cases必须为1..9个槽位，未请求整槽用null。')
        result['cases'] = []
        for case in cases:
            if case is None:
                result['cases'].append(None)
            elif not isinstance(case, dict) or set(case) != DOCUMENT_FORCE_FIELDS:
                raise ValueError('每个已请求F槽必须明确给出fx_n/fy_n/fz_n/mx_nm/my_nm/mz_nm六分量。')
            else:
                result['cases'].append({key: _number(value, 'forces.' + key) for key, value in case.items()})
    elif module == 'restraints':
        kind = str(row.get('type', '')).strip().upper()
        if kind == 'ANCHOR':
            kind = 'ANC'
        if kind not in cii_v2.RESTRAINT_CODES:
            raise ValueError('约束类型未适配，不能只记录而省略写卡。')
        result['type'] = kind
        stiffness = {'stiffness_n_per_mm', 'stiffness_nm_per_deg', 'stiffness_native'} & row.keys()
        dual_anchor = kind == 'ANC' and stiffness == {'stiffness_n_per_mm', 'stiffness_nm_per_deg'}
        if len(stiffness) > 1 and not dual_anchor:
            raise ValueError('同一约束不能同时给出多种刚度单位字段。')
        for key in stiffness:
            result[key] = _number(row[key], key, 1e-12)
        rotational = kind in ('RX', 'RY', 'RZ')
        if ('gap_deg' in row and not rotational) or ('gap_mm' in row and rotational):
            raise ValueError('约束间隙单位与平移/转动类型不符。')
        for key in ('gap_mm', 'gap_deg', 'friction'):
            if key in row:
                result[key] = _number(row[key], key, 0)
        if 'connecting_node' in row:
            result['connecting_node'] = _integer(row['connecting_node'], 'connecting_node', 0)
        if 'direction_cosines' in row:
            values = row['direction_cosines']
            if not isinstance(values, list) or len(values) != 3:
                raise ValueError('direction_cosines必须为三个方向余弦。')
            result['direction_cosines'] = [_number(v, 'direction_cosines', -1, 1) for v in values]
        if 'tag' in row and not isinstance(row['tag'], str):
            raise ValueError('约束tag必须为字符串。')
        if dual_anchor:
            # 中性约束每项只有一个刚度；双刚度固定点由writer明确展开六自由度。
            for expanded in cii_v2.effective_restraints([result]):
                cii_v2._restraint_row(expanded)
        else:
            cii_v2._restraint_row(result)
    elif module == 'tees':
        result['type'] = _integer(row.get('type'), 'tees.type', 1, 17)
        for key in row.keys() - {'node', 'type'}:
            result[key] = _number(row[key], 'tees.' + key, 1 if key in ('sif_in_plane', 'sif_out_plane') else 0)
    return {**result, 'element_id': element['id'], 'source': 'call_override',
            'source_kind':'call_override', 'assumed': False,
            'provenance':{key:{'source':'call_override', 'value':deepcopy(value), 'native_verified':False}
                          for key,value in result.items()}}


def _apply_auxiliary(parsed, overrides):
    """仅在副本应用局部卡；列表按所选单元整体替换，[]为明确清空。"""
    working = deepcopy(parsed)
    elements = working['elements']
    selected = _selections(elements, overrides, 'auxiliary_overrides')
    if not selected:
        return working
    by_id = {str(e['id']): e for e in elements}
    # 以顶层辅助表为准；某些早期/手工结构没有element_id，按所属端点明确归属。
    for module in ('restraints', 'forces', 'tees'):
        rows = working.get(module)
        if rows is None:
            rows = [row for e in elements for row in e.get(module, [])]
        if not isinstance(rows, list):
            raise ValueError('源文档辅助表必须为列表：' + module)
        for e in elements:
            e[module] = []
        for row in rows:
            owner = by_id.get(str(row.get('element_id')))
            if owner is None:
                owner = next((e for e in elements if row.get('node') in _owned_nodes(e)), None)
            if owner is None:
                raise ValueError('源辅助卡节点没有可追溯的所属单元。')
            owner[module].append(deepcopy(row))
    for eid, modules in selected.items():
        e = by_id[eid]
        if set(modules) - (DOCUMENT_AUXILIARY_FIELDS.keys() | {'rigid_weight_kg'}):
            raise ValueError(f'单元{eid}含未适配的辅助模块。')
        if 'rigid_weight_kg' in modules:
            if 'rigid' in modules and not isinstance(modules['rigid'], dict):
                raise ValueError('rigid必须为字段对象。')
            if 'rigid' in modules and 'weight_kg' in modules['rigid']:
                raise ValueError('rigid_weight_kg与rigid.weight_kg不能重复提供。')
            modules.setdefault('rigid', {})['weight_kg'] = modules.pop('rigid_weight_kg')
        for module, values in modules.items():
            old = {k: deepcopy(e.get(k)) for k in DOCUMENT_AUXILIARY_FIELDS[module] if k in e}
            if module in ('bend', 'rigid', 'reducer'):
                if e['kind'] != module:
                    raise ValueError(f'单元{eid}不是{module}，不能用辅助覆盖改变物理类型。')
                if not isinstance(values, dict) or not values or set(values) - DOCUMENT_AUXILIARY_FIELDS[module]:
                    raise ValueError(f'{module}必须只包含已适配的非空字段。')
                for key, value in values.items():
                    if key == 'bend_intermediate_nodes':
                        if not isinstance(value, list) or len(value) > 3:
                            raise ValueError('弯头中间节点最多3个，[]表示明确不指定。')
                        points, slots, nodes = [], set(), set()
                        for i, point in enumerate(value, 1):
                            if not isinstance(point, dict) or set(point) - {'node', 'angle_deg', 'slot'}:
                                raise ValueError('弯头中间节点仅接受node、angle_deg、slot。')
                            node = _integer(point.get('node'), 'bend node')
                            slot = _integer(point.get('slot', i), 'bend slot', 1, 3)
                            angle = _number(point.get('angle_deg'), 'bend angle_deg', 1e-12)
                            if slot in slots or node in nodes or angle >= e.get('bend_angle_deg', 180):
                                raise ValueError('弯头slot/节点重复或中间角超出总角。')
                            points.append({'node': node, 'angle_deg': angle, 'slot': slot})
                            slots.add(slot); nodes.add(node)
                        e[key] = points
                    elif key in ('rigid_type', 'bend_flange_count'):
                        e[key] = _integer(value, key, 0, 4 if key == 'rigid_type' else 2)
                    else:
                        minimum = 0 if key in ('weight_kg', 'reducer_alpha_deg') else 1e-12
                        e[key] = _number(value, key, minimum, 90 if key == 'reducer_alpha_deg' else None)
                e.setdefault('component_override_fields', []).extend(k for k in values if k not in e.get('component_override_fields', []))
                for key in values:
                    original = deepcopy(e.get('provenance', {}).get(key, {}))
                    e.setdefault('provenance', {})[key] = {'source':'call_override', 'state':'explicit_override',
                        'value':deepcopy(e[key]), 'requested':deepcopy(values[key]),
                        'original_document_evidence':original, 'native_verified':False}
            else:
                if not isinstance(values, list) or len(values) > (6 if module == 'restraints' else 2):
                    raise ValueError(f'{module}须为列表且不能超过当前原生单元容量。')
                e[module] = [_auxiliary_row(row, module, e) for row in values]
            e.setdefault('provenance', {})['auxiliary.' + module] = {
                'source': 'call_override', 'requested': deepcopy(values), 'previous_document_values': old,
                'original_document_evidence': deepcopy(parsed.get('elements', [])[elements.index(e)].get('provenance', {}))}
    for module in ('restraints', 'forces', 'tees'):
        working[module] = [row for e in elements for row in e[module]]
    force_nodes = [row['node'] for row in working['forces']]
    if len(force_nodes) != len(set(force_nodes)):
        raise ValueError('同一节点存在多组独立力卡，不能静默重复施加。')
    tee_nodes = [row['node'] for row in working['tees']]
    if len(tee_nodes) != len(set(tee_nodes)):
        raise ValueError('同一节点有多种SIF/接头定义，当前入口不静默合并。')
    return working


def build_document_model(parsed, condition_overrides=None, element_overrides=None, auxiliary_overrides=None):
    """差量继承由解析器完成；每单元独立条件域，几何连通域单独保留。"""
    if not parsed.get('ready_for_model'):
        raise ValueError('文档尚不能完整建模：' + str(parsed.get('blocking_issues', parsed.get('missing_fields', []))))
    requested_elements = _selections(parsed['elements'], element_overrides, 'element_overrides')
    requested_auxiliary = _selections(parsed['elements'], auxiliary_overrides, 'auxiliary_overrides')
    for eid, item in requested_elements.items():
        modules = requested_auxiliary.get(eid, {})
        if 'weight_kg' in item and ('rigid_weight_kg' in modules or
                                   isinstance(modules.get('rigid'), dict) and 'weight_kg' in modules['rigid']):
            raise ValueError('同一单元的刚性重量不能同时通过element和auxiliary两条路径提供。')
    parsed = _apply_auxiliary(parsed, auxiliary_overrides)
    from conditions import TRIAL_DEFAULTS, OPTIONAL_FIELDS
    allowed_conditions = set(TRIAL_DEFAULTS) | set(OPTIONAL_FIELDS)
    condition_overrides = condition_overrides or {}
    element_overrides = _selections(parsed['elements'], element_overrides, 'element_overrides')
    if not isinstance(condition_overrides, dict) or set(condition_overrides) - allowed_conditions:
        raise ValueError('条件覆盖包含未知字段，请使用条件工具的规范字段名。')
    if not isinstance(element_overrides, dict):
        raise ValueError('element_overrides须按单元ID或起终节点对填写。')
    elements = deepcopy(parsed['elements'])
    resolved, missing, used = {}, [], set()
    name = parsed.get('name') or 'document-piping'
    for index, e in enumerate(elements, 1):
        e['id'] = int(e.get('id', index))
        pair = f"{e['n1']}-{e['n2']}"
        selections = [key for key in (str(e['id']), pair) if key in element_overrides]
        if len(selections) > 1:
            raise ValueError(f'{pair}同时存在ID和节点对覆盖，请只保留一项。')
        item = element_overrides[selections[0]] if selections else {}
        if not isinstance(item, dict):
            raise ValueError('每个单元覆盖必须为字段对象。')
        used.update(selections)
        allowed_element = {'diameter_mm', 'thickness_mm', 'weight_kg', 'conditions'}
        if set(item) - allowed_element:
            raise ValueError('单元覆盖仅接受外径、壁厚、本体重量及conditions。')
        local_conditions = item.get('conditions', {})
        if not isinstance(local_conditions, dict) or set(local_conditions) - allowed_conditions:
            raise ValueError('单元条件覆盖包含未知字段。')
        e.update({k: item[k] for k in item if k != 'conditions'})
        section = e.get('section', {})
        for key in ('diameter_mm', 'thickness_mm'):
            if key not in e and key in section:
                e[key] = section[key]
        e.update(pipe=name, branch=f'document-element-{e["id"]}', connectivity_scope='document',
                 source=e.get('source') or f'DOC/{pair}', source_origin='document')
        e.setdefault('kind', 'pipe')
        e.setdefault('nominal_bore_mm', None)
        e.setdefault('section_sources', {'diameter_mm': 'document', 'thickness_mm': 'document'})
        for field in ('diameter_mm','thickness_mm'):
            if field in item:
                e['section_sources'][field]='call_override'
        if e.get('bend_intermediate_nodes'):
            e['bend_intermediate_nodes']=[{k:r[k] for k in ('node','angle_deg','slot') if k in r}
                                           for r in e['bend_intermediate_nodes']]
        if e['kind'] == 'rigid':
            e.setdefault('source_type', {1:'VALV',2:'FLAN',3:'FLAN',4:'VALV'}.get(e.get('rigid_type'), 'PCOM'))
            supplied_weight='weight_kg' in e
            e.setdefault('weight_kg',0.0)
            e.update(weight_source=('call_override' if 'weight_kg' in item or 'weight_kg' in e.get('component_override_fields', []) else 'document') if supplied_weight else 'trial_default', weight_assumed=not supplied_weight,
                     weight_state='provided' if supplied_weight else 'missing', component_role='physical')
        raw = deepcopy(e.get('conditions', {}))
        for layer in (condition_overrides,local_conditions):
            raw.update(layer)
            # 原文T1/P1数组不能反向覆盖调用方刚改的标量；其余槽位继续保留。
            for scalar,array in (('temperature_c','temperature_cases_c'),('pressure_mpa','pressure_cases_mpa')):
                if scalar in layer and array not in layer and raw.get(array):
                    raw[array]=deepcopy(raw[array])
                    raw[array][0]=None
        raw = {k:v for k,v in raw.items() if k in allowed_conditions and v is not None}
        r = conditions.resolve_conditions({}, raw)
        for field, record in r['provenance'].items():
            if record['source'] == 'call_override' and field not in condition_overrides and field not in local_conditions:
                record['source'] = 'document'
                record['document_evidence'] = e.get('provenance', {}).get(field,
                    e.get('provenance', {}).get('conditions.'+field, {}))
                record['reason'] = '从文档逐单元读取或按输入回显语义继承；来源不等同原生回读。'
        for field in r['missing_fields']:
            missing.append({'element_id': e['id'], 'field': field, **r['provenance'][field]})
        resolved[e['branch']] = r
    if set(element_overrides) - used:
        raise ValueError('以下单元覆盖没有匹配：' + str(sorted(set(element_overrides)-used)))
    nodes = _coordinates(elements, parsed.get('nodes'))
    positions = {n['id']:n['xyz_mm'] for n in nodes}
    for e in elements:
        if parsed.get('nodes'):
            e.update(zip(('dx','dy','dz'),[b-a for a,b in zip(positions[e['n1']],positions[e['n2']])]))
    source_components = [{'name': e['source']} for e in elements]
    restraints = deepcopy(parsed.get('restraints', []))
    for r in restraints:
        r.setdefault('source', 'document')
        r.setdefault('assumed', False)
    model = {'name': name, 'sha256': parsed['sha256'], 'units': 'mm', 'origin': 'document',
             'nodes': nodes, 'elements': elements, 'tees': deepcopy(parsed.get('tees', [])),
             'forces': deepcopy(parsed.get('forces', parsed.get('forces_moments', []))),
             'uniform_loads': deepcopy(parsed.get('uniform_loads', [])),
             'load_cases': deepcopy(parsed.get('load_cases', [])), 'restraints': restraints,
             'boundary_nodes': [], 'warnings': deepcopy(parsed.get('review_issues', [])),
             'missing_fields': deepcopy(parsed.get('missing_fields', [])),
             'source_model': {'pipes': [{'branches': [{'components': source_components}]}]},
             'mapping': [{'source':e['source'], 'element_id':e['id'], 'operation':'component_to_stress_model'} for e in elements],
             'connected_components': _groups(elements)}
    model['forces']=[{k:r[k] for k in ('node','cases','element_id') if k in r} for r in model['forces']]
    model['missing_fields'].extend({'source':e['source'],'field':'weight_kg','missing':True,'value':0,
        'reason':'文档未给刚性件本体重量，暂用0并须确认构造刚性段语义。'} for e in elements if e.get('weight_assumed'))
    editions = sorted({f"{e.get('conditions',{}).get('code_name','unknown')}-{e.get('conditions',{}).get('code_year','unknown')}" for e in elements})
    model['requested_code_edition'] = editions[0] if len(editions)==1 else editions
    model['statistics'] = {'pipes': 1, 'branches': len(resolved), 'components': len(elements),
        'stress_elements':len(elements), 'stress_nodes':len(nodes),
        'stress_element_types':dict(Counter(e['kind'] for e in elements)),
        'connected_components':len(model['connected_components']), 'external_interfaces':0}
    from execution_options import from_document
    model['execution_options'] = from_document(parsed.get('configuration', {}))
    # 仅采用源回显明确给出的弯后腿附着百分比，不对其它模型放宽几何检查。
    for row in parsed.get('configuration', {}).get('raw_entries', []):
        match = re.fullmatch(r'\s*BEND LENGTH ATTACHMENT PERCENT\s*=\s*([-+\d.Ee]+)\s*', row.get('text', ''))
        if match:
            percent = _number(float(match[1]), '弯后腿附着百分比', 0, 100)
            previous = model.get('native_geometry_options', {}).get('bend_length_attachment_percent')
            if previous is not None and previous != percent:
                raise ValueError('源弯后腿附着百分比存在冲突。')
            model['native_geometry_options'] = {'bend_length_attachment_percent':percent,
                'evidence':deepcopy(row.get('evidence', {})), 'source':'document',
                'note':'厂商614.html定义：仅弯头出腿在焊线两侧半径百分比内插入短单元；不修改源几何，仍须原生检查。'}
    if 'native_geometry_options' not in model:
        model['native_geometry_options'] = {'bend_length_attachment_percent':1.0,
            'source':'target_default_2019',
            'evidence':{'manual':'CAESAR II 2019 WPFHelp/1033/614.html', 'default_percent':1.0},
            'note':'原文未给附着容差，预检采用2019官方默认1%；不是源工程已确认条件，原生CFG仍须核对。'}
    return model, resolved, restraints, missing


def _physical_snapshot(model, resolved, restraints):
    """变更记录只比较实际写卡值，来源证据另外保存，不用整份元数据冒充差异。"""
    result = {}
    for e in model['elements']:
        fields = {'kind', 'n1', 'n2', 'dx', 'dy', 'dz', 'diameter_mm', 'thickness_mm'}
        fields |= DOCUMENT_AUXILIARY_FIELDS['bend'] | DOCUMENT_AUXILIARY_FIELDS['rigid'] | DOCUMENT_AUXILIARY_FIELDS['reducer']
        item = {key: deepcopy(e[key]) for key in fields if key in e}
        item['conditions'] = deepcopy(resolved[e['branch']].get('cards', resolved[e['branch']]))
        for module, rows in [('restraints', restraints), ('forces', model.get('forces', [])), ('tees', model.get('tees', []))]:
            item[module] = [{key: deepcopy(row[key]) for key in DOCUMENT_AUXILIARY_FIELDS[module] if key in row}
                            for row in rows if row.get('element_id') == e['id']
                            or (row.get('element_id') is None and row.get('node') in _owned_nodes(e))]
        result[str(e['id'])] = item
    return result


def _create_document_revision(parsed, source_file, condition_overrides=None, element_overrides=None,
                              auxiliary_overrides=None, import_native=True, task_name=None,
                              previous_payload=None, requested_changes=None, parent_job=None,
                              execution_overrides=None):
    source = Path(source_file).resolve(strict=True)
    source_bytes = source.read_bytes()
    if hashlib.sha256(source_bytes).hexdigest() != parsed['sha256']:
        raise ValueError('来源快照SHA与文档解析记录不同，拒绝混用原文与覆盖。')
    model, resolved, restraints, missing = build_document_model(parsed, condition_overrides, element_overrides, auxiliary_overrides)
    import execution_options
    requested_execution = execution_options.validate(execution_overrides or {})
    ambient_values = {r['cards']['ambient_c'] for r in resolved.values()}
    if len(ambient_values) != 1:
        raise ValueError('执行卡只能使用一个全模型安装温度。')
    ambient_f = ambient_values.pop() * 1.8 + 32
    if 'ambient_f' in requested_execution and abs(requested_execution['ambient_f'] - ambient_f) > 1e-6:
        raise ValueError('execution_overrides.ambient_f与模型ambient_c不一致；安装温度以conditions为唯一来源。')
    source_execution = model.get('execution_options', {})
    model['execution_options'] = {**execution_options.DEFAULTS, **source_execution, **requested_execution, 'ambient_f':ambient_f}
    model['execution_options_provenance'] = {
        key:{'source':('call_override' if key in requested_execution else 'document' if key in source_execution else 'writer_default'),
             'value':value, 'native_verified':False,
             'note':'该字段未在源执行回显提供，采用writer明确默认；未修改CFG。' if key not in source_execution and key not in requested_execution else '执行卡值，尚待原生回显核验。'}
        for key,value in model['execution_options'].items()}
    model['execution_options_provenance']['ambient_f'].update(source='resolved_model_ambient',
        condition_evidence=[deepcopy(r['provenance']['ambient_c']) for r in resolved.values()],
        note='由conditions的全模型ambient_c换算；不允许执行卡另给不同安装温度。')
    static = check_model(model, resolved, restraints)
    cii = cii_v2.write_cii(model, resolved, restraints)
    if previous_payload is not None and not static['summary']['static_valid']:
        raise ValueError('修改后的文档卡片未通过静态检验：' + str(static.get('issues', [])))
    previous_execution_values = None
    if previous_payload is not None:
        from document_card_check import _sections, _numbers
        previous_cii = _sections((Path(parent_job)/'model.cii').read_text(encoding='ascii'))
        previous_material_lines = (len(previous_payload['source_model']['elements']) + 5) // 6
        previous_execution = _numbers(previous_cii['MISCEL_1'][previous_material_lines:])
        execution_keys = [key for row in execution_options.ROWS for key in row]
        if len(previous_execution) != len(execution_keys):
            raise ValueError('前修订执行卡布局未知，不能生成虚构的执行参数变更记录。')
        previous_execution_values = dict(zip(execution_keys, previous_execution))
    task = job_store.allocate_revision(adapter.ROOT, task_name or ('document-' + source.stem), parent_job=parent_job)
    job = Path(task['job'])
    _dump(job/'document.json', parsed)
    _dump(job/'model.json', model)
    (job/('source'+source.suffix.lower())).write_bytes(source_bytes)
    payload = {'schema':'caesar-network/2', 'document_input':True, 'document_schema':parsed['schema'],
        'name':model['name'], 'source':str(parsed.get('source') or source), 'sha256':parsed['sha256'],
        **{k:v for k,v in task.items() if k!='job'}, 'source_model':model,
        'conditions':resolved, 'missing_conditions':missing, 'restraints':restraints,
        'installer_settings':{}, 'static_check':static, 'demo':True,
        'card_mapping':cii_v2.describe_mapping(model,resolved,restraints),
        'native_import_verified':False, 'ready_for_engineering_use':False,
        'load_cases_to_run':parsed.get('load_cases', []),
        'analysis_blockers':['源规范/材料库及软件版本须核对。', '静态荷载组合尚未写入并完成原生回显核验。',
                             '完整原生输入回显、原生检查及本机求解后端尚未验证。'],
        'document_overrides':{'conditions':condition_overrides or {}, 'elements':element_overrides or {},
                              'auxiliary':auxiliary_overrides or {}, 'execution':requested_execution}}
    change_record = None
    if previous_payload is not None:
        before = _physical_snapshot(previous_payload['source_model'], previous_payload['conditions'],
                                    previous_payload.get('restraints', []))
        after = _physical_snapshot(model, resolved, restraints)
        evidence = {str(e['id']): deepcopy(e.get('provenance', {})) for e in parsed['elements']}
        affected = sorted(int(eid) for eid in after if before.get(eid) != after[eid])
        change_record = {'schema':'document-card-changes/1', 'parent_job':str(parent_job),
            'source':payload['source'], 'source_sha256':parsed['sha256'], 'source_unchanged':True,
            'requested_changes':deepcopy(requested_changes), 'cumulative_overrides':deepcopy(payload['document_overrides']),
            'affected_element_ids':affected,
            'before_after':[{'element_id':eid, 'before':before.get(str(eid)), 'after':after[str(eid)],
                              'original_document_evidence':evidence.get(str(eid), {})} for eid in affected],
            'analysis_complete':False, 'native_input_readback_verified':False}
        change_record['execution_before_after'] = {'before':previous_execution_values,
            'after':deepcopy(model['execution_options']), 'provenance':deepcopy(model['execution_options_provenance'])}
        change_record['execution_changed_fields'] = [key for key,value in model['execution_options'].items()
                                                     if previous_execution_values.get(key) != value]
        change_record['execution_scope'] = '全模型；affected_element_ids仅列局部单元卡片变化。'
        _dump(job/'document-card-changes.json', change_record)
        payload['document_card_changes'] = {'path':str(job/'document-card-changes.json'),
                                             'parent_job':str(parent_job), 'affected_element_ids':affected}
    _dump(job/'cards.json', payload)
    (job/'model.cii').write_bytes(cii.encode('ascii'))
    from document_card_check import verify_document_cards
    card_check=verify_document_cards(job)
    _dump(job/'document-card-check.json',card_check)
    cards_match=card_check.get('document_cards_match') is True
    report = write_document_report(job)
    result = {**task, 'source':payload['source'], 'native_file':str(job/'model.cii'),
        'status':('document_card_validation_failed' if not cards_match else
                  'document_cards_prepared' if static['summary']['static_valid'] else 'static_validation_failed'),
        'statistics':model['statistics'], 'report':report, 'missing_conditions':len(missing),
        'document_card_check':{'matched':card_check.get('matched'), 'checks':card_check.get('checks_total'),
                               'verified':cards_match,'native_input_readback_verified':False},
        'analysis_complete':False, 'ready_for_engineering_use':False}
    if change_record is not None:
        result['document_card_changes'] = payload['document_card_changes']
    if static['summary']['static_valid'] and cards_match:
        job_store.activate_revision(job, report)
    if import_native and static['summary']['static_valid'] and cards_match:
        result['native_import'] = adapter.launch_neutral(str(job))
        result['status'] = result['native_import']['status']
        result['report'] = result['native_import']['report']
    return result


def create_from_document(path, condition_overrides=None, element_overrides=None, import_native=True,
                         task_name=None, auxiliary_overrides=None, page_range=None):
    parsed = inspect_document(path) if page_range is None else inspect_document(path, page_range=page_range)
    return _create_document_revision(parsed, path, condition_overrides, element_overrides,
                                     auxiliary_overrides, import_native, task_name)


def _merge_document_overrides(elements, previous, incoming, label):
    result = _selections(elements, previous, label)
    changes = _selections(elements, incoming, label)
    for eid, values in changes.items():
        target = result.setdefault(eid, {})
        for key, value in values.items():
            if key in ('conditions', 'bend', 'rigid', 'reducer') and isinstance(value, dict):
                if not isinstance(target.get(key, {}), dict):
                    raise ValueError('已有覆盖结构无效，不能静默替换：' + key)
                target[key] = {**target.get(key, {}), **deepcopy(value)}
            else:
                target[key] = deepcopy(value)
    return result


def update_document_cards(job, element_overrides=None, auxiliary_overrides=None,
                          execution_overrides=None, import_native=True):
    """在同一文档任务新增修订，填写真实CII卡片并记录前后值，源文件不改。"""
    if execution_overrides is not None and not isinstance(execution_overrides, dict):
        raise ValueError('execution_overrides必须为字段对象。')
    import execution_options
    execution_options.validate(execution_overrides or {})
    if not element_overrides and not auxiliary_overrides and not execution_overrides:
        raise ValueError('请提供非空element_overrides、auxiliary_overrides或execution_overrides。')
    path = adapter.job_path(job)
    payload = json.loads((path/'cards.json').read_text(encoding='utf-8'))
    if payload.get('document_input') is not True:
        raise ValueError('此函数只编辑TXT/PDF文档任务，其他管系使用对应更新入口。')
    parsed = json.loads((path/'document.json').read_text(encoding='utf-8'))
    if parsed.get('sha256') != payload.get('sha256'):
        raise ValueError('文档与当前卡片的原文SHA不符。')
    source = path / ('source.' + str(parsed.get('format') or Path(payload['source']).suffix.lstrip('.')))
    if not source.is_file():
        source = Path(payload['source']).resolve(strict=True)
    if hashlib.sha256(source.read_bytes()).hexdigest() != parsed['sha256']:
        raise ValueError('原文快照已变化，不能继续沿用旧证据。')
    previous = payload.get('document_overrides', {})
    elements = _merge_document_overrides(parsed['elements'], previous.get('elements'), element_overrides, 'element_overrides')
    # 将刚性重量简写规范成同一路径，避免第二次修改形成互相冲突的旧别名。
    def canonical_auxiliary(value):
        result = _selections(parsed['elements'], value, 'auxiliary_overrides')
        for eid, modules in result.items():
            if 'rigid' in modules and not isinstance(modules['rigid'], dict):
                raise ValueError('rigid必须为字段对象。')
            if 'rigid_weight_kg' in modules:
                if not isinstance(modules.get('rigid', {}), dict):
                    raise ValueError('rigid必须为对象。')
                if 'weight_kg' in modules.get('rigid', {}):
                    raise ValueError('刚性重量重复提供。')
                modules.setdefault('rigid', {})['weight_kg'] = modules.pop('rigid_weight_kg')
        return result
    auxiliary = _merge_document_overrides(parsed['elements'], canonical_auxiliary(previous.get('auxiliary')),
                                           canonical_auxiliary(auxiliary_overrides), 'auxiliary_overrides')
    incoming_elements = _selections(parsed['elements'], element_overrides, 'element_overrides')
    incoming_auxiliary = canonical_auxiliary(auxiliary_overrides)
    # 新请求优先于旧修订中的另一重量别名；同一请求双写仍须拒绝。
    for eid in elements.keys() | auxiliary.keys():
        new_element_weight = 'weight_kg' in incoming_elements.get(eid, {})
        new_aux_weight = 'weight_kg' in incoming_auxiliary.get(eid, {}).get('rigid', {})
        if new_element_weight and new_aux_weight:
            raise ValueError('同一请求不能通过两个入口重复设置刚性重量。')
        if new_aux_weight:
            elements.get(eid, {}).pop('weight_kg', None)
        if new_element_weight and 'rigid' in auxiliary.get(eid, {}):
            auxiliary[eid]['rigid'].pop('weight_kg', None)
            if not auxiliary[eid]['rigid']:
                auxiliary[eid].pop('rigid')
    elements = {eid:value for eid,value in elements.items() if value}
    auxiliary = {eid:value for eid,value in auxiliary.items() if value}
    execution = {**previous.get('execution', {}), **(execution_overrides or {})}
    if 'ambient_f' not in (execution_overrides or {}):
        execution.pop('ambient_f', None)
    task = job_store.identify_task(path)
    if task is None:
        raise ValueError('文档更新必须属于可追溯的同任务修订目录。')
    return _create_document_revision(parsed, source, previous.get('conditions'), elements, auxiliary,
        import_native, task['task_name'], previous_payload=payload, parent_job=path,
        requested_changes={'element_overrides':deepcopy(element_overrides or {}),
                            'auxiliary_overrides':deepcopy(auxiliary_overrides or {}),
                            'execution_overrides':deepcopy(execution_overrides or {})},
        execution_overrides=execution)


def write_document_report(job):
    """每个修订保存工程图、逐单元卡片、证据及人工核查项，不套用练习8文案。"""
    from network_report import drawing
    job = Path(job)
    payload = json.loads((job/'cards.json').read_text(encoding='utf-8'))
    parsed = json.loads((job/'document.json').read_text(encoding='utf-8'))
    model = payload['source_model']
    from document_card_check import verify_document_cards
    card_check=verify_document_cards(job)
    _dump(job/'document-card-check.json',card_check)
    # 兼容旧版平铺文档job；报告失败不能发生在原生模型已经导入之后。
    task = job_store.identify_task(job) or {'task_job': str(job), 'revision': 'legacy'}
    folder = Path(task['task_job'])/'report'/task['revision']/datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    folder.mkdir(parents=True)
    evidence = {}
    for name in ('native-import.json','native-geometry.json','native-rigids.json','native-names.json'):
        evidence[name] = json.loads((job/name).read_text(encoding='utf-8')) if (job/name).exists() else {}
    _dump(folder/'文档解析与证据.json', parsed)
    _dump(folder/'输入条件与来源.json', payload)
    _dump(folder/'原生证据.json', evidence)
    _dump(folder/'生成卡片核验.json',card_check)
    _dump(folder/'缺项清单.json', {'conditions':payload['missing_conditions'],
          'document':parsed.get('missing_fields', []), 'review':parsed.get('review_issues', []),
          'analysis_blockers':payload['analysis_blockers']})
    def document_drawing(value,stage):
        return drawing(value,stage=stage).replace('黄点=三通/支接','黄点=焊缝/SIF定义点').replace(
            'X=东，Y=上，Z=负北','X/Y/Z沿用文档坐标')
    (folder/'工程图.svg').write_text(document_drawing(model,'文档输入卡片核对图'),encoding='utf-8')
    geometry = evidence['native-geometry.json']
    native_image = '<p>尚无完整原生回读图；输入图仅表示请求卡片。</p>'
    native_nodes = {n['id']:n['xyz_mm'] for n in geometry.get('native_nodes', [])}
    if geometry.get('verified') is True and set(native_nodes)=={n['id'] for n in model['nodes']}:
        native_model = deepcopy(model)
        native_model['nodes'] = [{'id':n, 'xyz_mm':v} for n,v in native_nodes.items()]
        for a,b in zip(native_model['elements'],geometry.get('native_elements', [])):
            a.update(b)
        (folder/'原生回读工程图.svg').write_text(document_drawing(native_model,'CAESAR原生回读核对图'),encoding='utf-8')
        native_image = '<img src="原生回读工程图.svg" alt="原生回读工程图">'
    rows, values = [], []
    for e in model['elements']:
        c = payload['conditions'][e['branch']]['cards']
        values.append([e['id'],e['n1'],e['n2'],e['kind'],e['diameter_mm'],e['thickness_mm'],
                       c['temperature_c'],c['pressure_mpa'],c['ambient_c'],c['material_id']])
        for field, p in payload['conditions'][e['branch']]['provenance'].items():
            rows.append([e['id'],field,p['value'],p['source'],'待确认/默认' if p['missing'] else '原文或显式覆盖',p.get('document_evidence','')])
    def table(headers, records):
        return '<table><tr>'+''.join('<th>'+escape(str(x))+'</th>' for x in headers)+'</tr>'+''.join(
            '<tr>'+''.join('<td>'+escape(str(x))+'</td>' for x in row)+'</tr>' for row in records)+'</table>'
    body = '<h1>'+escape(model['name'])+' · TXT/PDF直接建卡检验</h1><p>来源：'+escape(payload['source'])+'<br>SHA256：'+payload['sha256']+'</p>'
    body += '<p class="notice">本页展示准备输入；本修订实际求解状态、输入差异及结果见同目录三模块Word和原生证据。源PDF规范年份、材料库映射、荷载组合及原生回显须核对，不能将导入成功称计算通过。</p>'
    body += '<h2>原生导入及核对</h2><pre>'+escape(json.dumps({k:{f:v.get(f) for f in ('status','verified','counts')} for k,v in evidence.items()},ensure_ascii=False,indent=2))+'</pre>'
    body += '<h2>文档输入与生成卡片核验</h2><p>独立固定列读取CII，覆盖温压、材料、约束、节点力和管件；此项不是原生NTXT回显。</p><pre>'+escape(json.dumps({k:v for k,v in card_check.items() if k not in ('checks',)},ensure_ascii=False,indent=2))+'</pre>'
    body += '<h2>工程图</h2><img src="工程图.svg" alt="文档输入工程图">'+native_image
    body += '<h2>逐单元卡片</h2>'+table(['ID','From','To','类型','OD mm','壁厚 mm','T1 °C','P1 MPa','安装 °C','材料ID'],values)
    body += '<h2>约束及节点力</h2><pre>'+escape(json.dumps({'restraints':model['restraints'],'forces':model['forces'],'load_cases':model['load_cases']},ensure_ascii=False,indent=2))+'</pre>'
    body += '<h2>输入结构检验</h2><pre>'+escape(json.dumps(payload['static_check'],ensure_ascii=False,indent=2))+'</pre>'
    body += '<h2>采用的全部条件与来源</h2>'+table(['单元','字段','采用值','来源','状态','原文证据'],rows)
    body += '<h2>人工核查与阻止自动分析的项目</h2><pre>'+escape(json.dumps({'review':parsed.get('review_issues',[]),'missing':payload['missing_conditions'],'blockers':payload['analysis_blockers']},ensure_ascii=False,indent=2))+'</pre>'
    body += '<p><a href="文档解析与证据.json">完整解析证据</a> · <a href="输入条件与来源.json">全部输入条件</a> · <a href="缺项清单.json">缺项/人工检查清单</a></p>'
    html = '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>文档建卡检验</title><style>body{font:15px/1.7 "Microsoft YaHei",Arial;margin:24px;color:#183044}table{border-collapse:collapse;width:100%;margin:18px 0}th,td{border:1px solid #ccd6df;padding:7px;text-align:left;vertical-align:top;overflow-wrap:anywhere}th{background:#edf3f8}img{width:100%;max-width:1440px}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f4f6f8;padding:12px}.notice{background:#fff1d2;padding:16px}</style>'+body+'</html>'
    (folder/'report.html').write_text(html,encoding='utf-8')
    (folder/'检验报告.md').write_text('# TXT/PDF直接建卡检验\n\n- 来源：'+payload['source']+'\n- 核心单元：'+str(len(model['elements']))+'\n- 原生导入：'+str(evidence['native-import.json'].get('status','待导入'))+'\n- 本修订求解状态与差异见 [三模块Word](模块化检验报告.docx)\n- 完整输入、工程图和问题见 [report.html](report.html)\n',encoding='utf-8')
    report = str(folder/'report.html')
    from report_rules import after_html_report
    after_html_report(job, Path(report))
    job_store.record_report(job,report)
    return report
