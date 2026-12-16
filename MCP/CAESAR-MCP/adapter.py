"""CAESAR II 2019 适配层，读取 E3D TXT、生成可追溯的 CII 卡片。"""

import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import time

import job_store

ROOT = Path(__file__).resolve().parent
INSTALL = Path(os.environ.get('CAESAR_INSTALL_DIR', r'C:\Program Files (x86)\Intergraph CAS\CAESAR II 2019'))
FIELDS = ('ELMT', 'N1', 'N2', 'DX', 'DY', 'DZ', 'DIAM', 'THK', 'ANCH', 'BEND', 'BRAD', 'RIGID')


def read_matrix(filename):
    """严格读取12E13.6，并检查节点、截面和闭环坐标。"""
    path = Path(filename).resolve(strict=True)
    raw = path.read_bytes()
    lines = raw.decode('ascii').splitlines()
    elements = []
    seen_edges = set()
    coordinates = {}
    adjacency = {}
    for row, line in enumerate(lines, 1):
        if len(line) != 156:
            raise ValueError(f'第 {row} 行应为156字符的12E13.6。')
        values = [float(line[i:i + 13]) for i in range(0, 156, 13)]
        if not all(math.isfinite(v) for v in values):
            raise ValueError('交换文件包含非有限值。')
        data = dict(zip(FIELDS, values))
        if any(data[k] != int(data[k]) for k in ('ELMT', 'N1', 'N2', 'ANCH', 'BEND', 'RIGID')):
            raise ValueError('编号与标志必须为整数。')
        if data['ELMT'] != row or min(data['N1'], data['N2']) <= 0 or data['N1'] == data['N2']:
            raise ValueError('单元编号或节点编号无效。')
        if any(data[k] not in (0, 1) for k in ('ANCH', 'BEND', 'RIGID')):
            raise ValueError('标志必须为0或1。')
        if not 0 < data['THK'] < data['DIAM'] / 2 or math.hypot(data['DX'], data['DY'], data['DZ']) <= 0:
            raise ValueError('截面或单元长度无效。')
        n1, n2 = int(data['N1']), int(data['N2'])
        if max(n1, n2) > 32000:
            raise ValueError('当前适配层将节点范围限制为1..32000。')
        edge = tuple(sorted((n1, n2)))
        if edge in seen_edges:
            raise ValueError('存在重复节点对单元。')
        seen_edges.add(edge)
        delta = [data[k] for k in ('DX', 'DY', 'DZ')]
        adjacency.setdefault(n1, []).append((n2, delta))
        adjacency.setdefault(n2, []).append((n1, [-v for v in delta]))
        elements.append(data)
    if not elements:
        raise ValueError('TXT没有单元。')
    components = 0
    for root in adjacency:
        if root in coordinates:
            continue
        components += 1
        coordinates[root] = [0.0] * 3
        queue = [root]
        for node in queue:
            for neighbour, delta in adjacency[node]:
                target = [a + b for a, b in zip(coordinates[node], delta)]
                if neighbour in coordinates:
                    if math.dist(coordinates[neighbour], target) > 0.05:
                        raise ValueError('闭环节点坐标不一致。')
                else:
                    coordinates[neighbour] = target
                    queue.append(neighbour)
    manifest_path = path.with_suffix('.manifest.json')
    manifest = json.loads(manifest_path.read_text(encoding='utf-8')) if manifest_path.exists() else None
    if manifest and manifest.get('units') != 'mm':
        raise ValueError('伴随清单的单位应为mm。')
    return {'source': str(path), 'sha256': hashlib.sha256(raw).hexdigest(), 'units': 'mm',
            'elements': elements, 'relative_nodes_mm': coordinates, 'connected_components': components,
            'manifest': manifest, 'note': '按 E3D 导出约定解释为mm，X=东/Y=上/Z=负北。'}


def numeric_lines(values, integer=False):
    fmt = (lambda v: f'{int(v):13d}') if integer else (lambda v: f'{float(v):13.6E}')
    return ['  ' + ''.join(fmt(v) for v in values[i:i + 6]) for i in range(0, len(values), 6)]


