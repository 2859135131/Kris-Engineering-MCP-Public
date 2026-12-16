"""只读核验2019原生输入中的几何；不把卡片生成或导入成功当作几何正确。"""

from collections import defaultdict, deque
from datetime import datetime
import hashlib
import io
import json
import math
from pathlib import Path, PureWindowsPath
import re
import struct
import zipfile
import zlib


# 此签名、180字节头和464字节元素记录仅针对本机11.00原生格式。
# 遇到未知格式直接拒绝，不在二进制中搜索看似合理的浮点数。
SIGNATURE = bytes.fromhex('1c004c0404040404040404040404040404040404040404040404040400000000')
HEADER_BYTES = 180
ELEMENT_BYTES = 464
MAX_BYTES = 64 * 1024 * 1024
MAX_ELEMENTS = 32000
BLANK = -1.0101
FORMAT = 'CAESAR II 2019 / 11.00 guarded geometry subset'
UNIT_LABELS = b"ENGLISH        OFFin.lb.lbmin.lb.ft.lb.lb./sq.in.F lb./sq.in.lb./sq.in.lb./cu.in.lb./cu.in.lb./cu.in.lb./in.in.lb./deglb./in.g'slb./sq.ft.ft.ft.in.in."
UNIT_FACTORS = [1, 1, 1, 1, 1 / 12, 1, 1, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 144, 1 / 12, 1 / 12, 1, 1]


def _blank(value):
    return abs(value - BLANK) < 1e-6


def _native_data(path):
    """只在内存读取_A；支持原生C2首段和ZIP，绝不解压到用户目录。"""
    source = Path(path).resolve(strict=True)
    before = source.stat()
    if not source.is_file() or before.st_size > MAX_BYTES:
        raise ValueError('原生文件不是常规文件或超过64MiB读取上限。')
    packed = source.read_bytes()
    after = source.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or len(packed) != after.st_size:
        raise ValueError('读取期间原生文件已变化，不能组合不同快照的证据。')
    metadata = {'source': str(source), 'container_sha256': hashlib.sha256(packed).hexdigest(),
                'source_mtime_ns': after.st_mtime_ns, 'source_bytes': after.st_size}
    if packed.startswith(SIGNATURE):
        return packed, {**metadata, 'container': 'raw_A', 'member': source.name}
    if zipfile.is_zipfile(io.BytesIO(packed)):
        with zipfile.ZipFile(io.BytesIO(packed)) as archive:
            members = [i for i in archive.infolist() if not i.is_dir() and i.filename.lower().endswith('._a')]
            if len(members) != 1 or not 0 < members[0].file_size <= MAX_BYTES:
                raise ValueError('ZIP中必须只有一份可读取的原生_A。')
            with archive.open(members[0]) as stream:
                data = stream.read(MAX_BYTES + 1)
            if len(data) != members[0].file_size or len(data) > MAX_BYTES:
                raise ValueError('ZIP原生成员长度不符或超过读取上限。')
            return data, {**metadata, 'container': 'zip', 'member': members[0].filename}
    if source.suffix.lower() != '.c2' or len(packed) < 34:
        raise ValueError('不是受支持的2019原生_A或C2容器。')
    # 2019 C2首段：原文长/压缩长/三个FILETIME，共32字节；zlib内容
    # 是264字节成员元数据（长度+260字节名称）及_A原文。其他成员不解析。
    declared, compressed = struct.unpack_from('<2I', packed)
    if not HEADER_BYTES <= declared <= MAX_BYTES or not 0 < compressed <= len(packed) - 32:
        raise ValueError('C2首成员长度越界或无效。')
    decoder = zlib.decompressobj()
    try:
        expanded = decoder.decompress(packed[32:32 + compressed], declared + 265)
    except zlib.error as exc:
        raise ValueError('C2首成员zlib数据无效。') from exc
    if not decoder.eof or decoder.unused_data or decoder.unconsumed_tail or len(expanded) != declared + 264:
        raise ValueError('C2首成员不完整或解压长度与声明不符。')
    if struct.unpack_from('<I', expanded)[0] != 264:
        raise ValueError('未知C2成员元数据格式。')
    name_bytes = expanded[4:264].split(b'\0', 1)[0]
    name = name_bytes.decode('cp1252')
    if not name or PureWindowsPath(name).suffix.lower() != '._a':
        raise ValueError('C2首成员不是原生_A，不能猜测其他成员位置。')
    return expanded[264:], {**metadata, 'container': 'C2_2019_zlib_first_A', 'member': name}


