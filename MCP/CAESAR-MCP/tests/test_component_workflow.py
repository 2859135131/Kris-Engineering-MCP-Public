"""真实临时目录目录表与管系修订验证；不向真实模型套重、不启动CAESAR。"""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import adapter
import component_catalog as catalog
import component_workflow as workflow
import conditions
import rich


VHD=('CADWORX.DAT\n0 1\n150\n       1\n4\nFLG   NOFLG THREADSOCKET\n9\n'
     '  GATE GLOBE CHECKCONTRL  BALL  PLUGBTRFLYFLG.PRFLANGE\n0\n')
SPEC=('[INFORMATION]\nWeightFactor=1.00\nNominalRating=150\nMeasureBore=Metric-Inch\nLibrarySubDirectory=LIB_M\n'
      '[070-01]\nDataFileSubDirectory=150\nDataFileName=GAT_F\nStartSize=2\nEndSize=8\nProgramCode=70\nLongDescription=GATE VALVE #150 FLG\n')


def table(weight='49.89'):
    return ('GATE VALVE TEST TABLE\n7.8417 G/CM3 DENSITY\n\n("NOM.SIZE" "OD" "LENGTH" "WGT")\n'
            '================================\n'+f'(4 114.3 228.6 {weight})\n')


def idf_record(code,text):
    """使用真实IDF的固定代码列与13字符续行，供完整原文证据核验。"""
    chunks=[text[i:i+13] for i in range(0,len(text),13)] or ['']
    return [f'{code if i==0 else -1:5d} {chunk}' for i,chunk in enumerate(chunks)]


class ComponentWorkflowTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory(prefix='caesar-component-workflow-');self.addCleanup(temp.cleanup)
        self.root=Path(temp.name);self.install=self.root/'install';self.data=self.root/'data'
        self.install.mkdir();(self.data/'Spec').mkdir(parents=True);(self.data/'LIB_M/150').mkdir(parents=True)
        (self.install/'CADWORX.VHD').write_text(VHD,encoding='ascii')
        self.spec=self.data/'Spec/150_M.SPC';self.spec.write_text(SPEC,encoding='ascii')
        self.catalog_table=self.data/'LIB_M/150/GAT_F.150';self.catalog_table.write_text(table(),encoding='ascii')
        for obj,key,value in ((adapter,'ROOT',self.root),(conditions,'ROOT',self.root),
                              (catalog,'DEFAULT_INSTALL',self.install),(catalog,'DEFAULT_DATA',self.data)):
            patcher=patch.object(obj,key,value);patcher.start();self.addCleanup(patcher.stop)
        reports=patch.dict(sys.modules,{'network_report':types.SimpleNamespace(write_network_report=lambda job:str(job/'report-test.html'))})
        reports.start();self.addCleanup(reports.stop)
        idf=self.root/'fixture.idf'
        lines=idf_record(-6,'P1');pipe_end=len(lines)
        branches=[]
        for i,(source,y,length,ref) in enumerate((('/V1',0,228.6,'=10/1'),('/V2',1000,229.0,'=11/1')),1):
            component_line=len(lines)+1
            lines.append(f'{130:5d} unit fixture,VTFL,0')
            reference_line=len(lines)+1
            lines+=idf_record(-39,ref.removeprefix('='));reference_end=len(lines)
            stock_line=len(lines)+1
            lines+=idf_record(-20,'TEST');stock_end=len(lines)
            description='VALVE GATE #150.RF HOLD'
            description_line=len(lines)+1
            lines+=idf_record(-21,description);description_end=len(lines)
            identity={'schema':'e3d-native-identity/1','source_pipe':'/P1','source_ref':ref,'matched_ref':ref,
                      'source_type':'VALV','raw':{'component_code':130,'skey':'VTFL','stockcode':'TEST',
                                               'description':description,'database_ref':ref.removeprefix('=')},
                      'display_kind':'valve','subtype':'gate_valve','classification_basis':'native_skey_with_source_type_guard',
                      'evidence':{'idf_path':str(idf),'pipe_line':1,'pipe_end_line':pipe_end,
                                  'component_line':component_line,'component_end_line':component_line,
                                  'reference_line':reference_line,'reference_end_line':reference_end,
                                  'stockcode_line':stock_line,'stockcode_end_line':stock_end,
                                  'description_line':description_line,'description_end_line':description_end}}
            part={'name':source,'ref':ref,'type':'VALV','position_mm':[100+length/2,y,0],
                  'arrive_mm':[100,y,0],'leave_mm':[100+length,y,0],
                  'abore':'100mm','lbore':'100mm','atwall':'6mm','ltwall':'6mm','side_ports':{},'native_identity':identity}
            branches.append({'name':f'/P1/B{i}','start_mm':[0,y,0],'end_mm':[500,y,0],
                             'hbore':'100mm','tbore':'100mm','href':'Nulref','tref':'Nulref',
                             'temperature':'50degC','pressure':'0pascal','components':[part]})
        idf.write_bytes(b'\xef\xbb\xbf'+('\n'.join(lines)+'\n').encode('ascii'))
        digest=hashlib.sha256(idf.read_bytes()).hexdigest()
        for branch in branches:
            branch['components'][0]['native_identity']['evidence']['idf_sha256']=digest
        branches.append({'name':'/P1/DRAIN','start_mm':[220,0,-50],'end_mm':[220,0,-500],
                         'hbore':'20mm','tbore':'20mm','href':'/V1/P1','tref':'Nulref',
                         'temperature':'50degC','pressure':'0pascal','components':[]})
        bundle={'schema':'e3d-stress-bundle/1','name':'目录工作流试验','units':'mm','axis_order':['E','N','U'],
                'models':[{'pipe':'/P1','pipe_attributes':{},'branches':branches,
                           'attachment_connections':[{'name':'/V1/P1','owner':'/V1','position_mm':[220,0,-50],
                                                      'cref':'/P1/DRAIN','bore_mm':20,'direction':'D'}]}],
                'model_conditions':{}}
        source=self.root/'source.json';source.write_text(json.dumps(bundle),encoding='utf-8')
        self.initial=rich.prepare_network(str(source));self.job=Path(self.initial['job'])
        self.payload=self.read()

    def read(self,job=None):return json.loads(((Path(job) if job else self.job)/'cards.json').read_text(encoding='utf-8'))

    def write_payload(self):
        (self.job/'cards.json').write_text(json.dumps(self.payload),encoding='utf-8')

    def change_identity(self,source='/V1',**changes):
        for e in self.payload['source_model']['elements']:
            if e.get('source')==source:
                identity=e['native_identity']
                for key,value in changes.items():
                    if key in ('skey','description'):identity['raw'][key]=value
                    else:identity[key]=value
        self.write_payload()

    def select(self,source='/V1',**selectors):
        found=workflow.find_candidates(str(self.job),source,**selectors)
        return {'source':source,'record_id':found['candidates'][0]['record_id'],**selectors}

    def test_verified_class_skey_and_subtype_selectors_have_exact_sources_and_split_length(self):
        result=workflow.find_candidates(str(self.job),'/V1')
        self.assertEqual(result['query']['class_name'],'150')
        self.assertEqual(result['query']['family'],'GATE')
        self.assertEqual(result['query']['end_type'],'FLG')
        self.assertEqual(result['query']['nominal_bore_mm'],100)
        self.assertAlmostEqual(result['source_geometry']['face_to_face_length_mm'],228.6)
        self.assertEqual(result['source_geometry']['split_elements'],2)
        self.assertTrue(result['trial_compatible']);self.assertTrue(result['hold_requires_review'])
        self.assertEqual(result['selector_provenance']['family']['source'],'verified_native_identity')
        self.assertTrue(result['requires_engineering_confirmation']);self.assertFalse(result['project_weight_confirmed'])

    def test_real_dot_rf_class_formats_are_allowed_and_true_decimal_class_is_rejected(self):
        for description,expected in (('VALVE GATE #150.RF','150'),('VALVE GATE #300.RF','300'),('GATE # 150. RF','150')):
            self.change_identity(description=description)
            with self.subTest(description=description):
                result=workflow.find_candidates(str(self.job),'/V1')
                self.assertEqual(result['query']['class_name'],expected)
        self.change_identity(description='VALVE GATE #150.5')
        with self.assertRaisesRegex(ValueError,'小数'):workflow.find_candidates(str(self.job),'/V1',class_name='150')

    def test_vt_is_gate_vg_is_globe_and_control_or_check_have_separate_families(self):
        for skey,subtype,description,family in (
            ('VGSW','globe_valve','VALVE GLOBE #150','GLOBE'),
            ('VTSC','gate_valve','VALVE GATE #150','GATE'),
            ('VCFL','check_valve','VALVE CHECK #150','CHECK'),
            ('CVFL','control_valve','CONTROL VALVE #150','CONTRL')):
            self.change_identity(skey=skey,subtype=subtype,description=description)
            with self.subTest(skey=skey):
                result=workflow.find_candidates(str(self.job),'/V1')
                self.assertEqual(result['query']['family'],family)
                self.assertEqual(result['query']['end_type'],{'SW':'SOCKET','SC':'THREAD','FL':'FLG'}[skey[-2:]])

    def test_unknown_selector_requires_explicit_values_and_unverified_identity_is_not_used(self):
        for e in self.payload['source_model']['elements']:
            if e.get('source')=='/V1':e['native_identity_verified']=False
        self.write_payload()
        result=workflow.find_candidates(str(self.job),'/V1')
        self.assertEqual(result['status'],'selector_required')
        self.assertEqual(set(result['required_selectors']),{'class_name','family','end_type'})
        result=workflow.find_candidates(str(self.job),'/V1',class_name='150',family='gate',end_type='flanged')
        self.assertTrue(result['trial_compatible'])
        self.assertTrue(all(result['selector_provenance'][k]['source']=='call_override' for k in ('class_name','family','end_type')))

    def test_source_class_800_is_unavailable_and_never_remapped(self):
        self.change_identity(description='VALVE GATE #800 HOLD')
        result=workflow.find_candidates(str(self.job),'/V1')
        self.assertEqual(result['status'],'catalog_unavailable')
        self.assertEqual(result['query']['class_name'],'800');self.assertEqual(result['candidates'],[])
        with self.assertRaisesRegex(ValueError,'冲突'):workflow.find_candidates(str(self.job),'/V1',class_name='600')

    def test_known_class_family_end_source_and_skey_conflicts_cannot_be_overridden(self):
        for explicit in ({'class_name':'300'},{'family':'globe'},{'end_type':'SW'}):
            with self.subTest(explicit=explicit),self.assertRaisesRegex(ValueError,'冲突'):
                workflow.find_candidates(str(self.job),'/V1',**explicit)
        self.change_identity(skey='VGFL')
        with self.assertRaisesRegex(ValueError,'冲突'):workflow.find_candidates(str(self.job),'/V1',family='gate')
        self.change_identity(skey='VTFL',description='VALVE GLOBE #150')
        with self.assertRaisesRegex(ValueError,'冲突'):workflow.find_candidates(str(self.job),'/V1')

    def test_multiple_class_tags_are_a_source_conflict_even_with_explicit_class(self):
        self.change_identity(description='VALVE GATE #150.RF #300.RF')
        with self.assertRaisesRegex(ValueError,'多个#Class'):workflow.find_candidates(str(self.job),'/V1',class_name='150')

    def test_unknown_source_mixed_dn_missing_length_and_noncollinear_source_fail_closed(self):
        with self.assertRaises(ValueError):workflow.find_candidates(str(self.job),'/NOT-FOUND')
        original=deepcopy(self.payload)
        rows=[e for e in self.payload['source_model']['elements'] if e.get('source')=='/V1']
        rows[1]['nominal_bore_mm']=80;self.write_payload()
        with self.assertRaisesRegex(ValueError,'多个DN'):workflow.find_candidates(str(self.job),'/V1')
        self.payload=deepcopy(original)
        next(e for e in self.payload['source_model']['elements'] if e.get('source')=='/V1').pop('dx');self.write_payload()
        with self.assertRaisesRegex(ValueError,'面间长未知'):workflow.find_candidates(str(self.job),'/V1')
        self.payload=deepcopy(original)
        second=[e for e in self.payload['source_model']['elements'] if e.get('source')=='/V1'][1]
        second['dy']+=10
        next(n for n in self.payload['source_model']['nodes'] if n['id']==second['n2'])['xyz_mm'][1]+=10
        self.write_payload()
        with self.assertRaisesRegex(ValueError,'不共线'):workflow.find_candidates(str(self.job),'/V1')

    def test_inspection_refreshes_native_evidence_without_applying_weights(self):
        proof={'verified':False,'status':'native_rigids_unavailable','checks':[],'failures':[],
               'report_file':str(self.job/'native-rigids.json')}
        before=(self.job/'cards.json').read_bytes()
        with patch.object(adapter,'check_native_rigids',return_value=proof) as check,patch.object(rich,'update_network') as update:
            result=workflow.inspect_components(self.initial['task_job'],'/V1')
        check.assert_called_once_with(str(self.job));update.assert_not_called()
        self.assertEqual(len(result['components']),1)
        self.assertEqual(result['components'][0]['source'],'/V1')
        self.assertFalse(result['components'][0]['native_observation']['match_verified'])
        self.assertEqual((self.job/'cards.json').read_bytes(),before)

    def test_batch_selection_creates_one_revision_keeps_geometry_and_marks_all_weights_assumed(self):
        selections=[self.select('/V1'),self.select('/V2')]
        old=(self.job/'cards.json').read_bytes();old_nodes=deepcopy(self.payload['source_model']['nodes'])
        with patch.object(rich,'update_network',wraps=rich.update_network) as update,patch.object(adapter,'launch_neutral') as launch:
            result=workflow.apply_candidates(self.initial['task_job'],selections,import_native=False)
        update.assert_called_once();launch.assert_not_called()
        self.assertEqual(result['task_job'],self.initial['task_job'])
        self.assertEqual(result['revision'],'r0002')
        self.assertEqual(len(list((self.job.parent).iterdir())),2)
        self.assertTrue(result['catalog_application']['geometry_unchanged'])
        self.assertTrue(result['catalog_application']['requires_engineering_confirmation'])
        self.assertFalse(result['catalog_application']['project_weight_confirmed'])
        payload=self.read(result['job'])
        self.assertEqual(payload['source_model']['nodes'],old_nodes)
        for source in ('/V1','/V2'):
            rows=[e for e in payload['source_model']['elements'] if e.get('source')==source and e['kind']=='rigid']
            self.assertAlmostEqual(sum(e['weight_kg'] for e in rows),49.89)
            self.assertTrue(all(e['weight_assumed'] and e['weight_state']=='assumed' for e in rows))
            self.assertTrue(any(m.get('source')==source and m.get('field')=='weight_kg' and m.get('missing') for m in payload['source_model']['missing_fields']))
            reference=payload['component_overrides'][source]['weight_reference']
            self.assertEqual(reference['kind'],'caesar_catalog_trial')
            self.assertTrue(reference['catalog_record']['evidence']['data']['source_sha256'])
            self.assertFalse(reference['includes_mating_flanges_and_gaskets'])
            self.assertFalse(reference['project_weight_confirmed'])
        self.assertEqual((self.job/'cards.json').read_bytes(),old)

    def test_optional_native_import_is_only_called_once_for_new_revision(self):
        selected=self.select()
        with patch.object(adapter,'launch_neutral',return_value={'status':'native_model_created','report':'test-report'}) as launch:
            result=workflow.apply_candidates(str(self.job),[selected],import_native=True)
        launch.assert_called_once_with(result['job'])
        self.assertEqual(result['status'],'native_model_created')
        self.assertTrue(result['catalog_application']['selections'][0]['weight_assumed'])
        self.assertFalse(result['catalog_application']['engineering_ready'])

    def test_invalid_or_duplicate_selections_fail_before_any_revision(self):
        valid=self.select()
        cases=([],[valid,valid],[{**valid,'weight_kg':1}],[{'source':'/V1','record_id':'fake'}],
               [{'source':'/V1'}],[valid,{'source':'/NOT-FOUND','record_id':valid['record_id']}])
        with patch.object(rich,'update_network') as update:
            for selections in cases:
                with self.subTest(selections=selections),self.assertRaises(ValueError):
                    workflow.apply_candidates(str(self.job),selections,import_native=False)
        update.assert_not_called()

    def test_changed_catalog_sha_or_stale_record_id_is_rejected(self):
        selected=self.select()
        self.catalog_table.write_text(table(weight='50'),encoding='ascii')
        with patch.object(rich,'update_network') as update,self.assertRaisesRegex(ValueError,'SHA'):
            workflow.apply_candidates(str(self.job),[selected],import_native=False)
        update.assert_not_called()

    def test_zero_unknown_missing_or_incompatible_catalog_weight_or_length_cannot_apply(self):
        selected=self.select()
        with patch.object(rich,'update_network') as update:
            for weight in ('0','UNKNOWN',''):
                self.catalog_table.write_text(table(weight=weight),encoding='ascii')
                with self.subTest(weight=weight),self.assertRaises(ValueError):
                    workflow.apply_candidates(str(self.job),[selected],import_native=False)
            self.catalog_table.write_text(table().replace('228.6','230'),encoding='ascii')
            with self.assertRaises(ValueError):workflow.apply_candidates(str(self.job),[selected],import_native=False)
        update.assert_not_called()

    def test_ambiguous_catalog_records_are_not_resolved_merely_by_selecting_one_id(self):
        selected=self.select()
        self.spec.write_text(SPEC+SPEC[SPEC.index('[070-01]'):].replace('[070-01]','[070-02]'),encoding='ascii')
        with patch.object(rich,'update_network') as update,self.assertRaises(ValueError):
            workflow.apply_candidates(str(self.job),[selected],import_native=False)
        update.assert_not_called()

    def test_source_snapshot_geometry_drift_is_rejected_before_update(self):
        selected=self.select()
        snapshot=self.job/'upstream.json';raw=json.loads(snapshot.read_text(encoding='utf-8'))
        raw['models'][0]['branches'][0]['end_mm'][0]=600
        snapshot.write_text(json.dumps(raw),encoding='utf-8')
        with patch.object(rich,'update_network') as update,self.assertRaisesRegex(ValueError,'重建几何'):
            workflow.apply_candidates(str(self.job),[selected],import_native=False)
        update.assert_not_called()

    def test_static_or_cii_preflight_failure_never_creates_a_revision(self):
        selected=self.select()
        bad={'summary':{'static_valid':False},'issues':[{'severity':'error','detail':'fixture static failure'}]}
        with patch.object(workflow,'check_model',return_value=bad),patch.object(rich,'update_network') as update:
            with self.assertRaisesRegex(ValueError,'前置静态'):workflow.apply_candidates(str(self.job),[selected],False)
        update.assert_not_called()
        with patch.object(workflow.cii_v2,'write_cii',side_effect=ValueError('fixture CII failure')),patch.object(rich,'update_network') as update:
            with self.assertRaisesRegex(ValueError,'CII failure'):workflow.apply_candidates(str(self.job),[selected],False)
        update.assert_not_called()
        self.assertEqual(len(list(self.job.parent.iterdir())),1)
        self.assertEqual(adapter.job_path(self.initial['task_job']),self.job)

    def test_post_update_geometry_failure_restores_prior_active_but_keeps_diagnostic_revision(self):
        selected=self.select();real_update=rich.update_network;created=[]
        def drift(*args,**kwargs):
            result=real_update(*args,**kwargs);created.append(Path(result['job']))
            payload=self.read(result['job']);payload['source_model']['elements'][0]['dx']+=1
            (created[0]/'cards.json').write_text(json.dumps(payload),encoding='utf-8')
            return result
        with patch.object(rich,'update_network',side_effect=drift),patch.object(adapter,'launch_neutral') as launch:
            with self.assertRaisesRegex(ValueError,'索引回退=True'):
                workflow.apply_candidates(str(self.job),[selected],True)
        launch.assert_not_called()
        self.assertEqual(adapter.job_path(self.initial['task_job']),self.job)
        self.assertTrue((created[0]/'cards.json').is_file())
        diagnosis=json.loads((created[0]/'catalog-application-failure.json').read_text(encoding='utf-8'))
        self.assertTrue(diagnosis['active_restored']);self.assertFalse(diagnosis['native_import_started'])
        self.assertEqual(len(list(self.job.parent.iterdir())),2)

    def test_post_failure_does_not_overwrite_another_newly_active_revision(self):
        selected=self.select();real_update=rich.update_network;other=[];failed=[]
        def drift_and_change_active(*args,**kwargs):
            result=real_update(*args,**kwargs);failed.append(Path(result['job']))
            later=real_update(result['job'],overrides={'pressure_mpa':.1});other.append(Path(later['job']))
            payload=self.read(result['job']);payload['source_model']['elements'][0]['dx']+=1
            (failed[0]/'cards.json').write_text(json.dumps(payload),encoding='utf-8')
            return result
        with patch.object(rich,'update_network',side_effect=drift_and_change_active),patch.object(adapter,'launch_neutral') as launch:
            with self.assertRaisesRegex(ValueError,'索引回退=False'):
                workflow.apply_candidates(str(self.job),[selected],True)
        launch.assert_not_called()
        self.assertEqual(adapter.job_path(self.initial['task_job']),other[0])
        diagnosis=json.loads((failed[0]/'catalog-application-failure.json').read_text(encoding='utf-8'))
        self.assertFalse(diagnosis['active_restored'])

    def test_legacy_job_is_rejected_for_all_three_operations(self):
        self.payload['schema']='legacy';self.write_payload()
        for action in (lambda:workflow.inspect_components(str(self.job)),
                       lambda:workflow.find_candidates(str(self.job),'/V1'),
                       lambda:workflow.apply_candidates(str(self.job),[],False)):
            with self.assertRaisesRegex(ValueError,'network'):action()


if __name__=='__main__':unittest.main()
