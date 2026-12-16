"""Small, JSON-facing SolidWorks COM bridge for Windows.

The bridge attaches on every call and initializes COM on the calling thread.
``status`` never launches SolidWorks. Imports create new documents and optional
native saves are confined to a new or empty folder. System preferences are read
only. A SolidWorks license or startup dialog is left for the user to handle.
"""

from __future__ import annotations

import csv
import io
import os
import re
import shutil
import subprocess
import threading
import winreg
from contextlib import contextmanager
from pathlib import Path
from typing import Any

_PROGID = "SldWorks.Application"
_LOCK = threading.RLock()
_DOC_TYPES = {1: "part", 2: "assembly", 3: "drawing"}
_INTERCONNECT_TOGGLE = 691  # swMultiCAD_Enable3DInterconnect, SW 2025 swconst.tlb
_SAVE_SILENT = 1
_SAVE_REFERENCED = 4


class BridgeError(RuntimeError):
    """An actionable import/connection failure with JSON-serializable details."""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": self.details}


def _modules():
    try:
        import pythoncom
        import pywintypes
        from win32com.client import VARIANT, dynamic
    except ImportError as exc:
        raise BridgeError(
            "PYWIN32_MISSING", "Install pywin32 in this Python environment."
        ) from exc
    return pythoncom, pywintypes, VARIANT, dynamic


@contextmanager
def _apartment():
    pythoncom, _, _, _ = _modules()
    owns_apartment = False
    try:
        pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
        owns_apartment = True
    except pythoncom.com_error as exc:
        # A caller may already use a different COM apartment. SolidWorks is an
        # out-of-process server, so its proxy remains usable from that apartment.
        if exc.hresult != -2147417850:  # RPC_E_CHANGED_MODE
            raise
    try:
        yield
    finally:
        if owns_apartment:
            pythoncom.CoUninitialize()


def _registration() -> dict[str, Any]:
    result: dict[str, Any] = {"progid": _PROGID, "registered": False}
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, _PROGID + r"\CLSID") as key:
            clsid = winreg.QueryValueEx(key, "")[0]
        result.update(registered=True, clsid=clsid)
        with winreg.OpenKey(
            winreg.HKEY_CLASSES_ROOT, "CLSID\\" + clsid + r"\LocalServer32"
        ) as key:
            result["executable"] = winreg.QueryValueEx(key, "")[0]
    except OSError:
        pass
    return result


