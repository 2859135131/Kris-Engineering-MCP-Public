"""执行 MCP 端到端检查，在 APS 测试区保存一条名称唯一的管线。"""

import argparse
import asyncio
import json
import sys
from pathlib import Path
from uuid import uuid4

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def smoke(name: str) -> None:
    params = StdioServerParameters(command=sys.executable, args=[str(Path(__file__).with_name("server.py"))])
    async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as session:
        await session.initialize()
        listed = await session.list_tools()
        assert {"e3d_capabilities", "e3d_create_straight_pipe", "e3d_read_pipe"} <= {item.name for item in listed.tools}

        async def tool(command: str, args: dict, error: str | None = None) -> dict:
            result = await session.call_tool(command, args)
            message = "\n".join(block.text for block in result.content if block.type == "text")
            if error:
                assert result.isError and error in message, message
                return {}
            assert not result.isError and result.structuredContent, message
            return result.structuredContent

        capability = await tool("e3d_capabilities", {})
        assert capability["mon_found"]
        preview = f"MCP-DRY-{uuid4().hex[:8].upper()}"
        created = "e3d_create_straight_pipe"
        read = "e3d_read_pipe"
        staged = await tool(created, {"name": preview, "start_mm": [-1000, 0, 0], "end_mm": [-2250, 0, 0], "dn": 50, "dry_run": True})
        assert (staged["status"], staged["tube_length_mm"], staged["head_direction"]) == ("preview_not_saved", 1250, "W")
        await tool(read, {"name": preview}, error="Undefined name")

        args = {"name": name, "start_mm": [1000, 2000, 3000], "end_mm": [4000, 2000, 3000], "dn": 100}
        await tool(created, args | {"end_mm": [4000, 2100, 3000]}, error="axis-aligned")
        result = await tool(created, args)
        assert (result["status"], result["tube_length_mm"], result["tube_spec_item"]) == ("created_and_read_back", 3000, "/A3B/PA100")
        await tool(created, args, error="already exists")
        persisted = await tool(read, {"name": name})
        branch = persisted["branches"][0]
        assert (persisted["pipe_ref"], branch["ref"], branch["end_mm"]) == (result["pipe_ref"], result["branch_ref"], args["end_mm"])
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", default=f"MCP-DEMO-{uuid4().hex[:8].upper()}")
    asyncio.run(smoke(parser.parse_args().name))
