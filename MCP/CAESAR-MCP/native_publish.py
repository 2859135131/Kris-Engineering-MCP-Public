"""把作业修订中已验证的模型、工况与报告发布到外部交付目录。

规则：
- 只从 ``caesar-mcp/jobs`` 下的任务或修订读取，沿用 adapter.job_path 的边界；
- 目标目录必须是已存在的真实目录，路径上不得有符号链接或目录联接；
- 交付件一律发到项目侧的交付目录（如 ``<项目>/report``），不写回 MCP 仓库内部；
- 模型发布检测到 CAESAR II（c2.exe）仍在运行时拒绝，并提示先关闭原窗口：
  它占用作业目录，会删除或覆盖刚发布进去的模型文件；
- 先写临时名再原子替换，逐文件核对 sha256，最后在作业内落发布凭证 JSON。
"""

import hashlib
import json
import os
import struct
import time
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import adapter

SCHEMA = 'caesar-native-publish/1'
REPORT_SCHEMA = 'caesar-native-report-publish/1'
SOURCES = (('model.C2', 'MODEL.C2'), ('MODEL._J', 'MODEL._J'))
CONTROL_NAME = 'CONTROLU'


def _sha(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _directory(value, label):
    path = Path(value)
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError(label + '必须是绝对路径且不含路径跳转。')
    for part in (path, *path.parents):
        if part.is_symlink() or part.is_junction():
            raise ValueError(label + '及其上级不能是符号链接或目录联接。')
    if not path.exists():
        raise ValueError(label + '不存在或不可访问：' + str(path))
    path = path.resolve(strict=True)
    if not path.is_dir():
        raise ValueError(label + '必须是真实存在的目录。')
    return path


def caesar_processes():
    """返回运行中的 c2.exe PID；查询失败返回 None（未知不当作已关闭）。"""
    try:
        result = subprocess.run(['tasklist', '/FI', 'IMAGENAME eq c2.exe', '/FO', 'CSV', '/NH'],
                                capture_output=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    text = (result.stdout or b'').decode('mbcs', 'replace')
    pids = []
    for line in text.splitlines():
        cells = [cell.strip().strip('"') for cell in line.split(',')]
        if len(cells) >= 2 and cells[0].lower() == 'c2.exe':
            try:
                pids.append(int(cells[1]))
            except ValueError:
                continue
    return pids


def controlu_bytes(target):
    """生成指向目标目录的 656 字节 2019 初始 CONTROLU。"""
    prefix = str(target / 'MODEL').upper()
    encoded = prefix.encode('utf-16-le')
    units = len(encoded) // 2
    if not 0 < units < 260:
        raise ValueError('CONTROLU 的绝对 MODEL 前缀须小于 260 个 UTF-16 代码单元。')
    raw = encoded.ljust(520, b'\x00') + struct.pack('<34i', units, *([0] * 33))
    return raw, prefix


def publish(job, target_dir, *, replace_existing=True):
    job = adapter.job_path(job)
    target = _directory(target_dir, '目标目录')
    if target == job or target in job.parents or job in target.parents:
        raise ValueError('目标目录不能与作业修订相同，也不能互为上下级。')

    pids = caesar_processes()
    if pids is None:
        return {'schema': SCHEMA, 'published': False, 'status': 'publish_caesar_state_unknown',
                'message': '无法确认 CAESAR II 是否已关闭；请先关闭原窗口后重试。'}
    if pids:
        return {'schema': SCHEMA, 'published': False, 'status': 'publish_caesar_running',
                'caesar_pids': pids, 'job': str(job), 'target': str(target),
                'message': ('检测到 CAESAR II 仍在运行（PID %s）。请先关闭原窗口再发布：'
                            '它占用作业目录，会删除或覆盖刚写进去的模型。'
                            % ', '.join(str(pid) for pid in pids))}

    missing = [name for name, _ in SOURCES if not (job / name).is_file()]
    if missing:
        if 'model.C2' in missing and (job / 'MODEL._A').is_file() and (job / 'MODEL._J').is_file():
            return {'schema': SCHEMA, 'published': False, 'status': 'publish_model_missing',
                    'job': str(job), 'target': str(target),
                    'message': ('作业里没有 model.C2——CAESAR 打开作业时会把它移入 MODEL._A/MODEL.c2db。'
                                '请先在 CAESAR 里保存一次（Ctrl+S），关闭窗口后再发布。')}
        raise ValueError('作业中缺少待发布文件：' + ', '.join(missing))
    jpath = job / 'MODEL._J'
    if jpath.stat().st_size == 0:
        raise ValueError('MODEL._J 为空，工况尚未保存，不能发布。')

    publish_id = uuid4().hex
    staged, files = [], []
    for source_name, target_name in SOURCES:
        source = job / source_name
        temporary = target / (target_name + '.publish-' + publish_id + '.tmp')
        data = source.read_bytes()
        temporary.write_bytes(data)
        digest = _sha(source)
        if _sha(temporary) != digest:
            temporary.unlink(missing_ok=True)
            raise ValueError('复制后校验不一致：' + target_name)
        staged.append((temporary, target / target_name))
        files.append({'name': target_name, 'bytes': len(data), 'sha256': digest,
                      'source': str(source)})

    raw, prefix = controlu_bytes(target)
    temporary = target / (CONTROL_NAME + '.publish-' + publish_id + '.tmp')
    temporary.write_bytes(raw)
    staged.append((temporary, target / CONTROL_NAME))
    files.append({'name': CONTROL_NAME, 'bytes': len(raw), 'sha256': _sha(temporary),
                  'source': 'generated', 'prefix': prefix})

    replaced, mismatched = [], []
    for temporary, destination in staged:
        existed = destination.exists()
        if existed and not replace_existing:
            temporary.unlink(missing_ok=True)
            raise ValueError('目标已存在且未允许替换：' + destination.name)
        expected = next(item['sha256'] for item in files if item['name'] == destination.name)
        os.replace(temporary, destination)
        try:
            digest, size = _sha(destination), destination.stat().st_size
        except OSError:
            digest, size = None, None
        if digest is not None and digest != expected:
            mismatched.append(destination.name)
        replaced.append({'name': destination.name, 'replaced': existed,
                         'sha256': digest, 'bytes': size})

    if mismatched:
        raise ValueError('替换后目标文件指纹与来源不一致：' + ', '.join(mismatched))

    # 落盘后等一会儿再核一次：CAESAR 若占着该目录，会在数秒内删掉或改写刚发布的文件。
    time.sleep(3)
    vanished = []
    for item in replaced:
        written = target / item['name']
        try:
            if item['sha256'] is None or not written.is_file() or _sha(written) != item['sha256']:
                vanished.append(item['name'])
        except OSError:
            vanished.append(item['name'])
    if vanished:
        return {'schema': SCHEMA, 'published': False, 'status': 'publish_overwritten_by_caesar',
                'job': str(job), 'target': str(target), 'affected': vanished,
                'message': ('发布后 %s 被改写或删除：CAESAR II 仍占用该目录。'
                            '请先关闭 CAESAR 窗口，再重新发布。' % ', '.join(vanished))}

    receipt = {'schema': SCHEMA, 'publish_id': publish_id, 'job': str(job), 'target': str(target),
               'status': 'published', 'replace_existing': bool(replace_existing),
               'files': files, 'replaced': replaced,
               'created_at': datetime.now(timezone.utc).isoformat(),
               'caesar_running_at_publish': False,
               'note': '本次只复制作业内已验证的模型与工况，并重写指向目标目录的 CONTROLU；'
                       '未启动 CAESAR、未改写来源修订、未生成应力结果。'}
    receipt_path = job / ('native-publish-' + publish_id + '.json')
    receipt_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding='utf-8')
    (job / 'native-publish.json').write_text(
        json.dumps({'schema': SCHEMA, 'latest': receipt_path.name, 'target': str(target),
                    'status': 'published', 'publish_id': publish_id,
                    'created_at': receipt['created_at']}, ensure_ascii=False, indent=2),
        encoding='utf-8')

    return {'schema': SCHEMA, 'published': True, 'status': 'published', 'publish_id': publish_id,
            'job': str(job), 'target': str(target), 'files': replaced,
            'receipt': str(receipt_path),
            'message': '已发布到 %s；原窗口确认关闭后，打开该目录下的 MODEL.C2 即可。' % target}


def publish_report(job, target_dir, *, name=None, replace_existing=True):
    """把作业最新一次生成的报告发布到项目交付目录（默认 <项目>/report），不回写 MCP 内部。

    只复制登记在 report-artifact.json 里的 docx 与 html；缺文件时明确返回缺失状态，
    不临时生成报告、不改写作业内的报告正文。
    """
    job = adapter.job_path(job)
    target = _directory(target_dir, '目标目录')
    if target == job or target in job.parents or job in target.parents:
        raise ValueError('目标目录不能与作业修订相同，也不能互为上下级。')

    artifact_path = job / 'report-artifact.json'
    if not artifact_path.is_file():
        return {'schema': REPORT_SCHEMA, 'published': False, 'status': 'publish_report_missing',
                'job': str(job), 'target': str(target),
                'message': '作业里没有 report-artifact.json；先生成报告，再执行发布。'}
    artifact = json.loads(artifact_path.read_text(encoding='utf-8'))
    docx = Path(artifact.get('docx') or '')
    if not docx.is_absolute():
        docx = job / docx
    if not docx.is_file():
        return {'schema': REPORT_SCHEMA, 'published': False, 'status': 'publish_report_missing',
                'job': str(job), 'target': str(target), 'docx': str(docx),
                'message': '报告登记里的 docx 不存在；先生成报告，再执行发布。'}

    stem = name or docx.stem
    publish_id = uuid4().hex
    pairs = [(docx, stem + '.docx')]
    html = Path(artifact.get('html') or '')
    if html and not html.is_absolute():
        html = job / html
    if html and html.is_file():
        pairs.append((html, stem + '.html'))

    staged, files = [], []
    for source, target_name in pairs:
        temporary = target / (target_name + '.publish-' + publish_id + '.tmp')
        data = source.read_bytes()
        temporary.write_bytes(data)
        digest = _sha(source)
        if _sha(temporary) != digest:
            temporary.unlink(missing_ok=True)
            raise ValueError('复制后校验不一致：' + target_name)
        staged.append((temporary, target / target_name))
        files.append({'name': target_name, 'bytes': len(data), 'sha256': digest,
                      'source': str(source)})

    replaced = []
    for temporary, destination in staged:
        existed = destination.exists()
        if existed and not replace_existing:
            temporary.unlink(missing_ok=True)
            raise ValueError('目标已存在且未允许替换：' + destination.name)
        os.replace(temporary, destination)
        replaced.append({'name': destination.name, 'replaced': existed,
                         'sha256': _sha(destination), 'bytes': destination.stat().st_size})

    receipt = {'schema': REPORT_SCHEMA, 'publish_id': publish_id, 'job': str(job),
               'target': str(target), 'status': 'published', 'files': files, 'replaced': replaced,
               'report_status': artifact.get('status'),
               'created_at': datetime.now(timezone.utc).isoformat(),
               'note': '本次只复制作业内已生成的报告到项目交付目录；未重新生成报告、未改写来源修订。'}
    receipt_path = job / ('native-publish-report-' + publish_id + '.json')
    receipt_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding='utf-8')
    (job / 'native-publish-report.json').write_text(
        json.dumps({'schema': REPORT_SCHEMA, 'latest': receipt_path.name, 'target': str(target),
                    'status': 'published', 'publish_id': publish_id,
                    'created_at': receipt['created_at']}, ensure_ascii=False, indent=2),
        encoding='utf-8')

    return {'schema': REPORT_SCHEMA, 'published': True, 'status': 'published', 'publish_id': publish_id,
            'job': str(job), 'target': str(target), 'files': replaced, 'receipt': str(receipt_path),
            'message': '报告已发布到 %s。' % target}