def _processes() -> list[dict[str, Any]]:
    """Read process existence without attaching or starting SolidWorks."""
    try:
        proc = subprocess.run(
            ["tasklist.exe", "/FI", "IMAGENAME eq SLDWORKS.exe", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=False,
        )
        return [
            {"name": row[0], "pid": int(row[1])}
            for row in csv.reader(io.StringIO(proc.stdout))
            if len(row) > 1 and row[0].lower() == "sldworks.exe" and row[1].isdigit()
        ]
    except (OSError, subprocess.TimeoutExpired):
        return []


def _value(obj, name: str):
    value = getattr(obj, name)
    # Dynamic COM wrappers are themselves callable through their default member.
    # Only invoke a Python method here, never a returned IDispatch object.
    return value() if callable(value) and not hasattr(value, "_oleobj_") else value


def _optional(obj, name: str, default=None):
    try:
        return _value(obj, name)
    except Exception:  # noqa: BLE001 - optional COM properties can fail in unloaded models
        return default


def _call(obj, name: str, *args):
    # SolidWorks accepts property-get calls for several all-VARIANT methods.
    # Flag them explicitly so pywin32 never invokes such a method prematurely.
    obj._FlagAsMethod(name)
    return getattr(obj, name)(*args)


def _document_info(doc) -> dict[str, Any]:
    type_id = int(_value(doc, "GetType"))
    return {
        "title": str(_value(doc, "GetTitle")),
        "path": str(_value(doc, "GetPathName")),
        "type": _DOC_TYPES.get(type_id, "unknown"),
        "type_id": type_id,
        "modified": bool(_optional(doc, "GetSaveFlag", False)),
    }


def _documents(app) -> list:
    docs = _value(app, "GetDocuments")
    if docs is None:
        return []
    return list(docs) if isinstance(docs, (tuple, list)) else [docs]


def _com_details(exc: Exception) -> dict[str, Any]:
    return {
        "exception": type(exc).__name__,
        "hresult": getattr(exc, "hresult", None),
        "description": str(exc),
    }


def _connect(launch: bool):
    pythoncom, _, _, dynamic = _modules()
    try:
        unknown = pythoncom.GetActiveObject(_PROGID)
        return dynamic.Dispatch(unknown.QueryInterface(pythoncom.IID_IDispatch)), False
    except Exception as attach_error:
        if not launch:
            raise BridgeError(
                "NOT_RUNNING",
                "SolidWorks is not available through the Running Object Table.",
                _com_details(attach_error),
            ) from attach_error
        processes = _processes()
        if processes:
            raise BridgeError(
                "RUNNING_NOT_READY",
                "SolidWorks is running but its COM interface is not ready. Check its startup or license window.",
                {"processes": processes, **_com_details(attach_error)},
            ) from attach_error
        if not _registration()["registered"]:
            raise BridgeError(
                "NOT_REGISTERED", "The SolidWorks COM application is not registered."
            )
        try:
            return dynamic.Dispatch(_PROGID), True
        except Exception as exc:
            raise BridgeError(
                "LAUNCH_FAILED",
                "SolidWorks could not be started through COM.",
                _com_details(exc),
            ) from exc


def status() -> dict[str, Any]:
    """Return installation and open-document information without launching SolidWorks."""
    with _LOCK:
        result = _registration()
        result["processes"] = _processes()
        result["running"] = bool(result["processes"])
        result["connected"] = False
        result["open_documents"] = []
        result["active_document"] = None
        try:
            with _apartment():
                app, _ = _connect(False)
                result.update(
                    connected=True,
                    running=True,
                    revision=str(_value(app, "RevisionNumber")),
                    process_id=int(_value(app, "GetProcessID")),
                    visible=bool(_value(app, "Visible")),
                    interconnect_enabled=bool(
                        _call(app, "GetUserPreferenceToggle", _INTERCONNECT_TOGGLE)
                    ),
                )
                result["open_documents"] = [
                    _document_info(doc) for doc in _documents(app)
                ]
                active = _optional(app, "ActiveDoc")
                if active is not None:
                    result["active_document"] = _document_info(active)
                del active, app
        except BridgeError as exc:
            result["connection_error"] = exc.as_dict()
        except Exception as exc:  # noqa: BLE001 - report nonfatal COM status errors
            result["connection_error"] = {
                "code": "COM_NOT_READY",
                "message": "SolidWorks is present but could not answer a status request.",
                "details": _com_details(exc),
            }
        return result


def _resolve_step(path: str | os.PathLike[str]) -> Path:
    source = Path(path).expanduser().resolve(strict=True)
    if not source.is_file() or source.suffix.lower() not in {".step", ".stp"}:
        raise BridgeError(
            "INVALID_STEP",
            "The source must be an existing .step or .stp file.",
            {"path": str(source)},
        )
    return source


def _empty_output(path: str | os.PathLike[str]) -> Path:
    output = Path(path).expanduser().resolve()
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise BridgeError(
            "OUTPUT_NOT_EMPTY",
            "The native output folder must be new or empty.",
            {"path": str(output)},
        )
    output.mkdir(parents=True, exist_ok=True)
    return output


def _native_basename(name: str) -> str:
    name = Path(name).stem
    if (
        not name
        or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
        or name.endswith((".", " "))
    ):
        raise BridgeError(
            "INVALID_NATIVE_NAME", "Use a simple filename for the native document."
        )
    return name


def _first_result(value):
    return value[0] if isinstance(value, tuple) else value


def _save_as(
    doc, target: Path, advanced=None, *, save_referenced=True
) -> dict[str, Any]:
    pythoncom, _, VARIANT, _ = _modules()
    errors = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
    warnings = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
    nothing = VARIANT(pythoncom.VT_DISPATCH, None)
    result = _call(
        doc.Extension,
        "SaveAs3",
        str(target),
        0,
        _SAVE_SILENT | (_SAVE_REFERENCED if save_referenced else 0),
        nothing,
        advanced if advanced is not None else nothing,
        errors,
        warnings,
    )
    ok = bool(_first_result(result))
    if isinstance(result, tuple) and len(result) >= 3:
        error_code, warning_code = int(result[-2]), int(result[-1])
    else:
        error_code, warning_code = int(errors.value), int(warnings.value)
    report = {
        "path": str(target),
        "success": ok,
        "errors": error_code,
        "warnings": warning_code,
    }
    if not ok or error_code or not target.is_file():
        raise BridgeError(
            "NATIVE_SAVE_FAILED",
            "SolidWorks did not save the native document successfully.",
            report,
        )
    return report


def _advanced_save(doc, target: Path):
    """Relocate imported component references alongside the new root document."""
    pythoncom, _, VARIANT, _ = _modules()
    advanced = _call(
        doc.Extension, "GetAdvancedSaveAsOptions", _SAVE_SILENT | _SAVE_REFERENCED
    )
    if advanced is None:
        raise BridgeError(
            "SAVE_OPTIONS_UNAVAILABLE",
            "SolidWorks did not provide advanced native save options.",
        )
    advanced.SaveAllAsCopy = True
    _call(advanced, "SetPrefixSuffixToAll", "", "")
    ids = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_VARIANT, None)
    names = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_VARIANT, None)
    paths = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_VARIANT, None)
    result = _call(advanced, "GetItemsNameAndPath", ids, names, paths)
    if isinstance(result, tuple) and len(result) == 3:
        id_values, name_values, _path_values = result
    else:
        id_values, name_values, _path_values = ids.value, names.value, paths.value
    if id_values:
        id_values, name_values = list(id_values), list(name_values)
        new_names = []
        seen: set[str] = set()
        for index, filename in enumerate(name_values):
            candidate = target.name if index == 0 else Path(str(filename)).name
            if not candidate:
                candidate = f"component_{index:04d}.sldprt"
            key = candidate.lower()
            if key in seen:
                p = Path(candidate)
                candidate = f"{p.stem}_{index:04d}{p.suffix}"
            new_names.append(candidate)
            seen.add(candidate.lower())
        new_paths = [str(target.parent)] * len(id_values)
        error = int(
            _call(
                advanced,
                "ModifyItemsNameAndPath",
                VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_I4, id_values),
                VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_BSTR, new_names),
                VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_BSTR, new_paths),
            )
        )
        if error:
            raise BridgeError(
                "REFERENCE_RELOCATION_FAILED",
                "SolidWorks rejected the relocated component filenames.",
                {"errors": error},
            )
    return advanced


