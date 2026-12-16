"""把逐字段审计数据排成三模块中文 PDF，不推断输入或结果是否可信。

输入协议为 ``caesar-modular-report/1``。源页和截图均来自输入证据；本模块
不启动 CAESAR、不截图，也不将准备好的卡片视为已完成原生核对。截图按原始
像素嵌入，源 PDF 页/片段通过 pypdf 合并向量内容，无需本机安装 Poppler。
``source_page`` 从 1 开始，``source_bbox`` 为从可见页左上角起算的 point
坐标 ``[x0, y0, x1, y1]``，省略时保留整张源页。
"""

from __future__ import annotations

from collections import Counter
from copy import copy
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from html import escape
from io import BytesIO
import math
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Mapping


SCHEMA = "caesar-modular-report/1"
_STATUS = {
    "native_match": "原生回读一致",
    "native_mismatch": "原生回读有差异",
    "prepared_match": "已准备一致 / 待原生核对",
    "prepared_mismatch": "已准备有差异 / 待原生核对",
    "unverified": "未核验",
    "missing": "缺少证据",
    "match": "一致",
    "mismatch": "有差异",
    "matched": "一致",
    "difference": "有差异",
    "current_native_result": "本次原生结果",
    "pending": "待完成",
    "compared": "已列出参考与本次差异",
    "results_only": "仅有本次结果",
    "failed": "失败",
    "warning": "警告",
    "warn": "警告",
    "error": "错误",
    "critical": "严重",
    "info": "说明",
    "pass": "通过",
    "passed": "通过",
    "not_comparable": "不可直接比较",
    "not_verified": "未核验",
}
_RESULT_TITLES = {
    "compared": "参考结果与本次结果差异",
    "results_only": "本次可信结果",
    "pending": "等待求解结果",
    "unverified": "本次结果尚未核验",
    "failed": "求解或结果处理失败",
}
_KEY_LABELS = {
    "location": "位置 / 工况", "field": "字段", "source_value": "源文档值",
    "actual_value": "本次值", "unit": "单位", "status": "核对状态",
    "evidence": "证据 / 页码", "source": "源文档", "prepared": "准备输入",
    "native": "原生回读", "path": "文件", "page": "页", "pages": "页码",
    "source_page": "源页", "source_pages": "源页", "line": "行", "lines": "行",
    "line_number": "行号", "line_start": "起始行", "line_end": "结束行",
    "text": "原文", "excerpt": "原文片段", "raw": "原文", "value": "值",
    "raw_value": "原始值", "raw_unit": "原始单位", "kind": "类型",
    "record": "记录", "record_index": "记录号", "field_path": "字段路径",
    "screenshots": "界面截图", "screenshot": "界面截图", "label": "说明",
    "absolute_difference": "绝对差值", "relative_difference_percent": "相对差值 %",
    "reference_value": "参考值", "current_value": "本次值", "difference": "差值",
    "delta": "差值", "relative_delta_percent": "相对差值 %", "severity": "级别",
    "issue": "问题 / 待调整项", "action": "人工调整 / 建议动作", "case": "工况",
    "node": "节点", "element": "单元", "model_fingerprint": "模型指纹",
    "source_nodes": "源最大值节点", "actual_nodes": "本次最大值节点",
    "input_fingerprint": "输入文件指纹", "sha256": "SHA-256",
    "source_sha256": "源文档 SHA-256", "reason": "原因", "verified": "已验证",
}
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_FIELD_LABELS = {
    "slp_mpa": "SLP 应力", "f_over_a_mpa": "F/A 应力", "bending_mpa": "弯曲应力",
    "torsion_mpa": "扭转应力", "sif_in_plane": "面内 SIF", "sif_out_plane": "面外 SIF",
    "sif_torsion": "扭转 SIF", "sif_axial": "轴向 SIF", "code_stress_mpa": "规范应力 (MPa)",
    "allowable_mpa": "许用应力 (MPa)", "ratio_percent": "应力比 (%)",
    "blank_stress_endpoint": "空刚性端（未打印数值）",
}


def _display(value: Any) -> str:
    """保留零、负号和数值精度；仅处理不能进入 PDF 段落的控制字符。"""
    if value is None or value == "":
        return "未提供"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, Mapping):
        return "\n".join(f"{_KEY_LABELS.get(str(k), str(k))}: {_display(v)}" for k, v in value.items()) or "未提供"
    if isinstance(value, (list, tuple)):
        return "；".join(_display(v) for v in value) or "未提供"
    text = str(value)
    # 文档排版统一使用 ASCII 连字符，不改变磁盘上的文件和数据。
    text = text.translate(str.maketrans({"\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-", "\u2212": "-"}))
    return _CONTROL_CHARS.sub("", text)


def _status(value: Any) -> str:
    return _STATUS.get(str(value), _display(value))


def _number_ranges(numbers: set[int]) -> str:
    """将页行集合写成短范围；不丢弃中间不连续的编号。"""
    result: list[str] = []
    for number in sorted(numbers):
        if not result or number != previous + 1:
            result.append(str(number))
            start = number
        else:
            result[-1] = f"{start}-{number}"
        previous = number
    return ",".join(result)


