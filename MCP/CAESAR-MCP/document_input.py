"""只读解析 CAESAR II 输入回显；文档证据不等于 E3D 来源或求解结果。"""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import io
import math
from pathlib import Path
import re
from typing import Any


SCHEMA = 'piping-document/1'
PSI_TO_MPA = 0.006894757293168
LB_TO_KG = 0.45359237
LBF_TO_N = 4.4482216152605
LB_IN3_TO_KG_M3 = LB_TO_KG / (0.0254 ** 3)
NUMBER = r'[+-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d*)?|\.\d+)(?:[EeDd][+-]?\d+)?'
PAGE_MARKER = re.compile(r'^\s*===\s*(?:Original\s+)?PDF\s+page\s+(\d+)\s*===\s*$', re.I)
FROM_TO = re.compile(r'^\s*From\s+(\d+)\s+To\s+(\d+)\b(.*)$', re.I)
QUANTITY = re.compile(rf'^\s*({NUMBER})\s*([A-Za-z°][A-Za-z0-9°./^*·³\-]*)?')
FORCE_LABEL = re.compile(r'\b([FM][XYZ])([1-9])\s*=', re.I)
# 字段名使用明确词表，避免把前一数值的单位识别成下一字段名（如 F P1）。
# 未在词表中的字段仍会留在前缀/尾部，随后进入 unknown_cards 并阻止建模。
ASSIGNMENT = re.compile(r'(?<!\S)(Element Name|Cycle Max Switch|Pipe Den|Fluid Den|'
                        r'Insul Den|Insul Thk|Insul|Corr Allow|Corrosion|Cor|PHyd|Diam2|Wall2|Dia|Wall|'
                        r'Mat|EH[1-9]|Sh[1-9]|Sc|Sy|[TPF][1-9]|E|v)\s*=', re.I)
MAIN_END = re.compile(r'^(?:MATERIAL\s+Changes:|ALLOWABLE STRESS\s+Changes|'
                      r'BEND ELEMENTS|RIGIDS|INPUT UNITS USED|SETUP FILE PARAMETERS|'
                      r'EXECUTION CONTROL PARAMETERS|COORDINATE REPORT)', re.I)
HEADERS = {'PIPE', 'GENERAL', 'RESTRAINTS', 'ALLOWABLE STRESSES', 'REDUCER',
           "SIF'S & TEE'S", 'SIFS & TEES', 'FORCES & MOMENTS', 'FORCES AND MOMENTS',
           'UNIFORM LOAD', 'UNIFORM LOADS', 'EXPANSION JOINT'}
RESTRAINT_TYPES = {'ANC', 'X', 'Y', 'Z', 'RX', 'RY', 'RZ', 'GUIDE', 'GUI', 'LIM',
                   '+X', '+Y', '+Z', '-X', '-Y', '-Z'}
RIGID_TYPES = {'unspecified': 0, 'valve': 1, 'flange': 2, 'flange pair': 3,
               'pair of flanges': 3, 'flange valve': 4, 'flanged valve': 4}
# 编号沿用 CAESAR II 的交点/接头表；7 是环向对接焊缝，不是三通。
SIF_TYPES = {
    'reinforced fabricated tee': 1, 'unreinforced fabricated tee': 2,
    'welding tee': 3, 'sweepolet': 4, 'weldolet': 5, 'extruded welding tee': 6,
    'girth butt weld': 7, 'socket weld (no undercut)': 8,
    'socket weld (as welded)': 9, 'tapered transition': 10, 'threaded joint': 11,
    'double welded slip-on': 12, 'lap joint flange': 13,
    'bonney forge sweepolet': 14, 'bonney forge latrolet': 15,
    'bonney forge insert weldolet': 16, 'full encirclement tee': 17,
}
SIF_TYPE_REFERENCE = ('https://docs.hexagonppm.com/r/XnZ_xopXErq9cuRLCjjsqA/'
                      'hlcyYkiMmTvQeqWEsvRR1g')


@dataclass(frozen=True)
class _Line:
    text: str
    page: int | None
    line: int
    document_line: int
    continuations: tuple = ()

    def evidence(self, **extra: Any) -> dict:
        result = {'page': self.page, 'line': self.line, 'document_line': self.document_line,
                  'text': self.text, **extra}
        if self.continuations:
            result['continuation_lines'] = [line.evidence() for line in self.continuations]
        return result


def _float(value: str) -> float:
    result = float(value.replace(',', '').replace('D', 'E').replace('d', 'e'))
    if not math.isfinite(result):
        raise ValueError('文档包含非有限数值，不能建模。')
    return result


def _unit(unit: str | None) -> str:
    return (unit or '').lower().replace('°', '').replace('·', '.').replace('³', '3').replace('^', '').replace('*', '')


def _converted(value: float, unit: str | None, dimension: str) -> float:
    u = _unit(unit)
    factors = {
        'length': {'in': 25.4, 'in.': 25.4, 'inch': 25.4, 'inches': 25.4,
                   'ft': 304.8, 'ft.': 304.8, 'mm': 1, 'mm.': 1, 'cm': 10, 'm': 1000, 'm.': 1000},
        'pressure': {'psi': PSI_TO_MPA, 'psig': PSI_TO_MPA, 'lb./sq.in.': PSI_TO_MPA,
                     'lbs./sq.in.': PSI_TO_MPA, 'lb/in2': PSI_TO_MPA, 'mpa': 1, 'kpa': .001,
                     'pa': 1e-6, 'bar': .1, 'bars': .1, 'n./sq.mm.': 1, 'n/mm2': 1},
        'density': {'lb./cu.in.': LB_IN3_TO_KG_M3, 'lbs./cu.in.': LB_IN3_TO_KG_M3,
                    'lb/in3': LB_IN3_TO_KG_M3, 'kg/m3': 1, 'kg/cu.m.': 1,
                    'kg./cu.m.': 1, 'kg./cu.cm.': 1e6, 'kg/cu.cm.': 1e6,
                    'kg./cu.dm.': 1000, 'lb./cu.ft.': LB_TO_KG / .3048 ** 3},
        'mass': {'lb': LB_TO_KG, 'lb.': LB_TO_KG, 'lbm': LB_TO_KG, 'kg': 1, 'kg.': 1},
        'force': {'lb': LBF_TO_N, 'lb.': LBF_TO_N, 'lbf': LBF_TO_N,
                  'n': 1, 'n.': 1, 'kn': 1000, 'kn.': 1000},
        'moment': {'in.lb.': LBF_TO_N * .0254, 'in.lb': LBF_TO_N * .0254,
                   'ft.lb.': LBF_TO_N * .3048, 'ft.lb': LBF_TO_N * .3048,
                   'n.m': 1, 'n.m.': 1, 'nm': 1, 'n.mm': .001, 'n.mm.': .001, 'kn.m': 1000},
        'stiffness': {'lb./in.': LBF_TO_N / 25.4, 'lb/in': LBF_TO_N / 25.4,
                      'n/mm': 1, 'n./mm.': 1, 'kn/mm': 1000, 'n./cm.': .1},
        'rotational_stiffness': {'in.lb./deg': LBF_TO_N * .0254,
                                 'in.lb./deg.': LBF_TO_N * .0254,
                                 'n.m/deg': 1, 'n.m/deg.': 1, 'n.m./deg': 1, 'n.m./deg.': 1},
        'force_per_length': {'lb./in.': LBF_TO_N / .0254, 'lb./ft.': LBF_TO_N / .3048,
                             'n./mm.': 1000, 'n./cm.': 100, 'n./m.': 1, 'n/m': 1, 'kn/m': 1000},
    }
    if dimension == 'temperature':
        if u in ('f', 'degf'):
            return (value - 32) / 1.8
        if u in ('c', 'degc'):
            return value
        if u == 'k':
            return value - 273.15
    elif dimension == 'scalar' and u in ('', '%'):
        return value
    elif dimension in factors and u in factors[dimension]:
        return value * factors[dimension][u]
    raise ValueError(f'不支持或缺少{dimension}单位：{unit!r}；不能猜测单位。')


