"""Fluent Meshing Watertight Geometry runner."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

from fluent_mcp.case_store import CaseStore, atomic_write_json
from fluent_mcp.config import detect_ansys_installations
from fluent_mcp.job_manager import JobManager
from fluent_mcp.parsers import parse_mesh_log
from fluent_mcp.schemas import MeshConfig, ProblemType
from fluent_mcp.templates.fluent_mesh import render_fluent_mesh_script


def prepare_mesh_job(
    store: CaseStore,
    case_id: str,
    config: Optional[MeshConfig] = None,
) -> Dict[str, Any]:
    """Render Fluent Meshing script and params.json without executing."""
    manifest = store.load_manifest(case_id)
    cdir = store.case_dir(case_id)
    cfg = config or manifest.mesh_config or MeshConfig(problem_type=manifest.problem_type)

    geom_file = cfg.geometry_file or manifest.geometry_file or manifest.input_step_file
    if not geom_file:
        raise ValueError(f"Case '{case_id}' has no geometry_file or input_step_file for meshing.")

    if cfg.problem_type == ProblemType.INTERNAL_FLOW and config is None:
        cfg.boi_controls = []
        cfg.face_size_controls = []
        cfg.boundary_type_map = {
            "inlet": "velocity-inlet",
            "outlet": "pressure-outlet",
            "wall": "wall",
        }
    elif cfg.problem_type == ProblemType.HEAT_TRANSFER_CHT and config is None:
        cfg.share_topology = True
        cfg.boi_controls = []
        cfg.face_size_controls = []

    out_mesh = cdir / "mesh" / cfg.output_mesh_name
    mesh_log = cdir / "logs" / "mesh_py.log"
    params_path = cdir / "scripts" / "01_mesh_params.json"
    script_path = cdir / "scripts" / "01_mesh.py"
    workdir = cdir / "mesh"

    params = {
        "problem_type": cfg.problem_type.value,
        "geometry_file": str(Path(geom_file).resolve()),
        "length_unit": cfg.length_unit,
        "surface_min_size_m": cfg.surface_min_size_m,
        "surface_max_size_m": cfg.surface_max_size_m,
        "surface_growth_rate": cfg.surface_growth_rate,
        "curvature_normal_angle_deg": cfg.curvature_normal_angle_deg,
        "boi_controls": [b.model_dump(mode="json") for b in cfg.boi_controls],
        "face_size_controls": [f.model_dump(mode="json") for f in cfg.face_size_controls],
        "setup_type": cfg.setup_type,
        "share_topology": cfg.share_topology,
        "boundary_type_map": cfg.boundary_type_map,
        "region_type_map": cfg.region_type_map,
        "boundary_layer": cfg.boundary_layer.model_dump(mode="json"),
        "volume_fill": cfg.volume_fill,
        "hex_max_cell_length_m": cfg.hex_max_cell_length_m,
        "output_mesh_path": str(out_mesh.resolve()),
        "log_path": str(mesh_log.resolve()),
        "workdir": str(workdir.resolve()),
    }
    atomic_write_json(params_path, params)
    script_path.write_text(render_fluent_mesh_script(params_path), encoding="utf-8")

    manifest.mesh_config = cfg
    store.save_manifest(manifest)

    return {
        "script_path": str(script_path),
        "params_path": str(params_path),
        "output_mesh_path": str(out_mesh),
        "log_path": str(mesh_log),
        "workdir": str(workdir),
        "cores": cfg.cores,
    }


def build_meshing_command(script_path: str, fluent_exe: str, cores: int) -> list[str]:
    return [
        fluent_exe,
        "3ddp",
        "-g",
        "-meshing",
        f"-t{cores}",
        "-py",
        "-i",
        script_path,
    ]


def run_mesh_step_blocking(
    store: CaseStore,
    jm: JobManager,
    job_id: str,
    case_id: str,
    config: Optional[MeshConfig] = None,
) -> Dict[str, Any]:
    """Execute Fluent Meshing inside an already-locked pipeline job."""
    env = detect_ansys_installations(store.runs_dir)
    if not env.fluent_available or not env.fluent_exe:
        raise RuntimeError("fluent.exe not found on this machine.")

    prep = prepare_mesh_job(store, case_id, config)
    cmd = build_meshing_command(prep["script_path"], env.fluent_exe, prep["cores"])
    store.update_stage(case_id, "mesh", "running")
    rc = jm.run_subprocess_tracked(
        job_id, cmd, Path(prep["workdir"]), Path(prep["log_path"])
    )
    if rc != 0 or not Path(prep["output_mesh_path"]).exists():
        store.update_stage(case_id, "mesh", "failed")
        raise RuntimeError(f"Fluent Meshing failed (rc={rc}). See {prep['log_path']}")

    parsed = parse_mesh_log(Path(prep["log_path"])) if Path(prep["log_path"]).exists() else {}
    store.update_stage(case_id, "mesh", "done", mesh_file=prep["output_mesh_path"])
    return {**prep, "mesh_summary": parsed}


def launch_mesh_job(
    store: CaseStore,
    jm: JobManager,
    case_id: str,
    config: Optional[MeshConfig] = None,
    dry_run: bool = False,
    wait_seconds: float = 0.0,
) -> Dict[str, Any]:
    """Prepare and optionally submit async Fluent Meshing job."""
    prep = prepare_mesh_job(store, case_id, config)
    env = detect_ansys_installations(store.runs_dir)
    fluent_exe = env.fluent_exe or "fluent.exe"
    cmd = build_meshing_command(prep["script_path"], fluent_exe, prep["cores"])
    if dry_run:
        return {"dry_run": True, "command": cmd, **prep}

    if not env.fluent_available:
        raise RuntimeError("fluent.exe not found on this machine. Check check_ansys_environment.")

    store.update_stage(case_id, "mesh", "running")

    def _on_ok() -> Dict[str, Any]:
        if not Path(prep["output_mesh_path"]).exists():
            store.update_stage(case_id, "mesh", "failed")
            raise RuntimeError(f"Expected mesh file not written: {prep['output_mesh_path']}")
        parsed = parse_mesh_log(Path(prep["log_path"])) if Path(prep["log_path"]).exists() else {}
        store.update_stage(case_id, "mesh", "done", mesh_file=prep["output_mesh_path"])
        return {**prep, "mesh_summary": parsed}

    def _on_fail(_err: str) -> None:
        store.update_stage(case_id, "mesh", "failed")

    rec = jm.submit_subprocess_job(
        case_id=case_id,
        stage="mesh",
        cmd=cmd,
        workdir=Path(prep["workdir"]),
        log_file=Path(prep["log_path"]),
        on_success=_on_ok,
        on_failure=_on_fail,
        wait_seconds=wait_seconds,
    )
    return rec.model_dump(mode="json")
