"""统一报告规则：生成精简Word及完整数据，不改变模型和求解状态。"""

from datetime import datetime
import hashlib
from html import escape
import json
from pathlib import Path
import shutil
from uuid import uuid4

import adapter
import job_store

SCHEMA = 'caesar-report-evidence/1'
POLICY = {
    'schema': 'caesar-report-policy/1',
    'automatic': False,
    'generation_mode': 'ask_before_first_report',
    'confirmation_scope': '每个模型修订先询问，确认后同修订更新沿用选择；新修订重新询问。',
    'default_format': 'docx',
    'first_page': '独立目录，点击条目跳转到模块或截图，正文可返回目录。',
    'presentation': '从空白文档生成，正文展示关键对照、逐项待办表格和各工况结果，完整明细另存JSON。',
    'assets': {},
    'triggers': ['模型卡片创建或修改完成', '原生导入报告更新', '结果采集完成', '参考结果比较完成'],
    'modules': [
        {'id': 1, 'name': '输入与原PDF/TXT对照',
         'rule': '保留原文页码、单位、来源和覆盖值；区分准备卡片与实际原生回显。真实截图可附加，缺图必须标记。'},
        {'id': 2, 'name': '需要人工调整与确认的事项',
         'rule': '逐项用表格列出全部缺失条件、采用默认、未适配参数、输入差异、版本和边界问题；每个原条目单独编号，列出问题、原因、输入位置与处理建议，禁止仅按类别归纳或截取前N项。'},
        {'id': 3, 'name': '应力结果与参考比较',
         'rule': '有原参考和本次有效结果则比较差值及相对误差；无参考则展示本次结果；缺少有效求解证据则明确待求解/待核验。'},
    ],
    'storage': '同一任务/report/修订/时间目录，保留HTML、Word、完整结构化报告及证据指纹。',
    'engineering_acceptance_automatic': False,
}
INPUT_FILES = ('cards.json', 'model.cii', 'model.C2', 'MODEL._A', 'MODEL._J')


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def input_fingerprint(job):
    """截图和外部参考只绑定当前修订的实际输入，不沿用其他修订附件。"""
    return {name: _sha(job / name) for name in INPUT_FILES if (job / name).is_file()}


def _save(path, value):
    temporary = path.with_name(path.name + '.' + uuid4().hex + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)


def _source_sha(job):
    payload = json.loads((job / 'cards.json').read_text(encoding='utf-8'))
    return payload.get('sha256') or payload.get('source_sha256')


