# 地点与来源证据

离线调查命令 `python -I -m scripts.diagnose_evidence --help` 列出了可查阅的主题。要检查托莉娜剑的地窖入口，可以从 `acquisition-topology-bridge/relation` 主题核查取得关系和所在地图。输入须包含与该版本配套的证据文件。

| 模块 | 查询对象 | 故障排查 |
| --- | --- | --- |
| `catalog.py`、`chunks.py` | 已留存的来源条目及分块资料 | 核对条目编号和所属资料版本 |
| `maps.py`、`topology.py` | 地图中的连接、区域及取得关系 | 核对地点和关联的地图编号 |
| `withdrawals.py` | 已撤回的取得关系 | 对照撤回记录检查原有路线能否继续引用 |
