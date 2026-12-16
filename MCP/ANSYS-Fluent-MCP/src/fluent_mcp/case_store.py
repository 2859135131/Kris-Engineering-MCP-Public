"""Persistent case directory and manifest management."""

from __future__ import annotations

import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from fluent_mcp.config import get_runs_dir
from fluent_mcp.schemas import CaseManifest, ProblemType

CASE_SUBDIRS = ("scripts", "logs", "geometry", "mesh", "solver", "post", "sweeps")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sanitize_case_id(raw_id: str) -> str:
    """Sanitize a case_id into a safe filesystem directory name."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_id.strip()).strip("._-")
    if not cleaned:
        raise ValueError("case_id must contain at least one alphanumeric character")
    return cleaned


def atomic_write_json(path: Path, payload: Any) -> None:
    """Atomically write JSON via temporary file replacement."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


class CaseStore:
    """Manages CFD case folders under runs/<case_id>/."""

    def __init__(self, runs_dir: Optional[Path] = None) -> None:
        self.runs_dir = Path(runs_dir) if runs_dir else get_runs_dir()
        self.runs_dir.mkdir(parents=True, exist_ok=True)

    def case_dir(self, case_id: str) -> Path:
        return self.runs_dir / sanitize_case_id(case_id)

    def manifest_path(self, case_id: str) -> Path:
        return self.case_dir(case_id) / "manifest.json"

    def ensure_subdirs(self, case_id: str) -> Path:
        cdir = self.case_dir(case_id)
        cdir.mkdir(parents=True, exist_ok=True)
        for sub in CASE_SUBDIRS:
            (cdir / sub).mkdir(parents=True, exist_ok=True)
        return cdir

    def create_case(
        self,
        case_id: Optional[str] = None,
        problem_type: ProblemType = ProblemType.EXTERNAL_AERO,
        input_step_file: Optional[str] = None,
        geometry_file: Optional[str] = None,
        mesh_file: Optional[str] = None,
        case_data_file: Optional[str] = None,
        description: str = "",
        copy_inputs: bool = True,
    ) -> CaseManifest:
        if not case_id:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            case_id = f"{problem_type.value}_{stamp}"
        cid = sanitize_case_id(case_id)
        cdir = self.ensure_subdirs(cid)
        if self.manifest_path(cid).exists():
            raise FileExistsError(f"Case '{cid}' already exists at {cdir}")

        staged_step = self._stage_input(input_step_file, cdir / "geometry", copy_inputs)
        staged_geom = self._stage_input(geometry_file, cdir / "geometry", copy_inputs)
        staged_mesh = self._stage_input(mesh_file, cdir / "mesh", copy_inputs)
        staged_case = self._stage_input(case_data_file, cdir / "solver", copy_inputs)

        now = _utc_now_iso()
        manifest = CaseManifest(
            case_id=cid,
            created_at=now,
            updated_at=now,
            problem_type=problem_type,
            description=description,
            input_step_file=staged_step,
            geometry_file=staged_geom,
            mesh_file=staged_mesh,
            case_data_file=staged_case,
            stage_status={"created": "done"},
        )
        self.save_manifest(manifest)
        return manifest

    def _stage_input(self, src_path: Optional[str], dest_dir: Path, copy_inputs: bool) -> Optional[str]:
        if not src_path:
            return None
        src = Path(src_path)
        if not src.exists():
            raise FileNotFoundError(f"Input file does not exist: {src}")
        if not copy_inputs:
            return str(src.resolve())
        dest = dest_dir / src.name
        if src.resolve() != dest.resolve():
            shutil.copy2(src, dest)
            # If staging .cas.h5, also copy companion .dat.h5 if present
            if src.name.endswith(".cas.h5"):
                dat_src = Path(str(src)[: -len(".cas.h5")] + ".dat.h5")
                if dat_src.exists():
                    shutil.copy2(dat_src, dest_dir / dat_src.name)
        return str(dest.resolve())

    def load_manifest(self, case_id: str) -> CaseManifest:
        mpath = self.manifest_path(case_id)
        if not mpath.exists():
            raise FileNotFoundError(f"Case '{case_id}' not found (expected {mpath})")
        data = json.loads(mpath.read_text(encoding="utf-8"))
        return CaseManifest.model_validate(data)

    def save_manifest(self, manifest: CaseManifest) -> CaseManifest:
        manifest.updated_at = _utc_now_iso()
        atomic_write_json(self.manifest_path(manifest.case_id), manifest.model_dump(mode="json"))
        return manifest

    def update_stage(self, case_id: str, stage: str, status: str, **updates: Any) -> CaseManifest:
        manifest = self.load_manifest(case_id)
        manifest.stage_status[stage] = status
        for key, val in updates.items():
            if hasattr(manifest, key):
                setattr(manifest, key, val)
        return self.save_manifest(manifest)

    def list_cases(self) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        if not self.runs_dir.exists():
            return results
        for child in sorted(self.runs_dir.iterdir()):
            if not child.is_dir() or child.name.startswith("_"):
                continue
            mpath = child / "manifest.json"
            if not mpath.exists():
                continue
            try:
                m = CaseManifest.model_validate_json(mpath.read_text(encoding="utf-8"))
                results.append(
                    {
                        "case_id": m.case_id,
                        "problem_type": m.problem_type.value,
                        "description": m.description,
                        "updated_at": m.updated_at,
                        "stage_status": m.stage_status,
                        "diagnostics_status": m.latest_diagnostics.overall_status if m.latest_diagnostics else None,
                        "summary": m.latest_summary,
                        "case_dir": str(child),
                    }
                )
            except Exception as exc:
                results.append({"case_id": child.name, "error": str(exc)})
        return results
