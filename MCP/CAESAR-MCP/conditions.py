"""汇总上游E3D、安装者配置和试算默认条件，并逐字段记录来源。"""

from __future__ import annotations

import json
import math
from pathlib import Path
import re
from typing import Any

ROOT = Path(__file__).resolve().parent

# 这些值只服务于缺少工程资料时的链路试算，不能当作识别出的设计条件。
TRIAL_DEFAULTS: dict[str, Any] = {
    'material_description': '试算碳钢（材料牌号与温度相关性能未确认）',
    'elastic_modulus_mpa': 200000.0,
    'poisson_ratio': 0.3,
    'pipe_density_kg_m3': 7850.0,
    'fluid_density_kg_m3': 1000.0,
    'temperature_c': 20.0,
    'ambient_c': 20.0,
    'pressure_mpa': 1.0,
    'allowable_mpa': 138.0,
    'yield_mpa': 240.0,
    'insulation_mm': 0.0,
    'insulation_density_kg_m3': 0.0,
    'corrosion_mm': 0.0,
    'mill_tolerance_percent': 12.5,
    'thermal_expansion_per_c': 12e-6,
    'material_id': 1,
    'code_id': 3,
}

ALIASES = {
    'material_description': ('material_description', 'material_name', 'material', 'matref'),
    'elastic_modulus_mpa': ('elastic_modulus_mpa', 'elastic_modulus', 'youngs_modulus', 'young_modulus'),
    'poisson_ratio': ('poisson_ratio', 'poisson', 'nu'),
    'pipe_density_kg_m3': ('pipe_density_kg_m3', 'pipe_density', 'material_density'),
    'fluid_density_kg_m3': ('fluid_density_kg_m3', 'fluid_density', 'medium_density'),
    'temperature_c': ('temperature_c', 'temperature', 'operating_temperature', 'temp'),
    'ambient_c': ('ambient_c', 'ambient', 'ambient_temperature', 'installation_temperature'),
    'pressure_mpa': ('pressure_mpa', 'pressure', 'operating_pressure', 'pres'),
    'allowable_mpa': ('allowable_mpa', 'allowable_stress', 'allowable'),
    'yield_mpa': ('yield_mpa', 'yield_strength', 'yield_stress'),
    'insulation_mm': ('insulation_mm', 'insulation_thickness', 'insulation'),
    'insulation_density_kg_m3': ('insulation_density_kg_m3', 'insulation_density'),
    'corrosion_mm': ('corrosion_mm', 'corrosion_allowance', 'corrosion'),
    'mill_tolerance_percent': ('mill_tolerance_percent', 'mill_tolerance', 'negative_mill_tolerance'),
    'thermal_expansion_per_c': ('thermal_expansion_per_c', 'thermal_expansion', 'alpha_per_c', 'alpha'),
    'material_id': ('material_id', 'caesar_material_id'),
    'code_id': ('code_id', 'caesar_code_id', 'piping_code'),
    'anchor_node': ('anchor_node',),
}

# 可选卡片不加入TRIAL_DEFAULTS；未请求的附加工况保持未请求。
CASE_ARRAY_FIELDS = {
    'temperature_cases_c': 'temperature_c',
    'pressure_cases_mpa': 'pressure_mpa',
    'hot_elastic_modulus_mpa': 'elastic_modulus_mpa',
    'hot_allowable_mpa': 'allowable_mpa',
    'stress_range_reduction_factors': 'stress_range_reduction_factor',
}
OPTIONAL_FIELDS = (*CASE_ARRAY_FIELDS, 'weld_joint_efficiency', 'weld_strength_reduction_factor',
                   'positive_mill_tolerance_percent', 'hydrotest_pressure_mpa', 'seam_welded',
                   'cladding_thickness_mm', 'cladding_density_kg_m3',
                   'insulation_cladding_weight_n_per_m', 'refractory_thickness_mm', 'refractory_density_kg_m3')
