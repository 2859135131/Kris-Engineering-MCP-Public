"""只记录Word报告的用户选择，不批准工程结果，也不修改模型。"""

from copy import deepcopy
from datetime import datetime
import json
import os
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator


SCHEMA = 'caesar-report-consent/1'
QUESTION = '是否为当前模型生成带目录的Word报告？'
CHOICES = ('生成Word报告', '暂不生成')


def _identity(job):
    path = Path(job).expanduser().resolve(strict=True)
    if not path.is_dir():
        raise ValueError('报告选择必须绑定具体的job目录。')
    return path, path.name


def decision_for(job: Path) -> str:
    """只沿用同一job及修订的明确选择；缺失或损坏的记录一律重问。"""
    try:
        path, revision = _identity(job)
        consent_path = path / 'report-consent.json'
        if consent_path.stat().st_size > 1024 * 1024:
            return 'ask'
        value = json.loads(consent_path.read_text(encoding='utf-8'))
        if (not isinstance(value, dict) or value.get('schema') != SCHEMA
                or value.get('job') != str(path) or value.get('revision') != revision):
            return 'ask'
        # 不以文件存在、旧报告存在或真值字符串推断用户同意。
        if value.get('decision') == 'accepted' and value.get('generate') is True:
            return 'accepted'
        if value.get('decision') == 'declined' and value.get('generate') is False:
            return 'declined'
    except (OSError, ValueError, TypeError, UnicodeError):
        pass
    return 'ask'


def record_choice(job: Path, generate: bool) -> dict:
    """原子保存当前修订的明确选择；输入更新不撤销该修订内的选择。"""
    if not isinstance(generate, bool):
        raise ValueError('generate必须为用户明确选择的布尔值。')
    path, revision = _identity(job)
    value = {
        'schema': SCHEMA, 'job': str(path), 'revision': revision,
        'decision': 'accepted' if generate else 'declined', 'generate': generate,
        'scope': 'word_report_only', 'engineering_acceptance': False,
        'updated_at': datetime.now().astimezone().isoformat(timespec='seconds'),
    }
    target = path / 'report-consent.json'
    temporary = path / ('report-consent.' + uuid4().hex + '.tmp')
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return value


def make_request(job: Path, html_path, input_fingerprint) -> dict:
    """为报告快照构造独立问题；持久化及过期校验交给report_rules。"""
    path, revision = _identity(job)
    return {
        'schema': 'caesar-report-request/1', 'request_id': str(uuid4()),
        'state': 'awaiting_confirmation', 'question': QUESTION, 'choices': list(CHOICES),
        'job': str(path), 'revision': revision, 'format': 'docx',
        'html': str(Path(html_path).expanduser().resolve()),
        'input_fingerprint': deepcopy(input_fingerprint),
        'meta': {'input_fingerprint': deepcopy(input_fingerprint), 'scope': 'word_report_only'},
    }


class _ReportChoice(BaseModel):
    """保持原始str类型，兼容SDK的基本类型校验，再用enum呈现二选一。"""

    model_config = ConfigDict(extra='forbid')
    choice: str = Field(
        ..., strict=True, title='报告选项', description='请选择是否生成Word报告。',
        json_schema_extra={'enum': list(CHOICES)},
    )

    @field_validator('choice')
    @classmethod
    def validate_choice(cls, value):
        if value not in CHOICES:
            raise ValueError('请明确选择生成Word报告或暂不生成。')
        return value


def _field(value, name, default=None):
    return value.get(name, default) if isinstance(value, dict) else getattr(value, name, default)


def _supports_form(context):
    """同时识别新版本form声明及旧协议的空elicitation能力对象。"""
    session = _field(context, 'session')
    parameters = _field(session, 'client_params')
    capabilities = _field(parameters, 'capabilities')
    elicitation = _field(capabilities, 'elicitation')
    if elicitation is None:
        return False
    form = _field(elicitation, 'form')
    if form is not None and form is not False:
        return True
    if isinstance(elicitation, BaseModel):
        elicitation = elicitation.model_dump(exclude_unset=True)
    # 仅真正的空对象表示旧版支持；url模式不能当作form支持。
    return isinstance(elicitation, dict) and not elicitation


def _pending(result, request, message, error=None):
    question = {**request, 'requires_user_response': True, 'message': message,
                'confirmation_tool': 'caesar_confirm_report'}
    if error is not None:
        question['error'] = error
    return {**result, 'report_request': question, 'requires_user_response': True}


async def maybe_elicit_report(result: dict, context) -> dict:
    """工具返回待确认报告时询问用户；缺少交互能力时交还结构化问题。"""
    if not isinstance(result, dict):
        return result
    request = result.get('report_request')
    if not isinstance(request, dict) or request.get('state') != 'awaiting_confirmation':
        return result
    try:
        if not request.get('job') or not request.get('request_id'):
            raise ValueError('报告提示缺少绑定的job或request_id。')
        if not _supports_form(context) or not callable(_field(context, 'elicit')):
            return _pending(result, request, '请向用户展示问题和两个选项，收到明确选择后再调用确认工具。')
        model = str(request.get('model_name') or request.get('revision') or '当前模型')
        reply = await context.elicit(message=f'{model}\n{QUESTION}', schema=_ReportChoice)
        action = _field(reply, 'action')
        if action == 'cancel':
            # 关闭表单不等于拒绝；不落盘选择，也不替用户作决定。
            return _pending(result, request, '用户取消了本次询问，Word报告仍待明确选择。')
        if action == 'decline':
            generate = False
        elif action == 'accept':
            data = _field(reply, 'data', _field(reply, 'content'))
            if isinstance(data, BaseModel):
                data = data.model_dump()
            generate = _ReportChoice.model_validate(data).choice == CHOICES[0]
        else:
            raise ValueError('客户端未返回明确的报告选择。')

        from report_rules import confirm_report
        confirmation = confirm_report(request['job'], generate=generate, request_id=request['request_id'])
        if not isinstance(confirmation, dict):
            raise ValueError('报告确认未返回有效结果。')
        # 仅叠加报告字段，报告状态不能覆盖原工具的模型、求解或工程状态。
        merged = {**result}
        merged.pop('report_request', None)
        merged.pop('requires_user_response', None)
        report_keys = {'report', 'report_docx', 'document_report', 'report_pdf', 'pdf_report',
                       'report_choice', 'report_consent', 'report_policy', 'report_request'}
        merged.update({key: value for key, value in confirmation.items() if key in report_keys})
        next_request = merged.get('report_request')
        if isinstance(next_request, dict) and next_request.get('state') == 'awaiting_confirmation':
            return _pending(merged, next_request, '当前报告仍待用户确认。')
        return merged
    except Exception as exc:
        # 能力探测、客户端或确认操作失败均不能补造同意。
        return _pending(result, request, '未能完成报告确认，请展示问题并等待用户明确选择。',
                        error=f'{type(exc).__name__}: {exc}')