def cii_text(model, cards):
    """按11.00原生接口格式写卡片，内部统一采用英制并显式换算。"""
    psi_per_mpa = 145.03773773
    rho_factor = 0.000036127292
    lines = ['#$ VERSION', '  ' + f'{5.0:13.6E}{11.0:13.6E}{1252:8d}']
    titles = ['E3D TXT -> CAESAR MCP demonstration', 'Source SHA256 ' + model['sha256'][:48],
              'Engineering conditions: see cards.json; DEMONSTRATION ONLY']
    lines += ['  ' + (titles[i] if i < len(titles) else '').ljust(75) for i in range(60)]
    lines += ['#$ CONTROL'] + numeric_lines([len(model['elements']), 0, 0, 0, 0, 0], True)
    lines += numeric_lines([0, 0, 0, 1, 0, 0, 0, 0, 0, 1, 0, 0, 0], True)
    lines += ['#$ ELEMENTS']
    for index, element in enumerate(model['elements']):
        values = [0.0] * 53
        values[:7] = [element['N1'], element['N2'], *[element[k] / 25.4 for k in ('DX', 'DY', 'DZ', 'DIAM', 'THK')]]
        values[7] = cards['insulation_mm'] / 25.4
        values[8] = cards['corrosion_mm'] / 25.4
        values[9] = cards['temperature_c'] * 1.8 + 32
        values[18] = cards['pressure_mpa'] * psi_per_mpa
        values[27:33] = [cards['elastic_modulus_mpa'] * psi_per_mpa, cards['poisson_ratio'],
                         cards['pipe_density_kg_m3'] * rho_factor,
                         cards['insulation_density_kg_m3'] * rho_factor,
                         cards['fluid_density_kg_m3'] * rho_factor, cards['mill_tolerance_percent']]
        values[36] = cards['elastic_modulus_mpa'] * psi_per_mpa
        values[45] = 1.0
        values[46:48] = [9999.99, 9999.99]
        lines += numeric_lines(values)
        lines += ['           0 ', '           0 ', '             -1           -1']
        pointers = [0] * 15
        if index == 0:
            pointers[3] = pointers[9] = 1
        lines += numeric_lines(pointers, True)
    lines += ['#$ AUX_DATA', '#$ BEND', '#$ RIGID', '#$ EXPJT', '#$ RESTRANT']
    for i in range(6):
        row = [cards['anchor_node'], 1, 1e12, 0, 0, 0, 0, 0, 0] if i == 0 else [0] * 9
        lines += numeric_lines(row)
        lines += ['           0 ', '           0 ']
    lines += ['#$ DISPLMNT', '#$ FORCMNT', '#$ UNIFORM', '#$ WIND', '#$ OFFSETS', '#$ ALLOWBLS']
    allowed = [0.0] * 153
    allowed[:4] = [cards['allowable_mpa'] * psi_per_mpa] * 4
    allowed[4:8] = [1.0] * 4
    allowed[8] = cards['yield_mpa'] * psi_per_mpa
    allowed[11] = 3  # B31.3，2019手册中定义的代码编号。
    allowed[12:18] = [cards['allowable_mpa'] * psi_per_mpa] * 6
    allowed[18:24] = [1.0] * 6
    lines += numeric_lines(allowed)
    lines += ['#$ SIF&TEES', '#$ REDUCERS', '#$ FLANGES', '#$ EQUIPMNT', '#$ MISCEL_1']
    lines += numeric_lines([1] * len(model['elements']))  # 每个单元均需一个材料库编号。
    lines += ['              0            0            0            0       0.0000            0',
              '              0            0' + f'{cards["ambient_c"] * 1.8 + 32:13.6E}' + '     0.000000            0            0',
              '              0            0            0            0       0.0000            0',
              '              3', '#$ UNITS']
    lines += numeric_lines([1, 1, 1, 1, 1 / 12, 1, 1, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 144, 1 / 12, 1 / 12, 1, 1])
    labels = ['ENGLISH        ', 'OFF', 'in.', 'lb.', 'lbm', 'in.lb.', 'ft.lb.', 'lb./sq.in.', 'F', ' ',
              'lb./sq.in.', 'lb./sq.in.', 'lb./cu.in.', 'lb./cu.in.', 'lb./cu.in.', 'lb./in.',
              'in.lb./deg', 'lb./in.', "g's", 'lb./sq.ft.', 'ft.', 'ft.', 'in.', 'in.']
    lines += ['  ' + label for label in labels]
    return '\r\n'.join(lines) + '\r\n'