def _rounding_mm(raw: str, unit: str) -> float:
    # 半个末位打印精度，用于校验英尺增量与更精确的英寸坐标表。
    text = raw.replace(',', '')
    mantissa, *exponent = re.split('[eEdD]', text)
    digits = len(mantissa.split('.')[1]) if '.' in mantissa else 0
    step = 10.0 ** ((int(exponent[0]) if exponent else 0) - digits)
    return abs(_converted(step / 2, unit, 'length'))


def _read(path: Path, page_range: tuple[int, int] | list[int] | None = None) -> tuple[list[_Line], dict]:
    data = path.read_bytes()
    if len(data) > 50 * 1024 * 1024:
        raise ValueError('输入文档超过50MiB，拒绝无界读取。')
    extension = path.suffix.lower()
    if page_range is not None:
        if (not isinstance(page_range, (tuple, list)) or len(page_range) != 2
                or any(isinstance(v, bool) or not isinstance(v, int) for v in page_range)
                or not 1 <= page_range[0] <= page_range[1]):
            raise ValueError('page_range必须为原PDF物理页的两个正整数闭区间，起页不得大于末页。')
        if extension != '.pdf':
            raise ValueError('page_range仅用于原始PDF；TXT中的页标记不等于PDF实际物理页。')
    lines: list[_Line] = []
    info = {'source': str(path), 'sha256': hashlib.sha256(data).hexdigest(),
            'format': extension.lstrip('.'), 'empty_pdf_pages': []}
    if extension == '.pdf':
        try:
            from pypdf import PdfReader
            # 指纹与文字提取使用同一份完整原文件字节；不裁剪PDF或重新编号证据页。
            reader = PdfReader(io.BytesIO(data))
            if reader.is_encrypted:
                raise ValueError('加密PDF未解密，不能解析输入回显。')
            if page_range is not None and page_range[1] > len(reader.pages):
                raise ValueError('page_range超出原PDF实际物理页数。')
            texts = [page.extract_text() or '' for page in reader.pages]
        except ImportError as exc:
            raise ValueError('解析PDF需要已安装的pypdf；未使用OCR或图像猜测。') from exc
        except Exception as exc:
            raise ValueError(f'PDF文字提取失败：{exc}') from exc
        info['page_count'] = len(texts)
        first, last = page_range if page_range is not None else (1, len(texts))
        if page_range is not None:
            info['page_range'] = [first, last]
            info['selected_page_count'] = last - first + 1
            if last < len(texts):
                # 原附录可以没有CAESAR结束标题；必须由完整原PDF紧接下一页的新附录标题补证。
                # 不能仅凭用户选择了末页，就把截断的主输入当成完整输入。
                for number, text in enumerate(texts[last].splitlines()[:15], 1):
                    if re.match(r'^\s*(?:APPENDIX|ANEXO|APÊNDICE)\s+[A-Z0-9]+\s*[:–\-]', text, re.I):
                        info['selection_end_boundary'] = {'page': last + 1, 'line': number, 'text': text,
                            'document_line': sum(len(t.splitlines()) for t in texts[:last]) + number,
                            'kind': 'following_appendix_heading'}
                        break
        info['empty_pdf_pages'] = [i for i, text in enumerate(texts, 1) if first <= i <= last and not text.strip()]
        document_line = 0
        for page, text in enumerate(texts, 1):
            for number, value in enumerate(text.splitlines(), 1):
                document_line += 1
                if first <= page <= last:
                    lines.append(_Line(value, page, number, document_line))
    elif extension in ('.txt', '.out'):
        text = None
        for encoding in ('utf-8-sig', 'gb18030', 'cp1252'):
            try:
                text = data.decode(encoding)
                info['encoding'] = encoding
                break
            except UnicodeDecodeError:
                pass
        if text is None or '\x00' in text:
            raise ValueError('文本编码无法识别或包含二进制内容；不能按TXT解析。')
        page, number, markers = None, 0, []
        for index, value in enumerate(text.splitlines(), 1):
            if match := PAGE_MARKER.fullmatch(value):
                page, number = int(match[1]), 0
                markers.append(page)
                continue
            number += 1
            lines.append(_Line(value, page, number, index))
        info['original_page_markers'] = markers
    else:
        raise ValueError('文档输入只接受PDF、TXT或文本OUT；扩展名不等于文件格式。')
    if not any(line.text.strip() for line in lines):
        raise ValueError('文档没有可用文字；扫描PDF需要OCR，当前不猜测图中参数。')
    return lines, info


def _clean(line: _Line) -> str:
    text = ' '.join([line.text, *(value.text for value in line.continuations)])
    return text.replace('\xa0', ' ').replace('−', '-').replace('’', "'").strip()


def _join_unit_continuations(lines: list[_Line]) -> list[_Line]:
    """只合并确有数量前缀的独占单位续行，原行及续行证据分别保留。"""
    result = []
    for line in lines:
        text = _clean(line)
        if result and re.fullmatch(r'[A-Za-z°][A-Za-z0-9°./^*·³\-]*', text):
            previous = result[-1]
            assignments = list(ASSIGNMENT.finditer(_clean(previous)))
            if assignments and re.fullmatch(NUMBER, _clean(previous)[assignments[-1].end():].strip()):
                result[-1] = _Line(previous.text, previous.page, previous.line, previous.document_line,
                                   (*previous.continuations, line))
                continue
        result.append(line)
    return result


def _pdf_margin_controls(lines: list[_Line], info: dict) -> list[_Line]:
    """纯C0字体乱码仅在PDF页边保留为review；含字母/数字/工程符号的未知卡仍阻塞。"""
    if info.get('format') != 'pdf':
        return lines
    last = {}
    for line in lines:
        last[line.page] = max(last.get(line.page, 0), line.line)
    result, ignored = [], []
    for line in lines:
        text = line.text
        pure_controls = bool(text.strip()) and all(ord(c) < 32 or c.isspace() for c in text)
        in_margin = line.line <= 20 or line.line > last[line.page] - 5
        if pure_controls and in_margin:
            ignored.append(line.evidence(state='unmapped_pdf_margin_control_characters'))
        else:
            result.append(line)
    if ignored:
        info['unreadable_pdf_margin_entries'] = ignored
    return result


def _page_noise(text: str) -> bool:
    return (not text or text.isdigit() or bool(re.fullmatch(r'[-_/ ]{4,}', text))
            or text.upper().startswith(('CAESAR II ', 'JOB::', 'JOB:', 'LICENSED TO:', 'INPUT LISTING')))


