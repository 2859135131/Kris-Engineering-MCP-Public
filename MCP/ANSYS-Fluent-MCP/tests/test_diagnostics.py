"""Tests for automated CFD quality diagnostics and y+ height calculation."""

from pathlib import Path
import pytest

from fluent_mcp.case_store import CaseStore
from fluent_mcp.diagnostics import diagnose_case
from fluent_mcp.schemas import MeshConfig, ProblemType


def test_diagnostics_yplus_recommendations(tmp_path: Path):
    store = CaseStore(tmp_path / "runs")
    manifest = store.create_case(case_id="diag_test", problem_type=ProblemType.EXTERNAL_AERO)
    manifest.mesh_config = MeshConfig()
    manifest.mesh_config.boundary_layer.first_height_m = 0.0006
    store.save_manifest(manifest)

    cdir = store.case_dir("diag_test")
    # Write synthetic yplus_stats with avg=42.42 (passes wall_function, fails wall_resolved)
    (cdir / "solver" / "yplus_stats.txt").write_text(
        '"Surface Integral Report"\n\n'
        "Area-Weighted Average\n"
        "Wall Yplus\n"
        "-------------------------------- --------------------\n"
        "airship_wall            42.42\n\n"
        "Minimum of Facet Values\n"
        "Wall Yplus\n"
        "-------------------------------- --------------------\n"
        "airship_wall            2.44\n\n"
        "Maximum of Facet Values\n"
        "Wall Yplus\n"
        "-------------------------------- --------------------\n"
        "airship_wall            100.49\n",
        encoding="utf-8",
    )

    rep_wf = diagnose_case(cdir, manifest=manifest, target_yplus_regime="wall_function")
    yp_chk = next(c for c in rep_wf.checks if c.name == "wall_yplus")
    assert yp_chk.status == "pass"

    rep_wr = diagnose_case(cdir, manifest=manifest, target_yplus_regime="wall_resolved")
    yp_chk_wr = next(c for c in rep_wr.checks if c.name == "wall_yplus")
    assert yp_chk_wr.status == "fail"
    assert len(rep_wr.recommendations) == 1
    rec = rep_wr.recommendations[0]
    assert rec.parameter == "boundary_layer.first_height_m"
    # 0.0006 * (0.8 / 42.42) ~= 1.1e-5
    assert pytest.approx(rec.suggested_value, rel=0.1) == 1.1e-5
