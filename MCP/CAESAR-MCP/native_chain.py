"""读取厂商生成的下一阶段程序名；绝不把C2CHAIN当作shell命令执行。"""

import hashlib
from pathlib import Path, PureWindowsPath


PROGRAMS = ('INCORE.EXE', 'OUTP01.EXE')


def read_next_program(job, install, expected, *, not_before_ns=None):
    """核对阶段身份与安装原件；OUTP01还需真正主程序提供启动上下文。"""
    if expected not in PROGRAMS:
        raise ValueError('只适配INCORE及OUTP01两个原生阶段。')
    folder = Path(job).resolve(strict=True)
    chain = folder / 'C2CHAIN'
    if chain.is_symlink() or not chain.is_file() or chain.resolve().parent != folder:
        raise ValueError('C2CHAIN必须是当前执行目录的普通文件。')
    before = chain.stat()
    if not 1 <= before.st_size <= 2048:
        raise ValueError('C2CHAIN为空或超过已适配长度。')
    raw = chain.read_bytes()
    after = chain.stat()
    if (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size):
        raise ValueError('C2CHAIN在读取过程中变化。')
    if not_before_ns is not None and before.st_mtime_ns < not_before_ns:
        raise ValueError('C2CHAIN早于本阶段启动，不能沿用旧执行链。')
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        # 厂商2019链文件使用本机ANSI编码；UTF16 CONTROLU是另一种文件。
        text = raw.decode('mbcs')
    text = text.strip()
    if not text or any(ord(c) < 32 for c in text):
        raise ValueError('执行链包含空字符、控制字符或多行，拒绝运行。')
    if text.startswith('"') and text.endswith('"'):
        text = text[1:-1]
    if '"' in text:
        raise ValueError('执行链不是单个无参数程序路径。')
    declared = PureWindowsPath(text)
    if not declared.is_absolute() or declared.name.upper() != expected:
        raise ValueError('下一阶段程序与已核实顺序不符，或包含未适配参数。')
    executable = Path(install).resolve(strict=True) / expected
    if executable.is_symlink() or not executable.is_file():
        raise ValueError('同一CAESAR安装中缺少原生阶段程序。')
    direct = expected == 'INCORE.EXE'
    return {'schema': 'caesar-native-chain/1', 'stage': expected,
            'source': str(chain), 'source_sha256': hashlib.sha256(raw).hexdigest(),
            'source_mtime_ns': before.st_mtime_ns, 'declared_path': text,
            'executable': str(executable), 'executable_sha256': hashlib.sha256(executable.read_bytes()).hexdigest(),
            'argv': [str(executable)] if direct else None, 'shell': False,
            'direct_execution_supported': direct, 'requires_caesar_parent_dispatcher': not direct,
            'note': ('仅取厂商链中的阶段身份并核实本安装原件，不执行任意路径或参数。'
                     + ('INCORE无参数入口已实测。' if direct else
                        'OUTP01需要正常CAESAR主程序提供启动上下文；链文件本身不足以构成可执行argv，不能无参启动。'))}
