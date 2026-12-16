# 完整管系到独立 CAESAR MCP

`e3d_export_caesar_bundle` 只读导出全部管线、分支、管件端口、连接引用及原始温压。输出 `e3d-stress-bundle.json` 和内容相同的结构化 `e3d-stress-bundle.txt`，均使用 UTF-8、`e3d-stress-bundle/1` 格式。结构化TXT保留辅助卡片信息，由独立 CAESAR MCP 转成原生 CII，再调用 Iecho 导入。

旧 `e3d_export_caesar_txt` 输出的是12列 Data Matrix，仍用于其明确支持的几何范围。复杂模型应使用包含弯头、支接、异径和来源信息的完整交换包。

另一个工具 [`e3d_export_exercise8_native`](NATIVE_ISODRAFT.md) 调用 E3D 原生 ISODRAFT，输出10管的 PDF 轴测图和 ASCII IDF TXT，供核对上游模型。其 IDF 与本页 `e3d-stress-bundle/1` 结构化TXT不同，也不是 CAESAR CII，不能直接替换本页完整交换包。

已有IDF可用 [`e3d_enrich_stress_bundle_from_idf`](IDF_IDENTITY.md) 按管号/ref给完整包补充 `native_identity`，生成新的内容寻址JSON/结构化TXT。它不直接把IDF改成CII，不改变原type、端口或重量。练习8的INST中可确认5只控制阀（CVFL）和3只孔板（OP），避免把全部INST或垫片都当作阀门；下游仍须分别处理显示语义、真实重量和工程卡片。

```json
{
  "report_dir": "C:/example/reports/demo",
  "read_live": true
}
```

`read_live=true` 从 E3D 重新读取指定管线，并补充未出现在分支元件列表内的 PIPCA 表面接管。`read_live=false` 仅使用历史报告已有的数据，不会自动补齐报告中未记录的连接。

2026-11-13历史记录：本机练习8的实际完整包包含10管、27分支、275管件及1处额外表面连接。独立 CAESAR MCP 当时转成329单元、330节点、6个连通分量；Iecho退出0并生成C2。当时完整原生检查及整组应力求解尚未完成；后续状态与输入条件以 CAESAR MCP 对应 job 的报告为准，不能仅以导入进程退出0判定模型或应力合格。

每个分支读取到50℃、0Pa；0是显式上游值，须确认是否为未设置工况的占位值。设备代理仍为几何接口；外径、管件重量、材料性能、支吊架等缺少资料时，下游按带来源的假设处理，并在逐管与总报告列出。

核对转换时需同时保留显式管件与其间的隐式 `TUBE`，并检查刚性单元定义和重量。CAESAR 中绿色线段的显示不能代替卡片核对，也不能靠隐藏线段修复映射，检查步骤见[绿色线段与输入复核](CAESAR_EXPORT.md#绿色线段与输入复核)。

```mermaid
flowchart LR
  E3D[E3D原生模型] --> R[只读回读与连接补充]
  R --> B[完整JSON / 结构化TXT]
  B --> M[独立CAESAR MCP]
  C[安装者工况 / 截面 / 重量 / 边界] --> M
  M --> F[CII输入卡片]
  F --> I[Iecho原生导入C2 已验证]
  I --> S[原生输入检查与求解]
  S --> O[NTXT输入回显 / OUT结果]
  M --> D[逐模型工程图 条件与缺项报告]
  O --> D
```

完整工具与限制见 [CAESAR MCP](../../CAESAR-MCP/README.md)。运行模型及报告请保留在本地。

## 显式元件统计

将 `e3d_export_caesar_bundle` 返回的 `bundle` 路径作为 `e3d_component_takeoff` 的 `bundle_path`。只读本服务 `exports/` 内的完整 JSON 或结构化 TXT（最大 32 MiB），不需要账号或原生会话。可传 `pipe="/A"` 筛选完整管号，省略时跨管汇总。

`items` 按原始类型、分支等级、目录项、入口、出口及侧口通径分组。`limit` 默认 50，最多 200；用 `next_offset` 继续翻页。`components`、`by_type` 和 `missing_spec_or_item` 均覆盖筛选后的全部记录，不随页码变化。比较多页时请确认 `sha256` 一致。重复数据库引用会报错。

空字段表示资料不足，同组不代表可互换。`ATTA` 等标记也按显式记录计数。未包含隐式直管长度，不根据型号推算质量，不能直接作为采购清单。
