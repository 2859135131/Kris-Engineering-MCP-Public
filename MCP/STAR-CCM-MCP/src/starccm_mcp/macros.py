"""Fixed, typed STAR macros. User strings are data, never executable Java."""
from __future__ import annotations

import math
import shutil
from pathlib import Path
from typing import Any

OPERATIONS = ("inspect", "reports", "repair_bindings", "section_scene", "streamline_scene", "history_inspect", "history_scene", "recorded_sections")


def _name(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 512:
        raise ValueError(f"{label} must be a nonempty object name (max 512 characters)")
    if any(ord(c) < 32 for c in value):
        raise ValueError(f"{label} cannot contain control characters")
    return value


def _names(value: Any, label: str, *, empty: bool = False) -> list[str]:
    if not isinstance(value, list) or len(value) > 500 or (not value and not empty):
        raise ValueError(f"{label} must be {'a possibly empty' if empty else 'a nonempty'} list of names")
    result = [_name(v, label) for v in value]
    if len(set(result)) != len(result):
        raise ValueError(f"{label} contains duplicate names")
    return result


def _number(value: Any, label: str, lower: float | None = None, upper: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{label} must be finite")
    value = float(value)
    if lower is not None and value < lower or upper is not None and value > upper:
        raise ValueError(f"{label} is outside the permitted range")
    return value


def _vector(value: Any, label: str, unit: bool = False) -> list[float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValueError(f"{label} must have exactly three finite components")
    result = [_number(v, label) for v in value]
    if unit:
        norm = math.sqrt(sum(v*v for v in result))
        if norm < 1e-12:
            raise ValueError(f"{label} cannot be zero")
        result = [v / norm for v in result]
    return result


def _range(value: Any, label: str) -> list[float]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError(f"{label} must be [minimum, maximum]")
    result = [_number(v, label) for v in value]
    if result[1] <= result[0]:
        raise ValueError(f"{label} maximum must exceed minimum")
    return result


def _bool(value: Any, label: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{label} must be boolean")
    return value


def _unknown(params: dict[str, Any], allowed: set[str]) -> None:
    unknown = set(params) - allowed
    if unknown:
        raise ValueError(f"Unsupported parameters: {', '.join(sorted(unknown))}")


def validate_parameters(operation: str, parameters: dict[str, Any]) -> dict[str, Any]:
    if operation not in OPERATIONS:
        raise ValueError("Unsupported native operation")
    if not isinstance(parameters, dict):
        raise ValueError("parameters must be an object")
    p = dict(parameters)
    if operation == "recorded_sections":
        _unknown(p, {"times_s", "sections", "region"})
        times = p.get("times_s")
        if not isinstance(times, list) or not 1 <= len(times) <= 16:
            raise ValueError("times_s must contain 1–16 finite physical times in seconds")
        times = [_number(value, "times_s", 0) for value in times]
        if len(set(times)) != len(times):
            raise ValueError("times_s contains duplicates")
        sections = _names(p.get("sections"), "sections")
        if len(sections) > 8:
            raise ValueError("sections must contain at most 8 exact recorded derived part names")
        return {"times_s": times, "sections": sections, "region": _name(p.get("region", "Starccm"), "region")}
    if operation in {"history_inspect", "history_scene"}:
        return _history_parameters(operation, p)
    if operation == "inspect":
        _unknown(p, set())
        return {}
    if operation == "reports":
        _unknown(p, {"names"})
        return {"names": _names(p.get("names", []), "names", empty=True)}
    if operation == "streamline_scene":
        return _streamline_parameters(p)
    if operation == "repair_bindings":
        _unknown(p, {"bindings", "only_empty", "dry_run"})
        bindings = p.get("bindings")
        if not isinstance(bindings, list) or not 1 <= len(bindings) <= 500:
            raise ValueError("bindings must contain 1–500 exact target bindings")
        result = []
        identities = set()
        for item in bindings:
            if not isinstance(item, dict):
                raise ValueError("Each binding must be an object")
            _unknown(item, {"kind", "target", "inputs"})
            kind = item.get("kind")
            if kind not in {"report", "part", "mesh_operation"}:
                raise ValueError("binding kind must be report, part, or mesh_operation")
            target = _name(item.get("target"), "target")
            identity = (kind, target)
            if identity in identities:
                raise ValueError("Duplicate binding target")
            identities.add(identity)
            result.append({"kind": kind, "target": target, "inputs": _names(item.get("inputs"), "inputs")})
        return {"bindings": result, "only_empty": _bool(p.get("only_empty", True), "only_empty"),
                "dry_run": _bool(p.get("dry_run", True), "dry_run")}
    _unknown(p, {"regions", "origin_m", "normal", "flow_direction", "camera_up", "camera_center_m",
                 "camera_width_m", "primary_range", "secondary_range", "width", "height", "vectors",
                 "vector_grid", "vector_mode", "show_legend", "export_legend_images",
                 "vector_sampling", "vector_length_fraction", "vector_line_width", "vector_tip_scale",
                 "vector_density", "density_edges_m_s", "density_grids", "vector_wall_clearance_m",
                 "vector_length_mode", "vector_length_scale_s", "vector_wall_clearance_factor",
                 "vector_constant_tip_size", "vector_glyph_style", "vector_wall_padding_m",
                 "export_vector_samples", "sample_columns", "sample_rows"})
    normal = _vector(p.get("normal", [0, 1, 0]), "normal", unit=True)
    up = p.get("camera_up")
    if up is None:
        # Choose the least parallel Cartesian axis, then project into the plane.
        index = min(range(3), key=lambda i: abs(normal[i]))
        candidate = [float(i == index) for i in range(3)]
        dot = sum(a*b for a, b in zip(candidate, normal))
        up = [a-dot*b for a, b in zip(candidate, normal)]
    up = _vector(up, "camera_up", unit=True)
    if abs(sum(a*b for a, b in zip(up, normal))) > 1e-6:
        raise ValueError("camera_up must lie in the section plane")
    origin = _vector(p.get("origin_m", [0, 0, 0]), "origin_m")
    width = _number(p.get("width", 1600), "width", 200, 8192)
    height = _number(p.get("height", 1000), "height", 200, 8192)
    if width != int(width) or height != int(height) or width*height > 32_000_000:
        raise ValueError("Image dimensions must be integer pixels with at most 32 megapixels")
    sample_columns = _number(p.get("sample_columns", 85), "sample_columns", 5, 300)
    sample_rows = _number(p.get("sample_rows", 43), "sample_rows", 5, 300)
    if sample_columns != int(sample_columns) or sample_rows != int(sample_rows) or sample_columns*sample_rows > 60_000:
        raise ValueError("Sample node counts must be integers with at most 60000 requested points")
    mode = p.get("vector_mode", "in_plane")
    if mode not in {"in_plane", "transverse"}:
        raise ValueError("vector_mode must be in_plane or transverse")
    grid = _number(p.get("vector_grid", 35), "vector_grid", 5, 150)
    if grid != int(grid):
        raise ValueError("vector_grid must be an integer")
    sampling = p.get("vector_sampling", "uniform")
    if sampling not in {"uniform", "mesh"}:
        raise ValueError("vector_sampling must be uniform or mesh")
    density = p.get("vector_density", "uniform")
    if density not in {"uniform", "transverse_speed"}:
        raise ValueError("vector_density must be uniform or transverse_speed")
    if density == "transverse_speed" and sampling != "uniform":
        raise ValueError("Speed-coded density requires uniform screen-plane sampling")
    clearance = _number(p.get("vector_wall_clearance_m", 0), "vector_wall_clearance_m", 0, 100)
    length_mode = p.get("vector_length_mode", "constant")
    if length_mode not in {"constant", "magnitude"}:
        raise ValueError("vector_length_mode must be constant or magnitude")
    if length_mode == "magnitude" and density != "uniform":
        raise ValueError("Magnitude-scaled vectors require uniform density so length encodes the actual projected velocity")
    padding = _number(p.get("vector_wall_padding_m", 0), "vector_wall_padding_m", 0, 100)
    if padding > 0 and length_mode == "constant" and (density != "uniform" or sampling != "uniform"):
        raise ValueError("Constant-length scalar clearance requires uniform density and uniform sampling")
    glyph_style = p.get("vector_glyph_style", "filled_2d")
    if glyph_style not in {"filled_2d", "wireframe_2d", "head_3d_tail_2d"}:
        raise ValueError("vector_glyph_style must be filled_2d, wireframe_2d, or head_3d_tail_2d")
    clearance_factor = _number(p.get("vector_wall_clearance_factor", 0), "vector_wall_clearance_factor", 0, 10)
    if 0 < clearance_factor < 1:
        raise ValueError("An enabled vector_wall_clearance_factor must be at least 1")
    edges = p.get("density_edges_m_s", [0, 5, 15, 30, 60, 200])
    grids = p.get("density_grids", [24, 36, 54, 80, 110])
    if not isinstance(edges, list) or not 3 <= len(edges) <= 8:
        raise ValueError("density_edges_m_s must contain 3–8 increasing speeds")
    edges = [_number(x, "density_edges_m_s", 0) for x in edges]
    if any(a >= b for a,b in zip(edges,edges[1:])):
        raise ValueError("density_edges_m_s must be strictly increasing")
    if not isinstance(grids, list) or len(grids) != len(edges)-1:
        raise ValueError("density_grids must have one screen-grid resolution per speed interval")
    grids = [_number(x, "density_grids", 5, 150) for x in grids]
    if any(int(x) != x for x in grids) or any(a >= b for a,b in zip(grids,grids[1:])):
        raise ValueError("density_grids must be strictly increasing integers")
    return {"regions": _names(p.get("regions"), "regions"), "origin_m": origin, "normal": normal,
            "flow_direction": _vector(p.get("flow_direction", [0, 0, 1]), "flow_direction", unit=True),
            "camera_up": up, "camera_center_m": _vector(p.get("camera_center_m", origin), "camera_center_m"),
            "camera_width_m": _number(p.get("camera_width_m", .054), "camera_width_m", 1e-9, 1e6),
            "primary_range": _range(p.get("primary_range", [0, 100]), "primary_range"),
            "secondary_range": _range(p.get("secondary_range", [0, 25]), "secondary_range"),
            "width": int(width), "height": int(height), "vectors": _bool(p.get("vectors", True), "vectors"),
            "vector_grid": int(grid), "vector_sampling": sampling,
            "vector_density": density, "density_edges_m_s": edges, "density_grids": [int(x) for x in grids],
            "vector_wall_clearance_m": clearance,
            "vector_wall_clearance_factor": clearance_factor,
            "vector_wall_padding_m": padding,
            "vector_length_mode": length_mode,
            "vector_length_scale_s": _number(p.get("vector_length_scale_s", .000002), "vector_length_scale_s", 1e-12, .1),
            "vector_constant_tip_size": _bool(p.get("vector_constant_tip_size", False), "vector_constant_tip_size"),
            "vector_glyph_style": glyph_style,
            "vector_length_fraction": _number(p.get("vector_length_fraction", .008), "vector_length_fraction", .001, .05),
            "vector_line_width": _number(p.get("vector_line_width", .65), "vector_line_width", .1, 3),
            "vector_tip_scale": _number(p.get("vector_tip_scale", .5), "vector_tip_scale", .1, .8),
            "vector_mode": mode, "show_legend": _bool(p.get("show_legend", True), "show_legend"),
            "export_legend_images": _bool(p.get("export_legend_images", False), "export_legend_images"),
            "export_vector_samples": _bool(p.get("export_vector_samples", False), "export_vector_samples"),
            "sample_columns": int(sample_columns), "sample_rows": int(sample_rows)}


def _streamline_parameters(p: dict[str, Any]) -> dict[str, Any]:
    _unknown(p, {"fluid_regions", "solid_regions", "display_bounds_m", "seed_bounds_m", "seed_points_m", "seed_origin_m", "seed_normal",
                 "seed_grid", "color_range", "direction", "max_propagation_m", "stream_mode",
                 "geometry_opacity", "camera_position_m", "camera_center_m", "camera_up", "parallel_scale_m",
                 "width", "height", "line_width", "tube_diameter_m", "pure_lines", "export_trajectory_samples", "export_geometry_context", "streamline_display_clip", "wall_heat_transfer"})
    bounds = p.get("display_bounds_m")
    if not isinstance(bounds, (list, tuple)) or len(bounds) != 6:
        raise ValueError("display_bounds_m must be [xmin,xmax,ymin,ymax,zmin,zmax]")
    bounds = [_number(x, "display_bounds_m") for x in bounds]
    if any(bounds[2*i] >= bounds[2*i+1] for i in range(3)):
        raise ValueError("Each display bound maximum must exceed its minimum")
    center = [(bounds[2*i]+bounds[2*i+1])/2 for i in range(3)]
    half = [(bounds[2*i+1]-bounds[2*i])/2 for i in range(3)]
    diagonal = 2*math.sqrt(sum(x*x for x in half))
    if not math.isfinite(diagonal) or diagonal <= 1e-9 or diagonal > 1e6:
        raise ValueError("Display box diagonal must be between 1e-9 and 1e6 metres")
    seed_bounds = p.get("seed_bounds_m", bounds)
    if not isinstance(seed_bounds, (list, tuple)) or len(seed_bounds) != 6:
        raise ValueError("seed_bounds_m must be [xmin,xmax,ymin,ymax,zmin,zmax]")
    seed_bounds = [_number(x, "seed_bounds_m") for x in seed_bounds]
    if any(seed_bounds[2*i] >= seed_bounds[2*i+1] for i in range(3)):
        raise ValueError("Each seed bound maximum must exceed its minimum")
    if any(seed_bounds[2*i] < bounds[2*i] or seed_bounds[2*i+1] > bounds[2*i+1] for i in range(3)):
        raise ValueError("Seed box must be contained within the display box")
    origin = _vector(p.get("seed_origin_m", center), "seed_origin_m")
    normal = _vector(p.get("seed_normal", [0, 0, 1]), "seed_normal", unit=True)
    plane_offset = math.fsum(a*n for a,n in zip(origin,normal))
    plane_min = math.fsum(seed_bounds[2*i+(n < 0)]*n for i,n in enumerate(normal))
    plane_max = math.fsum(seed_bounds[2*i+(n >= 0)]*n for i,n in enumerate(normal))
    if not plane_min < plane_offset < plane_max:
        raise ValueError("Seed plane must intersect the interior of the seed box")
    grid = p.get("seed_grid", [14, 14])
    if not isinstance(grid, (list, tuple)) or len(grid) != 2:
        raise ValueError("seed_grid must contain two integer node counts")
    grid = [_number(x, "seed_grid", 2, 80) for x in grid]
    if any(x != int(x) for x in grid):
        raise ValueError("seed_grid counts must be integers")
    direction, mode = p.get("direction", "both"), p.get("stream_mode", "lines")
    if direction not in {"both", "forward", "backward"} or mode not in {"lines", "tubes"}:
        raise ValueError("Invalid streamline direction or stream_mode")
    camera_center = _vector(p.get("camera_center_m", center), "camera_center_m")
    position = _vector(p.get("camera_position_m", [center[0]-2*diagonal,center[1]+diagonal,center[2]-diagonal]), "camera_position_m")
    view = _vector([a-b for a,b in zip(position,camera_center)], "camera viewing direction", unit=True)
    up = _vector(p.get("camera_up", [0,1,0]), "camera_up", unit=True)
    if abs(sum(a*b for a,b in zip(view,up))) > .999999:
        raise ValueError("camera_up cannot be parallel to the viewing direction")
    width, height = (_number(p.get(k,d), k, 200,8192) for k,d in (("width",2000),("height",1375)))
    if width != int(width) or height != int(height) or width*height > 32_000_000:
        raise ValueError("Image dimensions must be integer pixels with at most 32 megapixels")
    fluid = _names(p.get("fluid_regions"), "fluid_regions")
    solid = _names(p.get("solid_regions", []), "solid_regions", empty=True)
    normalize = lambda s: s.removeprefix("region:")
    if len({normalize(s) for s in fluid+solid}) != len(fluid+solid):
        raise ValueError("Fluid and solid selectors must identify distinct regions without aliases")
    colors = _range(p.get("color_range", [0,300]), "color_range")
    if colors[0] < 0:
        raise ValueError("Speed color_range cannot be negative")
    result = {"fluid_regions":fluid,"solid_regions":solid,"display_bounds_m":bounds,"seed_bounds_m":seed_bounds,
            "seed_origin_m":origin,"seed_normal":normal,"seed_grid":[int(x) for x in grid],
            "direction":direction,"stream_mode":mode,"color_range":colors,
            "max_propagation_m":_number(p.get("max_propagation_m",3*diagonal),"max_propagation_m",1e-9,1e6),
            "geometry_opacity":_number(p.get("geometry_opacity",.55),"geometry_opacity",0,1),
            "camera_position_m":position,"camera_center_m":camera_center,"camera_up":up,
            "parallel_scale_m":_number(p.get("parallel_scale_m",diagonal/2),"parallel_scale_m",1e-9,1e6),
            "width":int(width),"height":int(height),
            "line_width":_number(p.get("line_width",1.8),"line_width",.1,5),
            "tube_diameter_m":_number(p.get("tube_diameter_m",.000045),"tube_diameter_m",1e-9,100),
            "pure_lines":_bool(p.get("pure_lines",True),"pure_lines"),
            "export_trajectory_samples":_bool(p.get("export_trajectory_samples",False),"export_trajectory_samples"),
            "export_geometry_context":_bool(p.get("export_geometry_context",False),"export_geometry_context")}
    if result["export_geometry_context"] and not solid:
        raise ValueError("export_geometry_context requires solid_regions for the native geometry context")
    points = p.get("seed_points_m")
    if points is not None:
        if not isinstance(points, list) or not 1 <= len(points) <= 4096:
            raise ValueError("seed_points_m must contain 1–4096 explicit laboratory XYZ points")
        points = [_vector(point, "seed_points_m") for point in points]
        if len({tuple(point) for point in points}) != len(points):
            raise ValueError("seed_points_m cannot contain duplicate coordinates")
        result["seed_points_m"] = points
    clip = p.get("streamline_display_clip")
    if clip is not None:
        if not isinstance(clip, dict):
            raise ValueError("streamline_display_clip must be an object")
        _unknown(clip, {"normal", "origin_m", "minimum_m", "maximum_m"})
        if mode != "lines":
            raise ValueError("streamline_display_clip supports stream_mode=lines only")
        clip_normal = _vector(clip.get("normal"), "streamline_display_clip.normal", unit=True)
        clip_origin = _vector(clip.get("origin_m", camera_center), "streamline_display_clip.origin_m")
        clip_range = _range([clip.get("minimum_m"), clip.get("maximum_m")], "streamline_display_clip range")
        projected_min = math.fsum((bounds[2*i+(n < 0)]-clip_origin[i])*n for i,n in enumerate(clip_normal))
        projected_max = math.fsum((bounds[2*i+(n >= 0)]-clip_origin[i])*n for i,n in enumerate(clip_normal))
        if clip_range[1] <= projected_min or clip_range[0] >= projected_max:
            raise ValueError("streamline_display_clip range must intersect the display box interior")
        result["streamline_display_clip"] = {"normal":clip_normal, "origin_m":clip_origin,
            "minimum_m":clip_range[0], "maximum_m":clip_range[1]}
    wall = p.get("wall_heat_transfer")
    if wall is not None:
        if not isinstance(wall, dict):
            raise ValueError("wall_heat_transfer must be an object")
        _unknown(wall, {"bulk_section_z_m", "h_range", "shear_range"})
        if not solid:
            raise ValueError("wall_heat_transfer requires solid_regions to resolve real fluid-solid interface sides")
        z = wall.get("bulk_section_z_m")
        if not isinstance(z, (list, tuple)) or not 2 <= len(z) <= 129:
            raise ValueError("bulk_section_z_m must contain 2–129 axial positions in SI metres")
        z = [_number(v, "bulk_section_z_m") for v in z]
        if any(b-a <= 1e-9 for a,b in zip(z,z[1:])):
            raise ValueError("bulk_section_z_m must increase strictly with spacing greater than 1e-9 m")
        if z[0] > bounds[4] or z[-1] < bounds[5]:
            raise ValueError("bulk_section_z_m must cover the entire displayed z interval; no extrapolation")
        shear = _range(wall.get("shear_range", [0,200]), "shear_range")
        if shear[0] < 0:
            raise ValueError("shear_range magnitude cannot be negative")
        result["wall_heat_transfer"] = {"bulk_section_z_m":z,
            "h_range":_range(wall.get("h_range", [0,20000]), "h_range"),"shear_range":shear}
    return result


def _history_parameters(operation: str, p: dict[str, Any]) -> dict[str, Any]:
    common = {"history_path"}
    allowed = common if operation == "history_inspect" else common | {
        "scenes", "state_names", "width", "height"}
    _unknown(p, allowed)
    # The job manager resolves and enforces the configured input roots before
    # writing this path. This check also protects direct macro preparation.
    history = p.get("history_path")
    if not isinstance(history, str) or not history.strip() or any(ord(c) < 32 for c in history):
        raise ValueError("history_path must be an explicit existing .simh path")
    result = {"history_path": history}
    if operation == "history_inspect":
        return result
    scenes = p.get("scenes")
    if not isinstance(scenes, list) or not 1 <= len(scenes) <= 10:
        raise ValueError("scenes must contain 1–10 existing scalar scenes")
    checked_scenes, seen = [], set()
    for scene in scenes:
        if not isinstance(scene, dict):
            raise ValueError("Each scene must be an object")
        _unknown(scene, {"name", "scalar_displayer", "color_range"})
        name = _name(scene.get("name"), "scene name")
        if name in seen:
            raise ValueError("Duplicate scene name")
        seen.add(name)
        item = {"name": name}
        if scene.get("scalar_displayer") is not None:
            item["scalar_displayer"] = _name(scene["scalar_displayer"], "scalar_displayer")
        if scene.get("color_range") is not None:
            item["color_range"] = _range(scene["color_range"], "color_range")
        checked_scenes.append(item)
    names = _names(p.get("state_names"), "state_names")
    result["state_names"] = names
    count = len(names)
    if count * len(scenes) > 200:
        raise ValueError("A job may export at most 200 images")
    width = _number(p.get("width", 1800), "width", 200, 8192)
    height = _number(p.get("height", 1200), "height", 200, 8192)
    if width != int(width) or height != int(height) or width*height > 32_000_000:
        raise ValueError("Image dimensions must be integer pixels with at most 32 megapixels")
    result.update(scenes=checked_scenes, width=int(width), height=int(height))
    return result


def _escape_properties(value: Any) -> str:
    """Encode Java Properties ASCII with unambiguous Unicode escapes."""
    if isinstance(value, bool):
        return "true" if value else "false"
    value = str(value)
    out = []
    for c in value:
        if c in "\\=:#! ":
            out.append("\\"+c)
        elif ord(c) < 32 or ord(c) > 126:
            raw = c.encode("utf-16-be")
            out.extend("\\u"+raw[i:i+2].hex() for i in range(0, len(raw), 2))
        else:
            out.append(c)
    return "".join(out)


def prepare_macro(operation: str, job_dir: Path, parameters: dict[str, Any]) -> Path:
    if operation == "recorded_sections":
        raise ValueError("recorded_sections uses the bundled Python backend, not a STAR macro")
    p = validate_parameters(operation, parameters)
    directory = Path(job_dir).resolve(strict=True)
    properties: dict[str, Any] = {"operation": operation}
    for key, value in p.items():
        if key == "scenes":
            properties["scenes.count"] = len(value)
            for i, item in enumerate(value):
                for subkey, entry in item.items():
                    properties[f"scenes.{i}.{subkey}"] = (
                        ",".join(format(x, ".17g") for x in entry) if isinstance(entry, list) else entry)
        elif key == "bindings":
            properties["bindings.count"] = len(value)
            for i, item in enumerate(value):
                properties[f"bindings.{i}.kind"] = item["kind"]
                properties[f"bindings.{i}.target"] = item["target"]
                properties[f"bindings.{i}.inputs.count"] = len(item["inputs"])
                for j, name in enumerate(item["inputs"]):
                    properties[f"bindings.{i}.inputs.{j}"] = name
        elif key == "seed_points_m":
            properties["seed_points_m.count"] = len(value)
            for i, point in enumerate(value):
                properties[f"seed_points_m.{i}"] = ",".join(format(x, ".17g") for x in point)
        elif key == "wall_heat_transfer":
            for subkey, values in value.items():
                properties[f"wall_heat_transfer.{subkey}"] = ",".join(format(x, ".17g") for x in values)
        elif key == "streamline_display_clip":
            for subkey, values in value.items():
                properties[f"streamline_display_clip.{subkey}"] = (
                    ",".join(format(x, ".17g") for x in values)
                    if isinstance(values, list) else format(values, ".17g"))
        elif key in {"regions", "names", "fluid_regions", "solid_regions", "state_names"}:
            properties[f"{key}.count"] = len(value)
            for i, name in enumerate(value):
                properties[f"{key}.{i}"] = name
        elif isinstance(value, list):
            properties[key] = ",".join(format(x, ".17g") for x in value)
        else:
            properties[key] = value
    text = "# Typed STAR-CCM+ MCP request; no executable user expressions.\n"
    text += "".join(f"{k}={_escape_properties(v)}\n" for k, v in properties.items())
    (directory / "request.properties").write_text(text, encoding="ascii")
    template = Path(__file__).parent / "java" / "StarccmMcpMacro.java"
    target = directory / template.name
    shutil.copyfile(template, target)
    return target


def tool_contract() -> dict[str, Any]:
    return {"version": "0.1.0", "operations": {
        "analyze_monitor_csv": {"parameters": {
            "csv_path": "UTF-8 CSV up to 32 MiB inside STARCCM_ALLOWED_ROOTS, comma or semicolon delimiter",
            "axis": "strictly increasing numeric column, default first",
            "monitors": "1–16 distinct numeric columns, default all except axis",
            "window": "last 2–10000 samples, default 50",
            "max_abs": "optional nonnegative absolute limit for every selected sample in a full window"},
            "result": "Direct tail statistics, not a solver convergence verdict. No STAR process or job."},
        "recorded_sections": {"parameters": {
            "history_path": "explicit existing .simh inside STARCCM_ALLOWED_ROOTS; no SIM file or STAR executable required",
            "times_s": "1–16 distinct nonnegative physical seconds; nearest actual saved state selected and reported",
            "sections": "1–8 distinct exact recorded derived part names", "region": "exact recorded region name, default Starccm"},
            "result": "T1.png/V1.png etc plus sections.json recording actual saved state/time, raw face extrema, face counts and rendering choices; isolated Python subprocess",
            "definitions": {"fields": "fixed recorded TemperatureFieldFunction and VelocityMagnitudeFieldFunction",
                            "data": "saved derived sections only; no reconstructed volume or temporal interpolation",
                            "display": "Y longitudinal direction, Z up, X normal, slight 3D section offset; displayed vertex scalars are averages of incident saved face values; independent palette per figure from raw saved face extrema",
                            "requirements": "install starccm-mcp[sections]; local ordinary HDF5 datasets only; no external links/storage or virtual datasets; STAR license and rendering driver are not used"}},
        "history_inspect": {"parameters": {"history_path": "explicit existing .simh inside STARCCM_ALLOWED_ROOTS"},
            "result": "history_inventory.json with exact saved state names/indices, recorded fields and existing scalar scenes; native selector times are not treated as actual state metadata; max 5000 states"},
        "history_scene": {"parameters": {
            "history_path": "explicit existing .simh inside STARCCM_ALLOWED_ROOTS",
            "scenes": "1–10 {name: exact existing scene, scalar_displayer: optional exact name, color_range: optional [min,max] in saved display units}; a range requires one selected scalar displayer",
            "state_names": "exact saved names[]; physical-time selection is provided by recorded_sections",
            "width": "integer 200–8192, default 1800", "height": "integer 200–8192, default 1200; max 32 MP"},
            "result": "at most 200 native PNG files, history_inventory.json and history_images.json with actual frame names, fields, units, color ranges and representation; physical time omitted because native selectors are independent",
            "definitions": {"display": "all saved scene displayers are rebound to the recorded solution representation in memory, so changing only a view state cannot leave a live-solution image unchanged",
                            "preservation": "no solver, mesh generation, SIM save, history clear or history snapshot; source SIM and SIMH size/mtime checked before and after",
                            "style": "saved scene camera, input parts, scalar function, units and legend style are retained; optional color_range overrides only the selected scalar displayer"}},
        "inspect": {"parameters": {}, "result": "Regions, qualified boundaries, parts, reports, mesh operations, units and iteration."},
        "reports": {"parameters": {"names": "Optional exact report names; [] means all."},
                    "result": "reports.csv + reports.json; freshly evaluated native SI values and original display units/inputs."},
        "repair_bindings": {"parameters": {"bindings": "[{kind: report|part|mesh_operation, target: exact name, inputs: exact names[]}]",
                                                "only_empty": "boolean, default true", "dry_run": "boolean, default true"},
                            "result": "Exact binding plan. dry_run=false changes input parts only and saves fresh job/repaired.sim."},
        "streamline_scene": {"parameters": {
            "fluid_regions": "nonempty exact region names[]; region: prefix allowed", "solid_regions": "optional distinct exact region names[] for gray surfaces",
            "display_bounds_m": "required [xmin,xmax,ymin,ymax,zmin,zmax] SI metres; six scene clip planes",
            "seed_bounds_m": "optional six SI bounds in the same order; defaults display bounds; positive extents, contained in display box; seed plane must intersect its interior",
            "seed_points_m": "optional 1–4096 distinct finite laboratory XYZ points in SI metres; ordered IDs are list indices; native PointPart per coordinate overrides plane/box mesh-vertex seeding; points may lie outside display box; all must pass native fluid speed/WallDistance and XYZ checks or the job fails without dropping points",
            "seed_origin_m": "three SI coordinates; defaults display box center, including when a smaller seed box is set", "seed_normal": "normalized nonzero plane normal; default [0,0,1]",
            "seed_grid": "two native SourceSeed u/v sampling limits 2–80; default [14,14]; Randomize=false uses available part vertices, not a guaranteed new uniform lattice",
            "color_range": "nonnegative speed min/max m/s; default [0,300]", "direction": "both (default), forward or backward",
            "max_propagation_m": "positive SI distance; default three box diagonals", "stream_mode": "lines (default) or tubes; display tube width is not physical streamtube size",
            "geometry_opacity": "0–1, default .55", "camera_position_m": "three SI coordinates; default oblique view of box",
            "camera_center_m": "three SI coordinates; defaults box center", "camera_up": "normalized nonzero view up; default [0,1,0]",
            "parallel_scale_m": "positive vertical half-height in metres; default half box diagonal", "width": "200–8192 pixels; default 2000",
            "height": "200–8192 pixels; default 1375; max 32 MP", "line_width": ".1–5; default 1.8",
            "tube_diameter_m": "positive display diameter, default .000045 m; tubes only", "pure_lines": "boolean, default true; additional line-only PNG",
            "export_trajectory_samples": "boolean, default false; native XyzInternalTable original speed + laboratory XYZ in SI",
            "export_geometry_context": "boolean, default false; additionally renders geometry_only.png with the same native solid boundaries, camera and scene clip planes, geometry opacity 1, streamline displayer opacity 0 and no legend/axes; original display state is restored; no new integration, solver or SIM save",
            "streamline_display_clip": "optional {normal: nonzero XYZ normal, origin_m: laboratory origin default camera_center_m, minimum_m: finite lower distance, maximum_m: finite greater upper distance}; clips only displayed line segments using a native ThresholdPart of the original StreamPart; LINES only; geometry and full original integration/probe/table remain unchanged; additional display_streamline_samples.csv proves the threshold input",
            "wall_heat_transfer": "optional {bulk_section_z_m: 2–129 strictly increasing laboratory z coordinates covering display z, h_range: [min,max] W/m2/K default [0,20000], shear_range: [min,max] Pa default [0,200]}; requires selected solid_regions; fixed real fluid-side interface fields"},
            "result": "streamlines.png, optional streamlines_only.png/trajectory_samples.csv/geometry_only.png, streamline_metadata.json and protected result.json; explicit points add explicit_seed_probe.csv/explicit_seed_probe_metadata.json, explicit_seed_trajectories.csv/explicit_seed_trajectory_check.json and streamlines_panel.png; display clip adds display_streamline_samples.csv; wall option adds wall_h.png/wall_shear.png, native *_panel.png, bulk_temperature.csv, wall_native_samples.csv, wall_h_samples.csv and wall_heat_transfer_metadata.json",
            "definitions": {"trajectory": "Native SRK_ADAPTIVE StreamPart integrates unprojected original Velocity in full selected fluid regions, max 4000 steps",
                            "seed_roi": "Plane intersected with seed box using fixed signed Position distance; seed box defaults display box; no arbitrary expressions",
                            "explicit_seeds": "Native PointPart coordinates, input fluid regions only; original speed >0 and WallDistance >1e-6 m; each returned laboratory XYZ matches requested point within 1e-9 m. Fixed SourceSeed 80x80 sampling ceiling and Randomize=false; actual native OnRatio is read back, not presumed equal to one. All requested seeds must appear in actual native StreamPart vertices within 1e-8 m or the job fails. Inactive plane/box fields are retained but marked. Geometry phase/homologous mapping is chosen and validated by the caller, never inferred from a desired trajectory shape.",
                            "display": "Six native clip planes restrict image only; native trajectory samples may extend outside the display box. Optional streamline_display_clip applies a native signed laboratory distance threshold to the displayed line part only; full original trajectories and gray geometry are not filtered by it.",
                            "speed": "mag(Velocity), m/s; no per-case normalization",
                            "wall_h": "Signed -BoundaryConductionHeatFlux/(Temperature_wall-Tb(z)); valid only for abs(Temperature_wall-Tb)>1 K; newly created full-cross-section MassFlowAverageReport uses unsigned mass-flow weights and fixed piecewise linear z interpolation",
                            "wall_statistics": "Native surface integral area means on shared local ThresholdPart; invalid h excluded, negative h and reverse flux retained; face-sample p99 is unweighted and explicitly labelled",
                            "wall_data": "Native XyzInternalTable Data on Vertices=false; raw local wall table contains Tw/q_into_fluid/Tb/deltaT/tau/valid flag/XYZ, valid-h table adds signed h; same camera and six clip planes as streamlines"}},
        "section_scene": {"parameters": {"regions": "exact region names[]", "origin_m": "three SI coordinates", "normal": "nonzero section normal (normalized)",
                                                 "flow_direction": "nonzero streamwise direction (normalized)", "camera_up": "unit vector in section plane",
                                                 "camera_center_m": "three SI coordinates; defaults origin_m", "camera_width_m": "horizontal physical width",
                                                 "primary_range": "streamwise signed speed min/max m/s", "secondary_range": "transverse speed min/max m/s",
                                                 "width": "200–8192 pixels", "height": "200–8192 pixels, max 32 MP", "vectors": "boolean",
                                                 "vector_grid": "5–150 approximate vector density control", "vector_mode": "in_plane or transverse",
                                                 "vector_sampling": "uniform screen-plane grid (default) or native mesh nodes",
                                                 "vector_density": "uniform or transverse_speed (binned density by actual transverse speed)",
                                                 "density_edges_m_s": "strictly increasing shared SI bin edges; default [0,5,15,30,60,200]",
                                                 "density_grids": "increasing screen-grid resolutions by bin; default [24,36,54,80,110]",
                                                 "vector_wall_clearance_m": "minimum native WallDistance for a seed, metres; default 0",
                                                 "vector_wall_clearance_factor": "0 disables length-dependent clearance; otherwise 1–10; scalar margin = d - max(minimum, factor * local glyph length) - padding",
                                                 "vector_wall_padding_m": "extra additive scalar clipping margin in metres, default 0; positive constant-length values require uniform density and uniform sampling",
                                                 "vector_length_mode": "constant (default) or magnitude; magnitude requires uniform density",
                                                 "vector_length_scale_s": "physical length per SI projected speed: L[m] = speed[m/s] * scale[s], default 2e-6; only used for magnitude mode",
                                                 "vector_length_fraction": "constant glyph length / camera width, default .008",
                                                 "vector_line_width": "native arrow line width, default .65",
                                                 "vector_tip_scale": "arrowhead scale, default .5",
                                                 "vector_constant_tip_size": "boolean, default false; keep head size proportional to local glyph length",
                                                 "vector_glyph_style": "filled_2d (default), wireframe_2d, or head_3d_tail_2d; fixed native styles",
                                                 "show_legend": "boolean", "export_legend_images": "boolean; extra native images with scalar legends",
                                                 "export_vector_samples": "boolean, default false; export native global Velocity X/Y/Z, WallDistance and laboratory coordinates as job-local vector_samples.csv",
                                                 "sample_columns": "5–300 integer nodes across the camera width, default 85; columns*rows at most 60000",
                                                 "sample_rows": "5–300 integer nodes across the camera height, default 43; native PlaneProbe resolution is node count minus one"},
                          "result": "primary.png, transverse.png, vectors.png (if requested), vector_samples.csv (if requested), and native field/camera/minmax/sample provenance metadata.",
                          "definitions": {"primary": "dot(V, flow_direction)", "secondary": "sqrt(max(0, |V|^2-primary^2))",
                                          "in_plane_vectors": "V projected onto the section plane",
                                          "transverse_vectors": "V perpendicular to flow_direction, then projected onto section plane"}}
    }, "persistence": "No iterations, mesh generation, or source overwrite. Only explicit repair saves a fresh copy.",
        "exact_names": "Use region/boundary qualified names for boundaries; use region:NAME, part:NAME, or geometry:NAME to disambiguate object categories, or plain exact names when unique. Ambiguity is an error."}
