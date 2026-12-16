"""连接 AVEVA Everything3D 2.10，操作厂商提供的 APS 示例项目。"""

from __future__ import annotations

import math
import json
import os
import re
import subprocess
import time
from pathlib import Path
from tempfile import mkdtemp

import win32api
import win32con
import win32job
import win32process

ROOT = Path(__file__).resolve().parent
RUNS = ROOT / "runs"
INSTALL = Path(os.environ.get("E3D_MCP_INSTALL", r"C:\Program Files (x86)\AVEVA\Everything3D2.10"))
SITE = "/SITE-PIPING-AREA01"
ZONE = "/MCP-SANDBOX"
DATABASE = "PIPING/DESIGN-AREA01-A"
SPEC = "/A3B"
NUM = r"[+-]?\d+(?:\.\d+)?"
TIMEOUT_SECONDS = 45


class E3DError(RuntimeError):
    def __init__(self, message, *, work=None, log=None, timed_out=False):
        super().__init__(message)
        self.work = work
        self.log = log
        self.timed_out = timed_out


def pipe_name(name: str) -> str:
    name = name.upper()
    if not re.fullmatch(r"/?MCP-[A-Z0-9][A-Z0-9_-]{0,31}", name):
        raise E3DError("Use a unique name such as MCP-DEMO-001 (letters, digits, hyphen, underscore).")
    name = "/" + name.lstrip("/")
    if name == ZONE or name.endswith("-B1"):
        raise E3DError("Choose a different name; MCP-SANDBOX and the suffix -B1 are reserved.")
    return name


def route(start: list[float], end: list[float]) -> tuple[list[float], list[float], str, str, float]:
    if any(len(p) != 3 or any(not math.isfinite(v) or abs(v) > 1_000_000 for v in p) for p in (start, end)):
        raise E3DError("Supply [E, N, U] in millimetres for each endpoint (±1,000,000 mm).")
    start, end = ([round(v, 2) for v in p] for p in (start, end))
    changed = [(i, b - a) for i, (a, b) in enumerate(zip(start, end)) if a != b]
    if len(changed) != 1 or abs(changed[0][1]) < 100:
        raise E3DError("This prototype requires one straight axis-aligned segment at least 100 mm long.")
    axis, distance = changed[0]
    head, tail = (("E", "W"), ("N", "S"), ("U", "D"))[axis]
    if distance < 0:
        head, tail = tail, head
    return start, end, head, tail, abs(distance)


def position(values: list[float]) -> str:
    return " ".join(f"{axis} {value:.2f}mm" for axis, value in zip("ENU", values))


def read_commands(pipe: str) -> str:
    return f"""{pipe}
if (!!CE.type neq 'PIPE' or !!CE.owner.name neq '{ZONE}') then
  return error 1 'Pipe must belong to {ZONE}'
endif
$p MCP_PIPE_REF
Q REF
{pipe}-B1
if (!!CE.type neq 'BRAN' or !!CE.owner.name neq '{pipe}') then
  return error 1 'Unexpected branch owner or type'
endif
$p MCP_BRANCH_REF
Q REF
Q HPOS WRT /*
Q TPOS WRT /*
Q HDIR
Q TDIR
Q HBOR
Q TBOR
Q HSTU
Q PSPE
Q TULE
"""


def create_pipe_commands(pipe: str) -> str:
    return f"""{SITE}
if (!!CE.type neq 'SITE' or !!CE.dbname neq '{DATABASE}') then
  return error 1 'Unexpected APS site or database'
endif
!site = !!CE
!name = '{ZONE}'
!exists = true
!zone = !name.dbref()
handle (2,109)
  !exists = false
endhandle
if (not !exists) then
  NEW ZONE {ZONE}
  PURP PIPE
else
  {ZONE}
endif
if (!!CE.type neq 'ZONE' or !!CE.owner neq !site) then
  return error 1 'Sandbox is not owned by the expected site'
endif
!name = '{pipe}'
!exists = true
!existing = !name.dbref()
handle (2,109)
  !exists = false
endhandle
if (!exists) then
  return error 1 'Pipe name already exists; use read or choose a new name'
endif
!name = '{pipe}-B1'
!exists = true
!existing = !name.dbref()
handle (2,109)
  !exists = false
endhandle
if (!exists) then
  return error 1 'Branch name already exists; choose a new pipe name'
endif
NEW PIPE {pipe}
PSPE {SPEC}
"""


