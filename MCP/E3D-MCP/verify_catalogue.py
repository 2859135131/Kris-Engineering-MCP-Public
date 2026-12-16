"""验证高级目录工具与管路边界场景；所有建模调用都采用不保存的预演模式。"""
import asyncio
import json
import sys
from pathlib import Path
from uuid import uuid4

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent


async def main():
    evidence = []
    async with stdio_client(StdioServerParameters(command=sys.executable, args=[str(ROOT / "server.py")])) as (r,w), ClientSession(r,w) as s:
        await s.initialize()
        async def call(tool, args, error=False):
            result=await s.call_tool(tool,args)
            msg="\n".join(c.text for c in result.content if c.type=="text")
            assert bool(result.isError) == error, msg
            return msg if error else result.structuredContent
        def name(): return "MCP-CAT-"+uuid4().hex[:8].upper()
        branch={"start_mm":[0,0,0],"end_mm":[6000,0,0],"head_direction":"E","tail_direction":"W","head_dn":100,"tail_dn":100,
                "components":[{"element_type":"WELD","catalogue_item":"/A3B/100WELFFWW","position_mm":[2500,0,0]}]}
        n=name()
        model=await call("e3d_create_catalogue_assembly",{"name":n,"branches":[branch],"dry_run":True})
        assert model["datacon_passed"] and model["branches"][0]["components"][0]["type"] == "WELD"
        await call("e3d_read_pipe",{"name":n},error=True)
        evidence.append({"case":"catalogue_weld_and_rollback","model":model})
        for kind,item in [("VALV","/A3B/100WELFFWW"),("WELD","/A3B/NOT_REAL")]:
            await call("e3d_create_catalogue_assembly",{"name":name(),"branches":[branch|{"components":[{"element_type":kind,"catalogue_item":item}]}],"dry_run":True},error=True)
        evidence.append({"case":"reject_invalid_gtype_and_nonexistent_catalogue"})
        for pair in [(80,100),(150,100),(100,150)]:
            n=name()
            m=await call("e3d_create_reducer",{"name":n,"start_mm":[9000,0,0],"fitting_mm":[6000,0,0],"end_mm":[3000,0,0],"start_dn":pair[0],"end_dn":pair[1],"dry_run":True})
            assert m["datacon_passed"] and (m["branches"][0]["head_dn"],m["branches"][0]["tail_dn"])==pair
            evidence.append({"case":f"reducer_{pair}","model":m})
        m=await call("e3d_create_closure",{"name":name(),"start_mm":[0,0,0],"fitting_face_mm":[0,3000,0],"dn":15,"dry_run":True})
        assert m["datacon_passed"]
        evidence.append({"case":"closure_dn15","model":m})
        m=await call("e3d_create_elbow_route",{"name":name(),"points_mm":[[0,0,5000],[0,0,2000],[0,-3000,2000]],"dn":100,"dry_run":True})
        assert m["datacon_passed"]
        evidence.append({"case":"vertical_negative_axis_elbow","model":m})
        listing=await s.list_tools()
        (ROOT / "tools.json").write_text(json.dumps([t.model_dump(mode="json",exclude_none=True) for t in listing.tools],ensure_ascii=False,indent=2),encoding="utf-8")
    (ROOT / "verification-catalogue.json").write_text(json.dumps(evidence,ensure_ascii=False,indent=2),encoding="utf-8")
    print(f"{len(evidence)} additional scenarios passed")


if __name__=="__main__":
    asyncio.run(main())
