# 从史东薇尔城到宁姆格福

[制作命令](../../README.md)会把城内路线分配给史东薇尔城分包。离开城门、跨入另一处分包的边会进入桥接文件，玩家程序就可以把城门两侧的路线连接起来。

`calibration.py` 提供地图定位与显示位置共用的拟合计算。`display.py` 会根据确定的端点画出路线，如果定位缺失就记录缺口。请在 `data/v1/entities/route-display-geometry-v1.json` 查阅具体的路线状态，再按 `data/v1/packages/manifest.json` 中的来源摘要核对路网。

## 地图和落脚点的核验

制作人员应先[安装制作组件](../../README.md)，然后在空目录中保存核验结果。下例中的 `anchors` 必须来自与目录相同的冻结版本。`conversions` 包含地图转换表 `mapforgoblins-map-conversions-{base,dlc}-20260818.json` 及原版参数 `WorldMapLegacyConvParam.json`。每个场景输入目录都须用 `inventory.json` 登记相对路径和文件摘要。

```powershell
python -I -B -X utf8 -m cartography.geometry.audit --data ./data --catalog ./catalog.json --anchors ./anchors --tables ./conversions --scenes ./game --scenes ./supplement --out ./review
```

核验命令会逐个检查物品与场景对象的对应关系，再把局部坐标换算到步行地块，核对目标和实际停步点。比如，化圣雪原的骑兵会沿车队路线移动，地图用事件指定的位置标记骑兵。场景内的骑兵编号和初始位置也必须吻合。

核验命令会分别检查裁切前的像素和玩家所见的图钉。每张底图共用一个裁切原点。核对图层、路径、尺寸和登记偏移后，程序会将地下底图的纵向偏移从 −2048 修正为 −1536 像素，将幽影之地的纵向偏移从 −2560 修正为 −1792 像素。`shifted` 记录本次核验中修正过偏移的地点。登记表已修正的地点不会重复计入。

| 结果文件 | 查阅方式 |
| --- | --- |
| `locations.jsonl` | 按物品名称或 `siteId` 找到来源、对象、图层和路线。`target` 是导航目标，`landing` 是步行末点。手动接近物品时，最终站位记在 `stand`。 |
| `transforms.json` | 按场景编号查看非室外地点使用的地标数量、偏移、误差和依据。 |
| `routes.json` | 按路线编号核对整条路线文件的摘要。 |
| `summary.json` | 对照目录、输入和结果文件的摘要，核对各图层的地点总数与最大误差。 |

若出现 `rejected` 记录，命令会返回非零退出码。核验未通过的目录必须停止发布。可先搜索 `locations.jsonl` 中的 `rejected`，再按同一行的来源编号回查原始资料。

## 地形轮廓与两米等高线

制图时可以通过 `--passages` 提供核准的入口位置。文件中的 `names` 提供各室内和地下场景的名称。`links` 逐条列出入口类别和两端的位置。每端依次记录地块编号、地图横坐标、地图纵坐标和高度。制图程序会检查地块边界、高度与重复登记。地图只用这些位置预览地形，行程规划从步行登记表读取通行方向与条件。

在制作环境中安装 `elden-ring-path-authoring[terrain]` 后，运行下面的命令。制图工具要读取完整的导航网格，因此输出目录必须是新目录，避免把旧地块一起装入新包。

```powershell
python -I -B -X utf8 -m cartography.geometry.terrain_index --physical ./physical --survey ./survey --runtime ./runtime/data --data ./data --waypoints ./waypoint-review.json --output ./terrain --workers 4
```

- `physical/full.json` 登记每块地形的来源摘要和面数。`physical/cache` 按地块编号保存网格。每份网格含顶点、面顶点数、面中心和来源摘要，分别对应 `flat`、`count`、`cent`、`digest`。
- `survey/calibration.json` 登记可见地块、底图边界和高度范围。`survey/all-results.json` 记录审核过的对象摘要、压缩字节数、层数与需要按厘米网格重算的高度层。制图工具会逐块复算并逐项核对，所有项目通过后才写出索引。
- `runtime/data` 提供 `player-sources.json` 和 `player-guide.json`。赐福定位沿用正式实体记录、神授桥的两种王城状态和审核过的补正资料。工具会核对地块归属与底图上的实际位置。如果地点所在的地块缺少导航网格，索引就不为该地点指定地形。

`index.json` 中的 `tiles` 按地块编号排序。每个地块的 `frame` 对应原场景坐标原点，`point` 对应压缩对象的局部原点。两者都已计入底图裁切偏移。绘制折线时，从 `point` 起向右加横坐标，向上加纵坐标。每个坐标单位对应原图一个像素。室外地块的 `alternate` 表示同一位置的场景变体。王城和灰城分别使用独立的场景编号。

工具按每个导航面的中心高度把地面划入十二米一层的高度区间，并按两米间隔计算等高线。每层依次保存高度下界、多边形环和等高折线。填充地面时应按奇偶规则保留内部空洞。`objects` 目录以压缩后的内容摘要命名，相同内容共用一个文件。`graces` 把赐福编号映射到地块编号和原始高度，供查看单一地点时定位。

室外和地底的地形文件另存 `relief`。它与高度层逐项对应，每项包含采样网格和等高折线的实际高度。制图程序会先复现原始轮廓的压缩文件并核对摘要，再加入高度资料。每条等高折线上的所有端点必须对应同一高度。

采样网格按顺序保存起点的两个水平坐标、列数、行数和编码后的字节。制图程序从起点开始沿两个坐标轴每隔两米采样，按行存储，重叠处取该层的最高面。零值表示该点没有测得高度。解码时将非零字节除以四，再加上该层下界减去二十四米，就能得到采样点的高度。没有格点落入的窄台保留原始轮廓，网格记为 `null`。

检查仓的[地形和落脚点用例](../../../README.md#工具测试)会用合成网格复查分层和底图定位，并验证制作程序能否拒绝错误输入。
