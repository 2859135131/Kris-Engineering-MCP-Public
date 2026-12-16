"""只读汇总四类源管件的身份、图形请求、重量来源与独立原生证据。"""

from collections import Counter
from copy import deepcopy
import math

import cii_v2

SOURCE_TYPE_NAMES={'VALV':'阀门','FLAN':'法兰','GASK':'垫片','INST':'仪表'}
WEIGHT_REVIEW_FIELDS={'weight_kg','closure_weight_kg','unconfirmed_zero_weight'}


def _finite_number(value):
    if isinstance(value,bool) or not isinstance(value,(int,float)):return False
    try:return math.isfinite(value)
    except OverflowError:return False


def _model(payload):
    if not isinstance(payload,dict):raise ValueError('管件审计需要卡片或模型对象。')
    candidate=payload.get('source_model')
    model=candidate if isinstance(candidate,dict) and 'elements' in candidate else payload
    if not isinstance(model.get('elements'),list):raise ValueError('管件审计缺少单元列表。')
    return model


def _raw_components(model):
    raw=model.get('source_model',{})
    pipes=raw.get('pipes',[]) if isinstance(raw,dict) else []
    return {part.get('name'):part for pipe in pipes for branch in pipe.get('branches',[])
            for part in branch.get('components',[]) if isinstance(part,dict) and part.get('name')}


def weight_details(model, element):
    """重量的数值存在、来源可信度和零重物理语义分别记录。"""
    value=element.get('weight_kg')
    valid=_finite_number(value) and value>=0
    reviews=[m for m in model.get('missing_fields',[]) if isinstance(m,dict)
             and m.get('source')==element.get('source') and m.get('field') in WEIGHT_REVIEW_FIELDS
             and m.get('missing',True)]
    state=element.get('weight_state')
    assumed=bool(element.get('weight_assumed')) or state=='assumed'
    origin=element.get('weight_source') or ('call_override' if 'weight_kg' in element.get('component_override_fields',[]) else None)
    if not origin:
        if reviews:
            kind=reviews[0].get('source_kind')
            origin='trial_default' if kind in (None,'default','trial_default') else kind
        else:
            raw=_raw_components(model).get(element.get('source'),{})
            origin='e3d_upstream' if _finite_number(raw.get('weight_kg')) else 'prepared_value_source_unspecified'
    role=element.get('component_role','physical')
    if state not in ('missing','provided','assumed','intentional_zero'):
        state=('assumed' if assumed else 'missing' if reviews or not valid else
               'intentional_zero' if value==0 and role=='construction' else 'missing' if value==0 else 'provided')
    construction=bool(valid and value==0)
    missing=bool(reviews) or not valid or state in ('missing','assumed')
    reasons=list(dict.fromkeys(str(r.get('reason','重量缺失或尚待确认。')) for r in reviews))
    if construction:
        reasons.append('零重量刚性段按构造单元处理，不加入介质、保温、护层和耐火内衬重量；物理适用性须确认。')
    return {'element_id':element.get('id'),'weight_kg':float(value) if valid else None,
            'weight_source':origin,'weight_state':state,'missing':missing,'assumed':assumed,
            'default':state=='missing' and origin in ('trial_default','default'),
            'value_provided':valid and origin not in ('trial_default','default','prepared_value_source_unspecified'),
            'component_role':role,'weight_reference':deepcopy(element.get('weight_reference')),
            'construction_element':construction,'physical_review_required':missing or assumed or construction or origin=='prepared_value_source_unspecified',
            'reasons':reasons,'native_verified':False}


def _equal_number(a,b):
    if not _finite_number(a) or not _finite_number(b):return False
    # 原生零值会改变构造语义，不能把微小正数凭容差当成零。
    if a==0 or b==0:return a==b
    return math.isclose(a,b,rel_tol=1e-12,abs_tol=0)