class _Parser:
    def __init__(self, lines: list[_Line], info: dict):
        self.lines, self.info = lines, info
        self.elements: list[dict] = []
        self.unknown: list[dict] = []
        self.blocking: list[dict] = []
        self.review: list[dict] = []
        self.missing: list[dict] = []
        self.values: dict = {'section': {}, 'conditions': {}}
        self.provenance: dict = {}
        self.current: dict | None = None
        self.card = ''
        self.force_node: dict | None = None
        self.finished = False
        self.uniform_cases = []
        self.uniform_provenance = {}
        self.uniform_explicit = set()

    def issue(self, message: str, line: _Line | None = None, code='unparsed_input', **extra):
        issue = {'code': code, 'message': message, **extra}
        if line:
            issue['evidence'] = line.evidence()
        self.blocking.append(issue)

    def unknown_line(self, line: _Line, text: str | None = None):
        record = {'element_id': self.current['id'] if self.current else None,
                  'card': self.card, 'unparsed_text': text if text is not None else _clean(line),
                  'evidence': line.evidence()}
        self.unknown.append(record)
        self.issue('输入回显含未支持的非空卡片或字段，不能静默丢弃。', line,
                   'unsupported_nonempty_card', element_id=record['element_id'], card=self.card)

    def store(self, scope: str, key: str, value: Any, line: _Line, raw: Any = None,
              unit: str | None = None, **extra):
        self.values[scope][key] = value
        full = f'{scope}.{key}'
        self.provenance[full] = line.evidence(raw_value=raw, raw_unit=unit, state='explicit',
                                             defined_on_element=self.current['id'], **extra)
        self.current['explicit_fields'].add(full)

    def case(self, key: str, slot: int, value: float, line: _Line, raw: str, unit: str):
        values = list(self.values['conditions'].get(key, [None] * 9))
        values[slot - 1] = value
        old = self.provenance.get(f'conditions.{key}', {})
        slots = deepcopy(old.get('slots', {}))
        slots[str(slot)] = line.evidence(raw_value=raw, raw_unit=unit, state='explicit',
                                         defined_on_element=self.current['id'])
        self.store('conditions', key, values, line, raw, unit, slots=slots)

    def start(self, line: _Line, match: re.Match):
        if self.current is not None:
            self.finish_element()
        index = len(self.elements) + 1
        self.current = {'id': index, 'n1': int(match[1]), 'n2': int(match[2]), 'kind': 'pipe',
                        'explicit_fields': set(), 'provenance': {}, 'restraints': [], 'forces': [],
                        'tees': [], 'source': f'input-listing:{index}', 'assumed': False}
        self.current['provenance'].update({
            'id': line.evidence(raw_value=index, state='input_order_index'),
            'n1': line.evidence(raw_value=match[1], state='explicit'),
            'n2': line.evidence(raw_value=match[2], state='explicit'),
            'kind': line.evidence(state='native_plain_element_without_auxiliary_card')})
        self.card, self.force_node = '', None
        self.uniform_explicit = set()
        delta, tolerance = {}, {}
        remaining = match[3]
        for axis in ('X', 'Y', 'Z'):
            pattern = re.compile(rf'\bD{axis}\s*=\s*({NUMBER})\s*([A-Za-z.]+)', re.I)
            found = list(pattern.finditer(remaining))
            if len(found) > 1:
                self.issue('同一单元增量轴重复，不能确定几何。', line, 'duplicate_geometry_axis')
            if found:
                field = found[0]
                try:
                    delta[axis.lower()] = _converted(_float(field[1]), field[2], 'length')
                    tolerance[axis.lower()] = _rounding_mm(field[1], field[2])
                    self.current['provenance']['d' + axis.lower()] = line.evidence(
                        raw_value=field[1], raw_unit=field[2], state='explicit')
                except ValueError as exc:
                    self.issue(str(exc), line, 'unknown_geometry_unit')
                remaining = pattern.sub('', remaining)
        if not delta:
            self.issue('From/To行没有可解释的增量；不能沿用上一单元长度。', line, 'missing_geometry')
        for axis in 'xyz':
            self.current['d' + axis] = delta.get(axis, 0.0)
            tolerance.setdefault(axis, 0.0)
            if axis not in delta:
                self.current['provenance']['d' + axis] = line.evidence(
                    raw_value=None, raw_unit=None, state='native_omitted_axis_zero',
                    note='当前From/To增量行未列此轴，按回显的零增量语义；不继承上一单元。')
        self.current['printed_delta_mm'] = [self.current['d' + axis] for axis in 'xyz']
        self.current['printed_delta_tolerance_mm'] = [tolerance[axis] for axis in 'xyz']
        if remaining.strip():
            self.unknown_line(line, remaining.strip())

    def finish_element(self):
        element = self.current
        if element is None:
            return
        for scope in ('section', 'conditions'):
            element[scope] = deepcopy(self.values[scope])
        inherited = []
        for key, origin in self.provenance.items():
            record = deepcopy(origin)
            if key not in element['explicit_fields']:
                record['state'] = 'inherited'
                record['inherited_from_element'] = self.elements[-1]['id'] if self.elements else None
                inherited.append(key)
            element['provenance'][key] = record
        element['explicit_fields'] = sorted(element['explicit_fields'])
        element['inherited_fields'] = sorted(inherited)
        if self.uniform_explicit:
            element['uniform_loads'] = {'element_id': element['id'], 'cases': deepcopy(self.uniform_cases),
                'explicit_fields': sorted(self.uniform_explicit),
                'inherited_fields': sorted(set(self.uniform_provenance) - self.uniform_explicit),
                'provenance': deepcopy(self.uniform_provenance), 'source': 'document_input_listing'}
        for key in ('diameter_mm', 'thickness_mm'):
            if key in element['section']:
                element[key] = element['section'][key]
            else:
                self.issue(f'单元{element["id"]}缺少{key}，且没有可追溯的前置值。',
                           code='missing_section', element_id=element['id'], field=key)
        diameter, wall = element.get('diameter_mm'), element.get('thickness_mm')
        if diameter is not None and wall is not None and not 0 < wall < diameter / 2:
            self.issue('外径和壁厚不构成有效空心管截面。', code='invalid_section', element_id=element['id'])
        if element['n1'] <= 0 or element['n2'] <= 0 or element['n1'] == element['n2']:
            self.issue('From/To节点必须为不同的正整数。', code='invalid_node', element_id=element['id'])
        if math.hypot(element['dx'], element['dy'], element['dz']) == 0:
            self.issue('单元增量为零或缺失，不能构造中心线。', code='zero_length', element_id=element['id'])
        self.elements.append(element)
        self.current = None

    def quantity(self, segment: str, dimension: str, line: _Line) -> tuple[float, str, str, str] | None:
        match = QUANTITY.match(segment)
        if not match:
            self.unknown_line(line, segment)
            return None
        raw, unit = match[1], match[2] or ''
        # 泊松比、SIF、摩擦等无量纲值不把后续文字当成单位。
        if dimension == 'scalar':
            match = re.match(rf'^\s*({NUMBER})', segment)
            raw, unit = match[1], ''
        try:
            value = _converted(_float(raw), unit, dimension)
        except ValueError as exc:
            self.issue(str(exc), line, 'unsupported_unit')
            return None
        rest = segment[match.end():].strip()
        return value, raw, unit, rest

    def assignments(self, text: str, line: _Line):
        positions = list(ASSIGNMENT.finditer(text))
        if not positions:
            self.unknown_line(line)
            return
        prefix = text[:positions[0].start()].strip()
        if prefix:
            self.unknown_line(line, prefix)
        for i, match in enumerate(positions):
            key = re.sub(r'\s+', ' ', match[1]).strip().lower()
            raw = text[match.end():positions[i + 1].start() if i + 1 < len(positions) else len(text)].strip()
            if key == 'element name':
                self.current['name'] = raw
                self.current['provenance']['name'] = line.evidence(raw_value=raw, state='explicit')
                continue
            if key == 'mat':
                material = re.fullmatch(r'\((\d+)\)\s*(.+)', raw)
                if not material:
                    self.unknown_line(line, f'{key}={raw}')
                    continue
                self.store('conditions', 'material_id', int(material[1]), line, material[1],
                           note='源CAESAR材料库编号；跨软件版本的库匹配尚未验证。')
                self.store('conditions', 'material_description', material[2].strip(), line, raw)
                continue
            if key in ('cycle max switch',):
                self.current.setdefault('auxiliary_options', {})[key] = {'raw': raw, 'evidence': line.evidence()}
                continue
            scalar_fields = {
                'dia': ('section', 'diameter_mm', 'length'), 'wall': ('section', 'thickness_mm', 'length'),
                'e': ('conditions', 'elastic_modulus_mpa', 'pressure'),
                'v': ('conditions', 'poisson_ratio', 'scalar'),
                'pipe den': ('conditions', 'pipe_density_kg_m3', 'density'),
                'fluid den': ('conditions', 'fluid_density_kg_m3', 'density'),
                'insul den': ('conditions', 'insulation_density_kg_m3', 'density'),
                'insul thk': ('conditions', 'insulation_mm', 'length'),
                'insul': ('conditions', 'insulation_mm', 'length'),
                'corrosion': ('conditions', 'corrosion_mm', 'length'),
                'cor': ('conditions', 'corrosion_mm', 'length'),
                'corr allow': ('conditions', 'corrosion_mm', 'length'),
                'phyd': ('conditions', 'hydrotest_pressure_mpa', 'pressure'),
                'sc': ('conditions', 'allowable_mpa', 'pressure'),
                'sy': ('conditions', 'yield_mpa', 'pressure'),
            }
            slot = re.fullmatch(r'(eh|sh|t|p|f)([1-9])', key)
            if key in scalar_fields:
                scope, field, dimension = scalar_fields[key]
                parsed = self.quantity(raw, dimension, line)
                if parsed:
                    value, number, unit, rest = parsed
                    self.store(scope, field, value, line, number, unit)
                    if rest:
                        self.unknown_line(line, f'{key}: {rest}')
            elif slot:
                field, dimension = {'eh': ('hot_elastic_modulus_mpa', 'pressure'),
                                    'sh': ('hot_allowable_mpa', 'pressure'),
                                    't': ('temperature_cases_c', 'temperature'),
                                    'p': ('pressure_cases_mpa', 'pressure'),
                                    'f': ('stress_range_reduction_factors', 'scalar')}[slot[1]]
                parsed = self.quantity(raw, dimension, line)
                if parsed:
                    value, number, unit, rest = parsed
                    self.case(field, int(slot[2]), value, line, number, unit)
                    if slot[1] in ('t', 'p') and slot[2] == '1':
                        self.store('conditions', 'temperature_c' if slot[1] == 't' else 'pressure_mpa',
                                   value, line, number, unit)
                    if rest:
                        self.unknown_line(line, f'{key}: {rest}')
            elif key in ('diam2', 'wall2') and self.card == 'REDUCER':
                field = 'second_diameter_mm' if key == 'diam2' else 'second_thickness_mm'
                parsed = self.quantity(raw, 'length', line)
                if parsed:
                    self.current[field] = parsed[0]
                    self.current['provenance'][field] = line.evidence(raw_value=parsed[1], raw_unit=parsed[2], state='explicit')
                    if parsed[3]:
                        self.unknown_line(line, parsed[3])
            else:
                self.unknown_line(line, f'{key}={raw}')

    def bend(self, text: str, line: _Line):
        remaining = text
        patterns = [
            (rf'Radius\s*=\s*({NUMBER})\s*([A-Za-z.]+)(?:\s*\((LONG|SHORT)\))?', 'bend_radius_mm'),
            (rf'Bend Angle\s*=\s*({NUMBER})', 'bend_angle_deg'),
        ]
        for pattern, field in patterns:
            regex = re.compile(pattern, re.I)
            for match in regex.finditer(remaining):
                try:
                    value = _converted(_float(match[1]), match[2], 'length') if field == 'bend_radius_mm' else _float(match[1])
                    self.current[field] = value
                    self.current['provenance'][field] = line.evidence(raw_value=match[1],
                        raw_unit=match[2] if field == 'bend_radius_mm' else 'deg', state='explicit')
                except ValueError as exc:
                    self.issue(str(exc), line, 'unsupported_bend_unit')
            remaining = regex.sub('', remaining)
        regex = re.compile(rf'Angle/Node\s*@\s*([1-3])\s*=\s*({NUMBER})\s+(\d+)', re.I)
        for match in regex.finditer(remaining):
            self.current.setdefault('bend_intermediate_nodes', []).append({
                'node': int(match[3]), 'angle_deg': _float(match[2]),
                'slot': int(match[1]), 'provenance': line.evidence(raw_unit='deg', state='explicit')})
        remaining = regex.sub('', remaining)
        if remaining.strip():
            self.unknown_line(line, remaining.strip())

    def rigid(self, text: str, line: _Line):
        self.current['kind'] = 'rigid'
        self.current['provenance']['kind'] = line.evidence(state='explicit')
        match = re.fullmatch(rf'RIGID\s+Weight\s*=\s*({NUMBER})\s*([A-Za-z.]+)\s*(?:Type\s*=\s*(.+))?', text, re.I)
        if not match:
            self.unknown_line(line)
            return
        try:
            # CAESAR SI报告的Weight单位为N，是力；标准重力换算只用于质量接口，不假设管内流体。
            weight = (_converted(_float(match[1]), match[2], 'force') / 9.80665 if _unit(match[2]) in ('n', 'n.', 'kn', 'kn.')
                      else _converted(_float(match[1]), match[2], 'mass'))
            if 'weight_kg' in self.current and abs(weight - self.current['weight_kg']) > 1e-6:
                self.issue('刚性件主卡与汇总重量冲突，不能覆盖。', line, 'conflicting_rigid_auxiliary')
            else:
                self.current['weight_kg'] = weight
        except ValueError as exc:
            self.issue(str(exc), line, 'unsupported_rigid_weight_unit')
        self.current['provenance'].setdefault('weight_kg', line.evidence(raw_value=match[1], raw_unit=match[2], state='explicit'))
        if not match[3]:
            return
        self.current['rigid_type_name'] = match[3].strip()
        native_type = RIGID_TYPES.get(match[3].strip().lower())
        if native_type is None:
            self.unknown_line(line, 'Type=' + match[3])
        else:
            if 'rigid_type' in self.current and self.current['rigid_type'] != native_type:
                self.issue('刚性件主卡与汇总图形类型冲突，不能覆盖。', line, 'conflicting_rigid_auxiliary')
            else:
                self.current['rigid_type'] = native_type
        self.current['provenance']['rigid_type'] = line.evidence(raw_value=match[3], state='mapped_native_type')

    def restraint(self, text: str, line: _Line):
        match = re.match(r'^Node\s+(\d+)\s+([+-]?[A-Za-z]+)\b(.*)$', text, re.I)
        if not match or match[2].upper() not in RESTRAINT_TYPES:
            self.unknown_line(line)
            return
        kind = match[2].upper()
        row = {'node': int(match[1]), 'type': 'GUIDE' if kind == 'GUI' else kind,
               'element_id': self.current['id'], 'source': 'document_input_listing',
               'assumed': False, 'provenance': {'node': line.evidence(state='explicit'),
                                               'type': line.evidence(raw_value=match[2], state='explicit')}}
        remaining = match[3]
        regex = re.compile(rf'\b(Kr|K|Gap|Mu|CNode)\s*=\s*({NUMBER})(?:\s*([A-Za-z][A-Za-z0-9./]*))?', re.I)
        for item in regex.finditer(remaining):
            key, raw, unit = item[1].lower(), item[2], item[3] or ''
            try:
                if key in ('k', 'kr'):
                    rotational = key == 'kr' or kind in ('RX', 'RY', 'RZ')
                    field = 'stiffness_nm_per_deg' if rotational else 'stiffness_n_per_mm'
                    value = _converted(_float(raw), unit, 'rotational_stiffness' if rotational else 'stiffness')
                elif key == 'gap':
                    field, value = 'gap_mm', _converted(_float(raw), unit, 'length')
                elif key == 'mu':
                    field, value = 'friction', _float(raw)
                    if unit:
                        raise ValueError('摩擦系数后出现无法解释的单位或文字。')
                else:
                    field, value = 'connecting_node', int(_float(raw))
                    if value != _float(raw) or unit:
                        raise ValueError('约束连接节点不是无单位整数。')
                row[field] = value
                row['provenance'][field] = line.evidence(raw_value=raw, raw_unit=unit, state='explicit')
            except ValueError as exc:
                self.issue(str(exc), line, 'unsupported_restraint_field')
        remaining = regex.sub('', remaining)
        if remaining.strip():
            self.unknown_line(line, remaining.strip())
        self.current['restraints'].append(row)

    def force(self, text: str, line: _Line):
        remaining = text
        if match := re.match(r'^Node\s+(\d+)\s*', text, re.I):
            self.force_node = {'node': int(match[1]), 'element_id': self.current['id'],
                               'cases': [], 'provenance': {'node': line.evidence(raw_value=match[1], state='explicit')},
                               'source': 'document_input_listing'}
            self.current['forces'].append(self.force_node)
            remaining = text[match.end():]
        if self.force_node is None:
            self.unknown_line(line)
            return
        matches = list(FORCE_LABEL.finditer(remaining))
        if not matches:
            self.unknown_line(line, remaining)
            return
        if remaining[:matches[0].start()].strip():
            self.unknown_line(line, remaining[:matches[0].start()].strip())
        for i, match in enumerate(matches):
            component, slot = match[1].lower(), int(match[2])
            part = remaining[match.end():matches[i + 1].start() if i + 1 < len(matches) else len(remaining)]
            parsed = self.quantity(part, 'force' if component.startswith('f') else 'moment', line)
            if not parsed:
                continue
            while len(self.force_node['cases']) < slot:
                self.force_node['cases'].append(None)
            if self.force_node['cases'][slot - 1] is None:
                self.force_node['cases'][slot - 1] = {key: 0.0 for key in ('fx_n', 'fy_n', 'fz_n', 'mx_nm', 'my_nm', 'mz_nm')}
            key = component + ('_n' if component.startswith('f') else '_nm')
            full = f'F{slot}.{key}'
            if full in self.force_node['provenance']:
                self.issue('同一节点同一F槽位的分量重复，不能静默覆盖。', line, 'duplicate_force_component')
            self.force_node['cases'][slot - 1][key] = parsed[0]
            self.force_node['provenance'][full] = line.evidence(raw_value=parsed[1], raw_unit=parsed[2], state='explicit')
            if parsed[3]:
                self.unknown_line(line, parsed[3])

    def uniform(self, text: str, line: _Line):
        """分布荷载按源分配字段继承，输出每个变化点的完整有效九槽卡。"""
        label = re.compile(r'\b([UG])([XYZ])([1-9])\s*=', re.I)
        matches = list(label.finditer(text))
        if not matches or text[:matches[0].start()].strip():
            self.unknown_line(line)
            return
        for index, match in enumerate(matches):
            slot, axis, gravity = int(match[3]), match[2].lower(), match[1].upper() == 'G'
            raw = text[match.end():matches[index + 1].start() if index + 1 < len(matches) else len(text)]
            if gravity:
                value = re.fullmatch(rf'\s*({NUMBER})\s*(?:g\s*\'?s?)?\s*', raw, re.I)
                if not value:
                    self.unknown_line(line, raw)
                    continue
                parsed = (_float(value[1]), value[1], "g's", '')
            else:
                parsed = self.quantity(raw, 'force_per_length', line)
                if parsed is None:
                    continue
            while len(self.uniform_cases) < slot:
                self.uniform_cases.append(None)
            current = self.uniform_cases[slot - 1]
            mode_key = f'U{slot}.g_factor'
            if current is not None and current['g_factor'] != gravity:
                # 两种物理单位不可继承混拼；切换模式须明确列全三轴。
                same_slot = [m for m in matches if int(m[3]) == slot]
                if {m[2].lower() for m in same_slot} != set('xyz') or len({m[1].upper() for m in same_slot}) != 1:
                    self.issue('分布荷载槽切换G/力每长度模式时必须明确给出三轴，不能继承不同量纲值。', line, 'ambiguous_uniform_mode')
                    continue
                current = None
            if current is None:
                current = {'x': 0., 'y': 0., 'z': 0., 'g_factor': gravity}
                self.uniform_cases[slot - 1] = current
                for component in 'xyz':
                    self.uniform_provenance[f'U{slot}.{component}'] = line.evidence(
                        raw_value=None, raw_unit=parsed[2], state='native_omitted_component_zero',
                        defined_on_element=self.current['id'])
            key = f'U{slot}.{axis}'
            if key in self.uniform_explicit:
                self.issue('同一单元同一分布荷载槽分量重复，不能覆盖。', line, 'duplicate_uniform_component')
            current[axis] = parsed[0]
            self.uniform_explicit.update((key, mode_key))
            self.uniform_provenance[key] = line.evidence(raw_value=parsed[1], raw_unit=parsed[2],
                                                        state='explicit', defined_on_element=self.current['id'])
            self.uniform_provenance[mode_key] = line.evidence(raw_value=match[1].upper(), state='explicit_unit_mode',
                                                             defined_on_element=self.current['id'])
            if parsed[3]:
                self.unknown_line(line, parsed[3])

    def expansion_joint(self, text: str, line: _Line):
        fields = {'axial k': ('axial_stiffness_n_per_mm', 'stiffness'),
                  'trans k': ('transverse_stiffness_n_per_mm', 'stiffness'),
                  'bending k': ('bending_stiffness_nm_per_deg', 'rotational_stiffness'),
                  'bend k': ('bending_stiffness_nm_per_deg', 'rotational_stiffness'),
                  'torsion k': ('torsional_stiffness_nm_per_deg', 'rotational_stiffness'),
                  'tors k': ('torsional_stiffness_nm_per_deg', 'rotational_stiffness'),
                  'eff dia': ('effective_diameter_mm', 'length')}
        labels = list(re.finditer(r'\b(Axial K|Trans K|Bending K|Bend K|Torsion K|Tors K|Eff Dia)\s*=', text, re.I))
        if not labels or text[:labels[0].start()].strip():
            self.unknown_line(line)
            return
        record = self.current.setdefault('expansion_joint', {})
        for index, label in enumerate(labels):
            field, dimension = fields[label[1].lower()]
            value = self.quantity(text[label.end():labels[index + 1].start() if index + 1 < len(labels) else len(text)], dimension, line)
            if value is None:
                continue
            if field in record:
                self.issue('同一膨胀节字段重复，不能静默覆盖。', line, 'duplicate_expansion_joint_field')
            record[field] = value[0]
            self.current['provenance']['expansion_joint.' + field] = line.evidence(raw_value=value[1], raw_unit=value[2], state='explicit')
            if value[3]:
                self.unknown_line(line, value[3])

    def sif(self, text: str, line: _Line):
        match = re.fullmatch(r'Node\s+(\d+)\s+(.+)', text, re.I)
        if not match:
            self.unknown_line(line)
            return
        name = match[2].strip()
        code = SIF_TYPES.get(name.lower())
        if code is None:
            self.unknown_line(line)
            return
        self.current['tees'].append({'node': int(match[1]), 'type': code, 'type_name': name,
            'element_id': self.current['id'], 'source': 'document_input_listing', 'assumed': False,
            'is_branch_tee': code in (1, 2, 3, 4, 5, 6, 14, 15, 16, 17),
            'provenance': {'node': line.evidence(state='explicit'),
                           'type': line.evidence(raw_value=name, state='mapped_native_type',
                                                 mapping_reference=SIF_TYPE_REFERENCE)}})

    def main(self) -> tuple[int, int]:
        starts = [i for i, line in enumerate(self.lines) if _clean(line).upper() == 'PIPE DATA']
        if not starts:
            raise ValueError('没有可识别的CAESAR PIPE DATA输入回显；不能从应力结果表或扫描图猜测模型。')
        if len(starts) != 1:
            raise ValueError('文档包含多套PIPE DATA，需明确拆分，不能把不同模型合并。')
        start = starts[0]
        end = len(self.lines)
        for i in range(start + 1, len(self.lines)):
            line = self.lines[i]
            text = _clean(line)
            if MAIN_END.match(text):
                end, self.finished = i, True
                break
            if _page_noise(text):
                continue
            if match := FROM_TO.match(text):
                self.start(line, match)
                continue
            if self.current is None:
                self.unknown_line(line)
                continue
            upper = text.upper()
            if upper in HEADERS:
                self.card = upper
                if upper == 'REDUCER':
                    self.current['kind'] = 'reducer'
                    self.current['provenance']['kind'] = line.evidence(state='explicit')
                elif upper == 'EXPANSION JOINT':
                    self.current['kind'] = 'expansion_joint'
                    self.current['provenance']['kind'] = line.evidence(state='explicit')
                continue
            if upper.startswith(('BEND AT ', 'DOUBLE FLANGED BEND AT ', 'SINGLE FLANGED BEND AT ')):
                self.card, self.current['kind'] = 'BEND', 'bend'
                match = re.fullmatch(r'(?:(DOUBLE|SINGLE)\s+FLANGED\s+)?BEND at ["\']?(TO|FROM)["\']? end', text, re.I)
                if not match or match[2].upper() != 'TO':
                    self.unknown_line(line)
                else:
                    self.current['bend_at'] = 'to'
                    self.current['provenance']['kind'] = line.evidence(state='explicit')
                    if match[1]:
                        self.current['bend_flange_count'] = 2 if match[1].upper() == 'DOUBLE' else 1
                        self.current['provenance']['bend_flange_count'] = line.evidence(raw_value=match[1], state='explicit_flanged_bend_header')
                continue
            if upper.startswith('RIGID'):
                self.card = 'RIGID'
                self.rigid(text, line)
                continue
            if self.card in ('FORCES & MOMENTS', 'FORCES AND MOMENTS'):
                self.force(text, line)
            elif self.card in ('UNIFORM LOAD', 'UNIFORM LOADS'):
                self.uniform(text, line)
            elif self.card == 'EXPANSION JOINT':
                self.expansion_joint(text, line)
            elif self.card == 'RESTRAINTS':
                self.restraint(text, line)
            elif self.card in ("SIF'S & TEE'S", 'SIFS & TEES'):
                self.sif(text, line)
            elif self.card == 'BEND':
                self.bend(text, line)
            elif upper.startswith('B31.'):
                match = re.match(r'^(B31\.\d+)\s*\((\d{4})\)\s*', text, re.I)
                if match:
                    self.store('conditions', 'code_name', match[1].upper(), line, match[1])
                    self.store('conditions', 'code_year', int(match[2]), line, match[2])
                    if match[1].upper() == 'B31.3':
                        self.store('conditions', 'code_id', 3, line, match[1], state_note='按本适配器B31.3编号映射，未验证规范版本等价。')
                    self.assignments(text[match.end():], line)
                else:
                    self.unknown_line(line)
            elif '=' in text:
                self.assignments(text, line)
            else:
                # 未知辅助卡的标题和内容均留下证据，而不是跳到下一单元。
                self.card = text
                self.unknown_line(line)
        self.finish_element()
        if not self.finished and self.info.get('selection_end_boundary'):
            self.finished = True
            self.review.append({'code': 'source_appendix_end_boundary',
                'message': '所选输入附录由完整原PDF下一页的新附录标题确认结束；没有采用下一附录参数。',
                'evidence': deepcopy(self.info['selection_end_boundary'])})
        if not self.finished:
            self.issue('主输入回显没有完整结束标记，可能被截断，拒绝建模。', code='incomplete_input_listing')
        if not self.elements:
            self.issue('PIPE DATA之后没有主单元。', code='no_elements')
        return start, end


