# 赐福起点与路线分包

在[托莉娜剑样例](../examples/forsaken-ruins/)中，`stage_candidate` 会读取 `recipe.json` 中每个源文件的摘要，制作独立的候选清单。可以用 `python -I -m scripts.stage_candidate --help` 查看必需参数。如果文件被改过，命令就会在登记新候选前停止。

| 内容 | 入口 | 故障记录 |
| --- | --- | --- |
| 版本制作 | `python -I -m scripts.artifact_snapshot import-active --help` | 旧版迁移会核对活动清单中的每个文件，出错时输出原文件的相对位置 |
| 试装与维护 | `python -I -m scripts.data_change --help` | `inspect` 会返回批次状态和失败记录 |
| 从赐福走到领取地点 | `python -I -m scripts.build_route_packs --help` | 起点登记与实际文件不匹配时，错误消息会列出缺少或多出的路线 |
| 离线调查 | `python -I -m scripts.diagnose_evidence --help` | [区域资料](diagnostics/)和事件记录均从指定的工作区读取 |

如果要同时装入已经核对过的目录资料，可以给分包命令加上 `--catalog`，并指定[目录制作器](../catalog/)产生的目录文件。
