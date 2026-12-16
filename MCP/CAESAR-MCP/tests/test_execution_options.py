"""执行参数有实际固定列输出，不把源未适配字段猜成另一选项。"""
import unittest
from execution_options import from_document, lines, validate

class ExecutionOptionsTests(unittest.TestCase):
    def config(self,*rows):
        return {'raw_entries':[{'section':section,'text':text} for section,text in rows]}

    def test_unisanta_celsius_source_has_distinct_absolute_delta_and_alpha_conversions(self):
        # UNISANTA第100/102页的原始打印格式；Alpha执行项没有单位。
        config=self.config(
            ('INPUT UNITS USED...','TEMP. SCALE        degrees F.    x      0.556   =   C'),
            ('SETUP FILE PARAMETERS','FRP Alpha =                         21.6000              C'),
            ('EXECUTION CONTROL PARAMETERS','Thermal Bowing Delta Temp ..     .000 C'),
            ('EXECUTION CONTROL PARAMETERS','Ambient Temperature ........   21.111 C'),
            ('EXECUTION CONTROL PARAMETERS','Plastic (FRP) Alpha ........   21.600'),
        )
        parsed=from_document(config)
        self.assertAlmostEqual(parsed['ambient_f'],69.9998)
        self.assertEqual(parsed['thermal_bowing_delta_f'],0)
        self.assertEqual(parsed['frp_alpha'],12)
        config['raw_entries'][2]['text']='Thermal Bowing Delta Temp .. -10.000 C'
        self.assertEqual(from_document(config)['thermal_bowing_delta_f'],-18)
        rows=lines(from_document(config),ambient_c=21.111)
        self.assertAlmostEqual(float(rows[0][54:67]),-18)
        self.assertAlmostEqual(float(rows[1][28:41]),69.9998)
        self.assertAlmostEqual(float(rows[1][41:54]),12)

    def test_rkr_fahrenheit_source_preserves_existing_execution_values(self):
        config=self.config(
            ('INPUT UNITS USED...','TEMP. SCALE        degrees F.    x      1.000   =   F'),
            ('SETUP FILE PARAMETERS','FRP Alpha =                         12.0000              F'),
            ('EXECUTION CONTROL PARAMETERS','Thermal Bowing Delta Temp ..     10.000 F'),
            ('EXECUTION CONTROL PARAMETERS','Ambient Temperature ........   70.000 F'),
            ('EXECUTION CONTROL PARAMETERS','Plastic (FRP) Alpha ........   12.000'),
        )
        self.assertEqual(from_document(config),{'thermal_bowing_delta_f':10,'ambient_f':70,'frp_alpha':12})

    def test_unitless_execution_values_use_input_temperature_scale(self):
        config=self.config(
            ('INPUT UNITS USED...','TEMP. SCALE degrees F. x .556 = C'),
            ('EXECUTION OPTIONS','Thermal Bowing Delta Temp .. 10'),
            ('EXECUTION OPTIONS','Ambient Temperature .. 0'),
            ('EXECUTION OPTIONS','Plastic (FRP) Alpha .. 21.6'),
        )
        self.assertEqual(from_document(config),{'thermal_bowing_delta_f':18,'ambient_f':32,'frp_alpha':12})
        config=self.config(('SETUP FILE PARAMETERS','FRP Alpha = 12 F'),
                           ('EXECUTION OPTIONS','Plastic (FRP) Alpha .. 12'))
        self.assertEqual(from_document(config),{'frp_alpha':12})

    def test_missing_or_unknown_temperature_units_are_rejected(self):
        for label in ('Ambient Temperature','Thermal Bowing Delta Temp','Plastic (FRP) Alpha'):
            for unit in ('','K','unknown'):
                with self.subTest(label=label,unit=unit),self.assertRaisesRegex(ValueError,'单位'):
                    from_document(self.config(('EXECUTION OPTIONS',f'{label} .. 10 {unit}')))
        for row in (('INPUT UNITS USED...','TEMP. SCALE degrees F. x .556 = K'),
                    ('SETUP FILE PARAMETERS','FRP Alpha = 21.6 K')):
            with self.subTest(row=row),self.assertRaisesRegex(ValueError,'单位'):
                from_document(self.config(row))

    def test_conflicting_temperature_declarations_and_alpha_values_are_rejected(self):
        scale=('INPUT UNITS USED...','TEMP. SCALE degrees F. x .556 = C')
        for extra in (
            ('INPUT UNITS USED...','TEMP. SCALE degrees F. x 1.000 = F'),
            ('INPUT UNITS USED...','TEMP. SCALE degrees F. x 1.000 = C'),
            ('SETUP FILE PARAMETERS','FRP Alpha = 12 F'),
            ('EXECUTION OPTIONS','Ambient Temperature .. 70 F'),
            ('EXECUTION OPTIONS','Thermal Bowing Delta Temp .. 0 F'),
            ('EXECUTION OPTIONS','Plastic (FRP) Alpha .. 12 F'),
        ):
            with self.subTest(extra=extra),self.assertRaisesRegex(ValueError,'冲突'):
                from_document(self.config(scale,extra))
        setup=('SETUP FILE PARAMETERS','FRP Alpha = 21.6 C')
        for extra in (('SETUP FILE PARAMETERS','FRP Alpha = 22 C'),
                      ('EXECUTION OPTIONS','Plastic (FRP) Alpha .. 22')):
            with self.subTest(extra=extra),self.assertRaisesRegex(ValueError,'冲突'):
                from_document(self.config(scale,setup,extra))

    def test_conflicting_repeated_temperature_values_or_units_are_rejected(self):
        first=('EXECUTION OPTIONS','Ambient Temperature .. 0 C')
        for extra in (('EXECUTION OPTIONS','Ambient Temperature .. 1 C'),
                      ('EXECUTION OPTIONS','Ambient Temperature .. 32 F')):
            with self.subTest(extra=extra),self.assertRaisesRegex(ValueError,'冲突'):
                from_document(self.config(first,extra))
        self.assertEqual(from_document(self.config(first,first)),{'ambient_f':32})

    def test_source_liberal_flag_to_exact_native_column(self):
        config={'raw_entries':[{'section':'EXECUTION OPTIONS','text':' Liberal Allowable Flag ..... 1.000'},
                               {'section':'EXECUTION OPTIONS','text':' Loop Closure Flag .......... 2.000'},
                               {'section':'EXECUTION OPTIONS','text':' Ambient Temperature ........ 25.000 F'}]}
        parsed=from_document(config)
        self.assertEqual(parsed,{'liberal_allowable':1,'ambient_f':25})
        rows=lines(parsed,ambient_c=(25-32)/1.8)
        self.assertEqual(int(rows[0][67:80]),1)
        self.assertEqual(float(rows[1][28:41]),25)
        self.assertEqual(int(rows[0][41:54]),0)

    def test_invalid_option_rejected(self):
        for options in ({'liberal_allowable':2},{'branch_prompts':2},{'ambient_f':float('nan')},{'bogus':0}):
            with self.subTest(options=options),self.assertRaises(ValueError):validate(options)

    def test_legacy_defaults_and_ambient(self):
        rows=lines(ambient_c=20)
        self.assertEqual([len(row) for row in rows],[80,80,80,15])
        self.assertEqual(float(rows[1][28:41]),68)

    def test_condition_override_wins_source_ambient(self):
        self.assertEqual(float(lines({'ambient_f':70},ambient_c=30)[1][28:41]),86)

    def test_nonfinite_or_nonnumeric_ambient_cannot_enter_cii(self):
        for ambient in (float('nan'),float('inf'),-float('inf'),True,'20',1e308):
            with self.subTest(ambient=ambient),self.assertRaises(ValueError):
                lines(ambient_c=ambient)

    def test_invalid_falsey_options_and_fixed_column_overflow_are_rejected(self):
        for options in ([],False,0,{'thermal_bowing_delta_f':1e12},{'north_arrow':10**13},
                        {'north_arrow':10**500}):
            with self.subTest(options=options),self.assertRaises(ValueError):
                lines(options)

    def test_equal_repeated_source_values_are_allowed_but_conflicts_are_rejected(self):
        config={'raw_entries':[{'section':'EXECUTION CONTROL PARAMETERS','text':'Liberal Allowable Flag ..... 1.000'},
                               {'section':'EXECUTION CONTROL PARAMETERS','text':'Liberal Allowable Flag ..... 1'}]}
        self.assertEqual(from_document(config),{'liberal_allowable':1})
        config['raw_entries'][1]['text']='Liberal Allowable Flag ..... .000'
        with self.assertRaisesRegex(ValueError,'Liberal Allowable Flag.*冲突'):
            from_document(config)
        config={'raw_entries':[{'section':'EXECUTION CONTROL PARAMETERS','text':'Plastic (FRP) GMOD/EMODa ... .250'},
                               {'section':'EXECUTION CONTROL PARAMETERS','text':'Plastic (FRP) GMOD/EMODa ... .251'}]}
        with self.assertRaisesRegex(ValueError,'冲突'):
            from_document(config)
