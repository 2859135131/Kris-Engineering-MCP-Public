"""上游属性、安装者设置和缺项假设的连接回归。"""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import conditions


class ConditionResolutionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.root_patch = patch.object(conditions, 'ROOT', self.root)
        self.root_patch.start()

    def tearDown(self):
        self.root_patch.stop()
        self.temp.cleanup()

    def write_config(self, data):
        path = self.root / 'config.json'
        path.write_text(json.dumps(data), encoding='utf-8')
        return str(path)

    def test_missing_conditions_are_traceable_trial_defaults(self):
        result = conditions.resolve_conditions({})
        self.assertEqual(result['cards']['pressure_mpa'], 1)
        self.assertEqual(result['cards']['temperature_c'], 20)
        self.assertFalse(result['engineering_ready'])
        self.assertEqual(set(result['missing_fields']), set(conditions.TRIAL_DEFAULTS))
        self.assertEqual(len(result['assumptions']), len(conditions.TRIAL_DEFAULTS))
        self.assertTrue(all(p['source'] == 'trial_default' and p['missing'] for p in result['provenance'].values()))
        self.assertNotIn('anchor_node', result['cards'])

    def test_upstream_zero_pa_and_50_c_are_not_missing(self):
        result = conditions.resolve_conditions({'temperature': '50degC', 'pressure': '0pascal', 'matref': 'Nulref'})
        self.assertEqual(result['cards']['temperature_c'], 50)
        self.assertEqual(result['cards']['pressure_mpa'], 0)
        for field in ('temperature_c', 'pressure_mpa'):
            self.assertNotIn(field, result['missing_fields'])
            self.assertEqual(result['provenance'][field]['source'], 'e3d_upstream')
        self.assertIn('material_description', result['missing_fields'])
        self.assertIn('0表压', '\n'.join(result['warnings']))

    def test_all_four_priority_levels_and_pipe_overrides(self):
        self.write_config({'confirmed': True, 'defaults': {'pressure_mpa': 2, 'ambient_c': 15, 'fluid_density_kg_m3': 900},
                           'pipe_overrides': {'/PIPE-A': {'pressure_mpa': 3, 'ambient_c': 18}}})
        upstream = {'pipe': '/PIPE-A', 'pressure': '4MPa'}
        result = conditions.resolve_conditions(upstream, {'pressure_mpa': 5})
        self.assertEqual(result['cards']['pressure_mpa'], 5)
        self.assertEqual(result['cards']['ambient_c'], 18)
        self.assertEqual(result['cards']['fluid_density_kg_m3'], 900)
        self.assertEqual(result['provenance']['pressure_mpa']['source'], 'call_override')
        self.assertEqual(result['provenance']['ambient_c']['source'], 'installer_pipe_override')
        self.assertEqual(result['provenance']['fluid_density_kg_m3']['source'], 'installer_default')
        self.assertEqual(conditions.resolve_conditions(upstream)['cards']['pressure_mpa'], 4)
        self.assertEqual(conditions.resolve_conditions({'pipe': '/PIPE-A'})['cards']['pressure_mpa'], 3)
        self.assertEqual(conditions.resolve_conditions({'pipe': '/OTHER'})['cards']['pressure_mpa'], 2)

    def test_pipe_prefix_match_respects_branch_boundary(self):
        self.write_config({'confirmed': True, 'pipe_overrides': {'/100-B-1': {'pressure_mpa': 2}, '/100-B-1/E2': {'pressure_mpa': 3}}})
        self.assertEqual(conditions.resolve_conditions({'pipe': '/100-B-1/E2'})['cards']['pressure_mpa'], 3)
        self.assertEqual(conditions.resolve_conditions({'pipe': '/100-B-1/E3'})['cards']['pressure_mpa'], 2)
        self.assertEqual(conditions.resolve_conditions({'pipe': '/100-B-1A'})['cards']['pressure_mpa'], 1)

    def test_unconfirmed_installer_settings_remain_assumptions(self):
        self.write_config({'confirmed': False, 'defaults': {'pressure_mpa': 8}})
        result = conditions.resolve_conditions({})
        self.assertEqual(result['cards']['pressure_mpa'], 8)
        self.assertIn('pressure_mpa', result['missing_fields'])
        self.assertEqual(result['provenance']['pressure_mpa']['source'], 'installer_default')
        self.write_config({'confirmed': True, 'example_only': True, 'defaults': {'pressure_mpa': 8}})
        self.assertIn('pressure_mpa', conditions.resolve_conditions({})['missing_fields'])

    def test_generic_quantities_require_explicit_units(self):
        for raw in (1, '1', {'value': 1}):
            with self.subTest(raw=raw), self.assertRaisesRegex(ValueError, '缺少明确单位'):
                conditions.resolve_conditions({'pressure': raw})
        result = conditions.resolve_conditions({'pressure_mpa': 1, 'temperature_c': 30})
        self.assertEqual(result['cards']['pressure_mpa'], 1)
        self.assertEqual(result['cards']['temperature_c'], 30)

    def test_pressure_stress_density_length_and_expansion_conversions(self):
        result = conditions.resolve_conditions({
            'pressure': '1000kPa', 'elastic_modulus': '200GPa', 'allowable_stress': '20000psi',
            'fluid_density': '1g/cm3', 'pipe_density': '7.85g/cm³', 'insulation_thickness': '2in',
            'insulation_density': '80kg/m³', 'corrosion_allowance': '0.1cm', 'thermal_expansion': '12um/m/K',
            'mill_tolerance': '12.5%', 'poisson': '30%',
        })
        c = result['cards']
        self.assertEqual(c['pressure_mpa'], 1)
        self.assertEqual(c['elastic_modulus_mpa'], 200000)
        self.assertAlmostEqual(c['allowable_mpa'], 137.89514586336)
        self.assertEqual(c['fluid_density_kg_m3'], 1000)
        self.assertEqual(c['pipe_density_kg_m3'], 7850)
        self.assertEqual(c['insulation_mm'], 50.8)
        self.assertEqual(c['corrosion_mm'], 1)
        self.assertAlmostEqual(c['thermal_expansion_per_c'], 12e-6)
        self.assertEqual(c['poisson_ratio'], .3)
        self.assertEqual(c['mill_tolerance_percent'], 12.5)

    def test_pressure_and_temperature_alternative_units(self):
        for raw, expected in [('10bar', 1), ('1000000Pa', 1), ('1MPa', 1), ('145.037737730209psi', 1)]:
            with self.subTest(raw=raw):
                self.assertAlmostEqual(conditions.resolve_conditions({'pressure': raw})['cards']['pressure_mpa'], expected)
        for raw, expected in [('68°F', 20), ('293.15K', 20), ('50 degC', 50)]:
            with self.subTest(raw=raw):
                self.assertAlmostEqual(conditions.resolve_conditions({'temperature': raw})['cards']['temperature_c'], expected)

    def test_quantity_object_and_custom_attribute_path(self):
        self.write_config({'attribute_map': {'pressure_mpa': 'attributes.:P_OPER', 'temperature_c': 'attributes.:T_OPER'}})
        result = conditions.resolve_conditions({'attributes': {':P_OPER': {'value': 25, 'unit': 'bar'}, ':T_OPER': '323.15K'}})
        self.assertEqual(result['cards']['pressure_mpa'], 2.5)
        self.assertEqual(result['cards']['temperature_c'], 50)
        self.assertEqual(result['provenance']['pressure_mpa']['attribute'], 'attributes.:P_OPER')

    def test_nulref_and_none_fall_back_without_overriding_zero(self):
        self.write_config({'confirmed': True, 'defaults': {'pressure_mpa': 9}})
        for missing in (None, '', 'Nulref', 'NULL', ' unassigned '):
            with self.subTest(missing=missing):
                result = conditions.resolve_conditions({'pressure': missing}, {'pressure_mpa': None})
                self.assertEqual(result['cards']['pressure_mpa'], 9)
        self.assertEqual(conditions.resolve_conditions({'pressure': '0Pa'})['cards']['pressure_mpa'], 0)

    def test_invalid_values_never_silently_become_defaults(self):
        for field, raw in [('pressure_mpa', -1), ('pressure_mpa', float('nan')), ('pressure_mpa', True),
                           ('temperature_c', -273.15), ('poisson_ratio', .5), ('pipe_density_kg_m3', 0),
                           ('mill_tolerance_percent', 100), ('mill_tolerance_percent', 0), ('material_id', 1.5),
                           ('pressure_mpa', '1furlong'), ('thermal_expansion_per_c', -1)]:
            with self.subTest(field=field, raw=raw), self.assertRaises(ValueError):
                conditions.resolve_conditions({}, {field: raw})

    def test_unknown_config_and_override_fields_are_rejected(self):
        with self.assertRaisesRegex(ValueError, '未知条件字段'):
            conditions.resolve_conditions({}, {'presure_mpa': 2})
        path = self.write_config({'defaults': {'pressure_mpa': 2}, 'run_this_command': 'irrelevant'})
        with self.assertRaisesRegex(ValueError, '未知项目'):
            conditions.resolve_conditions({}, installer_config=path)

    def test_duplicate_config_keys_are_rejected(self):
        (self.root / 'config.json').write_text('{"defaults":{"pressure_mpa":1,"pressure_mpa":2}}', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '重复字段'):
            conditions.resolve_conditions({})

    def test_missing_explicit_config_path_is_reported(self):
        result = conditions.resolve_conditions({}, installer_config=str(self.root / 'not-provided.json'))
        self.assertFalse(result['installer_config']['exists'])
        self.assertTrue(any('not-provided.json' in w for w in result['warnings']))
        self.assertEqual(result['provenance']['pressure_mpa']['source'], 'trial_default')

    def test_other_branch_conditions_are_not_borrowed(self):
        result = conditions.resolve_conditions({'pipe': '/P', 'branches': [{'pressure': '99MPa', 'temperature': '500degC'}]})
        self.assertEqual(result['cards']['pressure_mpa'], 1)
        self.assertEqual(result['cards']['temperature_c'], 20)

    def test_material_reference_is_description_not_library_lookup(self):
        result = conditions.resolve_conditions({'matref': '/MATERIALS/SA106B', 'pspec': '/A3B'})
        self.assertEqual(result['cards']['material_description'], '/MATERIALS/SA106B')
        self.assertEqual(result['cards']['material_id'], 1)
        self.assertEqual(result['provenance']['material_id']['source'], 'trial_default')
        self.assertIn('material_id', result['missing_fields'])

    def test_explicit_anchor_is_passed_but_never_inferred(self):
        result = conditions.resolve_conditions({}, {'anchor_node': 123})
        self.assertEqual(result['cards']['anchor_node'], 123)
        self.assertTrue(result['boundary_definition_required'])
        self.assertNotIn('anchor_node', conditions.resolve_conditions({'start_node': 10})['cards'])

    def test_installer_geometry_boundary_and_analysis_settings_stay_separate(self):
        extra = {'sections': {'DN100': {'outside_diameter_mm': 114.3, 'wall_thickness_mm': 6}},
                 'restraints': [{'node': 10, 'type': 'ANC'}], 'boundary_policy': 'trial_anchor_interfaces',
                 'component_weights': {'/V1': {'weight_kg': 12.5}}, 'analysis': {'run_static': True}}
        self.write_config({'confirmed': True, 'source_note': '项目条件表RevA', **extra})
        result = conditions.resolve_conditions({})
        for key, value in extra.items():
            self.assertEqual(result['installer_settings'][key], value)
            self.assertNotIn(key, result['cards'])
        self.assertTrue(result['installer_settings']['confirmed'])
        self.assertEqual(result['installer_settings']['source_note'], '项目条件表RevA')
        self.assertEqual(result['installer_settings']['config_path'], str(self.root / 'config.json'))

    def test_installer_metadata_is_in_field_provenance(self):
        self.write_config({'confirmed': True, 'source_note': '设计条件表RevB', 'defaults': {'pressure_mpa': 3}})
        p = conditions.resolve_conditions({})['provenance']['pressure_mpa']
        self.assertTrue(p['config_confirmed'])
        self.assertEqual(p['config_path'], str(self.root / 'config.json'))
        self.assertEqual(p['source_note'], '设计条件表RevB')

    def test_extra_settings_reject_wrong_types_and_nested_nonfinite_values(self):
        for key, value in [('sections', []), ('restraints', {}), ('boundary_policy', []),
                           ('component_weights', []), ('analysis', []), ('sections', {'DN100': {'od': float('nan')}})]:
            with self.subTest(key=key, value=value):
                self.write_config({key: value})
                with self.assertRaises(ValueError):
                    conditions.resolve_conditions({})

    def test_installer_anchor_can_be_explicit_and_retains_confirmation(self):
        self.write_config({'confirmed': False, 'defaults': {'anchor_node': 99}})
        result = conditions.resolve_conditions({})
        self.assertEqual(result['cards']['anchor_node'], 99)
        self.assertIn('anchor_node', result['missing_fields'])
        self.assertFalse(result['provenance']['anchor_node']['config_confirmed'])

    def test_optional_fields_do_not_create_defaults_or_nine_operating_cases(self):
        result = conditions.resolve_conditions({})
        self.assertTrue(set(conditions.OPTIONAL_FIELDS).isdisjoint(conditions.TRIAL_DEFAULTS))
        self.assertTrue(set(conditions.OPTIONAL_FIELDS).isdisjoint(result['cards']))
        self.assertTrue(set(conditions.OPTIONAL_FIELDS).isdisjoint(result['provenance']))
        result = conditions.resolve_conditions({}, {'temperature_cases_c': [None] * 9})
        self.assertNotIn('temperature_cases_c', result['cards'])
        self.assertNotIn('temperature_cases_c', result['missing_fields'])

    def test_optional_case_arrays_convert_units_and_preserve_unrequested_slots(self):
        result = conditions.resolve_conditions({}, {
            'temperature_cases_c': {'value': [122, None, 212], 'unit': 'F'},
            'pressure_cases_mpa': [None, '10bar', {'value': 2000, 'unit': 'kPa'}],
            'hot_elastic_modulus_mpa': ['190GPa', None, '180GPa'],
            'hot_allowable_mpa': ['120MPa', None, '110MPa'],
            'stress_range_reduction_factors': [1, None, '80%'],
        })
        self.assertEqual(result['cards']['temperature_cases_c'], [50, None, 100])
        self.assertEqual(result['cards']['temperature_c'], 50)
        self.assertEqual(result['cards']['pressure_cases_mpa'], [None, 1, 2])
        self.assertEqual(result['cards']['pressure_mpa'], 1)
        self.assertEqual(result['cards']['hot_elastic_modulus_mpa'], [190000, None, 180000])
        self.assertEqual(result['cards']['hot_allowable_mpa'], [120, None, 110])
        self.assertEqual(result['cards']['stress_range_reduction_factors'], [1, None, .8])
        self.assertEqual(result['cards']['elastic_modulus_mpa'], 200000)
        self.assertEqual(result['cards']['allowable_mpa'], 138)
        p = result['provenance']['temperature_c']
        self.assertEqual(p['source'], 'call_override')
        self.assertEqual(p['via'], 'temperature_cases_c')
        self.assertEqual(p['raw'], {'value': 122, 'unit': 'F'})
        self.assertNotIn('temperature_c', result['missing_fields'])

    def test_case_one_respects_source_priority_and_same_source_array_has_precedence(self):
        self.write_config({'confirmed': True, 'defaults': {'temperature_cases_c': [80, 90], 'pressure_cases_mpa': [2, 3]}})
        result = conditions.resolve_conditions({'temperature_c': 60, 'pressure_mpa': 4})
        self.assertEqual(result['cards']['temperature_c'], 60)
        self.assertEqual(result['cards']['temperature_cases_c'], [None, 90])
        self.assertEqual(result['cards']['pressure_cases_mpa'], [None, 3])
        self.assertEqual(result['provenance']['temperature_cases_c']['case1_resolution'], 'higher_priority_scalar')
        result = conditions.resolve_conditions({'temperature_c': 60, 'pressure_mpa': 4},
                                               {'temperature_cases_c': [70], 'pressure_cases_mpa': [5]})
        self.assertEqual((result['cards']['temperature_c'], result['cards']['pressure_mpa']), (70, 5))
        result = conditions.resolve_conditions({}, {'temperature_c': 20, 'temperature_cases_c': [30],
                                                    'pressure_mpa': 2, 'pressure_cases_mpa': [3]})
        self.assertEqual((result['cards']['temperature_c'], result['cards']['pressure_mpa']), (30, 3))

    def test_first_none_retains_scalar_and_unconfirmed_optional_values_are_reported(self):
        self.write_config({'confirmed': False, 'defaults': {'temperature_cases_c': [None, 80],
                                                            'weld_joint_efficiency': .85}})
        result = conditions.resolve_conditions({'temperature_c': 40})
        self.assertEqual(result['cards']['temperature_cases_c'], [None, 80])
        self.assertEqual(result['cards']['temperature_c'], 40)
        self.assertIn('temperature_cases_c', result['missing_fields'])
        self.assertIn('weld_joint_efficiency', result['missing_fields'])
        self.assertEqual(result['provenance']['weld_joint_efficiency']['source'], 'installer_default')
        self.assertFalse(result['provenance']['weld_joint_efficiency']['config_confirmed'])

    def test_optional_scalar_quantities_and_seam_flag_are_explicit(self):
        result = conditions.resolve_conditions({}, {
            'weld_joint_efficiency': '85%', 'weld_strength_reduction_factor': .9,
            'positive_mill_tolerance_percent': '10%', 'hydrotest_pressure_mpa': '20bar',
            'seam_welded': True, 'cladding_thickness_mm': '0.1cm', 'cladding_density_kg_m3': '2.7g/cm3',
            'refractory_thickness_mm': '0.5in', 'refractory_density_kg_m3': '2000kg/m3',
            'insulation_cladding_weight_n_per_m': '0.5kN/m',
        })
        c = result['cards']
        self.assertEqual(c['weld_joint_efficiency'], .85)
        self.assertEqual(c['weld_strength_reduction_factor'], .9)
        self.assertEqual(c['hydrotest_pressure_mpa'], 2)
        self.assertIs(c['seam_welded'], True)
        self.assertEqual(c['cladding_thickness_mm'], 1)
        self.assertEqual(c['cladding_density_kg_m3'], 2700)
        self.assertEqual(c['refractory_thickness_mm'], 12.7)
        self.assertEqual(c['insulation_cladding_weight_n_per_m'], 500)
        self.assertIn('IGE/TD/12', '\n'.join(result['warnings']))

    def test_optional_invalid_values_are_rejected_instead_of_silent_defaults(self):
        invalids = [('temperature_cases_c', []), ('pressure_cases_mpa', [1] * 10),
                    ('temperature_cases_c', [True]), ('temperature_cases_c', [-273.15]),
                    ('temperature_cases_c', [1e308]), ('pressure_cases_mpa', [1e38]),
                    ('temperature_cases_c', [-32 / 1.8]), ('pressure_cases_mpa', [None, -1]),
                    ('pressure_cases_mpa', [None, float('nan')]), ('hot_elastic_modulus_mpa', [0]),
                    ('hot_allowable_mpa', [float('inf')]), ('hot_allowable_mpa', ['1e308GPa']),
                    ('stress_range_reduction_factors', [0]), ('stress_range_reduction_factors', [1.2]),
                    ('weld_joint_efficiency', 0), ('weld_strength_reduction_factor', 1.1),
                    ('positive_mill_tolerance_percent', 100), ('hydrotest_pressure_mpa', -1),
                    ('cladding_thickness_mm', -1), ('refractory_density_kg_m3', -1),
                    ('insulation_cladding_weight_n_per_m', '10kg/m'), ('seam_welded', 1),
                    ('pressure_cases_mpa', '1,2'), ('temperature_cases_c', [None, 'Nulref'])]
        for field, raw in invalids:
            with self.subTest(field=field, raw=raw), self.assertRaises(ValueError):
                conditions.resolve_conditions({}, {field: raw})

    def test_custom_array_attribute_requires_units_and_maps_source(self):
        self.write_config({'attribute_map': {'temperature_cases_c': 'attributes.T_STATES'}})
        result = conditions.resolve_conditions({'attributes': {'T_STATES': ['50degC', None, '212degF']}})
        self.assertEqual(result['cards']['temperature_cases_c'], [50, None, 100])
        self.assertEqual(result['provenance']['temperature_c']['source'], 'e3d_upstream')
        with self.assertRaisesRegex(ValueError, '缺少明确单位'):
            conditions.resolve_conditions({'attributes': {'T_STATES': [50]}})

    def test_inactive_low_priority_first_slot_does_not_create_missing_case(self):
        self.write_config({'defaults': {'temperature_cases_c': [80]}})
        result = conditions.resolve_conditions({}, {'temperature_c': 40})
        self.assertEqual(result['cards']['temperature_cases_c'], [None])
        self.assertNotIn('temperature_cases_c', result['missing_fields'])
        self.assertEqual(result['provenance']['temperature_cases_c']['effective_case1'], 40)


if __name__ == '__main__':
    unittest.main()
