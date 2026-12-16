# 输入面板、字段与工具

`input_modules.py` 将CAESAR II 2019输入界面的主卡片及辅助面板对应为26个模块、236个字段，schema为 `caesar-input-modules/1`。字段目录来源于本机2019手册及现有CII writer，不通过截图猜数值。它同时列出支持项和未实现项，不能把236个字段理解为236个已经原生核验或全部可写的功能。

## 三个MCP接口

| 工具 | 参数 | 行为 |
| --- | --- | --- |
| `caesar_list_input_modules` | 无 | 返回模块、GUI名称、字段ID、单位、CII位置及真实写入边界 |
| `caesar_read_input_modules` | `job: str`、`element_id: int` | 从该job的 `cards.json` 读取指定单元的准备值与来源 |
| `caesar_update_input_modules` | `job: str`、`element_id: int`、`changes: dict`、`import_native: bool=true` | 编译支持的修改，创建同任务新修订，可选重新原生导入 |

`element_id` 必须是模型中的正整数单元ID，不接受字符串、布尔值、节点号或E3D元件名称。`job="exercise8"` 解析稳定任务入口的当前修订；也可传 `jobs/exercise8/revisions/r0001` 指定历史版本。

读接口的 `input_kind="prepared_cards"` 明确说明它读取准备卡片，不直接读取当前GUI。字段的 `current` 包含 `value`、`source`、`missing`、`default`、`state`、`note` 和 `native_verified`，可取得原始输入时还带 `raw`。几何专用核验或刚性专用核验应查看相应证据文件；读接口不会因为模型存在C2就把所有字段标成原生验证成功。

判断能否写入时，以**当前单元字段的 `writable`** 为准；模块级 `partial`、`from_upstream` 不能代表整面板可写。`applicable=false` 表示当前单元不适用，例如在普通管单元上不能编辑弯头半径。`native_index_1_based` 是手册CII字段的1起始位置，不是Python索引。

## 所有面板对应关系

| 模块ID / 输入面板 | 字段数 | 当前读取与写入范围 |
| --- | --- | --- |
| `geometry` 节点与DX/DY/DZ | 5 | 上游生成，只读；不开放单格改坐标 |
| `global_coordinates` 全局坐标 | 6 | 展示源世界坐标，只读；原生坐标由专用核验比较 |
| `section` 直径、壁厚、腐蚀、公差 | 7 | 可改外径/壁厚、腐蚀及正负壁厚公差；FEATools方向只读 |
| `weld` 焊缝与水压 | 3 | 可改 `seam_weld`、`hydro_pressure_mpa`、`wL`；原生生效仍待回显核对 |
| `temperature_pressure` T1–T9/P1–P9 | 18 | 复杂入口可分别设置9个温压槽位，作用于当前分支 |
| `material` 材料、冷热态E、密度 | 16 | 可改材料ID/说明、冷E、ν、密度、H1–H9模量和全局安装温度；独立α只记录 |
| `medium_insulation` 介质、保温、护层、内衬 | 8 | 可改列出的密度、厚度及重量/长度；须确认是否有该层 |
| `allowable_stress` SC/SH/F/Eff/Sy/规范 | 24 | 可改SC、SH1–9、F1–9、Eff、Sy与规范ID；Fac/Pvar只读 |
| `bend` 弯头 | 9 | 可改匹配源组件的 `bend_radius_mm`；斜接、K、补强等其余字段只读 |
| `rigid` 源身份、重量/类型 | 10 | 可改 `source_total_weight_kg` 和0–4图形类型；`element_weight_kg`只读；旧 `weight_kg`弃用，状态与身份单列 |
| `reducer` 异径管 | 5 | 可改第二端外径/壁厚和锥角；R1/R2只读 |
| `expansion_joint` 膨胀节EXPJT | 5 | 仅目录，拒绝写入 |
| `sif_tees` 三通/支接/SIF | 20 | 可改type、面内/面外SIF、补强板厚、管件外半径和裆部半径；其余拒绝写入 |
| `restraints` 约束/CNode | 10 | 通过 `items` 编辑当前单元端点约束列表；单个展示字段不直接写入 |
| `hangers` 弹簧吊架 | 16 | 仅目录，拒绝写入 |
| `flexible_nozzles` 柔性管嘴VFLEX | 14 | 仅目录，拒绝写入；设备几何接口不是柔性定义 |
| `displacements` 强制位移 | 2 | 仅目录，拒绝写入 |
| `flange_check` 法兰承载校核 | 9 | 仅目录，拒绝写入；法兰刚性图形不表示已完成法兰校核 |
| `nozzle_limits` 设备/管嘴限载 | 12 | 仅目录，拒绝写入 |
| `forces_moments` 节点力/力矩 | 2 | 文档入口及auxiliary_overrides可写F1-F9；通用面板更新入口尚未开放 |
| `uniform_loads` 均布/重力倍数 | 1 | 仅目录，拒绝写入 |
| `wind_wave` 风/波浪系数 | 6 | 仅目录，拒绝写入；不自动建立环境载荷工况 |
| `offsets` 端偏置 | 6 | 仅目录，拒绝写入 |
| `units` 单位与坐标约定 | 9 | 读取writer约定，只读 |
| `execution_options` 原生执行开关 | 目录项以工具返回为准 | 文档模型的execution_overrides支持19个MISCEL_1字段；面板目录不是全部可写范围，见DOCUMENT_INPUT.md |
| `load_cases` 实际荷载组合 | 1 | 仅显示计划组合，不能据此声称荷载编辑器已配置或已执行 |

