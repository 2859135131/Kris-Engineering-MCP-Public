"""只读核验2019原生名称存储：固定元素UID与内存SQLite精确关联，不验证GUI渲染。"""

import hashlib
import json
from pathlib import Path, PureWindowsPath
import sqlite3
import struct
import zlib

import cii_v2
import native_geometry as ng


FORMAT = 'CAESAR II 2019 / 11.00 guarded element name storage subset'
ELEMENT_RECORD_OFFSET = 108
UID_OFFSET = 260
SQLITE_MAGIC = b'SQLite format 3\x00'
TABLE_SCHEMA = [(0, 'ElementID', 'INTEGER64', 0, None, 1),
                (1, 'elementName', 'VARCHAR(500)', 0, None, 0),
                (2, 'Included', 'INTEGER', 1, '0', 0)]


def _read_file(path):
    if not path.is_file() or not 0 < path.stat().st_size <= ng.MAX_BYTES:
        raise ValueError('原生名称输入须为64MiB以内的非空常规文件。')
    return path.read_bytes()


def _member(data, offset):
    """按32字节头和声明压缩长前进，不扫描寻找zlib头或成员名称。"""
    if offset < 0 or offset + 32 > len(data):
        raise ValueError('C2成员头被截断。')
    size, compressed = struct.unpack_from('<II', data, offset)
    if not 0 < size <= ng.MAX_BYTES or not 0 < compressed <= len(data) - offset - 32:
        raise ValueError('C2名称成员的原文/压缩长度越界。')
    packed = data[offset + 32:offset + 32 + compressed]
    decoder = zlib.decompressobj()
    try:
        expanded = decoder.decompress(packed, size + 265)
    except zlib.error as exc:
        raise ValueError('C2名称成员压缩数据无效。') from exc
    if (not decoder.eof or decoder.unconsumed_tail or decoder.unused_data
            or len(expanded) != size + 264 or struct.unpack_from('<I', expanded)[0] != 264):
        raise ValueError('C2名称成员的264字节元数据或解压长度不符。')
    name_raw = expanded[4:264].split(b'\x00', 1)[0]
    try:
        name = name_raw.decode('cp1252')
    except UnicodeError as exc:
        raise ValueError('C2名称成员名不能解码。') from exc
    if (not name or len(name_raw) == 260 or PureWindowsPath(name).name != name
            or '/' in name or '\\' in name):
        raise ValueError('C2名称成员须为明确的本地文件名，不能带路径。')
    raw = expanded[264:]
    return raw, {'member': name, 'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest(),
                 'container_offset': offset, 'compressed_bytes': compressed,
                 'compressed_sha256': hashlib.sha256(packed).hexdigest()}, offset + 32 + compressed


def _load(path):
    source = Path(path).resolve(strict=True)
    packed = _read_file(source)
    digest = hashlib.sha256(packed).hexdigest()
    if packed.startswith(ng.SIGNATURE):
        if source.suffix.lower() != '._a':
            raise ValueError('展开原生输入须为明确的_A文件，不能猜配对数据库名称。')
        database_path = source.with_suffix('.c2db')
        if database_path.is_symlink() or database_path.resolve().parent != source.parent:
            raise ValueError('配对c2db必须位于展开_A旁且不能指向其他目录。')
        database = _read_file(database_path)
        members = [{'member': source.name, 'source': str(source), 'bytes': len(packed), 'sha256': digest},
                   {'member': database_path.name, 'source': str(database_path), 'bytes': len(database),
                    'sha256': hashlib.sha256(database).hexdigest()}]
        return packed, database, {'source': str(source), 'container': 'raw_A_and_sibling_c2db',
                                  'container_sha256': digest, 'members': members}
    if source.suffix.lower() != '.c2':
        raise ValueError('名称核验仅支持本机2019两成员C2或展开_A及旁置c2db。')
    native, a_evidence, offset = _member(packed, 0)
    database, db_evidence, offset = _member(packed, offset)
    if offset != len(packed):
        raise ValueError('C2并非已确认的_A+c2db两成员布局，拒绝额外数据或成员。')
    a_name, db_name = PureWindowsPath(a_evidence['member']), PureWindowsPath(db_evidence['member'])
    if (a_name.suffix.lower() != '._a' or db_name.suffix.lower() != '.c2db'
            or a_name.stem.casefold() != db_name.stem.casefold()):
        raise ValueError('C2必须按顺序包含同名_A与c2db，不能猜成员归属。')
    return native, database, {'source': str(source), 'container': 'C2_2019_zlib_A_and_c2db',
                              'container_sha256': digest, 'members': [a_evidence, db_evidence]}


