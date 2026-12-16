"""只读汇集三模块报告；来源、准备卡片、原生输入和本次求解各自留证。"""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any

from compare_rkr_results import (
    DEFAULT_TOLERANCES, DISPLACEMENT_FIELDS, RESTRAINT_FIELDS, STRESS_FIELDS, PSI_MPA,
    compare_results, load_native_results,
)
from native_xml_results import load_native_xml_results


SCHEMA = 'caesar-modular-report/1'
INPUT_FILES = ('cards.json', 'model.cii', 'model.C2', 'MODEL._A', 'MODEL._J')
_ABSENT = object()
_ELEMENT_FIELDS = (
    'n1', 'n2', 'kind', 'dx', 'dy', 'dz', 'diameter_mm', 'thickness_mm',
    'bend_radius_mm', 'bend_flange_count', 'bend_intermediate_nodes',
    'weight_kg', 'rigid_type', 'second_diameter_mm', 'second_thickness_mm',
    'reducer_alpha_deg', 'element_name', 'expansion_joint',
)
_ROW_METADATA = {'provenance', 'source', 'assumed', 'element_id', 'component_override_fields', 'explicit_fields', 'inherited_fields'}
_XML_STRESS_FIELDS = ('bending_mpa', 'torsion_mpa', 'sif_in_plane', 'sif_out_plane',
                      'code_stress_mpa', 'allowable_mpa', 'ratio_percent')


def _same(a: Any, b: Any, tolerance: float = 1e-8) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isfinite(a) and math.isfinite(b) and abs(a - b) <= max(tolerance, abs(a) * 1e-7)
    return a == b


def _unit(field: str) -> str:
    field = re.sub(r'\[\d+\]', '', field).split('.')[-1]
    if field in ('n1', 'n2', 'node', 'id', 'material_id', 'code_id', 'connecting_node'):
        return '编号'
    if field.endswith('_n_per_mm'):
        return 'N/mm'
    if field.endswith('_nm_per_deg'):
        return 'N·m/°'
    if field in ('dx', 'dy', 'dz') or field.endswith('_mm') or field in ('xyz_mm', 'diameter_mm', 'thickness_mm'):
        return 'mm'
    if field.endswith('_mpa'):
        return 'MPa'
    if field.endswith('_kg_m3'):
        return 'kg/m³'
    if field.endswith('_kg'):
        return 'kg'
    if field.endswith('_per_c'):
        return '1/°C'
    if field.endswith('_cases_c') or field.endswith('_c'):
        return '°C'
    if field.endswith('_f'):
        return '°F'
    if field.endswith(('_n', '_N')):
        return 'N'
    if field.endswith(('_nm', '_Nm')):
        return 'N·m'
    if field.endswith('_percent'):
        return '%'
    if field.endswith('_deg'):
        return '°'
    if field.endswith('_rad'):
        return 'rad'
    return ''


def _pages(value: Any) -> set[int]:
    result = set()
    if isinstance(value, dict):
        for key, item in value.items():
            if key in ('page', 'pdf_page', 'source_page') and isinstance(item, int) and not isinstance(item, bool) and item > 0:
                result.add(item)
            elif isinstance(item, (dict, list, tuple)):
                result.update(_pages(item))
    elif isinstance(value, (list, tuple)):
        for item in value:
            result.update(_pages(item))
    return result


def _leaves(value: Any, prefix: str = ''):
    """槽位用从1开始的下标；None整槽也保留，不以零补齐。"""
    if isinstance(value, dict):
        for key, item in value.items():
            if key in _ROW_METADATA or key in ('evidence', 'source_evidence', 'document_evidence', 'original_document_evidence'):
                continue
            yield from _leaves(item, f'{prefix}.{key}' if prefix else str(key))
    elif isinstance(value, (list, tuple)) and value:
        for index, item in enumerate(value, 1):
            yield from _leaves(item, f'{prefix}[{index}]')
    else:
        yield prefix, value


class _Context:
    def __init__(self, job: Path):
        self.job = job
        self.fingerprints: dict[str, str] = {}
        self.items: list[dict] = []
        self.artifacts: list[dict] = []
        self._seen_issues: set[str] = set()

    def file(self, path: Path | str) -> Path:
        path = Path(path).expanduser()
        return path if path.is_absolute() else self.job / path

    def digest(self, path: Path | str) -> str | None:
        path = self.file(path)
        if not path.is_file() or path.is_symlink():
            return None
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        self.fingerprints[str(path.resolve())] = digest
        return digest

    def json(self, name: str, required: bool = False) -> dict:
        path = self.file(name)
        if not path.exists() and not required:
            return {}
        try:
            if not path.is_file() or path.is_symlink() or path.stat().st_size > 100 * 1024 * 1024:
                raise ValueError('不是小于100MiB的常规JSON文件。')
            raw = path.read_bytes()
            self.fingerprints[str(path.resolve())] = hashlib.sha256(raw).hexdigest()
            value = json.loads(raw.decode('utf-8-sig'))
            if not isinstance(value, dict):
                raise ValueError('JSON顶层不是对象。')
            return value
        except (OSError, ValueError, UnicodeError) as exc:
            self.issue('error', name, f'无法读取报告依据：{exc}', '修复文件后重新生成报告。', {'path': str(path)})
            if required:
                raise ValueError(f'{name}无法读取：{exc}') from exc
            return {}

    def issue(self, severity: str, location: str, issue: str, action: str, evidence: Any = None):
        row = {'severity': severity, 'location': str(location), 'issue': str(issue),
               'action': action, 'evidence': deepcopy(evidence) if evidence is not None else {}}
        key = json.dumps(row, ensure_ascii=False, sort_keys=True, default=str)
        if key not in self._seen_issues:
            self._seen_issues.add(key)
            self.items.append(row)

    def artifact(self, label: str, name: Path | str):
        path = self.file(name)
        if self.digest(path) is not None and not any(x['path'] == str(path.resolve()) for x in self.artifacts):
            self.artifacts.append({'label': label, 'path': str(path.resolve())})

    def input_fingerprint(self) -> dict[str, str]:
        return {name: digest for name in INPUT_FILES if (digest := self.digest(name)) is not None}

    def matches(self, name: str, record: Any, *, stat: bool = False) -> bool:
        if not isinstance(record, (dict, str)):
            return False
        expected = record if isinstance(record, str) else record.get('sha256')
        digest = self.digest(name)
        if not expected or digest != expected:
            return False
        if stat:
            metadata = self.file(name).stat()
            return (isinstance(record, dict) and record.get('bytes') == metadata.st_size
                    and record.get('mtime_ns') == metadata.st_mtime_ns and metadata.st_size > 0)
        return True


def _source(ctx: _Context, payload: dict, document: dict) -> dict:
    original = str(document.get('source') or payload.get('source') or '')
    original_path = ctx.file(original) if original else None
    suffix = str(document.get('format') or (original_path.suffix.lstrip('.') if original_path else '')
                 or ('directory' if original_path is not None and original_path.is_dir() else 'unknown')).lower()
    snapshot = ctx.job / ('source.' + suffix)
    if snapshot.is_file():
        path = snapshot
    elif not document and suffix == 'txt' and (ctx.job / 'e3d-source.txt').is_file():
        # 旧直管流程已冻结同一原TXT；原始路径移动不应丢失快照来源。
        path = ctx.job / 'e3d-source.txt'
    else:
        path = original_path or snapshot
    expected = document.get('sha256') or payload.get('sha256') or payload.get('source_sha256')
    digest = ctx.digest(path)
    verified = bool(expected and digest == expected and payload.get('sha256', expected) == expected)
    if not verified:
        ctx.issue('error', '来源文档', '原PDF/TXT不存在或SHA256与当前建模记录不一致。',
                  '恢复本修订原始来源快照，或重新解析来源并建立修订；不要把旧解析记录套在新文档上。',
                  {'path': str(path), 'expected_sha256': expected, 'actual_sha256': digest})
    return {'path': str(path.resolve()), 'sha256': digest or expected, 'type': suffix,
            'verified': verified, 'document_sha256': expected, 'original_path': original,
            **({'page_range': deepcopy(document['page_range'])} if 'page_range' in document else {})}


def _evidence(ctx: _Context, payload: dict, source: dict) -> dict:
    manifest = ctx.json('report-evidence.json')
    current = ctx.input_fingerprint()
    result = {'input_fingerprint': current, 'source_sha256': source.get('sha256'),
              'screenshots': [], 'reference': None, 'rejected': []}
    if not manifest:
        return result
    valid = (manifest.get('schema') == 'caesar-report-evidence/1'
             and manifest.get('input_fingerprint') == current and bool(current)
             and source.get('verified') is True
             and manifest.get('source_sha256') == source.get('sha256')
             and (not manifest.get('job') or ctx.file(manifest['job']).resolve() == ctx.job))

    def reject(record, reason):
        result['rejected'].append({'path': str(record.get('path', '')), 'reason': reason})
        ctx.issue('warning', '报告附件', reason, '对当前修订重新登记证据附件。', record)

    for record in manifest.get('screenshots', []):
        if not isinstance(record, dict):
            reject({}, '截图登记不是对象，未采用。')
            continue
        if not valid or record.get('input_fingerprint', manifest.get('input_fingerprint')) != current:
            reject(record, '截图的来源或输入指纹已过期，未作为当前模型证据。')
            continue
        path = ctx.file(record.get('path', ''))
        if not record.get('sha256') or ctx.digest(path) != record['sha256']:
            reject(record, '截图文件缺失或内容SHA256不同，未采用。')
            continue
        try:
            from PIL import Image
            with Image.open(path) as opened:
                opened.verify()
        except (ImportError, OSError, ValueError) as exc:
            reject(record, f'截图未通过图片完整性读取：{exc}')
            continue
        page = record.get('source_page')
        if page is not None and (isinstance(page, bool) or not isinstance(page, int) or page < 1):
            reject(record, '截图对应源页码无效，未采用。')
            continue
        item = {**deepcopy(record), 'path': str(path.resolve()), 'verified': True,
                'source_sha256': source['sha256'], 'input_fingerprint': current,
                'content_machine_verified': False}
        result['screenshots'].append(item)
        ctx.artifact(item.get('label') or '原生界面截图附件', path)
    record = manifest.get('reference')
    if isinstance(record, dict):
        path = ctx.file(record.get('path', ''))
        binding = record.get('input_fingerprint', manifest.get('input_fingerprint'))
        # 兼容早期明确登记使用cards单值SHA；新的附件须携带全量输入指纹。
        source_bound = record.get('source_sha256') == source.get('sha256')
        if not valid or binding != current or not source_bound:
            reject(record, '参考结果的来源或输入指纹已过期，未用于比较。')
        elif not record.get('sha256') or ctx.digest(path) != record['sha256']:
            reject(record, '参考结果文件缺失或SHA256不同，未用于比较。')
        elif record.get('job_input_sha256', current.get('cards.json')) != current.get('cards.json'):
            reject(record, '参考结果绑定的cards.json不同，未用于比较。')
        else:
            reference = ctx.json(str(path))
            if reference.get('schema') != 'rkr-comparison-reference/1' or not isinstance(reference.get('cases'), list):
                reject(record, '参考结果JSON结构不受支持，未用于比较。')
            else:
                result['reference'] = {**deepcopy(record), 'path': str(path.resolve()), 'verified': True}
                ctx.artifact('明确绑定的来源参考结果', path)
    return result