ALIASES.update({field: (field,) for field in OPTIONAL_FIELDS})
PRESSURE_FIELDS = {'pressure_mpa', 'elastic_modulus_mpa', 'allowable_mpa', 'yield_mpa', 'hydrotest_pressure_mpa'}
DENSITY_FIELDS = {'pipe_density_kg_m3', 'fluid_density_kg_m3', 'insulation_density_kg_m3',
                  'cladding_density_kg_m3', 'refractory_density_kg_m3'}
LENGTH_FIELDS = {'insulation_mm', 'corrosion_mm', 'cladding_thickness_mm', 'refractory_thickness_mm'}
RATIO_FIELDS = {'weld_joint_efficiency', 'weld_strength_reduction_factor', 'stress_range_reduction_factor'}
PERCENT_FIELDS = {'mill_tolerance_percent', 'positive_mill_tolerance_percent'}
MISSING_WORDS = {'', 'nulref', 'null', 'none', 'unset', 'unassigned', 'unknown', 'n/a', 'na', '-'}
QUANTITY = re.compile(r'^([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*(.*?)$')
INSTALLER_SETTINGS = {'sections': dict, 'restraints': list, 'boundary_policy': str,
                      'component_weights': dict, 'analysis': dict}


def _key(value: str) -> str:
    return str(value).strip().lstrip(':').lower().replace('-', '_').replace(' ', '_')


