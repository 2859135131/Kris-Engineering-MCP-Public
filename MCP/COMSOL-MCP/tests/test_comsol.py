from types import SimpleNamespace

import pytest

import server
from worker import query


def test_offline_table(tmp_path, monkeypatch):
    monkeypatch.setenv("COMSOL_INPUT_ROOT", str(tmp_path))
    table = tmp_path / "sample.csv"
    table.write_text("% t,Y\n0,2\n1,-3\n2,7\n", encoding="utf-8-sig")
    assert server.comsol_summarize_table("sample.csv", 1) == {
        "count": 3, "column": 1, "minimum": -3, "maximum": 7}
    for data in ("% empty\n", "1,nan\n", "1\n", "1,not_numeric\n"):
        table.write_text(data)
        with pytest.raises(ValueError):
            server.comsol_summarize_table("sample.csv", 1)


def test_confinement_and_permissions(tmp_path, monkeypatch):
    root = tmp_path / "inputs"
    root.mkdir()
    (tmp_path / "outside.mph").touch()
    (root / "demo.mph").touch()
    monkeypatch.setenv("COMSOL_INPUT_ROOT", str(root))
    monkeypatch.delenv("COMSOL_ENABLE_NATIVE", raising=False)
    monkeypatch.delenv("COMSOL_ENABLE_SOLVE", raising=False)
    monkeypatch.setattr(server.subprocess, "run", lambda *args, **kwargs: pytest.fail("launched"))
    for name in ("../outside.mph", str(root / "demo.mph"), "demo.java"):
        with pytest.raises(ValueError):
            server.source(name, ".mph")
    with pytest.raises(ValueError, match="disabled"):
        server.comsol_inspect_model("demo.mph")
    with pytest.raises(ValueError):
        server.comsol_solve_study("demo.mph", "Study", True)
    monkeypatch.setenv("COMSOL_ENABLE_SOLVE", "1")
    with pytest.raises(ValueError):
        server.comsol_solve_study("demo.mph", "Study")


def test_saved_results_and_explicit_study(monkeypatch):
    solved = []
    model = SimpleNamespace(
        parameters=lambda evaluate: {"length": "5[mm]", "width": "2[mm]"},
        descriptions=lambda: {"length": "demo"},
        studies=lambda: ["Static"], solve=solved.append, solutions=lambda: ["Solution"],
        datasets=lambda: ["Data"], inner=lambda dataset: ([1, 2], [0.0, 1.0]),
        outer=lambda dataset: ([1], [4.0]),
    )
    result = query(model, dict(action="parameters", offset=0, limit=1))
    assert result["items"][0]["expression"] == "5[mm]" and result["next_offset"] == 1
    request = dict(action="values", axis="inner", dataset="Data", offset=1, limit=1)
    assert query(model, request)["items"] == [{"index": 2, "value": 1.0}]
    assert "error" in query(model, dict(request, dataset="Missing"))
    monkeypatch.setenv("COMSOL_ENABLE_SOLVE", "1")
    assert "error" in query(model, dict(action="solve", study="Unknown"))
    assert query(model, dict(action="solve", study="Static"))["saved"] is False
    assert solved == ["Static"]