def _case_key(case: Any, index: int | None = None) -> tuple | None:
    try:
        if isinstance(case, dict):
            number = case.get('number', case.get('case_number', index))
            kind = case.get('stress_type', case.get('type'))
            expression = case.get('expression')
        else:
            match = re.fullmatch(r'\s*(?:CASE\s+)?(\d+)\s+\(([\w-]+)\)\s+(.+)', str(case), re.I)
            if match:
                number, kind, expression = match.groups()
            else:
                match = re.fullmatch(r'\s*(.+?)\s*\(([\w-]+)\)\s*', str(case), re.I)
                if not match or index is None:
                    return None
                expression, kind = match.groups()
                number = index
        if isinstance(number, bool) or not number or not kind or not expression:
            return None
        definition = re.sub(r'\s+', '', str(expression)).upper()
        return int(number), str(kind).upper(), re.sub(rf'^L{int(number)}=', '', definition)
    except (TypeError, ValueError):
        return None


def _expected_cases(payload: dict, document: dict) -> list[tuple | None]:
    cases = payload.get('load_cases_to_run') or document.get('load_cases') or payload.get('source_model', {}).get('load_cases') or []
    # 不能静默删掉无效的计划工况；None会使完整性检查失败。
    return [_case_key(case, index) for index, case in enumerate(cases, 1)]


def _stress_endpoint_sequence(payload: dict) -> tuple[list[tuple[int, bool]], list[str]]:
    """从本修订实际元素及弯头分段记录构造端行顺序，保留刚性空端。"""
    model = payload.get('source_model', {})
    elements = model.get('elements', [])
    layouts = {str(row.get('element_id')): row for row in payload.get('card_mapping', {}).get('bend_additional_nodes', [])}
    sequence, reasons = [], []
    if not elements:
        return [], ['当前模型没有可验证应力端行的元素记录。']
    for element in elements:
        n1, n2 = element.get('n1'), element.get('n2')
        if any(isinstance(n, bool) or not isinstance(n, int) or n <= 0 for n in (n1, n2)):
            reasons.append(f"单元{element.get('id')}的原始端点无效，不能确认结果完整性。")
            continue
        interior = []
        if element.get('kind') == 'bend':
            layout = layouts.get(str(element.get('id')))
            if layout is not None and isinstance(layout.get('positions'), list):
                positions = layout['positions']
            elif 'bend_intermediate_nodes' in element and isinstance(element['bend_intermediate_nodes'], list):
                positions = element['bend_intermediate_nodes']
            else:
                reasons.append(f"弯头单元{element.get('id')}缺少明确附加节点/分段记录，不能猜测端行。")
                continue
            try:
                total = float(element.get('bend_angle_deg', 180))
                ordered = sorted(positions, key=lambda row: total / 2 if row['angle_deg'] == -2.02020 else row['angle_deg'])
                interior = [row['node'] for row in ordered]
                if (any(isinstance(n, bool) or not isinstance(n, int) or n <= 0 for n in interior)
                        or len(set([n1, *interior, n2])) != len(interior) + 2):
                    raise ValueError('弯头附加节点无效或重复。')
            except (ValueError, KeyError, TypeError) as exc:
                reasons.append(f"弯头单元{element.get('id')}分段记录无法核验：{exc}")
                continue
        chain = [n1, *interior, n2]
        for start, end in zip(chain, chain[1:]):
            blank = element.get('kind') == 'rigid'
            sequence.extend([(start, blank), (end, blank)])
    return sequence, reasons


def _job_bound(ctx: _Context, record: dict, *, required: bool = False) -> bool:
    value = record.get('job')
    if not value:
        return not required
    try:
        return ctx.file(value).resolve() == ctx.job
    except (OSError, ValueError, TypeError):
        return False


def _input_echo_bound(ctx: _Context, attempt: dict, process: dict, proof: dict) -> bool:
    current = ctx.input_fingerprint()
    after, before = attempt.get('files_after_observed_export', {}), attempt.get('files_before', {})
    attempt_identity = attempt if attempt.get('job') else ctx.json('task-context.json')
    if (_job_bound(ctx, attempt_identity, required=True) and current and all(ctx.matches(name, after.get(name), stat=True)
                       and (name == 'MODEL._J' or before.get(name, {}).get('sha256') == digest) for name, digest in current.items())
            and ctx.matches('MODEL.NTXT', after.get('MODEL.NTXT'), stat=True)):
        return True
    return bool(_job_bound(ctx, process, required=True) and _job_bound(ctx, proof, required=True)
                and current and process.get('input_fingerprint') == current and proof.get('input_fingerprint') == current
                and ctx.matches('MODEL.NTXT', proof.get('output_evidence', {}).get('files', {}).get('MODEL.NTXT'), stat=True))


def _native_run(ctx: _Context, native: dict, payload: dict, document: dict, source: dict) -> dict:
    if native.get('schema') == 'caesar-native-xml-results/1':
        return _xml_run_evidence(ctx, native, payload, document, source)
    attempt, process, proof = (ctx.json(name) for name in ('analysis-attempt.json', 'analysis-process.json', 'analysis-proof.json'))
    expected = _expected_cases(payload, document)
    actual = [_case_key(c) for c in native.get('cases', [])]
    sequence, sequence_reasons = _stress_endpoint_sequence(payload)
    complete = (bool(expected) and None not in expected and len(set(expected)) == len(expected) and Counter(expected) == Counter(actual)
                and bool(sequence) and not sequence_reasons
                and all([(row.get('node'), row.get('blank') is True or row.get('numeric_columns_present') is False)
                         for row in case.get('stress_rows', [])] == sequence for case in native.get('cases', []))
                and all(any(not row.get('blank') and all(row.get('normalized', {}).get(k) is not None for k in STRESS_FIELDS)
                            for row in case.get('stress_rows', [])) for case in native.get('cases', [])))
    reasons = list(sequence_reasons)
    if not complete:
        reasons.append('原生输出没有完整覆盖当前计划工况、逐单元端行数量/顺序/节点及应力字段，或工况类型/表达式不同。')
    manual = {}
    if attempt:
        from document_results import observed_run_evidence
        manual = observed_run_evidence(ctx.job, {
            'status': 'passed' if complete else 'incomplete',
            'summary': {'expected_cases': len(expected), 'matched_cases': len(actual) if complete else 0},
        }, attempt)
        if not _job_bound(ctx, attempt):
            manual['verified'] = False
            manual.setdefault('reasons', []).append('求解观察记录属于另一job。')
        if not manual.get('verified'):
            reasons.extend(manual.get('reasons', []))
    current = ctx.input_fingerprint()
    cli_outputs = proof.get('output_evidence', {}).get('files', {})
    cli = bool(_job_bound(ctx, process, required=True) and _job_bound(ctx, proof, required=True)
               and current and proof.get('input_fingerprint') == current and process.get('input_fingerprint') == current
               and proof.get('native_output_ready') is True and process.get('native_output_ready') is True
               and proof.get('status') == process.get('status') == 'native_output_ready'
               and proof.get('exit_code') == process.get('exit_code') == 0
               and proof.get('run_token') and proof.get('run_token') == process.get('run_token')
               and all(cli_outputs.get(name, {}).get('fresh') is True
                       and ctx.matches(name, cli_outputs.get(name), stat=True) for name in ('MODEL.NTXT', 'MODEL.OUT')))
    verified = bool(complete and source.get('verified') and (manual.get('verified') or cli))
    if (process or proof) and (not _job_bound(ctx, process, required=True) or not _job_bound(ctx, proof, required=True)):
        reasons.append('CLI过程/证明未明确绑定当前job，或声明的是另一job。')
    if not verified and not reasons:
        reasons.append('缺少与当前cards.json、CII、原生模型和输出同时匹配的本次求解证据。')
    failed = (process.get('status') in ('native_solver_failed', 'native_solver_timeout', 'native_solver_launch_failed',
                                      'native_solver_missing_outputs')
              or process.get('exit_code') not in (None, 0))
    return {'verified': verified, 'analysis_complete': verified, 'expected_cases': expected, 'actual_cases': actual,
            'reasons': [] if verified else reasons, 'route': manual.get('route') if manual.get('verified') else 'configured_cli' if cli else None,
            'failed': bool(failed and not verified), 'input_echo_bound': _input_echo_bound(ctx, attempt, process, proof),
            'attempt': attempt, 'process': process, 'proof': proof}


def _xml_local_file(ctx: _Context, value: Any) -> Path:
    if not isinstance(value, str) or not value:
        raise ValueError('XML导出凭证缺少文件路径。')
    path = ctx.file(value)
    resolved = path.resolve(strict=True)
    if not resolved.is_relative_to(ctx.job) or not resolved.is_file():
        raise ValueError('XML及解析归档必须位于当前修订内。')
    for component in (path, *path.parents):
        if component.is_symlink() or component.is_junction():
            raise ValueError('XML导出证据不能经过链接。')
        if component.resolve() == ctx.job:
            break
    return resolved


def _load_xml_output(ctx: _Context) -> dict:
    """直接重读XML核对归档，不信任解析JSON中的数值或单个成功标志。"""
    proof = ctx.json('native-results.json')
    if not proof:
        return {}
    xml = _xml_local_file(ctx, proof.get('xml_file'))
    archive = _xml_local_file(ctx, proof.get('parsed_results_file'))
    if xml.parent != archive.parent:
        raise ValueError('XML与解析归档不属于同一隔离导出目录。')
    parsed = load_native_xml_results(xml)
    saved = ctx.json(str(archive), required=True)
    if saved != parsed or not ctx.matches(xml, proof.get('xml_fingerprint'), stat=True):
        raise ValueError('XML、解析归档或导出指纹不同，不能沿用旧结果。')
    parsed['xml_export_evidence'] = proof
    for case in parsed['cases']:
        for field in ('stress_rows', 'displacement_rows', 'restraint_rows', 'global_force_rows', 'local_force_rows'):
            for index, row in enumerate(case.get(field) or [], 1):
                row['evidence'] = {'path': str(xml), 'sha256': parsed['sources'][0]['sha256'],
                                   'format': 'native_xml', 'case': case['number'], 'report_rows': field,
                                   'row_1based': index, 'node': row.get('node'), 'end': row.get('end')}
    return parsed


