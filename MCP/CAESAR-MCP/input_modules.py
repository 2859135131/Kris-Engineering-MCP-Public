"""把CAESAR输入面板对应到明确模块；准备值、继承与原生验证不能混为一谈。"""

from copy import deepcopy
import math

import cii_v2
import component_representation
import conditions

SCHEMA = 'caesar-input-modules/1'
MANUAL = "本机CAESAR II 2019 User's Guide，Piping Input及1178-1199页中性文件定义"

# 数组槽位为1起始GUI编号；None保持writer的继承/未请求语义，不自动补试算值。
CASE_FIELDS = {
    'temperature_cases_c': ('temperature_c', '未请求温度槽位'),
    'pressure_cases_mpa': ('pressure_mpa', '未请求压力槽位'),
    'hot_elastic_modulus_mpa': ('elastic_modulus_mpa', 'writer_cold_modulus_copy'),
    'hot_allowable_mpa': ('allowable_mpa', 'writer_common_allowable_copy'),
    'stress_range_reduction_factors': (None, 'writer_factor_default'),
}


def _field(key, gui, unit=None, index=None, card_key=None, edit=None, value_type='number', note='', **extra):
    return {'id':key, 'gui_label':gui, 'schema':{'type':value_type}, 'unit':unit,
            'native_index_1_based':index, 'card_key':card_key, 'edit_route':edit,
            'note':note, **extra}


def _module(key, label, card, fields, status='not_implemented', **extra):
    return {'id':key,'label':label,'native_card':card,'write_status':status,
            'read_status':'prepared_values_only','fields':fields, **extra}


