"""用独立合成导出检验数值、记录身份、单位和完整性。"""
from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
import math
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import compare_rkr_results as cmp

DEFINITIONS = [(1, "SUS", "W+P1"), (2, "OCC", "W+P1+F1"),
               (3, "OCC", "W+P1+F2"), (4, "OCC", "W+P1+F3"),
               (5, "SUS", "W+P1+F4")]


def reference_fixture():
    # 独立指定的五工况测试基准，不是公开RKR数据，也不写入真实模型/输出目录。
    cases = []
    for number, kind, expression in DEFINITIONS:
        first = dict(zip(cmp.STRESS_FIELDS, [1, -2, 3, -4, 1.1, 1.2, 1, 1, 10, 100, 10]))
        second = dict(zip(cmp.STRESS_FIELDS, [1, -2, 3, 4, 1.1, 1.2, 1, 1, 20, 100, 20]))
        cases.append({
            "number": number, "stress_type": kind, "expression": expression,
            "stress_rows": [
                {"node": 10, "row_sequence": 1, "numeric_columns_present": True, "normalized": first},
                {"node": 20, "row_sequence": 2, "numeric_columns_present": True, "normalized": second},
                {"node": 30, "row_sequence": 3, "numeric_columns_present": False,
                 "normalized": dict.fromkeys(cmp.STRESS_FIELDS)},
                {"node": 40, "row_sequence": 4, "numeric_columns_present": False,
                 "normalized": dict.fromkeys(cmp.STRESS_FIELDS)},
            ],
            "displacement_rows": [
                {"node": 10, "normalized": dict(zip(cmp.DISPLACEMENT_FIELDS, [0, -.00254, 0, 0, 0, 0]))},
                {"node": 20, "normalized": dict(zip(cmp.DISPLACEMENT_FIELDS, [.1, .2, -.1, .001, .002, -.001]))},
            ],
            "restraint_rows": [
                {"node": 10, "rigidity": "Rigid", "type": "ANC",
                 "normalized": dict(zip(cmp.RESTRAINT_FIELDS, [10, 20, 30, 40, 50, 60]))},
                {"node": 80, "rigidity": "Flex", "type": "GUI",
                 "normalized": dict(zip(cmp.RESTRAINT_FIELDS, [0, 0, -2, 0, 0, 0]))},
                {"node": 80, "rigidity": "Flex", "type": "GUI",
                 "normalized": dict(zip(cmp.RESTRAINT_FIELDS, [-3, 0, 0, 0, 0, 0]))},
            ],
        })
    return {"schema": "rkr-comparison-reference/1", "cases": cases,
            "synthetic_test_fixture": True}


def native_ascii(definitions=DEFINITIONS):
    # 原生测试文本与期望值独立指定，不将参考结果复制到实际结果。
    chunks = ["CAESAR II 2019 Ver.11.00.00.4800\n"]
    for number, kind, expression in definitions:
        case = f"CASE {number} ({kind}) {expression}\n"
        chunks.extend([
            "B31.3 STRESSES REPORT: Stresses on Elements\n", case,
            "Node SLP MPa F/A MPa Bending MPa Torsion MPa SIF/Index In-Plane "
            "SIF/Index Out-Plane SIF/Index Torsion SIF/Index Axial Code MPa Allowable MPa Ratio %\n",
            "10 1 -2 3 -4 1.100 1.200 1.000 1.000 10 100 10\n",
            "20 1 -2 3 4 1.100 1.200 1.000 1.000 20 100 20\n",
            "30\t\t\t\t\t\t\t\t\t\t\t\n",
            "40\t\t\t\t\t\t\t\t\t\t\t\n",
            "DISPLACEMENTS REPORT: Nodal Movements\n", case,
            "Node DX mm. DY mm. DZ mm. RX rad. RY rad. RZ rad.\n",
            "10 0 -.00254 0 0 0 0\n20 .1 .2 -.1 .001 .002 -.001\n",
            "RESTRAINTS REPORT: Loads On Restraints\n", case,
            "Node FX N FY N FZ N MX N.m MY N.m MZ N.m Restraint Type/Tag\n",
            "10 10 20 30 40 50 60 TYPE=Rigid ANC;\n",
            "80 0 0 -2 0 0 0 TYPE=Flex GUI;\n",
            "80 -3 0 0 0 0 0 TYPE=Flex GUI;\n",
        ])
    return "".join(chunks)