def _xml_run_evidence(ctx: _Context, native: dict, payload: dict, document: dict, source: dict) -> dict:
    """证明既有_P的导出；没有独立求解后输入绑定时不宣称本次求解完成。"""
    proof = native.get('xml_export_evidence', {})
    worker = proof.get('worker') if isinstance(proof.get('worker'), dict) else {}
    process = worker.get('process') if isinstance(worker.get('process'), dict) else {}
    expected = _expected_cases(payload, document)
    actual = [_case_key(case) for case in native.get('cases', [])]
    sequence, sequence_reasons = _stress_endpoint_sequence(payload)
    complete = (bool(expected) and None not in expected and len(set(expected)) == len(expected)
                and Counter(expected) == Counter(actual) and bool(sequence) and not sequence_reasons
                and all([row.get('node') for row in case.get('stress_rows') or []] == [node for node, _ in sequence]
                        for case in native.get('cases', [])))
    input_names = ('cards.json', 'model.cii', 'MODEL._A', 'MODEL._J', 'MODEL.NTXT')
    current = {name: ctx.digest(name) for name in input_names}
    input_fingerprint = proof.get('input_fingerprint') if isinstance(proof.get('input_fingerprint'), dict) else {}
    bound = all(current.values()) and all(input_fingerprint.get(name) == digest for name, digest in current.items())
    context = proof.get('context_transaction') if isinstance(proof.get('context_transaction'), dict) else {}
    safe = (proof.get('schema') == 'caesar-native-xml-export/1' and _job_bound(ctx, proof, required=True)
            and proof.get('status') == 'native_xml_export_completed' and proof.get('success') is True
            and proof.get('source_files_unchanged') is True and proof.get('view_inputs_unchanged') is True
            and proof.get('job_context_restored') is True and proof.get('lock_retained') is False
            and proof.get('source_guards_retained') is not True and context.get('status') == 'restored'
            and context.get('manual_recovery_required') is not True
            and process.get('status') == 'completed' and process.get('exit_code') == 0
            and process.get('timed_out') is not True and process.get('process_tree_exit_confirmed') is True
            and process.get('owned_processes_remaining') == 0 and process.get('finished_epoch_ns') is not None)
    files_bound = (bound and ctx.matches('MODEL._P', proof.get('source_result_fingerprint'), stat=True)
                   and ctx.matches(proof.get('xml_file', ''), proof.get('xml_fingerprint'), stat=True))
    if files_bound:
        view = Path(proof['xml_file']).parent
        copy_names = ('cards.json', 'MODEL._A', 'MODEL._J', 'MODEL.NTXT')
        before, after = proof.get('view_fingerprints_before'), proof.get('view_fingerprints_after')
        files_bound = (isinstance(before, dict) and before == after
                       and before.get('MODEL._P') == proof['source_result_fingerprint']['sha256']
                       and all(before.get(name) == current[name] and ctx.digest(view / name) == current[name] for name in copy_names)
                       and ctx.digest(view / 'MODEL._P') == proof['source_result_fingerprint']['sha256']
                       and Path(native['job_name']).resolve() == (view / 'MODEL._P').resolve())
    export_verified = bool(complete and safe and files_bound and native.get('format_verified') is True)
    reasons = list(sequence_reasons)
    if not complete:
        reasons.append('XML工况身份或完整逐元素端点顺序与当前模型计划不一致。')
    if not safe or not files_bound:
        reasons.append('XML导出凭证、整树退出、恢复状态、输入或_P/XML指纹未同时通过。')
    pending = '既有_P已读取；缺少该次求解完成后的完整输入绑定，当前输入与_P的求解对应关系待确认。'
    if export_verified:
        reasons.append(pending)
        ctx.issue('warning', '既有原生结果与当前输入的求解绑定', pending,
                  '核对求解前后_A的实际字段及求解后输入/结果指纹；导出成功不替代新求解证据。',
                  {'path': str(ctx.job / 'native-results.json'), 'source_result_fingerprint': proof.get('source_result_fingerprint')})
    attempt = ctx.json('gui-analysis-attempt.json')
    before_a = attempt.get('input_fingerprints', {}).get('MODEL._A')
    if before_a and before_a != current['MODEL._A']:
        ctx.issue('warning', 'MODEL._A 求解前后SHA', '求解前记录的_A与当前_A的SHA256不同；尚未独立确认为仅元数据重写。',
                  '逐字段核对求解前副本及当前_A；当前几何/卡片核对仅证明当前输入，不能补证_P的历史输入绑定。',
                  {'before_sha256': before_a, 'current_sha256': current['MODEL._A'], 'attempt': str(ctx.job / 'gui-analysis-attempt.json')})
    # XML的数字刚性端与ASCII空刚性端表达不同，只在当前输入端点顺序完全匹配时标识其显示语义。
    if complete:
        for case in native['cases']:
            for row, (_, rigid) in zip(case['stress_rows'], sequence):
                row['blank'] = rigid
                row['numeric_columns_present'] = not rigid
                row['input_rigid_endpoint'] = rigid
    return {'verified': False, 'analysis_complete': False, 'new_solver_run_verified': False,
            'result_export_verified': export_verified, 'current_input_solver_binding': 'pending',
            'source_verified': source.get('verified') is True, 'expected_cases': expected, 'actual_cases': actual,
            'results_complete_in_xml_scope': bool(complete), 'reasons': reasons, 'route': 'native_dll_existing_P_xml',
            'failed': False, 'input_echo_bound': False, 'attempt': attempt, 'process': process, 'proof': proof}


def _native_inputs(ctx: _Context, payload: dict, document: dict, run: dict) -> dict:
    result = {'elements': {}, 'nodes': {}, 'forces': {}, 'load_cases': {}, 'execution': {}, 'code_editions': [],
              'native_versions': [], 'configuration': {}, 'checks': {}}
    model = payload.get('source_model', {})
    native_path = ctx.job / 'MODEL._A'
    if not native_path.is_file() and (ctx.job / 'model.C2').is_file():
        # 尚未打开输入界面时原生数据仍压缩在C2；使用已适配的只读容器解析。
        native_path = ctx.job / 'model.C2'
    geometry, geometry_evidence = None, {}

    def geometry_diagnostics(coordinates_complete=False):
        for diagnostic in (geometry or {}).get('diagnostics', []):
            # 当前_A未适配的坐标块可由绑定OUT的显式坐标表补证；仍保留闭环等真正异常。
            if coordinates_complete and diagnostic.startswith('未识别出每个连通分量的显式全局坐标'):
                continue
            ctx.issue('warning', '原生全局坐标', diagnostic, '核对原生坐标与连通分量起点。', geometry_evidence)

    if ctx.digest(native_path):
        try:
            from native_geometry import read_geometry
            geometry = read_geometry(native_path)
            evidence = {'path': str(native_path), 'sha256': ctx.digest(native_path), **geometry['evidence']}
            geometry_evidence = evidence
            for e in geometry['elements']:
                result['elements'][str(e['id'])] = {k: (v, {**evidence, 'native_element_index': e['id']})
                                                  for k, v in e.items() if k != 'id'}
            for node in geometry['nodes']:
                result['nodes'][str(node['id'])] = (node['xyz_mm'], {**evidence, 'node': node['id']})
            from native_rigids import read_rigids
            rigids = read_rigids(native_path)
            for rigid in rigids['rigids']:
                values = result['elements'].setdefault(str(rigid['native_element_index']), {})
                for field in ('weight_kg', 'rigid_type'):
                    values[field] = (rigid[field], {**evidence, 'rigid_auxiliary': rigid})
        except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
            ctx.issue('warning', 'MODEL._A', f'当前原生辅助/几何格式未完整读取：{exc}',
                      '使用已适配的原生回读格式重新核对；仅有准备值的字段不会标记为原生通过。')
    if not run.get('input_echo_bound'):
        if (ctx.job / 'MODEL.NTXT').is_file():
            ctx.issue('warning', 'MODEL.NTXT', '原生回显未绑定当前全部输入指纹，温压、节点力及组合不据此标记已原生核对。',
                      '为当前输入重新导出原生回显并保留导出观察或求解证据。')
        geometry_diagnostics()
        return result
    from reporting import decode_text
    from network_report import read_network_echo
    from native_doc_verify import (verify_native_forces, verify_native_load_cases, _execution_value,
                                   read_native_material_echo, verify_native_configuration,
                                   read_native_coordinate_report)
    ntxt = decode_text(ctx.job / 'MODEL.NTXT')
    echo_evidence = {'path': str(ctx.job / 'MODEL.NTXT'), 'sha256': ctx.digest('MODEL.NTXT')}
    ntxt_elements, current = [], []
    for line_no, line in enumerate(ntxt.splitlines(), 1):
        if line.startswith('ELMT'):
            current = []
            ntxt_elements.append(current)
        if current is not None and line.startswith('EL'):
            current.append({'line': line_no, 'text': line})
    try:
        checks = read_network_echo(ctx.job / 'MODEL.NTXT', payload)['checks']
        result['checks']['basic'] = checks
        mapping = {'N1': 'n1', 'N2': 'n2', 'DXmm': 'dx', 'DYmm': 'dy', 'DZmm': 'dz',
                   'ODmm': 'diameter_mm', 'THKmm': 'thickness_mm', 'T1℃': 'conditions.temperature_c', 'P1MPa': 'conditions.pressure_mpa'}
        for check in checks:
            field = mapping.get(check['field'])
            if not field:
                continue
            slot = int(check['element']) - 1
            evidence = {**echo_evidence, 'check': check, 'raw_rows': ntxt_elements[slot] if slot < len(ntxt_elements) else []}
            values = result['elements'].setdefault(str(check['element']), {})
            if field in values:
                actual_value, actual_proof = values[field]
                if not _same(actual_value, check['actual'], .03):
                    ctx.issue('error', f"单元{check['element']} / {field}", '当前_A几何与绑定的NTXT回显不同；采用当前_A原生值并保留两份证据。',
                              '检查原生模型与导出回显的来源，重新导出同一输入的回显。', {'model': actual_proof, 'echo': evidence})
                values[field] = (actual_value, {**actual_proof, 'ntxt_evidence': evidence})
            else:
                values[field] = (check['actual'], evidence)
            if not check.get('matches'):
                ctx.issue('error', f"单元{check['element']} / 原生{field}",
                          f"当前准备请求{check.get('requested')!r}，原生回读{check.get('actual')!r}，两者不同。",
                          '核对当前输入导入及零值继承语义，调整后重新导出原生回显。', evidence)
            if field == 'conditions.temperature_c':
                result['elements'][str(check['element'])]['conditions.temperature_cases_c[1]'] = (check['actual'], evidence)
            elif field == 'conditions.pressure_mpa':
                result['elements'][str(check['element'])]['conditions.pressure_cases_mpa[1]'] = (check['actual'], evidence)
    except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        ctx.issue('warning', '原生主卡回读', str(exc), '核对原生版本、单位与逐单元输入。', echo_evidence)
    if any(line[:4] == 'EL06' for line in ntxt.splitlines()):
        try:
            materials = read_native_material_echo(ntxt)
            elements = model.get('elements', [])
            if len(materials['elements']) != len(elements) or any(
                    (actual['n1'], actual['n2']) != (expected['n1'], expected['n2'])
                    for expected, actual in zip(elements, materials['elements'])):
                raise ValueError('材料回显的数量、输入顺序或起终节点与当前准备单元不同，不能关联材料值。')
            material_checks = []
            for element, actual in zip(elements, materials['elements']):
                values = result['elements'].setdefault(str(element['id']), {})
                condition = payload.get('conditions', {}).get(element.get('branch'), {})
                prepared = {**element.get('conditions', {}), **condition.get('cards', condition)}
                prepared_fields = dict(_leaves(prepared))
                for field, record in actual['fields'].items():
                    if record['value'] is None:
                        continue
                    proof = {**echo_evidence, **record['evidence'], 'native_element_index': actual['native_element_index']}
                    values['conditions.' + field] = (record['value'], proof)
                    if field not in prepared_fields or prepared_fields[field] is None:
                        continue
                    check = {'element': element['id'], 'field': field, 'requested': prepared_fields[field],
                             'actual': record['value'], 'tolerance': proof.get('tolerance', 1e-8),
                             'matches': _same(prepared_fields[field], record['value'], proof.get('tolerance', 1e-8))}
                    material_checks.append(check)
                    if not check['matches']:
                        ctx.issue('error', f"单元{element['id']} / 原生conditions.{field}",
                                  '当前准备条件与原生材料主卡回显不同。', '核对材料编号、单位、原生继承及当前导入输入。', {**proof, 'check': check})
            result['checks']['materials'] = {'checks': material_checks, 'scope': materials['scope'],
                                             'unverified_fields': materials['unverified_fields']}
        except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
            ctx.issue('warning', '原生材料主卡', str(exc), '核对原生版本、相关单位和EL06/EL07逐项回显；不以准备值代替。', echo_evidence)
    try:
        force_check = verify_native_forces(model, ntxt)
        result['checks']['forces'] = force_check
        force_rows = {str(n['node']): n.get('native') for n in force_check.get('nodes', [])}
        for check in force_check['checks']:
            value = check.get('actual_native')
            if value is None:
                continue
            # 六分量从独立原生英制回显换算，不用请求值填充。
            actual = value * 4.4482216152605 if check['component'].endswith('_n') else value / 8.85074579133
            key = (str(check['node']), f"F{check['slot']}.{check['component']}")
            result['forces'][key] = (actual, {**echo_evidence, 'check': check, 'raw_block': force_rows.get(str(check['node']))})
            if not check.get('matches'):
                ctx.issue('error', f"节点力{check['node']} / {key[1]}", '当前准备请求与原生节点力/力矩回显不同。',
                          '核对F槽及六分量映射，重新导出原生回显。', {**echo_evidence, 'check': check})
        for node in force_check.get('unexpected_nodes', []):
            ctx.issue('error', f'节点{node}', '原生回显出现源模型没有请求的节点力。', '核对节点力辅助卡及输入来源。', echo_evidence)
    except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        ctx.issue('warning', '原生节点力', str(exc), '核对原生节点力/力矩及版本单位。', echo_evidence)
    coordinates_complete = False
    if ctx.matches('MODEL.OUT', run.get('attempt', {}).get('files_after_observed_export', {}).get('MODEL.OUT'), stat=True) or run.get('verified'):
        output = decode_text(ctx.job / 'MODEL.OUT')
        output_evidence = {'path': str(ctx.job / 'MODEL.OUT'), 'sha256': ctx.digest('MODEL.OUT')}
        result['code_editions'] = sorted({'B31.3-' + value for value in re.findall(r'B31\.3\s*[- ]\s*((?:19|20)\d{2})', output, re.I)})
        result['native_versions'] = sorted(set(re.findall(r'CAESAR\s+II\s+(\d{4})', output, re.I)))
        if geometry is not None and 'COORDINATE REPORT' in output:
            try:
                coordinates = read_native_coordinate_report(output, geometry['elements'])
                for node in coordinates['nodes']:
                    old = result['nodes'].get(str(node['id']))
                    if old is not None and not _same(old[0], node['xyz_mm']):
                        if math.dist(old[0], node['xyz_mm']) > .051:
                            raise ValueError('当前_A显式全局坐标与绑定OUT坐标表不同。')
                for node in coordinates['nodes']:
                    proof = {**output_evidence, **node['evidence'], 'geometry_evidence': geometry_evidence,
                             'scope': coordinates['scope']}
                    result['nodes'][str(node['id'])] = (node['xyz_mm'], proof)
                result['checks']['coordinates'] = coordinates
                coordinates_complete = True
            except (ValueError, KeyError, TypeError, IndexError) as exc:
                ctx.issue('warning', '原生全局坐标', str(exc), '核对明确坐标单位、当前_A增量及全部节点覆盖；不能默认起点为零。', output_evidence)
        try:
            configuration_check = verify_native_configuration(document.get('configuration', {}), output)
            result['checks']['configuration'] = configuration_check
            for check in configuration_check['checks']:
                if check['actual'] is not None:
                    result['configuration'][check['entry_1based']] = (check['native_raw'], {
                        **output_evidence, 'check': check, 'configuration_review_only': True})
        except (ValueError, KeyError, TypeError, IndexError) as exc:
            ctx.issue('warning', '原生配置回显', str(exc), '逐条核对同节同标签及单位；只读核对不代表CFG可由writer写入。', output_evidence)
        try:
            case_check = verify_native_load_cases(document.get('load_cases', []), output)
            result['checks']['load_cases'] = case_check
            for check in case_check['checks']:
                if check.get('actual') is not None:
                    result['load_cases'][(str(check['case']), check['field'])] = (check['actual'], {**output_evidence, 'check': check})
                if not check.get('matches'):
                    ctx.issue('error', f"工况{check['case']} / 原生{check['field']}", '源荷载组合定义或选项与原生报告不同。',
                              '核对Load Case Editor中的工况类型、表达式及对应选项。', {**output_evidence, 'check': check})
            for item in case_check.get('unverified_source_options', []) + case_check.get('missing_source_options', []):
                ctx.issue('warning', f"工况{item.get('case')} / {item.get('field')}", item['reason'],
                          '在原生Load Case Editor中核对对应选项并补充证据。', item)
        except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
            ctx.issue('warning', '原生荷载组合', str(exc), '导出完整Load Case Report并核对类型、加减表达式及选项。', output_evidence)
        from execution_options import SOURCE_FIELDS
        for label, key in SOURCE_FIELDS.items():
            try:
                value, raw = _execution_value(output, label)
                if value is not None:
                    result['execution'][key] = (value, {**output_evidence, 'raw': raw})
            except ValueError as exc:
                ctx.issue('error', f'执行参数/{label}', str(exc), '核对重复/冲突的执行参数。', output_evidence)
    geometry_diagnostics(coordinates_complete)
    return result


