"""输入回显的继承、单位、舍入与拒绝边界；不启动CAESAR或访问网络。"""

from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from document_input import LBF_TO_N, parse_document


FIRST = '''From 10 To 20 DX= 1.000 ft.
PIPE
Dia= 4.500 in.   Wall= .237 in.
GENERAL
T1= 290 F   P1= 236.5000 lb./sq.in.   Mat= (106)A106 Grade B
E= 29,400,000 lb./sq.in.   EH1= 28,350,000 lb./sq.in.
v= .292
Pipe Den= .2830000 lb./cu.in.   Fluid Den= .0006000 lb./cu.in.
Insul Thk= .000 in.
ALLOWABLE STRESSES
B31.3 (2020) Cycle Max Switch= ---   Sc= 20,000 lb./sq.in.
Sh1= 20,000 lb./sq.in.   Sy= 35,000 lb./sq.in.
'''


def listing(main, coordinates='', prefix=''):
    return (prefix + '=== Original PDF page 36 ===\nPIPE DATA\n' + main
            + 'INPUT UNITS USED...\nUNITS= ENGLISH NOM/SCH INPUT= ON\n'
              '=== Original PDF page 42 ===\nSETUP FILE PARAMETERS\n'
              'MIN WALL MILL TOLERANCE = 12.5000\n'
              'DEFAULT AMBIENT TEMPERATURE= 70.0000 F\n'
              'DEFAULT CODE = B31.3 2020\n'
            + ('=== Original PDF page 43 ===\nCOORDINATE REPORT\n'
               '/----------------(in.)----------------/\nNODE X Y Z\n' + coordinates
               if coordinates else ''))


class DocumentInputTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='caesar-document-input-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def parse(self, text):
        source = self.root / 'input.txt'
        source.write_text(text, encoding='utf-8')
        result = parse_document(source)
        self.assertEqual(result['source'], str(source.resolve()))
        self.assertEqual(len(result['sha256']), 64)
        return result

    def test_conditions_and_section_inherit_but_auxiliary_cards_and_axes_do_not(self):
        text = listing(FIRST + '''RIGID Weight= 53.00 lb. Type=Flange
RESTRAINTS
Node 20 +Y Mu= .30
Node 20 -Y K= 10,000 lb./in.
FORCES & MOMENTS
Node 20 FY4= 475.000 lb.
From 20 To 30 DY= .667 ft.
From 30 To 40 DZ= 1.000 ft.
GENERAL
T1= 25 F   P1= 31.8000 lb./sq.in.   Fluid Den= .0001000 lb./cu.in.
''')
        result = self.parse(text)
        self.assertTrue(result['ready_for_model'], result['blocking_issues'])
        first, second, third = result['elements']
        self.assertEqual(first['kind'], 'rigid')
        self.assertEqual(second['kind'], 'pipe')
        self.assertNotIn('weight_kg', second)
        self.assertEqual(second['restraints'], [])
        self.assertEqual(second['forces'], [])
        self.assertEqual(len(result['forces']), 1)
        self.assertEqual(second['dx'], 0)
        self.assertAlmostEqual(second['dy'], .667 * 304.8)
        self.assertEqual(second['diameter_mm'], first['diameter_mm'])
        self.assertAlmostEqual(second['conditions']['temperature_c'], 143.33333333333334)
        self.assertAlmostEqual(third['conditions']['temperature_c'], -3.888888888888889)
        self.assertAlmostEqual(third['conditions']['pressure_mpa'], .2192532819227424)
        self.assertAlmostEqual(third['conditions']['ambient_c'], 21.11111111111111)
        self.assertEqual(third['conditions']['mill_tolerance_percent'], 12.5)
        self.assertEqual(third['conditions']['material_id'], 106)
        self.assertEqual(third['provenance']['conditions.material_id']['defined_on_element'], 1)
        self.assertEqual(third['provenance']['conditions.material_id']['state'], 'inherited')
        plus_y, minus_y = first['restraints']
        self.assertEqual(plus_y['friction'], .3)
        self.assertNotIn('friction', minus_y)
        self.assertNotIn('stiffness_n_per_mm', plus_y)
        self.assertAlmostEqual(minus_y['stiffness_n_per_mm'], 10000 * LBF_TO_N / 25.4)
        self.assertNotIn('corrosion_mm', first['conditions'])
        self.assertIn('corrosion_mm', {row['field'] for row in result['missing_fields']})

    def test_coordinate_table_refines_printed_feet_with_traceable_rounding(self):
        result = self.parse(listing(FIRST + 'From 20 To 30 DY= .667 ft.\n',
                                    '10 0.000 0.000 0.000\n20 12.000 0.000 0.000\n'
                                    '30 12.000 8.000 0.000\n20 12.000 0.000 0.000\n'))
        self.assertTrue(result['ready_for_model'], result['blocking_issues'])
        self.assertEqual(len(result['nodes']), 3)
        second = result['elements'][1]
        self.assertAlmostEqual(second['dy'], 203.2)
        self.assertAlmostEqual(second['printed_delta_mm'][1], 203.3016)
        self.assertAlmostEqual(second['coordinate_rounding_difference_mm'][1], -.1016)
        evidence = second['provenance']['dy']
        self.assertEqual(evidence['state'], 'derived_from_coordinate_report')
        self.assertEqual(evidence['to']['page'], 43)
        self.assertEqual(evidence['to']['raw_unit'], 'in.')

    def test_coordinate_conflicts_and_missing_nodes_block_model(self):
        wrong = self.parse(listing(FIRST, '10 .000 .000 .000\n20 13.000 .000 .000\n'))
        self.assertFalse(wrong['ready_for_model'])
        self.assertIn('coordinate_delta_mismatch', {row['code'] for row in wrong['blocking_issues']})
        missing = self.parse(listing(FIRST, '10 0 0 0\n'))
        self.assertFalse(missing['ready_for_model'])
        self.assertIn('incomplete_coordinate_report', {row['code'] for row in missing['blocking_issues']})

    def test_force_slots_and_moment_units_keep_omitted_slots_and_signs(self):
        result = self.parse(listing(FIRST + '''FORCES & MOMENTS
Node 20 FX2= -950.00 lb.   FY2= 950.00 lb.
MZ4= 12.000 in.lb.
'''))
        self.assertTrue(result['ready_for_model'], result['blocking_issues'])
        force = result['forces'][0]
        self.assertEqual(len(force['cases']), 4)
        self.assertIsNone(force['cases'][0])
        self.assertIsNone(force['cases'][2])
        self.assertAlmostEqual(force['cases'][1]['fx_n'], -950 * LBF_TO_N)
        self.assertAlmostEqual(force['cases'][1]['fy_n'], 950 * LBF_TO_N)
        self.assertAlmostEqual(force['cases'][3]['mz_nm'], 12 * LBF_TO_N * .0254)
        self.assertEqual(force['provenance']['F2.fx_n']['raw_value'], '-950.00')
        self.assertEqual(force['provenance']['F2.fz_n']['state'], 'native_omitted_component_zero')

    def test_bend_intermediate_nodes_and_weld_identity_are_auxiliary_only(self):
        result = self.parse(listing(FIRST + '''BEND at "TO" end
Radius= 15.000 in. (LONG)   Bend Angle= 45.000   Angle/Node @1= 22.50 55
From 20 To 30 DY= 2.000 ft.
SIF's & TEE's
Node 20 Girth Butt Weld
'''))
        self.assertTrue(result['ready_for_model'], result['blocking_issues'])
        self.assertEqual(len(result['elements']), 2)
        self.assertEqual(result['elements'][0]['bend_intermediate_nodes'][0]['node'], 55)
        self.assertAlmostEqual(result['elements'][0]['bend_radius_mm'], 381)
        self.assertEqual(result['tees'][0]['type'], 7)
        self.assertFalse(result['tees'][0]['is_branch_tee'])
        self.assertEqual(result['elements'][1]['kind'], 'pipe')

    def test_unknown_nonempty_auxiliary_card_and_units_never_disappear(self):
        for extra in ('EXPANSION JOINT\nAxial Stiff= 100 lb./in.\n',
                      'GENERAL\nUnrecognised Physical Field= 17\n',
                      'GENERAL\nP1= 12 widgets\n'):
            with self.subTest(extra=extra):
                result = self.parse(listing(FIRST + extra))
                self.assertFalse(result['ready_for_model'])
                self.assertTrue(result['blocking_issues'])
                self.assertFalse(result['analysis_complete'])
        unknown = self.parse(listing(FIRST + 'EXPANSION JOINT\nAxial Stiff= 100 lb./in.\n'))
        self.assertTrue(unknown['unknown_cards'])
        self.assertEqual(unknown['unknown_cards'][0]['evidence']['page'], 36)

    def test_missing_geometry_and_truncated_listing_refuse_model(self):
        missing = self.parse(listing(FIRST.replace('DX= 1.000 ft.', '')))
        self.assertFalse(missing['ready_for_model'])
        self.assertIn('missing_geometry', {row['code'] for row in missing['blocking_issues']})
        truncated = self.parse('PIPE DATA\n' + FIRST)
        self.assertFalse(truncated['ready_for_model'])
        self.assertIn('incomplete_input_listing', {row['code'] for row in truncated['blocking_issues']})

    def test_unknown_auxiliary_block_in_aggregate_echo_also_blocks(self):
        text = listing(FIRST).replace('INPUT UNITS USED...',
            'MATERIAL Changes:\nEXPANSION JOINTS\n10 20\nAxial Stiff= 100 lb./in.\nINPUT UNITS USED...')
        result = self.parse(text)
        self.assertFalse(result['ready_for_model'])
        self.assertIn('EXPANSION JOINTS', {row['card'] for row in result['unknown_cards']})
        known = listing(FIRST + 'REDUCER\nDiam2= 3.500 in. Wall2= .216 in.\n').replace('INPUT UNITS USED...',
            'MATERIAL Changes:\nREDUCERS\n10 20\nDiam2= 3.500 in. Wall2= .216 in.\nINPUT UNITS USED...')
        self.assertTrue(self.parse(known)['ready_for_model'])

    def test_load_case_listing_is_separate_from_summary_conditions(self):
        prefix = ('=== Original PDF page 3 ===\nDownstream Static Pipe Temperature (T1) = 282 F\n'
                  'Downstream Static Pressure (P1) = 82.5 psig\n'
                  '=== Original PDF page 8 ===\nLISTING OF STATIC LOAD CASES FOR THIS ANALYSIS\n'
                  '1 (SUS) W+P1\n2 (OCC) W+P1+F1\nCAESAR II LOAD CASE REPORT\n'
                  'CASE 2 (OCC) W+P1+F1\nTIME STEP 1 - NO THERMAL\n'
                  'Elastic Modulus: EC\nFriction Mult.: 1.0000\n')
        result = self.parse(listing(FIRST, prefix=prefix))
        self.assertEqual([case['expression'] for case in result['load_cases']], ['W+P1', 'W+P1+F1'])
        self.assertEqual(result['load_cases'][1]['raw_options']['Elastic Modulus'], 'EC')
        self.assertEqual(result['load_cases'][1]['description'], 'TIME STEP 1 - NO THERMAL')
        self.assertEqual(result['elements'][0]['conditions']['temperature_c'], 143.33333333333334)
        self.assertIn('summary_is_not_element_override', {row['code'] for row in result['review_issues']})
        self.assertFalse(result['e3d_origin_proven'])
        self.assertFalse(result['ready_for_analysis'])

    def test_results_only_multiple_models_and_image_only_pdf_are_rejected(self):
        with self.assertRaisesRegex(ValueError, 'PIPE DATA'):
            self.parse('B31.3 STRESSES REPORT\n26.1 @Node 110\n')
        with self.assertRaisesRegex(ValueError, '多套'):
            self.parse(listing(FIRST) + listing(FIRST))
        from pypdf import PdfWriter
        source = self.root / 'scan.pdf'
        writer = PdfWriter()
        writer.add_blank_page(width=612, height=792)
        writer.write(source)
        with self.assertRaisesRegex(ValueError, '扫描|文字'):
            parse_document(source)


if __name__ == '__main__':
    unittest.main()
