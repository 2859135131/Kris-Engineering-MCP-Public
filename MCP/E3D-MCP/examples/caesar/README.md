# Data Matrix 格式演示

`straight-demo.txt` 来自 APS 中的单段直管演示模型，长度为 6000 mm，通径为 DN100。测试显式传入外径 114.3 mm、壁厚 6 mm；**该壁厚只是格式演示值，不代表项目的真实壁厚或工程选型。**

文件为纯 ASCII，单行 12 个 E13.6 字段，每字段 13 字符，无表头，可按 CAESAR II Data Matrix 接口读取。文件自身不包含完整材料、温压工况、边界条件或应力规范；也没有做 CAESAR II 实际导入验证。

完整步骤见 [TXT 导出说明](../../docs/CAESAR_EXPORT.md)。
