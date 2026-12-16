# 工程条件连接与缺项记录

`conditions.resolve_conditions(upstream, overrides=None, installer_config=None)` 为独立 CAESAR MCP 汇总工程条件。它接收当前管线或分支的属性对象；不会遍历其他分支并把其条件套到当前分支。

优先级依次为：调用方显式覆盖、当前 E3D 上游属性、安装者针对该管线的设置、安装者全局设置、内置试算默认。0 Pa 是有效压力，不会因为数值为0而改用1 MPa。`None`、空串、`Nulref`、`unassigned` 等作为缺项处理。存在但无法识别单位、非有限或越界的值会报错，不静默换成默认。

默认安装者文件是本目录 `config.json`，也可用参数指定其他本机文件。将 `config.example.json` 复制为 `config.json` 后，按资料填写 `defaults` 和按管线名组织的 `pipe_overrides`。配置只有在 `confirmed=true` 且 `example_only=false` 时才被标为安装者已确认；否则值仍可用于试算，但保留在缺项与假设列表中。实际 `config.json` 应保留在本机并由 Git 忽略。配置内容只包括工程条件，不存放账号、密钥或程序指令。

上游 `pressure: "0pascal"`、`temperature: "50degC"` 可直接转换为 `pressure_mpa=0`、`temperature_c=50`。规范字段如 `pressure_mpa: 1` 自身声明了单位；一般属性 `pressure: 1` 没有单位，会报错。也可传 `{"value": 1, "unit": "MPa"}`。`attribute_map` 将规范字段映射到实际属性路径，例如 `pressure_mpa: "attributes.:OPERATING_PRESSURE"`。路径只用于字典取值，不执行表达式。

支持单位：压力/应力 Pa、kPa、MPa、GPa、bar、mbar、psi、ksi；温度 °C/degC、°F/degF、K；密度 kg/m³、g/cm³、lbm/in³、lb/ft³；长度 mm、cm、m、in、ft；热膨胀系数 1/°C、1/K、1/°F 和 µm/m/K。`thermal_expansion_per_c` 表示每摄氏度的系数，不是某一温度下已经计算好的总膨胀应变。

内置默认用于试算：压力1 MPa，运行与安装温度20℃，演示碳钢 E=200000 MPa、ν=0.3、密度7850 kg/m³，介质密度1000 kg/m³，许用138 MPa、屈服240 MPa、线膨胀系数12×10⁻⁶/℃，保温和腐蚀裕量0，负壁厚公差12.5%，原生材料编号1，规范编号3（B31.3）。这些数值不是从教程或E3D中识别出的正式设计条件。材质引用 `matref` 仅被保留为说明，不能据此声称已选中相同 CAESAR 材料库。

输出包含 `cards`、逐字段 `provenance`、`missing_fields`、`assumptions`、`warnings` 及安装者配置状态。每项来源包含数值、原始值、属性名、来源、缺失标记和原因。report应逐项展示这些信息；`engineering_ready` 始终为false，待完整工程审查，不以默认值完成试算等同设计合格。

`cards` 含旧输入卡片的物理条件字段，并增加 `thermal_expansion_per_c`、`material_id`、`code_id`。固定端 `anchor_node` 只有调用方、上游或安装者明确提供时才携带；安装者未确认的节点仍标为假设。本模块不会从几何端点猜约束；支吊架、接口、间隙和摩擦必须由边界工具另行定义并记录假设。

同一安装文件还允许 `sections`（截面映射对象）、`restraints`（边界列表）、`boundary_policy`（策略字符串）、`component_weights`（管件重量映射对象）、`analysis`（分析设置对象）。这些内容经过JSON类型、重复键和有限数值检查后放入 `installer_settings` 原样交给专用模块，不混进物理 `cards`，也不在条件模块中生效。附带的 `config_path`、`confirmed`、`source_note` 可供图纸、卡片和报告记录其来源。接收模块须进一步检查具体字段、节点和工程适用性；策略字符串只作为标识，不能执行为程序代码。

## 多槽位及新增可选条件

以下字段属于可选项，不加入 `TRIAL_DEFAULTS`。完全未提供时不增加九组默认工况，也不把未请求的槽位计为缺项：

| 规范字段 | 含义与接口单位 |
| --- | --- |
| `temperature_cases_c` | T1–T9，℃ |
| `pressure_cases_mpa` | P1–P9表压，MPa |
| `hot_elastic_modulus_mpa` | 热态E1–E9，MPa |
| `hot_allowable_mpa` | SH1–SH9，MPa |
| `stress_range_reduction_factors` | F1–F9，无量纲，当前支持0<F≤1 |
| `weld_joint_efficiency` | Eff纵焊缝效率，0<Eff≤1 |
| `weld_strength_reduction_factor` | wL/WL焊接强度折减系数，0<wL≤1 |
| `positive_mill_tolerance_percent` | 正壁厚公差，%，0≤值<100 |
| `hydrotest_pressure_mpa` | 水压试验压力，MPa，非负 |
| `seam_welded` | 焊缝标志，严格布尔值 |
| `cladding_thickness_mm`、`cladding_density_kg_m3` | 护层厚度和密度，mm、kg/m³ |
| `insulation_cladding_weight_n_per_m` | 保温+护层重量/长度，N/m；不是kg/m |
| `refractory_thickness_mm`、`refractory_density_kg_m3` | 内衬厚度和密度，mm、kg/m³ |

五种槽位数组长度必须为1–9，`None`/JSON `null` 表示该槽未请求或沿用writer现有语义。全空数组不会变成默认九槽。非空数值仍需逐项通过单位和范围校验；可使用规范字段单位，或 `{"value":[50,null,100],"unit":"degC"}` 统一声明单位，槽位对象和数组对象不得同时重复声明单位。

