"""独立RKR结果比较；不运行CAESAR，也不向缺失结果填入参考值。

CLI: python compare_rkr_results.py MODEL.OUT [other.out ...] --output comparison.json
优先使用完整原生ASCII；旧collect JSON仅作为不完整数据读取。
passed仅表示所列范围和容差内数值一致；
不验证求解过程、输入模型、规范年份或工程可用性。
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent
DEFAULT_REFERENCE = ROOT / "report/public-benchmark-20261114/rkr-comparison-reference.json"
NATIVE_SCHEMA = "caesar-native-comparison/1"
PSI_MPA = 0.006894757293168361
LBF_N = 4.4482216152605
FTLBF_NM = LBF_N * 0.3048
STRESS_FIELDS = (
    "slp_mpa", "f_over_a_mpa", "bending_mpa", "torsion_mpa",
    "sif_in_plane", "sif_out_plane", "sif_torsion", "sif_axial",
    "code_stress_mpa", "allowable_mpa", "ratio_percent",
)
DISPLACEMENT_FIELDS = ("dx_mm", "dy_mm", "dz_mm", "rx_rad", "ry_rad", "rz_rad")
RESTRAINT_FIELDS = ("fx_N", "fy_N", "fz_N", "mx_Nm", "my_Nm", "mz_Nm")
# 绝对默认容差为源打印值的一个量化单位，相对默认容差为0。
# 如需按比例容许差异，须通过容差对象显式设置。
DEFAULT_TOLERANCES = {
    "stress_mpa": {"absolute": 0.1 * PSI_MPA, "relative": 0.0},
    "sif": {"absolute": 0.001, "relative": 0.0},
    "ratio_percent": {"absolute": 0.1, "relative": 0.0},
    "translation_mm": {"absolute": 0.00254, "relative": 0.0},
    "rotation_rad": {"absolute": math.radians(0.0001), "relative": 0.0},
    "force_N": {"absolute": LBF_N, "relative": 0.0},
    "moment_Nm": {"absolute": 0.1 * FTLBF_NM, "relative": 0.0},
}
# Alt前缀是工况类型的一部分，不能与普通SUS/OCC合并。
CASE_RE = re.compile(r"CASE\s+(\d+)\s+\((ALT-(?:SUS|OCC)|[A-Z]+)\)\s+(.+)", re.I)


def _number(value):
    if isinstance(value, bool):
        raise ValueError("Boolean is not a result number.")
    if isinstance(value, str):
        value = value.replace(",", "").replace("D", "E").replace("d", "e")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("Native results contain a non-finite value.")
    return result


def _node(value):
    result = _number(value)
    if result <= 0 or not result.is_integer():
        raise ValueError("Result node must be a positive integer.")
    return int(result)


def normalize_case_identity(label, index=None):
    """统一工况身份；仅去空白、统一大小写及移除本工况自己的L编号标签。"""
    if isinstance(label, dict):
        number = label.get("number", label.get("case_number"))
        kind = label.get("stress_type", label.get("type"))
        expression = label.get("expression")
        if number is None or not kind or not expression:
            raise ValueError("Case requires number, stress type and expression.")
        if isinstance(number, bool) or int(number) != _number(number) or int(number) <= 0:
            raise ValueError("Case number must be a positive integer.")
        number = int(number)
        expression = re.sub(r"\s+", "", str(expression)).upper()
        return number, str(kind).upper(), re.sub(rf"^L{number}=", "", expression)
    match = CASE_RE.fullmatch(str(label).strip())
    if match is None:
        # 原文列表可省略CASE前缀；旧网络计划使用“表达式 (类型)”并以列表顺序编号。
        match = CASE_RE.fullmatch('CASE ' + str(label).strip())
    if match is None and index is not None:
        legacy = re.fullmatch(r"(.+?)\s*\((ALT-(?:SUS|OCC)|[A-Z]+)\)", str(label).strip(), re.I)
        if legacy:
            return normalize_case_identity({'number': index, 'type': legacy[2], 'expression': legacy[1]})
    if not match:
        raise ValueError(f"Missing or unsupported native CASE label: {label!r}")
    return normalize_case_identity({'number': int(match[1]), 'type': match[2], 'expression': match[3]})


def _case(label):
    """保留既有比较器内部调用，避免改变旧入口。"""
    return normalize_case_identity(label)


def _empty_case(key):
    return {"number": key[0], "stress_type": key[1], "expression": key[2],
            "stress_rows": [], "displacement_rows": [], "restraint_rows": []}


def _evidence(source, line, text):
    return {"source": source, "line": line, "raw": text}


def _decode(raw):
    for encoding in ("utf-8-sig", "gb18030", "cp1252"):
        try:
            return raw.decode(encoding), encoding
        except UnicodeError:
            pass
    raise ValueError("Cannot decode native ASCII report.")


def _stress_unit(text):
    psi = len(re.findall(r"lb[s]?\./sq\.in\.|\bpsi\b", text, re.I))
    mpa = len(re.findall(r"\bMPa\b", text, re.I))
    if psi and mpa:
        raise ValueError("Mixed stress units in one table.")
    if psi >= 6:
        return PSI_MPA
    if mpa >= 6:
        return 1.0
    return None


def _axis_units(line, axes, factors):
    values = []
    for axis in axes:
        match = re.search(r"\b" + axis + r"\s+([A-Za-z][A-Za-z0-9.*/^-]*)", line)
        if not match:
            raise ValueError(f"Missing explicit {axis} unit.")
        token = match[1].lower().rstrip(".")
        if token not in factors:
            raise ValueError(f"Unsupported {axis} unit: {match[1]}")
        values.append(factors[token])
    if len(set(values)) != 1:
        raise ValueError("Mixed units within a result vector.")
    return values[0]


def parse_native_ascii(text, source="<text>"):
    """解析中英文制表符/空格静力表，保留顺序及空白刚性端行。

    支持显式psi/MPa应力列、in/mm位移、deg/rad转角、
    lbf/N/kN力及ft.lb/in.lb/N.m/N.mm力矩。
    未知单位或不完整行报错，不猜测或静默跳过。
    """
    if "CAESAR II" not in text:
        raise ValueError("Not a CAESAR native text report.")
    cases, key = {}, None
    kind = hint = None
    unit = None
    sources = [{"source": source, "format": "native_ascii",
                "sha256_text_utf8": hashlib.sha256(text.encode("utf-8")).hexdigest()}]
    for line_no, line in enumerate(text.splitlines(), 1):
        upper = line.upper()
        # 完整导出会追加没有REPORT标题的Input Echo/Miscellaneous。
        # 每个原生页/报告页眉结束前表，后续结果页须重新声明CASE、表头和单位。
        if line.lstrip().upper().startswith("CAESAR II"):
            key = kind = unit = hint = None
        if line.strip().upper() in ("PIPE DATA", "INPUT ECHO", "MATERIAL CHANGES:",
                                    "ALLOWABLE STRESS CHANGES", "SETUP FILE PARAMETERS",
                                    "EXECUTION CONTROL PARAMETERS", "COORDINATE REPORT"):
            key = kind = unit = hint = None
        if re.search(r"\bREPORT\s*:", upper):
            key = kind = unit = None
            if "RESTRAINT" in upper or "约束" in line:
                hint = "restraint"
            elif "DISPLACEMENT" in upper or "节点位移" in line:
                hint = "displacement"
            elif "STRESS" in upper or "单元应力" in line:
                hint = "stress"
            else:
                hint = "other"
        if line.strip().upper().startswith("CASE "):
            key = _case(line.strip())
            cases.setdefault(key, _empty_case(key))
        if "SLP" in upper and ("RATIO" in upper or "比率" in line):
            kind = "stress"
            unit = _stress_unit(line)
            continue
        if re.search(r"\bDX\s+", line) and re.search(r"\bDY\s+", line):
            if hint not in (None, "displacement"):
                continue
            kind = "displacement"
            unit = (
                _axis_units(line, ("DX", "DY", "DZ"), {"in": 25.4, "mm": 1.0}),
                _axis_units(line, ("RX", "RY", "RZ"), {"deg": math.pi / 180, "rad": 1.0}),
            )
            continue
        if re.search(r"\bFX\s+", line) and re.search(r"\bFY\s+", line):
            if hint != "restraint":
                kind = unit = None
                continue
            kind = "restraint"
            unit = (
                _axis_units(line, ("FX", "FY", "FZ"), {"lb": LBF_N, "lbf": LBF_N, "n": 1, "kn": 1000}),
                _axis_units(line, ("MX", "MY", "MZ"), {
                    "ft.lb": FTLBF_NM, "ft.lbf": FTLBF_NM,
                    "in.lb": LBF_N * 0.0254, "in.lbf": LBF_N * 0.0254,
                    "n.m": 1, "n*m": 1, "nm": 1, "n.mm": 0.001,
                    "n*mm": 0.001, "nmm": 0.001, "kn.m": 1000,
                }),
            )
            continue
        if kind == "stress" and not re.match(r"^\s*\d", line):
            candidate = _stress_unit(line)
            if candidate is not None:
                if unit is not None and unit != candidate:
                    raise ValueError("Conflicting stress table unit declarations.")
                unit = candidate
        if not kind or not re.match(r"^\s*\d+(?:\s|$)", line):
            continue
        # 由报告/表标题确定范围，不能将任意数字行当作结果。
        if key is None:
            raise ValueError(f"Table at line {line_no} has no independent CASE.")
        evidence = _evidence(source, line_no, line)
        parts = line.strip().split()
        node = _node(parts[0])
        if kind == "stress":
            if len(parts) not in (1, 12):
                raise ValueError(f"Stress row has missing/extra columns at line {line_no}.")
            if unit is None:
                raise ValueError(f"Stress table has no six explicit supported units at line {line_no}.")
            blank = len(parts) == 1
            values = [None] * 11 if blank else [_number(t) for t in parts[1:]]
            normalized = {
                field: None if value is None else value * (unit if i in (0, 1, 2, 3, 8, 9) else 1)
                for i, (field, value) in enumerate(zip(STRESS_FIELDS, values))
            }
            row = {"node": node, "normalized": normalized, "blank": blank,
                   "numeric_columns_present": not blank, "evidence": evidence,
                   "source_tokens": parts[1:]}
            cases[key]["stress_rows"].append(row)
        elif kind == "displacement":
            if len(parts) != 7:
                raise ValueError(f"Displacement row has missing/extra columns at line {line_no}.")
            values = [_number(t) for t in parts[1:]]
            cases[key]["displacement_rows"].append({
                "node": node, "normalized": {
                    field: value * unit[0 if i < 3 else 1]
                    for i, (field, value) in enumerate(zip(DISPLACEMENT_FIELDS, values))
                }, "evidence": evidence, "source_tokens": parts[1:],
            })
        else:
            match = re.search(r"\s+TYPE\s*=\s*(Rigid|Flex)\s+([^;]+);\s*$", line, re.I)
            if not match:
                raise ValueError(f"Restraint row lacks explicit TYPE at line {line_no}.")
            numeric = line[:match.start()].split()
            if len(numeric) != 7:
                raise ValueError(f"Restraint row has missing/extra columns at line {line_no}.")
            values = [_number(t) for t in numeric[1:]]
            cases[key]["restraint_rows"].append({
                "node": node, "rigidity": match[1].title(),
                "type": match[2].strip().upper(), "normalized": {
                    field: value * unit[0 if i < 3 else 1]
                    for i, (field, value) in enumerate(zip(RESTRAINT_FIELDS, values))
                }, "evidence": evidence, "source_tokens": numeric[1:],
            })
    if not any(c["stress_rows"] or c["displacement_rows"] or c["restraint_rows"] for c in cases.values()):
        raise ValueError("No native result table rows found.")
    return {"schema": NATIVE_SCHEMA, "cases": list(cases.values()),
            "sources": sources, "issues": [], "warnings": [],
            "native_run_verified": False}


def _normalized_row(row, kind):
    result = deepcopy(row)
    result["node"] = _node(row["node"])
    if "normalized" in row:
        result["normalized"] = {k: None if v is None else _number(v)
                                for k, v in row["normalized"].items()}
    elif kind == "stress_rows":
        result["normalized"] = {k: _number(row[k]) for k in STRESS_FIELDS if k in row}
    else:
        result["normalized"] = {}
        if kind == "displacement_rows":
            for key, fields, factor in (
                ("translation_mm", DISPLACEMENT_FIELDS[:3], 1),
                ("rotation_deg", DISPLACEMENT_FIELDS[3:], math.pi / 180),
                ("rotation_rad", DISPLACEMENT_FIELDS[3:], 1),
            ):
                if key in row:
                    if len(row[key]) != 3:
                        raise ValueError(f"{key} must have three values.")
                    result["normalized"].update({k: _number(v) * factor for k, v in zip(fields, row[key])})
        else:
            for key, fields, factor in (
                ("force_n", RESTRAINT_FIELDS[:3], 1), ("force_N", RESTRAINT_FIELDS[:3], 1),
                ("force_lb", RESTRAINT_FIELDS[:3], LBF_N),
                ("moment_nm", RESTRAINT_FIELDS[3:], 1), ("moment_Nm", RESTRAINT_FIELDS[3:], 1),
                ("moment_ft_lb", RESTRAINT_FIELDS[3:], FTLBF_NM),
            ):
                if key in row:
                    if len(row[key]) != 3:
                        raise ValueError(f"{key} must have three values.")
                    result["normalized"].update({k: _number(v) * factor for k, v in zip(fields, row[key])})
    result["blank"] = row.get("blank") is True or row.get("numeric_columns_present") is False
    result.setdefault("evidence", {"source": "parsed_json"})
    return result


def normalize_native_json(data, source="<json>"):
    """读取规范JSON、network_report.parse_network_output或collect JSON。

    旧字段后缀提供明确单位。缺少应力分量、空端或约束TYPE时保留缺项，不能判为一致。
    """
    if not isinstance(data, dict):
        raise ValueError("Native parsed JSON must be an object.")
    if (data.get("schema", "").startswith("rkr-comparison-reference")
            or data.get("source_report_results_only") or data.get("newly_calculated") is False):
        raise ValueError("Published reference data cannot be supplied as native solve results.")
    warnings = []
    if "analysis" in data:
        if not isinstance(data["analysis"], dict):
            return {"schema": NATIVE_SCHEMA, "cases": [], "sources": [{"source": source}],
                    "issues": [{"code": "native_analysis_missing"}], "warnings": [],
                    "native_run_verified": False}
        if data.get("analysis_complete") is not True:
            warnings.append("collect JSON does not verify a complete current native run.")
        data = data["analysis"]
    cases = {}
    if data.get("schema") == NATIVE_SCHEMA:
        groups = data.get("cases", [])
        if not isinstance(groups, list):
            raise ValueError("Canonical cases must be a list.")
        for c in groups:
            key = _case(c)
            if key in cases:
                raise ValueError("Duplicate canonical case definition.")
            target = cases.setdefault(key, _empty_case(key))
            for kind in ("stress_rows", "displacement_rows", "restraint_rows"):
                target[kind] = [_normalized_row(row, kind) for row in c.get(kind, [])]
    else:
        aliases = (("stresses", "stress_rows"), ("displacements", "displacement_rows"),
                   ("reactions", "restraint_rows"), ("restraints", "restraint_rows"))
        for name, kind in aliases:
            for row in data.get(name, []):
                key = _case(row.get("case"))
                cases.setdefault(key, _empty_case(key))[kind].append(_normalized_row(row, kind))
        if not cases:
            raise ValueError("Unsupported parsed native result JSON shape.")
    return {"schema": NATIVE_SCHEMA, "cases": list(cases.values()),
            "sources": deepcopy(data.get("sources", [{"source": source, "format": "parsed_json"}])),
            "issues": deepcopy(data.get("issues", [])),
            "warnings": warnings + deepcopy(data.get("warnings", [])),
            "native_run_verified": False}


def load_native_results(inputs):
    """读取一个或多个原生ASCII/解析JSON，绝不用参考值补结果。"""
    if isinstance(inputs, dict):
        return normalize_native_json(inputs)
    if isinstance(inputs, (str, Path)):
        inputs = [inputs]
    cases, sources, issues, warnings = {}, [], [], []
    for item in inputs:
        path = Path(item)
        raw = path.read_bytes()
        text, encoding = _decode(raw)
        result = (normalize_native_json(json.loads(text), str(path))
                  if path.suffix.lower() == ".json" else parse_native_ascii(text, str(path)))
        sources.append({"source": str(path.resolve()), "sha256": hashlib.sha256(raw).hexdigest(),
                        "encoding": encoding, "format": "json" if path.suffix.lower() == ".json" else "ascii"})
        issues.extend(result["issues"])
        warnings.extend(result["warnings"])
        for c in result["cases"]:
            key = _case(c)
            target = cases.setdefault(key, _empty_case(key))
            for kind in ("stress_rows", "displacement_rows", "restraint_rows"):
                target[kind].extend(c.get(kind, []))
    return {"schema": NATIVE_SCHEMA, "cases": list(cases.values()), "sources": sources,
            "issues": issues, "warnings": warnings, "native_run_verified": False}


def _tolerances(overrides):
    result = deepcopy(DEFAULT_TOLERANCES)
    if overrides is not None and not isinstance(overrides, dict):
        raise ValueError("Tolerance overrides must be an object.")
    for group, values in (overrides or {}).items():
        if group not in result or not isinstance(values, dict) or set(values) - {"absolute", "relative"}:
            raise ValueError(f"Unknown tolerance group or keys: {group}")
        for k, value in values.items():
            value = _number(value)
            if value < 0:
                raise ValueError("Tolerances must be non-negative.")
            result[group][k] = value
    return result


def _group(field):
    if field.startswith("sif_"):
        return "sif"
    if field == "ratio_percent":
        return "ratio_percent"
    if field in STRESS_FIELDS:
        return "stress_mpa"
    if field.startswith(("dx_", "dy_", "dz_")) or field == "translation_norm_mm":
        return "translation_mm"
    if field.startswith(("rx_", "ry_", "rz_")):
        return "rotation_rad"
    return "force_N" if field.startswith(("fx_", "fy_", "fz_")) else "moment_Nm"


def _typed_restraint_key(row, occurrences):
    rigidity = row.get("rigidity")
    kind = row.get("type")
    if not rigidity or not kind:
        return None
    base = row["node"], str(rigidity).upper(), str(kind).upper()
    occurrences[base] += 1
    return (*base, occurrences[base])


def compare_results(native, reference=None, tolerances=None, *, restraint_mode="strict"):
    """比较全部参考工况与字段，缺工况/行/字段时不能通过。"""
    if restraint_mode not in ("strict", "node_aggregate"):
        raise ValueError("restraint_mode must be strict or node_aggregate.")
    reference_source = None
    if reference is None or isinstance(reference, (str, Path)):
        path = Path(reference or DEFAULT_REFERENCE)
        raw = path.read_bytes()
        reference = json.loads(raw)
        reference_source = {"path": str(path.resolve()), "sha256": hashlib.sha256(raw).hexdigest()}
    else:
        reference = deepcopy(reference)
    if reference.get("schema") != "rkr-comparison-reference/1":
        raise ValueError("Unsupported RKR reference schema.")
    actual = load_native_results(native)
    tol = _tolerances(tolerances)
    checks, issues = [], deepcopy(actual["issues"])
    warnings = deepcopy(actual["warnings"])
    report_cases = []
    missing_field_seen = set()

    def issue(code, **details):
        issues.append({"code": code, **details})

    def check(identity, field, expected, value, re=None, ne=None):
        if expected is None:
            return
        if value is None:
            marker = (identity.split(":")[0], field)
            if marker not in missing_field_seen:
                issue("native_field_missing", identity=identity, field=field)
                missing_field_seen.add(marker)
            return
        expected, value = _number(expected), _number(value)
        chosen = tol[_group(field)]
        absolute = abs(value - expected)
        allowed = chosen["absolute"] + chosen["relative"] * abs(expected)
        checks.append({
            "identity": identity, "field": field, "reference": expected, "native": value,
            "absolute_difference": absolute,
            "relative_difference": absolute / abs(expected) if expected else None,
            "absolute_tolerance": chosen["absolute"], "relative_tolerance": chosen["relative"],
            "allowed_difference": allowed, "matches": absolute <= allowed + 1e-12,
            "reference_evidence": re, "native_evidence": ne,
        })

    def fields(identity, expected, found, names):
        for field in names:
            check(identity, field, expected["normalized"].get(field),
                  found["normalized"].get(field), expected.get("evidence"), found.get("evidence"))

    expected_cases = {}
    for c in reference.get("cases", []):
        k = _case(c)
        if k[0] in expected_cases:
            raise ValueError("Duplicate reference case number.")
        expected_cases[k[0]] = (k, c)
    if not expected_cases:
        raise ValueError("Reference has no cases.")
    actual_cases = defaultdict(list)
    for c in actual["cases"]:
        actual_cases[c["number"]].append(c)
    for number, groups in actual_cases.items():
        if number not in expected_cases:
            issue("unexpected_native_case", case=number)
        if len(groups) > 1:
            issue("ambiguous_native_case_number", case=number)
    for number, (expected_key, ref) in expected_cases.items():
        candidates = actual_cases.get(number, [])
        matching = [c for c in candidates if _case(c) == expected_key]
        if not matching:
            issue("case_missing" if not candidates else "case_definition_mismatch",
                  case=number, expected=list(expected_key),
                  actual=[list(_case(c)) for c in candidates])
            continue
        if len(matching) != 1:
            issue("case_ambiguous", case=number)
            continue
        got = matching[0]
        start_check = len(checks)
        ref_stress = ref.get("stress_rows", [])
        native_stress = got["stress_rows"]
        ref_numeric = [r for r in ref_stress if r.get("numeric_columns_present", True)]
        # 旧采集器省略刚性空端；仅按源顺序比较已有数值，同时标为不完整，不插入伪造行。
        if (len(native_stress) == len(ref_numeric) < len(ref_stress)
                and not any(r["blank"] for r in native_stress)):
            issue("blank_stress_rows_unavailable", case=number,
                  expected=len(ref_stress) - len(ref_numeric))
            aligned_ref = ref_numeric
        else:
            aligned_ref = ref_stress
        if len(native_stress) != len(aligned_ref):
            issue("stress_row_count_mismatch", case=number,
                  reference=len(aligned_ref), native=len(native_stress))
        for i, (r, a) in enumerate(zip(aligned_ref, native_stress), 1):
            identity = f"case{number}:stress:{r.get('row_sequence', i)}:node{r['node']}"
            if a["node"] != r["node"]:
                issue("stress_endpoint_order_mismatch", identity=identity, native_node=a["node"])
                continue
            for metadata in ("report_segment_index", "end_position"):
                if metadata in a and metadata in r and a[metadata] != r[metadata]:
                    issue("stress_endpoint_identity_mismatch", identity=identity, field=metadata)
            blank = r.get("numeric_columns_present") is False
            if blank != a["blank"]:
                issue("stress_blank_status_mismatch", identity=identity)
                continue
            if not blank:
                fields(identity, r, a, STRESS_FIELDS)
            elif any(v is not None for v in a["normalized"].values()):
                issue("native_blank_row_has_values", identity=identity)

        native_disp = defaultdict(list)
        for r in got["displacement_rows"]:
            native_disp[r["node"]].append(r)
        expected_nodes = {r["node"] for r in ref.get("displacement_rows", [])}
        for node in set(native_disp) - expected_nodes:
            issue("unexpected_displacement_node", case=number, node=node)
        for r in ref.get("displacement_rows", []):
            rr = native_disp.get(r["node"], [])
            if len(rr) != 1:
                issue("displacement_node_missing" if not rr else "duplicate_displacement_node",
                      case=number, node=r["node"])
                continue
            fields(f"case{number}:displacement:node{r['node']}", r, rr[0], DISPLACEMENT_FIELDS)

        ref_rest, got_rest = ref.get("restraint_rows", []), got["restraint_rows"]
        if restraint_mode == "strict":
            def indexed(rows):
                occurrences, result = Counter(), {}
                for row in rows:
                    key = _typed_restraint_key(row, occurrences)
                    if key is None:
                        return None
                    result[key] = row
                return result
            rmap, amap = indexed(ref_rest), indexed(got_rest)
            if amap is None:
                issue("restraint_type_metadata_missing", case=number)
                # 保留旧数值可读性，但不宣称约束TYPE已经对齐。
                for i, (r, a) in enumerate(zip(ref_rest, got_rest), 1):
                    if r["node"] == a["node"]:
                        fields(f"case{number}:restraint_untyped_row{i}:node{r['node']}", r, a, RESTRAINT_FIELDS)
            else:
                for key in set(amap) - set(rmap):
                    issue("unexpected_restraint_row", case=number, identity=list(key))
                for key, r in rmap.items():
                    if key not in amap:
                        issue("restraint_row_missing", case=number, identity=list(key))
                    else:
                        fields(f"case{number}:restraint:{key}", r, amap[key], RESTRAINT_FIELDS)
        else:
            warnings.append(f"Case {number}: restraint comparison aggregates by node; TYPE distribution is outside this selected scope.")
            def aggregate(rows):
                result = {}
                for row in rows:
                    target = result.setdefault(row["node"], {"node": row["node"], "normalized": dict.fromkeys(RESTRAINT_FIELDS, 0.0)})
                    for field in RESTRAINT_FIELDS:
                        value = row["normalized"].get(field)
                        if value is None or target["normalized"][field] is None:
                            target["normalized"][field] = None
                        else:
                            target["normalized"][field] += value
                return result
            rmap, amap = aggregate(ref_rest), aggregate(got_rest)
            for node in set(amap) - set(rmap):
                issue("unexpected_restraint_node", case=number, node=node)
            for node, r in rmap.items():
                if node not in amap:
                    issue("restraint_node_missing", case=number, node=node)
                else:
                    fields(f"case{number}:restraint_aggregate:node{node}", r, amap[node], RESTRAINT_FIELDS)

        maxima = {}
        for field in ("code_stress_mpa", "ratio_percent"):
            rr = [r for r in ref_numeric if r["normalized"].get(field) is not None]
            aa = [r for r in native_stress if not r["blank"] and r["normalized"].get(field) is not None]
            if not rr or not aa:
                issue("native_maximum_unavailable", case=number, field=field)
                continue
            rv, av = max(r["normalized"][field] for r in rr), max(r["normalized"][field] for r in aa)
            rn = sorted({r["node"] for r in rr if r["normalized"][field] == rv})
            an = sorted({r["node"] for r in aa if r["normalized"][field] == av})
            check(f"case{number}:maximum", field, rv, av)
            maxima[field] = {"reference": rv, "native": av, "reference_nodes": rn, "native_nodes": an}
            if not set(rn) & set(an):
                issue("maximum_node_mismatch", severity="difference", case=number, field=field,
                      reference_nodes=rn, native_nodes=an)
        if (len(native_disp) == len(expected_nodes)
                and all(len(v) == 1 and all(v[0]["normalized"].get(k) is not None for k in DISPLACEMENT_FIELDS[:3])
                        for v in native_disp.values())):
            rn = max(math.hypot(*(r["normalized"][k] for k in DISPLACEMENT_FIELDS[:3]))
                     for r in ref["displacement_rows"])
            an = max(math.hypot(*(r[0]["normalized"][k] for k in DISPLACEMENT_FIELDS[:3]))
                     for r in native_disp.values())
            check(f"case{number}:maximum", "translation_norm_mm", rn, an)
            maxima["translation_norm_mm"] = {"reference": rn, "native": an, "derived_from_printed_components": True}
        report_cases.append({"number": number, "definition": list(expected_key),
                             "row_counts": {k: {"reference": len(ref.get(k, [])), "native": len(got[k])}
                                            for k in ("stress_rows", "displacement_rows", "restraint_rows")},
                             "comparisons": len(checks) - start_check, "maxima": maxima})
    mismatches = [c for c in checks if not c["matches"]]
    blocking = [i for i in issues if i.get("severity") != "difference"]
    status = "incomplete" if blocking else "failed" if mismatches or issues else "passed"
    return {
        "schema": "rkr-result-comparison/1", "status": status, "passed": status == "passed",
        "scope": {"stress_fields": list(STRESS_FIELDS), "displacement_fields": list(DISPLACEMENT_FIELDS),
                  "restraint_fields": list(RESTRAINT_FIELDS), "restraint_mode": restraint_mode},
        "reference": reference_source or {"schema": reference["schema"]},
        "native_sources": actual.get("sources", []), "native_run_verified": False,
        "meaning": "Numerical comparison only; this report does not establish a new solver run or engineering acceptance.",
        "tolerances": tol,
        "tolerance_formula": "abs(native-reference) <= absolute + relative * abs(reference); relative error is null when reference=0",
        "summary": {"expected_cases": len(expected_cases), "matched_cases": len(report_cases),
                    "comparisons": len(checks), "mismatches": len(mismatches), "issues": len(issues),
                    "blocking_issues": len(blocking)},
        "cases": report_cases, "issues": issues, "warnings": warnings,
        "differences": mismatches, "checks": checks,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("native", nargs="+", help="Complete native ASCII or parsed/collect JSON files.")
    parser.add_argument("--reference", default=str(DEFAULT_REFERENCE))
    parser.add_argument("--output", type=Path, help="Write comparison JSON; stdout otherwise.")
    parser.add_argument("--restraint-mode", choices=("strict", "node_aggregate"), default="strict")
    parser.add_argument("--tolerances", type=Path, help="JSON group -> {absolute,relative}; overrides reported defaults.")
    args = parser.parse_args(argv)
    try:
        tolerances = json.loads(args.tolerances.read_text(encoding="utf-8")) if args.tolerances else None
        result = compare_results(args.native, args.reference, tolerances, restraint_mode=args.restraint_mode)
    except (ValueError, KeyError, TypeError, OSError, OverflowError) as exc:
        result = {"schema": "rkr-result-comparison/1", "status": "incomplete", "passed": False,
                  "native_run_verified": False, "issues": [{"code": "input_error", "message": str(exc)}]}
    output = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if args.output:
        args.output.write_text(output, encoding="utf-8")
    else:
        print(output, end="")
    return 0 if result["status"] == "passed" else 1 if result["status"] == "failed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
