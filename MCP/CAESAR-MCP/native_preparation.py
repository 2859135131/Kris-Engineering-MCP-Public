"""原生执行前的文件准备；不调用厂商程序，不复制旧求解中间文件或结果。"""

from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path, PureWindowsPath
import stat
import struct
import zipfile

import adapter
import job_store
import native_geometry as ng
from native_names import _member as _c2_member, SQLITE_MAGIC

SCHEMA = 'caesar-native-preparation/1'
MAX_MEMBER_BYTES = ng.MAX_BYTES
MAX_CONTAINER_BYTES = 128 * 1024 * 1024
MAX_MEMBERS = 128
_PREPARED_NAMES = ('cards.json', 'model.cii', 'model.json', 'document.json', 'upstream.json',
                   'source.pdf', 'source.txt', 'e3d-source.txt', 'e3d-source.manifest.json',
                   'installer-config-snapshot.json')
_METADATA_FIELDS = {'job', 'task_job', 'task_name', 'revision', 'native_import_verified',
                    'native_geometry_verified', 'native_rigids_verified', 'native_names_verified',
                    'native_output_ready', 'native_solver_verified', 'stress_analysis_verified',
                    'analysis_complete', 'ready_for_engineering_use'}
_NATIVE_MEMBERS = {'model._a': 'MODEL._A', 'model.c2db': 'MODEL.c2db'}


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _child(job, name):
    found = [path for path in job.iterdir() if path.name.casefold() == name.casefold()]
    if len(found) > 1:
        raise ValueError('当前修订含大小写冲突的同名文件：' + name)
    return found[0] if found else job / name


