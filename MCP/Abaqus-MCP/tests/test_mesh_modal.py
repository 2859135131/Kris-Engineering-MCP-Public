"""Synthetic ODB fixtures only. No Abaqus process or license is used."""
import ast
import asyncio
import json
import sys
from collections import OrderedDict
from pathlib import Path
from types import SimpleNamespace

import pytest

from abaqus_mcp.config import Config
from abaqus_mcp.jobs import JobManager, launcher_arguments
from abaqus_mcp.native import adapter
from abaqus_mcp.native.adapter import mesh_modal_summary


def frame(mode=1, frequency=10):
    return SimpleNamespace(mode=mode, frequency=frequency)


def step(procedure="*FREQUENCY", domain="MODAL", frames=None):
    return SimpleNamespace(procedure=procedure, domain=domain,
                           frames=[frame(0, 0), frame()] if frames is None else frames)


def odb(steps=()):
    instances = {
        "PART-B": SimpleNamespace(nodes=[None] * 5, elements=[SimpleNamespace(type="C3D8"), SimpleNamespace(type="C3D10")]),
        "PART-A": SimpleNamespace(nodes=[None] * 10, elements=[SimpleNamespace(type="C3D10")]),
        "EMPTY": SimpleNamespace(nodes=[], elements=[]),
    }
    return SimpleNamespace(steps=OrderedDict(steps), rootAssembly=SimpleNamespace(instances=instances))


def summary(steps=(), selected=None):
    return mesh_modal_summary(odb(steps), {"step": selected})


def test_instance_counts_and_types_include_empty_instances():
    result = summary()
    assert [row["name"] for row in result["instances"]] == ["EMPTY", "PART-A", "PART-B"]
    assert result["instances"][0]["element_types"] == {}
    assert result["instances"][2]["element_types"] == {"C3D8": 1, "C3D10": 1}
    assert result["mesh_totals"]["instance_count"] == 3
    assert (result["mesh_totals"]["nodes"], result["mesh_totals"]["elements"]) == (15, 3)
    assert result["mesh_totals"]["element_types"] == {"C3D10": 2, "C3D8": 1}
    assert result["read_only"] and result["schema_version"] == 1
    assert result["modal"]["modes"] == []
    json.dumps(result, allow_nan=False)


def test_z_up_view_and_mesh_edges_are_opt_in():
    from abaqus_mcp.models import Contour
    item = Contour(view="IsoZ", mesh_edges=True)
    assert item.view == "IsoZ" and item.mesh_edges
    assert not Contour().mesh_edges and Contour().view == "Iso"
    with pytest.raises(ValueError):
        Contour(view="arbitrary")


def test_empty_mesh_and_steps_are_valid():
    database = SimpleNamespace(steps={}, rootAssembly=SimpleNamespace(instances={}))
    result = mesh_modal_summary(database, {})
    assert result["mesh_totals"]["nodes"] == result["mesh_totals"]["elements"] == 0
    assert result["instances"] == []
    assert result["modal"]["selection"] == "no_frequency_extraction_step"
    assert result["modal"]["selected_step"] is None
    assert result["modal"]["near_zero"]["frame_count"] == 0


def test_selects_first_extraction_step_in_repository_order():
    result = summary([
        ("Static", step("*STATIC", "TIME")),
        ("Sweep", step("*STEADY STATE DYNAMICS", "FREQUENCY")),
        ("Buckling", step("*BUCKLE", "MODAL")),
        ("Z-first", step(frames=[frame(0), frame(1, 12), frame(2, 21)])),
        ("A-second", step(frames=[frame(1, 99)])),
    ])["modal"]
    assert result["selected_step"] == "Z-first"
    assert result["eligible_steps"] == ["Z-first", "A-second"]
    assert [row["frequency"] for row in result["modes"]] == [12, 21]
    assert [row["frame_index"] for row in result["modes"]] == [1, 2]
    assert result["skipped_base_frames"] == [0]
    assert result["frequency_range"] == {"minimum": 12, "maximum": 21}


