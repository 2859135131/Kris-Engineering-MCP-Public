"""四类源管件的检查、目录候选与显式试算套重；目录查询不自行改模型。"""

from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
import re

import adapter
import cii_v2
import component_catalog as catalog
import component_representation as representation
import job_store
from network_checks import check_model
import rich
import upstream


SCHEMA='caesar-component-workflow/1'
CLASS_PATTERN=re.compile(r'(?<!\w)#\s*([0-9]{1,5})(?![0-9]|\.[0-9])')
DECIMAL_CLASS_PATTERN=re.compile(r'(?<!\w)#\s*[0-9]+\.[0-9]+')
RECORD_PATTERN=re.compile(r'cadworx:[a-f0-9]{64}\Z')
VALVE_FAMILIES={'GATE','GLOBE','CHECK','CONTRL','BALL','PLUG','BTRFLY'}
# 来自本机原生IDF与描述交叉核对的符号，不按VG/VT字母的英文联想推断。
SKEY_FAMILIES={'VTFL':'GATE','VTSC':'GATE','VTSW':'GATE','VGFL':'GLOBE','VGSW':'GLOBE',
               'VCFL':'CHECK','CVFL':'CONTRL'}
SUBTYPE_FAMILIES={'gate_valve':'GATE','globe_valve':'GLOBE','check_valve':'CHECK','control_valve':'CONTRL',
                  'ball_valve':'BALL','plug_valve':'PLUG','butterfly_valve':'BTRFLY',
                  'weld_neck_flange':'FLANGE','slip_on_flange':'FLANGE','screwed_flange':'FLANGE',
                  'orifice_weld_neck_flange':'FLANGE','gasket':'GASKET','orifice_plate':'INSTRUMENT'}
END_SUFFIXES={'FL':'FLG','SW':'SOCKET','SC':'THREAD'}
SELECTION_KEYS={'source','record_id','class_name','family','end_type','measurement_system'}


def _load(job):
    path=adapter.job_path(job)
    payload=json.loads((path/'cards.json').read_text(encoding='utf-8'))
    if payload.get('schema')!='caesar-network/2':raise ValueError('管件目录工作流只支持复杂管系network任务，旧直管任务请使用原入口。')
    return path,payload


def _positive(value,label):
    if isinstance(value,bool) or not isinstance(value,(int,float)):
        raise ValueError(f'{label}必须为正有限数值。')
    try:valid=math.isfinite(value) and value>0
    except OverflowError:valid=False
    if not valid:raise ValueError(f'{label}必须为正有限数值。')
    return float(value)