class RKRComparisonTests(unittest.TestCase):
    def setUp(self):
        self.reference = reference_fixture()
        self.actual = cmp.parse_native_ascii(native_ascii())

    def compare(self, actual=None, **kwargs):
        return cmp.compare_results(actual if actual is not None else self.actual,
                                   self.reference, **kwargs)

    def issue_codes(self, result):
        return {x["code"] for x in result["issues"]}

    def test_complete_five_case_ascii_agrees_without_claiming_solver_freshness(self):
        result = self.compare()
        self.assertEqual(result["status"], "passed", result["issues"])
        self.assertEqual(result["summary"]["matched_cases"], 5)
        self.assertEqual(result["summary"]["comparisons"], 275)
        self.assertFalse(result["native_run_verified"])
        self.assertNotIn("analysis_complete", result)
        self.assertEqual(len(self.actual["cases"][0]["stress_rows"]), 4)
        self.assertTrue(self.actual["cases"][0]["stress_rows"][2]["blank"])

    def test_missing_case_blocks_pass_even_if_all_remaining_values_agree(self):
        self.actual["cases"].pop()
        result = self.compare()
        self.assertFalse(result["passed"])
        self.assertEqual(result["status"], "incomplete")
        self.assertIn("case_missing", self.issue_codes(result))

    def test_same_number_wrong_case_expression_is_not_a_match(self):
        self.actual["cases"][4]["expression"] = "W+P1+F1"
        self.assertIn("case_definition_mismatch", self.issue_codes(self.compare()))

    def test_same_number_wrong_case_type_is_not_a_match(self):
        self.actual["cases"][4]["stress_type"] = "OCC"
        self.assertIn("case_definition_mismatch", self.issue_codes(self.compare()))

    def test_2019_alternate_sustained_and_occasional_case_labels_remain_independent(self):
        definitions=[(1,"SUS","W+P1"),(1,"Alt-SUS","W+P1"),
                     (2,"OCC","W+P1+F1"),(2,"Alt-OCC","W+P1+F1")]
        actual=cmp.parse_native_ascii(native_ascii(definitions))
        self.assertEqual([(c['number'],c['stress_type'],c['expression']) for c in actual['cases']],
                         [(1,'SUS','W+P1'),(1,'ALT-SUS','W+P1'),
                          (2,'OCC','W+P1+F1'),(2,'ALT-OCC','W+P1+F1')])
        self.assertTrue(all(len(c['stress_rows'])==4 for c in actual['cases']))

    def test_alternate_cases_match_only_their_exact_reference_type(self):
        definitions=[(1,'Alt-SUS','W+P1'),(2,'Alt-OCC','W+P1+F1'),*DEFINITIONS[2:]]
        actual=cmp.parse_native_ascii(native_ascii(definitions))
        result=self.compare(actual)
        self.assertFalse(result['passed'])
        self.assertEqual(sum(i['code']=='case_definition_mismatch' for i in result['issues']),2)
        reference=deepcopy(self.reference)
        reference['cases'][0]['stress_type']='Alt-SUS'
        reference['cases'][1]['stress_type']='Alt-OCC'
        self.assertTrue(cmp.compare_results(actual,reference)['passed'])
        reverse=cmp.compare_results(self.actual,reference)
        self.assertFalse(reverse['passed'])
        self.assertEqual(sum(i['code']=='case_definition_mismatch' for i in reverse['issues']),2)

    def test_unknown_hyphenated_case_types_are_rejected(self):
        for kind in ('Alt-OPE','SUS-ALT','Alt-SUS-OCC'):
            with self.subTest(kind=kind),self.assertRaisesRegex(ValueError,'CASE'):
                cmp.parse_native_ascii(native_ascii([(1,kind,'W+P1')]))

    def test_stress_repeated_node_ends_are_compared_separately(self):
        reference = self.reference["cases"][0]["stress_rows"]
        native = self.actual["cases"][0]["stress_rows"]
        reference[1]["node"] = native[1]["node"] = 10
        native[0]["normalized"]["code_stress_mpa"] = 20
        native[1]["normalized"]["code_stress_mpa"] = 10
        result = self.compare()
        differences = [c for c in result["differences"] if c["field"] == "code_stress_mpa"
                       and ":stress:" in c["identity"]]
        self.assertEqual(len(differences), 2)
        self.assertEqual({d["reference"] for d in differences}, {10, 20})
        self.assertFalse(result["passed"])

    def test_blank_stress_is_not_equivalent_to_zero_stress(self):
        row = self.actual["cases"][0]["stress_rows"][2]
        row["blank"] = False
        row["numeric_columns_present"] = True
        row["normalized"] = dict.fromkeys(cmp.STRESS_FIELDS, 0)
        self.assertIn("stress_blank_status_mismatch", self.issue_codes(self.compare()))

    def test_blank_flag_cannot_hide_injected_nonzero_stress(self):
        self.actual["cases"][0]["stress_rows"][2]["normalized"]["code_stress_mpa"] = 999
        self.assertIn("native_blank_row_has_values", self.issue_codes(self.compare()))

    def test_legacy_json_retains_partial_comparisons_but_cannot_pass(self):
        legacy = {"stresses": [], "displacements": [], "reactions": []}
        for number, kind, expression in DEFINITIONS:
            case = f"CASE {number} ({kind}) {expression}"
            legacy["stresses"].extend([
                {"case": case, "node": 10, "code_stress_mpa": 10, "allowable_mpa": 100, "ratio_percent": 10},
                {"case": case, "node": 20, "code_stress_mpa": 20, "allowable_mpa": 100, "ratio_percent": 20},
            ])
        result = self.compare(legacy)
        self.assertFalse(result["passed"])
        self.assertIn("blank_stress_rows_unavailable", self.issue_codes(result))
        self.assertIn("native_field_missing", self.issue_codes(result))
        self.assertGreater(result["summary"]["comparisons"], 30)
        self.assertFalse(result["differences"])

    def test_existing_network_collector_shape_is_imported_as_partial(self):
        import network_report
        fixture = Path(__file__).parent / "fixtures/dn80-native.out"
        old = network_report.parse_network_output(fixture)
        imported = cmp.normalize_native_json({"analysis": old, "analysis_complete": False})
        first = imported["cases"][0]
        self.assertAlmostEqual(first["stress_rows"][1]["normalized"]["code_stress_mpa"],
                               4.818056396473, places=7)
        self.assertAlmostEqual(first["displacement_rows"][1]["normalized"]["dy_mm"], -.00254)
        self.assertAlmostEqual(first["restraint_rows"][0]["normalized"]["fy_N"],
                               -329.16839951, places=6)
        result = self.compare(imported)
        self.assertFalse(result["passed"])
        self.assertIn("restraint_type_metadata_missing", self.issue_codes(result))
        self.assertIn("case_missing", self.issue_codes(result))

    def test_empty_collect_analysis_does_not_fall_back_to_reference(self):
        result = self.compare({"analysis": None})
        self.assertFalse(result["passed"])
        self.assertIn("native_analysis_missing", self.issue_codes(result))
        self.assertEqual(result["summary"]["comparisons"], 0)

    def test_published_reference_is_rejected_as_native_results(self):
        published = json.loads(cmp.DEFAULT_REFERENCE.read_text(encoding="utf-8"))
        self.assertEqual(published["totals"]["stress_endpoint_rows"], 230)
        with self.assertRaisesRegex(ValueError, "reference"):
            cmp.compare_results(published)

    def test_missing_displacement_and_duplicate_node_block_completeness(self):
        self.actual["cases"][0]["displacement_rows"] = [
            deepcopy(self.actual["cases"][0]["displacement_rows"][0]),
            deepcopy(self.actual["cases"][0]["displacement_rows"][0]),
        ]
        codes = self.issue_codes(self.compare())
        self.assertIn("displacement_node_missing", codes)
        self.assertIn("duplicate_displacement_node", codes)

    def test_restraint_type_expansion_requires_explicit_aggregate_scope(self):
        rows = self.actual["cases"][0]["restraint_rows"]
        rows[1]["normalized"]["fx_N"] = -3
        rows.pop()
        strict = self.compare()
        self.assertFalse(strict["passed"])
        self.assertIn("restraint_row_missing", self.issue_codes(strict))
        aggregate = self.compare(restraint_mode="node_aggregate")
        self.assertTrue(aggregate["passed"], aggregate["issues"])
        self.assertEqual(aggregate["scope"]["restraint_mode"], "node_aggregate")
        self.assertTrue(aggregate["warnings"])

    def test_restraint_sign_is_not_reversed_to_get_agreement(self):
        self.actual["cases"][0]["restraint_rows"][0]["normalized"]["fx_N"] = -10
        result = self.compare()
        diff = next(x for x in result["differences"] if x["field"] == "fx_N")
        self.assertEqual(diff["reference"], 10)
        self.assertEqual(diff["native"], -10)
        self.assertEqual(diff["absolute_difference"], 20)

    def test_english_native_units_degrees_and_foot_pounds(self):
        text = """CAESAR II 2019
DISPLACEMENTS REPORT: Nodal Movements
CASE 1 (SUS) W+P1
Node DX in. DY in. DZ in. RX deg. RY deg. RZ deg.
10 1 -2 0 180 0 -90
RESTRAINTS REPORT: Loads On Restraints
CASE 1 (SUS) W+P1
Node FX lb. FY lb. FZ lb. MX ft.lb. MY ft.lb. MZ ft.lb.
10 21 79 -9 -181.9 18.1 -59.4 TYPE=Rigid ANC;
"""
        data = cmp.parse_native_ascii(text)["cases"][0]
        self.assertEqual(data["displacement_rows"][0]["normalized"]["dx_mm"], 25.4)
        self.assertAlmostEqual(data["displacement_rows"][0]["normalized"]["rx_rad"], math.pi)
        row = data["restraint_rows"][0]["normalized"]
        self.assertAlmostEqual(row["fx_N"], 93.41265392047049)
        self.assertAlmostEqual(row["mx_Nm"], -246.6232848014817)

    def test_chinese_native_stress_header_and_split_units(self):
        text = """CAESAR II 2019
B31.3 单元应力 REPORT: 单元应力
CASE 1 (SUS) W+P1
节点\tSLP\tF/A\t弯曲\t扭转\tSIF/SSI\tSIF/SSI\tSIF/SSI\tSIF/SSI\t规范\t许用值\t比率 %
\tlb./sq.in.\tlb./sq.in.\tlb./sq.in.\tlb./sq.in.\t平面内\t平面外\t扭转\t轴向\tlb./sq.in.\tlb./sq.in.
10\t100\t-10\t20\t-30\t1\t1\t1\t1\t1000\t20000\t5
"""
        row = cmp.parse_native_ascii(text)["cases"][0]["stress_rows"][0]
        self.assertAlmostEqual(row["normalized"]["code_stress_mpa"], 6.894757293168361)
        self.assertAlmostEqual(row["normalized"]["f_over_a_mpa"], -.06894757293168361)

    def test_mixed_or_missing_units_rejected(self):
        for text in (native_ascii().replace("MPa", "psi", 1),
                     native_ascii().replace("MPa", "bar"),
                     native_ascii().replace("DY mm.", "DY in.", 1),
                     native_ascii().replace("RX rad.", "RX turns.", 1)):
            with self.subTest(text=text[:100]):
                with self.assertRaises(ValueError):
                    cmp.parse_native_ascii(text)

    def test_next_report_cannot_inherit_previous_case(self):
        text = native_ascii(DEFINITIONS[:1])
        needle = "DISPLACEMENTS REPORT: Nodal Movements\nCASE 1 (SUS) W+P1"
        text = text.replace(needle, "DISPLACEMENTS REPORT: Nodal Movements")
        with self.assertRaisesRegex(ValueError, "CASE"):
            cmp.parse_native_ascii(text)

    def test_full_export_input_echo_without_report_title_ends_stress_table(self):
        text = native_ascii() + """
CAESAR II 2019 Ver.11.00.00.4800
PIPE DATA
From 10 To 20 DZ=5.000 ft.
MATERIAL Changes:
10                                   20
Mat=(106)A106 Grade B
COORDINATE REPORT
10 0.000 0.000 0.000
"""
        parsed = cmp.parse_native_ascii(text)
        self.assertTrue(self.compare(parsed)["passed"])
        self.assertEqual(sum(len(c["stress_rows"]) for c in parsed["cases"]), 20)

    def test_internal_force_table_cannot_become_restraint_table(self):
        text = native_ascii(DEFINITIONS[:1]) + """
Element Forces REPORT: Internal Forces
CASE 1 (SUS) W+P1
Node FX N FY N FZ N MX N.m MY N.m MZ N.m
999 1 2 3 4 5 6
"""
        c = cmp.parse_native_ascii(text)["cases"][0]
        self.assertEqual([r["node"] for r in c["restraint_rows"]], [10, 80, 80])

    def test_partial_numeric_columns_and_nonfinite_values_rejected(self):
        for replacement in ("10 1 -2 3", "10 NaN -2 3 -4 1.1 1.2 1 1 10 100 10",
                            "10 1 -2 3 -4 1.1 1.2 1 1 inf 100 10"):
            text = native_ascii().replace(
                "10 1 -2 3 -4 1.100 1.200 1.000 1.000 10 100 10", replacement, 1)
            with self.assertRaises(ValueError):
                cmp.parse_native_ascii(text)

    def test_absolute_plus_relative_tolerance_boundary_is_reported(self):
        self.actual["cases"][0]["stress_rows"][1]["normalized"]["code_stress_mpa"] = 20.11
        result = self.compare(tolerances={"stress_mpa": {"absolute": .01, "relative": .005}})
        self.assertTrue(result["passed"], result["differences"])
        check = next(x for x in result["checks"] if ":stress:2:" in x["identity"]
                     and x["field"] == "code_stress_mpa")
        self.assertAlmostEqual(check["allowed_difference"], .11)
        self.assertAlmostEqual(check["relative_difference"], .0055)
        self.actual["cases"][0]["stress_rows"][1]["normalized"]["code_stress_mpa"] = 20.1101
        self.assertFalse(self.compare(tolerances={"stress_mpa": {"absolute": .01, "relative": .005}})["passed"])

    def test_zero_reference_uses_absolute_tolerance_with_null_relative_error(self):
        self.actual["cases"][0]["restraint_rows"][1]["normalized"]["fx_N"] = .001
        result = self.compare(tolerances={"force_N": {"absolute": .0005, "relative": 100}})
        zero_check = next(x for x in result["differences"] if x["reference"] == 0 and x["field"] == "fx_N")
        self.assertIsNone(zero_check["relative_difference"])
        self.assertEqual(zero_check["allowed_difference"], .0005)

    def test_negative_unknown_and_nonfinite_tolerances_rejected(self):
        for override in ({"force_N": {"absolute": -1}}, {"new_unit": {"absolute": 1}},
                         {"stress_mpa": {"relative": float("nan")}}):
            with self.assertRaises(ValueError):
                self.compare(tolerances=override)

    def test_maximum_values_and_nodes_are_derived_from_actual_rows(self):
        self.actual["cases"][0]["stress_rows"][0]["normalized"]["code_stress_mpa"] = 999
        result = self.compare()
        maxima = result["cases"][0]["maxima"]["code_stress_mpa"]
        self.assertEqual(maxima["native"], 999)
        self.assertEqual(maxima["native_nodes"], [10])
        self.assertIn("maximum_node_mismatch", self.issue_codes(result))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["summary"]["blocking_issues"], 0)

    def test_json_unknown_unitless_numbers_are_not_assigned_units(self):
        actual = {"stresses": [{"case": "CASE 1 (SUS) W+P1", "node": 10,
                                "code_stress": 1000, "allowable": 20000, "ratio": 5}]}
        result = self.compare(actual)
        self.assertFalse(result["passed"])
        self.assertIn("native_field_missing", self.issue_codes(result))

    def test_cli_exit_codes_and_multiple_exports(self):
        with tempfile.TemporaryDirectory(prefix="rkr-comparison-test-") as temp:
            root = Path(temp)
            ref = root / "reference.json"
            ref.write_text(json.dumps(self.reference), encoding="utf-8")
            files = []
            for number, kind, expression in DEFINITIONS:
                path = root / f"case{number}.out"
                path.write_text(native_ascii([(number, kind, expression)]), encoding="utf-8")
                files.append(str(path))
            capture = io.StringIO()
            with redirect_stdout(capture):
                exit_code = cmp.main([*files, "--reference", str(ref)])
            report = json.loads(capture.getvalue())
            self.assertEqual(exit_code, 0, report.get("issues"))
            self.assertTrue(report["passed"])
            self.assertEqual(len(report["native_sources"]), 5)
            with redirect_stdout(io.StringIO()):
                missing_code = cmp.main([files[0], "--reference", str(ref)])
            self.assertEqual(missing_code, 2)
            path = Path(files[0])
            path.write_text(path.read_text().replace("10 100 10\n", "11 100 10\n"), encoding="utf-8")
            with redirect_stdout(io.StringIO()):
                changed_code = cmp.main([*files, "--reference", str(ref)])
            self.assertEqual(changed_code, 1)

    def test_full_reference_default_requires_all_five_cases_and_never_supplies_values(self):
        result = cmp.compare_results(self.actual)
        self.assertFalse(result["passed"])
        self.assertEqual(result["summary"]["expected_cases"], 5)
        self.assertTrue(result["issues"] or result["differences"])
        self.assertGreater(len(result["differences"]), 0)


