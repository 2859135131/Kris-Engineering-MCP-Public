"""生成精简三模块工程检验报告，默认从空白 Word 文档开始。

正文呈现参数概览、必要差异、原始图像证据和全部人工事项表，完整逐字段数据
保存在同目录 JSON 中。内部目录使用真实书签超链接，不需要更新 TOC 域。
调用方显式传入模板时保留其样式、主题、编号和页眉页脚。
"""

from __future__ import annotations

from collections import Counter, OrderedDict
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Mapping
from urllib.parse import quote
from zipfile import ZipFile
import xml.etree.ElementTree as ET

from report_pdf import (
    SCHEMA, _FIELD_LABELS, _display,
    _load_source, _number_ranges, _resolve_path, _screenshots, _sha,
    _source_fragment, _status,
)


_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_PIC = "http://schemas.openxmlformats.org/drawingml/2006/picture"
_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
_XML = "http://www.w3.org/XML/1998/namespace"
for _prefix, _namespace in (("w", _W), ("r", _R), ("wp", _WP), ("a", _A), ("pic", _PIC)):
    ET.register_namespace(_prefix, _namespace)

_LABELS = {
    "n1": "起点", "n2": "终点", "kind": "单元类型", "dx": "X 向长度",
    "dy": "Y 向长度", "dz": "Z 向长度", "diameter_mm": "外径",
    "thickness_mm": "壁厚", "bend_radius_mm": "弯头半径",
    "temperature_c": "温度", "pressure_mpa": "压力", "material_id": "材料编号",
    "material_description": "材料", "code_name": "规范", "code_year": "规范年份",
    "elastic_modulus_mpa": "弹性模量", "allowable_mpa": "许用应力",
    "insulation_density_kg_m3": "保温密度", "corrosion_mm": "腐蚀裕量",
    "thermal_expansion_per_c": "热膨胀系数", "liberal_allowable": "许用应力扩大选项",
    "code_edition": "规范版本", "software_version": "软件版本",
    "auxiliary_options.cycle max switch": "循环最大值开关",
    "INPUT UNITS USED...": "源输入单位配置", "SETUP FILE PARAMETERS": "源配置文件参数",
    "EXECUTION CONTROL PARAMETERS": "源执行控制参数", "Fluid Den Mult.": "流体密度乘数",
    "ope_stress_mpa": "运行应力", "axial_stress_mpa": "轴向应力", "hoop_stress_mpa": "环向应力",
    "max_stress_intensity_mpa": "最大应力强度", "source_code_check": "原报告规范检查",
    "expansion_joint.axial_stiffness_n_per_mm": "膨胀节轴向刚度",
    "expansion_joint.transverse_stiffness_n_per_mm": "膨胀节横向刚度",
    "expansion_joint.bending_stiffness_nm_per_deg": "膨胀节弯曲刚度",
    "expansion_joint.torsional_stiffness_nm_per_deg": "膨胀节扭转刚度",
    "expansion_joint.torsional_stiffness": "膨胀节扭转刚度",
    "expansion_joint.effective_diameter_mm": "膨胀节有效直径",
    "uniform_loads.cases.x": "均布荷载 X 分量", "uniform_loads.cases.y": "均布荷载 Y 分量",
    "uniform_loads.cases.z": "均布荷载 Z 分量", "uniform_loads.cases.g_factor": "均布荷载重力倍数模式",
    **_FIELD_LABELS,
}
_ESSENTIAL_FIELDS = (
    "diameter_mm", "thickness_mm", "conditions.temperature_c", "conditions.pressure_mpa",
    "conditions.material_description", "conditions.material_id", "conditions.code_name",
    "conditions.elastic_modulus_mpa", "conditions.allowable_mpa",
)
_RESULT_TITLES = {
    "compared": "来源与本次结果比较", "results_only": "本次结果概览",
    "pending": "等待本次求解结果", "unverified": "结果核验状态",
    "failed": "求解与结果处理状态",
}
_MISMATCHES = {"native_mismatch", "prepared_mismatch", "mismatch", "difference"}
_UNVERIFIED = {"unverified", "missing", "not_verified", "pending"}
_VALID_RESULT_STATUSES = set(_RESULT_TITLES)
_MANUAL_CATEGORIES = ["已确认的输入差异", "材料与物理条件", "几何与边界条件", "荷载与工况设置",
                      "版本配置与原生核验", "结果比较与节点变化", "其他工程事项"]
_MANUAL_REPAIR_STATUSES = {
    "manual_review": "人工复核", "version_incompatible": "版本不一致", "unsupported_mapping": "未适配",
    "material_library_review": "材料库待核", "requires_user_data": "待补条件",
    "source_restore_available": "可按原文重写", "native_verification_required": "待原生核验",
    "result_review": "结果待核",
}


def _tag(name: str) -> str:
    return f"{{{_W}}}{name}"


def _element(name: str, attributes: Mapping[str, Any] | None = None, text: str | None = None) -> ET.Element:
    node = ET.Element(_tag(name), {_tag(k): str(v) for k, v in (attributes or {}).items()})
    if text is not None:
        node.text = text
    return node


def _set(parent: ET.Element, name: str, attributes: Mapping[str, Any]) -> ET.Element:
    node = parent.find(_tag(name))
    if node is None:
        node = ET.SubElement(parent, _tag(name))
    node.attrib.update({_tag(k): str(v) for k, v in attributes.items()})
    return node


def _label(field: Any) -> str:
    value = str(field or "未标明字段")
    for prefix, label in (("writer_default.", "软件默认项 "), ("writer_calculated.", "原生计算项 ")):
        if value.startswith(prefix):
            return label + _label(value.removeprefix(prefix))
    stripped = re.sub(r"\[\d+\]", "", value)
    return _LABELS.get(stripped, _LABELS.get(stripped.removeprefix("conditions."), stripped))


def _value(value: Any) -> str:
    """正文以六位有效数字显示；完整精度只在原始 JSON 中保存。"""
    if isinstance(value, float) and math.isfinite(value):
        return format(value, ".6g")
    if isinstance(value, (list, tuple)):
        return "、".join(_value(x) for x in value) or "未提供"
    if isinstance(value, Mapping):
        return "；".join(f"{_label(k)} {_value(v)}" for k, v in value.items()) or "未提供"
    return _display(value)


def _unique(values: list[Any]) -> list[Any]:
    seen = set()
    result = []
    for value in values:
        key = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
        if key not in seen:
            seen.add(key)
            result.append(value)
    return result


def _scope(locations: list[str]) -> str:
    """只折叠明确的同类编号，完整保留不连续范围和各字段的适用范围。"""
    groups: dict[tuple[str, str], set[int]] = OrderedDict()
    others = []
    for original in dict.fromkeys(locations):
        match = re.fullmatch(r"(单元|节点|工况|document-element-)(\d+)(?:\s*\([^)]*\))?(.*)", original)
        if match:
            kind, number, suffix = match.groups()
            # 解析文档单元和准备单元拥有不同来源，保留各自的前缀。
            kind = "文档单元" if kind == "document-element-" else kind
            groups.setdefault((kind, suffix), set()).add(int(number))
        else:
            if " / " in original:
                start, field = original.rsplit(" / ", 1)
                end = _label(field)
                original = start if start == end else start + " / " + end
            others.append(original)
    result = []
    for (kind, suffix), numbers in groups.items():
        if suffix.startswith(" / "):
            suffix = " / " + _label(suffix[3:])
        result.append(kind + _number_ranges(numbers) + suffix)
    result.extend(others)
    return "；".join(result) or "全模型或未标明位置"


