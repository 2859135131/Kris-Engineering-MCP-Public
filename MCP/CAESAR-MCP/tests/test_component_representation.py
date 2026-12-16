"""四类管件的身份、重量真实性与原生证据隔离，不运行CAESAR。"""

from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import cii_v2
import component_representation as cr


def model():
    rows=[('VALV','/V1',0,'missing','trial_default'),('FLAN','/F1',5,'provided','e3d_upstream'),
          ('GASK','/G1',0,'intentional_zero','call_override'),('INST','/I1',15,'provided','e3d_upstream'),
          ('INST','/I1',15,'provided','e3d_upstream')]
    elements=[]
    for i,(kind,source,weight,state,origin) in enumerate(rows,1):
        elements.append({'id':i,'kind':'rigid','source_type':kind,'source':source,
                         'n1':i*10,'n2':(i+1)*10,'weight_kg':weight,'weight_state':state,
                         'weight_source':origin,'weight_assumed':False})
    identity={'schema':'e3d-native-identity/1','source_pipe':'/P1','source_ref':'/I1','source_type':'INST',
              'raw':{'component_code':123,'skey':'CVFL5','stockcode':'/CV01','description':'Control valve'},
              'display_kind':'valve','subtype':'control_valve','classification_basis':'native_skey',
              'evidence':{'idf_path':'/native.idf','idf_sha256':'a'*64,'component_line':12}}
    for e in elements[3:]:e['native_identity']=deepcopy(identity)
    return {'units':'mm','elements':elements,'missing_fields':[
        {'source':'/V1','field':'weight_kg','value':0,'source_kind':'default','missing':True,'reason':'未提供厂家重量，试算取0。'},
        {'source':'/G1','field':'unconfirmed_zero_weight','value':0,'source_kind':'engineering_review','missing':True,'reason':'显式0尚须确认构造用途。'}],
        'mapping':[],'source_model':{'pipes':[]}}


def native_proof(source):
    rows=[];checks=[]
    for index,e in enumerate(source['elements'],1):
        graphic,_=cii_v2._rigid_type(e)
        rows.append({'native_element_index':index,'n1':e['n1'],'n2':e['n2'],'rigid_pointer':index,'auxiliary_index':index,
                     'weight_kg':e['weight_kg'],'weight_native_lb':e['weight_kg']*cii_v2.LBM_PER_KG,
                     'weight_was_blank':e['weight_kg']==0,'weight_native_semantics':'test_native_weight',
                     'rigid_type':graphic,'raw_type':graphic,'type_was_blank':False,'native_semantics':'explicit_graphic_type'})
        for name,value in {'is_rigid_element':True,'n1':e['n1'],'n2':e['n2'],'weight_kg':e['weight_kg'],'rigid_type':graphic}.items():
            checks.append({'element_id':e['id'],'element_index':index,'field':name,'requested':value,'actual':value,'matches':True})
    return {'verified':True,'native_sha256':'b'*64,'native_rigids':rows,'checks':checks,'failures':[]}


