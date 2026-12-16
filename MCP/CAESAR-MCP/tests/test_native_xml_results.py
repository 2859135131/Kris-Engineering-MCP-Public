"""用独立小样本验证单位、缺失数据和失败状态；不启动任何厂商程序。"""

import copy
import hashlib
import math
from pathlib import Path
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import native_xml_results as reader


def stress_report(label, status='CODE STRESS CHECK PASSED', allowable=2000, percentage=50):
    report = ET.Element('STRESS_REPORT', NUM_ELEMENTS='1', LOADCASE=label,
                        CODE='B31.3 -2016', CODE_CHECK=status)
    element = ET.SubElement(report, 'ELEMENT', NAME='', FROM_NODE='10', TO_NODE='20',
                            STRESS_UNITS='lb./sq.in.', CODE='B31.3 -2016', STRESS_CNVCON='1')
    values = dict(AXIAL_STRESS=100, BENDING_STRESS=200, TORSION_STRESS=-30, HOOP_STRESS=400,
                  MAX_STRESS_INTENSITY=1100, CODE_STRESS=1000, ALLOWABLE_STRESS=allowable,
                  SIF_IN_PLANE=2, SIF_OUT_PLANE=3, PERCENTAGE=percentage)
    for name, value in values.items():
        ET.SubElement(element, name, FROM=str(value), TO=str(value))
    highest = ET.SubElement(report, 'HIGHEST')
    for name in set(reader.STRESS_TAGS) - {'SIF_IN_PLANE', 'SIF_OUT_PLANE'}:
        ET.SubElement(highest, name, HIVALUE=str(-1 if name == 'PERCENTAGE' and status.startswith('NO ') else values[name]),
                      NODE='-1' if name == 'PERCENTAGE' and status.startswith('NO ') else '20')
    return report


def fixture():
    root = ET.Element('CAESARII', VERSION='11.00.00.4800', XML_TYPE='Output')
    model = ET.SubElement(root, 'PIPINGMODEL', JOBNAME=r'C:\isolated\MODEL._P', ISSUE_NO='')
    label = 'CASE 1 (SUS) W+P1'
    disp = ET.SubElement(model, 'DISPLACEMENT_REPORT', NUM_NODES='1', LOADCASE=label)
    node = ET.SubElement(disp, 'NODE', NUMBER='10')
    ET.SubElement(node, 'TRANSLATIONS', DX='1', DY='-2', DZ='2', UNITS='in.', CNVCON='1')
    ET.SubElement(node, 'ROTATIONS', RX='180', RY='0', RZ='-90', UNITS='deg.')
    rest = ET.SubElement(model, 'RESTRAINT_REPORT', NUM_RESTRAINTS='2', LOADCASE=label)
    for kind in ('Rigid X', 'Rigid Y'):
        item = ET.SubElement(rest, 'RESTRAINT', NODE='10', TYPE=kind, TAG='', GUID='')
        ET.SubElement(item, 'FORCES', FX='1', FY='2', FZ='3', RESULTANT=str(math.sqrt(14)), UNITS='lb.', CNVCON='1')
        ET.SubElement(item, 'MOMENTS', MX='12', MY='-24', MZ='0', RESULTANT=str(math.sqrt(720)), UNITS='ft.lb.', CNVCON='0.083333')
    for name in ('GLOBAL_FORCE_REPORT', 'LOCAL_FORCE_REPORT'):
        report = ET.SubElement(model, name, NUM_ELEMENTS='1', LOADCASE=label)
        element = ET.SubElement(report, 'ELEMENT', NAME='', FROM_NODE='10', TO_NODE='20')
        if name == 'GLOBAL_FORCE_REPORT':
            for tag in ('AXIAL_FORCES', 'SHEAR_FORCES', 'BENDING_MOMENTS', 'TORSION_MOMENTS'):
                ET.SubElement(element, tag, FROM='2', TO='-2')
        for tag, axes in [('FORCES', ('FX', 'FY', 'FZ')), ('MOMENTS', ('MX', 'MY', 'MZ'))]:
            group = ET.SubElement(element, tag)
            ET.SubElement(group, 'FROM', **dict(zip(axes, ('1', '2', '3'))))
            ET.SubElement(group, 'TO', **dict(zip(axes, ('-1', '-2', '-3'))))
        ET.SubElement(element, 'UNITS', FORCE='lb.', MOMENT='ft.lb.', FORCE_CNVCON='1', MOMENT_CNVCON='0.083333')
    model.append(stress_report(label))
    model.append(stress_report('CASE 2 (OPE) W+T1+P1', 'NO CODE STRESS CHECK PROCESSED', 0, 0))
    model.append(stress_report('CASE 3 (Alt-SUS) W+P1'))
    return root