def _read(path, job, limit=MAX_CONTAINER_BYTES):
    if path.is_symlink() or not path.is_file() or path.resolve().parent != job:
        raise ValueError(path.name + '必须为当前修订内的非链接常规文件。')
    before = path.stat()
    if not 0 < before.st_size <= limit:
        raise ValueError(path.name + '为空或超过准备读取上限。')
    raw = path.read_bytes()
    after = path.stat()
    if len(raw) != before.st_size or (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError(path.name + '在读取时发生变化。')
    return raw


def _native_a(raw):
    if not raw.startswith(ng.SIGNATURE) or len(raw) < ng.HEADER_BYTES:
        raise ValueError('原生_A未匹配已核实的2019/11完整签名。')
    count = struct.unpack_from('<i', raw, 32)[0]
    if not 1 <= count <= ng.MAX_ELEMENTS or len(raw) < 108 + count * ng.ELEMENT_BYTES:
        raise ValueError('原生_A单元计数或已知元素记录长度无效。')


def _safe_member(name):
    if (not name or PureWindowsPath(name).name != name or PureWindowsPath(name).is_absolute()
            or any(character in name for character in '/\\:\x00')
            or any(ord(character) < 32 for character in name)
            or name in ('.', '..') or name.endswith((' ', '.'))
            or name.split('.')[0].upper() in job_store.WINDOWS_RESERVED):
        raise ValueError('C2成员只能是明确的本地文件名，不能带路径、设备名或数据流。')
    return name.casefold()


def _container_members(packed):
    """完整校验ZIP CRC或2019 zlib校验和，只保留MODEL输入白名单到内存。"""
    if not 0 < len(packed) <= MAX_CONTAINER_BYTES:
        raise ValueError('C2容器为空或超过128MiB上限。')
    selected, records, seen, total = {}, [], set(), 0

    def accept(name, raw, evidence):
        nonlocal total
        key = _safe_member(name)
        if key in seen:
            raise ValueError('C2含重复或大小写冲突的成员：' + name)
        seen.add(key)
        total += len(raw)
        if len(records) >= MAX_MEMBERS or not 0 <= len(raw) <= MAX_MEMBER_BYTES or total > MAX_CONTAINER_BYTES:
            raise ValueError('C2成员数量或总展开体积超过受控上限。')
        if key in _NATIVE_MEMBERS:
            selected[_NATIVE_MEMBERS[key]] = raw
        elif key.endswith(('._a', '.c2db')):
            raise ValueError('C2含其他MODEL前缀的原生输入，不能猜测其归属。')
        records.append({'member': name, 'bytes': len(raw), 'sha256': _sha(raw),
                        'selected': key in _NATIVE_MEMBERS, **evidence})

    if zipfile.is_zipfile(io.BytesIO(packed)):
        try:
            with zipfile.ZipFile(io.BytesIO(packed)) as archive:
                infos = archive.infolist()
                if not infos or len(infos) > MAX_MEMBERS or sum(info.file_size for info in infos) > MAX_CONTAINER_BYTES:
                    raise ValueError('ZIP成员数量或总展开体积超过受控上限。')
                names = set()
                for info in infos:
                    key = _safe_member(info.filename)
                    if key in names:
                        raise ValueError('ZIP含重复或大小写冲突的成员。')
                    names.add(key)
                    mode = info.external_attr >> 16
                    if (info.is_dir() or stat.S_ISLNK(mode) or stat.S_IFMT(mode) not in (0, stat.S_IFREG)
                            or info.external_attr & 0x10 or info.flag_bits & 1):
                        raise ValueError('ZIP成员不能是目录、链接、特殊文件或加密条目。')
                    if (not 0 <= info.file_size <= MAX_MEMBER_BYTES
                            or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
                        raise ValueError('ZIP成员体积或压缩格式不受支持。')
                for info in infos:
                    # 读到声明长度外一字节，ZipExtFile在EOF检查CRC，绝不调用extract。
                    with archive.open(info) as stream:
                        raw = stream.read(info.file_size + 1)
                    if len(raw) != info.file_size:
                        raise ValueError('ZIP成员实际长度与声明不符。')
                    accept(info.filename, raw, {'crc32': f'{info.CRC:08x}', 'integrity': 'ZIP_CRC_verified'})
            kind = 'zip'
        except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as exc:
            raise ValueError('C2 ZIP结构、CRC或压缩数据无效：' + str(exc)) from exc
    else:
        offset = 0
        while offset < len(packed):
            if offset + 32 > len(packed) or len(records) >= MAX_MEMBERS:
                raise ValueError('C2成员头被截断或成员数量超限。')
            declared = struct.unpack_from('<I', packed, offset)[0]
            if declared > MAX_CONTAINER_BYTES - total:
                raise ValueError('C2总展开体积超过受控上限。')
            raw, evidence, offset = _c2_member(packed, offset)
            if not records and evidence['member'].casefold() != 'model._a':
                raise ValueError('2019 C2首成员必须为MODEL._A，不能猜测其他版本布局。')
            accept(evidence['member'], raw, {'container_offset': evidence['container_offset'],
                                           'integrity': 'zlib_checksum_and_declared_size_verified'})
        kind = 'C2_2019_zlib'
    if 'MODEL._A' not in selected:
        raise ValueError('C2缺少唯一MODEL._A输入成员。')
    _native_a(selected['MODEL._A'])
    if 'MODEL.c2db' in selected and not selected['MODEL.c2db'].startswith(SQLITE_MAGIC):
        raise ValueError('MODEL.c2db未匹配已核实的SQLite format 3。')
    return selected, {'container': kind, 'container_sha256': _sha(packed), 'members': records,
                      'excluded_members': [record['member'] for record in records if not record['selected']]}


def _write_new(path, raw):
    # exclusive创建同时拒绝链接和并发创建的同名文件，绝不覆盖旧输入。
    with path.open('xb') as stream:
        stream.write(raw)


def create_execution_revision(source_job):
    """同任务预留执行修订，只复制冻结准备输入和原生输入，不激活active。"""
    source = adapter.job_path(source_job)
    context = job_store.identify_task(source)
    if context is None or source.parent.parent.name.casefold() != job_store.task_slug(context['task_name']).casefold():
        raise ValueError('执行修订必须来自同一任务revisions目录，不能为旧job创建另一个顶层任务。')
    snapshots = {}
    for name in _PREPARED_NAMES:
        path = _child(source, name)
        if path.exists() or path.is_symlink():
            snapshots[name] = (path, _read(path, source))
    if not {'cards.json', 'model.cii'}.issubset(snapshots):
        raise ValueError('源修订缺少cards.json或model.cii。')
    payload = json.loads(snapshots['cards.json'][1].decode('utf-8-sig'))
    if not isinstance(payload, dict):
        raise ValueError('cards.json必须为对象。')
    json.dumps(payload, allow_nan=False)
    copied = {name: raw for name, (_, raw) in snapshots.items()}
    native, container_evidence = {}, None
    a_path, db_path, c2_path = (_child(source, name) for name in ('MODEL._A', 'MODEL.c2db', 'model.C2'))
    if a_path.exists() or a_path.is_symlink():
        raw = _read(a_path, source, MAX_MEMBER_BYTES); _native_a(raw)
        snapshots['MODEL._A'] = (a_path, raw); native['MODEL._A'] = raw
        if db_path.exists() or db_path.is_symlink():
            raw = _read(db_path, source, MAX_MEMBER_BYTES)
            if not raw.startswith(SQLITE_MAGIC):
                raise ValueError('旁置c2db未匹配SQLite format 3。')
            snapshots['MODEL.c2db'] = (db_path, raw); native['MODEL.c2db'] = raw
    elif c2_path.exists() or c2_path.is_symlink():
        packed = _read(c2_path, source)
        snapshots['model.C2'] = (c2_path, packed)
        selected, container_evidence = _container_members(packed)
        # 含结果的旧容器不复制到新修订，只落地已验证的输入白名单。
        native = selected if container_evidence['excluded_members'] else {'model.C2': packed}
    else:
        raise ValueError('源修订没有可复制的原生_A或C2输入。')
    source_before = {name: _sha(raw) for name, (_, raw) in snapshots.items()}
    task = job_store.allocate_revision(adapter.ROOT, context['task_name'], parent_job=str(source))
    target = Path(task['job'])
    if target.parent.parent != source.parent.parent:
        raise ValueError('新执行修订未落入源任务，拒绝复制。')
    physical_before = {key: value for key, value in payload.items() if key not in _METADATA_FIELDS}
    prepared = {**payload, **task}
    for key in _METADATA_FIELDS - {'job', 'task_job', 'task_name', 'revision'}:
        if key in prepared or key in ('native_import_verified', 'analysis_complete', 'ready_for_engineering_use'):
            prepared[key] = False
    physical_after = {key: value for key, value in prepared.items() if key not in _METADATA_FIELDS}
    if physical_before != physical_after:
        raise ValueError('创建执行修订时物理输入发生变化。')
    copied['cards.json'] = (json.dumps(prepared, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode('utf-8')
    for name, raw in {**copied, **native}.items():
        _write_new(target / name, raw)
    source_after, source_read_errors = {}, {}
    for name, (path, _) in snapshots.items():
        try:
            source_after[name] = _sha(_read(path, source))
        except (OSError, ValueError) as exc:
            source_after[name] = None
            source_read_errors[name] = str(exc)
    unchanged = source_before == source_after
    evidence = {'schema': SCHEMA, **task, 'source_job': str(source),
                'created_at': datetime.now(timezone.utc).isoformat(),
                'status': 'execution_revision_prepared' if unchanged else 'source_changed_during_preparation',
                'prepared': unchanged, 'source_input_unchanged': unchanged,
                'source_input_fingerprint_before': source_before, 'source_input_fingerprint_after': source_after,
                'source_read_errors': source_read_errors,
                'physical_input_unchanged': physical_before == physical_after,
                'copied_files': {name: _sha(raw) for name, raw in {**copied, **native}.items()},
                'native_container': container_evidence,
                'excluded_source_files': sorted(path.name for path in source.iterdir()
                                                if path.name.casefold() not in {name.casefold() for name in copied | native}),
                'active_revision_changed': False, 'analysis_complete': False}
    proof = target / 'native-preparation.json'
    _write_new(proof, (json.dumps(evidence, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
    return {**evidence, 'preparation_file': str(proof)}


def unpack_native_model(job):
    """只展开当前C2的_A及可选c2db，不写结果、路径成员或已有原生输入。"""
    path = adapter.job_path(job)
    native, database, container = (_child(path, name) for name in ('MODEL._A', 'MODEL.c2db', 'model.C2'))
    if native.exists() or native.is_symlink():
        if container.exists() or container.is_symlink():
            raise ValueError('同时已有_A和C2，不能覆盖或猜测当前原生输入来源。')
        raw = _read(native, path, MAX_MEMBER_BYTES); _native_a(raw)
        members = [{'member': native.name, 'sha256': _sha(raw), 'bytes': len(raw)}]
        if database.exists() or database.is_symlink():
            raw = _read(database, path, MAX_MEMBER_BYTES)
            if not raw.startswith(SQLITE_MAGIC):
                raise ValueError('旁置c2db未匹配SQLite format 3。')
            members.append({'member': database.name, 'sha256': _sha(raw), 'bytes': len(raw)})
        return {'status': 'already_unpacked', 'job': str(path), 'native_a': str(native),
                'c2db': str(database) if len(members) > 1 else None, 'extracted_members': [],
                'existing_members': members, 'all_input_conditions_verified': False}
    if database.exists() or database.is_symlink():
        raise ValueError('已有孤立c2db，不能覆盖或与另一个C2混配。')
    packed = _read(container, path)
    selected, evidence = _container_members(packed)
    if _sha(_read(container, path)) != evidence['container_sha256']:
        raise ValueError('C2在校验时发生变化，未展开原生输入。')
    for name, raw in selected.items():
        _write_new(path / name, raw)
    return {'status': 'native_inputs_unpacked', 'job': str(path), 'native_a': str(path / 'MODEL._A'),
            'c2db': str(path / 'MODEL.c2db') if 'MODEL.c2db' in selected else None,
            **evidence, 'extracted_members': [{'member': name, 'sha256': _sha(raw), 'bytes': len(raw)}
                                             for name, raw in selected.items()],
            'all_input_conditions_verified': False}


def write_initial_controlu(job):
    """写本机2019普通Piping入口已核实的656字节初始CONTROLU；只使用MODEL。"""
    path = adapter.job_path(job)
    prefix = str(path / 'MODEL').upper()
    encoded = prefix.encode('utf-16-le')
    units = len(encoded) // 2
    if not path.is_absolute() or '\x00' in prefix or not 0 < units < 260:
        raise ValueError('CONTROLU的绝对MODEL前缀须小于260个UTF-16代码单元且不含NUL。')
    raw = encoded.ljust(520, b'\x00') + struct.pack('<34i', units, *([0] * 33))
    control = _child(path, 'CONTROLU')
    status = 'initial_controlu_created'
    if control.exists() or control.is_symlink():
        if _read(control, path, 656) != raw:
            raise ValueError('已有CONTROLU与当前MODEL初始记录不同，不能覆盖。')
        status = 'initial_controlu_already_present'
    else:
        _write_new(control, raw)
    return {'status': status, 'job': str(path), 'path': str(control), 'prefix': prefix,
            'utf16_code_units': units, 'bytes': len(raw), 'sha256': _sha(raw),
            'layout': '260 WCHAR UTF16LE + length int32 + 33 zero int32; 656 bytes',
            'layout_evidence': ['runs/native-c2-controlu-writer-flow.json',
                                'runs/native-c2-controlu-initial-header-callers.json'],
            'native_program_invoked': False}
