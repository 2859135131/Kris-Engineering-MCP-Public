"""验收 TXT 固定列宽、单位映射、分支拓扑和错误拦截；不运行应力计算。"""
import asyncio
import json
import math
import sys
from collections import Counter
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import caesar_export
import e3d

ROOT = Path(__file__).resolve().parent
# 只用于交换格式验收的示例截面，不代表 APS 项目的实际壁厚或工程选型。
SECTIONS = [{"nominal_bore_mm":dn,"outside_diameter_mm":od,"wall_thickness_mm":t} for dn,od,t in [(100,114.3,6),(80,88.9,5),(50,60.3,4),(20,26.9,2.5)]]


def check_file(result):
    raw = Path(result["matrix_txt"]).read_bytes()
    lines = raw.decode("ascii").splitlines()
    assert len(lines) == result["element_count"]
    parsed = [[float(row[i:i+13]) for i in range(0,len(row),13)] for row in lines]
    assert all(len(row)==156 for row in lines)
    assert all(len(row)==12 for row in parsed)
    payload = json.loads(Path(result["manifest_json"]).read_text(encoding="utf-8"))
    nodes = {n["node"]:n for n in payload["model"]["nodes"]}
    for row in parsed:
        source,target = (nodes[int(n)] for n in row[1:3])
        delta = [b-a for a,b in zip(source["caesar_xyz_mm"],target["caesar_xyz_mm"])]
        assert all(math.isclose(a,b,rel_tol=1e-6,abs_tol=1e-5) for a,b in zip(delta,row[3:6]))
        assert row[6]>0 and 0<row[7]<row[6]/2 and row[8]==0
    # 独立按 TXT 中的节点增量重建连通图，检查每个单元与输出坐标一致且只有一个连通分量。
    graph = {}
    for row in parsed:
        a,b=int(row[1]),int(row[2])
        graph.setdefault(a,[]).append((b,row[3:6]))
        graph.setdefault(b,[]).append((a,[-v for v in row[3:6]]))
    origin=next(iter(graph))
    reconstructed={origin:[0,0,0]}
    queue=[origin]
    while queue:
        a=queue.pop()
        for b,delta in graph[a]:
            position=[x+y for x,y in zip(reconstructed[a],delta)]
            if b in reconstructed:
                assert math.dist(position,reconstructed[b])<0.01
            else:
                reconstructed[b]=position
                queue.append(b)
    assert len(reconstructed)==len(graph), 'TXT contains disconnected nodes'
    origin_position=nodes[origin]['caesar_xyz_mm']
    for node_id,position in reconstructed.items():
        expected=[a-b for a,b in zip(nodes[node_id]['caesar_xyz_mm'],origin_position)]
        assert math.dist(expected,position)<0.01
    for n in nodes.values():
        e,north,u=n['e3d_enu_mm']
        assert n['caesar_xyz_mm']==[e,u,-north]
    assert not result["ready_for_stress_analysis"] and not result["caesar_import_verified"]
    return payload, parsed


async def main():
    models=json.loads((ROOT/'verification.json').read_text(encoding='utf-8'))['saved_models']
    evidence=[]
    async with stdio_client(StdioServerParameters(command=sys.executable,args=[str(ROOT/'server.py')])) as (r,w),ClientSession(r,w) as session:
        await session.initialize()
        listed=await session.list_tools()
        assert len(listed.tools)==27
        for model in models:
            result=await session.call_tool('e3d_export_caesar_txt',{'name':model['pipe'],'sections':SECTIONS})
            assert not result.isError, result
            output=result.structuredContent
            payload,rows=check_file(output)
            count=Counter(n for row in rows for n in row[1:3])
            kinds={p['type'] for b in model['branches'] for p in b['components']}
            if kinds & {'TEE','OLET','CROS'}:
                assert max(count.values()) >= (4 if 'CROS' in kinds else 3),count
            if kinds & {'ELBO','BEND'}:
                assert any(row[9]==1 and row[10]>0 for row in rows)
            if kinds & caesar_export.RIGIDS:
                assert payload['model']['mapping_notes']
            evidence.append(output)
            print('PASS',model['pipe'],len(rows),flush=True)
        for sections in ([],[SECTIONS[0]], [SECTIONS[0]|{'wall_thickness_mm':100}], [SECTIONS[0],SECTIONS[0]]):
            result=await session.call_tool('e3d_export_caesar_txt',{'name':models[6]['pipe'],'sections':sections})
            assert result.isError
        (ROOT/'tools.json').write_text(json.dumps([t.model_dump(mode='json',exclude_none=True) for t in listed.tools],ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    (ROOT/'verification-export.json').write_text(json.dumps({'section_values_are_demo_only':True,'passed_models':evidence,'negative_checks':4,'caesar_import_verified':False},ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    example=ROOT/'examples'/'caesar'
    example.mkdir(parents=True,exist_ok=True)
    (example/'straight-demo.txt').write_bytes(Path(evidence[0]['matrix_txt']).read_bytes())
    print('20 real model exports, independent TXT topology reconstruction and 4 rejection cases passed; CAESAR import not tested.',flush=True)


if __name__=='__main__':
    asyncio.run(main())
