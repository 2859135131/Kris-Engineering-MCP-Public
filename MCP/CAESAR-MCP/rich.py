"""完整管系入口：上游交换、条件合并、连接卡片及版本归档。"""

from collections import defaultdict, deque
from copy import deepcopy
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
from uuid import uuid4

import adapter
import cii_v2
import conditions
import upstream
import job_store
from network_checks import check_model


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def inspect_source(source):
    raw = upstream.load_e3d_report(source)
    return {'source': raw['source'], 'sha256': raw['sha256'], 'statistics': raw['statistics'],
            'branches': [{'pipe': p['pipe'], 'name': b['name'], 'temperature': b.get('temperature'),
                          'pressure': b.get('pressure'), 'matref': b.get('matref'), 'pspec': b.get('pspec')}
                         for p in raw['pipes'] for b in p['branches']],
            'note': '上游原始温压已列出；0是显式值，是否占位需工程确认。'}


def scoped_overrides(overrides, pipe, branch):
    overrides = overrides or {}
    scoped = {'defaults', 'pipes', 'branches'}
    if not scoped.intersection(overrides):
        return overrides
    if set(overrides) - scoped:
        raise ValueError('分层覆盖只接受defaults、pipes和branches。')
    for key in scoped:
        if key in overrides and not isinstance(overrides[key], dict):
            raise ValueError(f'{key}必须是对象。')
    return {**overrides.get('defaults', {}), **overrides.get('pipes', {}).get(pipe, {}),
            **overrides.get('branches', {}).get(branch, {})}


def resolve_network(raw, overrides=None, installer_config=None):
    resolved = {}
    for pipe in raw['pipes']:
        for branch in pipe['branches']:
            attrs = {**pipe.get('pipe_attributes', {}), **{k: v for k, v in branch.items() if k != 'components'},
                     'pipe': pipe['pipe'], 'branch': branch['name'], 'pipe_name': pipe['pipe']}
            resolved[branch['name']] = conditions.resolve_conditions(attrs,
                scoped_overrides(overrides, pipe['pipe'], branch['name']), installer_config)
    return resolved


def choose_restraints(model, supplied=None, installer_settings=None):
    """边界未提供时明示假定设备接口固定，给每个尚无锚固分量补一个固定点。"""
    settings = installer_settings or {}
    nodes = {int(n['id']): n for n in model['nodes']}
    from_config = supplied is None and bool(settings.get('restraints'))
    if supplied is None and settings.get('restraints'):
        supplied = settings['restraints']
    if supplied is not None:
        result = deepcopy(supplied)
        if not isinstance(result, list):
            raise ValueError('restraints必须是约束列表。')
        for r in result:
            if not isinstance(r, dict) or type(r.get('node')) is not int or r['node'] not in nodes:
                raise ValueError('约束节点不在当前模型中。')
            r.setdefault('source', 'installer_config' if from_config else 'call_override')
            r.setdefault('assumed', from_config and not settings.get('confirmed', False))
            if r['assumed']:
                r.setdefault('reason', '安装者提供的边界尚未确认，保留为试算假设。')
        missing = [{'source': r.get('tag'), 'field': 'restraint', 'value': r, 'missing': True,
                    'reason': r.get('reason', '继承的试算边界尚未确认。')} for r in result if r['assumed']]
        missing.append({'source': model['name'], 'field': 'supports_and_nozzle_limits', 'value': None, 'missing': True,
                        'reason': '约束列表已接收；完整支吊架覆盖、设备接管刚度和允许荷载仍须工程确认。'})
        return result, missing
    policy = settings.get('boundary_policy', 'trial_anchor_interfaces')
    if policy not in ('trial_anchor_interfaces', 'trial_one_anchor_per_component', 'require_explicit'):
        raise ValueError('boundary_policy应为trial_anchor_interfaces、trial_one_anchor_per_component或require_explicit。')
    if policy == 'require_explicit':
        raise ValueError('安装者选择必须显式提供应力约束，当前缺少restraints。')
    result, missing = [], []
    if policy == 'trial_anchor_interfaces':
        for boundary in model.get('boundary_nodes', []):
            node = boundary['node']
            if not any(r['node'] == node for r in result):
                result.append({'node': node, 'type': 'ANC', 'tag': boundary['name'], 'source': 'trial_default',
                               'assumed': True, 'reason': '设备代理仅是几何接口，本次缺少边界条件，试算假定接口固定。'})
    adjacency = defaultdict(set)
    for e in model['elements']:
        adjacency[e['n1']].add(e['n2']); adjacency[e['n2']].add(e['n1'])
    seen = set()
    for start in sorted(adjacency):
        if start in seen:
            continue
        group = {start}; queue = deque([start]); seen.add(start)
        while queue:
            for node in adjacency[queue.popleft()]:
                if node not in seen:
                    seen.add(node); group.add(node); queue.append(node)
        if not any(r['node'] in group and str(r['type']).upper() in ('ANC', 'ANCHOR') for r in result):
            endpoints = [n for n in group if len(adjacency[n]) == 1]
            node = min(endpoints or group)
            result.append({'node': node, 'type': 'ANC', 'tag': 'TRIAL_ANCHOR', 'source': 'trial_default',
                           'assumed': True, 'reason': '此连通分量未提供应力约束，试算固定一个端点以避免刚体运动。'})
    for r in result:
        missing.append({'source': r.get('tag'), 'field': 'restraint', 'value': r, 'missing': True,
                        'reason': r['reason']})
    missing.append({'source': model['name'], 'field': 'supports_and_nozzle_limits', 'value': None, 'missing': True,
                    'reason': '未提供完整支吊架、设备接管刚度、间隙、摩擦及允许荷载；默认固定接口不能代替这些条件。'})
    return result, missing