class ComponentRepresentationTests(unittest.TestCase):
    def setUp(self):self.model=model()

    def source(self,audit,name):return next(s for s in audit['sources'] if s['source']==name)

    def test_four_source_types_keep_physical_names_and_count_split_instruments_once(self):
        audit=cr.audit_by_source({'source_model':self.model})
        self.assertEqual(audit['counts']['sources'],4)
        self.assertEqual(audit['counts']['elements'],5)
        self.assertEqual(audit['counts']['by_source_type']['INST'],{'source_count':1,'element_count':2})
        instrument=self.source(audit,'/I1')
        self.assertEqual(instrument['source_type'],'INST');self.assertEqual(instrument['source_type_name'],'仪表')
        self.assertEqual(instrument['native_classification']['raw_skey'],'CVFL5')
        self.assertEqual(instrument['native_classification']['display_kind'],'valve')
        self.assertEqual(instrument['native_identity']['evidence']['component_line'],12)
        self.assertFalse(instrument['native_identity_verified'])
        self.assertEqual(instrument['source_total_weight_kg'],30)
        self.assertEqual(instrument['edit_route']['fields'],['source_total_weight_kg','rigid_type'])

    def test_missing_zero_and_explicit_zero_both_have_construction_risk_but_different_sources(self):
        audit=cr.audit_by_source(self.model)
        missing=self.source(audit,'/V1');explicit=self.source(audit,'/G1')
        self.assertEqual(missing['weight_state'],'missing');self.assertEqual(missing['weight_source'],'trial_default')
        self.assertTrue(missing['missing_weight']);self.assertTrue(missing['elements'][0]['weight']['default'])
        self.assertEqual(explicit['weight_state'],'intentional_zero');self.assertEqual(explicit['weight_source'],'call_override')
        self.assertFalse(explicit['elements'][0]['weight']['default'])
        for source in (missing,explicit):
            self.assertTrue(source['construction_element']);self.assertTrue(source['physical_weight_review_required'])
            self.assertFalse(source['engineering_ready'])
        self.assertEqual(audit['counts']['construction_elements'],2)
        self.assertFalse(self.source(audit,'/F1')['construction_element'])

    def test_old_payload_default_zero_uses_missing_provenance_not_e3d_geometry(self):
        valve=self.model['elements'][0]
        for name in ('weight_state','weight_source','weight_assumed'):valve.pop(name)
        details=cr.weight_details(self.model,valve)
        self.assertEqual(details['weight_source'],'trial_default')
        self.assertTrue(details['missing']);self.assertTrue(details['default'])
        self.assertFalse(details['value_provided'])

    def test_installer_unconfirmed_weight_remains_assumed_and_metadata_only_positive_source_unknown_needs_review(self):
        flange=self.model['elements'][1]
        flange.update(weight_state='assumed',weight_source='installer_config',weight_assumed=True)
        audit=cr.audit_by_source(self.model)
        self.assertTrue(self.source(audit,'/F1')['assumed_weight'])
        self.assertTrue(self.source(audit,'/F1')['physical_weight_review_required'])
        for key in ('weight_state','weight_source','weight_assumed'):flange.pop(key)
        self.assertEqual(cr.weight_details(self.model,flange)['weight_source'],'prepared_value_source_unspecified')
        self.assertTrue(cr.weight_details(self.model,flange)['physical_review_required'])

    def test_explicit_graphic_override_does_not_rewrite_inst_physical_identity(self):
        self.model['elements'][3]['rigid_type']=0
        audit=cr.audit_by_source(self.model)
        instrument=self.source(audit,'/I1')
        self.assertEqual(instrument['source_type'],'INST')
        self.assertEqual(instrument['native_classification']['subtype'],'control_valve')
        self.assertEqual(instrument['elements'][0]['requested_graphic_type'],0)
        self.assertEqual(instrument['elements'][0]['requested_graphic_label'],'未指定')
        self.assertEqual(instrument['elements'][0]['graphic_classification_source'],'explicit_override')

    def test_weight_reference_and_idf_verification_status_are_preserved_without_claiming_native_storage(self):
        reference={'catalog':'CADWORX','source_file':'local.SPC','source_line':25,'assumed':True}
        for e in self.model['elements'][3:]:
            e.update(native_identity_verified=True,weight_reference=deepcopy(reference),weight_state='assumed',weight_assumed=True)
        instrument=self.source(cr.audit_by_source(self.model),'/I1')
        self.assertTrue(instrument['native_identity_verified'])
        self.assertEqual(instrument['weight_references'],[reference,reference])
        self.assertTrue(instrument['assumed_weight']);self.assertTrue(instrument['missing_weight'])
        self.assertFalse(instrument['native_observation']['match_verified'])

    def test_explicit_physical_zero_is_pending_even_if_its_numeric_value_was_provided(self):
        e=self.model['elements'][1]
        e.update(weight_kg=0,component_role='physical',weight_source='call_override')
        e.pop('weight_state')
        details=cr.weight_details(self.model,e)
        self.assertEqual(details['weight_state'],'missing')
        self.assertTrue(details['value_provided'])
        self.assertTrue(details['missing']);self.assertTrue(details['construction_element'])
        e.update(component_role='construction',weight_state='intentional_zero')
        details=cr.weight_details(self.model,e)
        self.assertFalse(details['missing'])
        self.assertTrue(details['physical_review_required'])

    def test_matching_native_storage_is_separate_from_physical_weight_truth(self):
        proof=native_proof(self.model)
        audit=cr.audit_by_source(self.model,proof)
        valve=self.source(audit,'/V1')
        self.assertTrue(valve['native_observation']['match_verified'])
        self.assertTrue(valve['elements'][0]['native_observation']['construction_element'])
        self.assertTrue(valve['missing_weight']);self.assertTrue(valve['physical_weight_review_required'])
        self.assertFalse(valve['elements'][0]['weight']['native_verified'])
        self.assertFalse(audit['engineering_ready']);self.assertFalse(audit['native_solver_verified'])

    def test_old_revision_native_success_cannot_verify_changed_weight_or_graphic(self):
        proof=native_proof(self.model)
        self.model['elements'][3]['weight_kg']=16.5
        self.model['elements'][4]['weight_kg']=16.5
        audit=cr.audit_by_source(self.model,proof)
        instrument=self.source(audit,'/I1')
        self.assertEqual(instrument['source_total_weight_kg'],33)
        self.assertTrue(instrument['native_observation']['available'])
        self.assertFalse(instrument['native_observation']['match_verified'])
        self.model['elements'][1]['rigid_type']=4
        self.assertFalse(self.source(cr.audit_by_source(self.model,proof),'/F1')['native_observation']['match_verified'])

    def test_partial_failed_or_unassociated_native_proof_is_never_promoted(self):
        for change in ('missing_check','failed_result','wrong_node','missing_element_identity'):
            proof=native_proof(self.model)
            if change=='missing_check':proof['checks']=[c for c in proof['checks'] if c['field']!='weight_kg']
            elif change=='failed_result':proof['verified']=False
            elif change=='wrong_node':proof['native_rigids'][0]['n1']=999
            else:
                for check in proof['checks']:check.pop('element_id')
            with self.subTest(change=change):
                self.assertFalse(self.source(cr.audit_by_source(self.model,proof),'/V1')['native_observation']['match_verified'])

    def test_zero_length_gasket_stays_marker_without_fabricated_native_element_or_edit_route(self):
        self.model['mapping'].append({'source':'/G0','source_type':'GASK','operation':'component_to_stress_model',
                                      'elements':[],'zero_length_marker':True})
        source=self.source(cr.audit_by_source(self.model),'/G0')
        self.assertEqual(source['element_count'],0)
        self.assertEqual(source['representation_status'],'source_marker_without_native_rigid')
        self.assertIsNone(source['source_total_weight_kg'])
        self.assertFalse(source['edit_route']['available'])
        self.assertFalse(source['native_observation']['match_verified'])

    def test_audit_never_mutates_payload_or_native_evidence_and_is_json_serializable(self):
        proof=native_proof(self.model);before=deepcopy(self.model);old_proof=deepcopy(proof)
        audit=cr.audit_by_source(self.model,proof)
        json.dumps(audit,ensure_ascii=False,allow_nan=False)
        self.assertEqual(self.model,before);self.assertEqual(proof,old_proof)
        self.source(audit,'/I1')['native_identity']['raw']['skey']='changed'
        self.assertEqual(self.model,before)


if __name__=='__main__':unittest.main()
