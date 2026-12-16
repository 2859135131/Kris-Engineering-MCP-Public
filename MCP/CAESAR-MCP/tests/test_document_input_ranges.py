"""真实页范围、SI回显、汇总补证及分布荷载；不操作CAESAR或创建工程任务。"""

from collections import Counter
import hashlib
import io
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from document_input import LBF_TO_N, parse_document
from tests.test_document_input import FIRST, listing


class DocumentInputRangeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def pdf(self, texts):
        # 仅mock PDF文字提取，真实源字节与SHA由_read读取，检查传入同一BytesIO快照。
        source = self.root / 'whole-original.pdf'
        source.write_bytes(b'%PDF full original bytes including unselected content')
        pages = [SimpleNamespace(extract_text=lambda text=text: text) for text in texts]
        reader = patch('pypdf.PdfReader', return_value=SimpleNamespace(pages=pages, is_encrypted=False))
        mocked = reader.start()
        self.addCleanup(reader.stop)
        return source, mocked

    def parse_text(self, text):
        source = self.root / 'input.txt'
        source.write_text(text, encoding='utf-8')
        return parse_document(source)

    def test_selected_pdf_page_preserves_physical_page_full_sha_and_document_line(self):
        text = 'PIPE DATA\n' + FIRST + 'INPUT UNITS USED...\n'
        source, reader = self.pdf(['outside line 1\noutside line 2', text, text])
        with self.assertRaisesRegex(ValueError, '多套'):
            parse_document(source)
        result = parse_document(source, page_range=[2, 2])
        self.assertTrue(result['ready_for_model'], result['blocking_issues'])
        self.assertEqual(result['page_count'], 3)
        self.assertEqual(result['page_range'], [2, 2])
        self.assertEqual(result['selected_page_count'], 1)
        self.assertEqual(result['sha256'], hashlib.sha256(source.read_bytes()).hexdigest())
        node = result['elements'][0]['provenance']['n1']
        self.assertEqual((node['page'], node['line'], node['document_line']), (2, 2, 4))
        self.assertIsInstance(reader.call_args[0][0], io.BytesIO)
        self.assertEqual(reader.call_args[0][0].getvalue(), source.read_bytes())
        self.assertTrue(all(row['page'] == 2 for row in result['text_evidence']))

    def test_invalid_page_ranges_and_text_page_marker_ranges_are_rejected(self):
        source, _ = self.pdf(['PIPE DATA\n' + FIRST + 'INPUT UNITS USED...\n'])
        for invalid in ([], [1], [1, 1, 1], [True, 1], [1., 1], [0, 1], [2, 1], [1, 2], '1-1'):
            with self.subTest(value=invalid), self.assertRaisesRegex(ValueError, 'page_range'):
                parse_document(source, page_range=invalid)
        text = self.root / 'page-marked.txt'
        text.write_text(listing(FIRST), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '仅用于原始PDF'):
            parse_document(text, page_range=[36, 43])

    def test_unselected_blank_or_dynamic_page_cannot_contaminate_selected_model(self):
        text = 'PIPE DATA\n' + FIRST + 'INPUT UNITS USED...\n'
        source, _ = self.pdf(['', text, 'PIPE DATA\nFrom 900 To 999 DX= 10 widgets\n'])
        result = parse_document(source, page_range=[2, 2])
        self.assertTrue(result['ready_for_model'], result['blocking_issues'])
        self.assertEqual(result['empty_pdf_pages'], [])
        self.assertEqual(result['statistics']['core_elements'], 1)

    def test_only_real_following_appendix_heading_can_confirm_a_selected_listing_end(self):
        source, _ = self.pdf(['PIPE DATA\n' + FIRST, 'APPENDIX D: other engineering model\n'])
        result = parse_document(source, page_range=[1, 1])
        self.assertTrue(result['ready_for_model'], result['blocking_issues'])
        self.assertEqual(result['selection_end_boundary']['page'], 2)
        self.assertIn('source_appendix_end_boundary', {r['code'] for r in result['review_issues']})
        self.assertTrue(all(r['page'] == 1 for r in result['text_evidence']))
        source, _ = self.pdf(['PIPE DATA\n' + FIRST, 'From 20 To 30 DY=1 ft.\n'])
        result = parse_document(source, page_range=[1, 1])
        self.assertFalse(result['ready_for_model'])
        self.assertIn('incomplete_input_listing', {r['code'] for r in result['blocking_issues']})

    def test_pure_control_pdf_margin_is_review_evidence_and_parameter_text_still_blocks(self):
        controls = '\x01\x02\x03 \x0e\x0f'
        text = ('PIPE DATA\n' + FIRST + '\n' * 25 + controls + '\n' + 'GENERAL\n' * 7
                + 'From 20 To 30 DY=1 ft.\nINPUT UNITS USED...\n')
        source, _ = self.pdf([text])
        result = parse_document(source, page_range=[1, 1])
        # 本页正文的乱码不在页边，仍不得当作可忽略物理字段。
        self.assertFalse(result['ready_for_model'])
        source, _ = self.pdf([controls + '\nPIPE DATA\n' + FIRST + 'INPUT UNITS USED...\n'])
        result = parse_document(source, page_range=[1, 1])
        self.assertTrue(result['ready_for_model'], result['blocking_issues'])
        self.assertEqual(result['unreadable_pdf_margin_entries'][0]['text'], controls)
        self.assertIn('unmapped_pdf_margin_text', {x['code'] for x in result['review_issues']})
        source, _ = self.pdf(['PIPE DATA\n' + FIRST + controls + ' Axial=17\nINPUT UNITS USED...\n'])
        result = parse_document(source, page_range=[1, 1])
        self.assertFalse(result['ready_for_model'])
        self.assertTrue(any('Axial=17' in row['unparsed_text'] for row in result['unknown_cards']))


class DocumentInputSiAndAuxiliaryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def parse(self, text):
        path = self.root / 'input.txt'
        path.write_text(text, encoding='utf-8')
        return parse_document(path)

    def test_si_density_unit_continuation_anchor_kr_and_hydro_pressure_keep_evidence(self):
        main = '''From 10 To 15 DY= 120.650 mm.
PIPE
Dia= 273.050 mm. Wall= 9.000 mm. Cor= .000 mm. Insul= .000 mm.
GENERAL
T1= 60 C P1= 5,000 KPa Mat= (106)A106 Grade B E= 203,395,328
KPa
v= .292 Pipe Den= .0078334 kg./cu.cm.
RIGID Weight= 409.24 N.
RESTRAINTS
Node 10 ANC K= 6,000,000 N./cm. Kr= 6,000,000 N.m./deg
From 15 To 20 DY= 579.350 mm.
GENERAL
PHyd= 7,500 KPa
BEND at "TO" end
Radius= 381 mm. (LONG) Bend Angle= 90 Angle/Node @1= 45 19
Angle/Node @2= 0 18
From 20 To 30 DZ= 800 mm.
'''
        text = listing(main).replace('INPUT UNITS USED...', 'MATERIAL Changes:\nRIGIDS\n10 15\nWeight=409.24 N.Type=Flange\nINPUT UNITS USED...', 1)
        result = self.parse(text)
        self.assertTrue(result['ready_for_model'], result['blocking_issues'])
        first, bend, _ = result['elements']
        self.assertAlmostEqual(first['weight_kg'], 409.24 / 9.80665)
        self.assertEqual(first['rigid_type'], 2)
        self.assertEqual(first['provenance']['rigid_type']['raw_value'], 'Flange')
        self.assertAlmostEqual(first['conditions']['elastic_modulus_mpa'], 203395.328)
        self.assertAlmostEqual(first['conditions']['pipe_density_kg_m3'], 7833.4)
        self.assertEqual(first['provenance']['conditions.elastic_modulus_mpa']['continuation_lines'][0]['text'], 'KPa')
        self.assertTrue(any(row['text'] == 'KPa' for row in result['text_evidence']))
        self.assertEqual(first['conditions']['corrosion_mm'], 0)
        self.assertEqual(first['conditions']['insulation_mm'], 0)
        self.assertNotIn('hydrotest_pressure_mpa', first['conditions'])
        self.assertEqual(bend['conditions']['hydrotest_pressure_mpa'], 7.5)
        self.assertEqual(bend['bend_intermediate_nodes'][1]['angle_deg'], 0)
        self.assertEqual(bend['bend_intermediate_nodes'][1]['node'], 18)
        self.assertEqual(result['restraints'][0]['stiffness_n_per_mm'], 600000)
        self.assertEqual(result['restraints'][0]['stiffness_nm_per_deg'], 6000000)
        self.assertIn('fluid_density_kg_m3', {row['field'] for row in result['missing_fields']})

    def test_missing_graphic_type_retains_missing_source_and_summary_cannot_guess_or_overwrite(self):
        main = FIRST + 'RIGID Weight= 100 lb.\n'
        result = self.parse(listing(main))
        self.assertTrue(result['ready_for_model'], result['blocking_issues'])
        self.assertNotIn('rigid_type', result['elements'][0])
        self.assertIn('rigid_type', {item['field'] for item in result['missing_fields']})
        for summary in ('10 20\nWeight=101 lb.Type=Flange\n', '20 30\nWeight=100 lb.Type=Flange\n'):
            text = listing(main).replace('INPUT UNITS USED...', 'MATERIAL Changes:\nRIGIDS\n' + summary + 'INPUT UNITS USED...', 1)
            result = self.parse(text)
            self.assertFalse(result['ready_for_model'])
            self.assertEqual(result['elements'][0]['weight_kg'], 45.359237)

    def test_double_flanged_bend_bar_and_kn_printed_aliases_have_physical_meaning(self):
        main = FIRST.replace('P1= 236.5000 lb./sq.in.', 'P1=3.5000 bars PHyd=.0000 bars')
        main += ('DOUBLE FLANGED BEND at "TO" end\nRadius=152.4 mm. (LONG) Bend Angle=90 Angle/Node @1=45 19\n'
                 'From 20 To 30 DY=1 ft.\nRIGID Weight=.09 KN.Type=Unspecified\n')
        result = self.parse(listing(main))
        self.assertTrue(result['ready_for_model'], result['blocking_issues'])
        first, second = result['elements']
        self.assertAlmostEqual(first['conditions']['pressure_mpa'], .35)
        self.assertEqual(first['conditions']['hydrotest_pressure_mpa'], 0)
        self.assertEqual(first['bend_flange_count'], 2)
        self.assertEqual(first['provenance']['bend_flange_count']['raw_value'], 'DOUBLE')
        self.assertAlmostEqual(second['weight_kg'], 90 / 9.80665)

    def test_coordinates_stop_at_next_report_and_continue_on_same_table_next_page(self):
        coordinates = ('10 0 0 0\n=== Original PDF page 44 ===\nINPUT LISTING\n'
                       '20 12 0 0\nDISPLACEMENTS REPORT: Nodal Movements\nCASE 1 (OPE) W+T1+P1\n'
                       'Node DX mm. DY mm. DZ mm. RX deg. RY deg. RZ deg.\n'
                       '10 0 0 0 0 0 0\nNATURAL FREQUENCY REPORT\n1 30 188 .033\n')
        result = self.parse(listing(FIRST, coordinates))
        self.assertTrue(result['ready_for_model'], result['blocking_issues'])
        self.assertEqual([node['id'] for node in result['nodes']], [10, 20])
        self.assertEqual(result['nodes'][1]['provenance']['page'], 44)

    def test_uniform_distribution_inheritance_units_zero_and_sparse_slots_are_explicit(self):
        text = listing(FIRST + '''UNIFORM LOADS
UX1= 1.000 lb./in. UY1= -2.000 lb./in.
From 20 To 30 DY= 1 ft.
From 30 To 40 DY= 1 ft.
UNIFORM LOAD
UY1= 0.000 N./cm.
GX3= 0.0 g's GY3= 0.0 g's GZ3= 1.0 g's
''')
        result = self.parse(text)
        self.assertTrue(result['ready_for_model'], result['blocking_issues'])
        records = result['uniform_loads']
        self.assertEqual([row['element_id'] for row in records], [1, 3])
        self.assertAlmostEqual(records[0]['cases'][0]['x'], LBF_TO_N / .0254)
        self.assertAlmostEqual(records[0]['cases'][0]['y'], -2 * LBF_TO_N / .0254)
        self.assertEqual(records[1]['cases'][0]['x'], records[0]['cases'][0]['x'])
        self.assertEqual(records[1]['cases'][0]['y'], 0)
        self.assertIsNone(records[1]['cases'][1])
        self.assertEqual(records[1]['cases'][2], {'x': 0., 'y': 0., 'z': 1., 'g_factor': True})
        self.assertIn('U1.x', records[1]['inherited_fields'])
        self.assertIn('U1.y', records[1]['explicit_fields'])

    def test_uniform_mode_switch_or_unknown_unit_does_not_relabel_previous_values(self):
        for extra in ("GX1=1 g's\n", 'UX1=1 widgets\n', 'UX10=1 N/m\n', 'UX1=2 N/m UX1=3 N/m\n'):
            text = listing(FIRST + 'UNIFORM LOADS\nUX1=1 N/m\nFrom 20 To 30 DY=1 ft.\nUNIFORM LOADS\n' + extra)
            result = self.parse(text)
            self.assertFalse(result['ready_for_model'], extra)

    def test_finite_expansion_joint_keeps_only_supplied_stiffnesses_and_units(self):
        main = FIRST + ('EXPANSION JOINT\nAxial K=1,236 lb./in. Trans K=2,482 lb./in. Eff Dia=131.100 mm.\n'
                        'From 20 To 30 DY=1 ft.\n')
        result = self.parse(listing(main))
        self.assertTrue(result['ready_for_model'], result['blocking_issues'])
        joint, pipe = result['elements']
        self.assertEqual(joint['kind'], 'expansion_joint')
        self.assertAlmostEqual(joint['expansion_joint']['axial_stiffness_n_per_mm'], 1236 * LBF_TO_N / 25.4)
        self.assertAlmostEqual(joint['expansion_joint']['transverse_stiffness_n_per_mm'], 2482 * LBF_TO_N / 25.4)
        self.assertEqual(joint['expansion_joint']['effective_diameter_mm'], 131.1)
        self.assertNotIn('torsional_stiffness_nm_per_deg', joint['expansion_joint'])
        self.assertNotIn('bending_stiffness_nm_per_deg', joint['expansion_joint'])
        self.assertNotIn('expansion_joint', pipe)
        self.assertEqual(pipe['kind'], 'pipe')
        self.assertIn('expansion_joint.torsional_stiffness_nm_per_deg', {x['field'] for x in result['missing_fields']})
        self.assertEqual(joint['provenance']['expansion_joint.axial_stiffness_n_per_mm']['raw_unit'], 'lb./in.')

    def test_incomplete_zero_length_negative_or_unknown_expansion_joint_is_rejected(self):
        base = FIRST + 'EXPANSION JOINT\nAxial K=1236 lb./in. Trans K=2482 lb./in. Eff Dia=131.1 mm.\n'
        for invalid in (base.replace('Trans K=2482 lb./in.', ''), base.replace('Axial K=1236', 'Axial K=-1236'),
                        base.replace('DX= 1.000 ft.', 'DX=0 ft.'), base.replace('Eff Dia=131.1 mm.', 'Eff Dia=131.1 widgets'),
                        base + 'Internal Pressure Thrust Option=17\n'):
            result = self.parse(listing(invalid))
            self.assertFalse(result['ready_for_model'])


