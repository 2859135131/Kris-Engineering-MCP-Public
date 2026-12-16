"""执行选项到厂商MISCEL_1字段；保留不能等同映射的源标志。"""
import math
import re

# 字段顺序来自本机2019官方帮助1714，不根据PDF显示顺序猜测。
ROWS = (
    ('print_rigid_forces', 'print_properties', 'bourdon_option', 'branch_prompts', 'thermal_bowing_delta_f', 'liberal_allowable'),
    ('uniform_load_g', 'pressure_stiffening', 'ambient_f', 'frp_alpha', 'optimizer', 'node_selection'),
    ('final_ordering', 'collins_ordering', 'degree_determination', 'user_control', 'frp_shear_ratio', 'laminate_type'),
    ('north_arrow',),
)
DEFAULTS = dict(zip(sum((list(r) for r in ROWS), []), [1,0,0,0,0,0, 0,0,70,12,0,0, 0,0,0,0,.25,3, 3]))
SOURCE_FIELDS = {
    'Rigid/ExpJt Print Flag':'print_rigid_forces', 'Bourdon Option':'bourdon_option',
    'Thermal Bowing Delta Temp':'thermal_bowing_delta_f', 'Liberal Allowable Flag':'liberal_allowable',
    'Uniform Load Option':'uniform_load_g', 'Ambient Temperature':'ambient_f',
    'Plastic (FRP) Alpha':'frp_alpha', 'Plastic (FRP) GMOD/EMODa':'frp_shear_ratio',
    'Plastic (FRP) Laminate Type':'laminate_type', 'Eqn Optimizer':'optimizer',
    'Node Selection':'node_selection', 'Eqn Ordering':'final_ordering', 'Collins':'collins_ordering',
    'Degree Determination':'degree_determination', 'User Eqn Control':'user_control',
}
ENUMS = {k:{0,1} for k in ('print_rigid_forces','print_properties','branch_prompts','liberal_allowable','uniform_load_g','node_selection','final_ordering','collins_ordering','degree_determination','user_control')}
ENUMS.update(bourdon_option={0,1,2},pressure_stiffening={0,1,2},optimizer={0,1,2})
# 当前已验证writer使用六位小数的实数字段，其余列保持十进制整数。
REAL_FIELDS = frozenset(('thermal_bowing_delta_f','ambient_f','frp_alpha','frp_shear_ratio'))
TEMPERATURE_FIELDS = frozenset(('thermal_bowing_delta_f','ambient_f','frp_alpha'))
NUMBER = r'[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[EeDd][-+]?\d+)?'

def validate(values):
    if not isinstance(values,dict) or set(values)-set(DEFAULTS):
        raise ValueError('执行选项包含未适配字段。')
    result={}
    for key,value in values.items():
        try:
            finite = not isinstance(value,bool) and isinstance(value,(float,int)) and math.isfinite(value)
        except OverflowError:
            finite = False
        if not finite:
            raise ValueError(f'{key}须为有限数值。')
        if key in ENUMS and value not in ENUMS[key]:
            raise ValueError(f'{key}不属于已适配枚举。')
        if key not in ('thermal_bowing_delta_f','ambient_f') and value<0:
            raise ValueError(f'{key}不能为负数。')
        if key in ('north_arrow','laminate_type') and value != int(value):
            raise ValueError(f'{key}须为整数。')
        result[key]=value
    return result

def _temperature_unit(value):
    match=re.fullmatch(r'(?:deg(?:ree)?s?\.?\s*)?°?([CF])\.?',value.strip(),re.I)
    if not match:
        raise ValueError(f'源执行参数温度单位未适配或未声明：{value!r}。')
    return match[1].upper()


