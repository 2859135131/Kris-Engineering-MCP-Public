"""文档模型的条件作用域、覆盖和输入保护回归检查。"""

from copy import deepcopy
import unittest

import document_workflow


class DocumentWorkflowTests(unittest.TestCase):
    def document(self):
        return {'schema':'piping-document/1', 'source':'source.txt', 'sha256':'a'*64,
                'name':'document-test', 'ready_for_model':True,
                'nodes':[{'id':10,'xyz_mm':[0,0,0]}, {'id':20,'xyz_mm':[1000,0,0]}, {'id':30,'xyz_mm':[1000,1000,0]}],
                'elements':[{'id':1,'n1':10,'n2':20,'dx':1000,'dy':0,'dz':0,'diameter_mm':88.9,'thickness_mm':4,
                             'kind':'bend','bend_radius_mm':100,'bend_angle_deg':90,'conditions':{'temperature_c':50,'pressure_mpa':0}},
                            {'id':2,'n1':20,'n2':30,'dx':0,'dy':1000,'dz':0,'diameter_mm':88.9,'thickness_mm':4,
                             'kind':'pipe','conditions':{'temperature_c':100,'pressure_mpa':2}}],
                'restraints':[{'node':10,'type':'ANC'}]}

    def test_independent_element_conditions_keep_geometry_connected(self):
        model, scopes, restraints, missing = document_workflow.build_document_model(self.document())
        self.assertEqual(scopes[model['elements'][0]['branch']]['cards']['pressure_mpa'],0)
        self.assertEqual(scopes[model['elements'][1]['branch']]['cards']['pressure_mpa'],2)
        result = document_workflow.check_model(model, scopes, restraints)
        self.assertTrue(result['summary']['static_valid'], result['issues'])
        self.assertFalse(any(i['severity']=='error' and '弯头' in i['detail'] for i in result['issues']))
        self.assertTrue(any(x['field']=='material_id' for x in missing))

    def test_element_override_does_not_change_other_element_or_source(self):
        parsed=self.document();before=deepcopy(parsed)
        model,scopes,_,_=document_workflow.build_document_model(parsed, element_overrides={
            '10-20':{'diameter_mm':114.3,'thickness_mm':6,'conditions':{'pressure_mpa':3}}})
        self.assertEqual(model['elements'][0]['diameter_mm'],114.3)
        self.assertEqual(model['elements'][1]['diameter_mm'],88.9)
        self.assertEqual(scopes[model['elements'][0]['branch']]['cards']['pressure_mpa'],3)
        self.assertEqual(parsed,before)

    def test_unknown_or_unmatched_fields_are_rejected(self):
        for kwargs in ({'condition_overrides':{'PressureXX':2}}, {'element_overrides':{'999':{'weight_kg':1}}},
                       {'element_overrides':{'1':{'diameter':100}}}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                document_workflow.build_document_model(self.document(),**kwargs)

    def test_scalar_override_wins_original_case1_array_without_losing_case2(self):
        parsed=self.document()
        parsed['elements'][0]['conditions'].update(temperature_cases_c=[50,80],pressure_cases_mpa=[0,1])
        model,scopes,_,_=document_workflow.build_document_model(parsed,condition_overrides={'temperature_c':150},
            element_overrides={'10-20':{'conditions':{'pressure_mpa':3}}})
        cards=scopes[model['elements'][0]['branch']]['cards']
        self.assertEqual(cards['temperature_c'],150)
        self.assertEqual(cards['pressure_mpa'],3)
        self.assertEqual(cards['temperature_cases_c'][1],80)
        self.assertEqual(cards['pressure_cases_mpa'][1],1)

    def test_incomplete_source_and_coordinate_table_are_not_guessed(self):
        d=self.document();d['ready_for_model']=False;d['blocking_issues']=['missing geometry']
        with self.assertRaises(ValueError):document_workflow.build_document_model(d)
        d=self.document();d['nodes']=d['nodes'][:1]
        with self.assertRaises(ValueError):document_workflow.build_document_model(d)


if __name__=='__main__':
    unittest.main()
