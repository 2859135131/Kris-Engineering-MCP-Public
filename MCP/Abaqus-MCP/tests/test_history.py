from types import SimpleNamespace

import pytest

from abaqus_mcp.native.adapter import history_result


def synthetic_odb(real, imaginary=()):
    output = SimpleNamespace(description="Synthetic", data=real, conjugateData=imaginary)
    regions = {"Node B": SimpleNamespace(historyOutputs={"RF1": output}),
               "Node A": SimpleNamespace(historyOutputs={"U2": output, "U1": output})}
    return SimpleNamespace(steps={"Sample": SimpleNamespace(domain="FREQUENCY", historyRegions=regions)})


def test_paging_uses_exact_keys_across_regions():
    odb = synthetic_odb(())
    options = {"step": None, "offset": 0, "limit": 2}
    request = {"operation": "list_history", "history": options}
    first = history_result(odb, request)
    assert [item["variable"] for item in first["items"]] == ["U1", "U2"]
    options["offset"] = first["next_offset"]
    last = history_result(odb, request)
    assert last["items"][0]["region"] == "Node B"
    assert last["next_offset"] is None


def export(tmp_path, odb, variable="U1"):
    return history_result(odb, {"operation": "export_history", "output_dir": str(tmp_path),
                                "history": {"step": "Sample", "region": "Node A", "variable": variable}})


def test_complex_curve_preserves_both_columns(tmp_path):
    result = export(tmp_path, synthetic_odb([(5, -1), (8, 2)], [(5, 0), (8, 3)]))
    assert result["axis"] == "frequency" and result["samples"] == 2
    assert (tmp_path / "history.csv").read_text().splitlines() == [
        "frame_value,real,imaginary", "5,-1,0", "8,2,3"]


@pytest.mark.parametrize("real,imaginary", [
    ([], []), ([(1, float("nan"))], []), ([(1, 2)], [(2, 3)]), ([(1, 2), (2, 3)], [(1, 2)]),
])
def test_inconsistent_data_not_published(tmp_path, real, imaginary):
    with pytest.raises(ValueError):
        export(tmp_path, synthetic_odb(real, imaginary))
    assert not (tmp_path / "history.csv").exists()


def test_missing_variable_does_not_fall_back_to_another_region(tmp_path):
    with pytest.raises(ValueError, match="not saved"):
        export(tmp_path, synthetic_odb([(1, 2)]), "RF1")
