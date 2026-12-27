# 从史东薇尔城到宁姆格福

[制作命令](../../README.md)会把城内路线分配给史东薇尔城分包。离开城门、跨入另一处分包的边会进入桥接文件，玩家程序就可以把城门两侧的路线连接起来。

`calibration.py` 提供地图定位与显示位置共用的拟合计算。`display.py` 会根据确定的端点画出路线，如果定位缺失就记录缺口。请在 `data/v1/entities/route-display-geometry-v1.json` 查阅具体的路线状态，再按 `data/v1/packages/manifest.json` 中的来源摘要核对路网。

## 地图和落脚点的核验

制作人员应先[安装制作组件](../../README.md)，然后在空目录中保存核验结果。下例中的 `anchors` 必须来自与目录相同的冻结版本。`conversions` 包含地图转换表 `mapforgoblins-map-conversions-{base,dlc}-20260818.json` 及原版参数 `WorldMapLegacyConvParam.json`。每个场景输入目录都须用 `inventory.json` 登记相对路径和文件摘要。

```powershell
python -I -B -X utf8 -m cartography.geometry.audit --data ./data --catalog ./catalog.json --anchors ./anchors --tables ./conversions --scenes ./game --scenes ./supplement --out ./review
python -I -B -X utf8 ../../tests/test_placements.py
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
