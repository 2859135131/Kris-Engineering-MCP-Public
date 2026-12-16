# -*- coding: utf-8 -*-
"""Fixed Abaqus Python 2.7/3 adapter. Request JSON contains data only.

Run through `abaqus python` for inspection or `abaqus viewer noGUI` for PNGs.
No solver, ODB save, user subroutine, plugin or arbitrary script is submitted.
"""
from __future__ import print_function

import io
import json
import math
import numbers
import os
import sys
import traceback


def native_strings(value):
    if sys.version_info[0] < 3:
        if isinstance(value, unicode):
            return value.encode("mbcs" if os.name == "nt" else "utf-8")
        if isinstance(value, list):
            return [native_strings(item) for item in value]
        if isinstance(value, dict):
            return dict((native_strings(key), native_strings(item)) for key, item in value.items())
    return value


def json_strings(value):
    if sys.version_info[0] < 3:
        if isinstance(value, str):
            return value.decode("mbcs" if os.name == "nt" else "utf-8", "replace")
        if isinstance(value, (list, tuple)):
            return [json_strings(item) for item in value]
        if isinstance(value, dict):
            return dict((json_strings(key), json_strings(item)) for key, item in value.items())
    return value


def write_json(path, value):
    text = json.dumps(json_strings(value), ensure_ascii=False, indent=2)
    if sys.version_info[0] < 3 and isinstance(text, str):
        text = text.decode("utf-8")
    with io.open(path, "w", encoding="utf-8") as stream:
        stream.write(text)


def field_metadata(field):
    return {
        "name": field.name,
        "description": field.description,
        "type": str(field.type),
        "components": list(field.componentLabels),
        "valid_invariants": [str(v) for v in field.validInvariants],
        "positions": list(dict((str(loc.position), True) for loc in field.locations).keys()),
    }


def inspect(odb):
    steps = []
    for name in odb.steps.keys():
        step = odb.steps[name]
        steps.append({
            "name": name, "description": step.description,
            "domain": str(step.domain), "history_region_count": len(step.historyRegions.keys()),
            "total_time": step.totalTime, "time_period": step.timePeriod,
            "frames": [{"index": i, "frame_id": frame.frameId,
                        "increment_number": frame.incrementNumber,
                        "frame_value": frame.frameValue,
                        "description": frame.description,
                        "fields": list(frame.fieldOutputs.keys())}
                       for i, frame in enumerate(step.frames)],
            "last_frame_fields": [field_metadata(step.frames[-1].fieldOutputs[key])
                                  for key in step.frames[-1].fieldOutputs.keys()] if step.frames else [],
        })
    assembly = odb.rootAssembly
    instances = []
    for name in assembly.instances.keys():
        instance = assembly.instances[name]
        instances.append({"name": name, "nodes": len(instance.nodes), "elements": len(instance.elements),
                          "element_sets": [name + "." + key for key in instance.elementSets.keys()],
                          "node_sets": [name + "." + key for key in instance.nodeSets.keys()]})
    return {"steps": steps, "instances": instances,
            "assembly_element_sets": list(assembly.elementSets.keys()),
            "assembly_node_sets": list(assembly.nodeSets.keys()),
            "read_only": True,
            "units": "Abaqus stores no unit system. Interpret values using the model's consistent units."}