class CaseIdentityNormalizationTests(unittest.TestCase):
    def test_dict_native_and_legacy_cases_share_only_safe_normalization(self):
        expected = (5, 'EXP', 'L2-L4')
        self.assertEqual(cmp.normalize_case_identity({'number': 5, 'type': 'EXP', 'expression': 'L5 = L2 - L4'}), expected)
        self.assertEqual(cmp.normalize_case_identity('CASE 5 (EXP) L2-L4'), expected)
        self.assertEqual(cmp.normalize_case_identity('5 (EXP) L5=L2-L4'), expected)
        self.assertEqual(cmp.normalize_case_identity('L5=L2-L4 (EXP)', index=5), expected)
        self.assertEqual(cmp.normalize_case_identity('CASE 3 (Alt-SUS) W+P1'), (3, 'ALT-SUS', 'W+P1'))
        self.assertNotEqual(cmp.normalize_case_identity('CASE 3 (SUS) W+P1'), (3, 'ALT-SUS', 'W+P1'))
        self.assertNotEqual(cmp.normalize_case_identity('CASE 5 (EXP) L6=L2-L4'), expected)
        self.assertNotEqual(cmp.normalize_case_identity('CASE 5 (EXP) L2+L4'), expected)
        self.assertNotEqual(cmp.normalize_case_identity('CASE 5 (EXP) L2-L3'), expected)

    def test_invalid_case_records_cannot_be_inferred_from_list_position(self):
        for invalid in ({'type': 'SUS', 'expression': 'W+P1'}, {'number': True, 'type': 'SUS', 'expression': 'W+P1'},
                        {'number': 1.5, 'type': 'SUS', 'expression': 'W+P1'}, 'CASE 0 (SUS) W+P1', 'unidentified case'):
            with self.subTest(case=invalid), self.assertRaises(ValueError):
                cmp.normalize_case_identity(invalid, index=1)


if __name__ == "__main__":
    unittest.main()
