"""复杂管系的纯静态检验；不启动软件，不替代原生错误检查和应力求解。"""

from collections import Counter, defaultdict, deque
import math


def _check_model(model, conditions_by_branch, restraints):
    """将普通模型错误放入issues，返回可以直接归档的检验结果。"""
    checks, issues = [], []

    def issue(severity, source, detail):
        issues.append({'severity': severity, 'source': str(source), 'detail': detail})

    def checked(name, begin, detail):
        found = issues[begin:]
        status = 'fail' if any(i['severity'] == 'error' for i in found) else ('warn' if found else 'pass')
        checks.append({'name': name, 'status': status, 'detail': detail})

    def real(value):
        if isinstance(value, bool):
            return None
        try:
            result = float(value)
        except (ValueError, TypeError, OverflowError):
            return None
        return result if math.isfinite(result) else None

    def integer(value):
        result = real(value)
        return int(result) if result is not None and result == int(result) else None

    def items(value):
        return value if isinstance(value, list) else []

    if not isinstance(model, dict):
        issue('error', 'model', '模型必须为对象。')
        return {'checks': [{'name': '模型结构', 'status': 'fail', 'detail': '模型不是对象。'}],
                'issues': issues, 'summary': {'checks': 1, 'passed': 0, 'warned': 0, 'failed': 1,
                    'errors': 1, 'warnings': 0, 'static_valid': False, 'engineering_ready': False,
                    'native_solver_verified': False}}
    begin = len(issues)
    nodes = {}
    declared_ids = set()
    raw_nodes = items(model.get('nodes'))
    if not raw_nodes:
        issue('error', 'nodes', '模型没有节点列表。')
    for index, row in enumerate(raw_nodes):
        if not isinstance(row, dict):
            issue('error', f'node[{index}]', '节点记录必须为对象。'); continue
        number = integer(row.get('id'))
        if number is None or number <= 0 or number > 32000:
            issue('error', row.get('id'), '节点编号须为适配范围1..32000内的整数。'); continue
        if number in declared_ids:
            issue('error', number, '节点编号重复。'); continue
        declared_ids.add(number)
        point = row.get('xyz_mm')
        if not isinstance(point, (tuple,list)) or len(point) != 3:
            issue('error', number, '节点必须给出三个XYZ毫米坐标。'); continue
        point = [real(v) for v in point]
        if any(v is None for v in point):
            issue('error', number, '节点坐标不是有限数值。'); continue
        nodes[number] = point
    checked('节点唯一性与坐标', begin, f'{len(raw_nodes)}条记录，{len(nodes)}个有效且唯一的节点。')

    begin = len(issues)
    raw_elements = items(model.get('elements'))
    elements, identifiers, edges, adjacency, lengths = [], set(), {}, defaultdict(set), {}
    if not raw_elements:
        issue('error', 'elements', '模型没有单元列表。')
    for index, row in enumerate(raw_elements):
        if not isinstance(row, dict):
            issue('error', f'element[{index}]', '单元记录必须为对象。'); continue
        source = row.get('source', row.get('id',index))
        number = integer(row.get('id'))
        if number is None or number <= 0 or number in identifiers:
            issue('error', source, '单元编号为空、不是正整数或重复。')
        identifiers.add(number)
        n1,n2 = integer(row.get('n1')),integer(row.get('n2'))
        if n1 not in nodes or n2 not in nodes or n1 == n2:
            issue('error', source, '单元端点不存在、坐标无效或起终点相同。'); continue
        edge = tuple(sorted((n1,n2)))
        if edge in edges:
            issue('error', source, f'重复节点对单元（含反向重复），已存在于{edges[edge]}。')
        else:
            edges[edge] = source
        adjacency[n1].add(n2); adjacency[n2].add(n1)
        length = math.dist(nodes[n1],nodes[n2])
        if length <= 0.05:
            issue('error', source, f'单元长度{length:g}mm小于或等于0.05mm。')
        lengths[index] = length
        elements.append((index,row,n1,n2))
    checked('单元连接与重复边', begin, f'{len(raw_elements)}个单元，{len(edges)}个无向节点对；不把方向相反视为不同连接。')

    begin = len(issues)
    for index,e,n1,n2 in elements:
        supplied = [real(e.get(k)) for k in ('dx','dy','dz')]
        actual = [b-a for a,b in zip(nodes[n1],nodes[n2])]
        if any(v is None for v in supplied):
            issue('error', e.get('source',index), '单元增量缺失或不是有限数值。')
        elif math.dist(supplied,actual) > 0.05:
            issue('error', e.get('source',index), f'单元增量与端点坐标差不一致：填写{supplied}，坐标差{actual}。')
    checked('坐标与XYZ增量一致性', begin, '逐单元比较端点差与DX/DY/DZ，容差0.05mm。')

    begin = len(issues)
    conditions_by_branch = conditions_by_branch if isinstance(conditions_by_branch, dict) else {}
    for index,e,n1,n2 in elements:
        source = e.get('source',index)
        payload = conditions_by_branch.get(e.get('branch'),conditions_by_branch.get(e.get('pipe')))
        cards = payload.get('cards',payload) if isinstance(payload,dict) else None
        if not isinstance(cards,dict):
            issue('error', source, '单元没有对应分支/管线的条件，无法核验腐蚀和负壁厚公差。'); continue
        corrosion,mill = real(cards.get('corrosion_mm')),real(cards.get('mill_tolerance_percent'))
        if corrosion is None or corrosion < 0 or mill is None or not 0 <= mill < 100:
            issue('error', source, '腐蚀裕量或负壁厚公差无效，无法计算有效壁厚。'); continue
        fields = [('diameter_mm','thickness_mm','第一截面')]
        if e.get('kind') == 'reducer':
            fields.append(('second_diameter_mm','second_thickness_mm','异径第二截面'))
        for dkey,tkey,label in fields:
            diameter,thickness = real(e.get(dkey)),real(e.get(tkey))
            if diameter is None or thickness is None or diameter <= 0 or not 0 < thickness < diameter/2:
                issue('error', source, f'{label}外径或名义壁厚无效。'); continue
            effective = thickness*(1-mill/100)-corrosion
            if effective <= 0:
                issue('error', source, f'{label}扣除负公差和腐蚀后壁厚为{effective:g}mm，必须大于0。')
    checked('有效壁厚及异径双截面', begin, '检验名义壁厚×(1−负公差/100)−腐蚀裕量，异径段两端分别检验。')

    begin = len(issues)
    source_model = model.get('source_model') if isinstance(model.get('source_model'),dict) else {}
    expected_sources = []
    for pipe in items(source_model.get('pipes')):
        if isinstance(pipe,dict):
            for branch in items(pipe.get('branches')):
                if isinstance(branch,dict):
                    expected_sources += [c.get('name') for c in items(branch.get('components')) if isinstance(c,dict)]
    mapped = [m.get('source') for m in items(model.get('mapping')) if isinstance(m,dict) and m.get('operation')=='component_to_stress_model']
    if expected_sources:
        absent = sorted(str(s) for s in set(expected_sources)-set(mapped))
        extra = sorted(str(s) for s in set(mapped)-set(expected_sources))
        duplicates = [str(s) for s,count in Counter(mapped).items() if count>1]
        if absent: issue('error','mapping',f'以下上游管件没有映射：{absent}。')
        if extra: issue('error','mapping',f'以下管件映射不在上游回读中：{extra}。')
        if duplicates: issue('error','mapping',f'同一上游管件存在重复的主映射：{duplicates}。')
        if any(s is None for s in expected_sources): issue('error','mapping','上游有缺少名称的管件，无法追溯映射。')
    else:
        issue('warning','mapping','缺少上游管件原始列表，无法证明全部源管件均有映射。')
    checked('上游管件映射覆盖', begin, f'上游{len(expected_sources)}个管件，主映射{len(mapped)}条；零长封头/连接点也须保留映射。')

    begin = len(issues)
    restraint_list = items(restraints)
    supported = set()
    for index,r in enumerate(restraint_list):
        if not isinstance(r,dict) or integer(r.get('node')) not in nodes:
            issue('error', f'restraint[{index}]','约束节点不存在或约束记录无效。'); continue
        supported.add(integer(r['node']))
    groups,seen = [],set()
    for start in sorted(adjacency):
        if start in seen: continue
        group,queue = set([start]),deque([start]);seen.add(start)
        while queue:
            for other in adjacency[queue.popleft()]:
                if other not in seen:
                    seen.add(other);group.add(other);queue.append(other)
        groups.append(sorted(group))
        if not group.intersection(supported):
            issue('error', f'component:{len(groups)}', f'连通分量{sorted(group)}没有任何输入约束，可能出现刚体运动。')
    for isolated in sorted(set(nodes)-set(adjacency)):
        issue('warning', isolated,'节点未连接任何单元。')
    checked('每个连通分量的约束输入', begin, f'{len(groups)}个连通分量、{len(restraint_list)}项约束；仅核对有无约束，不证明约束充分或支吊架设计合格。')

    begin = len(issues)
    out = defaultdict(list)
    for index,e,n1,n2 in elements:
        out[(e.get('connectivity_scope', e.get('branch')),n1)].append((index,e,n1,n2))
    occupied = defaultdict(float)
    outgoing_attachments = {}
    attachment_option = model.get('native_geometry_options', {})
    attachment_percent = real(attachment_option.get('bend_length_attachment_percent')) if isinstance(attachment_option, dict) else None
    source_attachment = (isinstance(attachment_option, dict) and attachment_option.get('source') in ('document', 'target_default_2019')
                         and isinstance(attachment_option.get('evidence'), dict) and bool(attachment_option['evidence'])
                         and attachment_percent is not None and 0 <= attachment_percent <= 100)
    bend_count = 0
    for index,e,n1,n2 in elements:
        if e.get('kind') != 'bend': continue
        bend_count += 1
        source=e.get('source',index)
        radius,angle = real(e.get('bend_radius_mm')),real(e.get('bend_angle_deg'))
        if radius is None or radius <= 0 or angle is None or not 0 < angle < 180:
            issue('error',source,'弯头半径或角度无效，不能检验切线占用。');continue
        tangent = radius*math.tan(math.radians(angle/2))
        occupied[index] += tangent
        outgoing = out[(e.get('connectivity_scope', e.get('branch')),n2)]
        if len(outgoing) != 1:
            issue('error',source,f'弯头交点在同分支有{len(outgoing)}个出向单元，无法确定唯一后腿。');continue
        next_index,next_e,_,next_n2 = outgoing[0]
        occupied[next_index] += tangent
        if source_attachment:
            outgoing_attachments[next_index] = (radius * attachment_percent / 100, radius)
        a=[b-a for a,b in zip(nodes[n1],nodes[n2])]
        b=[b-a for a,b in zip(nodes[n2],nodes[next_n2])]
        if math.hypot(*a)>0 and math.hypot(*b)>0:
            cosine=sum(x*y for x,y in zip(a,b))/math.hypot(*a)/math.hypot(*b)
            actual_angle=math.degrees(math.acos(max(-1,min(1,cosine))))
            if abs(actual_angle-angle)>1:
                issue('warning',source,f'输入角度{angle:g}°与中心线转角{actual_angle:g}°相差大于1°，须核对。')
    for index,occupation in occupied.items():
        length=lengths.get(index,0)
        if occupation>length+0.05:
            e=raw_elements[index]
            allowance, radius = outgoing_attachments.get(index, (0, 0))
            # 仅孤立弯头出腿适用厂商附着规则；相邻弯头共用腿仍严格累计。
            if e.get('kind') != 'bend' and allowance > 0 and occupation-length <= allowance:
                issue('warning', e.get('source', index),
                      f'源弯后腿长{length:g}mm、切线{occupation:g}mm，相差{occupation-length:g}mm；'
                      f'在附着设置{attachment_percent:g}%×R{radius:g}={allowance:g}mm内（依据{attachment_option.get("source")}）。'
                      '保留源几何，CAESAR可能插入短单元，需核对原生CFG及检查。')
            else:
                issue('error',e.get('source',index),f'该腿弯头切线占用合计{occupation:g}mm超过单元长{length:g}mm；相邻弯头须合计两端切线。')
    checked('弯头半径、前后腿及相邻弯头占用',begin,f'{bend_count}个弯头，按R×tan(θ/2)分别占用两腿；共用腿累计比较，容差0.05mm。')

    begin=len(issues)
    missing=items(model.get('missing_fields'))
    missing_weights={str(m.get('source')) for m in missing if isinstance(m,dict) and m.get('missing') and m.get('field') in ('weight_kg','closure_weight_kg')}
    missing_weights.update(str(e.get('source')) for _,e,_,_ in elements if e.get('weight_assumed'))
    if missing_weights:
        issue('warning','component_weights',f'{len(missing_weights)}个源管件重量缺失或未确认，当前值是试算假设；零重刚性件可能同时漏计介质和保温重量。')
    checked('管件重量默认及待确认数量',begin,f'{len(missing_weights)}个缺失/未确认的源管件重量，不把显式0kg一概判为默认。')
    begin=len(issues)
    assumed_restraints=[r for r in restraint_list if isinstance(r,dict) and (r.get('assumed') or r.get('source')=='trial_default')]
    if assumed_restraints:
        issue('warning','restraints',f'{len(assumed_restraints)}项边界为试算假设；几何设备接口不代表真实固定，须补支吊架、接管刚度及允许荷载。')
    if any(isinstance(m,dict) and m.get('field')=='supports_and_nozzle_limits' and m.get('missing') for m in missing):
        issue('warning','supports_and_nozzle_limits','完整支吊架及设备接管边界尚未确认。')
    checked('边界默认及待确认数量',begin,f'{len(assumed_restraints)}/{len(restraint_list)}项约束标为假设；ANC输入也不证明所有支架充分。')

    errors=sum(i['severity']=='error' for i in issues)
    warnings=sum(i['severity']=='warning' for i in issues)
    return {'checks': checks,'issues':issues,'summary':{
        'checks':len(checks),'passed':sum(c['status']=='pass' for c in checks),
        'warned':sum(c['status']=='warn' for c in checks),'failed':sum(c['status']=='fail' for c in checks),
        'errors':errors,'warnings':warnings,'nodes':len(nodes),'elements':len(raw_elements),
        'connected_components':len(groups),'source_components':len(expected_sources),'mapped_components':len(mapped),
        'default_weight_sources':len(missing_weights),'assumed_restraints':len(assumed_restraints),
        'static_valid':errors==0,'engineering_ready':False,'native_solver_verified':False,
        'note':'纯静态检验，不替代CAESAR原生错误检查、求解及工程审签。'}}


def check_model(model, conditions_by_branch, restraints):
    """统一将常见数据结构错误变成检验问题，不让错误模型中断报告生成。"""
    try:
        return _check_model(model, conditions_by_branch, restraints)
    except (TypeError, ValueError, KeyError, AttributeError, OverflowError, ZeroDivisionError) as error:
        detail = f'模型或条件结构无效，静态检验未完成：{type(error).__name__}: {error}'
        return {'checks':[{'name':'模型数据结构','status':'fail','detail':detail}],
                'issues':[{'severity':'error','source':'model','detail':detail}],
                'summary':{'checks':1,'passed':0,'warned':0,'failed':1,'errors':1,'warnings':0,
                           'static_valid':False,'engineering_ready':False,'native_solver_verified':False}}
