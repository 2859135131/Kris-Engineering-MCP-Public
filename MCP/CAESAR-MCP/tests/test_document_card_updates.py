"""文档卡片修改必须进入实际CII、保留源文件与历史，不启动原生程序。"""

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import document_workflow as workflow
import input_modules


SOURCE = '''PIPE DATA
From 10 To 20 DX= 1.000 ft.
PIPE
Dia= 4.500 in.   Wall= .237 in.
GENERAL
T1= 100 F   P1= 50.000 lb./sq.in.   Mat= (106)A106 Grade B
E= 29,400,000 lb./sq.in.   v= .292
Pipe Den= .2830 lb./cu.in.   Fluid Den= .0001 lb./cu.in.
Insul Thk= .000 in.
ALLOWABLE STRESSES
B31.3 (2020) Cycle Max Switch= ---   Sc= 20,000 lb./sq.in.
Sh1= 20,000 lb./sq.in.   Sy= 35,000 lb./sq.in.
BEND at "TO" end
Radius= 3.000 in. (LONG) Bend Angle= 90.000 Angle/Node @1= 45.00 15
RESTRAINTS
Node 10 ANC
From 20 To 30 DY= 1.000 ft.
RESTRAINTS
Node 30 Guide K= 10,000 lb./in.
SIF's & TEE's
Node 30 Girth Butt Weld
From 30 To 40 DY= 1.000 ft.
RIGID Weight= 10.000 lb. Type=Flange Valve
From 40 To 50 DY= 1.000 ft.
REDUCER
Diam2= 3.500 in. Wall2= .216 in.
From 50 To 60 DY= 1.000 ft.
PIPE
Dia= 3.500 in. Wall= .216 in.
FORCES & MOMENTS
Node 60 FX1= 100.000 lb.
INPUT UNITS USED...
UNITS= ENGLISH NOM/SCH INPUT= ON
SETUP FILE PARAMETERS
MIN WALL MILL TOLERANCE = 12.5000
DEFAULT AMBIENT TEMPERATURE= 70.000 F
DEFAULT CODE = B31.3 2020
COORDINATE REPORT
/----------(in.)----------/
NODE X Y Z
10 .000 .000 .000
20 12.000 .000 .000
30 12.000 12.000 .000
40 12.000 24.000 .000
50 12.000 36.000 .000
60 12.000 48.000 .000
'''


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def sections(path):
    result = {}
    for line in path.read_text(encoding='ascii').splitlines():
        if line.startswith('#$ '):
            current = line[3:]
            result[current] = []
        else:
            result[current].append(line)
    return result


def numbers(lines):
    return [float(line[i:i+13]) for line in lines for i in range(2,len(line),13)]


def vector(**changes):
    values = {key:0.0 for key in ('fx_n','fy_n','fz_n','mx_nm','my_nm','mz_nm')}
    values.update(changes)
    return values


class DocumentCardUpdateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='document-cards-update-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.patch_root = patch.object(workflow.adapter, 'ROOT', self.root)
        self.patch_root.start()
        self.addCleanup(self.patch_root.stop)
        self.native = patch.object(workflow.adapter, 'launch_neutral', side_effect=AssertionError('测试不应启动原生程序'))
        self.native.start()
        self.addCleanup(self.native.stop)
        self.source = self.root/'original.txt'
        self.source.write_text(SOURCE,encoding='utf-8')
        self.original = workflow.create_from_document(self.source,import_native=False,task_name='document-update-test')
        self.job = Path(self.original['job'])
        self.assertTrue(self.original['document_card_check']['verified'])

    def update(self, **kwargs):
        return workflow.update_document_cards('document-update-test',import_native=False,**kwargs)

    def test_mutation_changes_real_cii_sections_and_keeps_original_source_and_revision(self):
        before = {name:hashlib.sha256((self.job/name).read_bytes()).hexdigest()
                  for name in ('cards.json','model.cii','source.txt','document.json')}
        source_before = self.source.read_bytes()
        result = self.update(element_overrides={'5':{'thickness_mm':5.0,'conditions':{'pressure_mpa':2.0}}},
            auxiliary_overrides={
                '1':{'bend':{'bend_radius_mm':88.9,'bend_intermediate_nodes':[{'node':16,'angle_deg':30,'slot':2}]}},
                '2':{'restraints':[{'node':30,'type':'+Y','gap_mm':2.54,'friction':.25}],
                     'tees':[{'node':30,'type':7,'sif_in_plane':2.1,'sif_out_plane':1.7}]},
                '3':{'rigid_weight_kg':10.0},
                '4':{'reducer':{'second_thickness_mm':5.0,'reducer_alpha_deg':12}},
                '5':{'forces':[{'node':60,'cases':[None,vector(fx_n=-44.482216152605,mz_nm=1.5)]}]}})
        updated = Path(result['job'])
        self.assertEqual(result['revision'],'r0002')
        self.assertEqual(result['task_job'],self.original['task_job'])
        self.assertTrue(result['document_card_check']['verified'])
        self.assertFalse(result['analysis_complete'])
        self.assertEqual(self.source.read_bytes(),source_before)
        self.assertEqual(before,{name:hashlib.sha256((self.job/name).read_bytes()).hexdigest() for name in before})
        s=sections(updated/'model.cii')
        bend=numbers(s['BEND']);self.assertAlmostEqual(bend[0],3.5)
        self.assertEqual(bend[2:6],[0,0,30,16])
        self.assertAlmostEqual(numbers(s['RIGID'])[0],22.0462262185,delta=1e-4)
        reducer=numbers(s['REDUCERS']);self.assertAlmostEqual(reducer[1],5/25.4,delta=1e-6)
        self.assertEqual(reducer[2],12)
        force=numbers(s['FORCMNT']);self.assertEqual(force[0],60)
        self.assertEqual(force[1:7],[0]*6)
        self.assertAlmostEqual(force[7],-10,delta=1e-6)
        self.assertAlmostEqual(force[12],1.5*8.85074579133,delta=1e-5)
        tee=numbers(s['SIF&TEES']);self.assertEqual(tee[:2],[30,7])
        self.assertEqual(tee[2:4],[2.1,1.7])
        main=numbers(s['ELEMENTS'][60:69]);self.assertAlmostEqual(main[6],5/25.4,delta=1e-6)
        self.assertAlmostEqual(main[18],2*145.03773773,delta=3e-4)
        payload=read_json(updated/'cards.json')
        self.assertEqual(payload['restraints'][1]['type'],'+Y')
        self.assertEqual(payload['restraints'][1]['friction'],.25)
        self.assertEqual(payload['source_model']['elements'][2]['weight_source'],'call_override')
        self.assertEqual(payload['source_model']['elements'][0]['provenance']['bend_radius_mm']['source'],'call_override')
        changes=read_json(updated/'document-card-changes.json')
        self.assertEqual(changes['affected_element_ids'],[1,2,3,4,5])
        self.assertTrue(changes['source_unchanged'])
        self.assertTrue(changes['before_after'][0]['original_document_evidence'])

    def test_cumulative_updates_keep_previous_conditions_and_allow_explicit_clearing(self):
        first=self.update(element_overrides={'5':{'conditions':{'pressure_mpa':2.0}}},
                          auxiliary_overrides={'3':{'rigid':{'weight_kg':12}}})
        second=self.update(auxiliary_overrides={'5':{'forces':[]},'2':{'tees':[],'restraints':[]}})
        updated=Path(second['job']);s=sections(updated/'model.cii')
        self.assertEqual(second['revision'],'r0003')
        self.assertEqual(s['FORCMNT'],[])
        self.assertEqual(s['SIF&TEES'],[])
        self.assertAlmostEqual(numbers(s['RIGID'])[0],12*2.20462262185,delta=1e-4)
        payload=read_json(updated/'cards.json')
        self.assertEqual(payload['conditions']['document-element-5']['cards']['pressure_mpa'],2.0)
        self.assertEqual(len(payload['restraints']),1)
        self.assertEqual(payload['restraints'][0]['node'],10)
        self.assertEqual(read_json(updated/'document-card-changes.json')['parent_job'],first['job'])
        self.assertEqual(self.source.read_text(encoding='utf-8'),SOURCE)

    def test_invalid_fields_nodes_slots_and_unmatched_selectors_do_not_allocate_revision(self):
        requests=[{'auxiliary_overrides':{'999':{'forces':[]}}},
                  {'auxiliary_overrides':{'1':{'bend':{'radius_typo':10}}}},
                  {'auxiliary_overrides':{'3':{'forces':[{'node':60,'cases':[vector()]}]}}},
                  {'auxiliary_overrides':{'5':{'forces':[{'node':60,'cases':[{'fx_n':1}]}]}}},
                  {'auxiliary_overrides':{'5':{'forces':[{'node':60,'cases':[vector()]*10}]}}},
                  {'auxiliary_overrides':{'1':{'rigid_weight_kg':10}}},
                  {'auxiliary_overrides':{'2':{'tees':[{'node':30,'type':7,'sif_axial':2}]}}},
                  {'element_overrides':{'1':{'diameter_mm':True}}},
                  {'element_overrides':{'1':{'conditions':{'unknown_pressure':1}}}}]
        for request in requests:
            with self.subTest(request=request),self.assertRaises(ValueError):self.update(**request)
            self.assertEqual([p.name for p in self.job.parent.iterdir()],['r0001'])
            self.assertEqual(read_json(Path(self.original['task_job'])/'active.json')['revision'],'r0001')

    def test_source_snapshot_integrity_and_document_guard_are_enforced(self):
        (self.job/'source.txt').write_text('changed',encoding='utf-8')
        with self.assertRaisesRegex(ValueError,'快照|SHA'):
            self.update(auxiliary_overrides={'3':{'rigid_weight_kg':10}})
        payload=read_json(self.job/'cards.json')
        with self.assertRaisesRegex(ValueError,'caesar_update_document_cards'):
            input_modules.compile_changes(payload,1,{'bend':{'bend_radius_mm':80}})
        route=input_modules.read_modules(payload,1)['document_update_route']
        self.assertEqual(route['function'],'caesar_update_document_cards')
        self.assertFalse(route['generic_module_update_supported'])

    def test_execution_override_is_written_and_cumulative_without_claiming_cfg_or_solution(self):
        first=self.update(execution_overrides={'liberal_allowable':1,'print_properties':1})
        s=sections(Path(first['job'])/'model.cii');execution=numbers(s['MISCEL_1'][1:])
        self.assertEqual(execution[1],1)
        self.assertEqual(execution[5],1)
        second=self.update(execution_overrides={'print_properties':0})
        s=sections(Path(second['job'])/'model.cii');execution=numbers(s['MISCEL_1'][1:])
        self.assertEqual(execution[1],0)
        self.assertEqual(execution[5],1)
        model=read_json(Path(second['job'])/'model.json')
        self.assertEqual(model['execution_options_provenance']['liberal_allowable']['source'],'call_override')
        self.assertEqual(model['execution_options_provenance']['branch_prompts']['source'],'writer_default')
        self.assertFalse(model['execution_options_provenance']['branch_prompts']['native_verified'])
        self.assertEqual(read_json(Path(second['job'])/'document-card-changes.json')['execution_before_after']['before']['print_properties'],1)
        before=set(self.job.parent.iterdir())
        for overrides in ({'unknown_flag':1},{'ambient_f':100}):
            with self.assertRaises(ValueError):self.update(execution_overrides=overrides)
        self.assertEqual(before,set(self.job.parent.iterdir()))

    def test_rigid_weight_alias_changes_replace_old_route_and_reject_same_request_double_write(self):
        self.update(element_overrides={'3':{'weight_kg':11}})
        second=self.update(auxiliary_overrides={'3':{'rigid_weight_kg':12}})
        self.assertAlmostEqual(numbers(sections(Path(second['job'])/'model.cii')['RIGID'])[0],12*2.20462262185,delta=1e-4)
        third=self.update(element_overrides={'3':{'weight_kg':13}})
        self.assertAlmostEqual(numbers(sections(Path(third['job'])/'model.cii')['RIGID'])[0],13*2.20462262185,delta=1e-4)
        before=set(self.job.parent.iterdir())
        with self.assertRaisesRegex(ValueError,'重复|两个'):
            self.update(element_overrides={'3':{'weight_kg':11}},auxiliary_overrides={'3':{'rigid_weight_kg':12}})
        self.assertEqual(before,set(self.job.parent.iterdir()))


if __name__=='__main__':
    unittest.main()
