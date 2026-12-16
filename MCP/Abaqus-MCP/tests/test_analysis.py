from types import SimpleNamespace

import pytest

from abaqus_mcp.config import Config
from abaqus_mcp.monitor import monitor
from abaqus_mcp.native.adapter import field_summary


def test_file_evidence_is_bounded_and_conservative(tmp_path):
    config = Config(None, (tmp_path,), tmp_path / "output")
    log = tmp_path / "demo.log"
    log.write_text("Abaqus JOB demo COMPLETED\n***WARNING: detail not returned\n")
    result = monitor(config, str(log), None)
    assert result["file_state"] == "completed"
    assert result["tail_counts"]["warning"] == 1 and "detail" not in str(result)
    with pytest.raises(ValueError):
        monitor(config, str(log), log.stat().st_mtime + 1)
    lock = log.with_suffix(".lck")
    lock.touch()
    assert monitor(config, str(log), None)["file_state"] == "unknown"
    lock.unlink()
    log.with_suffix(".sta").write_text("THE ANALYSIS HAS NOT BEEN COMPLETED")
    assert monitor(config, str(log), None)["file_state"] == "unknown"
    log.write_text("Abaqus JOB demo ABORTED")
    assert monitor(config, str(log), None)["file_state"] == "failed"


def test_monitor_denies_unapproved_directories(tmp_path):
    log = tmp_path / "demo.log"
    log.touch()
    for config in (Config(None, (), tmp_path / "output"), Config(None, (tmp_path,), tmp_path)):
        with pytest.raises(ValueError):
            monitor(config, str(log), None)


def test_field_component_with_double_precision():
    values = [SimpleNamespace(precision="DOUBLE_PRECISION", dataDouble=value, position="NODAL")
              for value in (-2, 0, 5)]
    scalar = SimpleNamespace(type="SCALAR", values=values)
    field = SimpleNamespace(type="VECTOR", isComplex=False, componentLabels=["U1", "U2"],
                            getScalarField=lambda componentLabel: scalar)
    frame = SimpleNamespace(fieldOutputs={"U": field}, frameValue=0.5)
    odb = SimpleNamespace(steps={"Step": SimpleNamespace(frames=[frame])})
    options = dict(step="Step", variable="U", frame=-1, component="U2")
    result = field_summary(odb, options)
    assert (result["frame"], result["minimum"], result["maximum"], result["count"]) == (0, -2, 5, 3)
    for invalid in (dict(component=None), dict(component="U3"), dict(frame=-2)):
        with pytest.raises(ValueError):
            field_summary(odb, dict(options, **invalid))
    values[0].dataDouble = float("nan")
    with pytest.raises(ValueError, match="Nonfinite"):
        field_summary(odb, options)
    field.isComplex = True
    with pytest.raises(ValueError, match="Complex"):
        field_summary(odb, options)
