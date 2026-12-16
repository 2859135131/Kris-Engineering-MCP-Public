"""调用E3D原生ISODRAFT生成PDF和ASCII IDF；不重绘或自制PDF。"""

from datetime import datetime
import hashlib
from html import escape
import json
import os
from pathlib import Path
import re
from urllib.parse import quote
from uuid import uuid4

import e3d


DEFAULT_NAMES = tuple('/MCP-EX8-' + name for name in (
    '250-B-5', '80-B-14', '80-A-11', '100-C-12', '150-A-3',
    '100-B-1', '50-B-9', '40-B-10', '100-B-1A', '100-B-1B'))
PUBLIC_DOCS = Path(os.environ.get("PUBLIC", Path.home().parent / "Public")) / "Documents"
OPTIONS_FILE = PUBLIC_DOCS / "AVEVA/Projects/E3D2.1/AvevaPlantSample/apsiso/std/BASIC.MET-PDF"
SOURCES = {
    'file': 'https://help.aveva.com/AVEVA_Everything3D/2.1/ISORM/ISORM3.03.054.html',
    'detail': 'https://help.aveva.com/AVEVA_Everything3D/2.1/ISORM/ISORM3.03.041.html',
    'transfer': 'https://help.aveva.com/AVEVA_Everything3D/2.1/ISOUG/ISOUG13.13.1.html',
}


def _path(value):
    """输出路径必须是本地ASCII路径，不能成为PML命令或环境变量。"""
    path = Path(value).resolve()
    text = str(path)
    if not re.fullmatch(r'[A-Za-z]:[\\/][A-Za-z0-9_.\\/-]+', text):
        raise ValueError('原生ISODRAFT路径须为无空格的本地ASCII绝对路径。')
    return path


def _names(names):
    if names is None:
        return list(DEFAULT_NAMES)
    if not isinstance(names, list) or not names or any(not isinstance(n, str) for n in names):
        raise ValueError('names须为练习8管线名称的非空列表。')
    result = ['/' + n.strip('/').upper() for n in names]
    if len(set(result)) != len(result) or any(n not in DEFAULT_NAMES for n in result):
        raise ValueError('仅允许唯一的练习8 MCP-EX8 管线名称。')
    return result


def build_commands(pipe, folder, options_file=None):
    """构造原生命令；每管独立文件名，防止TRANSFERFILE被下一管覆盖。"""
    pipe = _names([pipe])[0]
    directory = _path(folder)
    options = _path(options_file if options_file is not None else OPTIONS_FILE)
    if not options.is_file():
        raise FileNotFoundError(f'缺少APS原生ISODRAFT选项文件：{options}')
    pml = lambda path: str(path).replace('\\', '/')
    prefix = directory / pipe.lstrip('/')
    return f'''{pipe}
if (!!CE.type neq 'PIPE' or !!CE.owner.name neq '{e3d.ZONE}' or !!CE.owner.owner.name neq '{e3d.SITE}' or !!CE.dbname neq '{e3d.DATABASE}') then
  return error 1 'Native isometric target is outside APS exercise sandbox'
endif
$p MCP_NATIVE_ISODRAFT_SOURCE
Q NAME
Q REF
Q PSPE
!!setGlobalFormats()
$m "{pml(options)}"
MARK DETAIL OFF
MARK REVISION OFF
MARK IGNORE ON
REPEATABILITY OFF
FILE PDF "{pml(prefix)}" SINGLE
FILE SET PDF NOVIEW NOCOMP BW BINDPAGES
MESSAGEFILE "{pml(directory / 'isodraft-messages.txt')}" OVERWRITE
TRANSFERFILE "{pml(directory / 'native-transfer.txt')}"
DETAIL {pipe}
$p MCP_NATIVE_ISODRAFT_DONE
'''


