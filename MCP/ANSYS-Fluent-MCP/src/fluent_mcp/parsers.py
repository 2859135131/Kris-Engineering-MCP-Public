"""Parsers for ANSYS Fluent transcripts, reports, logs, and CSV exports."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import numpy as np


def parse_force_report(path: Path) -> Dict[str, Any]:
    """Parse a Fluent force report file (second direction-vector Net line + optional 3D Net)."""
    txt = path.read_text(encoding="utf-8", errors="ignore")
    lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]

    scalar_net: Optional[Dict[str, float]] = None
    vector_net: Optional[Dict[str, List[float]]] = None

    for ln in reversed(lines):
        if ln.startswith("Net"):
            if "(" not in ln:
                parts = ln.split()
                if len(parts) >= 7:
                    scalar_net = {
                        "pressure_n": float(parts[1]),
                        "viscous_n": float(parts[2]),
                        "total_n": float(parts[3]),
                        "cp": float(parts[4]),
                        "cv": float(parts[5]),
                        "ctot": float(parts[6]),
                    }
                    break
            elif vector_net is None:
                vecs = re.findall(r"\(([^)]+)\)", ln)
                if len(vecs) >= 6:
                    parsed_vecs = [[float(x) for x in v.split()] for v in vecs[:6]]
                    vector_net = {
                        "pressure_vec_n": parsed_vecs[0],
                        "viscous_vec_n": parsed_vecs[1],
                        "total_vec_n": parsed_vecs[2],
                        "cp_vec": parsed_vecs[3],
                        "cv_vec": parsed_vecs[4],
                        "ctot_vec": parsed_vecs[5],
                    }

    if scalar_net is None:
        raise ValueError(f"Could not parse scalar Net force line from {path}")

    if vector_net is not None:
        scalar_net.update(vector_net)
    return scalar_net


def parse_yplus_stats(path: Path) -> Dict[str, Any]:
    """Parse Fluent surface integral y+ and wall area stats for any wall zone."""
    txt = path.read_text(encoding="utf-8", errors="ignore")
    lines = [ln.rstrip() for ln in txt.splitlines()]

    sections = {
        "area_weighted_avg_yplus": "Area-Weighted Average",
        "facet_min_yplus": "Minimum of Facet Values",
        "facet_max_yplus": "Maximum of Facet Values",
        "wall_area_m2": "Area",
    }

    result: Dict[str, Any] = {"zones": {}}
    current_key: Optional[str] = None
    in_table = False

    for ln in lines:
        stripped = ln.strip()
        if not stripped:
            in_table = False
            continue

        matched_header = False
        for key, header in sections.items():
            if stripped == header or stripped.startswith(header + " "):
                current_key = key
                in_table = False
                matched_header = True
                break
        if matched_header:
            continue

        if current_key and set(stripped.replace(" ", "")) <= {"-"}:
            in_table = True
            continue

        if current_key and in_table:
            m = re.match(r"^(\S+)\s+([-+]?\d+(?:\.\d+)?(?:[Ee][-+]?\d+)?)$", stripped)
            if m:
                zone_name = m.group(1)
                val = float(m.group(2))
                result["zones"].setdefault(zone_name, {})[current_key] = val
                if current_key not in result:
                    result[current_key] = val

    if not result["zones"]:
        raise ValueError(f"Could not parse y+ statistics from {path}")
    return result


def parse_history_file(path: Path, tail_window: int = 200) -> Dict[str, Any]:
    """Parse Fluent .out report file into iterations, values, and tail stability metrics."""
    rows: List[Tuple[int, float]] = []
    for ln in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        s = ln.strip()
        if not s or s.startswith("(") or s.startswith('"'):
            continue
        parts = s.split()
        if len(parts) >= 2:
            try:
                rows.append((int(float(parts[0])), float(parts[1])))
            except ValueError:
                continue

    if not rows:
        raise ValueError(f"No numeric data rows found in {path}")

    arr = np.array(rows, dtype=float)
    iters = arr[:, 0]
    vals = arr[:, 1]
    w = min(tail_window, len(vals))
    tail = vals[-w:]
    mean_tail = float(np.mean(tail))
    std_tail = float(np.std(tail))
    rel_std_pct = (std_tail / abs(mean_tail) * 100.0) if abs(mean_tail) > 1e-12 else 0.0

    # Compare first half vs second half of the tail window to detect drift
    half = max(1, w // 2)
    mean_first_half = float(np.mean(tail[:half]))
    mean_second_half = float(np.mean(tail[-half:]))
    drift_pct = (
        abs(mean_second_half - mean_first_half) / abs(mean_tail) * 100.0
        if abs(mean_tail) > 1e-12
        else 0.0
    )

    return {
        "count": len(vals),
        "iterations": iters,
        "values": vals,
        "last_iter": int(iters[-1]),
        "last_value": float(vals[-1]),
        "tail_window": w,
        "mean_tail": mean_tail,
        "std_tail": std_tail,
        "rel_std_pct": rel_std_pct,
        "drift_pct": drift_pct,
    }


def parse_fluent_transcript(path: Path) -> Dict[str, Any]:
    """Parse Fluent .trn transcript for cell counts, orthogonal quality, residuals, cleanup scripts, and errors."""
    txt = path.read_text(encoding="utf-8", errors="ignore")
    lines = txt.splitlines()

    headers: List[str] = []
    latest_iter: Optional[int] = None
    latest_residuals: Dict[str, float] = {}
    cell_count: Optional[int] = None
    face_count: Optional[int] = None
    node_count: Optional[int] = None
    min_ortho_quality: Optional[float] = None
    max_aspect_ratio: Optional[float] = None
    cleanup_script: Optional[str] = None
    errors: List[str] = []

    for ln in lines:
        s = ln.strip()
        if not s:
            continue

        if "Cleanup script file is" in s:
            cleanup_script = s.split("Cleanup script file is", 1)[1].strip().replace("\\\\", "\\")

        # Mesh counts in Writing/Checking blocks
        m_cell = re.search(r"(\d+)\s+cells,\s+\d+\s+zone", s)
        if m_cell:
            cell_count = int(m_cell.group(1))
        m_face = re.search(r"(\d+)\s+faces,\s+\d+\s+zone", s)
        if m_face:
            face_count = int(m_face.group(1))
        m_node = re.search(r"(\d+)\s+nodes,\s+\d+\s+zone", s)
        if m_node:
            node_count = int(m_node.group(1))

        # Mesh quality outputs from mesh/check or mesh/quality
        m_ortho = re.search(r"Minimum Orthogonal Quality\s*[=:]\s*([-+]?\d+(?:\.\d+)?(?:[Ee][-+]?\d+)?)", s, re.I)
        if m_ortho:
            min_ortho_quality = float(m_ortho.group(1))
        m_ar = re.search(r"Maximum Aspect Ratio\s*[=:]\s*([-+]?\d+(?:\.\d+)?(?:[Ee][-+]?\d+)?)", s, re.I)
        if m_ar:
            max_aspect_ratio = float(m_ar.group(1))

        # Residual table header
        if s.startswith("iter ") and "continuity" in s:
            headers = s.split()
            continue

        # Residual row
        if headers and re.match(r"^\d+\s+[-+]?\d", s):
            parts = s.split()
            # Exclude 'time/iter' column if present at end
            num_cols = len(headers) - (1 if headers[-1] == "time/iter" else 0)
            if len(parts) >= num_cols:
                try:
                    latest_iter = int(parts[0])
                    res_map: Dict[str, float] = {}
                    for col_name, val_str in zip(headers[1:num_cols], parts[1:num_cols]):
                        res_map[col_name] = float(val_str)
                    latest_residuals = res_map
                except ValueError:
                    pass

        if s.startswith("Error:") or "SOLVE_ERROR:" in s or "MESH_ERROR:" in s:
            errors.append(s)

    return {
        "latest_iter": latest_iter,
        "latest_residuals": latest_residuals,
        "cell_count": cell_count,
        "face_count": face_count,
        "node_count": node_count,
        "min_orthogonal_quality": min_ortho_quality,
        "max_aspect_ratio": max_aspect_ratio,
        "cleanup_script": cleanup_script,
        "errors": errors,
    }


def parse_mesh_log(path: Path) -> Dict[str, Any]:
    """Parse Fluent Meshing python log for zones, quality metrics, and completion status."""
    txt = path.read_text(encoding="utf-8", errors="ignore")
    data: Dict[str, Any] = {
        "done_ok": "MESH_DONE_OK" in txt,
        "has_error": "MESH_ERROR:" in txt,
        "objects": [],
        "face_zones": [],
        "cell_zones": [],
        "min_orthogonal_quality": None,
        "cell_count": None,
    }

    for ln in txt.splitlines():
        s = ln.strip()
        for prefix, key in [
            ("Objects:", "objects"),
            ("Final FaceZones:", "face_zones"),
            ("Final CellZones:", "cell_zones"),
        ]:
            if s.startswith(prefix):
                raw = s[len(prefix) :].strip()
                try:
                    data[key] = ast.literal_eval(raw)
                except Exception:
                    pass
        m_ortho = re.search(r"Minimum Orthogonal Quality\s*[=:]\s*([-+]?\d+(?:\.\d+)?(?:[Ee][-+]?\d+)?)", s, re.I)
        if m_ortho:
            data["min_orthogonal_quality"] = float(m_ortho.group(1))
        m_cells = re.search(r"Cell count\s*[=:]\s*(\d+)", s, re.I)
        if m_cells:
            data["cell_count"] = int(m_cells.group(1))

    return data


def parse_flux_report(path: Path) -> Dict[str, Any]:
    """Parse Fluent mass flow or heat transfer flux report."""
    txt = path.read_text(encoding="utf-8", errors="ignore")
    zones: Dict[str, float] = {}
    net_val: Optional[float] = None
    unit: Optional[str] = None

    m_unit = re.search(r"\((kg/s|W|w)\)", txt)
    if m_unit:
        unit = m_unit.group(1)

    for ln in txt.splitlines():
        s = ln.strip()
        m = re.match(r"^(\S+)\s+([-+]?\d+(?:\.\d+)?(?:[Ee][-+]?\d+)?)$", s)
        if m:
            key, val = m.group(1), float(m.group(2))
            if key.lower() == "net":
                net_val = val
            else:
                zones[key] = val

    return {"zones": zones, "net": net_val, "unit": unit}


def parse_thermal_stats(path: Path) -> Dict[str, Any]:
    """Parse Fluent thermal surface integrals (area-weighted avg / min / max temperature or heat flux)."""
    txt = path.read_text(encoding="utf-8", errors="ignore")
    lines = [ln.rstrip() for ln in txt.splitlines()]
    current_stat: Optional[str] = None
    in_table = False
    stats: Dict[str, Dict[str, float]] = {}

    for ln in lines:
        s = ln.strip()
        if not s:
            in_table = False
            continue
        if any(h in s for h in ("Area-Weighted Average", "Facet Maximum", "Maximum of Facet Values", "Facet Minimum", "Minimum of Facet Values")):
            current_stat = s
            in_table = False
            continue
        if current_stat and set(s.replace(" ", "")) <= {"-"}:
            in_table = True
            continue
        if current_stat and in_table:
            m = re.match(r"^(\S+)\s+([-+]?\d+(?:\.\d+)?(?:[Ee][-+]?\d+)?)$", s)
            if m:
                stats.setdefault(current_stat, {})[m.group(1)] = float(m.group(2))

    return stats


def load_fluent_csv(path: Path) -> Dict[str, np.ndarray]:
    """Load comma-delimited Fluent ASCII field export into column arrays."""
    with path.open("r", encoding="utf-8", errors="ignore") as f:
        header = [h.strip() for h in f.readline().split(",")]
    data = np.loadtxt(path, delimiter=",", skiprows=1)
    if data.ndim == 1:
        data = data.reshape(1, -1)
    return {col: data[:, idx] for idx, col in enumerate(header)}