def _database_rows(data):
    """只deserialize到内存；SQL与表名固定，不打开或写入原数据库。"""
    if not data.startswith(SQLITE_MAGIC):
        raise ValueError('原生c2db不是已确认的SQLite format 3。')
    connection = sqlite3.connect(':memory:')
    try:
        connection.deserialize(data)
        connection.execute('PRAGMA query_only = ON')
        connection.execute('PRAGMA trusted_schema = OFF')
        query_only = connection.execute('PRAGMA query_only').fetchone()
        if query_only != (1,):
            raise ValueError('内存数据库未进入只读查询状态。')
        table = connection.execute("SELECT type FROM sqlite_schema WHERE name = 'Elements'").fetchall()
        schema = connection.execute('PRAGMA table_info(Elements)').fetchall()
        if table != [('table',)] or schema != TABLE_SCHEMA:
            raise ValueError('SQLite Elements表结构不是已确认的2019格式。')
        if connection.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
            raise ValueError('原生c2db完整性检查未通过。')
        count = connection.execute('SELECT COUNT(*) FROM Elements').fetchone()[0]
        if not 1 <= count <= ng.MAX_ELEMENTS:
            raise ValueError('原生名称记录数超出1..32000范围。')
        rows = connection.execute('SELECT ElementID, elementName, Included FROM Elements ORDER BY ElementID LIMIT 32001').fetchall()
        if len(rows) != count:
            raise ValueError('SQLite名称记录计数不一致。')
        result = {}
        for uid, name, included in rows:
            if (type(uid) is not int or uid == 0 or uid in result or not isinstance(name, str)
                    or len(name) > 500 or type(included) is not int):
                raise ValueError('SQLite名称UID重复/为空，或名称/Included类型超出已确认范围。')
            result[uid] = {'uid': uid, 'element_name': name, 'included': included}
        return result, {'query_only': True, 'in_memory_deserialize': True, 'table': 'Elements',
                        'schema': [list(row) for row in schema], 'rows': count}
    finally:
        connection.close()


def read_names(path):
    """只按已验证的固定UID偏移关联全部元素，不扫描可能的名字或整数。"""
    native, database, evidence = _load(path)
    geometry = ng.read_geometry(path)
    native_sha = hashlib.sha256(native).hexdigest()
    if (native_sha != geometry['evidence']['native_sha256']
            or evidence['container_sha256'] != geometry['evidence']['container_sha256']):
        raise ValueError('两次读取的原生模型指纹不一致，拒绝组合证据。')
    count = len(geometry['elements'])
    if (ELEMENT_RECORD_OFFSET + 72 != ng.HEADER_BYTES or UID_OFFSET + 8 > ng.ELEMENT_BYTES
            or ELEMENT_RECORD_OFFSET + count * ng.ELEMENT_BYTES > geometry['evidence']['native_unit_record_offset']):
        raise ValueError('原生UID固定记录布局越界或与单位记录重叠。')
    uids = [struct.unpack_from('<q', native, ELEMENT_RECORD_OFFSET + index * ng.ELEMENT_BYTES + UID_OFFSET)[0]
            for index in range(count)]
    if 0 in uids or len(set(uids)) != count:
        raise ValueError('原生_A的元素UID为0或不唯一，拒绝名称关联。')
    rows, database_evidence = _database_rows(database)
    names = []
    for index, (uid, element) in enumerate(zip(uids, geometry['elements']), 1):
        row = rows.get(uid)
        names.append({'native_element_index': index, 'native_uid': uid,
                      'uid_offset': ELEMENT_RECORD_OFFSET + (index - 1) * ng.ELEMENT_BYTES + UID_OFFSET,
                      'n1': element['n1'], 'n2': element['n2'], 'database_row_present': row is not None,
                      'element_name': row['element_name'] if row else None,
                      'included': row['included'] if row else None})
    return {'format': FORMAT, 'names': names, 'database_count': len(rows),
            'uid_sets_equal': set(uids) == set(rows), 'missing_database_uids': sorted(set(uids) - set(rows)),
            'orphan_database_uids': sorted(set(rows) - set(uids)),
            'evidence': {**evidence, 'native_a_sha256': native_sha,
                'c2db_sha256': hashlib.sha256(database).hexdigest(), 'geometry_guard': geometry['evidence'],
                'element_record_offset': ELEMENT_RECORD_OFFSET, 'element_stride': ng.ELEMENT_BYTES,
                'uid_offset_within_record': UID_OFFSET, 'uid_storage': 'int64 little endian',
                'association_mode': 'fixed_A_element_UID_equals_Elements_ElementID',
                'database': database_evidence}}


