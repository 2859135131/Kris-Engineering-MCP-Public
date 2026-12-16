"""在本机 E3D 中验收各 MCP 工具，验证预演、错误回滚和保存后读回。"""
import asyncio
import json
import sys
from pathlib import Path
from uuid import uuid4

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent


async def main():
    token = uuid4().hex[:6].upper()
    evidence = {"run": token, "passed": [], "failed": [], "saved_models": []}
    p, m, end, side = [3000, 3000, 3000], [6000, 3000, 3000], [9000, 3000, 3000], [6000, 6000, 3000]
    common = {"start_mm": p, "fitting_mm": m, "end_mm": end, "dn": 100}
    cases = [
        ("straight_pipe", {"start_mm": p, "end_mm": end, "dn": 100}, []),
        ("elbow_route", {"points_mm": [p, m, side, [6000,6000,6000]], "dn": 100}, ["ELBO", "ELBO"]),
        ("bend_route", {"points_mm": [p,m,side], "dn": 100, "radius_mm": 350}, ["BEND"]),
        ("tee", {"start_mm": p, "center_mm": m, "end_mm": end, "outlet_end_mm": side, "dn": 100}, ["TEE"]),
        ("olet", {"start_mm": p, "center_mm": m, "end_mm": end, "outlet_end_mm": side}, ["OLET"]),
        ("cross", {"start_mm": p, "center_mm": m, "end_mm": end, "outlet1_end_mm": side, "outlet2_end_mm": [6000,0,3000]}, ["CROS"]),
        ("reducer", {k:v for k,v in common.items() if k != "dn"} | {"start_dn": 100,"end_dn":80}, ["REDU"]),
        ("flanged_joint", common, ["FLAN", "GASK", "FLAN"]),
        ("valve", common, ["FLAN", "GASK", "VALV", "GASK", "FLAN"]),
        ("filter", common, ["FLAN", "GASK", "FILT", "GASK", "FLAN"]),
        ("instrument", common, ["FLAN", "GASK", "INST", "GASK", "FLAN"]),
        ("piping_component", common, ["FLAN", "GASK", "PCOM", "GASK", "FLAN"]),
        ("weld", common, ["WELD"]),
        ("coupling", common | {"dn":50}, ["COUP"]),
        ("fixed_tube", common | {"dn":50}, ["FTUB"]),
        ("support_attachment", common, ["ATTA"]),
        ("cap", {"start_mm": p, "fitting_face_mm": m, "dn":100}, ["CAP"]),
        ("blind_flange", {"start_mm":p,"fitting_face_mm":m,"dn":100}, ["FLAN","GASK","FBLI"]),
        ("closure", {"start_mm":p,"fitting_face_mm":m,"dn":20}, ["COUP","CLOS"]),
        ("pipe_assembly", {"points_mm": [p,m,side],"dn":100,"fittings":[{"kind":"valve","leg_index":0,"position_mm":[4500,3000,3000]},{"kind":"weld","leg_index":1,"position_mm":[6000,4500,3000]}]}, ["FLAN","GASK","VALV","GASK","FLAN","ELBO","WELD"]),
    ]
    params = StdioServerParameters(command=sys.executable, args=[str(ROOT / "server.py")])
    async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as session:
        await session.initialize()
        tools = await session.list_tools()
        evidence["tools"] = [t.model_dump(mode="json", exclude_none=True) for t in tools.tools]
        async def call(tool, args, expect_error=False):
            result = await session.call_tool(tool, args)
            text = "\n".join(c.text for c in result.content if c.type == "text")
            if expect_error:
                assert result.isError, text
                return text
            assert not result.isError, text
            assert result.structuredContent, text
            return result.structuredContent

        await call("e3d_capabilities", {})
        catalogue = await call("e3d_list_catalogue", {})
        evidence["catalogue_counts"] = catalogue["counts_by_native_type"]
        page = await call("e3d_list_catalogue", {"element_type":"VALV","limit":5})
        assert len(page["items"]) == 5
        for index, (kind, args, expected) in enumerate(cases):
            name = f"MCP-V{token}-{index:02}"
            try:
                created = await call("e3d_create_" + kind, args | {"name": name})
                saved = await call("e3d_read_pipe", {"name": name})
                assert created["pipe_ref"] == saved["pipe_ref"]
                actual = [part["type"] for b in saved["branches"] for part in b["components"]]
                assert actual == expected, (actual, expected)
                assert saved["datacon_passed"], saved
                if kind in ("tee", "olet", "cross"):
                    assert len(saved["branches"]) == (3 if kind == "cross" else 2)
                    assert all(b["head_connection"].endswith("-C01") for b in saved["branches"][1:])
                evidence["passed"].append(kind)
                evidence["saved_models"].append(saved)
                print("PASS", kind, name, flush=True)
            except Exception as exc:
                evidence["failed"].append({"case":kind,"error":str(exc)})
                print("FAIL",kind,str(exc),flush=True)

        # 将以下模板改为 DN50 进行预演，并检查模型没有写入项目数据库。
        for index,(kind,args,_) in enumerate(cases):
            if args.get("dn") != 100:
                continue
            if kind == "straight_pipe":
                continue
            name=f"MCP-D{token}-{index:02}"
            try:
                result=await call("e3d_create_"+kind,args|{"name":name,"dn":50,"dry_run":True})
                assert result["status"] == "preview_not_saved"
                await call("e3d_read_pipe",{"name":name},expect_error=True)
                evidence["passed"].append(kind+"_dn50_preview")
            except Exception as exc:
                evidence["failed"].append({"case":kind+"_dn50_preview","error":str(exc)})
                print("FAIL",kind+"_dn50_preview",str(exc),flush=True)

        invalid = f"MCP-E{token}"
        message = await call("e3d_create_pipe_assembly",{"name":invalid,"points_mm":[p,end],"dn":100,"fittings":[{"kind":"valve","leg_index":0,"position_mm":[8900,3000,3000]}]},expect_error=True)
        assert "Consistency" in message, message
        await call("e3d_read_pipe",{"name":invalid},expect_error=True)
        await call("e3d_create_straight_pipe",{"name":"MCP-BAD\nSAVEWORK","start_mm":p,"end_mm":end,"dn":100},expect_error=True)
        await call("e3d_create_straight_pipe",{"name":evidence["saved_models"][0]["pipe"],"start_mm":p,"end_mm":end,"dn":100},expect_error=True)
        checked=await call("e3d_check_model",{"name":evidence["saved_models"][0]["pipe"]})
        assert checked["datacon_passed"]
        listing = await call("e3d_list_models",{})
        assert all(m["pipe"] in listing["pipes"] for m in evidence["saved_models"]), listing
        evidence["passed"].extend(["rollback_on_datacon_failure","reject_command_injection","reject_duplicate","check_model","list_models","list_catalogue","capabilities"])
    path=ROOT/"verification.json"
    path.write_text(json.dumps(evidence,ensure_ascii=False,indent=2),encoding="utf-8")
    print(f"{len(evidence['passed'])} passed, {len(evidence['failed'])} failed. Evidence: {path}",flush=True)
    if evidence["failed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
