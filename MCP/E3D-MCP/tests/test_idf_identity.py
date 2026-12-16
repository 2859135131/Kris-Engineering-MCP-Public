"""用临时IDF样本核验严格身份关联，不启动E3D或改写真正原生文件。"""

from copy import deepcopy
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


def record(code, text):
    chunks = [text[i:i+13] for i in range(0, len(text), 13)] or ['']
    return '\n'.join(f'{code if i==0 else -1:5d} {chunk}' for i, chunk in enumerate(chunks))


class IdentityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='e3d-idf-identity-')
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        spec = importlib.util.spec_from_file_location('idf_identity_test_subject', ROOT/'idf_identity.py')
        self.module = importlib.util.module_from_spec(spec); spec.loader.exec_module(self.module)
        self.module.ROOT = self.work/'e3d-mcp'; self.module.ROOT.mkdir()
        self.idfs = self.module.ROOT/'exports'/'exercise8'/'native'/'current'
        self.source = self.work/'original-bundle.json'
        self.payload = {'schema':'e3d-stress-bundle/1','units':'mm','axis_order':['E','N','U'],
                        'name':'测试管系','models':[]}

    def pipe(self, name='/P-1', entries=None):
        entries = entries or [(123456789, 12345, 'VALV', 130, 'VTFL', 'VG100', 'VALVE GATE #300')]
        parts=[]; lines=[record(-6,name.lstrip('/'))]
        for i,(db,native_ref,source_type,code,skey,stock,description) in enumerate(entries,1):
            parts.append({'name':name+f'/E{i}','ref':f'={db}/{native_ref}','type':source_type,
                          'spref':'/A3B/'+stock,'arrive_mm':[i*100.0,0.0,0.0],
                          'leave_mm':[i*100.0+10.0,0.0,0.0]})
            lines += [f'{code:5d} 0 0 0 100 0 0 64 {i},      ,       0 ,{skey:<4},      0     1',
                      record(-39,f'{db}/{native_ref}')]
        for db,native_ref,source_type,code,skey,stock,description in entries:
            lines += [record(-20,stock),record(-21,description)]
        folder=self.idfs/name.lstrip('/');folder.mkdir(parents=True,exist_ok=True)
        path=folder/'native-transfer.txt';path.write_bytes(b'\xef\xbb\xbf'+('\n'.join(lines)+'\n').encode('ascii'))
        self.payload['models'].append({'pipe':name,'branches':[{'name':name+'/B1','components':parts}]})
        return path

    def save(self):
        self.source.write_text(json.dumps(self.payload,ensure_ascii=False),encoding='utf-8')

    def run_enrich(self,**kwargs):
        self.save()
        return self.module.enrich_bundle(self.source,**kwargs)

    def read(self,result):
        return json.loads(Path(result['bundle']).read_text(encoding='utf-8'))

    def test_strict_ref_join_preserves_source_fields_and_emits_line_and_hash_evidence(self):
        path=self.pipe();self.payload['models'][0]['branches'][0]['components'][0]['weight_kg']=7.5
        before=deepcopy(self.payload)
        result=self.run_enrich();part=self.read(result)['models'][0]['branches'][0]['components'][0]
        identity=part.pop('native_identity')
        self.assertEqual(part,before['models'][0]['branches'][0]['components'][0])
        self.assertEqual(identity['schema'],'e3d-native-identity/1')
        self.assertEqual(identity['source_ref'],'=123456789/12345')
        self.assertEqual(identity['matched_ref'],identity['source_ref'])
        self.assertEqual(identity['raw']['database_ref'],'123456789/12345')
        self.assertEqual(identity['display_kind'],'valve')
        self.assertEqual(identity['subtype'],'gate_valve')
        evidence=identity['evidence']
        self.assertEqual(evidence['idf_path'],str(path.resolve()))
        self.assertEqual(evidence['idf_sha256'],hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertGreater(evidence['reference_end_line'],evidence['reference_line'])
        self.assertGreater(evidence['description_end_line'],evidence['description_line'])
        self.assertFalse(result['stats']['weight_inferred'])

    def test_inst_control_valve_and_orifice_keep_original_source_type(self):
        self.pipe(entries=[(10,1,'INST',90,'CVFL','NVIDBDD','NORTHVALE DIAPH OP CTRL VALVE'),
                           (10,2,'INST',90,'OP','OP100','ORIFICE PLATE 3MM THK')])
        parts=self.read(self.run_enrich())['models'][0]['branches'][0]['components']
        self.assertEqual([(p['type'],p['native_identity']['display_kind'],p['native_identity']['subtype'])for p in parts],
                         [('INST','valve','control_valve'),('INST','instrument','orifice_plate')])
        self.assertTrue(all('weight_kg'not in p for p in parts))

    def test_flange_gasket_and_blind_use_confirmed_raw_identity(self):
        self.pipe(entries=[(10,1,'FLAN',105,'FLWN','FWD100','FLANGE WELD NECK'),
                           (10,2,'GASK',110,'','GC100','GASKET RF 1.5MM'),
                           (10,3,'PCOM',95,'SB','A0MSBDC','SPEC BLIND CARBON STEEL')])
        parts=self.read(self.run_enrich())['models'][0]['branches'][0]['components']
        self.assertEqual([p['native_identity']['display_kind']for p in parts],['flange','gasket','piping_component'])
        self.assertEqual(parts[1]['native_identity']['raw']['skey'],'')
        self.assertIn('code_110',parts[1]['native_identity']['classification_basis'])

    def test_unknown_skey_is_preserved_without_guessed_class_or_weight(self):
        self.pipe(entries=[(10,1,'VALV',130,'ZZZZ','UNKNOWN','UNKNOWN COMPONENT')])
        part=self.read(self.run_enrich())['models'][0]['branches'][0]['components'][0]
        self.assertEqual(part['native_identity']['display_kind'],'unknown')
        self.assertIsNone(part['native_identity']['subtype'])
        self.assertNotIn('weight_kg',part)

    def test_same_content_reuses_three_files_without_timestamp_directories(self):
        self.pipe();first=self.run_enrich();second=self.module.enrich_bundle(self.source)
        self.assertEqual(first['bundle'],second['bundle']);self.assertTrue(second['reused'])
        files=list(Path(first['bundle']).parent.iterdir())
        self.assertEqual(len(files),3);self.assertTrue(all(p.is_file()for p in files))
        self.assertEqual(Path(first['bundle_txt']).read_bytes(),Path(first['bundle']).read_bytes())
        self.assertEqual(hashlib.sha256(Path(first['bundle']).read_bytes()).hexdigest(),first['sha256'])

    def test_original_bundle_idf_and_pdf_are_never_modified(self):
        path=self.pipe();pdf=path.with_name('original.pdf');pdf.write_bytes(b'original native PDF bytes')
        self.save();before={p:p.read_bytes()for p in (self.source,path,pdf)}
        self.module.enrich_bundle(self.source)
        for p,raw in before.items():self.assertEqual(p.read_bytes(),raw)

    def test_duplicate_bundle_ref_or_name_is_rejected(self):
        self.pipe(entries=[(10,1,'VALV',130,'VTFL','V1','GATE'),(10,2,'VALV',130,'VTFL','V2','GATE')])
        original=deepcopy(self.payload)
        for key in ('ref','name'):
            self.payload=deepcopy(original)
            parts=self.payload['models'][0]['branches'][0]['components'];parts[1][key]=parts[0][key]
            with self.subTest(key=key),self.assertRaises(ValueError):self.run_enrich()

    def test_duplicate_idf_ref_within_file_is_rejected(self):
        path=self.pipe();raw=path.read_bytes()
        path.write_bytes(raw+b'  130 0 0 0 100 0 0 64 1,      ,       0 ,VTFL,      0     1\n'+record(-39,'123456789/12345').encode('ascii'))
        with self.assertRaisesRegex(ValueError,'重复数据库引用'):self.run_enrich()

    def test_duplicate_idf_ref_across_files_is_rejected(self):
        self.pipe('/P-1',[(10,1,'VALV',130,'VTFL','V1','GATE')]);self.pipe('/P-2',[(10,1,'VALV',130,'VTFL','V1','GATE')])
        with self.assertRaisesRegex(ValueError,'重复数据库引用'):self.run_enrich()

    def test_cross_pipe_ref_mismatch_and_missing_match_are_rejected(self):
        self.pipe('/P-1',[(10,1,'VALV',130,'VTFL','V1','GATE')]);self.pipe('/P-2',[(10,2,'VALV',130,'VTFL','V2','GATE')])
        parts=[m['branches'][0]['components'][0]for m in self.payload['models']]
        parts[0]['ref'],parts[1]['ref']=parts[1]['ref'],parts[0]['ref']
        with self.assertRaisesRegex(ValueError,'跨管错配'):self.run_enrich()
        parts[0]['ref']='=10/999'
        with self.assertRaisesRegex(ValueError,'缺少原生IDF匹配'):self.run_enrich()

    def test_duplicate_pipe_idf_is_rejected(self):
        path=self.pipe();other=self.idfs/'other';other.mkdir()
        (other/'native-transfer.txt').write_bytes(path.read_bytes())
        with self.assertRaisesRegex(ValueError,'相同管号'):self.run_enrich()

    def test_noncanonical_refs_are_rejected_instead_of_numeric_alias_matching(self):
        path=self.pipe();original=deepcopy(self.payload)
        for ref in ('123456789/12345','=0123456789/12345','=123456789/012345','==123456789/12345',True):
            self.payload=deepcopy(original);self.payload['models'][0]['branches'][0]['components'][0]['ref']=ref
            with self.subTest(ref=ref),self.assertRaises(ValueError):self.run_enrich()

    def test_missing_material_description_or_bad_index_is_rejected(self):
        path=self.pipe();raw=path.read_bytes()
        path.write_bytes(raw.replace(b'64 1,',b'64 99,'))
        with self.assertRaisesRegex(ValueError,'材料索引'):self.run_enrich()
        path.write_bytes(raw.split(b'  -21 ')[0])
        with self.assertRaisesRegex(ValueError,'描述不完整'):self.run_enrich()

    def test_known_skey_conflicting_with_source_type_is_rejected(self):
        self.pipe(entries=[(10,1,'GASK',110,'CVFL','G1','GASKET')])
        with self.assertRaisesRegex(ValueError,'源类型'):self.run_enrich()

    def test_invalid_bundle_schema_units_axis_and_duplicate_json_keys_are_rejected(self):
        self.pipe();original=deepcopy(self.payload)
        for key,value in (('schema','CII'),('units','in'),('axis_order',['E','U','N'])):
            self.payload=deepcopy(original);self.payload[key]=value
            with self.subTest(key=key),self.assertRaises(ValueError):self.run_enrich()
        self.source.write_bytes(b'{"schema":"a","schema":"b"}')
        with self.assertRaisesRegex(ValueError,'重复键'):self.module.enrich_bundle(self.source)

    def test_wrong_pipe_name_or_invalid_idf_encoding_is_rejected(self):
        path=self.pipe();raw=path.read_bytes()
        # IDF中管号无前导/，直接替换原生记录中的文字。
        path.write_bytes(raw.replace(b'P-1',b'WRONG'))
        with self.assertRaisesRegex(ValueError,'没有该管线'):self.run_enrich()
        path.write_bytes(raw+b'\x00\xff')
        with self.assertRaisesRegex(ValueError,'ASCII'):self.run_enrich()

    def test_nonfinite_json_and_binary_nul_idf_are_rejected(self):
        path=self.pipe();self.save();raw=self.source.read_bytes()
        self.source.write_bytes(raw[:-1]+b',"invalid":NaN}')
        with self.assertRaisesRegex(ValueError,'非有限'):self.module.enrich_bundle(self.source)
        self.source.write_bytes(raw)
        path.write_bytes(path.read_bytes()+b'\x00')
        with self.assertRaisesRegex(ValueError,'零字节'):self.module.enrich_bundle(self.source)

    def test_output_root_cannot_target_original_native_current_or_outside_exports(self):
        self.pipe();self.save();exports=self.module.ROOT/'exports'
        for output in (self.work/'outside',exports,self.idfs,self.idfs/'nested',exports/'other'/'history'):
            with self.subTest(output=output),self.assertRaises(ValueError):self.module.enrich_bundle(self.source,output_dir=output)

    def test_content_hash_collision_or_existing_damage_is_not_overwritten(self):
        self.pipe();result=self.run_enrich();target=Path(result['bundle']);target.write_bytes(b'preserve existing changed file')
        with self.assertRaisesRegex(ValueError,'拒绝覆盖'):self.module.enrich_bundle(self.source)
        self.assertEqual(target.read_bytes(),b'preserve existing changed file')


if __name__=='__main__':
    unittest.main()