def _apply_weights(model, weights, confirmed=True):
    for source, value in (weights or {}).items():
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            raise ValueError('component_weights必须按源管件名称填写非负kg数值。')
        matches = [e for e in model['elements'] if e['source'] == source and e['kind'] == 'rigid']
        if not matches:
            raise ValueError(f'重量覆盖未匹配刚性件：{source}')
        _set_source_weight(model, matches, source, value, 'installer_config', not confirmed)


def _set_source_weight(model, matches, source, value, origin, assumed=False, role='physical', reference=None):
    """重量是源组件本体总重；正重、未确认目录重、缺重及构造零重分别记录。"""
    lengths = [math.hypot(e['dx'], e['dy'], e['dz']) for e in matches]
    if sum(lengths) <= 0:
        raise ValueError('零长度刚性件不能按长度分摊总重。')
    if role == 'construction' and value != 0:
        raise ValueError('构造刚性件必须明确为零重量，不能同时提供正本体重量。')
    if isinstance(reference, dict) and reference.get('kind') == 'caesar_catalog_trial':
        origin, assumed = 'caesar_catalog_trial', True
    physical_zero = value == 0 and role != 'construction'
    assumed = bool(assumed) and role != 'construction'
    state = 'intentional_zero' if role == 'construction' else ('missing' if physical_zero else ('assumed' if assumed else 'provided'))
    for e, length in zip(matches, lengths):
        e.update(weight_kg=value * length / sum(lengths), weight_source=origin,
                 weight_assumed=bool(assumed or physical_zero), weight_state=state,
                 component_role=role, construction_element=value == 0)
        if reference is not None:
            e['weight_reference'] = deepcopy(reference)
        else:
            e.pop('weight_reference', None)
    model['missing_fields'] = [m for m in model['missing_fields'] if not (
        m.get('source') == source and m.get('field') in ('weight_kg', 'unconfirmed_zero_weight', 'closure_weight_kg'))]
    if physical_zero or assumed:
        model['missing_fields'].append({'source': source, 'field': 'unconfirmed_zero_weight' if physical_zero else 'weight_kg',
            'value': value, 'missing': True, 'source_kind': origin,
            'reason': ('物理管件重量为0，原生按构造刚性件处理，不附加介质、保温、护层和内衬重量；须补真实重量。' if physical_zero
                       else '本体重量采用未确认的安装者/目录试算值，仍须用项目或厂家资料确认。'),
            **({'reference': deepcopy(reference)} if reference is not None else {})})