def _missing(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip().lower() in MISSING_WORDS
    if isinstance(value, dict) and 'value' in value:
        return _missing(value['value'])
    return False


def _unit(value: str) -> str:
    return (value.strip().lower().replace('°', 'deg').replace('³', '3')
            .replace('−', '-').replace('^', '').replace(' ', ''))


def _lookup(mapping: dict, path: str):
    """按安装者指定的属性路径查找，不执行表达式或文档内容。"""
    current: Any = mapping
    for segment in path.split('.'):
        if not isinstance(current, dict):
            return None
        found = next((v for k, v in current.items() if _key(k) == _key(segment)), None)
        if found is None:
            return None
        current = found
    return current


def _layers(upstream: dict):
    # 不递归遍历branches，避免把另一分支的压力/温度误用于当前分支。
    for label in ('cards', 'conditions', 'engineering', 'attributes', 'branch_attributes', 'pipe_attributes'):
        if isinstance(upstream.get(label), dict):
            yield label, upstream[label]
    yield '', upstream


def _field_value(data: dict, field: str, attribute_map: dict | None = None):
    if attribute_map and field in attribute_map:
        path = attribute_map[field]
        value = _lookup(data, path)
        if not _missing(value):
            return value, path
    # 规范字段优先于单位不明确的同义字段；0不属于缺失值。
    aliases = ALIASES[field]
    for alias in aliases:
        for label, layer in _layers(data):
            for name, value in layer.items():
                if _key(name) == alias and not _missing(value):
                    return value, '.'.join(filter(None, (label, str(name))))
    return None, None


def _number_and_unit(raw: Any, field: str, attribute: str):
    unit = ''
    if isinstance(raw, dict):
        if 'value' not in raw:
            raise ValueError(f'{field} 需要数值或包含value/unit的对象。')
        value = raw['value']
        unit = _unit(str(raw.get('unit') or ''))
    else:
        value = raw
    if isinstance(value, bool):
        raise ValueError(f'{field} 不能使用布尔值。')
    if isinstance(value, (int, float)):
        try:
            number = float(value)
        except OverflowError as exc:
            raise ValueError(f'{field} 必须为有限数值。') from exc
    elif isinstance(value, str) and (match := QUANTITY.fullmatch(value.strip())):
        number = float(match.group(1))
        inline_unit = _unit(match.group(2))
        if unit and inline_unit:
            raise ValueError(f'{field} 同时给出行内单位和unit，请只保留一种。')
        unit = unit or inline_unit
    else:
        raise ValueError(f'{field} 的数值或单位无法识别：{str(value)[:80]}')
    if not math.isfinite(number):
        raise ValueError(f'{field} 必须为有限数值。')
    if not unit:
        # _mpa/_c等规范字段自身说明了单位；E3D generic pressure/temp则必须带单位。
        canonical_attribute = _key(attribute.rsplit('.', 1)[-1])
        if canonical_attribute != field and field not in ({'poisson_ratio', 'material_id', 'code_id', 'anchor_node'} | PERCENT_FIELDS | RATIO_FIELDS):
            raise ValueError(f'{field} 的上游属性 {attribute} 缺少明确单位。')
    return number, unit


def _parse(raw: Any, field: str, attribute: str):
    if field in CASE_ARRAY_FIELDS:
        unit = ''
        if isinstance(raw, dict):
            unit = raw.get('unit') or ''
            raw = raw.get('value')
        if not isinstance(raw, list) or not 1 <= len(raw) <= 9:
            raise ValueError(f'{field} 必须为长度1..9的列表；None表示本槽未请求。')
        scalar_field = CASE_ARRAY_FIELDS[field]
        canonical_attribute = _key(attribute.rsplit('.', 1)[-1]) == field
        result = []
        for i, item in enumerate(raw):
            if item is None:
                result.append(None)
                continue
            if unit:
                if isinstance(item, dict):
                    raise ValueError(f'{field}[{i}] 不得同时使用列表单位和槽位单位。')
                item = {'value': item, 'unit': unit}
            # 规范数组字段已声明单位；自定义上游路径仍必须显式提供单位。
            result.append(_parse(item, scalar_field, scalar_field if canonical_attribute else attribute))
        return result
    if field == 'seam_welded':
        if isinstance(raw, dict):
            if raw.get('unit'):
                raise ValueError('seam_welded 不接受单位。')
            raw = raw.get('value')
        if type(raw) is not bool:
            raise ValueError('seam_welded 必须为布尔值。')
        return raw
    if field == 'material_description':
        if isinstance(raw, dict):
            raw = raw.get('value')
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError('material_description 必须为非空说明或材料引用。')
        return raw.strip()
    if field == 'code_id' and isinstance(raw, str) and raw.strip().upper() in ('B31.3', 'ASME B31.3'):
        return 3
    number, unit = _number_and_unit(raw, field, attribute)
    if field in PRESSURE_FIELDS:
        factors = {'': 1, 'mpa': 1, 'gpa': 1000, 'kpa': .001, 'pa': 1e-6,
                   'pascal': 1e-6, 'pascals': 1e-6, 'bar': .1, 'mbar': .0001,
                   'psi': .006894757293168, 'ksi': 6.894757293168}
        if unit not in factors:
            raise ValueError(f'{field} 不支持单位 {unit}。')
        value = number * factors[unit]
    elif field in ('temperature_c', 'ambient_c'):
        if unit in ('', 'c', 'degc', 'celsius'):
            value = number
        elif unit in ('f', 'degf', 'fahrenheit'):
            value = (number - 32) / 1.8
        elif unit in ('k', 'kelvin'):
            value = number - 273.15
        else:
            raise ValueError(f'{field} 不支持单位 {unit}。')
    elif field in DENSITY_FIELDS:
        factors = {'': 1, 'kg/m3': 1, 'kgm-3': 1, 'g/cm3': 1000, 'g/cc': 1000,
                   'lb/in3': 27679.9047102, 'lbm/in3': 27679.9047102, 'lb/ft3': 16.018463374}
        if unit not in factors:
            raise ValueError(f'{field} 不支持单位 {unit}。')
        value = number * factors[unit]
    elif field in LENGTH_FIELDS:
        factors = {'': 1, 'mm': 1, 'cm': 10, 'm': 1000, 'in': 25.4, 'in.': 25.4, 'inch': 25.4, 'ft': 304.8}
        if unit not in factors:
            raise ValueError(f'{field} 不支持单位 {unit}。')
        value = number * factors[unit]
    elif field == 'thermal_expansion_per_c':
        factors = {'': 1, '1/c': 1, '/c': 1, '1/degc': 1, '/degc': 1, '1/k': 1, '/k': 1,
                   '1/f': 1.8, '/f': 1.8, '1/degf': 1.8, 'um/m/k': 1e-6, 'µm/m/k': 1e-6}
        if unit not in factors:
            raise ValueError(f'{field} 不支持单位 {unit}。')
        value = number * factors[unit]
    elif field == 'poisson_ratio' or field in RATIO_FIELDS:
        if unit not in ('', '%', 'percent'):
            raise ValueError(f'{field} 不支持单位 {unit}。')
        value = number / 100 if unit else number
    elif field in PERCENT_FIELDS:
        if unit not in ('', '%', 'percent'):
            raise ValueError(f'{field} 不支持单位 {unit}。')
        value = number
    elif field == 'insulation_cladding_weight_n_per_m':
        factors = {'': 1, 'n/m': 1, 'kn/m': 1000, 'n/mm': 1000, 'n/cm': 100,
                   'lb/in': 175.126835246476, 'lbf/in': 175.126835246476,
                   'lb/ft': 14.5939029372063, 'lbf/ft': 14.5939029372063}
        if unit not in factors:
            raise ValueError(f'{field} 不支持单位 {unit}；请提供重量/长度而非质量/长度。')
        value = number * factors[unit]
    else:
        if unit or number != int(number):
            raise ValueError(f'{field} 必须是无单位整数。')
        value = int(number)
    _validate(value, field)
    return value


def _validate(value: Any, field: str):
    if not math.isfinite(value):
        raise ValueError(f'{field} 必须为有限数值。')
    if field in ('temperature_c', 'ambient_c') and value <= -273.15:
        raise ValueError(f'{field} 必须高于绝对零度。')
    native_value = value
    if field in ('temperature_c', 'ambient_c'):
        native_value = value * 1.8 + 32
    elif field in PRESSURE_FIELDS:
        native_value = value * 145.03773773
    if not math.isfinite(native_value) or abs(native_value) > 3.4028234663852886e38:
        raise ValueError(f'{field} 换算后超出2019原生单精度卡片范围。')
    if field in ('temperature_c', 'ambient_c') and abs(value * 1.8 + 32) < .05:
        raise ValueError(f'{field} 接近0°F，原生接口可能将其解释为热应变或空值。')
    if field == 'poisson_ratio' and not 0 < value < .5:
        raise ValueError('poisson_ratio 必须介于0和0.5之间。')
    if field == 'mill_tolerance_percent' and not 0 < value < 100:
        raise ValueError('mill_tolerance_percent 当前适配范围为大于0、小于100；0可能被原生接口解释为空值。')
    if field == 'positive_mill_tolerance_percent' and not 0 <= value < 100:
        raise ValueError('positive_mill_tolerance_percent 必须大于等于0、小于100。')
    if field in RATIO_FIELDS and not 0 < value <= 1:
        raise ValueError(f'{field} 当前支持大于0、不大于1的因子；循环次数及放宽至1.2的原生开关尚未适配。')
    positive = {'elastic_modulus_mpa', 'pipe_density_kg_m3', 'allowable_mpa', 'yield_mpa', 'material_id', 'code_id', 'anchor_node'}
    nonnegative = ({'pressure_mpa', 'hydrotest_pressure_mpa', 'fluid_density_kg_m3',
                    'thermal_expansion_per_c', 'insulation_cladding_weight_n_per_m'} | LENGTH_FIELDS | DENSITY_FIELDS)
    if field in positive and value <= 0:
        raise ValueError(f'{field} 必须大于0。')
    if field in nonnegative and value < 0:
        raise ValueError(f'{field} 不得为负数。')


def _no_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'安装者配置出现重复字段：{key}')
        result[key] = value
    return result


