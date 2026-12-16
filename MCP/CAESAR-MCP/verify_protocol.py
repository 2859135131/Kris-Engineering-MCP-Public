"""以真实 stdio 客户端验收独立 MCP；只生成输入版本，不启动原生程序或求解。"""

import asyncio
from datetime import datetime, timedelta
import hashlib
import json
import math
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent
EXPECTED_TOOLS = {
    'caesar_capabilities', 'caesar_read_e3d_txt', 'caesar_prepare_cards',
    'caesar_open_native_converter', 'caesar_import_model', 'caesar_prepare_analysis',
    'caesar_analyze_model', 'caesar_get_analysis_status', 'caesar_read_native_load_cases', 'caesar_export_native_results',
    'caesar_check_model', 'caesar_get_model_check_status',
    'caesar_inspect_job', 'caesar_create_model',
    'caesar_update_conditions', 'caesar_collect_results', 'caesar_read_document',
    'caesar_list_card_types', 'caesar_inspect_upstream', 'caesar_resolve_input_conditions',
    'caesar_configure_installer', 'caesar_prepare_network', 'caesar_update_network',
    'caesar_run_analysis', 'caesar_poll_analysis', 'caesar_collect_network_results', 'caesar_run_pipeline',
    'caesar_list_input_modules', 'caesar_read_input_modules', 'caesar_update_input_modules',
    'caesar_inspect_components', 'caesar_list_component_catalogs', 'caesar_find_component_candidates',
    'caesar_apply_component_catalog', 'caesar_inspect_display', 'caesar_configure_display',
    'caesar_inspect_document', 'caesar_create_from_document',
    'caesar_update_document_cards', 'caesar_verify_document_native', 'caesar_compare_reference_results',
    'caesar_report_policy', 'caesar_generate_report',
    'caesar_confirm_report', 'caesar_diagnose_todos', 'caesar_repair_document_todos',
}


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


