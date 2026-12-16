"""为人工待办提供可追溯原因、真实写卡入口及受限的原文恢复操作。"""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
import re


SCHEMA = 'caesar-todo-diagnosis/1'
FIELD_LOCATIONS = {
    'corrosion_mm': '管道输入 → 主卡 → Corrosion 腐蚀裕量（mm）',
    'insulation_density_kg_m3': '管道输入 → 材料及保温 → Insulation Density 保温密度（kg/m³）',
    'thermal_expansion_per_c': '管道输入 → Material 材料与温度对应的膨胀曲线',
    'temperature_c': '管道输入 → 主卡 → T1 温度（°C）',
    'pressure_mpa': '管道输入 → 主卡 → P1 压力（MPa，表压）',
    'liberal_allowable': '管道输入 → 全模型执行选项 → Liberal Allowable',
    'ambient_f': '管道输入 → 全模型执行选项 → Ambient Temperature',
    'code_edition': '管道输入 → Allowable Stresses 规范；当前年份由安装版本支持范围决定',
    'software_version': 'CAESAR II → Help/About 软件版本',
}


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     default=str, separators=(',', ':')).encode('utf-8')).hexdigest()


def _field(item):
    evidence = item.get('evidence') or {}
    if isinstance(evidence, dict) and isinstance(evidence.get('field'), str):
        return evidence['field']
    return str(item.get('location', '')).split(' / ')[-1].removeprefix('conditions.')


def _element(item):
    evidence = item.get('evidence') or {}
    if isinstance(evidence, dict) and evidence.get('element_id') is not None:
        return str(evidence['element_id'])
    match = re.search(r'(?:单元|document-element-)(\d+)', str(item.get('location', '')))
    return match[1] if match else None


