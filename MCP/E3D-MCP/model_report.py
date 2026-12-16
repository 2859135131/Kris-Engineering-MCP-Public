"""从独立 E3D 会话读回保存结果，按模型归档图纸、条件和检验记录。"""

from datetime import datetime
from functools import wraps
from html import escape
from inspect import signature
import json
from math import dist, floor, log10
from pathlib import Path
import re
from tempfile import mkdtemp
from typing import Callable
from xml.etree import ElementTree

import e3d

ROOT = e3d.ROOT / 'report'
BRANCH_FIELDS = ('NAME', 'REF', 'HPOS WRT /*', 'TPOS WRT /*', 'HDIR', 'TDIR',
                 'HBOR', 'TBOR', 'HCON', 'TCON', 'HREF', 'TREF', 'HSTU', 'TULE',
                 'PSPE', 'TEMP', 'PRES', 'ISPE', 'TSPE', 'MATREF', 'SLOREF')
PART_FIELDS = ('NAME', 'REF', 'TYPE', 'SPREF', 'POS WRT /*', 'ORI WRT /*', 'CREF',
               'APOS WRT /*', 'LPOS WRT /*', 'ADIR', 'LDIR', 'ABOR', 'LBOR',
               'ACON', 'LCON', 'LSTU', 'ATLEN', 'LTLEN', 'ATWALL', 'LTWALL', 'ANGLE', 'RADI')
DIAGNOSTIC = re.compile(r'^\s*(?:[A-Z]\d{3}|[A-Z]\s+\d+)\s+\S')


def query_commands(pipe):
    branch_queries = '\n'.join(f'Q {field}' for field in BRANCH_FIELDS)
    part_queries = '\n'.join(f'Q {field}\nHANDLE ANY\nENDHANDLE' for field in PART_FIELDS)
    return f"""{pipe}
if (!!CE.type neq 'PIPE' or !!CE.owner.name neq '{e3d.ZONE}' or !!CE.owner.owner.name neq '{e3d.SITE}' or !!CE.dbname neq '{e3d.DATABASE}') then
  return error 1 'Report target is outside the APS sandbox'
endif
!pipe = !!CE
$p MCP_REPORT_PIPE
Q NAME
Q REF
Q PSPE
VAR !branches COLL ALL BRAN FOR CE
do !r values !branches
  !branch = !r.dbref()
  !!CE = !branch
  $p MCP_REPORT_BRANCH
  {branch_queries}
  !mcpLength = !!CE.ltlen
  $p MCP_REPORT_STRAIGHT $!mcpLength
  do !part values !branch.mem
    !!CE = !part
    $p MCP_REPORT_PART
    {part_queries}
    !mcpLength = !!CE.ltlen
    handle any
    elsehandle none
      $p MCP_REPORT_STRAIGHT $!mcpLength
    endhandle
    if (!!CE.type eq 'TEE' or !!CE.type eq 'CROS' or !!CE.type eq 'OLET') then
      $p MCP_REPORT_PORT P3
      Q P3 POS WRT /*
      Q P3 DIR WRT /*
      Q P3 BORE
      Q P3 CONN
    endif
    if (!!CE.type eq 'CROS') then
      $p MCP_REPORT_PORT P4
      Q P4 POS WRT /*
      Q P4 DIR WRT /*
      Q P4 BORE
      Q P4 CONN
    endif
  enddo
enddo
!!CE = !pipe
$p MCP_REPORT_CHECK
CHECK CE
$p MCP_REPORT_CODES
CHECK CE !elements !codes
do !c values !codes
  $p MCP_REPORT_CODE $!c
enddo
"""


def fields(block):
    """忽略 E3D 导航回显，保留每个原生属性的首个值。"""
    result = {}
    for match in re.finditer(r'^(\w+) ([^\n]+)$', block, re.M):
        result.setdefault(match[1].lower(), match[2].strip())
    return result