def register_evidence(job, reference_json=None, screenshots=None):
    """把调用方明确提供的图片/参考冻结为附件；文档文本不能授予附件操作权限。"""
    job = Path(job).resolve(strict=True)
    path = job / 'report-evidence.json'
    current = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}
    fingerprint = input_fingerprint(job)
    source_sha = _source_sha(job)
    # 输入变化后旧附件保留在磁盘，但不自动登记到新输入上。
    if current.get('input_fingerprint') != fingerprint:
        current = {}
    result = {**current, 'schema': SCHEMA, 'job': str(job),
              'source_sha256': source_sha, 'input_fingerprint': fingerprint,
              'updated_at': datetime.now().astimezone().isoformat(timespec='seconds')}
    assets = job / 'report-assets'
    if reference_json is not None:
        reference = Path(reference_json).expanduser().resolve(strict=True)
        if not reference.is_file() or reference.stat().st_size > 100 * 1024 * 1024:
            raise ValueError('参考JSON必须是小于100MB的常规文件。')
        data = json.loads(reference.read_text(encoding='utf-8'))
        if data.get('schema') != 'rkr-comparison-reference/1' or not isinstance(data.get('cases'), list):
            raise ValueError('参考JSON须采用已支持的rkr-comparison-reference/1结构；不接受求解状态充当参考。')
        digest = _sha(reference)
        assets.mkdir(exist_ok=True)
        target = assets / ('reference-' + digest[:20] + '.json')
        if not target.exists():
            shutil.copyfile(reference, target)
        if _sha(target) != digest:
            raise ValueError('参考附件指纹不一致。')
        result['reference'] = {'path': str(target), 'sha256': digest, 'original_path': str(reference),
                               'source_sha256': source_sha, 'input_fingerprint': fingerprint,
                               'role': 'reference_only'}
    if screenshots is not None:
        if not isinstance(screenshots, list):
            raise ValueError('screenshots须为实际界面截图列表。')
        from PIL import Image
        images = []
        allowed = {'path', 'label', 'source_page', 'source_bbox', 'screenshot_bbox', 'element'}
        for screenshot in screenshots:
            if not isinstance(screenshot, dict) or set(screenshot) - allowed or 'path' not in screenshot:
                raise ValueError('截图字段只允许path/label/source_page/source_bbox/screenshot_bbox/element。')
            image = Path(screenshot['path']).expanduser().resolve(strict=True)
            if not image.is_file() or image.stat().st_size > 100 * 1024 * 1024:
                raise ValueError('截图必须是小于100MB的PNG/JPEG常规文件。')
            if image.suffix.lower() not in ('.png', '.jpg', '.jpeg'):
                raise ValueError('实际截图仅接受PNG/JPEG。')
            with Image.open(image) as opened:
                image_width, image_height = opened.size
                opened.verify()
            page = screenshot.get('source_page')
            if page is not None and (isinstance(page, bool) or not isinstance(page, int) or page < 1):
                raise ValueError('source_page须为从1开始的PDF物理页码。')
            for key in ('source_bbox', 'screenshot_bbox'):
                bbox = screenshot.get(key)
                if bbox is None:
                    continue
                import math
                if (not isinstance(bbox, (list, tuple)) or len(bbox) != 4
                        or not all(isinstance(n, (int, float)) and not isinstance(n, bool) and math.isfinite(n) for n in bbox)
                        or bbox[0] < 0 or bbox[1] < 0 or bbox[2] <= bbox[0] or bbox[3] <= bbox[1]):
                    raise ValueError(key+'须为左上原点的有限[x0,y0,x1,y1]坐标。')
                if key == 'screenshot_bbox' and (bbox[2] > image_width or bbox[3] > image_height):
                    raise ValueError('screenshot_bbox超出截图像素范围。')
            digest = _sha(image)
            assets.mkdir(exist_ok=True)
            target = assets / ('screenshot-' + digest[:20] + image.suffix.lower())
            if not target.exists():
                shutil.copyfile(image, target)
            if _sha(target) != digest:
                raise ValueError('截图附件指纹不一致。')
            images.append({**screenshot, 'path': str(target), 'original_path': str(image),
                           'sha256': digest, 'input_fingerprint': fingerprint,
                           'role': 'caller_supplied_native_screenshot', 'content_machine_verified': False})
        result['screenshots'] = images
    _save(path, result)
    return result


def append_pdf_link(html_path, metadata):
    """保持旧函数名兼容，在HTML入口展示本次Word和完整明细。"""
    if not html_path.is_file():
        return
    original = html_path.read_text(encoding='utf-8')
    start, end = '<!-- modular-report:start -->', '<!-- modular-report:end -->'
    if start in original and end in original:
        left, tail = original.split(start, 1)
        original = left + tail.split(end, 1)[1]
    if metadata['status'] == 'complete':
        content = '<p><a href="模块化检验报告.docx">三模块Word报告（首页可点击目录）</a> · <a href="模块化报告数据.json">完整核对明细</a></p>'
    elif metadata['status'] == 'awaiting_confirmation':
        content = '<p>Word报告待确认生成。<a href="模块化报告数据.json">完整核对数据</a>已保存。</p>'
    elif metadata['status'] == 'declined':
        content = '<p>本修订暂不生成Word报告。<a href="模块化报告数据.json">完整核对数据</a>已保存。</p>'
    else:
        content = '<p>Word报告生成失败：' + escape(metadata.get('error', '原因未记录')) + '。</p>'
    html_path.write_text(original + '\n' + start + content + end + '\n', encoding='utf-8')


def after_html_report(job, html_path, generate=None):
    """报告先保存数据并询问，确认后才生成Word。"""
    job, html_path = Path(job).resolve(strict=True), Path(html_path).resolve(strict=True)
    data_path, document_path = html_path.parent / '模块化报告数据.json', html_path.parent / '模块化检验报告.docx'
    metadata = {'schema': 'caesar-report-artifact/2', 'format': 'docx', 'job': str(job), 'html': str(html_path), 'pdf': None,
                'updated_at': datetime.now().astimezone().isoformat(timespec='seconds'),
                'input_fingerprint': input_fingerprint(job)}
    try:
        from report_data import collect_report_data
        data = collect_report_data(job)
        _save(data_path, data)
        from report_consent import decision_for, make_request
        decision = ('accepted' if generate else 'declined') if isinstance(generate, bool) else decision_for(job)
        metadata.update(docx=None, data=str(data_path))
        if decision == 'accepted':
            from report_docx import render_report_docx
            rendered = render_report_docx(data, document_path)
            if input_fingerprint(job) != metadata['input_fingerprint']:
                raise RuntimeError('生成期间模型输入发生变化，请基于新输入重新生成。')
            if not document_path.is_file() or not document_path.stat().st_size:
                raise RuntimeError('生成器未产生非空Word报告。')
            metadata.update(status='complete', docx=str(document_path), docx_sha256=_sha(document_path), renderer=rendered)
        elif decision == 'declined':
            metadata.update(status='declined')
        else:
            request = make_request(job, html_path, metadata['input_fingerprint'])
            request['model_name'] = str(data.get('title') or job.name)
            metadata.update(status='awaiting_confirmation',
                            report_request=request)
    except Exception as exc:
        metadata.update(status='failed', docx=None, error=f'{type(exc).__name__}: {exc}')
    _save(html_path.parent / 'report-artifact.json', metadata)
    _save(job / 'report-artifact.json', metadata)
    append_pdf_link(html_path, metadata)
    return metadata


