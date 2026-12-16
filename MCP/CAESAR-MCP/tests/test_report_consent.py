"""报告确认只影响文档输出，所有测试均不生成真实报告或修改工程模型。"""

import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import UUID

from mcp.server.elicitation import _validate_elicitation_schema
from mcp.types import ClientCapabilities

import report_consent


class FakeContext:
    def __init__(self, capability, action='accept', choice='生成Word报告', error=None):
        self.session = SimpleNamespace(client_params=SimpleNamespace(capabilities=capability))
        self.action, self.choice, self.error = action, choice, error
        self.calls = []

    async def elicit(self, message, schema):
        self.calls.append((message, schema))
        if self.error:
            raise self.error
        data = {'choice': self.choice} if self.action == 'accept' else None
        return SimpleNamespace(action=self.action, data=data)


class ReportConsentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='caesar-report-consent-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.job = self.root / 'jobs' / 'trial' / 'revisions' / 'r0001'
        self.job.mkdir(parents=True)
        self.cards = self.job / 'cards.json'
        self.cards.write_text('{"model":"fixture"}', encoding='utf-8')
        self.html = self.job / 'report' / 'report.html'
        self.fingerprint = {'cards.json': 'a' * 64}
        self.request = report_consent.make_request(self.job, self.html, self.fingerprint)
        self.result = {'job': str(self.job), 'report': str(self.html), 'status': 'model_ready',
                       'analysis_complete': False, 'ready_for_engineering_use': False,
                       'report_docx': None, 'report_request': self.request}
        confirmation_patch = patch('report_rules.confirm_report')
        self.confirm = confirmation_patch.start()
        self.addCleanup(confirmation_patch.stop)
        self.confirm.return_value = {'status': 'complete', 'analysis_complete': True,
                                     'ready_for_engineering_use': True,
                                     'report_docx': 'example.docx',
                                     'document_report': {'status': 'complete'}}

    def test_explicit_boolean_choice_is_persisted_and_invalid_values_rejected(self):
        self.assertEqual(report_consent.decision_for(self.job), 'ask')
        for generate, expected in ((True, 'accepted'), (False, 'declined')):
            value = report_consent.record_choice(self.job, generate)
            self.assertEqual(report_consent.decision_for(self.job), expected)
            self.assertEqual(value['job'], str(self.job.resolve()))
            self.assertEqual(value['revision'], 'r0001')
            self.assertFalse(value['engineering_acceptance'])
        for invalid in (None, 'yes', 1, 0):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                report_consent.record_choice(self.job, invalid)
        self.assertEqual(self.cards.read_text(encoding='utf-8'), '{"model":"fixture"}')

    def test_choice_survives_same_revision_update_but_not_a_new_revision(self):
        report_consent.record_choice(self.job, True)
        self.cards.write_text('updated fixture', encoding='utf-8')
        self.assertEqual(report_consent.decision_for(self.job), 'accepted')
        second = self.job.parent / 'r0002'
        second.mkdir()
        self.assertEqual(report_consent.decision_for(second), 'ask')
        (second / 'report-consent.json').write_bytes((self.job / 'report-consent.json').read_bytes())
        self.assertEqual(report_consent.decision_for(second), 'ask')

    def test_mismatched_or_invalid_record_never_implies_agreement(self):
        good = report_consent.record_choice(self.job, True)
        path = self.job / 'report-consent.json'
        for content in ('not json', '[]', json.dumps({**good, 'job': str(self.root)}),
                        json.dumps({**good, 'revision': 'r0002'}),
                        json.dumps({**good, 'generate': 'true'}),
                        json.dumps({key: value for key, value in good.items() if key != 'generate'})):
            with self.subTest(content=content):
                path.write_text(content, encoding='utf-8')
                self.assertEqual(report_consent.decision_for(self.job), 'ask')

    def test_failed_atomic_replace_preserves_previous_choice(self):
        report_consent.record_choice(self.job, False)
        with patch('report_consent.os.replace', side_effect=OSError('fixture replace failure')):
            with self.assertRaises(OSError):
                report_consent.record_choice(self.job, True)
        self.assertEqual(report_consent.decision_for(self.job), 'declined')
        self.assertEqual(list(self.job.glob('report-consent.*.tmp')), [])

    def test_request_has_unique_id_and_copies_bound_fingerprint(self):
        self.assertEqual(str(UUID(self.request['request_id'])), self.request['request_id'])
        second = report_consent.make_request(self.job, self.html, self.fingerprint)
        self.assertNotEqual(second['request_id'], self.request['request_id'])
        self.assertEqual(self.request['state'], 'awaiting_confirmation')
        self.assertEqual(self.request['question'], report_consent.QUESTION)
        self.assertEqual(self.request['choices'], ['生成Word报告', '暂不生成'])
        self.assertEqual(self.request['format'], 'docx')
        self.fingerprint['cards.json'] = 'changed'
        self.assertEqual(self.request['meta']['input_fingerprint']['cards.json'], 'a' * 64)
        self.assertEqual(report_consent.decision_for(self.job), 'ask')

    async def test_form_accepts_generation_and_preserves_model_state(self):
        ctx = FakeContext(ClientCapabilities(elicitation={'form': {}}))
        value = await report_consent.maybe_elicit_report(self.result, ctx)
        self.confirm.assert_called_once_with(str(self.job.resolve()), generate=True,
                                             request_id=self.request['request_id'])
        self.assertEqual(value['report_docx'], 'example.docx')
        self.assertEqual(value['document_report']['status'], 'complete')
        self.assertEqual(value['status'], 'model_ready')
        self.assertFalse(value['analysis_complete'])
        self.assertFalse(value['ready_for_engineering_use'])
        self.assertNotIn('report_request', value)
        self.assertIn('report_request', self.result)
        self.assertTrue(ctx.calls[0][0].endswith(report_consent.QUESTION))
        self.assertIn('r0001',ctx.calls[0][0])
        schema = ctx.calls[0][1]
        _validate_elicitation_schema(schema)
        self.assertEqual(schema.model_json_schema()['properties']['choice']['enum'], list(report_consent.CHOICES))
        self.assertNotIn('default', schema.model_json_schema()['properties']['choice'])

    async def test_accepted_do_not_generate_and_decline_record_false(self):
        for action in ('accept', 'decline'):
            with self.subTest(action=action):
                self.confirm.reset_mock()
                self.confirm.return_value = {'report_docx': None, 'document_report': {'status': 'declined'}}
                ctx = FakeContext({'elicitation': {'form': {}}}, action=action, choice='暂不生成')
                value = await report_consent.maybe_elicit_report(self.result, ctx)
                self.confirm.assert_called_once_with(str(self.job.resolve()), generate=False,
                                                     request_id=self.request['request_id'])
                self.assertNotIn('report_request', value)
                self.assertIsNone(value['report_docx'])

    async def test_cancel_remains_pending_without_recording_choice(self):
        ctx = FakeContext({'elicitation': {'form': {}}}, action='cancel')
        value = await report_consent.maybe_elicit_report(self.result, ctx)
        self.confirm.assert_not_called()
        self.assertEqual(value['report_request']['state'], 'awaiting_confirmation')
        self.assertTrue(value['requires_user_response'])
        self.assertEqual(report_consent.decision_for(self.job), 'ask')

    async def test_unsupported_client_returns_structured_question_without_eliciting(self):
        for capability in ({}, {'elicitation': {'url': {}}}, {'elicitation': None},
                           ClientCapabilities(elicitation={'form': None})):
            with self.subTest(capability=capability):
                ctx = FakeContext(capability)
                value = await report_consent.maybe_elicit_report(self.result, ctx)
                self.assertEqual(ctx.calls, [])
                self.confirm.assert_not_called()
                self.assertTrue(value['requires_user_response'])
                self.assertEqual(value['report_request']['question'], report_consent.QUESTION)
                self.assertEqual(value['report_request']['choices'], list(report_consent.CHOICES))

    async def test_legacy_empty_elicitation_capability_can_ask(self):
        for capability in ({'elicitation': {}}, ClientCapabilities(elicitation={})):
            with self.subTest(capability=capability):
                ctx = FakeContext(capability, action='cancel')
                await report_consent.maybe_elicit_report(self.result, ctx)
                self.assertEqual(len(ctx.calls), 1)
        self.confirm.assert_not_called()

    async def test_client_errors_or_malformed_choices_remain_pending(self):
        contexts = (FakeContext({'elicitation': {'form': {}}}, error=RuntimeError('client unavailable')),
                    FakeContext({'elicitation': {'form': {}}}, choice='maybe'),
                    FakeContext({'elicitation': {'form': {}}}, action='unknown'))
        for ctx in contexts:
            with self.subTest(action=ctx.action, choice=ctx.choice, error=ctx.error):
                value = await report_consent.maybe_elicit_report(self.result, ctx)
                self.assertTrue(value['requires_user_response'])
                self.assertEqual(value['report_request']['state'], 'awaiting_confirmation')
                self.assertIn('error', value['report_request'])
                self.confirm.assert_not_called()

    async def test_capability_or_confirmation_exception_is_not_agreement(self):
        class BrokenContext:
            @property
            def session(self):
                raise RuntimeError('no active request')

        value = await report_consent.maybe_elicit_report(self.result, BrokenContext())
        self.assertTrue(value['requires_user_response'])
        self.assertIn('no active request', value['report_request']['error'])
        self.confirm.assert_not_called()
        self.confirm.side_effect = ValueError('expired fixture request')
        ctx = FakeContext({'elicitation': {'form': {}}})
        value = await report_consent.maybe_elicit_report(self.result, ctx)
        self.assertTrue(value['requires_user_response'])
        self.assertIn('expired fixture request', value['report_request']['error'])
        self.assertIsNone(value['report_docx'])

    async def test_no_pending_request_does_not_contact_client(self):
        ctx = FakeContext({'elicitation': {'form': {}}})
        for value in ({'status': 'model_ready'}, {'report_request': {'state': 'accepted'}}):
            self.assertIs(await report_consent.maybe_elicit_report(value, ctx), value)
        self.assertEqual(ctx.calls, [])
        self.confirm.assert_not_called()


if __name__ == '__main__':
    unittest.main()