def read_model(pipe):
    pipe = e3d.pipe_name(pipe)
    raw, log = e3d.run(query_commands(pipe))
    body, check = raw.split('\nMCP_REPORT_CHECK\n', 1)
    check, codes = check.split('\nMCP_REPORT_CODES\n', 1)
    header, *branch_blocks = body.split('\nMCP_REPORT_BRANCH\n')
    branches = []
    for block in branch_blocks:
        branch_block, *component_blocks = block.split('\nMCP_REPORT_PART\n')
        branch = fields(branch_block)
        branch['start_mm'] = e3d.read_position(branch_block, 'Hposition', log)
        branch['end_mm'] = e3d.read_position(branch_block, 'Tposition', log)
        branch['components'] = []
        for block in component_blocks:
            component_block, *port_blocks = block.split('\nMCP_REPORT_PORT ')
            part = fields(component_block)
            part['position_mm'] = e3d.read_position(component_block, 'Position', log)
            for label, key in [('Aposition', 'arrive_mm'), ('Lposition', 'leave_mm')]:
                if label.lower() in part:
                    part[key] = e3d.read_position(component_block, label, log)
            part['side_ports'] = {}
            for port_block in port_blocks:
                port_name, port_block = port_block.split('\n', 1)
                port = fields(port_block)
                port['position_mm'] = e3d.read_position(port_block, 'Pposition', log)
                part['side_ports'][port_name] = port
            branch['components'].append(part)
        branches.append(branch)
    if not branches or fields(header.split('MCP_REPORT_PIPE\n', 1)[1]).get('name') != pipe:
        raise e3d.E3DError(f'工程图回读不完整，请查看 {log}')
    native_codes = [int(code) for row in re.findall(r'^MCP_REPORT_CODE (.*)$', codes, re.M)
                    for code in row.split()]
    passed = 'NO DATA INCONSISTENCIES' in check and all(code == 103 for code in native_codes)
    return {'pipe': pipe, 'pipe_attributes': fields(header.split('MCP_REPORT_PIPE\n', 1)[1]),
            'branches': branches, 'native_check_passed': passed, 'native_codes': native_codes,
            'native_check': check.strip(), 'diagnostics': [line.strip() for line in check.splitlines()
                                                           if DIAGNOSTIC.match(line)], 'log': str(log)}


def geometry(branch):
    """以实际端口和管件原点画中心线，转角连线是示意。"""
    points = [branch['start_mm']]
    for part in branch['components']:
        if 'arrive_mm' not in part or 'leave_mm' not in part:
            continue
        points.extend([part['arrive_mm'], part['position_mm'], part['leave_mm']])
    return points + [branch['end_mm']]


