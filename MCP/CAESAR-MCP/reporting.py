"""输入、原生回显和原生结果的追溯报告；不在Python中代替CAESAR求解。"""

from datetime import datetime
import hashlib
from html import escape
import json
import math
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent
PSI_PER_MPA = 145.03773773


def decode_text(path):
    raw = path.read_bytes()
    for encoding in ('utf-8-sig', 'gb18030', 'cp1252'):
        try:
            return raw.decode(encoding)
        except UnicodeError:
            pass
    raise ValueError('无法解码文件。')


def readback(path, payload):
    """读取2019版NTXT固定列，逐单元检查已确认映射的字段。"""
    text = decode_text(path)
    if 'ENGLISH' not in text or 'VERS      11.' not in text:
        raise ValueError('目前只验证过CAESAR 11版ENGLISH单位的NTXT回显。')
    rows = {}
    groups = []
    for line in text.splitlines():
        tag = line[:4]
        if tag == 'ELMT':
            groups.append({})
        if tag.startswith('EL') and groups:
            groups[-1][tag] = [float(s) if (s := line[i:i + 10].strip()) else 0.0 for i in range(9, 89, 10)]
        if tag in ('REST', 'ALLW', 'AL02', 'AL03', 'MC01', 'CF13'):
            rows.setdefault(tag, []).append([float(s) if (s := line[i:i + 10].strip()) else 0.0 for i in range(9, 89, 10)])
    checks = []
    cards = payload['cards']

    def check(name, requested, actual, tolerance):
        checks.append({'field': name, 'requested': requested, 'actual': actual,
                       'tolerance': tolerance, 'matches': abs(actual - requested) <= tolerance})

    elements = payload['source_model']['elements']
    default_mill = rows.get('CF13', [[None] * 8])[0][2]
    if len(groups) != len(elements):
        raise ValueError('原生回显单元数与本任务不符。')
    for i, (group, element) in enumerate(zip(groups, elements), 1):
        basic = group['ELMT']
        for j, key in enumerate(('N1', 'N2', 'DX', 'DY', 'DZ', 'DIAM', 'THK')):
            check(f'单元{i}.{key}', element[key], basic[j] if j < 2 else basic[j] * 25.4, 0 if j < 2 else 0.002)
        check(f'单元{i}.保温厚度mm', cards['insulation_mm'], basic[7] * 25.4, 0.002)
        check(f'单元{i}.温度℃', cards['temperature_c'], (group['EL03'][0] - 32) / 1.8, 0.001)
        check(f'单元{i}.压力MPa', cards['pressure_mpa'], group['EL03'][3] / PSI_PER_MPA, 0.00001)
        check(f'单元{i}.弹性模量MPa', cards['elastic_modulus_mpa'], group['EL06'][1] / PSI_PER_MPA, 2)
        check(f'单元{i}.泊松比', cards['poisson_ratio'], group['EL06'][2], 0.0001)
        check(f'单元{i}.管材密度kg/m³', cards['pipe_density_kg_m3'], group['EL06'][3] / 0.000036127292, 1.5)
        check(f'单元{i}.介质密度kg/m³', cards['fluid_density_kg_m3'], group['EL01'][6] / 0.000036127292, 1.5)
        # 对照本轮显式12.5%的原生回显确认EL01第5列；空值继承配置公差。
        actual_mill = group['EL01'][4] or default_mill
        if actual_mill is not None:
            check(f'单元{i}.负壁厚公差%', cards['mill_tolerance_percent'], actual_mill, 0.0001)
    check('冷态许用应力MPa', cards['allowable_mpa'], rows['ALLW'][0][0] / PSI_PER_MPA, 0.001)
    check('屈服强度MPa', cards['yield_mpa'], rows['AL02'][0][6] / PSI_PER_MPA, 0.001)
    check('B31.3规范编号', 3, rows['AL03'][0][2], 0)
    check('固定节点', cards['anchor_node'], rows['REST'][0][0], 0)
    check('固定约束原生内部编号', 0, rows['REST'][0][1], 0)
    check('安装温度℃', cards['ambient_c'], (rows['MC01'][0][1] - 32) / 1.8, 0.001)
    return {'checks': checks, 'mapped_fields_match': all(c['matches'] for c in checks),
            'all_conditions_verified': False,
            'configuration_default_mill_tolerance_percent': default_mill,
            'needs_manual_readback': ['腐蚀裕量、保温密度的生效值', '材料库名称及规范版本',
                                      '荷载工况、支吊架、接管和设备边界'],
            'source_sha256': hashlib.sha256(path.read_bytes()).hexdigest()}


