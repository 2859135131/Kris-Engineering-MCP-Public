"""只读查询本机CADWorx ASCII目录；保留每个尺寸/重量的出处，不给模型赋值。"""

import hashlib
import json
import math
import os
from pathlib import Path
import re

DEFAULT_INSTALL = Path(os.environ.get('CAESAR_INSTALL_DIR', r'C:\Program Files (x86)\Intergraph CAS\CAESAR II 2019'))
DEFAULT_DATA = Path(os.environ.get('CAESAR_DATA_DIR', r'C:\ProgramData\Intergraph CAS\CAESAR II\11.00'))
MAX_FILE_BYTES = 2 * 1024 * 1024
LB_PER_KG = 2.20462262185
EXACT_LENGTH_TOLERANCE_MM = .1
TRIAL_LENGTH_TOLERANCE_MM = 1.0
CATALOG_NAMES = ('CADWORX.VHD', 'CRANE.VHD', 'GENERIC.VHD', 'NOFLANGE.VHD')
TOKEN = re.compile(r'^[A-Z0-9_-]{1,32}$')
NUMBER = re.compile(r'^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[EDed][+-]?\d+)?$')
MISSING = {'-', 'NA', 'N/A', 'NONE', 'UNKNOWN', 'NULREF'}
FAMILY_ALIASES = {'GATE': 'GATE', 'GATE_VALVE': 'GATE', 'GLOBE': 'GLOBE', 'GLOBE_VALVE': 'GLOBE',
                  'CHECK': 'CHECK', 'CHECK_VALVE': 'CHECK', 'CONTROL': 'CONTRL', 'CONTROL_VALVE': 'CONTRL',
                  'CONTRL': 'CONTRL', 'BALL': 'BALL', 'BALL_VALVE': 'BALL', 'PLUG': 'PLUG',
                  'BUTTERFLY': 'BTRFLY', 'BTRFLY': 'BTRFLY', 'FLANGE': 'FLANGE', 'FLAN': 'FLANGE',
                  'GASKET': 'GASKET', 'GASK': 'GASKET', 'FLANGE_PAIR': 'FLG.PR', 'FLG.PR': 'FLG.PR',
                  'INSTRUMENT': 'INSTRUMENT', 'INST': 'INSTRUMENT'}
END_TYPE_ALIASES = {'FLG': 'FLG', 'FL': 'FLG', 'FLANGED': 'FLG', 'NOFLG': 'NOFLG',
                    'SOCKET': 'SOCKET', 'SW': 'SOCKET', 'SOCKET_WELD': 'SOCKET',
                    'THREAD': 'THREAD', 'THREADED': 'THREAD', 'SC': 'THREAD', 'SCREWED': 'THREAD'}
# 此对照来自本机SPC的明确ProgramCode及LongDescription，不按文件名猜管件。
PROGRAMS = {18: ('FLANGE', 'FLG'), 22: ('FLANGE', 'SOCKET'), 23: ('FLANGE', 'THREAD'),
            25: ('GASKET', 'FLG'), 63: ('BALL', 'FLG'), 64: ('BALL', 'SOCKET'), 65: ('BALL', 'THREAD'),
            66: ('BTRFLY', 'FLG'), 67: ('CHECK', 'FLG'), 68: ('CHECK', 'SOCKET'), 69: ('CHECK', 'THREAD'),
            70: ('GATE', 'FLG'), 71: ('GATE', 'SOCKET'), 72: ('GATE', 'THREAD'),
            73: ('GLOBE', 'FLG'), 74: ('GLOBE', 'SOCKET'), 75: ('GLOBE', 'THREAD'),
            76: ('PLUG', 'FLG'), 77: ('PLUG', 'SOCKET'), 78: ('PLUG', 'THREAD'),
            90: ('CONTRL', 'FLG'), 91: ('CONTRL', 'SOCKET'), 92: ('CONTRL', 'THREAD')}
