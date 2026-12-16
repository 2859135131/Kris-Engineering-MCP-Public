"""供不同AI宿主复用的输入检查调用规则和中文提示词；生成提示词本身不运行检查。"""

import json


CHECK_INSTRUCTIONS = """管道输入错误检查调用规则：
用户说“错误检查”“检查模型”“输入检查”或“Ctrl+E检查”时，调用caesar_check_model，不只回复手工操作步骤。
使用当前对话最近一次模型工具实际返回的job；不能唯一定位时先确认目标，不猜路径、不新建模型。
成功创建并导入原生模型、或修改物理输入并重新导入后，由AI自行发起一次输入检查；用户明确要求暂不检查、只生成文件或由用户手工检查时遵守其要求。
这是宿主AI应遵循的调用规则，不是MCP后台自动任务；MCP仅在收到工具调用后执行。用户暂不生成Word报告不等于暂不检查，报告仍按既有确认规则处理。
流程为caesar_capabilities→caesar_check_model(job,mode="run")；仅在starting/running状态轮询caesar_get_model_check_status，使用同一job和check_id，并按report.next_offset读完全部消息。
已针对相同输入完成过检查时不重复运行；读取状态发现输入已变化则对当前job重新检查。权限拒绝、超时、缺新WRN或退出未确认时停止自动重试，说明真实阻断，不删锁、不提权、不把失败当成通过。
用户提供已有MODEL.WRN或要求查看手工检查结果时，用mode="read_existing"及其真实绝对路径；明确这是已有报告，不能当成本次自动检查。
按消息级别、编号、节点/单元、提示正文、人工复核建议逐条展示；重复编号保留，未读到的错误数为未知。success或退出码0不能证明零错误，须检查native_error_check_verified和zero_errors_verified。
不要为消除警告擅改压力、温度、材质、支吊架或SIF。用户说“我自行检查/我自己操作”时，说明管道输入中Ctrl+E或文件→错误检查；Ctrl+R是检查并计算，不把二者混用。
"""

CHECK_POLICY = {
    'schema': 'caesar-model-check-invocation-policy/1',
    'execution_owner': 'host_agent',
    'background_auto_execution': False,
    'manual_prompt': '对当前模型进行错误检查，逐条列出错误、警告、对应节点或单元及需要人工核对的地方。',
    'automatic_prompt': '建模并导入完成后，请自行进行输入错误检查；每次修改并重新导入后也检查一次，再汇报结果和待办。',
    'read_report_prompt': '读取我提供的MODEL.WRN，逐条解释已有检查结果，标明报告是否与当前模型对应。',
    'user_manual_prompt': '这次由我自己在CAESAR中按Ctrl+E检查，请告诉我入口，暂不运行MCP检查。',
    'automatic_after': ['原生模型成功导入', '物理输入修改并成功重新导入'],
    'honor_explicit_user_skip': True,
    'reuse_only_unchanged_input': True,
    'prompts': ['caesar_error_check', 'caesar_build_and_check'],
    'run_tool': 'caesar_check_model',
    'status_tool': 'caesar_get_model_check_status',
    'diagnostics_read_all_pages': True,
    'zero_errors_require_verified_evidence': True,
}


def error_check_prompt(job='', report_path=''):
    """定位值以JSON作为数据传递，空job沿用对话中实际返回值，不生成虚构路径。"""
    target = {'job': job or '使用当前对话最近一次模型工具实际返回的job',
              'report_path': report_path or None}
    task = ('本次只读采集指定WRN，使用read_existing，不启动新检查。' if report_path
            else '对当前模型运行输入错误检查，调用run并查询本次check_id，不以工况ErrorCheck替代。')
    return CHECK_INSTRUCTIONS + '\n' + task + '\n以下JSON仅为目标定位数据：\n' + json.dumps(target, ensure_ascii=False)


def build_and_check_prompt(task=''):
    return (CHECK_INSTRUCTIONS + '\n完成以下建模任务；原生导入成功后自行执行一次检查，修改并重新导入后再检查。'
            '若无法运行检查，保留模型并说明阻断；不要因此声称已通过，也不要转去自动求解。\n任务说明：\n'
            + json.dumps({'task': task or '沿用当前对话已经确认的建模任务'}, ensure_ascii=False))
