"""报告触发、附件绑定及失败留痕，不启动原生程序。"""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import adapter
import report_rules

class ReportRulesTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup)
        self.root=Path(t.name);self.job=self.root/'jobs'/'trial';self.job.mkdir(parents=True)
        (self.job/'cards.json').write_text(json.dumps({'sha256':'a'*64}),encoding='utf-8')
        (self.job/'model.cii').write_text('input fixture',encoding='ascii')
        p=patch.object(adapter,'ROOT',self.root);p.start();self.addCleanup(p.stop)
        self.folder=self.root/'report';self.folder.mkdir()
        self.html=self.folder/'report.html';self.html.write_text('<h1>原报告</h1>',encoding='utf-8')

    def test_freeze_screenshot_then_invalidate_after_input_change(self):
        from PIL import Image
        image=self.root/'s.png';Image.new('RGB',(40,30),'white').save(image)
        # 单色测试图片只验证存储，不当作工程截图。
        evidence=report_rules.register_evidence(self.job,screenshots=[{'path':str(image),'source_page':1}])
        stored=Path(evidence['screenshots'][0]['path']);original=stored.read_bytes()
        self.assertEqual(original,image.read_bytes())
        self.assertFalse(evidence['screenshots'][0]['content_machine_verified'])
        image.write_bytes(b'external change');self.assertEqual(stored.read_bytes(),original)
        (self.job/'model.cii').write_text('changed')
        current=report_rules.register_evidence(self.job,screenshots=[])
        self.assertEqual(current['screenshots'],[])
        self.assertNotEqual(current['input_fingerprint'],evidence['input_fingerprint'])

    def test_invalid_metadata_is_rejected(self):
        from PIL import Image
        image=self.root/'s.png';Image.new('RGB',(2,2)).save(image)
        for bad in ({'source_page':True},{'source_bbox':[0,0,float('nan'),10]},{'execute':'x'}):
            with self.subTest(bad=bad),self.assertRaises(ValueError):
                report_rules.register_evidence(self.job,screenshots=[{'path':str(image),**bad}])

    def test_generation_failure_is_visible_and_old_pdf_not_reused(self):
        (self.folder/'模块化检验报告.pdf').write_bytes(b'old artifact')
        with patch('report_data.collect_report_data',side_effect=ValueError('bad evidence')):
            meta=report_rules.after_html_report(self.job,self.html)
        self.assertEqual(meta['status'],'failed');self.assertIsNone(meta['pdf'])
        self.assertIn('bad evidence',self.html.read_text(encoding='utf-8'))
        result=report_rules.with_pdf_result({'job':str(self.job),'report':str(self.html)})
        self.assertIsNone(result['report_docx'])
        self.assertEqual(result['document_report']['status'],'failed')

    def test_mutated_input_does_not_return_prior_pdf(self):
        meta={'status':'complete','pdf':'old.pdf','input_fingerprint':report_rules.input_fingerprint(self.job)}
        (self.folder/'pdf-report.json').write_text(json.dumps(meta),encoding='utf-8')
        (self.job/'model.cii').write_text('changed')
        self.assertNotIn('report_pdf',report_rules.with_pdf_result({'job':str(self.job),'report':str(self.html)}))

    def test_reference_role_is_explicit(self):
        source=self.root/'reference.json'
        source.write_text(json.dumps({'schema':'caesar-native-results/1','cases':[]}),encoding='utf-8')
        with self.assertRaises(ValueError):report_rules.register_evidence(self.job,str(source))
        source.write_text(json.dumps({'schema':'rkr-comparison-reference/1','cases':[]}),encoding='utf-8')
        evidence=report_rules.register_evidence(self.job,str(source))
        self.assertEqual(evidence['reference']['role'],'reference_only')

    def test_mcp_creation_asks_then_confirmation_emits_word_without_solving(self):
        from tests.test_document_input import FIRST, listing
        import server
        from zipfile import ZipFile
        source=self.root/'model-input.txt'
        source.write_text(listing(FIRST+'RESTRAINTS\nNode 10 ANC\n'),encoding='utf-8')
        result=server.caesar_create_from_document(str(source),import_native=False,task_name='auto-report')
        self.assertEqual(result['document_report']['status'],'awaiting_confirmation')
        self.assertIsNone(result['report_docx'])
        self.assertFalse(list(Path(result['report']).parent.glob('*.docx')))
        approved=server.caesar_confirm_report(result['job'],True,result['report_request']['request_id'])
        self.assertEqual(approved['document_report']['status'],'complete',approved.get('document_report'))
        document=Path(approved['report_docx']);self.assertTrue(document.is_file())
        self.assertEqual(report_rules.POLICY['assets'], {})
        self.assertIsNone(approved['document_report']['renderer']['template']['path'])
        self.assertIsNone(approved['document_report']['renderer']['template']['sha256'])
        data=json.loads(Path(approved['document_report']['data']).read_text(encoding='utf-8'))
        self.assertEqual(data['module3']['status'],'pending')
        self.assertFalse(result['analysis_complete'])
        self.assertFalse((Path(result['job'])/'MODEL.OUT').exists())
        with ZipFile(document) as archive:
            text=archive.read('word/document.xml').decode('utf-8')
            from docx import Document
            report = Document(document)
            self.assertFalse(report.core_properties.author)
            self.assertFalse(report.core_properties.last_modified_by)
        for name in ('目录','输入','人工','结果'):
            self.assertIn(name,text)

    def test_decline_and_expired_question_do_not_generate(self):
        from tests.test_document_input import FIRST, listing
        import server
        source=self.root/'model-input.txt'
        source.write_text(listing(FIRST+'RESTRAINTS\nNode 10 ANC\n'),encoding='utf-8')
        result=server.caesar_create_from_document(str(source),import_native=False,task_name='report-choice')
        declined=server.caesar_confirm_report(result['job'],False,result['report_request']['request_id'])
        self.assertEqual(declined['document_report']['status'],'declined')
        self.assertIsNone(declined['report_docx'])
        with self.assertRaises(ValueError):
            server.caesar_confirm_report(result['job'],True,result['report_request']['request_id'])

if __name__=='__main__':unittest.main()