def _configuration(lines: list[_Line]) -> dict:
    result = {'raw_entries': [], 'provenance': {}}
    section = None
    for line in lines:
        text = _clean(line)
        if text in ('SETUP FILE PARAMETERS', 'EXECUTION CONTROL PARAMETERS', 'INPUT UNITS USED...'):
            section = text
            continue
        if text == 'COORDINATE REPORT':
            section = None
        if section and not _page_noise(text):
            result['raw_entries'].append({'section': section, 'text': line.text, 'evidence': line.evidence()})
        ambient = re.match(rf'^(?:DEFAULT AMBIENT TEMPERATURE\s*=|Ambient Temperature\s*\.+)\s*({NUMBER})\s*(\S+)', text, re.I)
        if ambient:
            value = _converted(_float(ambient[1]), ambient[2], 'temperature')
            result['ambient_c'] = value
            result['provenance']['ambient_c'] = line.evidence(raw_value=ambient[1], raw_unit=ambient[2], state='explicit_configuration')
        mill = re.match(rf'^MIN WALL MILL TOLERANCE\s*=\s*({NUMBER})\s*$', text, re.I)
        if mill:
            result['mill_tolerance_percent'] = _float(mill[1])
            result['provenance']['mill_tolerance_percent'] = line.evidence(raw_value=mill[1], raw_unit='%', state='explicit_configuration')
        code = re.match(r'^DEFAULT CODE\s*=\s*(B31\.\d+)\s+(\d{4})\s*$', text, re.I)
        if code:
            result['code_name'], result['code_year'] = code[1], int(code[2])
            result['provenance']['code_name'] = line.evidence(raw_value=code[1], state='explicit_configuration')
            result['provenance']['code_year'] = line.evidence(raw_value=code[2], state='explicit_configuration')
        if text.startswith('Z AXIS UP='):
            result['z_axis_up'] = text.split('=', 1)[1].strip()
        if text.startswith('North Direction'):
            result['north_direction'] = text.split()[-1]
    return result