def create_branch_commands(branch: str, start: list[float], end: list[float], hdir: str, tdir: str, dn: int, tail_dn: int) -> str:
    return f"""NEW BRAN {branch}
PSPE {SPEC}
HPOS {position(start)} WRT /*
TPOS {position(end)} WRT /*
HDIR {hdir}
TDIR {tdir}
LHEA TRUE
LTAI TRUE
HBOR {dn}mm
TBOR {tail_dn}mm
HCON OPEN
TCON OPEN
SEL TUBE
"""


def create_commands(pipe: str, start: list[float], end: list[float], hdir: str, tdir: str, dn: int) -> str:
    return create_pipe_commands(pipe) + create_branch_commands(f"{pipe}-B1", start, end, hdir, tdir, dn, dn) + read_commands(pipe)


def minimum_straight_guard(pipe: str, minimum_mm: float | None) -> str:
    """在同一个保存事务内，检查原生隐式直管的端口间长度。"""
    if minimum_mm is None:
        return ""
    if not math.isfinite(minimum_mm) or not 0.01 <= minimum_mm <= 1_000_000:
        raise E3DError("min_straight_mm 必须在 0.01–1000000 mm 之间。")
    # BRAN 的 LTLEN 对应头端至第一个管件。其余管段由各管件的 LTLEN 给出。
    # 零长的配对端面（例如法兰与垫片）由原生 CHECK 验证连接，不计作直管段。
    return f"""VAR !mcpBranches COLL ALL BRAN FOR {pipe}
do !mcpBranchName values !mcpBranches
  !mcpBranch = !mcpBranchName.dbref()
  !mcpStarts = object ARRAY()
  !mcpStarts.append(!mcpBranch)
  do !mcpPart values !mcpBranch.mem
    !mcpStarts.append(!mcpPart)
  enddo
  do !mcpStart values !mcpStarts
    !mcpLength = !mcpStart.ltlen
    if (!mcpLength gt 0 and !mcpLength lt {minimum_mm:.8f}mm) then
      !mcpLabel = !mcpStart.fullname
      return error 1 |Minimum straight tube {minimum_mm:g}mm not met after $!mcpLabel (actual $!mcpLength). Changes not saved.|
    endif
  enddo
enddo
"""


