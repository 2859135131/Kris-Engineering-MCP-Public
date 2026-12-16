"""通过 MCP 验证目录中的 DN80/DN150 直管、缺失规格拒绝和可变截面 TXT 导出。"""
import asyncio
import json
import sys
from pathlib import Path
from uuid import uuid4

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from verify_export import check_file

ROOT=Path(__file__).resolve().parent


async def main():
    evidence=[]
    params=StdioServerParameters(command=sys.executable,args=[str(ROOT/'server.py')])
    async with stdio_client(params) as (r,w),ClientSession(r,w) as session:
        await session.initialize()
        for dn,od,wall in [(80,88.9,4.0),(150,168.3,7.0)]:
            name=f'MCP-SIZE-{dn}-{uuid4().hex[:6].upper()}'
            args={'name':name,'start_mm':[-1000,2000,5000],'end_mm':[-1000,2000,7500],'dn':dn}
            created=await session.call_tool('e3d_create_straight_pipe',args)
            assert not created.isError,created
            model=created.structuredContent
            assert model['head_bore_mm']==dn and model['tube_length_mm']==2500
            # 所有数值仅供尺寸参数传递验收，不作为工程选型值。
            sections=[{'nominal_bore_mm':dn,'outside_diameter_mm':od,'wall_thickness_mm':wall}]
            result=await session.call_tool('e3d_export_caesar_txt',{'name':name,'sections':sections})
            assert not result.isError,result
            output=result.structuredContent
            _,rows=check_file(output)
            assert len(rows)==1 and rows[0][3:8]==[0,2500,0,od,wall]
            evidence.append({'dn':dn,'model':model,'export':output,'section_input_is_demo_only':True})
            print('PASS DN',dn,flush=True)
        name='MCP-SIZE-INVALID-'+uuid4().hex[:6].upper()
        invalid=await session.call_tool('e3d_create_straight_pipe',{'name':name,'start_mm':[0,0,0],'end_mm':[2500,0,0],'dn':123})
        assert invalid.isError,invalid
        missing=await session.call_tool('e3d_read_pipe',{'name':name})
        assert missing.isError,missing
    (ROOT/'verification-sizes.json').write_text(json.dumps(evidence,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print('DN80/DN150 create, readback and export passed; unsupported DN123 rejected without saving.',flush=True)


if __name__=='__main__':
    asyncio.run(main())
