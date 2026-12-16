"""End-to-end MCP Stdio client/server protocol handshake and tool execution test."""

import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def _run_stdio_smoke(runs_dir: Path) -> None:
    env = dict(os.environ)
    env["ANSYS_FLUENT_MCP_RUNS_DIR"] = str(runs_dir)

    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "fluent_mcp.server"],
        env=env,
    )

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            tools_res = await session.list_tools()
            tool_names = {t.name for t in tools_res.tools}
            expected = {
                "check_ansys_environment",
                "list_templates_and_presets",
                "create_cfd_case",
                "build_fluid_domain",
                "generate_mesh",
                "run_fluent_solver",
                "export_fluent_results",
                "postprocess_and_plot",
                "diagnose_cfd_case",
                "run_full_cfd_pipeline",
                "run_parameter_sweep",
                "get_job_status",
                "cancel_job",
                "list_cases",
            }
            assert expected.issubset(tool_names), f"Missing tools: {expected - tool_names}"

            res_list = await session.list_resources()
            assert len(res_list.resources) >= 1

            presets_res = await session.call_tool("list_templates_and_presets", {})
            presets_text = presets_res.content[0].text
            presets_json = json.loads(presets_text)
            assert "titan_n2_1km" in presets_json["fluid_presets"]

            case_res = await session.call_tool(
                "create_cfd_case",
                {"case_id": "stdio_smoke_case", "problem_type": "external_aero", "description": "smoke"},
            )
            case_json = json.loads(case_res.content[0].text)
            assert case_json["case_id"] == "stdio_smoke_case"
            assert (runs_dir / "stdio_smoke_case" / "manifest.json").exists()


def test_mcp_stdio_handshake(tmp_path: Path):
    asyncio.run(_run_stdio_smoke(tmp_path / "runs"))
