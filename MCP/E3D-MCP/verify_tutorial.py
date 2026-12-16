"""只读核对练习8参考副本：数量、全局坐标、目录引用和组内连接，不创建演示模型。"""

import asyncio
import json
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import e3d
import tutorial_exercise8 as tutorial


async def verify():
    async with stdio_client(StdioServerParameters(command=sys.executable, args=[str(e3d.ROOT / 'server.py')])) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            result = await session.call_tool('e3d_read_tutorial_exercise8', {})
            if result.isError:
                raise e3d.E3DError(str(result.content))
            copied = result.structuredContent or json.loads(result.content[0].text)
            listing = await session.call_tool('e3d_list_models', {})
            if listing.isError:
                raise e3d.E3DError(str(listing.content))
            saved = listing.structuredContent or json.loads(listing.content[0].text)
            assert {m['pipe'] for m in copied['models']} <= set(saved['pipes'])

    if copied['boundary_interfaces']:
        # 修复版按接口和原生检查验收，初始副本的逐件相等条件不再适用。
        branches = {branch['name']: branch for model in copied['models'] for branch in model['branches']}
        interfaces = copied['boundary_interfaces']
        assert len(interfaces) == 13 and copied['boundary_datacon_passed']
        assert all(model['datacon_passed'] and not model['diagnostics'] for model in copied['models'])
        for nozzle in interfaces:
            branch = branches[nozzle['cref']]
            side = 'h' if branch['href'] == nozzle['name'] else 't'
            assert branch[side + 'ref'] == nozzle['name']
            assert branch[side + 'position'] == nozzle['pposition']
            assert branch[side + 'bore'] == nozzle['ppbore']
            assert branch[side + 'connect'] == nozzle['ppconnect']
        output = e3d.ROOT.parent / 'output' / 'tutorial'
        output.mkdir(parents=True, exist_ok=True)
        audit = {
            'mode': 'repaired_reference_model',
            'pipe_count': len(copied['models']),
            'branch_count': len(branches),
            'component_count': sum(m['component_count'] for m in copied['models']),
            'boundary_interfaces_checked': len(interfaces),
            'datacon_all_passed': True,
            'pdf_reproduction_verified': False,
        }
        (output / 'model-result.json').write_text(json.dumps(copied, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        (output / 'repair-audit.json').write_text(json.dumps(audit, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print(json.dumps(audit))
        return

    # 相同查询读取源模型；这一会话没有 COPY、SAVEWORK 或删除操作。
    body = tutorial.read_commands().replace('/MCP-EX8-', '/').replace(
        "owner.name neq '/MCP-SANDBOX'", "owner.name neq '/ZONE-PIPING-AREA01'"
    )
    raw, log = e3d.run(body)
    originals = tutorial.parse(raw, log)
    for model in originals['models']:
        model['pipe'] = model['source']
    pairs = list(zip(originals['models'], copied['models'], strict=True))
    mapping = {}
    for original, new in pairs:
        for a, b in zip(original['elements'], new['elements'], strict=True):
            assert a['type'] == b['type']
            mapping[a['ref']] = b['name']
            if a['name'] != 'unset':
                mapping[a['name']] = b['name']

    fields_checked = 0
    connections_checked = 0
    for original, new in pairs:
        assert original['source'] == new['source']
        assert original['component_types'] == new['component_types']
        for key in ('branches', 'components'):
            for a, b in zip(original[key], new[key], strict=True):
                assert a.keys() == b.keys()
                for field, value in a.items():
                    if field in ('name', 'ref'):
                        continue
                    expected = value
                    if field in ('href', 'tref'):
                        expected = mapping.get(value, 'Nulref')
                        connections_checked += 1
                    assert b[field] == expected, (new['pipe'], b['name'], field, expected, b[field])
                    fields_checked += 1

    output = e3d.ROOT.parent / 'output' / 'tutorial'
    output.mkdir(parents=True, exist_ok=True)
    (output / 'model-result.json').write_text(json.dumps(copied, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    (output / 'source-result.json').write_text(json.dumps(originals, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    audit = {
        'mode': 'read_only_reference_copy_verification',
        'pipe_count': len(pairs),
        'branch_count': sum(m['branch_count'] for m in copied['models']),
        'component_count': sum(m['component_count'] for m in copied['models']),
        'fields_matched': fields_checked,
        'branch_references_checked': connections_checked,
        'reference_copy_matched': True,
        'pdf_reproduction_verified': False,
        'datacon_all_passed': all(m['datacon_passed'] for m in copied['models']),
    }
    (output / 'audit.json').write_text(json.dumps(audit, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(audit, ensure_ascii=False))


if __name__ == '__main__':
    asyncio.run(verify())
