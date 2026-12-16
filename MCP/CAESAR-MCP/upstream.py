"""将上游E3D回读/交换包转成应力中心线、管件和明确连接；保留全部来源。"""

from collections import Counter, defaultdict
from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
import re


# 缺少真实外径时只供试算使用，逐项列入缺失报告，不能把DN当外径。
DEMO_OD_MM = {15: 21.3, 20: 26.7, 25: 33.4, 32: 42.2, 40: 48.3,
              50: 60.3, 65: 76.1, 80: 88.9, 100: 114.3, 125: 139.7,
              150: 168.3, 200: 219.1, 250: 273.0, 300: 323.9}
RIGID_TYPES = {'VALV', 'FLAN', 'GASK', 'INST', 'PCOM', 'FILT'}


def _native_identity(part, pipe, cache):
    """接收IDF精确关联的身份，验证所属管线、数据库ref及原文指纹。"""
    identity = part.get('native_identity')
    if identity is None:
        return None
    if not isinstance(identity, dict) or identity.get('schema') != 'e3d-native-identity/1':
        raise ValueError('上游native_identity格式未知。')
    if (identity.get('source_pipe') != pipe or identity.get('source_ref') != part.get('ref')
            or identity.get('matched_ref') != part.get('ref') or identity.get('source_type') != part['type']):
        raise ValueError('原生IDF身份与当前管线、元件ref或源类型不符。')
    evidence = identity.get('evidence', {})
    if not isinstance(evidence, dict) or not isinstance(identity.get('raw'), dict):
        raise ValueError('IDF身份缺少原始字段或证据。')
    source = Path(evidence.get('idf_path', '')).resolve(strict=True)
    if not source.is_file() or source.stat().st_size > 10 * 1024 * 1024:
        raise ValueError('IDF证据文件必须为10MiB以内的常规文件。')
    if source not in cache:
        data = source.read_bytes()
        cache[source] = (hashlib.sha256(data).hexdigest(), data.decode('utf-8-sig').splitlines())
    digest, lines = cache[source]
    if digest != evidence.get('idf_sha256'):
        raise ValueError('原生IDF指纹已变化，不能沿用旧分类。')
    def record_value(start_key, end_key, code):
        first, last = evidence.get(start_key), evidence.get(end_key, evidence.get(start_key))
        if type(first) is not int or type(last) is not int or not 1 <= first <= last <= len(lines) or last-first > 64:
            raise ValueError('IDF身份记录行号无效。')
        span = lines[first-1:last]
        try:
            codes = [int(text[:5]) for text in span]
        except ValueError as exc:
            raise ValueError('IDF身份原文记录代码无效。') from exc
        if codes[0] != code or any(c != -1 for c in codes[1:]):
            raise ValueError('IDF身份记录及续行类型不一致。')
        return ''.join(text[6:].rstrip() for text in span)
    if '/' + record_value('pipe_line', 'pipe_end_line', -6).removeprefix('/') != pipe:
        raise ValueError('IDF原文管号与当前元件所属管线不符。')
    for key, code in (('stockcode', -20), ('description', -21)):
        if record_value(key+'_line', key+'_end_line', code) != identity['raw'].get(key):
            raise ValueError(f'IDF原文{key}与身份字段不符。')
    line = evidence.get('reference_line')
    last = evidence.get('reference_end_line', line)
    if type(line) is not int or type(last) is not int or not 1 <= line <= last <= len(lines) or last-line > 16:
        raise ValueError('IDF数据库ref行号无效。')
    pieces = [text.split(maxsplit=1) for text in lines[line-1:last]]
    if (any(len(row) != 2 for row in pieces) or pieces[0][0] != '-39'
            or any(row[0] != '-1' for row in pieces[1:])
            or ''.join(row[1].strip() for row in pieces) != str(part['ref']).removeprefix('=')):
        raise ValueError('IDF数据库ref行不能对应当前元件。')
    if identity['raw'].get('database_ref') != str(part['ref']).removeprefix('='):
        raise ValueError('IDF数据库引用原值与当前元件不符。')
    component_line = evidence.get('component_line')
    if type(component_line) is not int or not 1 <= component_line <= len(lines):
        raise ValueError('IDF元件原文行号无效。')
    record = lines[component_line-1]
    if (not record.split() or record.split()[0] != str(identity['raw'].get('component_code'))
            or len(record.split(',')) < 2 or record.split(',')[-2].strip() != (identity['raw'].get('skey') or '')):
        raise ValueError('IDF元件代码或SKEY与原文不符。')
    return deepcopy(identity)


