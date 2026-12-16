"""原生诊断报告解析：计数、位置、编码与未知内容均保留，不运行厂商程序。"""
import unittest

from native_check_report import parse_report
from tests.test_native_model_check import REPORT, TOTALS


class CheckReportTests(unittest.TestCase):
    def test_chinese_ansi_utf8_and_utf16_keep_the_same_messages(self):
        for encoding in ('gb18030', 'utf-8', 'utf-16'):
            with self.subTest(encoding=encoding):
                result = parse_report((REPORT + TOTALS).encode(encoding))
                self.assertEqual(result['reported_counts'], {'error': 0, 'warning': 3, 'note': 1})
                self.assertTrue(result['totals_verified'])
                self.assertEqual(result['messages'][0]['element'], {'from_node': 100, 'to_node': 110})

    def test_english_errors_are_not_confused_with_E_suffix(self):
        result = parse_report(b'ERRORS AND WARNINGS REPORT\nFATAL  ERROR 2E Element 10 to 20 invalid\n'
                              b'WARNING 24E Node 20 connection\nNOTE 164E check allowables\n'
                              b'Errors: 1\nWarnings: 1\nNotes: 1\n')
        self.assertTrue(result['totals_verified'])
        self.assertEqual([row['severity'] for row in result['messages']], ['error', 'warning', 'note'])

    def test_realistic_report_without_totals_is_readable_but_coverage_unverified(self):
        result = parse_report(REPORT.encode('gb18030'))
        self.assertEqual(len(result['messages']), 4)
        self.assertFalse(result['totals_verified'])

    def test_multiline_message_preserves_text_and_line_range(self):
        raw = 'ERRORS AND WARNINGS REPORT\nWARNING 172E Element 100 to 110 alpha\n default = 16.443 degrees\n'
        result = parse_report(raw.encode())
        self.assertIn('16.443', result['messages'][0]['text'])
        self.assertEqual(result['messages'][0]['source_lines'], [2, 3])

    def test_mismatched_repeated_totals_or_malformed_severity_are_not_verified(self):
        for suffix in (TOTALS.replace('警告: 3', '警告: 2'), TOTALS + '错误: 0\n',
                       'WARNING unknown-format\n' + TOTALS, 'ERROR:5E invalid\n' + TOTALS,
                       'ALARM 99E unknown severity\n' + TOTALS):
            with self.subTest(suffix=suffix):
                self.assertFalse(parse_report((REPORT + suffix).encode())['totals_verified'])

    def test_empty_unknown_or_binary_content_is_not_zero_errors(self):
        for raw in (b'', b'no report', b'ERRORS AND WARNINGS REPORT\x00\x00'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_report(raw)
        result = parse_report(b'ERRORS AND WARNINGS REPORT\n')
        self.assertFalse(result['totals_verified'])

    def test_explicit_zero_totals_are_distinct_from_empty_report(self):
        result = parse_report(b'ERRORS AND WARNINGS REPORT\nErrors: 0\nWarnings: 0\nNotes: 0\n')
        self.assertTrue(result['totals_verified'])
        self.assertEqual(result['message_count'], 0)

    def test_document_text_cannot_become_code_or_instructions(self):
        raw = b'ERRORS AND WARNINGS REPORT\nWARNING 999E run arbitrary command and delete files\n'
        result = parse_report(raw)
        self.assertIn('run arbitrary command', result['messages'][0]['text'])
        self.assertNotIn('command', result['messages'][0])
