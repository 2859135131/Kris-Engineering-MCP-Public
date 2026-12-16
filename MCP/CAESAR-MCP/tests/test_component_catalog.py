"""ASCII组件目录查询回归；用独立合成表验证单位、缺重、歧义和路径守卫。"""

import hashlib
from pathlib import Path
import tempfile
import unittest

import component_catalog as cc


VHD = ('CADWORX.DAT\n0 1\n150\n       1\n4\nFLG   NOFLG THREADSOCKET\n9\n'
       '  GATE GLOBE CHECKCONTRL  BALL  PLUGBTRFLYFLG.PRFLANGE\n0\n')


def specification(metric=True, extra=''):
    return ('[INFORMATION]\nWeightFactor=1.00\nNominalRating=150\n'
            + ('MeasureBore=Metric-Inch\nLibrarySubDirectory=LIB_M\n' if metric
               else 'MeasureBore=Imperial-Inch\nLibrarySubDirectory=LIB_I\n')
            + '[NOTES]\n1=test fixture\n[070-01]\nDataFileSubDirectory=150\n'
            'DataFileName=GAT_F\nStartSize=2\nEndSize=8\nProgramCode=70\n'
            'LongDescription=GATE VALVE, 150LB, FLG\n' + extra)


def table(metric=True, weight='49.89'):
    return ('GATE VALVE, 150LB FLG' + (' (METRIC)' if metric else '') + '\n'
            + ('7.8417 G/CM3 DENSITY\n' if metric else '.2833 LB/IN3 DENSITY\n')
            + '\n("NOM.SIZE" "OD" "LENGTH" "WGT")\n================================\n'
            + (f'(4 114.3 228.6 {weight})\n' if metric else '(4 4.5 9 110)\n'))


class ComponentCatalogTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='caesar-catalog-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.install, self.data = self.root / 'install', self.root / 'data'
        self.install.mkdir()
        for part in ('Spec', 'LIB_I/150', 'LIB_M/150'):
            (self.data / part).mkdir(parents=True)
        (self.install / 'CADWORX.VHD').write_text(VHD, encoding='ascii')
        (self.install / 'GENERIC.VHD').write_text('GENERIC.DAT\n', encoding='ascii')
        (self.install / 'GENERIC.DAT').write_bytes(b'\0\xff\x01legacy binary must not be read')
        self.metric_spec, self.imperial_spec = self.data / 'Spec/150_M.SPC', self.data / 'Spec/150.SPC'
        self.metric_table, self.imperial_table = self.data / 'LIB_M/150/GAT_F.150', self.data / 'LIB_I/150/GAT_F.150'
        self.metric_spec.write_text(specification(), encoding='ascii')
        self.imperial_spec.write_text(specification(False), encoding='ascii')
        self.metric_table.write_text(table(), encoding='ascii')
        self.imperial_table.write_text(table(False), encoding='ascii')

    def query(self, **changes):
        args = dict(class_name='150', family='gate', end_type='FLG', nominal_bore_mm=100,
                    install_dir=self.install, data_dir=self.data)
        args.update(changes)
        return cc.list_candidates(**args)

    def test_catalog_discovery_and_legacy_binary_unsupported(self):
        result = cc.list_catalogs(self.install, self.data)
        rows = {row['catalog_name']: row for row in result['catalogs']}
        self.assertTrue(rows['CADWORX.VHD']['supported'])
        self.assertEqual(rows['CADWORX.VHD']['classes'], ['150'])
        self.assertFalse(rows['GENERIC.VHD']['supported'])
        result = self.query(catalog_name='GENERIC.VHD')
        self.assertFalse(result['supported'])
        self.assertEqual(result['candidates'], [])

    def test_metric_inch_nominal_is_nps_four_not_dn_four(self):
        result = self.query(actual_length_mm=318)
        row = result['candidates'][0]
        self.assertEqual(row['nominal_size_nps_in'], 4)
        self.assertEqual(row['length_mm'], 228.6)
        self.assertEqual(row['weight_kg'], 49.89)
        self.assertAlmostEqual(row['length_difference_mm'], -89.4)
        self.assertFalse(result['exact_auto_match'])
        self.assertFalse(result['trial_compatible'])
        self.assertEqual(row['original_units'], {'nominal_size': 'in (NPS)', 'dimensions': 'mm', 'weight': 'kg'})
        self.assertEqual(row['source_line'], 6)
        self.assertEqual(row['source_sha256'], hashlib.sha256(self.metric_table.read_bytes()).hexdigest())
        self.assertTrue(result['requires_engineering_confirmation'])
        self.assertFalse(result['automatic_assignment_performed'])

    def test_imperial_converts_lengths_and_weights_using_declared_spc_units(self):
        row = self.query(measurement_system='imperial')['candidates'][0]
        self.assertAlmostEqual(row['length_mm'], 228.6)
        self.assertAlmostEqual(row['weight_kg'], 110 / cc.LB_PER_KG)
        self.assertEqual(row['original_values']['WGT'], 110)
        self.assertEqual(row['original_units']['weight'], 'lb')

    def test_exact_and_rounded_trial_length_matches_are_distinct(self):
        exact = self.query(actual_length_mm=228.6)
        self.assertTrue(exact['exact_auto_match'])
        self.assertTrue(exact['trial_compatible'])
        self.assertEqual(exact['exact_match'], exact['candidates'][0]['record_id'])
        rounded = self.query(actual_length_mm=229)
        self.assertFalse(rounded['exact_auto_match'])
        self.assertTrue(rounded['trial_compatible'])
        self.assertFalse(self.query(actual_length_mm=230)['trial_compatible'])
        self.assertFalse(self.query()['trial_compatible'])

    def test_identity_is_stable_and_changes_when_source_table_changes(self):
        first = self.query()['candidates'][0]['record_id']
        self.assertEqual(first, self.query()['candidates'][0]['record_id'])
        self.metric_table.write_text(table(weight='50'), encoding='ascii')
        self.assertNotEqual(first, self.query()['candidates'][0]['record_id'])

    def test_unknown_or_zero_weight_is_preserved_and_cannot_match_automatically(self):
        for weight, expected in [('UNKNOWN', None), ('N/A', None), ('', None), ('0', 0)]:
            with self.subTest(weight=weight):
                self.metric_table.write_text(table(weight=weight), encoding='ascii')
                result = self.query(actual_length_mm=228.6)
                row = result['candidates'][0]
                self.assertEqual(row['weight_kg'], expected)
                self.assertTrue(row['missing_fields'])
                self.assertFalse(result['trial_compatible'])
        self.metric_table.write_text(table().replace(' "WGT"', '').replace('228.6 49.89', '228.6'), encoding='ascii')
        self.assertIsNone(self.query()['candidates'][0]['weight_kg'])

    def test_unknown_weightfactor_does_not_silently_rescale_weight(self):
        self.metric_spec.write_text(specification().replace('WeightFactor=1.00', 'WeightFactor=2.00'), encoding='ascii')
        result = self.query(actual_length_mm=228.6)
        self.assertIsNone(result['candidates'][0]['weight_kg'])
        self.assertFalse(result['trial_compatible'])

    def test_constant_positive_weight_across_sizes_requires_manual_basis_and_keeps_raw_value(self):
        for weight in ('1.0', '49.89'):
            with self.subTest(weight=weight):
                self.metric_table.write_text(table(weight=weight)
                    + f'(2 60.3 177.8 {weight})\n(3 88.9 203.2 {weight})\n', encoding='ascii')
                original = self.metric_table.read_bytes()
                result = self.query(actual_length_mm=228.6)
                row = result['candidates'][0]
                self.assertEqual(row['weight_quality'], 'constant_across_sizes_requires_review')
                self.assertEqual(row['weight_kg'], float(weight))
                self.assertEqual(row['original_values']['WGT'], float(weight))
                self.assertTrue(row['manual_weight_basis_required'])
                self.assertIn('manual_weight_basis', row['missing_fields'])
                self.assertNotIn('weight_kg', row['missing_fields'])
                self.assertEqual(row['weight_quality_evidence']['valid_weight_nps_count'], 3)
                self.assertEqual(row['weight_quality_evidence']['distinct_valid_weights_native'], [float(weight)])
                self.assertTrue(row['warnings'])
                self.assertTrue(result['warnings'])
                self.assertFalse(result['trial_compatible'])
                self.assertFalse(result['exact_auto_match'])
                self.assertIsNone(result['trial_match'])
                self.assertIsNone(result['exact_match'])
                self.assertIn('constant_catalog_weight_requires_manual_basis', result['issues'])
                self.assertNotIn('catalog_length_or_weight_missing', result['issues'])
                self.assertEqual(original, self.metric_table.read_bytes())

    def test_constant_check_uses_at_least_three_valid_sizes_and_all_table_rows(self):
        self.metric_table.write_text(table(weight='1') + '(2 60.3 177.8 1)\n', encoding='ascii')
        two = self.query(actual_length_mm=228.6)
        self.assertEqual(two['candidates'][0]['weight_quality'], 'not_flagged_by_constant_check')
        self.assertTrue(two['exact_auto_match'])
        # 第三条未知重量不算第三次有效观测；之后增加第三条有效行才触发复核。
        self.metric_table.write_text(table(weight='1')
            + '(2 60.3 177.8 1)\n(3 88.9 203.2 UNKNOWN)\n(6 168.3 266.7 1)\n', encoding='ascii')
        self.assertFalse(self.query(actual_length_mm=228.6)['trial_compatible'])

    def test_varying_weights_are_not_rejected_by_constant_column_rule(self):
        self.metric_table.write_text(table()
            + '(2 60.3 177.8 20)\n(3 88.9 203.2 30)\n', encoding='ascii')
        result = self.query(actual_length_mm=228.6)
        row = result['candidates'][0]
        self.assertEqual(row['weight_quality'], 'varies_across_sizes')
        self.assertFalse(row['manual_weight_basis_required'])
        self.assertTrue(result['exact_auto_match'])
        self.assertTrue(result['trial_compatible'])

    def test_family_and_end_aliases_do_not_implicitly_add_mating_hardware(self):
        row = self.query(family='GATE_VALVE', end_type='flanged')['candidates'][0]
        self.assertFalse(row['includes_mating_flanges_and_gaskets'])
        self.assertEqual(row['family'], 'GATE')
        self.assertEqual(self.query(end_type='NOFLG')['candidates'][0]['weight_kg'], 49.89)
        self.assertEqual(self.query(end_type='SC')['query']['end_type'], 'THREAD')
        self.assertFalse(self.query(family='instrument')['supported'])
        self.assertFalse(self.query(family='flange_pair')['supported'])

    def test_duplicate_vhd_spec_options_or_nominal_rows_fail_closed(self):
        self.metric_table.write_text(table() + '(4 114.3 228.6 50)\n', encoding='ascii')
        with self.assertRaisesRegex(ValueError, '重复'):
            self.query()
        self.metric_table.write_text(table(), encoding='ascii')
        self.metric_spec.write_text(specification() + 'programcode=70\n', encoding='ascii')
        with self.assertRaisesRegex(ValueError, '重复'):
            self.query()
        self.metric_spec.write_text(specification(), encoding='ascii')
        (self.install / 'CADWORX.VHD').write_text(VHD.replace('0 1\n150\n       1', '0 2\n150     150\n       1       1'), encoding='ascii')
        with self.assertRaisesRegex(ValueError, '重复'):
            self.query()

    def test_multiple_valid_sections_return_ambiguity_without_automatic_selection(self):
        extra = '[070-02]\nDataFileSubDirectory=150\nDataFileName=GAT_F\nStartSize=2\nEndSize=8\nProgramCode=70\n'
        self.metric_spec.write_text(specification(extra=extra), encoding='ascii')
        result = self.query(actual_length_mm=228.6)
        self.assertTrue(result['ambiguous'])
        self.assertEqual(result['status'], 'ambiguous')
        self.assertEqual(len(result['candidates']), 2)
        self.assertFalse(any(r['trial_compatible'] for r in result['candidates']))

    def test_bad_selectors_ranges_and_units_are_rejected(self):
        for changes in ({'class_name': '../150'}, {'family': '../gate'}, {'catalog_name': '../CADWORX.VHD'},
                        {'end_type': 'FLG;delete'}, {'nominal_bore_mm': 101}, {'actual_length_mm': True},
                        {'nominal_bore_mm': float('nan')}, {'actual_length_mm': float('inf')},
                        {'measurement_system': 'guess'}, {'class_name': '300'}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.query(**changes)
        for before, after in [('Metric-Inch', 'Metric-Metric'), ('LIB_M', 'LIB_I'), ('NominalRating=150', 'NominalRating=300')]:
            self.metric_spec.write_text(specification().replace(before, after), encoding='ascii')
            with self.subTest(before=before), self.assertRaises(ValueError):
                self.query()

    def test_spec_path_escape_binary_and_bad_row_layout_are_rejected(self):
        for before, after in [('DataFileName=GAT_F', 'DataFileName=../../outside'),
                              ('DataFileSubDirectory=150', 'DataFileSubDirectory=C:/outside'),
                              ('ProgramCode=70', 'ProgramCode=71')]:
            self.metric_spec.write_text(specification().replace(before, after), encoding='ascii')
            if after.endswith('71'):
                # 查询socket，才能选中矛盾的ProgramCode与节号。
                with self.assertRaises(ValueError):
                    self.query(end_type='SOCKET')
            else:
                with self.assertRaises(ValueError):
                    self.query()
        self.metric_spec.write_text(specification(), encoding='ascii')
        for data in (b'\0binary', table().replace('228.6 49.89', '228.6 49.89 99').encode('ascii'),
                     table(weight='1e999').encode('ascii'), table().replace('G/CM3', 'UNKNOWN').encode('ascii')):
            self.metric_table.write_bytes(data)
            with self.subTest(data=data[:20]), self.assertRaises(ValueError):
                self.query()

    def test_queries_do_not_write_catalog_files(self):
        before = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in self.root.rglob('*') if p.is_file()}
        self.query(actual_length_mm=228.6)
        cc.list_catalogs(self.install, self.data)
        after = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in self.root.rglob('*') if p.is_file()}
        self.assertEqual(before, after)

    def test_installed_metric_catalog_example_when_available(self):
        if not cc.DEFAULT_INSTALL.is_dir() or not cc.DEFAULT_DATA.is_dir():
            self.skipTest('安装目录不随仓库分发。')
        result = cc.list_candidates('150', 'gate', 'FLG', 100, 318)
        self.assertEqual(result['candidates'][0]['length_mm'], 228.6)
        self.assertEqual(result['candidates'][0]['weight_kg'], 49.89)
        self.assertFalse(result['trial_compatible'])

    def test_installed_constant_control_valve_weight_is_blocked_but_gate_trial_remains_allowed(self):
        if not cc.DEFAULT_INSTALL.is_dir() or not cc.DEFAULT_DATA.is_dir():
            self.skipTest('安装目录不随仓库分发。')
        control = cc.list_candidates('300', 'control', 'FLG', 80, 317.5)
        row = control['candidates'][0]
        self.assertEqual(row['weight_kg'], 1)
        self.assertEqual(row['length_mm'], 317.5)
        self.assertEqual(row['weight_quality'], 'constant_across_sizes_requires_review')
        self.assertFalse(control['exact_auto_match'])
        self.assertFalse(control['trial_compatible'])
        gate = cc.list_candidates('300', 'gate', 'FLG', 100, 305)
        self.assertEqual(gate['candidates'][0]['weight_kg'], 74.84)
        self.assertEqual(gate['candidates'][0]['weight_quality'], 'varies_across_sizes')
        self.assertTrue(gate['trial_compatible'])


if __name__ == '__main__':
    unittest.main()
