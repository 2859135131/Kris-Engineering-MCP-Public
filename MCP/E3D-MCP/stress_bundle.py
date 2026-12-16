"""导出完整的应力交换包，保留工况、管件端口、参照与原始来源。"""

from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
from uuid import uuid4

import e3d
import model_report


def export(names=None, report_dir=None, read_live=True):
    """只读E3D或历史报告；写独立交换文件，不修改设计数据库。"""
    if not read_live and not report_dir:
        raise ValueError('read_live=false时必须提供历史报告目录。')
    models, conditions = [], {}
    source = None
    if report_dir:
        source = Path(report_dir).resolve(strict=True)
        for path in sorted(source.glob('*/模型回读.json')):
            model = json.loads(path.read_text(encoding='utf-8'))
            if names and model['pipe'] not in names and model['pipe'].lstrip('/') not in names:
                continue
            models.append(model)
            inputs = path.with_name('构造条件.json')
            conditions[model['pipe']] = json.loads(inputs.read_text(encoding='utf-8')) if inputs.exists() else {}
        if not models:
            raise ValueError('报告目录内没有匹配的管线回读。')
    elif names:
        models = [{'pipe': e3d.pipe_name(name)} for name in names]
    else:
        raise ValueError('请指定管线列表或历史报告目录。')
    if read_live:
        models = [model_report.read_model(m['pipe']) for m in models]
        known = {m['pipe'] for m in models}
        for m in models:
            for b in m['branches']:
                known.add(b['name'])
                known.update(c['name'] for c in b['components'])
        for model in models:
            targets = sorted({b.get(side, '') for b in model['branches'] for side in ('href', 'tref')}
                             - known - {'', 'Nulref'})
            attachments = []
            for target in targets:
                if not re.fullmatch(r'/[A-Za-z0-9_./:-]+', target):
                    continue
                raw, log = e3d.run(f'''{target}
Q TYPE
if (!!CE.type eq 'PIPCA') then
  Q NAME
  Q OWNER
  Q POS WRT /*
  Q BORE
  Q CREF
  Q DDIR WRT /*
endif
''')
                values = model_report.fields(raw)
                if values.get('type') == 'PIPCA':
                    attachments.append({'name': target, 'owner': values['owner'],
                                        'position_mm': e3d.read_position(raw, 'Position', log),
                                        'bore': values.get('bore'), 'cref': values.get('cref'),
                                        'direction': values.get('ddirection'), 'native_type': 'PIPCA',
                                        'source': str(log)})
            model['attachment_connections'] = attachments
    payload = {'schema': 'e3d-stress-bundle/1', 'name': '练习8' if all(m['pipe'].startswith('/MCP-EX8-') for m in models) else 'E3D管系',
               'units': 'mm', 'axis_order': ['E', 'N', 'U'], 'models': models,
               'model_conditions': conditions, 'source_report': str(source) if source else None,
               'read_live': read_live, 'exported_at': datetime.now().astimezone().isoformat(),
               'notes': ['工况为E3D原始属性，0压力须核对是否为占位值。',
                         '设备代理是几何接口，不能视为已确认应力约束。',
                         '缺失真实外径、重量、材料性能和支吊架时由下游按配置处理并报告。']}
    folder = e3d.ROOT / 'exports' / ('stress-' + datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + uuid4().hex[:8])
    folder.mkdir(parents=True)
    path = folder / 'e3d-stress-bundle.json'
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    txt = folder / 'e3d-stress-bundle.txt'
    txt.write_bytes(path.read_bytes())
    return {'bundle': str(path), 'bundle_txt': str(txt), 'schema': payload['schema'], 'pipes': len(models),
            'branches': sum(len(m['branches']) for m in models),
            'components': sum(len(b['components']) for m in models for b in m['branches']),
            'sha256': hashlib.sha256(path.read_bytes()).hexdigest(), 'read_live': read_live,
            'ready_for_stress_analysis': False}
