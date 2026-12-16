"""SpaceClaim geometry & fluid domain runner."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

from fluent_mcp.case_store import CaseStore, atomic_write_json
from fluent_mcp.config import detect_ansys_installations
from fluent_mcp.job_manager import JobManager
from fluent_mcp.schemas import DomainConfig, ProblemType
from fluent_mcp.templates.spaceclaim_domain import render_spaceclaim_script


def prepare_domain_job(
    store: CaseStore,
    case_id: str,
    config: Optional[DomainConfig] = None,
) -> Dict[str, Any]:
    """Render SpaceClaim script and params.json without running."""
    manifest = store.load_manifest(case_id)
    cdir = store.case_dir(case_id)
    cfg = config or manifest.domain_config or DomainConfig(problem_type=manifest.problem_type)

    if not manifest.input_step_file and not manifest.geometry_file:
        raise ValueError(f"Case '{case_id}' has no input_step_file or geometry_file.")
    input_path = manifest.input_step_file or manifest.geometry_file

    ext = ".scdocx" if cfg.output_format == "scdocx" else ".scdoc"
    out_geom = cdir / "geometry" / f"domain{ext}"
    geom_json = cdir / "geometry" / "geom_info.json"
    sc_log = cdir / "logs" / "sc_log.txt"
    params_path = cdir / "scripts" / "00_domain_params.json"
    script_path = cdir / "scripts" / "00_build_domain.py"

    mode = cfg.mode
    if cfg.problem_type in (ProblemType.INTERNAL_FLOW, ProblemType.HEAT_TRANSFER_CHT) and config is None:
        mode = "inspect_only"

    params = {
        "problem_type": cfg.problem_type.value,
        "mode": mode,
        "half_model": cfg.half_model,
        "bbox_multipliers": cfg.bbox_multipliers.model_dump(mode="json"),
        "explicit_domain_box": cfg.explicit_domain_box.model_dump(mode="json") if cfg.explicit_domain_box else None,
        "explicit_boi_box": cfg.explicit_boi_box.model_dump(mode="json") if cfg.explicit_boi_box else None,
        "wall_name": cfg.wall_name,
        "fluid_body_name": cfg.fluid_body_name,
        "boi_name": cfg.boi_name,
        "symmetry_plane_tol": cfg.symmetry_plane_tol,
        "share_topology": cfg.share_topology,
        "input_path": str(Path(input_path).resolve()),
        "output_path": str(out_geom.resolve()),
        "geom_json_path": str(geom_json.resolve()),
        "log_path": str(sc_log.resolve()),
    }
    atomic_write_json(params_path, params)
    script_path.write_text(render_spaceclaim_script(params_path), encoding="utf-8")

    manifest.domain_config = cfg
    store.save_manifest(manifest)

    return {
        "script_path": str(script_path),
        "params_path": str(params_path),
        "output_geometry": str(out_geom),
        "geom_json_path": str(geom_json),
        "log_path": str(sc_log),
        "workdir": str(cdir / "geometry"),
    }


def build_spaceclaim_command(script_path: str, spaceclaim_exe: str) -> list[str]:
    return [
        spaceclaim_exe,
        f"/RunScript={script_path}",
        "/Headless=True",
        "/Splash=False",
        "/ExitAfterScript=True",
    ]


def run_domain_step_blocking(
    store: CaseStore,
    jm: JobManager,
    job_id: str,
    case_id: str,
    config: Optional[DomainConfig] = None,
) -> Dict[str, Any]:
    """Execute SpaceClaim inside an already-locked pipeline job."""
    env = detect_ansys_installations(store.runs_dir)
    if not env.spaceclaim_available or not env.spaceclaim_exe:
        raise RuntimeError("SpaceClaim.exe not found on this machine.")

    prep = prepare_domain_job(store, case_id, config)
    cmd = build_spaceclaim_command(prep["script_path"], env.spaceclaim_exe)
    store.update_stage(case_id, "domain", "running")
    rc = jm.run_subprocess_tracked(
        job_id, cmd, Path(prep["workdir"]), Path(prep["log_path"])
    )
    if rc != 0 or not Path(prep["output_geometry"]).exists():
        store.update_stage(case_id, "domain", "failed")
        raise RuntimeError(f"SpaceClaim domain build failed (rc={rc}). See {prep['log_path']}")

    store.update_stage(case_id, "domain", "done", geometry_file=prep["output_geometry"])
    return prep


def launch_domain_job(
    store: CaseStore,
    jm: JobManager,
    case_id: str,
    config: Optional[DomainConfig] = None,
    dry_run: bool = False,
    wait_seconds: float = 0.0,
) -> Dict[str, Any]:
    """Prepare and optionally submit async SpaceClaim domain job."""
    prep = prepare_domain_job(store, case_id, config)
    env = detect_ansys_installations(store.runs_dir)
    sc_exe = env.spaceclaim_exe or "SpaceClaim.exe"
    cmd = build_spaceclaim_command(prep["script_path"], sc_exe)
    if dry_run:
        return {"dry_run": True, "command": cmd, **prep}

    if not env.spaceclaim_available:
        raise RuntimeError("SpaceClaim.exe not found on this machine. Check check_ansys_environment.")

    store.update_stage(case_id, "domain", "running")

    def _on_ok() -> Dict[str, Any]:
        if not Path(prep["output_geometry"]).exists():
            store.update_stage(case_id, "domain", "failed")
            raise RuntimeError(f"Expected geometry file not written: {prep['output_geometry']}")
        store.update_stage(case_id, "domain", "done", geometry_file=prep["output_geometry"])
        return prep

    def _on_fail(_err: str) -> None:
        store.update_stage(case_id, "domain", "failed")

    rec = jm.submit_subprocess_job(
        case_id=case_id,
        stage="domain",
        cmd=cmd,
        workdir=Path(prep["workdir"]),
        log_file=Path(prep["log_path"]),
        on_success=_on_ok,
        on_failure=_on_fail,
        wait_seconds=wait_seconds,
    )
    return rec.model_dump(mode="json")
