"""利用本机 APS 参考模型复建教程练习8；明确记录源图差异和边界连接。"""

import re

import e3d

SOURCES = ('250-B-5','80-B-14','80-A-11','100-C-12','150-A-3','100-B-1','50-B-9','40-B-10')
DEPENDENCIES = ('100-B-1A','100-B-1B')


def commands():
    """原生 COPY 保留目录、坐标及管内连接，再显式映射跨管线的分支引用。"""
    # 源名称来自固定的教程白名单；所有修改都在新建的 MCP 对象中执行。
    text='!olds = object ARRAY()\n!news = object ARRAY()\n'
    for source in SOURCES+DEPENDENCIES:
        dest='/MCP-EX8-'+source
        text+=f"""/{source}
if (!!CE.type neq 'PIPE' or !!CE.owner.name neq '/ZONE-PIPING-AREA01' or !!CE.dbname neq '{e3d.DATABASE}') then
  return error 1 'Unexpected exercise reference pipe owner or database'
endif
"""+e3d.create_pipe_commands(dest)+f"""COPY /{source}
VAR !original COLL ALL FOR /{source}
VAR !copied COLL ALL FOR {dest}
if (!original.size() neq !copied.size()) then
  return error 1 'Source and copy have different hierarchy sizes'
endif
do !i indices !original
  !old = !original[!i].dbref()
  !new = !copied[!i].dbref()
  if (!old.type neq !new.type) then
    return error 1 'Source and copy hierarchy order differs'
  endif
  !olds.append(!old)
  !news.append(!new)
  !!CE = !new
  !n = !i.string()
  if (!new.type neq 'PIPE') then
    NAME {dest}/E$!n
  endif
enddo
"""
    # COPY 自动处理管内引用，跨管线的连接需要依据原引用逐项恢复。
    for attribute in ('HREF','TREF','CREF'):
        text+=f"""do !i indices !olds
  !old = !olds[!i]
  !new = !news[!i]
  !supported = true
  !connection = !old.{attribute.lower()}
  handle (2,201)
    !supported = false
  endhandle
  if (!supported) then
    if (not !connection.badref()) then
      do !j indices !olds
        if (!connection eq !olds[!j]) then
          !!CE = !new
          !mapped = !news[!j]
          {attribute} $!mapped
        endif
      enddo
    endif
  endif
enddo
"""
    return text + read_commands()


def read_commands():
    """只查询复建对象；与复制逻辑分开，避免回读时意外写库。"""
    text = '$p MCP_EX8_READBACK\n'
    for source in SOURCES+DEPENDENCIES:
        dest='/MCP-EX8-'+source
        text+=f"""{dest}
if (!!CE.type neq 'PIPE' or !!CE.owner.name neq '{e3d.ZONE}') then
  return error 1 'Unexpected exercise pipe owner or type'
endif
$p MCP_EX8_PIPE {source}
Q REF
Q PSPE
Q TEMP
VAR !branches COLL ALL BRAN FOR {dest}
!nb = !branches.size()
$p BRANCH_COUNT $!nb
VAR !all COLL ALL FOR {dest}
!nc = !all.size()
$p DESCENDANT_COUNT $!nc
do !r values !all
  !!CE = !r.dbref()
  $p MCP_EX8_ELEMENT
  Q NAME
  Q REF
  Q TYPE
enddo
do !r values !branches
  !!CE = !r.dbref()
  $p MCP_EX8_BRANCH
  Q NAME
  Q REF
  Q HPOS WRT /*
  Q TPOS WRT /*
  Q HDIR
  Q TDIR
  Q HREF
  Q TREF
  Q HBOR
  Q TBOR
  Q HCON
  Q TCON
  Q HSTU
  Q PSPE
  Q TEMP
  Q TULE
  !branch = !!CE
  do !part values !branch.mem
    !!CE = !part
    $p MCP_EX8_PART
    Q NAME
    Q REF
    Q TYPE
    Q SPREF
    Q POS WRT /*
  enddo
enddo
$p MCP_EX8_CHECK
CHECK {dest}
"""
    return text + '$p MCP_EX8_PIPES_END\n'


def boundary_read_commands():
    """接口代理为独立实体，查询其真实端口属性和原生检查。"""
    return f"""!name = '/MCP-EX8-BOUNDARIES'
!exists = true
!boundary = !name.dbref()
handle (2,109)
  !exists = false
endhandle
if (!exists) then
  !!CE = !boundary
  if (!!CE.type neq 'EQUI' or !!CE.owner.name neq '{e3d.ZONE}') then
    return error 1 'Boundary interface is outside the sandbox'
  endif
  VAR !nozzles COLL ALL NOZZ FOR CE
  do !n values !nozzles
    !!CE = !n.dbref()
    $p MCP_EX8_INTERFACE
    Q NAME
    Q CREF
    Q CATREF
    Q DESC
    Q P1 POS WRT /*
    Q P1 DIR WRT /*
    Q P1 BORE
    Q P1 CONN
  enddo
  $p MCP_EX8_INTERFACE_CHECK
  CHECK /MCP-EX8-BOUNDARIES
endif
"""