def prepare(filename, cards, demo=False):
    model = read_matrix(filename)
    if model['connected_components'] != 1:
        raise ValueError('当前试验入口需单一连通管系。')
    if any(e[k] for e in model['elements'] for k in ('ANCH', 'BEND', 'RIGID')):
        raise ValueError('当前CII试验入口支持直管几何，需要单独适配弯头、刚性段和源约束。')
    if int(cards['anchor_node']) not in model['relative_nodes_mm']:
        raise ValueError('固定节点不在模型中。')
    if cards['temperature_c'] != cards['ambient_c']:
        raise ValueError('当前自定义材料试验要求温度等于安装温度，热膨胀库适配待验证。')
    if any(cards['corrosion_mm'] >= e['THK'] for e in model['elements']):
        raise ValueError('腐蚀裕量必须小于每个单元的壁厚。')
    if cards['insulation_mm'] and not cards['insulation_density_kg_m3']:
        raise ValueError('保温厚度大于0时必须给出保温密度。')
    if cards['mill_tolerance_percent'] <= 0:
        raise ValueError('当前CII版本将0公差视为空值，暂只接受大于0的显式公差，避免悄悄采用原生12.5%默认值。')
    # 未适配弯头和三通，不能把折线或分叉当作直管自动分析。
    nodes = model['relative_nodes_mm']
    first = model['elements'][0]
    if any((e['DIAM'], e['THK']) != (first['DIAM'], first['THK']) for e in model['elements']):
        raise ValueError('截面突变需适配异径管卡片；当前只接受相同外径和壁厚。')
    if any(cards['corrosion_mm'] >= e['THK'] * (1 - cards['mill_tolerance_percent'] / 100) for e in model['elements']):
        raise ValueError('扣除负公差与腐蚀后有效壁厚必须大于0。')
    if abs(cards['temperature_c'] * 1.8 + 32) < 0.05:
        raise ValueError('该温度接近0°F，CAESAR可能按热应变解释，当前入口暂不支持。')
    axis = [first[k] for k in ('DX', 'DY', 'DZ')]
    length = math.hypot(*axis)
    if any(math.hypot(*(a[i] * axis[(i + 1) % 3] - a[(i + 1) % 3] * axis[i] for i in range(3))) > length * 0.05
           for a in nodes.values()):
        raise ValueError('当前仅支持共线直管，折弯/分支需补充弯头与SIF卡片。')
    degrees = {}
    for e in model['elements']:
        for key in ('N1', 'N2'):
            degrees[int(e[key])] = degrees.get(int(e[key]), 0) + 1
    if any(v > 2 for v in degrees.values()):
        raise ValueError('分叉节点需要专用三通卡片。')
    if cards['anchor_node'] not in (int(first['N1']), int(first['N2'])):
        raise ValueError('当前固定端需连接首个单元。')
    cii = cii_text(model, cards).encode('ascii')
    source = Path(filename).resolve()
    task_name = 'DN80演示' if demo else source.stem
    parent_job = None
    if source.parent.is_relative_to(job_store.jobs_root(ROOT)) and (source.parent / 'cards.json').is_file():
        original = json.loads((source.parent / 'cards.json').read_text(encoding='utf-8'))
        context = job_store.identify_task(source.parent)
        task_name = original.get('task_name') or (context['task_name'] if context else task_name)
        if not context and not demo and not original.get('task_name'):
            task_name = Path(original.get('source', source)).stem
        parent_job = str(source.parent)
    task = job_store.allocate_revision(ROOT, task_name, parent_job)
    job = Path(task['job'])
    (job / 'model.cii').write_bytes(cii)
    (job / 'e3d-source.txt').write_bytes(source.read_bytes())
    if model['manifest']:
        (job / 'e3d-source.manifest.json').write_text(json.dumps(model['manifest'], ensure_ascii=False, indent=2), encoding='utf-8')
    payload = {**{k:v for k,v in task.items() if k != 'job'},
               'demo': demo, 'ready_for_engineering_use': False, 'source': model['source'], 'sha256': model['sha256'],
               'source_model': model, 'cards': cards, 'native_units': 'in, lb, psi, degF',
               'load_cases_to_run': ['W+P1 (SUS)'], 'native_import_verified': False,
               'actual_material_library_id': 1, 'actual_material_library_name': 'LOW CARBON',
               'code_requested': 'B31.3', 'code_edition': '由原生软件确认，未由CII单独指定',
               'notes': ['固定端为本次输入假设，需核对实际支吊架。', '材料及许用应力采用输入卡片值。',
                         '本次先计算等温自重与内压，后续热工况需要材料膨胀数据。']}
    (job / 'cards.json').write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    from reporting import write_report
    report = write_report(job)
    job_store.activate_revision(job, report)
    return {**task, 'neutral_file': str(job / 'model.cii'), 'cards': str(job / 'cards.json'), 'report': report,
            'status': 'cards_prepared_pending_native_import', 'demo': demo}


