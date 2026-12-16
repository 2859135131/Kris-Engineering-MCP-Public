import json
from pathlib import Path

import pytest

from abaqus_mcp.plate import runner


def prepare(tmp_path, monkeypatch):
    package = tmp_path / "plate"
    package.mkdir()
    for name in ("runner.py", "extract_odb.py", "render.py", "native_entry.py"):
        (package / name).write_text("")
    monkeypatch.setattr(runner, "__file__", str(package / "runner.py"))
    monkeypatch.setattr(runner.importlib.util, "find_spec", lambda name: object())
    monkeypatch.setattr(runner, "launcher_arguments", lambda *args: ["fixed-native-adapter"])
    output = tmp_path / "output"
    output.mkdir()
    extracted = output / "extracted"
    extracted.mkdir()
    return {"output_dir": str(output), "abaqus_executable": "installed", "include_power": True}, extracted


def test_native_exit_zero_without_outputs_is_not_success(tmp_path, monkeypatch):
    request, extracted = prepare(tmp_path, monkeypatch)
    monkeypatch.setattr(runner.subprocess, "run", lambda *args, **kwargs: None)
    with pytest.raises(RuntimeError, match="required outputs"):
        runner.run(request)


def test_incomplete_native_audit_is_not_success(tmp_path, monkeypatch):
    request, extracted = prepare(tmp_path, monkeypatch)
    for name in ("final_fields.npz", "final_summary.json", "summary.json", "temperature_peaks.csv"):
        (extracted / name).write_text("placeholder")
    (extracted / "read_audit.json").write_text(json.dumps({"complete": False}))
    monkeypatch.setattr(runner.subprocess, "run", lambda *args, **kwargs: None)
    with pytest.raises(RuntimeError, match="verified unchanged source"):
        runner.run(request)