def _file_record(path):
    return {'name': path.name, 'path': str(path), 'bytes': path.stat().st_size,
            'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}


def _native_text(path):
    """原始文件不改写；本机原生TXT采用UTF-8 BOM，可回退系统ANSI供日志阅读。"""
    data = path.read_bytes()
    if data.startswith(b'\xef\xbb\xbf'):
        return data.decode('utf-8-sig')
    try:
        return data.decode('utf-8')
    except UnicodeDecodeError:
        return data.decode('mbcs', errors='replace')


def _idf_pipe_names(text):
    """还原原生IDF的-6管号及-1续行，不能假定长名称在同一物理行。"""
    records = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            code = int(line[:5])
        except ValueError:
            continue
        value = line[6:].rstrip()
        if code == -1 and records:
            records[-1][1] += value
        else:
            records.append([code, value])
    return [value.strip().strip('/').upper() for code, value in records if code == -6]


def _validate_outputs(folder, pipe):
    """仅证明文件由本次原生调用产生且格式成立，不判断出图或工程合格。"""
    pdfs = [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() == '.pdf']
    if not pdfs:
        raise ValueError('原生ISODRAFT未生成PDF；请检查原生日志，不能以宏结束代替出图成功。')
    for pdf in pdfs:
        if pdf.is_symlink() or not pdf.resolve().is_relative_to(folder.resolve()):
            raise ValueError('原生PDF路径不属于当前管线输出目录。')
        pdf_raw = pdf.read_bytes()
        if len(pdf_raw) < 64 or not pdf_raw.startswith(b'%PDF-') or b'%%EOF' not in pdf_raw[-1024:]:
            raise ValueError(f'输出不是有效PDF文件：{pdf.name}')
    txt = folder / 'native-transfer.txt'
    if not txt.is_file() or txt.is_symlink():
        raise ValueError('原生ISODRAFT未生成ASCII transfer文本。')
    raw = txt.read_bytes()
    if not raw.strip() or b'\x00' in raw:
        raise ValueError('原生transfer文件为空或含二进制零字节。')
    had_bom = raw.startswith(b'\xef\xbb\xbf')
    try:
        text = raw.removeprefix(b'\xef\xbb\xbf').decode('ascii')
    except UnicodeDecodeError as exc:
        raise ValueError('当前transfer未能验证为ASCII IDF，保留原始文件供检查。') from exc
    if text.lstrip().startswith(('{', '[')):
        raise ValueError('transfer看似JSON，不能作为E3D原生IDF交付。')
    if pipe.strip('/').upper() not in _idf_pipe_names(text):
        raise ValueError('原生transfer中未识别目标管线名称，需人工确认文件来源。')
    return {'pdf_files': [_file_record(p) for p in sorted(pdfs)],
            'txt': {**_file_record(txt), 'encoding': 'UTF-8 BOM + ASCII' if had_bom else 'ASCII', 'lines': len(text.splitlines()),
                    'format': 'E3D ISODRAFT native ASCII transfer / IDF'}}


def _native_complete(folder, pipe):
    """e3d.run在完成标记出现后调用的只读检查；未完整落盘时只返回False。"""
    try:
        _validate_outputs(folder, pipe)
        message = folder / 'isodraft-messages.txt'
        if not message.is_file():
            return False
        text = _native_text(message)
        return pipe in text and bool(re.search(r'^\s*Plotted\s*$', text, re.M))
    except (OSError, ValueError, UnicodeError):
        return False


def _completed_timeout(exc, folder, pipe):
    """仅回收已明确结束出图但进程清理超时的证据，不吞任意模块错误。"""
    if getattr(exc, 'timed_out', False) is not True:
        return None
    log = getattr(exc, 'log', None)
    if log is None and getattr(exc, 'work', None) is not None:
        log = Path(exc.work) / 'e3d.log'
    if log is None:
        return None
    log = Path(log)
    runs = Path(getattr(e3d, 'RUNS', e3d.ROOT/'runs')).resolve()
    if not log.is_file() or log.is_symlink() or not log.resolve().is_relative_to(runs):
        return None
    content = _native_text(log)
    if 'MCP_MODEL_OK' not in content.splitlines() or 'MCP_MODEL_ERROR' in content.splitlines():
        return None
    message = folder / 'isodraft-messages.txt'
    if not message.is_file():
        return None
    messages = _native_text(message)
    if pipe not in messages or not re.search(r'^\s*Plotted\s*$', messages, re.M):
        return None
    return {'session_log': str(log), 'cleanup_warning': str(exc), 'native_completion_marker': 'MCP_MODEL_OK',
            'native_plotted_message': True, **_validate_outputs(folder, pipe)}


def _dump(path, value):
    # 同目录原子替换，避免进程中断损坏已有归档清单。
    temporary = path.with_name(path.name + '.' + uuid4().hex + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)


def write_index(manifest_path):
    """只生成中文导航页；原生PDF、IDF和消息文件保持原始字节不变。"""
    manifest_path = Path(manifest_path).resolve()
    current = manifest_path.parent
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    if manifest.get('schema') != 'e3d-native-isodraft/1' or manifest.get('native_export') is not True:
        raise ValueError('导航仅接受具有原生来源声明的ISODRAFT清单。')

    def artifact(record, label):
        if not record:
            return '<span class="missing">未生成</span>'
        path = Path(record['path'])
        resolved = path.resolve()
        if path.is_symlink() or not resolved.is_relative_to(current):
            raise ValueError('导航产物链接必须位于本次原生导出目录内。')
        if not path.is_file():
            return '<span class="missing">文件缺失，请检查原始清单</span>'
        if record.get('sha256') != hashlib.sha256(path.read_bytes()).hexdigest():
            raise ValueError(f'原生产物指纹变化，不能生成可信导航：{path.name}')
        href = quote(resolved.relative_to(current).as_posix(), safe='/')
        return f'<a href="{href}">{escape(label)}</a>'

    rows = []
    for item in manifest.get('outputs', []):
        pdfs = '<br>'.join(artifact(record, record['name']) for record in item.get('pdf_files', []))
        transfer = artifact(item.get('txt'), '原生TXT（ASCII IDF）')
        message_record = item.get('native_message_file')
        messages = artifact(message_record, '原生ISODRAFT消息')
        warnings = []
        if message_record and Path(message_record['path']).is_file():
            text = _native_text(Path(message_record['path']))
            if 'Substituted Arial TrueType font' in text:
                warnings.append('Arial Unicode MS缺失，原生程序替换为Arial')
            if '(33:123)' in text:
                warnings.append('材料短码超过8字符（33:123）')
            if '(33:235)' in text:
                warnings.append('物料表使用多个管道等级的短码（33:235）')
            if '(61:392)' in text or '(33:479)' in text:
                warnings.append('螺栓需求或分配失败（61:392 / 33:479），须人工检查')
            # 其余原生消息也保留可见入口，不能以常见警告摘要代替原始记录。
            messages += '<details><summary>查看原生消息原文</summary><pre>' + escape(text) + '</pre></details>'
        notes = '<br>'.join(escape(warning) for warning in warnings) or '请检查原生消息文件'
        if item.get('error'):
            notes += '<br>' + escape(item['error'])
        rows.append('<tr><th scope="row">' + escape(item['pipe']) + '</th><td>' +
                    (pdfs or '<span class="missing">未生成</span>') + '</td><td>' +
                    transfer + '</td><td>' + messages + '</td><td>' + notes + '</td></tr>')
    qa = ''
    if (current / 'qa' / 'contactsheet.png').is_file():
        qa = '<p><a href="qa/contactsheet.png">查看全部PDF页的渲染缩略图</a> · <a href="qa/pdf-qa.json">只读PDF检查记录</a></p>'
    page = '''<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>练习8 · E3D原生TXT与PDF</title>
<style>body{font:16px/1.6 "Microsoft YaHei",Arial,sans-serif;margin:32px;color:#172434;background:#f7f9fc}
main{max-width:1600px;margin:auto}h1{margin-bottom:8px}a{color:#0958a4}table{border-collapse:collapse;background:white;width:100%}
th,td{border:1px solid #ccd5e0;padding:12px;text-align:left;vertical-align:top}thead{background:#e9eff7}th[scope=row]{white-space:nowrap}
.notice{border-left:4px solid #b97916;background:#fff6e6;padding:14px}.missing{color:#a33030}pre{white-space:pre-wrap;overflow-wrap:anywhere;max-width:540px;font:12px/1.45 Consolas,monospace}
summary{cursor:pointer}small{color:#536174}</style><main>
<h1>练习8：E3D原生TXT与PDF</h1>
<p>本导航页由MCP生成；链接的PDF、TXT和ISODRAFT消息均为E3D原生产物，未经重绘、合并或改写。</p>
<p class="notice">PDF为ISODRAFT原生轴测工程图；TXT为原生ASCII IDF交换文件，不是CAESAR II已经完成校核的输入卡片。
导出成功不代表工程合格：仍须核对尺寸、规格、物料表、连接和原生日志。应力计算条件及支吊架需要单独确认。</p>
<p>导出时间：''' + escape(manifest.get('exported_at', '')) + '；管线数：' + str(len(rows)) + '''。
<a href="manifest.json">来源与SHA-256清单</a></p>''' + qa + '''
<table><thead><tr><th>管线</th><th>原生PDF</th><th>原生TXT</th><th>原生消息</th><th>需要检查的提示</th></tr></thead><tbody>''' + ''.join(rows) + '''</tbody></table>
<p><small>材料短码、混合规格、字体替代和螺栓提示按原生消息提取；请以消息原文及E3D模型为准。图中的MATL HOLD也需要人工核对。</small></p>
</main></html>'''
    target = current / 'index.html'
    target.write_text(page, encoding='utf-8')
    return str(target)


def _prepare_current(root):
    """只归档本导出目录内部的旧current，不删除文件或碰触其他任务。"""
    root = _path(root)
    current, history = root / 'current', root / 'history'
    for path in (current, history):
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError('导出current/history路径必须位于指定原生导出目录内。')
    root.mkdir(parents=True, exist_ok=True)
    archived = None
    if current.exists() and any(current.iterdir()):
        # 用户指定目录可能已有同名文件夹；未能证明归属时绝不移动。
        manifest_path = current / 'manifest.json'
        if (not manifest_path.is_file() or manifest_path.is_symlink()
                or not manifest_path.resolve().is_relative_to(current.resolve())
                or manifest_path.stat().st_size > 1024 * 1024):
            raise ValueError('非空current缺少本工具的原生导出清单，拒绝归档已有文件。')
        try:
            original_bytes = manifest_path.read_bytes()
            manifest = json.loads(original_bytes.decode('utf-8'))
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError('current清单无法识别，拒绝归档已有文件。') from exc
        if (not isinstance(manifest, dict) or manifest.get('schema') != 'e3d-native-isodraft/1'
                or manifest.get('native_export') is not True):
            raise ValueError('非空current不属于本工具的原生导出，拒绝归档已有文件。')
        history.mkdir(exist_ok=True)
        archived = history / datetime.now().strftime('%Y%m%d-%H%M%S-%f')
        if not archived.resolve().is_relative_to(root):
            raise ValueError('历史归档路径超出原生导出目录。')
        current.rename(archived)

        def relocate(value):
            if isinstance(value, dict):
                return {key: relocate(item) for key, item in value.items()}
            if isinstance(value, list):
                return [relocate(item) for item in value]
            if isinstance(value, str):
                path = Path(value)
                if path.is_absolute() and path.resolve().is_relative_to(current):
                    return str(archived / path.resolve().relative_to(current))
            return value

        manifest = relocate(manifest)
        manifest['archive_from'] = {'folder': str(current), 'archived_to': str(archived),
                                    'archived_at': datetime.now().astimezone().isoformat(),
                                    'original_manifest_sha256': hashlib.sha256(original_bytes).hexdigest()}
        # 只重定位MCP清单，不修改PDF、IDF、原生消息或其SHA-256。
        _dump(archived / 'manifest.json', manifest)
    current.mkdir(exist_ok=True)
    return current, archived


def export_exercise8(output_dir=None, names=None):
    """从原生ISODRAFT逐管出图；每管一个TTY会话，使用e3d.run的超时限制。"""
    targets = _names(names)
    root = _path(output_dir if output_dir is not None else e3d.ROOT / 'exports' / 'exercise8' / 'native')
    mcp_root = Path(e3d.ROOT).resolve()
    exports = (mcp_root / 'exports').resolve()
    if (not exports.is_relative_to(mcp_root) or root == exports or not root.is_relative_to(exports)
            or any(part.lower() in ('current', 'history') for part in root.relative_to(exports).parts)):
        raise ValueError('原生导出目录须为本MCP的exports内部独立子目录，不能选exports根或current/history。')
    options = _path(OPTIONS_FILE)
    if not options.is_file():
        raise FileNotFoundError(f'缺少APS原生ISODRAFT选项文件：{options}')
    current, archived = _prepare_current(root)
    manifest = {'schema': 'e3d-native-isodraft/1', 'exported_at': datetime.now().astimezone().isoformat(),
                'engine': 'AVEVA Everything3D 2.10 ISODRAFT', 'native_export': True,
                'mcp_authored_pdf': False, 'database_save_requested': False,
                'options_file': str(options), 'requested_pipes': targets, 'outputs': [],
                'previous_current_archived': str(archived) if archived else None,
                'complete': False, 'engineering_ready': False, 'documentation': SOURCES,
                'notes': ['PDF及ASCII IDF由E3D原生DETAIL生成，MCP不重新绘图或拼写IDF内容。',
                          '未请求SAVEWORK；关闭MARK DETAIL/REVISION及REPEATABILITY。',
                          '原生输出存在不代表全部警告已解决，仍须核对消息文件、尺寸及材料表。']}
    manifest_path = current / 'manifest.json'
    _dump(manifest_path, manifest)
    for pipe in targets:
        folder = current / pipe.lstrip('/')
        folder.mkdir()
        commands = build_commands(pipe, folder, options)
        item = {'pipe': pipe, 'folder': str(folder), 'status': 'native_export_failed',
                'command_sha256': hashlib.sha256(commands.encode('ascii')).hexdigest()}
        try:
            text, log = e3d.run(commands, module='ISODRAFT', completion_check=lambda: _native_complete(folder, pipe))
            item['session_log'] = str(log)
            if 'MCP_NATIVE_ISODRAFT_DONE' not in text.splitlines():
                raise ValueError('原生会话未返回DETAIL结束标记。')
            # 自然退出不一定经过launch的提前清理回调，必须同样核对Plotted。
            if not _native_complete(folder, pipe):
                raise ValueError('原生会话未同时满足本管Plotted消息与完整PDF/IDF，不能判定出图成功。')
            item.update(_validate_outputs(folder, pipe))
            item['status'] = 'native_outputs_created'
            item['warnings_reviewed'] = False
            session = Path(log).with_name('native-session.json')
            if session.is_file():
                item['native_session_control'] = _file_record(session)
        except Exception as exc:
            try:
                completed = _completed_timeout(exc, folder, pipe)
            except ValueError:
                completed = None
            if completed:
                item.update(completed)
                item['status'] = 'native_outputs_created_with_cleanup_warning'
                item['warnings_reviewed'] = False
            else:
                item['error'] = f'{type(exc).__name__}: {exc}'
                # 原始产物和日志完整保留，不用MCP自行生成的PDF补失败结果。
                item['files_preserved'] = [_file_record(p) for p in folder.iterdir() if p.is_file() and not p.is_symlink()]
        message = folder / 'isodraft-messages.txt'
        if message.is_file():
            item['native_message_file'] = _file_record(message)
        manifest['outputs'].append(item)
        _dump(manifest_path, manifest)
    succeeded = ('native_outputs_created', 'native_outputs_created_with_cleanup_warning')
    manifest['complete'] = all(item['status'] in succeeded for item in manifest['outputs'])
    _dump(manifest_path, manifest)
    navigation = write_index(manifest_path)
    return {'folder': str(current), 'manifest': str(manifest_path), 'navigation': navigation,
            'status': 'native_outputs_created' if manifest['complete'] else 'native_output_needs_attention',
            'requested_pipes': len(targets), 'successful_pipes': sum(x['status'] in succeeded for x in manifest['outputs']),
            'outputs': manifest['outputs'], 'native_export': True, 'engineering_ready': False}