DN_TO_NPS = {6: .125, 8: .25, 10: .375, 15: .5, 20: .75, 25: 1, 32: 1.25, 40: 1.5,
             50: 2, 65: 2.5, 80: 3, 90: 3.5, 100: 4, 125: 5, 150: 6, 200: 8, 250: 10,
             300: 12, 350: 14, 400: 16, 450: 18, 500: 20, 550: 22, 600: 24, 650: 26,
             700: 28, 750: 30, 800: 32, 850: 34, 900: 36, 950: 38, 1000: 40,
             1050: 42, 1100: 44, 1150: 46, 1200: 48, 1300: 52, 1400: 56, 1500: 60}


def _root(value, default):
    root = Path(value if value is not None else default).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError('目录根路径必须为已存在的文件夹。')
    return root


def _file(root, *parts):
    target = root.joinpath(*parts).resolve(strict=True)
    if not target.is_relative_to(root) or not target.is_file():
        raise ValueError('目录文件越出指定根路径或不是常规文件。')
    return target


def _ascii(path):
    if not 0 < path.stat().st_size <= MAX_FILE_BYTES:
        raise ValueError('目录文件为空或超过2MiB读取上限。')
    data = path.read_bytes()
    try:
        text = data.rstrip(b'\x1a').decode('ascii')
    except UnicodeDecodeError as exc:
        raise ValueError('只支持ASCII目录，不尝试猜测二进制DAT布局或编码。') from exc
    if any(ord(c) < 32 and c not in '\r\n\t' for c in text):
        raise ValueError('目录包含二进制控制字节，拒绝按ASCII解析。')
    return text.splitlines(), {'source_file': str(path), 'source_sha256': hashlib.sha256(data).hexdigest()}


def _number(raw, name, positive=False):
    if isinstance(raw, bool):
        raise ValueError(f'{name}不能为布尔值。')
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f'{name}必须为有限数值。') from exc
    if not math.isfinite(value) or value < 0 or (positive and value == 0):
        raise ValueError(f'{name}必须为{"正" if positive else "非负"}有限数值。')
    return value


def _token(raw, label):
    if not isinstance(raw, str) or not TOKEN.fullmatch(raw.strip().upper()):
        raise ValueError(f'{label}包含不受支持的字符或路径片段。')
    return raw.strip().upper()


def _fixed(line, count, width, name):
    if count < 1 or count > 32 or len(line) > count * width:
        raise ValueError(f'{name}数量或固定宽度无效。')
    values = [line.ljust(count * width)[i * width:(i + 1) * width].strip().upper() for i in range(count)]
    if any(not v for v in values) or len(set(values)) != count:
        raise ValueError(f'{name}为空或出现重复歧义。')
    return values


def _catalog(install, name):
    if name not in CATALOG_NAMES:
        raise ValueError('只允许已知VHD目录名称。')
    lines, evidence = _ascii(_file(install, name))
    result = {'catalog_name': name, 'supported': False, **evidence}
    if not lines or lines[0].strip().upper() != 'CADWORX.DAT':
        return {**result, 'reason': 'legacy_binary_dat_not_supported',
                'note': 'CRANE/GENERIC/NOFLANGE的旧式DAT不按ASCII组件库解析。'}
    if len(lines) < 9:
        raise ValueError('CADWORX.VHD头记录被截断。')
    options = lines[1].split()
    if len(options) != 2 or options[0] != '0' or not options[1].isdigit() or not 1 <= int(options[1]) <= 7:
        raise ValueError('CADWORX.VHD规格计数无效。')
    count = int(options[1])
    classes = _fixed(lines[2], count, 8, '规格')
    for value in classes:
        _token(value, '规格')
    if len(lines[3]) > count * 8:
        raise ValueError('VHD公称尺寸模式固定宽度无效。')
    bore_modes = [lines[3].ljust(count * 8)[i * 8:(i + 1) * 8].strip() for i in range(count)]
    if any(v not in ('1', '2') for v in bore_modes):
        raise ValueError('VHD公称尺寸模式只能为1或2。')
    try:
        ends = _fixed(lines[5], int(lines[4]), 6, '端型')
        families = _fixed(lines[7], int(lines[6]), 6, '管件族')
    except ValueError as exc:
        raise ValueError('VHD端型/管件族记录无效。') from exc
    if any(e not in set(END_TYPE_ALIASES.values()) for e in ends) or any(f not in set(FAMILY_ALIASES.values()) for f in families):
        raise ValueError('VHD包含未识别的端型或管件族，拒绝推测。')
    return {**result, 'supported': True, 'classes': classes,
            'class_bore_modes': dict(zip(classes, bore_modes)), 'families': families, 'end_types': ends,
            'source_line': 1, 'format': 'CADWORX ASCII VHD/SPC/component tables'}


