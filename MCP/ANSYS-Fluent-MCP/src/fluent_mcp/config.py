"""Configuration, ANSYS path detection, and material presets."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from fluent_mcp.schemas import AnsysEnvironment, MaterialSpec

DEFAULT_CORES = 8
PACKAGE_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RUNS_DIR = PACKAGE_ROOT / "runs"

FLUID_PRESETS: Dict[str, MaterialSpec] = {
    "titan_n2_1km": MaterialSpec(
        name="titan-n2-1km",
        kind="fluid",
        density=5.1453,
        viscosity=6.14e-6,
        specific_heat=1040.0,
        thermal_conductivity=0.0092,
        operating_pressure=139700.0,
        reference_temperature=93.65,
    ),
    "earth_air_sea_level": MaterialSpec(
        name="earth-air-sea-level",
        kind="fluid",
        density=1.225,
        viscosity=1.7894e-5,
        specific_heat=1006.43,
        thermal_conductivity=0.0242,
        operating_pressure=101325.0,
        reference_temperature=288.15,
    ),
    "mars_co2_surface": MaterialSpec(
        name="mars-co2-surface",
        kind="fluid",
        density=0.020,
        viscosity=1.13e-5,
        specific_heat=735.0,
        thermal_conductivity=0.0105,
        operating_pressure=610.0,
        reference_temperature=210.0,
    ),
    "water_20c": MaterialSpec(
        name="water-20c",
        kind="fluid",
        density=998.2,
        viscosity=1.003e-3,
        specific_heat=4182.0,
        thermal_conductivity=0.6,
        operating_pressure=101325.0,
        reference_temperature=293.15,
    ),
}

SOLID_PRESETS: Dict[str, MaterialSpec] = {
    "aluminum_6061": MaterialSpec(
        name="aluminum-6061",
        kind="solid",
        density=2700.0,
        viscosity=None,
        specific_heat=896.0,
        thermal_conductivity=167.0,
    ),
    "copper": MaterialSpec(
        name="copper",
        kind="solid",
        density=8960.0,
        viscosity=None,
        specific_heat=385.0,
        thermal_conductivity=398.0,
    ),
    "stainless_steel_304": MaterialSpec(
        name="stainless-steel-304",
        kind="solid",
        density=7900.0,
        viscosity=None,
        specific_heat=500.0,
        thermal_conductivity=16.2,
    ),
    "carbon_fiber_composite": MaterialSpec(
        name="carbon-fiber-composite",
        kind="solid",
        density=1600.0,
        viscosity=None,
        specific_heat=900.0,
        thermal_conductivity=5.0,
    ),
}


def get_runs_dir() -> Path:
    """Resolve the active runs directory (supports ANSYS_FLUENT_MCP_RUNS_DIR override)."""
    override = os.environ.get("ANSYS_FLUENT_MCP_RUNS_DIR")
    base = Path(override) if override else DEFAULT_RUNS_DIR
    base.mkdir(parents=True, exist_ok=True)
    return base


def _parse_version_num(tag: str) -> int:
    m = re.search(r"(\d+)", tag)
    return int(m.group(1)) if m else 0


def _candidate_roots() -> List[Tuple[str, str, Path]]:
    """Return candidate (env_var_or_source, version_tag, root_path) sorted newest-first."""
    candidates: List[Tuple[int, str, str, Path]] = []

    for key, val in os.environ.items():
        if key.upper().startswith("AWP_ROOT") and val:
            ver = key[len("AWP_ROOT") :] or Path(val).name
            candidates.append((_parse_version_num(ver), key, ver, Path(val)))

    for parent in [
        Path(r"D:\Ansys\ANSYS Inc"),
        Path(r"C:\Program Files\ANSYS Inc"),
        Path(r"D:\Program Files\ANSYS Inc"),
    ]:
        try:
            if parent.exists():
                for child in parent.iterdir():
                    if child.is_dir() and re.match(r"v\d+", child.name, re.I):
                        ver = child.name.lstrip("vV")
                        candidates.append((_parse_version_num(ver), f"scan:{parent}", ver, child))
        except OSError:
            continue

    candidates.sort(key=lambda item: item[0], reverse=True)
    seen = set()
    ordered: List[Tuple[str, str, Path]] = []
    for _, src, ver, path in candidates:
        norm = str(path).lower()
        if norm not in seen:
            seen.add(norm)
            ordered.append((src, ver, path))
    return ordered


def _safe_exists(path: Optional[Path]) -> Tuple[bool, Optional[str]]:
    if path is None:
        return False, None
    try:
        return path.is_file(), None
    except OSError as exc:
        return False, f"Cannot access {path}: {exc}"


def detect_ansys_installations(runs_dir: Optional[Path] = None) -> AnsysEnvironment:
    """Detect local ANSYS Fluent & SpaceClaim executables and CPU capabilities."""
    active_runs = runs_dir or get_runs_dir()
    warnings: List[str] = []

    fluent_override = os.environ.get("ANSYS_FLUENT_EXE")
    sc_override = os.environ.get("ANSYS_SPACECLAIM_EXE")

    chosen_root: Optional[str] = None
    chosen_version: Optional[str] = None
    chosen_src: Optional[str] = None
    fluent_exe: Optional[Path] = Path(fluent_override) if fluent_override else None
    sc_exe: Optional[Path] = Path(sc_override) if sc_override else None

    for src, ver, root in _candidate_roots():
        f_cand = root / "fluent" / "ntbin" / "win64" / "fluent.exe"
        s_cand = root / "scdm" / "SpaceClaim.exe"
        f_ok, f_err = _safe_exists(f_cand)
        s_ok, s_err = _safe_exists(s_cand)
        if f_err:
            warnings.append(f_err)
        if s_err:
            warnings.append(s_err)

        if chosen_root is None:
            chosen_root = str(root)
            chosen_version = ver
            chosen_src = src

        if fluent_exe is None and f_ok:
            fluent_exe = f_cand
            chosen_root = str(root)
            chosen_version = ver
            chosen_src = src
        if sc_exe is None and s_ok:
            sc_exe = s_cand

        if fluent_exe is not None and sc_exe is not None:
            break

    f_avail, f_err2 = _safe_exists(fluent_exe)
    s_avail, s_err2 = _safe_exists(sc_exe)
    if f_err2:
        warnings.append(f_err2)
    if s_err2:
        warnings.append(s_err2)

    cpu_count = os.cpu_count() or 1
    default_cores = min(DEFAULT_CORES, cpu_count)

    return AnsysEnvironment(
        ansys_root=chosen_root,
        version=chosen_version,
        fluent_exe=str(fluent_exe) if fluent_exe else None,
        spaceclaim_exe=str(sc_exe) if sc_exe else None,
        fluent_available=f_avail,
        spaceclaim_available=s_avail,
        cpu_count=cpu_count,
        default_cores=default_cores,
        runs_dir=str(active_runs),
        env_var_used=chosen_src,
        warnings=warnings,
    )


def resolve_material(
    preset_name: Optional[str],
    custom_material: Optional[MaterialSpec],
    kind: str = "fluid",
) -> MaterialSpec:
    """Resolve material spec from custom override or preset name."""
    if custom_material is not None:
        return custom_material
    table = FLUID_PRESETS if kind == "fluid" else SOLID_PRESETS
    if preset_name and preset_name in table:
        return table[preset_name]
    if preset_name:
        available = ", ".join(sorted(table.keys()))
        raise ValueError(f"Unknown {kind} preset '{preset_name}'. Available presets: {available}")
    return FLUID_PRESETS["titan_n2_1km"] if kind == "fluid" else SOLID_PRESETS["aluminum_6061"]
