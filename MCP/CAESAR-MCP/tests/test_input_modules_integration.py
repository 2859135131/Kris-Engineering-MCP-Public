"""模块修改真实进入prepare/update/CII；全部输出隔离在临时目录，不启动CAESAR。"""

from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import adapter
import conditions
import input_modules
import rich


def _branch(name,start,end,bore='80mm',components=None,href='Nulref'):
    return {'name':name,'start_mm':start,'end_mm':end,'hbore':bore,'tbore':bore,
            'href':href,'tref':'Nulref','temperature':'50degC','pressure':'0pascal','components':components or []}


def _source():
    instrument={'name':'/P1/I1','type':'INST','position_mm':[2000,0,0],
                'arrive_mm':[1000,0,0],'leave_mm':[3000,0,0],
                'abore':'80mm','lbore':'80mm','atwall':'5mm','ltwall':'5mm','weight_kg':20,'side_ports':{}}
    return {'schema':'e3d-stress-bundle/1','name':'输入模块集成','units':'mm','axis_order':['E','N','U'],
            'models':[{'pipe':'/P1','pipe_attributes':{},'branches':[
                _branch('/P1/MAIN',[0,0,0],[4000,0,0],components=[instrument]),
                _branch('/P1/NEIGHBOR',[0,1000,0],[4000,1000,0],bore='50mm'),
                _branch('/P1/DRAIN',[2000,0,-50],[2000,0,-500],bore='20mm',href='/P1/I1/P1')],
                'attachment_connections':[{'name':'/P1/I1/P1','owner':'/P1/I1','position_mm':[2000,0,-50],
                                           'cref':'/P1/DRAIN','bore_mm':20,'direction':'D'}]}],
            'model_conditions':{}}


def _field(result,module,key):
    return next(f for m in result['modules'] if m['id']==module for f in m['fields'] if f['id']==key)


class InputModuleIntegrationTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        for obj in (adapter,conditions):
            patcher=patch.object(obj,'ROOT',self.root);patcher.start();self.addCleanup(patcher.stop)
        reports=patch.dict(sys.modules,{'network_report':types.SimpleNamespace(write_network_report=lambda job:str(job/'report-test.html'))})
        reports.start();self.addCleanup(reports.stop)
        source=self.root/'source.json';source.write_text(json.dumps(_source()),encoding='utf-8')
        self.initial=rich.prepare_network(str(source),section_overrides={'/P1':{
            '80':{'diameter_mm':88.9,'thickness_mm':5},'50':{'diameter_mm':60.3,'thickness_mm':4},
            '20':{'diameter_mm':26.7,'thickness_mm':2.5}}})
        self.path=Path(self.initial['job']);self.payload=self.read(self.path)

    def read(self,path):
        return json.loads((Path(path)/'cards.json').read_text(encoding='utf-8'))

    def apply(self,element_id,changes):
        compiled=input_modules.compile_changes(self.payload,element_id,changes)
        changed=rich.update_network(self.initial['task_job'],**{k:compiled[k] for k in (
            'overrides','section_overrides','component_overrides','restraints')})
        return self.read(changed['job']),changed,compiled

    def test_branch_pressure_and_second_temperature_reach_cii_without_changing_neighbor(self):
        element=next(e for e in self.payload['source_model']['elements'] if e['branch']=='/P1/MAIN')
        old=(self.path/'cards.json').read_bytes()
        payload,result,compiled=self.apply(element['id'],{'temperature_pressure':{'pressure_1_mpa':'15bar','temperature_2_c':100}})
        self.assertEqual(payload['conditions']['/P1/MAIN']['cards']['pressure_mpa'],1.5)
        self.assertEqual(payload['conditions']['/P1/MAIN']['cards']['temperature_cases_c'],[None,100])
        self.assertEqual(payload['conditions']['/P1/NEIGHBOR']['cards']['pressure_mpa'],0)
        self.assertNotIn('temperature_cases_c',payload['conditions']['/P1/NEIGHBOR']['cards'])
        self.assertEqual(payload['conditions']['/P1/DRAIN']['cards']['pressure_mpa'],0)
        self.assertTrue(all(e['branch']=='/P1/MAIN' for e in payload['source_model']['elements'] if e['id'] in compiled['affected_element_ids']))
        self.assertTrue((Path(result['job'])/'model.cii').is_file())
        self.assertEqual(result['task_job'],self.initial['task_job'])
        self.assertEqual((self.path/'cards.json').read_bytes(),old)

    def test_section_changes_keep_other_dn_and_world_geometry(self):
        element=next(e for e in self.payload['source_model']['elements'] if e['branch']=='/P1/MAIN')
        old_nodes=deepcopy(self.payload['source_model']['nodes'])
        old_sections=deepcopy(self.payload['section_overrides'])
        payload,_,_=self.apply(element['id'],{'section':{'diameter_mm':90,'thickness_mm':5.5}})
        self.assertEqual(payload['section_overrides']['/P1']['80'],{'diameter_mm':90,'thickness_mm':5.5})
        self.assertEqual(payload['section_overrides']['/P1']['50'],old_sections['/P1']['50'])
        self.assertEqual(payload['section_overrides']['/P1']['20'],old_sections['/P1']['20'])
        self.assertEqual(payload['source_model']['nodes'],old_nodes)
        main=[e for e in payload['source_model']['elements'] if e['branch']=='/P1/MAIN']
        neighbor=[e for e in payload['source_model']['elements'] if e['branch']=='/P1/NEIGHBOR']
        self.assertTrue(all(e['diameter_mm']==90 and e['thickness_mm']==5.5 for e in main))
        self.assertTrue(all(e['diameter_mm']==60.3 and e['thickness_mm']==4 for e in neighbor))

    def test_split_rigid_source_total_is_apportioned_once_and_readback_marks_override(self):
        split=[e for e in self.payload['source_model']['elements'] if e['kind']=='rigid']
        self.assertEqual(len(split),2)
        payload,_,compiled=self.apply(split[0]['id'],{'rigid':{'weight_kg':30,'rigid_type':4}})
        changed=[e for e in payload['source_model']['elements'] if e['kind']=='rigid']
        self.assertEqual(sum(e['weight_kg'] for e in changed),30)
        self.assertEqual([e['weight_kg'] for e in changed],[15,15])
        self.assertTrue(all(e['rigid_type']==4 and e['weight_source']=='call_override' for e in changed))
        self.assertEqual(compiled['affected_element_ids'],[e['id'] for e in split])
        view=input_modules.read_modules(payload,changed[0]['id'])
        self.assertEqual(_field(view,'rigid','weight_kg')['current']['value'],15)
        self.assertEqual(_field(view,'rigid','weight_kg')['current']['source_total_kg'],30)
        self.assertEqual(_field(view,'rigid','weight_kg')['current']['source'],'call_override')
        self.assertEqual(_field(view,'rigid','rigid_type')['current']['source'],'call_override')
        self.assertFalse(_field(view,'rigid','rigid_type')['current']['native_verified'])

    def test_split_instrument_new_total_field_changes_30_to_33_without_halving_the_source(self):
        rigid=next(e for e in self.payload['source_model']['elements'] if e['kind']=='rigid')
        payload,result,_=self.apply(rigid['id'],{'rigid':{'source_total_weight_kg':30}})
        view=input_modules.read_modules(payload,rigid['id'])
        self.assertEqual(_field(view,'rigid','source_total_weight_kg')['current']['value'],30)
        self.assertEqual(_field(view,'rigid','element_weight_kg')['current']['value'],15)
        compiled=input_modules.compile_changes(payload,rigid['id'],{'rigid':{'source_total_weight_kg':33}})
        changed=rich.update_network(result['task_job'],component_overrides=compiled['component_overrides'])
        current=self.read(changed['job'])
        rows=[e for e in current['source_model']['elements'] if e['source']=='/P1/I1' and e['kind']=='rigid']
        self.assertEqual([e['weight_kg'] for e in rows],[16.5,16.5])
        self.assertEqual(sum(e['weight_kg'] for e in rows),33)
        self.assertTrue(all(e['source_type']=='INST' for e in rows))
        self.assertEqual(current['component_overrides']['/P1/I1']['weight_kg'],33)

    def test_manual_total_clears_previous_catalog_assumption_and_reference_in_real_update(self):
        reference={'catalog':'local','source_line':20,'weight_kg':30}
        initial=rich.update_network(self.initial['task_job'],component_overrides={
            '/P1/I1':{'weight_kg':30,'weight_assumed':True,'weight_reference':reference}})
        payload=self.read(initial['job'])
        rigid=next(e for e in payload['source_model']['elements'] if e['kind']=='rigid')
        before=input_modules.read_modules(payload,rigid['id'])
        weight=_field(before,'rigid','source_total_weight_kg')['current']
        self.assertTrue(weight['assumed']);self.assertTrue(weight['missing'])
        self.assertEqual(weight['weight_reference'],reference)
        compiled=input_modules.compile_changes(payload,rigid['id'],{'rigid':{'source_total_weight_kg':33}})
        updated=rich.update_network(initial['task_job'],component_overrides=compiled['component_overrides'])
        current=self.read(updated['job']);view=input_modules.read_modules(current,rigid['id'])
        weight=_field(view,'rigid','source_total_weight_kg')['current']
        self.assertEqual(weight['value'],33)
        self.assertEqual(weight['weight_state'],'provided')
        self.assertFalse(weight['assumed']);self.assertFalse(weight['missing'])
        self.assertIsNone(weight['weight_reference'])
        self.assertNotIn('weight_reference',current['component_overrides']['/P1/I1'])

    def test_explicit_physical_zero_still_pending_and_intentional_construction_is_separate(self):
        rigid=next(e for e in self.payload['source_model']['elements'] if e['kind']=='rigid')
        payload,result,_=self.apply(rigid['id'],{'rigid':{'source_total_weight_kg':0}})
        view=input_modules.read_modules(payload,rigid['id'])
        weight=_field(view,'rigid','source_total_weight_kg')['current']
        self.assertEqual(weight['value'],0);self.assertEqual(weight['weight_state'],'missing')
        self.assertTrue(weight['construction_element']);self.assertTrue(weight['missing'])
        self.assertFalse(weight['default']);self.assertTrue(weight['physical_review_required'])
        self.assertEqual(weight['source'],'call_override')
        construction=rich.update_network(result['task_job'],component_overrides={
            '/P1/I1':{'weight_kg':0,'component_role':'construction'}})
        current=self.read(construction['job']);view=input_modules.read_modules(current,rigid['id'])
        weight=_field(view,'rigid','source_total_weight_kg')['current']
        self.assertEqual(weight['weight_state'],'intentional_zero')
        self.assertEqual(weight['component_role'],'construction')
        self.assertFalse(weight['missing']);self.assertTrue(weight['construction_element'])
        self.assertTrue(weight['physical_review_required'])

    def test_tee_field_override_has_precise_source_without_claiming_all_tee_assumptions_resolved(self):
        tee=self.payload['source_model']['tees'][0]
        element=next(e for e in self.payload['source_model']['elements'] if tee['node'] in (e['n1'],e['n2']))
        payload,_,_=self.apply(element['id'],{'sif_tees':{'type':5,'sif_in_plane':2.5}})
        view=input_modules.read_modules(payload,element['id'])
        explicit=_field(view,'sif_tees','sif_in_plane')['current']
        self.assertEqual(explicit['source'],'call_override')
        self.assertEqual(explicit['value'],[2.5]);self.assertFalse(explicit['missing'])
        self.assertFalse(explicit['native_verified'])
        self.assertTrue(_field(view,'sif_tees','sif_out_plane')['current']['missing'])


if __name__=='__main__':
    unittest.main()