def _source_context(payload,source):
    if not isinstance(source,str) or not source.strip():raise ValueError('source必须为明确的非空源管件名称。')
    audit=representation.audit_by_source(payload)
    matches=[s for s in audit['sources'] if s['source']==source]
    if len(matches)!=1:raise ValueError(f'源管件不存在或不是VALV/FLAN/GASK/INST：{source}')
    model=payload['source_model'];rows=[e for e in model['elements'] if e.get('source')==source]
    if not rows or any(e.get('kind')!='rigid' for e in rows):raise ValueError('源管件没有完整的刚性单元，不能推测面间长或套用目录。')
    bores={_positive(e.get('nominal_bore_mm'),'源DN') for e in rows}
    if len(bores)!=1:raise ValueError('同一源管件存在多个DN，不能以单一目录行套重。')
    lengths=[];adjacency={};vectors=[];nodes={n['id']:n['xyz_mm'] for n in model.get('nodes',[])}
    for e in rows:
        vector=[]
        for axis in ('dx','dy','dz'):
            value=e.get(axis)
            if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value):raise ValueError('源管件缺少有限三维增量，面间长未知。')
            vector.append(float(value))
        length=_positive(math.hypot(*vector),'源刚性段长度')
        n1,n2=e.get('n1'),e.get('n2')
        if type(n1) is not int or type(n2) is not int or n1==n2 or n1 not in nodes or n2 not in nodes:raise ValueError('源管件缺少有效起终节点，面间长未知。')
        if math.dist([nodes[n2][i]-nodes[n1][i] for i in range(3)],vector)>.1:raise ValueError('源管件增量与实际节点不一致，拒绝计算目录面间长。')
        adjacency.setdefault(n1,[]).append(n2);adjacency.setdefault(n2,[]).append(n1)
        lengths.append(length);vectors.append([v/length for v in vector])
    if any(len(v)>2 for v in adjacency.values()) or sum(len(v)==1 for v in adjacency.values())!=2:
        raise ValueError('同源刚性段不是连续单链，不能将各段长度当成面间长。')
    seen=set();queue=[next(iter(adjacency))]
    while queue:
        node=queue.pop()
        if node not in seen:seen.add(node);queue.extend(adjacency[node])
    if seen!=set(adjacency):raise ValueError('同源刚性段不连续，不能合并目录面间长。')
    axis=vectors[0]
    if any(abs(sum(a*b for a,b in zip(axis,v)))<1-1e-8 for v in vectors):raise ValueError('同源刚性段不共线，无法确认目录面间长。')
    ends=[n for n,v in adjacency.items() if len(v)==1]
    total=math.fsum(lengths)
    if abs(total-math.dist(nodes[ends[0]],nodes[ends[1]]))>.1:raise ValueError('同源刚性段回折或重叠，不能按累计长度查询目录。')
    identities=[e.get('native_identity') for e in rows]
    present=[x for x in identities if x is not None]
    if present and any(not isinstance(x,dict) for x in present):raise ValueError('源管件身份记录无效。')
    if present and len({json.dumps(x,sort_keys=True,ensure_ascii=False,allow_nan=False) for x in present})!=1:
        raise ValueError('同源分段携带矛盾的SKEY/目录身份，拒绝查询。')
    identity=deepcopy(present[0]) if present else None
    verified=bool(identity) and all(e.get('native_identity_verified') is True for e in rows)
    if verified:
        if identity.get('schema')!='e3d-native-identity/1' or identity.get('source_type')!=rows[0].get('source_type'):
            raise ValueError('已验证身份与源TYPE冲突。')
        if any(identity.get('source_pipe')!=e.get('pipe') for e in rows):raise ValueError('已验证身份与源管线冲突。')
        if any(e.get('component_ref') is not None and identity.get('source_ref')!=e['component_ref'] for e in rows):
            raise ValueError('已验证身份的数据库引用与源管件冲突。')
    return {'source':source,'component':matches[0],'rows':rows,'identity':identity,'identity_verified':verified,
            'geometry':{'nominal_bore_mm':bores.pop(),'face_to_face_length_mm':total,
                        'element_ids':[e['id'] for e in rows],'split_elements':len(rows),
                        'length_basis':'sum_of_collinear_continuous_source_rigid_segments'}}


def _alias(raw,aliases,label):
    if not isinstance(raw,str) or not raw.strip():raise ValueError(f'{label}须为明确字符串。')
    key=raw.strip().upper().replace(' ','_')
    if key not in aliases:raise ValueError(f'{label}不在目录查询白名单中。')
    return aliases[key]


def _native_selectors(context):
    source_type=context['component']['source_type'];identity=context['identity'] if context['identity_verified'] else None
    raw=identity.get('raw',{}) if identity else {}
    if not isinstance(raw,dict):raise ValueError('已验证原生身份缺少raw对象。')
    description=raw.get('description') or ''
    skey=raw.get('skey') or ''
    if not isinstance(description,str) or not isinstance(skey,str):raise ValueError('原生SKEY和说明须为字符串。')
    skey=skey.strip().upper()
    if DECIMAL_CLASS_PATTERN.search(description):raise ValueError('源#Class不能是小数，拒绝截断为其他等级。')
    classes={str(int(v)) for v in CLASS_PATTERN.findall(description)}
    if len(classes)>1:raise ValueError('源description存在多个#Class，显式查询不能覆盖矛盾源等级。')
    family_by_type={'FLAN':'FLANGE','GASK':'GASKET'}.get(source_type)
    family_by_skey=SKEY_FAMILIES.get(skey)
    family_by_subtype=SUBTYPE_FAMILIES.get(identity.get('subtype')) if identity else None
    families={x for x in (family_by_type,family_by_skey,family_by_subtype) if x}
    if len(families)>1:raise ValueError('源TYPE、原生SKEY和subtype的管件族冲突。')
    family=next(iter(families)) if families else None
    words={kind for word,kind in (('GATE','GATE'),('GLOBE','GLOBE'),('CHECK','CHECK'),('CONTROL','CONTRL'),
                                   ('BALL','BALL'),('PLUG','PLUG'),('BUTTERFLY','BTRFLY'))
           if re.search(r'\b'+word+r'\b',description.upper())}
    if family and words and (len(words)!=1 or family not in words):raise ValueError('源description与已识别SKEY/subtype管件族冲突。')
    end=END_SUFFIXES.get(skey[-2:]) if skey else None
    return {'class_name':next(iter(classes)) if classes else None,'family':family,'end_type':end,
            'raw_description':description,'raw_skey':skey,'hold':bool(re.search(r'\bHOLD\b',description,re.IGNORECASE)),
            'family_basis':'e3d_source_type' if family_by_type else 'verified_native_identity' if family else None}


