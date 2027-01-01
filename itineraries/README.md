# 流刑士兵的返程与其他精选路线

制作人员可以从工具仓根目录运行 `python -m itineraries`。命令会按登记的地点编号读取已核验的通用路线，再从同一份地形中核对旧路和新路。这样，即使同一张掉落表对应多名敌人，旧书签也会指向同一个地点。

## 取物地点附近的支路

制作人员可以按[支路制包说明](../scripts/README.md#取物地点附近的支路)复用玩家的步行规划器，找出能缩短行程的岔路。制包时应保留两次独立构建的清单，以便核对每份分包附带的路线和通行条件。

同一处赐福出发的多条路线可能会经过同一段地块交界。两件物品都在交界的另一侧时，最近的岔路有时只出现在其他物品的路线上。制包器会按交界两侧的地面编号和站位归组，复算组内各地点之间的走法，再把缺少的支路随起点或终点装包。只有沿途没有门禁、全程可往返且两侧站位都有凭据的路线才能参与。已有共用索引的地点沿用原索引。玩家查路时，程序会按原地形、方向和通行条件复核每一处岔口。

## 制作与复验

在 Windows 的 64 位 Python 3.14 环境中，`itineraries/requirements.txt` 锁定了本次复验的依赖和摘要。请先把[地图制作组件](../authoring/)和所列数值计算包放在安装包目录中。

```powershell
python -m venv .venv
$python = (Resolve-Path .venv/Scripts/python.exe).Path
& $python -m pip install --no-index --find-links ./packages --require-hashes -r itineraries/requirements.txt
& $python -B -X utf8 -m itineraries --data ./data --audit ./review --terrain ./terrain --scenes ./scenes.json --out ./result
& $python -B -X utf8 -m itineraries.verify --data ./data --audit ./review --terrain ./terrain --scenes ./scenes.json --result ./result
```

| 输入 | 内容 |
| --- | --- |
| `data` | 同一冻结版本的玩家目录、旧精选、物品来源、步行索引及整条路线 |
| `review` | [地图核验](../authoring/cartography/geometry/)生成的结果。地点已撤回、原始路线摘要改变或存在未通过的地点时，制作命令会中止。 |
| `terrain` | `inventory.json` 逐件登记的压缩地形。制作精选需要 60 件，复验托莉娜剑和指甲石需要另外 4 件。 |
| `scenes.json` | 每个旧编号对应的地点、来源、奖励顺序、原有起点、当前起点与路线摘要。四条手工路线还登记了原地标、当前必经点及返程要求。 |

制作命令会在新目录中写入 `featured.json`、`migrations.jsonl` 和 `summary.json`。装包时，工具会按旧编号核对地点、出发赐福、奖励、落脚点及地标，并在写入每条旧精选和通用取物路线时重新核对文件摘要。逐件迁移记录中包含原生地面证据，仅供离线复核。

## 装包与玩家入口

把已启用的冻结版本放在 `./edition` 下，其 `data` 子目录就是制作时使用的玩家目录。可先用完整目录独立复验，再按需换成经过领取证据筛选的发布目录。

```powershell
& $python -B -X utf8 -m itineraries.verify_packs --root ./edition --catalog ./catalog.json --audit ./review --itineraries ./result
& $python -B -X utf8 -m scripts.build_route_packs --root ./edition --output ./packs --program-version $programVersion --catalog ./catalog.json --audit ./review --itineraries ./result
```

玩家程序读 `registry("featured")` 的 `order` 就能显示首页精选。旧书签可按原编号查 `guides`，然后按 `siteId` 对应地点，用 `routeId` 和 `origin` 读取完整路线。套装按 `memberOrder` 显示 `members` 中的名称。若地点已撤回或该地点缺少一件可领的套装奖励，装包时就会移除这条精选入口。

精选卡片的 `guide` 保留标题、场景说明、封印及手工指定的地标名称。路线中的步骤和楼层都从通用指引读取。流刑士兵的 `return` 另含单独求出的三段返程。工具只把旧版 `player-guide` 和 `player-trails` 当作核验依据，制作与装包均不调用旧版建图、求路或压缩脚本。

## 四条手工路线

| 精选 | 地点与动作 |
| --- | --- |
| 双头剑 | 路线从傍海古遗迹到废墟南墙，越墙后进入地窖。旧起点亚基尔湖南方记在 `oldOrigin`，方便核查历史书签。 |
| 格密尔骑士套装 | 五处旧接缝的端点偏差超过 0.10 米，所以停用这些接缝，按新路线核对两次落差。取得顺序保留为头盔、铠甲、臂甲和腿甲。第二次落差只允许下行。 |
| 流刑士兵套装 | 返程从接敌站位出发，按地形允许的方向分别求出三段路。两处衔接都必须有可用的反向记录。若地面已经断开，程序就会拒绝生成返程。 |
| 灵依摘采工的铃珠【２】 | 地下场景中的宝箱从正面开启。物件中心、面前的落脚点和玩家看到的图钉分别记录在地点复核文件中。 |

## 其余 96 条路线

四条路线换了出发赐福。其余路线中有 29 条的整米距离保持不变。复查另外 63 条时，可从 `migrations.jsonl` 中找到标明距离变化的记录，再按 `reason` 定位差异。

| 分类 | 条数 | 复查方式 |
| --- | ---: | --- |
| `sameFaces` | 49 | 经过的地形面完全相同，沿折线逐段查阅长度和转向点数量。 |
| `differentFaces` | 6 | 核对两条路线的地形面、转弯和接缝。 |
| `interaction` | 5 | 核对交互站位和实际经过的地形面。 |
| `transfers` | 3 | 楼梯、跳落和梯子会把路线分成多段。各段之间的垂直空隙不计入地面步行长度。 |

## 折线与原始轨迹

制作精选和登记岔口时，工具都用 [verify_corridor](terrain.py) 核对地面。每段指引的首尾必须与原轨迹一致。中间路点要按原顺序出现在轨迹里。比如把双头剑的第一个转弯抬高一千米，折线与原轨迹就会不符。即使连原轨迹一起改动，复验也会发现过路点偏离了相邻地面的共边。

同一对地形面可能共用多条边。程序会核对所有可以通过的边。同一地形文件的两个面分别保存共边坐标，建图时只保留其中一侧的中点，所以复验接受两侧各自的中点。跨文件的接缝采用两侧中点的平均位置。各轴坐标保留四位小数，合并后的空间误差上限按 0.1 毫米检查。

部分过路点须避开障碍。例如弃置恶兆的大教堂后方有一只宝箱挡住共边中点。一旦换回中点，攻略就会把玩家引到箱子上。制作人员须从数据仓取得同版的 `measured-crossings.json` 和已核准的文件摘要。工具会按登记的地形文件、边号和过路比例核实名单中的每一处转弯。偏离中点的绕行位置不会新增可供转向的岔口。

旧路线有些只保留了地形面序列。复验旧路及单独求出的回程时，工具核对相邻地面能否通行。新路线的正向指引必须提供原始轨迹。

## 跳跃、石门与回程的反例

`actions.describe` 用动作类别、所在图层、方向、起落点和原始证据生成稳定编号。指甲石路线在五个落点之间有四次跳跃。把提示中的“朝东北助跑”改成“向东北助跑”后，四次跳跃应沿用原编号。若调换起落点或移动一处落点，复验就会失败。

托莉娜剑的路径经过小恶魔雕像、石阶与宝物室石门。复验会故意删去石门、换掉宝箱、调换楼层并截断地形面。它也会检查损坏的地形能否被读取，以及格密尔的单向落差能否被误用作返程。

## 病村小屋的岔口

玩家拿到火纹木盾后，可以折返约 64 米，在小屋北侧转向洗礼教堂去找癫火。两条路线在岔口经过同一条地形边，三维坐标也完全一致。转向后还有约 147 米，因此全程约 211 米。若先沿原路回到病村外赐福再出发，全程约 265 米。

跨图时，路线初检与岔口制作都调用 `evidence.routes.map_seam` 来核对坐标偏移、落点和接缝宽度。要沿接缝折返，两侧地形还必须有相接的通道。复验会把诺克隆入口的垂直偏移改动一米，再把另一处接缝的宽度改成零。初检和岔口制作都必须拒绝这两处改动。

制作这类连接时，工具会读取完整路线引用的全部地形。当前版本有 517 个地形文件，覆盖 44,587 条取物路线和 2,488 条赐福间路线。命令从 `./edition` 读取这些路线，在独立目录 `./junctions` 写入逐条证据及摘要。如果任何一条核验失败，命令就会把对应的路线编号和原因写入 `rejected.json`，并中止生成装包所需的清单。

请先把过点表放在当前目录并按数据仓的测量记录设置 `$crossingsDigest`。制作和复验共用同一份出发地点清单。如果领取站位偏离指引终点，玩家就不能从终点直接续走。

```powershell
$pins = @('--crossings', './measured-crossings.json', '--crossings-digest', $crossingsDigest)
& $python -B -X utf8 -m itineraries.build_connections --root ./edition --audit ./review --terrain ./terrain @pins --out ./junctions
& $python -B -X utf8 -m itineraries.verify_connections --root ./edition --audit ./review --terrain ./terrain @pins --connections ./junctions
& $python -B -X utf8 -m scripts.build_route_packs --root ./edition --output ./connected --program-version $programVersion --catalog ./catalog.json --audit ./review --itineraries ./result --connections ./junctions
```

装包时，工具会把岔口证据分开压缩到 `connections/<prefix>`。每条记录都带有对应原路线的摘要，查找时沿用 `routes/<prefix>` 的分组。普通路线的文件和索引保持不变。

| 字段 | 路线中的含义 |
| --- | --- |
| `canDepart` | 领取以后，若玩家停留在记录的路线末点，就可以从这里检查接下来的走法。指甲石的实际领取站位另有四次跳跃，所以不能从跳跃前的落脚点直接接续。 |
| `parts[].floor`、`anchors` | 每个点按原顺序对应到所在场景及经过的地形。工具把地形摘要、连接的地面和三维坐标共同编成编号。缺少唯一对应关系的点留空，玩家不能从这处转向。 |
| `parts[].reverse` | 原生地面之间要有互相指向的可用边。若路线经过另外记录的碰撞面，例如火山官邸雾门前的路段，工具会保留原路，禁止从这段路倒走。 |
| `links[]` | 每个换层动作分别记录去向和返向。单向落差禁止逆行。工具会扣除跨图的高度偏移 `offsetY`，再记录真实高度变化 `rise`。步行距离只累计地面折线，所以换层的 `meters` 为零。 |
