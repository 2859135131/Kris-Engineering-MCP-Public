# 管件身份、目录重量和原生显示

四类管件链路把**源物理身份、请求图形、重量资料、原生存储和显示设置**分别记录。阀门、法兰、垫片和仪表来自E3D原始TYPE；IDF可进一步给出控制阀或孔板身份。图形完整、原生数值匹配与工程重量已确认是不同结论，不能相互代替。

`native_names.py`另按本机2019固定元素UID关联内存只读SQLite的Elements表，核对实际名称；不扫描猜偏移、不改厂商数据库，未知版本/单位/表结构明确未验证。原生刚性类型、重量和名称各有独立核验记录；名称匹配不代表GUI已显示完整实体。

目录表在至少3个不同有效尺寸下重量均为同一正值时，会保留原值并标记 `constant_across_sizes_requires_review`、`manual_weight_basis_required=true`，禁止精确或试算自动采用；这不是认定厂家重量一定错误，而是需要人工重量依据。本机控制阀的恒定1kg记录已被该检查拦截。

## 六个MCP接口

| 工具 | 参数与行为 |
| --- | --- |
| `caesar_inspect_components` | `job`、可选 `source`；按源件聚合身份、SKEY、请求图形、本体总重、单元分摊重、缺项及原生证据 |
| `caesar_list_component_catalogs` | 无参数；只读列出本机目录及可解析能力，不打开界面或赋重 |
| `caesar_find_component_candidates` | `job`、`source`、可选 `class_name/family/end_type`、`measurement_system="metric"`；按源尺寸与身份查真实候选 |
| `caesar_apply_component_catalog` | `job`、非空 `selections`、`import_native=true`；重新核验明确选中记录，整批只建一个内部修订 |
| `caesar_inspect_display` | `job`；读取本修订MODEL.XML，返回设置及SHA，不宣称当前GUI画面已验证 |
| `caesar_configure_display` | `job`、`shaded_view=true`、`show_node_numbers=true`、`show_tees=true`、`show_flanges=true`；只改已核对XML字段 |

四种标识不可混用：

| 标识 | 示例与含义 |
| --- | --- |
| `element_id` | 正整数，CAESAR应力单元ID，供输入面板工具使用 |
| `source` | `/MCP-EX8-100-B-1/E33`，源E3D元件名称，供审计/查库/覆盖使用 |
| `native_identity.source_ref` / `matched_ref` | `=2013286676/2845`，严格关联IDF的数据库引用，不是元件名 |
| `record_id` | `cadworx:`加SHA-256，唯一标识查库返回的具体原始目录记录 |

## 原始TYPE、IDF身份与CII名称

完整上游包可带 `native_identity`，schema为 `e3d-native-identity/1`。输入链路核验其管号、source/ref、IDF文件SHA及记录证据后，才允许使用其中的SKEY显示语义。普通名称、SPREF子串或未核验身份不能直接充当这种证据。

| 源身份 | 请求图形和名称处理 |
| --- | --- |
| VALV | 默认通用阀门Rigid Type1；名称前缀VALVE |
| FLAN | 默认单片法兰Rigid Type2；名称前缀FLANGE |
| GASK | 保留垫片身份，默认未指定Rigid Type0；名称前缀GASKET |
| INST + 经验证CVFL | 细分控制阀，允许通用阀门图形；名称前缀CONTROL_VALVE，原TYPE仍为INST |
| INST + 经验证OP | 细分孔板，保留通用刚性表示；名称前缀ORIFICE_PLATE，原TYPE仍为INST |
| 其它INST | 保留仪表身份，未适配的专用图形不猜测；名称前缀INSTRUMENT |

明确的 `rigid_type` 覆盖优先；原生0–4枚举分别为未指定、阀门、单片法兰、法兰对、带法兰阀门。不存在专门的垫片、通用仪表、孔板或执行机构Rigid Type，不能为了画外形把它们都标成阀门。CONTROL_VALVE名称及通用阀门图形也不等于已复现膜片执行机构实体结构。

`caesar_inspect_components` 把源件拆分后的多个应力单元聚合，分别列出请求图形与实际原生观察。原生刚性回读只证明对应指针、节点、类型和重量存储的有限匹配；名称前缀、身份分类或着色显示不能扩展该核验到全部温压、材料、柔性或应力结果。

## 源本体总重与单元分摊重

输入面板的 `rigid.source_total_weight_kg` 可写，表示同一源件**本体总重**；若源件拆成多个刚性单元，按长度分摊。`rigid.element_weight_kg` 只读对应当前单元RIGID记录。旧 `rigid.weight_kg` 已弃用，其兼容行为仍是读分摊重、写源总重；不能读一段值再当总重回填。

底层 `component_overrides` 使用 `weight_kg`、`weight_assumed`、`weight_reference` 和 `component_role`；面板总重字段会编译到规范 `weight_kg`。`weight_state` 由输入及来源计算，不通过编辑状态字符串消除缺项。

| `weight_state` | 何时出现 | 仍须核对 |
| --- | --- | --- |
| missing | 未提供有效重量，或physical物理件为0 | 厂家/项目重量；0不是实测零重 |
| provided | 已输入正本体重量 | 数值及其项目适用性，不能仅凭存在数值视为工程审签 |
| assumed | 未确认安装者数据或目录试算重量 | 来源、型号、材料、等级及重量资料 |
| intentional_zero | 明确指定construction角色且重量0 | 构造段设计意图及附加重量省略是否适用 |

