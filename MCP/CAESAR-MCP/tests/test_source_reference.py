"""验证来源结果的范围、单位、端点顺序和证据，以及与本次求解的严格区分。"""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import compare_rkr_results as cmp
from source_reference import SCHEMA, SUMMARY_SCHEMA, read_source_stress_reference, read_source_stress_summary_reference

ROOT = Path(__file__).resolve().parents[1]
RKR_PDF = ROOT / "report/public-benchmark-20261114/sources/rkr-stress-analysis-rev-a.pdf"
RKR_TXT = RKR_PDF.with_name("rkr-reference-results.txt")
RKR_GOLDEN = ROOT / "report/public-benchmark-20261114/rkr-comparison-reference.json"
HEADER = (
    "Node SLP MPa F/A MPa Bending MPa Torsion MPa SIF/Index In-Plane "
    "SIF/Index Out-Plane SIF/Index Torsion SIF/Index Axial Code MPa Allowable MPa Ratio %"
)
FIRST = "10 1 -2 3 -4 1.100 1.200 1.000 1.000 10 100 10"
SECOND = "20 1 -2 3 4 1.100 1.200 1.000 1.000 20 100 20"


def report(rows=None, case="CASE 1 (SUS) W+P1", header=HEADER, job="SOURCE-A"):
    if rows is None:
        rows = [FIRST, SECOND, "20                       ", "30                       "]
    return "\n".join(["CAESAR II 2019 Ver.11.00.00.4800", f"Job:: {job}",
                      "B31.3 STRESSES REPORT: Stresses on Elements", case, header, *rows])


def summary(case="1 (SUS) W+P1", unit="KPa", check="CODE STRESS CHECK PASSED", *, ratio="26.4", node="60"):
    return "\n".join([
        "CAESAR II 2019 Ver.11.00.00.4800", "Job:: SOURCE-A",
        f"{check}: LOADCASE {case}", f"Highest Stresses: ( {unit} ) LOADCASE {case}",
        f"Ratio (%): {ratio} @Node {node}", "Code Stress: 36427.5 Allowable Stress: 137895.1",
        "Axial Stress: 34209.8 @Node 100", "Bending Stress: 2353.7 @Node 68",
        "Torsion Stress: 44.1 @Node 70", "Hoop Stress: 70847.2 @Node 18",
        "Max Stress Intensity: 78432.5 @Node 70",
    ])