def _catalog():
    geometry=[_field(k,g,'mm' if k not in ('n1','n2') else None,i+1,value_type='integer' if i<2 else 'number',note='节点及增量由上游几何生成，当前不开放单项改坐标。')
              for i,(k,g) in enumerate((('n1','From'),('n2','To'),('dx','DX'),('dy','DY'),('dz','DZ')))]
    section=[_field('diameter_mm','Diameter','mm',6,edit='section'),_field('thickness_mm','Wall Thk','mm',7,edit='section'),
             _field('corrosion_mm','Corrosion','mm',9,'corrosion_mm','condition'),
             _field('mill_tolerance_percent','Mill Tolerance -','%',33,'mill_tolerance_percent','condition'),
             _field('plus_mill_tolerance_percent','Mill Tolerance +','%',34,'positive_mill_tolerance_percent','condition'),
             _field('orientation_y_deg','FEATools Orientation Y','deg',47,note='当前写入9999.99未定义标识，不代表实际方向。'),
             _field('orientation_z_deg','FEATools Orientation Z','deg',48,note='当前写入9999.99未定义标识，不代表实际方向。')]
    thermal=[]
    for i in range(1,10):
        thermal.append(_field(f'temperature_{i}_c',f'T{i}','degC',9+i,'temperature_cases_c','case',case=i,
                              note='真实温度+材料库曲线；第2..9槽None为未请求，不自动激活工况。'))
        thermal.append(_field(f'pressure_{i}_mpa',f'P{i}','MPa',18+i,'pressure_cases_mpa','case',case=i,
                              note='0表压为有效值；第2..9槽None为未请求，不自动激活工况。'))
    material=[_field('material_id','Material',None,None,'material_id','condition',value_type='integer',native_location='MISCEL_1逐单元RRMAT'),
              _field('material_description','材料说明',None,None,'material_description','condition',value_type='string',note='仅说明记录，不以该文本查询材料库。'),
              _field('elastic_modulus_mpa','Elastic Modulus (C)','MPa',28,'elastic_modulus_mpa','condition'),
              _field('poisson_ratio','Poisson Ratio',None,29,'poisson_ratio','condition'),
              _field('pipe_density_kg_m3','Pipe Density','kg/m3',30,'pipe_density_kg_m3','condition'),
              _field('ambient_c','Ambient Temperature','degC',None,'ambient_c','global_condition',native_location='MISCEL_1执行参数安装温度'),
              _field('thermal_expansion_per_c','独立线膨胀系数','1/degC',None,'thermal_expansion_per_c',note='当前只记录；未覆盖原生材料库曲线。')]
    material += [_field(f'hot_modulus_{i}_mpa',f'Elastic Modulus (H{i})','MPa',36+i,'hot_elastic_modulus_mpa','case',case=i,
                        note='None按现有writer继承冷态E；副本不是已确认的高温材料性能。') for i in range(1,10)]
    medium=[_field('fluid_density_kg_m3','Fluid Density','kg/m3',32,'fluid_density_kg_m3','condition'),
            _field('insulation_mm','Insulation Thickness','mm',8,'insulation_mm','condition'),
            _field('insulation_density_kg_m3','Insulation Density','kg/m3',31,'insulation_density_kg_m3','condition'),
            _field('cladding_mm','Cladding Thickness','mm',49,'cladding_thickness_mm','condition'),_field('cladding_density_kg_m3','Cladding Density','kg/m3',50,'cladding_density_kg_m3','condition'),
            _field('insulation_cladding_weight_n_per_m','Insulation+Cladding Weight/Length','N/m',51,'insulation_cladding_weight_n_per_m','condition'),
            _field('refractory_mm','Refractory Thickness','mm',52,'refractory_thickness_mm','condition'),_field('refractory_density_kg_m3','Refractory Density','kg/m3',53,'refractory_density_kg_m3','condition')]
    allow=[_field('SC_mpa','SC','MPa',1,'allowable_mpa','condition',note='修改冷态SC；未独立提供的SH槽位继承它，已显式提供的SH保留。')]
    allow += [_field(f'SH{i}_mpa',f'SH{i}','MPa',i+1 if i<=3 else i+9,'hot_allowable_mpa','case',case=i,note='None按现有writer继承SC；必须按温度和规范确认。') for i in range(1,10)]
    allow += [_field(f'F{i}',f'F{i}',None,i+4 if i<=3 else i+15,'stress_range_reduction_factors','case',case=i,note='当前适配0<F<=1；None沿用1，>1对应开关尚未适配。') for i in range(1,10)]
    allow += [_field('Eff','Eff',None,8,'weld_joint_efficiency','condition',note='纵焊缝效率，作用随规范改变；不能泛化为许用应力乘数。'),_field('Sy_mpa','Sy','MPa',9,'yield_mpa','condition'),
              _field('Fac','Fac',None,10,note='含义随规范改变，当前未开放。'),_field('Pvar','Pvar / Pmax','code-dependent',11,note='手册中性字段称Pmax，GUI名称和单位随规范改变；不能一律当表压。'),
              _field('code_id','Piping Code',None,12,'code_id','condition',value_type='integer')]
    vector_schema={'type':'array','maxItems':9,'items':{'type':'object','properties':{k:{'type':['number','null']} for k in ('x','y','z','rx','ry','rz')},'additionalProperties':False}}
    modules=[
        _module('geometry','节点与中心线','ELEMENTS',geometry,'from_upstream',native_readback_support='2019原生_A前7字段中节点和增量'),
        _module('global_coordinates','全局坐标','COORDS',[_field(f'{end}_{axis}_mm',f'{end} {axis.upper()}','mm') for end in ('from','to') for axis in ('x','y','z')],
                'from_upstream',note='ENGLISH全局输入用ft；模块展示统一mm。'),
        _module('section','截面、腐蚀与制造公差','ELEMENTS',section,'partial',edit_scope='pipe_and_nominal_bore'),
        _module('weld','焊缝与水压字段','ELEMENTS',[_field('seam_weld','Seam Weld',None,35,'seam_welded','condition',value_type='boolean'),_field('hydro_pressure_mpa','Hydro Pressure','MPa',36,'hydrotest_pressure_mpa','condition'),
                _field('wL','wL / WL（字形可能被看成W1）',None,46,'weld_strength_reduction_factor','condition',note='焊接强度折减系数，与纵焊缝效率Eff不同。')],'implemented_native_unverified'),
        _module('temperature_pressure','温度与压力1-9','ELEMENTS',thermal,'partial',edit_scope='branch'),
        _module('material','材质、冷热态弹性模量','ELEMENTS + MISCEL_1',material,'partial',edit_scope='branch_except_global_ambient'),
        _module('medium_insulation','介质、保温、护层与内衬','ELEMENTS',medium,'partial',edit_scope='branch'),
        _module('allowable_stress','许用应力与规范参数','ALLOWBLS',allow,'partial',note='参数含义必须结合所选管道规范；当前仅适配B31.3编号3。'),
        _module('bend','弯头','BEND',[_field('bend_radius_mm','Radius','mm',1,edit='component'),_field('bend_flange_count','Type / Flanges',None,2),
                _field('bend_angle_deg','中心线转角','deg',native_location='由相邻单元几何决定'),
                _field('miter_cuts','Miter Cuts',None,9),_field('fitting_thickness_mm','Fitting Thickness','mm',10),
                _field('seam_weld','Seam Weld',None,11),_field('k_factor','K-Factor',None,12),_field('wL','WL',None,13),_field('overlay_thickness_mm','Overlay Thickness','mm',14)],'from_upstream'),
        _module('rigid','刚性管件','RIGID',[
                _field('source_ref','E3D源管件名称',value_type='string'),
                _field('source_type','E3D源TYPE',value_type='string',note='原始VALV/FLAN/GASK/INST不因图形覆盖改变；INST也可能是原生目录定义的控制阀或孔板。'),
                _field('source_type_name','E3D源类型中文名',value_type='string'),
                _field('native_identity','E3D原生目录身份',value_type='object',note='保留原生SKEY、说明、分类依据和IDF证据；目录身份不等于CAESAR回读。'),
                _field('source_total_weight_kg','源管件本体总重','kg',edit='component',component_key='weight_kg',
                       native_location='同源RIGID辅助块重量之和；不是单一原生卡片字段',
                       note='修改整件本体总重，同源拆分单元按长度分摊。不含介质、保温、护层和耐火内衬；0仍有构造刚性段风险。'),
                _field('element_weight_kg','当前单元分摊本体重','kg',1,note='只读；用于对应当前原生RIGID卡片，不把分摊值当成整件总重回写。'),
                _field('weight_kg','Rigid Weight（旧兼容字段）','kg',1,edit='component',component_key='weight_kg',deprecated=True,
                       read_scope='element_share',write_scope='source_component_total',replacement='source_total_weight_kg',
                       note='已弃用的兼容别名：读为单元分摊重，写为源管件总重。新调用请用source_total_weight_kg编辑，用element_weight_kg核对原生单元。'),
                _field('weight_state','重量资料状态',value_type='string'),
                _field('construction_element','零重构造刚性段',value_type='boolean',note='0/空Rigid Weight不加入介质、保温、护层和耐火内衬重量；数值回读一致不表示物理适用。'),
                _field('rigid_type','Rigid Type',None,2,edit='component',value_type='integer',
                       enum_labels=deepcopy(cii_v2.RIGID_TYPE_NAMES),note='仅为原生图形类别；显式覆盖优先，其次按E3D原生身份，再按源类型映射。')],'from_upstream_or_installer',
                note='源物理身份、请求图形和原生实际存储分开核对；图形类型不代表真实重量已提供。'),
        _module('reducer','异径管','REDUCERS',[_field('second_diameter_mm','Second Diameter','mm',1,edit='component'),_field('second_thickness_mm','Second Thickness','mm',2,edit='component'),
                _field('reducer_alpha_deg','Alpha','deg',3,edit='component'),_field('r1_mm','R1','mm',4),_field('r2_mm','R2','mm',5)],'from_upstream'),
        _module('expansion_joint','膨胀节','EXPJT',[_field('axial_stiffness','Axial Stiffness','N/mm',1),_field('transverse_stiffness','Transverse Stiffness','N/mm',2),
                _field('bending_stiffness','Bending Stiffness','N*m/deg',3),_field('torsional_stiffness','Torsional Stiffness','N*m/deg',4),_field('effective_diameter_mm','Effective ID','mm',5)]),
        _module('sif_tees','三通、支接与SIF','SIF&TEES',[_field('node','Node',None,1,value_type='integer'),_field('type','Type',None,2,edit='component',value_type='integer',component_key='tee_type'),
                _field('sif_in_plane','SIF in-plane',None,3,edit='component'),_field('sif_out_plane','SIF out-plane',None,4,edit='component'),_field('weld_mismatch_mm','Weld d','mm',5),
                _field('fillet_mm','Fillet','mm',6),_field('pad_thickness_mm','Pad Thk','mm',7,edit='component'),_field('fitting_outer_radius_mm','Ftg Ro','mm',8,edit='component'),_field('crotch_radius_mm','Crotch R','mm',9,edit='component'),
                _field('weld_id','Weld ID',None,10),_field('B1','B1',None,11),_field('B2','B2',None,12),_field('index_in_plane','Ii',None,13),_field('index_out_plane','Io',None,14),
                _field('sif_torsion','it',None,15),_field('sif_axial','ia',None,16),_field('sif_pressure','ip',None,17),_field('index_pressure','Ip',None,18),
                _field('index_axial','Ia',None,25),_field('index_torsion','It',None,26)],'partial',max_records_per_element=2),
        _module('restraints','约束与连接节点','RESTRANT',[_field('items','约束列表',value_type='array',edit='restraints'),
                *[_field(k,g,u,i+1,value_type='integer' if k in ('node','connecting_node') else ('string' if k=='type' else 'number')) for i,(k,g,u) in enumerate(
                    (('node','Node',None),('type','Type',None),('stiffness','Stif','按平移/转动解释'),('gap','Gap','mm/deg'),('friction','Mu',None),('connecting_node','CNode',None),('cos_x','cosX',None),('cos_y','cosY',None),('cos_z','cosZ',None)))]],
                'implemented_subset',note='最多6项/辅助组；目前类型以cii_v2.RESTRAINT_CODES为准。'),
        _module('hangers','弹簧吊架','MISCEL_1 hangers',[_field(k,g,u) for k,g,u in (
            ('node','Node',None),('connecting_node','CNode',None),('table','Hanger Table',None),('number','No. Hangers',None),('stiffness','Spring Rate','N/mm'),
            ('allowable_variation','Allowed Load Variation','%'),('rigid_displacement_mm','Rigid Displacement','mm'),('space_mm','Available Space','mm'),
            ('cold_load_n','Cold Load','N'),('hot_load_n','Hot Load','N'),('operating_load_n','User Operating Load','N'),('max_travel_mm','Max Travel','mm'),
            ('multiload_option','Multi Load Case Option',None),('hardware_weight_kg','Hardware Weight','kg'),('constant_effort_n','Constant Effort Load','N'),('tag','Tag',None))]),
        _module('flexible_nozzles','柔性管嘴','MISCEL_1 VFLEX',[_field(k,g,u) for k,g,u in (
            ('node','Nozzle Node',None),('vessel_node','Vessel/Tank Node',None),('type','WRC297/API650/PD5500/Custom',None),('nozzle_od_mm','Nozzle OD','mm'),
            ('nozzle_wall_mm','Nozzle Wall','mm'),('vessel_od_mm','Vessel OD','mm'),('vessel_wall_mm','Vessel Wall','mm'),('pad_mm','Pad Thk','mm'),
            ('distance_1_mm','Stiffener Distance 1','mm'),('distance_2_mm','Stiffener Distance 2','mm'),('vessel_direction','Vessel Axis',None),
            ('vessel_temperature_c','Vessel Temperature','degC'),('vessel_material','Vessel Material',None),('custom_stiffness','Custom Stiffness','按自由度解释'))],
                note='上游设备接口代理不等于已定义柔性管嘴。'),
        _module('displacements','强制位移','DISPLMNT',[_field('node','Node',value_type='integer'),_field('vectors','D1..D9 六自由度',value_type='array',items_schema=vector_schema)],
                note='每单元最多2节点，每节点9组DX/DY/DZ/RX/RY/RZ；9999.99代表自由或未定义，不能写成0位移。'),
        _module('flange_check','法兰校核','FLANGES',[_field(k,g,u) for k,g,u in (
            ('end','From/To/Both',None),('method','PEQ/ASME NC',None),('circle_diameter_mm','Gasket/Bolt Circle','mm'),('bolt_area_mm2','Bolt Area','mm2'),
            ('cold_yield_mpa','SYC','MPa'),('hot_yields_mpa','SY1..SY9','MPa'),('class_name','Class',None),('rating_temperatures_c','24点温压曲线T','degC'),('rating_pressures_mpa','24点温压曲线P','MPa'))],
                note='刚性法兰图形不等于执行法兰承载校核。'),
        _module('nozzle_limits','设备/管嘴载荷限制','EQUIPMNT',[_field(k,g,u,i+1) for i,(k,g,u) in enumerate(
            (('node','Node',None),('fx_n','FX limit','N'),('fy_n','FY limit','N'),('fz_n','FZ limit','N'),('mx_nm','MX limit','N*m'),('my_nm','MY limit','N*m'),('mz_nm','MZ limit','N*m'),
             ('cos_x','cosX',None),('cos_y','cosY',None),('cos_z','cosZ',None),('flange_rating','Flange Rating',None),('method','Comparison Method',None)))],max_records_per_element=2),
        _module('forces_moments','节点力与力矩','FORCMNT',[_field('node','Node',value_type='integer'),_field('vectors','F1..F9的FX/FY/FZ/MX/MY/MZ',value_type='array',items_schema=vector_schema)],
                'document_import_only', note='TXT/PDF文档导入支持最多2节点/单元、F1-F9；面板更新尚未开放。F1与许用折减系数F1不同。'),
        _module('uniform_loads','均布/重力倍数载荷','UNIFORM',[_field('vectors','UX/UY/UZ/G旗标1..9',value_type='array')],
                note='沿后续单元分配，未勾选新辅助记录不代表荷载消失。旧手册中性表仍含三向量描述，当前不据此自动写入。'),
        _module('wind_wave','风与波浪系数','WIND',[_field(k,g,u,i+1) for i,(k,g,u) in enumerate(
            (('mode','Wind/Wave/Off',None),('shape_drag','Shape Factor / Cd',None),('added_mass','Ca',None),('lift','Cl',None),('marine_growth_mm','Marine Growth','mm'),('marine_growth_density_kg_m3','Marine Density','kg/m3')))],
                note='环境系数与荷载编辑器里的风谱、波浪和工况是两个层次，目前均未自动适配。'),
        _module('offsets','单元端偏置','OFFSETS',[_field(f'{end}_{axis}_mm',f'{end} offset {axis.upper()}','mm',i*3+j+1) for i,end in enumerate(('from','to')) for j,axis in enumerate(('x','y','z'))]),
        _module('units','单位与坐标约定','UNITS + COORDS',[_field(k,g,value_type='string') for k,g in (
            ('unit_system','Units File'),('length','单元长度'),('global_coordinate','全局坐标'),('pressure','压力/应力'),('temperature','温度'),('mass','质量'),('force','力'),('input_moment','输入力矩'),('output_moment','输出力矩'))],'writer_constants'),
        _module('execution_options','原生执行参数','MISCEL_1',[_field(k,g) for k,g in (
            ('print_rigids','Print Forces on Rigids'),('print_alphas','Print Alphas/Pipe Properties'),('bourdon_effect','Bourdon Pressure Effects'),('branch_prompts','Branch/Coordinate Prompts'),
            ('thermal_bowing','Thermal Bowing Delta T'),('liberal_allowable','Use Liberal Stress Allowable'),('uniform_g_default','Uniform Load in Gs'),('pressure_stiffening','Pressure Stiffening'),
            ('frp_expansion','FRP Expansion x1e6'),('frp_shear_ratio','FRP Shear Ratio'),('laminate_type','Laminate Type'),('north_arrow','North Arrow'))],'writer_constants',
                note='列出当前写入常数，不代表已按项目设置，也不表示这些开关适用于所有材料和规范。'),
        _module('load_cases','实际荷载组合','静态Load Case Editor',[_field('planned_cases','计划工况',value_type='array')],'planned_only',
                note='cards.json中的计划组合不是原生已执行工况；须与Load Case Report对照。'),
    ]
    for module in modules:
        for field in module['fields']:
            if field.get('edit_route')=='case' and (field['case']>1 or field['card_key'] not in ('temperature_cases_c','pressure_cases_mpa')):
                field['schema']['type']=['number','null']
            if 'items_schema' in field:field['schema']=deepcopy(field.pop('items_schema'))
            if field['id'] in ('tag','class_name'):field['schema']['type']='string'
            if module['id']=='rigid' and field['id']=='rigid_type':field['schema']['enum']=list(cii_v2.RIGID_TYPE_NAMES)
            if module['id']=='rigid' and field['id']=='weight_state':field['schema']['enum']=['missing','provided','assumed','intentional_zero']
            if field['id'] in ('hot_yields_mpa','rating_temperatures_c','rating_pressures_mpa','custom_stiffness'):
                field['schema']={'type':'array','items':{'type':'number'}}
            if module['id']=='uniform_loads':
                field['schema']={'type':'array','maxItems':9,'items':{'type':'object','properties':{
                    **{k:{'type':'number'} for k in ('x','y','z')},'g_factor':{'type':'boolean'}},'additionalProperties':False}}
            field['writable'] = bool(field.get('edit_route'))
            field['write_status'] = ('implemented_native_unverified' if field['writable'] else
                                     'not_implemented' if module['write_status']=='not_implemented' else 'read_only_prepared')
            field['native_verified'] = False
            if field['id']=='material_description':field['write_status']='metadata_only'
    return modules