def drawing(model):
    """三个正投影与一幅轴测图；各视图注明毫米和投影轴。"""
    projections = (
        ('平面图 E–N', lambda e, n, u: (e, n)),
        ('立面图 E–U', lambda e, n, u: (e, u)),
        ('侧视图 N–U', lambda e, n, u: (n, u)),
        ('轴测图 E/N/U', lambda e, n, u: ((e - n) * .866, u + (e + n) * .5)),
    )
    colors = ('#064c72', '#a54213', '#19643c', '#753786', '#8a351f', '#395c9d')
    svg = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 900" role="img" '
           'aria-label="管道工程检查图" font-family="Microsoft YaHei, sans-serif">',
           '<rect width="1200" height="900" fill="white" stroke="#183346"/>',
           f'<text x="28" y="37" font-size="25" fill="#183346">{escape(model["pipe"])} 管道工程检查图</text>',
           '<text x="28" y="63" font-size="14" fill="#304b5e">坐标单位 mm · 各视图独立缩放 · 中心线示意 · H/T 为分支头尾 · 圆点为管件</text>']
    branches = model['branches']
    all_points = []
    for branch in branches:
        all_points.extend(geometry(branch))
        for part in branch['components']:
            all_points.append(part['position_mm'])
            all_points.extend(port['position_mm'] for port in part['side_ports'].values())
    for i, (title, project) in enumerate(projections):
        left, top = 20 + i % 2 * 590, 80 + i // 2 * 373
        xs, ys = zip(*(project(*p) for p in all_points))
        dx, dy = max(xs) - min(xs), max(ys) - min(ys)
        scale = min(514 / max(dx, 1), 268 / max(dy, 1))

        def xy(point):
            x, y = project(*point)
            return (left + 282 + (x - (min(xs) + max(xs)) / 2) * scale,
                    top + 176 - (y - (min(ys) + max(ys)) / 2) * scale)

        svg.append(f'<rect x="{left}" y="{top}" width="570" height="355" fill="#f7fafc" stroke="#b8cbd5"/>')
        svg.append(f'<text x="{left + 14}" y="{top + 24}" font-size="16" fill="#183346">{title}</text>')
        labels = []
        for j, branch in enumerate(branches, 1):
            color = colors[(j - 1) % len(colors)]
            vertices = ' '.join(f'{x:.2f},{y:.2f}' for x, y in map(xy, geometry(branch)))
            svg.append(f'<polyline points="{vertices}" fill="none" stroke="{color}" stroke-width="2.2"/>')
            for k, part in enumerate(branch['components'], 1):
                x, y = xy(part['position_mm'])
                for port in part['side_ports'].values():
                    px, py = xy(port['position_mm'])
                    svg.append(f'<line x1="{x:.2f}" y1="{y:.2f}" x2="{px:.2f}" y2="{py:.2f}" stroke="{color}" stroke-width="2.2"/>')
                svg.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="2.6" fill="white" stroke="{color}">'
                           f'<title>B{j}.{k} {escape(part["type"])} {escape(part.get("spref", ""))}</title></circle>')
            for suffix, point in [('H', branch['start_mm']), ('T', branch['end_mm'])]:
                x, y = xy(point)
                svg.append(f'<rect x="{x - 2:.2f}" y="{y - 2:.2f}" width="4" height="4" fill="{color}"/>')
                labels.append((x, y, f'B{j}{suffix}', color))
        occupied = []
        for x, y, label, color in labels:
            width = len(label) * 7 + 6
            # 拥挤的接管区域尝试在端点两侧错开标注，并画引线。
            for dy_label in (-8, 15, -23, 30, -38, 45, -53, 60):
                baseline = y + dy_label
                for dx_label in (7, -width - 7):
                    x_label = x + dx_label
                    box = (x_label - 2, baseline - 10, x_label + width, baseline + 4)
                    if not (left + 8 <= box[0] and box[2] <= left + 562 and top + 28 <= box[1] and box[3] <= top + 319):
                        continue
                    if any(box[0] < b[2] and box[2] > b[0] and box[1] < b[3] and box[3] > b[1] for b in occupied):
                        continue
                    occupied.append(box)
                    leader = x_label if dx_label > 0 else x_label + width
                    svg.append(f'<path d="M{x:.2f} {y:.2f} L{leader:.2f} {baseline - 3:.2f}" stroke="{color}" stroke-width="0.65"/>')
                    svg.append(f'<rect x="{box[0]:.2f}" y="{box[1]:.2f}" width="{box[2]-box[0]}" height="14" fill="#f7fafc"/>')
                    svg.append(f'<text x="{x_label:.2f}" y="{baseline:.2f}" font-size="11" fill="{color}">{label}</text>')
                    break
                else:
                    continue
                break
        svg.append(f'<text x="{left + 14}" y="{top + 341}" font-size="13" fill="#304b5e">投影包络 {dx:.1f} × {dy:.1f} mm</text>')
        if i < 3:
            bar_mm = 10 ** floor(log10(120 / scale))
            bar_width = bar_mm * scale
            x = left + 545 - bar_width
            y = top + 334
            svg.append(f'<path d="M{x:.2f} {y-4} v8 m0 -4 H{left+545} m0 -4 v8" fill="none" stroke="#304b5e"/>')
            svg.append(f'<text x="{x:.2f}" y="{y-8}" font-size="11" fill="#304b5e">{bar_mm:g} mm</text>')
    extents = [max(axis) - min(axis) for axis in zip(*all_points)]
    svg.append(f'<text x="28" y="859" font-size="15" fill="#183346">全局 E/N/U 包络 {extents[0]:.1f} / {extents[1]:.1f} / {extents[2]:.1f} mm · 分支 {len(branches)} · 图纸状态 审核</text>')
    svg.append('<text x="28" y="882" font-size="13" fill="#304b5e">管件序号、绝对坐标、端口、规格与构造条件见配套条件表</text></svg>')
    result = '\n'.join(svg)
    ElementTree.fromstring(result)
    return result