def _provenance(record: dict, field: str) -> Any:
    provenance = record.get('provenance', {})
    base = re.sub(r'\[\d+\](?:\..*)?$', '', field)
    evidence = deepcopy(provenance.get(field, provenance.get(base, {})))
    if not evidence and field in ('diameter_mm', 'thickness_mm'):
        evidence = deepcopy(provenance.get('section.' + field, {}))
    # 管件中间节点各自拥有证据；页码、原始文字等只作为证据，不成为输入字段。
    nested = re.fullmatch(r'([^\[]+)\[(\d+)\]\.(.+)', field)
    if not evidence and nested:
        values = record.get(nested[1], [])
        index = int(nested[2]) - 1
        if isinstance(values, list) and index < len(values) and isinstance(values[index], dict):
            evidence = _provenance(values[index], nested[3])
    slot = re.search(r'\[(\d+)\]', field)
    if slot and isinstance(evidence, dict) and str(slot[1]) in evidence.get('slots', {}):
        evidence = deepcopy(evidence['slots'][str(slot[1])])
    return evidence


def _module1(ctx: _Context, payload: dict, document: dict, source: dict, native: dict, evidence: dict) -> dict:
    rows = []
    source_elements = {str(e['id']): e for e in document.get('elements', [])}
    model = payload.get('source_model', {})
    prepared_elements = {str(e['id']): e for e in model.get('elements', [])}

    def add(location, field, original=_ABSENT, prepared=_ABSENT, proof=None, source_evidence=None, prepared_evidence=None,
            context_only=False, comparison_matches=None):
        actual, actual_evidence = (proof if proof is not None else (prepared, None))
        if actual is _ABSENT:
            actual = None
        expected = None if original is _ABSENT else original
        if not source.get('verified') or context_only:
            status = 'unverified'
        elif proof is not None:
            # 世界坐标也经过CII单位换算及原生float32；不以微米以下误差判输入不同。
            tolerance = .03 if _unit(field) == 'mm' else 1e-6
            if field == 'weight_kg' and isinstance(expected, (int, float)) and not isinstance(expected, bool):
                # CII六位科学计数加原生单精度的相对量化界限；不放大其它材料/荷载误差。
                tolerance = max(tolerance, abs(expected) * 1e-6)
            if isinstance(actual_evidence, dict):
                tolerance = max(tolerance, actual_evidence.get('tolerance', 0.))
            matches = _same(expected, actual, tolerance) if comparison_matches is None else comparison_matches
            status = 'unverified' if original is _ABSENT else 'native_match' if matches else 'native_mismatch'
        elif original is _ABSENT or prepared is _ABSENT:
            status = 'missing' if actual is None and expected is not None else 'unverified'
        else:
            status = 'prepared_match' if _same(expected, actual) else 'prepared_mismatch'
        row_evidence = {'source': deepcopy(source_evidence) if source_evidence is not None else {},
                        'prepared': {'value': None if prepared is _ABSENT else deepcopy(prepared),
                                     'path': str(ctx.job / 'cards.json'), 'provenance': deepcopy(prepared_evidence) if prepared_evidence else {}}}
        if actual_evidence is not None:
            row_evidence['native'] = deepcopy(actual_evidence)
        rows.append({'location': location, 'field': field, 'source_value': expected, 'source_present': original is not _ABSENT,
                     'prepared_value': None if prepared is _ABSENT else deepcopy(prepared),
                     'native_value': deepcopy(actual) if proof is not None else None,
                     'native_readback_status': 'read' if proof is not None else 'not_read', 'actual_value': deepcopy(actual),
                     'unit': _unit(field), 'status': status, 'evidence': row_evidence})
        if status in ('native_mismatch', 'prepared_mismatch', 'missing'):
            ctx.issue('error' if status == 'native_mismatch' else 'warning', f'{location} / {field}',
                      f'原文值{expected!r}，{"原生回读" if proof is not None else "准备值"}{actual!r}。',
                      '核对该位置的输入及调用方覆盖；确认物理依据后调整并重新原生核验。', row_evidence)

    for eid in dict.fromkeys([*source_elements, *prepared_elements]):
        original, prepared = source_elements.get(eid, {}), prepared_elements.get(eid, {})
        location = f"单元{eid} ({original.get('n1', prepared.get('n1', '?'))}→{original.get('n2', prepared.get('n2', '?'))})"
        condition_record = payload.get('conditions', {}).get(prepared.get('branch'), {})
        actual_conditions = {**prepared.get('conditions', {}), **condition_record.get('cards', {})}
        left, right = {}, {}
        for key in _ELEMENT_FIELDS:
            if key in original:
                left[key] = original[key]
            elif key in original.get('section', {}):
                left[key] = original['section'][key]
            if key in prepared:
                right[key] = prepared[key]
            elif key in prepared.get('section', {}):
                right[key] = prepared['section'][key]
        left.update({'conditions.' + k: v for k, v in original.get('conditions', {}).items()})
        right.update({'conditions.' + k: v for k, v in actual_conditions.items()})
        flat_left = {field: value for key, value in left.items() for field, value in _leaves(value, key)}
        flat_right = {field: value for key, value in right.items() for field, value in _leaves(value, key)}
        for field in dict.fromkeys([*flat_left, *flat_right, *native.get('elements', {}).get(eid, {})]):
            prepared_provenance = condition_record.get('provenance', {}).get(field.removeprefix('conditions.').split('[')[0], {})
            add(location, field, flat_left.get(field, _ABSENT), flat_right.get(field, _ABSENT),
                native.get('elements', {}).get(eid, {}).get(field), _provenance(original, field), prepared_provenance)
            if field.startswith('expansion_joint.') and rows[-1]['native_readback_status'] == 'not_read':
                rows[-1].update(prepared_comparison_status=rows[-1]['status'], status='unverified',
                                native_verification_note='膨胀节物理字段尚未适配逐字段原生回读。')
        # 仅保留有原文物理意义的管件/支架字段，元数据不混入物理数值。
        for module in ('restraints', 'tees', 'uniform_loads'):
            source_records = document.get(module, original.get(module, []))
            actual_records = payload.get(module, model.get(module, prepared.get(module, [])))
            if module == 'uniform_loads':
                source_records = [source_records] if isinstance(source_records, dict) else source_records
                actual_records = [actual_records] if isinstance(actual_records, dict) else actual_records
            source_rows = [r for r in source_records if r.get('element_id', original.get('id')) == original.get('id')]
            actual_rows = [r for r in actual_records if r.get('element_id', prepared.get('id')) == prepared.get('id')]
            for index in range(max(len(source_rows), len(actual_rows))):
                left_row = source_rows[index] if index < len(source_rows) else {}
                right_row = actual_rows[index] if index < len(actual_rows) else {}
                flat_left = dict(_leaves({k: v for k, v in left_row.items() if k not in _ROW_METADATA}))
                flat_right = dict(_leaves({k: v for k, v in right_row.items() if k not in _ROW_METADATA}))
                for field in dict.fromkeys([*flat_left, *flat_right]):
                    proof_field = re.sub(r'^cases\[(\d+)\]\.', r'U\1.', field) if module == 'uniform_loads' else field
                    add(location, f'{module}[{index + 1}].{field}', flat_left.get(field, _ABSENT), flat_right.get(field, _ABSENT),
                        source_evidence=_provenance(left_row, proof_field), prepared_evidence=_provenance(right_row, proof_field))
                    if module == 'uniform_loads':
                        row = rows[-1]
                        row.update(prepared_comparison_status=row['status'], status='unverified',
                                   native_verification_note='均布荷载槽尚未适配逐字段原生回读。')
                        if match := re.fullmatch(r'cases\[(\d+)\]\.(x|y|z|g_factor)', field):
                            slot = int(match[1]) - 1
                            modes = []
                            for record in (left_row, right_row):
                                slots = record.get('cases', [])
                                vector = slots[slot] if slot < len(slots) else None
                                modes.append(('g' if vector.get('g_factor') else 'N/m') if isinstance(vector, dict) else None)
                            row.update(source_unit=modes[0], prepared_unit=modes[1])
                            row['unit'] = '模式' if match[2] == 'g_factor' else modes[0] if modes[0] == modes[1] else f'源{modes[0] or "未给"} / 准备{modes[1] or "未给"}'
        for field, item in original.get('auxiliary_options', {}).items():
            add(location, 'auxiliary_options.' + field, item.get('raw'), source_evidence=item.get('evidence'), context_only=True)

    for mapping in payload.get('card_mapping', {}).get('expansion_joint_mapping', {}).get('elements', []):
        location = f"单元{mapping.get('element_id')} 膨胀节写入说明"
        for field in mapping.get('calculated_by_native', []):
            add(location, 'writer_calculated.expansion_joint.' + field, prepared='由原生计算，尚未回读',
                prepared_evidence=mapping, context_only=True)
            rows[-1]['value_origin'] = 'calculated_by_native'
        for field, default in mapping.get('target_defaults', {}).items():
            add(location, 'writer_default.expansion_joint.' + field, prepared=default.get('value'),
                prepared_evidence=default, context_only=True)
            rows[-1].update(unit=default.get('unit', ''), value_origin='target_software_default')

    source_nodes = {str(n['id']): n for n in document.get('nodes', [])}
    prepared_nodes = {str(n['id']): n for n in model.get('nodes', [])}
    for node in dict.fromkeys([*source_nodes, *prepared_nodes]):
        left, right = source_nodes.get(node, {}), prepared_nodes.get(node, {})
        proof = native.get('nodes', {}).get(node)
        for axis in range(3):
            add(f'节点{node}', f'xyz_mm[{axis + 1}]', left.get('xyz_mm', [_ABSENT] * 3)[axis], right.get('xyz_mm', [_ABSENT] * 3)[axis],
                (proof[0][axis], proof[1]) if proof is not None else None, left.get('provenance', {}))
    source_forces = {str(r['node']): r for r in document.get('forces', [])}
    prepared_forces = {str(r['node']): r for r in model.get('forces', [])}
    for node in dict.fromkeys([*source_forces, *prepared_forces]):
        left, right = source_forces.get(node, {}), prepared_forces.get(node, {})
        left_slots, right_slots = left.get('cases', []), right.get('cases', [])
        for slot in range(max(len(left_slots), len(right_slots))):
            a = left_slots[slot] if slot < len(left_slots) else _ABSENT
            b = right_slots[slot] if slot < len(right_slots) else _ABSENT
            if not isinstance(a, dict) and not isinstance(b, dict):
                add(f'节点力{node}', f'F{slot + 1}', a, b, source_evidence=left.get('provenance', {}).get('node', {}))
                continue
            for field in dict.fromkeys([*(a if isinstance(a, dict) else {}), *(b if isinstance(b, dict) else {})]):
                name = f'F{slot + 1}.{field}'
                add(f'节点力{node}', name, a.get(field, _ABSENT) if isinstance(a, dict) else _ABSENT,
                    b.get(field, _ABSENT) if isinstance(b, dict) else _ABSENT, native.get('forces', {}).get((node, name)),
                    _provenance(left, name))
    prepared_cases = {_case_key(c, index)[0]: c for index, c in enumerate(payload.get('load_cases_to_run', document.get('load_cases', [])), 1)
                      if isinstance(c, dict) and _case_key(c, index) is not None}
    for case in document.get('load_cases', []):
        number = case.get('number')
        actual = prepared_cases.get(number, {})
        for field in ('type', 'expression', *case.get('raw_options', {})):
            a = case.get(field, case.get('raw_options', {}).get(field, _ABSENT))
            b = actual.get(field, actual.get('raw_options', {}).get(field, _ABSENT))
            proof = native.get('load_cases', {}).get((str(number), field))
            add(f'工况{number}', field, a, b, proof,
                case.get('option_provenance', {}).get(field, case.get('provenance', {})),
                comparison_matches=proof[1].get('check', {}).get('matches') if proof else None)
    configuration = document.get('configuration', {})
    try:
        from execution_options import from_document
        source_execution = from_document(configuration)
    except (ValueError, TypeError, KeyError) as exc:
        source_execution = {}
        ctx.issue('warning', '源执行参数', str(exc), '逐项核对源执行参数与目标版本对应关系。')
    for field in dict.fromkeys([*source_execution, *model.get('execution_options', {})]):
        prepared_value = model.get('execution_options', {}).get(field, _ABSENT)
        native_value = native.get('execution', {}).get(field)
        add('全模型执行参数', field, source_execution.get(field, _ABSENT), model.get('execution_options', {}).get(field, _ABSENT),
            native_value, configuration.get('raw_entries', []),
            model.get('execution_options_provenance', {}).get(field), context_only=prepared_value is _ABSENT and native_value is None)
    for index, item in enumerate(configuration.get('raw_entries', []), 1):
        proof = native.get('configuration', {}).get(index)
        check = proof[1].get('check', {}) if proof else {}
        add('源配置回显', f"{item.get('section', 'configuration')}[{index}]", item.get('text'),
            proof=proof, source_evidence=item.get('evidence', {}), context_only=proof is None,
            comparison_matches=check.get('matches'))
        rows[-1].update(configuration_review_only=True, configuration_label=check.get('label'),
                        write_support='not_implied_by_readback')
    editions = model.get('requested_code_edition')
    if editions or native.get('code_editions'):
        add('规范版本', 'code_edition', [editions] if isinstance(editions, str) else editions,
            proof=(native['code_editions'], {'path': str(ctx.job / 'MODEL.OUT'), 'sha256': ctx.digest('MODEL.OUT')}) if native.get('code_editions') else None,
            source_evidence={'elements': [e.get('provenance', {}).get('conditions.code_year', {}) for e in document.get('elements', [])]})
    versions = [v for item in document.get('review_issues', []) for v in item.get('source_versions', [])]
    if versions:
        add('软件版本', 'software_version', versions,
            proof=(native['native_versions'], {'path': str(ctx.job / 'MODEL.OUT'), 'sha256': ctx.digest('MODEL.OUT')}) if native.get('native_versions') else None)
    counts = Counter(row['status'] for row in rows)
    notes = [
        '源值与准备值统一为标注的SI单位；原始数值、单位、继承来源和页行保留在evidence.source。',
        'prepared表示当前cards.json准备值；native表示读取当前原生文件所得值。准备一致不代表已原生核对或求解。',
        '原生范围包括可读_A几何/刚性卡、绑定当前输入的NTXT温压/节点力/已适配材料常数，以及OUT组合、显式坐标和同节配置；配置回读不证明writer可写该设置。',
        '截图附件只核验文件及输入绑定，图内字段未自动识别；截图不能替代逐字段验证。',
        '全部行和全部槽位均保留；空整槽为未请求，不能用参考值或零补齐。',
        f'逐字段状态数量：{dict(counts)}。',
    ]
    if any('expansion_joint.' in row['field'] or row['field'].startswith('uniform_loads[') for row in rows):
        notes.append('膨胀节和均布荷载分别保留源值与准备值；尚未适配的原生字段保持未核验。writer默认值和待原生计算项单列来源，不视为原文厂家参数。')
    if not evidence['screenshots']:
        notes.append('当前没有通过指纹校验的实际CAESAR界面截图；原生文本/二进制回读与原文页码仍单独保留。')
    return {'rows': rows, 'notes': notes, 'source_pages': sorted(_pages([document.get('elements', []), document.get('nodes', []),
                                                                    document.get('load_cases', []), document.get('uniform_loads', []), configuration, evidence['screenshots']])),
            'counts': dict(counts)}