def launch(work: Path, completion_check=None) -> None:
    exe = INSTALL / "mon.exe"
    init = INSTALL / "launch.init"
    if not (exe.is_file() and init.is_file()):
        raise E3DError("Everything3D 2.10 not found; set E3D_MCP_INSTALL to its install directory.")
    user = os.environ.get("E3D_APS_USER", "").strip()
    password = os.environ.get("E3D_APS_PASSWORD", "")
    if not user or not password:
        raise E3DError("Set E3D_APS_USER and E3D_APS_PASSWORD locally for the APS sample project.")
    args = [str(exe), "PROD", "E3D", "init", str(init), "TTY", "-project=APS",
            f"-user={user}", f"-pass={password}", "-mdb=/ALL", f"-macro={work / 'run.mac'}"]
    job = win32job.CreateJobObject(None, "")
    try:
        limits = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, limits)
        startup = win32process.STARTUPINFO()
        startup.dwFlags = win32con.STARTF_USESHOWWINDOW
        startup.wShowWindow = win32con.SW_HIDE
        process, thread, _, _ = win32process.CreateProcess(
            str(exe), subprocess.list2cmdline(args), None, None, False,
            win32con.CREATE_SUSPENDED, None, str(work), startup,
        )
        try:
            try:
                win32job.AssignProcessToJobObject(job, process)
            except BaseException:
                win32api.TerminateProcess(process, 1)
                raise
            win32process.ResumeThread(thread)
            deadline = time.monotonic() + TIMEOUT_SECONDS
            while win32job.QueryInformationJobObject(job, win32job.JobObjectBasicAccountingInformation)["ActiveProcesses"]:
                if completion_check is not None:
                    # ISODRAFT可能在原生绘图完成后仍保留子进程。只有宏已结束且
                    # 调用方确认PDF/IDF及原生Plotted证据完整，才清理本次受管会话。
                    completion_log = work / 'e3d.log'
                    if completion_log.is_file():
                        text = completion_log.read_text(encoding='utf-8-sig', errors='replace')
                        if 'MCP_MODEL_OK' in text.splitlines() and 'MCP_MODEL_ERROR' not in text.splitlines():
                            try:
                                ready = completion_check()
                            except (OSError, ValueError):
                                ready = False
                            if ready:
                                (work/'native-session.json').write_text(json.dumps({'native_outputs_verified': True, 'managed_session_cleanup': True}), encoding='utf-8')
                                return
                if time.monotonic() >= deadline:
                    raise E3DError(f"E3D session timed out. Check licence/login and inspect {work}. If this was a write, read the name before retrying.",
                                   work=work, log=work/'e3d.log', timed_out=True)
                time.sleep(0.10)
        finally:
            thread.Close()
            process.Close()
    finally:
        job.Close()


