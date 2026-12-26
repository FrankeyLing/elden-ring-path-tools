# 王城罗德尔 · 地图碎片的来源

[制作命令](../../README.md)会把每条正式声明和固定的复核凭据逐项比对。例如，王城地图碎片的声明发生变化时，`review.py` 会核对变化是否涉及端点、通行条件和取法。如果原凭据已无法覆盖新声明，制作器会在 `reviewAccounting.frozenRevocationErrors` 保留撤回原因。

`native.py` 会按地图和物件名查找原始物件，遇到同名物件时会继续核对实例、坐标和地图层级。每份原生证据保存在 `.local-work/central-integration/native-facts.json`。如果输入记录没有合法编号，制作人员可以在同目录的 `batch-isolation.json` 中按来源文件和记录序号找到原记录。