def list_modules():
    """列出GUI对应项和真实支持边界，未实现的模块同样列出但不伪装可写。"""
    return {'schema':SCHEMA,'target':'CAESAR II 2019 / 11.00','manual':MANUAL,'indexing':'native_index_1_based均为1起始；CII与GUI展示单位不同。',
            'modules':deepcopy(_catalog()), 'notes':['本接口读取的是已准备卡片，不是直接读取当前GUI，也不替代NTXT/原生_A核验。',
                'GUI空白可能继承上一单元；未请求的温压槽位不能自动标成工程缺项，更不能当0℃。',
                '部分模块只建立字段目录，尚未实现原生写入；compile_changes会拒绝这些字段。']}


def _context(payload, element_id):
    if not isinstance(payload,dict) or isinstance(element_id,bool) or not isinstance(element_id,int) or element_id<=0:
        raise ValueError('请提供卡片对象及正整数单元编号。')
    model=payload.get('source_model',{})
    matches=[e for e in model.get('elements',[]) if e.get('id',e.get('ELMT'))==element_id]
    if len(matches)!=1:raise ValueError('单元不存在或编号不唯一。')
    e=deepcopy(matches[0]); legacy='n1' not in e
    if legacy:
        for new,old in (('n1','N1'),('n2','N2'),('dx','DX'),('dy','DY'),('dz','DZ'),('diameter_mm','DIAM'),('thickness_mm','THK')):e[new]=e[old]
        e.setdefault('kind','pipe')
    scope=payload.get('conditions',{}).get(e.get('branch'),payload.get('conditions',{}).get(e.get('pipe'),{}))
    cards=scope.get('cards',payload.get('cards',{})); provenance=scope.get('provenance',payload.get('provenance',{}))
    return model,e,cards,provenance,legacy


