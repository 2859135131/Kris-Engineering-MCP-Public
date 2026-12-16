"""读写2019模型自己的XML显示设置；不更改应力单元、重量或原生二进制。"""

import hashlib
import json
from pathlib import Path
import xml.etree.ElementTree as ET

import adapter


def _read(path):
    if not path.is_file():
        return ET.Element('PlotProperties'), None
    data = path.read_bytes()
    if len(data) > 1024 * 1024 or b'<!DOCTYPE' in data.upper() or b'<!ENTITY' in data.upper():
        raise ValueError('显示XML超过1MiB或包含不允许的实体定义。')
    try:
        tree = ET.fromstring(data)
    except ET.ParseError as exc:
        raise ValueError('现有显示XML无效，未覆盖。') from exc
    if tree.tag != 'PlotProperties':
        raise ValueError('不是本机2019原生PlotProperties显示设置。')
    return tree, data


def inspect(job):
    folder = adapter.job_path(job)
    path = folder / 'MODEL.XML'
    if path.is_symlink() or not path.resolve().is_relative_to(folder):
        raise ValueError('显示XML不能指向当前修订之外。')
    tree, data = _read(path)
    settings = {n.get('name'): dict(n.attrib) for n in tree.findall('UserSettings')}
    return {'job': str(folder), 'xml': str(path), 'exists': data is not None,
            'xml_sha256': hashlib.sha256(data).hexdigest() if data is not None else None,
            'settings': settings, 'engineering_data_changed': False,
            'native_view_observed': False,
            'supported_graphics': {0:'未指定刚性段',1:'阀门',2:'单片法兰',3:'法兰对',4:'带法兰阀门'},
            'notes': ['这些是模型文件中的显示设置，不能冒充当前已打开窗口的实测状态。',
                      '垫片和通用仪表没有独立rigid_type图形；名称和源身份另外保留。',
                      '零重量构造状态与显示颜色分开记录，不通过假重量改变外观。']}


def configure(job, shaded_view=True, show_node_numbers=True, show_tees=True, show_flanges=True):
    """只更新已由本机生成XML证实的字段；打开中的窗口需重载模型后核对。"""
    values = {'shaded_view':shaded_view,'show_node_numbers':show_node_numbers,
              'show_tees':show_tees,'show_flanges':show_flanges}
    if any(type(value) is not bool for value in values.values()):
        raise ValueError('显示选项必须为布尔值。')
    if not shaded_view:
        raise ValueError('当前只写入本机已核对的Shaded Mode=10，其他模式尚未适配。')
    folder = adapter.job_path(job)
    path = folder / 'MODEL.XML'
    if path.is_symlink() or not path.resolve().is_relative_to(folder):
        raise ValueError('显示XML不能指向当前修订之外。')
    tree, before = _read(path)
    proof = folder / 'native-display.json'
    if proof.is_symlink() or not proof.resolve().is_relative_to(folder):
        raise ValueError('显示记录不能指向当前修订之外。')
    protected = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.iterdir()
                 if p.is_file() and p.suffix.lower() in ('.cii','.c2','._a')}
    if before is not None:
        backups = folder / 'diagnostics' / 'display-backups'
        if not backups.resolve().is_relative_to(folder):
            raise ValueError('显示设置备份不能指向当前修订之外。')
        backups.mkdir(parents=True, exist_ok=True)
        backup = backups / (hashlib.sha256(before).hexdigest() + '.xml')
        if not backup.exists():
            backup.write_bytes(before)
    def setting(name):
        matches = [n for n in tree.findall('UserSettings') if n.get('name') == name]
        if len(matches) > 1:
            raise ValueError('显示设置含重复节点，不能猜测生效位置。')
        return matches[0] if matches else ET.SubElement(tree, 'UserSettings', {'name':name})
    setting('RenderMode').attrib.update(Mode='10', RestorePrevious='yes')
    setting('SymbolDisplay').attrib.update(NodeNumbers='on' if show_node_numbers else 'off',
        Tees='on' if show_tees else 'off', Flanges='on' if show_flanges else 'off')
    temporary = path.with_name('MODEL.XML.mcp.tmp')
    if temporary.exists() or temporary.is_symlink():
        raise ValueError('存在尚未处理的显示XML临时文件，未覆盖。')
    temporary.write_bytes(ET.tostring(tree, encoding='utf-8', xml_declaration=True))
    temporary.replace(path)
    after = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.iterdir()
             if p.is_file() and p.suffix.lower() in ('.cii','.c2','._a')}
    if protected != after:
        raise RuntimeError('核对期间应力输入文件发生变化；显示设置不能作为该模型的有效核验。')
    result = {**inspect(str(folder)), 'requested': values, 'requires_model_reload': True,
              'engineering_files_sha256': protected, 'native_view_observed': False}
    proof.write_text(json.dumps(result, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    return result