def _evidence_summary(value: Any) -> str:
    """表内只重复精确定位和短引用，完整证据另存中文 JSON 附件。"""
    if not isinstance(value, Mapping):
        return _display(value)
    parts: list[str] = []
    branches = [(key, value[key]) for key in ("source", "native", "prepared") if value.get(key)]
    if not branches:
        branches = [("evidence", value)]
    for kind, branch in branches:
        # cards.json 的路径及相同准备值已在全表说明和文件指纹中记录。
        if kind == "prepared" and isinstance(branch, Mapping) and len(branches) > 1:
            if not branch.get("provenance") or branch.get("provenance") == value.get("source"):
                continue
        pages: set[int] = set()
        lines: set[int] = set()
        paths: set[str] = set()
        quotes: list[str] = []
        identifiers: list[str] = []
        stack = [branch]
        while stack:
            item = stack.pop()
            if isinstance(item, Mapping):
                for key, child in item.items():
                    if key in {"page", "pdf_page", "source_page"} and isinstance(child, int) and not isinstance(child, bool):
                        pages.add(child)
                    elif key in {"line", "line_number", "line_start", "line_end"} and isinstance(child, int) and not isinstance(child, bool):
                        lines.add(child)
                    elif key == "path" and isinstance(child, str):
                        paths.add(Path(child).name)
                    elif key in {"text", "excerpt", "raw", "raw_value", "raw_unit"} and child not in (None, "") and not isinstance(child, (list, dict)):
                        quote = " ".join(str(child).split())
                        if quote not in quotes:
                            quotes.append(quote)
                    elif key in {"element", "node", "field"} and isinstance(child, (str, int)):
                        label = f"{_KEY_LABELS.get(key, key)}{child}"
                        if label not in identifiers:
                            identifiers.append(label)
                    elif isinstance(child, (Mapping, list, tuple)):
                        stack.append(child)
            elif isinstance(item, (list, tuple)):
                stack.extend(reversed(item))
        refs = []
        if pages:
            refs.append("第" + _number_ranges(pages) + "页")
        if lines:
            refs.append("行" + _number_ranges(lines))
        if paths:
            refs.append(" / ".join(sorted(paths)))
        refs.extend(identifiers[:2])
        text = " ".join(refs)
        if kind == "source" and quotes:
            quote = quotes[0]
            text += f" 引文：{quote[:70]}" + ("…" if len(quote) > 70 else "")
        if not text:
            text = _display(branch)
            if len(text) > 130:
                text = text[:130] + "…（完整见 JSON）"
        parts.append(f"{_KEY_LABELS.get(kind, kind)}：{text}")
    return "\n".join(parts) or "完整证据见 JSON 附件"


def _dependencies() -> dict[str, Any]:
    """依赖延迟导入，导入本模块不会使非 PDF 的工作流失效。"""
    try:
        from PIL import Image as PILImage
        from pypdf import PdfReader, PdfWriter, Transformation
        from pypdf.generic import RectangleObject
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4, landscape
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.lib.utils import ImageReader
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.platypus import (
            CondPageBreak, Flowable, LongTable, PageBreak, Paragraph, SimpleDocTemplate, Spacer,
            Table, TableStyle,
        )
    except ImportError as exc:
        raise RuntimeError("PDF 报告需要 reportlab、Pillow 和 pypdf，请安装项目依赖。") from exc
    return locals()


def _font_candidates() -> list[Path]:
    """优先嵌入可发现的中文字库，未安装时使用 ReportLab 内置中文 CID 字体。"""
    paths: list[Path] = []
    if os.environ.get("CAESAR_REPORT_FONT"):
        paths.append(Path(os.environ["CAESAR_REPORT_FONT"]))
    windows = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    paths.extend(windows / name for name in ("msyh.ttc", "simsun.ttc", "simhei.ttf"))
    paths.extend(Path(name) for name in (
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansSC-Regular.ttf",
        "/System/Library/Fonts/PingFang.ttc",
    ))
    return paths


@lru_cache(maxsize=8)
def _embedded_font(path: str) -> str:
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    name = "CaesarCJK_" + sha256(path.encode("utf-8")).hexdigest()[:12]
    if name not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(name, path, subfontIndex=0))
        pdfmetrics.registerFontFamily(name, normal=name, bold=name, italic=name, boldItalic=name)
    return name


def _choose_font(lib: dict[str, Any]) -> dict[str, Any]:
    for path in _font_candidates():
        if not path.is_file():
            continue
        try:
            return {"name": _embedded_font(str(path)), "embedded": True, "source": str(path)}
        except Exception:
            # 有些 Noto/PingFang 集合为 CFF 轮廓，不受 ReportLab TTFont 支持。
            continue
    pdfmetrics = lib["pdfmetrics"]
    name = "STSong-Light"
    if name not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(lib["UnicodeCIDFont"](name))
    pdfmetrics.registerFontFamily(name, normal=name, bold=name, italic=name, boldItalic=name)
    return {"name": name, "embedded": False, "source": "ReportLab 内置中文 CID 字体"}


