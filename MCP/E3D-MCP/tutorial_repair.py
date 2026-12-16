"""练习8的受限修复配方：先预演、严格检查，再保存；不修改原样例或共享目录。"""

import hashlib
import json
from pathlib import Path

import e3d
import tutorial_exercise8 as tutorial

BOUNDARIES = '/MCP-EX8-BOUNDARIES'

# 这些取压、排凝及备用三通不在本次教程图示中。删除前逐个校验类型和所属层级。
REMOVALS = (
    ('250-B-5', 31, 'BRAN', '/MCP-EX8-250-B-5'),
    ('250-B-5', 35, 'BRAN', '/MCP-EX8-250-B-5'),
    ('250-B-5', 8, 'PTAP', '/MCP-EX8-250-B-5/E2'),
    ('250-B-5', 15, 'PIPCA', '/MCP-EX8-250-B-5/E16'),
    ('80-A-11', 8, 'TEE', '/MCP-EX8-80-A-11/E2'),
    ('50-B-9', 89, 'BRAN', '/MCP-EX8-50-B-9'),
    ('50-B-9', 92, 'BRAN', '/MCP-EX8-50-B-9'),
    ('50-B-9', 71, 'TEE', '/MCP-EX8-50-B-9/E64'),
    ('50-B-9', 9, 'TEE', '/MCP-EX8-50-B-9/E2'),
)

# 真实接管只读复制到独立的接口设备；所有回指均连接副本。
NOZZLE_INTERFACES = (
    ('250-B-5', 2, 'H', '/E1301/N2'),
    ('250-B-5', 2, 'T', '/C1101/N3'),
    ('250-B-5', 21, 'H', '/E1301/N3'),
    ('80-B-14', 2, 'H', '/D1201/N2'),
    ('100-C-12', 3, 'T', '/E1301/NS2'),
    ('100-B-1', 2, 'T', '/C1101/N6'),
    ('50-B-9', 2, 'H', '/P1501A/N2'),
    ('50-B-9', 2, 'T', '/C1101/N4'),
    ('50-B-9', 64, 'H', '/P1501B/N2'),
    ('100-B-1A', 2, 'H', '/P1502A/N2'),
    ('100-B-1B', 2, 'H', '/P1502B/N2'),
)


def source_snapshot():
    """读取原样例的坐标、目录与连接，供修复前后比较；不会保存。"""
    body = tutorial.read_commands().replace('/MCP-EX8-', '/').replace(
        "owner.name neq '/MCP-SANDBOX'", "owner.name neq '/ZONE-PIPING-AREA01'"
    )
    raw, log = e3d.run(body)
    data = tutorial.parse(raw, log)['models']
    for model in data:
        # 日志日期等不参与指纹，实际模型字段均保留。
        model['pipe'] = model['source']
    digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    return digest, str(log)