def _groups(elements):
    adjacent = defaultdict(list)
    for e in elements:
        delta = [e[k] for k in ('dx', 'dy', 'dz')]
        adjacent[e['n1']].append((e['n2'], delta))
        adjacent[e['n2']].append((e['n1'], [-v for v in delta]))
    groups, seen = [], set()
    for start in sorted(adjacent):
        if start in seen:
            continue
        queue = deque([start]); group = []; seen.add(start)
        while queue:
            node = queue.popleft(); group.append(node)
            for other, _ in adjacent[node]:
                if other not in seen:
                    seen.add(other); queue.append(other)
        groups.append(sorted(group))
    return adjacent, groups


def _ntxt_cells(line):
    """仅接受本机2019 NTXT已核实的数值固定列，保留空白与显式零的区别。"""
    if len(line) != 89 or line[4:9] != ' ' * 5:
        raise ValueError('NTXT主卡或坐标行的固定列格式未知。')
    cells = []
    for start in range(9, 89, 10):
        raw = line[start:start + 10].strip()
        value = float(raw.replace('D', 'E').replace('d', 'e')) if raw else None
        if value is not None and not math.isfinite(value):
            raise ValueError('NTXT几何或坐标含非有限数值。')
        cells.append((value, raw))
    return cells


def _ntxt_print_tolerance(raw):
    number = re.fullmatch(r'[-+]?(\d*\.?\d*)(?:[EeDd]([-+]?\d+))?', raw)
    if not number or not number[1]:
        raise ValueError('NTXT几何打印数值格式未知。')
    decimals = len(number[1].split('.', 1)[1]) if '.' in number[1] else 0
    return .50001 * 10 ** (int(number[2] or 0) - decimals)