def _break_import_links(doc) -> list[dict[str, Any]]:
    # Breaking links can replace features, so collect the feature pointers first.
    features = []
    feature = _value(doc, "FirstFeature")
    count = 0
    while feature is not None and count < 100000:
        if bool(_optional(feature, "Is3DInterconnectFeature", False)):
            features.append(feature)
        feature = _value(feature, "GetNextFeature")
        count += 1
    results = []
    for feature in features:
        name = str(_optional(feature, "Name", ""))
        error = int(_call(feature, "BreakLink", True, True))
        results.append({"feature": name, "errors": error})
        if error:
            raise BridgeError(
                "BREAK_LINK_FAILED",
                "The imported 3D Interconnect link could not be broken.",
                {"feature": name, "errors": error},
            )
    return results


def _dependencies(doc) -> list[dict[str, str]]:
    values = _call(doc, "GetDependencies2", True, False, False)
    if not values:
        return []
    values = list(values)
    if len(values) % 2:
        raise BridgeError(
            "DEPENDENCY_CHECK_FAILED",
            "SolidWorks returned an unexpected dependency list.",
            {"values": values},
        )
    return [
        {"name": str(values[i]), "path": str(values[i + 1])}
        for i in range(0, len(values), 2)
    ]


def _dependency_report(doc, output: Path) -> dict[str, Any]:
    """Validate file references and identify proven embedded virtual components."""
    output = output.resolve()
    virtual_paths: dict[Path, list[str]] = {}
    if int(_value(doc, "GetType")) == 2:
        # GetComponents(False) includes nested components. Only an exact path
        # from a component whose IsVirtual value is true proves embedding.
        for component in _call(doc, "GetComponents", False) or []:
            if bool(_value(component, "IsVirtual")):
                path = str(_value(component, "GetPathName"))
                if path:
                    virtual_paths.setdefault(Path(path).resolve(), []).append(
                        str(_optional(component, "Name2", ""))
                    )
    dependencies: list[dict[str, Any]] = _dependencies(doc)
    outside = []
    missing = []
    for dependency in dependencies:
        dependency_path = Path(dependency["path"]).resolve()
        embedded_components = virtual_paths.get(dependency_path)
        dependency["embedded"] = embedded_components is not None
        if embedded_components is not None:
            dependency["embedded_components"] = embedded_components
        elif not dependency_path.is_relative_to(output):
            outside.append(dependency)
        elif not dependency_path.is_file():
            missing.append(dependency)
    return {
        "dependencies": dependencies,
        "self_contained": not outside and not missing,
        "outside": outside,
        "missing": missing,
    }