def annotate_todos(items, rows, payload=None):
    """逐条保留原问题，补充诊断；可写入口不表示已有足够工程数据。"""
    result = []
    lookup = {f"{r['location']} / {r['field']}": r for r in rows}
    document_model = (payload or {}).get('document_input') is True
    from execution_options import DEFAULTS, SOURCE_FIELDS
    for index, original in enumerate(items, 1):
        item = deepcopy(original)
        field, eid = _field(item), _element(item)
        text = str(item.get('issue', ''))
        location = str(item.get('location', ''))
        evidence = item.get('evidence') or {}
        item.update(todo_id=f'M2-{index:03d}', issue_id=_digest(original)[:24], field=field,
                    category='需人工复核', repair_status='manual_review',
                    diagnosis='当前证据尚不足以决定修改值，需结合原文和原生回显核对。',
                    input_location=FIELD_LOCATIONS.get(field, location),
                    write_tool=None, write_arguments=None, automatic_repair=False)
        row = lookup.get(location)
        if field in ('code_edition', 'software_version'):
            item.update(category='软件与规范版本', repair_status='version_incompatible',
                        diagnosis='原文和本机软件或规范年份不同；修改规范族编号不能升级规范年份。需使用相同版本复算或确认版本差异。')
            if row is not None and row.get('actual_value') is None:
                item.update(repair_status='native_verification_required',
                            diagnosis='尚无本次原生软件版本或规范年份回显，待导出后核对；安装版本不自动证明模型所选规范年份。')
        elif 'Fluid Den Mult.' in location:
            item.update(category='版本及未适配选项', repair_status='unsupported_mapping',
                        diagnosis='当前2019工况回显没有已适配的流体密度倍率字段，不能由介质密度或其它倍率代填。',
                        input_location='Static Analysis → Load Case Editor → 对应工况选项；核对本版本是否提供该字段')
        elif field == 'thermal_expansion_per_c':
            item.update(category='材料膨胀曲线', repair_status='material_library_review',
                        diagnosis='该独立系数是试算记录；当前金属管道writer按材料库及温度使用膨胀曲线，不将独立alpha写成原生卡。需核对材质及版本曲线。')
        elif ((isinstance(evidence, dict) and evidence.get('missing') is True)
              or '未给出可追溯值' in text or '均未提供' in text or '采用trial_default' in text):
            item.update(category='缺失条件与试算假设', repair_status='requires_user_data',
                        diagnosis='源文件缺少该条件，当前空值或试算默认不能证明工程取值；收到明确条件后才可替换。')
            if document_model and eid and field in FIELD_LOCATIONS and field not in ('thermal_expansion_per_c', 'code_edition', 'software_version'):
                item.update(write_tool='caesar_update_document_cards',
                            required_input={'element_id': eid, 'field': field, 'units': 'SI',
                                            'argument_path': f'element_overrides.{eid}.conditions.{field}'})
        elif location.startswith('全模型执行参数') and field in DEFAULTS and row is not None:
            item.update(category='全模型执行卡', repair_status='source_restore_available' if row['status'] in ('native_mismatch', 'prepared_mismatch') else 'native_verification_required',
                        diagnosis='当前修订的执行值与原文不同；现有writer支持该MISCEL_1字段，可按原文重建同任务新修订并重新回读。',
                        input_location=FIELD_LOCATIONS.get(field, '管道输入 → 全模型执行选项 → ' + field))
            value = row.get('source_value')
            if row.get('source_present') is False or value is None:
                item.update(diagnosis='原文未给出该执行值，当前采用已记录的默认值；需核对适用性及原生回显，不能作为原文差异或自动恢复依据。')
            if field == 'ambient_f':
                item.update(repair_status='requires_user_data', automatic_repair=False,
                            diagnosis='安装温度以conditions.ambient_c为唯一来源；执行值不能单独覆盖为另一温度。需确认全模型安装温度后统一更新条件。')
            elif document_model and row['status'] in ('native_mismatch', 'prepared_mismatch') and isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
                item.update(write_tool='caesar_update_document_cards',
                            write_arguments={'execution_overrides': {field: value}}, automatic_repair=True)
        elif location.startswith('源配置回显') and row is not None:
            source_entry = row.get('source_value')
            label = str(source_entry or '').split('=', 1)[0].strip()
            item.update(category='配置及执行回显差异', repair_status='unsupported_mapping',
                        diagnosis='源文件与本机回显同标签取值不同。当前只读比对不表示存在已适配写卡入口；需核对本版本配置语义，未修改全局CFG。',
                        input_location='Configuration Editor 或全模型执行选项 → ' + label)
            # 相同差异也会以原始文本形式出现；已有数值映射时不能再次误称未适配。
            mapped = next((key for name, key in SOURCE_FIELDS.items()
                           if re.match(r'\s*' + re.escape(name) + r'\s*\.+', str(source_entry or ''))), None)
            canonical = lookup.get('全模型执行参数 / ' + str(mapped))
            value = canonical.get('source_value') if canonical is not None else None
            if (mapped and canonical is not None and mapped != 'ambient_f'
                    and canonical['status'] in ('native_mismatch', 'prepared_mismatch')
                    and isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)):
                item.update(repair_status='source_restore_available', field=mapped,
                            diagnosis='这是对应全模型执行卡差异的原始文本证据；已有MISCEL_1数值写入入口，可与对应待办一起恢复后重新回读。',
                            input_location=FIELD_LOCATIONS.get(mapped, '管道输入 → 全模型执行选项 → ' + mapped),
                            write_tool='caesar_update_document_cards' if document_model else None,
                            write_arguments={'execution_overrides': {mapped: value}} if document_model else None,
                            automatic_repair=False)
            elif mapped == 'ambient_f':
                item.update(repair_status='requires_user_data',
                            diagnosis='安装温度以conditions.ambient_c为唯一来源，需确认后统一更新条件，不能单独修改执行温度。',
                            input_location=FIELD_LOCATIONS['ambient_f'])
            elif label == 'DEFAULT CODE':
                item.update(repair_status='version_incompatible',
                            diagnosis='源默认规范文本包含年份，本机该回显未打印年份；实际规范年份另见规范版本行。需核对软件支持范围，不能通过改规范族编号升级年份。')
        elif '原生全局坐标' in location:
            item.update(category='原生坐标证据', repair_status='native_verification_required',
                        diagnosis='当前原生文件未提供可验证的全部连通分量起点；需要显式COOR/CO01或已适配坐标块，不能直接默认为零。',
                        input_location='管道输入 → Global Coordinates 全局坐标')
        elif any(k in location for k in ('应力比较', '应力结果比较', '来源结果比较')):
            item.update(category='结果差异', repair_status='result_review',
                        diagnosis='这是结果节点或数值差异，需要先确认输入、版本和求解证据；没有可直接照抄的输入值。',
                        input_location='Static Output Processor → 应力／位移／约束反力；按报告工况及节点核对')
        elif '回显' in text or '原生' in location or '核验' in location:
            item.update(category='原生验证范围', repair_status='native_verification_required',
                        diagnosis='此项说明原生验证覆盖或证据状态；需补充当前输入对应的回显，不能仅凭准备卡片通过就关闭待办。')
        if field == 'thermal_expansion_per_c':
            item.update(category='材料膨胀曲线', repair_status='material_library_review',
                        diagnosis=('独立alpha为试算记录；' if '试算' in text or 'trial_default' in text else '独立alpha条件尚未覆盖材料库膨胀曲线；')
                                  + '金属管道writer使用材料库及温度膨胀曲线，需核对材质、版本和曲线，不能只修改这个记录值。',
                        write_tool=None, write_arguments=None, automatic_repair=False)
        result.append(item)
    return result


