"""输入面板目录、来源展示与修改范围的离线核验；不启动工程软件。"""

from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import conditions
import input_modules


def bundle():
    cards={**conditions.TRIAL_DEFAULTS,'temperature_c':50.0,'pressure_mpa':0.0}
    model={'nodes':[{'id':i,'xyz_mm':[i*100.0,0.0,0.0]} for i in range(10,90,10)],
           'elements':[], 'tees':[{'node':30,'type':3,'source':'/TEE','assumed':True}],
           'missing_fields':[]}
    for i,kind in enumerate(('bend','pipe','pipe','rigid','rigid','reducer','pipe'),1):
        model['elements'].append({'id':i,'kind':kind,'n1':i*10,'n2':(i+1)*10,
            'dx':1000.0,'dy':0.0,'dz':0.0,'pipe':'/P1','branch':'/P1/B1' if i<7 else '/P1/B2',
            'source':'/VALVE' if kind=='rigid' else f'/PART/{i}', 'source_type':'VALV' if kind=='rigid' else 'TUBE',
            'nominal_bore_mm':80,'diameter_mm':88.9,'thickness_mm':4.0,'bend_radius_mm':120.0,
            'weight_kg':5.0,'second_diameter_mm':60.3,'second_thickness_mm':3.0,'second_nominal_bore_mm':50})
    scope={'cards':cards,'provenance':{
        'pressure_mpa':{'source':'e3d_upstream','missing':False,'raw':'0pascal'},
        'material_description':{'source':'trial_default','missing':True,'raw':None,'reason':'缺少正式材料资料'}}}
    return {'schema':'caesar-network/2','source_model':model,
            'conditions':{'/P1/B1':deepcopy(scope),'/P1/B2':deepcopy(scope)},
            'overrides':{},'section_overrides':{},'component_overrides':{},
            'restraints':[{'node':10,'type':'ANC','assumed':True,'source':'trial_default'},
                          {'node':80,'type':'+Y','assumed':False,'source':'call_override'}],
            'load_cases_to_run':['W+P1 (SUS)']}


def field(payload, module, key):
    return next(f for m in payload['modules'] if m['id']==module for f in m['fields'] if f['id']==key)


def module(payload, key):
    return next(m for m in payload['modules'] if m['id']==key)


