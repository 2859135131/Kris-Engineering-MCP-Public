# 用原生IDF补充管件身份

`e3d_enrich_stress_bundle_from_idf` 读取完整 `e3d-stress-bundle/1` JSON/结构化TXT和已经存在的E3D原生ISODRAFT IDF，按**管号+数据库ref**严格关联元件，补充原生SKEY、材料短码、描述及显示语义。不启动E3D，不重新导出，不改原始bundle、IDF或PDF，也不推测重量。

## 调用与输出

```json
{
  "bundle_path": "E:/path/to/e3d-stress-bundle.json",
  "idf_dir": null,
  "output_dir": null
}
```

`idf_dir` 默认为本仓库 `exports/exercise8/native/current`；可指定含逐管 `native-transfer.txt` 的目录或单管目录。每个IDF必须有唯一管号。`output_dir` 默认为 `exports/exercise8/enriched`，只允许本MCP的exports内独立子目录，拒绝exports根和原生current/history路径。

输出为同目录下三份内容寻址文件，不产生新的时间戳目录：

- `e3d-stress-bundle-<SHA256>.json`：新增元件身份的派生完整交换包。
- `e3d-stress-bundle-<SHA256>.txt`：与上述JSON内容相同的结构化TXT，不是原生IDF/CII。
- `manifest-<SHA256>.json`：源bundle、各IDF的路径/指纹、关联统计与输出指纹。

同一输入重复调用复用相同文件。已有同名内容寻址文件若与预期不符，拒绝覆盖。原生IDF/PDF始终保留原始字节；派生包属于MCP数据加工产物，不冒称新生成的E3D原生文件。

## 稳定字段合同

每个 `models[].branches[].components[]` 新增 `native_identity`，其余元件字段保持不变：

```json
{
  "schema": "e3d-native-identity/1",
  "source_pipe": "/MCP-EX8-100-B-1",
  "source_ref": "=2013286676/2845",
  "matched_ref": "=2013286676/2845",
  "source_type": "INST",
  "raw": {
    "component_code": 90,
    "skey": "CVFL",
    "stockcode": "NVIDBDD",
    "description": "NORTHVALE DIAPH OP CTRL VALVE #300 RF FIG30 9% NICKEL STEEL",
    "database_ref": "2013286676/2845"
  },
  "display_kind": "valve",
  "subtype": "control_valve",
  "classification_basis": "native_skey_with_source_type_guard",
  "evidence": {
    "idf_path": "原生IDF的绝对路径",
    "idf_sha256": "对应文件的完整SHA-256",
    "pipe_line": 102,
    "component_line": 283,
    "reference_line": 286,
    "stockcode_line": 467,
    "description_line": 468
  }
}
```

`evidence` 还包含各记录的 `*_end_line`，保留IDF `-1` 续行范围；行号从1开始。原生 `-39` 数据库引用与源 `ref` 必须精确对应；源ref要求 `=正整数/正整数`，不把前导零、重复等号、整数别名或同名件猜作同一对象。`matched_ref` 明确记录实际关联的规范引用。

原生元件记录的材料索引用于查找 `-20` 短码和 `-21` 描述。厂商描述、型号线索和原生 `HOLD` 提示原样保留，不把文本转换成未经确认的厂家质量或材料性能。IDF与bundle的文件指纹分别记录；身份匹配不替代不同版本间的全部几何、规格和工况核验。

## 已确认的显示语义

| 原始类型与原生证据 | `display_kind` / `subtype` | 练习8数量 |
| --- | --- | --- |
| VALV + VGFL/VGSW | valve / globe_valve | 5 |
| VALV + VTFL/VTSC/VTSW | valve / gate_valve | 22 |
| VALV + VCFL | valve / check_valve | 4 |
| INST + CVFL | valve / control_valve | 5 |
| FLAN + FLWN | flange / weld_neck_flange | 50 |
| FLAN + FOWN | flange / orifice_weld_neck_flange | 2 |
| FLAN + FLSO | flange / slip_on_flange | 7 |
| FLAN + FLSC | flange / screwed_flange | 4 |
| GASK + 原生code110且SKEY空白 | gasket / gasket | 68 |
| INST + OP | instrument / orifice_plate | 3 |
| PCOM + SB | piping_component / spec_blind | 3 |

以上分类使用已读出的原生SKEY和源类型守卫，不按SPREF名称子串猜类型。其它本轮未适配的SKEY保留 `display_kind="unknown"`、`subtype=null` 和原始证据；原来的ELBO、TEE、REDU等类型仍完整保留，下游继续使用其原有工程映射。未知显示分类不等于丢失元件。

`display_kind` 是供下游选择显示类型的语义，不能据此声称已生成实体CAD、已复现执行机构形状或已确认应力柔性。控制阀仍保留原始 `type="INST"`；孔板和盲板不自动当作阀门或法兰。

## 本机可用数据与限制

既有完整包的275元件均有 `ref`、`type`、`spref`、到达/离开端口、通径、连接型式及方向。31只VALV、63只FLAN、68只GASK、8只INST和3只PCOM都可从端口计算回读的面间长度，但当前 `Q POS` 文本多为整数毫米，不应把取整后的端口差当作厂家型录的精确尺寸。同一目录件出现196/197mm等差异时要核对原生高精度数据或目录。

既有JSON没有任何 `weight_kg`、SKEY、CATREF/DETREF或厂家型号字段。本工具从IDF补充的是身份文本/符号证据，仍不增加重量字段。目录已有CMPREF等引用的日志线索，也不能代替已读取并确认单位的真实质量。重量缺失继续由下游列缺项，不能填0后改为“重量已确认”。

旧报告中零散的 `gasket`、`flange`、`valve`、`instrument` 等键可能来自E3D导航回显，不能作为当前元件的结构分类依据。本工具使用明确IDF记录和数据库引用关联。

## 拒绝与验证范围

重复元件ref/名称、IDF重复ref/管号、跨管错配、缺少匹配、材料索引越界、材料短码/描述缺失和已确认SKEY与源类型冲突均拒绝，不挑一个近似对象继续。非ASCII/二进制IDF及重复键/非有限JSON也拒绝。

2026-11-14通过真实MCP stdio调用，新工具关联 **10管、275/275元件**，缺配为0。分类为36阀门显示语义、63法兰、68垫片、3孔板仪表、3特殊盲板；其余102元件仅保留未适配显示分类和全部原始类型。原bundle及10IDF、10PDF共21份原文件指纹检查未变化。19项临时样本测试覆盖严格关联、歧义拦截、分类、来源证据、原文件保持和内容寻址复用；未启动真实E3D或改写原生导出。
