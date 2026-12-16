"""Word 的模板保留、人工事项全量表格、直接导航与证据完整性测试。"""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import report_docx

try:
    from PIL import Image, ImageDraw
    from pypdf import PdfWriter
    IMAGE_DEPENDENCIES = True
except ImportError:
    IMAGE_DEPENDENCIES = False


W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def make_template(path):
    """合成排版模板只用于验证包合同，不充作实际工程模板。"""
    document = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><w:body>
<w:p><w:pPr><w:pStyle w:val="h2"/></w:pPr><w:r><w:t>SYNTHETIC TEMPLATE ONLY</w:t></w:r></w:p>
<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1985" w:right="1304" w:bottom="1531" w:left="1304" w:header="1474" w:footer="992"/><w:cols w:num="1"/><w:docGrid w:type="linesAndChars" w:linePitch="333" w:charSpace="-1779"/></w:sectPr>
</w:body></w:document>'''
    styles = '''<?xml version="1.0" encoding="UTF-8"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
<w:style w:type="paragraph" w:default="1" w:styleId="body0"><w:name w:val="Normal"/><w:pPr><w:spacing w:line="360" w:lineRule="auto"/><w:ind w:firstLineChars="200"/><w:jc w:val="both"/></w:pPr><w:rPr><w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" w:eastAsia="宋体"/><w:sz w:val="24"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="h2"><w:name w:val="heading 2"/><w:basedOn w:val="body0"/><w:pPr><w:jc w:val="center"/></w:pPr><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:eastAsia="黑体"/><w:sz w:val="30"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="titlex"><w:name w:val="Title"/><w:basedOn w:val="body0"/><w:rPr><w:rFonts w:eastAsia="黑体"/><w:b/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="subtitlex"><w:name w:val="Subtitle"/><w:basedOn w:val="titlex"/></w:style>
</w:styles>'''
    parts = {
        "word/document.xml": document.encode("utf-8"), "word/styles.xml": styles.encode("utf-8"),
        "[Content_Types].xml": b'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/><Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/></Types>',
        "_rels/.rels": b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>',
        "word/_rels/document.xml.rels": b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="original" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>',
        "word/theme/theme1.xml": b'<opaque-theme>preserve exactly</opaque-theme>',
        "word/numbering.xml": b'<opaque-numbering>preserve exactly</opaque-numbering>',
        "customXml/item1.xml": b'<opaque>do not rewrite</opaque>',
    }
    with ZipFile(path, "w") as archive:
        for name, value in parts.items():
            archive.writestr(name, value)


@unittest.skipUnless(IMAGE_DEPENDENCIES, "需要项目已有的 Pillow 和 pypdf 依赖")
class ReportDOCXTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="caesar-docx-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.template = self.root / "synthetic-template.docx"
        make_template(self.template)
        self.source = self.root / "synthetic-source.txt"
        self.source.write_text("SYNTHETIC ENGINEERING-UNRELATED TEST ONLY\n", encoding="utf-8")
        self.output = self.root / "report.docx"

    def payload(self):
        return {
            "schema": report_docx.SCHEMA, "title": "合成排版测试 不是工程报告",
            "job": str(self.root), "revision": "synthetic", "created_at": "2026-11-14T12:00:00+08:00",
            "source": {"path": str(self.source), "sha256": sha256(self.source.read_bytes()).hexdigest(), "type": "txt"},
            "module1": {"rows": [{"location": "单元1 (10→20)", "field": "diameter_mm", "source_value": 100,
                                     "actual_value": 100, "unit": "mm", "status": "native_match"}], "source_pages": []},
            "module2": {"items": [{"location": "单元1 / corrosion_mm", "severity": "warning", "issue": "合成条件需要确认。",
                                      "action": "核对合成来源。", "evidence": {"field": "corrosion_mm"}}]},
            "module3": {"status": "pending", "rows": [], "summary": []},
            "artifacts": [], "fingerprints": {},
        }

    def render(self, data=None):
        return report_docx.render_report_docx(data or self.payload(), self.output, self.template)

    def xml(self):
        with ZipFile(self.output) as archive:
            return ET.fromstring(archive.read("word/document.xml"))

    def text(self):
        return "\n".join(node.text or "" for node in self.xml().iter(W + "t"))

    def manual_tables(self):
        """仅提取模块2，避免把输入或结果表误算为人工事项。"""
        body = list(self.xml().find(W + "body"))
        anchors = [(index, node.get(W + "name")) for index, block in enumerate(body)
                   for node in block.iter(W + "bookmarkStart")]
        start = next(index for index, name in anchors if name == "report-module2")
        end = next(index for index, name in anchors if name == "report-module3")
        return [block for block in body[start:end] if block.tag == W + "tbl"]

    def manual_records(self):
        return [["\n".join(node.text or "" for node in cell.iter(W + "t")) for cell in row.findall(W + "tc")]
                for table in self.manual_tables() for row in table.findall(W + "tr")[1:]]

    def add_screenshot(self, data):
        source = self.root / "synthetic-source.pdf"
        writer = PdfWriter()
        writer.add_blank_page(400, 300)
        writer.add_blank_page(500, 350)
        writer.write(source)
        image = Image.new("RGB", (600, 400), "white")
        draw = ImageDraw.Draw(image)
        draw.text((30, 40), "SYNTHETIC LAYOUT ONLY", fill="black")
        draw.rectangle((10, 10, 590, 390), outline="black")
        screenshot = self.root / "synthetic-screenshot.png"
        image.save(screenshot)
        data["source"] = {"path": str(source), "sha256": sha256(source.read_bytes()).hexdigest(), "type": "pdf"}
        fingerprints = {"cards.json": "1" * 64, "model.cii": "2" * 64}
        item = {"path": str(screenshot), "sha256": sha256(screenshot.read_bytes()).hexdigest(),
                "label": "合成截图 不是真实 CAESAR 界面", "verified": True,
                "source_sha256": data["source"]["sha256"], "input_fingerprint": fingerprints,
                "source_page": 2, "source_bbox": [20, 20, 400, 180], "screenshot_bbox": [10, 10, 590, 390]}
        data["evidence"] = {"input_fingerprint": fingerprints, "screenshots": [item]}
        return item

    def test_template_package_and_section_preserved_without_changing_reference(self):
        original = self.template.read_bytes()
        result = self.render()
        self.assertEqual(original, self.template.read_bytes())
        with ZipFile(self.template) as before, ZipFile(self.output) as after:
            for name in before.namelist():
                if name not in {"word/document.xml", "word/_rels/document.xml.rels", "[Content_Types].xml"}:
                    self.assertEqual(before.read(name), after.read(name), name)
            old_section = ET.fromstring(before.read("word/document.xml")).find(".//" + W + "sectPr")
            new_section = ET.fromstring(after.read("word/document.xml")).find(".//" + W + "sectPr")
            old_section.tail = new_section.tail = None
            self.assertEqual(ET.tostring(old_section), ET.tostring(new_section))
        self.assertEqual(result["template"]["roles"]["body"], "body0")
        self.assertEqual(result["template"]["roles"]["section"], "titlex")
        self.assertEqual(result["sha256"], sha256(self.output.read_bytes()).hexdigest())
        self.assertIsNone(result["pages"])
        self.assertNotIn("SYNTHETIC TEMPLATE ONLY", self.text())

    def test_first_page_has_static_working_internal_links_and_readable_fonts(self):
        result = self.render()
        root = self.xml()
        bookmarks = {node.get(W + "name") for node in root.iter(W + "bookmarkStart")}
        targets = [node.get(W + "anchor") for node in root.iter(W + "hyperlink") if node.get(W + "anchor")]
        self.assertTrue(set(targets).issubset(bookmarks))
        self.assertEqual(len(bookmarks), len(list(root.iter(W + "bookmarkStart"))))
        self.assertTrue({"report-toc", "report-module1", "report-module2", "report-module3", "report-maxima"}.issubset(bookmarks))
        body = root.find(W + "body")
        first_break = next(index for index, node in enumerate(body) if node.find(".//" + W + "pageBreakBefore") is not None)
        first_page = list(body)[:first_break]
        first_targets = [node.get(W + "anchor") for paragraph in first_page for node in paragraph.iter(W + "hyperlink")]
        self.assertIn("report-module2", first_targets)
        self.assertIn("report-module3", first_targets)
        self.assertFalse(list(root.iter(W + "fldSimple")))
        self.assertFalse(list(root.iter(W + "instrText")))
        self.assertTrue(all(int(node.get(W + "val")) >= 24 for node in root.iter(W + "sz")))
        self.assertEqual(result["format"], "docx")

    def test_complete_json_is_retained_but_large_record_tables_are_not_printed(self):
        data = self.payload()
        prototype = data["module1"]["rows"][0]
        data["module1"]["rows"] = [dict(prototype, location=f"单元{i}") for i in range(1609)]
        data["module3"] = {"status": "compared", "rows": [
            {"location": f"ONLY_RAW_DETAIL_{i}", "field": "code_stress_mpa", "source_value": .125,
             "actual_value": .25, "status": "difference"} for i in range(2030)], "summary": []}
        untouched = deepcopy(data)
        result = self.render(data)
        self.assertEqual(untouched, data)
        self.assertEqual(json.loads(Path(result["raw_data_path"]).read_text(encoding="utf-8")), data)
        self.assertIn("1609", self.text())
        self.assertIn("2030", self.text())
        self.assertNotIn("ONLY_RAW_DETAIL_2029", self.text())
        self.assertLess(len(self.text()), 14000)

    def test_all_217_manual_records_and_duplicates_are_individual_locatable_table_rows(self):
        data = self.payload()
        item = data["module2"]["items"][0]
        data["module2"]["items"] = [dict(item, location=f"单元{index} (10→20) / corrosion_mm")
                                      for index in list(range(1, 215)) + [240]]
        # 完全相同的证据记录也各占一行，末条特殊记录不能被前N项限制丢掉。
        data["module2"]["items"].append(deepcopy(data["module2"]["items"][0]))
        data["module2"]["items"].append({"severity": "error", "location": "末尾特殊支座节点999",
                                          "issue": "罕见支座方向不符。", "action": "核对厂家图纸。"})
        untouched = deepcopy(data)
        result = self.render(data)
        self.assertEqual(data, untouched)
        self.assertEqual(json.loads(Path(result["raw_data_path"]).read_text(encoding="utf-8")), data)
        self.assertEqual(sum(group["count"] for group in result["manual_groups"]), 217)
        indices = [index for group in result["manual_groups"] for index in group["indices"]]
        self.assertEqual(sorted(indices), list(range(217)))
        tables = self.manual_tables()
        records = self.manual_records()
        self.assertEqual(len(tables), 2)
        self.assertEqual(len(records), 217)
        by_id = {cells[0].split()[0]: cells for cells in records}
        self.assertEqual(set(by_id), {f"M2-{index:03d}" for index in range(1, 218)})
        for index, original in enumerate(data["module2"]["items"], 1):
            cells = by_id[f"M2-{index:03d}"]
            self.assertEqual(len(cells), 4)
            self.assertEqual(cells[1], original["issue"])
            self.assertEqual(cells[3], original["action"])
        self.assertIn("单元1 (10→20)", by_id["M2-001"][0])
        self.assertIn("腐蚀裕量", by_id["M2-001"][0])
        self.assertIn("单元240 (10→20)", by_id["M2-215"][0])
        self.assertEqual(by_id["M2-001"][1:], by_id["M2-216"][1:])
        self.assertIn("末尾特殊支座节点999", by_id["M2-217"][0])
        anchors = {node.get(W + "name") for table in tables for node in table.iter(W + "bookmarkStart")}
        self.assertEqual(anchors, {f"report-manual-item-{index}" for index in range(1, 218)})
        for table in tables:
            rows = table.findall(W + "tr")
            self.assertIsNotNone(rows[0].find(W + "trPr/" + W + "tblHeader"))
            self.assertFalse(list(table.iter(W + "trHeight")))
            self.assertTrue(all(row.find(W + "trPr/" + W + "cantSplit") is not None for row in rows))
            self.assertTrue(all(node.get(W + "val") == "24" for node in table.iter(W + "sz")))
            width = int(table.find(W + "tblPr/" + W + "tblW").get(W + "w"))
            self.assertEqual(sum(int(node.get(W + "w")) for node in table.find(W + "tblGrid")), width)
        self.assertEqual(result["summary"]["manual_groups"], 2)
        self.assertEqual(result["summary"]["manual_table_rows"], 217)
        self.assertEqual(result["selection"]["manual_item_indices"], list(range(217)))

    def test_manual_table_keeps_diagnosis_gui_location_and_explicit_category(self):
        data = self.payload()
        data["module2"]["items"] = [{
            "todo_id": "M2-001", "category": "规范及软件设置", "severity": "error",
            "location": "软件版本 / software_version", "issue": "来源软件版本13，本次原生版本2019。",
            "diagnosis": "目标安装版本与来源版本不同，材料库及计算选项需按目标版本核对。",
            "input_location": "CAESAR II 主窗口 帮助 关于", "action": "核对两个版本的规范实现和材料数据后重新求解。",
            "repair_status": "version_incompatible",
            "write_tool": "synthetic_tool", "write_arguments": {"private_implementation_token": "SHOULD_STAY_IN_JSON"},
        }]
        self.render(data)
        cells = self.manual_records()[0]
        self.assertIn("CAESAR II 主窗口 帮助 关于", cells[0])
        self.assertEqual(cells[0].count("软件版本"), 1)
        self.assertEqual(cells[1], data["module2"]["items"][0]["issue"])
        self.assertEqual(cells[2], data["module2"]["items"][0]["diagnosis"])
        self.assertEqual(cells[3], data["module2"]["items"][0]["action"] + "\n处理状态：版本不一致")
        self.assertIn("规范及软件设置", self.text())
        self.assertNotIn("SHOULD_STAY_IN_JSON", self.text())

    def test_five_cases_keep_both_maxima_deltas_and_all_node_sets(self):
        data = self.payload()
        maxima = [{"case": case, "field": field, "source_value": 0 if case == 1 else case * 10.125,
                   "actual_value": case * 8.25, "source_nodes": [110, 120], "actual_nodes": [130, 140]}
                  for case in range(1, 6) for field in ("code_stress_mpa", "ratio_percent")]
        data["module3"] = {"status": "compared", "rows": [], "summary": [], "maxima": maxima}
        result = self.render(data)
        self.assertEqual(result["summary"]["maxima_rows"], 10)
        text = self.text()
        for token in ("规范应力", "应力比", "来源最大值", "本次最大值", "差值", "110、120", "130、140", "无定义", "-9.375"):
            self.assertIn(token, text)
        complete = json.loads(Path(result["raw_data_path"]).read_text(encoding="utf-8"))
        self.assertEqual(complete["module3"]["maxima"], maxima)

    def test_explicit_reference_maxima_schema_keeps_reference_and_native_node_names(self):
        data = self.payload()
        data["module3"] = {"status": "compared", "rows": [], "summary": [], "maxima": [
            {"case": 5, "field": "code_stress_mpa", "reference": 10.5, "native": 8.25,
             "reference_nodes": [111], "native_nodes": [222]}]}
        self.render(data)
        for token in ("10.5", "8.25", "111", "222", "-2.25"):
            self.assertIn(token, self.text())

    def test_missing_physical_data_and_trial_defaults_keep_each_original_row(self):
        data = self.payload()
        data["module2"]["items"] = [
            {"severity": "warning", "location": "单元1", "issue": "输入回显未给出可追溯值；解析器没有补入物理默认值。",
             "action": "核对原文。", "evidence": {"field": "insulation_density_kg_m3"}},
            {"severity": "warning", "location": "单元1 / insulation_density_kg_m3", "issue": "上游、调用方和安装者均未提供，采用内置试算假设。 当前准备值：0。",
             "action": "确认厂家数据。", "evidence": {"field": "insulation_density_kg_m3", "source": "trial_default", "value": 0}},
            {"severity": "warning", "location": "document-element-7 / insulation_density_kg_m3", "issue": "采用trial_default：12.5。",
             "action": "确认原始假设。", "evidence": {"field": "insulation_density_kg_m3", "source": "trial_default", "value": 12.5}},
        ]
        result = self.render(data)
        self.assertEqual(len(result["manual_groups"]), 1)
        group = result["manual_groups"][0]
        self.assertEqual(group["indices"], [0, 1, 2])
        self.assertEqual(len(group["variants"]), 3)
        records = self.manual_records()
        self.assertEqual(len(records), 3)
        for number, (cells, original) in enumerate(zip(records, data["module2"]["items"]), 1):
            self.assertIn(f"M2-{number:03d}", cells[0])
            self.assertEqual(cells[1], original["issue"])
            self.assertEqual(cells[3], original["action"])
        self.assertIn("文档单元7", records[2][0])
        self.assertIn("12.5", records[2][1])

    def test_missing_poppler_does_not_substitute_a_fake_source_fragment(self):
        data = self.payload()
        item = self.add_screenshot(data)
        original = Path(item["path"]).read_bytes()
        with patch.object(report_docx, "_poppler_candidates", return_value=[]):
            result = self.render(data)
        self.assertEqual(original, Path(item["path"]).read_bytes())
        self.assertEqual(result["source_fragments"], 0)
        self.assertEqual(len(result["screenshots"]), 1)
        self.assertEqual(result["screenshots"][0]["sha256"], sha256(original).hexdigest())
        self.assertEqual(result["screenshots"][0]["display_image"]["pixels"], [580, 380])
        self.assertIn("未找到 Poppler", self.text())
        self.assertIn("report-screenshot-1", {node.get(W + "anchor") for node in self.xml().iter(W + "hyperlink")})

    @unittest.skipUnless(bool(report_docx._poppler_candidates()), "需要可用的 Poppler pdftoppm")
    def test_real_pdf_crop_is_rendered_from_bound_page(self):
        data = self.payload()
        self.add_screenshot(data)
        result = self.render(data)
        self.assertEqual(result["source_fragments"], 1)
        evidence = result["screenshots"][0]
        self.assertTrue(evidence["source_embedded"])
        self.assertEqual(evidence["source_page"], 2)
        self.assertEqual(evidence["source_bbox"], [20, 20, 400, 180])
        self.assertEqual(evidence["source_image"]["pixels"], [950, 400])
        with ZipFile(self.output) as archive:
            self.assertEqual(len([name for name in archive.namelist() if name.startswith("word/media/caesar-report-")]), 2)

    def test_bad_revision_or_crop_is_explicitly_rejected_and_original_unchanged(self):
        for invalid in ("input_fingerprint", "screenshot_bbox"):
            with self.subTest(invalid=invalid):
                data = self.payload()
                item = self.add_screenshot(data)
                if invalid == "input_fingerprint":
                    item[invalid] = {"cards.json": "f" * 64}
                else:
                    item[invalid] = [0, 0, 9999, 9999]
                result = self.render(data)
                self.assertEqual(result["screenshots"], [])
                self.assertEqual(len(result["rejected_screenshots"]), 1)
                self.assertIn("缺少实际界面截图", self.text())
                self.assertIn("截图未采用", self.text())

    def test_overwrite_guards_and_wrong_schema_fail_before_authoring(self):
        original = self.template.read_bytes()
        with self.assertRaisesRegex(ValueError, "schema"):
            report_docx.render_report_docx({}, self.output, self.template)
        with self.assertRaisesRegex(ValueError, "覆盖模板"):
            report_docx.render_report_docx(self.payload(), self.template, self.template)
        self.assertEqual(original, self.template.read_bytes())
        with self.assertRaisesRegex(ValueError, "docx"):
            report_docx.render_report_docx(self.payload(), self.root / "report.pdf", self.template)

    def test_conflicting_data_attachment_is_preserved_and_report_gets_own_snapshot(self):
        original = self.root / "模块化报告数据.json"
        original.write_text('{"belongs_to":"another report"}', encoding="utf-8")
        result = self.render()
        self.assertEqual(json.loads(original.read_text(encoding="utf-8")), {"belongs_to": "another report"})
        self.assertEqual(Path(result["raw_data_path"]), self.output.with_suffix(".data.json"))
        self.assertIn("本次完整明细", result["warnings"][0])

    def test_existing_json_with_tuples_and_integer_keys_is_the_same_data(self):
        data = self.payload()
        data["module3"]["comparison_scope"] = {
            "case_keys": [(1, "SUS", "W+P1")], "per_case": {1: {"defined": True}},
        }
        path = self.root / "模块化报告数据.json"
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        original = path.read_bytes()
        result = self.render(data)
        self.assertEqual(Path(result["raw_data_path"]), path)
        self.assertEqual(result["warnings"], [])
        self.assertEqual(path.read_bytes(), original)
        self.assertFalse(self.output.with_suffix(".data.json").exists())

    def test_pending_source_summary_is_an_independent_reference_table_with_original_precision(self):
        data = self.payload()
        base = {'case_number': 1, 'stress_type': 'HYD', 'expression': 'WW+HP', 'status': 'source_reference',
                'actual_value': 'DO_NOT_USE_AS_CURRENT_RESULT', 'source_pages': [110]}
        data['module3']['source_summary_rows'] = [
            {**base, 'field': 'ratio_percent', 'source_value': 23., 'source_token': '23.0', 'source_unit': '%', 'source_node': 60},
            {**base, 'field': 'code_stress_mpa', 'source_value': 55.4547, 'source_raw_value': 55454.7,
             'source_token': '55454.7', 'source_unit': 'KPa', 'source_node': None},
            {**base, 'field': 'allowable_mpa', 'source_value': 241.3165, 'source_raw_value': 241316.5,
             'source_token': '241316.5', 'source_unit': 'KPa', 'source_node': None},
            {**base, 'field': 'source_code_check', 'source_value': 'passed'},
            {**base, 'case_number': 2, 'stress_type': 'OPE', 'expression': 'W+T1+P1',
             'field': 'source_code_check', 'source_value': 'not_checked'},
        ]
        untouched = deepcopy(data)
        result = self.render(data)
        self.assertEqual(data, untouched)
        self.assertEqual(result['module3_status'], 'pending')
        self.assertEqual(result['summary']['module3_rows'], 0)
        self.assertEqual(result['summary']['source_summary_rows'], 5)
        text = self.text()
        self.assertIn('原报告参考摘要', text)
        self.assertIn('本次有效求解结果尚未取得，下表仅列来源参考。', text)
        self.assertIn('241316.5', text)
        self.assertIn('55454.7', text)
        self.assertIn('23.0', text)
        self.assertIn('KPa', text)
        self.assertIn('未明示', text)
        self.assertIn('未执行规范校核', text)
        self.assertNotIn('DO_NOT_USE_AS_CURRENT_RESULT', text)
        root = self.xml()
        self.assertTrue(any(link.get(W + 'anchor') == 'report-source-summary' for link in root.iter(W + 'hyperlink')))
        body = list(root.find(W + 'body'))
        indices = {node.get(W + 'name'): index for index, block in enumerate(body) for node in block.iter(W + 'bookmarkStart')}
        tables = [block for block in body[indices['report-source-summary']:indices['report-maxima']] if block.tag == W + 'tbl']
        self.assertEqual(len(tables), 2)
        self.assertEqual(sum(len(table.findall(W + 'tr')) - 1 for table in tables), 5)
        reference_rows = [["\n".join(n.text or '' for n in cell.iter(W + 't')) for cell in row.findall(W + 'tc')]
                          for table in tables for row in table.findall(W + 'tr')[1:]]
        code = next(row for row in reference_rows if row[0] == '规范应力')
        allowable = next(row for row in reference_rows if row[0] == '许用应力')
        self.assertEqual(code[1:3], ['55454.7', 'KPa'])
        self.assertEqual(allowable[1:3], ['241316.5', 'KPa'])
        self.assertFalse(any('MPa' in row[0] for row in reference_rows))
        for table in tables:
            self.assertIsNotNone(table.find(W + 'tr/' + W + 'trPr/' + W + 'tblHeader'))
            self.assertFalse(list(table.iter(W + 'trHeight')))
            self.assertTrue(all(node.get(W + 'val') == '24' for node in table.iter(W + 'sz')))
            self.assertTrue(all(row.find(W + 'trPr/' + W + 'cantSplit') is not None for row in table.findall(W + 'tr')))

    def test_data_directory_paragraph_is_left_aligned_with_the_template_font_size(self):
        self.render()
        paragraphs = [p for p in self.xml().iter(W + 'p')
                      if ''.join(n.text or '' for n in p.iter(W + 't')).startswith('完整数据目录 ')]
        self.assertEqual(len(paragraphs), 1)
        self.assertEqual(paragraphs[0].find(W + 'pPr/' + W + 'jc').get(W + 'val'), 'left')
        self.assertTrue(all(n.get(W + 'val') == '24' for n in paragraphs[0].iter(W + 'sz')))

    def test_existing_xml_summary_does_not_claim_endpoint_source_or_repeat_run_status(self):
        data = self.payload()
        data['module3'] = {'status': 'compared', 'native_result_format': 'native_xml',
                           'native_run_verified': False, 'rows': [],
                           'source_results': {'source_report_results_only': True},
                           'summary': ['既有_P已由原生DLL导出并核验；当前输入与该次求解的完整绑定待确认。',
                                       '来源为应力摘要；按同名指标比较。',
                                       '在明确范围内对照0项，数值或节点差异0项。']}
        self.render(data)
        text = self.text()
        self.assertIn('既有原生结果已导出，与当前输入的求解对应关系待确认', text)
        self.assertIn('来源为应力摘要；按同名指标比较。', text)
        self.assertNotIn('保持原始端点顺序', text)
        self.assertNotIn('既有_P已由原生DLL导出并核验；', text)
        self.assertNotIn('在明确范围内对照0项', text)
        self.assertNotIn('本次原生求解证据已核验', text)

    def test_summary_comparison_keeps_current_maxima_and_all_reference_rows(self):
        data = self.payload()
        data['module3'] = {'status': 'compared', 'native_run_verified': True, 'summary': [], 'rows': [],
                           'source_results': {'source_report_results_only': True, 'scope': {'result_kind': 'stress_summary'}},
                           'maxima': [{'case': 1, 'field': 'ratio_percent', 'source_value': 23, 'actual_value': 24,
                                       'source_nodes': [60], 'actual_nodes': [70]}],
                           'source_summary_rows': [
                               {'case_number': 1, 'stress_type': 'HYD', 'expression': 'WW+HP', 'field': 'ratio_percent',
                                'source_token': f'{index}.000', 'source_value': index, 'source_unit': '%', 'source_node': index,
                                'source_pages': [110], 'status': 'source_reference'} for index in range(1, 76)]}
        result = self.render(data)
        self.assertEqual(result['summary']['source_summary_rows'], 75)
        self.assertEqual(result['summary']['maxima_rows'], 1)
        self.assertIn('75.000', self.text())
        self.assertIn('本次最大值', self.text())
        self.assertIn('来源参考值提取自原报告应力摘要；本次值来自当前原生结果。', self.text())
        self.assertNotIn('保持原始端点顺序', self.text())


if __name__ == "__main__":
    unittest.main()