def parse_output(path):
    """只解析实测过的2019中文/英文制表符输出，并保留原文证据。"""
    text = decode_text(path)
    if 'CAESAR II 2019' not in text or 'lb./sq.in.' not in text or 'DY in.' not in text:
        raise ValueError('输出版本或单位未匹配2019英制报告，不能按当前规则解析。')
    stresses, displacements, restraints = [], [], []
    current_case = None
    case_type = None
    case_expression = None
    case_number = None
    seen_cases = {}
    section = None
    for line in text.splitlines():
        if 'REPORT:' in line:
            section = None
            current_case = None
        if 'DX in.' in line and 'DY in.' in line:
            section = 'displacement'
        elif 'SLP' in line and ('比率 %' in line or 'Ratio' in line):
            section = 'stress'
        elif 'FX lb.' in line and 'FY lb.' in line:
            section = 'restraint'
        if match := re.match(r'CASE\s+(\d+)\s+\(([^)]+)\)\s*(.*)$', line):
            current_case = match.group(0).strip()
            case_number, case_type, case_expression = (int(match.group(1)),
                                                       match.group(2).strip().upper(),
                                                       match.group(3).strip())
            seen_cases[current_case] = {'case': current_case, 'number': case_number,
                                        'type': case_type, 'expression': case_expression}
        cells = line.strip().split('\t')
        try:
            values = [float(c.strip()) for c in cells if c.strip()]
        except ValueError:
            if section == 'restraint' and len(cells) >= 8 and 'TYPE=Rigid ANC' in line:
                n = [float(c.strip()) for c in cells[:7]]
                if not all(math.isfinite(v) for v in n):
                    raise ValueError('原生约束报告包含非有限值。')
                restraints.append({'case': current_case, 'case_number': case_number, 'case_type': case_type,
                                   'case_expression': case_expression, 'node': int(n[0]), 'force_lb': n[1:4],
                                   'moment_ft_lb': n[4:7],
                                   'sign_note': '保留原生管道对约束荷载的符号，不能直接反作约束施加给管道的反力。'})
            continue
        if not all(math.isfinite(v) for v in values):
            raise ValueError('原生输出包含非有限值。')
        if section == 'stress' and len(values) == 12:
            if current_case is None:
                raise ValueError('应力表缺少明确CASE工况，不能归档为有效分析。')
            stresses.append({'case': current_case, 'case_number': case_number, 'case_type': case_type,
                             'case_expression': case_expression, 'node': int(values[0]),
                             'code_stress_mpa': values[9] / PSI_PER_MPA,
                             'allowable_mpa': values[10] / PSI_PER_MPA, 'ratio_percent': values[11],
                             'native_stress_psi': values[9]})
        elif section == 'displacement' and len(values) == 7:
            displacements.append({'case': current_case, 'case_number': case_number, 'case_type': case_type,
                                  'case_expression': case_expression, 'node': int(values[0]),
                                  'translation_mm': [v * 25.4 for v in values[1:4]], 'rotation_deg': values[4:7]})
    if not stresses:
        raise ValueError('报告中没有可识别的节点应力表，不能判定已得到应力结果。')
    return {'native_solver_output_found': True, 'solver_version': 'CAESAR II 2019 11.00.00.4800',
            'code_edition': ('B31.3-' + m.group(1)) if (m := re.search(r'B31\.3\s*-\s*(\d{4})', text)) else '原生报告未识别',
            'stresses': stresses, 'displacements': displacements, 'restraints': restraints,
            'cases': sorted(seen_cases.values(), key=lambda item: item['number']),
            'case_types': sorted({item['type'] for item in seen_cases.values()}),
            'case_coverage_note': '逐工况记录原生报告的工况号、类型与组合式；各类工况的规范判据是否等价仍须人工核对，'
                                  '不能仅凭比率小于100%判定通过。',
            'max_ratio_percent': max(s['ratio_percent'] for s in stresses),
            'max_code_stress_mpa': max(s['code_stress_mpa'] for s in stresses),
            'warnings_status': '须核对原生错误检查和Warnings；缺少警告正文不等于零警告',
            'output_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
            'ready_for_engineering_use': False}