def _ntxt_zero_origin(evidence, elements, groups):
    """未知_A尾部布局时，仅用同次生成NTXT的显式零起点补充只读证据。

    CO01非零坐标的长度单位尚未充分核实，不能套用CII的ft或_A的in；
    零坐标不受长度单位影响。本辅助读取不定位或声称已解析新_A二进制坐标块。
    """
    source = Path(evidence['source'])
    if evidence['container'] != 'raw_A' or source.suffix.casefold() != '._a':
        raise ValueError('只有展开_A可与旁置同名NTXT建立同次生成绑定。')
    echo = source.with_suffix('.NTXT')
    if echo.is_symlink() or not echo.is_file() or echo.resolve().parent != source.parent:
        raise ValueError('未找到同目录、同名且非链接的NTXT坐标证据。')
    before = echo.stat()
    if not 0 < before.st_size <= MAX_BYTES or before.st_mtime_ns != evidence['source_mtime_ns']:
        raise ValueError('NTXT与当前_A不是相同高精度修改时间，不能采用旧回显原点。')
    raw = echo.read_bytes()
    after, native_after = echo.stat(), source.stat()
    if ((before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns)
            or len(raw) != after.st_size
            or (native_after.st_size, native_after.st_mtime_ns) != (evidence['source_bytes'], evidence['source_mtime_ns'])):
        raise ValueError('读取期间_A或NTXT已变化，不能组合坐标证据。')
    # 只消费ASCII标签和数字；本机ANSI文字可作为原始字节证据保留。
    lines = raw.decode('cp1252').splitlines()
    dates = [re.fullmatch(r'\*\s*Date:\s*(\d{2}/\d{2}/\d{4})\s+Time:\s*(\d{2}:\d{2})\s*', line)
             for line in lines if re.match(r'\*\s*Date:', line)]
    minute = datetime.fromtimestamp(before.st_mtime_ns / 1e9).strftime('%m/%d/%Y %H:%M')
    if len(dates) != 1 or dates[0] is None or ' '.join(dates[0].groups()) != minute:
        raise ValueError('NTXT页头生成时间与_A/NTXT文件快照不符。')
    if [line.split()[1:] for line in lines if line[:4] == 'VERS'] != [['11.00000']]:
        raise ValueError('NTXT坐标证据不是唯一的2019/11.00000版本。')
    if [line.split()[1:] for line in lines if line[:4] == 'UN06'] != [['in.', 'F', 'ENGLISH']]:
        raise ValueError('NTXT局部几何单位不是已核实的in./F/ENGLISH。')
    expected_units = {'UNIT': [1.] * 7 + [144.],
                      'UN01': [1., 1., 1., .08333, 1., 1., 1., 1.],
                      'UN02': [.08333, .08333, 1., 1., 1., 0.]}
    for tag, expected in expected_units.items():
        rows = [line for line in lines if line[:4] == tag]
        if len(rows) != 1 or len(rows[0]) != 8 + 10 * len(expected) or rows[0][4:8] != ' ' * 4:
            raise ValueError('NTXT长度单位转换量缺失、重复或固定列格式未知。')
        values = [float(rows[0][i:i + 10]) for i in range(8, len(rows[0]), 10)]
        if any(not math.isfinite(a) or abs(a - b) > .0000051 for a, b in zip(values, expected)):
            raise ValueError('NTXT单位标签与已核实的英制转换量冲突。')
    blocks = []
    for index, line in enumerate(lines):
        if line[:4] != 'ELMT':
            continue
        rows = lines[index:index + 8]
        if [row[:4] for row in rows] != ['ELMT'] + [f'EL{i:02d}' for i in range(1, 8)]:
            raise ValueError('NTXT局部几何绑定要求完整、顺序一致的ELMT/EL01-EL07主卡。')
        blocks.append((_ntxt_cells(line), index + 1))
    if len(blocks) != len(elements):
        raise ValueError('NTXT单元数量与当前_A不同，不能组合坐标证据。')
    previous, matched = [None, None], 0
    for index, ((cells, line_number), element) in enumerate(zip(blocks, elements), 1):
        for column, field in enumerate(('n1', 'n2', 'dx', 'dy', 'dz', 'diameter_mm', 'thickness_mm')):
            value, cell = cells[column]
            if column < 2:
                if value != element[field]:
                    raise ValueError(f'NTXT第{index}单元节点与当前_A不同。')
            else:
                if column < 5 and value is None:
                    value, cell = 0., '0.0000'
                elif column >= 5:
                    if value is None:
                        inherited = previous[column - 5]
                        if inherited is None:
                            raise ValueError('NTXT首截面继承缺失，不能绑定坐标证据。')
                        value, cell = inherited
                    else:
                        previous[column - 5] = (value, cell)
                actual = element[field] / 25.4
                if abs(value - actual) > _ntxt_print_tolerance(cell) + abs(actual) * 1e-7 + 1e-8:
                    raise ValueError(f'NTXT第{index}单元{field}与当前_A不同（回显行{line_number}）。')
            matched += 1
    counts = [(index + 1, line) for index, line in enumerate(lines) if line[:4] == 'COOR']
    coordinate_rows = [(index + 1, line) for index, line in enumerate(lines) if re.fullmatch(r'CO\d\d', line[:4])]
    # 当前仅实证一分量、COOR=1与一行CO01；不猜多个起点的换行/打包方式。
    if len(groups) != 1 or len(counts) != 1 or len(coordinate_rows) != 1 or coordinate_rows[0][1][:4] != 'CO01':
        raise ValueError('NTXT未提供已核实的一分量一行CO01坐标布局。')
    count_cells = _ntxt_cells(counts[0][1])
    if count_cells[0][0] != 1 or any(v is not None for v, _ in count_cells[1:]):
        raise ValueError('NTXT全局坐标计数无效或存在未知附加字段。')
    coordinate_cells = _ntxt_cells(coordinate_rows[0][1])
    node = coordinate_cells[0][0]
    if node is None or node != int(node) or int(node) not in groups[0]:
        raise ValueError('NTXT显式起点不属于当前_A连通分量。')
    if any(value is None or not cell or value != 0. for value, cell in coordinate_cells[1:4]):
        raise ValueError('NTXT零起点读取要求XYZ均显式为零；缺失或非零坐标的单位仍待核实。')
    if any(value is not None for value, _ in coordinate_cells[4:]):
        raise ValueError('CO01含未知附加坐标，不能静默忽略。')
    proof = {'source': str(echo), 'sha256': hashlib.sha256(raw).hexdigest(), 'bytes': len(raw),
             'mtime_ns': after.st_mtime_ns, 'generation_minute': minute,
             'binding': 'same_basename_directory_exact_mtime_header_minute_and_all_local_geometry',
             'matched_local_geometry_fields': matched,
             'coordinate_rows': [{'line_1based': number, 'raw': line} for number, line in counts + coordinate_rows],
             'coordinate_unit': 'unit_invariant_explicit_zero', 'binary_origin_layout_verified': False}
    return [{'id': int(node), 'xyz_mm': [0., 0., 0.]}], proof


