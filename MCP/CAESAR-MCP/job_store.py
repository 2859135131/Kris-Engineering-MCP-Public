"""按任务保存多个内部修订，避免每次试算增加一个顶层job目录。"""

from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
from uuid import uuid4

SCHEMA = 'caesar-task/1'
REVISION = re.compile(r'r[0-9]{4,}')
WINDOWS_RESERVED = {'CON', 'PRN', 'AUX', 'NUL', *(f'COM{i}' for i in range(1, 10)), *(f'LPT{i}' for i in range(1, 10))}


def jobs_root(root):
    """仅宿主环境可指定绝对任务根；未配置时继续使用软件根下的jobs。"""
    configured = os.environ.get('CAESAR_JOBS_DIR')
    if configured is None:
        return (Path(root) / 'jobs').resolve()
    jobs = Path(configured)
    if not jobs.is_absolute():
        raise ValueError('CAESAR_JOBS_DIR必须为绝对目录路径。')
    return jobs.resolve()


def _write_json(path, value):
    """同目录原子替换元数据；不修改任何原生模型文件。"""
    temporary = path.with_name(path.name + '.' + uuid4().hex[:8] + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)


def _read_json(path):
    if path.stat().st_size > 1024 * 1024:
        raise ValueError('任务索引超过1MiB，拒绝读取。')
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError('任务索引不是有效的UTF-8 JSON。') from exc
    if not isinstance(value, dict):
        raise ValueError('任务索引必须是对象。')
    return value


def task_slug(name):
    """任务展示名可为中文；物理目录统一ASCII，兼容旧厂商程序。"""
    if not isinstance(name, str) or not name.strip() or name.strip() in ('.', '..'):
        raise ValueError('任务名必须是非空名称，不能是路径跳转。')
    value = name.strip()
    aliases = {'练习8': 'exercise8', 'dn80演示': 'dn80-demo'}
    if value.lower() in aliases:
        return aliases[value.lower()]
    if (value.isascii() and len(value) <= 100 and not re.search(r'[<>:"/\\|?*\x00-\x1f]', value)
            and not value.endswith(('.', ' ')) and value.split('.')[0].upper() not in WINDOWS_RESERVED):
        return value
    # 无损保存展示名到task.json，目录短hash避免中文路径及禁用字符替换碰撞。
    return 'task-' + hashlib.sha256(value.encode('utf-8')).hexdigest()[:12]


def allocate_revision(root, task_name, parent_job=None):
    """预留同一任务内的新版本；文件准备成功前不改变active指针。"""
    task_name = task_name.strip() if isinstance(task_name, str) else task_name
    jobs = jobs_root(root)
    task = jobs / task_slug(task_name)
    if not task.resolve().is_relative_to(jobs):
        raise ValueError('任务目录必须位于当前MCP的jobs内。')
    if (task / 'cards.json').exists():
        raise ValueError('任务名与旧版job目录冲突，请先归档旧版或使用明确的新任务名。')
    versions = task / 'revisions'
    if not versions.resolve().is_relative_to(task.resolve()):
        raise ValueError('修订目录不能指向任务之外。')
    versions.mkdir(parents=True, exist_ok=True)
    if (task / 'task.json').exists():
        existing = _read_json(task / 'task.json')
        if existing.get('schema') != SCHEMA or existing.get('task_name') != task_name:
            raise ValueError('任务名与已有任务目录冲突，不能混入另一任务。')
    else:
        _write_json(task / 'task.json', {'schema': SCHEMA, 'task_name': task_name,
                                       'created_at': datetime.now().astimezone().isoformat()})
    numbers = [int(path.name[1:]) for path in versions.iterdir() if path.is_dir() and REVISION.fullmatch(path.name)]
    number = max(numbers, default=0) + 1
    while True:
        revision = versions / f'r{number:04d}'
        try:
            revision.mkdir()
            break
        except FileExistsError:
            # mkdir提供跨进程的唯一版本号预留，不能覆盖另一调用刚写的版本。
            number += 1
    info = {'job': str(revision), 'task_job': str(task), 'task_name': task_name, 'revision': revision.name}
    _write_json(revision / 'task-context.json', {**info, 'schema': SCHEMA, 'parent_job': str(parent_job) if parent_job else None,
                                               'created_at': datetime.now().astimezone().isoformat()})
    return info