def _sha(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _resolve_path(value: Any, bases: list[Path]) -> Path | None:
    if not isinstance(value, (str, os.PathLike)) or not str(value).strip():
        return None
    path = Path(value).expanduser()
    if path.is_absolute():
        return path.resolve()
    for base in bases:
        candidate = (base / path).resolve()
        if candidate.is_file():
            return candidate
    return (bases[0] / path).resolve()


@dataclass
class _Source:
    path: Path | None
    kind: str
    declared_sha256: str
    actual_sha256: str | None = None
    reader: Any = None
    problem: str | None = None


def _load_source(data: Mapping[str, Any], bases: list[Path], lib: dict[str, Any], warnings: list[str]) -> _Source:
    record = data.get("source") or {}
    if not isinstance(record, Mapping):
        record = {}
    path = _resolve_path(record.get("path"), bases)
    kind = str(record.get("type") or (path.suffix.lstrip(".") if path else "未提供")).lower()
    source = _Source(path, kind, str(record.get("sha256") or "").lower())
    if path is None or not path.is_file():
        source.problem = "源文档不存在或未提供，无法嵌入原始页。"
    else:
        try:
            source.actual_sha256 = _sha(path)
            if record.get("verified") is False:
                source.problem = "源文档未通过当前修订的来源核验，已停止嵌入原始页。"
            elif source.declared_sha256 and source.declared_sha256 != source.actual_sha256:
                source.problem = "源文档 SHA-256 与清单不符，已停止嵌入原始页。"
            elif kind in {"pdf", "application/pdf"}:
                reader = lib["PdfReader"](str(path))
                if reader.is_encrypted and not reader.decrypt(""):
                    source.problem = "源 PDF 已加密，无法读取原始页。"
                else:
                    source.reader = reader
            elif kind not in {"txt", "text", "text/plain", "json", "cii", "ntxt", "未提供"}:
                source.problem = f"源文档类型为 {kind}，未将它当作 PDF 嵌入。"
        except Exception as exc:
            source.problem = f"源文档读取失败，无法嵌入原始页：{type(exc).__name__}。"
    if source.problem:
        warnings.append(source.problem)
    return source


def _input_fingerprints(data: Mapping[str, Any]) -> dict[str, str]:
    evidence = data.get("evidence") or {}
    if isinstance(evidence, Mapping) and isinstance(evidence.get("input_fingerprint"), Mapping):
        return {Path(str(k)).name.lower(): str(v).lower() for k, v in evidence["input_fingerprint"].items()}
    fingerprints = data.get("fingerprints") or {}
    if not isinstance(fingerprints, Mapping):
        return {}
    expected_names = {"cards.json", "model.cii", "model._a", "model._j", "requested.json"}
    return {Path(str(k)).name.lower(): str(v).lower() for k, v in fingerprints.items()
            if Path(str(k)).name.lower() in expected_names}


@dataclass
class _Screenshot:
    record: Mapping[str, Any]
    path: Path
    raw: bytes
    width: int
    height: int
    sha256: str
    bbox: list[float] | None = None


def _screenshots(data: Mapping[str, Any], source: _Source, bases: list[Path], lib: dict[str, Any], warnings: list[str]) -> tuple[list[_Screenshot], list[dict[str, str]]]:
    evidence = data.get("evidence") or {}
    manifest = evidence.get("screenshots", []) if isinstance(evidence, Mapping) else []
    if not manifest:
        manifest = data.get("screenshots") or []
    if not isinstance(manifest, list):
        manifest = []
        warnings.append("截图清单格式不正确，未嵌入界面截图。")
    rejected: list[dict[str, str]] = []
    if isinstance(evidence, Mapping):
        for item in evidence.get("rejected") or []:
            if isinstance(item, Mapping):
                rejected.append({"path": str(item.get("path") or "未提供"), "reason": str(item.get("reason") or "证据清单已拒绝")})
    expected = _input_fingerprints(data)
    valid: list[_Screenshot] = []
    for item in manifest:
        if not isinstance(item, Mapping):
            rejected.append({"path": "未提供", "reason": "截图记录不是对象"})
            continue
        path = _resolve_path(item.get("path"), bases)
        reason: str | None = None
        raw = b""
        digest = ""
        width = height = 0
        bbox = None
        if item.get("verified") is False:
            reason = "截图清单标记为未通过验证"
        elif path is None or not path.is_file():
            reason = "实际截图文件不存在"
        else:
            try:
                raw = path.read_bytes()
                digest = sha256(raw).hexdigest()
                declared = str(item.get("sha256") or "").lower()
                if declared and declared != digest:
                    reason = "截图 SHA-256 不符"
                else:
                    with lib["PILImage"].open(BytesIO(raw)) as image:
                        image.verify()
                    with lib["PILImage"].open(BytesIO(raw)) as image:
                        image.load()
                        width, height = image.size
                        if image.format not in {"PNG", "JPEG", "BMP", "TIFF", "GIF", "WEBP"}:
                            reason = "截图格式不受支持"
            except Exception as exc:
                reason = f"实际截图不可读取：{type(exc).__name__}"
        if reason is None and item.get("screenshot_bbox") is not None:
            try:
                bbox = [float(value) for value in item["screenshot_bbox"]]
                if len(bbox) != 4 or not all(math.isfinite(value) for value in bbox):
                    raise ValueError
                x0, y0, x1, y1 = bbox
                if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height):
                    raise ValueError
            except (TypeError, ValueError, OverflowError):
                reason = "截图显示区域 screenshot_bbox 无效，未改用其他区域"
        binding = item.get("input_fingerprint")
        if reason is None and isinstance(binding, Mapping) and expected:
            supplied = {Path(str(k)).name.lower(): str(v).lower() for k, v in binding.items()}
            if any(supplied.get(name) != digest for name, digest in expected.items()):
                reason = "截图输入文件指纹不属于当前修订"
        elif reason is None and item.get("model_fingerprint") and expected:
            model_hashes = {value for name, value in expected.items() if name in {"model.cii", "model._a"}}
            if str(item["model_fingerprint"]).lower() not in model_hashes:
                reason = "截图模型指纹不属于当前修订"
        elif reason is None and expected and item.get("verified") is not True:
            reason = "截图缺少当前修订的输入文件指纹"
        if reason is None and item.get("source_sha256"):
            if str(item["source_sha256"]).lower() != source.actual_sha256:
                reason = "截图绑定的源文档 SHA-256 不符"
        if reason is not None:
            rejected.append({"path": str(path or item.get("path") or "未提供"), "reason": reason})
        else:
            valid.append(_Screenshot(item, path, raw, width, height, digest, bbox))
    for item in rejected:
        warnings.append(f"截图未采用：{item['reason']}；{item['path']}")
    return valid, rejected


