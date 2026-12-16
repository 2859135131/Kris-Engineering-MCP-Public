"""只读原生ISODRAFT IDF，按管号和数据库引用增强元件身份，不推算重量。"""

from collections import Counter
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parent
SCHEMA = 'e3d-native-identity/1'
ENRICHMENT_SCHEMA = 'e3d-native-identity-enrichment/1'
MAX_BYTES = 32 * 1024 * 1024
REF = re.compile(r'=[1-9][0-9]*/[1-9][0-9]*\Z')
IDF_REF = re.compile(r'[1-9][0-9]*/[1-9][0-9]*\Z')
# 仅列本机原生IDF与描述已经交叉确认的符号；未知项不能按名字猜类别。
SYMBOLS = {
    'VGFL': ('valve', 'globe_valve', {'VALV'}),
    'VTFL': ('valve', 'gate_valve', {'VALV'}),
    'VTSC': ('valve', 'gate_valve', {'VALV'}),
    'VCFL': ('valve', 'check_valve', {'VALV'}),
    'VGSW': ('valve', 'globe_valve', {'VALV'}),
    'VTSW': ('valve', 'gate_valve', {'VALV'}),
    'CVFL': ('valve', 'control_valve', {'INST', 'VALV'}),
    'FOWN': ('flange', 'orifice_weld_neck_flange', {'FLAN'}),
    'FLWN': ('flange', 'weld_neck_flange', {'FLAN'}),
    'FLSO': ('flange', 'slip_on_flange', {'FLAN'}),
    'FLSC': ('flange', 'screwed_flange', {'FLAN'}),
    'OP': ('instrument', 'orifice_plate', {'INST'}),
    'SB': ('piping_component', 'spec_blind', {'PCOM'}),
}


def _bytes(path):
    if not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise ValueError(f'输入不是普通文件或超过32MiB：{path}')
    return path.read_bytes()


def _json(data):
    def finite_constant(value):
        raise ValueError(f'JSON包含非有限常数：{value}')
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f'JSON包含重复键：{key}')
            result[key] = value
        return result
    try:
        return json.loads(data.decode('utf-8-sig'), object_pairs_hook=unique, parse_constant=finite_constant)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError('交换包不是有效的UTF-8 JSON/结构化TXT。') from exc


def _records(data):
    """保留记录的起始/结束行号；-1只续接前一记录，不创建虚构字段。"""
    if b'\x00' in data:
        raise ValueError('原生IDF含二进制零字节，不能识别为有效ASCII记录。')
    try:
        lines = data.removeprefix(b'\xef\xbb\xbf').decode('ascii').splitlines()
    except UnicodeError as exc:
        raise ValueError('原生IDF必须为ASCII内容，可带UTF-8 BOM。') from exc
    result = []
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            code = int(line[:5])
        except ValueError:
            # IDF末尾可有原生IPPCUTP格式段，不把这些行当元件记录。
            continue
        if code == -1:
            if not result:
                raise ValueError(f'IDF第{number}行有无所属记录的续行。')
            result[-1]['text'] += line[6:].rstrip()
            result[-1]['end_line'] = number
        else:
            result.append({'code': code, 'text': line[6:].rstrip(), 'raw': line,
                           'line': number, 'end_line': number})
    return result


