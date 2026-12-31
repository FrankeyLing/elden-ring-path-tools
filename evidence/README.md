# Acquisition evidence / 逐件核查

An item keeps its frozen identifier throughout this audit. Different items can have identical display names. Every decision can be traced to an acquisition record, its site and the route file checked for that site.

核查工具会从冻结的 2,638 个物品编号出发，逐项对应原始账本、玩家来源和地图位置。即使祷告和战灰都叫“黄金树立誓”，其中一件缺少取法也会阻止发布。

## Reproduction / 复验

Install the [tool package](../README.md). Use a read-only local runtime, the frozen item list, the unfiltered trial catalog and a [geometry audit](../authoring/cartography/geometry/) of the same files. The acquisition directory must include `data/v1` and the original compressed ledger under `.local-work/source-ledger-20261212`.

核查前请先按[离线安装说明](../README.md)安装工具。第一条命令从本机运行目录读取每条实际路线并记录摘要，每 2,500 条会显示一次进度。第二条命令会把这些摘要与地图核查结果逐条比对。物品清单、目录、原始账本、事件和地图核查记录必须来自同一批资料，输出文件及报告目录应使用新路径。

```powershell
& $python -I -B -X utf8 -m evidence.routes --runtime $runtime --output ./walks.jsonl
& $python -I -B -X utf8 -m evidence --runtime $runtime --launch $launch --catalog $catalog --acquisitions $acquisitions --geometry $geometry --routes ./walks.jsonl --events $files --definitions $definitions --talks $talks --output ./review
```

Run the [tool checks](../README.md#工具测试) from the checks repository to exercise selection and treasure rules with synthetic records.

维护者可以在检查仓运行[取物用例](../README.md#工具测试)，用合成记录复验取法筛选和宝箱奖励规则。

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

The Twin Maiden Husks accept either of two miner bells for Glintstone Scrap. Each alternative must have a distinct, verified award number. The catalog reads these requirements from the source ledger.

孪生老妪出售崩裂辉石的货单接受两种矿工铃珠中的任意一种。核查程序会从奖励记录逐一核对两种铃珠的编号，再将可供选择的物品写入来源记录。如果其中一种铃珠没有可靠取法，玩家也可以用另一种解锁货单。

## 风车村的桥面

桥两端的地图分块在接缝处有轻微的高度差。[取物路线检查](../scripts/surveyed_pickups.py)会核对原始接缝编号，并比对接缝两端的三维坐标。南岸的地面略有起伏，所以检查器会沿原有对角线分段核对脚下的地面。只有整段都有地面支撑，并且去程和返程都通过检查，玩家才能从桥上的取物点原路返回。

## 机关与战场

[场景读取器](scene.py)会记录地图与事件原件的摘要，并从调用指令中提取参数。复核时须提供与原件匹配的公共事件脚本，因为相同的机关编号在不同脚本中可能对应不同的动作。

- [升降机复核器](lifts.py)的 `LiftSurvey.review` 会核对驱动事件、两层的呼梯杆和停靠位置。小黄金树地下墓地的升降机在初次加载时会停到上层。复核器会核对预加载事件、完成标志和停靠层，确认初始化只执行一次。存在额外解锁条件时，复核器会拒绝登记为可自由召回。法姆·亚兹拉与王城的部分站位在平台远离拉杆的一侧。复核时可以沿原有地面轨迹截短井口一端，选取拉杆附近的站位。新站位必须通过两层的召回和乘梯检查，并保留原有地面接缝。
- 宁姆格福坑道的部分路线需要在平台移动时跳入半层矿道。制包工具会核对平台动作、离开时机和落脚点，并按实测方向登记。蝎河地下墓地的顶板和黑刀地下墓地的断头台也采用这项检查。
- 巨人山顶地下墓地的两部轿厢共用中层井口。玩家从中层去井底前，可以先把上层轿厢空载送走。从井底返回时，玩家要乘下层轿厢到中层，再让它空载下行，等上层轿厢降到面前。制包工具会按乘梯顺序核对三层的拉杆、四个踏板触发区和两端的落脚点。中层旁边的普通升降机有独立的召回记录。工具会分别核对每次乘梯的返程凭据，缺少任意一段就会拒绝整条返程。
- 在威达姆地下墓地，玩家须先乘升降机、爬长梯，再踩动地板并退回石沿，等地板升起后才能下到水道。工具会逐段核对触发条件和落点，只登记下行方向。在雾谷地下墓地，玩家应沿楼梯走到石台，等尖刺顶板完全升起后再向西跳到下层大厅。工具会核对楼梯末端新增的地形面、原有大厅的地面和落脚点，再按原顺序检查后续的升降机和梯子。在尊贵者的英雄墓地，玩家下到光圈后要先拉动铁门旁的拉杆，穿门后才能沿岔路取物或前去乘断头台。工具会核对从赐福到铁门内侧的共用路段，并按名册核对从这里分出的 13 条取物路线。玩家拉动开关时站在原地，所以规划器只把操作前的站位作为路口，以免中途换路时跳过拉杆。
- 神之门入口的事件 `20012849` 允许从楼梯平台一侧发起挑战。制作器会把 `20010800` 绑定到穿门离场的方向。战后赐福 `20011950` 也由这项条件启用，因此从该赐福出发的四条取物路线全程都要检查这项条件。
- [战场出口复核器](arenas.py)的 `ArenaSurvey.review` 会核对雾门位置、朝向、启动事件和控制事件。两处调用必须指向同一场战斗。制作器会将胜利条件绑定到穿过雾门的那一步。

## Frozen results / 冻结批次

The six quest branches use the 365 files under `talkesd-py-by-map`. For example, the Lusat event waits for Sellen’s progress and one of two conversations. The evaluator replays both paths, drops each required flag in turn, and tests the collected state. The actor must point to consecutive guaranteed awards sharing one collection flag. Without `--talks`, these branches stay unresolved.

`$talks` 指向含 365 份对话的 `talkesd-py-by-map` 目录。六处任务遗物都要复验角色所在地图的事件分支。例如，玩家向瑟濂报告卢瑟特的位置后，必须把瑟濂的任务推进到大书库阶段，遗物才会出现。核查工具用两段可选对话复验同一分支，再逐个取消必要条件并检查已领取的情形。装备必须在角色掉落表中连续排列、逐件必得，并共用一个领取标志。省略 `--talks` 就会留下 13 件装备缺少可靠取法。

The internal selection covers 2,638 items across 7,136 sources and 46,187 locations. Publication remains blocked by the data and resource gates.

本批资料共有 44,587 条路线。核查工具排除了只到目标附近的 165 条路线和缺少换层证据的 11 条路线。内部试装可用 7,136 组来源和 46,187 个地点。按物品、来源和地点的组合统计，1,505 件物品有一种已核实的取法，1,133 件有多个选择。当前许可和资料完工条件都未满足，所以公开清单为空。