def check_model(model, reference):
    """将保存时返回的数据与另一个会话的读回对照，原生诊断原样保留。"""
    actual = model['branches']
    expected = reference.get('branches') if reference else None
    if not reference or set(reference) == {'pipe'}:
        return '已独立读取数据库，未提供保存时的几何快照'
    if expected is None and reference and 'start_mm' in reference:
        expected = [{'name': reference['branch'], 'start_mm': reference['start_mm'],
                     'end_mm': reference['end_mm'], 'components': []}]
    actual_by_name = {branch['name']: branch for branch in actual}
    if set(actual_by_name) != {branch['name'] for branch in expected}:
        return '分支名称或数量与保存结果不同'
    for branch in expected:
        row = actual_by_name[branch['name']]
        for key in ('start_mm', 'end_mm'):
            if key in branch and dist(branch[key], row[key]) > 0.1:
                return f'分支 {row["name"]} 的端点与保存结果不符'
        for key in ('hposition', 'tposition', 'href', 'tref', 'hdirection', 'tdirection', 'hbore', 'tbore', 'pspec'):
            if key in branch and branch[key] != row[key]:
                return f'分支 {row["name"]} 的 {key} 与保存结果不符'
    expected_parts = reference.get('components')
    if expected_parts is None:
        expected_parts = [part for branch in expected for part in branch.get('components', [])]
    actual_parts = {part['ref']: part for branch in actual for part in branch['components']}
    if set(actual_parts) != {part['ref'] for part in expected_parts}:
        return '管件引用或数量与保存结果不同'
    for part in expected_parts:
        row = actual_parts[part['ref']]
        spec = part.get('catalogue_item', part.get('spref'))
        if row['type'] != part['type'] or row.get('spref') != spec:
            return f'管件 {row["name"]} 的类型或目录规格与保存结果不符'
        if 'position_mm' in part and dist(row['position_mm'], part['position_mm']) > 0.1:
            return f'管件 {row["name"]} 的位置与保存结果不符'
        if 'position' in part and row['position'] != part['position']:
            return f'管件 {row["name"]} 的位置与保存结果不符'
    return '分支端点、管件位置与目录规格回读匹配'


def dump_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def review_piping_rules(model, minimum_mm):
    """基于实际管段与管件类型生成规则结果和人工复核条目。"""
    measured = []
    check_notes = []
    groups = {
        ('VALV', 'INST'): '核对流向、止回/调节功能和执行机构、阀杆或取压口的朝向与检修空间。',
        ('FLAN', 'GASK', 'FBLI'): '核对法兰压力等级、密封面、垫片和紧固件组合及螺栓装拆空间。',
        ('REDU',): '核对大小端及同心/偏心形式，偏心异径管还需核对平顶或平底方向。',
        ('TEE', 'CROS', 'OLET', 'PTAP'): '核对实际支口的通径、方向和分支回指，预留焊接及安装空间。',
        ('BEND', 'ELBO'): '核对弯头角度、弯曲半径与制造形式，区分目录弯头、弯制管和多节斜接弯管。',
        ('ATTA',): '核对附着点所对应的实际支吊架及其约束、方向、刚度和间隙。',
    }
    for i, branch in enumerate(model['branches'], 1):
        for label, element in [(f'B{i} 头端', branch)] + [
            (f'B{i}.{j} {p["type"]} 后', p) for j, p in enumerate(branch['components'], 1)
        ]:
            match = re.fullmatch(rf'({e3d.NUM}(?:[Ee][+-]?\d+)?)\s*mm', element.get('mcp_report_straight', ''))
            if match and float(match[1]) > 0:
                measured.append({'location': label, 'length_mm': float(match[1])})
        for kinds, text in groups.items():
            indices = [f'B{i}.{j}' for j, p in enumerate(branch['components'], 1) if p['type'] in kinds]
            if indices:
                check_notes.append(f'管件 {", ".join(indices)}。{text}')
        if branch.get('ispec', 'Nulref') not in ('Nulref', 'unset'):
            check_notes.append(f'B{i} 使用保温等级 {branch["ispec"]}。按实际工况温度和管径核对保温厚度及外包络。')
        if branch.get('sloreference', 'Nulref') not in ('Nulref', 'unset'):
            check_notes.append(f'B{i} 有坡度参考。按设计坡度核对流向、高低点和排净条件。')
        if branch.get('temperature') in ('-100000degC', 'unset', None):
            check_notes.append(f'B{i} 未设置工况温度。请按设计工况补录后核对保温与应力输入。')
    shortest = min(measured, key=lambda item: item['length_mm'], default=None)
    text = '未读取到正长度的隐式直管段'
    if shortest:
        text = f'最短实际直管 {shortest["length_mm"]:.3f} mm（{shortest["location"]}）'
    if minimum_mm is not None:
        if shortest is None:
            result = '无可比较的正长度管段'
        else:
            result = '满足' if shortest['length_mm'] >= minimum_mm else '低于限值'
        text += f'，项目限值 {minimum_mm:g} mm，{result}'
        if shortest and shortest['length_mm'] < minimum_mm:
            check_notes.append('核对项目最小直管段长度及相关管件尺寸，调整后重新检查。')
    return {'minimum_straight_mm': minimum_mm, 'shortest': shortest, 'segments': measured,
            'summary': text, 'manual_review': check_notes}


