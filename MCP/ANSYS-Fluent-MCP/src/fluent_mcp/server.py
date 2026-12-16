"""ANSYS Fluent & SpaceClaim MCP Server (Stdio transport)."""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from mcp.server.mcpserver import MCPServer

from fluent_mcp.case_store import CaseStore
from fluent_mcp.config import FLUID_PRESETS, SOLID_PRESETS, detect_ansys_installations, get_runs_dir
from fluent_mcp.diagnostics import diagnose_case
from fluent_mcp.job_manager import BusyJobError, get_job_manager
from fluent_mcp.runners.meshing import launch_mesh_job, run_mesh_step_blocking
from fluent_mcp.runners.postprocess import postprocess_case
from fluent_mcp.runners.solver import launch_export_job, launch_solve_job, run_solve_step_blocking
from fluent_mcp.runners.spaceclaim import launch_domain_job, run_domain_step_blocking
from fluent_mcp.runners.sweep import run_sweep_blocking
from fluent_mcp.schemas import (
    DomainConfig,
    ExportConfig,
    MeshConfig,
    PostProcessConfig,
    ProblemType,
    SolverConfig,
    SweepConfig,
)
from fluent_mcp.templates.registry import get_template_registry

# Configure logging strictly to stderr so stdout remains clean for MCP JSON-RPC.
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    stream=sys.stderr,
)
logger = logging.getLogger("fluent_mcp.server")

mcp = MCPServer(
    "ansys-fluent-mcp",
    instructions=(
        "ANSYS SpaceClaim & Fluent CFD automation server. "
        "Start by checking environment with check_ansys_environment or creating a case with create_cfd_case. "
        "Long-running SpaceClaim/Fluent stages run asynchronously and return a job_id; "
        "poll them with get_job_status until completed."
    ),
)


def _store() -> CaseStore:
    return CaseStore(get_runs_dir())


def _jm():
    return get_job_manager(get_runs_dir())


@mcp.tool()
def check_ansys_environment() -> Dict[str, Any]:
    """Detect local ANSYS Fluent & SpaceClaim executables, CPU count, and runs directory."""
    return detect_ansys_installations(get_runs_dir()).model_dump(mode="json")


@mcp.tool()
def list_templates_and_presets() -> Dict[str, Any]:
    """List supported/reserved CFD problem templates, fluid presets, and solid material presets."""
    return {
        "templates": get_template_registry(),
        "fluid_presets": {k: v.model_dump(mode="json") for k, v in FLUID_PRESETS.items()},
        "solid_presets": {k: v.model_dump(mode="json") for k, v in SOLID_PRESETS.items()},
    }


@mcp.tool()
def create_cfd_case(
    case_id: Optional[str] = None,
    problem_type: str = "external_aero",
    input_step_file: Optional[str] = None,
    geometry_file: Optional[str] = None,
    mesh_file: Optional[str] = None,
    case_data_file: Optional[str] = None,
    description: str = "",
    copy_inputs: bool = True,
) -> Dict[str, Any]:
    """Create an isolated CFD case folder under runs/<case_id>/ and stage input CAD/mesh/case files."""
    ptype = ProblemType(problem_type)
    manifest = _store().create_case(
        case_id=case_id,
        problem_type=ptype,
        input_step_file=input_step_file,
        geometry_file=geometry_file,
        mesh_file=mesh_file,
        case_data_file=case_data_file,
        description=description,
        copy_inputs=copy_inputs,
    )
    return {
        "case_id": manifest.case_id,
        "case_dir": str(_store().case_dir(manifest.case_id)),
        "manifest": manifest.model_dump(mode="json"),
    }


@mcp.tool()
def build_fluid_domain(
    case_id: str,
    domain_config: Optional[Dict[str, Any]] = None,
    dry_run: bool = False,
    wait_seconds: float = 0.0,
) -> Dict[str, Any]:
    """Run headless SpaceClaim V252 to create fluid domain, BOI wake region, Named Selections, and geom_info.json."""
    store = _store()
    manifest = store.load_manifest(case_id)
    if domain_config is not None:
        cfg_data = dict(domain_config)
        cfg_data.setdefault("problem_type", manifest.problem_type.value)
        cfg = DomainConfig.model_validate(cfg_data)
    else:
        cfg = None
    try:
        return launch_domain_job(store, _jm(), case_id, config=cfg, dry_run=dry_run, wait_seconds=wait_seconds)
    except BusyJobError as exc:
        return {"error": str(exc), "active_job_id": exc.active_job_id, "active_stage": exc.active_stage}


