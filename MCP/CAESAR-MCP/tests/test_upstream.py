"""检验中心线和参照拓扑，避免把同坐标的独立管道误接。"""

from copy import deepcopy
import json
import math
from pathlib import Path
import tempfile
import unittest

import upstream


def branch(name, start, end, components=None, href='Nulref', tref='Nulref', bore='80mm'):
    return {'name': name, 'start_mm': start, 'end_mm': end, 'hbore': bore, 'tbore': bore,
            'href': href, 'tref': tref, 'temperature': '50degC', 'pressure': '0pascal',
            'components': components or []}


def component(name, kind, arrive, center, leave, bore='80mm', **extra):
    return {'name': name, 'type': kind, 'arrive_mm': arrive, 'position_mm': center, 'leave_mm': leave,
            'abore': bore, 'lbore': bore, 'atwall': '5mm', 'ltwall': '5mm', 'side_ports': {}, **extra}


class UpstreamTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def bundle(self, branches, **extra):
        payload = {'schema': 'e3d-stress-bundle/1', 'name': '连接试验', 'units': 'mm',
                   'axis_order': ['E','N','U'], 'models': [{'pipe': '/P1', 'pipe_attributes': {'pspec':'/A3B'},
                                                        'branches': branches}], 'model_conditions': {}, **extra}
        path = self.root / 'bundle.json'
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        return path

    def test_bundle_retains_raw_branch_operating_conditions(self):
        p = self.bundle([branch('/B1',[10,20,30],[100,20,30])])
        geometry = upstream.build_stress_geometry(p)
        self.assertEqual(geometry['branches'][0]['attributes']['pressure'], '0pascal')
        self.assertEqual(geometry['branches'][0]['attributes']['temperature'], '50degC')
        self.assertIn([10,30,-20],[n['xyz_mm'] for n in geometry['nodes']])
        self.assertEqual(geometry['elements'][0]['diameter_mm'],88.9)
        self.assertTrue(any(m['missing'] and m['field'].endswith('outside_diameter_mm') for m in geometry['missing_fields']))

    def test_declared_wrong_units_or_axes_are_rejected(self):
        for bad in ({'units':'inch'}, {'axis_order':['X','Y','Z']}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                upstream.load_e3d_report(self.bundle([branch('/B1',[0,0,0],[100,0,0])],**bad))

    def test_same_coordinates_without_reference_do_not_connect(self):
        p = self.bundle([branch('/B1',[0,0,0],[100,0,0]),branch('/B2',[0,0,0],[100,0,0])])
        geometry = upstream.build_stress_geometry(p)
        self.assertEqual(len(geometry['connected_components']),2)
        self.assertEqual(len(geometry['nodes']),4)

    def test_explicit_branch_reference_connects_matching_endpoints(self):
        p = self.bundle([branch('/B1',[0,0,0],[100,0,0],tref='/B2'),branch('/B2',[100,0,0],[300,0,0],href='/B1')])
        geometry = upstream.build_stress_geometry(p)
        self.assertEqual(len(geometry['connected_components']),1)
        self.assertEqual(len(geometry['nodes']),3)

    def test_mismatched_explicit_reference_is_reported_and_not_forced(self):
        p = self.bundle([branch('/B1',[0,0,0],[100,0,0],tref='/B2'),branch('/B2',[200,0,0],[300,0,0])])
        geometry = upstream.build_stress_geometry(p)
        self.assertEqual(len(geometry['connected_components']),2)
        self.assertTrue(any(w['code']=='reference_coordinate_mismatch' for w in geometry['warnings']))

    def test_explicit_rigid_component_port_can_connect_another_branch(self):
        valve=component('/V1','VALV',[100,0,0],[150,0,0],[200,0,0])
        p=self.bundle([branch('/B1',[0,0,0],[200,0,0],[valve]),
                       branch('/B2',[200,0,0],[400,0,0],href='/V1')])
        geometry=upstream.build_stress_geometry(p)
        self.assertEqual(len(geometry['connected_components']),1)
        self.assertTrue(any(m['operation']=='endpoint_to_explicit_component_port' for m in geometry['mapping']))

    def test_tee_branch_port_is_extended_to_same_centerline_intersection(self):
        tee = component('/T1','TEE',[-100,0,0],[0,0,0],[100,0,0],
                        side_ports={'P3':{'position_mm':[0,0,80]}})
        p = self.bundle([branch('/RUN',[-1000,0,0],[1000,0,0],[tee]),
                         branch('/SIDE',[0,0,80],[0,0,1000],href='/T1')])
        geometry = upstream.build_stress_geometry(p)
        self.assertEqual(len(geometry['connected_components']),1)
        tee_node=geometry['tees'][0]['node']
        self.assertEqual(sum(tee_node in (e['n1'],e['n2']) for e in geometry['elements']),3)
        self.assertEqual(geometry['tees'][0]['type'],3)
        self.assertTrue(any(m['operation']=='endpoint_to_intersection_center' for m in geometry['mapping']))

    def test_bend_uses_intersection_and_restores_radius_from_tangent_geometry(self):
        bend=component('/EL1','ELBO',[0,0,0],[0,0,100],[100,0,100],angle='90degree',radius='0mm')
        geometry=upstream.build_stress_geometry(self.bundle([branch('/B1',[0,0,0],[300,0,100],[bend])]))
        e=geometry['elements'][0]
        self.assertEqual(e['kind'],'bend')
        self.assertAlmostEqual(e['bend_radius_mm'],100)
        self.assertAlmostEqual(e['dy'],100)
        self.assertAlmostEqual(e['dx'],0)
        self.assertEqual(geometry['elements'][1]['dx'],300)

    def test_reducer_keeps_two_actual_sections_and_rigid_keeps_face_length(self):
        reducer=component('/R1','REDU',[100,0,0],[100,0,0],[200,0,0],lbore='50mm',ltwall='4mm')
        valve=component('/V1','VALV',[300,0,0],[350,0,0],[400,0,0],bore='50mm',atwall='4mm',ltwall='4mm')
        geometry=upstream.build_stress_geometry(self.bundle([branch('/B1',[0,0,0],[500,0,0],[reducer,valve])]))
        r=next(e for e in geometry['elements'] if e['kind']=='reducer')
        self.assertEqual((r['diameter_mm'],r['second_diameter_mm'],r['second_thickness_mm']),(88.9,60.3,4))
        v=next(e for e in geometry['elements'] if e['kind']=='rigid')
        self.assertEqual((v['dx'],v['weight_kg']),(100,0))
        self.assertTrue(any(m['source']=='/V1' and m['field']=='weight_kg' for m in geometry['missing_fields']))

    def test_zero_length_closure_is_mapped_without_zero_length_element(self):
        cap=component('/C1','CLOS',[100,0,0],[100,0,0],[100,0,0])
        geometry=upstream.build_stress_geometry(self.bundle([branch('/B1',[0,0,0],[100,0,0],[cap])]))
        entry=next(m for m in geometry['mapping'] if m.get('source_type')=='CLOS')
        self.assertEqual(len(geometry['elements']),1)
        self.assertFalse(any(math.hypot(e['dx'],e['dy'],e['dz'])==0 for e in geometry['elements']))
        self.assertEqual(entry['source'],'/C1')

    def test_report_directory_and_bundle_share_canonical_schema(self):
        model={'pipe':'/P1','pipe_attributes':{},'branches':[branch('/B1',[0,0,0],[100,0,0])]}
        folder=self.root/'report'/'P1';folder.mkdir(parents=True)
        (folder/'模型回读.json').write_text(json.dumps(model),encoding='utf-8')
        from_dir=upstream.build_stress_geometry(folder.parent)
        from_bundle=upstream.build_stress_geometry(self.bundle(model['branches']))
        self.assertEqual(from_dir['elements'],from_bundle['elements'])
        self.assertEqual(from_dir['nodes'],from_bundle['nodes'])

    def test_surface_connection_joins_owner_axis_and_preserves_total_rigid_weight(self):
        instrument=component('/I1','INST',[100,0,0],[200,0,0],[300,0,0],weight_kg=20)
        p=self.bundle([branch('/MAIN',[0,0,0],[400,0,0],[instrument]),
                       branch('/DRAIN',[200,0,-50],[200,0,-500],href='/I1/P1',bore='20mm')])
        payload=json.loads(p.read_text(encoding='utf-8'))
        payload['models'][0]['attachment_connections']=[{'name':'/I1/P1','owner':'/I1',
            'position_mm':[200,0,-50],'cref':'/DRAIN','bore_mm':20,'direction':'D','source':'原生表面连接回读'}]
        p.write_text(json.dumps(payload),encoding='utf-8')
        geometry=upstream.build_stress_geometry(p)
        self.assertEqual(len(geometry['connected_components']),1)
        rigid=[e for e in geometry['elements'] if e['kind']=='rigid']
        self.assertEqual(len(rigid),2)
        self.assertEqual(sum(e['weight_kg'] for e in rigid),20)
        center=next(t['node'] for t in geometry['tees'] if t['source']=='/I1/P1')
        self.assertEqual(sum(center in (e['n1'],e['n2']) for e in geometry['elements']),3)
        self.assertTrue(any(w['code']=='surface_connection_flexibility_unverified' for w in geometry['warnings']))

    def test_invalid_geometry_does_not_silently_create_model(self):
        with self.assertRaises(ValueError):
            upstream.build_stress_geometry(self.bundle([branch('/B1',[float('nan'),0,0],[100,0,0])]))


if __name__ == '__main__':
    unittest.main()
