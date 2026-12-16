"""归档真实原生输出与公开参考的比较，计算完成/数值一致/工程审签分别记录。"""
from datetime import datetime
from html import escape
import hashlib
import json
import os
from pathlib import Path

import adapter
import job_store
from compare_rkr_results import compare_results


def _save(path,value):
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')


def observed_run_evidence(path,comparison,attempt):
    """观察记录须绑定本次输入及新导出；新_P配旧OUT不能算本次求解结果。"""
    reasons=[]
    files={}
    # 旧观察记录可使用创建时已保存的任务上下文作身份锚，不能复制到新修订继续认证。
    identity = attempt.get('job')
    context_path = path/'task-context.json'
    if identity is None and context_path.is_file():
        try:
            identity = json.loads(context_path.read_text(encoding='utf-8')).get('job')
        except (OSError, ValueError):
            identity = None
    if identity is None or Path(identity).resolve() != path.resolve():
        reasons.append('求解观察记录缺少当前job身份，或属于其他任务/修订。')
    before=attempt.get('files_before',{})
    after=attempt.get('files_after_observed_export',{})
    try:
        started_ns=int(datetime.fromisoformat(attempt['started_at']).timestamp()*1e9)
    except (KeyError,TypeError,ValueError):
        started_ns=None
        reasons.append('缺少本次启动时间。')
    observed=attempt.get('observed_native_solver_finished') is True and attempt.get('observed_output_processor') is True
    if not observed:reasons.append('没有本次原生求解完成观察。')
    for name in ('model.cii','cards.json','MODEL._A','MODEL.NTXT','MODEL._J','MODEL._P','MODEL.OUT'):
        file=path/name
        if not file.is_file() or file.is_symlink():
            reasons.append(name+'不是当前修订的常规文件。')
            continue
        stat=file.stat()
        digest=hashlib.sha256(file.read_bytes()).hexdigest()
        files[name]={'sha256':digest,'bytes':stat.st_size,'mtime_ns':stat.st_mtime_ns}
        if not stat.st_size or after.get(name)!=files[name]:
            reasons.append(name+'与本次导出完成时的观察指纹不同或缺少指纹。')
        if name in ('model.cii','cards.json','MODEL._A','MODEL.NTXT') and before.get(name,{}).get('sha256')!=digest:
            reasons.append(name+'已在本次启动后变化或缺少启动前输入指纹。')
        if name in ('MODEL._P','MODEL.OUT'):
            if started_ns is None or stat.st_mtime_ns<started_ns or before.get(name,{}).get('sha256')==digest:
                reasons.append(name+'不是本次启动后新生成/导出的输出。')
    summary=comparison.get('summary',{})
    full_output=(summary.get('expected_cases',0)>0 and summary.get('matched_cases')==summary.get('expected_cases')
                 and comparison.get('status') in ('passed','failed'))
    if not full_output:reasons.append('原生输出的工况或字段不完整。')
    return {'verified':not reasons,'route':attempt.get('route'),'observed_native_finish':observed,
            'full_output':full_output,'reasons':reasons,'fingerprints':files,
            'note':'原生GUI实测和导出指纹；未声称无人值守CLI已验证。'}