def mesh_modal_summary(odb, options):
    """Count the saved mesh and screen real natural-frequency extraction data.

    Procedure metadata is required. A FREQUENCY domain alone also describes
    steady-state output, and a MODAL domain can contain buckling results.
    """
    if set(options) - set(("step",)):
        raise ValueError("Unsupported mesh/modal summary options")
    requested = options.get("step")
    try:
        string_types = (basestring,)
    except NameError:
        string_types = (str,)
    if requested is not None and (not isinstance(requested, string_types) or not requested.strip()):
        raise ValueError("Supply an exact nonempty step name or null")
    if requested is not None and requested not in odb.steps:
        raise ValueError("Unknown step; inspect the ODB first")

    instances = []
    totals = {"instance_count": 0, "nodes": 0, "elements": 0, "element_types": {},
              "scope": "Sum of saved instance meshes; assembly-only entities are excluded"}
    for name in sorted(odb.rootAssembly.instances.keys()):
        instance = odb.rootAssembly.instances[name]
        types = {}
        for element in instance.elements:
            kind = str(element.type)
            types[kind] = types.get(kind, 0) + 1
        row = {"name": name, "nodes": len(instance.nodes), "elements": len(instance.elements),
               "element_types": types}
        instances.append(row)
        totals["instance_count"] += 1
        totals["nodes"] += row["nodes"]
        totals["elements"] += row["elements"]
        for kind, count in types.items():
            totals["element_types"][kind] = totals["element_types"].get(kind, 0) + count

    metadata = []
    eligible = []
    for name in odb.steps.keys():
        item = odb.steps[name]
        procedure = str(getattr(item, "procedure", ""))
        keyword = procedure.strip().upper().split(",", 1)[0].strip()
        if keyword.startswith("*"):
            keyword = keyword[1:].strip()
        domain = str(item.domain).strip().upper()
        is_modal = keyword == "FREQUENCY" and domain in ("MODAL", "FREQUENCY")
        metadata.append({"name": name, "procedure": procedure, "domain": domain,
                         "is_frequency_extraction": is_modal, "saved_frames": len(item.frames)})
        if is_modal:
            eligible.append(name)
    selected = requested if requested is not None else (eligible[0] if eligible else None)
    if requested is not None:
        selection = "requested_step" if requested in eligible else "requested_step_not_frequency_extraction"
    else:
        selection = "first_frequency_extraction_step" if selected is not None else "no_frequency_extraction_step"
    modal = {"requested_step": requested, "selected_step": selected, "selection": selection,
             "eligible_steps": eligible, "steps": metadata, "modes": [], "skipped_base_frames": [],
             "procedure": None, "domain": None,
             "saved_mode_frames": 0, "distinct_mode_numbers": 0, "frequency_range": None,
             "frequency_units": "Cycles per model time unit; Hz only when that time unit is seconds"}
    if selected is not None:
        selected_metadata = next(row for row in metadata if row["name"] == selected)
        modal.update(procedure=selected_metadata["procedure"], domain=selected_metadata["domain"])
    if selected in eligible:
        for index, frame in enumerate(odb.steps[selected].frames):
            mode = getattr(frame, "mode", None)
            if isinstance(mode, bool) or not isinstance(mode, numbers.Integral) or mode < 0:
                raise ValueError("Saved mode number must be a nonnegative integer")
            if mode == 0:
                modal["skipped_base_frames"].append(index)
                continue
            try:
                frequency = float(frame.frequency)
            except (AttributeError, TypeError, ValueError, OverflowError):
                raise ValueError("Saved modal frequency is missing or invalid")
            if math.isnan(frequency) or math.isinf(frequency):
                raise ValueError("Nonfinite saved modal frequency")
            modal["modes"].append({"frame_index": index, "mode": int(mode), "frequency": frequency})

    frequencies = [row["frequency"] for row in modal["modes"]]
    # This is an explicit numerical screen, independent of any model or units.
    absolute = 1e-6
    relative = 1e-6
    scale = max([abs(value) for value in frequencies] or [0.0])
    threshold = max(absolute, relative * scale)
    for row in modal["modes"]:
        row["near_zero"] = abs(row["frequency"]) <= threshold
        row["negative"] = row["frequency"] < 0
    modal["saved_mode_frames"] = len(frequencies)
    modal["distinct_mode_numbers"] = len(set(row["mode"] for row in modal["modes"]))
    if frequencies:
        modal["frequency_range"] = {"minimum": min(frequencies), "maximum": max(frequencies)}
    modal["near_zero"] = {
        "absolute_tolerance": absolute, "relative_tolerance": relative,
        "scale": scale, "threshold": threshold,
        "frame_count": sum(1 for row in modal["modes"] if row["near_zero"]),
        "mode_numbers": sorted(set(row["mode"] for row in modal["modes"] if row["near_zero"])),
        "exact_zero_frames": sum(1 for value in frequencies if value == 0),
        "negative_frequency_frames": sum(1 for value in frequencies if value < 0),
        "interpretation": "Numerical screening only; rigid-body modes, mechanisms and stability require model-specific review"}
    return {"schema_version": 1, "instances": instances, "mesh_totals": totals,
            "modal": modal, "read_only": True,
            "limitations": ["Saved mesh counts and frequencies do not establish mesh quality or mesh convergence.",
                            "Frequency extraction requires explicit FREQUENCY procedure metadata and a MODAL/FREQUENCY domain.",
                            "Repeated saved mode numbers are retained as separate frame rows."]}