@dataclass
class _Fragment:
    page: Any
    source_page: int
    bbox: list[float]
    pdf_box: tuple[float, float, float, float]


def _source_fragment(source: _Source, item: Mapping[str, Any], lib: dict[str, Any]) -> tuple[_Fragment | None, str | None]:
    if source.problem:
        return None, source.problem
    if source.reader is None:
        return None, "源文档为文本或未提供 PDF，无法显示原始 PDF 页；请查阅输入表中的原文/行号证据。"
    try:
        page_number = item.get("source_page")
        if isinstance(page_number, bool) or page_number is None or int(page_number) != float(page_number):
            raise ValueError
        page_number = int(page_number)
    except (ValueError, TypeError, OverflowError):
        return None, "截图未声明有效的对应源 PDF 页码，未推测页码。"
    if not 1 <= page_number <= len(source.reader.pages):
        return None, f"原始 PDF 第 {page_number} 页不存在。"
    try:
        page = copy(source.reader.pages[page_number - 1])
        if page.rotation:
            page.transfer_rotation_to_content()
        visible = page.cropbox
        left, bottom = float(visible.left), float(visible.bottom)
        width, height = float(visible.width), float(visible.height)
        requested = item.get("source_bbox")
        if requested is None:
            bbox = [0.0, 0.0, width, height]
        elif isinstance(requested, Mapping):
            bbox = [float(requested[key]) for key in ("x0", "y0", "x1", "y1")]
        else:
            bbox = [float(value) for value in requested]
        if len(bbox) != 4 or not all(math.isfinite(value) for value in bbox):
            raise ValueError
        x0, y0, x1, y1 = bbox
        if not (0 <= x0 < x1 <= width + 0.01 and 0 <= y0 < y1 <= height + 0.01):
            raise ValueError
        pdf_box = (left + x0, bottom + height - y1, left + x1, bottom + height - y0)
        page.cropbox = lib["RectangleObject"](pdf_box)
        page.trimbox = lib["RectangleObject"](pdf_box)
        return _Fragment(page, page_number, bbox, pdf_box), None
    except Exception as exc:
        return None, f"原始 PDF 第 {page_number} 页片段坐标无效或页内容无法读取（{type(exc).__name__}），未替换为其他页面。"


def _paragraph(value: Any, style: Any, lib: dict[str, Any]) -> Any:
    text = escape(_display(value)).replace("\r\n", "\n").replace("\r", "\n")
    return lib["Paragraph"](text.replace("\n", "<br/>"), style)


def _styles(font: str, lib: dict[str, Any]) -> dict[str, Any]:
    Style = lib["ParagraphStyle"]
    colors = lib["colors"]
    common = dict(fontName=font, wordWrap="CJK", splitLongWords=True, textColor=colors.HexColor("#20364b"))
    return {
        "title": Style("ReportTitle", fontSize=21, leading=28, spaceAfter=9, **common),
        "section": Style("ReportSection", fontSize=16, leading=22, spaceBefore=5, spaceAfter=11, keepWithNext=True, **common),
        "subheading": Style("ReportSubheading", fontSize=11, leading=16, spaceBefore=9, spaceAfter=7, **common),
        "body": Style("ReportBody", fontSize=9, leading=13.5, spaceAfter=6, **common),
        "small": Style("ReportSmall", fontSize=7.8, leading=11, spaceAfter=4, **common),
        "cell": Style("ReportCell", fontSize=7.7, leading=11.1, **common),
        "header": Style("ReportHeader", fontSize=8, leading=11.5, textColor=colors.white, fontName=font, wordWrap="CJK", splitLongWords=True),
    }


def _table(rows: list[list[Any]], widths: list[float], styles: dict[str, Any], lib: dict[str, Any], *, headers: bool = True) -> Any:
    """长表允许单行内部分页，避免一段冗长原文把整份报告挤出页面。"""
    class NumericCell(lib["Flowable"]):
        """显示约七位有效数字并整体绘制；原数据和比较逻辑不作舍入。"""
        def __init__(self, value: Any) -> None:
            super().__init__()
            self.text = format(value, ".7g") if isinstance(value, float) else _display(value)
            self.font_size = styles["cell"].fontSize
            self.height = styles["cell"].leading

        def wrap(self, available_width: float, available_height: float) -> tuple[float, float]:
            natural_width = lib["pdfmetrics"].stringWidth(self.text, styles["cell"].fontName, self.font_size)
            self.width = available_width
            self.draw_font_size = self.font_size * min(1, available_width / max(natural_width, 1))
            return self.width, self.height

        def draw(self) -> None:
            self.canv.setFont(styles["cell"].fontName, self.draw_font_size)
            self.canv.setFillColor(styles["cell"].textColor)
            self.canv.drawString(0, self.height - styles["cell"].fontSize, self.text)

    def cell(value: Any, header: bool) -> Any:
        if not header and isinstance(value, (int, float)) and not isinstance(value, bool) and len(str(value)) <= 26:
            return NumericCell(value)
        return _paragraph(value, styles["header"] if header else styles["cell"], lib)

    cells = [[cell(value, headers and index == 0) for value in row] for index, row in enumerate(rows)]
    table = lib["LongTable"](cells, colWidths=widths, repeatRows=1 if headers else 0,
                             splitByRow=1, splitInRow=1, hAlign="LEFT")
    c = lib["colors"]
    commands = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LINEBELOW", (0, 0), (-1, -1), 0.35, c.HexColor("#d5dfe7")),
        ("ROWBACKGROUNDS", (0, 1 if headers else 0), (-1, -1), [c.white, c.HexColor("#f2f6f8")]),
    ]
    if headers:
        commands.extend([("BACKGROUND", (0, 0), (-1, 0), c.HexColor("#173d57")),
                         ("LINEBELOW", (0, 0), (-1, 0), 0.7, c.HexColor("#116b70"))])
    table.setStyle(lib["TableStyle"](commands))
    return table


