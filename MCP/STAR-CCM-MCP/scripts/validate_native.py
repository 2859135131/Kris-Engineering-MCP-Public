"""Opt-in real STAR validation. Input paths/results are supplied locally, never bundled."""
import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def value(response):
    if response.isError:
        raise RuntimeError(response)
    return response.structuredContent or json.loads(response.content[0].text)


async def main(args):
    env=os.environ.copy()
    command=StdioServerParameters(command=sys.executable,args=["-m","starccm_mcp.server"],env=env)
    results=[]
    async with stdio_client(command) as (reader,writer):
      async with ClientSession(reader,writer) as client:
        await client.initialize()
        async def run(tool,parameters):
            submitted=value(await client.call_tool(tool,parameters))
            job_id=submitted["job_id"]
            while True:
                state=value(await client.call_tool("starccm_job_status",{"job_id":job_id,"tail_lines":2}))
                if state["status"] not in ("queued","running","cancelling"):
                    if state["status"]!="completed": raise RuntimeError(state)
                    result=json.loads((Path(state["job_dir"])/"result.json").read_text(encoding="utf-8"))
                    results.append({"tool":tool,"job_id":job_id,"status":state["status"],"source_file_unchanged":state["source_file_unchanged"],"iteration_unchanged":result["iteration_unchanged"],"job_dir":state["job_dir"]})
                    print("VERIFIED",tool,job_id,flush=True)
                    return result
                await asyncio.sleep(3)
        inventory=await run("starccm_inspect",{"sim_path":args.sim})
        if args.reports_sim:
            await run("starccm_export_reports",{"sim_path":args.reports_sim})
        if args.repair_report and args.input:
            parameters={"sim_path":args.sim,"bindings":[{"kind":"report","target":args.repair_report,"inputs":args.input}],"dry_run":True,"only_empty":False}
            await run("starccm_repair_report_inputs",parameters)
            if args.save_copy:
                parameters["dry_run"]=False
                await run("starccm_repair_report_inputs",parameters)
    Path(args.record).write_text(json.dumps(results,indent=2),encoding="utf-8")


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--sim",required=True)
    parser.add_argument("--reports-sim")
    parser.add_argument("--repair-report")
    parser.add_argument("--input",action="append")
    parser.add_argument("--save-copy",action="store_true")
    parser.add_argument("--record",required=True)
    asyncio.run(main(parser.parse_args()))
