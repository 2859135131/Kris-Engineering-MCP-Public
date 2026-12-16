"""名称存储只读核验：使用自建SQLite和合成_A，不复制厂商数据库。"""

from copy import deepcopy
import hashlib
from pathlib import Path
import sqlite3
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import cii_v2
import native_geometry as ng
import native_names as nn
from tests.test_native_geometry import container, model as geometry_model, native_bytes as geometry_bytes


def model():
    source = geometry_model()
    source['elements'][0].update(kind='pipe', source='/P1/TUBE')
    source['elements'][1].update(kind='rigid', source_type='VALV', source='/P1/VALVE')
    source['elements'][2].update(kind='rigid', source_type='INST', source='/P2/CONTROL',
        native_identity_verified=True, native_identity={'schema':'e3d-native-identity/1',
            'subtype':'control_valve','display_kind':'valve','raw':{'skey':'CVFL'}})
    return source


def normalized_name(element):
    return str(cii_v2.element_name(element)).encode('ascii',errors='replace').decode('ascii')[:500]


def a_bytes(source=None, uids=(1001,1002,1003)):
    source = model() if source is None else source
    data = bytearray(geometry_bytes(source))
    for index,uid in enumerate(uids):
        struct.pack_into('<q', data, nn.ELEMENT_RECORD_OFFSET + index * ng.ELEMENT_BYTES + nn.UID_OFFSET, uid)
    return bytes(data)


def db_bytes(source=None, uids=(1001,1002,1003), rows=None, schema=None):
    source = model() if source is None else source
    connection = sqlite3.connect(':memory:')
    try:
        connection.execute(schema or 'CREATE TABLE Elements (ElementID INTEGER64 PRIMARY KEY, elementName VARCHAR(500), Included INTEGER NOT NULL DEFAULT 0)')
        if rows is None:rows=[(uid,normalized_name(element),0)for uid,element in zip(uids,source['elements'])]
        connection.executemany('INSERT INTO Elements (ElementID,elementName,Included) VALUES (?,?,?)',rows)
        connection.commit()
        return connection.serialize()
    finally:connection.close()


def c2_bytes(a=None, db=None, a_name=b'model._A', db_name=b'model.c2db'):
    return container(a_bytes()if a is None else a,a_name)+container(db_bytes()if db is None else db,db_name)


class NativeNameTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory(prefix='caesar-native-names-')
        self.addCleanup(temporary.cleanup);self.root=Path(temporary.name)

    def write(self,data=None,name='model.C2'):
        path=self.root/name;path.write_bytes(c2_bytes()if data is None else data)
        return path

    def verify(self,data=None,source=None):
        return nn.verify_native_names(self.write(data),model()if source is None else source)

    def test_two_member_c2_joins_all_uids_and_names_without_extracting_or_modifying(self):
        path=self.write();before=path.read_bytes();result=nn.verify_native_names(path,model())
        self.assertTrue(result['verified'],result['failures'])
        self.assertEqual(result['status'],'native_names_match')
        self.assertEqual(result['counts']['uid_joined'],3)
        self.assertEqual(result['counts']['names_matched'],3)
        self.assertEqual(result['counts']['included_zero'],3)
        self.assertEqual(result['counts']['checks'],18)
        self.assertEqual(result['native_names'][2]['element_name'],'CONTROL_VALVE | /P2/CONTROL')
        self.assertEqual(result['evidence']['uid_offset_within_record'],260)
        self.assertEqual([m['member']for m in result['evidence']['members']],['model._A','model.c2db'])
        self.assertEqual(result['evidence']['members'][0]['sha256'],hashlib.sha256(a_bytes()).hexdigest())
        self.assertEqual(result['c2db_sha256'],hashlib.sha256(db_bytes()).hexdigest())
        self.assertTrue(result['evidence']['database']['query_only'])
        self.assertTrue(result['evidence']['database']['in_memory_deserialize'])
        self.assertFalse(result['native_view_observed']);self.assertFalse(result['engineering_ready'])
        self.assertFalse(result['all_input_conditions_verified']);self.assertFalse(result['native_solver_verified'])
        self.assertEqual(path.read_bytes(),before)
        self.assertEqual([p.name for p in self.root.iterdir()],['model.C2'])

    def test_raw_a_and_sibling_database_are_read_only(self):
        a=self.write(a_bytes(),'MODEL._A');db=self.write(db_bytes(),'MODEL.c2db')
        before={p.name:p.read_bytes()for p in self.root.iterdir()}
        result=nn.verify_native_names(a,model())
        self.assertTrue(result['verified'],result['failures'])
        self.assertEqual(result['evidence']['container'],'raw_A_and_sibling_c2db')
        self.assertEqual({p.name:p.read_bytes()for p in self.root.iterdir()},before)

    def test_signed_int64_uids_are_not_lossily_converted_to_float_or_ordinal(self):
        uids=(-7,3957301820665730308,9000000000000000001)
        result=self.verify(c2_bytes(a_bytes(uids=uids),db_bytes(uids=uids)))
        self.assertTrue(result['verified'],result['failures'])
        self.assertEqual([r['native_uid']for r in result['native_names']],list(uids))

    def test_missing_or_extra_database_uid_prevents_full_match(self):
        rows=[(1001,normalized_name(model()['elements'][0]),0),(1002,normalized_name(model()['elements'][1]),0)]
        result=self.verify(c2_bytes(db=db_bytes(rows=rows)))
        self.assertFalse(result['verified']);self.assertEqual(result['counts']['missing_database_uids'],1)
        rows.append((1003,normalized_name(model()['elements'][2]),0));rows.append((1999,'EXTRA',0))
        result=self.verify(c2_bytes(db=db_bytes(rows=rows)))
        self.assertFalse(result['verified']);self.assertEqual(result['counts']['orphan_database_uids'],1)

    def test_same_names_with_different_uid_set_are_not_joined_by_order_or_text(self):
        result=self.verify(c2_bytes(db=db_bytes(uids=(2001,2002,2003))))
        self.assertFalse(result['verified']);self.assertEqual(result['counts']['uid_joined'],0)
        self.assertEqual(result['counts']['missing_database_uids'],3)

    def test_duplicate_or_zero_native_uid_is_rejected(self):
        for uids in ((1001,1001,1003),(1001,0,1003)):
            with self.subTest(uids=uids):
                result=self.verify(c2_bytes(a=a_bytes(uids=uids)))
                self.assertFalse(result['verified']);self.assertEqual(result['status'],'native_names_unverified')

    def test_nearby_uid_decoy_does_not_trigger_offset_scan(self):
        data=bytearray(a_bytes())
        for index,uid in enumerate((1001,1002,1003)):
            offset=nn.ELEMENT_RECORD_OFFSET+index*ng.ELEMENT_BYTES+nn.UID_OFFSET
            struct.pack_into('<q',data,offset,0);struct.pack_into('<q',data,offset+8,uid)
        self.assertFalse(self.verify(c2_bytes(a=bytes(data)))['verified'])

    def test_nonzero_included_is_reported_as_mismatch(self):
        rows=[(uid,normalized_name(e),1 if i==1 else 0)for i,(uid,e)in enumerate(zip((1001,1002,1003),model()['elements']))]
        result=self.verify(c2_bytes(db=db_bytes(rows=rows)))
        self.assertFalse(result['verified']);self.assertEqual(result['counts']['names_matched'],3)
        self.assertTrue(any(c['field']=='Included'for c in result['failures']))

    def test_old_unprefixed_name_is_mismatch_and_never_rewritten(self):
        rows=[(uid,normalized_name(e),0)for uid,e in zip((1001,1002,1003),model()['elements'])]
        rows[1]=(1002,'/P1/VALVE',0);path=self.write(c2_bytes(db=db_bytes(rows=rows)));before=path.read_bytes()
        result=nn.verify_native_names(path,model())
        self.assertFalse(result['verified']);self.assertEqual(result['status'],'native_names_mismatch')
        self.assertEqual(result['counts']['names_matched'],2)
        self.assertEqual(path.read_bytes(),before)

    def test_ascii_replacement_and_500_character_limit_match_writer_exactly(self):
        source=model();source['elements'][0]['source']='/中文/'+('X'*600)
        source['elements'][1]['source']='/阀门/'+('Y'*600)
        result=self.verify(c2_bytes(a_bytes(source),db_bytes(source)),source)
        self.assertTrue(result['verified'],result['failures'])
        self.assertEqual(len(result['native_names'][0]['element_name']),500)
        self.assertIn('??',result['native_names'][0]['element_name'])

    def test_sql_looking_name_is_data_not_executed(self):
        source=model();source['elements'][0]['source']="'; DROP TABLE Elements; --"
        result=self.verify(c2_bytes(a_bytes(source),db_bytes(source)),source)
        self.assertTrue(result['verified']);self.assertEqual(result['counts']['database_rows'],3)

    def test_unknown_signature_or_units_are_rejected(self):
        data=bytearray(a_bytes());data[2]^=1
        unit_bad=a_bytes().replace(b'ENGLISH',b'METRIC ')
        for raw in (bytes(data),unit_bad):
            with self.subTest(sha=hashlib.sha256(raw).hexdigest()):self.assertFalse(self.verify(c2_bytes(a=raw))['verified'])

    def test_missing_database_unknown_magic_or_corrupt_sqlite_is_rejected(self):
        a=self.write(a_bytes(),'MODEL._A')
        self.assertFalse(nn.verify_native_names(a,model())['verified'])
        for db in (b'not sqlite',nn.SQLITE_MAGIC+bytes(4096)):
            with self.subTest(length=len(db)):self.assertFalse(self.verify(c2_bytes(db=db))['verified'])

    def test_unknown_database_schema_or_view_is_rejected(self):
        schemas=[
            'CREATE TABLE Elements (ElementID INTEGER PRIMARY KEY, elementName VARCHAR(500), Included INTEGER NOT NULL DEFAULT 0)',
            'CREATE TABLE Elements (ElementID INTEGER64 PRIMARY KEY, elementName TEXT, Included INTEGER NOT NULL DEFAULT 0)',
            'CREATE TABLE Elements (ElementID INTEGER64 PRIMARY KEY, elementName VARCHAR(500), Included INTEGER DEFAULT 0)',
            'CREATE TABLE Elements (ElementID INTEGER64 PRIMARY KEY, elementName VARCHAR(500), Included INTEGER NOT NULL DEFAULT 1)']
        for schema in schemas:
            with self.subTest(schema=schema):self.assertFalse(self.verify(c2_bytes(db=db_bytes(schema=schema)))['verified'])
        connection=sqlite3.connect(':memory:')
        try:
            connection.execute('CREATE VIEW Elements AS SELECT 1001 AS ElementID, "x" AS elementName, 0 AS Included')
            data=connection.serialize()
        finally:connection.close()
        self.assertFalse(self.verify(c2_bytes(db=data))['verified'])

    def test_invalid_database_values_are_not_coerced(self):
        for bad in ((b'blob-uid','x',0),(1001,'X'*501,0),(1001,'name','not-an-int')):
            rows=[(1002,'x',0),(1003,'y',0),bad]
            with self.subTest(bad=bad):self.assertFalse(self.verify(c2_bytes(db=db_bytes(rows=rows)))['verified'])

    def test_c2_members_must_be_exactly_two_same_stem_in_fixed_order(self):
        cases=[container(a_bytes()),c2_bytes()+b'garbage',
               c2_bytes(a_name=b'FIRST._A',db_name=b'SECOND.c2db'),
               c2_bytes(a_name=b'../model._A'),c2_bytes(db_name=b'model.XML'),
               container(db_bytes(),b'model.c2db')+container(a_bytes(),b'model._A')]
        for index,data in enumerate(cases):
            with self.subTest(index=index):self.assertFalse(self.verify(data)['verified'])

    def test_second_member_lengths_metadata_zlib_and_truncation_are_guarded(self):
        valid=c2_bytes();offset=len(container(a_bytes()))
        too_large=bytearray(valid);struct.pack_into('<I',too_large,offset+4,ng.MAX_BYTES)
        wrong_size=bytearray(valid);struct.pack_into('<I',wrong_size,offset,10)
        bad_zlib=valid[:offset+32]+b'x'*(len(valid)-offset-32)
        for data in (valid[:-1],bytes(too_large),bytes(wrong_size),bad_zlib):
            with self.subTest(sha=hashlib.sha256(data).hexdigest()):self.assertFalse(self.verify(data)['verified'])

    def test_changed_source_count_nodes_or_duplicate_ids_prevents_match(self):
        source=model();source['elements']=source['elements'][:2]
        self.assertFalse(self.verify(source=source)['verified'])
        source=model();source['elements'][0]['n1']=11
        self.assertFalse(self.verify(source=source)['verified'])
        source=model();source['elements'][1]['id']=1
        self.assertFalse(self.verify(source=source)['verified'])
        source=model();source['units']='in'
        self.assertFalse(self.verify(source=source)['verified'])

    def test_changed_fingerprint_between_geometry_and_name_read_is_rejected(self):
        path=self.write();guard=ng.read_geometry(path);guard['evidence']['native_sha256']='0'*64
        with patch.object(ng,'read_geometry',return_value=guard):
            self.assertFalse(nn.verify_native_names(path,model())['verified'])

    def test_sibling_database_symlink_is_rejected(self):
        a=self.write(a_bytes(),'MODEL._A');external=self.write(db_bytes(),'other.c2db')
        try:(self.root/'MODEL.c2db').symlink_to(external)
        except OSError:self.skipTest('当前账户不允许创建符号链接')
        self.assertFalse(nn.verify_native_names(a,model())['verified'])


if __name__=='__main__':
    unittest.main()
