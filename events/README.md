# Event evidence / 事件与奖励证据

The authoring command reads the August 18, 2026 snapshot once. Each instruction retains its map, event number, ordinal, bytes, values and parameter offsets. A boss reward follows the defeat flag through a specific call, lot row and slot. Health bars linked through explicit damage pairs identify other phases in that fight.

制作命令一次读入 2026 年 8 月 18 日的事件快照。制作人员可以沿击败标志查到具体调用、发奖行和栏位。例如葛瑞克的击败标志 `9101` 对应 `common` 文件的事件 `0` 中第 `182` 号指令。它调用事件 `1100`，从掉落表第 `10010` 行开始发奖。接肢的追忆在第 `10011` 行第一个栏位，物品编号为 `2950`。另一对象引用的起始行会截断连续掉落记录。

## Inputs and output / 输入与输出

Run from the tool repository after [offline installation](../README.md). Choose an unused output directory. The eight English label tables are listed in `authoring.LABELS`. The map files must include treasure details.

请先按[离线安装说明](../README.md)安装工具包，然后从工具仓根目录执行命令。下例中的变量分别指向事件文件目录、指令定义文件、参数表目录、含宝物详情的地图目录、每张地图的对话目录、八张英文名称表所在的目录和冻结的实体目录。命令会新建输出目录，遇到已有目录就停止。

```powershell
& $python -I -m events --files $files --definitions $definitions --params $params --maps $maps --talks $talks --labels $labels --registry "$entities/entity-registry.json" --output ./event-proof
```

| File / 文件 | Use / 用途 |
|---|---|
| `event-inputs.json` | Source investigation / 来源核查工具按地图、事件和指令号读取数值、原始字和替换位置。 |
| `boss-remembrance-pairs.json` | Acquisition catalog / 制作器将首领和追忆双向关联。每条记录的 `sources` 保存了击败、标志写入、血条、调用和奖励的指令位置。 |

## Scope and argument widths / 作用域与参数宽度

`EventIndex.read(files, definitions)` checks the definition digest. `index.events[file, event]` preserves the original sequence. `index.resolve(TUTORIAL)` and `rewards(index, params, object_roots=...)` share a call index. A missing substitution leaves its affected fields unknown. Literal fields remain available.

普通调用只能指向本文件中的事件。公共调用指向 `common_func`，所以不同地图里同号的本地事件不会互相套用实参。指令参数从调用缓冲区第 8 个字节偏移处开始。读取器会拒绝越界或重叠的替换。若查不到调用者，读取器会把受影响的字段标为未知。例如直接发放物品时，领取标志可以缺失，物品编号仍有原始常量可查。

| Type / 类型编号 | Interpretation / 读法 | Snapshot example / 实物样本 |
|---|---|---|
| 1 | Unsigned, 2 bytes / 无符号，2 字节 | `m12_03_00_00 / 12032860 / 20` 的镜头栏位为 1。 |
| 2 | Unsigned, 4 bytes / 无符号，4 字节 | `common / 1700 / 10` 的标志编号为 700530。若按 2 字节读，编号就会被截断。 |
| 4 | Signed, 2 bytes / 有符号，2 字节 | `common / 910 / 13` 的对话类型为 1。 |

The complete type layout matched all 107,169 instructions. Another definition digest needs separate evidence before import.

这批资料有 589 份文件、4,893 个事件和 16,547 次调用。各参数按自身宽度对齐，每条指令补齐到 4 字节的整数倍。只有初始化调用带可变长度的尾部参数。新版本的定义文件必须通过独立的实物核对才能加入读取器。

### Local event evidence / 本地图的调用证据

The evidence audit supplies `local_templates(groups)` when the ledger identifies a map-specific template. Shared definitions always block this override.

原始账本记录了两次黑夜骑兵发奖调用。公共文件里缺少相应模板，账本明确给出了同一地图中的模板编号。逐件核查时，读取器会逐一核对调用位置和目标编号，只有两项都吻合才能使用本地图的模板。若公共定义中已有同号模板，读取器就会拒绝覆盖。

## Verification / 复验

Run both commands from the checks repository with a sibling tools checkout. The first command includes synthetic counterexamples. The second command requires the original script directory, frozen bindings and the official bilingual name index. It reads the two old mapping literals without executing either generator.

请按[工具测试说明](../README.md#工具测试)准备环境，然后从检查仓根目录执行下面的命令。第一条命令会检查同号事件、连续发奖、参数错位等反例。第二条命令会对照原始脚本中的映射、冻结的绑定和官方双语名称表，并从导出文件里的原始整数逐条恢复指令字节。快照命令在工具仓根目录运行，所以建议为所有输入和输出指定绝对路径。

```powershell
node 工具测试/运行.mjs ../tools
node 工具测试/运行.mjs ../tools --snapshot --files $files --definitions $definitions --params $params --maps $maps --entities $entities --names $names --legacy $legacy --output ./event-proof
```

| Evidence / 核查项 | Result / 结果 |
|---|---|
| Award bindings / 奖励绑定 | 885 条记录的来源与冻结资料吻合。34 次直接发奖的标志缺少调用参数，原始物品编号保留。 |
| Tutorial bindings / 教程绑定 | 76 条绑定逐条对应，另有 15 项已知菜单编号和 40 处缺少调用者的指令。 |
| Boss links / 首领奖励 | 25 种追忆对应 30 个阶段名称。影轮草通过伤害关联 `2050480800 → 2050480810` 找到血条名称。 |
| Original 25 keys / 原有 25 个键 | 19 个键和首领同时吻合。5 个名称在官方追忆表中不存在。癫火之王的追忆对应米德拉。 |
| Original 22 keys / 原有 22 个键 | 18 个键和首领同时吻合。3 个名称在官方追忆表中不存在。癫火之王也缺少米德拉的名字。 |

The migration check prints every rejected label. The generated relations use numeric references, so a spelling variant cannot create a new reward.

复验命令会逐一列出未匹配的旧名称。官方名称 `Elden Remembrance` 对应艾尔登的追忆。两份旧表都漏掉了死龙、山猪骑士、融泥、神祇与王的追忆，较短的表也漏掉了舞狮的追忆。

The historical investigation recorded an input digest beginning with `7aff5509`. The reconstructed file begins with `016b04db`. The archived original is unavailable for a byte comparison.

历史调查登记的输入摘要以 `7aff5509` 开头，重建文件的摘要以 `016b04db` 开头。原文件缺失，无法逐字节追查差别。核验时保留了原调查记录，另用旧读取程序逐项复查了 878 次正编号发奖调用和 335 次商店调用。