def resolve_output(job_dir, out_path=None):
    """返回 (输出文件, 来源, 外部证据)；来源为 job/external/missing。"""
    job_dir = Path(job_dir)
    output = job_dir / 'MODEL.OUT'
    if output.exists():
        return output, 'job', None
    if not out_path:
        return None, 'missing', None
    candidate = Path(out_path).resolve(strict=True)
    if not candidate.is_file():
        raise ValueError('外部输出不是常规文件：' + str(candidate))
    return candidate, 'external', {
        'path': str(candidate), 'bytes': candidate.stat().st_size,
        'sha256': hashlib.sha256(candidate.read_bytes()).hexdigest(),
        'note': '外部指定的原生输出；文件不在作业目录内，不能证明由本次作业运行产生。'}


def collect(job, out_path=None):
    """采集原生回显与输出；作业目录没有 MODEL.OUT 时可显式指定外部输出文件。

    外部文件会保留真实路径与指纹，但标记为 external：它不在作业目录内，
    不能据此声称该输出由本次作业运行产生。
    """
    from adapter import job_path
    path = job_path(job)
    payload = json.loads((path / 'cards.json').read_text(encoding='utf-8'))
    if payload.get('schema') == 'caesar-network/2':
        from network_report import collect_network
        return collect_network(job, out_path=out_path)
    ntxt = path / 'MODEL.NTXT'
    output, source, external = resolve_output(path, out_path)
    result = {'job': str(path), 'native_input_readback': readback(ntxt, payload) if ntxt.exists() else None,
              'analysis': parse_output(output) if output else None,
              'analysis_output_source': source, 'external_output': external,
              'ready_for_engineering_use': False}
    (path / 'results.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    result['report'] = write_report(path)
    return result


def write_report(job):
    """每次生成模型即自动输出图纸和条件表；后续核验以新时间目录归档。"""
    payload = json.loads((job / 'cards.json').read_text(encoding='utf-8'))
    if payload.get('schema') == 'caesar-network/2':
        from network_report import write_network_report
        return write_network_report(job)
    import job_store
    task = job_store.identify_task(job)
    report_base = Path(task['task_job']) / 'report' / task['revision'] if task else ROOT / 'report' / 'MODEL' / job.name
    report = report_base / datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    report.mkdir(parents=True)
    model = payload['source_model']
    nodes = {int(k): v for k, v in model['relative_nodes_mm'].items()}
    svg = ['<svg xmlns="http://www.w3.org/2000/svg" width="1100" height="540" viewBox="0 0 1100 540">',
           '<rect width="1100" height="540" fill="#f8fafc"/><g font-family="Microsoft YaHei,Arial" fill="#17243a">',
           '<text x="30" y="34" font-size="22">CAESAR输入模型核对图 · 尺寸单位mm · 相对坐标</text>']
    for panel, (a, b, label) in enumerate(((0, 1, 'XY 正视'), (2, 1, 'ZY 侧视'), (0, 2, 'XZ 俯视'))):
        ox, oy = 30 + panel * 360, 100
        lowa, higha = min(v[a] for v in nodes.values()), max(v[a] for v in nodes.values())
        lowb, highb = min(v[b] for v in nodes.values()), max(v[b] for v in nodes.values())
        scale = 270 / max(higha - lowa, highb - lowb, 1)
        def xy(node):
            v = nodes[int(node)]
            return ox + 140 + (v[a] - (lowa + higha) / 2) * scale, oy + 160 - (v[b] - (lowb + highb) / 2) * scale
        svg.append(f'<text x="{ox}" y="{oy-28}" font-size="17">{label}</text>')
        for e in model['elements']:
            x1, y1 = xy(e['N1']); x2, y2 = xy(e['N2'])
            length = math.hypot(*(e[k] for k in ('DX', 'DY', 'DZ')))
            svg.append(f'<path d="M{x1},{y1} L{x2},{y2}" stroke="#2176ae" stroke-width="8"/>')
            if math.hypot(x2 - x1, y2 - y1) > 1:
                svg.append(f'<text x="{(x1+x2)/2+12}" y="{(y1+y2)/2}" font-size="12">L={length:g}</text>')
        positions = {}
        for n in nodes:
            point = tuple(round(v, 5) for v in xy(n))
            positions.setdefault(point, []).append(n)
        for (x, y), ids in positions.items():
            label_ids = '/'.join(str(n) for n in ids)
            svg.append(f'<circle cx="{x}" cy="{y}" r="5" fill="#17243a"/><text x="{x+10}" y="{y+18}" font-size="13">{label_ids}</text>')
            if payload['cards']['anchor_node'] in ids:
                svg.append(f'<path d="M{x-15},{y+8} h30 m-30,6 h30" stroke="#d45235" stroke-width="3"/>')
    svg += ['<text x="30" y="440" font-size="14">X=东，Y=上，Z=负北；红线标识本次假设的固定端。俯视重合节点需结合坐标表核对。</text>',
            '<text x="30" y="472" font-size="14">仅为输入模型核对图；材料、压力、温度、截面与边界条件见同目录 report.html。</text>',
            '<text x="30" y="505" font-size="14">演示/验证模型，未完成工程审签。</text></g></svg>']
    (report / 'drawing.svg').write_text(''.join(svg), encoding='utf-8')
    labels = {'material_description': '材料说明（不用于库选材）', 'elastic_modulus_mpa': '弹性模量 MPa',
              'poisson_ratio': '泊松比', 'pipe_density_kg_m3': '管材密度 kg/m³', 'fluid_density_kg_m3': '介质密度 kg/m³',
              'temperature_c': '运行温度 ℃', 'ambient_c': '安装温度 ℃', 'pressure_mpa': '内外压差（表压）MPa',
              'allowable_mpa': '许用应力 MPa', 'yield_mpa': '屈服强度 MPa', 'insulation_mm': '保温厚度 mm',
              'insulation_density_kg_m3': '保温密度 kg/m³', 'corrosion_mm': '腐蚀裕量 mm',
              'mill_tolerance_percent': '负壁厚公差 %', 'anchor_node': '固定端节点'}
    rows = ''.join(f'<tr><td>{escape(labels.get(k,k))}</td><td>{escape(str(v))}</td></tr>' for k, v in payload['cards'].items())
    sections = ''.join(f'<tr><td>{int(e["N1"])}→{int(e["N2"])}</td><td>{e["DIAM"]}</td><td>{e["THK"]}</td><td>{e["DX"]}, {e["DY"]}, {e["DZ"]}</td></tr>' for e in model['elements'])
    result_file = job / 'results.json'
    results = json.loads(result_file.read_text(encoding='utf-8')) if result_file.exists() else {'status': '尚未采集原生计算结果'}
    verified = results.get('native_input_readback')
    analysis = results.get('analysis')
    evidence = '<p>尚未采集原生输入回显与计算结果。</p>'
    if verified:
        checks = verified['checks']
        evidence = f'<p>已映射字段：{sum(c["matches"] for c in checks)}/{len(checks)} 项一致。其他待核验字段见人工检查项。</p>'
        evidence += '<table><tr><th>检查字段</th><th>请求值</th><th>原生生效值</th><th>核对</th></tr>'
        evidence += ''.join(f'<tr><td>{escape(c["field"])}</td><td>{c["requested"]:.7g}</td><td>{c["actual"]:.7g}</td><td>{"一致" if c["matches"] else "不一致，需处理"}</td></tr>' for c in checks)
        evidence += '</table>'
    if analysis:
        evidence += f'<p>原生规范版本：{escape(analysis.get("code_edition","待核对"))}。最大规范应力 {analysis["max_code_stress_mpa"]:.5g} MPa，应力比 {analysis["max_ratio_percent"]:g}%。仅代表本次演示持续工况。</p>'
        evidence += '<table><tr><th>工况</th><th>节点</th><th>规范应力 MPa</th><th>许用 MPa</th><th>应力比 %</th></tr>'
        evidence += ''.join(f'<tr><td>{escape(s["case"])}</td><td>{s["node"]}</td><td>{s["code_stress_mpa"]:.5g}</td><td>{s["allowable_mpa"]:.5g}</td><td>{s["ratio_percent"]:g}</td></tr>' for s in analysis['stresses'])
        evidence += '</table><p>位移、约束荷载及来源指纹保存在下方完整结果和同目录 results.json 中。输出值保留原生报告的取整精度。</p>'
    evidence += f'<details><summary>展开完整检验数据</summary><pre>{escape(json.dumps(results,ensure_ascii=False,indent=2))}</pre></details>'
    content = f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>CAESAR模型检验报告</title>
<style>body{{font:15px/1.6 "Microsoft YaHei",sans-serif;max-width:1120px;margin:32px auto;color:#17243a}}table{{border-collapse:collapse;width:100%;margin:16px 0}}td,th{{border:1px solid #cbd5e1;padding:7px;text-align:left}}pre{{white-space:pre-wrap;background:#f1f5f9;padding:16px}}img{{width:100%}}</style>
<h1>CAESAR模型检验报告</h1><p>任务：{escape(job.name)} · demo={payload['demo']} · 工程可用：否</p>
<p>来源：{escape(payload['source'])}<br>SHA256：{escape(payload['sha256'])}</p>
<p>原生导入完成：{payload['native_import_verified']}。导入成功不等于所有条件生效或应力合格。</p>
<img src="drawing.svg" alt="三视图和固定端"><h2>原始输入条件（SI）</h2><table>{rows}</table>
<h2>几何与截面（mm）</h2><table><tr><th>节点</th><th>外径</th><th>壁厚</th><th>ΔX,ΔY,ΔZ</th></tr>{sections}</table>
<h2>节点相对坐标（mm）</h2><pre>{escape(json.dumps(nodes,ensure_ascii=False,indent=2))}</pre>
<h2>原生回显与计算证据</h2>{evidence}
<h2>须人工检查</h2><ul><li>材料库实际为ID1 LOW CARBON；名称描述字段不等于建立了新材料。确认自定义常数与正式材料和温度对应。</li>
<li>规范版本由软件决定；演示只运行等温W+P1，尚未评价热膨胀、偶然、地震或核级规范工况。</li>
<li>核对腐蚀、保温密度、壁厚公差的实际生效值；0可能被解释为继承默认。</li>
<li>固定端为输入假设，须核对真实支吊架及设备接管。复杂弯头、三通和异径管未进入本试算。</li>
<li>原生错误检查、Warnings、输出取整误差和荷载组合均须审查。</li></ul></html>'''
    (report / 'report.html').write_text(content, encoding='utf-8')
    (report / 'cards.json').write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    (report / 'results.json').write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
    from report_rules import after_html_report
    after_html_report(job, report / 'report.html')
    job_store.record_report(job, str(report / 'report.html'))
    return str(report / 'report.html')