@mcp.tool()
def generate_mesh(
    case_id: str,
    mesh_config: Optional[Dict[str, Any]] = None,
    dry_run: bool = False,
    wait_seconds: float = 0.0,
) -> Dict[str, Any]:
    """Run Fluent Meshing Watertight Geometry workflow to generate poly-hexcore volume mesh (.msh.h5)."""
    store = _store()
    manifest = store.load_manifest(case_id)
    if mesh_config is not None:
        cfg_data = dict(mesh_config)
        cfg_data.setdefault("problem_type", manifest.problem_type.value)
        cfg = MeshConfig.model_validate(cfg_data)
    else:
        cfg = None
    try:
        return launch_mesh_job(store, _jm(), case_id, config=cfg, dry_run=dry_run, wait_seconds=wait_seconds)
    except BusyJobError as exc:
        return {"error": str(exc), "active_job_id": exc.active_job_id, "active_stage": exc.active_stage}


@mcp.tool()
def run_fluent_solver(
    case_id: str,
    solver_config: Optional[Dict[str, Any]] = None,
    velocity_ms: Optional[float] = None,
    aoa_deg: Optional[float] = None,
    fluid_preset: Optional[str] = None,
    iterations: Optional[int] = None,
    cores: Optional[int] = None,
    dry_run: bool = False,
    wait_seconds: float = 0.0,
) -> Dict[str, Any]:
    """Run Fluent Solver (external_aero, internal_flow, or heat_transfer_cht), save .cas.h5/.dat.h5, and export data."""
    store = _store()
    manifest = store.load_manifest(case_id)
    if solver_config is not None:
        cfg_data = dict(solver_config)
        cfg_data.setdefault("problem_type", manifest.problem_type.value)
        cfg = SolverConfig.model_validate(cfg_data)
    else:
        cfg = SolverConfig(problem_type=manifest.problem_type)

    if velocity_ms is not None:
        cfg.inlet.velocity_ms = velocity_ms
    if aoa_deg is not None:
        cfg.inlet.aoa_deg = aoa_deg
    if fluid_preset is not None:
        cfg.fluid_preset = fluid_preset
    if iterations is not None:
        cfg.iterations = iterations
    if cores is not None:
        cfg.cores = cores

    try:
        return launch_solve_job(store, _jm(), case_id, config=cfg, dry_run=dry_run, wait_seconds=wait_seconds)
    except BusyJobError as exc:
        return {"error": str(exc), "active_job_id": exc.active_job_id, "active_stage": exc.active_stage}


@mcp.tool()
def export_fluent_results(
    case_id: str,
    export_config: Optional[Dict[str, Any]] = None,
    dry_run: bool = False,
    wait_seconds: float = 0.0,
) -> Dict[str, Any]:
    """Load an existing .cas.h5/.dat.h5 and re-export forces, y+, flux/thermal stats, and surface CSV fields."""
    store = _store()
    manifest = store.load_manifest(case_id)
    if export_config is not None:
        cfg_data = dict(export_config)
        cfg_data.setdefault("problem_type", manifest.problem_type.value)
        cfg = ExportConfig.model_validate(cfg_data)
    else:
        cfg = None
    try:
        return launch_export_job(store, _jm(), case_id, config=cfg, dry_run=dry_run, wait_seconds=wait_seconds)
    except BusyJobError as exc:
        return {"error": str(exc), "active_job_id": exc.active_job_id, "active_stage": exc.active_stage}