def _apply_component_overrides(model, overrides):
    """按源管件覆盖辅助卡；拆分刚性段的总重按长度分配，不修改连接坐标。"""
    if overrides is None:
        return
    if not isinstance(overrides, dict):
        raise ValueError('component_overrides必须为源管件名称到字段对象的映射。')
    allowed = {'rigid': {'weight_kg', 'rigid_type', 'weight_assumed', 'weight_reference', 'component_role'}, 'bend': {'bend_radius_mm'},
               'reducer': {'second_diameter_mm', 'second_thickness_mm', 'reducer_alpha_deg'},
               'tee': {'tee_type', 'sif_in_plane', 'sif_out_plane', 'pad_thickness_mm',
                       'fitting_outer_radius_mm', 'crotch_radius_mm'}}
    for source, fields in overrides.items():
        if not isinstance(source, str) or not source.strip() or not isinstance(fields, dict) or not fields:
            raise ValueError('每个管件覆盖必须为非空字段对象。')
        elements = [e for e in model['elements'] if e['source'] == source]
        tees = [t for t in model['tees'] if t['source'] == source]
        targets = tees or elements
        kinds = {'tee'} if tees else {e['kind'] for e in elements}
        if len(kinds) != 1 or not targets:
            raise ValueError(f'覆盖未匹配唯一辅助卡类型：{source}')
        kind = next(iter(kinds))
        if kind not in allowed or set(fields) - allowed[kind]:
            raise ValueError(f'{source}的{kind}卡不接受字段：{sorted(set(fields)-allowed.get(kind,set()))}')
        for key, value in fields.items():
            if key == 'component_role':
                if value not in ('physical', 'construction'):
                    raise ValueError('component_role只能为physical或construction。')
                continue
            if key == 'weight_assumed':
                if type(value) is not bool:
                    raise ValueError('weight_assumed必须为布尔值。')
                continue
            if key == 'weight_reference':
                if (not isinstance(value, dict) or not value or len(json.dumps(value, ensure_ascii=False, allow_nan=False)) > 16384):
                    raise ValueError('重量依据必须为16KiB内的非空JSON对象。')
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f'{source}.{key}必须为有限数值。')
            if key in ('rigid_type', 'tee_type'):
                limits = (0, 4) if key == 'rigid_type' else (1, 17)
                if type(value) is not int or not limits[0] <= value <= limits[1]:
                    raise ValueError(f'{key}必须为{limits[0]}..{limits[1]}的整数。')
            elif value < 0 or (key in ('bend_radius_mm', 'second_diameter_mm', 'second_thickness_mm') and value == 0):
                raise ValueError(f'{key}不能为负，半径及截面必须大于0。')
            elif key.startswith('sif_') and value < 1:
                raise ValueError('显式SIF必须不小于1。')
            elif key == 'reducer_alpha_deg' and value > 90:
                raise ValueError('异径锥角必须为0..90度。')
        lengths = [math.hypot(e['dx'], e['dy'], e['dz']) for e in targets] if kind == 'rigid' else []
        if 'weight_kg' in fields and sum(lengths) <= 0:
            raise ValueError('零长度刚性件不能按长度分摊总重。')
        if (kind == 'rigid' and fields.get('component_role', targets[0].get('component_role', 'physical')) == 'construction'
                and fields.get('weight_kg', sum(e.get('weight_kg', 0) for e in targets)) != 0):
            raise ValueError('构造刚性件必须明确为零重量，不能同时提供正本体重量。')
        for i, target in enumerate(targets):
            for key, value in fields.items():
                target['type' if key == 'tee_type' else key] = (value * lengths[i] / sum(lengths)
                                                               if key == 'weight_kg' else deepcopy(value))
            target['component_override_fields'] = sorted(fields)
            target['component_override_source'] = 'call_override'
        model['missing_fields'] = [m for m in model['missing_fields'] if not (
            m.get('source') == source and m.get('field') in set(fields) | ({'tee_code_type'} if 'tee_type' in fields else set()))]
        if kind == 'rigid' and set(fields).intersection({'weight_kg','weight_assumed','weight_reference','component_role'}):
            total_weight = fields.get('weight_kg', sum(e.get('weight_kg', 0) for e in targets))
            _set_source_weight(model, targets, source, total_weight, 'call_override',
                fields.get('weight_assumed', False if 'weight_kg' in fields else targets[0].get('weight_assumed', False)),
                fields.get('component_role', targets[0].get('component_role', 'physical')),
                fields.get('weight_reference') if 'weight_kg' in fields else fields.get('weight_reference', targets[0].get('weight_reference')))
        if 'tee_type' in fields and not any(m.get('source') == source and m.get('field') == 'tee_flexibility_sif_review'
                                            for m in model['missing_fields']):
            model['missing_fields'].append({'source': source, 'field': 'tee_flexibility_sif_review',
                'value': None, 'missing': True, 'source_kind': 'engineering_review',
                'reason': '交点类型已显式指定；SIF和柔性仍须结合目录、连接结构及所用规范核查，指定类型不等于这些审查已完成。'})