def _aggregate_unknown_cards(lines: list[_Line], parser: _Parser):
    """汇总回显不是新的主单元；但其中独有的未知辅助块也不得静默丢弃。"""
    known = {'MATERIAL CHANGES', 'ALLOWABLE STRESS CHANGES', 'BEND ELEMENTS', 'RIGIDS', 'REDUCERS',
             "SIF'S & TEE'S", 'SIFS & TEES', 'RESTRAINTS', 'FORCES AND MOMENTS', 'FORCES & MOMENTS'}
    known.update(('UNIFORM LOAD', 'UNIFORM LOADS'))
    pending = None
    reported = False
    saved_card = parser.card
    for line in lines:
        text = _clean(line)
        upper = text.upper()
        if upper.startswith(('INPUT UNITS USED', 'SETUP FILE PARAMETERS',
                             'EXECUTION CONTROL PARAMETERS', 'COORDINATE REPORT')):
            break
        if _page_noise(text) or upper.startswith('JOBNAME:'):
            continue
        if upper.rstrip(':') in known:
            pending, reported = None, False
        elif re.fullmatch(r'[A-Z][A-Z0-9 &/\'()_\-]{2,}:?', text):
            pending, reported = line, False
        elif pending is not None and upper not in ('NONE', 'NO DATA'):
            parser.card = _clean(pending)
            if not reported:
                parser.unknown_line(pending)
                reported = True
            parser.unknown_line(line)
    parser.card = saved_card