def _notice(text: Any, width: float, styles: dict[str, Any], lib: dict[str, Any]) -> Any:
    c = lib["colors"]
    table = lib["Table"]([[_paragraph(text, styles["body"], lib)]], colWidths=[width], splitInRow=1, hAlign="LEFT")
    table.setStyle(lib["TableStyle"]([
        ("BACKGROUND", (0, 0), (-1, -1), c.HexColor("#fff3d9")),
        ("BOX", (0, 0), (-1, -1), 0.6, c.HexColor("#d3a246")),
        ("LEFTPADDING", (0, 0), (-1, -1), 10), ("RIGHTPADDING", (0, 0), (-1, -1), 10),
        ("TOPPADDING", (0, 0), (-1, -1), 8), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    return table


def _evidence_flowable(screenshot: _Screenshot, fragment: _Fragment | None, problem: str | None,
                       width: float, styles: dict[str, Any], lib: dict[str, Any], placements: list[dict[str, Any]]) -> Any:
    """为向量源页留下精确区域，并记录 ReportLab 页面中的绝对放置坐标。"""
    class EvidencePair(lib["Flowable"]):
        def __init__(self) -> None:
            super().__init__()
            self.width = width
            self.height = 337

        def draw(self) -> None:
            canvas = self.canv
            c = lib["colors"]
            gap = 14
            column = (self.width - gap) / 2
            frame_height = 295
            frame_y = 18
            for x in (0, column + gap):
                canvas.setFillColor(c.HexColor("#f4f7f9"))
                canvas.setStrokeColor(c.HexColor("#c4d1dc"))
                canvas.rect(x, frame_y, column, frame_height, fill=1, stroke=1)
            caption = f"原始 PDF 第 {fragment.source_page} 页 / 向量原文" if fragment else "源文档对应页"
            for label, x in ((caption, 0), ("本次实际界面截图 / 保留原始像素", column + gap)):
                paragraph = _paragraph(label, styles["small"], lib)
                paragraph.wrap(column, 24)
                paragraph.drawOn(canvas, x, frame_y + frame_height + 7)
            inner_width, inner_height = column - 12, frame_height - 12
            if fragment:
                x0, y0, x1, y1 = fragment.pdf_box
                scale = min(inner_width / (x1 - x0), inner_height / (y1 - y0))
                dest_width, dest_height = (x1 - x0) * scale, (y1 - y0) * scale
                dx, dy = (column - dest_width) / 2, frame_y + (frame_height - dest_height) / 2
                canvas.setFillColor(c.white)
                canvas.rect(dx, dy, dest_width, dest_height, fill=1, stroke=0)
                absolute_x, absolute_y = canvas.absolutePosition(dx, dy)
                placements.append({"report_page": canvas.getPageNumber() - 1, "fragment": fragment,
                                   "destination": (absolute_x, absolute_y, dest_width, dest_height)})
            else:
                message = _paragraph(problem or "未提供对应源页证据。", styles["body"], lib)
                _, message_height = message.wrap(inner_width - 16, inner_height)
                message.drawOn(canvas, 14, frame_y + (frame_height - message_height) / 2)
            sx0, sy0, sx1, sy1 = screenshot.bbox or [0, 0, screenshot.width, screenshot.height]
            visible_width, visible_height = sx1 - sx0, sy1 - sy0
            scale = min(inner_width / visible_width, inner_height / visible_height)
            image_width, image_height = visible_width * scale, visible_height * scale
            image_x = column + gap + (column - image_width) / 2
            image_y = frame_y + (frame_height - image_height) / 2
            # 仅改变 PDF 中的可见窗口；完整原始像素仍保存在同一张嵌入图片里。
            canvas.saveState()
            clip = canvas.beginPath()
            clip.rect(image_x, image_y, image_width, image_height)
            canvas.clipPath(clip, stroke=0)
            canvas.drawImage(lib["ImageReader"](BytesIO(screenshot.raw)), image_x - sx0 * scale,
                             image_y - (screenshot.height - sy1) * scale,
                             screenshot.width * scale, screenshot.height * scale, mask="auto")
            canvas.restoreState()
            paragraph = _paragraph("向量源页和截图均可放大查看；未重绘、未补造界面内容。", styles["small"], lib)
            paragraph.wrap(self.width, 18)
            paragraph.drawOn(canvas, 0, 0)
    return EvidencePair()


def _merge_source_fragments(base_path: Path, final_path: Path, placements: list[dict[str, Any]], lib: dict[str, Any]) -> int:
    reader = lib["PdfReader"](str(base_path))
    writer = lib["PdfWriter"]()
    writer.clone_document_from_reader(reader)
    for item in placements:
        fragment = item["fragment"]
        x, y, width, height = item["destination"]
        x0, y0, x1, y1 = fragment.pdf_box
        scale = min(width / (x1 - x0), height / (y1 - y0))
        transform = lib["Transformation"]().translate(-x0, -y0).scale(scale).translate(x, y)
        writer.pages[item["report_page"]].merge_transformed_page(fragment.page, transform, over=True, expand=False)
    with final_path.open("wb") as stream:
        writer.write(stream)
    pages = len(writer.pages)
    writer.close()
    reader.close()
    return pages


def render_report_pdf(data: dict[str, Any], output_path: Path) -> dict[str, Any]:
    """原子生成三模块 PDF，返回页数、文件指纹、实际采用的截图及警告。

    数据层负责结果可信度和差值计算，本函数仅排版其明示状态。相对文件名依次
    以输出目录、任务目录、当前目录解析；建议清单使用绝对路径。任何证据失败
    都在报告和返回 metadata 中保留原因，不静默改用其他源页或旧截图。
    """
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise ValueError(f"PDF 输入 schema 必须为 {SCHEMA}。")
    output = Path(output_path).expanduser().resolve()
    if output.suffix.lower() != ".pdf":
        raise ValueError("PDF 输出文件名必须以 .pdf 结尾。")
    lib = _dependencies()
    output.parent.mkdir(parents=True, exist_ok=True)
    bases = [output.parent]
    job = data.get("job")
    if isinstance(job, Mapping):
        job = job.get("path") or job.get("directory") or job.get("id")
    if isinstance(job, (str, os.PathLike)) and str(job).strip():
        bases.append(Path(job).expanduser().resolve())
    bases.append(Path.cwd())
    warnings: list[str] = []
    source = _load_source(data, bases, lib, warnings)
    if source.path == output:
        if source.reader is not None:
            source.reader.close()
        raise ValueError("PDF 报告不能覆盖源文档。")
    screenshots, rejected = _screenshots(data, source, bases, lib, warnings)
    if any(item.path == output for item in screenshots):
        if source.reader is not None:
            source.reader.close()
        raise ValueError("PDF 报告不能覆盖界面截图证据。")
    font = _choose_font(lib)
    styles = _styles(font["name"], lib)
    page_size = lib["landscape"](lib["A4"])
    margin = 32
    # SimpleDocTemplate 的 Frame 默认左右各有 6 point 内边距。
    width = page_size[0] - 2 * margin - 12
    module1 = data.get("module1") or {}
    module2 = data.get("module2") or {}
    module3 = data.get("module3") or {}
    result_status = str(module3.get("status") or "pending")
    if result_status not in _RESULT_TITLES:
        warnings.append(f"未知结果状态 {result_status}，按未核验结果展示。")
        result_status = "unverified"
    rows1 = module1.get("rows") or []
    rows2 = module2.get("items") or []
    rows3 = module3.get("rows") or []
    story: list[Any] = []
    placements: list[dict[str, Any]] = []
    screenshot_metadata: list[dict[str, Any]] = []
    Paragraph, Spacer, PageBreak = lib["Paragraph"], lib["Spacer"], lib["PageBreak"]
    outline: list[dict[str, Any]] = []

    def heading(text: str, key: str, level: int = 0) -> Any:
        paragraph = _paragraph(text, styles["section"], lib)
        paragraph.report_bookmark = (key, text, level)
        return paragraph

    title = _display(data.get("title") or "CAESAR II 模型创建与检验报告")
    story.append(_paragraph(title, styles["title"], lib))
    story.append(_paragraph(f"任务：{_display(data.get('job'))}    修订：{_display(data.get('revision'))}    生成时间：{_display(data.get('created_at'))}", styles["small"], lib))
    story.append(Paragraph('点击导览：<link href="#report-module1" color="#116b70">1 输入与源文档</link>　 |　 '
                           '<link href="#report-module2" color="#116b70">2 人工调整与警告</link>　 |　 '
                           '<link href="#report-module3" color="#116b70">3 结果与差异</link>', styles["body"]))
    json_path = output.parent / "模块化报告数据.json"
    story.append(_paragraph(f"本 PDF 保留全部输入 {len(rows1)} 行、问题 {len(rows2)} 项和结果 {len(rows3)} 行；长表重复表头。"
                             "请用 PDF 书签跳转模块和截图页。表内证据采用精确页行与短引用，完整原文、准备/原生证据和数值保留在同目录的"
                             f"“{json_path.name}”。准备输入的默认文件为 cards.json，绝对路径与 SHA-256 见末尾文件指纹表。", styles["small"], lib))
    story.append(_paragraph("表中浮点数按约 7 位有效数字显示舍入，整数标识保持原值；舍入不影响比较判断或原始数值，完整精度保留在同目录 JSON。", styles["small"], lib))
    story.append(heading("模块 1 | 输入与源文档对照", "report-module1"))
    provenance = [
        ["源文档类型 / 路径", f"{source.kind.upper()} / {_display(source.path)}"],
        ["源文件 SHA-256", source.actual_sha256 or "源文件不可读"],
        ["清单声明 SHA-256", source.declared_sha256 or "未提供"],
        ["源文档引用页码", module1.get("source_pages") or "未提供 PDF 页码；文本源请查原文行号"],
    ]
    story.append(_table(provenance, [105, width - 105], styles, lib, headers=False))
    story.append(Spacer(1, 8))
    status_counts = Counter(str(row.get("status") or "unverified") for row in rows1)
    counts = "；".join(f"{_status(key)} {count} 项" for key, count in status_counts.items())
    story.append(_paragraph(f"输入字段 {len(rows1)} 项。{counts}", styles["body"], lib))
    if not screenshots:
        story.append(_notice("缺少实际界面截图。输入表分别标记已准备输入与原生回读核对；准备输入不等于原生界面已经写入或核对。", width, styles, lib))
        warnings.append("缺少实际界面截图")
    else:
        story.append(_paragraph(f"已采用 {len(screenshots)} 张实际界面截图，截图与对应源页在本模块表格后逐项展示。准备输入与原生回读状态分别保留。", styles["body"], lib))
    for warning in list(dict.fromkeys(warnings)):
        if warning != "缺少实际界面截图":
            story.append(_paragraph("证据提示：" + warning, styles["small"], lib))
    for note in module1.get("notes") or []:
        story.append(_paragraph(note, styles["body"], lib))
    story.append(lib["CondPageBreak"](72))
    story.append(_paragraph("逐字段输入核对表", styles["subheading"], lib))
    keys1 = ["location", "field", "source_value", "actual_value", "unit", "status", "evidence"]
    table1 = [[_KEY_LABELS[key] for key in keys1]]
    for row in rows1:
        table1.append([_status(row.get(key)) if key == "status" else _evidence_summary(row.get(key)) if key == "evidence" else
                       "-" if key == "unit" and row.get(key) == "" else row.get(key) for key in keys1])
    if rows1:
        fractions = [.075, .13, .125, .125, .055, .135, .355]
        story.append(_table(table1, [width * v for v in fractions], styles, lib))
    else:
        story.append(_notice("尚无可排版的逐字段输入核对记录。", width, styles, lib))
    for number, screenshot in enumerate(screenshots, 1):
        story.append(PageBreak())
        story.append(heading(f"模块 1 | 界面证据 {number}/{len(screenshots)}", f"report-screenshot-{number}", 1))
        story.append(_paragraph(screenshot.record.get("label") or screenshot.path.name, styles["body"], lib))
        fragment, problem = _source_fragment(source, screenshot.record, lib)
        if problem:
            warnings.append(f"截图 {number} 源页未嵌入：{problem}")
        story.append(_evidence_flowable(screenshot, fragment, problem, width, styles, lib, placements))
        story.append(_paragraph(f"实际截图：{screenshot.path}\n原始像素：{screenshot.width} x {screenshot.height}；SHA-256：{screenshot.sha256}", styles["small"], lib))
        if screenshot.bbox:
            story.append(_paragraph(f"截图显示区域（原图左上原点，pixel）：{screenshot.bbox}；仅裁切显示窗口，原图像素及 SHA-256 不变。", styles["small"], lib))
        if fragment:
            story.append(_paragraph(f"源页：{fragment.source_page}；片段坐标（左上原点，point）：{fragment.bbox}", styles["small"], lib))
        if screenshot.record.get("element"):
            story.append(_paragraph(f"对应单元：{_display(screenshot.record['element'])}", styles["small"], lib))
        screenshot_metadata.append({"path": str(screenshot.path), "label": str(screenshot.record.get("label") or screenshot.path.name),
                                    "width": screenshot.width, "height": screenshot.height, "sha256": screenshot.sha256,
                                    "source_page": fragment.source_page if fragment else screenshot.record.get("source_page"),
                                    "source_bbox": fragment.bbox if fragment else screenshot.record.get("source_bbox"),
                                    "screenshot_bbox": screenshot.bbox,
                                    "source_embedded": fragment is not None, "warning": problem})
    story.append(PageBreak())
    story.append(heading("模块 2 | 人工调整、警告与待办", "report-module2"))
    if rows2:
        keys2 = ["severity", "location", "issue", "action", "evidence"]
        table2 = [[_KEY_LABELS[key] for key in keys2]]
        for row in rows2:
            table2.append([_status(row.get(key)) if key == "severity" else _evidence_summary(row.get(key)) if key == "evidence" else row.get(key) for key in keys2])
        story.append(_table(table2, [width * v for v in (.065, .105, .29, .29, .25)], styles, lib))
    else:
        story.append(_paragraph("数据清单未列出人工调整项或警告。此处不替代输入回读与工程审查。", styles["body"], lib))
    story.append(PageBreak())
    story.append(heading("模块 3 | " + _RESULT_TITLES[result_status], "report-module3"))
    story.append(_paragraph("结果状态：" + _status(result_status), styles["body"], lib))
    for summary in module3.get("summary") or []:
        story.append(_paragraph(summary, styles["body"], lib))
    if result_status == "pending":
        story.append(_notice("等待本次原生求解结果。本模块不填入零值，也不沿用历史修订结果。", width, styles, lib))
    elif result_status == "unverified":
        story.append(_notice("已有结果尚未完成当前修订的来源或输入绑定核验，不能据此宣称本次模型计算可信。", width, styles, lib))
    elif result_status == "failed":
        story.append(_notice("本次求解或结果处理失败，请根据本模块说明与模块 2 的问题处理。", width, styles, lib))
    elif result_status == "results_only":
        story.append(_paragraph("缺少可直接比较的参考结果；以下只展示数据清单确认的本次结果，不声明与参考报告一致。", styles["body"], lib))
    maxima = module3.get("maxima") or []
    if maxima and result_status != "pending":
        story.append(lib["CondPageBreak"](90))
        story.append(_paragraph("每工况最大值与节点汇总", styles["subheading"], lib))
        table_maxima = [["工况", "指标", "源最大值", "本次最大值", "绝对差值", "相对差值 %", "源节点", "本次节点"]]
        for item in maxima:
            a, b = item.get("source_value", item.get("reference_value", item.get("reference"))), item.get("actual_value", item.get("current_value", item.get("native")))
            numeric = all(isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) for value in (a, b))
            difference = abs(b - a) if numeric else None
            relative = difference / abs(a) * 100 if numeric and a != 0 else None
            table_maxima.append([item.get("case"), _FIELD_LABELS.get(str(item.get("field")), item.get("field")), a, b,
                                 difference, relative if not numeric or a != 0 else "无定义（源为 0）",
                                 item.get("source_nodes", item.get("reference_nodes")), item.get("actual_nodes", item.get("native_nodes"))])
        story.append(_table(table_maxima, [width * value for value in (.06, .14, .16, .16, .15, .15, .09, .09)], styles, lib))
        story.append(_paragraph("最大值显示按约 7 位有效数字舍入，完整精度见同目录 JSON；不影响原始数值及差异判断。相对差值取绝对差值 / 来源绝对值 x 100%。详细端行及空刚性端状态见下表。", styles["small"], lib))
    columns = module3.get("columns") or []
    if not columns and rows3:
        columns = list(rows3[0])
    if rows3 and columns and result_status != "pending":
        story.append(lib["CondPageBreak"](72))
        story.append(_paragraph(f"完整结果明细（{len(rows3)} 行）", styles["subheading"], lib))
        # 每行最多八列；更宽的协议表按共有位置/字段列分组，避免横向压缩或截断。
        identity = [key for key in ("location", "field") if key in columns]
        remaining = [key for key in columns if key not in identity]
        capacity = 8 - len(identity)
        groups = [identity + remaining[index:index + capacity] for index in range(0, len(remaining), capacity)] or [identity]
        for group_index, group in enumerate(groups, 1):
            if len(groups) > 1:
                story.append(_paragraph(f"结果字段组 {group_index}/{len(groups)}", styles["subheading"], lib))
            weights = [1.6 if key == "location" else .5 if key == "unit" else 1 for key in group]
            widths = [width * weight / sum(weights) for weight in weights]
            table3 = [[_KEY_LABELS.get(str(key), str(key)) for key in group]]
            for row in rows3:
                table3.append([_status(row.get(key)) if key == "status" else _evidence_summary(row.get(key)) if key == "evidence" else
                               _FIELD_LABELS.get(str(row.get(key)), row.get(key)) if key == "field" else
                               "-" if key == "unit" and row.get(key) == "" else row.get(key) for key in group])
            story.append(_table(table3, widths, styles, lib))
            story.append(Spacer(1, 8))
    elif not rows3 and result_status != "pending":
        story.append(_paragraph("本次清单没有可展示的结果明细。", styles["body"], lib))
    artifacts = data.get("artifacts") or []
    if artifacts:
        story.append(_paragraph("相关产物与复查路径", styles["subheading"], lib))
        artifact_rows = [["产物", "文件路径"]] + [[item.get("label"), item.get("path")] for item in artifacts]
        story.append(_table(artifact_rows, [width * .24, width * .76], styles, lib))
    fingerprints = data.get("fingerprints") or {}
    if fingerprints:
        story.append(_paragraph("本报告绑定的文件指纹", styles["subheading"], lib))
        story.append(_table([["文件 / 标识", "SHA-256"]] + [[path, digest] for path, digest in fingerprints.items()],
                            [width * .56, width * .44], styles, lib))

    def page_decoration(canvas: Any, doc: Any) -> None:
        canvas.saveState()
        canvas.setFont(font["name"], 7.5)
        canvas.setFillColor(lib["colors"].HexColor("#5a6f81"))
        canvas.drawString(margin, page_size[1] - 22, "CAESAR II | 模型创建与检验")
        canvas.drawRightString(page_size[0] - margin, 18, f"第 {doc.page} 页")
        canvas.setStrokeColor(lib["colors"].HexColor("#b8cbd6"))
        canvas.setLineWidth(.45)
        canvas.line(margin, 31, page_size[0] - margin, 31)
        canvas.restoreState()

    try:
        with tempfile.TemporaryDirectory(prefix=".report-pdf-", dir=output.parent) as temporary:
            base = Path(temporary) / "layout.pdf"
            final = Path(temporary) / "complete.pdf"
            class ReportDocTemplate(lib["SimpleDocTemplate"]):
                def afterFlowable(self, flowable: Any) -> None:
                    if hasattr(flowable, "report_bookmark"):
                        key, label, level = flowable.report_bookmark
                        self.canv.bookmarkPage(key)
                        self.canv.addOutlineEntry(label, key, level, closed=False)
                        outline.append({"key": key, "title": label, "page": self.page, "level": level})

            doc = ReportDocTemplate(str(base), pagesize=page_size,
                                            rightMargin=margin, leftMargin=margin, topMargin=39, bottomMargin=42,
                                            title=title, author="CAESAR II 模型检验", subject="输入、人工调整与求解结果三模块报告")
            doc.build(story, onFirstPage=page_decoration, onLaterPages=page_decoration)
            pages = _merge_source_fragments(base, final, placements, lib)
            os.replace(final, output)
    finally:
        if source.reader is not None:
            source.reader.close()
    return {
        "schema": SCHEMA, "path": str(output), "pages": pages,
        "sha256": _sha(output), "bytes": output.stat().st_size, "font": font,
        "module3_status": result_status,
        "outline": outline,
        "source": {"path": str(source.path) if source.path else None, "type": source.kind,
                   "sha256": source.actual_sha256, "declared_sha256": source.declared_sha256 or None,
                   "warning": source.problem},
        "screenshots": screenshot_metadata, "rejected_screenshots": rejected,
        "source_fragments": len(placements), "warnings": list(dict.fromkeys(warnings)),
    }