def prepare_network(source, overrides=None, installer_config=None, section_overrides=None, restraints=None, task_name=None, parent_job=None, component_overrides=None):
    raw = upstream.load_e3d_report(source)
    resolved = resolve_network(raw, overrides, installer_config)
    settings = next(iter(resolved.values()))['installer_settings']
    sections = deepcopy(settings.get('sections', {}))
    sections.update(section_overrides or {})
    model = upstream.build_stress_geometry(source, sections)
    _apply_weights(model, settings.get('component_weights'), settings.get('confirmed', False))
    _apply_component_overrides(model, component_overrides)
    for e in model['elements']:
        for field, origin in e.get('section_sources', {}).items():
            if origin == '调用方截面覆盖':
                e['section_sources'][field] = '截面覆盖（调用参数或安装者设置）'
                # 来源混合时保守标记，避免未确认安装者设置被当作工程事实。
                if settings.get('sections') and not settings.get('confirmed', False):
                    model['missing_fields'].append({'source': e['source'], 'field': field, 'value': e[field], 'missing': True,
                                                   'source_kind': 'installer_config', 'reason': '截面映射含未确认安装者设置，需核对本单元截面。'})
    chosen, boundary_missing = choose_restraints(model, restraints, settings)
    model['restraints'] = chosen
    model['missing_fields'].extend(boundary_missing)
    static_check = check_model(model, resolved, chosen)
    cii = cii_v2.write_cii(model, resolved, chosen)
    description = cii_v2.describe_mapping(model, resolved, chosen)
    task = job_store.allocate_revision(adapter.ROOT, task_name or raw['name'], parent_job)
    job = Path(task['job'])
    config_source = Path(settings['config_path'])
    if config_source.is_file():
        (job / 'installer-config-snapshot.json').write_bytes(config_source.read_bytes())
    bundle = {'schema': 'e3d-stress-bundle/1', 'name': raw['name'], 'units': 'mm', 'axis_order': ['E','N','U'],
              'models': raw['pipes'], 'model_conditions': raw['model_conditions'], 'original_source': raw['source']}
    dump(job / 'upstream.json', bundle)
    dump(job / 'model.json', model)
    (job / 'model.cii').write_bytes(cii.encode('ascii'))
    missing_conditions = [{'branch': name, 'field': field, **payload['provenance'][field]}
                          for name, payload in resolved.items() for field in payload['missing_fields']]
    payload = {'schema': 'caesar-network/2', **{k:v for k,v in task.items() if k != 'job'},
               'name': model['name'], 'source': raw['source'], 'sha256': raw['sha256'],
               'source_model': model, 'conditions': resolved, 'missing_conditions': missing_conditions,
               'installer_settings': settings, 'restraints': chosen, 'card_mapping': description,
               'static_check': static_check,
               'native_import_verified': False, 'ready_for_engineering_use': False, 'demo': True,
               'overrides': overrides or {}, 'section_overrides': sections, 'component_overrides': component_overrides or {},
               'load_cases_to_run': ['W+T1+P1 (OPE)', 'W+P1 (SUS)', 'L1-L2 (EXP)'],
               'notes': ['全部默认条件必须经工程确认。', '真实温度写入卡片，热膨胀由原生材料库曲线计算，独立alpha未覆盖库曲线。',
                         '零重量刚性件可能同时忽略介质和保温重量，不能据此判工程应力合格。']}
    dump(job / 'cards.json', payload)
    from network_report import write_network_report
    report = write_network_report(job)
    if static_check['summary']['static_valid']:
        job_store.activate_revision(job, report)
    return {**task, 'native_file': str(job / 'model.cii'), 'report': report,
            'status': 'network_cards_prepared' if static_check['summary']['static_valid'] else 'static_validation_failed', 'statistics': model['statistics'],
            'elements': len(model['elements']), 'connected_components': len(model['connected_components']),
            'missing_conditions': len(missing_conditions), 'missing_geometry_fields': len(model['missing_fields']),
            'ready_for_engineering_use': False}