def field_summary(odb, options):
    step = options["step"]
    variable = options["variable"]
    component = options["component"]
    if step not in odb.steps:
        raise ValueError("Unknown analysis step")
    frames = odb.steps[step].frames
    index = options["frame"]
    if not -len(frames) <= index < len(frames):
        raise ValueError("Frame is outside the saved range")
    frame = frames[index]
    if variable not in frame.fieldOutputs:
        raise ValueError("Field not saved in selected frame")
    field = frame.fieldOutputs[variable]
    if field.isComplex:
        raise ValueError("Complex fields are not supported")
    if component is not None:
        if component not in field.componentLabels:
            raise ValueError("Unknown component")
        field = field.getScalarField(componentLabel=component)
    if str(field.type) != "SCALAR":
        raise ValueError("Choose an exact component for a vector or tensor")
    count = 0
    minimum = maximum = None
    position = None
    for item in field.values:
        if position is not None and str(item.position) != position:
            raise ValueError("Cannot combine different output positions")
        position = str(item.position)
        value = float(item.dataDouble if str(item.precision) == "DOUBLE_PRECISION" else item.data)
        if math.isnan(value) or math.isinf(value):
            raise ValueError("Nonfinite field value")
        count += 1
        minimum = value if minimum is None else min(minimum, value)
        maximum = value if maximum is None else max(maximum, value)
    if not count:
        raise ValueError("No saved field values")
    return {"step": step, "frame": index % len(frames), "frame_value": frame.frameValue,
            "variable": variable, "component": component, "position": position, "count": count,
            "minimum": minimum, "maximum": maximum, "units": "Original consistent model units"}


def history_result(odb, request):
    options = request["history"]
    steps = list(odb.steps.keys())
    if not steps:
        raise ValueError("ODB contains no steps")
    name = steps[-1] if options["step"] is None else options["step"]
    if name not in odb.steps:
        raise ValueError("Unknown step; inspect the ODB first")
    step = odb.steps[name]
    regions = step.historyRegions
    domain = str(step.domain)
    result = {"step": name, "domain": domain, "read_only": True,
              "axis": {"TIME": "step_time", "FREQUENCY": "frequency", "MODAL": "mode"}.get(domain, "frame_value"),
              "units": "Original model units; no conversion or interpolation"}
    if request["operation"] == "list_history":
        offset, limit = options["offset"], options["limit"]
        items = []
        for region in sorted(regions.keys()):
            outputs = regions[region].historyOutputs
            if offset >= len(outputs.keys()):
                offset -= len(outputs.keys())
                continue
            for variable in sorted(outputs.keys())[offset:]:
                if len(items) == limit:
                    result.update(items=items, next_offset=options["offset"] + limit)
                    return result
                items.append({"region": region, "variable": variable, "description": outputs[variable].description})
            offset = 0
        result.update(items=items, next_offset=None)
        return result

    region, variable = options["region"], options["variable"]
    if region not in regions or variable not in regions[region].historyOutputs:
        raise ValueError("History region or variable not saved in this step; list history outputs first")
    output = regions[region].historyOutputs[variable]
    data, imaginary = output.data, output.conjugateData
    if not 1 <= len(data) <= 1000000:
        raise ValueError("Expected 1 to 1000000 saved history samples")
    if imaginary and len(imaginary) != len(data):
        raise ValueError("Complex history lengths differ")
    path = os.path.join(request["output_dir"], "history.csv")
    with io.open(path + ".tmp", "w", encoding="ascii", newline="") as stream:
        stream.write(u"frame_value,real,imaginary\n" if imaginary else u"frame_value,value\n")
        for index, pair in enumerate(data):
            frame, value = pair
            row = [frame, value]
            if imaginary:
                if imaginary[index][0] != frame:
                    raise ValueError("Complex history axes differ")
                row.append(imaginary[index][1])
            if any(math.isnan(number) or math.isinf(number) for number in row):
                raise ValueError("Non-finite history sample")
            stream.write(u",".join(u"%.17g" % number for number in row) + u"\n")
    os.rename(path + ".tmp", path)
    result.update(region=region, variable=variable, description=output.description,
                  samples=len(data), complex_values=bool(imaginary), csv_path=path,
                  first_frame_value=data[0][0], last_frame_value=data[-1][0])
    return result