def _record(value=None, source='not_requested', missing=False, default=False, state='prepared', note='', **extra):
    return {'value':value,'source':source,'missing':missing,'default':default,'state':state,'native_verified':False,'note':note,**extra}


def _case_record(cards, provenance, field, legacy):
    """按槽读取；None的回退语义来自实际writer，不补未请求的温压工况。"""
    canonical=field['card_key']; slot=field['case']-1
    scalar, fallback=CASE_FIELDS[canonical]
    if legacy and slot and canonical in ('temperature_cases_c','pressure_cases_mpa','hot_elastic_modulus_mpa'):
        return _record(state='not_requested_or_native_inherited',note='旧直管writer未适配此独立槽位。')
    values=cards.get(canonical)
    explicit=values[slot] if isinstance(values,list) and slot<len(values) else None
    if explicit is not None and not legacy:
        p=provenance.get(canonical,{})
        return _record(explicit,p.get('source','explicit_cards'),p.get('missing',False),p.get('missing',False),
                       raw=p.get('raw',values),case=slot+1,note='显式槽位；尚未对照原生输入回显。')
    if canonical in ('temperature_cases_c','pressure_cases_mpa'):
        if slot==0 and scalar in cards:
            p=provenance.get(scalar,{})
            return _record(cards[scalar],p.get('source','explicit_cards'),p.get('missing',False),p.get('missing',False),
                           raw=p.get('raw',cards[scalar]),note='首槽按解析后的标量条件写入。')
        return _record(state='not_requested_or_native_inherited',planned_native_blank=True,
                       note='此槽未请求，writer保持原生空值；不当作0℃或缺少工程输入，不据此新增工况。')
    if canonical=='stress_range_reduction_factors':
        return _record(1.0,fallback,default=True,note='未独立提供此F槽位；现有writer采用1，须按规范确认。')
    if scalar in cards:
        return _record(cards[scalar],fallback,default=True,
                       inherited_from=scalar,note='未独立提供此槽位，现有writer复制冷态值；不是已确认的高温性能。')
    return _record(state='unknown_prepared_value',note='基础卡片本身缺少回退值，不能虚构。')


