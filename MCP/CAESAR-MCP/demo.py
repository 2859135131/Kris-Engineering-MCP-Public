"""通过真实MCP stdio客户端调用独立CAESAR服务，演示自动填写输入条件。"""

import argparse
import asyncio
import json
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent


async def run(import_native):
    params = StdioServerParameters(command=sys.executable, args=[str(ROOT / 'server.py')], cwd=str(ROOT))
    async with stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            tools = await session.list_tools()
            print(json.dumps({'mcp_tools': [t.name for t in tools.tools]}, ensure_ascii=False))
            result = await session.call_tool('caesar_create_model', {
                'source_txt': str(ROOT / 'examples' / 'demo-dn80.txt'),
                'cards': json.loads((ROOT / 'examples' / 'demo-conditions.json').read_text(encoding='utf-8')),
                'demo': True, 'import_native': import_native})
            if result.isError:
                raise RuntimeError(str(result.content))
            data = result.structuredContent or json.loads(result.content[0].text)
            (ROOT / 'latest-demo.json').write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
            print(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='DN80等温直管演示；默认只准备，指定参数才启动本机原生导入。')
    parser.add_argument('--import-native', action='store_true')
    asyncio.run(run(parser.parse_args().import_native))
