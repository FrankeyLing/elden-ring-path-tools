# 从原始资料制作路线

如果只需要试装[荒废废墟的地窖](../examples/forsaken-ruins/)，可用现成配方直接制作候选。从原始资料重建整个目录时，需要另外安装这里的制作组件。制作组件 `1.0.0a102` 与工具包 `1.0.0a108` 配套使用，可从工具仓运行 `python -I build_wheel.py --project authoring --out ./dist` 生成。两个入口都通过 `scripts.artifact_snapshot` 封存候选，只有维护命令可以切换玩家正在使用的版本。

如需为地图制作连续缩放时显示的地面和等高线，请参阅[地形轮廓与两米等高线](cartography/geometry/README.md#地形轮廓与两米等高线)。

## 输入与记录身份

制作组件通过工具包的 `scripts.acquisition_execution.read_json` 读取普通文本记录。游戏参数读取器需要保存原始文件的字节摘要，所以会直接读取原件。两种输入都使用程序包 `scripts.snapshot_reader` 中的 `canonical_text` 与 `content_digest` 生成规范文本及内容摘要。通行条件按原端点顺序匹配，详见[排水通道的路线核对](cartography/acquisition/README.md)。

## 原始输入和输出目录

请先准备独立的制作副本，保留游戏资料的只读解包目录。命令会在制作副本里更新路网和查询库，因此应从未改动的资料重新复制工作区来复现第一次制作。

| 路径 | 预期内容 |
| --- | --- |
| `working/data/v1/entities` | 路线声明、来源、正式语义复核、物品目录、位置与领取端点 |
| `working/data/v1/entities/boss-remembrance-pairs.json` | [事件读取器](../events/)生成的首领与追忆关系，目录会沿两个方向保留同一份证据。 |
| `working/data/v1/central-integration` | 原生资料的登记摘要、位置关系和人工撤回记录 |
| `working/data/v1/packages/manifest.json` | 分包清单和带时区的固定发布时间 |
| `working/data/maintenance/impact-rules.json` | 当前规则版本 |
| `working/.local-work/route-evidence-article-text`、`working/.local-work/route-evidence-article-blocks` | 只读的来源文字和引用段落 |
| `game/extracted` | 登记过的原生地图和物品参数文件 |

## 复现步骤

制作程序会按 `cartography/projection.py` 中的 `_RULE_MODULES` 清单读取已安装的模块文件，并把文件名、长度和内容摘要计入规则版本。修改这些源文件中的注释也会改变摘要。安装新包后，请在新进程中运行复核，以便重新计算规则版本并更新受影响的缓存。

在本目录中执行以下 PowerShell 命令。安装包目录须含 `requirements.txt` 中指定的三个发行包。Python 会在隔离模式下运行，制作副本里只需要输入资料。

```powershell
python -m venv .venv
$python = (Resolve-Path .venv/Scripts/python.exe).Path
& $python -m pip install --no-index --find-links ./packages --require-hashes -r requirements.txt
& $python -I -B -X utf8 -m cartography --root ./working --game-snapshot ./game
```

命令最后一行的 `candidateManifest` 指向候选清单。测试人员可以把这份清单交给[试装命令](../README.md)，再用与候选版本相符的案例验收。若输入被撤回，请查阅[来源核对、地图校准与物品目录](cartography/)的记录。

完成目录编译后，可以用[地图核验命令](cartography/geometry/)定位每个物品的原始场景、图钉与步行终点。

## 代码许可

路线制作组件采用 [MIT(麻省理工学院许可证, Massachusetts Institute of Technology License, 保留版权及许可声明即可修改和分发代码)](LICENSE)。第三方依赖保留各自的许可条款。地图底图、游戏素材和在线提供的资料另有使用范围。