def verify_native_names(path, model):
    """核对现代writer名称的实际存储；不修改旧模型，也不验证GUI画面或应力。"""
    result = {'verified': False, 'checks': [], 'failures': [], 'counts': {}, 'evidence': {},
              'source_sha256': None, 'native_sha256': None, 'c2db_sha256': None,
              'native_names': [], 'engineering_ready': False, 'native_solver_verified': False,
              'all_input_conditions_verified': False, 'native_view_observed': False,
              'verification_scope': ['固定元素UID与SQLite名称精确关联', '全部元件名称', 'Included=0'],
              'unverified_fields': ['当前GUI渲染与可见性', '管件实体外形', '重量物理正确性', '温压材料与应力结果'],
              'note': '本核验仅证明名称存储；旧版本无前缀时可报告mismatch，不改写原文件。'}

    def checked(scope, field, wanted, actual, **identity):
        row = {'scope': scope, 'field': field, 'requested': wanted, 'actual': actual,
               'matches': actual is not None and wanted == actual, **identity}
        result['checks'].append(row)
        if not row['matches']:
            result['failures'].append(row)

    try:
        if not isinstance(model, dict) or model.get('units') != 'mm' or not isinstance(model.get('elements'), list) or not model['elements']:
            raise ValueError('名称核验需要现代毫米制source_model及非空单元列表。')
        expected = model['elements']
        ids = [e['id'] for e in expected]
        if (len(expected) > ng.MAX_ELEMENTS or any(type(value) is not int or value <= 0 for value in ids)
                or len(set(ids)) != len(ids)
                or any(type(e.get(key)) is not int or not 1 <= e[key] <= 32000 for e in expected for key in ('n1', 'n2'))):
            raise ValueError('源单元ID须为唯一正整数。')
        native = read_names(path)
        result['evidence'] = native['evidence']
        result['native_names'] = native['names']
        result['native_sha256'] = native['evidence']['native_a_sha256']
        result['c2db_sha256'] = native['evidence']['c2db_sha256']
        result['source_sha256'] = hashlib.sha256(json.dumps(model, ensure_ascii=False, sort_keys=True, allow_nan=False).encode('utf-8')).hexdigest()
        checked('count', 'elements', len(expected), len(native['names']))
        checked('count', 'database_rows', len(native['names']), native['database_count'])
        checked('association', 'uid_sets_equal', True, native['uid_sets_equal'])
        for index, (element, actual) in enumerate(zip(expected, native['names']), 1):
            identity = {'element_index': index, 'element_id': element['id'], 'native_uid': actual['native_uid']}
            for key in ('n1', 'n2'):
                checked('element_identity', key, element[key], actual[key], **identity)
            checked('association', 'database_row_present', True, actual['database_row_present'], **identity)
            checked('name', 'Included', 0, actual['included'], **identity)
            name = str(cii_v2.element_name(element)).encode('ascii', errors='replace').decode('ascii')[:500]
            checked('name', 'element_name', name, actual['element_name'], **identity)
        result['counts'] = {'elements_expected': len(expected), 'elements_actual': len(native['names']),
            'database_rows': native['database_count'], 'checked_names': min(len(expected), len(native['names'])),
            'uid_joined': sum(row['database_row_present'] for row in native['names']),
            'missing_database_uids': len(native['missing_database_uids']),
            'orphan_database_uids': len(native['orphan_database_uids']),
            'included_zero': sum(row['included'] == 0 for row in native['names']),
            'names_matched': sum(c['matches'] for c in result['checks'] if c['field'] == 'element_name')}
        result['verified'] = bool(result['checks']) and not result['failures']
        result['status'] = 'native_names_match' if result['verified'] else 'native_names_mismatch'
    except (ValueError, KeyError, TypeError, IndexError, OverflowError, OSError, struct.error, sqlite3.Error, AttributeError) as exc:
        result['failures'].append({'scope': 'format', 'field': 'native_name_read',
            'requested': '受支持且完整的2019原生名称存储', 'actual': str(exc), 'matches': False})
        result['status'] = 'native_names_unverified'
    result['counts'].update(checks=len(result['checks']), failures=len(result['failures']),
                            matched=sum(c['matches'] for c in result['checks']))
    return result
