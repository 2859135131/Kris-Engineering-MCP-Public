"""完整管系工程图、条件来源、缺项以及原生证据报告。"""

from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime
import hashlib
from html import escape
import json
import math
from pathlib import Path
import re

import adapter
import job_store
import input_modules
import component_representation
import cii_v2
from network_checks import check_model
from reporting import decode_text, PSI_PER_MPA

PALETTE = ['#1769aa','#b44c2e','#23825d','#8c54a2','#b8891a','#267e8e','#b64273','#5c6f22','#6953b8','#454f67']
ZOOM_SCRIPT = '''<script>
const box=document.querySelector('.drawing'),svg=box.querySelector('svg');let scale=1,drag=null;
function zoom(value){scale=Math.max(1,Math.min(8,value));svg.style.width=(100*scale)+'%';document.querySelector('#zoomvalue').textContent=Math.round(100*scale)+'%';}
document.querySelector('#zoomin').onclick=()=>zoom(scale*1.4);
document.querySelector('#zoomout').onclick=()=>zoom(scale/1.4);
document.querySelector('#zoomreset').onclick=()=>{zoom(1);box.scrollTo(0,0);};
box.addEventListener('wheel',event=>{if(event.ctrlKey){event.preventDefault();zoom(scale*(event.deltaY<0?1.15:1/1.15));}},{passive:false});
box.addEventListener('pointerdown',event=>{if(event.button===0){drag=[event.clientX,event.clientY,box.scrollLeft,box.scrollTop];box.setPointerCapture(event.pointerId);}});
box.addEventListener('pointermove',event=>{if(drag){box.scrollLeft=drag[2]-(event.clientX-drag[0]);box.scrollTop=drag[3]-(event.clientY-drag[1]);}});
box.addEventListener('pointerup',()=>drag=null);box.addEventListener('pointercancel',()=>drag=null);
</script>'''
FIELD_LABELS = {'temperature_c':'运行温度℃', 'ambient_c':'安装温度℃','pressure_mpa':'表压MPa',
 'elastic_modulus_mpa':'弹性模量MPa','poisson_ratio':'泊松比','pipe_density_kg_m3':'管材密度kg/m³',
 'fluid_density_kg_m3':'介质密度kg/m³','material_description':'材料说明','material_id':'材料库编号',
 'code_id':'规范编号','allowable_mpa':'许用应力MPa','yield_mpa':'屈服强度MPa',
 'insulation_mm':'保温厚度mm','insulation_density_kg_m3':'保温密度kg/m³','corrosion_mm':'腐蚀裕量mm',
 'mill_tolerance_percent':'负壁厚公差%','thermal_expansion_per_c':'独立膨胀系数/℃（未覆盖库曲线）'}