def _manual_field(item: Mapping[str, Any]) -> str:
    evidence = item.get("evidence")
    if isinstance(evidence, Mapping) and (evidence.get("field") or evidence.get("attribute")):
        return str(evidence.get("field") or evidence["attribute"])
    location = str(item.get("location") or "")
    return location.rsplit(" / ", 1)[1] if " / " in location else ""


def _manual_category(item: Mapping[str, Any], field: str) -> str:
    category = item.get("category")
    if isinstance(category, str) and category.strip():
        return category.strip()
    text = " ".join(str(item.get(k) or "") for k in ("location", "issue", "action")) + " " + field
    if field in {"liberal_allowable", "code_edition", "software_version"}:
        return "已确认的输入差异"
    if any(word in text for word in ("insulation_density", "corrosion_mm", "thermal_expansion", "材料", "试算假设", "默认值")):
        return "材料与物理条件"
    if any(word in text for word in ("坐标", "支座", "支架", "约束", "restraint", "stiffness")):
        return "几何与边界条件"
    if any(word in text for word in ("工况", "Load Case", "温压", "压力", "温度")) and "最大" not in text:
        return "荷载与工况设置"
    if any(word in text for word in ("最大", "应力结果比较", "来源结果比较")):
        return "结果比较与节点变化"
    if any(word in text for word in ("版本", "配置", "原生输入", "辅助卡", "执行选项", "求解", "输出", "指纹")):
        return "版本配置与原生核验"
    return "其他工程事项"


def _manual_location(item: Mapping[str, Any]) -> str:
    """逐条保留位置和端点，字段使用中文名称便于在窄列内阅读。"""
    location = _display(item.get("location") or "全模型或未标明位置")
    location = re.sub(r"^document-element-(\d+)", r"文档单元\1", location)
    field = _manual_field(item)
    if field:
        suffix = " / " + field
        if location.endswith(suffix):
            location = location.removesuffix(suffix)
            if _label(field) not in location:
                location += "\n" + _label(field)
        elif field != location and _label(field) not in location:
            location += "\n" + _label(field)
    input_location = item.get("input_location")
    if input_location and str(input_location) not in location:
        location += "\n界面：" + _display(input_location)
    return location


def _manual_action(item: Mapping[str, Any]) -> str:
    """保留完整建议，附上可阅读的处理状态，不把调用参数放入正文。"""
    action = _display(item.get("action"))
    state = item.get("repair_status") or item.get("native_status")
    if state:
        action += "\n处理状态：" + _MANUAL_REPAIR_STATUSES.get(str(state), _status(state))
    return action