def _parse_idf(path):
    data = _bytes(path)
    records = _records(data)
    pipes = [r for r in records if r['code'] == -6]
    if len(pipes) != 1 or not re.fullmatch(r'/?[A-Za-z0-9][A-Za-z0-9_.:/-]*', pipes[0]['text']):
        raise ValueError(f'IDF须含唯一明确管号：{path}')
    pipe_record = pipes[0]
    pipe = '/' + pipe_record['text'].removeprefix('/')
    materials = []
    for record in records:
        if record['code'] == -20:
            materials.append({'stockcode': record['text'], 'stockcode_line': record['line'],
                              'stockcode_end_line': record['end_line']})
        elif record['code'] == -21:
            if not materials or 'description' in materials[-1]:
                raise ValueError(f'IDF材料描述缺少唯一短码记录：{path}:{record["line"]}')
            materials[-1].update(description=record['text'], description_line=record['line'],
                                 description_end_line=record['end_line'])
    entries = {}
    component = None
    for record in records:
        if record['code'] > 0 and record['code'] not in (501, 502, 999):
            component = record
        if record['code'] != -39:
            continue
        if re.fullmatch(r'[0-9]+/[0-9]+', record['text']) and not IDF_REF.fullmatch(record['text']):
            raise ValueError(f'IDF数据库引用不是规范形式，拒绝数字别名：{record["text"]}')
        if not IDF_REF.fullmatch(record['text']):
            continue
        reference = '=' + record['text']
        if reference in entries:
            raise ValueError(f'IDF重复数据库引用，不能选择覆盖：{reference}，{path}')
        if component is None:
            raise ValueError(f'IDF引用没有元件记录：{path}:{record["line"]}')
        fields = component['raw'].split(',')
        numbers = fields[0].split()
        if len(fields) < 5 or len(numbers) != 9:
            raise ValueError(f'不支持的IDF元件布局：{path}:{component["line"]}')
        try:
            index = int(numbers[-1])
        except ValueError as exc:
            raise ValueError('IDF材料索引不是整数。') from exc
        if not 1 <= index <= len(materials):
            raise ValueError(f'IDF材料索引缺失或越界：{reference}')
        material = materials[index - 1]
        if not material.get('stockcode') or not material.get('description'):
            raise ValueError(f'IDF材料短码/描述不完整：{reference}')
        entries[reference] = {'pipe': pipe, 'matched_ref': reference,
            'raw': {'component_code': component['code'], 'skey': fields[3].strip(),
                    'stockcode': material['stockcode'], 'description': material['description'],
                    'database_ref': record['text']},
            'evidence': {'idf_path': str(path), 'idf_sha256': hashlib.sha256(data).hexdigest(),
                'pipe_line': pipe_record['line'], 'pipe_end_line': pipe_record['end_line'],
                'component_line': component['line'], 'component_end_line': component['end_line'],
                'reference_line': record['line'], 'reference_end_line': record['end_line'],
                **{key: value for key, value in material.items() if key.endswith('_line')}}}
        component = None
    if not entries:
        raise ValueError(f'IDF没有可识别的数据库引用：{path}')
    return {'pipe': pipe, 'entries': entries, 'path': str(path),
            'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data)}


def _classify(source_type, raw):
    skey = raw['skey']
    if skey in SYMBOLS:
        kind, subtype, allowed = SYMBOLS[skey]
        if source_type not in allowed:
            raise ValueError(f'源类型{source_type}与已确认SKEY {skey}不匹配，拒绝推断类别。')
        return kind, subtype, 'native_skey_with_source_type_guard'
    if source_type == 'GASK' and raw['component_code'] == 110 and skey == '':
        return 'gasket', 'gasket', 'native_component_code_110_and_source_type_GASK'
    return 'unknown', None, 'unsupported_skey_no_inference'


def _output_root(value):
    exports = (ROOT.resolve() / 'exports').resolve()
    root = Path(value).resolve() if value is not None else exports / 'exercise8' / 'enriched'
    if (not exports.is_relative_to(ROOT.resolve()) or root == exports or not root.is_relative_to(exports)
            or any(part.lower() in ('current', 'history') for part in root.relative_to(exports).parts)):
        raise ValueError('派生交换包须写入本MCP exports内独立子目录，不能改写原生current/history。')
    return root


def _store(path, data):
    """同内容复用；已存在但内容不同则拒绝覆盖。"""
    if path.is_symlink():
        raise ValueError('派生输出不能覆盖或复用符号链接。')
    try:
        with path.open('xb') as handle:
            handle.write(data)
        return False
    except FileExistsError:
        if _bytes(path) != data:
            raise ValueError(f'内容寻址输出已存在但指纹不符，拒绝覆盖：{path}')
        return True


def read_bundle(source):
    original = _bytes(source)
    payload = _json(original)
    if (not isinstance(payload, dict) or payload.get('schema') != 'e3d-stress-bundle/1'
            or payload.get('units') != 'mm' or payload.get('axis_order') != ['E', 'N', 'U']
            or not isinstance(payload.get('models'), list) or not payload['models']):
        raise ValueError('需要单位mm、ENU坐标的e3d-stress-bundle/1完整交换包。')
    return payload, original


def enrich_bundle(bundle_path, idf_dir=None, output_dir=None):
    """严格管号+ref关联，只写新的内容寻址派生包；从不启动E3D。"""
    source = Path(bundle_path).resolve(strict=True)
    payload, original = read_bundle(source)
    directory = Path(idf_dir).resolve(strict=True) if idf_dir is not None else ROOT / 'exports' / 'exercise8' / 'native' / 'current'
    files = sorted(directory.glob('*/native-transfer.txt'))
    if (directory / 'native-transfer.txt').is_file():
        files.append(directory / 'native-transfer.txt')
    if not files:
        raise ValueError('指定目录没有原生native-transfer.txt；请选择current或单管目录。')
    parsed = [_parse_idf(path.resolve(strict=True)) for path in files]
    entries, pipes = {}, set()
    for native in parsed:
        if native['pipe'] in pipes:
            raise ValueError(f'多个IDF声明相同管号：{native["pipe"]}')
        pipes.add(native['pipe'])
        for reference, item in native['entries'].items():
            if reference in entries:
                raise ValueError(f'多个IDF重复数据库引用：{reference}')
            entries[reference] = item
    enriched = deepcopy(payload)
    matched, names, model_names = set(), set(), set()
    types, kinds, subtypes, unsupported = Counter(), Counter(), Counter(), Counter()
    for model in enriched['models']:
        pipe = model.get('pipe')
        if (not isinstance(pipe, str) or not re.fullmatch(r'/[A-Za-z0-9][A-Za-z0-9_.:/-]*', pipe)
                or pipe in model_names):
            raise ValueError('交换包管号无效或重复。')
        model_names.add(pipe)
        if pipe not in pipes:
            raise ValueError(f'没有该管线的原生IDF：{pipe}')
        if not isinstance(model.get('branches'), list):
            raise ValueError('交换包缺少有效分支列表。')
        for branch in model['branches']:
            if (not isinstance(branch, dict) or not isinstance(branch.get('name'), str)
                    or not branch['name'].startswith(pipe + '/') or not isinstance(branch.get('components'), list)):
                raise ValueError('分支名称/元件列表无效或不属于当前管线。')
            for part in branch['components']:
                if not isinstance(part, dict):
                    raise ValueError('元件记录须为对象。')
                reference, name, source_type = part.get('ref'), part.get('name'), part.get('type')
                if (not isinstance(reference, str) or not REF.fullmatch(reference)
                        or reference in matched or not isinstance(name, str) or not name.startswith(pipe + '/')
                        or name in names or not isinstance(source_type, str)):
                    raise ValueError('交换包元件ref/名称无效、重复或不属于当前管线。')
                item = entries.get(reference)
                if item is None:
                    raise ValueError(f'元件缺少原生IDF匹配：{pipe} {reference} {name}')
                if item['pipe'] != pipe or item['matched_ref'] != reference:
                    raise ValueError(f'元件管号/ref跨管错配：{pipe} {reference}')
                kind, subtype, basis = _classify(source_type, item['raw'])
                part['native_identity'] = {'schema': SCHEMA, 'source_pipe': pipe,
                    'source_ref': reference, 'matched_ref': item['matched_ref'], 'source_type': source_type,
                    'raw': deepcopy(item['raw']), 'display_kind': kind, 'subtype': subtype,
                    'classification_basis': basis, 'evidence': deepcopy(item['evidence'])}
                matched.add(reference); names.add(name); types[source_type] += 1; kinds[kind] += 1
                if subtype:subtypes[subtype] += 1
                if kind == 'unknown':unsupported[item['raw']['skey']] += 1
    if not matched:
        raise ValueError('交换包没有元件，不能生成空的身份增强包。')
    stats = {'pipes': len(model_names), 'components': len(matched), 'matched_components': len(matched),
             'unmatched_components': 0, 'idf_numeric_references': len(entries),
             'unused_idf_references': len(entries) - len(matched), 'by_source_type': dict(sorted(types.items())),
             'by_display_kind': dict(sorted(kinds.items())), 'by_subtype': dict(sorted(subtypes.items())),
             'unsupported_skeys': dict(sorted(unsupported.items())), 'weight_inferred': False}
    sources = [{key: native[key] for key in ('pipe', 'path', 'sha256', 'bytes')} for native in parsed]
    provenance = {'schema': ENRICHMENT_SCHEMA, 'source_bundle': {'path': str(source),
        'sha256': hashlib.sha256(original).hexdigest()}, 'idf_sources': sources, 'stats': stats,
        'notes': ['只增加native_identity；原type、SPREF、端口、重量及原生文件不改写。',
                  'SKEY是原生出图符号证据，不等于实体CAD形状、厂家重量或应力柔性已验证。',
                  '未知SKEY保留unknown，重量不推算；原生材料短码提示仍须人工核对。']}
    enriched['native_identity_enrichment'] = provenance
    content = (json.dumps(enriched, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + '\n').encode('utf-8')
    digest = hashlib.sha256(content).hexdigest()
    root = _output_root(output_dir)
    # 落盘前再次确认输入来源未被另一导出操作替换。
    if _bytes(source) != original or any(hashlib.sha256(_bytes(Path(native['path']))).hexdigest() != native['sha256'] for native in parsed):
        raise ValueError('增强过程中上游或原生IDF发生变化，拒绝混合来源。')
    root.mkdir(parents=True, exist_ok=True)
    bundle = root / f'e3d-stress-bundle-{digest}.json'
    txt = root / f'e3d-stress-bundle-{digest}.txt'
    manifest_path = root / f'manifest-{digest}.json'
    manifest = {**provenance, 'derived_bundle': True, 'original_native_files_modified': False,
                'output': {'json': str(bundle), 'txt': str(txt), 'sha256': digest, 'bytes': len(content)}}
    manifest_bytes = (json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode('utf-8')
    reused = [_store(bundle, content), _store(txt, content), _store(manifest_path, manifest_bytes)]
    return {'bundle': str(bundle), 'bundle_txt': str(txt), 'manifest': str(manifest_path),
            'path': str(bundle), 'sha256': digest, 'stats': stats, 'reused': all(reused),
            'schema': 'e3d-stress-bundle/1', 'native_identity_schema': SCHEMA,
            'original_files_modified': False, 'engineering_ready': False}