def write_pdf(path, pages):
    """创建真实文字PDF测试夹具，仅依赖已有pypdf运行库。"""
    from pypdf import PdfWriter
    from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
    writer = PdfWriter()
    font = writer._add_object(DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                                               NameObject("/Subtype"): NameObject("/Type1"),
                                               NameObject("/BaseFont"): NameObject("/Helvetica")}))
    for text in pages:
        page = writer.add_blank_page(width=1700, height=700)
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
        commands = ["BT /F1 8 Tf 20 670 Td 12 TL"]
        for line in text.splitlines():
            escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            commands.append(f"({escaped}) Tj T*")
        commands.append("ET")
        stream = DecodedStreamObject()
        stream.set_data("\n".join(commands).encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    with path.open("wb") as file:
        writer.write(file)


class SourceReferenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)

    def read_text(self, text, name="source.txt"):
        path = self.base / name
        path.write_text(text, encoding="utf-8")
        return read_source_stress_reference(path), path

    def assert_unsupported(self, text, code=None):
        result, _ = self.read_text(text)
        self.assertEqual(result["status"], "unsupported", result)
        self.assertEqual(result["cases"], [])
        self.assertTrue(result["issues"])
        if code is not None:
            self.assertEqual(result["issues"][0]["code"], code)
        self.assertFalse(result["analysis_complete"])
        return result

    def test_stress_only_source_preserves_signed_components_repeated_ends_and_blanks(self):
        text = report() + "\nDISPLACEMENTS REPORT: Nodal Movements\nCASE 1 (SUS) W+P1\n" + \
               "Node DX mm DY mm DZ mm RX rad RY rad RZ rad\n10 99 0 0 0 0 0\n" + \
               "RESTRAINTS REPORT: Loads On Restraints\nCASE 1 (SUS) W+P1\n" + \
               "Node FX N FY N FZ N MX N.m MY N.m MZ N.m\n10 9 8 7 6 5 4 TYPE=Rigid ANC;\n" + \
               "INPUT ECHO\n10 10 10 10 10 10 10 10 10 10 10 10\n"
        result, path = self.read_text(text)
        self.assertEqual(result["schema"], SCHEMA)
        self.assertEqual(result["status"], "parsed", result["issues"])
        self.assertEqual(result["source"]["sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
        case = result["cases"][0]
        self.assertEqual((case["number"], case["stress_type"], case["expression"]), (1, "SUS", "W+P1"))
        rows = case["stress_rows"]
        self.assertEqual([row["node"] for row in rows], [10, 20, 20, 30])
        self.assertEqual([row["node_occurrence"] for row in rows], [1, 1, 2, 1])
        self.assertEqual([row["row_sequence"] for row in rows], [1, 2, 3, 4])
        self.assertEqual(rows[0]["normalized"]["torsion_mpa"], -4)
        self.assertEqual(rows[0]["normalized"]["f_over_a_mpa"], -2)
        self.assertTrue(rows[2]["blank"])
        self.assertFalse(rows[2]["numeric_columns_present"])
        self.assertEqual(rows[2]["normalized"], dict.fromkeys(cmp.STRESS_FIELDS))
        self.assertEqual(rows[0]["evidence"]["line"], text.splitlines().index(FIRST) + 1)
        self.assertIsNone(rows[0]["evidence"]["page"])
        self.assertEqual(rows[2]["evidence"]["raw"], "20                       ")
        self.assertEqual(case["displacement_rows"], [])
        self.assertEqual(case["restraint_rows"], [])
        self.assertFalse(result["analysis_complete"])
        self.assertFalse(result["native_run_verified"])
        self.assertFalse(result["newly_calculated"])
        self.assertTrue(result["source_report_results_only"])
        with self.assertRaisesRegex(ValueError, "reference"):
            cmp.normalize_native_json(result)

    def test_explicit_psi_normalization_and_fortran_exponents(self):
        result, _ = self.read_text(report([FIRST.replace(" 1 ", " 1D+0 ", 1), SECOND], header=HEADER.replace("MPa", "lb./sq.in.")))
        self.assertEqual(result["status"], "parsed", result["issues"])
        row = result["cases"][0]["stress_rows"][0]
        self.assertAlmostEqual(row["normalized"]["slp_mpa"], cmp.PSI_MPA)
        self.assertAlmostEqual(row["normalized"]["code_stress_mpa"], 10 * cmp.PSI_MPA)
        self.assertEqual(row["normalized"]["ratio_percent"], 10)
        self.assertEqual(row["normalized"]["sif_in_plane"], 1.1)

    def test_chinese_split_header_and_explicit_units(self):
        labels = "节点\tSLP\tF/A\t弯曲\t扭转\tSIF/SSI\tSIF/SSI\tSIF/SSI\tSIF/SSI\t规范\t许用值\t比率 %"
        units = "\tMPa\tMPa\tMPa\tMPa\t平面内\t平面外\t扭转\t轴向\tMPa\tMPa"
        text = report(header=labels + "\n" + units).replace("B31.3 STRESSES REPORT: Stresses on Elements", "B31.3 单元应力 REPORT: 单元应力")
        result, _ = self.read_text(text)
        self.assertEqual(result["status"], "parsed", result["issues"])
        self.assertEqual(result["cases"][0]["stress_rows"][0]["normalized"]["code_stress_mpa"], 10)

    def test_input_document_with_no_result_section_is_not_found(self):
        result, _ = self.read_text("CAESAR II 2019\nPIPE DATA\nFrom 10 To 20 DX=1\n")
        self.assertEqual(result["status"], "not_found")
        self.assertEqual(result["cases"], [])
        self.assertEqual(result["issues"], [])

    def test_unknown_stress_units_do_not_fall_back_to_zero(self):
        self.assert_unsupported(report(header=HEADER.replace("MPa", "kPa")), "stress_unit_unsupported")

    def test_mixed_column_units_are_rejected(self):
        self.assert_unsupported(report(header=HEADER.replace("Code MPa", "Code psi")), "stress_units_mixed")

    def test_reordered_or_unknown_columns_invalidate_the_whole_reference(self):
        for header in [HEADER.replace("Code MPa Allowable MPa", "Allowable MPa Code MPa"),
                       HEADER.replace("F/A", "Axial"), HEADER.replace("SIF/Index Axial ", "")]:
            with self.subTest(header=header):
                self.assert_unsupported(report() + "\n" + report(header=header), "stress_columns_unsupported")

    def test_missing_extra_or_malformed_value_columns_are_rejected(self):
        for row in [FIRST.rsplit(" ", 1)[0], FIRST + " 77", "10 *** -2 3 -4 1 1 1 1 10 100 10", "10.5 1 -2 3 -4 1 1 1 1 10 100 10"]:
            with self.subTest(row=row):
                self.assert_unsupported(report([FIRST, row]))

    def test_nonfinite_stresses_cannot_be_reference_values(self):
        for token in ("nan", "inf", "1e999"):
            with self.subTest(token=token):
                raw = FIRST.replace(" -2 ", f" {token} ")
                result = self.assert_unsupported(report([raw, SECOND]), "stress_values_unsupported")
                self.assertEqual(result["issues"][0]["evidence"]["raw"], raw)
                self.assertEqual(result["issues"][0]["evidence"]["line"], 6)

    def test_missing_case_missing_header_and_missing_caesar_identity_are_rejected(self):
        self.assert_unsupported(report().replace("CASE 1 (SUS) W+P1\n", ""), "case_missing")
        self.assert_unsupported(report() + "\nCASE 2 (OCC) W+P1+F1\nHighest stress: 10", "stress_header_missing")
        self.assert_unsupported(report().replace("CAESAR II 2019 Ver.11.00.00.4800\n", ""), "caesar_identity_missing")

    def test_different_job_identities_never_merge_into_one_reference(self):
        self.assert_unsupported(report(job="SOURCE-A") + "\n" + report(job="SOURCE-B"), "mixed_models")

    def test_case_definition_conflicts_and_separate_repeated_blocks_are_rejected(self):
        self.assert_unsupported(report() + "\n" + report(case="CASE 1 (OCC) W+P1+F1"), "mixed_case_definitions")
        self.assert_unsupported(report() + "\n" + report(case="CASE 2 (OCC) W+P1+F1") + "\n" + report(), "repeated_case_block")

    def test_txt_original_page_marker_does_not_claim_a_physical_pdf_page(self):
        result, _ = self.read_text("=== Original PDF page 12 ===\n" + report())
        self.assertEqual(result["status"], "parsed", result["issues"])
        evidence = result["cases"][0]["stress_rows"][0]["evidence"]
        self.assertIsNone(evidence["page"])
        self.assertEqual(evidence["original_pdf_page"], 12)

    def test_real_pdf_continuations_preserve_case_order_and_physical_page_lines(self):
        path = self.base / "source.pdf"
        other = "CAESAR II 2019\nJob:: SOURCE-A\nDISPLACEMENTS REPORT: Nodal Movements\nCASE 1 (SUS) W+P1\nNode DX mm DY mm DZ mm RX rad RY rad RZ rad\n10 1 0 0 0 0 0"
        write_pdf(path, [other, report([FIRST, SECOND]), report(["20                       ", "30                       "])])
        result = read_source_stress_reference(path)
        self.assertEqual(result["status"], "parsed", result["issues"])
        self.assertEqual(result["source"]["stress_pdf_pages"], [2, 3])
        rows = result["cases"][0]["stress_rows"]
        self.assertEqual([row["evidence"]["page"] for row in rows], [2, 2, 3, 3])
        self.assertEqual([row["node"] for row in rows], [10, 20, 20, 30])
        from pypdf import PdfReader
        pages = PdfReader(path).pages
        for row in rows:
            evidence = row["evidence"]
            lines = pages[evidence["page"] - 1].extract_text().splitlines()
            self.assertEqual(lines[evidence["line"] - 1], evidence["raw"])

    def test_pdf_page_without_stress_heading_is_not_silently_added_as_continuation(self):
        path = self.base / "unscoped.pdf"
        write_pdf(path, [report(), report().replace("B31.3 STRESSES REPORT: Stresses on Elements\n", "")])
        result = read_source_stress_reference(path)
        self.assertEqual(result["status"], "unsupported")
        self.assertEqual(result["cases"], [])
        self.assertEqual(result["issues"][0]["code"], "unscoped_stress_page")

    def test_explicit_pdf_range_cannot_read_a_different_model_elsewhere_in_the_file(self):
        path = self.base / 'separate-models.pdf'
        write_pdf(path, [report(job='OTHER-MODEL'), report(job='SELECTED-MODEL')])
        self.assertEqual(read_source_stress_reference(path)['status'], 'unsupported')
        result = read_source_stress_reference(path, page_range=[2, 2])
        self.assertEqual(result['status'], 'parsed', result['issues'])
        self.assertEqual(result['source']['job'], 'SELECTED-MODEL')
        self.assertEqual(result['source']['stress_pdf_pages'], [2])
        self.assertEqual(result['source']['sha256'], hashlib.sha256(path.read_bytes()).hexdigest())

    def test_unreadable_binary_missing_and_unsupported_files_are_reported(self):
        bad = self.base / "broken.pdf"
        bad.write_bytes(b"not a PDF")
        self.assertEqual(read_source_stress_reference(bad)["status"], "unsupported")
        binary = self.base / "binary.txt"
        binary.write_bytes(b"CAESAR II\x00\x01")
        self.assertEqual(read_source_stress_reference(binary)["issues"][0]["code"], "binary_text")
        self.assertEqual(read_source_stress_reference(self.base / "missing.pdf")["issues"][0]["code"], "source_read_error")
        result, _ = self.read_text(report(), "source.json")
        self.assertEqual(result["issues"][0]["code"], "source_format_unsupported")
        self.assertIsNotNone(result["source"]["sha256"])

    @unittest.skipUnless(RKR_PDF.is_file() and RKR_GOLDEN.is_file(), "本地未安装独立RKR公开基准夹具。")
    def test_rkr_pdf_all_230_endpoints_match_independent_source_transcription(self):
        result = read_source_stress_reference(RKR_PDF)
        golden = json.loads(RKR_GOLDEN.read_text(encoding="utf-8"))
        self.assertEqual(result["status"], "parsed", result["issues"])
        self.assertEqual(result["source"]["sha256"], golden["source"]["sha256"])
        self.assertEqual(result["source"]["stress_pdf_pages"], list(range(11, 26)))
        self.assertEqual(len(result["cases"]), 5)
        self.assertEqual(sum(len(c["stress_rows"]) for c in result["cases"]), 230)
        for actual, expected in zip(result["cases"], golden["cases"]):
            self.assertEqual((actual["number"], actual["stress_type"], actual["expression"]),
                             (expected["number"], expected["stress_type"], expected["expression"]))
            self.assertEqual(len(actual["stress_rows"]), 46)
            self.assertEqual(sum(row["blank"] for row in actual["stress_rows"]), 10)
            for row, reference in zip(actual["stress_rows"], expected["stress_rows"]):
                self.assertEqual(row["node"], reference["node"])
                self.assertEqual(row["source_tokens"], reference["source_tokens"])
                self.assertEqual(row["numeric_columns_present"], reference["numeric_columns_present"])
                self.assertEqual(row["evidence"]["pdf_page"], reference["evidence"]["pdf_page"])
                self.assertEqual(row["evidence"]["raw"], reference["evidence"]["raw"])
                for field in cmp.STRESS_FIELDS:
                    value = reference["normalized"][field]
                    if value is None:
                        self.assertIsNone(row["normalized"][field])
                    else:
                        self.assertAlmostEqual(row["normalized"][field], value, places=10)

    @unittest.skipUnless(RKR_TXT.is_file() and RKR_GOLDEN.is_file(), "本地未安装独立RKR公开基准夹具。")
    def test_rkr_result_txt_extracts_stress_only_without_displacement_or_reaction_decoys(self):
        result = read_source_stress_reference(RKR_TXT)
        golden = json.loads(RKR_GOLDEN.read_text(encoding="utf-8"))
        self.assertEqual(result["status"], "parsed", result["issues"])
        for actual, expected in zip(result["cases"], golden["cases"]):
            self.assertEqual([row["source_tokens"] for row in actual["stress_rows"]],
                             [row["source_tokens"] for row in expected["stress_rows"]])
            self.assertEqual(actual["displacement_rows"], [])
            self.assertEqual(actual["restraint_rows"], [])


class StressSummaryReferenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)

    def read(self, text):
        path = self.base / 'summary.txt'
        path.write_text(text, encoding='utf-8')
        before = path.read_bytes()
        result = read_source_stress_summary_reference(path)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(result['source']['sha256'], hashlib.sha256(before).hexdigest())
        return result

    def test_summary_has_its_own_schema_units_and_independent_nodes(self):
        result = self.read(summary())
        self.assertEqual(result['schema'], SUMMARY_SCHEMA)
        self.assertEqual(result['status'], 'parsed', result['issues'])
        self.assertFalse(result['analysis_complete'])
        self.assertFalse(result['newly_calculated'])
        case = result['cases'][0]
        self.assertEqual(case['code_check']['status'], 'passed')
        self.assertTrue(case['code_check']['qualified'])
        metrics = case['metrics']
        self.assertAlmostEqual(metrics['code_stress_mpa']['value'], 36.4275)
        self.assertEqual(metrics['code_stress_mpa']['source_value'], 36427.5)
        self.assertEqual(metrics['code_stress_mpa']['source_unit'], 'KPa')
        self.assertEqual(metrics['code_stress_mpa']['label'], '规范应力')
        self.assertEqual(metrics['allowable_mpa']['label'], '许用应力')
        self.assertIsNone(metrics['code_stress_mpa']['node'])
        self.assertIsNone(metrics['allowable_mpa']['node'])
        self.assertEqual(metrics['ratio_percent']['node'], 60)
        self.assertEqual(metrics['axial_stress_mpa']['node'], 100)
        self.assertEqual(metrics['bending_mpa']['node'], 68)
        self.assertEqual(metrics['max_stress_intensity_mpa']['node'], 70)
        self.assertNotIn('stress_rows', case)
        self.assertEqual(read_source_stress_reference(self.base / 'summary.txt')['status'], 'not_found')

    def test_alt_sus_and_expression_label_are_preserved_without_merging_sus(self):
        result = self.read(summary('3 (Alt-SUS) W+P1') + '\n' + summary('4 (SUS) W+P1') + '\n' + summary('5 (EXP) L5=L2-L4'))
        self.assertEqual(result['status'], 'parsed', result['issues'])
        self.assertEqual([case['stress_type'] for case in result['cases']], ['ALT-SUS', 'SUS', 'EXP'])
        self.assertEqual(result['cases'][2]['definition'], 'L5=L2-L4')
        self.assertEqual(result['cases'][2]['expression'], 'L5=L2-L4')
        self.assertEqual(result['cases'][2]['canonical_expression'], 'L2-L4')

    def test_no_check_ope_zero_allowable_and_unknown_are_never_qualified(self):
        examples = [
            summary(check='NO CODE STRESS CHECK PROCESSED'),
            summary('2 (OPE) W+T1+P1', ratio='0.0').replace('Code Stress: 36427.5 Allowable Stress: 137895.1', 'OPE Stress: 49364.8 Allowable Stress: 0.0'),
            summary(check='CODE STRESS CHECK UNKNOWN'),
            summary().replace('CODE STRESS CHECK PASSED: LOADCASE 1 (SUS) W+P1\n', ''),
            summary().replace('137895.1', 'UNKNOWN'),
            summary().replace('36427.5', 'UNKNOWN'),
            summary(ratio='UNKNOWN', node='UNKNOWN'),
            summary('1 (UNKNOWN) W+P1'),
        ]
        for text in examples:
            with self.subTest(text=text):
                result = self.read(text)
                self.assertEqual(result['status'], 'parsed', result['issues'])
                self.assertIsNone(result['cases'][0]['code_check']['qualified'])
                self.assertNotEqual(result['cases'][0]['code_check']['status'], 'passed')
        failed = self.read(summary(check='CODE STRESS CHECK FAILED', ratio='102'))['cases'][0]
        self.assertFalse(failed['code_check']['qualified'])
        self.assertEqual(failed['code_check']['status'], 'failed')
        inconsistent = self.read(summary(ratio='102'))['cases'][0]
        self.assertIsNone(inconsistent['code_check']['qualified'])
        self.assertEqual(inconsistent['code_check']['status'], 'inconsistent')

    def test_pdf_physical_pages_continuation_and_dynamic_exclusion(self):
        path = self.base / 'summary.pdf'
        first = summary().rsplit('\n', 1)[0]
        tail = 'CAESAR II 2019\nJob:: SOURCE-A\nMax Stress Intensity: 78432.5 @Node 70\n' + summary('5 (EXP) L5=L2-L4')
        write_pdf(path, ['Unrelated contents', first, tail,
                         'CAESAR II 2019\nLISTING OF DYNAMIC LOAD CASES FOR THIS ANALYSIS\n' + summary('1 (OCC) F1')])
        result = read_source_stress_summary_reference(path)
        self.assertEqual(result['status'], 'parsed', result['issues'])
        self.assertEqual([case['number'] for case in result['cases']], [1, 5])
        self.assertEqual(result['source']['stress_pdf_pages'], [2, 3])
        self.assertEqual(result['cases'][0]['pdf_pages'], [2, 3])
        evidence = result['cases'][0]['metrics']['max_stress_intensity_mpa']['evidence'][0]
        self.assertEqual(evidence['pdf_page'], 3)
        selected = read_source_stress_summary_reference(path, page_numbers=[2, 3])
        self.assertEqual(selected['cases'], result['cases'])
        ranged = read_source_stress_summary_reference(path, page_range=[2, 3])
        self.assertEqual(ranged['cases'], result['cases'])
        self.assertEqual(ranged['source']['page_range'], [2, 3])
        for page_range in ([0, 3], [3, 2], [1, 5], [True, 2]):
            self.assertEqual(read_source_stress_summary_reference(path, page_range=page_range)['issues'][0]['code'], 'summary_page_selection')
        declared = self.read('=== Original PDF page 110 ===\n' + summary())['cases'][0]['metrics']['ratio_percent']['evidence'][0]
        self.assertIsNone(declared['page'])
        self.assertNotIn('pdf_page', declared)
        self.assertEqual(declared['original_pdf_page'], 110)

    def test_malformed_candidates_unknown_units_and_repeated_models_are_rejected(self):
        examples = [
            (summary(unit='bar'), 'summary_unit_unsupported'),
            (summary().replace('Ratio (%): 26.4 @Node 60\n', ''), 'summary_fields_missing'),
            (summary(ratio='NaN'), 'summary_value_unsupported'),
            (summary(node='1.5'), 'summary_value_unsupported'),
            (summary() + '\n' + summary(), 'summary_case_repeated'),
            (summary() + '\n' + summary('2 (SUS) W+P1').replace('SOURCE-A', 'SOURCE-B'), 'mixed_models'),
            (summary().replace('Code Stress: 36427.5 Allowable Stress: 137895.1', 'Code Stress: 36427.5'), 'summary_metric_unsupported'),
        ]
        for text, code in examples:
            with self.subTest(code=code):
                result = self.read(text)
                self.assertEqual(result['status'], 'unsupported', result)
                self.assertEqual(result['cases'], [])
                self.assertEqual(result['issues'][0]['code'], code)

    @unittest.skipUnless((ROOT.parent / 'inputcase/unisanta-compressor-suction-2019.pdf').is_file(), '本地未安装公开UNISANTA PDF。')
    def test_real_unisanta_static_five_cases_exclude_modal_and_harmonic(self):
        path = ROOT.parent / 'inputcase/unisanta-compressor-suction-2019.pdf'
        result = read_source_stress_summary_reference(path)
        self.assertEqual(result['status'], 'parsed', result['issues'])
        self.assertEqual(result['source']['stress_pdf_pages'], [110, 111])
        self.assertEqual([(case['number'], case['stress_type']) for case in result['cases']],
                         [(1, 'HYD'), (2, 'OPE'), (3, 'ALT-SUS'), (4, 'SUS'), (5, 'EXP')])
        self.assertAlmostEqual(result['cases'][0]['metrics']['code_stress_mpa']['value'], 55.4547)
        self.assertEqual(result['cases'][0]['metrics']['ratio_percent']['node'], 60)
        self.assertIsNone(result['cases'][1]['code_check']['qualified'])
        self.assertEqual(result['cases'][1]['code_check']['status'], 'not_checked')
        self.assertEqual(result['cases'][1]['metrics']['allowable_mpa']['value'], 0)
        self.assertEqual(result['cases'][3]['metrics']['max_stress_intensity_mpa']['evidence'][0]['pdf_page'], 111)

    @unittest.skipUnless((ROOT.parent / 'inputcase/uis-generator-exhaust-tasintu-2013.pdf').is_file(), '本地未安装公开UIS PDF。')
    def test_real_uis_appendix_c_uses_physical_range_and_legacy_labels(self):
        path = ROOT.parent / 'inputcase/uis-generator-exhaust-tasintu-2013.pdf'
        result = read_source_stress_summary_reference(path, page_range=[85, 88])
        self.assertEqual(result['status'], 'parsed', result['issues'])
        self.assertEqual(result['source']['sha256'], hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(result['source']['stress_pdf_pages'], [85])
        self.assertEqual(result['source']['page_range'], [85, 88])
        self.assertEqual([(case['number'], case['stress_type']) for case in result['cases']],
                         [(1, 'HYD'), (5, 'SUS'), (6, 'EXP'), (7, 'EXP'), (8, 'EXP')])
        self.assertEqual([case['metrics']['ratio_percent']['value'] for case in result['cases']], [12.8, 53.6, 7.8, 0.3, 6.9])
        self.assertEqual([case['metrics']['ratio_percent']['node'] for case in result['cases']], [170, 20, 80, 80, 80])
        self.assertAlmostEqual(result['cases'][0]['metrics']['code_stress_mpa']['value'], 30.8802)
        self.assertEqual(result['cases'][0]['metrics']['max_stress_intensity_mpa']['node'], 170)
        self.assertIsNone(result['cases'][0]['metrics']['code_stress_mpa']['node'])
        self.assertEqual(result['cases'][2]['canonical_expression'], 'L2-L5')


if __name__ == "__main__":
    unittest.main()