def _native_observation(result, element, index):
    empty={'available':False,'match_verified':False,'reason':'未提供可对应当前单元的原生刚性卡片证据。'}
    if not isinstance(result,dict):return empty
    records=[r for r in result.get('native_rigids',[]) if isinstance(r,dict) and r.get('native_element_index')==index]
    if len(records)!=1:return empty
    row=records[0]
    observed={k:deepcopy(row.get(k)) for k in ('native_element_index','n1','n2','rigid_pointer','auxiliary_index',
              'weight_kg','weight_native_lb','weight_was_blank','weight_native_semantics',
              'rigid_type','raw_type','type_was_blank','native_semantics')}
    observed.update(available=True,match_verified=False,native_sha256=result.get('native_sha256'),
                    reason='已读到原生值；尚未确认该证据对应当前准备值。')
    observed['construction_element']=_finite_number(row.get('weight_kg')) and row['weight_kg']==0
    expected_type,_=cii_v2._rigid_type(element)
    wanted={'is_rigid_element':True,'n1':element.get('n1'),'n2':element.get('n2'),
            'weight_kg':element.get('weight_kg'),'rigid_type':expected_type}
    checked={}
    for name,value in wanted.items():
        matches=[c for c in result.get('checks',[]) if isinstance(c,dict) and c.get('element_index')==index
                 and c.get('element_id')==element.get('id') and c.get('field')==name]
        if len(matches)!=1:return observed
        check=matches[0]
        same=(check.get('requested') is value and check.get('actual') is True) if name=='is_rigid_element' else _equal_number(check.get('requested'),value)
        if not check.get('matches') or not same:return observed
        if name!='is_rigid_element' and not _equal_number(check.get('actual'),row.get(name)):return observed
        checked[name]=True
    if result.get('verified') is True and all(_equal_number(row.get(k),element.get(k)) for k in ('n1','n2')):
        observed.update(match_verified=True,reason='指针、节点、请求图形和重量与当前单元逐项对应；不代表真实重量或应力已确认。')
    return observed