class InputModuleCatalogTests(unittest.TestCase):
    def setUp(self):
        self.payload=bundle()

    def test_catalog_covers_gui_modules_with_explicit_support_and_exact_native_slots(self):
        catalog=input_modules.list_modules()
        self.assertEqual({m['id'] for m in catalog['modules']},{'geometry','global_coordinates','section','weld',
            'temperature_pressure','material','medium_insulation','allowable_stress','bend','rigid','reducer',
            'expansion_joint','sif_tees','restraints','hangers','flexible_nozzles','displacements','flange_check',
            'nozzle_limits','forces_moments','uniform_loads','wind_wave','offsets','units','execution_options','load_cases'})
        self.assertGreater(sum(len(m['fields']) for m in catalog['modules']),220)
        for key,index in [('temperature_9_c',18),('pressure_9_mpa',27)]:
            self.assertEqual(field(catalog,'temperature_pressure',key)['native_index_1_based'],index)
        self.assertEqual(field(catalog,'material','hot_modulus_9_mpa')['native_index_1_based'],45)
        self.assertEqual(field(catalog,'weld','wL')['native_index_1_based'],46)
        for key,index in [('SC_mpa',1),('SH1_mpa',2),('SH3_mpa',4),('SH4_mpa',13),('SH9_mpa',18),
                          ('F1',5),('F3',7),('F4',19),('F9',24),('Eff',8),('Sy_mpa',9),('Fac',10),('Pvar',11)]:
            self.assertEqual(field(catalog,'allowable_stress',key)['native_index_1_based'],index)
        self.assertFalse(field(catalog,'hangers','cold_load_n')['writable'])
        self.assertEqual(module(catalog,'hangers')['write_status'],'not_implemented')
        self.assertIn('code-dependent',field(catalog,'allowable_stress','Pvar')['unit'])
        json.dumps(catalog,ensure_ascii=False,allow_nan=False)

    def test_catalog_has_no_shared_mutable_state(self):
        first=input_modules.list_modules();first['modules'][0]['fields'][0]['schema']['type']='wrong'
        self.assertEqual(input_modules.list_modules()['modules'][0]['fields'][0]['schema']['type'],'integer')

    def test_zero_pressure_and_trial_defaults_keep_distinct_provenance(self):
        result=input_modules.read_modules(self.payload,2)
        pressure=field(result,'temperature_pressure','pressure_1_mpa')['current']
        self.assertEqual(pressure['value'],0)
        self.assertEqual(pressure['source'],'e3d_upstream')
        self.assertFalse(pressure['missing']);self.assertFalse(pressure['default'])
        material=field(result,'material','material_description')['current']
        self.assertTrue(material['missing']);self.assertTrue(material['default'])
        self.assertEqual(material['raw'],None)
        self.assertFalse(result['engineering_ready'])
        self.assertTrue(all(not f['current']['native_verified'] for m in result['modules'] for f in m['fields']))

    def test_unrequested_slots_are_not_zero_temperature_or_missing_conditions(self):
        result=input_modules.read_modules(self.payload,2)
        unused=field(result,'temperature_pressure','temperature_2_c')['current']
        self.assertIsNone(unused['value']);self.assertFalse(unused['missing'])
        self.assertEqual(unused['state'],'not_requested_or_native_inherited')
        self.assertTrue(unused['planned_native_blank'])
        self.assertEqual(field(result,'material','hot_modulus_9_mpa')['current']['value'],200000)
        self.assertTrue(field(result,'material','hot_modulus_9_mpa')['current']['default'])
        self.assertEqual(field(result,'allowable_stress','SH9_mpa')['current']['value'],138)
        self.assertEqual(field(result,'allowable_stress','F9')['current']['value'],1)

    def test_explicit_case_values_preserve_none_fallback_and_source(self):
        scope=self.payload['conditions']['/P1/B1']
        scope['cards'].update(temperature_cases_c=[None,100,None,400],pressure_cases_mpa=[None,None,0],
            hot_elastic_modulus_mpa=[None]*8+[150000],hot_allowable_mpa=[None,100],
            stress_range_reduction_factors=[None]*7+[.8])
        scope['provenance']['temperature_cases_c']={'source':'call_override','missing':False,'raw':[None,'100degC',None,400]}
        result=input_modules.read_modules(self.payload,2)
        self.assertEqual(field(result,'temperature_pressure','temperature_1_c')['current']['value'],50)
        self.assertEqual(field(result,'temperature_pressure','temperature_2_c')['current']['value'],100)
        self.assertEqual(field(result,'temperature_pressure','temperature_2_c')['current']['source'],'call_override')
        self.assertEqual(field(result,'temperature_pressure','pressure_3_mpa')['current']['value'],0)
        self.assertEqual(field(result,'material','hot_modulus_9_mpa')['current']['value'],150000)
        self.assertFalse(field(result,'material','hot_modulus_9_mpa')['current']['default'])
        self.assertEqual(field(result,'allowable_stress','SH2_mpa')['current']['value'],100)
        self.assertEqual(field(result,'allowable_stress','F8')['current']['value'],.8)

    def test_optional_material_layers_and_welds_have_real_values_not_fixed_constants(self):
        self.payload['conditions']['/P1/B1']['cards'].update(weld_joint_efficiency=.85,
            weld_strength_reduction_factor=.9,positive_mill_tolerance_percent=2,
            hydrotest_pressure_mpa=3,seam_welded=True,cladding_thickness_mm=.5,
            insulation_cladding_weight_n_per_m=20)
        result=input_modules.read_modules(self.payload,2)
        for mod,key,value in [('weld','wL',.9),('weld','seam_weld',True),('weld','hydro_pressure_mpa',3),
                              ('allowable_stress','Eff',.85),('section','plus_mill_tolerance_percent',2),
                              ('medium_insulation','cladding_mm',.5),('medium_insulation','insulation_cladding_weight_n_per_m',20)]:
            self.assertEqual(field(result,mod,key)['current']['value'],value)
            self.assertFalse(field(result,mod,key)['current']['default'])

    def test_source_world_coordinates_and_unimplemented_modules_never_claim_native_readback(self):
        result=input_modules.read_modules(self.payload,2)
        coordinate=field(result,'global_coordinates','from_x_mm')['current']
        self.assertEqual(coordinate['value'],2000)
        self.assertEqual(coordinate['source'],'source_geometry')
        hanger=field(result,'hangers','cold_load_n')['current']
        self.assertIsNone(hanger['value']);self.assertEqual(hanger['state'],'unmapped')
        self.assertFalse(module(result,'hangers')['configured'])
        self.assertEqual(field(result,'load_cases','planned_cases')['current']['state'],'planned_not_executed')

    def test_rigid_read_exposes_element_weight_and_source_total_separately(self):
        self.payload['source_model']['elements'][3]['component_override_fields']=['weight_kg']
        result=input_modules.read_modules(self.payload,4)
        weight=field(result,'rigid','weight_kg')['current']
        self.assertEqual(weight['value'],5)
        self.assertEqual(weight['source_total_kg'],10)
        self.assertEqual(weight['source'],'call_override')
        self.assertFalse(module(result,'bend')['applicable'])
        self.assertFalse(field(result,'bend','bend_radius_mm')['writable'])

    def test_rigid_module_separates_editable_source_total_from_readonly_element_share(self):
        self.payload['source_model']['elements'][3].update(weight_kg=15,weight_source='call_override',weight_state='provided')
        self.payload['source_model']['elements'][4].update(weight_kg=15,weight_source='call_override',weight_state='provided')
        result=input_modules.read_modules(self.payload,4)
        self.assertEqual(field(result,'rigid','source_total_weight_kg')['current']['value'],30)
        self.assertEqual(field(result,'rigid','element_weight_kg')['current']['value'],15)
        self.assertTrue(field(result,'rigid','source_total_weight_kg')['writable'])
        self.assertFalse(field(result,'rigid','element_weight_kg')['writable'])
        alias=field(result,'rigid','weight_kg')
        self.assertTrue(alias['deprecated']);self.assertEqual(alias['read_scope'],'element_share')
        self.assertEqual(alias['write_scope'],'source_component_total')
        self.assertEqual(alias['replacement'],'source_total_weight_kg')

    def test_rigid_missing_weight_has_default_origin_and_clear_construction_semantics(self):
        for e in self.payload['source_model']['elements'][3:5]:e['weight_kg']=0
        self.payload['source_model']['missing_fields'].append({'source':'/VALVE','field':'weight_kg','missing':True,
                                                              'source_kind':'default','reason':'未提供重量，试算取0。'})
        result=input_modules.read_modules(self.payload,4)
        weight=field(result,'rigid','source_total_weight_kg')['current']
        self.assertEqual(weight['value'],0);self.assertEqual(weight['source'],'trial_default')
        self.assertTrue(weight['missing']);self.assertTrue(weight['default'])
        self.assertTrue(weight['construction_element']);self.assertTrue(weight['physical_review_required'])
        self.assertTrue(field(result,'rigid','construction_element')['current']['value'])
        self.assertEqual(field(result,'rigid','weight_state')['current']['value'],'missing')

    def test_rigid_source_type_native_identity_and_explicit_graphic_label_are_independent(self):
        e=self.payload['source_model']['elements'][3]
        e.update(source_type='INST',rigid_type=4,component_override_fields=['rigid_type'],native_identity={
            'schema':'e3d-native-identity/1','display_kind':'valve','subtype':'control_valve',
            'raw':{'skey':'CVFL5','description':'Control valve'},'evidence':{'component_line':20}})
        # 同源拆分单元保持同一原始TYPE，不因当前图形覆盖改变物理源分类。
        self.payload['source_model']['elements'][4]['source_type']='INST'
        result=input_modules.read_modules(self.payload,4)
        self.assertEqual(field(result,'rigid','source_type')['current']['value'],'INST')
        self.assertEqual(field(result,'rigid','source_type_name')['current']['value'],'仪表')
        self.assertEqual(field(result,'rigid','native_identity')['current']['value']['raw']['skey'],'CVFL5')
        graphic=field(result,'rigid','rigid_type')
        self.assertEqual(graphic['schema']['enum'],[0,1,2,3,4])
        self.assertEqual(graphic['enum_labels'][4],'带法兰阀门')
        self.assertEqual(graphic['current']['label'],'带法兰阀门')
        self.assertIn('带法兰阀门',graphic['current']['note'])
        self.assertEqual(graphic['current']['source'],'call_override')
        self.assertEqual(graphic['current']['classification_source'],'explicit_override')

    def test_legacy_cards_normalize_geometry_but_do_not_invent_independent_hot_slots(self):
        payload={'source_model':{'elements':[{'ELMT':1,'N1':10,'N2':20,'DX':1000,'DY':0,'DZ':0,'DIAM':88.9,'THK':4}],
                               'relative_nodes_mm':{'10':[0,0,0],'20':[1000,0,0]}},
                 'cards':{**conditions.TRIAL_DEFAULTS,'anchor_node':10},'demo':True}
        result=input_modules.read_modules(payload,1)
        self.assertEqual(field(result,'geometry','dx')['current']['value'],1000)
        self.assertEqual(field(result,'global_coordinates','to_x_mm')['current']['value'],1000)
        self.assertEqual(field(result,'material','hot_modulus_1_mpa')['current']['value'],200000)
        self.assertIsNone(field(result,'material','hot_modulus_2_mpa')['current']['value'])
        self.assertFalse(field(result,'material','hot_modulus_2_mpa')['writable'])
        self.assertEqual(field(result,'allowable_stress','SH9_mpa')['current']['value'],138)

    def test_invalid_element_or_unknown_edits_fail_before_any_external_action(self):
        for element_id in (True,0,999):
            with self.subTest(element_id=element_id),self.assertRaises(ValueError):
                input_modules.read_modules(self.payload,element_id)
        for changes in ({},{'made_up':{'value':1}},{'section':{'surprise':1}},
                        {'hangers':{'cold_load_n':100}},{'allowable_stress':{'Pvar':1}},
                        {'material':{'thermal_expansion_per_c':1e-5}},{'geometry':{'dx':2000}}):
            with self.subTest(changes=changes),self.assertRaises(ValueError):
                input_modules.compile_changes(self.payload,2,changes)