def _manual_groups(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """对所有事项归组，绝不通过前 N 条或前 N 类筛选丢弃内容。"""
    groups: dict[tuple[str, ...], dict[str, Any]] = OrderedDict()
    for index, item in enumerate(items):
        field = _manual_field(item)
        category = _manual_category(item, field)
        issue, action = _display(item.get("issue")), _display(item.get("action"))
        severity = str(item.get("severity") or "warning")
        # 仅完全相同的问题、动作、字段和严重性可以合并，避免失去值与位置的对应。
        key = (category, field, severity, issue, action)
        group = groups.setdefault(key, {
            "category": category, "field": field, "severity": severity,
            "issue": issue, "action": action, "locations": [], "indices": [],
        })
        group["locations"].append(str(item.get("location") or "未标明位置"))
        group["indices"].append(index)
    result = list(groups.values())
    # 同一物理参数的来源缺值、试算值和再次登记，是同一项待确认条件的证据链。
    # 将它们合成一个工程事项，同时在 variants 中保留每个原问题及其位置映射。
    physical_fields = {"insulation_density_kg_m3", "corrosion_mm", "thermal_expansion_per_c"}
    related: dict[tuple[str, str], list[dict[str, Any]]] = OrderedDict()
    other = []
    for group in result:
        if group["field"] in physical_fields and any(phrase in group["issue"] for phrase in
                ("输入回显未给出可追溯值", "上游、调用方和安装者均未提供", "采用trial_default")):
            related.setdefault((group["field"], group["severity"]), []).append(group)
        else:
            other.append(group)
    for (field, severity), variants in related.items():
        if len(variants) == 1:
            other.extend(variants)
            continue
        indices = sorted(index for group in variants for index in group["indices"])
        assumptions = []
        for index in indices:
            evidence = items[index].get("evidence") or {}
            if isinstance(evidence, Mapping) and evidence.get("source") == "trial_default" and evidence.get("value") is not None:
                assumptions.append(evidence["value"])
        values = "、".join(_value(value) for value in _unique(assumptions))
        unit = {"insulation_density_kg_m3": "kg/m³", "corrosion_mm": "mm", "thermal_expansion_per_c": "1/°C"}[field]
        issue = "来源回显缺少可追溯值，缺值记录与试算假设在完整明细中分别保留。"
        if values:
            issue += f"试算假设记录为 {values} {unit}。"
        else:
            # 没有可提取的数值时保留原文，不能从问题描述猜测试算参数。
            issue += " ".join(dict.fromkeys(group["issue"] for group in variants))
        other.append({"category": "材料与物理条件", "field": field, "severity": severity,
                      "issue": issue, "action": "结合原文与目标版本核对，补充材料、工艺或厂家依据，确认假设的物理适用性后更新输入。",
                      "locations": [location for group in variants for location in group["locations"]],
                      "indices": indices, "variants": variants})
    result = other
    shared_actions: dict[tuple[str, str], list[dict[str, Any]]] = OrderedDict()
    other = []
    for group in result:
        if group["category"] == "已确认的输入差异" and group["issue"].startswith("原文值"):
            shared_actions.setdefault((group["severity"], group["action"]), []).append(group)
        else:
            other.append(group)
    for (severity, action), variants in shared_actions.items():
        if len(variants) == 1:
            other.extend(variants)
            continue
        fields = list(dict.fromkeys(group["field"] for group in variants))
        other.append({"category": "已确认的输入差异", "field": "", "fields": fields, "severity": severity,
                      "title": "全模型执行参数及版本设置",
                      "issue": "、".join(_label(field) for field in fields) + "的来源与本次值存在差异，具体数值见模块 1 关键差异表。",
                      "action": action, "locations": [location for group in variants for location in group["locations"]],
                      "indices": sorted(index for group in variants for index in group["indices"]), "variants": variants})
    result = other
    node_changes: dict[tuple[str, ...], list[tuple[dict[str, Any], Any]]] = OrderedDict()
    other = []
    for group in result:
        match = re.fullmatch(r"工况(\d+)最大([A-Za-z0-9_]+)节点变化：来源(\[[^]]*\])，本次(\[[^]]*\])。", group["issue"])
        if match:
            try:
                json.loads(match[3])
                json.loads(match[4])
            except ValueError:
                match = None
        if match:
            key = (group["severity"], group["action"], match[1], match[3], match[4])
            node_changes.setdefault(key, []).append((group, match))
        else:
            other.append(group)
    for (severity, action, case, source_nodes, actual_nodes), variants in node_changes.items():
        if len(variants) == 1:
            other.append(variants[0][0])
            continue
        fields = "和".join(re.sub(r"\s*\([^)]*\)", "", _label(match[2])) for _, match in variants)
        other.append({"category": "结果比较与节点变化", "field": "", "severity": severity,
                      "issue": f"工况 {case} 最大{fields}的节点由 {_value(json.loads(source_nodes))} 变为 {_value(json.loads(actual_nodes))}。",
                      "action": action, "locations": [location for group, _ in variants for location in group["locations"]],
                      "indices": sorted(index for group, _ in variants for index in group["indices"]),
                      "variants": [group for group, _ in variants]})
    result = other
    rank = {"critical": 0, "error": 1, "warning": 2, "warn": 2, "info": 3}
    result.sort(key=lambda group: (_MANUAL_CATEGORIES.index(group["category"]) if group["category"] in _MANUAL_CATEGORIES else len(_MANUAL_CATEGORIES),
                                   rank.get(group["severity"], 4), group["indices"][0]))
    for number, group in enumerate(result, 1):
        group.update(id=f"M{number:02d}", count=len(group["indices"]), scope=_scope(group["locations"]))
    return result


@dataclass
class _Template:
    path: Path | None
    parts: dict[str, bytes]
    infos: list[Any]
    document: ET.Element
    section: ET.Element
    roles: dict[str, str]
    properties: dict[str, dict[str, ET.Element]]
    width: int
    height: int
    table_properties: ET.Element | None


def _template(path: Path | None) -> _Template:
    source = path
    if source is None:
        from docx import Document
        source = BytesIO()
        document = Document()
        document.core_properties.author = ""
        document.core_properties.last_modified_by = ""
        document.core_properties.comments = ""
        document.save(source)
        source.seek(0)
    with ZipFile(source) as archive:
        infos = archive.infolist()
        parts = {item.filename: archive.read(item.filename) for item in infos}
    for required in ("word/document.xml", "word/styles.xml", "word/_rels/document.xml.rels", "[Content_Types].xml"):
        if required not in parts:
            raise ValueError(f"报告模板缺少 {required}。")
    document = ET.fromstring(parts["word/document.xml"])
    body = document.find(_tag("body"))
    sections = document.findall(".//" + _tag("sectPr"))
    if body is None or len(sections) != 1 or sections[0] not in list(body):
        raise ValueError("报告模板必须为已审核的单节版式，并在正文末尾保留 sectPr。")
    section = sections[0]
    size, margin = section.find(_tag("pgSz")), section.find(_tag("pgMar"))
    if size is None or margin is None:
        raise ValueError("报告模板缺少明确的纸张尺寸或页边距。")
    width = int(size.get(_tag("w"))) - int(margin.get(_tag("left"))) - int(margin.get(_tag("right")))
    height = int(size.get(_tag("h"))) - int(margin.get(_tag("top"))) - int(margin.get(_tag("bottom")))
    if width <= 0 or height <= 0:
        raise ValueError("报告模板可用正文区域无效。")
    styles = ET.fromstring(parts["word/styles.xml"])
    by_id = {node.get(_tag("styleId")): node for node in styles.findall(_tag("style"))}
    by_name = {node.find(_tag("name")).get(_tag("val")).lower(): key
               for key, node in by_id.items() if node.find(_tag("name")) is not None}
    normal = by_name.get("normal")
    if not normal:
        normal = next((key for key, node in by_id.items()
                       if node.get(_tag("default")) == "1" and node.get(_tag("type")) == "paragraph"), None)
    if not normal:
        raise ValueError("报告模板没有可用的 Normal 正文样式。")
    roles = {"body": normal, "title": by_name.get("heading 2", by_name.get("title", normal)),
             "section": by_name.get("title", by_name.get("heading 1", normal)),
             "subsection": by_name.get("subtitle", by_name.get("heading 2", normal))}

    def resolved(style_id: str) -> dict[str, ET.Element]:
        sequence, seen = [], set()
        while style_id in by_id and style_id not in seen:
            seen.add(style_id)
            node = by_id[style_id]
            sequence.append(node)
            base = node.find(_tag("basedOn"))
            style_id = base.get(_tag("val")) if base is not None else ""
        properties = {}
        for style in reversed(sequence):
            rpr = style.find(_tag("rPr"))
            if rpr is not None:
                for node in rpr:
                    if node.tag == _tag("rFonts") and node.tag in properties:
                        properties[node.tag].attrib.update(node.attrib)
                    else:
                        properties[node.tag] = deepcopy(node)
        return properties

    table = body.find(_tag("tbl"))
    table_properties = table.find(_tag("tblPr")) if table is not None else None
    return _Template(path, parts, infos, document, section, roles,
                     {key: resolved(style) for key, style in roles.items()}, width, height,
                     deepcopy(table_properties) if table_properties is not None else None)


class _Document:
    def __init__(self, template: _Template):
        self.template = template
        self.body: list[ET.Element] = []
        self.additions: dict[str, bytes] = {}
        self.relationships: list[ET.Element] = []
        self.outline: list[dict[str, Any]] = []
        self._bookmarks = set()
        self._next_bookmark = 100
        self._next_image = 1
        self._next_relation = 1
        self._external_links = {}
        self._known_ids = {node.get("Id") for node in ET.fromstring(template.parts["word/_rels/document.xml.rels"])}

    def _rpr(self, role: str = "body", *, bold: bool = False, link: bool = False) -> ET.Element:
        properties = ET.Element(_tag("rPr"))
        # 字体和字号来自模板；表格与说明也采用正文号，不继承模板的小图题字。
        for node in self.template.properties[role].values():
            if node.tag in {_tag("rFonts"), _tag("sz"), _tag("szCs"), _tag("b"), _tag("bCs"), _tag("lang")}:
                properties.append(deepcopy(node))
        _set(properties, "color", {"val": "000000"})
        if bold:
            _set(properties, "b", {})
        if link:
            _set(properties, "u", {"val": "single"})
        return properties

    def _run(self, text: Any, role: str = "body", *, bold: bool = False, link: bool = False) -> ET.Element:
        run = _element("r")
        run.append(self._rpr(role, bold=bold, link=link))
        for number, line in enumerate(_display(text).split("\n")):
            if number:
                run.append(_element("br"))
            node = _element("t", text=line)
            node.set(f"{{{_XML}}}space", "preserve")
            run.append(node)
        return run

    def paragraph(self, text: Any = "", *, role: str = "body", align: str | None = None,
                  indent: bool = True, keep: bool = False, page_break: bool = False,
                  bookmark: str | None = None, outline: int | None = None,
                  bold: bool = False, after: int | None = None, add: bool = True,
                  keep_lines: bool = False) -> ET.Element:
        paragraph = _element("p")
        properties = _element("pPr")
        properties.append(_element("pStyle", {"val": self.template.roles[role]}))
        if not indent:
            _set(properties, "ind", {"firstLine": 0, "firstLineChars": 0, "left": 0, "right": 0})
        if align:
            _set(properties, "jc", {"val": align})
        if keep:
            _set(properties, "keepNext", {})
        if keep_lines:
            _set(properties, "keepLines", {})
        if page_break:
            _set(properties, "pageBreakBefore", {})
        if outline is not None:
            _set(properties, "outlineLvl", {"val": outline})
        if after is not None:
            _set(properties, "spacing", {"after": after})
        paragraph.append(properties)
        if bookmark:
            if bookmark in self._bookmarks:
                raise ValueError(f"重复的报告书签 {bookmark}。")
            self._bookmarks.add(bookmark)
            bookmark_id = str(self._next_bookmark)
            self._next_bookmark += 1
            paragraph.append(_element("bookmarkStart", {"id": bookmark_id, "name": bookmark}))
        if text != "":
            paragraph.append(self._run(text, role, bold=bold))
        if bookmark:
            paragraph.append(_element("bookmarkEnd", {"id": bookmark_id}))
        if add:
            self.body.append(paragraph)
        return paragraph

    def heading(self, title: str, anchor: str, *, level: int = 0, page_break: bool = False) -> ET.Element:
        paragraph = self.paragraph(title, role="section" if level == 0 else "subsection", indent=False,
                                   keep=True, page_break=page_break, bookmark=anchor, outline=level, after=80)
        self.outline.append({"key": anchor, "title": title, "level": level})
        return paragraph

    def link(self, label: str, anchor: str, *, paragraph: ET.Element | None = None,
             target: str | None = None) -> ET.Element:
        if paragraph is None:
            paragraph = self.paragraph(indent=False, align="left")
        hyperlink = _element("hyperlink", {"history": 1})
        if target is None:
            hyperlink.set(_tag("anchor"), anchor)
        else:
            if target not in self._external_links:
                self._external_links[target] = self.relation(target, "hyperlink", external=True)
            hyperlink.set(f"{{{_R}}}id", self._external_links[target])
        hyperlink.append(self._run(label, link=True))
        paragraph.append(hyperlink)
        return paragraph

    def back(self) -> None:
        self.link("返回首页目录", "report-toc")

    def relation(self, target: str, kind: str, external: bool = False) -> str:
        while f"rIdCaesar{self._next_relation}" in self._known_ids:
            self._next_relation += 1
        identifier = f"rIdCaesar{self._next_relation}"
        self._next_relation += 1
        self._known_ids.add(identifier)
        node = ET.Element(f"{{{_REL}}}Relationship", {"Id": identifier, "Type": _R + "/" + kind, "Target": target})
        if external:
            node.set("TargetMode", "External")
        self.relationships.append(node)
        return identifier

    def table(self, rows: list[list[Any]], proportions: list[float], *, left: set[int] | None = None,
              row_bookmarks: list[str | None] | None = None, record_padding: bool = False) -> None:
        if not rows:
            return
        width = self.template.width
        sizes = [round(width * value / sum(proportions)) for value in proportions]
        sizes[-1] += width - sum(sizes)
        table = _element("tbl")
        properties = deepcopy(self.template.table_properties) if self.template.table_properties is not None else _element("tblPr")
        _set(properties, "tblW", {"w": width, "type": "dxa"})
        _set(properties, "jc", {"val": "center"})
        _set(properties, "tblLayout", {"type": "fixed"})
        margins = _set(properties, "tblCellMar", {})
        padding = 80 if record_padding else 40
        for side, value in (("top", padding), ("bottom", padding), ("left", 108), ("right", 108)):
            _set(margins, side, {"w": value, "type": "dxa"})
        if properties.find(_tag("tblBorders")) is None:
            borders = _set(properties, "tblBorders", {})
            for side in ("top", "bottom"):
                _set(borders, side, {"val": "single", "sz": 12, "color": "000000"})
        table.append(properties)
        grid = _element("tblGrid")
        for size in sizes:
            grid.append(_element("gridCol", {"w": size}))
        table.append(grid)
        for index, values in enumerate(rows):
            row = _element("tr")
            row_properties = _element("trPr")
            if index == 0:
                row_properties.append(_element("tblHeader", {}))
            # 仅短表格记录整行保留；不设置会截字的固定行高。
            row_properties.append(_element("cantSplit", {}))
            row.append(row_properties)
            for column, (text, size) in enumerate(zip(values, sizes)):
                cell = _element("tc")
                cell_properties = _element("tcPr")
                cell_properties.append(_element("tcW", {"w": size, "type": "dxa"}))
                cell_properties.append(_element("vAlign", {"val": "center"}))
                if index == 0:
                    borders = _element("tcBorders")
                    borders.append(_element("bottom", {"val": "single", "sz": 8, "color": "000000"}))
                    cell_properties.append(borders)
                cell.append(cell_properties)
                paragraph = self.paragraph(text, indent=False, align="left" if column in (left or set()) else "center",
                                           bold=index == 0, add=False,
                                           bookmark=row_bookmarks[index] if row_bookmarks and column == 0 else None)
                ppr = paragraph.find(_tag("pPr"))
                _set(ppr, "spacing", {"before": 0, "after": 0, "line": 240, "lineRule": "auto"})
                _set(ppr, "snapToGrid", {"val": 0})
                cell.append(paragraph)
                row.append(cell)
            table.append(row)
        self.body.append(table)
        spacer = self.paragraph(indent=False)
        _set(spacer.find(_tag("pPr")), "spacing", {"before": 0, "after": 80, "line": 100, "lineRule": "exact"})
        _set(spacer.find(_tag("pPr")), "snapToGrid", {"val": 0})

    def image(self, raw: bytes, width: int, height: int, label: str, *, max_height: int,
              max_width: int | None = None) -> dict[str, Any]:
        number = self._next_image
        self._next_image += 1
        name = f"word/media/caesar-report-{number}.png"
        while name in self.template.parts or name in self.additions:
            number = self._next_image
            self._next_image += 1
            name = f"word/media/caesar-report-{number}.png"
        self.additions[name] = raw
        rid = self.relation(name.removeprefix("word/"), "image")
        scale = min((max_width or self.template.width) / width, max_height / height)
        twips_w, twips_h = round(width * scale), round(height * scale)
        cx, cy = twips_w * 635, twips_h * 635
        paragraph = self.paragraph(indent=False, align="center")
        properties = paragraph.find(_tag("pPr"))
        _set(properties, "spacing", {"before": 0, "after": 0, "line": 240, "lineRule": "auto"})
        _set(properties, "snapToGrid", {"val": 0})
        run = _element("r")
        drawing = _element("drawing")
        inline = ET.SubElement(drawing, f"{{{_WP}}}inline", {"distT": "0", "distB": "0", "distL": "0", "distR": "0"})
        ET.SubElement(inline, f"{{{_WP}}}extent", {"cx": str(cx), "cy": str(cy)})
        ET.SubElement(inline, f"{{{_WP}}}docPr", {"id": str(50000 + number), "name": label, "descr": label})
        graphic = ET.SubElement(inline, f"{{{_A}}}graphic")
        data = ET.SubElement(graphic, f"{{{_A}}}graphicData", {"uri": _PIC})
        picture = ET.SubElement(data, f"{{{_PIC}}}pic")
        nv = ET.SubElement(picture, f"{{{_PIC}}}nvPicPr")
        ET.SubElement(nv, f"{{{_PIC}}}cNvPr", {"id": "0", "name": Path(name).name, "descr": label})
        ET.SubElement(nv, f"{{{_PIC}}}cNvPicPr")
        fill = ET.SubElement(picture, f"{{{_PIC}}}blipFill")
        ET.SubElement(fill, f"{{{_A}}}blip", {f"{{{_R}}}embed": rid})
        stretch = ET.SubElement(fill, f"{{{_A}}}stretch")
        ET.SubElement(stretch, f"{{{_A}}}fillRect")
        shape = ET.SubElement(picture, f"{{{_PIC}}}spPr")
        transform = ET.SubElement(shape, f"{{{_A}}}xfrm")
        ET.SubElement(transform, f"{{{_A}}}off", {"x": "0", "y": "0"})
        ET.SubElement(transform, f"{{{_A}}}ext", {"cx": str(cx), "cy": str(cy)})
        geometry = ET.SubElement(shape, f"{{{_A}}}prstGeom", {"prst": "rect"})
        ET.SubElement(geometry, f"{{{_A}}}avLst")
        run.append(drawing)
        paragraph.append(run)
        return {"part": name, "sha256": sha256(raw).hexdigest(), "pixels": [width, height],
                "display_twips": [twips_w, twips_h]}

    def write(self, path: Path) -> list[str]:
        raw = self.template.parts["word/document.xml"]
        body = b"".join(ET.tostring(node, encoding="utf-8") for node in self.body)
        # 末尾 sectPr 原字节不动，根元素的 mc:Ignorable 及命名空间声明也不重写。
        section = re.search(rb"<(\w+:)?sectPr\b[^>]*>.*?</(?:\w+:)?sectPr>", raw, flags=re.S)
        if section is None:
            raise ValueError("报告模板无法定位末尾 sectPr。")
        body += section.group(0)
        pattern = rb"(<(?:\w+:)?body\b[^>]*>).*?(</(?:\w+:)?body>)"
        final, count = re.subn(pattern, lambda match: match.group(1) + body + match.group(2), raw, count=1, flags=re.S)
        if count != 1:
            raise ValueError("报告模板无法定位正文编辑槽。")
        changed = {"word/document.xml": final}
        rels = self.template.parts["word/_rels/document.xml.rels"]
        appended = b"".join(ET.tostring(node, encoding="utf-8") for node in self.relationships)
        changed["word/_rels/document.xml.rels"] = re.sub(rb"</(?:\w+:)?Relationships\s*>", lambda match: appended + match.group(0), rels, count=1)
        types = self.template.parts["[Content_Types].xml"]
        root = ET.fromstring(types)
        if self.additions and not any(node.get("Extension", "").lower() == "png" for node in root):
            addition = b'<Default xmlns="http://schemas.openxmlformats.org/package/2006/content-types" Extension="png" ContentType="image/png"/>'
            changed["[Content_Types].xml"] = re.sub(rb"</(?:\w+:)?Types\s*>", lambda match: addition + match.group(0), types, count=1)
        with ZipFile(path, "w") as archive:
            for info in self.template.infos:
                archive.writestr(info, changed.get(info.filename, self.template.parts[info.filename]))
            for name, value in self.additions.items():
                archive.writestr(name, value)
        return list(changed)


def _poppler_candidates() -> list[Path]:
    candidates = []
    for key in ("CAESAR_PDFTOPPM", "PDFTOPPM", "POPPLER_BIN", "POPPLER_PATH"):
        if os.environ.get(key):
            supplied = Path(os.environ[key]).expanduser()
            candidates.append(supplied / ("pdftoppm.exe" if os.name == "nt" else "pdftoppm") if supplied.is_dir() else supplied)
    # 桌面应用的权威 Python 与 native/Poppler 处于同一个依赖目录。
    runtime = Path(sys.executable).resolve().parent.parent
    for name in ("native/poppler/Library/bin/pdftoppm.exe", "native/poppler/bin/pdftoppm",
                 "bin/override/pdftoppm", "bin/fallback/pdftoppm"):
        candidates.append(runtime / name)
    discovered = shutil.which("pdftoppm")
    if discovered:
        candidates.append(Path(discovered))
    return list(dict.fromkeys(path.resolve() for path in candidates if path.is_file()))


def _render_fragment(fragment: Any, temporary: Path, number: int, lib: dict[str, Any]) -> tuple[bytes | None, str | None, str | None]:
    candidates = _poppler_candidates()
    if not candidates:
        return None, "未找到 Poppler pdftoppm，源 PDF 片段未嵌入；可设置 CAESAR_PDFTOPPM 后重新生成。", None
    path, prefix = temporary / f"source-{number}.pdf", temporary / f"source-{number}"
    writer = lib["PdfWriter"]()
    writer.add_page(fragment.page)
    with path.open("wb") as stream:
        writer.write(stream)
    failures = []
    for executable in candidates:
        try:
            result = subprocess.run([str(executable), "-singlefile", "-cropbox", "-r", "180", "-png", str(path), str(prefix)],
                                    capture_output=True, timeout=60, check=False)
            image = prefix.with_suffix(".png")
            if result.returncode == 0 and image.is_file():
                return image.read_bytes(), None, str(executable)
            failures.append(f"{executable.name} 返回 {result.returncode}")
        except (OSError, subprocess.TimeoutExpired) as exc:
            failures.append(f"{executable.name} {type(exc).__name__}")
    return None, "源 PDF 片段渲染失败：" + "；".join(failures), None


def _parameter_rows(rows: list[dict[str, Any]]) -> list[list[str]]:
    result = []
    for field in _ESSENTIAL_FIELDS:
        selected = [row for row in rows if row.get("field") == field]
        if not selected:
            continue
        sources = _unique([row.get("source_value") for row in selected])
        actuals = _unique([row.get("actual_value") for row in selected])
        left, right = "、".join(_value(value) for value in sources), "、".join(_value(value) for value in actuals)
        text = left if left == right else left + " → " + right
        units = _unique([row.get("unit") for row in selected if row.get("unit")])
        if units:
            text += " " + "/".join(units)
        statuses = Counter(str(row.get("status") or "unverified") for row in selected)
        status = "；".join(f"{_status(key)} {value}项" for key, value in statuses.items())
        result.append([_label(field), text, status])
    return result


def _case_rows(rows: list[dict[str, Any]]) -> list[list[str]]:
    cases: dict[str, dict[str, Any]] = OrderedDict()
    for row in rows:
        if row.get("field") in ("type", "expression") and re.fullmatch(r"工况\d+", str(row.get("location", ""))):
            case = cases.setdefault(row["location"], {})
            case[row["field"]] = row
    result = []
    for name, fields in cases.items():
        values = []
        for key in ("type", "expression"):
            row = fields.get(key, {})
            source, actual = _value(row.get("source_value")), _value(row.get("actual_value"))
            values.append(source if source == actual else source + " → " + actual)
        statuses = "；".join(dict.fromkeys(_status(row.get("status")) for row in fields.values()))
        result.append([name, *values, statuses])
    return result


def _maxima(maxima: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result = []
    for row in maxima:
        item = deepcopy(row)
        source = item.get("source_value", item.get("reference_value", item.get("reference")))
        actual = item.get("actual_value", item.get("current_value", item.get("native")))
        numeric = all(isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
                      for value in (source, actual))
        item["source_value"], item["actual_value"] = source, actual
        item["source_nodes"] = item.get("source_nodes", item.get("reference_nodes"))
        item["actual_nodes"] = item.get("actual_nodes", item.get("native_nodes"))
        item["delta"] = actual - source if numeric else None
        item["absolute_difference"] = abs(actual - source) if numeric else None
        item["relative_difference_percent"] = abs(actual - source) / abs(source) * 100 if numeric and source else None
        result.append(item)
    return result


def _raw_json_path(data: dict[str, Any], output: Path, warnings: list[str]) -> tuple[Path, bytes | None]:
    path = output.parent / "模块化报告数据.json"
    serialized = (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    # 采集层可含 tuple 或整数键，JSON 落盘后分别变为 list 和字符串键。
    # 按真实落盘语义比较，避免把同一批数据误判为另一份附件。
    expected = json.loads(serialized)
    if path.is_file():
        try:
            if json.loads(path.read_text(encoding="utf-8-sig")) == expected:
                return path, None
        except (OSError, ValueError):
            pass
        path = output.with_suffix(".data.json")
        if path.is_file():
            try:
                if json.loads(path.read_text(encoding="utf-8-sig")) == expected:
                    return path, None
            except (OSError, ValueError):
                pass
            raise ValueError("同目录原始数据 JSON 与本次数据不符；请使用新的输出目录，避免覆盖已有附件。")
        warnings.append(f"已有模块化报告数据.json属于其他数据，本次完整明细保存为 {path.name}。")
    return path, serialized


def _attachment_link(document: _Document, label: str, path: Path, output: Path) -> None:
    target = quote(path.name) if path.parent == output.parent else path.as_uri()
    document.link(label, "", target=target)


def render_report_docx(data: dict, output_path: Path, template_path: Path | None = None) -> dict[str, Any]:
    """原子生成精简 DOCX，并返回可 JSON 序列化的证据、导航和模板元数据。

    字体和页面系统从模板继承。页数仅由排版软件确定，返回 pages=None；本函数
    不把历史 app.xml 页数或显式换页次数当成真实页数。缺失的源片段会明确列出。
    """
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise ValueError(f"DOCX 输入 schema 必须为 {SCHEMA}。")
    output = Path(output_path).expanduser().resolve()
    if output.suffix.lower() != ".docx":
        raise ValueError("DOCX 输出文件名必须以 .docx 结尾。")
    template_file = Path(template_path).expanduser().resolve() if template_path is not None else None
    if template_file is not None and not template_file.is_file():
        raise FileNotFoundError(f"报告模板不存在：{template_file}")
    if output == template_file:
        raise ValueError("DOCX 报告不能覆盖模板。")
    template = _template(template_file)
    bases = [output.parent]
    job = data.get("job")
    if isinstance(job, Mapping):
        job = job.get("path") or job.get("directory") or job.get("id")
    if isinstance(job, (str, os.PathLike)) and str(job).strip():
        bases.append(Path(job).expanduser().resolve())
    bases.append(Path.cwd())
    source_path = _resolve_path((data.get("source") or {}).get("path"), bases)
    protected = [template_file, source_path]
    protected.extend(_resolve_path(item.get("path"), bases) for item in data.get("artifacts", []) if isinstance(item, Mapping))
    if output in protected:
        raise ValueError("DOCX 报告不能覆盖源文档或证据附件。")
    try:
        from PIL import Image
        from pypdf import PdfReader, PdfWriter
        from pypdf.generic import RectangleObject
    except ImportError as exc:
        raise RuntimeError("DOCX 图像证据需要项目依赖 Pillow 和 pypdf。") from exc
    lib = {"PILImage": Image, "PdfReader": PdfReader, "PdfWriter": PdfWriter, "RectangleObject": RectangleObject}
    warnings: list[str] = []
    source = _load_source(data, bases, lib, warnings)
    try:
        screenshots, rejected = _screenshots(data, source, bases, lib, warnings)
        if any(item.path == output for item in screenshots):
            raise ValueError("DOCX 报告不能覆盖实际界面截图。")
        rows1 = (data.get("module1") or {}).get("rows") or []
        items2 = (data.get("module2") or {}).get("items") or []
        module3 = data.get("module3") or {}
        rows3 = module3.get("rows") or []
        source_summary_rows = module3.get("source_summary_rows") or []
        status = str(module3.get("status") or "pending")
        if status not in _VALID_RESULT_STATUSES:
            warnings.append(f"未知结果状态 {status}，按未核验状态展示。")
            status = "unverified"
        groups = _manual_groups(items2)
        maxima = _maxima(module3.get("maxima") or [])
        json_path, json_bytes = _raw_json_path(data, output, warnings)
        counts1 = Counter(str(row.get("status") or "unverified") for row in rows1)
        counts3 = Counter(str(row.get("status") or "unverified") for row in rows3)
        differences = [(index, row) for index, row in enumerate(rows1) if row.get("status") in _MISMATCHES]
        unverified: dict[str, list[tuple[int, dict[str, Any]]]] = OrderedDict()
        for index, row in enumerate(rows1):
            if row.get("status") in _UNVERIFIED:
                key = re.sub(r"\[\d+\]", "", str(row.get("field") or "未标明字段"))
                unverified.setdefault(key, []).append((index, row))
        document = _Document(template)
        document.paragraph("CAESAR II 模型检验报告", role="title", indent=False, align="center", outline=9, after=200)
        object_title = str(data.get("title") or "当前模型").replace("：三模块检验报告", "").replace(": 三模块检验报告", "")
        document.paragraph(object_title, indent=False, align="center", after=120)
        document.paragraph(f"修订 {_value(data.get('revision'))}    生成时间 {_value(data.get('created_at'))}", indent=False, align="center", after=120)
        document.heading("目录", "report-toc")
        document.link("模块 1 输入与源文档对照", "report-module1")
        document.link("关键差异与未核验范围", "report-input-differences")
        for number, screenshot in enumerate(screenshots, 1):
            document.link(f"截图 {number} {_display(screenshot.record.get('label') or screenshot.path.stem)}", f"report-screenshot-{number}")
        document.link("模块 2 人工调整与待办", "report-module2")
        document.link("模块 3 结果与差异", "report-module3")
        if source_summary_rows:
            document.link("原报告参考摘要", "report-source-summary")
        document.link("每工况最大值与节点", "report-maxima")
        document.link("完整明细与证据附件", "report-attachments")
        document.paragraph("正文为概览。逐字段输入、人工事项和逐端点结果的完整记录保存在随附 JSON，目录各项可直接点击。", indent=False)

        document.heading("模块 1 输入与源文档对照", "report-module1", page_break=True)
        document.paragraph(f"本报告核对 {len(rows1)} 项输入字段。原生回读一致 {counts1.get('native_match', 0)} 项，"
                           f"原生差异 {counts1.get('native_mismatch', 0)} 项，准备值一致 {counts1.get('prepared_match', 0)} 项，"
                           f"未核验 {sum(counts1.get(key, 0) for key in _UNVERIFIED)} 项。")
        document.paragraph("原生回读与准备值分开记录；准备值一致说明当前卡片保留了来源数据。全部输入的工程适用性还需结合材料库、边界条件和版本设置审查。")
        document.paragraph(f"来源 {_display(source.path.name if source.path else None)}；引用页码 {_value((data.get('module1') or {}).get('source_pages'))}。", indent=False)
        if source.problem:
            document.paragraph(source.problem, indent=False)
        document.heading("主要参数", "report-parameters", level=1)
        parameter_rows = _parameter_rows(rows1)
        if parameter_rows:
            document.table([["参数", "来源与本次值", "核对范围"], *parameter_rows], [.21, .43, .36], left={0, 1, 2})
            document.paragraph("相同显示值合并列出，数值采用六位有效数字；来源值与本次值不同时以箭头连接。完整精度与逐单元范围见 JSON。", indent=False)
        else:
            document.paragraph("尚无可汇总的主要参数，逐字段证据见完整明细。", indent=False)
        document.back()

        document.heading("关键差异与未核验范围", "report-input-differences", page_break=True, level=1)
        if differences:
            document.table([["位置与字段", "来源值", "本次值"], *[
                [f"{_display(row.get('location'))}\n{_label(row.get('field'))}", _value(row.get('source_value')), _value(row.get('actual_value'))]
                for _, row in differences]], [.42, .29, .29], left={0})
            document.paragraph("上表保留全部已记录的输入差异。调整依据和影响范围见模块 2，修改后应重新读取原生输入。", indent=False)
        else:
            document.paragraph("当前数据未记录输入差异；缺少核验的字段仍按未核验保留。", indent=False)
        if unverified:
            document.table([["未核验类别", "项数", "影响范围"], *[
                [_label(field), len(selected), _scope([str(row.get('location') or '未标明位置') for _, row in selected])]
                for field, selected in unverified.items()]], [.38, .12, .50], left={0, 2})
        cases = _case_rows(rows1)
        if cases:
            document.heading("荷载工况", "report-load-cases", level=1)
            document.table([["工况", "类型", "表达式", "状态"], *cases], [.12, .13, .34, .41], left={2, 3})
        document.back()

        output.parent.mkdir(parents=True, exist_ok=True)
        screenshot_metadata = []
        renderers = []
        with tempfile.TemporaryDirectory(prefix=".report-docx-", dir=output.parent) as temporary_name:
            temporary = Path(temporary_name)
            for number, screenshot in enumerate(screenshots, 1):
                record = screenshot.record
                label = _display(record.get("label") or screenshot.path.stem)
                document.heading(f"截图 {number} {label}", f"report-screenshot-{number}", level=1, page_break=True)
                document.paragraph("本次原生界面截图", indent=False, keep=True)
                with Image.open(BytesIO(screenshot.raw)) as original:
                    original.load()
                    image = original.crop(tuple(screenshot.bbox)) if screenshot.bbox else original.copy()
                    stream = BytesIO()
                    image.save(stream, format="PNG")
                    rendered_screenshot = document.image(stream.getvalue(), image.width, image.height, label,
                                                         max_height=int(template.height * .70))
                fragment, problem = _source_fragment(source, record, lib)
                source_image = None
                executable = None
                if fragment is not None:
                    source_image, problem, executable = _render_fragment(fragment, temporary, number, lib)
                source_embedded = source_image is not None
                document.paragraph(f"对应源 PDF 第 {_value(record.get('source_page'))} 页", indent=False, keep=source_embedded,
                                   bookmark=f"report-source-{number}")
                rendered_source = None
                if source_image:
                    with Image.open(BytesIO(source_image)) as image:
                        rendered_source = document.image(source_image, image.width, image.height,
                                                         f"源 PDF 第 {fragment.source_page} 页实际片段",
                                                         max_height=int(template.height * .50),
                                                         max_width=min(template.width, round((fragment.bbox[2] - fragment.bbox[0]) * 30)))
                else:
                    document.paragraph(problem or "源 PDF 对应片段未嵌入。", indent=False)
                    warnings.append(f"截图 {number} 对应源片段未嵌入：{problem}")
                document.paragraph("原图与源 PDF 均保留，此处仅裁切显示；截图字段以可见区域为准。", indent=False)
                document.back()
                if executable:
                    renderers.append(executable)
                screenshot_metadata.append({
                    "path": str(screenshot.path), "label": label, "sha256": screenshot.sha256,
                    "source_page": record.get("source_page"), "source_bbox": fragment.bbox if fragment else record.get("source_bbox"),
                    "screenshot_bbox": screenshot.bbox, "source_embedded": source_embedded,
                    "source_problem": problem, "bookmark": f"report-screenshot-{number}",
                    "display_image": rendered_screenshot, "source_image": rendered_source,
                    "content_machine_verified": record.get("content_machine_verified") is True,
                })
            if not screenshots:
                document.heading("界面截图证据", "report-screenshots-missing", level=1)
                document.paragraph("缺少实际界面截图，未生成替代截图。请补充属于本次修订的截图及对应源 PDF 页码和显示区域。", indent=False)
            if rejected:
                document.paragraph("截图未采用：" + "；".join(dict.fromkeys(item["reason"] for item in rejected)) + "。完整拒绝记录见 JSON 与报告元数据。", indent=False)

            document.heading("模块 2 人工调整与待办", "report-module2", page_break=True)
            severities = Counter(str(item.get("severity") or "warning") for item in items2)
            categories: dict[str, list[int]] = OrderedDict()
            for index, item in enumerate(items2):
                category = _manual_category(item, _manual_field(item))
                categories.setdefault(category, []).append(index)
            categories = OrderedDict(sorted(categories.items(), key=lambda pair:
                _MANUAL_CATEGORIES.index(pair[0]) if pair[0] in _MANUAL_CATEGORIES else len(_MANUAL_CATEGORIES)))
            document.paragraph(f"完整清单共 {len(items2)} 条，按 {len(categories)} 类逐条列示。"
                               f"其中错误 {severities.get('error', 0)} 条，警告 {severities.get('warning', 0) + severities.get('warn', 0)} 条。"
                               "重复证据记录分别保留编号。")
            if items2:
                document.paragraph("编号按原记录顺序标注，编号末尾数字减一就是完整数据 module2.items 的下标。", indent=False)
            for number, (category, indices) in enumerate(categories.items(), 1):
                document.heading(f"{category}  共 {len(indices)} 条", f"report-manual-category-{number}", level=1)
                table_rows = [["编号及位置", "问题", "原因", "处理建议"]]
                bookmarks: list[str | None] = [None]
                # 分组仅决定表格所在类别，所有原始记录仍各占一行并按原下标定位。
                for index in sorted(indices):
                    item = items2[index]
                    table_rows.append([f"M2-{index + 1:03d}  {_status(item.get('severity') or 'warning')}\n" + _manual_location(item),
                                       _display(item.get("issue")), _display(item.get("diagnosis") or "待补充原因说明。"),
                                       _manual_action(item)])
                    bookmarks.append(f"report-manual-item-{index + 1}")
                document.table(table_rows, [.24, .25, .25, .26], left={0, 1, 2, 3},
                               row_bookmarks=bookmarks, record_padding=True)
            if not groups:
                document.paragraph("当前数据没有登记人工调整事项。", indent=False)
            document.back()

            document.heading("模块 3 " + _RESULT_TITLES[status], "report-module3", page_break=True)
            existing_xml = module3.get("native_result_format") == "native_xml"
            if status == "compared":
                proof_text = "本次原生求解证据已核验" if module3.get("native_run_verified") is True else "本次原生求解证据尚未声明核验通过"
                if existing_xml:
                    proof_text = "既有原生结果已导出，与当前输入的求解对应关系待确认"
                document.paragraph(f"共比较 {len(rows3)} 项，数值差异 {sum(counts3.get(key, 0) for key in _MISMATCHES)} 项；{proof_text}。")
            elif status == "pending":
                document.paragraph("等待本次原生求解结果，当前没有可用于来源差异计算的本次结果。")
            elif status == "failed":
                document.paragraph("本次求解或结果处理失败，当前结果未作为有效求解结果展示。")
            elif status == "results_only":
                document.paragraph(f"当前记录 {len(rows3)} 项本次结果；尚无可靠对齐的来源结果。")
            else:
                document.paragraph("当前结果的输入绑定、完整性或来源比较尚待核验。")
            source_results = module3.get("source_results") or {}
            source_notes = source_results.get("notes") or []
            for summary in _unique(module3.get("summary") or []):
                if existing_xml and str(summary).startswith(("既有_P已由原生DLL导出并核验；", "在明确范围内对照")):
                    # 已由上方概览说明的结果范围与计数不再重复。
                    continue
                # 已由数值概览、差值定义和范围说明表达的固定句不再重复。
                # 来源解析器的说明只描述来源参考，不直接套到已核验的本次运行上。
                if status == "compared" and (
                    str(summary).startswith("本次原生求解证据已核验；自动识别")
                    or str(summary).startswith("相对差异以绝对差/")
                    or str(summary).startswith("自动比较范围为应力字段；")
                    or summary in source_notes
                ):
                    continue
                document.paragraph(summary)
            if status == "compared" and not existing_xml and source_results.get("source_report_results_only"):
                document.paragraph("来源参考值提取自原报告应力摘要；本次值来自当前原生结果。" if source_results.get("scope", {}).get("result_kind") == "stress_summary" else
                                   "来源参考值提取自原 PDF 应力表，保持原始端点顺序；本次值来自当前原生结果。")
            if source_summary_rows:
                from source_reference import SUMMARY_FIELD_LABELS
                document.heading("原报告参考摘要", "report-source-summary", level=1)
                document.paragraph("下表保留原报告数值、原单位和物理页码。原报告未明示的节点留空说明，规范检查状态沿用原报告表述。", indent=False)
                if status in {"pending", "unverified", "failed"}:
                    document.paragraph("本次有效求解结果尚未取得，下表仅列来源参考。", indent=False)
                cases = OrderedDict()
                for row in source_summary_rows:
                    key = (row.get("case_number"), row.get("stress_type"), row.get("expression"))
                    cases.setdefault(key, []).append(row)
                check_labels = {"passed": "原报告已通过", "failed": "原报告未通过", "not_checked": "未执行规范校核",
                                "unknown": "未知", "inconsistent": "原报告检查信息待核"}
                for (number, kind, expression), selected in cases.items():
                    document.paragraph(f"工况 {_value(number)} ({_value(kind)}) {_value(expression)}", indent=False, keep=True, bold=True)
                    contents = [["指标", "原报告值", "原单位", "原报告节点", "物理页"]]
                    for row in selected:
                        check = row.get("field") == "source_code_check"
                        # 原摘要使用原文数值串，保留末位精度及0.0；不受正文六位有效数字格式影响。
                        value = row.get("source_token") if not check else None
                        if value is None:
                            value = row.get("source_raw_value", row.get("source_value"))
                        if value is None:
                            value = row.get("source_token") or "未知"
                        if check:
                            value = check_labels.get(str(value), str(value))
                        node = ("未涉及" if check else "未知" if row.get("source_node_explicit") else "未明示") if row.get("source_node") is None else _value(row["source_node"])
                        # 源值保留kPa/psi等原单位，不能套用比较表的“规范应力(MPa)”标签。
                        source_label = SUMMARY_FIELD_LABELS.get(str(row.get("field")), row.get("source_field_label") or _label(row.get("field")))
                        contents.append([source_label, _value(value), str(row.get("source_unit") or row.get("unit") or ""),
                                         node, _number_ranges(row.get("source_pages") or []) or "文本来源"])
                    document.table(contents, [.29, .23, .13, .20, .15], left={0}, record_padding=True)
            document.heading("每工况最大值与节点", "report-maxima", level=1)
            if maxima and status not in {"pending", "failed"}:
                document.paragraph("差值为本次减来源；相对差异为绝对差除以来源绝对值。来源为零时相对差异无定义。", indent=False)
                if source_summary_rows:
                    document.paragraph("最大值对照中的应力统一为 MPa，比率单位为 %。", indent=False)
                by_field = OrderedDict()
                for row in maxima:
                    by_field.setdefault(str(row.get("field") or "未标明指标"), []).append(row)
                for field, selected in by_field.items():
                    document.paragraph(_label(field), indent=False, keep=True, bold=True)
                    document.table([["工况", "来源最大值\n及节点", "本次最大值\n及节点", "差值", "相对差异\n%"], *[
                        [_value(row.get("case")), f"{_value(row.get('source_value'))}\n节点 {_value(row.get('source_nodes'))}",
                         f"{_value(row.get('actual_value'))}\n节点 {_value(row.get('actual_nodes'))}", _value(row.get("delta")),
                         "无定义\n源为 0" if row.get("source_value") == 0 else _value(row.get("relative_difference_percent"))]
                        for row in selected]], [.08, .27, .27, .20, .18])
            else:
                document.paragraph("当前没有已记录的来源与本次最大值对照，不以逐端点数据推断缺少的最大值。", indent=False)
            document.back()

            document.heading("结果覆盖与完整明细", "report-result-coverage", level=1, page_break=True)
            if rows3:
                field_counts = OrderedDict()
                for row in rows3:
                    field = str(row.get("field") or "未标明字段")
                    field_counts.setdefault(field, Counter())[str(row.get("status") or "unverified")] += 1
                document.table([["结果字段", "总项数", "差异项", "未核验项"], *[
                    [_label(field), sum(counts.values()), sum(counts.get(key, 0) for key in _MISMATCHES),
                     sum(counts.get(key, 0) for key in _UNVERIFIED)]
                    for field, counts in field_counts.items()]], [.49, .17, .17, .17], left={0})
            scope = module3.get("comparison_scope") or {}
            if scope:
                covered = scope.get("stress_fields")
                if covered:
                    document.paragraph("已比较应力字段：" + "、".join(_label(value) for value in covered) + "。")
                if scope.get("displacements") is False or scope.get("restraints") is False:
                    document.paragraph("位移与支反力未纳入本次来源应力表比较。全部输入的等价性和工程适用性需结合模块 1 与模块 2 审查。")
            document.heading("完整明细与证据附件", "report-attachments", level=1)
            document.paragraph(f"完整 JSON 保留 {len(rows1)} 条输入、{len(items2)} 条人工事项、{len(rows3)} 条结果及其原始证据、文件路径与 SHA-256。正文为概览。", indent=False)
            _attachment_link(document, "打开完整明细 JSON  " + json_path.name, json_path, output)
            document.paragraph("JSON 定位：module1.rows 为输入；module2.items 为人工事项；module3.rows 为逐项结果；module3.maxima 为工况最大值；artifacts 与 fingerprints 为原始文件及指纹。", indent=False)
            if source.path:
                _attachment_link(document, "打开源文档  " + source.path.name, source.path, output)
            document.paragraph(f"完整数据目录 {json_path.parent}", indent=False, align="left")
            for warning in dict.fromkeys(warnings):
                document.paragraph(warning, indent=False)
            document.back()
            final = temporary / "report.docx"
            changed_parts = document.write(final)
            # 完整明细先落盘，报告超链接在 DOCX 发布时即可使用。
            if json_bytes is not None:
                raw_temporary = temporary / "data.json"
                raw_temporary.write_bytes(json_bytes)
                os.replace(raw_temporary, json_path)
            os.replace(final, output)
    finally:
        if source.reader is not None:
            source.reader.close()
    return {
        "schema": SCHEMA, "format": "docx", "media_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "path": str(output), "sha256": _sha(output), "bytes": output.stat().st_size, "pages": None,
        "pagination": "页数由 Word 或 WPS 的实际排版确定；目录不含推测页码。",
        "template": {"path": str(template_file) if template_file else None,
                     "sha256": _sha(template_file) if template_file else None, "roles": template.roles,
                     "changed_parts": changed_parts, "preserved_part_count": len(template.parts) - len(changed_parts)},
        "outline": document.outline, "raw_data_path": str(json_path), "raw_data_sha256": _sha(json_path),
        "module3_status": status,
        "summary": {"module1_rows": len(rows1), "module1_status_counts": dict(counts1), "input_difference_rows": len(differences),
                    "module2_items": len(items2), "manual_groups": len(groups), "manual_table_rows": len(items2),
                    "manual_categories": len(categories), "module3_rows": len(rows3),
                    "source_summary_rows": len(source_summary_rows),
                    "module3_status_counts": dict(counts3), "maxima_rows": len(maxima)},
        "manual_groups": groups,
        "selection": {"parameters": list(_ESSENTIAL_FIELDS), "input_difference_indices": [index for index, _ in differences],
                      "unverified_groups": {field: [index for index, _ in selected] for field, selected in unverified.items()},
                      "manual_item_indices": list(range(len(items2))),
                      "detail_policy": "人工事项全部列入正文表格；输入与结果正文概览；全部原始记录与精度保留在 JSON"},
        "source": {"path": str(source.path) if source.path else None, "type": source.kind,
                   "sha256": source.actual_sha256, "declared_sha256": source.declared_sha256 or None, "warning": source.problem},
        "screenshots": screenshot_metadata, "rejected_screenshots": rejected,
        "source_fragments": sum(item["source_embedded"] for item in screenshot_metadata),
        "source_fragment_renderers": list(dict.fromkeys(renderers)), "warnings": list(dict.fromkeys(warnings)),
    }