@pytest.mark.parametrize("procedure,domain", [
    ("*STATIC", "TIME"), ("*STATIC", "MODAL"),
    ("*STEADY STATE DYNAMICS", "FREQUENCY"), ("*MODAL DYNAMIC", "TIME"),
    ("*COMPLEX FREQUENCY", "MODAL"), ("*BUCKLE", "MODAL"),
    ("", "FREQUENCY"), ("", "MODAL"), ("**FREQUENCY", "MODAL"),
    ("FREQUENCY EXTRACTION", "MODAL"), ("*FREQUENCY", "TIME"),
])
def test_nonmodal_procedures_and_domains_are_not_reclassified(procedure, domain):
    # Invalid frequency data would fail if a nonmodal frame were inspected.
    modal = summary([("Frequency-looking-name", step(procedure, domain, [frame(1, float("nan"))]))])["modal"]
    assert modal["eligible_steps"] == [] and modal["modes"] == []
    assert modal["selection"] == "no_frequency_extraction_step"


def test_missing_procedure_is_conservatively_excluded():
    candidate = SimpleNamespace(domain="MODAL", frames=[frame()])
    assert summary([("Sample", candidate)])["modal"]["modes"] == []


@pytest.mark.parametrize("procedure", ["*FREQUENCY", "FREQUENCY", " *frequency ", "*FREQUENCY, EIGENSOLVER=LANCZOS"])
def test_frequency_keyword_normalization(procedure):
    assert summary([("Sample", step(procedure))])["modal"]["saved_mode_frames"] == 1


def test_explicit_step_never_falls_back_to_another_step():
    steps = [("Static", step("*STATIC", "TIME")), ("First", step()), ("Second", step(frames=[frame(4, 24)]))]
    explicit = summary(steps, "Second")["modal"]
    assert explicit["selected_step"] == "Second" and explicit["modes"][0]["mode"] == 4
    static = summary(steps, "Static")["modal"]
    assert static["selected_step"] == "Static" and static["modes"] == []
    assert static["selection"] == "requested_step_not_frequency_extraction"
    assert static["procedure"] == "*STATIC" and static["domain"] == "TIME"
    with pytest.raises(ValueError, match="Unknown step"):
        summary(steps, "Absent")


@pytest.mark.parametrize("selected", ["", " ", 4, False])
def test_invalid_step_name_is_rejected(selected):
    with pytest.raises(ValueError, match="step name"):
        summary([], selected)


def test_first_extraction_step_can_have_no_saved_modes():
    modal = summary([("Empty", step(frames=[])), ("Later", step())])["modal"]
    assert modal["selected_step"] == "Empty" and modal["modes"] == []
    assert modal["frequency_range"] is None


def test_near_zero_screen_is_explicit_and_preserves_negative_values():
    modal = summary([("Sample", step(frames=[frame(1, 0), frame(2, 1e-8), frame(3, -5e-5), frame(4, 10), frame(5, 100)]))])["modal"]
    zero = modal["near_zero"]
    assert zero["absolute_tolerance"] == zero["relative_tolerance"] == 1e-6
    assert zero["scale"] == 100 and zero["threshold"] == pytest.approx(1e-4)
    assert zero["mode_numbers"] == [1, 2, 3] and zero["frame_count"] == 3
    assert zero["exact_zero_frames"] == 1 and zero["negative_frequency_frames"] == 1
    assert modal["modes"][2]["frequency"] == -5e-5 and modal["modes"][2]["negative"]
    assert "model time unit" in modal["frequency_units"]


def test_repeated_modes_are_retained_without_inventing_new_mode_numbers():
    modal = summary([("Sample", step(frames=[frame(1, 10), frame(1, 10), frame(3, 40)]))])["modal"]
    assert modal["saved_mode_frames"] == 3 and modal["distinct_mode_numbers"] == 2
    assert [row["mode"] for row in modal["modes"]] == [1, 1, 3]


@pytest.mark.parametrize("frequency", [float("nan"), float("inf"), -float("inf"), None, "invalid"])
def test_invalid_frequencies_fail_instead_of_being_dropped(frequency):
    with pytest.raises(ValueError, match="frequency"):
        summary([("Sample", step(frames=[frame(1, frequency)]))])


@pytest.mark.parametrize("mode", [-1, 1.5, "1", True, None])
def test_invalid_mode_number_fails(mode):
    with pytest.raises(ValueError, match="mode number"):
        summary([("Sample", step(frames=[frame(mode)]))])


def test_base_state_does_not_require_a_frequency():
    modal = summary([("Sample", step(frames=[SimpleNamespace(mode=0), frame(1, 5)]))])["modal"]
    assert modal["saved_mode_frames"] == 1 and modal["skipped_base_frames"] == [0]


def test_extra_options_are_rejected():
    with pytest.raises(ValueError, match="Unsupported"):
        mesh_modal_summary(odb(), {"step": None, "script": "ignored"})