def _aggregate_rigids(lines: list[_Line], parser: _Parser):
    """主卡未列出的刚性图形类型仅由同端点汇总补证，不根据名称或重量推测。"""
    active, target = False, None
    saved = parser.current
    for line in lines:
        text = _clean(line)
        if text.upper() == 'RIGIDS':
            active, target = True, None
            continue
        if not active or _page_noise(text):
            continue
        pair = re.fullmatch(r'(\d+)\s+(\d+)', text)
        if pair:
            candidates = [e for e in parser.elements if (e['n1'], e['n2']) == (int(pair[1]), int(pair[2])) and e['kind'] == 'rigid']
            target = candidates[0] if len(candidates) == 1 else None
            if target is None:
                parser.issue('刚性汇总端点不能唯一关联主卡，不能补入Type。', line, 'unassociated_rigid_summary')
            continue
        if re.match(r'^Weight\s*=', text, re.I):
            if target is None:
                parser.issue('刚性汇总重量/Type缺少明确端点。', line, 'unassociated_rigid_summary')
            else:
                parser.current = target
                parser.rigid('RIGID ' + text, line)
            continue
        active, target = False, None
    parser.current = saved


def _coordinates(lines: list[_Line], parser: _Parser) -> list[dict]:
    start = next((i for i, line in enumerate(lines) if _clean(line) == 'COORDINATE REPORT'), None)
    if start is None:
        return []
    unit = None
    records = {}
    for line in lines[start + 1:]:
        text = _clean(line)
        # 坐标表可跨页，但进入位移/应力等新报表后必须结束，不能把输出数值充作坐标。
        if (re.match(r'^(?:DISPLACEMENTS?|RESTRAINT(?:S| SUMMARY)?|STRESS(?:ES| SUMMARY)?|NATURAL FREQUENCY|DYNAMIC)\s+REPORT', text, re.I)
                or re.match(r'^NODE\s+DX\b', text, re.I)
                or re.match(r'^CASE\s+\d+\s*\(', text, re.I)):
            break
        if _page_noise(text) or text.upper().startswith(('NODE ', 'JOBNAME:')):
            continue
        if match := re.search(r'\(\s*(in\.|in|mm\.?|ft\.?)\s*\)', text, re.I):
            unit = match[1]
            continue
        match = re.fullmatch(rf'(\d+)\s+({NUMBER})\s+({NUMBER})\s+({NUMBER})', text)
        if match:
            if unit is None:
                parser.issue('坐标表没有声明单位，不能猜测全局位置。', line, 'missing_coordinate_unit')
                continue
            node = int(match[1])
            xyz = [_converted(_float(match[i]), unit, 'length') for i in (2, 3, 4)]
            tolerances = [_rounding_mm(match[i], unit) for i in (2, 3, 4)]
            if node in records:
                if math.dist(records[node]['xyz_mm'], xyz) > max(tolerances) + 1e-6:
                    parser.issue('坐标表同一节点出现不一致位置。', line, 'conflicting_coordinates', node=node)
                records[node]['evidence'].append(line.evidence())
            else:
                records[node] = {'id': node, 'xyz_mm': xyz, 'rounding_tolerance_mm': tolerances,
                                 'provenance': line.evidence(raw_value=[match[i] for i in (2, 3, 4)], raw_unit=unit, state='explicit_coordinate_report'),
                                 'evidence': [line.evidence()]}
        elif text and not re.fullmatch(r'[/_\- ]+', text):
            parser.issue('坐标表出现无法解释的非空行，可能不完整。', line, 'unsupported_coordinate_row')
    endpoints = {e[key] for e in parser.elements for key in ('n1', 'n2')}
    missing = sorted(endpoints - records.keys())
    if missing:
        parser.issue('坐标表缺少主单元端点，不能把不完整位置当作完整几何。', code='incomplete_coordinate_report', nodes=missing)
    connecting_nodes = {r['connecting_node'] for e in parser.elements for r in e['restraints'] if r.get('connecting_node')}
    unused = sorted(records.keys() - endpoints - connecting_nodes)
    if unused:
        parser.issue('坐标表含主输入未连接的节点，主单元回显可能缺失，拒绝静默忽略。',
                     code='unreferenced_coordinate_nodes', nodes=unused)
    for element in parser.elements:
        if element['n1'] not in records or element['n2'] not in records:
            continue
        first, last = records[element['n1']], records[element['n2']]
        delta = [last['xyz_mm'][i] - first['xyz_mm'][i] for i in range(3)]
        difference = [delta[i] - element['printed_delta_mm'][i] for i in range(3)]
        tolerance = [element['printed_delta_tolerance_mm'][i] + first['rounding_tolerance_mm'][i] + last['rounding_tolerance_mm'][i] + 1e-6 for i in range(3)]
        if any(abs(difference[i]) > tolerance[i] for i in range(3)):
            parser.issue('节点坐标差与主输入增量超出打印舍入容差，拒绝自动修正。', code='coordinate_delta_mismatch',
                         element_id=element['id'], difference_mm=difference, allowed_tolerance_mm=tolerance)
            continue
        element['coordinate_rounding_difference_mm'] = difference
        for i, axis in enumerate('xyz'):
            field = 'd' + axis
            element[field] = delta[i]
            element['provenance'][field] = {'state': 'derived_from_coordinate_report',
                'from': deepcopy(first['provenance']), 'to': deepcopy(last['provenance']),
                'printed_delta_mm': element['printed_delta_mm'][i], 'rounding_difference_mm': difference[i]}
    return list(records.values())