def read_geometry(path):
    """返回毫米制原生单元、显式全局起点及重建坐标；缺原点时保持未验证。"""
    data, evidence = _native_data(path)
    if not data.startswith(SIGNATURE):
        raise ValueError('原生格式/版本签名不匹配2019 11.00，拒绝按已知偏移读取。')
    if len(data) < HEADER_BYTES:
        raise ValueError('原生_A头记录被截断。')
    count = struct.unpack_from('<i', data, 32)[0]
    if not 1 <= count <= MAX_ELEMENTS:
        raise ValueError('原生NUMELT超出1..32000范围。')
    end_elements = HEADER_BYTES + ELEMENT_BYTES * count
    if end_elements > len(data):
        raise ValueError('原生元素记录越过文件末尾。')
    # 全部标签+紧邻22项换算量构成唯一单位记录；不凭ENGLISH单词假定长度单位。
    if data.count(UNIT_LABELS) != 1:
        raise ValueError('当前原生几何读取只核验已知2019英制单位记录，未知/重复单位记录拒绝读取。')
    units_offset = data.index(UNIT_LABELS)
    if units_offset - 88 < end_elements:
        raise ValueError('原生单位记录与元素记录重叠。')
    factors = struct.unpack_from('<22f', data, units_offset - 88)
    if any(not math.isfinite(a) or abs(a - b) > 1e-5 for a, b in zip(factors, UNIT_FACTORS)):
        raise ValueError('原生单位标签与换算系数不匹配，不能按英寸解释几何。')
    elements, previous_section = [], [None, None]
    for index in range(count):
        values = list(struct.unpack_from('<7f', data, HEADER_BYTES + ELEMENT_BYTES * index))
        if not all(math.isfinite(v) for v in values):
            raise ValueError(f'原生第{index + 1}单元含非有限几何值。')
        n1, n2 = values[:2]
        if any(v != int(v) or not 1 <= v <= 32000 for v in (n1, n2)) or n1 == n2:
            raise ValueError(f'原生第{index + 1}单元节点无效。')
        delta = [0.0 if _blank(v) else v * 25.4 for v in values[2:5]]
        for position in (5, 6):
            if _blank(values[position]):
                values[position] = previous_section[position - 5]
            else:
                previous_section[position - 5] = values[position]
        diameter, wall = values[5:7]
        if diameter is None or wall is None or not 0 < wall < diameter / 2:
            raise ValueError(f'原生第{index + 1}单元截面继承缺失或尺寸无效。')
        if math.hypot(*delta) <= 0:
            raise ValueError(f'原生第{index + 1}单元为零长度。')
        elements.append({'id': index + 1, 'n1': int(n1), 'n2': int(n2),
                         **dict(zip(('dx', 'dy', 'dz'), delta)),
                         'diameter_mm': diameter * 25.4, 'thickness_mm': wall * 25.4})
    adjacency, groups = _groups(elements)
    # 已验证的2019坐标附加块位于EOF，严格接收“一分量一原点”。
    # 块长度由实际图分量数推导，再检查计数、节点、有限数和分量覆盖；不扫描猜偏移。
    origin_offset = len(data) - 4 - 16 * len(groups)
    origins, diagnostics, origin_evidence = [], [], {}
    origin_source = None
    if origin_offset >= end_elements and struct.unpack_from('<i', data, origin_offset)[0] == len(groups):
        for index in range(len(groups)):
            node, *xyz = struct.unpack_from('<4f', data, origin_offset + 4 + index * 16)
            if not all(math.isfinite(v) for v in (node, *xyz)) or node != int(node) or int(node) not in adjacency:
                raise ValueError('原生全局坐标块节点无效或包含非有限值。')
            origins.append({'id': int(node), 'xyz_mm': [v * 25.4 for v in xyz]})
        origin_ids = {n['id'] for n in origins}
        if len(origin_ids) != len(origins) or any(len(origin_ids.intersection(g)) != 1 for g in groups):
            raise ValueError('原生全局起点重复或未逐一覆盖连通分量。')
        origin_source = 'native_A_EOF_coordinate_block'
    else:
        try:
            origins, origin_evidence = _ntxt_zero_origin(evidence, elements, groups)
            origin_source = 'same_generation_NTXT_explicit_zero'
        except (ValueError, OSError, UnicodeError) as exc:
            diagnostics.append('未识别出每个连通分量的显式全局坐标；缺失/部分/其他版本坐标块不能默认为零。')
            origin_evidence = {'accepted': False, 'reason': str(exc)}
    positions = {}
    for origin in origins:
        start = origin['id']; positions[start] = origin['xyz_mm']; queue = deque([start])
        while queue:
            node = queue.popleft()
            for other, delta in adjacency[node]:
                point = [a + b for a, b in zip(positions[node], delta)]
                if other in positions:
                    if math.dist(point, positions[other]) > .1:
                        diagnostics.append(f'原生节点{other}存在大于0.1mm的闭环几何不一致。')
                else:
                    positions[other] = point; queue.append(other)
    native_nodes = [{'id': node, 'xyz_mm': point} for node, point in sorted(positions.items())]
    return {'format': FORMAT, 'units': 'mm', 'elements': elements, 'nodes': native_nodes,
            'origins': origins, 'origins_complete': len(origins) == len(groups), 'origin_source': origin_source,
            'connected_components': groups, 'diagnostics': sorted(set(diagnostics)),
            'evidence': {**evidence, 'native_sha256': hashlib.sha256(data).hexdigest(),
                         'native_bytes': len(data), 'element_offset': HEADER_BYTES,
                         'element_stride': ELEMENT_BYTES,
                         'origin_block_offset': origin_offset if origin_source == 'native_A_EOF_coordinate_block' else None,
                         'origin_source': origin_source, 'origin_witness': origin_evidence,
                         'native_unit_record_offset': units_offset - 88,
                         'version_guard': '完整32字节2019签名及已知固定几何记录布局'}}


