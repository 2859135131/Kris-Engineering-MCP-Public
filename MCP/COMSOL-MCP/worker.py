"""One local MPh session per request. See README for upstream attribution."""
import json
import os
import sys
from pathlib import Path


def page(items, request):
    start = request["offset"]
    stop = start + request["limit"]
    return {"total": len(items), "items": items[start:stop],
            "next_offset": stop if stop < len(items) else None}


def query(model, request):
    action = request["action"]
    if action == "inspect":
        return {"comsol_version": model.version(), "components": model.components(),
                "geometries": model.geometries(), "physics": model.physics(),
                "materials": model.materials(), "meshes": model.meshes(),
                "studies": model.studies(), "solutions": model.solutions(), "datasets": model.datasets()}
    if action == "parameters":
        descriptions = model.descriptions()
        items = [{"name": name, "expression": value, "description": descriptions.get(name, "")}
                 for name, value in model.parameters(evaluate=False).items()]
        return page(items, request)
    if action == "values":
        dataset = request["dataset"]
        if not dataset or model.datasets().count(dataset) != 1:
            return {"error": "Select a unique dataset from comsol_inspect_model"}
        axis = request["axis"]
        indices, values = {"inner": model.inner, "outer": model.outer}[axis](dataset)
        start = request["offset"]
        stop = start + request["limit"]
        if len(indices) != len(values):
            return {"error": "Inconsistent solution axes"}
        items = [{"index": int(index), "value": float(value)}
                 for index, value in zip(indices[start:stop], values[start:stop])]
        return {"dataset": dataset, "axis": axis, "items": items, "total": len(indices),
                "next_offset": stop if stop < len(indices) else None}
    if action == "solve" and os.getenv("COMSOL_ENABLE_SOLVE") == "1":
        study = request["study"]
        if not study.strip() or model.studies().count(study) != 1:
            return {"error": "Select a unique study from comsol_inspect_model"}
        model.solve(study)
        return {"study": study, "saved": False, "solutions": model.solutions(), "datasets": model.datasets()}
    raise ValueError("Unsupported or disabled action")


def main():
    import mph

    request = json.load(sys.stdin.buffer)
    client = mph.start(version=os.getenv("COMSOL_MCP_VERSION") or None)
    model = client.load(request["model"])
    try:
        result = query(model, request)
        Path("response.json").write_text(json.dumps(result, allow_nan=False), encoding="utf-8")
    finally:
        client.remove(model)


if __name__ == "__main__":
    main()