async def verify():
    """验证真实协议交互、输入拒绝、条件版本及未分析状态。"""
    latest_path = ROOT / 'latest-demo.json'
    latest_raw = latest_path.read_bytes()
    previous_job = Path(json.loads(latest_raw)['job']).resolve(strict=True)
    previous_cards_path = previous_job / 'cards.json'
    previous_raw = previous_cards_path.read_bytes()
    previous = json.loads(previous_raw)
    source = ROOT / 'examples' / 'demo-dn80.txt'
    summary = {
        'verified_at': datetime.now().astimezone().isoformat(timespec='seconds'),
        'transport': 'stdio',
        'native_programs_launched': False,
        'previous_job': str(previous_job),
        'passed': [],
    }
    runs = ROOT / 'runs'
    runs.mkdir(exist_ok=True)
    params = StdioServerParameters(
        command=str(ROOT / '.venv' / 'Scripts' / 'python.exe'),
        args=[str(ROOT / 'server.py')], cwd=str(ROOT),
    )

    # 服务日志单独保存，终端只输出紧凑摘要，不输出手册原文。
    with (runs / 'protocol-server.log').open('a', encoding='utf-8') as error_log:
        async with stdio_client(params, errlog=error_log) as (reader, writer):
            async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=45)) as session:
                initialized = await session.initialize()
                require('caesar_check_model' in (initialized.instructions or ''), '初始化未提供输入检查调用规则')
                prompts = {item.name for item in (await session.list_prompts()).prompts}
                require({'caesar_error_check', 'caesar_build_and_check'}.issubset(prompts), '缺少输入检查提示词模板')
                prompt = await session.get_prompt('caesar_error_check', {'job': 'C:/example-job', 'report_path': 'C:/example-job/MODEL.WRN'})
                prompt_text = '\n'.join(message.content.text for message in prompt.messages if message.content.type == 'text')
                require('read_existing' in prompt_text and 'C:/example-job/MODEL.WRN' in prompt_text,
                        '已有报告提示词未携带目标或只读规则')

                async def call(name, arguments, expected_error_field=None):
                    result = await session.call_tool(name, arguments)
                    text = '\n'.join(c.text for c in result.content if c.type == 'text')
                    if expected_error_field:
                        require(result.isError, f'{name} 应拒绝错误条件')
                        require(expected_error_field in text, f'拒绝原因未指向 {expected_error_field}')
                        return None
                    require(not result.isError, f'{name} 调用失败：{text[:500]}')
                    data = result.structuredContent
                    return data if data is not None else json.loads(text)

                discovered = {t.name for t in (await session.list_tools()).tools}
                require(discovered == EXPECTED_TOOLS, f'工具列表不符：{sorted(discovered)}')
                summary['tool_count'] = len(discovered)
                summary['passed'].append(f'发现{len(discovered)}个独立MCP工具')

                capabilities = await call('caesar_capabilities', {})
                require(capabilities['independent_server'] is True, '服务未标识为独立服务')
                require(capabilities['transport'] == 'stdio', '服务通信方式不符')
                require(capabilities['model_error_check_invocation']['execution_owner'] == 'host_agent',
                        '未区分宿主AI调用与MCP后台执行')
                summary['caesar_version'] = capabilities['version']
                summary['passed'].append('读取本机能力')

                geometry = await call('caesar_read_e3d_txt', {'path': str(source)})
                require(geometry['units'] == 'mm', '演示TXT的单位不符')
                require(geometry['connected_components'] == 1, '演示TXT不连通')
                require(len(geometry['elements']) == 1, '演示TXT应有一个单元')
                require(geometry['sha256'] == sha256(source.read_bytes()), '源文件指纹不符')
                element = geometry['elements'][0]
                require(element['DIAM'] == 88.9 and element['THK'] == 4, 'DN80演示截面不符')
                require(element['DY'] == 2500, '演示直管长度不符')
                summary['passed'].append('读取E3D演示TXT及截面')

                manual = Path(capabilities['install']) / 'C2_Docu' / '1033' / 'c2UG.pdf'
                document = await call('caesar_read_document', {
                    'path': str(manual), 'start_page': 1, 'end_page': 1,
                })
                require(len(document['pages']) == 1 and document['pages'][0]['page'] == 1,
                        'PDF页码范围不符')
                character_count = len(document['pages'][0]['text'])
                require(document['text_available'] and character_count > 0, '手册首页未提取到文字')
                summary['pdf_first_page_characters'] = character_count
                summary['passed'].append('按页读取本地PDF，不输出全文')

                # 嵌套卡片必须在参数校验阶段拒绝缺项与未知字段，不应创建任务。
                before_jobs = {p.name for p in (ROOT / 'jobs').iterdir()}
                missing = dict(previous['cards'])
                missing.pop('pressure_mpa')
                await call('caesar_create_model', {
                    'source_txt': str(source), 'cards': missing,
                    'demo': True, 'import_native': False,
                }, expected_error_field='pressure_mpa')
                unknown = {**previous['cards'], 'unknown_engineering_field': 123}
                await call('caesar_create_model', {
                    'source_txt': str(source), 'cards': unknown,
                    'demo': True, 'import_native': False,
                }, expected_error_field='unknown_engineering_field')
                require(before_jobs == {p.name for p in (ROOT / 'jobs').iterdir()},
                        '被拒绝的条件仍生成了任务')
                summary['passed'].append('拒绝缺字段与未知字段，且未生成任务')

                # 显式关闭原生导入；以新任务验证修改条件和原模型保留。
                revision = await call('caesar_update_conditions', {
                    'job': str(previous_job), 'updates': {'pressure_mpa': 1.2},
                    'import_native': False,
                })
                new_job = Path(revision['job']).resolve(strict=True)
                require(new_job != previous_job, '更新条件覆盖了旧任务')
                require(previous_cards_path.read_bytes() == previous_raw, '旧卡片被修改')
                require(latest_path.read_bytes() == latest_raw, '最新演示任务指针被修改')
                updated = json.loads((new_job / 'cards.json').read_text(encoding='utf-8'))
                require(updated['cards'] == {**previous['cards'], 'pressure_mpa': 1.2},
                        '新版本包含非预期的条件变更')
                require(updated['sha256'] == previous['sha256'], '版本修改改变了几何来源指纹')
                require(revision['parent_job'] == str(previous_job), '父任务关系未保留')
                require((new_job / 'revision.json').is_file(), '缺少版本变更记录')

                # 独立读取CII首个单元记录，核对压力卡片中的英制实际值。
                lines = (new_job / 'model.cii').read_text(encoding='ascii').splitlines()
                start = lines.index('#$ ELEMENTS') + 1
                values = [float(value) for line in lines[start:start + 9] for value in line.split()]
                expected_psi = 1.2 * 1_000_000 / 6894.757293168
                require(len(values) == 53, 'CII单元实数卡片长度不符')
                require(math.isclose(values[18], expected_psi, rel_tol=0, abs_tol=0.0001),
                        '新CII的1.2MPa压力未正确换算成psi')
                require(not (new_job / 'native-import.json').exists(), '关闭原生导入后仍有导入记录')
                require(not (new_job / 'model.C2').exists(), '关闭原生导入后仍有原生模型')
                summary['new_job'] = str(new_job)
                summary['cii_pressure_psi'] = values[18]
                summary['previous_cards_sha256'] = sha256(previous_raw)
                summary['passed'].append('压力修改为1.2MPa并建立新版本，旧卡片未变')

                inspected = await call('caesar_inspect_job', {'job': str(new_job)})
                require(inspected['cards']['cards']['pressure_mpa'] == 1.2, '任务读取压力不符')
                require(inspected['input_generated'] is False, '未导入任务被标记为原生输入已生成')
                require(inspected['native_import'] is None, '未导入任务出现导入完成状态')
                summary['passed'].append('检查新任务文件与输入状态')

                collected = await call('caesar_collect_results', {'job': str(new_job)})
                require(collected['analysis'] is None, '未计算任务被标记为存在分析结果')
                require(collected['native_input_readback'] is None, '未计算任务出现原生回显')
                require(collected['ready_for_engineering_use'] is False, '未计算任务被标记为工程可用')
                require(not any((new_job / name).exists() for name in ('MODEL.NTXT', 'MODEL.OUT')),
                        '结果采集意外生成了原生分析文件')
                stored = json.loads((new_job / 'results.json').read_text(encoding='utf-8'))
                require(stored['analysis'] is None, '归档结果误标为计算完成')
                report = Path(collected['report'])
                require(report.is_file() and (report.parent / 'drawing.svg').is_file(), '缺少报告或工程图')
                summary['report'] = str(report)
                summary['passed'].append('未求解任务保持analysis=None并归档报告')

    summary['success'] = True
    output = runs / 'protocol-verification.json'
    output.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({
        'success': True, 'passed': len(summary['passed']), 'tool_count': summary['tool_count'],
        'pdf_first_page_characters': summary['pdf_first_page_characters'],
        'cii_pressure_psi': summary['cii_pressure_psi'], 'analysis': None,
        'native_programs_launched': False, 'verification': str(output),
    }, ensure_ascii=False))


if __name__ == '__main__':
    try:
        asyncio.run(verify())
    except Exception as exc:
        print(json.dumps({'success': False, 'error': str(exc)[:800]}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1) from exc