def _number(value, default=None):
    if isinstance(value, (float, int)):
        result = float(value)
    elif isinstance(value, str) and (m := re.search(r'[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?', value)):
        result = float(m.group())
    else:
        return default
    if not math.isfinite(result):
        raise ValueError('上游数据包含非有限值。')
    return result


def _point(value):
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValueError('上游缺少完整的三维毫米坐标。')
    result = [float(x) for x in value]
    if not all(math.isfinite(x) for x in result):
        raise ValueError('上游坐标包含非有限值。')
    return result


def _xyz(enu):
    e, n, u = _point(enu)
    return [e, u, -n]


def load_e3d_report(report_dir):
    """接受报告目录或e3d-stress-bundle/1单JSON，二者返回相同的原始回读结构。"""
    source = Path(report_dir).resolve(strict=True)
    files = []
    if source.is_file():
        payload = json.loads(source.read_text(encoding='utf-8-sig'))
        if payload.get('schema') != 'e3d-stress-bundle/1':
            raise ValueError('上游JSON应使用e3d-stress-bundle/1结构。')
        if payload.get('units') != 'mm' or payload.get('axis_order') != ['E', 'N', 'U']:
            raise ValueError('上游交换包必须声明mm与E/N/U轴序。')
        models = payload.get('models')
        if not isinstance(models, list) or not models:
            raise ValueError('上游交换包没有模型。')
        models = deepcopy(models)
        conditions = deepcopy(payload.get('model_conditions', {}))
        files.append(source)
        name = payload.get('name', 'E3D管系')
    else:
        files = sorted(source.glob('*/模型回读.json'))
        if not files and (source / '模型回读.json').is_file():
            files = [source / '模型回读.json']
        if not files:
            raise ValueError('目录中没有模型回读.json。')
        models = [json.loads(f.read_text(encoding='utf-8-sig')) for f in files]
        conditions = {}
        for file, model in zip(files[:], models):
            condition = file.with_name('构造条件.json')
            if condition.exists():
                conditions[model['pipe']] = json.loads(condition.read_text(encoding='utf-8-sig'))
                files.append(condition)
        index = source / '索引.json'
        name = json.loads(index.read_text(encoding='utf-8-sig')).get('group', source.name) if index.exists() else source.name
    digest = hashlib.sha256()
    for file in sorted(files):
        digest.update(file.name.encode('utf-8'))
        digest.update(file.read_bytes())
    names = [m.get('pipe') for m in models]
    if any(not n for n in names) or len(set(names)) != len(names):
        raise ValueError('上游管线名称为空或重复。')
    branches = [b for m in models for b in m.get('branches', [])]
    parts = [c for b in branches for c in b.get('components', [])]
    return {'name': name, 'source': str(source), 'sha256': digest.hexdigest(), 'units': 'mm',
            'axis_mapping': 'E3D ENU → CAESAR X=E,Y=U,Z=-N', 'pipes': models,
            'model_conditions': conditions, 'files': [str(f) for f in files],
            'statistics': {'pipes': len(models), 'branches': len(branches), 'components': len(parts),
                           'component_types': dict(Counter(c['type'] for c in parts))}}


