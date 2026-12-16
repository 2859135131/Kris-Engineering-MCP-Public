"""读取原生WRN诊断；消息编号末尾的E不是严重级别，零条消息也不是零错误凭据。"""

from collections import Counter
import re

MAX_REPORT_BYTES = 16 * 1024 * 1024
_HEADER = re.compile(r'^(?:错误和警告报告|错误与警告报告|ERRORS?\s+AND\s+WARNINGS?\s+REPORT)\s*$', re.I)
_SEVERITIES = {'ERROR': 'error', 'FATAL': 'error', 'FATAL ERROR': 'error',
               'WARNING': 'warning', 'WARN': 'warning', 'NOTE': 'note', 'NOTICE': 'note',
               '错误': 'error', '致命错误': 'error', '警告': 'warning', '注意': 'note', '提示': 'note'}
_PREFIX = r'(?:FATAL\s+ERROR|FATAL|ERROR|WARNING|WARN|NOTE|NOTICE|致命错误|错误|警告|注意|提示)'
_ROW = re.compile(r'^\s*(?P<severity>' + _PREFIX + r')\s+(?P<code>\d{1,5}[A-Z]?)\s+(?P<text>\S.*)$', re.I)
_MALFORMED_ROW = re.compile(r'^\s*' + _PREFIX + r'(?=\s|[:：]|\d|$)', re.I)
_TOTAL = re.compile(r'^\s*(ERRORS?|WARNINGS?|NOTES?|错误|警告|注意)\s*[:：=]\s*(\d+)\s*$', re.I)
_TOTAL_NAMES = {'ERROR': 'error', 'ERRORS': 'error', 'WARNING': 'warning', 'WARNINGS': 'warning',
                'NOTE': 'note', 'NOTES': 'note', '错误': 'error', '警告': 'warning', '注意': 'note'}
_ELEMENT = re.compile(r'(?:单元|ELEMENT)\s*(\d+)\s*(?:至|到|TO|THROUGH|[-–])\s*(\d+)', re.I)
_NODE = re.compile(r'(?:分支节点|节点|BRANCH\s+(?:POINT|NODE)|NODE)\s*[:：]?\s*(\d+)', re.I)
_ACTIONS = {
    '164E': '核对连续单元的许用应力定义是否一致、是否需要重复设置；不自动删除。',
    '24E': '核对该节点的三通/支接类型、连接管径及壁厚和SIF定义，不按警告文字直接改接头类型。',
    '172E': '在该异径管的异径辅助卡中核对Alpha与实际尺寸；默认值不能当作已确认设计数据。',
}


def _decode(raw):
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_REPORT_BYTES:
        raise ValueError('WRN报告必须非空且不超过16MiB。')
    encodings = ('utf-16',) if raw.startswith((b'\xff\xfe', b'\xfe\xff')) else ('utf-8-sig', 'gb18030', 'cp1252')
    for encoding in encodings:
        try:
            text = raw.decode(encoding, errors='strict')
        except UnicodeError:
            continue
        if '\x00' not in text and any(_HEADER.fullmatch(line.strip()) for line in text.splitlines()[:12]):
            return text, encoding
    raise ValueError('WRN编码或报告标题不属于已核实的中英文诊断格式。')


def parse_report(raw):
    """保留所有消息和未知行；仅完整显式总数与逐条消息一致时核实报告覆盖范围。"""
    text, encoding = _decode(raw)
    messages, unknown, totals, conflicts = [], [], {}, []
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or _HEADER.fullmatch(stripped):
            continue
        total = _TOTAL.fullmatch(line)
        if total:
            kind, count = _TOTAL_NAMES[total[1].upper()], int(total[2])
            if kind in totals:
                conflicts.append({'line': number, 'reason': '重复诊断总数'})
            totals[kind] = count
            continue
        match = _ROW.fullmatch(line)
        if match:
            messages.append({'severity': _SEVERITIES[' '.join(match['severity'].upper().split())], 'code': match['code'].upper(),
                             'text': match['text'], 'source_lines': [number, number]})
        elif (_MALFORMED_ROW.match(line) or re.match(r'^\s*\S+\s+\d{1,5}E\b', line)
              or totals or not messages):
            unknown.append({'line': number, 'text': line})
        else:
            messages[-1]['text'] += '\n' + line
            messages[-1]['source_lines'][1] = number
    for message in messages:
        element, node = _ELEMENT.search(message['text']), _NODE.search(message['text'])
        message['element'] = {'from_node': int(element[1]), 'to_node': int(element[2])} if element else None
        message['nodes'] = [int(node[1])] if node else []
        message['suggested_review'] = _ACTIONS.get(message['code'], '核对该条原生提示及其对应输入，不自动修改工程参数。')
    counts = Counter(row['severity'] for row in messages)
    counts = {kind: counts[kind] for kind in ('error', 'warning', 'note')}
    verified = set(totals) == set(counts) and totals == counts and not unknown and not conflicts
    return {'schema': 'caesar-native-check-report/1', 'encoding': encoding, 'messages': messages,
            'message_count': len(messages), 'reported_counts': counts, 'native_totals': totals,
            'totals_verified': verified, 'unparsed_lines': unknown, 'conflicts': conflicts,
            'report_coverage': 'explicit_totals_reconciled' if verified else 'not_verified',
            'note': 'reported_counts只计已读取消息；缺失总数、空报告或缺失文件不能证明零错误。'}