def update_network(job, overrides=None, installer_config=None, section_overrides=None, restraints=None, component_overrides=None):
    path = adapter.job_path(job)
    original = json.loads((path / 'cards.json').read_text(encoding='utf-8'))
    if original.get('schema') != 'caesar-network/2':
        raise ValueError('该任务不是复杂管系任务；旧TXT任务使用原条件更新工具。')
    if original.get('document_input') is True:
        raise ValueError('该任务来自TXT/PDF，请用caesar_create_from_document并指定同一task_name和条件/单元覆盖创建新修订。')
    old = original.get('overrides', {})
    if overrides and any(k in overrides for k in ('defaults','pipes','branches')):
        merged = deepcopy(old) if any(k in old for k in ('defaults','pipes','branches')) else {'defaults': old}
        for key, values in overrides.items():
            if key == 'defaults':
                merged.setdefault(key, {}).update(values)
            else:
                for scope, data in values.items():
                    merged.setdefault(key, {}).setdefault(scope, {}).update(data)
    elif any(k in old for k in ('defaults','pipes','branches')):
        merged = deepcopy(old); merged.setdefault('defaults', {}).update(overrides or {})
    else:
        merged = {**old, **(overrides or {})}
    # 修改温压时保留原任务使用的安装者设置，避免悄然回到另一份全局配置。
    snapshot = path / 'installer-config-snapshot.json'
    config_path = installer_config if installer_config is not None else (str(snapshot) if snapshot.is_file() else original.get('installer_settings', {}).get('config_path'))
    if config_path and not Path(config_path).is_file():
        config_path = None
    task = job_store.identify_task(path)
    if component_overrides is not None:
        if not isinstance(component_overrides, dict):
            raise ValueError('component_overrides必须为对象。')
        for source_name, fields in component_overrides.items():
            if not isinstance(source_name, str) or not source_name.strip() or not isinstance(fields, dict) or not fields:
                raise ValueError('管件覆盖必须含非空源名称及非空字段对象。')
    components = deepcopy(original.get('component_overrides', {}))
    for source_name, fields in (component_overrides or {}).items():
        if 'weight_kg' in fields and 'weight_reference' not in fields:
            components.setdefault(source_name, {}).pop('weight_reference', None)
            if 'weight_assumed' not in fields:
                components[source_name].pop('weight_assumed', None)
        components.setdefault(source_name, {}).update(fields)
    result = prepare_network(str(path / 'upstream.json'), merged, config_path,
        section_overrides if section_overrides is not None else original.get('section_overrides'),
        restraints if restraints is not None else original['restraints'],
        task_name=original.get('task_name') or (task['task_name'] if task else original['name']), parent_job=str(path),
        component_overrides=components)
    dump(Path(result['job']) / 'revision.json', {'parent_job': str(path), 'overrides': overrides})
    result['parent_job'] = str(path)
    return result


def configure_installer(settings):
    """先验证完整配置，再原子替换本机config.json；不把配置提交到Git。"""
    temp = adapter.ROOT / ('config-' + uuid4().hex[:8] + '.json')
    try:
        dump(temp, settings)
        resolved = conditions.resolve_conditions({}, installer_config=str(temp))
        destination = adapter.ROOT / 'config.json'
        if destination.exists():
            archive = adapter.ROOT / 'runs' / ('config-backup-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f') + '.json')
            archive.parent.mkdir(exist_ok=True)
            archive.write_bytes(destination.read_bytes())
        temp.replace(destination)
    finally:
        if temp.exists():
            temp.unlink()
    return {'config': str(destination), 'confirmed': resolved['installer_config']['confirmed'],
            'note': '本机安装者设置已保存；E3D已给出的温压优先于全局安装默认，调用覆盖值优先。'}