@mcp.tool()
def postprocess_and_plot(
    case_id: str,
    postprocess_config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Parse solver outputs, compute aerodynamic/thermal KPIs, generate PNG plots, and run quality diagnostics."""
    store = _store()
    manifest = store.load_manifest(case_id)
    if postprocess_config is not None:
        cfg_data = dict(postprocess_config)
        cfg_data.setdefault("problem_type", manifest.problem_type.value)
        cfg = PostProcessConfig.model_validate(cfg_data)
    else:
        cfg = None
    return postprocess_case(store, case_id, config=cfg)


@mcp.tool()
def diagnose_cfd_case(
    case_id: str,
    target_yplus_regime: str = "wall_function",
    custom_yplus_range: Optional[List[float]] = None,
) -> Dict[str, Any]:
    """Run automated CFD quality diagnostics (mesh quality, residuals, monitor stability, y+ tuning, conservation)."""
    store = _store()
    manifest = store.load_manifest(case_id)
    cdir = store.case_dir(case_id)
    report = diagnose_case(
        cdir,
        manifest=manifest,
        target_yplus_regime=target_yplus_regime,
        custom_yplus_range=custom_yplus_range,
    )
    store.update_stage(case_id, "diagnosed", report.overall_status, latest_diagnostics=report)
    return report.model_dump(mode="json")


@mcp.tool()
def run_full_cfd_pipeline(
    case_id: str,
    start_from: str = "domain",
    domain_config: Optional[Dict[str, Any]] = None,
    mesh_config: Optional[Dict[str, Any]] = None,
    solver_config: Optional[Dict[str, Any]] = None,
    postprocess_config: Optional[Dict[str, Any]] = None,
    wait_seconds: float = 0.0,
) -> Dict[str, Any]:
    """Run the end-to-end CFD pipeline asynchronously (domain -> mesh -> solve -> postprocess), or resume from any stage."""
    store = _store()
    jm = _jm()
    manifest = store.load_manifest(case_id)
    cdir = store.case_dir(case_id)

    stages = ["domain", "mesh", "solve", "postprocess"]
    if start_from not in stages:
        raise ValueError(f"start_from must be one of {stages}")
    start_idx = stages.index(start_from)

    d_cfg = DomainConfig.model_validate({**domain_config, "problem_type": manifest.problem_type.value}) if domain_config else None
    m_cfg = MeshConfig.model_validate({**mesh_config, "problem_type": manifest.problem_type.value}) if mesh_config else None
    s_cfg = SolverConfig.model_validate({**solver_config, "problem_type": manifest.problem_type.value}) if solver_config else None
    p_cfg = PostProcessConfig.model_validate({**postprocess_config, "problem_type": manifest.problem_type.value}) if postprocess_config else None

    target_iters = s_cfg.iterations if s_cfg else (manifest.solver_config.iterations if manifest.solver_config else 400)

    def _pipeline(job_id: str) -> Dict[str, Any]:
        completed: List[str] = []
        outputs: Dict[str, Any] = {}

        if start_idx <= 0:
            jm.update_record(job_id, current_substage="domain", workdir=str(cdir / "geometry"), log_file=str(cdir / "logs" / "sc_log.txt"))
            outputs["domain"] = run_domain_step_blocking(store, jm, job_id, case_id, d_cfg)
            completed.append("domain")
            jm.update_record(job_id, completed_substages=list(completed))

        if start_idx <= 1:
            jm.update_record(job_id, current_substage="mesh", workdir=str(cdir / "mesh"), log_file=str(cdir / "logs" / "mesh_py.log"))
            outputs["mesh"] = run_mesh_step_blocking(store, jm, job_id, case_id, m_cfg)
            completed.append("mesh")
            jm.update_record(job_id, completed_substages=list(completed))

        if start_idx <= 2:
            jm.update_record(job_id, current_substage="solve", workdir=str(cdir / "solver"), log_file=str(cdir / "logs" / "solve_py.log"))
            outputs["solve"] = run_solve_step_blocking(store, jm, job_id, case_id, s_cfg)
            completed.append("solve")
            jm.update_record(job_id, completed_substages=list(completed))

        jm.update_record(job_id, current_substage="postprocess")
        outputs["postprocess"] = postprocess_case(store, case_id, p_cfg)
        completed.append("postprocess")
        jm.update_record(job_id, completed_substages=list(completed))
        return outputs

    try:
        rec = jm.submit_callable_job(
            case_id=case_id,
            stage="pipeline",
            fn=_pipeline,
            workdir=cdir / "solver",
            log_file=cdir / "logs" / "solve_py.log",
            target_iterations=target_iters,
            wait_seconds=wait_seconds,
        )
        return rec.model_dump(mode="json")
    except BusyJobError as exc:
        return {"error": str(exc), "active_job_id": exc.active_job_id, "active_stage": exc.active_stage}


@mcp.tool()
def run_parameter_sweep(
    case_id: str,
    sweep_config: Dict[str, Any],
    wait_seconds: float = 0.0,
) -> Dict[str, Any]:
    """Reuse an existing mesh across multiple operating points (speeds, AoA, heat fluxes) and plot comparisons."""
    store = _store()
    jm = _jm()
    manifest = store.load_manifest(case_id)
    cdir = store.case_dir(case_id)

    cfg_data = dict(sweep_config)
    base_sc = dict(cfg_data.get("base_solver_config") or {})
    base_sc.setdefault("problem_type", manifest.problem_type.value)
    cfg_data["base_solver_config"] = base_sc
    pp_cfg = dict(cfg_data.get("postprocess_config") or {})
    pp_cfg.setdefault("problem_type", manifest.problem_type.value)
    cfg_data["postprocess_config"] = pp_cfg

    sw_cfg = SweepConfig.model_validate(cfg_data)
    try:
        rec = jm.submit_callable_job(
            case_id=case_id,
            stage="sweep",
            fn=lambda jid: run_sweep_blocking(store, jm, jid, case_id, sw_cfg),
            workdir=cdir / "sweeps",
            log_file=cdir / "logs" / f"sweep_{sw_cfg.sweep_name}.log",
            target_iterations=sw_cfg.base_solver_config.iterations,
            wait_seconds=wait_seconds,
        )
        return rec.model_dump(mode="json")
    except BusyJobError as exc:
        return {"error": str(exc), "active_job_id": exc.active_job_id, "active_stage": exc.active_stage}


@mcp.tool()
def get_job_status(job_id: str, tail_lines: int = 40) -> Dict[str, Any]:
    """Check status, log tail, and live Fluent iteration/residual/monitor progress for an async job."""
    return _jm().get_job_status(job_id, tail_lines=tail_lines)


@mcp.tool()
def cancel_job(job_id: str) -> Dict[str, Any]:
    """Cancel a running ANSYS job, terminate its process tree, and clean up MPI processes."""
    return _jm().cancel_job(job_id)


@mcp.tool()
def list_cases() -> Dict[str, Any]:
    """List all CFD cases under runs/ with status, diagnostics, and summary metrics."""
    cases = _store().list_cases()
    return {"runs_dir": str(get_runs_dir()), "count": len(cases), "cases": cases}


@mcp.resource("cfd://cases")
def resource_cases() -> str:
    """JSON list of all CFD cases."""
    return json.dumps(list_cases(), indent=2, ensure_ascii=False)


@mcp.resource("cfd://cases/{case_id}/summary")
def resource_case_summary(case_id: str) -> str:
    """Read cfd_summary.json or manifest for a case."""
    store = _store()
    cdir = store.case_dir(case_id)
    summary_p = cdir / "post" / "cfd_summary.json"
    if summary_p.exists():
        return summary_p.read_text(encoding="utf-8")
    return json.dumps(store.load_manifest(case_id).model_dump(mode="json"), indent=2, ensure_ascii=False)


@mcp.resource("cfd://cases/{case_id}/logs/{stage}")
def resource_case_logs(case_id: str, stage: str) -> str:
    """Read tail of log file for stage (domain|mesh|solve|export|transcript)."""
    cdir = _store().case_dir(case_id)
    logs_dir = cdir / "logs"
    mapping = {
        "domain": logs_dir / "sc_log.txt",
        "mesh": logs_dir / "mesh_py.log",
        "solve": logs_dir / "solve_py.log",
        "export": logs_dir / "export_py.log",
    }
    if stage == "transcript":
        trns = sorted((cdir / "solver").glob("*.trn")) + sorted(logs_dir.glob("*.trn"))
        if not trns:
            return "No transcript files found."
        target = max(trns, key=lambda p: p.stat().st_mtime)
    elif stage in mapping:
        target = mapping[stage]
    else:
        return f"Unknown log stage '{stage}'. Valid: domain, mesh, solve, export, transcript."

    if not target.exists():
        return f"Log file does not exist yet: {target}"
    lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(lines[-200:])


def main() -> None:
    """Run the MCP server over Stdio."""
    logger.info("Starting ansys-fluent-mcp over stdio (runs_dir=%s)", get_runs_dir())
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