def verify_native_geometry(native_path, model):
    """对照源模型核验原生局部几何和世界坐标；不验证材料、约束或应力结果。"""
    source_sha = model.get('sha256') if isinstance(model, dict) else None
    if source_sha is None and isinstance(model, dict):
        source_sha = hashlib.sha256(json.dumps(model, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()
    result = {'verified': False, 'checks': [], 'failures': [], 'counts': {},
              'source_sha256': source_sha, 'native_sha256': None,
              'native_nodes': [], 'native_elements': [], 'engineering_ready': False,
              'native_solver_verified': False, 'all_input_conditions_verified': False,
              'verification_scope': ['单元起终节点', 'XYZ中心线增量', '外径/壁厚', '各连通分量全局起点', '原始节点世界坐标及范围'],
              'unverified_fields': ['弯头辅助半径与附加节点', '异径第二截面', '三通/SIF及柔性', '材料/温压/约束/荷载组合'],
              'note': '当前核验节点连通、中心线增量、外径壁厚与世界坐标；辅助管件卡片、材料、工况、边界、错误检查和求解须另行核对。'}

    def checked(scope, field, expected, actual, tolerance=0, **identity):
        matches = (actual is not None and expected == actual) if not tolerance else (
            actual is not None and math.isfinite(float(expected)) and math.isfinite(float(actual)) and abs(expected - actual) <= tolerance)
        row = {'scope': scope, 'field': field, 'requested': expected, 'actual': actual,
               'tolerance': tolerance, 'matches': matches, **identity}
        result['checks'].append(row)
        if not matches:
            result['failures'].append(row)

    try:
        if not isinstance(model, dict) or model.get('units') != 'mm':
            raise ValueError('源模型必须为毫米制对象。')
        native = read_geometry(native_path)
        result['evidence'] = native['evidence']
        result['native_sha256'] = native['evidence']['native_sha256']
        result['native_nodes'] = native['nodes']
        result['native_elements'] = native['elements']
        if native['origin_source'] == 'same_generation_NTXT_explicit_zero':
            result['unverified_fields'].append('当前_A非EOF坐标块二进制布局；全局零起点依据同次生成NTXT显式记录')
        expected_elements = model['elements']
        expected_nodes = {int(n['id']): n['xyz_mm'] for n in model['nodes']}
        if len(expected_nodes) != len(model['nodes']):
            raise ValueError('源模型节点编号重复。')
        checked('count', 'elements', len(expected_elements), len(native['elements']))
        _, expected_groups = _groups(expected_elements)
        checked('count', 'components', len(expected_groups), len(native['connected_components']))
        checked('origins', 'one_origin_per_component', True, native['origins_complete'])
        for index, (expected, actual) in enumerate(zip(expected_elements, native['elements']), 1):
            for field in ('n1', 'n2', 'dx', 'dy', 'dz', 'diameter_mm', 'thickness_mm'):
                checked('element', field, expected[field], actual[field],
                        0 if field in ('n1', 'n2') else .03, element=index)
        for origin in native['origins']:
            point = expected_nodes.get(origin['id'])
            if point is None:
                checked('origin', 'node_exists', True, False, node=origin['id'])
                continue
            for axis, expected, actual in zip('XYZ', point, origin['xyz_mm']):
                checked('origin', axis + '_mm', expected, actual, .1, node=origin['id'])
        positions = {n['id']: n['xyz_mm'] for n in native['nodes']}
        checked('count', 'reconstructed_nodes', len(expected_nodes), len(positions))
        for node, point in expected_nodes.items():
            actual_point = positions.get(node)
            for axis, expected, actual in zip('XYZ', point, actual_point or (None, None, None)):
                checked('node', axis + '_mm', expected, actual, .1, node=node)
        if positions:
            for axis, index in zip('XYZ', range(3)):
                for label, reduce in (('min', min), ('max', max)):
                    checked('bounds', label + '_' + axis + '_mm',
                            reduce(p[index] for p in expected_nodes.values()),
                            reduce(p[index] for p in positions.values()), .1)
        for detail in native['diagnostics']:
            checked('native_structure', detail, '无异常', '待核验')
        result['counts'] = {'elements_expected': len(expected_elements), 'elements_actual': len(native['elements']),
                            'nodes_expected': len(expected_nodes), 'nodes_reconstructed': len(positions),
                            'components_actual': len(native['connected_components']), 'global_origins': len(native['origins']),
                            'checked_elements': min(len(expected_elements), len(native['elements'])),
                            'checked_origin_components': len(native['origins']), 'checked_roots': len(native['origins']),
                            'checked_world_nodes': len(set(positions).intersection(expected_nodes)),
                            'max_world_coordinate_error_mm': max((abs(p[i] - positions[n][i]) for n,p in expected_nodes.items()
                                                                  if n in positions for i in range(3)), default=None)}
        result['verified'] = bool(result['checks']) and not result['failures']
    except (ValueError, KeyError, TypeError, IndexError, OverflowError, OSError, struct.error, zipfile.BadZipFile) as exc:
        result['failures'].append({'scope': 'format', 'field': 'native_geometry_read',
                                   'requested': '受支持且完整的2019原生几何', 'actual': str(exc), 'matches': False})
    result['counts'].update({'checks': len(result['checks']), 'failures': len(result['failures']),
                             'matched': sum(r['matches'] for r in result['checks'])})
    return result