`construction_element=true` 可由原生零/空重量触发，表示数值效果，不意味着已经明确选择construction设计角色。physical+0仍保持missing；construction+正重量矛盾时拒绝。原生零重量构造刚性段不加入介质、保温、护层和耐火内衬重量，本体质量缺项可能同时影响这些荷载，不能仅为了看起来更完整而随意填一个正数。

## 真实只读目录查询

`component_catalog.py` 读取本机CADWorx ASCII VHD、SPC和组件数据表。规格、管件族、端型、ProgramCode、DN↔NPS及单位均来自已解析声明；不把DN/25.4当作公称英寸尺寸，也不依据DAT文件名猜记录布局。CRANE、GENERIC、NOFLANGE等旧二进制DAT明确列为不支持，不伪造记录。

每个候选保留：`record_id`、目录/SPC/组件文件路径和SHA、节名/原始行号、原始数值/单位、换算后的本体重/长度、长度列含义及与源实际总面间长的差值。record_id绑定这些源内容和原行；目录内容改变后必须重新查询，不能继续套旧ID。

| 匹配状态 | 必要条件 | 可得出的结论 |
| --- | --- | --- |
| exact | 唯一候选，单位/等级/长度列语义和正重量完整，长度差绝对值≤0.1mm | 尺寸匹配较严；仍需工程确认，不自动赋重 |
| trial | 上述有效性条件满足，长度差绝对值≤1mm | 可作为明确选择后的未确认试算候选 |
| ambiguous / not_found / unsupported | 多行未消歧、无记录、格式/族未适配等 | 保留缺项，不选择近似型号强行赋重 |

返回中的 `exact_auto_match` 是匹配标记，不表示进行了自动赋值；查询结果始终声明 `automatic_assignment_performed=false`、`requires_engineering_confirmation=true`。法兰表的Y列若尚未核对尺寸图，不自动当作工程面间长；无正重量的垫片记录、未直接支持的仪表/法兰对组合件不会通过改类别绕过限制。FLG查询仅返回本体，不隐式添加配对法兰和垫片。

## 先检查、再选记录、整批一次修订

1. 用 `caesar_inspect_components` 取得真实source名称，核对原TYPE、SKEY/描述、源件总面间长、重量状态与对应单元。
2. 用 `caesar_list_component_catalogs` 确认可解析的本机目录；再调用 `caesar_find_component_candidates`。selector能由经验证身份唯一确定时可省略，缺失时须明确提供；与已知Class/SKEY矛盾的显式selector不能覆盖源身份。
3. 检查候选的尺寸差、原始单位、型号/材料说明和文件依据。没有合适候选时保持缺项，转人工补充厂家数据。
4. 将真实候选结果中的完整record_id连同source组成 `selections`，调用 `caesar_apply_component_catalog`。每项必需 `source`、`record_id`；可选 `class_name/family/end_type/measurement_system`，不得增加未知字段。
5. 工具重新查库核验SHA/record_id、唯一性、正本体重和≤1mm长度差；整批失败不会用近似记录替代。成功时只建一个同任务内部修订，几何保持不变，目录重保留为未确认试算值。需要原生导入时仍单独核对实际输出。

调用结构如下，record_id必须替换为查询返回值，不能照抄占位符：

```json
{
  "job": "exercise8",
  "selections": [
    {
      "source": "/MCP-EX8-100-B-1/E33",
      "record_id": "cadworx:<查询返回的完整SHA256>",
      "class_name": "300",
      "family": "CONTROL",
      "end_type": "FLG",
      "measurement_system": "metric"
    }
  ],
  "import_native": true
}
```

没有 `allow_trial` 开关：明确选择record_id代表提出本次试算申请，不代表已确认厂家重量。结果中的 `catalog_application` 列出实际选择、尺寸差和依据，保留 `weight_assumed=true`、`requires_engineering_confirmation=true`、`project_weight_confirmed=false`、`engineering_ready=false`。`geometry_unchanged` 只针对所核对的几何字段，不包括本来就请求修改的重量或名称。

## 原生XML显示设置

`native_display.py` 仅支持本机已核对的 `RenderMode Mode="10"`（Shaded）以及 `SymbolDisplay` 的 `NodeNumbers`、`Tees`、`Flanges`。`shaded_view=false` 或未知模式未适配；没有未经验证的rigids显示开关。

完整原生导入核验通过、该修订尚无MODEL.XML时自动建立Shaded、三通/法兰on、节点号off的默认设置，已有XML不会自动覆盖。显式 `caesar_configure_display` 的 `show_node_numbers` 默认是true；可按需要传false。显式更新已有XML时先备份到该修订 `diagnostics/display-backups/`，只改已知设置，原CII/C2/_A指纹应保持不变。

工具返回 `requires_model_reload=true`、`native_view_observed=false`。它证明修改了该模型的显示设置文件，不能代替重载后实际画面的核对。绿色线可为正常刚性表示，隐藏或着色不会补重量、补TUBE或修正应力卡片。垫片/通用仪表没有专用原生外形，名称、身份与通用刚性表示并用，不承诺全部外形复现。

此文说明当前接口与支持边界，不预设新修订号、实际选中目录行或应力结论。对应任务的查库、原生导入/回读及显示实证以[验证记录](VALIDATION.md)和本机job报告为准。