def test_public_tool_queues_fixed_native_operation(monkeypatch):
    from abaqus_mcp import server

    calls = []
    manager = SimpleNamespace(submit=lambda *args, **kwargs: calls.append((args, kwargs)) or {"status": "queued"})
    monkeypatch.setattr(server, "manager", lambda: manager)
    assert server.abaqus_mesh_modal_summary("sample.odb", "Sample") == {"status": "queued"}
    assert calls == [(("mesh_modal_summary", "sample.odb"), {"mesh": {"step": "Sample"}})]
    server.abaqus_mesh_modal_summary("sample.odb")
    assert calls[-1][1] == {"mesh": {"step": None}}
    with pytest.raises(ValueError):
        server.abaqus_mesh_modal_summary("sample.odb", " ")


def test_tool_schema_and_readonly_annotations():
    from abaqus_mcp.server import mcp

    tools = asyncio.run(mcp.list_tools())
    tool = next(tool for tool in tools if tool.name == "abaqus_mesh_modal_summary")
    assert tool.annotations.readOnlyHint and not tool.annotations.destructiveHint
    assert tool.inputSchema["required"] == ["odb_path"]
    assert set(tool.inputSchema["properties"]) == {"odb_path", "step"}
    assert not any(tool.name in {"solve", "execute", "run_script"} for tool in tools)


def test_mesh_summary_uses_python_launcher_and_serialized_data(tmp_path):
    launcher = tmp_path / "launcher.exe"
    launcher.touch()
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    source = inputs / "sample.odb"
    source.write_bytes(b"synthetic")
    config = Config(launcher, (inputs,), tmp_path / "output")
    manager = JobManager(config)
    manager.executor.shutdown(wait=True)
    submitted = []
    manager.executor = SimpleNamespace(submit=lambda *args: submitted.append(args))
    state = manager.submit("mesh_modal_summary", str(source), mesh={"step": "Sample"})
    request = json.loads((Path(state["job_dir"]) / "request.json").read_text())
    assert request["operation"] == "mesh_modal_summary" and request["mesh"] == {"step": "Sample"}
    assert submitted and submitted[0][2][1] == "python"
    assert "viewer" not in submitted[0][2]
    command = launcher_arguments(launcher, "mesh_modal_summary", tmp_path / "adapter.py", tmp_path / "request.json")
    assert command[1] == "python"
    with pytest.raises(ValueError):
        manager.submit("solve", str(source))
    outside = tmp_path / "outside.odb"
    outside.write_bytes(b"synthetic")
    with pytest.raises(ValueError, match="outside"):
        manager.submit("mesh_modal_summary", str(outside))


@pytest.mark.parametrize("invalid_frequency", [False, True])
def test_adapter_dispatch_is_readonly_and_always_closes(tmp_path, monkeypatch, invalid_frequency):
    database = odb([("Sample", step(frames=[frame(1, float("nan") if invalid_frequency else 20)]))])
    closed = []
    database.close = lambda: closed.append(True)
    calls = []

    def open_odb(**kwargs):
        calls.append(kwargs)
        return database

    monkeypatch.setitem(sys.modules, "odbAccess", SimpleNamespace(openOdb=open_odb))
    source = tmp_path / "sample.odb"
    source.write_bytes(b"synthetic")
    request = tmp_path / "request.json"
    request.write_text(json.dumps({"operation": "mesh_modal_summary", "odb_path": str(source), "output_dir": str(tmp_path), "mesh": {"step": None}}))
    monkeypatch.setattr(sys, "argv", ["adapter.py", str(request)])
    if invalid_frequency:
        with pytest.raises(ValueError, match="Nonfinite"):
            adapter.main()
    else:
        adapter.main()
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["success"] is (not invalid_frequency)
    assert calls == [{"path": str(source), "readOnly": True}] and closed == [True]
    assert source.read_bytes() == b"synthetic"


def test_native_adapter_avoids_python3_only_syntax():
    tree = ast.parse(Path(adapter.__file__).read_text(encoding="utf8"))
    disallowed = (ast.AnnAssign, ast.AsyncFunctionDef, ast.AsyncFor, ast.AsyncWith, ast.Await,
                  ast.JoinedStr, ast.NamedExpr, ast.Nonlocal, ast.YieldFrom)
    for node in ast.walk(tree):
        assert not isinstance(node, disallowed)
        if isinstance(node, ast.FunctionDef):
            assert not node.args.kwonlyargs and not node.args.posonlyargs and node.returns is None
            assert all(arg.annotation is None for arg in node.args.args)