def _manual_items(ctx: _Context, payload: dict, document: dict, run: dict):
    for key, severity in (('blocking_issues', 'error'), ('review_issues', 'warning'), ('missing_fields', 'warning')):
        for item in document.get(key, []):
            location = f"单元{item.get('element_id')}" if isinstance(item, dict) and item.get('element_id') is not None else '来源文档'
            message = item.get('message') or item.get('reason') or item.get('field') or str(item) if isinstance(item, dict) else str(item)
            ctx.issue(severity, location, message, '按原文与目标CAESAR版本核对，补充物理依据后调整。', item)
    for item in payload.get('missing_conditions', []) + payload.get('source_model', {}).get('missing_fields', []):
        location = f"单元{item.get('element_id', item.get('source', '?'))} / {item.get('field', '缺项')}"
        ctx.issue('warning', location, f"{item.get('reason', '缺少明确条件。')} 当前准备值：{item.get('value')!r}。",
                  '补充明确的材料、工艺或厂家数据；确认后更新本修订卡片。', item)
    for branch, condition in payload.get('conditions', {}).items():
        for field, record in condition.get('provenance', {}).items():
            if record.get('missing') or record.get('source') in ('trial_default', 'writer_default', 'default'):
                ctx.issue('warning', f'{branch} / {field}', f"采用{record.get('source')}：{record.get('value')!r}；{record.get('reason', '')}",
                          '确认默认值的物理适用性并以明确输入替换。', record)
    for field, record in payload.get('source_model', {}).get('execution_options_provenance', {}).items():
        if record.get('source') == 'writer_default':
            ctx.issue('warning', f'全模型执行参数 / {field}', f"原文未明确提供，writer采用默认值{record.get('value')!r}。",
                      '在当前CAESAR版本中确认执行卡设置并核对原生回显。', record)
    for layer, overrides in payload.get('document_overrides', {}).items():
        for field, value in _leaves(overrides):
            if value not in ({}, []):
                ctx.issue('info', f'调用方覆盖 / {layer}.{field}', f'当前明确覆盖值：{value!r}。',
                          '核对该覆盖的物理依据与审批记录；原文仍作为来源独立保留。', {'value': value, 'source': 'call_override'})
    for item in payload.get('static_check', {}).get('issues', []):
        if isinstance(item, dict):
            ctx.issue(item.get('severity', 'warning'), str(item.get('location', item.get('element_id', '静态检验'))),
                      item.get('message', str(item)), '核对静态输入检查所指字段。', item)
    check = ctx.json('document-card-check.json')
    if check:
        fingerprints = check.get('fingerprints', {})
        fresh = ctx.matches('cards.json', fingerprints.get('cards_json_sha256')) and ctx.matches('model.cii', fingerprints.get('cii_sha256'))
        if not fresh:
            ctx.issue('warning', 'CII准备卡片核验', '保存的卡片核验指纹已过期，未沿用其通过标志。', '对当前cards.json与CII重新运行卡片核验。')
        else:
            for error in check.get('errors', []):
                ctx.issue('error', 'CII准备卡片', str(error), '修复当前CII固定列或输入数据后重建。', error)
            for item in check.get('checks', []):
                if not item.get('matches'):
                    ctx.issue('error', f"单元{item.get('element_id')} / CII.{item.get('field')}", '当前准备CII与请求输入不一致。',
                              '核对writer映射及当前卡片，未通过前不要将准备值视为已写入。', item)
    if not run.get('verified'):
        for reason in run.get('reasons', []):
            ctx.issue('error' if run.get('failed') else 'warning', '本次求解证据', reason,
                      '对当前输入完成原生求解、导出完整输出并保留本次运行指纹。')
    ctx.issue('warning', '全项原生输入核验', '材料库曲线、许用应力、未适配辅助卡及选项尚未逐字段完成原生验证。',
              '按模块1的未核验行在CAESAR中复核；规范/材料库和支架物理条件确认后再进行工程审查。')


