# 排水通道 · 龙徽大盾护符

从[制作命令](../../README.md)生成的查询库中选中护符时，取得关系编号和端点序号必须同时匹配，玩家才能沿着正确的路走到宝箱。

`catalog.py` 会汇总玩家可检索的名称和取得关系。`access.py` 负责合并已复核的取法，并排除已经撤回的关联。`database.py` 在临时文件中建立查询库，只有全部写入成功后才会替换 `.local-work/read-model/player-entity-read-model.sqlite3`。如果某个端点没有出现在搜索结果里，可以从 `.local-work/central-integration/consumer-isolation.json` 追查原始记录。

查询“艾丝缇”或“黑暗弃子的追忆”时，目录会使用[事件记录](../../../events/)中的同一条奖励关系。复核时可以从 `evidence` 找到事件标志和奖励表行号。`verification` 会保留原记录中的核验方式。旧表缺少该字段时，目录会标明依据来自物品说明。