def render(odb, request):
    from abaqus import session
    from abaqusConstants import (ON, OFF, PNG, COLOR, SOLID, CONTOURS_ON_DEF,
                                CONTOURS_ON_UNDEF, INVARIANT, COMPONENT, SHADED,
                                NONE, FEATURE, ALL, UNIFORM, NODAL, INTEGRATION_POINT,
                                ELEMENT_NODAL, CENTROID, DEFAULT_MODEL)
    import visualization
    import displayGroupOdbToolset as display_group

    positions = {"NODAL": NODAL, "INTEGRATION_POINT": INTEGRATION_POINT,
                 "ELEMENT_NODAL": ELEMENT_NODAL, "CENTROID": CENTROID}
    session.graphicsOptions.setValues(backgroundStyle=SOLID, backgroundColor="#FFFFFF")
    session.printOptions.setValues(rendition=COLOR, vpDecorations=OFF, vpBackground=ON)
    viewport = session.Viewport(name="MCP Figure", origin=(0, 0), width=250, height=180)
    viewport.makeCurrent()
    viewport.setValues(displayedObject=odb)
    step_names = list(odb.steps.keys())
    valid_element_sets = set(odb.rootAssembly.elementSets.keys())
    valid_node_sets = set(odb.rootAssembly.nodeSets.keys())
    for instance_name in odb.rootAssembly.instances.keys():
        instance = odb.rootAssembly.instances[instance_name]
        valid_element_sets.update(instance_name + "." + name for name in instance.elementSets.keys())
        valid_node_sets.update(instance_name + "." + name for name in instance.nodeSets.keys())
    results = []
    for index, item in enumerate(request["figures"]):
        step_name = item.get("step") or step_names[-1]
        if step_name not in odb.steps:
            raise ValueError("Unknown step %s" % step_name)
        step = odb.steps[step_name]
        frame_index = item.get("frame", -1)
        if frame_index < 0:
            frame_index += len(step.frames)
        if not 0 <= frame_index < len(step.frames):
            raise ValueError("Frame index outside saved frames")
        frame = step.frames[frame_index]
        variable = item["variable"]
        if variable not in frame.fieldOutputs:
            raise ValueError("Field %s is absent in frame %d" % (variable, frame_index))
        field = frame.fieldOutputs[variable]
        viewport.odbDisplay.setFrame(step=step_names.index(step_name), frame=frame_index)
        # Reset each request's display group to the complete model before filtering.
        viewport.odbDisplay.displayGroup.replace(leaf=display_group.Leaf(leafType=DEFAULT_MODEL))
        element_sets = item.get("element_sets") or []
        node_sets = item.get("node_sets") or []
        unknown = set(element_sets) - valid_element_sets
        unknown.update(set(node_sets) - valid_node_sets)
        if unknown:
            raise ValueError("Unknown display group sets: " + ", ".join(sorted(unknown)))
        if element_sets:
            viewport.odbDisplay.displayGroup.replace(leaf=display_group.LeafFromElementSets(elementSets=tuple(element_sets)))
        elif node_sets:
            viewport.odbDisplay.displayGroup.replace(leaf=display_group.LeafFromNodeSets(nodeSets=tuple(node_sets)))
        position_name = item.get("position", "auto")
        if not field.locations:
            raise ValueError("Field %s has no saved output positions" % variable)
        position = field.locations[0].position if position_name == "auto" else positions[position_name]
        arguments = {"variableLabel": variable, "outputPosition": position}
        if item.get("invariant"):
            arguments["refinement"] = (INVARIANT, item["invariant"])
        elif item.get("component"):
            arguments["refinement"] = (COMPONENT, item["component"])
        viewport.odbDisplay.setPrimaryVariable(**arguments)
        viewport.odbDisplay.display.setValues(plotState=(CONTOURS_ON_DEF if item.get("deformed") else CONTOURS_ON_UNDEF,))
        viewport.odbDisplay.commonOptions.setValues(renderStyle=SHADED,
            visibleEdges=ALL if item.get("mesh_edges") else (FEATURE if item.get("show_edges") else NONE),
            deformationScaling=UNIFORM, uniformScaleFactor=item.get("deformation_scale", 1.0))
        contour = {"numIntervals": item.get("intervals", 12)}
        if item.get("minimum") is None:
            contour.update(minAutoCompute=ON, maxAutoCompute=ON)
        else:
            contour.update(minAutoCompute=OFF, maxAutoCompute=OFF,
                           minValue=item["minimum"], maxValue=item["maximum"])
        viewport.odbDisplay.contourOptions.setValues(**contour)
        viewport.viewportAnnotationOptions.setValues(
            legend=ON if item.get("show_legend", True) else OFF,
            triad=ON if item.get("show_triad", True) else OFF,
            state=ON if item.get("show_state", True) else OFF,
            title=OFF, compass=OFF,
            legendTextColor="#000000", legendDecimalPlaces=3)
        view = item.get("view", "Iso")
        viewport.view.setValues(session.views["Iso" if view == "IsoZ" else view])
        viewport.view.fitView()
        if view == "IsoZ":
            # Keep the fitted scale and target for translated and differently sized parts.
            center = tuple(viewport.view.cameraTarget)
            eye = tuple(viewport.view.cameraPosition)
            distance = math.sqrt(math.fsum([(p - c) ** 2 for p, c in zip(eye, center)]))
            direction = (1.0, -1.6, 0.93)
            scale = distance / math.sqrt(math.fsum([v * v for v in direction]))
            camera = tuple([c + scale * v for c, v in zip(center, direction)])
            viewport.view.setValues(cameraPosition=camera, cameraTarget=center,
                                    cameraUpVector=(0.0, 0.0, 1.0))
            viewport.view.fitView()
            if item.get("show_legend", True):
                viewport.view.zoom(zoomFactor=0.85)
                viewport.view.pan(xFraction=0.055, yFraction=-0.025)
        session.pngOptions.setValues(imageSize=(item.get("width", 1800), item.get("height", 1200)))
        base = os.path.join(request["output_dir"], item["name"])
        session.printToFile(fileName=base, format=PNG, canvasObjects=(viewport,))
        results.append({"path": base + ".png", "name": item["name"], "variable": variable,
                        "step": step_name, "frame_index": frame_index,
                        "frame_value": frame.frameValue, "step_total_time": step.totalTime,
                        "component": item.get("component"), "invariant": item.get("invariant"),
                        "position": str(position), "view": item.get("view", "Iso"),
                        "mesh_edges": bool(item.get("mesh_edges")),
                        "deformed": bool(item.get("deformed")),
                        "minimum": item.get("minimum"), "maximum": item.get("maximum"),
                        "width": item.get("width", 1800), "height": item.get("height", 1200),
                        "element_sets": element_sets, "node_sets": node_sets})
    return {"figures": results, "read_only": True, "renderer": "Abaqus/Viewer"}


def main():
    request_path = sys.argv[-1]
    with io.open(request_path, encoding="utf-8") as stream:
        request = native_strings(json.load(stream))
    result_path = os.path.join(request["output_dir"], "result.json")
    odb = None
    try:
        from odbAccess import openOdb
        odb = openOdb(path=request["odb_path"], readOnly=True)
        if request["operation"] == "inspect":
            result = inspect(odb)
        elif request["operation"] == "field_summary":
            result = field_summary(odb, request["field"])
        elif request["operation"] == "mesh_modal_summary":
            result = mesh_modal_summary(odb, request["mesh"])
        elif request["operation"] in ("list_history", "export_history"):
            result = history_result(odb, request)
        elif request["operation"] == "export":
            result = render(odb, request)
        else:
            raise ValueError("Unknown adapter operation")
        result["success"] = True
        write_json(result_path, result)
    except Exception as error:
        write_json(result_path, {"success": False, "error": str(error), "traceback": traceback.format_exc()})
        traceback.print_exc()
        raise
    finally:
        if odb is not None:
            odb.close()


if __name__ == "__main__":
    main()