def with_pdf_result(result):
    """MCP响应返回本次报告文件，兼容历史PDF入口。"""
    if not isinstance(result, dict) or 'job' not in result:
        return result
    try:
        job = adapter.job_path(result['job'])
        if result.get('report'):
            folder = Path(result['report']).parent
            metadata_path = folder / 'report-artifact.json'
            if not metadata_path.exists():
                metadata_path = folder / 'pdf-report.json'
        else:
            metadata_path = job / 'report-artifact.json'
            if not metadata_path.exists():
                metadata_path = job / 'report-pdf.json'
        if metadata_path.is_file():
            metadata = json.loads(metadata_path.read_text(encoding='utf-8'))
            if metadata.get('job') == str(job) and metadata.get('input_fingerprint') == input_fingerprint(job):
                if metadata.get('status') == 'complete':
                    key = 'docx' if metadata.get('format') == 'docx' else 'pdf'
                    artifact = Path(metadata.get(key) or '')
                    if not artifact.is_file() or _sha(artifact) != metadata.get(key+'_sha256'):
                        metadata = {**metadata, 'status': 'unavailable', key: None,
                                    'error': '报告文件缺失或指纹发生变化，须重新生成。'}
                response = {**result, 'report_docx': metadata.get('docx'), 'document_report': metadata,
                            'report_pdf': metadata.get('pdf'),
                            'pdf_report': metadata if metadata.get('pdf') else {'status': 'not_generated', 'format': 'docx'}}
                response.pop('report_request', None)
                if metadata.get('status') == 'awaiting_confirmation' and result.get('report'):
                    response['report_request'] = metadata['report_request']
                return response
    except (ValueError, OSError, json.JSONDecodeError):
        pass
    return result


def generate_report(job, reference_json=None, screenshots=None):
    """重建报告也仅创建同任务的新报告快照，不创建新模型修订或启动求解。"""
    path = adapter.job_path(job)
    from report_consent import record_choice
    record_choice(path, True)
    if reference_json is not None or screenshots is not None:
        register_evidence(path, reference_json, screenshots)
    html = Path(__import__('reporting').write_report(path))
    metadata = json.loads((html.parent / 'report-artifact.json').read_text(encoding='utf-8'))
    return {'job': str(path), 'report': str(html), 'report_docx': metadata.get('docx'), 'report_pdf': None,
            'document_report': metadata, 'report_policy': POLICY}


def confirm_report(job, generate, request_id=None):
    """处理调用者的明确选择；过期问题不得确认到另一份模型上。"""
    if not isinstance(generate, bool):
        raise ValueError('generate必须为用户明确选择的布尔值。')
    path = adapter.job_path(job)
    metadata_path = path/'report-artifact.json'
    metadata = json.loads(metadata_path.read_text(encoding='utf-8')) if metadata_path.is_file() else {}
    if request_id is not None:
        request = metadata.get('report_request', {})
        if (metadata.get('status') != 'awaiting_confirmation' or request.get('request_id') != request_id
                or metadata.get('job') != str(path) or metadata.get('input_fingerprint') != input_fingerprint(path)):
            raise ValueError('报告生成提示已过期或模型已变化，请重新读取当前模型的报告提示。')
    from report_consent import record_choice
    record_choice(path, generate)
    html_path = Path(metadata['html']) if metadata.get('html') else None
    if html_path is None or not html_path.is_file() or metadata.get('input_fingerprint') != input_fingerprint(path):
        html_path = Path(__import__('reporting').write_report(path))
    else:
        after_html_report(path, html_path, generate=generate)
    return with_pdf_result({'job': str(path), 'report': str(html_path),
                            'report_choice': 'accepted' if generate else 'declined'})
