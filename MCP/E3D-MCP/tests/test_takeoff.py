import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import takeoff


class TakeoffTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.enterContext(patch.object(takeoff, 'ROOT', self.root))
        self.file = self.root / 'exports' / 'sample.txt'
        self.file.parent.mkdir()
        self.parts = [{'ref': f'=1/{index}', 'type': 'TEE', 'spref': '/CAT/T',
                       'abore': '100mm', 'lbore': '100mm', 'side_ports': {'P3': {'ppbore': '50mm'}}}
                      for index in range(1, 4)]
        self.parts[2]['side_ports']['P3']['ppbore'] = '25mm'
        self.payload = {'schema': 'e3d-stress-bundle/1', 'units': 'mm', 'axis_order': ['E', 'N', 'U'],
                        'models': [
                            {'pipe': '/A', 'branches': [{'name': '/A/B1', 'pspec': '/PS', 'components': self.parts}]},
                            {'pipe': '/B', 'branches': [{'name': '/B/B1', 'components': [
                                {'ref': '=1/4', 'type': 'ATTA', 'spref': 'Nulref'}]}]}]}
        self.file.write_text(json.dumps(self.payload), encoding='utf-8')

    def test_groups_different_side_bores_and_preserves_missing_items(self):
        original = self.file.read_bytes()
        result = takeoff.summarize(self.file)
        self.assertEqual(result['by_type'], {'TEE': 3, 'ATTA': 1})
        self.assertEqual([row['quantity'] for row in result['items']], [2, 1, 1])
        self.assertEqual(result['missing_spec_or_item'], 1)
        self.assertIsNone(result['items'][-1]['spref'])
        self.assertEqual(self.file.read_bytes(), original)

    def test_filtered_totals_cover_every_page(self):
        first = takeoff.summarize(self.file, '/A', limit=1)
        last = takeoff.summarize(self.file, '/A', offset=first['next_offset'], limit=1)
        self.assertEqual(last['components'], 3)
        self.assertEqual(last['items'][0]['side_bores'], {'P3': '25mm'})
        self.assertIsNone(last['next_offset'])
        with self.assertRaises(ValueError):
            takeoff.summarize(self.file, '/Unknown')

    def test_duplicate_ref_rejected_even_across_pipes(self):
        self.parts[0]['ref'] = '=1/4'
        self.file.write_text(json.dumps(self.payload), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '重复'):
            takeoff.summarize(self.file, '/A')

    def test_rejects_external_or_wrong_bundle(self):
        outside = self.root / 'outside.json'
        outside.write_bytes(self.file.read_bytes())
        with self.assertRaisesRegex(ValueError, 'exports'):
            takeoff.summarize(outside)
        self.file.write_text('{}', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '完整交换包'):
            takeoff.summarize(self.file)
