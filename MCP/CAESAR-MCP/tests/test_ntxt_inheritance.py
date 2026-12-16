"""原生差量回显的空白/显式0边界；不启动CAESAR。"""
import json
from pathlib import Path
import tempfile
import unittest
from network_report import read_network_echo

def row(tag,values):
    return tag.ljust(9)+''.join(' '*10 if v is None else f'{v:10.4f}' for v in values)

class NtxtInheritanceTests(unittest.TestCase):
    def test_dimension_temperature_pressure_inherit_but_delta_does_not(self):
        text='VERS      11.00000\nUN06     in.       F                   ENGLISH\n'
        text+=row('ELMT',[10,20,10,None,None,4.5,.237,None])+'\n'
        text+=row('EL03',[100,None,None,50,None,None,None,None])+'\n'
        text+=row('ELMT',[20,30,None,5,None,None,None,None])+'\n'
        text+=row('EL03',[None,None,None,0,None,None,None,None])+'\n'
        payload={'source_model':{'elements':[]},'conditions':{}}
        for i,(n1,n2,dx,dy,pressure) in enumerate([(10,20,254,0,50),(20,30,0,127,0)],1):
            payload['source_model']['elements'].append({'id':i,'pipe':'P','branch':str(i),'n1':n1,'n2':n2,
                'dx':dx,'dy':dy,'dz':0,'diameter_mm':114.3,'thickness_mm':6.0198})
            payload['conditions'][str(i)]={'cards':{'temperature_c':(100-32)/1.8,'pressure_mpa':pressure/145.03773773}}
        with tempfile.TemporaryDirectory() as temp:
            p=Path(temp)/'MODEL.NTXT';p.write_text(text)
            result=read_network_echo(p,payload)
            self.assertTrue(result['mapped_fields_match'],result['checks'])
            p.write_text(text.replace(row('ELMT',[10,20,10,None,None,4.5,.237,None]),row('ELMT',[10,20,10,None,None,None,.237,None])))
            with self.assertRaisesRegex(ValueError,'首值缺失'):read_network_echo(p,payload)