class InputModuleChangeTests(unittest.TestCase):
    def setUp(self):
        self.payload=bundle()

    def compile(self,changes,element_id=2):
        return input_modules.compile_changes(self.payload,element_id,changes)

    def test_temperature_pressure_edits_convert_units_and_apply_to_only_current_branch(self):
        result=self.compile({'temperature_pressure':{'temperature_1_c':'212degF','pressure_1_mpa':'10bar'}})
        values=result['overrides']['branches']['/P1/B1']
        self.assertEqual(values['temperature_c'],100)
        self.assertEqual(values['temperature_cases_c'],[100])
        self.assertEqual(values['pressure_mpa'],1)
        self.assertEqual(values['pressure_cases_mpa'],[1])
        self.assertEqual(result['affected_element_ids'],list(range(1,7)))
        self.assertFalse(result['native_write_verified']);self.assertFalse(result['engineering_ready'])

    def test_case_edits_preserve_other_slots_and_first_scalar_cannot_be_shadowed_by_stale_array(self):
        cards=self.payload['conditions']['/P1/B1']['cards']
        cards['temperature_cases_c']=[80,None,200]
        before=deepcopy(self.payload)
        result=self.compile({'temperature_pressure':{'temperature_1_c':90,'temperature_9_c':450},
                             'allowable_stress':{'SH2_mpa':'0.1GPa','F9':'80%'}})
        values=result['overrides']['branches']['/P1/B1']
        self.assertEqual(values['temperature_c'],90)
        self.assertEqual(values['temperature_cases_c'],[90,None,200,None,None,None,None,None,450])
        self.assertEqual(values['hot_allowable_mpa'],[None,100])
        self.assertEqual(values['stress_range_reduction_factors'],[None]*8+[.8])
        self.assertEqual(self.payload,before)

    def test_nullable_extra_case_restores_unrequested_semantics_without_removing_first_condition(self):
        self.payload['conditions']['/P1/B1']['cards']['temperature_cases_c']=[80,100]
        values=self.compile({'temperature_pressure':{'temperature_2_c':None}})['overrides']['branches']['/P1/B1']
        self.assertEqual(values['temperature_cases_c'],[80,None])
        with self.assertRaises(ValueError):self.compile({'temperature_pressure':{'temperature_1_c':None}})

    def test_weld_hot_modulus_and_layers_compile_to_supported_canonical_keys(self):
        result=self.compile({'weld':{'wL':.8,'seam_weld':True,'hydro_pressure_mpa':'30bar'},
                             'section':{'plus_mill_tolerance_percent':2},
                             'material':{'hot_modulus_3_mpa':'180GPa'},
                             'medium_insulation':{'cladding_mm':'0.1cm','insulation_cladding_weight_n_per_m':'0.1N/mm'}})
        values=result['overrides']['branches']['/P1/B1']
        self.assertEqual(values['weld_strength_reduction_factor'],.8)
        self.assertIs(values['seam_welded'],True)
        self.assertEqual(values['hydrotest_pressure_mpa'],3)
        self.assertEqual(values['positive_mill_tolerance_percent'],2)
        self.assertEqual(values['hot_elastic_modulus_mpa'],[None,None,180000])
        self.assertEqual(values['cladding_thickness_mm'],1)
        self.assertEqual(values['insulation_cladding_weight_n_per_m'],100)

    def test_invalid_engineering_numbers_or_unadapted_material_codes_are_rejected(self):
        for changes in ({'temperature_pressure':{'pressure_2_mpa':-1}},
                        {'material':{'hot_modulus_9_mpa':0}}, {'material':{'material_id':21}},
                        {'material':{'elastic_modulus_mpa':True}}, {'allowable_stress':{'F1':1.2}},
                        {'allowable_stress':{'code_id':1}}, {'weld':{'seam_weld':1}},
                        {'section':{'diameter_mm':float('nan')}}):
            with self.subTest(changes=changes),self.assertRaises(ValueError):self.compile(changes)

    def test_ambient_edit_is_global_and_blocks_hidden_branch_overrides(self):
        result=self.compile({'material':{'ambient_c':25}})
        self.assertEqual(result['overrides'],{'defaults':{'ambient_c':25}})
        self.assertEqual(result['affected_element_ids'],list(range(1,8)))
        self.payload['overrides']={'branches':{'/P1/B2':{'ambient_c':30}}}
        with self.assertRaisesRegex(ValueError,'安装温度'):self.compile({'material':{'ambient_c':25}})

    def test_section_edits_preserve_mapping_and_remove_shadowing_aliases_with_explicit_scope(self):
        self.payload['section_overrides']={'/P1':{'80':{'outside_diameter_mm':88.9,'wall_thickness_mm':4,'note':'keep'},
                                                '50':{'diameter_mm':60.3,'thickness_mm':3}}}
        before=deepcopy(self.payload)
        result=self.compile({'section':{'diameter_mm':90,'thickness_mm':5}})
        self.assertEqual(result['section_overrides']['/P1']['80'],{'diameter_mm':90,'thickness_mm':5,'note':'keep'})
        self.assertEqual(result['section_overrides']['/P1']['50'],{'diameter_mm':60.3,'thickness_mm':3})
        self.assertEqual(result['affected_element_ids'],list(range(1,8)))
        self.assertEqual(self.payload,before)
        with self.assertRaisesRegex(ValueError,'壁厚'):self.compile({'section':{'thickness_mm':50}})

    def test_more_specific_or_flat_section_overrides_cannot_silently_hide_user_change(self):
        for mapping in ({'/PART/2':{'diameter_mm':90,'thickness_mm':4}},
                        {'/P1':{'diameter_mm':90,'thickness_mm':4}}):
            self.payload['section_overrides']=mapping
            with self.subTest(mapping=mapping),self.assertRaises(ValueError):
                self.compile({'section':{'diameter_mm':91}})

    def test_rigid_source_weight_is_total_and_merges_other_component_settings(self):
        self.payload['component_overrides']={'/VALVE':{'rigid_type':1},'/PART/1':{'bend_radius_mm':120}}
        before=deepcopy(self.payload)
        result=self.compile({'rigid':{'weight_kg':12,'rigid_type':4}},4)
        self.assertEqual(result['component_overrides'],{'/VALVE':{'weight_kg':12,'rigid_type':4},'/PART/1':{'bend_radius_mm':120}})
        self.assertEqual(result['affected_element_ids'],[4,5])
        self.assertTrue(any('总重' in note for note in result['notes']))
        self.assertEqual(self.payload,before)

    def test_new_source_total_edit_uses_canonical_total_and_legacy_alias_conflicts_fail(self):
        result=self.compile({'rigid':{'source_total_weight_kg':33}},4)
        self.assertEqual(result['component_overrides'],{'/VALVE':{'weight_kg':33}})
        self.assertEqual(result['affected_element_ids'],[4,5])
        legacy=self.compile({'rigid':{'weight_kg':33}},4)
        self.assertTrue(any('兼容别名' in note for note in legacy['notes']))
        with self.assertRaisesRegex(ValueError,'兼容别名'):
            self.compile({'rigid':{'weight_kg':15,'source_total_weight_kg':33}},4)
        with self.assertRaises(ValueError):self.compile({'rigid':{'element_weight_kg':16.5}},4)

    def test_manual_total_replaces_old_weight_reference_but_type_only_keeps_it(self):
        reference={'catalog':'local','row':18,'weight_kg':30}
        self.payload['component_overrides']={'/VALVE':{'weight_kg':30,'weight_reference':reference,
                                                      'weight_assumed':True,'component_role':'physical','rigid_type':1}}
        before=deepcopy(self.payload)
        manual=self.compile({'rigid':{'source_total_weight_kg':33}},4)['component_overrides']['/VALVE']
        self.assertEqual(manual['weight_kg'],33)
        self.assertNotIn('weight_reference',manual);self.assertNotIn('weight_assumed',manual)
        self.assertEqual(manual['component_role'],'physical')
        graphic=self.compile({'rigid':{'rigid_type':4}},4)['component_overrides']['/VALVE']
        self.assertEqual(graphic['weight_reference'],reference);self.assertTrue(graphic['weight_assumed'])
        self.assertEqual(graphic['weight_kg'],30)
        self.assertEqual(self.payload,before)

    def test_bend_reducer_and_tee_edits_use_exact_source_and_supported_card_fields(self):
        self.assertEqual(self.compile({'bend':{'bend_radius_mm':150}},1)['component_overrides'],{'/PART/1':{'bend_radius_mm':150}})
        reducer=self.compile({'reducer':{'second_diameter_mm':63,'second_thickness_mm':3.5,'reducer_alpha_deg':15}},6)
        self.assertEqual(reducer['component_overrides']['/PART/6']['second_diameter_mm'],63)
        tee=self.compile({'sif_tees':{'type':5,'sif_in_plane':2,'pad_thickness_mm':3}},2)
        self.assertEqual(tee['component_overrides'],{'/TEE':{'tee_type':5,'sif_in_plane':2,'pad_thickness_mm':3}})
        self.assertEqual(tee['affected_element_ids'],[2,3])
        with self.assertRaisesRegex(ValueError,'壁厚'):self.compile({'reducer':{'second_thickness_mm':50}},6)
        with self.assertRaises(ValueError):self.compile({'bend':{'bend_radius_mm':150}},2)
        with self.assertRaises(ValueError):self.compile({'rigid':{'rigid_type':True}},4)

    def test_ambiguous_tee_source_is_rejected_instead_of_editing_both_ends(self):
        self.payload['source_model']['tees'].append({'node':20,'source':'/ANOTHER-TEE','type':3})
        with self.assertRaisesRegex(ValueError,'唯一三通'):self.compile({'sif_tees':{'type':5}},2)

    def test_restraint_edits_replace_only_selected_endpoints_and_keep_unrelated_supports(self):
        before=deepcopy(self.payload)
        result=self.compile({'restraints':{'items':[{'node':20,'type':'+Y','gap_mm':2,'friction':.3,'connecting_node':30,'element_id':2}]}},2)
        self.assertEqual([r['node'] for r in result['restraints']],[10,80,20])
        self.assertEqual(result['restraints'][-1]['source'],'call_override')
        self.assertFalse(result['restraints'][-1]['assumed'])
        self.assertEqual(self.payload,before)

    def test_restraint_bad_nodes_units_and_unsupported_fields_are_rejected(self):
        for item in ({'node':80,'type':'ANC'},{'node':20,'type':'Y','connecting_node':999},
                     {'node':20,'type':'Y','friction':True},{'node':20,'type':'Y','element_id':1},
                     {'node':20,'type':'RY','stiffness_n_per_mm':10},
                     {'node':20,'type':'Y','direction_cosines':[1,1,0]},
                     {'node':20,'type':'Y','extra':1}):
            with self.subTest(item=item),self.assertRaises(ValueError):
                self.compile({'restraints':{'items':[item]}})

    def test_legacy_compile_only_supports_existing_scalar_conditions(self):
        old={'source_model':{'elements':[{'ELMT':1,'N1':10,'N2':20,'DX':1000,'DY':0,'DZ':0,'DIAM':88.9,'THK':4}]},
             'cards':{**conditions.TRIAL_DEFAULTS,'anchor_node':10}}
        result=input_modules.compile_changes(old,1,{'temperature_pressure':{'pressure_1_mpa':2}})
        self.assertEqual(result['overrides'],{'pressure_mpa':2})
        for change in ({'temperature_pressure':{'temperature_2_c':80}}, {'material':{'hot_modulus_1_mpa':180000}},
                       {'weld':{'wL':.9}}, {'restraints':{'items':[]}}):
            with self.subTest(change=change),self.assertRaises(ValueError):input_modules.compile_changes(old,1,change)


if __name__=='__main__':
    unittest.main()
