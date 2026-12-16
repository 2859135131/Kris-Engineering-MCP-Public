"""Exercise the actual stdio protocol, not direct Python tool calls."""
import asyncio
import sys
from pathlib import Path
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main():
    command = StdioServerParameters(command=sys.executable, args=["-m", "starccm_mcp.server"],
                                   env={"PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")})
    async with stdio_client(command) as (reader, writer):
        async with ClientSession(reader, writer) as client:
            await client.initialize()
            response = await client.list_tools()
            names = {tool.name for tool in response.tools}
            required = {"starccm_doctor", "starccm_export_reports", "starccm_inspect",
                        "starccm_repair_report_inputs", "starccm_export_section_scene",
                        "starccm_job_status", "starccm_cancel_job", "starccm_read_job_result",
                        "starccm_tool_contract", "starccm_export_streamline_scene",
                        "starccm_inspect_solution_history", "starccm_export_history_scenes",
                        "starccm_export_recorded_sections", "starccm_analyze_monitor_csv"}
            assert required <= names, names
            history_tool = next(tool for tool in response.tools if tool.name == "starccm_export_history_scenes")
            history_schema = history_tool.inputSchema["$defs"]["HistorySceneExport"]
            assert history_schema["additionalProperties"] is False
            assert {"history_path", "scenes", "state_names"} <= set(history_schema["required"])
            recorded_tool = next(tool for tool in response.tools if tool.name == "starccm_export_recorded_sections")
            recorded_schema = recorded_tool.inputSchema["$defs"]["RecordedSectionsExport"]
            assert recorded_schema["additionalProperties"] is False
            assert recorded_schema["properties"]["times_s"]["maxItems"] == 16
            assert recorded_schema["properties"]["sections"]["maxItems"] == 8
            streamline_tool = next(tool for tool in response.tools if tool.name == "starccm_export_streamline_scene")
            seed_bounds_schema = streamline_tool.inputSchema["$defs"]["StreamlineScene"]["properties"]["seed_bounds_m"]
            assert any(variant.get("minItems") == variant.get("maxItems") == 6
                       for variant in seed_bounds_schema["anyOf"]), seed_bounds_schema
            explicit_schema = streamline_tool.inputSchema["$defs"]["StreamlineScene"]["properties"]["seed_points_m"]
            assert any(variant.get("minItems") == 1 and variant.get("maxItems") == 4096
                       for variant in explicit_schema["anyOf"]), explicit_schema
            context_schema = streamline_tool.inputSchema["$defs"]["StreamlineScene"]["properties"]["export_geometry_context"]
            assert context_schema["type"] == "boolean" and context_schema["default"] is False, context_schema
            display_clip_schema = streamline_tool.inputSchema["$defs"]["StreamlineDisplayClip"]
            assert set(display_clip_schema["properties"]) == {"normal", "origin_m", "minimum_m", "maximum_m"}, display_clip_schema
            assert display_clip_schema["additionalProperties"] is False
            assert set(display_clip_schema["required"]) == {"normal", "minimum_m", "maximum_m"}
            wall_schema = streamline_tool.inputSchema["$defs"]["WallHeatTransfer"]
            assert set(wall_schema["properties"]) == {"bulk_section_z_m", "h_range", "shear_range"}, wall_schema
            assert wall_schema["additionalProperties"] is False
            for name in ("starccm_doctor", "starccm_tool_contract"):
                result = await client.call_tool(name, {})
                assert not result.isError, result
            print("STDIO initialize, tools/list, tools/call passed:", len(names), "tools")


if __name__ == "__main__":
    asyncio.run(main())