def _pipe_name(upstream):
    for path in ('pipe_name', 'pipe', 'pipe_attributes.name', 'name'):
        value = _lookup(upstream, path)
        if isinstance(value, str) and not _missing(value):
            return value
    return None


def _validate_settings(settings, label):
    if not isinstance(settings, dict):
        raise ValueError(f'{label} 必须为字段对象。')
    unknown = set(settings) - set(ALIASES)
    if unknown:
        raise ValueError(f'{label} 包含未知条件字段：{sorted(unknown)}')


def _json_settings(value, path):
    """附属设置只作为数据传递，拒绝非有限值及不属于JSON的数据类型。"""
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f'{path} 包含非有限值。')
        return
    if isinstance(value, list):
        for i, item in enumerate(value):
            _json_settings(item, f'{path}[{i}]')
        return
    if isinstance(value, dict) and all(isinstance(k, str) for k in value):
        for key, item in value.items():
            _json_settings(item, f'{path}.{key}')
        return
    raise ValueError(f'{path} 必须只包含JSON基本数据类型。')


def resolve_conditions(upstream: dict, overrides: dict | None = None, installer_config: str | None = None) -> dict:
    """覆盖值 > E3D属性 > 安装者管线设置 > 安装者全局设置 > 试算默认。"""
    if not isinstance(upstream, dict):
        raise ValueError('upstream 必须为当前管线/分支的属性对象。')
    overrides = {} if overrides is None else overrides
    _validate_settings(overrides, 'overrides')
    config_path = Path(installer_config).expanduser().resolve() if installer_config else ROOT / 'config.json'
    config = {}
    warnings = []
    if config_path.exists():
        if config_path.stat().st_size > 1024 * 1024:
            raise ValueError('安装者配置不得大于1MB。')
        config = json.loads(config_path.read_text(encoding='utf-8-sig'), object_pairs_hook=_no_duplicate_keys)
        if not isinstance(config, dict):
            raise ValueError('安装者配置根节点必须为对象。')
        allowed = {'schema_version', 'confirmed', 'example_only', 'source_note', 'defaults', 'pipe_overrides', 'attribute_map'} | set(INSTALLER_SETTINGS)
        if unknown := set(config) - allowed:
            raise ValueError(f'安装者配置包含未知项目：{sorted(unknown)}')
        if type(config.get('confirmed', False)) is not bool:
            raise ValueError('安装者配置confirmed必须为布尔值。')
        if type(config.get('example_only', False)) is not bool:
            raise ValueError('安装者配置example_only必须为布尔值。')
        if config.get('schema_version', 1) != 1:
            raise ValueError('只支持安装者配置schema_version=1。')
        if 'source_note' in config and not isinstance(config['source_note'], str):
            raise ValueError('安装者配置source_note必须为说明文字。')
        for key, expected_type in INSTALLER_SETTINGS.items():
            if key in config:
                if not isinstance(config[key], expected_type):
                    raise ValueError(f'安装者配置{key}需要{expected_type.__name__}类型。')
                _json_settings(config[key], key)
    else:
        warnings.append(f'安装者配置不存在：{config_path}；缺失条件采用带标记的试算默认值。')
    defaults = config.get('defaults', {})
    _validate_settings(defaults, 'defaults')
    pipe_overrides = config.get('pipe_overrides', {})
    if not isinstance(pipe_overrides, dict):
        raise ValueError('pipe_overrides必须为按管线名称组织的对象。')
    for name, settings in pipe_overrides.items():
        _validate_settings(settings, f'pipe_overrides.{name}')
    attribute_map = config.get('attribute_map', {})
    if not isinstance(attribute_map, dict) or any(k not in ALIASES or not isinstance(v, str) or not v for k, v in attribute_map.items()):
        raise ValueError('attribute_map必须将规范字段映射到非空属性路径。')
    pipe_name = _pipe_name(upstream)
    normalized_name = pipe_name.strip('/').upper() if pipe_name else ''
    candidates = [(k, v) for k, v in pipe_overrides.items()
                  if normalized_name == k.strip('/').upper() or normalized_name.startswith(k.strip('/').upper() + '/')]
    selected_pipe, pipe_settings = max(candidates, key=lambda pair: len(pair[0]), default=(None, {}))
    installer_confirmed = config.get('confirmed', False) and not config.get('example_only', False)
    cards, provenance, missing_fields, assumptions = {}, {}, [], []
    for field, trial_value in (*TRIAL_DEFAULTS.items(), *((field, None) for field in OPTIONAL_FIELDS)):
        raw, attribute = _field_value(overrides, field)
        source = 'call_override'
        reason = '调用方明确提供。'
        missing = False
        if _missing(raw):
            raw, attribute = _field_value(upstream, field, attribute_map)
            source = 'e3d_upstream'
            reason = '读取当前上游属性；仍需核对项目资料与属性的完整性。'
        if _missing(raw):
            if field in pipe_settings and not _missing(pipe_settings[field]):
                raw, attribute = pipe_settings[field], field
                source = 'installer_pipe_override'
                reason = f'上游缺少该条件，读取安装者针对 {selected_pipe} 的设置。'
            elif field in defaults and not _missing(defaults[field]):
                raw, attribute = defaults[field], field
                source = 'installer_default'
                reason = '上游缺少该条件，读取安装者全局设置。'
            else:
                if field in OPTIONAL_FIELDS:
                    continue
                raw, attribute = trial_value, field
                source = 'trial_default'
                reason = '上游、调用方和安装者均未提供，采用内置试算假设。'
                missing = True
            if source.startswith('installer_') and not installer_confirmed:
                missing = True
                reason += ' 安装者尚未确认或仍标为示例，按未确认假设处理。'
        value = _parse(raw, field, attribute)
        if field in CASE_ARRAY_FIELDS and all(item is None for item in value):
            # 全空数组没有请求任何槽位，也不产生九组默认工况或未确认缺项。
            continue
        cards[field] = value
        provenance[field] = {'value': value, 'source': source, 'attribute': attribute,
                             'raw': raw, 'missing': missing, 'reason': reason}
        if source.startswith('installer_'):
            provenance[field]['config_path'] = str(config_path)
            provenance[field]['config_confirmed'] = installer_confirmed
            provenance[field]['source_note'] = config.get('source_note', '')
        if missing:
            missing_fields.append(field)
            assumptions.append({'field': field, 'value': value, 'reason': reason})
    # 约束必须由拓扑/边界工具决定，本模块不会从节点编号猜一个固定端。
    anchor_raw, anchor_attribute = _field_value(overrides, 'anchor_node')
    anchor_source = 'call_override'
    if _missing(anchor_raw):
        anchor_raw, anchor_attribute = _field_value(upstream, 'anchor_node', attribute_map)
        anchor_source = 'e3d_upstream'
    if _missing(anchor_raw):
        if 'anchor_node' in pipe_settings and not _missing(pipe_settings['anchor_node']):
            anchor_raw, anchor_attribute, anchor_source = pipe_settings['anchor_node'], 'anchor_node', 'installer_pipe_override'
        elif 'anchor_node' in defaults and not _missing(defaults['anchor_node']):
            anchor_raw, anchor_attribute, anchor_source = defaults['anchor_node'], 'anchor_node', 'installer_default'
    if not _missing(anchor_raw):
        cards['anchor_node'] = _parse(anchor_raw, 'anchor_node', anchor_attribute)
        anchor_missing = anchor_source.startswith('installer_') and not installer_confirmed
        provenance['anchor_node'] = {'value': cards['anchor_node'], 'source': anchor_source,
                                     'attribute': anchor_attribute, 'raw': anchor_raw, 'missing': anchor_missing,
                                     'reason': '显式提供节点编号；需由边界工具检查节点存在且约束适用。'}
        if anchor_source.startswith('installer_'):
            provenance['anchor_node'].update({'config_path': str(config_path), 'config_confirmed': installer_confirmed,
                                              'source_note': config.get('source_note', '')})
        if anchor_missing:
            missing_fields.append('anchor_node')
            assumptions.append({'field': 'anchor_node', 'value': cards['anchor_node'], 'reason': '安装者给出的固定节点尚未确认。'})
    priorities = {'call_override': 0, 'e3d_upstream': 1, 'installer_pipe_override': 2,
                  'installer_default': 3, 'trial_default': 4}
    for field, scalar in (('temperature_cases_c', 'temperature_c'), ('pressure_cases_mpa', 'pressure_mpa')):
        if field not in cards or cards[field][0] is None:
            continue
        array_provenance, scalar_provenance = provenance[field], provenance[scalar]
        if priorities[array_provenance['source']] <= priorities[scalar_provenance['source']]:
            # T1/P1仍是单一输入值；同一来源显式数组首槽优先，绝不改冷E或冷许用。
            cards[scalar] = cards[field][0]
            original = array_provenance['raw']
            first_raw = ({'value': original['value'][0], 'unit': original.get('unit', '')}
                         if isinstance(original, dict) else original[0])
            provenance[scalar] = {**array_provenance, 'value': cards[scalar],
                                  'attribute': array_provenance['attribute'] + '[0]',
                                  'raw': first_raw, 'via': field,
                                  'reason': array_provenance['reason'] + f' {field}首槽确定{scalar}。'}
            array_provenance['case1_resolution'] = 'explicit_first_slot'
        else:
            # 较低来源的数组不得把调用方/上游已经确认的T1/P1反向覆盖。
            cards[field][0] = None
            array_provenance['value'] = cards[field]
            array_provenance['case1_resolution'] = 'higher_priority_scalar'
            array_provenance['case1_scalar_source'] = scalar_provenance['source']
            if all(item is None for item in cards[field]):
                array_provenance['missing'] = False
        array_provenance['effective_case1'] = cards[scalar]
    # 首槽覆盖可能消除scalar原来的试算默认缺项，按最终来源重建报告。
    missing_fields = [field for field, item in provenance.items() if item['missing']]
    assumptions = [{'field': field, 'value': item['value'], 'reason': item['reason']}
                   for field, item in provenance.items() if item['missing']]
    if cards['insulation_mm'] > 0 and cards['insulation_density_kg_m3'] <= 0:
        warnings.append('保温厚度大于0，但保温密度缺失或为0；重量尚不完整。')
    if cards['pressure_mpa'] == 0:
        warnings.append('上游或调用方给出0表压，已按有效值保留；须确认不是E3D未设置压力时的占位值。')
    if cards['material_id'] == 1:
        warnings.append('原生材料库编号1为LOW CARBON；材料说明/引用并不等于完成材料库匹配，须核对温度相关性能和许用值。')
    if 'positive_mill_tolerance_percent' in cards and cards['code_id'] == 3:
        warnings.append('已填写正壁厚公差，但2019手册限定其用于IGE/TD/12；当前B31.3不能据此声称刚度或应力已改变。')
    if 'weld_strength_reduction_factor' in cards and cards.get('seam_welded') is not True:
        warnings.append('已填写wL，但未显式启用seam_welded；B31.3最小壁厚计算可能不启用该因子，请核对纵焊缝条件。')
    for layer, thickness, density in (('外覆层', 'cladding_thickness_mm', 'cladding_density_kg_m3'),
                                      ('内耐火层', 'refractory_thickness_mm', 'refractory_density_kg_m3')):
        if cards.get(thickness, 0) > 0 and cards.get(density, 0) <= 0:
            warnings.append(f'{layer}厚度大于0，但{density}未提供或为0；原生密度默认/继承和重量必须人工确认。')
    warnings.append('固定、滑动、导向、间隙及摩擦由边界工具处理；几何连接和设备接口不能直接视为已确认约束。')
    if missing_fields:
        warnings.append(f'{len(missing_fields)}项条件尚未确认，已采用明确列出的假设；不能作工程审签依据。')
    return {'cards': cards, 'provenance': provenance, 'missing_fields': missing_fields,
            'warnings': warnings, 'assumptions': assumptions, 'engineering_ready': False,
            'installer_config': {'path': str(config_path), 'exists': config_path.exists(),
                                 'confirmed': installer_confirmed, 'pipe_override': selected_pipe},
            'installer_settings': {**{key: config[key] for key in INSTALLER_SETTINGS if key in config},
                                   'config_path': str(config_path), 'confirmed': installer_confirmed,
                                   'source_note': config.get('source_note', '')},
            'boundary_definition_required': True,
            'configuration_questions': [
                '请安装者提供管线运行/安装温度、表压、介质密度及保温条件；可按管线分别配置。',
                '请提供正式材料牌号、材料库编号、温度相关性能、许用值和项目计算规范。',
                '请提供设备接口、支吊架及其方向/间隙/摩擦条件；缺失边界由边界工具单独标记试算假设。',
            ] if missing_fields else []}
