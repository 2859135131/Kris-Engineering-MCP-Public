"""真实 MCP 验收：同一公开案例的 PDF/TXT 直接建卡与原生导入，不启动应力求解。"""

import argparse
import asyncio
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent


async def verify(pdf, txt, task_name):
    folder = ROOT/'runs'/'document-input'/datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    folder.mkdir(parents=True)
    records = []
    source_hashes = {str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in (pdf,txt)}
    params=StdioServerParameters(command=str(ROOT/'.venv/Scripts/python.exe'),args=[str(ROOT/'server.py')],cwd=str(ROOT))
    with (folder/'server.log').open('w',encoding='utf-8') as log:
        async with stdio_client(params,errlog=log) as (reader,writer):
            async with ClientSession(reader,writer,read_timeout_seconds=timedelta(seconds=120)) as session:
                await session.initialize()
                tools={t.name for t in (await session.list_tools()).tools}
                assert {'caesar_create_from_document','caesar_inspect_document'}<=tools

                async def call(label,name,args):
                    response=await session.call_tool(name,args)
                    text='\n'.join(c.text for c in response.content if c.type=='text')
                    data=response.structuredContent
                    if data is None:
                        try:data=json.loads(text)
                        except json.JSONDecodeError:data={'error_text':text}
                    record={'label':label,'tool':name,'arguments':args,'is_error':bool(response.isError),'response':data}
                    (folder/(label+'.json')).write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf-8')
                    records.append({k:record[k] for k in ('label','tool','is_error')})
                    assert not response.isError,text[:1000]
                    print(json.dumps({'label':label,'status':data.get('status'),'ready_for_model':data.get('ready_for_model')}),flush=True)
                    return data

                inspected=await call('01-inspect-pdf','caesar_inspect_document',{'path':str(pdf)})
                assert inspected['ready_for_model'] and len(inspected['elements'])==20
                created=[]
                for label,source in [('02-create-pdf',pdf),('03-create-txt',txt)]:
                    result=await call(label,'caesar_create_from_document',{'path':str(source),'task_name':task_name,'import_native':True})
                    assert result['status']=='native_model_created',result
                    assert result['native_import']['native_geometry_verified'] is True
                    assert result['native_import']['native_rigids_verified'] is True
                    created.append(result)
                blocked=await call('04-analysis-gate','caesar_run_analysis',{'job':created[-1]['job']})
                assert blocked['status']=='document_analysis_requires_review'
                created[-1]['report']=blocked['report']
                await call('05-read-cards','caesar_read_input_modules',{'job':created[-1]['job'],'element_id':13})
    models=[json.loads((Path(x['job'])/'cards.json').read_text(encoding='utf-8')) for x in created]
    def effective(payload):
        m=payload['source_model']
        keys=('id','n1','n2','dx','dy','dz','kind','diameter_mm','thickness_mm','weight_kg','rigid_type','bend_radius_mm','bend_angle_deg','bend_intermediate_nodes','second_diameter_mm','second_thickness_mm')
        return {'nodes':m['nodes'],'elements':[{k:e[k] for k in keys if k in e} for e in m['elements']],
                'conditions':{k:v['cards'] for k,v in payload['conditions'].items()},
                'restraints':[{k:v for k,v in r.items() if k not in ('provenance','evidence')} for r in m['restraints']],
                'forces':[{k:v for k,v in r.items() if k not in ('provenance','evidence')} for r in m['forces']]}
    assert effective(models[0])==effective(models[1]),'PDF与TXT生成的有效卡片或几何不一致'
    assert all(hashlib.sha256(Path(p).read_bytes()).hexdigest()==h for p,h in source_hashes.items())
    summary={'tool_count':len(tools),'calls':records,'sources':source_hashes,'jobs':[x['job'] for x in created],
             'report':created[-1]['report'],'pdf_txt_effective_input_equal':True,'source_files_unchanged':True,
             'analysis_complete':False,'new_stress_results_created':False}
    (folder/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    (ROOT/'runs/latest-document-input.json').write_text(json.dumps({'summary':str(folder/'summary.json'),**summary},ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'summary':str(folder/'summary.json'),'report':summary['report'],'pdf_txt_equal':True}),flush=True)


if __name__=='__main__':
    args=argparse.ArgumentParser()
    args.add_argument('--pdf',type=Path,required=True)
    args.add_argument('--txt',type=Path,required=True)
    args.add_argument('--task',default='public-rkr-document')
    ns=args.parse_args()
    asyncio.run(verify(ns.pdf.resolve(strict=True),ns.txt.resolve(strict=True),ns.task))