def build_stress_geometry(report_dir, section_overrides=None):
    """保留真实参照连接，生成弯头交点、三通中心、异径段和刚性段。"""
    raw = load_e3d_report(report_dir)
    sections = section_overrides or {}
    warnings, missing, mapping, elements, tees = [], [], [], [], []
    node_records, node_index, parents = {}, {}, {}
    branches, component_index, owners, pipe_for_branch = {}, {}, {}, {}
    attachments, owner_cuts = {}, defaultdict(list)
    identity_cache = {}
    pipe_walls = defaultdict(lambda: defaultdict(list))
    pipe_od = defaultdict(dict)
    endpoint_nodes, branch_records, boundary_nodes = {}, [], []
    declared_boundaries = {item['name'] for condition in raw['model_conditions'].values()
                           for item in condition.get('boundary_interfaces', [])}
    for model in raw['pipes']:
        for branch in model.get('branches', []):
            name = branch['name']
            if name in branches:
                raise ValueError('上游分支名称重复。')
            branches[name] = branch
            pipe_for_branch[name] = model['pipe']
            for part in branch.get('components', []):
                if part['name'] in component_index:
                    raise ValueError('上游管件名称重复。')
                component_index[part['name']] = part
                owners[part['name']] = name
                for side in ('a', 'l'):
                    bore, wall = _number(part.get(side + 'bore')), _number(part.get(side + 'twall'))
                    if bore and wall and wall > 0:
                        pipe_walls[model['pipe']][bore].append(wall)
                    for key in (side + 'outside_diameter_mm', side + 'od', 'outside_diameter_mm', 'outside_diameter'):
                        od = _number(part.get(key))
                        if bore and od and od > bore:
                            pipe_od[model['pipe']][bore] = od
                            break

    # PIPCA是管件内部的表面连接，可能未包含在BRAN直接成员中；按显式owner建连接。
    for model in raw['pipes']:
        for connection in model.get('attachment_connections', []):
            connection = deepcopy(connection)
            connection['pipe'] = model['pipe']
            attachments[connection['name']] = connection

    def issue(code, source, message, **details):
        item = {'code': code, 'source': source, 'message': message, **details}
        warnings.append(item)
        return item

    def node(branch, point, source):
        point = _point(point)
        key = (branch, *(round(v, 5) for v in point))
        if key not in node_index:
            number = (len(node_records) + 1) * 10
            node_index[key] = number
            parents[number] = number
            node_records[number] = {'id': number, 'xyz_mm': _xyz(point), 'e3d_enu_mm': point,
                                    'branch': branch, 'sources': [source]}
        number = node_index[key]
        if source not in node_records[number]['sources']:
            node_records[number]['sources'].append(source)
        return number

    def find(n):
        while parents[n] != n:
            parents[n] = parents[parents[n]]
            n = parents[n]
        return n

    def merge(a, b, source):
        ra, rb = find(a), find(b)
        distance = math.dist(node_records[a]['xyz_mm'], node_records[b]['xyz_mm'])
        if distance > 1.0:
            issue('reference_coordinate_mismatch', source, '明确参照的节点坐标不一致，未自动合并。', distance_mm=distance)
            return
        if ra != rb:
            parents[max(ra, rb)] = min(ra, rb)

    for connection in attachments.values():
        owner_name = connection.get('owner')
        owner = component_index.get(owner_name)
        if owner is None:
            issue('attachment_owner_not_exported', connection['name'], '表面连接的owner未导出，不能猜测其接入位置。', owner=owner_name)
            continue
        arrive, leave, surface = (_point(value) for value in (owner['arrive_mm'], owner['leave_mm'], connection['position_mm']))
        axis = [b-a for a,b in zip(arrive,leave)]
        square = sum(v*v for v in axis)
        t = sum((p-a)*v for p,a,v in zip(surface,arrive,axis))/square if square else 0
        if t < -0.001 or t > 1.001:
            issue('attachment_outside_owner_span', connection['name'], '表面连接投影不在owner长度内，未强行连接。', owner=owner_name, axis_parameter=t)
            continue
        t = min(1.0,max(0.0,t))
        point = [a+t*v for a,v in zip(arrive,axis)] if square else _point(owner['position_mm'])
        connection.update({'axis_parameter': t, 'axis_enu_mm': point, 'owner_branch': owners[owner_name]})
        connection['analysis_node'] = node(owners[owner_name], point, connection['name'])
        owner_cuts[owner_name].append(connection)
        tees.append({'node': connection['analysis_node'], 'type': 5, 'pipe': connection['pipe'],
                     'branch': owners[owner_name], 'source': connection['name'], 'source_type': 'PIPCA', 'assumed': True})
        missing.append({'source': connection['name'], 'field': 'tee_code_type', 'value': 5, 'missing': True,
                        'source_kind': 'default', 'reason': '表面支接暂用Weldolet类型5；实际为管件表面接管，连接柔性/SIF须工程确认。'})
        issue('surface_connection_flexibility_unverified', connection['name'], '已按owner将表面接管连接到轴线，原生支接类型/柔性尚未由厂家资料确认。', owner=owner_name)
        mapping.append({'source': connection['name'], 'source_type': 'PIPCA', 'operation': 'surface_connection_to_owner_axis',
                        'owner': owner_name, 'e3d_surface_enu_mm': surface, 'analysis_axis_enu_mm': point,
                        'centerline_extension_mm': math.dist(surface,point), 'end_node': connection['analysis_node']})

    def section(pipe, part, side='a', bore=None):
        bore = bore or _number(part.get(side + 'bore'))
        if not bore:
            raise ValueError(f'{part.get("name",pipe)}缺少公称通径，不能选择试算截面。')
        supplied = sections.get(part.get('name'), sections.get(pipe, sections.get(str(int(bore)), {})))
        if isinstance(supplied, dict) and str(int(bore)) in supplied:
            supplied = supplied[str(int(bore))]
        supplied = supplied if isinstance(supplied, dict) else {}
        diameter = _number(supplied.get('outside_diameter_mm', supplied.get('diameter_mm')))
        origin = '调用方截面覆盖'
        if not diameter:
            diameter = pipe_od[pipe].get(bore)
            origin = 'E3D显式外径属性'
        if not diameter:
            diameter = DEMO_OD_MM.get(int(bore))
            if not diameter:
                raise ValueError(f'DN{bore:g}缺少真实外径及已声明的试算默认。')
            origin = '试算默认OD表，未从DN直接取外径'
            missing.append({'source': part.get('name', pipe), 'field': side + '.outside_diameter_mm',
                            'nominal_bore_mm': bore, 'value': diameter, 'source_kind': 'default', 'missing': True,
                            'reason': 'E3D回读缺少真实外径，需用管道等级/目录规格确认。'})
        wall = _number(supplied.get('wall_thickness_mm', supplied.get('thickness_mm')))
        wall_origin = '调用方截面覆盖'
        if not wall:
            wall = _number(part.get(side + 'twall'))
            wall_origin = 'E3D邻接管材壁厚属性'
        if not wall:
            candidates = pipe_walls[pipe].get(bore)
            if candidates:
                wall = Counter(candidates).most_common(1)[0][0]
                wall_origin = '同管线同DN邻接管材壁厚回读众数'
                if len(set(candidates)) > 1:
                    issue('wall_selection_ambiguous', part.get('name', pipe), '同管线同DN出现多种壁厚，使用众数并须核对。', values_mm=sorted(set(candidates)), selected_mm=wall)
        if not wall:
            wall = 6.0
            wall_origin = '试算默认6mm'
            missing.append({'source': part.get('name', pipe), 'field': side + '.wall_thickness_mm', 'value': wall,
                            'source_kind': 'default', 'missing': True, 'reason': '没有回读到壁厚。'})
        if not 0 < wall < diameter / 2:
            raise ValueError(f'{part.get("name",pipe)}外径/壁厚无效。')
        return {'nominal_bore_mm': bore, 'diameter_mm': diameter, 'thickness_mm': wall,
                'section_sources': {'diameter_mm': origin, 'thickness_mm': wall_origin}}

    def endpoint(branch, side):
        point = _point(branch['start_mm' if side == 'head' else 'end_mm'])
        reference = branch.get('href' if side == 'head' else 'tref')
        attachment = attachments.get(reference)
        if attachment and 'analysis_node' in attachment:
            distance = math.dist(point, _point(attachment['position_mm']))
            if distance > 1:
                issue('attachment_endpoint_mismatch', branch['name'], '端点与明确参照的表面连接坐标不一致，未强行连接。', reference=reference, distance_mm=distance)
            else:
                return attachment['analysis_node']
        component = component_index.get(reference)
        if component and component['type'] in ('TEE', 'OLET', 'ATTA'):
            center = component['position_mm']
            ports = [p['position_mm'] for p in component.get('side_ports', {}).values() if 'position_mm' in p]
            if ports and min(math.dist(point, p) for p in ports) > 1.0:
                issue('side_port_readback_mismatch', branch['name'], '分支端点与参照管件侧口回读不符，按明确参照映射至中心线交点，须人工核查。',
                      endpoint_enu_mm=point, side_ports_enu_mm=ports, reference=reference)
            target = node(owners[reference], center, reference)
            mapping.append({'source': branch['name'], 'operation': 'endpoint_to_intersection_center', 'side': side,
                            'reference': reference, 'e3d_port_enu_mm': point, 'analysis_center_enu_mm': center,
                            'centerline_extension_mm': math.dist(point, center)})
            return target
        if component:
            ports = [_point(component[key]) for key in ('arrive_mm','leave_mm') if key in component]
            if ports:
                closest = min(ports, key=lambda p:math.dist(point,p))
                distance = math.dist(point,closest)
                if distance <= 1:
                    mapping.append({'source': branch['name'], 'operation': 'endpoint_to_explicit_component_port',
                                    'side': side, 'reference': reference, 'port_enu_mm': closest})
                    return node(owners[reference], closest, reference)
                issue('component_reference_port_mismatch', branch['name'], '明确管件参照与到达/离开口不一致，未擅自接入其内部。',
                      reference=reference, distance_mm=distance)
        result = node(branch['name'], point, branch['name'] + ':' + side)
        if reference and reference != 'Nulref' and reference not in branches and reference not in declared_boundaries:
            if not component:
                issue('reference_not_in_export', branch['name'], '参照对象未包含在上游快照，保留该端点且不按空间近点擅自连接。', reference=reference, side=side)
        return result

    def emit(n1, n2, kind, pipe, branch, source, selected, **extra):
        if math.dist(node_records[n1]['xyz_mm'], node_records[n2]['xyz_mm']) <= 0.05:
            return None
        e = {'id': len(elements) + 1, 'n1': n1, 'n2': n2, 'kind': kind, 'pipe': pipe,
             'branch': branch, 'source': source, **deepcopy(selected), **extra}
        original = component_index.get(source)
        if original is not None:
            e['component_ref'] = original.get('ref')
            e['component_spec'] = original.get('spref')
            identity = _native_identity(original, pipe, identity_cache)
            if identity is not None:
                e['native_identity'] = identity
                e['native_identity_verified'] = True
        elements.append(e)
        return e['id']

    for branch_name, branch in branches.items():
        pipe = pipe_for_branch[branch_name]
        start, end = endpoint(branch, 'head'), endpoint(branch, 'tail')
        endpoint_nodes[(branch_name, 'head')], endpoint_nodes[(branch_name, 'tail')] = start, end
        current = start
        current_section = section(pipe, {'name': branch_name, 'abore': branch.get('hbore')})
        branch_records.append({'name': branch_name, 'pipe': pipe, 'head_node': start, 'tail_node': end,
                               'attributes': {k: deepcopy(v) for k,v in branch.items() if k != 'components'}})
        for part in branch.get('components', []):
            source, kind = part['name'], part['type']
            before = len(elements)
            selected = section(pipe, part, bore=_number(part.get('abore')) or current_section['nominal_bore_mm'])
            if kind == 'ELBO':
                a, center, leave = (_point(part[k]) for k in ('arrive_mm', 'position_mm', 'leave_mm'))
                angle = _number(part.get('angle'))
                radius = _number(part.get('radius'), 0)
                if not angle or not 0 < angle < 180:
                    raise ValueError(f'{source}缺少有效弯头角度。')
                if radius <= 0:
                    lengths = [math.dist(a, center), math.dist(leave, center)]
                    radius = min(lengths) / math.tan(math.radians(angle / 2))
                    if radius <= 0:
                        raise ValueError(f'{source}不能从切点恢复弯曲半径。')
                    mapping.append({'source': source, 'operation': 'bend_radius_from_tangent_geometry', 'radius_mm': radius,
                                    'tangent_lengths_mm': lengths, 'angle_deg': angle,
                                    'reason': 'radius回读为0；按毫米取整后的最短切线长度恢复，须目录复核。'})
                    if abs(lengths[0] - lengths[1]) > 0.05:
                        issue('rounded_bend_tangents', source, '两侧弯头切线长度因毫米回读取整而不一致。', tangent_lengths_mm=lengths, selected_radius_mm=radius)
                target = node(branch_name, center, source)
                eid = emit(current, target, 'bend', pipe, branch_name, source, selected,
                           source_type=kind, bend_radius_mm=radius, bend_angle_deg=angle)
                if eid is None:
                    raise ValueError(f'{source}弯头切线交点与上节点重合。')
                current = target
            elif kind in ('TEE', 'OLET', 'ATTA'):
                target = node(branch_name, part['position_mm'], source)
                emit(current, target, 'pipe', pipe, branch_name, source, selected, source_type=kind)
                current = target
                if kind != 'ATTA':
                    tee_type = 3 if kind == 'TEE' else 5
                    tees.append({'node': target, 'type': tee_type, 'pipe': pipe, 'branch': branch_name,
                                 'source': source, 'source_type': kind, 'assumed': True})
                    missing.append({'source': source, 'field': 'tee_code_type', 'value': tee_type, 'missing': True,
                                    'source_kind': 'default', 'reason': '由上游类型暂选Welding Tee/Weldolet，SIF与柔性须按目录和规范确认。'})
            else:
                arrive, leave = node(branch_name, part['arrive_mm'], source), node(branch_name, part['leave_mm'], source)
                emit(current, arrive, 'pipe', pipe, branch_name, source + ':upstream_tube', selected, source_type='TUBE')
                if kind == 'REDU':
                    after = section(pipe, part, 'l')
                    emit(arrive, leave, 'reducer', pipe, branch_name, source, selected, source_type=kind,
                         second_diameter_mm=after['diameter_mm'], second_thickness_mm=after['thickness_mm'],
                         second_nominal_bore_mm=after['nominal_bore_mm'])
                elif kind in RIGID_TYPES:
                    if isinstance(part.get('weight_kg'), bool):
                        raise ValueError(f'{source}管件重量不能为布尔值。')
                    weight = _number(part.get('weight_kg'))
                    if weight is None:
                        weight = 0.0
                        missing.append({'source': source, 'field': 'weight_kg', 'value': 0, 'missing': True,
                                        'source_kind': 'default', 'reason': '上游缺少刚性管件重量，暂取0kg，须补厂家/目录重量。'})
                    if weight < 0:
                        raise ValueError(f'{source}刚性件重量不能为负。')
                    if weight == 0 and part.get('weight_kg') is not None:
                        missing.append({'source': source, 'field': 'unconfirmed_zero_weight', 'value': 0,
                            'missing': True, 'source_kind': 'e3d_upstream',
                            'reason': '物理管件输入为零重量，原生会按构造刚性件处理；本体及附加重量仍需确认。'})
                    cuts = sorted(owner_cuts.get(source, []), key=lambda c:c['axis_parameter'])
                    spans = [(0.0,arrive), *[(c['axis_parameter'],c['analysis_node']) for c in cuts], (1.0,leave)]
                    for (t1,n1),(t2,n2) in zip(spans,spans[1:]):
                        emit(n1, n2, 'rigid', pipe, branch_name, source, selected, source_type=kind,
                             weight_kg=weight * (t2-t1), split_by_surface_connection=bool(cuts),
                             weight_source='e3d_upstream' if part.get('weight_kg') is not None else 'trial_default',
                             weight_assumed=weight == 0, weight_state='provided' if weight > 0 else 'missing',
                             component_role='physical', construction_element=weight == 0)
                elif kind == 'CLOS':
                    emit(arrive, leave, 'rigid', pipe, branch_name, source, selected, source_type=kind, weight_kg=0.0)
                    missing.append({'source': source, 'field': 'closure_weight_kg', 'value': 0, 'missing': True,
                                    'source_kind': 'default', 'reason': '封头零长点保留为端部标记，重量待提供。'})
                else:
                    raise ValueError(f'未映射上游管件类型{kind}：{source}')
                current = leave
            current_section = section(pipe, part, 'l', bore=_number(part.get('lbore')) or selected['nominal_bore_mm'])
            physical_zero = math.dist(_point(part['arrive_mm']), _point(part['leave_mm'])) <= 0.05
            mapping.append({'source': source, 'source_type': kind, 'operation': 'component_to_stress_model',
                            'elements': [e['id'] for e in elements[before:]], 'end_node': current,
                            'zero_length_marker': physical_zero})
        emit(current, end, 'pipe', pipe, branch_name, branch_name + ':tail_tube', current_section, source_type='TUBE')
    if not elements:
        raise ValueError('上游回读没有非零长度的管道/管件，不能建立应力模型。')

    # 分支到分支的连接只由明确HREF/TREF建立；不使用全局坐标接近的自动焊接。
    for branch_name, branch in branches.items():
        for side, key in (('head', 'href'), ('tail', 'tref')):
            reference = branch.get(key)
            if reference in branches:
                own = endpoint_nodes[(branch_name, side)]
                candidates = [(s, endpoint_nodes[(reference, s)]) for s in ('head', 'tail')]
                target_side, target = min(candidates, key=lambda x: math.dist(node_records[own]['xyz_mm'], node_records[x[1]]['xyz_mm']))
                merge(own, target, branch_name + ':' + side)
                mapping.append({'source': branch_name, 'operation': 'explicit_branch_reference', 'side': side,
                                'reference': reference, 'target_side': target_side})

    for model in raw['pipes']:
        condition = raw['model_conditions'].get(model['pipe'], {})
        for interface in condition.get('boundary_interfaces', []):
            refs = [(name, side) for name,b in branches.items() for side,key in (('head','href'),('tail','tref')) if b.get(key) == interface['name']]
            for branch_name, side in refs:
                boundary_nodes.append({'node': endpoint_nodes[(branch_name, side)], 'pipe': model['pipe'],
                                       'branch': branch_name, 'side': side, **deepcopy(interface), 'is_analysis_restraint': False})

    node_map = {old: find(old) for old in node_records}
    canonical = {n: deepcopy(record) for n,record in node_records.items() if find(n) == n}
    for old, target in node_map.items():
        canonical[target]['sources'] = sorted(set(canonical[target]['sources'] + node_records[old]['sources']))
    for e in elements:
        e['n1'], e['n2'] = node_map[e['n1']], node_map[e['n2']]
        if e['n1'] == e['n2']:
            raise ValueError('参照合并后出现零长单元。')
        delta = [b-a for a,b in zip(canonical[e['n1']]['xyz_mm'],canonical[e['n2']]['xyz_mm'])]
        e['dx'], e['dy'], e['dz'] = delta
    for entry in tees + boundary_nodes:
        entry['node'] = node_map[entry['node']]
    for entry in branch_records:
        for key in ('head_node', 'tail_node'):
            entry[key] = node_map[entry[key]]
    for entry in mapping:
        if 'end_node' in entry:
            entry['end_node'] = node_map[entry['end_node']]

    adjacency = defaultdict(set)
    for e in elements:
        adjacency[e['n1']].add(e['n2']); adjacency[e['n2']].add(e['n1'])
    groups, visited = [], set()
    for n in canonical:
        if n in visited or n not in adjacency:
            continue
        group, queue = [], [n]
        visited.add(n)
        for item in queue:
            group.append(item)
            for other in sorted(adjacency[item]):
                if other not in visited:
                    visited.add(other); queue.append(other)
        groups.append(sorted(group))
    active = {n:record for n,record in canonical.items() if n in adjacency}
    # 同一截面会在到达/离开和尾管处理中使用多次，只报告同源同字段一次缺项。
    def unique(items):
        output, seen = [], set()
        for item in items:
            fingerprint = json.dumps(item, ensure_ascii=False, sort_keys=True)
            if fingerprint not in seen:
                seen.add(fingerprint); output.append(item)
        return output
    warnings, missing = unique(warnings), unique(missing)
    return {'name': raw['name'], 'source': raw['source'], 'sha256': raw['sha256'], 'units': 'mm',
            'axis_mapping': raw['axis_mapping'], 'elements': elements, 'nodes': list(active.values()),
            'tees': tees, 'restraints': [], 'boundary_nodes': boundary_nodes, 'branches': branch_records,
            'warnings': warnings, 'missing_fields': missing, 'mapping': mapping,
            'connected_components': groups, 'statistics': {**raw['statistics'], 'stress_elements': len(elements),
                'stress_nodes': len(active), 'stress_element_types': dict(Counter(e['kind'] for e in elements)),
                'connected_components': len(groups), 'external_interfaces': len(boundary_nodes)},
            'source_model': raw, 'engineering_ready': False}