def _rigid_field(model, element, key, representation):
    """当前单元重量与源总重使用不同字段；物理身份与图形请求使用不同来源。"""
    facts=component_representation.weight_details(model,element)
    peers=[x for x in model['elements'] if x.get('kind')=='rigid' and x.get('source')==element.get('source')]
    peer_facts=[component_representation.weight_details(model,x) for x in peers]
    total=math.fsum(p['weight_kg'] for p in peer_facts) if all(p['weight_kg'] is not None for p in peer_facts) else None
    identity=element.get('native_identity') or (representation or {}).get('native_identity')
    if key=='source_ref':return _record(element.get('source'),'e3d_source_reference')
    if key=='source_type':return _record(element.get('source_type'),'e3d_source_type',note='原始TYPE保持不变；不把图形覆盖当成物理源类型变化。')
    if key=='source_type_name':return _record(component_representation.SOURCE_TYPE_NAMES.get(str(element.get('source_type')).upper(),str(element.get('source_type') or '未提供')),'source_type_translation')
    if key=='native_identity':return _record(deepcopy(identity),('e3d_native_identity' if element.get('native_identity_verified') is True else 'upstream_identity_unverified') if identity else 'not_provided',
                                           state='source_identity' if identity else 'not_available',identity_verified=element.get('native_identity_verified') is True,
                                           note='E3D目录身份；是否经过IDF关联与指纹检查单列，不是CAESAR当前存储的回读结果。')
    if key=='rigid_type':
        number,origin=cii_v2._rigid_type(element);label=cii_v2.RIGID_TYPE_NAMES[number]
        source='call_override' if origin=='explicit_override' and 'rigid_type' in element.get('component_override_fields',[]) else origin
        return _record(number,source,default=origin=='unspecified_default',label=label,classification_source=origin,
                       note=f'{label}；这是图形请求，不改变源TYPE，也不证明重量资料完整。')
    if key=='weight_state':return _record(facts['weight_state'],facts['weight_source'],physical_review_required=facts['physical_review_required'],note='provided仅表示数值已提供，不是工程审签。')
    if key=='construction_element':return _record(facts['construction_element'],'writer_weight_semantics',physical_review_required=facts['physical_review_required'],
                                                  note='零/空Rigid Weight为构造刚性段，不加入介质、保温、护层和耐火内衬重量。')
    if key in ('source_total_weight_kg','element_weight_kg','weight_kg'):
        is_total=key=='source_total_weight_kg'
        missing=any(p['missing'] for p in peer_facts) if is_total else facts['missing']
        assumed=any(p['assumed'] for p in peer_facts) if is_total else facts['assumed']
        default=any(p['default'] for p in peer_facts) if is_total else facts['default']
        origins={p['weight_source'] for p in peer_facts}
        origin=next(iter(origins)) if is_total and len(origins)==1 else 'mixed_prepared_sources' if is_total else facts['weight_source']
        return _record(total if is_total else facts['weight_kg'],origin,missing,default,
                       source_total_kg=total,element_weight_kg=facts['weight_kg'],
                       weight_state=facts['weight_state'],assumed=assumed,
                       construction_element=any(p['construction_element'] for p in peer_facts) if is_total else facts['construction_element'],
                       physical_review_required=any(p['physical_review_required'] for p in peer_facts) if is_total else facts['physical_review_required'],
                       value_provided=all(p['value_provided'] for p in peer_facts) if is_total else facts['value_provided'],
                       weight_reference=deepcopy(facts['weight_reference']),component_role=facts['component_role'],
                       read_scope='source_component_total' if is_total else 'element_share',
                       edit_scope='source_component_total' if key!='element_weight_kg' else 'read_only',
                       note='；'.join(dict.fromkeys(r for p in (peer_facts if is_total else [facts]) for r in p['reasons'])) or '本体重量已提供；不含介质和外层附加重量，尚须工程确认。')
    return _record(state='unknown_prepared_value')