def _load_cases(lines: list[_Line]) -> list[dict]:
    result, active = {}, False
    for line in lines:
        text = _clean(line)
        if text == 'LISTING OF STATIC LOAD CASES FOR THIS ANALYSIS':
            active = True
            continue
        if active and ('LOAD CASE REPORT' in text or 'STRESSES REPORT' in text or text == 'PIPE DATA'):
            active = False
        if active and (match := re.match(r'^([1-9]\d*)\s+\(([A-Za-z-]+)\)\s+(.+?)(?:\s+CAESAR II.*)?$', text)):
            number = int(match[1])
            result[number] = {'number': number, 'type': match[2].upper(), 'expression': match[3].strip(),
                              'provenance': line.evidence(state='explicit_load_case_listing')}
    # 荷载表的工况性质、EC和摩擦倍率属于输入选项，不能用结果表的CASE标题反推。
    current, report = None, False
    for line in lines:
        text = _clean(line)
        if re.search(r'CAESAR II\s+LOAD CASE REPORT', text, re.I):
            report = True
            continue
        if 'STRESSES REPORT' in text or text == 'PIPE DATA':
            report, current = False, None
        if not report or _page_noise(text) or text.startswith('DATE:'):
            continue
        if match := re.match(r'^CASE\s+(\d+)\s+\(([^)]+)\)\s+(.+)$', text):
            current = result.get(int(match[1]))
            continue
        if current is None:
            continue
        if ':' in text:
            key, value = (part.strip() for part in text.split(':', 1))
            current.setdefault('raw_options', {})[key] = value
            current.setdefault('option_provenance', {})[key] = line.evidence(raw_value=value, state='explicit_load_case_option')
        elif 'description' not in current:
            current['description'] = text
            current['description_provenance'] = line.evidence(state='explicit_load_case_description')
    return list(result.values())


def _validate(parser: _Parser, nodes: list[dict], configuration: dict, start: int):
    first_page = parser.lines[start].page
    if first_page is not None:
        blank = [page for page in parser.info.get('empty_pdf_pages', []) if page >= first_page]
        if blank:
            parser.issue('输入回显范围存在无文字PDF页；可能为扫描页，不得跳过。', code='scanned_or_empty_input_pages', pages=blank)
    seen = set()
    for element in parser.elements:
        pair = (element['n1'], element['n2'])
        if pair in seen or pair[::-1] in seen:
            parser.issue('主输入中出现重复端点单元，不能按重复表格处理。', code='duplicate_element', element_id=element['id'])
        seen.add(pair)
        for key in ('ambient_c', 'mill_tolerance_percent'):
            if key in configuration:
                element['conditions'][key] = configuration[key]
                element['provenance']['conditions.' + key] = deepcopy(configuration['provenance'][key])
        for key in ('temperature_c', 'pressure_mpa', 'material_id', 'elastic_modulus_mpa',
                    'poisson_ratio', 'pipe_density_kg_m3', 'fluid_density_kg_m3', 'allowable_mpa',
                    'yield_mpa', 'ambient_c', 'mill_tolerance_percent', 'insulation_mm',
                    'insulation_density_kg_m3', 'corrosion_mm'):
            if key not in element['conditions']:
                parser.missing.append({'element_id': element['id'], 'field': key,
                    'reason': '输入回显未给出可追溯值；解析器没有补入物理默认值。'})
        for key in {'bend': ('bend_radius_mm', 'bend_angle_deg'),
                    'rigid': ('weight_kg',),
                    'reducer': ('second_diameter_mm', 'second_thickness_mm')}.get(element['kind'], ()):
            if key not in element:
                parser.issue('非直管单元缺少必需的辅助参数。', code='incomplete_auxiliary_card', element_id=element['id'], field=key)
        if element['kind'] == 'bend':
            if element.get('bend_radius_mm', 0) <= 0 or not 0 < element.get('bend_angle_deg', 0) < 180:
                parser.issue('弯头半径或总角无效。', code='invalid_bend', element_id=element['id'])
        if element['kind'] == 'rigid' and element.get('weight_kg', 0) < 0:
            parser.issue('刚性件重量为负。', code='invalid_rigid_weight', element_id=element['id'])
        if element['kind'] == 'rigid' and 'rigid_type' not in element:
            parser.missing.append({'element_id': element['id'], 'field': 'rigid_type',
                'reason': '源未给刚性图形类型；保持源缺项，不能按名称猜Flange。writer如采用0未指定须独立披露。'})
        if element['kind'] == 'expansion_joint':
            joint = element.get('expansion_joint', {})
            for field in ('axial_stiffness_n_per_mm', 'effective_diameter_mm'):
                if joint.get(field, 0) <= 0:
                    parser.issue('有限长度膨胀节缺少明确的正轴向刚度或有效直径。', code='incomplete_expansion_joint', element_id=element['id'], field=field)
            if not any(joint.get(field, 0) > 0 for field in ('transverse_stiffness_n_per_mm', 'bending_stiffness_nm_per_deg')):
                parser.issue('有限长度膨胀节须有横向或弯曲刚度，不能猜测缺失弹性。', code='incomplete_expansion_joint', element_id=element['id'])
            if any(value < 0 for value in joint.values()):
                parser.issue('膨胀节刚度和有效直径不能为负。', code='invalid_expansion_joint', element_id=element['id'])
            for field in ('bending_stiffness_nm_per_deg', 'torsional_stiffness_nm_per_deg'):
                if field not in joint:
                    parser.missing.append({'element_id': element['id'], 'field': 'expansion_joint.' + field,
                        'reason': '源膨胀节未列该刚度；保持缺源，原生计算或目标版本默认值须由writer映射另行披露。'})
        if element['kind'] == 'reducer' and 'second_diameter_mm' in element and 'second_thickness_mm' in element:
            if not 0 < element['second_thickness_mm'] < element['second_diameter_mm'] / 2:
                parser.issue('异径管第二截面无效。', code='invalid_reducer', element_id=element['id'])
    # 即使没有全局坐标表，也检查增量闭环；各分量的零点仅用于数学一致性检查。
    graph = defaultdict(list)
    for element in parser.elements:
        delta = [element['d' + axis] for axis in 'xyz']
        graph[element['n1']].append((element['n2'], delta))
        graph[element['n2']].append((element['n1'], [-v for v in delta]))
    known = {}
    for root in graph:
        if root in known:
            continue
        known[root] = [0.0, 0.0, 0.0]
        queue = deque([root])
        while queue:
            current = queue.popleft()
            for target, delta in graph[current]:
                position = [known[current][i] + delta[i] for i in range(3)]
                if target in known:
                    if math.dist(known[target], position) > .5:
                        parser.issue('输入单元构成不闭合的几何环。', code='inconsistent_geometry_loop', node=target)
                else:
                    known[target] = position
                    queue.append(target)
    physical_nodes = set(graph)
    bend_nodes = []
    for element in parser.elements:
        bend_nodes.extend(row['node'] for row in element.get('bend_intermediate_nodes', []))
    seen_bend_nodes = set()
    force_nodes = set()
    for element in parser.elements:
        for row in element.get('bend_intermediate_nodes', []):
            if row['node'] in physical_nodes or row['node'] in seen_bend_nodes or not 0 <= row['angle_deg'] < element.get('bend_angle_deg', 0):
                parser.issue('弯头中间节点冲突或角度超出总角。', code='invalid_bend_intermediate_node', node=row['node'])
            seen_bend_nodes.add(row['node'])
        for row in element['forces']:
            if row['node'] in force_nodes:
                parser.issue('同一节点有多套独立力卡，当前入口不能静默相加或覆盖。', code='duplicate_force_node', node=row['node'])
            force_nodes.add(row['node'])
        for group in ('restraints', 'forces', 'tees'):
            for row in element[group]:
                if row['node'] not in physical_nodes | set(bend_nodes):
                    parser.issue('辅助卡节点未出现在主单元或显式弯头中间节点中。', code='unknown_auxiliary_node', node=row['node'])