def _temperature_context(entries):
    """使用输入温标和FRP配置的显式证据；不能由ENGLISH/SI名称猜温标。"""
    unit=None
    alpha_rows=[]
    for row in entries:
        section,text=row.get('section','').upper(),row['text']
        if section.startswith('INPUT UNITS USED') and re.match(r'\s*TEMP\.\s*SCALE\b',text,re.I):
            match=re.fullmatch(r'\s*TEMP\.\s*SCALE\s+degrees\s+(\S+)\s+x\s+('+NUMBER+r')\s*=\s*(\S+)\s*',text,re.I)
            if not match:
                raise ValueError('源温标声明无法识别，不能推测执行参数单位。')
            base,declared=_temperature_unit(match[1]),_temperature_unit(match[3])
            factor=float(match[2].replace('D','E').replace('d','e'))
            expected=1.0 if base==declared else 5/9 if declared=='C' else 1.8
            # 原生因子只打印三位小数；核对其舍入值，实际转换仍用精确1.8。
            if not math.isclose(factor,expected,rel_tol=0,abs_tol=.0005):
                raise ValueError('源温标单位与换算值冲突。')
            if unit is not None and unit != declared:
                raise ValueError('源输入温标出现冲突重复单位。')
            unit=declared
        if section=='SETUP FILE PARAMETERS' and re.match(r'\s*FRP\s+Alpha\s*=',text,re.I):
            match=re.fullmatch(r'\s*FRP\s+Alpha\s*=\s*('+NUMBER+r')\s*(.*?)\s*',text,re.I)
            if not match:
                raise ValueError('源FRP Alpha配置不是有效数值。')
            alpha_rows.append((float(match[1].replace('D','E').replace('d','e')),match[2]))
    alpha=None
    for value,raw_unit in alpha_rows:
        declared=_temperature_unit(raw_unit) if raw_unit else unit
        if declared is None:
            raise ValueError('源FRP Alpha配置未声明温度单位。')
        validate({'frp_alpha':value})
        if unit is not None and unit != declared:
            raise ValueError('源FRP Alpha配置与输入温标单位冲突。')
        if alpha is not None and alpha != (value,declared):
            raise ValueError('源FRP Alpha配置出现冲突重复值或单位。')
        alpha=(value,declared)
    return unit,alpha


def from_document(configuration):
    """转换已适配字段及明确声明的温标；Loop Closure Flag不冒充0/1提示开关。"""
    entries=configuration.get('raw_entries',[])
    source_unit,setup_alpha=_temperature_context(entries)
    values={}
    source_values={}
    for row in entries:
        if 'EXECUTION' not in row.get('section','').upper():
            continue
        for label,key in SOURCE_FIELDS.items():
            prefix=re.match(r'\s*'+re.escape(label)+r'\s*\.+\s*',row['text'],re.I)
            if not prefix:
                continue
            m=re.fullmatch(r'('+NUMBER+r')\s*(.*?)\s*',row['text'][prefix.end():])
            if not m:
                raise ValueError(f'源执行参数{label}不是有效数值。')
            value=float(m[1].replace('D','E').replace('d','e'))
            unit=None
            if key in TEMPERATURE_FIELDS:
                unit=_temperature_unit(m[2]) if m[2] else source_unit
                if unit is None and key=='frp_alpha' and setup_alpha is not None:
                    unit=setup_alpha[1]
                if unit is None:
                    raise ValueError(f'源执行参数{label}未声明温度单位。')
                if source_unit is not None and unit != source_unit:
                    raise ValueError(f'源执行参数{label}与输入温标单位冲突。')
                if key=='frp_alpha' and setup_alpha is not None and (value,unit) != setup_alpha:
                    raise ValueError('源执行参数Plastic (FRP) Alpha与配置值或单位冲突。')
            # 分页重复必须有相同的源值和单位，不能用归一化掩盖来源冲突。
            if key in source_values and source_values[key] != (value,unit):
                raise ValueError(f'源执行参数{label}出现冲突重复值或单位。')
            source_values[key]=(value,unit)
            if unit=='C':
                if key=='ambient_f':
                    value=value*1.8+32
                elif key=='thermal_bowing_delta_f':
                    value=value*1.8
                else:
                    value=value/1.8
            values[key]=value
    return validate(values)

def lines(options=None,ambient_c=21.11111111111111):
    # 安装温度来自conditions；转换前后都验证，避免向定宽CII输出nan/inf。
    ambient = validate({'ambient_f':ambient_c})['ambient_f']*1.8+32
    values={**DEFAULTS,**validate({} if options is None else options),**validate({'ambient_f':ambient})}
    result=[]
    # 与厂商混合I13/G13.6格式逐列对应，不能把整数写成科学计数法。
    for row in ROWS:
        cells=[]
        for key in row:
            cell=f'{values[key]:13.6f}' if key in REAL_FIELDS else f'{int(values[key]):13d}'
            if len(cell) != 13:
                raise ValueError(f'{key}超出已适配CII执行卡13字符列宽。')
            cells.append(cell)
        result.append('  '+''.join(cells))
    return result