def read_modules(cards_payload, element_id, native_rigids=None):
    """展示选定单元的准备值、来源和未实现项；绝不把空白继承当成缺失。"""
    model,e,cards,provenance,legacy=_context(cards_payload,element_id)
    output=list_modules();output.update({'element_id':element_id,'pipe':e.get('pipe'),'branch':e.get('branch'),'input_kind':'prepared_cards', 'engineering_ready':False})
    if cards_payload.get('document_input') is True:
        from document_workflow import DOCUMENT_AUXILIARY_FIELDS
        output['document_update_route'] = {
            'function':'caesar_update_document_cards', 'element_selector':str(element_id),
            'element_overrides':['diameter_mm','thickness_mm','weight_kg','conditions'],
            'auxiliary_overrides':{key:sorted(value) for key,value in DOCUMENT_AUXILIARY_FIELDS.items()
                                   if key not in ('bend','rigid','reducer') or key==e['kind']},
            'force_components':['fx_n','fy_n','fz_n','mx_nm','my_nm','mz_nm'],
            'list_semantics':'辅助列表整组替换；[]清空；未请求F槽位null，已请求槽位需六个SI分量。',
            'source_unchanged':True, 'generic_module_update_supported':False,
            'note':'字段的通用edit_route不能直接用于文档任务；通过上述文档入口新增修订并实际重新写CII。'}
        from execution_options import DEFAULTS
        output['document_update_route']['execution_overrides'] = sorted(DEFAULTS)
        output['document_update_route']['execution_note'] = '只写MISCEL_1已适配执行项；ambient_f须与conditions安装温度一致；不包括72项CFG或静态组合。'
    representation=None
    if not legacy and e.get('kind')=='rigid':
        audit=component_representation.audit_by_source(cards_payload,native_rigids)
        representation=next((s for s in audit['sources'] if s['source']==e.get('source')),None)
        output['rigid_representation']=deepcopy(representation)
    positions={n['id']:n['xyz_mm'] for n in model.get('nodes',[])}
    if legacy:positions={int(k):v for k,v in model.get('relative_nodes_mm',{}).items()}
    for module in output['modules']:
        kind=module['id'];module['applicable']=kind not in ('bend','rigid','reducer') or e['kind']==kind
        relevant=[r for r in model.get('tees',[]) if r.get('node') in (e['n1'],e['n2'])] if kind=='sif_tees' else [r for r in cards_payload.get('restraints',[]) if r.get('node') in (e['n1'],e['n2'])] if kind=='restraints' else []
        if kind=='forces_moments':
            element_nodes={e['n1'],e['n2']}|{r['node'] for r in e.get('bend_intermediate_nodes',[])}
            relevant=[r for r in model.get('forces',[]) if r.get('node') in element_nodes]
        if legacy and kind=='restraints' and cards.get('anchor_node') in (e['n1'],e['n2']):
            relevant=[{'node':cards['anchor_node'],'type':'ANC','source':'explicit_cards','assumed':bool(cards_payload.get('demo'))}]
        module['configured'] = module['applicable'] and module['write_status']!='not_implemented'
        if kind in ('restraints','sif_tees','forces_moments'):module['configured']=bool(relevant)
        if relevant:module['records']=deepcopy(relevant)
        for field in module['fields']:
            key=field['id'];card_key=field.get('card_key')
            if legacy and field.get('edit_route') in ('component','case'):
                field['writable']=field.get('edit_route')=='case' and field.get('case')==1 and card_key in ('temperature_cases_c','pressure_cases_mpa')
            elif legacy and field.get('edit_route')=='condition':
                field['writable']=card_key in cards
            elif legacy and field.get('edit_route') in ('section','restraints'):
                field['writable']=False
            if not module['applicable']:field['writable']=False
            if field.get('edit_route') and not field['writable']:
                field['write_status']='not_applicable' if not module['applicable'] else 'not_supported_by_legacy'
            value=_record(state='not_requested_or_native_inherited',note='没有请求此槽位；GUI可能显示继承值，不能从空白推断缺项。')
            if module['write_status']=='not_implemented':value=_record(source='not_implemented',state='unmapped',note='模块尚未适配，不提供虚构值。')
            if not module['applicable']:value=_record(source='not_applicable',state='not_applicable')
            elif kind=='rigid':value=_rigid_field(model,e,key,representation)
            elif kind=='forces_moments' and relevant:
                owners={row['id']:row for row in model.get('elements',[])}
                origins=['call_override' if owners.get(r.get('element_id'),{}).get('provenance',{}).get('auxiliary.forces',{}).get('source')=='call_override'
                         else 'document' if cards_payload.get('document_input') else 'prepared_model' for r in relevant]
                value=_record([r['node'] if key=='node' else r['cases'] for r in relevant],
                    origins[0] if len(set(origins))==1 else 'mixed_prepared_auxiliary', sources=origins,
                    note='逐节点F1-F9槽位见records，单位N和N·m；这是准备卡片，不是原生回显。')
            elif field.get('edit_route')=='case':value=_case_record(cards,provenance,field,legacy)
            elif card_key and card_key in cards and cards[card_key] is not None:
                p=provenance.get(card_key,{})
                value=_record(cards[card_key],p.get('source','explicit_cards'),p.get('missing',False),p.get('missing',False),note=p.get('reason','已准备值，尚须对照原生回显。'),raw=p.get('raw',cards[card_key]))
            elif kind in ('geometry','section','bend','rigid','reducer') and key in e:
                missing=[m for m in model.get('missing_fields',[]) if m.get('source')==e.get('source') and (m.get('field')==key or (key=='weight_kg' and m.get('field')=='closure_weight_kg') or m.get('field','').endswith('.outside_diameter_mm' if key=='diameter_mm' else '.wall_thickness_mm' if key=='thickness_mm' else '\0'))]
                assumed=bool(missing) or (key=='weight_kg' and e.get('weight_assumed',False))
                default_origin='document_geometry' if e.get('source_origin')=='document' else 'e3d_geometry'
                origin='call_override' if key in e.get('component_override_fields',[]) else e.get('weight_source',default_origin) if key=='weight_kg' else e.get('section_sources',{}).get(key,default_origin)
                value=_record(e[key],origin,assumed,assumed,note=missing[0]['reason'] if missing else '按上游/截面映射准备；辅助卡片尚未单独原生回读。')
            elif kind=='global_coordinates':
                end,axis,_=key.split('_');point=positions.get(e['n1' if end=='from' else 'n2'])
                if point is not None:value=_record(point['xyz'.index(axis)],'source_geometry',note='源世界坐标，不是本函数的原生回读结果。')
            elif kind=='allowable_stress' and legacy and key.startswith('SH') and 'allowable_mpa' in cards:
                value=_record(cards['allowable_mpa'],'writer_common_allowable_copy',default=True,note='当前所有SH共用allowable_mpa，不是逐温度查表所得。')
            elif kind=='allowable_stress' and key=='Eff':
                value=_record(1.0,'writer_constant',default=True,note='代码当前固定写1，需按规范及项目资料确认。')
            elif kind=='section' and key=='plus_mill_tolerance_percent':value=_record(0.0,'writer_constant',default=True)
            elif kind=='section' and key.startswith('orientation_'):value=_record(None,'writer_undefined_sentinel',state='native_undefined',planned_native_value=9999.99)
            elif kind=='weld':value=_record({'wL':1.0,'seam_weld':False,'hydro_pressure_mpa':0.0}[key],'writer_constant',default=True,note='兼容默认值；不代表焊接强度或水压条件已确认。')
            elif kind=='medium_insulation' and key not in ('fluid_density_kg_m3','insulation_mm','insulation_density_kg_m3'):value=_record(0.0,'writer_constant',default=True,note='未提供时保持现有writer零值；须确认是否实际存在该层。')
            elif kind=='allowable_stress' and key in ('Fac','Pvar'):value=_record(0.0,'writer_constant',default=True,note='当前writer未独立设置该规范相关字段。')
            elif kind=='bend' and module['applicable']:
                constant={'bend_flange_count':0,'miter_cuts':0,'seam_weld':0,'k_factor':0,'wL':1,'overlay_thickness_mm':0}
                if key=='fitting_thickness_mm':value=_record(e['thickness_mm'],'writer_section_wall_copy',default=True)
                elif key in constant:value=_record(constant[key],'writer_constant',default=True)
            elif kind=='reducer' and module['applicable'] and key in ('r1_mm','r2_mm','reducer_alpha_deg'):value=_record(0.0,'writer_constant',default=True)
            elif kind=='restraints' and key=='items':value=_record(relevant,'prepared_restraints',any(r.get('assumed',False) for r in relevant),any(r.get('assumed',False) for r in relevant))
            elif kind in ('restraints','sif_tees') and relevant:
                canonical=field.get('component_key',key)
                origins=['call_override' if canonical in r.get('component_override_fields',[]) else r.get('source_kind','prepared_auxiliary') for r in relevant]
                assumptions=[bool(r.get('assumed',False)) and origin!='call_override' for r,origin in zip(relevant,origins)]
                value=_record([r.get(key) for r in relevant],origins[0] if len(set(origins))==1 else 'mixed_prepared_auxiliary',any(assumptions),any(assumptions),
                              sources=origins,note='逐条值见records；None可能由原生规范计算或继承，不能自行补0。')
            elif kind=='load_cases' and key=='planned_cases':value=_record(cards_payload.get('load_cases_to_run',[]),'planned_only',state='planned_not_executed',note='计划组合，不表示已写入原生荷载编辑器或已求解。')
            elif kind=='units':
                labels={'unit_system':'ENGLISH','length':'in','global_coordinate':'ft','pressure':'psi','temperature':'degF','mass':'lbm','force':'lbf','input_moment':'in*lbf','output_moment':'ft*lbf'}
                value=_record(labels[key],'writer_units',note='接口当前单位约定；仍须对照原生实际单位标签。')
            elif kind=='execution_options':
                values={'print_rigids':0 if legacy else 1,'print_alphas':0,'bourdon_effect':0,'branch_prompts':0,'thermal_bowing':0,'liberal_allowable':0,'uniform_g_default':0,
                        'pressure_stiffening':0,'frp_expansion':0 if legacy else 12,'frp_shear_ratio':0 if legacy else .25,'laminate_type':0 if legacy else 3,'north_arrow':3}
                value=_record(values[key],'writer_constant',default=True)
            field['current']=value
    return output