def audit_by_source(payload, native_rigids=None):
    """按源管件聚合，始终把物理来源、图形请求与原生实际存储分开。"""
    model=_model(payload);raw_parts=_raw_components(model)
    groups={}
    for index,element in enumerate(model['elements'],1):
        source_type=str(element.get('source_type') or '').strip().upper()
        if element.get('kind')!='rigid' or source_type not in SOURCE_TYPE_NAMES:continue
        source=element.get('source')
        if not isinstance(source,str) or not source:raise ValueError('四类刚性件缺少源管件名称。')
        group=groups.setdefault(source,{'source':source,'source_type':source_type,'elements':[]})
        if group['source_type']!=source_type:raise ValueError('同一源管件对应多个物理源类型，不能合并审计。')
        weight=weight_details(model,element)
        graphic,origin=cii_v2._rigid_type(element)
        item={'element_id':element.get('id'),'n1':element.get('n1'),'n2':element.get('n2'),
              'requested_graphic_type':graphic,'requested_graphic_label':cii_v2.RIGID_TYPE_NAMES[graphic],
              'graphic_classification_source':origin,'weight':weight,
              'native_observation':_native_observation(native_rigids,element,index)}
        identity=element.get('native_identity')
        if isinstance(identity,dict):
            group.setdefault('native_identity',deepcopy(identity))
            group.setdefault('native_identity_verified',True)
            group['native_identity_verified'] &= element.get('native_identity_verified') is True
        group['elements'].append(item)
    # 零长度源元件只能作为标记呈现，不能虚构一个零长度原生刚性单元。
    for mapping in model.get('mapping',[]):
        source_type=str(mapping.get('source_type') or '').strip().upper()
        source=mapping.get('source')
        if (source_type in SOURCE_TYPE_NAMES and source and source not in groups
                and mapping.get('operation')=='component_to_stress_model'):
            groups[source]={'source':source,'source_type':source_type,'elements':[],
                            'zero_length_marker':bool(mapping.get('zero_length_marker'))}
    sources=[]
    for source,group in sorted(groups.items()):
        rows=group['elements'];weights=[r['weight'] for r in rows]
        identity=group.get('native_identity',raw_parts.get(source,{}).get('native_identity'))
        raw_identity=identity.get('raw',{}) if isinstance(identity,dict) else {}
        native=[r['native_observation'] for r in rows]
        values=[w['weight_kg'] for w in weights]
        total=math.fsum(values) if values and all(v is not None for v in values) else None
        weight_sources={w['weight_source'] for w in weights};states={w['weight_state'] for w in weights}
        entry={**group,'source_type_name':SOURCE_TYPE_NAMES[group['source_type']],
               'element_ids':[r['element_id'] for r in rows],'element_count':len(rows),
               'representation_status':'rigid_elements_prepared' if rows else 'source_marker_without_native_rigid',
               'native_identity':deepcopy(identity),'native_identity_verified':group.get('native_identity_verified',False),
               'native_classification':{
                   'display_kind':identity.get('display_kind') if isinstance(identity,dict) else None,
                   'subtype':identity.get('subtype') if isinstance(identity,dict) else None,
                   'raw_skey':raw_identity.get('skey'),'raw_description':raw_identity.get('description'),
                   'classification_basis':identity.get('classification_basis') if isinstance(identity,dict) else None},
               'source_total_weight_kg':total,
               'weight_source':next(iter(weight_sources)) if len(weight_sources)==1 else 'mixed' if weights else 'not_represented',
               'weight_state':next(iter(states)) if len(states)==1 else 'mixed' if weights else 'missing',
               'component_roles':sorted({w['component_role'] for w in weights}),
               'weight_references':[deepcopy(w['weight_reference']) for w in weights if w['weight_reference'] is not None],
               'missing_weight':any(w['missing'] for w in weights) or not rows,
               'assumed_weight':any(w['assumed'] for w in weights),
               'construction_element':any(w['construction_element'] for w in weights),
               'physical_weight_review_required':any(w['physical_review_required'] for w in weights) or not rows,
               'requested_graphic_types':sorted({r['requested_graphic_type'] for r in rows}),
               'native_observation':{'available':any(n['available'] for n in native),
                                     'match_verified':bool(native) and all(n['match_verified'] for n in native),
                                     'native_sha256':native_rigids.get('native_sha256') if isinstance(native_rigids,dict) else None},
               'edit_route':{'tool':'caesar_update_input_modules','element_id':rows[0]['element_id'] if rows else None,
                             'module':'rigid','fields':['source_total_weight_kg','rigid_type'],
                             'available':bool(rows)},'engineering_ready':False}
        sources.append(entry)
    counts={'sources':len(sources),'elements':sum(s['element_count'] for s in sources),
            'by_source_type':{kind:{'source_count':sum(s['source_type']==kind for s in sources),
                                    'element_count':sum(s['element_count'] for s in sources if s['source_type']==kind)}
                              for kind in SOURCE_TYPE_NAMES},
            'missing_weight_sources':sum(s['missing_weight'] for s in sources),
            'construction_sources':sum(s['construction_element'] for s in sources),
            'construction_elements':sum(r['weight']['construction_element'] for s in sources for r in s['elements']),
            'physical_weight_review_sources':sum(s['physical_weight_review_required'] for s in sources),
            'native_matched_sources':sum(s['native_observation']['match_verified'] for s in sources),
            'requested_graphic_types':dict(Counter(str(r['requested_graphic_type']) for s in sources for r in s['elements']))}
    return {'schema':'caesar-component-representation/1','scope':list(SOURCE_TYPE_NAMES),'sources':sources,'counts':counts,
            'engineering_ready':False,'native_solver_verified':False,
            'notes':['源物理类别保留E3D原始TYPE；native_identity可进一步区分控制阀、孔板等真实身份。',
                     '源管件总重与当前单元分摊重分别列出；重量仅指本体，不包含介质、保温、护层和耐火内衬。',
                     '零/空重量按构造刚性段处理；原生数值匹配不能证明物理重量正确。']}
