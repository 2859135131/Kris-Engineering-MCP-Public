"""从本机交换包统计显式元件，不启动 E3D 或推断采购材料。"""

from collections import Counter
from hashlib import sha256
from pathlib import Path

from idf_identity import REF, read_bundle


ROOT = Path(__file__).resolve().parent


def _field(record, key):
    value = record.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 256:
        raise ValueError(f'元件字段 {key} 必须是短文本。')
    value = value.strip()
    return None if value.lower() in ('', 'nulref', 'unset') else value


def summarize(bundle_path, pipe=None, offset=0, limit=50):
    exports = (ROOT / 'exports').resolve()
    source = Path(bundle_path).resolve(strict=True)
    if (not exports.is_relative_to(ROOT) or not source.is_relative_to(exports)
            or source.suffix.lower() not in ('.json', '.txt')):
        raise ValueError('仅接受本服务 exports 下的 JSON 或结构化 TXT 交换包。')
    if offset < 0 or not 1 <= limit <= 200:
        raise ValueError('offset 须非负，limit 须为 1–200。')
    bundle, raw = read_bundle(source)
    pipes, branches, references = set(), set(), set()
    groups, by_type = Counter(), Counter()
    missing_spec = 0
    for model in bundle['models']:
        if not isinstance(model, dict) or not isinstance(model.get('branches'), list):
            raise ValueError('管线缺少分支列表。')
        name = _field(model, 'pipe')
        if not name or not name.startswith('/') or name in pipes:
            raise ValueError('管号无效或重复。')
        pipes.add(name)
        for branch in model['branches']:
            if not isinstance(branch, dict) or not isinstance(branch.get('components'), list):
                raise ValueError('分支缺少元件列表。')
            branch_name = _field(branch, 'name')
            if not branch_name or not branch_name.startswith(name + '/') or branch_name in branches:
                raise ValueError('分支无效、跨管或重复。')
            branches.add(branch_name)
            for part in branch['components']:
                if not isinstance(part, dict):
                    raise ValueError('元件记录须为对象。')
                reference, kind = _field(part, 'ref'), _field(part, 'type')
                if not kind or not REF.fullmatch(reference or '') or reference in references:
                    raise ValueError('元件类型缺失或数据库引用无效、重复，不能可靠计数。')
                references.add(reference)
                if pipe is not None and name != pipe:
                    continue
                ports = part.get('side_ports', {})
                if not isinstance(ports, dict) or not all(isinstance(port, dict) for port in ports.values()):
                    raise ValueError('侧口记录无效。')
                bores = tuple((key, _field(port, 'ppbore')) for key, port in sorted(ports.items()))
                spec, item = _field(branch, 'pspec'), _field(part, 'spref')
                groups[(kind, spec, item, _field(part, 'abore'), _field(part, 'lbore'), bores)] += 1
                by_type[kind] += 1
                if not spec or not item:
                    missing_spec += 1
    if pipe is not None and pipe not in pipes:
        raise ValueError('没有匹配的完整管号。')
    page = []
    for key, count in list(groups.items())[offset:offset + limit]:
        kind, spec, item, arrive, leave, bores = key
        page.append({'type': kind, 'pspec': spec, 'spref': item, 'abore': arrive,
                     'lbore': leave, 'side_bores': dict(bores), 'quantity': count})
    return {'sha256': sha256(raw).hexdigest(), 'pipe': pipe, 'pipes': len(pipes) if pipe is None else 1,
            'components': sum(by_type.values()), 'by_type': dict(by_type),
            'missing_spec_or_item': missing_spec, 'group_count': len(groups), 'items': page,
            'next_offset': offset + limit if offset + limit < len(groups) else None,
            'scope': '仅统计显式元件。缺项保留为空，不含隐式直管长度，不推算重量，不能作为采购清单。'}