def inspect_active(start: int = 0, limit: int = 50) -> dict[str, Any]:
    """Inspect the active part or assembly without opening or resolving components."""
    if start < 0 or not 1 <= limit <= 500:
        raise ValueError("Use start >= 0 and limit 1..500")

    def body_counts(model):
        counts = {}
        for name, kind in (("solid", 0), ("sheet", 1)):
            bodies = _call(model, "GetBodies2", kind, False) or []
            counts[name] = {
                "bodies": len(bodies),
                "faces": sum(int(_value(x, "GetFaceCount")) for x in bodies),
            }
        return counts

    with _LOCK, _apartment():
        app, _ = _connect(False)
        doc = _optional(app, "ActiveDoc")
        if doc is None:
            raise BridgeError(
                "NO_ACTIVE_DOCUMENT", "Open a SOLIDWORKS model to inspect it."
            )
        info = _document_info(doc)
        if info["type_id"] == 1:
            info["geometry"] = body_counts(doc)
        elif info["type_id"] == 2:
            components = list(_call(doc, "GetComponents", False) or [])
            info.update(total_components=len(components), start=start, components=[])
            for component in components[start : start + limit]:
                row = {
                    k: _optional(component, method)
                    for k, method in (
                        ("name", "Name2"),
                        ("embedded", "IsVirtual"),
                        ("fixed", "IsFixed"),
                        ("suppressed", "IsSuppressed"),
                    )
                }
                model = _optional(component, "GetModelDoc2")
                row["loaded"] = model is not None
                if model is not None and _value(model, "GetType") == 1:
                    row["geometry"] = body_counts(model)
                info["components"].append(row)
            if info["path"]:
                report = _dependency_report(doc, Path(info["path"]).parent)
                info.update(
                    self_contained=report["self_contained"],
                    outside=report["outside"],
                    missing=report["missing"],
                )
        return info


def _native_copy(doc, output: Path, name: str, break_links: bool) -> dict[str, Any]:
    type_id = int(_value(doc, "GetType"))
    if type_id not in (1, 2):
        raise BridgeError(
            "UNEXPECTED_DOCUMENT_TYPE", "A STEP import must produce a part or assembly."
        )
    target = output / (name + (".sldprt" if type_id == 1 else ".sldasm"))
    if target.exists():
        raise BridgeError(
            "NATIVE_ALREADY_EXISTS",
            "The native target already exists.",
            {"path": str(target)},
        )
    advanced = _advanced_save(doc, target)
    report = _save_as(doc, target, advanced)
    report["broken_import_links"] = _break_import_links(doc) if break_links else []
    if report["broken_import_links"]:
        report["final_save"] = _save_as(doc, target)
    dependency_report = _dependency_report(doc, output)
    report.update(
        dependencies=dependency_report["dependencies"],
        self_contained=dependency_report["self_contained"],
        files=[
            str(p)
            for p in output.rglob("*")
            if p.is_file() and not p.name.startswith("~$")
        ],
    )
    outside, missing = dependency_report["outside"], dependency_report["missing"]
    if outside or missing:
        raise BridgeError(
            "NATIVE_REFERENCES_INCOMPLETE",
            "The native save has unresolved or external file dependencies.",
            {"save": report, "outside": outside, "missing": missing},
        )
    return report