def _selectors(context,class_name,family,end_type,measurement_system):
    native=_native_selectors(context)
    explicit={
        'class_name':catalog._token(str(class_name),'class_name') if class_name is not None and not isinstance(class_name,bool) else None,
        'family':_alias(family,catalog.FAMILY_ALIASES,'family') if family is not None else None,
        'end_type':_alias(end_type,catalog.END_TYPE_ALIASES,'end_type') if end_type is not None else None}
    if isinstance(class_name,bool):raise ValueError('class_name不能为布尔值。')
    if measurement_system not in ('metric','imperial'):raise ValueError('measurement_system只支持metric或imperial。')
    selected={};provenance={}
    for key,value in explicit.items():
        known=native[key]
        if value is not None and known is not None and value!=known:raise ValueError(f'显式{key}与源Class/SKEY/TYPE冲突。')
        selected[key]=value if value is not None else known
        provenance[key]={'value':selected[key],'source':'call_override' if value is not None else
                         native['family_basis'] if key=='family' else 'verified_native_identity' if known is not None else 'required_from_caller'}
    chosen=selected['family'];source_type=context['component']['source_type']
    if chosen:
        if source_type=='VALV' and chosen not in VALVE_FAMILIES:raise ValueError('VALV源不能套用非阀门目录族。')
        if source_type=='FLAN' and chosen!='FLANGE':raise ValueError('FLAN源只能查询单体法兰，不能隐式合并法兰对。')
        if source_type=='GASK' and chosen!='GASKET':raise ValueError('GASK源不能套用其他管件目录族。')
        identity=context['identity'] if context['identity_verified'] else {}
        if source_type=='INST' and identity and identity.get('display_kind')=='instrument' and chosen!='INSTRUMENT':
            raise ValueError('已识别的仪表/孔板源不能套用阀门或法兰目录。')
    selected.update(nominal_bore_mm=context['geometry']['nominal_bore_mm'],
                    actual_length_mm=context['geometry']['face_to_face_length_mm'],measurement_system=measurement_system)
    provenance['measurement_system']={'value':measurement_system,'source':'call_parameter'}
    return selected,provenance,native


def inspect_components(job,source=None):
    """按当前原生文件重新检查刚性卡片；只更新证据，不设置重量或图形。"""
    path,payload=_load(job)
    native=adapter.check_native_rigids(str(path))
    audit=representation.audit_by_source(payload,native)
    if source is not None:
        if not isinstance(source,str) or not source:raise ValueError('source须为明确源管件名称。')
        selected=[s for s in audit['sources'] if s['source']==source]
        if len(selected)!=1:raise ValueError('未找到所选的四类源管件。')
    else:selected=audit['sources']
    return {'schema':SCHEMA,'job':str(path),'source_filter':source,'components':selected,
            'all_sources_counts':audit['counts'],'native_rigids':adapter.rigid_summary(native),
            'engineering_ready':False,'automatic_assignment_performed':False}


def _find(path,payload,source,class_name=None,family=None,end_type=None,measurement_system='metric'):
    context=_source_context(payload,source)
    query,provenance,native=_selectors(context,class_name,family,end_type,measurement_system)
    base={'schema':SCHEMA,'job':str(path),'source':source,'component':context['component'],
          'source_geometry':context['geometry'],'raw_native_identity':context['identity'],
          'identity_verified':context['identity_verified'],'selector_provenance':provenance,
          'hold_requires_review':native['hold'],'requires_engineering_confirmation':True,
          'project_weight_confirmed':False,'automatic_assignment_performed':False,'engineering_ready':False}
    missing=[key for key in ('class_name','family','end_type') if query[key] is None]
    if missing:return {**base,'status':'selector_required','query':query,'required_selectors':missing,
                       'candidates':[],'trial_compatible':False,'issues':['missing_explicit_catalog_selectors']}
    try:installed=catalog.list_catalogs()
    except FileNotFoundError:
        return {**base,'status':'catalog_unavailable','query':query,'candidates':[],'trial_compatible':False,
                'issues':['catalog_installation_not_found']}
    cadworx=next((c for c in installed['catalogs'] if c['catalog_name']=='CADWORX.VHD'),None)
    if not cadworx or not cadworx.get('supported') or query['class_name'] not in cadworx.get('classes',[]):
        return {**base,'status':'catalog_unavailable','query':query,'candidates':[],'trial_compatible':False,
                'issues':['source_class_not_available_in_installed_catalog'],'catalog_evidence':cadworx}
    found=catalog.list_candidates(**query)
    return {**found,**base,'query':found['query'],'required_selectors':[]}


