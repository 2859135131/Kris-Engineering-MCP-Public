import json
import sys
import time
from pathlib import Path

import pytest
from pydantic import ValidationError

from abaqus_mcp.config import Config
from abaqus_mcp.jobs import JobManager, launcher_arguments
from abaqus_mcp.models import Contour


def configuration(tmp_path):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    return Config(Path(sys.executable), (inputs,), tmp_path / "outputs", 10)


def test_input_boundary_and_extension(tmp_path):
    config = configuration(tmp_path)
    source = config.allowed_roots[0] / "job.odb"
    source.write_bytes(b"test")
    assert config.input_odb(str(source)) == source
    outside = tmp_path / "outside.odb"
    outside.write_bytes(b"test")
    with pytest.raises(ValueError, match="outside"):
        config.input_odb(str(outside))
    other = config.allowed_roots[0] / "arbitrary.py"
    other.write_text("pass")
    with pytest.raises(ValueError, match=".odb"):
        config.input_odb(str(other))
    with pytest.raises(ValueError, match="outside"):
        Config(config.executable, (), config.output_root).input_odb(str(source))


@pytest.mark.parametrize("arguments", [
    {"name": "../escape"}, {"name": "C:/escape"},
    {"name": "NUL"}, {"name": "COM1.png"}, {"name": "endswith."},
    {"minimum": 1}, {"minimum": 2, "maximum": 1},
    {"component": "S11", "invariant": "Mises"},
    {"minimum": float("nan"), "maximum": 1},
    {"element_sets": ["A"], "node_sets": ["B"]},
    {"script": "print('arbitrary')"},
])
def test_invalid_figure_requests(arguments):
    with pytest.raises(ValidationError):
        Contour(**arguments)


def test_valid_figure():
    assert Contour(name="mises", variable="S", invariant="Mises", minimum=0, maximum=200).view == "Iso"


def test_job_id_traversal_rejected(tmp_path):
    manager = JobManager(configuration(tmp_path))
    with pytest.raises(ValueError, match="Invalid job_id"):
        manager.status("../../private")
    manager.executor.shutdown(wait=True)


def test_adapter_does_not_accept_analysis_operation(tmp_path):
    with pytest.raises(ValueError, match="Unknown operation"):
        launcher_arguments(Path(sys.executable), "solve", tmp_path / "adapter.py", tmp_path / "request.json")


def wait_for_job(manager, job_id):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        state = manager.status(job_id)
        if state["status"] in {"completed", "failed"}:
            return state
        time.sleep(.03)
    raise AssertionError("Mock postprocessing did not finish")


def test_background_job_verifies_real_output(tmp_path, monkeypatch):
    config = configuration(tmp_path)
    source = config.allowed_roots[0] / "job.odb"
    source.write_bytes(b"source")
    script = tmp_path / "mock.py"
    script.write_text("import base64,json,sys,pathlib\nr=json.load(open(sys.argv[1]))\np=pathlib.Path(r['output_dir'])\n(p/'figure.png').write_bytes(base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+iOn8AAAAASUVORK5CYII='))\n(p/'result.json').write_text(json.dumps({'success':True,'figures':[{'path':str(p/'figure.png')}]}))\n")
    monkeypatch.setattr("abaqus_mcp.jobs.launcher_arguments", lambda exe, op, adapter, request: [sys.executable, str(script), str(request)])
    manager = JobManager(config)
    job = manager.submit("export", str(source), [Contour().model_dump()])
    state = wait_for_job(manager, job["job_id"])
    assert state["status"] == "completed"
    assert state["source_unchanged"]
    assert manager.result(job["job_id"])["result"]["success"]
    manager.executor.shutdown(wait=True)


def test_missing_result_is_failed(tmp_path, monkeypatch):
    config = configuration(tmp_path)
    source = config.allowed_roots[0] / "job.odb"
    source.write_bytes(b"source")
    monkeypatch.setattr("abaqus_mcp.jobs.launcher_arguments", lambda *args: [sys.executable, "-c", "pass"])
    manager = JobManager(config)
    job = manager.submit("inspect", str(source))
    state = wait_for_job(manager, job["job_id"])
    assert state["status"] == "failed"
    assert "no result.json" in state["error"]
    assert state["source_unchanged"]
    manager.executor.shutdown(wait=True)
