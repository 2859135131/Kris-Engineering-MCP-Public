"""三模块 PDF 的协议、分页和证据绑定测试；图片夹具均明确标记为合成测试。"""

from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import report_pdf

try:
    from PIL import Image, ImageDraw
    from pypdf import PdfReader
    from reportlab.pdfgen.canvas import Canvas
    PDF_DEPENDENCIES = True
except ImportError:
    PDF_DEPENDENCIES = False


@unittest.skipUnless(PDF_DEPENDENCIES, "需要项目 PDF 依赖 reportlab、Pillow、pypdf")
class ReportPDFTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="caesar-pdf-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "synthetic-source.txt"
        self.source.write_text("SYNTHETIC LAYOUT FIXTURE - NOT ENGINEERING INPUT\nP1 = 1 MPa\n", encoding="utf-8")
        self.output = self.root / "report.pdf"

    def payload(self):
        return {
            "schema": report_pdf.SCHEMA,
            "title": "合成排版测试 - 不是工程报告",
            "job": str(self.root), "revision": "r-synthetic", "created_at": "2026-11-14T12:00:00+08:00",
            "source": {"path": str(self.source), "type": "txt", "sha256": sha256(self.source.read_bytes()).hexdigest()},
            "module1": {"rows": [{"location": "10-20", "field": "压力", "source_value": 1,
                                     "actual_value": 1, "unit": "MPa", "status": "prepared_match",
                                     "evidence": {"source": {"path": str(self.source), "line": 2}, "prepared": "cards.json / pressure_mpa"}}],
                        "notes": ["合成测试输入，仅验证排版。"], "source_pages": []},
            "module2": {"items": [{"severity": "warning", "location": "模型", "issue": "待人工确认支座方向",
                                      "action": "在原生输入中核对后重新读取。", "evidence": "合成测试，没有实际原生操作"}]},
            "module3": {"status": "pending", "summary": ["本次尚未求解。"], "columns": [], "rows": []},
            "artifacts": [{"label": "合成输入", "path": str(self.source)}], "fingerprints": {},
        }

    def pdf_text(self):
        with PdfReader(self.output) as reader:
            return "\n".join(page.extract_text() for page in reader.pages)

    def synthetic_evidence(self, payload, *, source_page=2, bbox=None):
        pdf = self.root / "synthetic-original.pdf"
        canvas = Canvas(str(pdf), pagesize=(600, 420))
        for number in (1, 2):
            canvas.setFont("Helvetica", 15)
            canvas.drawString(30, 390, "SYNTHETIC SOURCE PAGE " + str(number))
            canvas.drawString(60, 340, "TEST ONLY - NOT ENGINEERING EVIDENCE")
            canvas.rect(55, 255, 450, 80)
            canvas.showPage()
        canvas.save()
        screenshot = self.root / "synthetic-screenshot.png"
        image = Image.new("RGB", (1200, 660), "#e7edf2")
        draw = ImageDraw.Draw(image)
        draw.rectangle((20, 20, 1180, 95), fill="#173d57")
        draw.text((40, 45), "SYNTHETIC SCREENSHOT - NOT REAL CAESAR UI", fill="white")
        draw.text((50, 150), "LAYOUT TEST ONLY / DO NOT USE AS ENGINEERING EVIDENCE", fill="black")
        for index in range(8):
            draw.rectangle((50, 210 + index * 43, 1150, 244 + index * 43), outline="#547386")
            draw.text((65, 221 + index * 43), f"Synthetic input {index}: {index * 10}.125", fill="black")
        image.save(screenshot)
        payload["source"] = {"path": str(pdf), "type": "pdf", "sha256": sha256(pdf.read_bytes()).hexdigest()}
        payload["module1"]["source_pages"] = [source_page]
        payload["fingerprints"] = {str(self.root / "model.cii"): "1" * 64, str(self.root / "cards.json"): "2" * 64}
        item = {"path": str(screenshot), "label": "合成排版截图 - 非实际界面", "source_page": source_page,
                "source_sha256": payload["source"]["sha256"], "sha256": sha256(screenshot.read_bytes()).hexdigest(),
                "input_fingerprint": {"model.cii": "1" * 64, "cards.json": "2" * 64}, "verified": True}
        if bbox is not None:
            item["source_bbox"] = bbox
        payload["evidence"] = {"screenshots": [item], "input_fingerprint": item["input_fingerprint"]}
        return item

    def test_pending_has_three_modules_and_explicit_missing_screenshot(self):
        data = self.payload()
        untouched = deepcopy(data)
        result = report_pdf.render_report_pdf(data, self.output)
        self.assertEqual(data, untouched)
        self.assertGreaterEqual(result["pages"], 3)
        self.assertEqual(result["source"]["type"], "txt")
        self.assertEqual(result["source_fragments"], 0)
        self.assertEqual(result["sha256"], sha256(self.output.read_bytes()).hexdigest())
        self.assertEqual(result["module3_status"], "pending")
        text = self.pdf_text()
        for expected in ("模块 1", "模块 2", "模块 3", "缺少实际界面截图", "已准备一致", "等待本次原生求解结果", "待人工确认支座方向"):
            self.assertIn(expected, text)

    def test_screenshot_keeps_original_pixels_and_embeds_correct_vector_source_page(self):
        data = self.payload()
        item = self.synthetic_evidence(data, bbox=[30, 20, 550, 180])
        item["screenshot_bbox"] = [40, 140, 1160, 600]
        result = report_pdf.render_report_pdf(data, self.output)
        self.assertEqual(result["source_fragments"], 1)
        self.assertEqual(len(result["screenshots"]), 1)
        self.assertTrue(result["screenshots"][0]["source_embedded"])
        self.assertEqual(result["screenshots"][0]["source_page"], 2)
        self.assertEqual(result["screenshots"][0]["screenshot_bbox"], [40, 140, 1160, 600])
        self.assertIn("SYNTHETIC SOURCE PAGE 2", self.pdf_text())
        self.assertNotIn("SYNTHETIC SOURCE PAGE 1", self.pdf_text())
        with PdfReader(self.output) as reader:
            images = [item.image for page in reader.pages for item in page.images]
            match = next(image for image in images if image.size == (1200, 660))
            with Image.open(data["evidence"]["screenshots"][0]["path"]) as original:
                self.assertEqual(match.convert("RGB").tobytes(), original.convert("RGB").tobytes())
            self.assertEqual(len(reader.outline), 4)

    def test_invalid_screenshot_crop_does_not_silently_show_another_region(self):
        data = self.payload()
        item = self.synthetic_evidence(data)
        item["screenshot_bbox"] = [0, 0, 9999, 9999]
        result = report_pdf.render_report_pdf(data, self.output)
        self.assertEqual(result["screenshots"], [])
        self.assertIn("screenshot_bbox 无效", result["rejected_screenshots"][0]["reason"])

    def test_bad_screenshot_hash_or_current_revision_binding_is_explicitly_rejected(self):
        for field in ("sha256", "input_fingerprint"):
            with self.subTest(field=field):
                data = self.payload()
                item = self.synthetic_evidence(data)
                if field == "sha256":
                    item[field] = "f" * 64
                else:
                    item[field] = {"model.cii": "3" * 64, "cards.json": "2" * 64}
                result = report_pdf.render_report_pdf(data, self.output)
                self.assertEqual(result["screenshots"], [])
                self.assertEqual(result["source_fragments"], 0)
                self.assertEqual(len(result["rejected_screenshots"]), 1)
                self.assertIn("缺少实际界面截图", self.pdf_text())
                self.assertIn("截图未采用", self.pdf_text())

    def test_invalid_source_page_keeps_actual_screenshot_and_reports_missing_pair(self):
        data = self.payload()
        self.synthetic_evidence(data, source_page=99)
        result = report_pdf.render_report_pdf(data, self.output)
        self.assertEqual(len(result["screenshots"]), 1)
        self.assertFalse(result["screenshots"][0]["source_embedded"])
        self.assertEqual(result["source_fragments"], 0)
        self.assertIn("第 99 页不存在", self.pdf_text())

    def test_changed_source_checksum_never_embeds_a_different_original(self):
        data = self.payload()
        item = self.synthetic_evidence(data)
        data["source"]["sha256"] = "f" * 64
        item.pop("source_sha256")
        result = report_pdf.render_report_pdf(data, self.output)
        self.assertEqual(result["source_fragments"], 0)
        self.assertIn("源文档 SHA-256 与清单不符", self.pdf_text())

    def test_long_tables_repeat_headers_and_round_display_without_modifying_precision(self):
        data = self.payload()
        prototype = data["module1"]["rows"][0]
        data["module1"]["rows"] = [dict(prototype, location=f"{index}-{index+1}", status="native_match") for index in range(150)]
        columns = ["location", "field", "source_value", "actual_value", "absolute_difference", "relative_difference_percent", "unit", "status"]
        data["module3"] = {"status": "compared", "summary": ["合成排版差值，不代表真实工程结果。"], "columns": columns,
                           "rows": [{"location": f"CASE {index}", "field": "最大应力", "source_value": 0,
                                     "actual_value": -1.234567890123456e-12, "absolute_difference": -1.234567890123456e-12,
                                     "relative_difference_percent": None, "unit": "MPa", "status": "mismatch"} for index in range(100)]}
        untouched = deepcopy(data)
        result = report_pdf.render_report_pdf(data, self.output)
        self.assertEqual(data, untouched)
        self.assertGreater(result["pages"], 10)
        text = self.pdf_text()
        self.assertGreater(text.count("源文档值"), 5)
        self.assertGreater(text.count("绝对差值"), 2)
        self.assertIn("CASE 99", text)
        self.assertIn("-1.234568e-12", text.replace("\n", ""))
        self.assertIn("完整精度保留在同目录 JSON", text)

    def test_oversized_evidence_cell_splits_without_clipping_or_layout_error(self):
        data = self.payload()
        data["module1"]["rows"][0]["evidence"] = "长原文证据需要跨页，不能裁掉。" * 1200 + "末尾证据标记"
        data["module2"]["items"][0]["action"] = "请逐项核对原生输入并记录修改。" * 500 + "末尾动作标记"
        result = report_pdf.render_report_pdf(data, self.output)
        self.assertGreater(result["pages"], 8)
        self.assertIn("末尾证据标记", self.pdf_text())
        self.assertIn("末尾动作标记", self.pdf_text())

    def test_wider_result_tables_are_grouped_and_keep_all_columns(self):
        data = self.payload()
        columns = ["location", "field"] + [f"字段{index}" for index in range(16)]
        data["module3"] = {"status": "results_only", "summary": [], "columns": columns,
                           "rows": [{key: "全列保留" for key in columns}]}
        report_pdf.render_report_pdf(data, self.output)
        text = self.pdf_text()
        self.assertIn("结果字段组 3/3", text)
        self.assertIn("字段15", text)

    def test_maxima_summary_precedes_all_details_and_contains_node_changes(self):
        data = self.payload()
        data["module3"] = {"status": "compared", "summary": [], "columns": ["location", "field", "actual_value"],
                           "maxima": [{"case": 5, "field": "ratio_percent", "source_value": 0,
                                       "actual_value": 3.8, "source_nodes": [20], "actual_nodes": [30]}],
                           "rows": [{"location": "末尾行", "field": "ratio_percent", "actual_value": 3.8}]}
        result = report_pdf.render_report_pdf(data, self.output)
        text = self.pdf_text()
        self.assertLess(text.index("每工况最大值与节点汇总"), text.index("完整结果明细"))
        self.assertIn("无定义（源为 0）", text)
        self.assertEqual([item["key"] for item in result["outline"]], ["report-module1", "report-module2", "report-module3"])

    def test_structured_evidence_has_exact_page_line_and_explicit_json_pointer(self):
        data = self.payload()
        data["module1"]["rows"][0]["evidence"] = {
            "source": {"page": 36, "line": 19, "text": "From 10 To 20 DZ=5.000 ft. " * 1000},
            "native": {"path": str(self.root / "MODEL.NTXT"), "raw_rows": [{"line": line, "text": "large raw row " * 300} for line in range(21, 29)]}}
        result = report_pdf.render_report_pdf(data, self.output)
        self.assertLess(result["pages"], 6)
        text = self.pdf_text()
        self.assertIn("第36页", text)
        self.assertIn("行19", text)
        self.assertIn("行21-28", text)
        self.assertIn("模块化报告数据.json", text)

    def test_markup_in_evidence_is_literal_and_font_fallback_has_no_system_dependency(self):
        data = self.payload()
        data["module1"]["rows"][0]["evidence"] = '<script>value & <tag></script>中文'
        with patch.object(report_pdf, "_font_candidates", return_value=[]):
            result = report_pdf.render_report_pdf(data, self.output)
        self.assertFalse(result["font"]["embedded"])
        self.assertEqual(result["font"]["name"], "STSong-Light")
        self.assertTrue(self.output.is_file())

    def test_wrong_schema_and_overwrite_source_fail_before_replacing_source(self):
        with self.assertRaisesRegex(ValueError, "schema"):
            report_pdf.render_report_pdf({}, self.output)
        data = self.payload()
        self.synthetic_evidence(data)
        original = Path(data["source"]["path"]).read_bytes()
        with self.assertRaisesRegex(ValueError, "覆盖源文档"):
            report_pdf.render_report_pdf(data, Path(data["source"]["path"]))
        self.assertEqual(Path(data["source"]["path"]).read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