```json
{
  "temperature_cases_c": [50, null, 120],
  "pressure_cases_mpa": [0, null, 1],
  "hot_elastic_modulus_mpa": [190000, null, 180000],
  "hot_allowable_mpa": [130, null, 110],
  "stress_range_reduction_factors": [1, null, 0.8],
  "weld_joint_efficiency": 0.85,
  "weld_strength_reduction_factor": 0.9,
  "seam_welded": true
}
```

上例仅说明字段及量纲，不能代替正式工况和材料资料。数组不自动创建Load Case Editor中的荷载组合；`load_cases_to_run` 仍为计划，需和实际原生Load Case Report核对。

## 首槽优先级与继承

T1/P1仍分别对应一个有效运行温度和表压。数组首槽非空时，按来源优先级与标量 `temperature_c`/`pressure_mpa` 比较：数组来源更高或相同时首槽生效；较低来源的数组不得覆盖已有高优先级标量。来源记录中的 `case1_resolution`、`effective_case1` 说明实际选择，不以旧数组悄悄遮盖新T1/P1。

未请求的T2–T9/P2–P9不等于0℃/0MPa。未独立提供的热态E沿用writer的冷态E复制；SH沿用共同冷许用SC；F沿用1。面板读值标为 `writer_cold_modulus_copy`、`writer_common_allowable_copy` 或常数来源，不能当作从材料库按温度查得。修改SC只改变未显式设置的SH回退，已显式SH保留。

输入面板工具以 `temperature_1_c`、`SH2_mpa` 等GUI对应键编译成上述规范字段，接口见[输入模块](INPUT_MODULES.md)。温压、材料、许用及介质条件修改作用于整个当前分支；外径/壁厚作用于管线+DN；`ambient_c` 为全模型安装温度，避免在一个模型中暗中混用安装温度。

当前复杂入口限制规范ID为3（B31.3），原生温度模式材料ID为1–699且不接受21；目录列出字段不扩大这项适配范围。负壁厚公差当前要求0<值<100%，F>1对应的原生开关尚未适配，接近0°F的温度因原生接口空值/热应变歧义而拒绝。`Pvar/Pmax`、Fac等规范相关字段未开放编辑。正公差即便写入，当前B31.3也不能据此宣称刚度或应力已改变，条件模块会保留适用性提示。

## 条件记录与原生验证范围

条件解析、CII写入、原生输入回显和求解结果是不同证据。输入模块读取的准备值默认 `native_verified=false`；几何核验只验证其明确列出的坐标、增量和截面，刚性专用核验只验证重量和类型，不把全套温压、材料、许用、约束或荷载组合自动升级为已核验。

未知刚性元件重量以0作试算占位时，缺项仍保留。显式重量覆盖按源E3D组件总重保存，多段刚性单元按长度分摊；原生回读匹配也只证明该占位或输入值被传递，不能证明缺失工程资料已经补齐。报告须同时列出实际值、假设来源及人工检查项。

2019可把weight0归一为原生空值，按零重量构造刚性件处理，不能当作已确认的实测零重；该定义不加入介质、保温、护层和内衬重量，须核对物理适用性。type0空值则表示图形类型未指定。专用原生核验应保留原始值、空值标志及语义，不能以归一数值匹配掩盖这些差别。

## 本体重量、目录试算与零重意图

刚性件本体重量与介质、保温、护层和耐火内衬重量分开。面板接口使用 `source_total_weight_kg` 编辑同一源组件本体总重，按刚性分段长度分摊；`element_weight_kg` 为只读分摊值。旧 `rigid.weight_kg` 已弃用。底层 `component_overrides` 仍用 `weight_kg` 表示源组件总重，不能在该底层对象里使用面板字段名。

| 状态 | 数据含义 | 后续要求 |
| --- | --- | --- |
| `missing` | 未提供有效重量，或物理件重量为0 | 保留缺项；不能因填0或原生匹配而清除 |
| `provided` | 正本体重量已由输入提供 | 数值存在不等于项目/厂家资料已审签 |
| `assumed` | 未确认的安装者/目录正重量 | 保留 `weight_assumed=true` 与依据，继续人工确认 |
| `intentional_zero` | 明确指定 `component_role="construction"` 且本体重量为0 | 仍须核对构造段及附加重量省略的物理适用性 |

`weight_state` 为计算结果，不直接编辑。底层允许 `weight_assumed`、`weight_reference` 和 `component_role` 随源组件重量覆盖传递；只改变显示或填写状态标签不能更改事实。`component_role="physical"` 的0重量始终保留缺项；construction与正本体重量矛盾时拒绝。

`caesar_apply_component_catalog` 将明确选中的本机CADWorx记录保存为 `weight_reference.kind="caesar_catalog_trial"`，并强制保留assumed状态。目录来源包含稳定record_id、文件SHA、行号、原始单位及尺寸差，不能通过把 `weight_assumed` 改成false将试算目录重冒充工程确认。≤0.1mm的exact或≤1mm的trial只是候选匹配等级，都不证明实际材质、厂家型号、等级或本体重量已经确认。

查库失败、候选歧义、正重量缺失、长度不符或尺寸列语义未确认时不赋重，不能为了让线条显示成实体而套用其它阀门/法兰。FLG查询返回本体，不自动追加配对法兰和垫片；仪表/组合件未提供可靠目录记录时保持未支持。操作流程见[管件与目录](COMPONENTS.md)。
