# 流刑士兵的返程与其他精选路线

制作人员可以从工具仓根目录运行 `python -m itineraries`。命令会按登记的地点编号读取已核验的通用路线，再从同一份地形中核对旧路和新路。这样，即使同一张掉落表对应多名敌人，旧书签也会指向同一个地点。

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

制作命令会在新目录中写入 `featured.json`、`migrations.jsonl` 和 `summary.json`。程序可从 `featured.json` 的 `guides` 中按旧编号找到 `siteId`、`sourceId` 和 `routeId`，再按统一的地点编号读取当前位置。发布时须使用经过审核的玩家字段。逐件迁移记录中包含原生地面证据，仅供离线复核。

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

## 跳跃、石门与回程的反例

`actions.describe` 用动作类别、所在图层、方向、起落点和原始证据生成稳定编号。指甲石路线在五个落点之间有四次跳跃。把提示中的“朝东北助跑”改成“向东北助跑”后，四次跳跃应沿用原编号。若调换起落点或移动一处落点，复验就会失败。

托莉娜剑的路径经过小恶魔雕像、石阶与宝物室石门。复验会故意删去石门、换掉宝箱、调换楼层并截断地形面。它也会检查损坏的地形能否被读取，以及格密尔的单向落差能否被误用作返程。