class NativeXmlResultsTests(unittest.TestCase):
    def read(self, root=None, **kwargs):
        return reader.parse_native_xml(ET.tostring(fixture() if root is None else root), **kwargs)

    def test_units_convert_once_and_preserve_multiple_restraints(self):
        result = self.read()
        case = result['cases'][0]
        self.assertEqual(result['units']['moment'], ['ft.lb.'])
        self.assertEqual(case['displacement_rows'][0]['normalized']['dx_mm'], 25.4)
        self.assertAlmostEqual(case['displacement_rows'][0]['normalized']['rx_rad'], math.pi)
        self.assertAlmostEqual(case['summary']['max_translation_mm'], 76.2)
        self.assertEqual(len(case['restraint_rows']), 2)
        row = case['restraint_rows'][0]
        self.assertAlmostEqual(row['normalized']['fx_N'], reader.LBF_N)
        self.assertAlmostEqual(row['normalized']['mx_Nm'], 12 * reader.FTLBF_NM)
        self.assertEqual(row['conversion_constants']['moment'], .083333)

    def test_xml_axial_is_not_mislabeled_as_input_or_slp(self):
        case = self.read()['cases'][0]
        row = case['stress_rows'][1]
        self.assertEqual((row['node'], row['element_from'], row['element_to'], row['end']), (20, 10, 20, 'to'))
        self.assertAlmostEqual(row['normalized']['axial_stress_mpa'], 100 * reader.PSI_MPA)
        self.assertNotIn('slp_mpa', row['normalized'])
        self.assertNotIn('f_over_a_mpa', row['normalized'])
        self.assertEqual(case['summary']['max_ratio_percent'], 50)
        self.assertAlmostEqual(case['summary']['max_code_stress_mpa'], 1000 * reader.PSI_MPA)

    def test_stress_only_reports_are_none_not_zero(self):
        case = self.read()['cases'][2]
        self.assertEqual(case['stress_type'], 'ALT-SUS')
        self.assertTrue(case['reports_available']['stresses'])
        self.assertFalse(case['reports_available']['restraints'])
        self.assertIsNone(case['displacement_rows'])
        self.assertIsNone(case['restraint_rows'])
        self.assertIsNone(case['global_force_rows'])
        self.assertIsNone(case['summary']['max_translation_mm'])

    def test_no_code_check_is_not_pass_and_zero_ratio_is_unavailable(self):
        case = self.read()['cases'][1]
        self.assertEqual(case['code_check_status'], 'not_processed')
        self.assertIsNone(case['summary']['max_ratio_percent'])
        self.assertIsNone(case['stress_rows'][0]['normalized']['ratio_percent'])
        self.assertEqual(case['stress_rows'][0]['raw']['percentage'], 0)
        self.assertEqual(case['vendor_highest']['percentage'], {'value': -1, 'node': -1})
        self.assertIsNotNone(case['summary']['max_code_stress_mpa'])

    def test_zero_allowable_does_not_supply_a_check(self):
        root = fixture()
        root.find('.//STRESS_REPORT/ELEMENT/ALLOWABLE_STRESS').set('FROM', '0')
        row = self.read(root)['cases'][0]['stress_rows'][0]
        self.assertFalse(row['code_check_available'])
        self.assertIsNone(row['normalized']['ratio_percent'])

    def test_unknown_and_failed_code_status_remain_distinct(self):
        root = fixture()
        report = root.find('.//STRESS_REPORT')
        report.set('CODE_CHECK', 'CODE STRESS CHECK FAILED')
        self.assertEqual(self.read(root)['cases'][0]['code_check_status'], 'failed')
        report.set('CODE_CHECK', 'UNRECOGNIZED NEW STATUS')
        case = self.read(root)['cases'][0]
        self.assertEqual(case['code_check_status'], 'unknown')
        self.assertIsNone(case['summary']['max_ratio_percent'])

    def test_expected_dto_identity_handles_alt_and_own_l_number(self):
        expected = [dict(number=1, definition='W + P1', stress_type='SUS'),
                    dict(number=2, definition='W+T1+P1', stress_type='OPE'),
                    dict(number=3, definition='L3=W+P1', stress_type='SUS', alternate_sus_occ=True)]
        self.assertTrue(self.read(expected_cases=expected)['expected_cases_verified'])
        expected[2]['alternate_sus_occ'] = False
        with self.assertRaisesRegex(reader.NativeXmlError, 'definitions differ'):
            self.read(expected_cases=expected)

    def test_missing_extra_and_duplicate_expected_cases_are_rejected(self):
        for expected in [[], ['CASE 1 (SUS) W+P1'], ['CASE 1 (SUS) W+P1'] * 3]:
            with self.subTest(expected=expected), self.assertRaises(reader.NativeXmlError):
                self.read(expected_cases=expected)

    def test_conflicting_case_labels_do_not_merge(self):
        root = fixture()
        root.find('.//RESTRAINT_REPORT').set('LOADCASE', 'CASE 1 (OPE) W+T1+P1')
        with self.assertRaisesRegex(reader.NativeXmlError, 'Conflicting identities'):
            self.read(root)

    def test_duplicate_report_is_not_double_counted(self):
        root = fixture()
        model = root.find('PIPINGMODEL')
        model.append(copy.deepcopy(model.find('RESTRAINT_REPORT')))
        with self.assertRaisesRegex(reader.NativeXmlError, 'Duplicate RESTRAINT_REPORT'):
            self.read(root)

    def test_counts_and_missing_numeric_fields_fail_closed(self):
        for attr, value in [('NUM_NODES', '2'), ('NUM_NODES', 'NaN')]:
            root = fixture()
            root.find('.//DISPLACEMENT_REPORT').set(attr, value)
            with self.subTest(value=value), self.assertRaises(reader.NativeXmlError):
                self.read(root)
        for value in [None, 'NaN', 'Infinity', '1e309', '1e308']:
            root = fixture()
            trans = root.find('.//TRANSLATIONS')
            if value is None:
                del trans.attrib['DX']
            else:
                trans.set('DX', value)
            with self.subTest(value=value), self.assertRaises(reader.NativeXmlError):
                self.read(root)

    def test_missing_global_component_and_summary_are_rejected(self):
        for path in ['.//GLOBAL_FORCE_REPORT/ELEMENT/AXIAL_FORCES', './/STRESS_REPORT/HIGHEST/CODE_STRESS']:
            root = fixture()
            target = root.find(path)
            for parent in root.iter():
                if target in list(parent):
                    parent.remove(target)
                    break
            with self.subTest(path=path), self.assertRaises(reader.NativeXmlError):
                self.read(root)

    def test_unknown_units_and_unknown_report_are_rejected(self):
        root = fixture()
        root.find('.//MOMENTS').set('UNITS', 'torque-units')
        with self.assertRaisesRegex(reader.NativeXmlError, 'Unsupported moment unit'):
            self.read(root)
        root = fixture()
        ET.SubElement(root.find('PIPINGMODEL'), 'FUTURE_REPORT')
        with self.assertRaisesRegex(reader.NativeXmlError, 'unsupported child'):
            self.read(root)

    def test_truncation_dtd_wrong_type_and_empty_output_are_rejected(self):
        cases = [ET.tostring(fixture())[:-5], b'<!DOCTYPE CAESARII [<!ENTITY a "test">]><CAESARII/>',
                 b'<CAESARII VERSION="11" XML_TYPE="Input"><PIPINGMODEL JOBNAME="x"/></CAESARII>',
                 b'<CAESARII VERSION="11" XML_TYPE="Output"><PIPINGMODEL JOBNAME="x"/></CAESARII>']
        for data in cases:
            with self.subTest(data=data[:60]), self.assertRaises(reader.NativeXmlError):
                reader.parse_native_xml(data)

    def test_file_reader_binds_exact_bytes_and_does_not_write(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'MODEL_OUTPUT.xml'
            raw = ET.tostring(fixture())
            path.write_bytes(raw)
            before = path.stat().st_mtime_ns
            result = reader.load_native_xml_results(path)
            self.assertEqual(result['sources'][0]['sha256'], hashlib.sha256(raw).hexdigest())
            self.assertEqual(result['sources'][0]['mtime_ns'], before)
            self.assertEqual(path.read_bytes(), raw)
            self.assertEqual(path.stat().st_mtime_ns, before)


if __name__ == '__main__':
    unittest.main()
