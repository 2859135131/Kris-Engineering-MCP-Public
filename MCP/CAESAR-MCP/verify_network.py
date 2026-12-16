"""通过真实stdio协议验收练习8整组；默认不启动原生程序。"""

import argparse
import asyncio
from datetime import timedelta
import hashlib
import json
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent


async def verify(args):
    params = StdioServerParameters(command=sys.executable, args=[str(ROOT/'server.py')], cwd=str(ROOT))
    runs = ROOT/'runs'
    runs.mkdir(exist_ok=True)
    with (runs/'network-mcp.log').open('a', encoding='utf-8') as log:
        async with stdio_client(params, errlog=log) as (reader, writer):
            async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=90)) as session:
                await session.initialize()

                async def call(name, arguments):
                    result = await session.call_tool(name, arguments)
                    if result.isError:
                        raise RuntimeError(str(result.content)[:1000])
                    return result.structuredContent or json.loads('\n'.join(c.text for c in result.content if c.type=='text'))

                tools = {t.name for t in (await session.list_tools()).tools}
                assert len(tools)==28, tools
                inspected = await call('caesar_inspect_upstream', {'source':args.source})
                assert inspected['statistics']['pipes']==10 and inspected['statistics']['branches']==27
                assert inspected['statistics']['components']==275
                if args.run_analysis:
                    result = await call('caesar_run_pipeline', {'source':args.source, 'run_analysis':True})
                else:
                    result = await call('caesar_prepare_network', {'source':args.source, 'import_native':args.native_import})
                    result['results'] = await call('caesar_collect_network_results', {'job':result['job']})
                    result['report'] = result['results']['report']
                job = Path(result['job'])
                payload = json.loads((job/'cards.json').read_text(encoding='utf-8'))
                model = payload['source_model']
                assert len(model['elements'])==329 and len(model['nodes'])==330
                assert len(model['connected_components'])==6
                assert len(payload['conditions'])==27
                assert all(p['cards']['temperature_c']==50 and p['cards']['pressure_mpa']==0 for p in payload['conditions'].values())
                assert all(p['provenance']['pressure_mpa']['source']=='e3d_upstream' for p in payload['conditions'].values())
                assert all(r['assumed'] for r in payload['restraints'])
                report = Path(result['report'])
                index = json.loads((report.parent/'索引.json').read_text(encoding='utf-8'))
                assert len(index['models'])==10
                assert all(Path(item['report']).is_file() for item in index['models'])
                assert 'zoomreset' in report.read_text(encoding='utf-8')
                if args.native_import:
                    assert result['native_import']['status']=='native_model_created', result['native_import']
                    assert result['native_import']['native_geometry_verified'] is True, result['native_import']
                    assert result['results']['native_geometry']['verified'] is True, result['results']['native_geometry']
                    assert (job/'model.C2').stat().st_size>32
                assert result['results']['ready_for_engineering_use'] is False
                # 未配置求解后端时，整组任务必须明确保持未分析。
                if args.run_analysis and result['analysis_process']['status']=='native_solver_not_configured':
                    assert result['results']['analysis'] is None
                    assert result['analysis_complete'] is False
                result['verification'] = {'stdio':True, 'tools':len(tools), 'elements':329, 'nodes':330,
                    'connected_components':6, 'per_pipe_reports':10, 'cii_sha256':hashlib.sha256((job/'model.cii').read_bytes()).hexdigest()}
                (ROOT/'latest-network.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
                (runs/'network-verification.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
                print(json.dumps({'success':True,'job':str(job),'report':str(report),
                    'native_import':result.get('native_import',{}).get('status'),
                    'analysis_status':result.get('analysis_process',{}).get('status'),
                    'analysis_complete':result['results']['analysis_complete'], 'verification':result['verification']},ensure_ascii=False))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description='练习8整组MCP验收')
    parser.add_argument('--source',required=True,help='练习8完整交换JSON或原始报告目录')
    parser.add_argument('--native-import',action='store_true',help='实际调用Iecho并验证C2')
    parser.add_argument('--run-analysis',action='store_true',help='同时请求已配置的原生后端')
    arguments=parser.parse_args()
    if arguments.run_analysis and not arguments.native_import:
        parser.error('--run-analysis需要同时指定--native-import。')
    asyncio.run(verify(arguments))