def list_catalogs(install_dir=None, data_dir=None):
    """列出已安装目录及真实能力；不读取旧二进制DAT、不修改CAESAR配置。"""
    install, data = _root(install_dir, DEFAULT_INSTALL), _root(data_dir, DEFAULT_DATA)
    catalogs = [_catalog(install, name) for name in CATALOG_NAMES if (install / name).exists()]
    return {'catalogs': catalogs, 'install_dir': str(install), 'data_dir': str(data),
            'family_aliases': FAMILY_ALIASES, 'end_type_aliases': END_TYPE_ALIASES,
            'supported_query_families': sorted(set(PROGRAMS[p][0] for p in PROGRAMS)),
            'unsupported_families': ['INSTRUMENT', 'FLG.PR'], 'read_only': True,
            'note': 'FLG查询只返回元件本体，不隐式添加两片法兰和垫片；仪表和组合件不伪造目录记录。'}


def _spec(path):
    lines, evidence = _ascii(path)
    sections, current = {}, None
    for line, raw in enumerate(lines, 1):
        text = raw.strip()
        if not text or text.startswith((';', '#', '*')):
            continue
        if text.startswith('[') and text.endswith(']'):
            name = text[1:-1].upper()
            if name in sections:
                raise ValueError(f'SPC重复节：{name}。')
            current = sections[name] = {'line': line, 'values': {}, 'option_lines': {}}
        elif '=' in text and current is not None:
            key, value = text.split('=', 1)
            key = key.strip().lower()
            if key in current['values']:
                raise ValueError(f'SPC重复字段：{key}。')
            current['values'][key] = value.strip()
            current['option_lines'][key] = line
        else:
            raise ValueError(f'SPC第{line}行不符合明确节/键值结构。')
    if 'INFORMATION' not in sections:
        raise ValueError('SPC缺少INFORMATION节。')
    return sections, evidence


def _table(path):
    lines, evidence = _ascii(path)
    headers, rows, nominal_values = None, [], set()
    for line, raw in enumerate(lines, 1):
        text = raw.strip()
        if text.startswith('(') and '"' in text:
            if headers is not None:
                raise ValueError('组件表出现重复列名行，无法唯一解释。')
            headers = [re.sub('[^A-Z0-9]', '', value.upper()) for value in re.findall(r'"([^"]+)"', text)]
            if not headers or len(set(headers)) != len(headers) or 'NOMSIZE' not in headers:
                raise ValueError('组件表列名重复或缺少NOM.SIZE。')
        elif text.startswith('('):
            if headers is None or not text.endswith(')'):
                raise ValueError('组件数据行缺少列名或右括号。')
            tokens = text[1:-1].split()
            # 唯一可识别的短行是最后一列WGT未给出；不推测中间缺了哪个尺寸。
            if len(tokens) == len(headers) - 1 and headers[-1] == 'WGT':
                tokens.append('UNKNOWN')
            if len(tokens) != len(headers):
                raise ValueError('组件数据列数不符，拒绝错位读取重量。')
            values = {}
            for key, token in zip(headers, tokens):
                if token.upper() in MISSING:
                    values[key] = None
                elif NUMBER.fullmatch(token):
                    values[key] = _number(token.upper().replace('D', 'E'), f'目录{key}')
                else:
                    raise ValueError(f'组件表第{line}行包含不能识别的数值。')
            nominal = values['NOMSIZE']
            if nominal is None or nominal <= 0 or nominal in nominal_values:
                raise ValueError('组件表公称尺寸缺失、无效或重复歧义。')
            nominal_values.add(nominal)
            rows.append({'line': line, 'raw': raw, 'values': values})
    if headers is None:
        raise ValueError('组件表缺少带引号的真实列名。')
    # 跨尺寸恒定正重量只是质量复核信号，不等于已证明厂家数据有错。
    # 保留原数值供人工，禁止仅靠正数及长度相符就自动采用这类列。
    weighted = [row for row in rows if row['values'].get('WGT') is not None]
    weights = sorted({row['values']['WGT'] for row in weighted})
    constant = len(weighted) >= 3 and len(weights) == 1 and weights[0] > 0
    quality = ('constant_across_sizes_requires_review' if constant else
               'varies_across_sizes' if len(weights) > 1 else 'not_flagged_by_constant_check')
    warnings = (['至少三个不同NPS的有效WGT均为同一正值；须提供人工确认的重量依据后采用，不能仅凭尺寸匹配自动试算。这不判定厂家重量一定错误。']
                if constant else [])
    return rows, {**evidence, 'title': lines[0] if lines else '',
                  'density_header': lines[1] if len(lines) > 1 else '', 'columns': headers,
                  'weight_quality': quality, 'weight_warnings': warnings,
                  'weight_quality_evidence': {'column': 'WGT', 'distinct_nps_count': len(rows),
                      'valid_weight_nps_count': len(weighted), 'distinct_valid_weights_native': weights,
                      'constant_positive_weight_native': weights[0] if constant else None,
                      'valid_weight_source_lines': [row['line'] for row in weighted],
                      'minimum_distinct_nps': 3}}