def _result_row(location: str, field: str, reference: Any, actual: Any, evidence: Any,
                *, status: str, tolerance: float | None = None) -> dict:
    numeric = (isinstance(reference, (int, float)) and not isinstance(reference, bool)
               and isinstance(actual, (int, float)) and not isinstance(actual, bool))
    difference = abs(actual - reference) if numeric else None
    return {'location': location, 'field': field, 'source_value': reference, 'actual_value': actual,
            'absolute_difference': difference, 'delta': actual - reference if numeric else None,
            'relative_difference_percent': difference / abs(reference) * 100 if numeric and reference != 0 else None,
            'allowed_difference': tolerance, 'unit': _unit(field), 'status': status, 'evidence': deepcopy(evidence)}


def _stress_comparison(native: dict, reference: dict, fields=STRESS_FIELDS) -> dict:
    """自动来源结果只对照应力表；端行按顺序与节点同时对齐，不跨端配对。"""
    rows, issues, maxima = [], [], []
    actual = {_case_key(c): c for c in native.get('cases', [])}
    expected_keys = [_case_key(c) for c in reference.get('cases', [])]
    matched = 0
    for source in reference.get('cases', []):
        key = _case_key(source)
        target = actual.get(key)
        if target is None:
            issues.append(f'源工况{key}缺少完全相同序号、类型与表达式的本次结果，未跨工况比较。')
            continue
        matched += 1
        left, right = source.get('stress_rows', []), target.get('stress_rows', [])
        if len(left) != len(right):
            issues.append(f'工况{key[0]}应力端行数量不同：来源{len(left)}，本次{len(right)}。')
        for index in range(max(len(left), len(right))):
            a, b = (left[index] if index < len(left) else None), (right[index] if index < len(right) else None)
            location = f'工况{key[0]} ({key[1]}) {key[2]} / 应力端行{index + 1}'
            if a is None or b is None or a.get('node') != b.get('node'):
                issues.append(f'{location}节点或行不对应，未比较数值。')
                rows.append(_result_row(location, 'node', a.get('node') if a else None, b.get('node') if b else None,
                                        {'source': a.get('evidence') if a else {}, 'native': b.get('evidence') if b else {}}, status='unverified'))
                continue
            location += f" / 节点{a['node']}"
            a_blank = a.get('blank') is True or a.get('numeric_columns_present') is False
            b_blank = b.get('blank') is True or b.get('numeric_columns_present') is False
            proof = {'source': a.get('evidence', {}), 'native': b.get('evidence', {})}
            if a_blank or b_blank:
                rows.append(_result_row(location, 'blank_stress_endpoint', None if a_blank else 'numeric', None if b_blank else 'numeric',
                                        proof, status='matched' if a_blank == b_blank else 'unverified'))
                if a_blank != b_blank:
                    issues.append(f'{location}空刚性端状态不同。')
                continue
            for field in fields:
                expected, observed = a.get('normalized', {}).get(field), b.get('normalized', {}).get(field)
                group = 'sif' if field.startswith('sif_') else 'ratio_percent' if field == 'ratio_percent' else 'stress_mpa'
                tolerance = DEFAULT_TOLERANCES[group]['absolute']
                status = 'unverified' if expected is None or observed is None else 'matched' if abs(observed - expected) <= tolerance + 1e-12 else 'difference'
                rows.append(_result_row(location, field, expected, observed, proof, status=status, tolerance=tolerance))
                if status == 'unverified':
                    issues.append(f'{location}/{field}缺少数值。')
        for field in ('code_stress_mpa', 'ratio_percent'):
            a = [r for r in left if r.get('normalized', {}).get(field) is not None]
            b = [r for r in right if r.get('normalized', {}).get(field) is not None]
            if not a or not b:
                continue
            av, bv = max(r['normalized'][field] for r in a), max(r['normalized'][field] for r in b)
            an, bn = sorted({r['node'] for r in a if r['normalized'][field] == av}), sorted({r['node'] for r in b if r['normalized'][field] == bv})
            maxima.append({'case': key[0], 'field': field, 'source_value': av, 'actual_value': bv, 'source_nodes': an, 'actual_nodes': bn})
            if an != bn:
                issues.append(f'工况{key[0]}最大{field}节点变化：来源{an}，本次{bn}。')
    for key in actual.keys() - set(expected_keys):
        issues.append(f'本次存在来源应力表未覆盖的工况{key}。')
    return {'rows': rows, 'issues': issues, 'maxima': maxima, 'matched_cases': matched,
            'mismatches': sum(row['status'] == 'difference' for row in rows), 'comparisons': len(rows)}


def _native_result_rows(native: dict) -> list[dict]:
    rows = []
    for case in native.get('cases', []):
        key = _case_key(case)
        label = f'工况{key[0]} ({key[1]}) {key[2]}'
        stress_fields = tuple(dict.fromkeys(key for item in case.get('stress_rows') or [] for key in item.get('normalized', {}))) if native.get('schema') == 'caesar-native-xml-results/1' else STRESS_FIELDS
        for kind, fields in (('stress_rows', stress_fields), ('displacement_rows', DISPLACEMENT_FIELDS), ('restraint_rows', RESTRAINT_FIELDS)):
            for index, item in enumerate(case.get(kind) or [], 1):
                location = f"{label} / {kind}行{index} / 节点{item['node']}"
                if item.get('blank'):
                    rows.append(_result_row(location, 'blank_stress_endpoint', None, None, {'native': item.get('evidence', {})}, status='current_native_result'))
                    continue
                for field in fields:
                    rows.append(_result_row(location, field, None, item.get('normalized', {}).get(field),
                                            {'native': item.get('evidence', {}), 'restraint_type': item.get('type', item.get('restraint_type'))},
                                            status='current_native_result' if item.get('normalized', {}).get(field) is not None else 'not_applicable'))
    return rows


def _source_summary_rows(reference: dict) -> list[dict]:
    """源摘要单列展示，本次值始终为空；不填入待求解结果。"""
    from source_reference import SUMMARY_FIELD_LABELS
    rows = []
    for case in reference.get('cases', []):
        label = f"工况{case['number']} ({case['stress_type']}) {case['definition']}"
        for field, metric in case.get('metrics', {}).items():
            location = f"{label} / 节点{metric['node']}" if metric.get('node') is not None else f'{label} / 节点未明示'
            row = _result_row(location, field, metric.get('value'), None,
                              {'source': metric.get('evidence', [])}, status='source_reference')
            row.update(case_number=case['number'], stress_type=case['stress_type'], expression=case['expression'],
                       source_field_label=SUMMARY_FIELD_LABELS.get(field, field),
                       source_node=metric.get('node'), metric_kind=metric.get('kind'),
                       source_node_explicit=metric.get('node_explicit'), source_node_token=metric.get('source_node_token'),
                       source_token=metric.get('source_token'), source_pages=sorted(_pages(metric.get('evidence', []))),
                       source_unit=metric.get('source_unit'), source_raw_value=metric.get('source_value'),
                       source_code_check=deepcopy(case.get('code_check', {})))
            rows.append(row)
        rows.append(_result_row(label, 'source_code_check', case.get('code_check', {}).get('status', 'unknown'), None,
                                {'source': case.get('code_check', {}).get('evidence')}, status='source_reference'))
        rows[-1].update(case_number=case['number'], stress_type=case['stress_type'], expression=case['expression'],
                        source_field_label=SUMMARY_FIELD_LABELS['source_code_check'],
                        source_pages=sorted(_pages(case.get('code_check', {}).get('evidence'))))
    return rows


def _summary_native_metric(case: dict, field: str) -> dict | None:
    """只从明确可对应的逐端列求峰值，不猜轴向、环向或无节点规范应力。"""
    if field not in {'ratio_percent', 'bending_mpa', 'torsion_mpa'}:
        return None
    rows = [row for row in case.get('stress_rows', [])
            if not row.get('blank') and row.get('normalized', {}).get(field) is not None]
    if not rows:
        return None
    value = max(row['normalized'][field] for row in rows)
    peaks = [row for row in rows if row['normalized'][field] == value]
    return {'value': value, 'nodes': sorted({row['node'] for row in peaks}),
            'evidence': [row.get('evidence', {}) for row in peaks], 'basis': 'native_endpoint_maximum'}


def _summary_comparison(native: dict, reference: dict, native_summary: dict) -> dict:
    """摘要对摘要优先；没有原生摘要时仅比较逐端列能明确证明的峰值。"""
    rows, maxima, issues = [], [], []
    actual = {_case_key(case): case for case in native.get('cases', [])}
    summaries = {_case_key(case): case for case in native_summary.get('cases', [])} if native_summary.get('status') == 'parsed' else {}
    matched_cases = compared_values = 0
    for case in reference.get('cases', []):
        key = _case_key(case)
        target = actual.get(key)
        label = f"工况{case['number']} ({case['stress_type']}) {case['definition']} / 来源摘要"
        if target is None:
            issues.append(f'{label}缺少完全相同序号、类型与定义的有效本次工况，未跨工况比较。')
            continue
        matched_cases += 1
        summary_case = summaries.get(key, {})
        for field, metric in case.get('metrics', {}).items():
            observed = summary_case.get('metrics', {}).get(field)
            if observed is not None:
                observed = {**observed, 'nodes': [observed['node']] if observed.get('node') is not None else None,
                            'basis': 'native_highest_stresses_summary'}
            elif metric.get('kind') == 'maximum':
                observed = _summary_native_metric(target, field)
            expected_value, actual_value = metric.get('value'), observed.get('value') if observed else None
            group = 'ratio_percent' if field == 'ratio_percent' else 'stress_mpa'
            tolerance = DEFAULT_TOLERANCES[group]['absolute']
            status = ('unverified' if expected_value is None or actual_value is None else
                      'matched' if abs(actual_value - expected_value) <= tolerance + 1e-12 else 'difference')
            proof = {'source': metric.get('evidence', []), 'native': observed.get('evidence', []) if observed else [],
                     'comparison_basis': observed.get('basis') if observed else 'no_equivalent_native_summary_metric'}
            row = _result_row(label, field, expected_value, actual_value, proof, status=status, tolerance=tolerance)
            row.update(case_number=case['number'], stress_type=case['stress_type'],
                       source_node=metric.get('node'), actual_nodes=observed.get('nodes') if observed else None,
                       comparison_kind='summary_numeric_only', source_code_check=deepcopy(case.get('code_check', {})))
            rows.append(row)
            compared_values += actual_value is not None and expected_value is not None
            if status == 'unverified':
                issues.append(f'{label}/{field}缺少同义原生摘要指标或数值；没有用全局规范应力最大值替代未标节点的摘要值。')
            # 没有显式节点的Code/Allowable并非已知位置的全局峰值，不进入最大值表。
            if metric.get('kind') != 'maximum':
                continue
            source_node = metric.get('node')
            native_nodes = observed.get('nodes') if observed else None
            maxima.append({'case': case['number'], 'field': field, 'source_value': expected_value,
                           'actual_value': actual_value, 'source_nodes': [source_node] if source_node is not None else None,
                           'actual_nodes': native_nodes, 'evidence': proof, 'source_is_summary': True})
            if source_node is not None:
                # 源摘要只列一个节点，不声称列出了所有并列峰值；本次并列峰值保留全数。
                node_status = 'unverified' if not native_nodes else 'matched' if source_node in native_nodes else 'difference'
                node_row = _result_row(f'{label}/{field}最大值节点', 'node', source_node,
                                       native_nodes[0] if native_nodes and len(native_nodes) == 1 else native_nodes,
                                       proof, status=node_status)
                node_row.update(comparison_kind='summary_peak_node_membership', actual_nodes=native_nodes)
                rows.append(node_row)
                if node_status == 'difference':
                    issues.append(f'{label}最大{field}节点变化：来源{source_node}，本次{native_nodes}。')
        source_check = case.get('code_check', {}).get('status', 'unknown')
        native_check = summary_case.get('code_check', {}).get('status')
        check_status = ('not_applicable' if source_check in {'unknown', 'not_checked'} else 'unverified' if native_check is None else
                        'matched' if source_check == native_check else 'difference')
        rows.append(_result_row(label, 'source_code_check', source_check, native_check,
                                {'source': case.get('code_check', {}).get('evidence'),
                                 'native': summary_case.get('code_check', {}).get('evidence')}, status=check_status))
    expected = {_case_key(case) for case in reference.get('cases', [])}
    for key in actual.keys() - expected:
        issues.append(f'本次存在来源摘要未覆盖的工况{key}。')
    return {'rows': rows, 'maxima': maxima, 'issues': issues, 'matched_cases': matched_cases,
            'compared_values': compared_values, 'comparisons': len(rows),
            'mismatches': sum(row['status'] == 'difference' for row in rows)}


