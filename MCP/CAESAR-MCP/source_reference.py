"""自动读取来源文档的应力参考表，不将原报告结果作为本次求解结果。

逐端详表与Highest Stresses摘要分别读取，不将摘要伪装为完整逐端结果。
来源只读取一次，确保文件指纹与提取文字对应同一份字节快照。
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import hashlib
from io import BytesIO
import math
from pathlib import Path
import re

from compare_rkr_results import PSI_MPA, STRESS_FIELDS, parse_native_ascii

SCHEMA = "caesar-source-stress-reference/1"
SUMMARY_SCHEMA = "caesar-source-stress-summary-reference/1"
MAX_BYTES = 50 * 1024 * 1024
MAX_PAGES = 2000
_STRESS_TITLE = re.compile(r"\bSTRESS(?:ES)?\s+REPORT\s*:|单元应力\s*(?:REPORT\s*:|报告)", re.I)
_REPORT_TITLE = re.compile(r"\bREPORT\s*:|(?:节点位移|约束|单元应力)\s*报告", re.I)
_CASE = re.compile(r"CASE\s+(\d+)\s+\(([A-Z]+)\)\s+(.+)", re.I)
_JOB = re.compile(r"^\s*Job(?:\s+Name)?\s*:+\s*(.+?)\s*$", re.I)
_PAGE_MARKER = re.compile(r"^\s*===\s*(?:Original\s+)?PDF\s+page\s+(\d+)\s*===\s*$", re.I)
_TABLE_START = re.compile(r"^\s*(?:Node\b|节点)", re.I)
_STOPS = {"PIPE DATA", "INPUT ECHO", "MATERIAL CHANGES:", "ALLOWABLE STRESS CHANGES",
          "SETUP FILE PARAMETERS", "EXECUTION CONTROL PARAMETERS", "COORDINATE REPORT"}


@dataclass(frozen=True)
class _Line:
    raw: str
    page: int | None
    number: int
    original_pdf_page: int | None = None


class _Unsupported(ValueError):
    def __init__(self, code, message, line=None):
        super().__init__(message)
        self.code = code
        self.line = line


def _clean(value):
    return value.replace("\xa0", " ").replace("\u2212", "-").strip()


def _evidence(source, line):
    result = {"source": str(source), "page": line.page, "line": line.number, "raw": line.raw}
    if line.page is not None:
        result["pdf_page"] = line.page
    if line.original_pdf_page is not None:
        # TXT页标记仅是来源文件声明，不能冒充当前文件的物理PDF页。
        result["original_pdf_page"] = line.original_pdf_page
    return result


def _read(raw, extension, info):
    if extension == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError as exc:
            raise _Unsupported("pdf_dependency_missing", "提取PDF文字需要安装pypdf依赖。") from exc
        try:
            reader = PdfReader(BytesIO(raw))
            if reader.is_encrypted:
                raise _Unsupported("encrypted_pdf", "PDF已加密，不能在未解密时读取应力参考表。")
            if len(reader.pages) > MAX_PAGES:
                raise _Unsupported("page_limit", f"来源PDF超过{MAX_PAGES}页，拒绝无界提取。")
            texts = [page.extract_text() or "" for page in reader.pages]
        except _Unsupported:
            raise
        except Exception as exc:
            raise _Unsupported("pdf_extraction_failed", "PDF文字提取失败，未尝试OCR或图像猜测。") from exc
        info["page_count"] = len(texts)
        info["empty_pdf_pages"] = [n for n, value in enumerate(texts, 1) if not value.strip()]
        if not any(text.strip() for text in texts):
            raise _Unsupported("no_extractable_text", "PDF没有可提取文字，未尝试OCR或图像结果推断。")
        return [[_Line(value, page, n) for n, value in enumerate(text.splitlines(), 1)]
                for page, text in enumerate(texts, 1)]
    for encoding in ("utf-8-sig", "gb18030", "cp1252"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeError:
            continue
    else:
        raise _Unsupported("text_encoding", "无法按已支持的编码读取来源文本。")
    if "\x00" in text or any(ord(c) < 32 and c not in "\t\r\n\f" for c in text):
        raise _Unsupported("binary_text", "来源文本包含二进制控制字符，不能按应力报告读取。")
    info["encoding"] = encoding
    lines, declared_page = [], None
    for n, value in enumerate(text.splitlines(), 1):
        if match := _PAGE_MARKER.fullmatch(value):
            declared_page = int(match[1])
        lines.append(_Line(value, None, n, declared_page))
    return [lines]


def _sections(pages):
    sections = []
    for lines in pages:
        current = None
        for line in lines:
            text = _clean(line.raw)
            if _STRESS_TITLE.search(text):
                if current is not None:
                    sections.append(current)
                current = [line]
            elif (text.upper().startswith("CAESAR II") or _REPORT_TITLE.search(text)
                  or text.upper() in _STOPS or _PAGE_MARKER.fullmatch(text) or _JOB.fullmatch(text)):
                if current is not None:
                    sections.append(current)
                current = None
            elif current is not None:
                current.append(line)
        if current is not None:
            sections.append(current)
    return sections


def _header_unit(lines):
    """同时核对列名、顺序及六个应力量列的明确单位。"""
    values = [_clean(line.raw) for line in lines if line.raw.strip()]
    sif = r"SIF/(?:Index|SSI)"
    en_names = (rf"Node\s+SLP\s+F/A\s+Bending\s+Torsion\s+"
                rf"{sif}\s+In-Plane\s+{sif}\s+Out-Plane\s+{sif}\s+Torsion\s+{sif}\s+Axial\s+"
                r"Code\s+Allowable\s+Ratio\s*%")
    en_split = (rf"Node\s+SLP\s+F/A\s+Bending\s+Torsion\s+"
                rf"{sif}\s+{sif}\s+{sif}\s+{sif}\s+Code\s+Allowable\s+Ratio\s*%")
    zh_split = (rf"节点\s+SLP\s+F/A\s+弯曲\s+扭转\s+"
                rf"{sif}\s+{sif}\s+{sif}\s+{sif}\s+规范(?:应力)?\s+许用(?:值|应力)?\s+比率\s*%")
    unit = [rf"(?P<u{i}>\S+)" for i in range(6)]
    en_inline = (rf"Node\s+SLP\s+{unit[0]}\s+F/A\s+{unit[1]}\s+Bending\s+{unit[2]}\s+"
                 rf"Torsion\s+{unit[3]}\s+{sif}\s+In-Plane\s+{sif}\s+Out-Plane\s+"
                 rf"{sif}\s+Torsion\s+{sif}\s+Axial\s+Code\s+{unit[4]}\s+"
                 rf"Allowable\s+{unit[5]}\s+Ratio\s*%")
    zh_inline = (rf"节点\s+SLP\s+{unit[0]}\s+F/A\s+{unit[1]}\s+弯曲\s+{unit[2]}\s+"
                 rf"扭转\s+{unit[3]}\s+{sif}\s+平面内\s+{sif}\s+平面外\s+"
                 rf"{sif}\s+扭转\s+{sif}\s+轴向\s+规范(?:应力)?\s+{unit[4]}\s+"
                 rf"许用(?:值|应力)?\s+{unit[5]}\s+比率\s*%")
    joined = " ".join(values)
    match = re.fullmatch(en_inline, joined, re.I) or re.fullmatch(zh_inline, joined, re.I)
    if match is None and len(values) >= 2:
        first, rest = values[0], " ".join(values[1:])
        if re.fullmatch(en_names, first, re.I):
            match = re.fullmatch(r"\s+".join(unit), rest, re.I)
        elif re.fullmatch(en_split, first, re.I) or re.fullmatch(zh_split, first, re.I):
            directions = r"In-Plane\s+Out-Plane\s+Torsion\s+Axial" if first.lower().startswith("node") else r"平面内\s+平面外\s+扭转\s+轴向"
            match = re.fullmatch(r"\s+".join(unit[:4]) + r"\s+" + directions + r"\s+" + r"\s+".join(unit[4:]), rest, re.I)
    if match is None:
        raise _Unsupported("stress_columns_unsupported", "应力表列名、顺序或分行表头布局尚未支持，不能猜测列映射。", lines[0])
    tokens = [match[f"u{i}"].lower().rstrip(".") for i in range(6)]
    factors = {"psi": PSI_MPA, "lb./sq.in": PSI_MPA, "lbs./sq.in": PSI_MPA, "mpa": 1.0}
    if any(token not in factors for token in tokens):
        raise _Unsupported("stress_unit_unsupported", "六个应力量列必须逐列明确声明psi或MPa单位。", lines[0])
    if len({factors[token] for token in tokens}) != 1:
        raise _Unsupported("stress_units_mixed", "同一张应力表混用不同应力单位，当前不支持自动读取。", lines[0])
    return "MPa" if factors[tokens[0]] == 1.0 else "psi"


def _tables(section):
    title = section[0]
    tables, case, header, rows = [], None, [], []
    case_tables = 0

    def finish():
        nonlocal header, rows, case_tables
        if header:
            source_unit = _header_unit(header)
            if not rows:
                raise _Unsupported("stress_rows_missing", "已识别应力表头，但没有完整的端点结果行。", header[0])
            tables.append({"title": title, "case": case, "header": header, "rows": rows, "unit": source_unit})
            case_tables += 1
            header, rows = [], []

    for line in section[1:]:
        text = _clean(line.raw)
        if not text or re.fullmatch(r"[-_=+\s]+", text):
            continue
        if text.upper().startswith("CASE "):
            finish()
            if case is not None and not case_tables:
                raise _Unsupported("stress_header_missing", "已声明的应力工况缺少明确端点结果表。", case[3])
            match = _CASE.fullmatch(text)
            if not match or int(match[1]) <= 0:
                raise _Unsupported("case_unsupported", "应力工况编号、类型或表达式缺失，或CASE格式尚未支持。", line)
            case = (int(match[1]), match[2].upper(), re.sub(r"\s+", "", match[3]).upper(), line)
            case_tables = 0
        elif _TABLE_START.match(text):
            finish()
            if case is None:
                raise _Unsupported("case_missing", "应力表所在报告页或章节没有独立、明确的CASE工况。", line)
            header = [line]
        elif header:
            if rows or re.match(r"^[+\-\d.]", text):
                parts = text.split()
                if not re.fullmatch(r"[0-9]+", parts[0]) or int(parts[0]) <= 0:
                    raise _Unsupported("stress_node_unsupported", "应力端点节点必须为正整数，不能猜测或忽略异常行。", line)
                if len(parts) not in (1, 12):
                    raise _Unsupported("stress_row_columns", "应力端行必须为节点加十一项数值，或仅有节点的空刚性端。", line)
                rows.append(line)
            else:
                if len(header) >= 6:
                    raise _Unsupported("stress_header_unsupported", "应力表头没有明确结束，或后续单位和端点行无法识别。", line)
                header.append(line)
    finish()
    if case is not None and not case_tables:
        raise _Unsupported("stress_header_missing", "已声明的应力工况缺少明确端点结果表。", case[3])
    if not tables:
        raise _Unsupported("stress_header_missing", "应力报告中没有可明确识别的受支持端点表。", title)
    return tables


def _parse_table(table, source, caesar_header):
    selected = [caesar_header, table["title"], table["case"][3], *table["header"], *table["rows"]]
    # 先逐行校验数值，以便底层数值转换异常也能绑定精确的来源物理页和行。
    for original in table["rows"]:
        try:
            values = [float(token.replace(",", "").replace("D", "E").replace("d", "e"))
                      for token in _clean(original.raw).split()[1:]]
        except ValueError as exc:
            raise _Unsupported("stress_values_unsupported", "应力端行包含无法识别的数值，未返回部分参考结果。", original) from exc
        if not all(math.isfinite(value) for value in values):
            raise _Unsupported("stress_values_unsupported", "应力端行包含非有限数值，未返回部分参考结果。", original)
    try:
        parsed = parse_native_ascii("\n".join(_clean(line.raw) for line in selected), str(source))
    except ValueError as exc:
        match = re.search(r"(?:at )?line (\d+)", str(exc))
        line = selected[int(match[1]) - 1] if match and 0 < int(match[1]) <= len(selected) else table["header"][0]
        raise _Unsupported("stress_values_unsupported", "应力端行或其单位声明未通过原生文本解析校验，未返回部分参考结果。", line) from exc
    if len(parsed["cases"]) != 1 or len(parsed["cases"][0]["stress_rows"]) != len(table["rows"]):
        raise _Unsupported("stress_rows_incomplete", "未能读取表中全部已声明的应力端行，拒绝返回部分结果。", table["header"][0])
    rows = parsed["cases"][0]["stress_rows"]
    for row, original in zip(rows, table["rows"]):
        row["evidence"] = _evidence(source, original)
        row["source_tokens"] = original.raw.split()[1:]
    return rows


def read_source_stress_reference(source: Path, *, page_range=None) -> dict:
    """读取并归一化来源应力证据，不修改文件，也不运行CAESAR。

    parsed仅表示来源中的明确应力表已解析，不保证工程工况完整，更不代表本次求解。
    任一候选应力表尚未支持时，整个来源返回unsupported，不将部分值标作成功参考。
    """
    path = Path(source).resolve()
    info = {"path": str(path), "sha256": None, "format": path.suffix.lower().lstrip(".")}
    result = {"schema": SCHEMA, "status": "not_found", "source": info, "cases": [], "notes": [], "issues": [],
              "source_report_results_only": True, "newly_calculated": False,
              "native_run_verified": False, "analysis_complete": False, "ready_for_engineering_use": False,
              "scope": {"result_kind": "stress", "fields": list(STRESS_FIELDS),
                        "normalized_units": {"stress": "MPa", "sif": "dimensionless", "ratio": "percent"}}}
    try:
        raw = path.read_bytes()
        info["sha256"] = hashlib.sha256(raw).hexdigest()
        if len(raw) > MAX_BYTES:
            raise _Unsupported("source_size_limit", "来源文档超过50MiB，拒绝无界读取。")
        if path.suffix.lower() not in (".pdf", ".txt", ".out"):
            raise _Unsupported("source_format_unsupported", "应力参考来源仅接受PDF、TXT或文本OUT文件。")
        pages = _read(raw, path.suffix.lower(), info)
        if page_range is not None:
            if (path.suffix.lower() != '.pdf' or not isinstance(page_range, (list, tuple)) or len(page_range) != 2
                    or any(type(n) is not int for n in page_range) or not 1 <= page_range[0] <= page_range[1] <= len(pages)):
                raise _Unsupported('source_page_selection', '应力详表页范围必须为原PDF有效物理页闭区间。')
            info['page_range'] = list(page_range)
            pages = pages[page_range[0] - 1:page_range[1]]
        lines = [line for page in pages for line in page]
        caesar = next((line for line in lines if _clean(line.raw).upper().startswith("CAESAR II")), None)
        sections = _sections(pages)
        if not sections:
            result["notes"].append("未发现具有明确标题的CAESAR来源应力报告，未推断或补填参考值。")
            return result
        if caesar is None:
            raise _Unsupported("caesar_identity_missing", "应力表没有明确的CAESAR II报告身份，不能自动作为来源结果。", sections[0][0])
        jobs = {}
        for line in lines:
            if match := _JOB.fullmatch(_clean(line.raw)):
                jobs.setdefault(re.sub(r"\s+", " ", match[1]).upper(), (match[1], line))
        if len(jobs) > 1:
            raise _Unsupported("mixed_models", "来源包含多个明确CAESAR任务身份，不能自动合并为同一模型的参考结果。", list(jobs.values())[1][1])
        if jobs:
            info["job"] = next(iter(jobs.values()))[0]
        if path.suffix.lower() == ".pdf":
            for page in pages:
                if not any(_STRESS_TITLE.search(_clean(line.raw)) for line in page):
                    for line in page:
                        if _TABLE_START.match(_clean(line.raw)) and "SLP" in line.raw.upper() and re.search(r"Ratio|比率", line.raw, re.I):
                            raise _Unsupported("unscoped_stress_page", "PDF物理页出现疑似应力表，但该页缺少明确应力报告标题，不能当作续页拼接。", line)
        cases, definitions, last_key = {}, {}, None
        units, headers = set(), []
        for section in sections:
            for table in _tables(section):
                key = table["case"][:3]
                if key[0] in definitions and definitions[key[0]] != key:
                    raise _Unsupported("mixed_case_definitions", "同一CASE编号对应不同应力类型或表达式，不能安全对齐来源结果。", table["case"][3])
                if key != last_key and key in cases:
                    raise _Unsupported("repeated_case_block", "同一CASE在其他工况后再次出现，无法安全判定为同一模型的连续结果。", table["case"][3])
                definitions[key[0]] = key
                current = cases.setdefault(key, {"number": key[0], "stress_type": key[1], "expression": key[2],
                                                 "stress_rows": [], "displacement_rows": [], "restraint_rows": []})
                current["stress_rows"].extend(_parse_table(table, path, caesar))
                headers.append({"case_number": key[0], "unit": table["unit"],
                                "evidence": [_evidence(path, line) for line in table["header"]]})
                units.add(table["unit"])
                last_key = key
        for case in cases.values():
            counts = Counter()
            for sequence, row in enumerate(case["stress_rows"], 1):
                counts[row["node"]] += 1
                row.update(row_sequence=sequence, node_occurrence=counts[row["node"]])
        result.update(status="parsed", cases=list(cases.values()), table_headers=headers)
        info["stress_units"] = sorted(units)
        info["stress_pdf_pages"] = sorted({row["evidence"]["page"] for case in cases.values() for row in case["stress_rows"]
                                           if row["evidence"]["page"] is not None})
        result["notes"].append("数据仅为来源文档参考；全部端点行及仅有节点的空刚性端均保留原始顺序和证据。")
        result["notes"].append("解析范围仅为明确的文字应力表，不保证模型工况完整，也不代表本次已完成新的原生计算。")
        if info.get("empty_pdf_pages"):
            result["notes"].append("部分PDF页没有可提取文字；未尝试OCR或依据图像推断结果。")
    except _Unsupported as exc:
        issue = {"code": exc.code, "message": str(exc)}
        if exc.line is not None:
            issue["evidence"] = _evidence(path, exc.line)
        result.update(status="unsupported", cases=[], issues=[issue])
    except OSError:
        result.update(status="unsupported", cases=[], issues=[{"code": "source_read_error", "message": "无法读取来源文件，请检查路径和访问权限。"}])
    return result


# 摘要每个峰值的节点属于本行；尤其不能把比率节点移给下一行的规范应力。
SUMMARY_FIELDS = (
    "ratio_percent", "code_stress_mpa", "ope_stress_mpa", "allowable_mpa",
    "axial_stress_mpa", "bending_mpa", "torsion_mpa", "hoop_stress_mpa",
    "max_stress_intensity_mpa",
)
# 来源表按原单位展示；指标名称不携带归一化比较所用的MPa或百分号。
SUMMARY_FIELD_LABELS = {
    "ratio_percent": "应力比", "code_stress_mpa": "规范应力", "ope_stress_mpa": "运行应力",
    "allowable_mpa": "许用应力", "axial_stress_mpa": "轴向应力", "bending_mpa": "弯曲应力",
    "torsion_mpa": "扭转应力", "hoop_stress_mpa": "环向应力", "max_stress_intensity_mpa": "最大应力强度",
    "source_code_check": "原报告规范检查",
}
_SUMMARY_CASE = re.compile(r"(?:LOAD\s*CASE|CASE)\s+(\d+)\s+\(([A-Z][A-Z-]*)\)\s+(.+)", re.I)
_HIGHEST = re.compile(r"Highest\s+Stresses\s*:\s*\(\s*([^()]+?)\s*\)\s*(.+)", re.I)
_CHECK = re.compile(
    r"(CODE\s+STRESS\s+CHECK\s+(?:PASSED|FAILED|UNKNOWN)|NO\s+CODE\s+STRESS\s+CHECK\s+PROCESSED)\s*:\s*(.+)", re.I)
_SUMMARY_UNITS = {"mpa": 1.0, "kpa": 0.001, "psi": PSI_MPA,
                  "lb./sq.in": PSI_MPA, "lbs./sq.in": PSI_MPA}
_SUMMARY_METRICS = {"Axial Stress": "axial_stress_mpa", "Bending Stress": "bending_mpa",
                    "Torsion Stress": "torsion_mpa", "Hoop Stress": "hoop_stress_mpa",
                    "Max Stress Intensity": "max_stress_intensity_mpa", "3D Max Intensity": "max_stress_intensity_mpa"}
_SUMMARY_TYPES = {"HYD", "OPE", "SUS", "ALT-SUS", "OCC", "ALT-OCC", "EXP", "FAT", "HGR", "CRP"}
_DYNAMIC_SCOPE = re.compile(
    r"LISTING OF DYNAMIC LOAD CASES|NATURAL FREQUENCY REPORT|AN[AÁ]LISE\s+(?:MODAL|HARM[OÔ]NICA)|"
    r"(?:DYNAMIC|MODAL|HARMONIC)\s+ANALYSIS|SPECTRUM/TIME HISTORY", re.I)
_STATIC_SCOPE = re.compile(r"LISTING OF STATIC LOAD CASES|AN[AÁ]LISE\s+EST[AÁ]TICA|STATIC\s+ANALYSIS", re.I)


def _summary_identity(text, line):
    match = _SUMMARY_CASE.fullmatch(_clean(text))
    if not match or int(match[1]) <= 0:
        raise _Unsupported("summary_case_unsupported", "摘要缺少明确的工况编号、类型或定义。", line)
    number, kind, definition = int(match[1]), match[2].upper(), match[3].strip()
    expression = re.sub(r"\s+", "", definition).upper()
    # L5=L2-L4中的L5只是本工况标签；原定义仍完整保留。
    canonical = re.sub(rf"^L{number}=", "", expression)
    return {"number": number, "stress_type": kind, "definition": definition,
            "expression": expression, "canonical_expression": canonical,
            "identity_evidence": line}


def _summary_key(case):
    return case["number"], case["stress_type"], case["canonical_expression"]


def _summary_number(token, line, *, node=False):
    if token.upper() in {"UNKNOWN", "UNDEFINED", "N/A", "---", "*****"}:
        return None
    try:
        value = float(token.replace(",", "").replace("D", "E").replace("d", "e"))
    except ValueError as exc:
        raise _Unsupported("summary_value_unsupported", "摘要包含无法可靠读取的数值。", line) from exc
    if not math.isfinite(value) or (node and (value <= 0 or not value.is_integer())):
        raise _Unsupported("summary_value_unsupported", "摘要数值必须有限，节点必须为正整数。", line)
    return int(value) if node else value


def _summary_cases(pages, source):
    cases, current, pending_check = [], None, None
    static, caesar, job, piping_code = True, None, None, None

    def finish():
        nonlocal current
        if current is None:
            return
        metrics = current["metrics"]
        if "ratio_percent" not in metrics or not ({"code_stress_mpa", "ope_stress_mpa"} & metrics.keys()) or "allowable_mpa" not in metrics:
            raise _Unsupported("summary_fields_missing", "Highest Stresses摘要缺少比率、应力或许用值，未返回部分摘要。", current.pop("_line"))
        check = current["code_check"]
        ratio, allowable = metrics["ratio_percent"]["value"], metrics["allowable_mpa"]["value"]
        stress = metrics.get("code_stress_mpa", metrics.get("ope_stress_mpa", {})).get("value")
        # 未执行规范检查、OPE零许用值、UNKNOWN都不能由小比率变成“合格”。
        if (current["stress_type"] == "OPE" or current["stress_type"] not in _SUMMARY_TYPES
                or allowable is None or allowable <= 0 or ratio is None or stress is None):
            check["status"] = "not_checked" if current["stress_type"] == "OPE" or allowable == 0 else "unknown"
            check["qualified"] = None
        elif check["reported_status"] == "passed":
            check["status"] = "passed" if 0 <= ratio <= 100 else "inconsistent"
            check["qualified"] = True if check["status"] == "passed" else None
        elif check["reported_status"] == "failed":
            check["status"], check["qualified"] = "failed", False
        else:
            check["status"], check["qualified"] = check["reported_status"], None
        current["pdf_pages"] = sorted({proof["pdf_page"] for metric in metrics.values()
                                       for proof in metric["evidence"] if "pdf_page" in proof})
        current.pop("_line")
        cases.append(current)
        current = None

    def metric(field, token, node_token, line, *, maximum=True):
        if field in current["metrics"]:
            raise _Unsupported("summary_metric_repeated", "同一摘要工况重复声明同一指标，不能安全合并。", line)
        original = _summary_number(token, line)
        ratio = field == "ratio_percent"
        current["metrics"][field] = {
            "label": SUMMARY_FIELD_LABELS[field],
            "value": original if ratio or original is None else original * current["_factor"],
            "unit": "%" if ratio else "MPa", "source_value": original,
            "source_unit": "%" if ratio else current["source_stress_unit"],
            "source_token": token, "node": _summary_number(node_token, line, node=True) if node_token else None,
            "source_node_token": node_token,
            "node_explicit": bool(node_token), "kind": "maximum" if maximum else "reported_summary_value",
            "evidence": [_evidence(source, line)],
        }

    for page in pages:
        for line in page:
            text = _clean(line.raw)
            if _DYNAMIC_SCOPE.search(text):
                finish()
                static, pending_check = False, None
            if _STATIC_SCOPE.search(text):
                static, pending_check = True, None
            if text.upper().startswith("CAESAR II"):
                caesar = line
            if match := _JOB.fullmatch(text):
                job = match[1]
            if text.upper().startswith("PIPING CODE:"):
                piping_code = text.split(":", 1)[1].strip()
            if not static:
                continue
            if match := _CHECK.fullmatch(text):
                finish()
                state = match[1].upper()
                status = "not_checked" if state.startswith("NO ") else "passed" if state.endswith("PASSED") else "failed" if state.endswith("FAILED") else "unknown"
                pending_check = (_summary_identity(match[2], line), status, line)
                continue
            if match := _HIGHEST.fullmatch(text):
                finish()
                if caesar is None:
                    raise _Unsupported("caesar_identity_missing", "摘要没有明确CAESAR II报告身份。", line)
                identity = _summary_identity(match[2], line)
                unit = match[1].strip()
                factor = _SUMMARY_UNITS.get(unit.lower().rstrip("."))
                if factor is None:
                    raise _Unsupported("summary_unit_unsupported", "摘要应力单位尚未支持，不能猜测换算。", line)
                matched_check = pending_check is not None and _summary_key(pending_check[0]) == _summary_key(identity)
                reported = pending_check[1] if matched_check else "unknown"
                current = {k: v for k, v in identity.items() if k != "identity_evidence"}
                current.update(source_stress_unit=unit, metrics={}, job=job, piping_code=piping_code,
                               evidence=_evidence(source, line), caesar_evidence=_evidence(source, caesar),
                               code_check={"reported_status": reported, "status": reported, "qualified": None,
                                           "evidence": _evidence(source, pending_check[2]) if matched_check else None},
                               _factor=factor, _line=line)
                pending_check = None
                continue
            if text.lower().startswith("highest stresses"):
                raise _Unsupported("summary_header_unsupported", "Highest Stresses标题或单位布局不完整。", line)
            if current is None:
                continue
            if match := re.fullmatch(r"(?:CodeStress\s+)?Ratio\s*\(%\)\s*:\s*(\S+)(?:\s+@?Node\s+(\S+))?", text, re.I):
                metric("ratio_percent", match[1], match[2], line)
            elif match := re.fullmatch(r"(Code|OPE)\s+Stress\s*:\s*(\S+)\s+Allowable(?:\s+Stress)?\s*:\s*(\S+)", text, re.I):
                metric("ope_stress_mpa" if match[1].upper() == "OPE" else "code_stress_mpa", match[2], None, line, maximum=False)
                metric("allowable_mpa", match[3], None, line, maximum=False)
            else:
                for label, field in _SUMMARY_METRICS.items():
                    match = re.fullmatch(re.escape(label) + r"\s*:\s*(\S+)(?:\s+@?Node\s+(\S+))?", text, re.I)
                    if match:
                        metric(field, match[1], match[2], line)
                        break
                else:
                    if re.match(r"(?:(?:CodeStress\s+)?Ratio|Code Stress|OPE Stress|Allowable(?: Stress)?|Axial Stress|Bending Stress|Torsion Stress|Hoop Stress|Max Stress Intensity|3D Max Intensity)\s*(?:\(%\))?\s*:", text, re.I):
                        raise _Unsupported("summary_metric_unsupported", "摘要指标布局不完整，不能猜测数值或节点。", line)
    finish()
    identities, jobs = set(), set()
    for case in cases:
        if case["number"] in identities:
            raise _Unsupported("summary_case_repeated", "多个摘要重复使用同一工况编号，请明确选择静态物理页范围。")
        identities.add(case["number"])
        if case.get("job"):
            jobs.add(re.sub(r"\s+", " ", case["job"]).upper())
        case.pop("_factor")
    if len(jobs) > 1:
        raise _Unsupported("mixed_models", "摘要包含多个明确任务身份，不能自动合并。")
    return cases


def read_source_stress_summary_reference(source: Path, page_numbers=None, *, page_range=None) -> dict:
    """独立读取静态Highest Stresses摘要；页码为原PDF从1开始的物理页。

    不重建逐节点表，不推断没有明示的峰值节点，也不运行或认证本次求解。
    """
    path = Path(source).resolve()
    info = {"path": str(path), "sha256": None, "format": path.suffix.lower().lstrip(".")}
    result = {"schema": SUMMARY_SCHEMA, "status": "not_found", "source": info, "cases": [], "notes": [], "issues": [],
              "source_report_results_only": True, "newly_calculated": False, "native_run_verified": False,
              "analysis_complete": False, "ready_for_engineering_use": False,
              "scope": {"result_kind": "stress_summary", "fields": list(SUMMARY_FIELDS),
                        "normalized_units": {"stress": "MPa", "ratio": "percent"}}}
    try:
        raw = path.read_bytes()
        info["sha256"] = hashlib.sha256(raw).hexdigest()
        if len(raw) > MAX_BYTES:
            raise _Unsupported("source_size_limit", "来源文档超过50MiB，拒绝无界读取。")
        if path.suffix.lower() not in (".pdf", ".txt", ".out"):
            raise _Unsupported("source_format_unsupported", "摘要来源仅接受PDF、TXT或文本OUT文件。")
        pages = _read(raw, path.suffix.lower(), info)
        if page_range is not None:
            if (page_numbers is not None or not isinstance(page_range, (list, tuple)) or len(page_range) != 2
                    or any(type(n) is not int for n in page_range) or not 1 <= page_range[0] <= page_range[1] <= len(pages)):
                raise _Unsupported("summary_page_selection", "摘要页范围必须是原PDF有效物理页闭区间，且不能与逐页选择同时使用。")
            info["page_range"] = list(page_range)
            page_numbers = range(page_range[0], page_range[1] + 1)
        if page_numbers is not None:
            if (path.suffix.lower() != '.pdf' or not isinstance(page_numbers, (list, tuple, range))
                    or not 0 < len(page_numbers) <= MAX_PAGES):
                raise _Unsupported("summary_page_selection", "摘要页范围必须为原PDF中有效且从1开始的物理页码。")
            selected = list(page_numbers)
            if any(type(n) is not int or not 1 <= n <= len(pages) for n in selected):
                raise _Unsupported("summary_page_selection", "摘要页范围必须为原PDF中有效且从1开始的物理页码。")
            selected = sorted(set(selected))
            info["selected_pdf_pages"] = selected
            pages = [pages[n - 1] for n in selected]
        cases = _summary_cases(pages, path)
        if not cases:
            result["notes"].append("未发现可明确读取的静态Highest Stresses摘要；未把模态或谐波结果并入静态参考。")
            return result
        result.update(status="parsed", cases=cases)
        info["stress_pdf_pages"] = sorted({page for case in cases for page in case["pdf_pages"]})
        info["stress_units"] = sorted({case["source_stress_unit"] for case in cases})
        result["notes"] = ["来源仅提供应力摘要，不代表完整逐节点详表或本次求解结果。",
                           "每项节点仅采用该指标本行明示的节点；规范应力及许用应力行未写节点时保留为空。",
                           "源报告的规范检查状态单独保留；OPE、零许用值、UNKNOWN或未执行检查均不自动判为合格。"]
    except _Unsupported as exc:
        issue = {"code": exc.code, "message": str(exc)}
        if exc.line is not None:
            issue["evidence"] = _evidence(path, exc.line)
        result.update(status="unsupported", cases=[], issues=[issue])
    except OSError:
        result.update(status="unsupported", cases=[], issues=[{"code": "source_read_error", "message": "无法读取摘要来源文件。"}])
    return result