def find_candidates(job,source,class_name=None,family=None,end_type=None,measurement_system='metric'):
    """给出有原文依据的目录候选；选择器缺失要求显式提供，不猜Class或阀门族。"""
    path,payload=_load(job)
    return _find(path,payload,source,class_name,family,end_type,measurement_system)


def _geometry_signature(model):
    fields=('id','n1','n2','kind','pipe','branch','source','source_type','dx','dy','dz','nominal_bore_mm',
            'diameter_mm','thickness_mm','bend_radius_mm','bend_angle_deg','bend_flange_count',
            'second_diameter_mm','second_thickness_mm','second_nominal_bore_mm','reducer_alpha_deg')
    data={'nodes':sorted([{'id':n['id'],'xyz_mm':n['xyz_mm']} for n in model['nodes']],key=lambda n:n['id']),
          'elements':sorted([{key:e.get(key) for key in fields} for e in model['elements']],key=lambda e:e['id']),
          'tees':sorted([{key:t.get(key) for key in ('node','source','type','sif_in_plane','sif_out_plane',
                       'pad_thickness_mm','fitting_outer_radius_mm','crotch_radius_mm')} for t in model.get('tees',[])],
                        key=lambda t:(t['node'],str(t['source'])))}
    return hashlib.sha256(json.dumps(data,sort_keys=True,ensure_ascii=False,allow_nan=False).encode('utf-8')).hexdigest()


def _active_snapshot(path):
    info=job_store.identify_task(path)
    if info is None:return None
    active=Path(info['task_job'])/'active.json'
    return json.loads(active.read_text(encoding='utf-8')) if active.is_file() else None


def _restore_active_if_ours(new_path,previous):
    """仅回退仍指向本次失败修订的索引，不覆盖随后发生的其他修订切换。"""
    info=job_store.identify_task(new_path)
    if info is None:return False
    active=Path(info['task_job'])/'active.json'
    if not active.is_file():return False
    current=json.loads(active.read_text(encoding='utf-8'))
    if (current.get('revision_path')!=f'revisions/{info["revision"]}'
            or Path(current.get('job','')).resolve()!=new_path.resolve()):return False
    if previous is not None:job_store._write_json(active,previous)
    else:active.unlink()
    return True