def commands():
    """固定对象清单，不接受外部 PML；任一步失败由临时会话整体丢弃。"""
    text = ''
    for source in tutorial.SOURCES + tutorial.DEPENDENCIES:
        pipe = '/MCP-EX8-' + source
        text += f"""{pipe}
if (!!CE.type neq 'PIPE' or !!CE.owner.name neq '{e3d.ZONE}' or !!CE.owner.owner.name neq '{e3d.SITE}' or !!CE.dbname neq '{e3d.DATABASE}') then
  return error 1 'Repair target is outside the expected sandbox'
endif
"""
    text += f"""!name = '{BOUNDARIES}'
!exists = true
!existing = !name.dbref()
handle (2,109)
  !exists = false
endhandle
if (!exists) then
  return error 1 'Exercise repair already exists; read the result instead of overwriting'
endif
"""
    for pipe, number, kind, owner in REMOVALS:
        text += f"""/MCP-EX8-{pipe}/E{number}
if (!!CE.type neq '{kind}' or !!CE.owner.name neq '{owner}') then
  return error 1 'Repair component type or owner differs from the reviewed recipe'
endif
"""
    for number in (13, 20):
        text += f"""/MCP-EX8-40-B-10/E{number}
if (!!CE.type neq 'REDU' or !!CE.owner.name neq '/MCP-EX8-40-B-10/E3' or !!CE.spref.name neq '/A3B/NCR:40_25') then
  return error 1 'Reducer differs from the reviewed recipe'
endif
"""
    for pipe, number, kind, _ in REMOVALS:
        text += f'/MCP-EX8-{pipe}/E{number}\nDELETE {kind}\n'
    for number in (13, 20):
        # NSB 的目录长度与原件相同；原点和端口位置均保持，连接由 SCM 改为 TUB。
        text += f'/MCP-EX8-40-B-10/E{number}\nSPREF /A3B/NS40X25\n'
    for pipe in ('100-B-1A', '100-B-1B'):
        text += f'/MCP-EX8-{pipe}/E32\nTCON OPEN\n'

    text += f"""{e3d.ZONE}
NEW EQUI {BOUNDARIES}
DESC |Exercise 8 boundary interface proxies; not analysis restraints|
"""
    for i, (pipe, number, side, source) in enumerate(NOZZLE_INTERFACES, 1):
        branch = f'/MCP-EX8-{pipe}/E{number}'
        nozzle = f'{BOUNDARIES}/N{i}'
        text += f"""{source}
if (!!CE.type neq 'NOZZ') then
  return error 1 'Expected original nozzle'
endif
VAR !p POS WRT /*
VAR !o ORI WRT /*
{BOUNDARIES}
NEW NOZZ {nozzle}
COPY {source}
POS $!p WRT /*
ORI $!o WRT /*
DESC |Interface copy of {source}; not original equipment or analysis restraint|
CREF {branch}
{branch}
{side}REF {nozzle}
"""
    for i, number, template, external in (
        (12, 2, '/C1101/N6', '/100-B-2/B1'),
        (13, 14, '/D1201/N2', '/100-B-2/B2'),
    ):
        # 组外管线只表示接口。采用匹配通径和连接类型的目录接管，不复制其整条管线。
        branch = f'/MCP-EX8-150-A-3/E{number}'
        nozzle = f'{BOUNDARIES}/N{i}'
        text += f"""{branch}
VAR !p HPOS WRT /*
VAR !d HDIR WRT /*
{BOUNDARIES}
NEW NOZZ {nozzle}
COPY {template}
POS $!p WRT /*
ORI P1 IS $!d
DESC |External branch interface {external}; not original equipment or analysis restraint|
CREF {branch}
{branch}
HREF {nozzle}
"""
    # 不修改检查参数，不过滤任何诊断代码。带数组的 CHECK 用于阻止错误模型保存。
    for pipe in tuple('/MCP-EX8-' + s for s in tutorial.SOURCES + tutorial.DEPENDENCIES) + (BOUNDARIES,):
        text += f"""CHECK {pipe} !bad !codes
if (!codes.size() gt 0) then
  CHECK {pipe}
  return error 1 'Native data consistency check failed; repair not saved'
endif
"""
    return text + tutorial.read_commands() + tutorial.boundary_read_commands()


def repair(dry_run=True):
    """返回完整修复前后记录；已修复对象拒绝重复覆盖。"""
    if not isinstance(dry_run, bool):
        raise e3d.E3DError('dry_run 必须是布尔值。')
    before = tutorial.read()
    if before.get('boundary_interfaces'):
        raise e3d.E3DError('修复接口已存在，请使用回读工具检查；本工具不会覆盖已修复模型。')
    fingerprint, original_log = source_snapshot()
    raw, log = e3d.run(commands(), save=not dry_run)
    after = tutorial.parse(raw, log) if dry_run else tutorial.read()
    if not all(m['datacon_passed'] for m in after['models']) or not after['boundary_datacon_passed']:
        raise e3d.E3DError(f'修复后的原生检查未全部通过，请查看 {log}')
    final_fingerprint, final_original_log = source_snapshot()
    if fingerprint != final_fingerprint:
        raise e3d.E3DError('原样例指纹发生变化，需要检查并发修改；不要继续重复修复。')
    report = {
        'status': 'repair_preview_not_saved' if dry_run else 'repaired_and_read_back',
        'dry_run': dry_run,
        'before': before,
        'after': after,
        'source_unchanged': True,
        'source_fingerprint': fingerprint,
        'source_logs': [original_log, final_original_log],
        'repair_log': str(log),
        'removed_objects': [f'/MCP-EX8-{p}/E{n}' for p, n, _, _ in REMOVALS],
        'catalogue_replacement': '/A3B/NCR:40_25 -> /A3B/NS40X25, two reducers',
        'boundary_policy': '11只原接管的独立副本、2只组外管线接口代理；不连接原设备，不定义应力约束。两条泵口排凝支管尾端改为开放边界。',
        'engineering_ready': False,
        'pdf_reproduction_verified': False,
    }
    path = Path(log).parent / 'repair-result.json'
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return report | {'report': str(path)}
