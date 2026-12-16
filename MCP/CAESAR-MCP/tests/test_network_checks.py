"""静态检验回归：只检查数据，不启动原生程序。"""

from copy import deepcopy
import unittest

import network_checks


def element(number,n1,n2,delta,**extra):
    return {'id':number,'n1':n1,'n2':n2,'dx':delta[0],'dy':delta[1],'dz':delta[2],
            'kind':'pipe','pipe':'/P','branch':'/P/B1','source':f'/S{number}',
            'diameter_mm':88.9,'thickness_mm':5,**extra}


def model(elements=None,nodes=None):
    elements=elements or [element(1,10,20,[1000,0,0])]
    return {'name':'静态试验','nodes':nodes or [{'id':10,'xyz_mm':[0,0,0]},{'id':20,'xyz_mm':[1000,0,0]}],
            'elements':elements,'source_model':{'pipes':[{'branches':[{'components':[{'name':e['source']} for e in elements]}]}]},
            'mapping':[{'operation':'component_to_stress_model','source':e['source']} for e in elements],
            'missing_fields':[]}


def conditions():
    return {'/P/B1':{'cards':{'corrosion_mm':1,'mill_tolerance_percent':12.5}}}


class NetworkChecksTests(unittest.TestCase):
    def check(self,m=None,c=None,r=None):
        return network_checks.check_model(m or model(),c if c is not None else conditions(),
                                           r if r is not None else [{'node':10,'type':'ANC'}])

    def errors(self,result):
        return [i['detail'] for i in result['issues'] if i['severity']=='error']

    def test_valid_straight_model_is_static_valid_but_not_solver_verified(self):
        result=self.check()
        self.assertTrue(result['summary']['static_valid'])
        self.assertFalse(result['summary']['engineering_ready'])
        self.assertFalse(result['summary']['native_solver_verified'])
        self.assertFalse(self.errors(result))

    def test_duplicate_node_identifiers_are_reported(self):
        m=model();m['nodes'].append(deepcopy(m['nodes'][0]))
        self.assertTrue(any('节点编号重复' in x for x in self.errors(self.check(m))))

    def test_reversed_edge_is_still_duplicate(self):
        m=model();m['elements'].append(element(2,20,10,[-1000,0,0]))
        self.assertTrue(any('重复节点对' in x for x in self.errors(self.check(m))))

    def test_increment_must_match_node_coordinate_difference(self):
        m=model();m['elements'][0]['dx']=999
        self.assertTrue(any('坐标差不一致' in x for x in self.errors(self.check(m))))

    def test_effective_wall_includes_corrosion_and_mill_tolerance(self):
        c=conditions();c['/P/B1']['cards']['corrosion_mm']=4.5
        self.assertTrue(any('扣除负公差和腐蚀' in x for x in self.errors(self.check(c=c))))

    def test_reducer_second_wall_is_checked(self):
        m=model();m['elements'][0].update(kind='reducer',second_diameter_mm=60.3,second_thickness_mm=1)
        self.assertTrue(any('异径第二截面' in x for x in self.errors(self.check(m))))

    def test_missing_source_component_mapping_is_reported(self):
        m=model();m['mapping']=[]
        self.assertTrue(any('没有映射' in x for x in self.errors(self.check(m))))

    def test_disconnected_unrestrained_component_is_reported(self):
        m=model();m['nodes'] += [{'id':30,'xyz_mm':[0,1000,0]},{'id':40,'xyz_mm':[1000,1000,0]}]
        m['elements'].append(element(2,30,40,[1000,0,0]))
        self.assertTrue(any('没有任何输入约束' in x for x in self.errors(self.check(m))))

    def test_some_constraint_does_not_assert_support_sufficiency(self):
        result=self.check(r=[{'node':10,'type':'+Y'}])
        row=next(c for c in result['checks'] if c['name']=='每个连通分量的约束输入')
        self.assertEqual(row['status'],'pass')
        self.assertIn('不证明约束充分',row['detail'])
        self.assertFalse(result['summary']['engineering_ready'])

    def test_adjacent_bends_must_sum_both_tangents_on_shared_leg(self):
        nodes=[{'id':10,'xyz_mm':[0,0,0]},{'id':20,'xyz_mm':[100,0,0]},
               {'id':30,'xyz_mm':[100,100,0]},{'id':40,'xyz_mm':[200,100,0]}]
        elements=[element(1,10,20,[100,0,0],kind='bend',bend_radius_mm=80,bend_angle_deg=90),
                  element(2,20,30,[0,100,0],kind='bend',bend_radius_mm=80,bend_angle_deg=90),
                  element(3,30,40,[100,0,0])]
        result=self.check(model(elements,nodes))
        self.assertTrue(any('占用合计160mm超过单元长100mm' in x for x in self.errors(result)))

    def test_bend_with_no_same_branch_outgoing_leg_is_reported(self):
        m=model();m['elements'][0].update(kind='bend',bend_radius_mm=80,bend_angle_deg=90)
        self.assertTrue(any('无法确定唯一后腿' in x for x in self.errors(self.check(m))))

    def test_explicit_source_attachment_tolerance_only_warns_for_bend_outgoing_leg(self):
        nodes=[{'id':10,'xyz_mm':[0,0,0]},{'id':20,'xyz_mm':[1000,0,0]},
               {'id':30,'xyz_mm':[1000,380,0]}]
        m=model([element(1,10,20,[1000,0,0],kind='bend',bend_radius_mm=381,bend_angle_deg=90),
                 element(2,20,30,[0,380,0])], nodes)
        self.assertFalse(self.check(m)['summary']['static_valid'])
        m['native_geometry_options']={'bend_length_attachment_percent':1,'source':'document',
                                      'evidence':{'page':101,'text':'BEND LENGTH ATTACHMENT PERCENT = 1'}}
        result=self.check(m)
        self.assertTrue(result['summary']['static_valid'])
        self.assertTrue(any('CAESAR可能插入短单元' in x['detail'] for x in result['issues']))
        m['native_geometry_options']['evidence']={}
        self.assertFalse(self.check(m)['summary']['static_valid'])

    def test_default_weight_and_boundary_counts_remain_manual_warnings(self):
        m=model();m['missing_fields']=[{'source':'/V1','field':'weight_kg','missing':True},
                                     {'source':'/V1','field':'weight_kg','missing':True},
                                     {'source':'/CAP','field':'closure_weight_kg','missing':True}]
        result=self.check(m,r=[{'node':10,'type':'ANC','source':'trial_default','assumed':True}])
        self.assertEqual(result['summary']['default_weight_sources'],2)
        self.assertEqual(result['summary']['assumed_restraints'],1)
        self.assertTrue(result['summary']['static_valid'])
        self.assertGreaterEqual(result['summary']['warnings'],2)

    def test_missing_conditions_and_non_finite_geometry_are_errors(self):
        m=model();m['nodes'][0]['xyz_mm'][0]=float('nan')
        self.assertFalse(self.check(m)['summary']['static_valid'])
        self.assertTrue(any('没有对应分支' in x for x in self.errors(self.check(c={}))))

    def test_structurally_malformed_models_return_issues_instead_of_raising(self):
        bad=model();bad['elements'][0]['branch']=[]
        for candidate in (None,[],{'nodes':'bad','elements':None},bad):
            with self.subTest(model=candidate):
                result=network_checks.check_model(candidate,conditions(),[])
                self.assertFalse(result['summary']['static_valid'])
                self.assertTrue(result['issues'])


if __name__ == '__main__':
    unittest.main()
