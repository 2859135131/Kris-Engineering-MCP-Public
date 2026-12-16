import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import server
from verification import Equation


def test_balance_and_units(tmp_path, monkeypatch):
    monkeypatch.setenv("ANSYS_INPUT_ROOT", str(tmp_path))
    csv_file = tmp_path / "balance.csv"
    rule = Equation(name="balance", unit="N", terms={"applied": 1, "reaction": 1}, atol=0.01)
    csv_file.write_text("metric,value,unit\napplied,10,N\nreaction,-10,N\n")
    result = server.ansys_verify_equations("balance.csv", [rule])
    assert result["ok"] and "source" not in result
    for value in ("-10,kN", "-9,N", "inf,N"):
        csv_file.write_text("metric,value,unit\napplied,10,N\nreaction," + value + "\n")
        assert not server.ansys_verify_equations("balance.csv", [rule])["ok"]
    csv_file.write_text("metric,value,unit\napplied,10,N\napplied,11,N\n")
    with pytest.raises(ValueError, match="Duplicate"):
        server.ansys_verify_equations("balance.csv", [rule])
    csv_file.write_text("metric,value,unit,value\napplied,10,N,11\n")
    with pytest.raises(ValueError, match="unique CSV"):
        server.ansys_verify_equations("balance.csv", [rule])
    csv_file.write_text("metric,value,unit\napplied,1e308,N\nreaction,-10,N\n")
    rule.terms["applied"] = 10
    assert not server.ansys_verify_equations("balance.csv", [rule])["ok"]


def test_refinement_and_input_root(tmp_path, monkeypatch):
    root = tmp_path / "inputs"
    root.mkdir()
    monkeypatch.setenv("ANSYS_INPUT_ROOT", str(root))
    (tmp_path / "outside.csv").touch()
    with pytest.raises(ValueError):
        server.ansys_check_refinement("../outside.csv", "T", "K", 0.01)
    data = "metric,value,unit,spacing\nT,309,K,2\nT,300,K,4\nT,310,K,1\n"
    table = root / "mesh.csv"
    table.write_text(data)
    assert server.ansys_check_refinement("mesh.csv", "T", "K", 0.01)["ok"]
    assert not server.ansys_check_refinement("mesh.csv", "T", "K", 0.001)["ok"]
    table.write_text(data + "T,311,K,1\n")
    with pytest.raises(ValueError):
        server.ansys_check_refinement("mesh.csv", "T", "K", 0.01)


def test_native_is_opt_in_and_uses_only_fixed_journal(tmp_path, monkeypatch):
    install = tmp_path / "v251"
    executable = install / server.PROGRAMS["RUNWB2"]
    executable.parent.mkdir(parents=True)
    executable.touch()
    example = tmp_path / "model.wbpj"
    example.touch()
    monkeypatch.setenv("ANSYS_ROOT", str(install))
    monkeypatch.setenv("ANSYS_INPUT_ROOT", str(tmp_path))
    monkeypatch.delenv("ANSYS_ENABLE_WORKBENCH", raising=False)
    assert server.ansys_doctor()["installed"] == ["RUNWB2"]
    with pytest.raises(ValueError):
        server.ansys_inspect_workbench(example.name)

    def batch(command, env, **kwargs):
        assert command[:3] == [str(executable), "-B", "-R"]
        assert Path(command[3]) == Path(server.__file__).resolve().with_name("inspect.wbjn")
        assert env["XJTU_WB_PROJECT"] == str(example)
        Path(env["XJTU_WB_REPORT"]).write_text(json.dumps({"systems": [], "parameters": {}}))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(server.subprocess, "run", batch)
    monkeypatch.setenv("ANSYS_ENABLE_WORKBENCH", "1")
    assert server.ansys_inspect_workbench(example.name)["systems"] == []