当前复杂writer只适配B31.3编号3。字段数量来自catalog；升级后以 `caesar_list_input_modules` 的返回值为准。旧直管入口的字段和多槽位能力进一步受限，不借用复杂入口能力作承诺。

## 真实字段和修改示例

先读再改，示例只说明接口和量纲。实际 `element_id` 应从当前模型查询，数值由工程资料确认。

```json
{
  "job": "exercise8",
  "element_id": 1,
  "changes": {
    "temperature_pressure": {
      "temperature_1_c": "212degF",
      "pressure_1_mpa": "10bar",
      "temperature_2_c": null
    },
    "material": {"hot_modulus_3_mpa": "180GPa"},
    "allowable_stress": {"SH2_mpa": "0.1GPa", "F9": "80%"},
    "weld": {"seam_weld": true, "wL": 0.9, "hydro_pressure_mpa": "30bar"}
  },
  "import_native": false
}
```

以上键均来自catalog。转换后温度T1为100℃、P1为1MPa、SH2为100MPa；T2为未请求，不是0℃。`wL` 是焊接强度折减系数，`Eff` 是纵焊缝效率，两者不同。`F1` 在许用面板中表示应力范围折减系数，与节点载荷组F1不是一回事。`Pvar/Pmax` 的含义与单位随规范变化，当前拒绝修改，不能一律当作运行表压。

刚性件修改格式为 `"changes":{"rigid":{"source_total_weight_kg":12.5,"rigid_type":1}}`，仅适用于当前选定的刚性单元。该示例值只说明字段，不是管件设计重量。`source_total_weight_kg` 表示**源E3D组件本体总重**；若表面支接等原因将其拆成多个刚性单元，按长度分摊。`element_weight_kg` 只读展示当前单元重量，不能直接回写，也不能把每段分摊值再次当整件总重填写。

旧 `rigid.weight_kg` 仍保持“读当前单元分摊重、写源组件总重”的兼容行为，但已标记 `deprecated=true`，新调用不要再使用。底层 `caesar_update_network.component_overrides` 的规范键仍为 `weight_kg`；面板工具会把 `source_total_weight_kg` 编译到该底层键，两层接口不能混用字段名。

