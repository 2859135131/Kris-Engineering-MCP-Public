"""Exercise the stdio server with the installed official Python MCP client.

This test never launches SOLIDWORKS or writes source geometry. Use --desktop
to query the running session, or --step and --validate to check a local file.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

BASE_DIR = Path(__file__).resolve().parent
EXPECTED_VERSION = "0.4.0"
EXPECTED_TOOLS = {
    "solidworks_create_part",
    "solidworks_create_assembly",
    "solidworks_export_view",
    "step_clearance",
    "step_inspect",
    "step_layer_members",
    "step_export_assembly",
    "step_extract_assembly",
    "solidworks_inspect_active",
    "step_extract",
    "step_validate",
    "step_mass_properties",
    "solidworks_status",
    "solidworks_open_step",
    "solidworks_import_step_native",
}


def _payload(result: Any) -> dict[str, Any]:
    if result.is_error:
        messages = [
            item.text for item in result.content if getattr(item, "type", "") == "text"
        ]
        raise AssertionError("Tool failed. " + "\n".join(messages))
    structured = result.structured_content
    if isinstance(structured, dict):
        return structured
    for item in result.content:
        if getattr(item, "type", "") == "text":
            parsed = json.loads(item.text)
            if isinstance(parsed, dict):
                return parsed
    raise AssertionError("Tool response has no dictionary payload")


async def run(
    step: str | None, validate: bool, timeout: float, desktop: bool = False
) -> dict[str, Any]:
    parameters = StdioServerParameters(
        command=sys.executable,
        args=[str(BASE_DIR / "server.py")],
        cwd=str(BASE_DIR),
        env={"PYTHONUNBUFFERED": "1", "PYTHONUTF8": "1"},
    )
    async with stdio_client(parameters) as (read_stream, write_stream):  # noqa: SIM117
        async with ClientSession(
            read_stream, write_stream, read_timeout_seconds=timeout
        ) as session:
            initialized = await session.initialize()
            assert initialized.server_info.name == "solidwork-mcp", (
                initialized.server_info
            )
            assert initialized.server_info.version == EXPECTED_VERSION
            listed = await session.list_tools()
            names = {tool.name for tool in listed.tools}
            assert EXPECTED_TOOLS <= names, (
                f"Missing tools. {sorted(EXPECTED_TOOLS - names)}"
            )
            rejected = await session.call_tool(
                "step_inspect", {"path": "https://example.invalid/test.step"}
            )
            assert rejected.is_error, "URL input was accepted"
            rejected = await session.call_tool(
                "step_inspect", {"path": str(BASE_DIR / "server.py")}
            )
            assert rejected.is_error, "A non-STEP file was accepted"
            for tool, arguments in [
                ("solidworks_create_part", {"features": []}),
                ("solidworks_create_assembly", {"components": []}),
            ]:
                rejected = await session.call_tool(
                    tool, {"name": "Sample", "output_dir": str(BASE_DIR), **arguments}
                )
                assert rejected.is_error, f"{tool} accepted a nonempty folder"
            rejected = await session.call_tool(
                "step_export_assembly",
                {"components": [], "output": str(BASE_DIR / "synthetic.step")},
            )
            assert rejected.is_error, "Empty assembly was accepted"
            view_tool = next(
                tool for tool in listed.tools if tool.name == "solidworks_export_view"
            )
            assert {"expected_path", "output_path"} <= set(
                view_tool.input_schema["required"]
            )
            with tempfile.TemporaryDirectory(prefix="synthetic-view-smoke-") as folder:
                model = Path(folder) / "Sample.SLDPRT"
                model.write_bytes(b"synthetic placeholder, never opened by CAD")
                image = Path(folder) / "existing.bmp"
                image.write_bytes(b"keep unchanged")
                output = str(Path(folder) / "new.bmp")
                for arguments in (
                    {"output_path": output},
                    {
                        "expected_path": str(model),
                        "output_path": output,
                        "direction": [0, 0, 0],
                    },
                    {"expected_path": str(model), "output_path": output, "width": 0},
                    {"expected_path": str(model), "output_path": str(image)},
                    {
                        "expected_path": str(model),
                        "output_path": str(Path(folder) / "new.png"),
                    },
                ):
                    rejected = await session.call_tool(
                        "solidworks_export_view", arguments
                    )
                    assert rejected.is_error, "View export accepted invalid inputs"
                assert image.read_bytes() == b"keep unchanged"
                assert not Path(output).exists()
            report = {
                "ok": True,
                "server": initialized.server_info.model_dump(
                    mode="json", by_alias=True
                ),
                "protocol_version": initialized.protocol_version,
                "tools": sorted(names),
                "rejected_url": True,
                "rejected_non_step": True,
                "rejected_view_inputs": True,
            }
            if desktop:
                status = _payload(await session.call_tool("solidworks_status", {}))
                report["solidworks_status"] = status
                if status.get("active_document") and status.get("connected"):
                    report["active_model"] = _payload(
                        await session.call_tool(
                            "solidworks_inspect_active", {"limit": 10}
                        )
                    )
            if step:
                source = str(Path(step).resolve())
                report["step_inspect"] = _payload(
                    await session.call_tool(
                        "step_inspect", {"path": source, "limit": 3}
                    )
                )
                rejected = await session.call_tool(
                    "step_extract", {"path": source, "ids": [1], "output": source}
                )
                assert rejected.is_error, "Existing extraction output was accepted"
                report["rejected_existing_output"] = True
                if validate:
                    report["step_validate"] = _payload(
                        await session.call_tool(
                            "step_validate",
                            {"path": source},
                            read_timeout_seconds=timeout,
                        )
                    )
            return report


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--desktop",
        action="store_true",
        help="Read SOLIDWORKS status and active model details, including local paths",
    )
    parser.add_argument("--step", help="Optionally inspect an existing local STEP file")
    parser.add_argument(
        "--validate",
        action="store_true",
        help="Also validate the file supplied with --step",
    )
    parser.add_argument(
        "--timeout", type=float, default=120.0, help="MCP request timeout in seconds"
    )
    arguments = parser.parse_args()
    if arguments.validate and not arguments.step:
        parser.error("--validate requires --step")
    if arguments.timeout <= 0:
        parser.error("--timeout must be positive")
    report = asyncio.run(
        run(arguments.step, arguments.validate, arguments.timeout, arguments.desktop)
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