def _xml_highest_summary(native: dict) -> dict:
    """保留厂商HIGHEST的控制位置语义，不用逐端全局峰值替换Code/Allowable。"""
    output = {'status': 'parsed', 'cases': []}
    mapping = {'axial_stress': 'axial_stress_mpa', 'bending_stress': 'bending_mpa',
               'torsion_stress': 'torsion_mpa', 'hoop_stress': 'hoop_stress_mpa',
               'max_stress_intensity': 'max_stress_intensity_mpa', 'code_stress': 'code_stress_mpa',
               'allowable_stress': 'allowable_mpa', 'percentage': 'ratio_percent'}
    factors = {'lb./sq.in': PSI_MPA, 'psi': PSI_MPA, 'mpa': 1, 'kpa': .001, 'n/sq.mm': 1}
    for case in native['cases']:
        factor = factors.get(str(case.get('vendor_highest_stress_unit', '')).lower().rstrip('.'))
        metrics = {}
        for tag, observed in (case.get('vendor_highest') or {}).items():
            field = mapping[tag]
            # 未执行规范验算的OPE值只作为运行应力展示和比较。
            if tag == 'code_stress' and case['stress_type'] == 'OPE':
                field = 'ope_stress_mpa'
            value = observed['value'] if field == 'ratio_percent' else observed['value'] * factor if factor is not None else None
            if field == 'ratio_percent' and (case['code_check_status'] not in ('passed', 'failed') or value < 0):
                value = None
            metrics[field] = {'value': value, 'node': observed['node'] if observed['node'] > 0 else None,
                              'evidence': [{'source': native['sources'][0], 'case': case['number'], 'xml_tag': 'HIGHEST/' + tag.upper(),
                                            'raw_value': observed['value'], 'stress_unit': case.get('vendor_highest_stress_unit')}],
                              'kind': 'vendor_control_location' if tag in ('code_stress', 'allowable_stress') else 'maximum'}
        output['cases'].append({'number': case['number'], 'stress_type': case['stress_type'], 'expression': case['expression'],
                                'definition': case['label'], 'metrics': metrics,
                                'code_check': {'status': 'not_checked' if case['code_check_status'] == 'not_processed' else case['code_check_status'],
                                               'evidence': {'source': native['sources'][0], 'raw': case['code_check_raw']}}})
    return output


def _xml_reference_comparison(native: dict, reference: dict) -> dict:
    result = _stress_comparison(native, reference, fields=_XML_STRESS_FIELDS)
    actual = {_case_key(case): case for case in native['cases']}
    for case in reference.get('cases', []):
        key = _case_key(case)
        target = actual.get(key)
        if target is None:
            continue
        for kind, fields in (('displacement_rows', DISPLACEMENT_FIELDS), ('restraint_rows', RESTRAINT_FIELDS)):
            expected, observed = case.get(kind) or [], target.get(kind) or []
            if not expected:
                continue
            if len(expected) != len(observed):
                result['issues'].append(f'工况{key[0]}的{kind}数量不同或原生报告不可用：来源{len(expected)}，XML{len(observed)}。')
            for index, left in enumerate(expected):
                right = observed[index] if index < len(observed) else {}
                location = f'工况{key[0]} ({key[1]}) {key[2]} / {kind}行{index + 1}'
                if left.get('node') != right.get('node') or (left.get('type') and left['type'] != right.get('restraint_type')):
                    result['issues'].append(f'{location}节点或约束类型不能对应，未比较。')
                    continue
                for field in fields:
                    a, b = left.get('normalized', {}).get(field), right.get('normalized', {}).get(field)
                    group = ('translation_mm' if field.endswith('_mm') else 'rotation_rad' if field.endswith('_rad')
                             else 'force_N' if field.endswith('_N') else 'moment_Nm')
                    tolerance = DEFAULT_TOLERANCES[group]['absolute']
                    status = 'unverified' if a is None or b is None else 'matched' if abs(a - b) <= tolerance + 1e-12 else 'difference'
                    result['rows'].append(_result_row(location, field, a, b,
                                                      {'source': left.get('evidence', {}), 'native': right.get('evidence', {})},
                                                      status=status, tolerance=tolerance))
    result.update(comparisons=len(result['rows']), mismatches=sum(row['status'] == 'difference' for row in result['rows']))
    return result


def _module3_xml(ctx: _Context, native: dict, run: dict, source: dict, evidence: dict) -> dict:
    """既有结果可比较，求解完成和当前输入绑定仍单独记录。"""
    result = {'status': 'unverified', 'rows': [], 'summary': [], 'maxima': [], 'issues': [],
              'columns': ['location', 'field', 'source_value', 'actual_value', 'absolute_difference', 'relative_difference_percent', 'unit', 'status'],
              'analysis_complete': False, 'native_run_verified': False, 'new_solver_run_verified': False,
              'current_input_solver_binding': 'pending', 'result_export_verified': run.get('result_export_verified') is True,
              'ready_for_engineering_use': False,
              'native_run_evidence': {key: deepcopy(value) for key, value in run.items() if key not in ('attempt', 'process', 'proof')},
              'native_result_format': 'native_xml', 'native_version': native.get('native_version'),
              'case_summaries': [{key: deepcopy(case[key]) for key in ('number', 'stress_type', 'expression', 'code', 'code_check_status', 'reports_available', 'summary')}
                                 for case in native['cases']]}
    if not result['result_export_verified']:
        result['summary'] = ['XML存在，但导出、输入/结果指纹或完整工况范围未通过核验，未作为有效结果比较。', *run.get('reasons', [])]
        return result
    prefix = '既有_P已由原生DLL导出并核验；当前输入与该次求解的完整绑定待确认，未标记本次求解完成。'
    result['summary'] = [prefix, 'OPE未执行规范验算时不判合格；缺席的位移/反力报告保持不可用，不填零。']
    reference = evidence.get('reference')
    auto, summary = {}, {}
    if not reference and source.get('verified') and source.get('type') in ('pdf', 'txt', 'out'):
        try:
            from source_reference import read_source_stress_reference, read_source_stress_summary_reference
            auto = read_source_stress_reference(Path(source['path']), page_range=source.get('page_range'))
            summary = read_source_stress_summary_reference(Path(source['path']), page_range=source.get('page_range'))
            for value in (auto, summary):
                if value.get('source', {}).get('sha256') != source['sha256'] or ctx.digest(source['path']) != source['sha256']:
                    raise ValueError('来源文档在读取时发生变化。')
        except (ImportError, OSError, ValueError, KeyError, TypeError) as exc:
            auto, summary = {}, {}
            result['issues'].append(str(exc))
    result['source_results'] = {key: deepcopy(value) for key, value in auto.items() if key != 'cases'}
    result['source_summary'] = deepcopy(summary)
    result['source_summary_rows'] = _source_summary_rows(summary) if summary.get('status') == 'parsed' else []
    comparison = None
    if reference:
        reference_data = ctx.json(reference['path'], required=True)
        if ctx.digest(reference['path']) != reference.get('sha256'):
            result['summary'].append('明确登记的参考JSON在读取期间发生变化，未采用。')
            return result
        comparison = _xml_reference_comparison(native, reference_data)
        scope = {'result_kind': 'xml_reference_intersection', 'stress_fields': list(_XML_STRESS_FIELDS),
                 'unavailable_native_stress_fields': [field for field in STRESS_FIELDS if field not in _XML_STRESS_FIELDS],
                 'displacements': True, 'restraints': True, 'code_compliance_verified': False}
    elif auto.get('status') == 'parsed':
        comparison = _stress_comparison(native, auto, fields=_XML_STRESS_FIELDS)
        scope = {'result_kind': 'xml_stress_table_intersection', 'stress_fields': list(_XML_STRESS_FIELDS),
                 'unavailable_native_stress_fields': [field for field in STRESS_FIELDS if field not in _XML_STRESS_FIELDS],
                 'displacements': False, 'restraints': False, 'code_compliance_verified': False}
    elif summary.get('status') == 'parsed':
        comparison = _summary_comparison(native, summary, _xml_highest_summary(native))
        scope = {'result_kind': 'native_xml_stress_summary', 'stress_fields': sorted({row['field'] for row in comparison['rows'] if row.get('comparison_kind') == 'summary_numeric_only'}),
                 'displacements': False, 'restraints': False, 'code_compliance_verified': False}
        result['summary'].append('来源为应力摘要；对照原生HIGHEST同名指标，Code/Allowable保持厂商控制位置语义。')
    else:
        result.update(status='results_only', rows=_native_result_rows(native))
        result['summary'].append('没有可可靠解析并绑定的来源结果；仅展示既有_P实际导出值，不作来源复现结论。')
    if comparison is not None:
        result.update(status='compared', rows=comparison['rows'], maxima=comparison['maxima'], issues=comparison['issues'],
                      comparison_scope=scope, tolerances=deepcopy(DEFAULT_TOLERANCES))
        result['summary'].append(f"在明确范围内对照{comparison['comparisons']}项，数值或节点差异{comparison['mismatches']}项；数值比较不证明该_P与当前输入对应。")
        for issue in comparison['issues']:
            ctx.issue('warning', '既有_P与来源结果比较', issue, '核对工况、指标含义、节点和版本，并补齐当前输入的求解绑定。')
    return result