def open_step(
    path: str,
    *,
    launch: bool = True,
    visible: bool = True,
    fit_view: bool = True,
    map_configuration_data: bool = False,
    save_native_dir: str | None = None,
    native_name: str | None = None,
    break_links: bool = True,
) -> dict[str, Any]:
    """Import a STEP into a new SolidWorks document and optionally save it natively.

    ``save_native_dir`` must be new or empty. The STEP is copied into that folder
    before import, component save paths are relocated there, and dependencies are
    checked. Existing open documents and persistent SolidWorks options are never
    edited or saved. The imported document remains open for inspection.
    """
    with _LOCK:
        try:
            source = _resolve_step(path)
        except BridgeError:
            raise
        except (OSError, ValueError) as exc:
            raise BridgeError(
                "SOURCE_NOT_FOUND",
                "The STEP source could not be read.",
                {"path": str(path), "reason": str(exc)},
            ) from exc
        name = _native_basename(native_name or source.stem)
        with _apartment():
            app, launched = _connect(launch)
            # A new import sharing an open document's title can resolve to that
            # already-open document in SolidWorks. Refuse that ambiguity.
            open_docs = [_document_info(doc) for doc in _documents(app)]
            collision_stems = {source.stem.lower(), name.lower()}
            collisions = [
                doc
                for doc in open_docs
                if Path(doc["title"]).stem.lower() in collision_stems
            ]
            if collisions:
                raise BridgeError(
                    "DOCUMENT_ALREADY_OPEN",
                    "A document with this source or target name is already open.",
                    {"documents": collisions},
                )
            output = _empty_output(save_native_dir) if save_native_dir else None
            imported = source
            if output:
                imported = output / source.name
                shutil.copy2(source, imported)
            if visible:
                app.Visible = True
            interconnect = bool(
                _call(app, "GetUserPreferenceToggle", _INTERCONNECT_TOGGLE)
            )
            import_data = _call(app, "GetImportFileData", str(imported))
            if import_data is not None:
                import_data.MapConfigurationData = bool(map_configuration_data)
            pythoncom, _, VARIANT, _ = _modules()
            errors = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
            try:
                import_argument = (
                    import_data
                    if import_data is not None
                    else VARIANT(pythoncom.VT_DISPATCH, None)
                )
                result = _call(
                    app, "LoadFile4", str(imported), "r", import_argument, errors
                )
                doc = _first_result(result)
                load_error = (
                    int(result[-1])
                    if isinstance(result, tuple) and len(result) > 1
                    else int(errors.value)
                )
                if doc is None:
                    raise BridgeError(
                        "IMPORT_FAILED",
                        "SolidWorks did not return an imported document.",
                        {"load_errors": load_error, "path": str(imported)},
                    )
                info = _document_info(doc)
                response: dict[str, Any] = {
                    "source_path": str(source),
                    "imported_path": str(imported),
                    "launched": launched,
                    "interconnect_enabled": interconnect,
                    "load_errors": load_error,
                    "document": info,
                }
                if output:
                    response["native_save"] = _native_copy(
                        doc, output, name, break_links
                    )
                    response["document"] = _document_info(doc)
                if fit_view:
                    _call(doc, "ShowNamedView2", "*Isometric", 7)
                    _call(doc, "ViewZoomtofit2")
                del doc, app
                return response
            except BridgeError:
                raise
            except Exception as exc:
                raise BridgeError(
                    "COM_IMPORT_FAILED",
                    "The SolidWorks STEP operation could not complete.",
                    {
                        "source_path": str(source),
                        "imported_path": str(imported),
                        **_com_details(exc),
                    },
                ) from exc


def save_step_native(path: str, output_dir: str, **kwargs) -> dict[str, Any]:
    """Convenience alias for ``open_step(path, save_native_dir=output_dir, ...)``."""
    return open_step(path, save_native_dir=output_dir, **kwargs)


if __name__ == "__main__":
    import argparse
    import json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", nargs="?", help="STEP to import. Omit for status only.")
    parser.add_argument("--native-dir", help="New or empty folder for native files.")
    parser.add_argument("--native-name")
    parser.add_argument("--no-launch", action="store_true")
    args = parser.parse_args()
    try:
        data = (
            open_step(
                args.path,
                launch=not args.no_launch,
                save_native_dir=args.native_dir,
                native_name=args.native_name,
            )
            if args.path
            else status()
        )
        print(json.dumps(data, ensure_ascii=False, indent=2))
    except BridgeError as exc:
        print(json.dumps({"error": exc.as_dict()}, ensure_ascii=False, indent=2))
        raise SystemExit(1)
