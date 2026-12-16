"""Fixed two-stage plate postprocessing job run by the MCP's Python."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import traceback
from pathlib import Path

from ..jobs import launcher_arguments


def run(request: dict) -> dict:
    missing = [name for name in ("numpy", "numba", "matplotlib", "PIL") if importlib.util.find_spec(name) is None]
    if missing:
        raise RuntimeError("Plate rendering dependencies are missing. Install abaqus-mcp[plate]. Missing: " + ", ".join(missing))
    directory = Path(request["output_dir"])
    package = Path(__file__).parent
    extractor = package / "extract_odb.py"
    renderer = package / "render.py"
    if not extractor.is_file() or not renderer.is_file():
        raise RuntimeError("Plate extraction and rendering adapters must both be installed")
    native = launcher_arguments(Path(request["abaqus_executable"]), "inspect", package / "native_entry.py", directory / "request.json")
    # The outer job runner enforces one timeout across the entire process tree.
    subprocess.run(native, cwd=directory, check=True, stdin=subprocess.DEVNULL)
    extracted = directory / "extracted"
    required = ("final_fields.npz", "final_summary.json", "summary.json", "temperature_peaks.csv", "read_audit.json")
    if any(not (extracted / name).is_file() for name in required):
        raise RuntimeError("Plate extractor did not produce all required outputs")
    audit = json.loads((extracted / "read_audit.json").read_text(encoding="utf-8"))
    if not all(audit.get(key) for key in ("complete", "opened_read_only", "source_file_unchanged", "no_analysis_run")):
        raise RuntimeError("Native plate extraction did not complete with a verified unchanged source")
    figures_dir = directory / "figures"
    command = [sys.executable, str(renderer), str(extracted), str(figures_dir)]
    if not request.get("include_power", True):
        command.append("--no-power")
    subprocess.run(command, cwd=directory, check=True, stdin=subprocess.DEVNULL)
    core_figures = sorted((figures_dir / "Abaqus").glob("*.png"))
    power_figures = sorted((figures_dir / "Power").glob("*.png"))
    if len(core_figures) != 8:
        raise RuntimeError("Plate renderer must produce 8 Abaqus PNGs, received %d" % len(core_figures))
    if request.get("include_power", True) and len(power_figures) != 4:
        raise RuntimeError("Plate renderer must produce 4 Power PNGs, received %d" % len(power_figures))
    meta_path = figures_dir / "meta.json"
    peaks_path = figures_dir / "Abaqus" / "temperature_peaks.csv"
    if not meta_path.is_file() or not peaks_path.is_file():
        raise RuntimeError("Plate renderer must produce meta.json and temperature_peaks.csv")
    return {
        "success": True, "read_only": True, "template": "MEAT_CLAD_C3D8RT_plate_bundle",
        "figures": [{"name": path.stem, "path": str(path), "group": path.parent.name}
                    for path in core_figures + power_figures],
        "meta_path": str(meta_path), "temperature_peaks_csv": str(peaks_path),
        "metadata": json.loads(meta_path.read_text(encoding="utf-8")),
        "extracted_data_dir": str(extracted),
        "note": "State-variable meanings follow this template's documented user material definitions.",
    }


def main() -> None:
    request = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    result_path = Path(request["output_dir"]) / "result.json"
    try:
        result = run(request)
    except Exception as exc:
        result = {"success": False, "error": str(exc), "traceback": traceback.format_exc()}
        traceback.print_exc()
    result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    if not result["success"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
