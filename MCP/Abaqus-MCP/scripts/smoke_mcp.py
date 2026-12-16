"""Exercise the real stdio MCP protocol, optionally with a read-only ODB inspection."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def payload(response):
    if response.isError:
        raise RuntimeError(str(response))
    return response.structuredContent or json.loads(next(item.text for item in response.content if item.type == "text"))


async def smoke(odb: str | None, export: bool):
    parameters = StdioServerParameters(command=sys.executable, args=["-m", "abaqus_mcp.server"], env=os.environ.copy())
    async with stdio_client(parameters) as (reader, writer):
        async with ClientSession(reader, writer) as client:
            await client.initialize()
            tools = await client.list_tools()
            names = [tool.name for tool in tools.tools]
            assert set(names) == {"abaqus_doctor", "abaqus_inspect_odb", "abaqus_export_contours",
                                  "abaqus_mesh_modal_summary",
                                  "abaqus_monitor_analysis", "abaqus_field_summary",
                                  "abaqus_list_history_outputs", "abaqus_export_history",
                                  "abaqus_export_plate_report", "abaqus_job_status", "abaqus_read_job_result"}
            print(json.dumps({"tools": names, "doctor": payload(await client.call_tool("abaqus_doctor", {}))}, indent=2))
            if odb:
                jobs = [("abaqus_inspect_odb", {"odb_path": odb})]
                if export:
                    jobs.append(("abaqus_export_contours", {"odb_path": odb, "figures": [
                        {"name": "temperature", "variable": "NT11", "frame": -1, "view": "Front", "show_state": False},
                        {"name": "mises", "variable": "S", "invariant": "Mises", "frame": -1, "view": "Iso"},
                    ]}))
                for tool_name, arguments in jobs:
                    job = payload(await client.call_tool(tool_name, arguments))
                    await wait(client, job)


async def wait(client, job):
    deadline = time.monotonic() + 900
    while time.monotonic() < deadline:
        state = payload(await client.call_tool("abaqus_job_status", {"job_id": job["job_id"], "tail_lines": 5}))
        if state["status"] in {"completed", "failed"}:
            print(json.dumps(state, indent=2))
            if state["status"] != "completed":
                raise RuntimeError("Native smoke job failed")
            break
        await asyncio.sleep(1)
    else:
        raise TimeoutError("Smoke job did not finish")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--odb", help="Authorized .odb file to inspect through the real MCP protocol")
    parser.add_argument("--export", action="store_true", help="Also export NT11 and S/Mises PNGs with native Viewer")
    args = parser.parse_args()
    asyncio.run(smoke(args.odb, args.export))