def apply_candidates(job,selections,import_native=True):
    """全部显式选择验证成功后一次建立试算修订；不自动选择、不叠加配对管件。"""
    path,payload=_load(job)
    if type(import_native) is not bool:raise ValueError('import_native必须为布尔值。')
    if not isinstance(selections,list) or not 1<=len(selections)<=1000:raise ValueError('selections必须为1..1000项显式选择列表。')
    seen=set()
    for item in selections:
        if not isinstance(item,dict) or set(item)-SELECTION_KEYS or not {'source','record_id'}<=set(item):raise ValueError('selection只接受source、record_id及可选class_name/family/end_type/measurement_system。')
        source=item['source'];record=item['record_id']
        if not isinstance(source,str) or not source.strip() or not isinstance(record,str) or not RECORD_PATTERN.fullmatch(record):raise ValueError('selection需要明确源名称及完整cadworx record_id。')
        if source in seen:raise ValueError('同一源管件不能重复选择目录记录。')
        seen.add(source)
    overrides={};applied=[]
    for item in selections:
        found=_find(path,payload,item['source'],**{key:item[key] for key in ('class_name','family','end_type','measurement_system') if key in item})
        rows=found.get('candidates',[])
        if not found.get('supported') or found.get('ambiguous') or len(rows)!=1 or not found.get('trial_compatible'):
            raise ValueError(f'{item["source"]}没有唯一且面间长兼容的正重量目录记录；当前状态{found["status"]}。')
        candidate=rows[0]
        if candidate.get('record_id')!=item['record_id']:raise ValueError('目录SHA或记录已变化，record_id不匹配；请重新查询后显式选择。')
        weight=_positive(candidate.get('weight_kg'),'目录本体重量')
        length=_positive(candidate.get('length_mm'),'目录面间长')
        difference=length-found['source_geometry']['face_to_face_length_mm']
        if (not candidate.get('trial_compatible') or candidate.get('missing_fields') or not candidate.get('length_semantics_confirmed')
                or abs(difference)>catalog.TRIAL_LENGTH_TOLERANCE_MM or candidate.get('includes_mating_flanges_and_gaskets') is not False):
            raise ValueError('目录尺寸、重量、长度语义或配套件范围未明确，不能套重。')
        reference={'kind':'caesar_catalog_trial','record_id':candidate['record_id'],'catalog_record':deepcopy(candidate),
                   'query':deepcopy(found['query']),'selector_provenance':deepcopy(found['selector_provenance']),
                   'source_geometry':deepcopy(found['source_geometry']),'length_difference_mm':difference,
                   'hold_requires_review':found['hold_requires_review'],'requires_engineering_confirmation':True,
                   'project_weight_confirmed':False,'includes_mating_flanges_and_gaskets':False}
        if len(json.dumps(reference,ensure_ascii=False,allow_nan=False))>16384:raise ValueError('目录试算依据超过16KiB，不能省略证据后套重。')
        overrides[item['source']]={'weight_kg':weight,'weight_assumed':True,'weight_reference':reference}
        applied.append({'source':item['source'],'record_id':candidate['record_id'],'weight_kg':weight,
                        'query':deepcopy(found['query']),'length_difference_mm':difference,'weight_assumed':True,
                        'hold_requires_review':found['hold_requires_review'],'requires_engineering_confirmation':True})
    before=_geometry_signature(payload['source_model'])
    # 先在内存重建，发现历史源/截面映射漂移时不建立新修订。
    rebuilt=upstream.build_stress_geometry(str(path/'upstream.json'),payload.get('section_overrides'))
    rich._apply_component_overrides(rebuilt,payload.get('component_overrides'))
    if _geometry_signature(rebuilt)!=before:raise ValueError('源快照重建几何与当前任务不一致；不能在套重量时隐式改变几何。')
    rich._apply_component_overrides(rebuilt,overrides)
    static=check_model(rebuilt,payload['conditions'],payload['restraints'])
    if not static['summary']['static_valid']:raise ValueError('目录试算前置静态检验有错误，未建立新修订：'+str(static['issues']))
    cii_v2.write_cii(rebuilt,payload['conditions'],payload['restraints'])
    previous_active=_active_snapshot(path)
    result=rich.update_network(str(path),component_overrides=overrides)
    new_path=Path(result['job'])
    try:
        new_payload=json.loads((new_path/'cards.json').read_text(encoding='utf-8'))
        if _geometry_signature(new_payload['source_model'])!=before:raise ValueError('新修订几何出现差异。')
    except (ValueError,KeyError,OSError,TypeError) as error:
        restored=_restore_active_if_ours(new_path,previous_active)
        diagnosis={'schema':SCHEMA,'status':'catalog_geometry_verification_failed','reason':str(error),
                   'parent_job':str(path),'diagnostic_job':str(new_path),'active_restored':restored,
                   'native_import_started':False,'geometry_before_sha256':before,'engineering_ready':False}
        (new_path/'catalog-application-failure.json').write_text(json.dumps(diagnosis,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        raise ValueError(f'目录套重后几何核验失败，未导入原生；当前索引回退={restored}；保留诊断修订{new_path}') from error
    result['catalog_application']={'schema':SCHEMA,'status':'catalog_trial_weights_prepared','selections':applied,
        'geometry_unchanged':True,'geometry_sha256':before,'requires_engineering_confirmation':True,
        'project_weight_confirmed':False,'engineering_ready':False,
        'note':'目录值仅作有出处试算，精确匹配也不是项目重量确认；未添加配对法兰或垫片。'}
    if import_native:
        result['native_import']=adapter.launch_neutral(str(new_path))
        result['status']=result['native_import']['status']
        if 'report' in result['native_import']:result['report']=result['native_import']['report']
    return result