def run(body: str, *, save: bool = False, module: str = 'MODEL', completion_check=None) -> tuple[str, Path]:
    if module not in ('MODEL', 'ISODRAFT'):
        raise E3DError('此桥接只允许MODEL或ISODRAFT原生模块。')
    if module != 'MODEL' and save:
        raise E3DError('ISODRAFT出图会话不保存设计数据库。')
    if completion_check is not None and module != 'ISODRAFT':
        raise E3DError('仅ISODRAFT只读导出允许输出完成回调。')
    RUNS.mkdir(exist_ok=True)
    work = Path(mkdtemp(prefix="aps-", dir=RUNS))
    if not re.fullmatch(r"[A-Za-z]:\\[A-Za-z0-9_.\\-]+", str(work)):
        raise E3DError("Use a local project path containing only ASCII letters, digits, '.', '_' and '-', with no spaces.")
    log = work / "e3d.log"
    tail = "SAVEWORK\n$p MCP_SAVED\n" if save else ""
    (work / "model.mac").write_text("ONERROR RETURN\n" + body + tail + "$p MCP_MODEL_OK\n", encoding="ascii")
    (work / "run.mac").write_text(
        f"RUN {module}\nALP LOG /{log} OVER\n$m /{work / 'model.mac'}\n"
        "HANDLE ANY\nQ VAR !!ERROR\n$p MCP_MODEL_ERROR\nENDHANDLE\nALP LOG END\nQUIT FINISH\n", encoding="ascii",
    )
    launch(work, completion_check) if completion_check is not None else launch(work)
    if not log.is_file():
        raise E3DError(f"E3D did not enter MODEL. Check APS /ALL login and the licence. Run folder: {work}")
    raw = log.read_bytes()
    content = raw.decode("utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "mbcs", errors="replace")
    lines = content.splitlines()
    if "MCP_MODEL_ERROR" in lines or "MCP_MODEL_OK" not in lines or (save and "MCP_SAVED" not in lines):
        detail = next((line.strip() for line in lines if "TEXT <STRING>" in line), "No completion marker")
        raise E3DError(f"E3D operation failed: {detail}. Log: {log}")
    return "\n".join(lines), log


def read_field(content: str, pattern: str, log: Path) -> str:
    match = re.search(pattern, content, re.MULTILINE | re.IGNORECASE)
    if not match:
        raise E3DError(f"Missing readback field {pattern}; see {log}.")
    return match.group(1)


def read_position(content: str, label: str, log: Path) -> list[float]:
    raw = read_field(content, rf"^{label}[^\S\n]+([^\r\n]+)$", log)
    parts = re.findall(rf"\b([ENSWUD])\s+({NUM})\s*mm\b", raw, re.I)
    if len(parts) != 3 or {a.upper().translate(str.maketrans("WSD", "ENU")) for a, _ in parts} != set("ENU"):
        raise E3DError(f"Unrecognized E3D position {raw}; see {log}.")
    signed = {a.upper(): float(n) for a, n in parts}
    return [signed.get(a, -signed.get(b, 0.0)) for a, b in zip("ENU", "WSD")]


def report(pipe: str, content: str, log: Path) -> dict:
    def field(pattern: str) -> str:
        return read_field(content, pattern, log)

    return {
        "project": "APS", "zone": ZONE, "pipe": pipe, "branch": f"{pipe}-B1",
        "pipe_ref": field(r"^MCP_PIPE_REF\s+Ref\s+(=\d+/\d+)"),
        "branch_ref": field(r"^MCP_BRANCH_REF\s+Ref\s+(=\d+/\d+)"),
        "start_mm": read_position(content, "Hposition", log), "end_mm": read_position(content, "Tposition", log),
        "head_direction": field(r"^Hdirection\s+(\S+)"),
        "tail_direction": field(r"^Tdirection\s+(\S+)"),
        "head_bore_mm": float(field(rf"^Hbore\s+({NUM})\s*mm")),
        "tail_bore_mm": float(field(rf"^Tbore\s+({NUM})\s*mm")),
        "tube_length_mm": float(field(rf"^Tulength\s+({NUM})\s*mm")),
        "tube_spec_item": field(r"^Hstube\s+(\S+)"),
        "spec": field(r"^Pspec\s+(\S+)"),
        "log": str(log),
    }


def read(name: str) -> dict:
    pipe = pipe_name(name)
    return report(pipe, *run(read_commands(pipe))) | {"status": "persisted"}


def create(name: str, start_mm: list[float], end_mm: list[float], dn: int, dry_run: bool,
           min_straight_mm: float | None = None) -> dict:
    pipe = pipe_name(name)
    if isinstance(dn, bool) or not isinstance(dn, int) or not 1 <= dn <= 600:
        raise E3DError("公称通径必须是 1–600 范围内的整数；具体是否可用由 /A3B 目录选材验证。")
    start, end, hdir, tdir, length = route(start_mm, end_mm)
    body = create_commands(pipe, start, end, hdir, tdir, dn)
    # 在 SAVEWORK 保存前，确认 E3D 已选中真实管材，且原生计算的管长符合预期。
    body += f"""if (!!CE.hstu.badref() or abs(!!CE.tule - {length:.2f}) gt 0.1) then
  return error 1 'Selected catalogue tube or native tube length is invalid'
endif
{pipe}
CHECK CE
CHECK CE !mcpBad !mcpCodes
do !mcpCode values !mcpCodes
  if (!mcpCode.trim() neq '103') then
    return error 1 'E3D Data Consistency Check failed; changes not saved'
  endif
enddo
"""
    body += minimum_straight_guard(pipe, min_straight_mm)
    created = report(pipe, *run(body, save=not dry_run))
    result = created if dry_run else read(pipe)
    if (
        result["spec"].upper() != SPEC or not result["tube_spec_item"].upper().startswith(SPEC + "/")
        or result["head_bore_mm"] != dn or result["tail_bore_mm"] != dn
        or result["head_direction"] != hdir or result["tail_direction"] != tdir
        or math.dist(result["start_mm"], start) > 0.1 or math.dist(result["end_mm"], end) > 0.1
        or abs(result["tube_length_mm"] - length) > 0.1
    ):
        raise E3DError(f"E3D readback did not match the request; inspect {result['log']} before retrying.")
    return result | {"status": "preview_not_saved" if dry_run else "created_and_read_back", "creation_log": created["log"]}
