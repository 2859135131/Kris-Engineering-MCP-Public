"""显示设置不得通过修改重量或几何来改善图形。"""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import adapter
import native_display


class NativeDisplayTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.root=Path(temp.name);self.job=self.root/'jobs'/'display';self.job.mkdir(parents=True)
        (self.job/'cards.json').write_text('{}',encoding='utf-8')
        (self.job/'model.C2').write_bytes(b'unchanged-native-model')
        (self.job/'model.cii').write_bytes(b'unchanged-input')
        p=patch.object(adapter,'ROOT',self.root);p.start();self.addCleanup(p.stop)

    def test_known_display_settings_preserve_unknown_fields_and_engineering_bytes(self):
        old=b'<PlotProperties><UserSettings name="SymbolDisplay" Anchors="off"/><Element name="GenericRigid" SpecularColor="white"/></PlotProperties>'
        (self.job/'MODEL.XML').write_bytes(old)
        result=native_display.configure(str(self.job))
        self.assertTrue(result['requires_model_reload']);self.assertFalse(result['native_view_observed'])
        self.assertEqual(result['settings']['SymbolDisplay']['Anchors'],'off')
        self.assertEqual(result['settings']['SymbolDisplay']['Flanges'],'on')
        self.assertEqual(result['settings']['RenderMode']['Mode'],'10')
        self.assertEqual((self.job/'model.C2').read_bytes(),b'unchanged-native-model')
        self.assertEqual(next((self.job/'diagnostics/display-backups').glob('*.xml')).read_bytes(),old)
        self.assertIn('GenericRigid',(self.job/'MODEL.XML').read_text(encoding='utf-8'))

    def test_missing_xml_is_prepared_and_bool_options_are_strict(self):
        result=native_display.configure(str(self.job),show_node_numbers=False)
        self.assertEqual(result['settings']['SymbolDisplay']['NodeNumbers'],'off')
        for value in ('true',1,None):
            with self.subTest(value=value),self.assertRaises(ValueError):
                native_display.configure(str(self.job),show_flanges=value)

    def test_foreign_invalid_or_duplicate_xml_is_not_overwritten(self):
        for data in (b'<Other/>',b'<broken',b'<!DOCTYPE a><PlotProperties/>',
                     b'<PlotProperties><UserSettings name="RenderMode"/><UserSettings name="RenderMode"/></PlotProperties>'):
            path=self.job/'MODEL.XML';path.write_bytes(data)
            with self.subTest(data=data),self.assertRaises(ValueError):native_display.configure(str(self.job))
            self.assertEqual(path.read_bytes(),data)


if __name__=='__main__':unittest.main()
