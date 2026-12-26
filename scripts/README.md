# 赐福起点与路线分包

在[托莉娜剑样例](../examples/forsaken-ruins/)中，`stage_candidate` 会读取 `recipe.json` 中每个源文件的摘要，制作独立的候选清单。可以用 `python -I -m scripts.stage_candidate --help` 查看必需参数。如果文件被改过，命令就会在登记新候选前停止。

| 内容 | 入口 | 故障记录 |
| --- | --- | --- |
| 版本制作 | `python -I -m scripts.artifact_snapshot import-active --help` | 旧版迁移会核对活动清单中的每个文件，出错时输出原文件的相对位置 |
| 试装与维护 | `python -I -m scripts.data_change --help` | `inspect` 会返回批次状态和失败记录 |
| 从赐福走到领取地点 | `python -I -m scripts.build_route_packs --help` | 起点登记与实际文件不匹配时，错误消息会列出缺少或多出的路线 |
| 离线调查 | `python -I -m scripts.diagnose_evidence --help` | [区域资料](diagnostics/)和事件记录均从指定的工作区读取 |

[通行物品](approach.py)按当地入口核对门钥匙、封印用量、颠倒像和灵马哨笛。门钥匙只需持有，石剑钥匙的消耗量随封印变化。

出发提醒来自原始路线索引。制作器只把已选领取路线的提醒写入玩家手册，保留联机雾墙、单向落差和钥匙等提示。相同路线只登记一次，空白或格式错误的提醒会中止制作。尖刺山洞内同一组掉落有多个敌人，制作器按地图、用途和角色编号将战后条件绑定到地面的 14 个地点。

[`player_projection`](player_projection.py) 列出了 `--player-only` 允许写入的字段。旧版领取记录可能只写过来源。程序会保留这个来源原有的全部地点编号，避免撤回一处地点后把旧记录误归到剩下的地点。物品路线与普通赐福路线都必须有完整的方向证据。登记表里另有 73 条陨石坑改道，地形改变后，玩家可以从原赐福出发沿改道行走。改道没有独立的岔口证据，所以不参与折返和接续。

如果要同时装入已经核对过的目录资料，可以给分包命令加上 `--catalog`，并指定[目录制作器](../catalog/)产生的目录文件。