def build(dry_run=True):
    """复建八条练习管线及100-B-1的两条泵口依赖管；不改动源模型。"""
    if not isinstance(dry_run,bool):
        raise e3d.E3DError('dry_run 必须是布尔值。')
    raw,log=e3d.run(commands(),save=not dry_run)
    return parse(raw,log)|{'dry_run':dry_run,'status':'reference_preview_not_saved' if dry_run else 'reference_saved_with_diagnostics'}


def read():
    """在新会话中回读整组复建对象，不执行复制或保存。"""
    raw,log=e3d.run(read_commands()+boundary_read_commands())
    return parse(raw,log)|{'status':'persisted_readback'}


def parse(raw,log):
    pipe_raw, _, boundary_raw = raw.partition('\nMCP_EX8_PIPES_END\n')
    result=[]
    for block in pipe_raw.split('\nMCP_EX8_PIPE ')[1:]:
        source=block.splitlines()[0]
        header=block.split('\nMCP_EX8_BRANCH\n')[0]
        check=block.split('\nMCP_EX8_CHECK\n',1)[1]
        count=int(re.search(r'^BRANCH_COUNT (\d+)',header,re.M)[1])
        elements=[]
        for element in header.split('\nMCP_EX8_ELEMENT\n')[1:]:
            elements.append({m[1].lower():m[2].strip() for m in re.finditer(r'^(Name|Ref|Type)\s+(.+)$',element,re.M)})
        messages=[line.strip() for line in check.splitlines() if re.match(r'\s*(?:[A-Z]\d{3}|[AB]\s+\d+)',line)]
        branches=[]
        for branch in block.split('\nMCP_EX8_BRANCH\n')[1:]:
            fields=branch.split('\nMCP_EX8_PART\n',1)[0].split('\nMCP_EX8_CHECK\n',1)[0]
            values={m[1].lower():m[2].strip() for m in re.finditer(r'^(Name|Hposition|Tposition|Hdirection|Tdirection|Href|Tref|Hbore|Tbore|Hconnect|Tconnect|Pspec|Temperature)\s+(.+)$',fields,re.M|re.I)}
            branches.append(values)
        if len(branches)!=count:
            raise e3d.E3DError('分支回读数量与原生查询不一致。')
        parts=[]
        for part in block.split('\nMCP_EX8_PART\n')[1:]:
            values={}
            for m in re.finditer(r'^(Name|Type|Spref|Position|Ref)\s+(.+)$',part,re.M):
                # 当前组件之后可能还跟有分支输出，保留第一次出现的字段。
                values.setdefault(m[1].lower(),m[2].strip())
            parts.append(values)
        components=[part['type'] for part in parts]
        result.append({'source':'/'+source,'pipe':'/MCP-EX8-'+source,'branch_count':count,'component_count':len(components),'component_types':{k:components.count(k) for k in sorted(set(components))},'branches':branches,'components':parts,'elements':elements,'datacon_passed':'NO DATA INCONSISTENCIES' in check,'diagnostics':messages})
    if len(result)!=10:
        raise e3d.E3DError('复建后的管线数量与预期不符。')
    interfaces=[]
    for block in boundary_raw.split('\nMCP_EX8_INTERFACE\n')[1:]:
        fields=block.split('\nMCP_EX8_INTERFACE_CHECK\n',1)[0]
        interfaces.append({m[1].lower():m[2].strip() for m in re.finditer(r'^(Name|Cref|Catref|Description|Pposition|Pdirection|Ppbore|Ppconnect)\s+(.+)$',fields,re.M)})
    note='组内引用已映射；外部连接保留端口几何但尚未建立接口。'
    if interfaces:
        note='外部端点连接13只独立接口代理（11只原接管副本、2只组外管线代理）；没有连接原设备，也没有定义应力约束。'
    return {'exercise_pipes':list(SOURCES),'dependency_pipes':list(DEPENDENCIES),'models':result,'boundary_interfaces':interfaces,'boundary_datacon_passed':'NO DATA INCONSISTENCIES' in boundary_raw.split('MCP_EX8_INTERFACE_CHECK\n')[-1] if interfaces else False,'log':str(log),'source_mode':'APS reference copy with internal reference remapping','source_is_not_identical_to_pdf':True,'pdf_reproduction_verified':False,'engineering_ready':False,'boundary_note':note}
