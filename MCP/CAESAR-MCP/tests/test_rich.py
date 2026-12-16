"""整组入口集成检查：不启动CAESAR，不写正式任务或报告目录。"""

from copy import deepcopy
import json
import math
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

import adapter
import conditions
import rich
import upstream

ROOT = Path(__file__).resolve().parents[1]


def sample_bundle():
    return {'schema':'e3d-stress-bundle/1','name':'整组接口试验','units':'mm','axis_order':['E','N','U'],
            'models':[{'pipe':'/P1','pipe_attributes':{'pspec':'/A3B'},'branches':[
                {'name':'/P1/B1','start_mm':[0,0,0],'end_mm':[1000,0,0],'hbore':'80mm','tbore':'80mm',
                 'href':'/EQUIPMENT/N1','tref':'Nulref','temperature':'50degC','pressure':'0pascal','matref':'Nulref','components':[]},
                {'name':'/P1/B2','start_mm':[0,1000,0],'end_mm':[1000,1000,0],'hbore':'80mm','tbore':'80mm',
                 'href':'Nulref','tref':'Nulref','temperature':'50degC','pressure':'0pascal','matref':'Nulref','components':[]}]}],
            'model_conditions':{'/P1':{'boundary_interfaces':[{'name':'/EQUIPMENT/N1','description':'外部设备接口代理'}]}}}


def six_components():
    return {'name':'六组边界试验','nodes':[{'id':10*i+v,'xyz_mm':[i*1000,v,0]} for i in range(6) for v in (1,2)],
            'elements':[{'n1':10*i+1,'n2':10*i+2} for i in range(6)],
            'boundary_nodes':[{'node':1,'name':'/EQ/N1'},{'node':11,'name':'/EQ/N2'}]}


class RichIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.addCleanup(patch.stopall)
        patch.object(adapter,'ROOT',self.root).start()
        patch.object(conditions,'ROOT',self.root).start()
        fake=types.SimpleNamespace(write_network_report=lambda job:str(job/'report-mocked.html'))
        patch.dict(sys.modules,{'network_report':fake}).start()
        self.source=self.root/'source.json'
        self.source.write_text(json.dumps(sample_bundle(),ensure_ascii=False),encoding='utf-8')

    def read(self,path):
        return json.loads(Path(path).read_text(encoding='utf-8'))

    def config(self, settings):
        path=self.root/'installer.json'
        path.write_text(json.dumps(settings,ensure_ascii=False),encoding='utf-8')
        return str(path)

    def test_default_preparation_keeps_zero_pressure_real_temperature_and_missing_provenance(self):
        result=rich.prepare_network(str(self.source))
        path=Path(result['job']); payload=self.read(path/'cards.json')
        self.assertTrue(path.is_relative_to(self.root/'jobs'))
        self.assertTrue((path/'model.cii').is_file())
        self.assertEqual(result['connected_components'],2)
        self.assertFalse(payload['ready_for_engineering_use'])
        self.assertFalse(payload['native_import_verified'])
        for name,resolved in payload['conditions'].items():
            self.assertEqual(resolved['cards']['pressure_mpa'],0)
            self.assertEqual(resolved['cards']['temperature_c'],50)
            self.assertEqual(resolved['provenance']['pressure_mpa']['source'],'e3d_upstream')
            self.assertFalse(resolved['provenance']['pressure_mpa']['missing'])
            self.assertEqual(resolved['provenance']['material_description']['source'],'trial_default')
            self.assertTrue(resolved['provenance']['material_description']['missing'])
        self.assertTrue(all(r['assumed'] for r in payload['restraints']))
        self.assertTrue(any(m['field']=='supports_and_nozzle_limits' for m in payload['source_model']['missing_fields']))

    def test_default_boundary_policy_anchors_each_of_six_components(self):
        model=six_components()
        selected,missing=rich.choose_restraints(model)
        self.assertEqual(len(selected),6)
        self.assertTrue(all(r['source']=='trial_default' and r['assumed'] for r in selected))
        for i in range(6):
            self.assertTrue(any(r['node'] in (10*i+1,10*i+2) for r in selected))
        self.assertEqual(sum(m['field']=='restraint' for m in missing),6)

    def test_require_explicit_boundary_policy_blocks_implicit_defaults(self):
        with self.assertRaisesRegex(ValueError,'显式'):
            rich.choose_restraints(six_components(),installer_settings={'boundary_policy':'require_explicit'})

    def test_confirmed_installer_restraints_preserve_explicit_type_and_provenance(self):
        config=self.config({'schema_version':1,'confirmed':True,'example_only':False,
                            'boundary_policy':'require_explicit','restraints':[{'node':10,'type':'ANC'},{'node':30,'type':'+Y','gap_mm':2}]})
        result=rich.prepare_network(str(self.source),installer_config=config)
        payload=self.read(Path(result['job'])/'cards.json')
        self.assertEqual(len(payload['restraints']),2)
        self.assertEqual(payload['restraints'][1]['type'],'+Y')
        self.assertEqual(payload['restraints'][1]['gap_mm'],2)
        self.assertTrue(all(r['source']=='installer_config' and not r['assumed'] for r in payload['restraints']))

    def test_unconfirmed_installer_restraints_remain_assumed_and_missing(self):
        config=self.config({'confirmed':False,'restraints':[{'node':10,'type':'ANC'}]})
        result=rich.prepare_network(str(self.source),installer_config=config)
        payload=self.read(Path(result['job'])/'cards.json')
        self.assertTrue(payload['restraints'][0]['assumed'])
        self.assertTrue(any(m['field']=='restraint' for m in payload['source_model']['missing_fields']))

    def test_update_creates_isolated_revision_preserving_layered_overrides_and_default_markers(self):
        override={'defaults':{'pressure_mpa':2,'temperature_c':40},'pipes':{'/P1':{'pressure_mpa':3}},
                  'branches':{'/P1/B2':{'temperature_c':80}}}
        initial=rich.prepare_network(str(self.source),overrides=override)
        old=Path(initial['job']);before=(old/'cards.json').read_bytes()
        updated=rich.update_network(str(old),overrides={'branches':{'/P1/B1':{'pressure_mpa':5}}})
        new=Path(updated['job']);p=self.read(new/'cards.json')
        self.assertNotEqual(new,old)
        self.assertEqual(initial['task_job'], updated['task_job'])
        self.assertEqual(initial['revision'], 'r0001')
        self.assertEqual(updated['revision'], 'r0002')
        self.assertEqual([p.name for p in (self.root/'jobs').iterdir()], [Path(initial['task_job']).name])
        self.assertEqual(adapter.job_path(initial['task_job']), new)
        self.assertEqual((old/'cards.json').read_bytes(),before)
        self.assertEqual(p['conditions']['/P1/B1']['cards']['pressure_mpa'],5)
        self.assertEqual(p['conditions']['/P1/B1']['cards']['temperature_c'],40)
        self.assertEqual(p['conditions']['/P1/B2']['cards']['pressure_mpa'],3)
        self.assertEqual(p['conditions']['/P1/B2']['cards']['temperature_c'],80)
        self.assertTrue(all(r['assumed'] for r in p['restraints']))
        self.assertTrue(any(m['field']=='restraint' for m in p['source_model']['missing_fields']))
        self.assertTrue(any(m['field']=='supports_and_nozzle_limits' for m in p['source_model']['missing_fields']))
        self.assertEqual(p['source_model']['elements'],self.read(old/'model.json')['elements'])
        self.assertEqual(self.read(new/'revision.json')['parent_job'],str(old))

    def test_repeated_preparation_reuses_one_task_and_keeps_old_native_file(self):
        first=rich.prepare_network(str(self.source))
        old=Path(first['job'])
        (old/'model.C2').write_bytes(b'old-model-must-not-change')
        second=rich.prepare_network(str(self.source))
        self.assertEqual(first['task_job'],second['task_job'])
        self.assertEqual((old/'model.C2').read_bytes(),b'old-model-must-not-change')
        self.assertEqual(adapter.job_path(first['task_job']),Path(second['job']))

    def test_pressure_only_update_retains_original_installer_material_and_weights(self):
        payload=sample_bundle()
        payload['models'][0]['branches'][0]['components']=[{'name':'/P1/V1','type':'VALV',
            'position_mm':[400,0,0],'arrive_mm':[300,0,0],'leave_mm':[500,0,0],
            'abore':'80mm','lbore':'80mm','atwall':'5mm','ltwall':'5mm','side_ports':{}}]
        self.source.write_text(json.dumps(payload),encoding='utf-8')
        config=self.config({'confirmed':True,'example_only':False,'defaults':{'pipe_density_kg_m3':7900},
                            'component_weights':{'/P1/V1':25}})
        old=Path(rich.prepare_network(str(self.source),installer_config=config)['job'])
        # 安装者随后更改原配置，也不能让一次仅改压力的旧模型版本悄悄换材料/重量。
        Path(config).write_text(json.dumps({'confirmed':True,'defaults':{'pipe_density_kg_m3':8050},
                                            'component_weights':{'/P1/V1':99}}),encoding='utf-8')
        result=rich.update_network(str(old),overrides={'pressure_mpa':1.2})
        new=self.read(Path(result['job'])/'cards.json')
        self.assertEqual(new['conditions']['/P1/B1']['cards']['pipe_density_kg_m3'],7900)
        self.assertEqual(sum(e['weight_kg'] for e in new['source_model']['elements'] if e['kind']=='rigid'),25)

    def test_invalid_conditions_rejected_before_task_generation(self):
        for overrides in ({'pressure_mpa':-1},{'temperature_c':-300},{'unknown':3}, {'poisson_ratio':0.7}):
            with self.subTest(overrides=overrides),self.assertRaises(ValueError):
                rich.prepare_network(str(self.source),overrides=overrides)
        self.assertFalse((self.root/'jobs').exists())

    def test_non_finite_component_weight_is_rejected(self):
        for invalid in (float('nan'),float('inf'),-1):
            model={'elements':[{'kind':'rigid','source':'/V1','dx':100,'dy':0,'dz':0}],'missing_fields':[]}
            with self.subTest(value=invalid),self.assertRaises(ValueError):
                rich._apply_weights(model,{'/V1':invalid})

    def test_component_override_distributes_source_weight_and_does_not_move_nodes(self):
        model={'elements':[{'kind':'rigid','source':'/V1','dx':30,'dy':0,'dz':0},
                           {'kind':'rigid','source':'/V1','dx':70,'dy':0,'dz':0}],
               'tees':[], 'missing_fields':[{'source':'/V1','field':'weight_kg'}]}
        rich._apply_component_overrides(model,{'/V1':{'weight_kg':20,'rigid_type':0}})
        self.assertEqual([e['weight_kg'] for e in model['elements']],[6,14])
        self.assertEqual([e['dx'] for e in model['elements']],[30,70])
        self.assertTrue(all(e['rigid_type']==0 and e['weight_source']=='call_override' for e in model['elements']))
        self.assertEqual(model['missing_fields'],[])

    def test_component_override_rejects_unknown_fields_nonfinite_and_wrong_card(self):
        for fields in ({'unknown':1},{'weight_kg':float('nan')},{'weight_kg':-1},
                       {'rigid_type':True},{'rigid_type':5},{'bend_radius_mm':20}):
            model={'elements':[{'kind':'rigid','source':'/V1','dx':10,'dy':0,'dz':0}], 'tees':[], 'missing_fields':[]}
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                rich._apply_component_overrides(model,{'/V1':fields})

    def test_component_update_preserves_weight_and_explicit_type(self):
        bundle=sample_bundle()
        bundle['models'][0]['branches'][0]['components']=[{'name':'/P1/V1','type':'VALV',
            'position_mm':[400,0,0],'arrive_mm':[300,0,0],'leave_mm':[500,0,0],
            'abore':'80mm','lbore':'80mm','atwall':'5mm','ltwall':'5mm','side_ports':{}}]
        self.source.write_text(json.dumps(bundle),encoding='utf-8')
        old=rich.prepare_network(str(self.source),component_overrides={'/P1/V1':{'weight_kg':25,'rigid_type':4}})
        new=rich.update_network(old['task_job'],overrides={'pressure_mpa':1.2})
        payload=self.read(Path(new['job'])/'cards.json')
        self.assertEqual(payload['component_overrides'],{'/P1/V1':{'weight_kg':25,'rigid_type':4}})
        rigid=next(e for e in payload['source_model']['elements'] if e['kind']=='rigid')
        self.assertEqual((rigid['weight_kg'],rigid['rigid_type']),(25,4))
        for invalid in ([], {'/P1/V1':[]}, {'/P1/V1':''}, {'/P1/V1':{}}, {'':{'weight_kg':2}}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                rich.update_network(new['job'],component_overrides=invalid)

    def test_explicit_tee_type_keeps_sif_and_flexibility_review(self):
        model={'elements':[], 'tees':[{'source':'/T1','type':3,'node':10}],
               'missing_fields':[{'source':'/T1','field':'tee_code_type','reason':'Type, SIF and flexibility unconfirmed'}]}
        rich._apply_component_overrides(model,{'/T1':{'tee_type':5}})
        self.assertEqual(model['tees'][0]['type'],5)
        self.assertTrue(any(m['field']=='tee_flexibility_sif_review' and m['missing'] for m in model['missing_fields']))

    def test_explicit_restraint_node_must_exist(self):
        with self.assertRaisesRegex(ValueError,'节点'):
            rich.prepare_network(str(self.source),restraints=[{'node':999,'type':'ANC'}])

    def test_live_exercise8_bundle_mapping_and_operating_conditions(self):
        pointer=ROOT/'runs'/'latest-e3d-bundle.json'
        if not pointer.is_file():
            self.skipTest('本机live交换包验收：当前环境没有导出指针。')
        bundle=Path(self.read(pointer)['bundle'])
        if not bundle.is_file():
            self.skipTest('本机live交换包验收：原生E3D导出文件不在当前环境。')
        raw=upstream.load_e3d_report(bundle)
        model=upstream.build_stress_geometry(bundle)
        self.assertEqual((len(model['elements']),len(model['nodes']),len(model['connected_components'])),(329,330,6))
        self.assertEqual(model['statistics']['components'],275)
        self.assertEqual(sum(m['operation']=='component_to_stress_model' for m in model['mapping']),275)
        self.assertEqual(len(model['boundary_nodes']),13)
        self.assertTrue(any(m.get('source_type')=='PIPCA' for m in model['mapping']))
        resolved=rich.resolve_network(raw,installer_config=str(self.root/'missing.json'))
        self.assertEqual(len(resolved),27)
        self.assertTrue(all(r['cards']['pressure_mpa']==0 for r in resolved.values()))
        self.assertTrue(all(r['cards']['temperature_c']==50 for r in resolved.values()))
        restraints,missing=rich.choose_restraints(model)
        self.assertEqual(len(restraints),13)
        self.assertEqual(sum(m['field']=='restraint' for m in missing),13)


if __name__ == '__main__':
    unittest.main()