def job_path(job):
    return job_store.resolve_job(ROOT, job)


def geometry_summary(result):
    """MCP只返回紧凑摘要，逐字段证据和原生坐标保存在任务文件中。"""
    summary = {k: v for k, v in result.items() if k not in ('checks', 'native_nodes', 'native_elements', 'failures')}
    summary['checked_fields'] = len(result.get('checks', []))
    summary['failure_count'] = len(result.get('failures', []))
    summary['failures'] = result.get('failures', [])[:12]
    return summary


def check_native_geometry(job):
    """独立读取原生C2/_A的几何，不能以CII生成值替代实际输入。"""
    path = job_path(job)
    payload = json.loads((path / 'cards.json').read_text(encoding='utf-8'))
    result = {'verified': False, 'status': 'native_geometry_unavailable', 'checks': [], 'failures': [],
              'native_nodes': [], 'native_elements': [], 'engineering_ready': False}
    native = next((path / name for name in ('MODEL._A', 'model.C2') if (path / name).is_file()), None)
    if payload.get('schema') != 'caesar-network/2':
        result['reason'] = '此入口只适配复杂管系；旧直管使用NTXT回显核对。'
    elif native is None:
        result['reason'] = '尚无可读取的原生C2/_A，几何尚未核验。'
    else:
        try:
            from native_geometry import verify_native_geometry
            result = verify_native_geometry(native, payload['source_model'])
            result['status'] = 'native_geometry_verified' if result.get('verified') else 'native_geometry_mismatch'
        except Exception as exc:
            result.update({'status': 'native_geometry_unverified', 'reason': f'{type(exc).__name__}: {exc}'})
    result['report_file'] = str(path / 'native-geometry.json')
    (path / 'native-geometry.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    return result


def check_native_rigids(job):
    """核对刚性辅助指针、重量和图形类型，保留厂商把0归一为空值的证据。"""
    path = job_path(job)
    payload = json.loads((path / 'cards.json').read_text(encoding='utf-8'))
    result = {'verified': False, 'status': 'native_rigids_unavailable', 'checks': [], 'failures': [],
              'engineering_ready': False}
    native = next((path / name for name in ('MODEL._A', 'model.C2') if (path / name).is_file()), None)
    if payload.get('schema') == 'caesar-network/2' and native is not None:
        try:
            from native_rigids import verify_native_rigids
            result = verify_native_rigids(native, payload['source_model'])
            result['status'] = 'native_rigids_verified' if result.get('verified') else 'native_rigids_mismatch'
        except Exception as exc:
            result.update(status='native_rigids_unverified', reason=f'{type(exc).__name__}: {exc}')
    result['report_file'] = str(path / 'native-rigids.json')
    (path / 'native-rigids.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    return result


def rigid_summary(result):
    summary = {k: v for k, v in result.items() if k not in ('checks', 'failures', 'native_rigids')}
    summary['failure_count'] = len(result.get('failures', []))
    summary['failures'] = result.get('failures', [])[:12]
    return summary


def check_native_names(job):
    """核对2019原生UID到只读SQLite名称记录；不把文字存储核验当作GUI渲染核验。"""
    path = job_path(job)
    payload = json.loads((path / 'cards.json').read_text(encoding='utf-8'))
    result = {'verified':False,'status':'native_names_unavailable','checks':[],'failures':[],
              'native_view_observed':False,'engineering_ready':False}
    native = next((path / name for name in ('MODEL._A', 'model.C2') if (path / name).is_file()), None)
    if payload.get('schema') == 'caesar-network/2' and native is not None:
        try:
            from native_names import verify_native_names
            result = verify_native_names(native, payload['source_model'])
        except Exception as exc:
            result.update(status='native_names_unverified', reason=f'{type(exc).__name__}: {exc}')
    result['report_file'] = str(path / 'native-names.json')
    (path / 'native-names.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    return result


def names_summary(result):
    summary = {k:v for k,v in result.items() if k not in ('checks','failures','native_names')}
    summary['failure_count'] = len(result.get('failures',[]))
    summary['failures'] = result.get('failures',[])[:6]
    return summary


def convert_neutral_file(job, timeout_seconds=25):
    """仅将当前job的model.cii交给Iecho；不复用状态、不改cards、不生成报告。

    新公开工具须先持有native_operations锁并完成独立卡片/静态检查。
    此底层入口仍保护已有C2/_A和日志，防止误覆盖上次转换。
    """
    path = job_path(job)
    neutral = path / 'model.cii'
    if neutral.is_symlink() or not neutral.is_file() or neutral.resolve().parent != path:
        raise ValueError('当前model.cii必须为job内常规文件。')
    if any(p.name.lower() in ('model.c2', 'model._a') for p in path.iterdir()):
        raise ValueError('目录已有原生模型；请在同一任务中新建修订后导入。')
    if isinstance(timeout_seconds, bool) or not math.isfinite(float(timeout_seconds)) or not 0 < timeout_seconds <= 60:
        raise ValueError('Iecho等待时限须为0至60秒之间的有限数值。')
    started_ns = time.time_ns()
    state = {'input': str(neutral), 'cii_sha256': hashlib.sha256(neutral.read_bytes()).hexdigest(),
             'started_epoch_ns': started_ns, 'log': str(path / 'native-import.log')}
    kwargs = {'cwd': str(path), 'shell': False, 'stdin': subprocess.DEVNULL,
              'stderr': subprocess.STDOUT}
    if os.name == 'nt':
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = subprocess.SW_HIDE
        kwargs.update(startupinfo=startup, creationflags=subprocess.CREATE_NO_WINDOW)
    with (path / 'native-import.log').open('xb', buffering=0) as log:
        proc = subprocess.Popen([str(INSTALL / 'Iecho.exe'), str(neutral)], stdout=log, **kwargs)
        state['pid'] = proc.pid
        try:
            deadline = time.monotonic() + timeout_seconds
            while proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.2)
            timed_out = proc.poll() is None
            if timed_out:
                # 仅终止本次创建的转换器；无法确认退出时保留上层公共锁。
                try:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=5)
                except (OSError, subprocess.TimeoutExpired) as exc:
                    state['termination_error'] = str(exc)
            still_running = proc.poll() is None
            output = path / 'model.C2'
            generated = (not output.is_symlink() and output.is_file() and output.stat().st_size > 32
                         and output.resolve().parent == path)
            complete = not timed_out and not still_running and proc.poll() == 0 and generated
            state.update(status='native_model_created' if complete else 'native_converter_needs_attention',
                         converter_accepted=complete, exit_code=proc.poll(), timed_out=timed_out,
                         process_still_running=still_running, native_model=str(output) if generated else None,
                         card_readback_verified=False)
        except BaseException as exc:
            # Popen成功后发生异常，也必须把进程是否退出传给持锁入口。
            try:
                exit_code = proc.poll()
            except Exception:
                exit_code = None
            if not isinstance(exc, Exception):
                exc.native_converter_running = exit_code is None
                raise
            state.update(status='native_converter_needs_attention', converter_accepted=False,
                         exit_code=exit_code, process_still_running=exit_code is None,
                         native_model=None, card_readback_verified=False, error=str(exc))
    return state


def launch_neutral(job):
    """保留旧建模入口行为，但与新导入/分析入口共用原生操作锁。"""
    import native_operations
    path = job_path(job)
    try:
        lease = native_operations.acquire(str(path), 'legacy_model_import')
    except native_operations.NativeOperationBusy as exc:
        return {'job': str(path), 'status': 'native_import_busy', 'message': str(exc),
                'lock': exc.lock_path, 'import_started': False, 'native_import_verified': False,
                'native_model': None, 'card_readback_verified': False, 'report': None}
    release_lock = True
    try:
        result = _launch_neutral_unlocked(str(path))
        release_lock = not result.get('process_still_running', False)
        return result
    except BaseException as exc:
        if getattr(exc, 'native_converter_running', False):
            release_lock = False
        raise
    finally:
        if release_lock:
            native_operations.release(lease)


def _launch_neutral_unlocked(job):
    """旧转换及报告流程；只允许持有公共锁的launch_neutral调用。"""
    path = job_path(job)
    state_file = path / 'native-import.json'
    if state_file.exists():
        # 不覆盖已经导入或计算过的模型；条件修改始终建立新任务。
        previous = json.loads(state_file.read_text(encoding='utf-8'))
        payload = json.loads((path / 'cards.json').read_text(encoding='utf-8'))
        if payload.get('schema') == 'caesar-network/2':
            # 历史版本可能只检查退出码；即使存在成功缓存，也要重读当前原生坐标。
            geometry = check_native_geometry(str(path))
            previous['native_geometry'] = geometry_summary(geometry)
            previous['native_geometry_verified'] = geometry.get('verified') is True
            rigids = check_native_rigids(str(path))
            previous['native_rigids'] = rigid_summary(rigids)
            previous['native_rigids_verified'] = rigids.get('verified') is True
            if not previous['native_geometry_verified']:
                previous['status'] = geometry['status']
                payload['native_import_verified'] = False
            elif not previous['native_rigids_verified']:
                previous['status'] = rigids['status']
                payload['native_import_verified'] = False
            elif previous.get('exit_code') == 0:
                previous['status'] = 'native_model_created'
                payload['native_import_verified'] = True
            payload['native_geometry_verified'] = previous['native_geometry_verified']
            payload['native_rigids_verified'] = previous['native_rigids_verified']
            names = check_native_names(str(path))
            previous['native_names'] = names_summary(names)
            previous['native_names_verified'] = names.get('verified') is True
            (path / 'cards.json').write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
            state_file.write_text(json.dumps(previous, ensure_ascii=False, indent=2), encoding='utf-8')
            from reporting import write_report
            previous['report'] = write_report(path)
        return previous
    if any((path / name).exists() for name in ('model.C2', 'MODEL._A')):
        raise ValueError('目录已有原生模型；请检查任务，或以新版本修改条件。')
    payload = json.loads((path / 'cards.json').read_text(encoding='utf-8'))
    if payload.get('static_check', {}).get('summary', {}).get('static_valid') is False:
        state = {'status': 'static_validation_failed', 'message': '静态检验存在错误，未启动原生导入。',
                 'card_readback_verified': False, 'native_model': None}
        state_file.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')
        from reporting import write_report
        state['report'] = write_report(path)
        return state
    state = convert_neutral_file(str(path))
    if state.get('process_still_running'):
        state.update(status='native_import_indeterminate', report=None,
                     message='本次Iecho尚未确认退出，公共锁保持；请核对自有进程和日志。')
        try:
            state_file.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')
        except BaseException as exc:
            exc.native_converter_running = True
            raise
        return state
    complete = state['converter_accepted']
    if complete and payload.get('schema') == 'caesar-network/2':
        geometry = check_native_geometry(str(path))
        state['native_geometry'] = geometry_summary(geometry)
        state['native_geometry_verified'] = geometry.get('verified') is True
        if not state['native_geometry_verified']:
            state['status'] = geometry['status']
            complete = False
        rigids = check_native_rigids(str(path))
        state['native_rigids'] = rigid_summary(rigids)
        state['native_rigids_verified'] = rigids.get('verified') is True
        names = check_native_names(str(path))
        state['native_names'] = names_summary(names)
        state['native_names_verified'] = names.get('verified') is True
        if complete and not state['native_rigids_verified']:
            state['status'] = rigids['status']
            complete = False
    state_file.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')
    payload = json.loads((path / 'cards.json').read_text(encoding='utf-8'))
    payload['native_import_verified'] = complete
    if payload.get('schema') == 'caesar-network/2':
        payload['native_geometry_verified'] = state.get('native_geometry_verified', False)
        payload['native_rigids_verified'] = state.get('native_rigids_verified', False)
        if complete and not (path / 'MODEL.XML').exists():
            import native_display
            state['display'] = native_display.configure(str(path), show_node_numbers=False)
            state_file.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')
    (path / 'cards.json').write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    from reporting import write_report
    state['report'] = write_report(path)
    return state


def inspect_job(job):
    path = job_path(job)
    results = path / 'results.json'
    payload = json.loads((path / 'cards.json').read_text(encoding='utf-8'))
    geometry = check_native_geometry(str(path)) if payload.get('schema') == 'caesar-network/2' else None
    return {'job': str(path), 'files': [{'name': p.name, 'bytes': p.stat().st_size} for p in path.iterdir() if p.is_file()],
            'input_generated': (path / 'model._a').exists() or (path / 'model.C2').exists(),
            'cards': payload,
            'native_import': json.loads((path / 'native-import.json').read_text(encoding='utf-8')) if (path / 'native-import.json').exists() else None,
            'native_geometry': geometry_summary(geometry) if geometry else None,
            'results': json.loads(results.read_text(encoding='utf-8')) if results.exists() else None}