def compile_changes(cards_payload, element_id, changes):
    """只编译现有API确实能接收的修改；返回作用范围，不修改文件或补工程值。"""
    if cards_payload.get('document_input') is True:
        raise ValueError('文档任务请调用caesar_update_document_cards的element_overrides/auxiliary_overrides；此通用模块编译器不绕过文档来源及修订记录。')
    model,e,cards,_,legacy=_context(cards_payload,element_id)
    if not isinstance(changes,dict) or not changes:raise ValueError('changes必须为非空模块修改对象。')
    modules={m['id']:m for m in _catalog()};condition_values={};global_values={};section_values={};component_values={};restraints=None;notes=[]
    for module_id,values in changes.items():
        if module_id not in modules or not isinstance(values,dict) or not values:raise ValueError(f'未知模块或无效修改：{module_id}')
        fields={f['id']:f for f in modules[module_id]['fields']}
        for key,value in values.items():
            if key not in fields:raise ValueError(f'{module_id}包含未知字段：{key}')
            field=fields[key];route=field.get('edit_route')
            if not route:raise ValueError(f'{module_id}.{key}尚未开放准确的原生修改；不能仅因GUI有该框就假称已适配。')
            if route=='case':
                canonical=field['card_key'];slot=field['case']-1
                scalar=CASE_FIELDS[canonical][0]
                if legacy:
                    if slot or canonical not in ('temperature_cases_c','pressure_cases_mpa'):raise ValueError('旧直管入口未适配独立多工况槽位。')
                    condition_values[scalar]=conditions._parse(value,scalar,scalar)
                    continue
                if value is None and slot==0 and canonical in ('temperature_cases_c','pressure_cases_mpa'):raise ValueError('首温压槽不能用None删除，需提供明确标量条件。')
                old=condition_values.get(canonical,cards.get(canonical,[]))
                if old is None:old=[]
                if not isinstance(old,list) or len(old)>9:raise ValueError('已有多工况数组无效，不能静默替换。')
                updated=deepcopy(old)
                updated += [None]*(slot+1-len(updated));updated[slot]=value
                parsed=conditions._parse(updated,canonical,canonical)
                condition_values[canonical]=parsed
                # 同源数组首项优先标量。同步首项以免旧数组遮盖用户新设的T1/P1。
                if slot==0 and scalar and canonical in ('temperature_cases_c','pressure_cases_mpa'):condition_values[scalar]=parsed[0]
                if value is None:notes.append(f'{module_id}.{key}恢复writer既有继承/未请求语义，不填补工程值。')
            elif route in ('condition','global_condition'):
                canonical=field['card_key']
                if legacy and canonical not in cards:raise ValueError('旧直管工具不接受该字段，请通过复杂管系入口设置。')
                if value is None:raise ValueError('修改不能用None冒充继承或删除已有条件。')
                parsed=conditions._parse(value,canonical,canonical)
                if canonical=='material_id' and (not 1<=parsed<=699 or parsed==21):raise ValueError('当前原生温度模式不支持该材料ID。')
                if canonical=='code_id' and parsed!=3:raise ValueError('当前复杂卡片入口只适配B31.3编号3。')
                (global_values if route=='global_condition' else condition_values)[canonical]=parsed
                if key=='SC_mpa':notes.append('冷态SC修改同时改变未独立提供的SH回退值；已有显式SH槽位保持原值。')
                if key=='material_description':notes.append('材料说明仅保存文字，不按名称选择原生材料库。')
            elif route=='section':
                if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or value<=0:raise ValueError('截面值必须为有限正数，单位mm。')
                section_values[key]=float(value)
            elif route=='component':
                if legacy:raise ValueError('旧直管入口未适配管件覆盖。')
                if module_id=='sif_tees':
                    relevant=[t for t in model.get('tees',[]) if t.get('node') in (e['n1'],e['n2'])]
                    sources={t.get('source') for t in relevant}
                    if len(sources)!=1 or not all(isinstance(s,str) and s.strip() for s in sources):raise ValueError('当前单元未对应唯一三通源；请先选择只关联一个三通源的单元。')
                    source=next(iter(sources))
                else:
                    if e.get('kind')!=module_id:raise ValueError(f'当前单元不是{module_id}，不能修改该管件模块。')
                    source=e.get('source')
                    if not isinstance(source,str) or not source.strip():raise ValueError('当前单元缺少源管件名称。')
                canonical=field.get('component_key',key)
                if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value):raise ValueError('管件字段必须是有限数值，不能使用布尔值。')
                if canonical in ('rigid_type','tee_type'):
                    minimum,maximum=(0,4) if canonical=='rigid_type' else (1,17)
                    if value!=int(value) or not minimum<=value<=maximum:raise ValueError(f'{canonical}须为{minimum}..{maximum}整数。')
                    value=int(value)
                else:
                    minimum=1 if canonical in ('sif_in_plane','sif_out_plane') else 0
                    if value<minimum or canonical in ('bend_radius_mm','second_diameter_mm','second_thickness_mm') and value<=0 or canonical=='reducer_alpha_deg' and value>90:raise ValueError(f'{canonical}数值超出当前原生适配范围。')
                    value=float(value)
                bucket=component_values.setdefault(source,{})
                if canonical in bucket and bucket[canonical]!=value:raise ValueError('同一管件字段的兼容别名给出了不同值，请只保留一个明确修改。')
                bucket[canonical]=value
                if field.get('deprecated'):notes.append('rigid.weight_kg为旧兼容别名，读单元分摊重、写源总重；新调用请使用source_total_weight_kg。')
            elif route=='restraints':
                if legacy:raise ValueError('旧直管入口只接受anchor_node，不能编译复杂约束列表。')
                if not isinstance(value,list):raise ValueError('restraints.items必须是列表。')
                nodes={n['id'] for n in model.get('nodes',[])} if not legacy else set(model.get('relative_nodes_mm',{}))
                nodes={int(n) for n in nodes};provided=[]
                allowed={'node','type','stiffness_n_per_mm','stiffness_nm_per_deg','stiffness_native','gap_mm','gap_deg','friction','connecting_node','direction_cosines','tag','element_id'}
                for item in value:
                    if not isinstance(item,dict) or set(item)-allowed:raise ValueError('约束条目含未知字段。')
                    if type(item.get('node')) is not int or item['node'] not in (e['n1'],e['n2']):raise ValueError('约束须属于当前单元端点。')
                    if type(item.get('connecting_node',0)) is not int or item.get('connecting_node',0) not in nodes|{0}:raise ValueError('约束CNode无效。')
                    if 'element_id' in item and (type(item['element_id']) is not int or item['element_id']!=element_id):raise ValueError('约束关联单元须为当前单元。')
                    for prop in ('stiffness_n_per_mm','stiffness_nm_per_deg','stiffness_native','gap_mm','gap_deg','friction'):
                        if prop in item and (isinstance(item[prop],bool) or not isinstance(item[prop],(int,float)) or not math.isfinite(item[prop])):raise ValueError(f'约束{prop}须为有限数值，不能用布尔值。')
                    if 'direction_cosines' in item and (not isinstance(item['direction_cosines'],(list,tuple)) or any(isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(v) for v in item['direction_cosines'])):raise ValueError('方向余弦须为有限数值数组。')
                    cii_v2._restraint_row(item)
                    provided.append({**deepcopy(item),'source':'call_override','assumed':False})
                restraints=[deepcopy(r) for r in cards_payload.get('restraints',[]) if r.get('node') not in (e['n1'],e['n2'])]+provided
    sections=deepcopy(cards_payload.get('section_overrides',{})) if section_values else None
    components=deepcopy(cards_payload.get('component_overrides',{})) if component_values else None
    affected={element_id}
    for source,values in component_values.items():
        if not isinstance(components,dict) or source in components and not isinstance(components[source],dict):raise ValueError('已有管件覆盖不是合法对象。')
        target=components.setdefault(source,{})
        if 'weight_kg' in values:
            # 新手工重量不能继续携带旧目录行及其假设标记；角色仍保留。
            target.pop('weight_reference',None);target.pop('weight_assumed',None)
        target.update(values)
        matches=[x for x in model['elements'] if x.get('source')==source]
        tee_nodes={t['node'] for t in model.get('tees',[]) if t.get('source')==source}
        affected.update(x['id'] for x in model['elements'] if x.get('source')==source or x['n1'] in tee_nodes or x['n2'] in tee_nodes)
        for match in matches:
            if match.get('kind')=='reducer':
                diameter=values.get('second_diameter_mm',match['second_diameter_mm']);wall=values.get('second_thickness_mm',match['second_thickness_mm'])
                if not 0<wall<diameter/2:raise ValueError('异径管第二壁厚必须小于第二外径一半。')
        if 'weight_kg' in values:notes.append('刚性重量覆盖采用源管件总重；同源拆分单元按长度分摊，不在每段重复整件重量。')
    if section_values:
        dn=e.get('nominal_bore_mm');pipe=e.get('pipe')
        if legacy or not pipe or not isinstance(dn,(int,float)) or not math.isfinite(dn) or dn!=int(dn):raise ValueError('该单元缺少管线/DN映射，不能编译准确截面覆盖。')
        source=e.get('source','').split(':')[0]
        if source in sections:raise ValueError('已有更具体管件截面覆盖，请直接修改该映射，避免管线级设置被悄然遮盖。')
        diameter=section_values.get('diameter_mm',e['diameter_mm']);wall=section_values.get('thickness_mm',e['thickness_mm'])
        if not 0<wall<diameter/2:raise ValueError('壁厚必须小于外径一半。')
        target=sections.setdefault(pipe,{})
        if not isinstance(target,dict):raise ValueError('已有管线截面映射不是对象。')
        if 'diameter_mm' in target or 'outside_diameter_mm' in target or 'thickness_mm' in target or 'wall_thickness_mm' in target:raise ValueError('已有管线平面截面映射，需先明确按DN拆分，不能隐式改其含义。')
        entry=target.setdefault(str(int(dn)),{})
        if not isinstance(entry,dict):raise ValueError('已有DN截面映射不是对象。')
        entry.pop('outside_diameter_mm',None);entry.pop('wall_thickness_mm',None)
        entry.update({'diameter_mm':diameter,'thickness_mm':wall})
        affected.update(x['id'] for x in model['elements'] if x.get('pipe')==pipe and dn in (x.get('nominal_bore_mm'),x.get('second_nominal_bore_mm')))
        notes.append('截面修改作用于当前管线该DN的匹配单元，并非只改当前一格。')
    if global_values:
        old=cards_payload.get('overrides',{})
        if any('ambient_c' in v for bucket in ('pipes','branches') for v in old.get(bucket,{}).values()):raise ValueError('已有分管/分支安装温度覆盖，须先统一全模型安装温度。')
    if legacy:overrides={**condition_values,**global_values}
    else:
        overrides={}
        if condition_values:
            if not e.get('branch'):raise ValueError('当前单元缺少分支，不能确定工况修改范围。')
            overrides['branches']={e['branch']:condition_values}
            affected.update(x['id'] for x in model['elements'] if x.get('branch')==e['branch'])
            notes.append('条件修改作用于当前整个分支。')
        if global_values:overrides['defaults']=global_values;affected.update(x['id'] for x in model['elements'])
    return {'overrides':overrides or None,'section_overrides':sections,'component_overrides':components,'restraints':restraints,'affected_element_ids':sorted(affected),'notes':notes,
            'native_write_verified':False,'engineering_ready':False}