class DownloadedUnisantaRegressionTests(unittest.TestCase):
    def test_static_appendix_is_read_without_mutating_original_or_mixing_dynamic_input(self):
        path = Path(__file__).resolve().parents[2] / 'inputcase' / 'unisanta-compressor-suction-2019.pdf'
        if not path.exists():
            self.skipTest('仅在本机已下载公开原始案例时验证，CI不访问网络。')
        before = (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns)
        with self.assertRaisesRegex(ValueError, '多套'):
            parse_document(path)
        result = parse_document(path, page_range=[94, 111])
        self.assertTrue(result['ready_for_model'], result['blocking_issues'])
        self.assertEqual(result['page_count'], 136)
        self.assertEqual(result['statistics'], {'core_elements': 23, 'coordinate_nodes': 24,
            'kinds': {'rigid': 4, 'bend': 3, 'pipe': 16}, 'restraints': 4, 'forces': 0, 'tees': 2})
        self.assertEqual(Counter(row['field'] for row in result['missing_fields']),
                         Counter({'fluid_density_kg_m3': 23, 'insulation_density_kg_m3': 23, 'corrosion_mm': 23}))
        self.assertEqual(result['elements'][0]['provenance']['n1']['page'], 96)
        self.assertTrue(all(94 <= item['page'] <= 111 for item in result['text_evidence']))
        self.assertEqual(before, (result['sha256'], path.stat().st_mtime_ns))

    def test_uis_appendix_keeps_expansion_joint_source_gaps_and_real_following_boundary(self):
        path = Path(__file__).resolve().parents[2] / 'inputcase' / 'uis-generator-exhaust-tasintu-2013.pdf'
        if not path.exists():
            self.skipTest('仅在本机已下载公开原始案例时验证，CI不访问网络。')
        before = (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns)
        result = parse_document(path, page_range=[85, 88])
        self.assertTrue(result['ready_for_model'], result['blocking_issues'])
        self.assertEqual(result['page_count'], 104)
        self.assertEqual(result['statistics'], {'core_elements': 18, 'coordinate_nodes': 0,
            'kinds': {'rigid': 6, 'bend': 2, 'pipe': 9, 'expansion_joint': 1}, 'restraints': 12, 'forces': 0, 'tees': 0})
        self.assertEqual(len(result['load_cases']), 8)
        self.assertEqual(result['selection_end_boundary']['page'], 89)
        self.assertEqual(result['elements'][1]['bend_flange_count'], 2)
        self.assertEqual(result['elements'][4]['expansion_joint']['effective_diameter_mm'], 131.1)
        self.assertTrue(all('rigid_type' not in e for e in result['elements'] if e['kind'] == 'rigid'))
        self.assertTrue(all(85 <= item['page'] <= 88 for item in result['text_evidence']))
        self.assertEqual(before, (result['sha256'], path.stat().st_mtime_ns))


if __name__ == '__main__':
    unittest.main()