def _module3(ctx: _Context, native: dict, run: dict, source: dict, evidence: dict) -> dict:
    if native.get('schema') == 'caesar-native-xml-results/1':
        return _module3_xml(ctx, native, run, source, evidence)
    result = {'status': 'pending', 'summary': [], 'rows': [],
              'columns': ['location', 'field', 'source_value', 'actual_value', 'absolute_difference', 'relative_difference_percent', 'unit', 'status'],
              'analysis_complete': run.get('verified', False), 'native_run_verified': run.get('verified', False),
              'ready_for_engineering_use': False, 'native_run_evidence': {k: deepcopy(v) for k, v in run.items() if k not in ('attempt', 'process', 'proof')}}
    reference = evidence.get('reference')
    auto, summary = {}, {}
    if not reference and source.get('verified') and source.get('type') in ('pdf', 'txt', 'out'):
        try:
            from source_reference import read_source_stress_reference, read_source_stress_summary_reference
            auto = read_source_stress_reference(Path(source['path']), page_range=source.get('page_range'))
            summary = read_source_stress_summary_reference(Path(source['path']), page_range=source.get('page_range'))
            if auto.get('source', {}).get('sha256') != source['sha256']:
                auto = {'status': 'unsupported', 'issues': ['源结果读取期间文档指纹变化，未采用。'], 'notes': []}
            if summary.get('source', {}).get('sha256') != source['sha256']:
                summary = {'status': 'unsupported', 'issues': ['源摘要读取期间文档指纹变化，未采用。'], 'notes': []}
        except ImportError:
            auto = {'status': 'unsupported', 'notes': [], 'issues': ['源结果自动读取模块尚不可用。']}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            auto = {'status': 'unsupported', 'notes': [], 'issues': [f'源应力表无法可靠解析：{exc}']}
        result['source_results'] = {k: deepcopy(v) for k, v in auto.items() if k != 'cases'}
        result['source_summary'] = deepcopy(summary)
        result['source_summary_rows'] = _source_summary_rows(summary) if summary.get('status') == 'parsed' else []
        if summary.get('status') == 'parsed' and auto.get('status') != 'parsed':
            result['source_results'] = {k: deepcopy(v) for k, v in summary.items() if k != 'cases'}
    if not run.get('verified'):
        result['status'] = 'failed' if run.get('failed') else 'unverified' if native.get('cases') or ctx.digest('MODEL.OUT') else 'pending'
        result['summary'] = ['本次原生求解失败，未展示为有效当前结果。' if run.get('failed') else
                             '存在可读原生输出，但本次输入绑定、完整性或新鲜度尚未核验。' if result['status'] == 'unverified' else
                             '待完成当前输入的原生求解与完整结果导出。', *run.get('reasons', [])]
        if reference or auto.get('status') == 'parsed' or summary.get('status') == 'parsed':
            result['summary'].append('已找到来源参考结果；在取得有效本次结果前不计算差异，也不把来源数值作为本次求解值。')
        if summary.get('status') == 'parsed':
            result['summary'].append(f"另列来源应力摘要{len(summary['cases'])}个工况；OPE、未执行规范检查及未知状态均不据零比率判为合格。")
        return result
    if reference:
        try:
            # 显式传入当前已绑定附件；绝不调用比较器的全局默认参考路径。
            comparison = compare_results([ctx.job / 'MODEL.OUT'], Path(reference['path']))
            result['status'] = 'compared'
            result['comparison_scope'] = comparison.get('scope', {})
            result['comparison_status'] = comparison.get('status')
            result['tolerances'] = comparison.get('tolerances')
            result['summary'] = [f"本次原生求解证据已核验；与明确绑定的来源结果逐项比较{comparison.get('summary', {}).get('comparisons', 0)}项，"
                                 f"数值超差{comparison.get('summary', {}).get('mismatches', 0)}项。",
                                 f"比较状态：{comparison.get('status')}；求解完成与参考一致为独立结论。"]
            for check in comparison.get('checks', []):
                result['rows'].append(_result_row(check['identity'], check['field'], check.get('reference'), check.get('native'),
                                                  {'source': check.get('reference_evidence'), 'native': check.get('native_evidence')},
                                                  status='matched' if check.get('matches') else 'difference', tolerance=check.get('allowed_difference')))
            result['maxima'] = [dict(case=case['number'], **{'field': field, **values}) for case in comparison.get('cases', [])
                                for field, values in case.get('maxima', {}).items()]
            result['issues'] = deepcopy(comparison.get('issues', []))
            for issue in comparison.get('issues', []):
                ctx.issue('warning', f"应力比较 / {issue.get('identity', issue.get('case', '完整性'))}", str(issue),
                          '核对工况、单元端顺序、最大值节点、支架类型与软件/规范版本；不要为追平结果无依据改SIF。', issue)
            return result
        except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
            ctx.issue('error', '来源结果比较', str(exc), '修复参考结果结构或原生输出后重新比较。')
            result.update(status='unverified', summary=['当前原生求解证据已核验，但来源参考比较失败。', str(exc)])
            return result
    if auto.get('status') == 'parsed':
        comparison = _stress_comparison(native, auto)
        result.update(status='compared', rows=comparison['rows'], maxima=comparison['maxima'], issues=comparison['issues'],
                      comparison_scope={'stress_fields': list(STRESS_FIELDS), 'displacements': False, 'restraints': False},
                      tolerances=deepcopy(DEFAULT_TOLERANCES))
        result['summary'] = [f"本次原生求解证据已核验；自动识别本次源文档的应力表，比较{comparison['comparisons']}项，数值超差{comparison['mismatches']}项。",
                             '自动比较范围为应力字段；位移、支反力、材料库和全部输入的等价性不由应力表比较证明。',
                             '相对差异以绝对差/来源绝对值×100%计算；来源为0时保留空值。', *auto.get('notes', [])]
        for issue in comparison['issues']:
            ctx.issue('warning', '来源应力结果比较', issue, '核对工况定义、单元端顺序、最大值节点及版本差异。')
        if not comparison['rows']:
            result.update(status='unverified', summary=[*result['summary'], '没有可对齐比较的来源/本次应力端行。'])
        return result
    if summary.get('status') == 'parsed':
        from source_reference import read_source_stress_summary_reference
        output_sha256 = ctx.fingerprints.get(str((ctx.job / 'MODEL.OUT').resolve()))
        native_summary = read_source_stress_summary_reference(ctx.job / 'MODEL.OUT')
        # 摘要读取必须仍是本报告已登记的同一份原生输出。
        if (native_summary.get('source', {}).get('sha256') != output_sha256
                or ctx.digest('MODEL.OUT') != output_sha256):
            result.update(status='unverified', analysis_complete=False, native_run_verified=False,
                          summary=['原生输出在摘要读取期间发生变化，未计算或展示为有效本次结果。'])
            return result
        comparison = _summary_comparison(native, summary, native_summary)
        result.update(status='compared' if comparison['compared_values'] else 'unverified',
                      rows=comparison['rows'], maxima=comparison['maxima'], issues=comparison['issues'],
                      comparison_scope={'result_kind': 'stress_summary', 'stress_fields': list(dict.fromkeys(
                          row['field'] for row in comparison['rows'] if row.get('comparison_kind') == 'summary_numeric_only'
                          and row.get('actual_value') is not None and row.get('source_value') is not None)),
                                        'displacements': False, 'restraints': False, 'code_compliance_verified': False},
                      tolerances=deepcopy(DEFAULT_TOLERANCES))
        result['summary'] = [f"本次原生求解证据已核验；来源为应力摘要，共对照{comparison['compared_values']}项数值，数值或节点差异{comparison['mismatches']}项。",
                             '摘要只在同工况及同义指标间比较；缺少原生摘要时，不以全局规范应力最大值冒充未标节点的源摘要值。',
                             '数值一致仅表示摘要指标一致；OPE、零许用值或未执行规范检查不构成规范合格结论。', *summary.get('notes', [])]
        for issue in comparison['issues']:
            ctx.issue('warning', '来源应力摘要比较', issue, '核对工况定义、摘要指标语义、峰值节点及完整原生输出。')
        return result
    result['status'] = 'unverified' if auto.get('status') == 'unsupported' or summary.get('status') == 'unsupported' else 'results_only'
    result['rows'] = _native_result_rows(native)
    result['summary'] = ['本次原生求解与当前输入/输出指纹已核验。',
                         '没有可可靠对齐的来源参考结果；下表只列本次原生结果，未作来源一致性结论。', *auto.get('notes', []),
                         *[str(x) for x in auto.get('issues', [])], *[str(x) for x in summary.get('issues', [])]]
    if auto.get('status') == 'unsupported' or summary.get('status') == 'unsupported':
        ctx.issue('warning', '源文档结果识别', '来源可能含结果，但未能可靠解析，未自动比较。',
                  '补充可解析的原文结果表或明确绑定参考JSON。', [*auto.get('issues', []), *summary.get('issues', [])])
    return result


def collect_report_data(job: Path) -> dict:
    """汇集当前修订的完整报告数据；不写卡片、不导入、不求解、不改任何状态。"""
    path = Path(job).expanduser().resolve(strict=True)
    if not path.is_dir():
        raise ValueError('报告job必须是目录。')
    if not (path / 'cards.json').is_file() and (path / 'active.json').is_file():
        active = json.loads((path / 'active.json').read_text(encoding='utf-8-sig'))
        relative = Path(active.get('revision_path', ''))
        target = (path / relative).resolve(strict=True)
        if relative.is_absolute() or not target.is_relative_to(path) or not (target / 'cards.json').is_file():
            raise ValueError('active.json没有指向任务内的有效修订。')
        path = target
    ctx = _Context(path)
    payload = ctx.json('cards.json', required=True)
    document = ctx.json('document.json')
    source = _source(ctx, payload, document)
    evidence = _evidence(ctx, payload, source)
    native = {}
    if ctx.digest('MODEL.OUT'):
        try:
            native = load_native_results([path / 'MODEL.OUT'])
        except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
            ctx.issue('error', 'MODEL.OUT', f'原生结果不能可靠解析：{exc}', '为当前输入重新导出完整原生结果，不以文件存在判定求解完成。')
    run = _native_run(ctx, native, payload, document, source)
    if not run.get('verified') and ctx.digest('native-results.json'):
        try:
            xml_native = _load_xml_output(ctx)
            if xml_native:
                native = xml_native
                run = _native_run(ctx, native, payload, document, source)
        except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
            ctx.issue('error', '原生XML结果', f'XML或当前导出凭证不能可靠核验：{exc}',
                      '对本修订既有_P重新执行原生导出；不沿用旧解析JSON或仅凭文件存在判定有效。')
    native_inputs = _native_inputs(ctx, payload, document, run)
    module1 = _module1(ctx, payload, document, source, native_inputs, evidence)
    _manual_items(ctx, payload, document, run)
    module3 = _module3(ctx, native, run, source, evidence)
    from todo_diagnostics import annotate_todos
    manual_items = annotate_todos(ctx.items, module1['rows'], payload)
    for label, name in (
        ('原始来源快照', source['path']), ('逐字段来源及解析证据', 'document.json'), ('当前准备卡片', 'cards.json'),
        ('当前CII中间文件', 'model.cii'), ('当前原生模型', 'MODEL._A'), ('原生输入回显', 'MODEL.NTXT'), ('原生完整输出', 'MODEL.OUT'),
        ('准备卡片核验记录', 'document-card-check.json'), ('原生输入核验记录（须独立校验指纹）', 'native-document-check.json'),
        ('求解观察记录', 'analysis-attempt.json'), ('CLI运行记录', 'analysis-process.json'), ('CLI输出证据', 'analysis-proof.json'),
        ('历史结果比较记录（本报告不沿用其通过标志）', 'reference-comparison.json'), ('报告附件登记', 'report-evidence.json'),
        ('既有原生二进制结果', 'MODEL._P'), ('原生XML导出凭证', 'native-results.json'),
    ):
        ctx.artifact(label, name)
    if native.get('schema') == 'caesar-native-xml-results/1':
        for key, label in (('xml_file', '原生完整XML结果'), ('parsed_results_file', 'XML逐端解析归档'), ('audit_file', '原生XML导出完整审计')):
            name = native.get('xml_export_evidence', {}).get(key)
            if name:
                ctx.artifact(label, name)
    return {'schema': SCHEMA, 'title': str(payload.get('name') or document.get('name') or path.name) + '：三模块检验报告',
            'job': str(path), 'revision': payload.get('revision') or path.name,
            'created_at': datetime.now().astimezone().isoformat(timespec='seconds'), 'source': source,
            'module1': module1, 'module2': {'items': manual_items}, 'module3': module3,
            'evidence': evidence, 'artifacts': ctx.artifacts, 'fingerprints': ctx.fingerprints}