def parse_document(path: str | Path, *, page_range: tuple[int, int] | list[int] | None = None) -> dict:
    """返回带原文证据的中立模型；ready_for_model=False 时调用者必须拒绝建模。

    只识别 CAESAR II PIPE DATA 输入回显；不解析普通等轴图，不执行文档文字，
    不创建任务，不调用求解器，不把已有结果当作新解，也不认定文档源于 E3D。
    """
    source = Path(path).expanduser().resolve(strict=True)
    if not source.is_file():
        raise ValueError('文档路径必须为常规文件。')
    lines, info = _read(source, page_range)
    evidence_lines = lines
    lines = _pdf_margin_controls(lines, info)
    lines = _join_unit_continuations(lines)
    parser = _Parser(lines, info)
    start, end = parser.main()
    _aggregate_rigids(lines[end:], parser)
    _aggregate_unknown_cards(lines[end:], parser)
    config = _configuration(lines[end:])
    nodes = _coordinates(lines[end:], parser)
    _validate(parser, nodes, config, start)
    if info.get('unreadable_pdf_margin_entries'):
        parser.review.append({'code': 'unmapped_pdf_margin_text',
            'message': 'PDF页边存在仅由C0控制字符和空白组成的字体乱码；已保留原始证据，未作为物理输入字段。',
            'evidence': deepcopy(info['unreadable_pdf_margin_entries'])})
    load_cases = _load_cases(lines[:start])
    if not load_cases:
        parser.review.append({'code': 'load_cases_not_in_document',
                              'message': '当前输入回显未含荷载组合表；不能自动补成W+T+P或新增热膨胀工况。'})
    versions = sorted({m[1] for line in lines if (m := re.search(r'CAESAR II.*?Ver\.([\d.]+)', line.text, re.I))})
    parser.review.append({'code': 'native_version_review', 'source_versions': versions,
        'message': '源材料库编号、规范年份、SIF计算及配置须对照目标版本；解析成功不表示求解等价。'})
    if config['raw_entries']:
        parser.review.append({'code': 'configuration_write_review',
            'message': '已保存完整配置回显；并非所有设置都能由现有writer写入，必须逐项核对原生回显。'})
    summary = [line for line in lines[:start] if 'Downstream Static' in _clean(line)]
    if summary:
        parser.review.append({'code': 'summary_is_not_element_override',
            'message': '前言下游温压仅保留为摘要证据，不覆盖逐单元输入卡；两者适用区域/工况需要核对。',
            'evidence': [line.evidence() for line in summary]})
    name = next((re.sub(r'^Job::\s*', '', _clean(line), flags=re.I) for line in lines if _clean(line).upper().startswith('JOB::')), source.stem)
    elements = parser.elements
    forces = [row for element in elements for row in element['forces']]
    for row in forces:
        for slot, vector in enumerate(row['cases'], 1):
            if vector is not None:
                context = next((record for key, record in row['provenance'].items() if key.startswith(f'F{slot}.')), row['provenance']['node'])
                for key in vector:
                    row['provenance'].setdefault(f'F{slot}.{key}', {
                        **{field: context[field] for field in ('page', 'line', 'document_line', 'text') if field in context},
                        'state': 'native_omitted_component_zero',
                        'raw_value': None,
                        'note': '已出现的力槽位中省略分量为零；未出现的整槽仍为None。'})
    return {**info, 'schema': SCHEMA, 'name': name, 'source_origin': 'document',
        'document_type': 'caesar_input_listing', 'e3d_origin_proven': False,
        'units': 'mm', 'axis_order': ['X', 'Y', 'Z'],
        'field_units': {'length': 'mm', 'temperature': 'C', 'pressure': 'MPa', 'density': 'kg/m3',
                        'mass': 'kg', 'force': 'N', 'moment': 'N.m', 'stiffness': 'N/mm'},
        'elements': elements, 'nodes': nodes,
        'geometry_mode': 'coordinate_report' if nodes else 'relative_deltas',
        'restraints': [row for element in elements for row in element['restraints']],
        'forces': forces, 'tees': [row for element in elements for row in element['tees']],
        'uniform_loads': [deepcopy(element['uniform_loads']) for element in elements if element.get('uniform_loads')],
        'load_cases': load_cases, 'configuration': config,
        'unknown_cards': parser.unknown, 'missing_fields': parser.missing,
        'blocking_issues': parser.blocking, 'review_issues': parser.review,
        'ready_for_model': not parser.blocking, 'ready_for_analysis': False,
        'analysis_complete': False,
        'statistics': {'core_elements': len(elements), 'coordinate_nodes': len(nodes),
                       'kinds': dict(Counter(element['kind'] for element in elements)),
                       'restraints': sum(len(element['restraints']) for element in elements),
                       'forces': len(forces), 'tees': sum(len(element['tees']) for element in elements)},
        'text_evidence': [{'page': line.page, 'line': line.line, 'document_line': line.document_line,
                           'text': line.text} for line in evidence_lines if line.document_line >= lines[start].document_line],
        'notes': ['截面、温压和材料按输入顺序作差量继承，刚性/弯头/异径/约束/节点力不继承。',
                  '完整坐标表优先于舍入的主输入增量；差异必须落在原文打印精度内。',
                  '省略的整组F槽位保持None；已出现F槽的未列分量按原生零分量语义记录。',
                  '没有补入安装温度、材料、摩擦或其他未给出的物理默认值。']}