刚性模块的10个字段包括：`source_ref`（源E3D元件名称）、`source_type`、`source_type_name`、`native_identity`、`source_total_weight_kg`、`element_weight_kg`、旧 `weight_kg`、`weight_state`、`construction_element` 和 `rigid_type`。其中模块的 `source_ref` 是 `/MCP-.../E33` 这样的元件名称，`native_identity.source_ref` 才是 `=数据库/对象` 引用；二者与整数 `element_id` 也不同。

`weight_state` 只读计算为 `missing/provided/assumed/intentional_zero`，不接受通过改状态字符串消除缺项。物理件重量0仍为missing；明确的construction角色加0才是intentional_zero。即使0触发原生 `construction_element=true`，也不能反推用户已确认采用构造段。完整的状态、目录依据和人工核对见[管件与目录](COMPONENTS.md)。

## 作用范围与历史

| 修改类别 | 实际作用范围 |
| --- | --- |
| 温压、材料、许用、腐蚀/公差、焊缝及介质层条件 | 当前整个分支 |
| 外径与壁厚 | 当前管线中匹配DN的单元，可能包括异径管第二端 |
| 安装温度 `ambient_c` | 全模型；存在冲突的分管/分支安装温度覆盖时拒绝隐式合并 |
| 弯头、刚性件、异径管及SIF组件参数 | 对应源E3D组件及关联单元；三通需能定位唯一源 |
| `restraints.items` | 替换当前单元两端点的约束集合，保留其他节点约束；共享节点影响相邻单元 |

返回 `input_changes.affected_element_ids`、`notes` 和编译后的覆盖映射。修改不是只更改GUI中的一格；截面映射冲突、未知源组件或不能唯一定位的三通会报错，不猜测范围。`import_native=true` 时还需执行重新导入和独立核验。

同任务的新版本位于 `jobs/exercise8/revisions/r0001`、`r0002` 等，报告在 `jobs/exercise8/report/<修订号>/<时间>/`；稳定 `active.json` 指向当前已准备版本。新修订保留旧输入与来源，不为每次试算另建顶层job。

## 空白、默认与原生证据

- GUI空白可能继承前一单元；未请求的T2–T9/P2–P9显示 `not_requested_or_native_inherited`，不自动标缺项，也不写成0℃。
- 未独立给出的热态E、SH及F可能沿用writer的冷E、SC或1；读取时标明复制/常数来源，不冒充逐温度材料数据。
- α虽有条件记录，当前没有覆盖材料库膨胀曲线。材料说明也不会按名称选择原生库。
- `native_verified=false` 表示这个准备值尚无该字段的原生核验证据。几何通过、CII导入成功、刚性重量/类型读回均有各自范围，不能推及全部温压材料或应力结果。
- EXPJT、吊架、柔性管嘴、强制位移等未适配模块保持 `unmapped/not_implemented` 并拒绝写入，不用空记录或零值冒充已实现。

未知刚性件重量0仍是缺项占位，会影响自重、支反力及应力结果，须补齐重量资料。正常刚性显示颜色可以为绿色；旧writer将全部刚性件分类成阀门已改为源类型映射，实际原生验证范围见[验证记录](VALIDATION.md)。隐藏线段不会修复缺失管段、错误分类或重量。

源INST可依据经验证IDF身份细分为CVFL控制阀或OP孔板，原始TYPE不改；原生名称加身份前缀辅助辨认。图形类型仍受0–4的原生分类限制，垫片/通用仪表没有专用外形。显示XML由专门工具管理，不能用虚构刚性开关或修改重量改变外观。

2019原生存储可能把请求的type0归一为空值，语义是“未指定”，不声称已保存显式0。请求的weight0也可能归一为空值，按零重量构造刚性件解释；须人工检查该定义对介质/保温重量的省略及物理适用性。`native_rigids.py` 保留原始值和空值语义，匹配仅证明请求与原生存储的有限对应，不补足真实重量资料。