def model_files(folder, model, inputs, tool, reference, notes, extra_conditions):
    parts = [(f'B{j}.{k}', part) for j, branch in enumerate(model['branches'], 1)
             for k, part in enumerate(branch['components'], 1)]
    comparison = check_model(model, reference)
    checks = []
    if not model['native_check_passed']:
        checks.append('处理 E3D 原生检查中的具体诊断，修正后复跑 CHECK。')
    if '不同' in comparison or '不符' in comparison:
        checks.append('复核独立回读差异，确认保存版本、分支和端点位置。')
    for j, branch in enumerate(model['branches'], 1):
        for side, label in [('h', '头'), ('t', '尾')]:
            if branch.get(side + 'connect') == 'OPEN' or 'EX8-BOUNDARIES' in branch.get(side + 'ref', ''):
                checks.append(f'B{j} 分支{label}端为开口或接口代理，核对实际接管及分析边界条件。')
    rules = review_piping_rules(model, inputs.get('min_straight_mm'))
    checks.extend(rules['manual_review'])
    checks.extend(notes)
    checks.extend(['对照原图核对管线走向、尺寸、规格、阀门位号、端口及标高。',
                   '以设备和管架为背景核对固定通过点、管底标高、保温/法兰外廓及与相邻管线的净距。另行运行碰撞检查。',
                   '用于应力分析前，确认材料、外径和壁厚、设计工况、支吊架与设备约束。示例库的压力零值需核实。'])
    status = '通过' if model['native_check_passed'] else '有诊断'
    conditions = {'tool': tool, 'submitted_arguments': inputs, 'unit': 'mm', 'axis_order': ['E', 'N', 'U']}
    conditions.update(extra_conditions)
    svg = drawing(model)
    (folder / '工程图.svg').write_text(svg, encoding='utf-8')
    (folder / '原生检查.txt').write_text(model['native_check'] + '\n', encoding='utf-8')
    dump_json(folder / '构造条件.json', conditions)
    dump_json(folder / '模型回读.json', model)
    dump_json(folder / '布管规则检查.json', rules)
    summary = [f'# {model["pipe"]} 检验报告', '', f'- 建模工具 `{tool}`',
               f'- E3D 原生数据一致性检查 **{status}**', f'- 独立回读 {comparison}',
               f'- 分支 {len(model["branches"])} 个，显式管件 {len(parts)} 个',
               f'- 原生诊断 {len(model["diagnostics"])} 条，检查数组 `{model["native_codes"]}`',
               f'- {rules["summary"]}',
               '', '## 原生诊断', '', *[f'- {line}' for line in model['diagnostics']],
               *(['未发现需处理的原生诊断。'] if model['native_check_passed'] else []),
               '', '## 待人工复核', '', *[f'- {line}' for line in checks],
               '', '[工程图和条件表](工程图.html) · [构造条件](构造条件.json) · [模型回读](模型回读.json) · [原生检查](原生检查.txt) · [布管规则](布管规则检查.json)']
    (folder / '检验报告.md').write_text('\n'.join(summary) + '\n', encoding='utf-8')

    def table(headers, rows):
        head = ''.join(f'<th>{escape(h)}</th>' for h in headers)
        body = ''.join('<tr>' + ''.join(f'<td>{escape(str(c))}</td>' for c in row) + '</tr>' for row in rows)
        return f'<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>'

    branches = model['branches']
    branch_table = table(['分支', 'E3D 名称', '头坐标 / 方向 / DN', '尾坐标 / 方向 / DN', '头尾连接', '管材 / 长度', '规格 / 温度 / 压力 / 保温 / 伴热'], [
        (f'B{j}', b['name'], f'{b["hposition"]} / {b["hdirection"]} / {b["hbore"]}',
         f'{b["tposition"]} / {b["tdirection"]} / {b["tbore"]}',
         f'{b["hconnect"]} {b["href"]} → {b["tconnect"]} {b["tref"]}',
         f'{b["hstube"]} / {b["tulength"]}', ' / '.join(b.get(k, '未读到') for k in
         ('pspec', 'temperature', 'pressure', 'ispec', 'tspec')))
        for j, b in enumerate(branches, 1)])
    part_table = table(['序号', '类型 / E3D 名称', '目录项', '原点', '入口 / 出口坐标', '口径 / 接口', '侧端口', '附加尺寸'], [
        (key, f'{p["type"]} {p["name"]}', p.get('spref', '—'), p['position'],
         f'{p.get("aposition", "—")} → {p.get("lposition", "—")}',
         f'{p.get("abore", "—")} {p.get("aconnect", "—")} → {p.get("lbore", "—")} {p.get("lconnect", "—")}',
         '；'.join(f'{name} {q["pposition"]} {q["ppbore"]} {q["ppconnect"]}' for name, q in p['side_ports'].items()),
         ' / '.join(f'{label} {p[key]}' for key, label in [('angle', '角度'), ('radius', '设定半径'),
                     ('ltlength', '下游管长'), ('ltwall', '下游管壁厚')] if key in p and p[key] not in ('0mm', 'unset')))
        for key, p in parts])
    html = f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>{escape(model['pipe'])} 工程图</title>