def diagnose_todos(job, offset=0, limit=50):
    """只读诊断并分页，完整计数及修复计划不受分页影响。"""
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError('offset须为非负整数。')
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
        raise ValueError('limit须为1..500的整数。')
    import adapter
    from report_data import collect_report_data
    path = adapter.job_path(job)
    data = collect_report_data(path)
    payload = json.loads((path / 'cards.json').read_text(encoding='utf-8-sig'))
    items = data['module2']['items']
    if any('issue_id' not in item for item in items):
        items = annotate_todos(items, data['module1']['rows'], payload)
    plan = []
    if data['source'].get('verified') and payload.get('document_input') is True:
        for item in items:
            if item.get('automatic_repair'):
                plan.append({'issue_id': item['issue_id'], 'todo_id': item['todo_id'],
                             'reason': item['diagnosis'], 'arguments': item['write_arguments']})
    # 绑定全部实际读取的证据及问题内容；卡片、源、回显或结果变化均使旧计划失效。
    token = _digest({'job': str(path), 'fingerprints': data['fingerprints'],
                     'issues': [x['issue_id'] for x in items], 'plan': plan})
    return {'schema': SCHEMA, 'job': str(path), 'revision': data['revision'], 'read_only': True,
            'diagnosis_id': token, 'source_verified': data['source'].get('verified', False),
            'total': len(items), 'summary': dict(Counter(x['repair_status'] for x in items)),
            'native_input_counts': data['module1']['counts'],
            'offset': offset, 'items': items[offset:offset + limit],
            'next_offset': offset + limit if offset + limit < len(items) else None,
            'source_restore_plan': plan,
            'next_steps': ['缺失条件按required_input提供明确SI值，通过write_tool修改；不复制试算值冒充已确认。',
                           '可恢复项调用caesar_repair_document_todos并传diagnosis_id和issue_ids；一次创建同任务新修订。',
                           '导入后重新生成当前NTXT/OUT并核验；旧修订应力结果不能沿用到新输入。',
                           '新修订报告由客户端询问用户；无elicitation时必须转述report_request.question。']}


def repair_document_todos(job, diagnosis_id, issue_ids, import_native=True):
    """仅恢复有来源且已适配的执行值，整批预检后创建一个同任务修订。"""
    if not isinstance(diagnosis_id, str) or not re.fullmatch(r'[0-9a-f]{64}', diagnosis_id):
        raise ValueError('请传入caesar_diagnose_todos返回的diagnosis_id。')
    if (not isinstance(issue_ids, list) or not issue_ids or any(not isinstance(x, str) for x in issue_ids)
            or len(issue_ids) != len(set(issue_ids))):
        raise ValueError('issue_ids须为非空且不重复的字符串列表。')
    if type(import_native) is not bool:
        raise ValueError('import_native须为布尔值。')
    current = diagnose_todos(job, limit=1)
    if current['diagnosis_id'] != diagnosis_id:
        raise ValueError('诊断已过期：当前输入或证据发生变化，请重新调用caesar_diagnose_todos。')
    available = {item['issue_id']: item for item in current['source_restore_plan']}
    if set(issue_ids) - available.keys():
        raise ValueError('所选待办没有已验证的原文恢复入口；缺失条件、版本和未适配字段不能自动关闭。')
    patches = {}
    for issue_id in issue_ids:
        for key, value in available[issue_id]['arguments']['execution_overrides'].items():
            if key in patches and patches[key] != value:
                raise ValueError('同一执行字段存在冲突的原文恢复值。')
            patches[key] = value
    from document_workflow import update_document_cards
    result = update_document_cards(current['job'], execution_overrides=patches, import_native=import_native)
    result['todo_repair'] = {'diagnosis_id': diagnosis_id, 'parent_job': current['job'],
                             'requested_issue_ids': issue_ids, 'execution_overrides': patches,
                             'status': 'new_revision_prepared', 'analysis_complete': False,
                             'note': '已按原文重写CII；是否进入原生输入须重新回读，新修订尚无本次应力结果。'}
    return result