def _dump(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def drawing(model, pipe=None, stage='源数据输入核对图'):
    """三个真实中心线投影；弯头交点线为应力输入示意，几何细节由卡片定义。"""
    elements = [e for e in model['elements'] if pipe is None or e['pipe'] == pipe]
    ids = {e[k] for e in elements for k in ('n1','n2')}
    nodes = {n['id']: n['xyz_mm'] for n in model['nodes'] if n['id'] in ids}
    all_names = sorted({e['pipe'] for e in model['elements']})
    names = sorted({e['pipe'] for e in elements})
    colors = dict(zip(all_names, (PALETTE[i % len(PALETTE)] for i in range(len(all_names)))))
    out = ['<svg xmlns="http://www.w3.org/2000/svg" width="1440" height="740" viewBox="0 0 1440 740">',
           '<rect width="1440" height="740" fill="#f8fafc"/><g font-family="Microsoft YaHei,Arial" fill="#17243a">',
           f'<text x="28" y="34" font-size="21">{escape(pipe or model["name"])} · {escape(stage)} · mm</text>']
    for panel, (a,b,label) in enumerate(((0,1,'XY 正视'),(2,1,'ZY 侧视'),(0,2,'XZ 俯视'))):
        x, y, width, height = 25 + panel*475, 85, 440, 430
        lo = [min(p[j] for p in nodes.values()) for j in (a,b)]
        hi = [max(p[j] for p in nodes.values()) for j in (a,b)]
        scale = min((width-65)/max(hi[0]-lo[0],1),(height-65)/max(hi[1]-lo[1],1))
        def point(node):
            p=nodes[node]
            return x+width/2+(p[a]-(lo[0]+hi[0])/2)*scale, y+height/2-(p[b]-(lo[1]+hi[1])/2)*scale
        out += [f'<text x="{x}" y="{y-17}" font-size="17">{label}</text>',
                f'<rect x="{x}" y="{y}" width="{width}" height="{height}" fill="white" stroke="#ccd6e2"/>']
        for e in elements:
            x1,y1=point(e['n1']);x2,y2=point(e['n2'])
            line_width=4 if e['kind']=='rigid' else 2
            tooltip=f"{e['source']} · {e['kind']} · {e['n1']}→{e['n2']} · OD {e['diameter_mm']:g} / t {e['thickness_mm']:g}"
            if e['kind']=='rigid':
                label=component_representation.SOURCE_TYPE_NAMES.get(e.get('source_type'),e.get('source_type','刚性件'))
                graphic,_=cii_v2._rigid_type(e)
                tooltip+=f" · 源类别 {label} · 图形 {cii_v2.RIGID_TYPE_NAMES[graphic]} · 本体重 {e.get('weight_kg',0):g}kg · {e.get('weight_state','待查')}"
                identity=e.get('native_identity') or {}
                if identity:tooltip+=f" · {identity.get('raw',{}).get('skey')} · {identity.get('raw',{}).get('description')}"
            out.append(f'<path d="M{x1:.2f},{y1:.2f}L{x2:.2f},{y2:.2f}" stroke="{colors[e["pipe"]]}" stroke-width="{line_width}"><title>{escape(tooltip)}</title></path>')
            if e['kind']=='bend':
                out.append(f'<circle cx="{x2:.2f}" cy="{y2:.2f}" r="3" fill="white" stroke="{colors[e["pipe"]]}"><title>弯头交点，R={e["bend_radius_mm"]:g}mm</title></circle>')
        for tee in model['tees']:
            if tee['node'] in nodes:
                px,py=point(tee['node']);out.append(f'<circle cx="{px:.2f}" cy="{py:.2f}" r="4" fill="#c67c00"><title>支接 {tee["node"]} / 类型{tee["type"]}</title></circle>')
        for r in model['restraints']:
            if r['node'] in nodes:
                px,py=point(r['node'])
                out.append(f'<rect x="{px-4:.2f}" y="{py-4:.2f}" width="8" height="8" fill="#d33b36"><title>{r["type"]}节点{r["node"]} · {escape(str(r.get("reason","显式条件")))}</title></rect>')
        degree=Counter(n for e in elements for n in (e['n1'],e['n2']))
        labels=[]
        for node,count in degree.items():
            if count==1:
                px,py=point(node)
                # 错开投影重合的端点编号，用细引线保留节点对应关系。
                label_width=len(str(node))*6+3
                for offset in (-5,10,-20,25,-35,40,-50,55):
                    tx=min(x+width-label_width-2,max(x+2,px+5));ty=min(y+height-3,max(y+12,py+offset))
                    rect=(tx,ty-10,tx+label_width,ty+2)
                    if not any(rect[0]<r[2]+2 and rect[2]+2>r[0] and rect[1]<r[3]+1 and rect[3]+1>r[1] for r in labels):break
                labels.append(rect)
                if abs(ty-py)>8:out.append(f'<path d="M{px:.2f},{py:.2f}L{tx:.2f},{ty-3:.2f}" fill="none" stroke="#93a1b2" stroke-width="0.6"/>')
                out.append(f'<text x="{tx:.2f}" y="{ty:.2f}" font-size="10">{node}</text>')
        out.append(f'<text x="{x+10}" y="{y+height+22}" font-size="11">范围 {lo[0]:g}…{hi[0]:g} × {lo[1]:g}…{hi[1]:g} mm</text>')
    for i,name in enumerate(names):
        row,col=divmod(i,5);xx=30+col*282;yy=590+row*30
        out += [f'<path d="M{xx},{yy}h20" stroke="{colors[name]}" stroke-width="4"/>',
                f'<text x="{xx+26}" y="{yy+5}" font-size="12">{escape(name)}</text>']
    out += ['<text x="28" y="690" font-size="13">红方块=约束（默认值见条件表）；黄点=三通/支接；粗线=刚性件。X=东，Y=上，Z=负北。</text>',
            '<text x="28" y="718" font-size="13">弯头显示切线交点示意；半径、异径尺寸、全部节点坐标和工况见本报告的数据表。试算假设未审签。</text></g></svg>']
    return ''.join(out)


def _table(headers, rows):
    return '<table><thead><tr>'+''.join(f'<th>{escape(str(h))}</th>' for h in headers)+'</tr></thead><tbody>'+''.join('<tr>'+''.join(f'<td>{escape(str(c))}</td>' for c in row)+'</tr>' for row in rows)+'</tbody></table>'


def write_network_report(job):
    payload = json.loads((job/'cards.json').read_text(encoding='utf-8'))
    if payload.get('document_input') is True:
        from document_workflow import write_document_report
        return write_document_report(job)
    model = payload['source_model']
    static_check=check_model(model,payload['conditions'],payload['restraints'])
    group = re.sub(r'[<>:"/\\|?*]', '_', model['name'])
    task=job_store.identify_task(job)
    report_base=Path(task['task_job'])/'report'/task['revision'] if task else adapter.ROOT/'report'/group/job.name
    folder = report_base/datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    folder.mkdir(parents=True)
    results = json.loads((job/'results.json').read_text(encoding='utf-8')) if (job/'results.json').exists() else {}
    native_state = json.loads((job/'native-import.json').read_text(encoding='utf-8')) if (job/'native-import.json').exists() else {}
    process_state = json.loads((job/'analysis-process.json').read_text(encoding='utf-8')) if (job/'analysis-process.json').exists() else {}
    geometry = json.loads((job/'native-geometry.json').read_text(encoding='utf-8')) if (job/'native-geometry.json').exists() else {}
    rigid_check = json.loads((job/'native-rigids.json').read_text(encoding='utf-8')) if (job/'native-rigids.json').exists() else {}
    names_check = json.loads((job/'native-names.json').read_text(encoding='utf-8')) if (job/'native-names.json').exists() else {}
    modules = input_modules.list_modules()
    component_audit = component_representation.audit_by_source(payload, rigid_check)
    visual = json.loads((job/'visual-verification.json').read_text(encoding='utf-8')) if (job/'visual-verification.json').exists() else {}
    superseded=json.loads((job/'superseded.json').read_text(encoding='utf-8')) if (job/'superseded.json').exists() else None
    replacement_notice=('<p class="notice">此版本已停用：'+escape(str(superseded.get('reason','已由新模型替代')))+'。修正版任务：'+escape(str(superseded.get('replacement_job','')))+ '</p>') if superseded else ''
    native_positions={n['id']:n['xyz_mm'] for n in geometry.get('native_nodes',[])}
    native_display=None
    # 只有来源映射可对应、全部源节点均回读时才画原生图，不能复制源图冒充原生回读。
    native_elements=geometry.get('native_elements',[])
    if len(native_elements)==len(model['elements']) and {n['id'] for n in model['nodes']}==set(native_positions):
        if all((a['n1'],a['n2'])==(b['n1'],b['n2']) for a,b in zip(model['elements'],native_elements)):
            native_display=deepcopy(model)
            native_display['nodes']=[{'id':n['id'],'xyz_mm':native_positions[n['id']]} for n in model['nodes']]
            for original,actual in zip(native_display['elements'],native_elements):original.update(actual)
    pipe_names=sorted({e['pipe'] for e in model['elements']})
    _dump(folder/'输入条件与来源.json',payload)
    _dump(folder/'原生证据.json',{'import':native_state,'analysis_process':process_state,'results':results})
    _dump(folder/'缺项清单.json', {'conditions':payload['missing_conditions'],'geometry_and_boundaries':model['missing_fields'],'warnings':model['warnings']})
    _dump(folder/'静态检验.json', static_check)
    _dump(folder/'原生几何核验.json', geometry)
    _dump(folder/'输入模块目录.json', modules)
    _dump(folder/'刚性件原生核验.json', rigid_check)
    _dump(folder/'管件身份与重量核对.json', component_audit)
    _dump(folder/'原生元件名称核验.json', names_check)
    _dump(folder/'原生显示核验.json', visual)
    links=[]
    style='body{font:14px/1.65 "Microsoft YaHei",Arial;color:#17243a;max-width:1500px;margin:25px auto;padding:0 18px}table{border-collapse:collapse;width:100%;margin:14px 0}th,td{border:1px solid #cbd5e1;padding:7px;text-align:left;vertical-align:top}th{background:#edf3f9}.notice{border-left:5px solid #d87920;background:#fff4e5;padding:12px}.drawing{overflow:auto;border:1px solid #cbd5e1;max-height:750px;cursor:grab;touch-action:none}.drawing svg{width:100%;height:auto;display:block;max-width:none}button{padding:5px 15px;margin:0 5px 12px 0}pre{white-space:pre-wrap;word-break:break-all;background:#f1f5f9;padding:14px}a{color:#1769aa}'
    for pipe in [None]+pipe_names:
        safe_name = (re.sub(r'[<>:"/\\|?*]', '_', pipe).strip('._') or 'model') if pipe else None
        target=folder if pipe is None else folder/safe_name
        target.mkdir(exist_ok=True)
        (target/'工程图.svg').write_text(drawing(model,pipe),encoding='utf-8')
        native_drawing='<p>尚无可画出的完整原生几何回读；源图不能作为CAESAR实际模型的证据。</p>'
        if native_display:
            (target/'原生回读工程图.svg').write_text(drawing(native_display,pipe,'CAESAR原生回读工程图'),encoding='utf-8')
            native_drawing='<p><a href="原生回读工程图.svg">打开原生回读工程图</a>；此图来自C2/_A实际坐标。</p><img style="width:100%" src="原生回读工程图.svg" alt="原生输入实际坐标三投影"/>'
        selected=[e for e in model['elements'] if pipe is None or e['pipe']==pipe]
        selected_sources={e['source'] for e in selected}
        component_rows=[]
        for c in component_audit['sources']:
            if c['source'] not in selected_sources:continue
            identity=c.get('native_classification',{})
            component_rows.append([c['source'],c['source_type_name']+' / '+str(identity.get('subtype') or identity.get('display_kind') or '未读取IDF'),
                str(identity.get('raw_skey') or '')+' / '+str(identity.get('raw_description') or ''),
                ', '.join(cii_v2.RIGID_TYPE_NAMES[t] for t in c['requested_graphic_types']),c['source_total_weight_kg'],
                str(c['weight_source'])+' / '+str(c['weight_state']),c['construction_element'],
                c['native_observation']['match_verified']])
        scopes=[(name,p) for name,p in payload['conditions'].items() if pipe is None or any(e['pipe']==pipe and e['branch']==name for e in selected)]
        condition_rows=[]
        for name,p in scopes:
            for field,record in p['provenance'].items():
                condition_rows.append([name,FIELD_LABELS.get(field,field),record['value'],record['source'],record.get('raw'),
                                       '缺失/未确认，采用假设' if record['missing'] else '源属性/显式输入',record['reason']])
        node_ids={e[k] for e in selected for k in ('n1','n2')}
        restraints=[r for r in payload['restraints'] if r['node'] in node_ids]
        geometry_rows=[[e['id'],e['n1'],e['n2'],e['kind'],e['source'],e['diameter_mm'],e['thickness_mm'],
                        round(math.hypot(e['dx'],e['dy'],e['dz']),3),e.get('bend_radius_mm',''),e.get('second_diameter_mm',''),e.get('second_thickness_mm',''),e.get('weight_kg','')]
                       for e in selected]
        mapped=[m for m in model['mapping'] if pipe is None or any(m.get('source')==c.get('name') for p in model['source_model']['pipes'] if p['pipe']==pipe for b in p['branches'] for c in b['components'])]
        _dump(target/'模型数据.json',{'elements':selected,'nodes':[n for n in model['nodes'] if n['id'] in node_ids],'mapping':mapped,'restraints':restraints})
        result_block='<p class="notice">未取得本任务的原生应力输出；当前没有可报告的应力合格结论。</p>'
        analysis=results.get('analysis')
        verification_notes=[*results.get('pending',[]),*(str(e) for e in results.get('errors',[]))]
        verification_block='<p class="notice">'+('本次计划分析已取得并通过当前自动核对；工程审查仍未完成。' if results.get('analysis_complete') else '本次分析未完成完整核验。')+'</p>'
        if verification_notes:verification_block+='<ul>'+''.join('<li>'+escape(note)+'</li>' for note in verification_notes)+'</ul>'
        if analysis:
            stresses=[s for s in analysis['stresses'] if s['node'] in node_ids]
            result_block='<p>下列为原生文件的解析值；其核验状态及缺项见上方提示。</p>'+_table(['工况','节点','规范应力MPa','许用MPa','比值%'],[[s['case'],s['node'],s['code_stress_mpa'],s['allowable_mpa'],s['ratio_percent']] for s in stresses])
            result_block+='<h3>位移与约束荷载</h3>'+_table(['工况','节点','位移XYZ mm','转角XYZ deg'],[[s['case'],s['node'],s['translation_mm'],s['rotation_deg']] for s in analysis['displacements'] if s['node'] in node_ids])
            result_block+=_table(['工况','节点','管道对约束荷载XYZ N','力矩XYZ N·m'],[[s['case'],s['node'],s['force_n'],s['moment_nm']] for s in analysis['reactions'] if s['node'] in node_ids])
        html=f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>{escape(pipe or model['name'])} 应力输入检验</title><style>{style}</style>
<h1>{escape(pipe or model['name'])} · CAESAR应力输入检验</h1>
{replacement_notice}
<p>任务 {escape(job.name)} · {len(selected)}个应力单元 · 来源SHA256 {payload['sha256']}</p>
<div class="notice">试算模型：缺少真实工程条件的字段均已标明。原生导入状态：{escape(str(native_state.get('status','尚未导入')))}；求解状态：{escape(str(process_state.get('status','未运行')))}。当前不可作工程审签依据。</div>
<h2>工程核对图</h2><p>悬停线段查看源管件及截面；放大后可拖动查看。Ctrl+滚轮可缩放，也可<a href="工程图.svg">单独打开SVG</a>。</p><button id="zoomin">放大</button><button id="zoomout">缩小</button><button id="zoomreset">复位</button><output id="zoomvalue">100%</output><div class="drawing" aria-label="管系三投影">{drawing(model,pipe)}</div>
<h2>整组自动静态检验</h2><p>仅检验输入结构、连接与尺寸；不替代CAESAR原生错误检查、约束稳定性分析和应力求解。</p>{_table(['检查','状态','说明'],[[r['name'],r['status'],r['detail']] for r in static_check['checks']])}{_table(['级别','来源','问题'],[[r['severity'],r['source'],r['detail']] for r in static_check['issues']])}
<h2>CAESAR原生几何回读核验</h2><p class="notice">几何核验一致：{geometry.get('verified',False)}。{escape(str(geometry.get('reason','')))} 全局COORDS输入使用ft，管段增量使用in；此表和图统一换算为mm。该核验不代表温压、材料、SIF、约束和应力求解已经通过。</p><pre>{escape(json.dumps(adapter.geometry_summary(geometry),ensure_ascii=False,indent=2))}</pre>{native_drawing}
<h2>运行条件、数据来源与缺项</h2>{_table(['分支','条件','采用值','来源','上游原文','状态','说明'],condition_rows)}
<h2>约束及其假设</h2>{_table(['节点','类型','来源','是否假设','说明'],[[r['node'],r['type'],r.get('source'),r.get('assumed'),r.get('reason')] for r in restraints])}
<p>未提供完整支吊架和设备接管资料时，默认固定的几何接口仍属于待确认假设。各分支运行/安装温度及其来源以上表为准；热膨胀由原生材料库曲线处理，独立输入膨胀系数没有覆盖库曲线。</p>
<h2>管件与截面映射</h2>{_table(['单元','起点','终点','类别','源管件','外径mm','壁厚mm','空间长度mm','弯头Rmm','异径第二ODmm','异径第二壁厚mm','刚性重量kg'],geometry_rows)}
<h2>四类管件的身份、图形与重量</h2><p>源类别和原生图形分开核对：INST中的CVFL控制阀按原生IDF证据使用阀门图形，OP孔板保留源仪表身份；垫片和通用仪表没有独立rigid_type图形。原生名称加VALVE/FLANGE/GASKET/CONTROL_VALVE/ORIFICE_PLATE标识，源名称完整保留。以下重量仅指本体；目录试算正重量仍属于未确认条件。</p>{_table(['源管件','源类别 / 原生身份','SKEY / 原生说明','请求原生图形','源本体总重kg','重量来源 / 状态','零重构造段','原生卡片匹配'],component_rows)}<p><a href="{'../' if pipe else ''}管件身份与重量核对.json">逐源及拆分单元的完整核对记录</a></p>
<h2>绿色刚性段与类型核验</h2><p>绿色是原生刚性件的一种显示颜色，颜色本身不能证明断管。缺失真实重量仍取0kg并列缺项；零重或空重在原生中属于构造刚性件，不附加介质、保温、护层和耐火内衬重量。图形类型匹配不代表本体重量已确认，不能用微小假重量改善外观。原生转换器可能把请求0归一化为空，原文和归一语义分别保留。</p><p><a href="{'../' if pipe else ''}刚性件原生核验.json">刚性件原生核验记录</a></p><pre>{escape(json.dumps({'verified':rigid_check.get('verified',False),'counts':rigid_check.get('counts',{}),'note':rigid_check.get('note','尚未取得刚性辅助卡原生回读证据。')},ensure_ascii=False,indent=2))}</pre>
<h2>实际图形核验</h2><p>显示XML只配置本机已验证的Shaded Mode=10、三通和法兰可见性，不改应力输入。界面实测证据与设置文件分开记录；没有实测记录时不能称四类外观已验证。</p><pre>{escape(json.dumps(visual or {'native_view_observed':False,'note':'尚无当前修订的GUI核验记录。'},ensure_ascii=False,indent=2))}</pre>
<h2>原生元件名称存储核验</h2><p>按2019原生_A中的UID精确关联只读SQLite元件表，核对实际名称与请求名称。此项不代表实体图形已显示或刚度/应力已合格。</p><pre>{escape(json.dumps(adapter.names_summary(names_check),ensure_ascii=False,indent=2))}</pre><p><a href="{'../' if pipe else ''}原生元件名称核验.json">逐元件UID与名称核验记录</a></p>
<h2>输入面板模块覆盖</h2><p>下列是MCP字段目录，列出模块不等于该模块全部字段已经原生适配。具体可写性、单位和限制见<a href="{'../' if pipe else ''}输入模块目录.json">完整字段目录</a>；未实现字段会拒绝写入，温压、许用和材料尚不能因几何核验通过而视为已回读。</p>{_table(['模块','原生卡片','写入范围状态'],[[m['label'],m['native_card'],m['write_status']] for m in modules['modules']])}
<h2>全部节点绝对坐标与原生回读</h2>{_table(['节点','源X东mm','源Y上mm','源Z负北mm','原生Xmm','原生Ymm','原生Zmm'],[[n['id'],*n['xyz_mm'],*native_positions.get(n['id'],['未回读']*3)] for n in model['nodes'] if n['id'] in node_ids])}
<h2>计划荷载组合</h2><p>{escape(str(payload.get('load_cases_to_run', [])))}。这是待后端执行并回读验证的计划，生成卡片不代表这些工况已经求解。</p>
<h2>原生分析结果</h2>{verification_block}{result_block}
<h2>必须人工检查的问题</h2><ul><li>真实外径和材质等级、温度对应的许用值及材料库曲线；默认碳钢不代表已经识别项目材料。</li>
<li>缺失管件重量默认0kg；零重量构造刚性段不附加介质、保温、护层和耐火内衬重量。目录试算重量有出处但仍需用项目或厂家资料确认。</li>
<li>设备代理的固定边界、支吊架位置与形式、间隙、摩擦、接管允许荷载。</li>
<li>焊制三通/支管座类型、PIPCA表面接管柔性及SIF；250-B-5三通端口与支管参照的几何疑点。</li>
<li>E3D压力0Pa是否为未设置工况的占位值；本次按明确源值保留，不能自动等同真实零工作压力。</li>
<li>原生0值可能触发继承或默认语义；尤其在不同分支混用零/非零压力时，须逐单元核对NTXT，不能只看已生成的卡片。</li>
<li>完整原生错误检查、警告、热工况和荷载组合；生成CII/C2不等于计算通过。</li></ul>
<details><summary>全部原生检查与连接警告</summary><pre>{escape(json.dumps({'geometry_warnings':model['warnings'],'card_mapping':payload['card_mapping'],'results':results},ensure_ascii=False,indent=2))}</pre></details>{ZOOM_SCRIPT}</html>'''
        filename='report.html' if pipe is None else '检验报告.html'
        (target/filename).write_text(html,encoding='utf-8')
        (target/'检验报告.md').write_text(f'# {pipe or model["name"]} 检验报告\n\n- 应力单元：{len(selected)}\n- 原生导入：{native_state.get("status","尚未导入")}\n- 求解：{process_state.get("status","未运行")}\n- 工程可用：否\n- 完整图纸、条件来源、缺项与实际结果见 [{filename}]({filename})\n',encoding='utf-8')
        if pipe:
            links.append({'model':pipe,'folder':safe_name,'report':str(target/filename),'elements':len(selected)})
    _dump(folder/'索引.json',{'group':model['name'],'job':str(job),'models':links,'summary':str(folder/'report.html'),'ready_for_engineering_use':False})
    (folder/'模型索引.html').write_text('<!doctype html><meta charset="utf-8"><title>模型索引</title><h1>'+escape(model['name'])+'各管线报告</h1><ul>'+''.join(f'<li><a href="{escape(r["folder"])}/检验报告.html">{escape(r["model"])}</a> · {r["elements"]}单元</li>' for r in links)+'</ul><a href="report.html">总报告</a>',encoding='utf-8')
    from report_rules import after_html_report
    after_html_report(job, folder/'report.html')
    job_store.record_report(job, str(folder/'report.html'))
    return str(folder/'report.html')


def read_network_echo(path,payload):
    text=decode_text(path)
    unit_lines=[line for line in text.splitlines() if line.startswith('UN06')]
    if 'VERS      11.' not in text or not unit_lines or unit_lines[0].split()[1:4]!=['in.','F','ENGLISH']:
        raise ValueError('当前回显读取仅适配11版英制NTXT。')
    actual=[]
    inherited={}
    for line in text.splitlines():
        if line[:4]=='ELMT':actual.append({})
        if line[:2]=='EL' and actual:
            tag=line[:4]
            cells=[float(v) if (v:=line[i:i+10].strip()) else None for i in range(9,89,10)]
            # 2019 NTXT为差量回显：尺寸/温压等空白沿用上一单元，XYZ增量空白才为0。
            # 显式0必须保留，不能通过 truthiness 回退到上一非零值。
            previous=inherited.get(tag,[None]*8)
            values=[]
            for index,value in enumerate(cells):
                carries=(tag=='ELMT' and index>=5) or tag in ('EL01','EL02','EL03','EL04','EL05','EL06','EL07')
                values.append((previous[index] if carries else 0.) if value is None else value)
            inherited[tag]=values
            actual[-1][tag]=values
    if not all(v is None or math.isfinite(v) for a in actual for values in a.values() for v in values):
        raise ValueError('原生回显含非有限值。')
    elements=payload['source_model']['elements']
    if len(actual)!=len(elements):
        raise ValueError(f'原生回显{len(actual)}单元与本任务{len(elements)}不符，不能混用其他任务结果。')
    checks=[]
    for e,a in zip(elements,actual):
        c=payload['conditions'][e['branch']]['cards']; basic=a['ELMT']
        if any(basic[i] is None for i in (0,1,5,6)) or any(a.get('EL03',[None]*8)[i] is None for i in (0,3)):
            raise ValueError('原生差量回显首值缺失，不能将未知尺寸或温压填为0。')
        fields=[('N1',e['n1'],basic[0],0),('N2',e['n2'],basic[1],0),
                ('DXmm',e['dx'],basic[2]*25.4,.03),('DYmm',e['dy'],basic[3]*25.4,.03),('DZmm',e['dz'],basic[4]*25.4,.03),
                ('ODmm',e['diameter_mm'],basic[5]*25.4,.003),('THKmm',e['thickness_mm'],basic[6]*25.4,.003),
                ('T1℃',c['temperature_c'],(a['EL03'][0]-32)/1.8,.002),('P1MPa',c['pressure_mpa'],a['EL03'][3]/PSI_PER_MPA,.00002)]
        for field,request,value,tol in fields:
            checks.append({'element':e['id'],'pipe':e['pipe'],'field':field,'requested':request,'actual':value,'matches':abs(request-value)<=tol})
    return {'checks':checks,'mapped_fields_match':all(c['matches'] for c in checks),
            'all_conditions_verified':False,'note':'本次核对几何/截面/温压；弯头/SIF/材料/约束及零值继承语义仍须核对原生完整输入。',
            'sha256':hashlib.sha256(path.read_bytes()).hexdigest()}


def parse_network_output(path):
    """扩展读取原生多工况制表符报告；每张表须独立声明工况和单位。"""
    from compare_rkr_results import normalize_case_identity
    text=decode_text(path)
    if 'CAESAR II 2019' not in text or 'lb./sq.in.' not in text:
        raise ValueError('未匹配2019英制原生输出。')
    section=case=None; stress_units=False; stresses=[]; displacements=[]; reactions=[]
    for line in text.splitlines():
        if 'REPORT:' in line:section=case=None; stress_units=False
        if line.strip().startswith('CASE'):
            key=normalize_case_identity(line.strip())
            if key[1] not in {'SUS','OPE','EXP','OCC','HYD','ALT-SUS','ALT-OCC'}:
                raise ValueError('未知或不完整的CASE工况。')
            case=f'CASE {key[0]} ({key[1]}) {key[2]}'
        if 'DX ' in line and 'DY ' in line:
            displacement_units=all(token in line for token in ('DX in.','DY in.','DZ in.','RX deg.','RY deg.','RZ deg.'))
            combined='FX lb.' in line or 'Load' in line
            if displacement_units:section='displacement'
            elif combined:section=None   # 荷载+位移混合表，不按单一位移表解析
            else:raise ValueError('位移表单位不是in./deg.。')
        elif ('SLP' in line or 'S B' in line) and ('比率 %' in line or 'Ratio' in line):section='stress'
        elif 'FX ' in line and 'FY ' in line:
            forces_ok=all(token in line for token in ('FX lb.','FY lb.','FZ lb.'))
            moments_ok=all(token in line for token in ('MX','MY','MZ'))
            # 三种报告表头都实测到过：标准表、合力变体（MX/合力矩）、单元端力表（MX 无单位）。
            # 力列必须声明 lb.；力矩列允许沿用表头单位，但显式写出非 ft.lb. 单位仍拒绝。
            foreign_moment=re.search(r'M[XYZ]\s+(?:N\.m|kN\.m|N\.mm|in\.lb\.|lb\.ft|kgf\.m|ft\.lb\b(?!\.))', line)
            if not (forces_ok and moments_ok) or foreign_moment:
                raise ValueError('荷载表单位不是lb./ft.lb.。')
            section='reaction'
        if section=='stress' and '\t' in line and line.count('lb./sq.in.')>=6:stress_units=True
        cells=line.strip().split('\t')
        try:values=[float(c.strip()) for c in cells if c.strip()]
        except ValueError:
            if section=='reaction' and len(cells)>=8 and 'TYPE=' in line:
                values=[float(c.strip()) for c in cells[:7]]
                if not all(math.isfinite(v) for v in values):raise ValueError('约束结果含非有限值。')
                if not case:raise ValueError('约束表没有明确工况。')
                if values[0]<=0 or not values[0].is_integer():raise ValueError('约束表节点必须为正整数。')
                reactions.append({'case':case,'node':int(values[0]),'force_n':[v*4.448221615 for v in values[1:4]],'moment_nm':[v*1.355817948 for v in values[4:7]],'sign_note':'保留原生管道对约束荷载符号。'})
            continue
        if not all(math.isfinite(v) for v in values):raise ValueError('原生结果含非有限值。')
        if section=='stress' and len(values)==12:
            if not case:raise ValueError('应力表没有明确工况。')
            if not stress_units:raise ValueError('应力表未声明lb./sq.in.单位。')
            if values[0]<=0 or not values[0].is_integer():raise ValueError('应力表节点必须为正整数。')
            stresses.append({'case':case,'node':int(values[0]),'code_stress_mpa':values[9]/PSI_PER_MPA,'allowable_mpa':values[10]/PSI_PER_MPA,'ratio_percent':values[11]})
        elif section=='displacement' and len(values)==7:
            if not case:raise ValueError('位移表没有明确工况。')
            if values[0]<=0 or not values[0].is_integer():raise ValueError('位移表节点必须为正整数。')
            displacements.append({'case':case,'node':int(values[0]),'translation_mm':[v*25.4 for v in values[1:4]],'rotation_deg':values[4:]})
    if not stresses:raise ValueError('没有识别到原生应力表；不能以文件存在判定计算完成。')
    return {'stresses':stresses,'displacements':displacements,'reactions':reactions,'cases':sorted({s['case'] for s in stresses}),
            'max_ratio_percent':max(s['ratio_percent'] for s in stresses),'engineering_ready':False,
            'source_sha256':hashlib.sha256(path.read_bytes()).hexdigest()}


def collect_network(job, out_path=None):
    from compare_rkr_results import normalize_case_identity
    import reporting
    path=adapter.job_path(job); payload=json.loads((path/'cards.json').read_text(encoding='utf-8'))
    if payload.get('schema')!='caesar-network/2':raise ValueError('不是复杂管系任务。')
    results={'job':str(path),'analysis':None,'native_input_readback':None,'ready_for_engineering_use':False,'analysis_complete':False,'errors':[],'pending':[]}
    native_geometry=adapter.check_native_geometry(str(path))
    results['native_geometry']=adapter.geometry_summary(native_geometry)
    if native_geometry.get('verified') is not True:
        results['pending'].append('原生几何（含全局坐标）尚未核验一致，不能以源数据示意图代替实际CAESAR模型。')
    native_rigids=adapter.check_native_rigids(str(path))
    results['native_rigids']=adapter.rigid_summary(native_rigids)
    if native_rigids.get('verified') is not True:
        results['pending'].append('原生刚性辅助卡片的指针、重量或图形类型尚未核验一致。')
    results['native_names']=adapter.names_summary(adapter.check_native_names(str(path)))
    if (path/'MODEL.NTXT').exists():
        try:results['native_input_readback']=read_network_echo(path/'MODEL.NTXT',payload)
        except (ValueError,KeyError,IndexError) as exc:results['errors'].append({'file':'MODEL.NTXT','error':str(exc)})
    output, output_source, external = reporting.resolve_output(path, out_path)
    results['analysis_output_source']=output_source
    results['external_output']=external
    if output:
        try:results['analysis']=parse_network_output(output)
        except (ValueError,KeyError,IndexError) as exc:results['errors'].append({'file':str(output),'error':str(exc)})
    echo=results['native_input_readback']; analysis=results['analysis']
    if not echo:results['pending'].append('缺少可核对的原生NTXT输入回显。')
    elif not echo['mapped_fields_match']:results['errors'].append({'file':'MODEL.NTXT','error':'原生回显与请求输入不一致。'})
    if analysis:
        allowed={n['id'] for n in payload['source_model']['nodes']}
        for bend in payload['card_mapping'].get('bend_additional_nodes',[]):
            allowed.update(n for n in (bend.get('midpoint_node'),bend.get('near_node')) if n is not None)
            allowed.update(p['node'] for p in bend.get('positions',[]))
        unknown={r['node'] for key in ('stresses','displacements','reactions') for r in analysis[key]}-allowed
        if unknown:
            results['errors'].append({'file':'MODEL.OUT','error':f'输出含非本模型节点：{sorted(unknown)}'})
            results['analysis']=analysis=None
        else:
            expected=[]
            for i, planned in enumerate(payload.get('load_cases_to_run',[]),1):
                try:
                    expected.append(normalize_case_identity(planned,index=i))
                except (ValueError,TypeError,OverflowError) as exc:
                    results['errors'].append({'file':'cards.json','error':f'计划工况{i}无效，不能忽略：{exc}'})
            if not expected:
                results['pending'].append('缺少可核对的明确计划工况。')
            actual=[normalize_case_identity(case) for case in analysis['cases']]
            if len({case[0] for case in expected})!=len(expected):
                results['errors'].append({'file':'cards.json','error':'计划工况编号重复，不能合并后当作完整计划。'})
            if len({case[0] for case in actual})!=len(actual):
                results['errors'].append({'file':'MODEL.OUT','error':'实际工况编号对应多个类型或表达式。'})
            missing,unexpected=set(expected)-set(actual),set(actual)-set(expected)
            if missing:
                results['pending'].append('实际荷载组合未覆盖计划（包含工况序号、类型及加减关系）：'+str(sorted(missing)))
            if unexpected:
                results['pending'].append('实际输出存在未计划工况（不跨工况归并）：'+str(sorted(unexpected)))
    else:results['pending'].append('缺少可解析的原生应力输出。')
    # 外部手动复制的旧输出不能自动成为本任务的计算完成证据。
    proof_file=path/'analysis-proof.json'
    proof=json.loads(proof_file.read_text(encoding='utf-8')) if proof_file.is_file() else {}
    evidence=(proof.get('output_evidence') or {}).get('files', {})
    process_file=path/'analysis-process.json'
    process=json.loads(process_file.read_text(encoding='utf-8')) if process_file.is_file() else {}
    fresh=(proof.get('native_output_ready') is True and proof.get('exit_code')==0
           and proof.get('status')=='native_output_ready'
           and process.get('status')=='native_output_ready' and process.get('native_output_ready') is True
           and process.get('exit_code')==0 and bool(proof.get('run_token'))
           and process.get('run_token')==proof.get('run_token')
           and all(evidence.get(name,{}).get('fresh') is True and (path/name).is_file()
                   and evidence[name].get('sha256')==hashlib.sha256((path/name).read_bytes()).hexdigest()
                   and evidence[name].get('mtime_ns')==(path/name).stat().st_mtime_ns
                   for name in ('MODEL.NTXT','MODEL.OUT')))
    if not fresh:results['pending'].append('缺少匹配本次文件指纹的原生运行证据，尚不能验证输出新鲜度。')
    results['analysis_complete']=bool(analysis and echo and echo['mapped_fields_match'] and native_geometry.get('verified') is True and not results['errors'] and not results['pending'])
    _dump(path/'results.json',results)
    results['report']=write_network_report(path)
    return results