def identify_task(revision_path):
    """识别新布局的具体版本；旧时间戳目录返回None，继续按旧逻辑读取。"""
    revision = Path(revision_path).resolve()
    if revision.parent.name != 'revisions' or not REVISION.fullmatch(revision.name):
        return None
    task = revision.parent.parent
    metadata = _read_json(task / 'task.json') if (task / 'task.json').is_file() else {}
    return {'job': str(revision), 'task_job': str(task),
            'task_name': metadata.get('task_name', task.name), 'revision': revision.name}


def activate_revision(revision_path, report=None):
    """指向已准备的内部修订；迁移旧job后也可调用此函数建立稳定任务入口。"""
    revision = Path(revision_path).resolve(strict=True)
    info = identify_task(revision)
    if info is None or not (revision / 'cards.json').is_file():
        raise ValueError('当前版本必须为任务revisions内且含cards.json的r0001式目录。')
    task = Path(info['task_job'])
    if not (task / 'task.json').exists():
        _write_json(task / 'task.json', {'schema': SCHEMA, 'task_name': info['task_name'],
                                       'created_at': datetime.now().astimezone().isoformat()})
    active = {**info, 'schema': SCHEMA, 'revision_path': revision.relative_to(task).as_posix(),
              'updated_at': datetime.now().astimezone().isoformat()}
    if report:
        active['report'] = str(report)
    _write_json(task / 'active.json', active)
    return active


def record_report(revision_path, report):
    """刷新当前版本的报告入口，查看历史版本不会切换任务当前模型。"""
    info = identify_task(revision_path)
    if info is None:
        return False
    path = Path(info['task_job']) / 'active.json'
    if not path.is_file():
        return False
    active = _read_json(path)
    if active.get('revision_path') != f'revisions/{info["revision"]}':
        return False
    active['report'] = str(report)
    active['updated_at'] = datetime.now().astimezone().isoformat()
    _write_json(path, active)
    return True


def resolve_job(root, value):
    """接收稳定任务根、具体修订及旧job路径，并限制在当前jobs目录内。"""
    jobs = jobs_root(root)
    supplied = Path(value)
    if not supplied.is_absolute():
        relative = Path(*supplied.parts[1:]) if supplied.parts and supplied.parts[0].lower() == 'jobs' else supplied
        supplied = jobs / relative
        if len(relative.parts) == 1 and not supplied.exists():
            # 用户可继续用“练习8”作为任务名称，物理目录仍为ASCII。
            supplied = jobs / task_slug(relative.name)
    path = supplied.resolve(strict=True)
    if not path.is_relative_to(jobs) or not path.is_dir():
        raise ValueError('请提供当前MCP jobs内的任务或修订目录。')
    if not (path / 'cards.json').is_file():
        active_path = path / 'active.json'
        if not active_path.is_file():
            raise ValueError('任务尚无active.json，或该目录不是MCP生成的job。')
        active = _read_json(active_path)
        relative = Path(active.get('revision_path', ''))
        if active.get('schema') != SCHEMA or relative.is_absolute() or len(relative.parts) != 2 or relative.parts[0] != 'revisions' or not REVISION.fullmatch(relative.parts[1]):
            raise ValueError('任务active.json中的修订路径无效。')
        selected = (path / relative).resolve(strict=True)
        if not selected.is_relative_to(path) or not selected.is_relative_to(jobs):
            raise ValueError('任务当前版本不能指向任务之外。')
        path = selected
    if not (path / 'cards.json').is_file():
        raise ValueError('请提供MCP生成且包含cards.json的版本路径。')
    return path