<style>body{{font:14px/1.55 "Microsoft YaHei",sans-serif;color:#183346;margin:24px auto;max-width:1250px;padding:0 16px}}
svg{{display:block;width:100%;height:auto}} table{{border-collapse:collapse;width:100%;margin:10px 0 24px}}
th,td{{text-align:left;border:1px solid #b8cbd5;padding:6px;vertical-align:top}} th{{background:#e9f1f5}} tr{{break-inside:avoid}}
pre{{white-space:pre-wrap;overflow-wrap:anywhere;background:#f1f6f9;padding:12px}}
@page{{size:A3 landscape;margin:12mm}} @media print{{body{{margin:0;padding:0;max-width:none}} svg{{max-height:245mm}} .detail{{break-before:page}}}}</style>
{svg}<main class="detail"><h1>构造条件与检验</h1><p>{escape(tool)} · E3D 原生检查 {status} · {escape(comparison)}</p>
<h2>调用条件</h2><pre>{escape(json.dumps(conditions, ensure_ascii=False, indent=2))}</pre>
<h2>分支条件与尺寸</h2>{branch_table}<h2>管件与端口</h2>{part_table}
<h2>原生检查记录</h2><p>{escape(rules['summary'])}</p><pre>{escape(model['native_check'])}</pre>
<h2>待人工复核</h2><ul>{''.join(f'<li>{escape(line)}</li>' for line in checks)}</ul>
<p><a href="检验报告.md">检验报告</a> · <a href="模型回读.json">完整回读属性</a></p></main></html>'''
    (folder / '工程图.html').write_text(html, encoding='utf-8')
    return {'model': model['pipe'], 'folder': str(folder), 'drawing': str(folder / '工程图.html'),
            'inspection': str(folder / '检验报告.md'), 'native_check_passed': model['native_check_passed'],
            'independent_readback': comparison}


def publish(pipes, tool, inputs, group=None, operation=None):
    """每次写入新版本，保留已有图纸；组任务额外提供逐条管线索引。"""
    destination = ROOT / (group or e3d.pipe_name(pipes[0]['pipe']).lstrip('/'))
    destination.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    folder = Path(mkdtemp(prefix=f'{stamp}-', dir=destination))
    references = []
    errors = []
    for item in pipes:
        pipe = e3d.pipe_name(item['pipe'])
        target = folder / pipe.lstrip('/') if group else folder
        target.mkdir(exist_ok=True)
        try:
            notes = []
            conditions = {}
            if group:
                notes = ['对照练习 8 原图复核。APS 样例与教程存在路由、接管和管件差异。']
                if item['source'] == '/250-B-5':
                    notes.append('塔端口沿用样例 C1101/N3，教程标注 C1101/N2。请核对实际接管。')
                if item['source'].startswith('/100-B-1'):
                    notes.append('核对两条泵口连接的分支归属，以及保留的排凝开口和外部接口。')
                data = operation.get('after', operation)
                branch_names = {b['name'] for b in item['branches']}
                conditions = {'reference_pipe': item['source'], 'tutorial': '练习 8，第 183–198 页',
                              'boundary_interfaces': [row for row in data.get('boundary_interfaces', [])
                                                      if row['cref'] in branch_names],
                              'removed_objects': [name for name in operation.get('removed_objects', [])
                                                  if name.startswith(pipe + '/')],
                              'catalogue_replacement': operation.get('catalogue_replacement') if item['source'] == '/40-B-10' else None}
            references.append(model_files(target, read_model(pipe), inputs, tool, item, notes, conditions))
        except (OSError, ValueError, KeyError, e3d.E3DError) as exc:
            errors.append({'model': pipe, 'error': str(exc)})
    manifest = {'group': group, 'tool': tool, 'arguments': inputs, 'report_folder': str(folder),
                'models': references, 'errors': errors, 'report_status': 'complete' if not errors else 'incomplete'}
    if operation is not None:
        dump_json(folder / '操作与检验.json', operation)
    if group:
        rows = '\n'.join(f'- `{r["model"]}` · [工程图]({r["model"].lstrip("/")}/工程图.html) · '
                         f'[检验报告]({r["model"].lstrip("/")}/检验报告.md) · '
                         f'原生检查 {"通过" if r["native_check_passed"] else "有诊断"}' for r in references)
        (folder / '总览.md').write_text(f'# {group} 工程图与检验索引\n\n{rows}\n\n'
                                      '[组级操作与检验](操作与检验.json) · [机器可读索引](索引.json)\n', encoding='utf-8')
        manifest['index'] = str(folder / '总览.md')
    dump_json(folder / '索引.json', manifest)
    return manifest


def after_save(function: Callable, *, tool=None, exercise=False):
    """保留 MCP 函数签名，在成功保存后开启独立会话生成报告。"""
    sig = signature(function)

    @wraps(function)
    def wrapped(*args, **kwargs):
        bound = sig.bind(*args, **kwargs)
        bound.apply_defaults()
        result = function(*args, **kwargs)
        if bound.arguments['dry_run']:
            return result
        inputs = json.loads(json.dumps(bound.arguments, default=lambda value: value.model_dump(mode='json')))
        operation = result if exercise else None
        try:
            models = result.get('after', result)['models'] if exercise else [result]
            report = publish(models, tool or function.__name__, inputs,
                             '练习8' if exercise else None, operation)
        except (OSError, ValueError, KeyError, e3d.E3DError) as exc:
            report = {'report_status': 'incomplete', 'error': str(exc), 'model_saved': True,
                      'recovery_tool': 'e3d_generate_model_report'}
        return result | {'report': report}

    return wrapped
