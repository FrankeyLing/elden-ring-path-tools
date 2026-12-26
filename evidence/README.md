# Acquisition evidence / 逐件核查

An item keeps its frozen identifier throughout this audit. Different items can have identical display names. Every decision can be traced to an acquisition record, its site and the route file checked for that site.

核查工具会从冻结的 2,638 个物品编号出发，逐项对应原始账本、玩家来源和地图位置。即使祷告和战灰都叫“黄金树立誓”，其中一件缺少取法也会阻止发布。

## Reproduction / 复验

Install the [tool package](../README.md). Use a read-only local runtime, the frozen item list, the unfiltered trial catalog and a [geometry audit](../authoring/cartography/geometry/) of the same files. The acquisition directory must include `data/v1` and the original compressed ledger under `.local-work/source-ledger-20261212`.

核查前请先按[离线安装说明](../README.md)安装工具。第一条命令从本机运行目录读取每条实际路线并记录摘要，每 2,500 条会显示一次进度。第二条命令会把这些摘要与地图核查结果逐条比对。物品清单、目录、原始账本、事件和地图核查记录必须来自同一批资料，输出文件及报告目录应使用新路径。

```powershell
& $python -I -B -X utf8 -m evidence.routes --runtime $runtime --output ./walks.jsonl
& $python -I -B -X utf8 -m evidence --runtime $runtime --launch $launch --catalog $catalog --acquisitions $acquisitions --geometry $geometry --routes ./walks.jsonl --events $files --definitions $definitions --output ./review
& $python -I -B -X utf8 -m unittest discover -s tests/evidence -v
```

The audit returns 2 after writing a blocked report. A zero exit requires public clearance and at least one complete acquisition method for every item. File or generation mismatches stop execution.

命令完成核查后若返回 2，说明报告已生成，但发布条件未满足。输入文件或版本不匹配会直接中断核查。只有全部物品都有取法，并且资料已完工、资源已获许可、允许公开且目录面向公众，命令才会返回 0。

## Reports / 报告

| File / 文件 | Meaning / 用途 |
|---|---|
| `summary.json` | Input and report digests, publication gates and item counts / 输入与报告摘要、发布条件和物品计数。 |
| `items.json` | Original identifiers, supporting records, prerequisites and failures / 从物品编号查询证据、前置材料及未通过原因。 |
| `sources.jsonl` | Ledger rows and excluded sites / 从来源编号回查账本行号和排除的地点。 |
| `structural.json` | Trial selection / 内部试装可用的来源、物品和地点组合。 |
| `allowed.json` | Public selection / 可公开的组合。发布前必须检查 `releaseAllowed`。 |

A recipe is eligible only when all required ingredients have a source. A chain of conversions needs an independent starting point. A shared stock flag counts once even if two shops list it. A route ending at an approach point cannot provide a confirmed arrival.

核查工具先排除撤回的地点、未证实的触发条件和无法抵达的路线，再沿材料和任务依赖逐层追查取法。多家商人共用的库存只计算一次。若两个物品只能互相转换，玩家必须先从其他途径取得其中一件。人物是否完成前置任务由查询时的进度记录判断。

## Frozen results / 冻结批次

The frozen trial has 44,587 walks. Of these, 165 end at an approach point and 11 lack a verified floor transition. This review checks source records and route files. It does not simulate combat or the player's progress.

本批资料包含 44,587 条路线。其中 165 条只到目标附近，11 条缺少换层证据。按物品、来源及地点的组合统计，1,493 件只有一种可核对的取法，1,132 件有多个选择，13 件装备因角色掉落触发条件尚未确认而缺少可靠取法。当前许可和资料完工条件都未满足，所以公开清单为空。
