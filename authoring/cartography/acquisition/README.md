# 排水通道 · 龙徽大盾护符

从[制作命令](../../README.md)生成的查询库中选中护符时，取得关系编号和端点序号必须同时匹配，玩家才能沿着正确的路走到宝箱。

`catalog.py` 会汇总玩家可检索的名称和取得关系。`access.py` 负责合并已复核的取法，并排除已经撤回的关联。`database.py` 在临时文件中建立查询库，只有全部写入成功后才会替换 `.local-work/read-model/player-entity-read-model.sqlite3`。如果某个端点没有出现在搜索结果里，可以从 `.local-work/central-integration/consumer-isolation.json` 追查原始记录。