def list_candidates(class_name, family, end_type, nominal_bore_mm, actual_length_mm=None,
                    install_dir=None, data_dir=None, measurement_system='metric', catalog_name='CADWORX.VHD'):
    """只返回真实表格记录；精确/试算匹配均不等于项目型号或重量已获工程确认。"""
    install, data = _root(install_dir, DEFAULT_INSTALL), _root(data_dir, DEFAULT_DATA)
    if isinstance(class_name, bool):
        raise ValueError('class_name不能为布尔值。')
    class_name = _token(str(class_name), 'class_name')
    family_key = str(family).strip().upper().replace(' ', '_')
    end_key = str(end_type).strip().upper().replace(' ', '_')
    if family_key not in FAMILY_ALIASES or end_key not in END_TYPE_ALIASES:
        raise ValueError('family/end_type不在明确白名单中。')
    family, end_type = FAMILY_ALIASES[family_key], END_TYPE_ALIASES[end_key]
    dn = _number(nominal_bore_mm, 'nominal_bore_mm', True)
    if dn not in DN_TO_NPS:
        raise ValueError('公称DN未出现在明确DN↔NPS对照表中，不按DN/25.4猜测。')
    actual = _number(actual_length_mm, 'actual_length_mm', True) if actual_length_mm is not None else None
    if measurement_system not in ('metric', 'imperial'):
        raise ValueError('measurement_system只支持metric或imperial。')
    catalog = _catalog(install, catalog_name)
    result = {'supported': catalog['supported'], 'status': 'not_found', 'query': {
        'class_name': class_name, 'family': family, 'end_type': end_type, 'nominal_bore_mm': dn,
        'nominal_size_nps_in': DN_TO_NPS[dn], 'actual_length_mm': actual,
        'measurement_system': measurement_system, 'catalog_name': catalog_name},
        'candidates': [], 'exact_match': None, 'exact_auto_match': False, 'trial_match': None,
        'trial_compatible': False, 'ambiguous': False, 'issues': [], 'warnings': [], 'evidence': {'catalog': catalog},
        'requires_engineering_confirmation': True, 'automatic_assignment_performed': False,
        'length_difference_definition': 'catalog_minus_actual',
        'exact_length_tolerance_mm': EXACT_LENGTH_TOLERANCE_MM,
        'trial_length_tolerance_mm': TRIAL_LENGTH_TOLERANCE_MM,
        'note': '目录值只作有出处候选；FLG/NOFLG均不自动叠加mating法兰和垫片。未确认试算重量仍需保留weight_assumed及缺项。'}
    if not catalog['supported']:
        result.update(status='unsupported', issues=[catalog['reason']])
        return result
    if class_name not in catalog['classes']:
        raise ValueError('class_name不在当前VHD声明的规格白名单中。')
    if family in ('INSTRUMENT', 'FLG.PR'):
        result.update(supported=False, status='unsupported', issues=['instrument_or_assembly_has_no_direct_catalog_record'])
        return result
    if family != 'GASKET' and family not in catalog['families']:
        raise ValueError('管件族不在当前VHD中。')
    if end_type not in catalog['end_types']:
        raise ValueError('端型不在当前VHD中。')
    spec_name = class_name + ('_M' if measurement_system == 'metric' else '')
    try:
        sections, spec_evidence = _spec(_file(data, 'Spec', spec_name + '.SPC'))
    except FileNotFoundError:
        result.update(status='missing_spec', issues=['selected_measurement_spec_not_installed'])
        return result
    info = sections['INFORMATION']['values']
    expected_bore, library, length_unit, weight_unit = (
        ('Metric-Inch', 'LIB_M', 'mm', 'kg') if measurement_system == 'metric'
        else ('Imperial-Inch', 'LIB_I', 'in', 'lb'))
    if info.get('measurebore') != expected_bore or info.get('librarysubdirectory') != library:
        raise ValueError('SPC MeasureBore/LibrarySubDirectory与已验证单位模式不符，拒绝猜测。')
    weight_factor = _number(info.get('weightfactor'), 'SPC WeightFactor', True)
    rating = _number(info['nominalrating'], 'SPC NominalRating', True) if info.get('nominalrating') else None
    if class_name.isdigit() and rating is not None and rating != int(class_name):
        raise ValueError('SPC声明压力等级与所选class_name不一致。')
    result['evidence']['spec'] = spec_evidence
    for section_name, section in sections.items():
        if not re.fullmatch(r'\d{3}-\d{2}', section_name):
            continue
        settings = section['values']
        program = int(settings.get('programcode', '-1'))
        mapped = PROGRAMS.get(program)
        selected_end = 'FLG' if end_type == 'NOFLG' else end_type
        if mapped != (family, selected_end):
            continue
        if int(section_name.split('-')[0]) != program:
            raise ValueError('SPC组件节编号与ProgramCode不一致。')
        nominal = DN_TO_NPS[dn]
        if not _number(settings.get('startsize'), 'SPC StartSize', True) <= nominal <= _number(settings.get('endsize'), 'SPC EndSize', True):
            continue
        subdir = _token(settings.get('datafilesubdirectory'), 'DataFileSubDirectory')
        filename = _token(settings.get('datafilename'), 'DataFileName')
        rows, table_evidence = _table(_file(data, library, subdir, filename + '.' + subdir))
        density = table_evidence['density_header'].upper().replace(' ', '')
        if ('G/CM3' if measurement_system == 'metric' else 'LB/IN3') not in density:
            raise ValueError('组件表密度单位与SPC单位模式矛盾或缺失，拒绝猜测WGT单位。')
        for row in rows:
            values = row['values']
            if abs(values['NOMSIZE'] - nominal) > 1e-8:
                continue
            length_column = 'LENGTH' if 'LENGTH' in values else 'THK' if family == 'GASKET' and 'THK' in values else 'Y' if family == 'FLANGE' and 'Y' in values else None
            # Y保留作目录候选，不把尚未核对CADWorx尺寸图的Y自动当作工程面间长。
            length_confirmed = length_column in ('LENGTH', 'THK')
            raw_length = values.get(length_column) if length_column else None
            raw_weight = values.get('WGT')
            length = raw_length * (25.4 if length_unit == 'in' else 1) if raw_length is not None else None
            weight = (raw_weight / LB_PER_KG if weight_unit == 'lb' else raw_weight) if raw_weight is not None and weight_factor == 1 else None
            if length is not None:
                length = _number(length, '目录SI长度')
            if weight is not None:
                weight = _number(weight, '目录SI重量')
            missing = [key for key, value in (('length_mm', length), ('weight_kg', weight)) if value is None]
            if raw_length == 0:
                missing.append('positive_catalog_length')
            if raw_weight == 0:
                missing.append('positive_catalog_weight')
            if rating is None:
                missing.append('declared_pressure_class')
            weight_requires_review = table_evidence['weight_quality'] == 'constant_across_sizes_requires_review'
            if weight_requires_review:
                missing.append('manual_weight_basis')
                for warning in table_evidence['weight_warnings']:
                    if warning not in result['warnings']:
                        result['warnings'].append(warning)
            difference = length - actual if length is not None and actual is not None else None
            ready = not missing and length_confirmed and actual is not None
            identity = {'catalog_sha256': catalog['source_sha256'], 'spec_sha256': spec_evidence['source_sha256'],
                        'spec_section': section_name, 'data_sha256': table_evidence['source_sha256'], 'row': row['line'], 'raw': row['raw']}
            record_id = 'cadworx:' + hashlib.sha256(json.dumps(identity, sort_keys=True).encode('ascii')).hexdigest()
            result['candidates'].append({'record_id': record_id, 'class_name': class_name, 'family': family,
                'end_type': end_type, 'nominal_bore_mm': dn, 'nominal_size_nps_in': nominal,
                'description': settings.get('longdescription') or table_evidence['title'],
                'source_file': table_evidence['source_file'], 'source_sha256': table_evidence['source_sha256'],
                'source_line': row['line'], 'spec_section': section_name, 'program_code': program,
                'original_values': values, 'original_row': row['raw'],
                'original_units': {'nominal_size': 'in (NPS)', 'dimensions': length_unit, 'weight': weight_unit},
                'measure_bore': info['measurebore'], 'weight_factor': weight_factor,
                'catalog_nominal_rating': rating,
                'weight_quality': table_evidence['weight_quality'],
                'weight_quality_evidence': table_evidence['weight_quality_evidence'],
                'manual_weight_basis_required': weight_requires_review or weight is None or weight == 0,
                'warnings': table_evidence['weight_warnings'],
                'length_column': length_column, 'length_semantics_confirmed': length_confirmed,
                'length_mm': length, 'weight_kg': weight, 'length_difference_mm': difference,
                'exact_auto_match': bool(ready and abs(difference) <= EXACT_LENGTH_TOLERANCE_MM),
                'trial_compatible': bool(ready and abs(difference) <= TRIAL_LENGTH_TOLERANCE_MM),
                'missing_fields': missing, 'includes_mating_flanges_and_gaskets': False,
                'requires_engineering_confirmation': True,
                'evidence': {'catalog': {**{k: catalog[k] for k in ('source_file', 'source_sha256')}, 'source_line': 1},
                             'spec': {**spec_evidence, 'source_line': section['line']},
                             'data': {**table_evidence, 'source_line': row['line']}}})
    candidates = result['candidates']
    if not candidates:
        result['issues'].append('no_matching_catalog_row')
        return result
    result['ambiguous'] = len(candidates) != 1
    result['status'] = 'ambiguous' if result['ambiguous'] else 'candidates_found'
    if result['ambiguous']:
        result['issues'].append('multiple_catalog_records_require_explicit_selection')
        for candidate in candidates:
            candidate['exact_auto_match'] = candidate['trial_compatible'] = False
    else:
        candidate = candidates[0]
        result['exact_auto_match'], result['trial_compatible'] = candidate['exact_auto_match'], candidate['trial_compatible']
        result['exact_match'] = candidate['record_id'] if candidate['exact_auto_match'] else None
        result['trial_match'] = candidate['record_id'] if candidate['trial_compatible'] else None
        if candidate['length_difference_mm'] is not None and abs(candidate['length_difference_mm']) > TRIAL_LENGTH_TOLERANCE_MM:
            result['issues'].append('catalog_length_does_not_match_source')
        if set(candidate['missing_fields']).intersection({'length_mm', 'weight_kg', 'positive_catalog_length', 'positive_catalog_weight'}):
            result['issues'].append('catalog_length_or_weight_missing')
        if candidate['weight_quality'] == 'constant_across_sizes_requires_review':
            result['issues'].append('constant_catalog_weight_requires_manual_basis')
        if not candidate['length_semantics_confirmed']:
            result['issues'].append('catalog_length_column_requires_dimension_drawing_confirmation')
    return result