def compare_job(job,reference_json,restraint_mode='strict'):
    path=adapter.job_path(job)
    comparison=compare_results([path/'MODEL.OUT'],reference_json,restraint_mode=restraint_mode)
    # 手动/界面求解观察记录不伪装成CLI exit_code。独立比较器默认不为求解过程背书。
    attempt=json.loads((path/'analysis-attempt.json').read_text(encoding='utf-8')) if (path/'analysis-attempt.json').is_file() else {}
    evidence=observed_run_evidence(path,comparison,attempt)
    comparison['native_run_verified']=evidence['verified']
    comparison['analysis_complete']=comparison['native_run_verified']
    comparison['ready_for_engineering_use']=False
    comparison['native_run_evidence']=evidence
    _save(path/'reference-comparison.json',comparison)
    task=job_store.identify_task(path)
    folder=Path(task['task_job'])/'report'/task['revision']/datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    folder.mkdir(parents=True)
    _save(folder/'reference-comparison.json',comparison)
    rows=[]
    for case in comparison.get('cases',[]):
        m=case['maxima']; ratio=m.get('ratio_percent',{}); stress=m.get('code_stress_mpa',{})
        rows.append([case['number'],' '.join(map(str,case['definition'])),ratio.get('reference'),ratio.get('native'),
                     stress.get('reference'),stress.get('native'),str(stress.get('reference_nodes')),str(stress.get('native_nodes'))])
    headers=['工况','定义','原报告最大比率%','本次最大比率%','原报告最大规范应力MPa','本次最大规范应力MPa','原报告应力节点','本次应力节点']
    def table(values):
        return '<table><thead><tr>'+''.join('<th>'+escape(x)+'</th>' for x in headers)+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+escape(str(x))+'</td>' for x in row)+'</tr>' for row in values)+'</tbody></table>'
    summary=comparison.get('summary',{})
    status='一致' if comparison['passed'] else '不一致' if comparison.get('status')=='failed' else '数据尚不完整'
    links={'原生完整输出':path/'MODEL.OUT','原生输入回显':path/'MODEL.NTXT','节点力核对':path/'native-force-check.json',
           '主卡回读核对':path/'native-basic-input-check.json','原生输入/规范核对':path/'native-document-check.json',
           '完整差异JSON':folder/'reference-comparison.json'}
    # 直接链接本修订有工程图的报告，不让重复比较形成报告间的长链接链。
    drawings=sorted((Path(task['task_job'])/'report'/task['revision']).glob('*/原生回读工程图.svg'))
    if drawings:links['模型工程图及全部输入条件']=drawings[-1].parent/'report.html'
    body=f'<h1>公开RKR案例：本次求解与原报告比较</h1><p>修订：{escape(path.name)}；时间：{datetime.now().astimezone().isoformat(timespec="seconds")}</p><p class="notice">结论：{status}。实际原生求解完成：{comparison["analysis_complete"]}。数值相符：{comparison["passed"]}。当前不能作为工程审签依据。</p>'
    body+=table(rows)
    body+=f'<p>逐项比较 {summary.get("comparisons",0)} 项，超出打印精度容差 {summary.get("mismatches",0)} 项；完整性阻断 {summary.get("blocking_issues",summary.get("issues",0))} 项；另有最大值节点等问题 {summary.get("issues",0)} 项。</p>'
    body+='<p>本机输出明确为CAESAR II 2019 / B31.3-2016；源报告为CAESAR II 13 / B31.3-2020。已观察到弯头与异径管SIF不同，位移及支反力也有差异。不能只因两份报告的最大应力比都小于100%就称复算正确。不得为了追平参考结果而无依据覆盖SIF。</p>'
    body+='<p>本次五工况只有W、P1和F1～F4，未加入T1，按源报告保留。它不代表已完成完整运行热工况、热位移或全部工程工况评估。</p>'
    body+='<ul>'+''.join('<li><a href="'+escape(os.path.relpath(p,folder).replace(os.sep,'/'))+'">'+escape(k)+'</a></li>' for k,p in links.items() if p.is_file())+'</ul>'
    body+='<h2>比较容差及未满足项目</h2><pre>'+escape(json.dumps({'tolerances':comparison.get('tolerances'),'issues':comparison.get('issues'),'warnings':comparison.get('warnings')},ensure_ascii=False,indent=2))+'</pre>'
    html='<meta charset="utf-8"><title>应力求解比较</title><style>body{font:16px system-ui;max-width:1300px;margin:32px auto;color:#172334}table{border-collapse:collapse;width:100%}td,th{border:1px solid #bbc8d3;padding:8px;text-align:right}th{background:#eaf0f5}.notice{background:#fff0d8;padding:18px}pre{white-space:pre-wrap}</style>'+body
    (folder/'report.html').write_text(html,encoding='utf-8')
    md='# 公开RKR应力求解比较\n\n结论：'+status+'。原生求解完成：'+str(comparison['analysis_complete'])+'。工程可用：否。\n\n'
    md+='| '+' | '.join(headers)+' |\n| '+' | '.join(['---']*len(headers))+' |\n'
    md+='\n'.join('| '+' | '.join(map(str,row))+' |' for row in rows)
    md+='\n\n完整原生输出、逐项差异与工程图见同目录report.html。规范版本和SIF存在差异，不能认定为同一算例已复现。\n'
    (folder/'检验报告.md').write_text(md,encoding='utf-8')
    result={'job':str(path),'report':str(folder/'report.html'),'status':comparison['status'],'analysis_complete':comparison['analysis_complete'],
            'reference_matches':comparison['passed'],'summary':summary,'maxima':rows,'ready_for_engineering_use':False}
    _save(path/'document-results.json',result)
    from report_rules import after_html_report
    after_html_report(path, folder/'report.html')
    job_store.record_report(path,str(folder/'report.html'))
    return result
