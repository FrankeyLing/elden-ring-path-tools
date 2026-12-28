# 交界地行路图 · 开发工具

制作人员可以在空目录里试装一份路线资料，核对玩家会经过哪扇门、在哪一步会用掉钥匙。制作命令只生成候选版本。要让玩家读到新版本，维护人员必须先用独立的测试程序验收，再把报告交给维护命令。

## 地图与步行路线

制包时，程序会先核对原目录和底图的摘要，再把复核过的赐福位置、旧链接和整张底图的裁切偏移写入玩家包。地图上的每个取物点都从原始像素重新定位，因此重复制作时不会再次平移。新增通道沿用原有的方向核验和指引生成流程。每个方向都必须有自己的步行轨迹，反向通行也要单独核准。登记表可以在相应方向的 `notice` 中写明单向跳落的最大落差、补充生命的时机或穿过联机雾墙的操作。只有 `requires` 中的条件才参与通行判断。

王城和灰城的东墙在地图上重叠。登记王城东墙时，进出两段都必须指向化灰前的王城场景，且保留入口确认。装包程序会拒绝缺少确认或经过灰城的记录。通往黄金树大教堂的树根路段须同时登记王城入口和教堂战场的通行条件。制包时，程序会把沿途封印与登记的条件合并到同一条路线中。

禁域和王城之间的长桥有两部升降机。装包程序会把两端站位换算到同一坐标系，再检查平台的行驶方向。塔内的上层和下层各有一根召回拉杆，玩家地图只显示登梯处对应的拉杆。

如果升降机出口接着台阶，装包程序会按行程记录核对台阶所在的完整地块编号。碰撞文件名中如果也包含地块编号，两处记录必须一致。台阶没有可供转向的导航边，所以程序会保留实测方向，禁止在台阶上自动接入其他路线。

[取物路线复核](scripts/surveyed_pickups.py)会核对原路线的摘要、出发赐福和同一站位上的全部奖励。调整接缝或跳落位置时，复核人员必须保留起终点和原有地形面。如果原始轨迹已经包含梯子，复核表就用 `ladderEvents` 按顺序登记每次攀爬的场景、实体、事件和方向，沿用原件中的轨迹与指引。如果现场有已登记的梯子但原件把它记成了下落，可以用 `ladder` 记录替换一处原生下落。复核记录中的 `retained` 要分别写明从起点和终点向梯子方向保留了多少个地形面。梯子两端各自最多可以改动三个地形面，附近伏击的触发位置必须保持不变。分包程序会重新核验通行方向，并把指引和接续凭据绑定到实际发布的轨迹。单向跳落会阻止玩家沿原路跳回上层。

如果两次动作之间的落脚点和出发点完全重合，制包程序就可以按已核对的[原地站位记录](scripts/README.md#取物路线的原地站位)更正里程和落脚提示。玩家保存的进度仍会指向原来的步骤。仅登记地点的路线保留原来的通行等级。

如果原始轨迹登记了史东薇尔正门的铁闸，制包程序就会把升闸条件写入对应的取物路线或赐福路线。遇到未识别的铁闸或拉杆编号，制包程序会报错。

如果路线穿过首领战场，制包程序会把战场的解锁条件和沿途门禁合并到同一条路线中。例如，从葛瑞克的战场前往城外时，程序会逐段核对首领和城门的状态。新增赐福的每条进出路线都必须带齐解锁条件。如果有遗漏，程序就会停止制包并报告赐福编号。

## 构建与核对

构建工具包时，程序会先比对包版本、候选清单中的制作版本和荒废废墟的样例配方。三处必须一致，样例才能通过试装。

在工具仓根目录运行 `python -I build_wheel.py --out ./dist`。同一条命令也可用 `--project` 指定玩家程序仓或本仓的 `authoring` 目录，每次构建一个安装包。构建机应已准备好 Git、uv 和构建依赖的离线缓存。构建命令会从当前提交提取已登记的模块，在临时目录生成安装包，并逐件核对模块和许可证。归档时间固定为 1980 年 1 月 1 日，所以只改说明或锁定文件时，重新构建的安装包摘要会保持不变。如果输出目录里已有同名安装包，构建就会停止，已有文件保持原样。

[制作组件](authoring/)与版本维护命令都通过已安装的程序包计算内容摘要。相同记录在两处有相同的字节表示，非有限数值会在签收前触发错误。

## 离线安装

安装需要 Python 3.12 或更新版本。请把程序包 `1.0.0a7` 和工具包 `1.0.0a42` 放进指定的安装包目录。示例用 PowerShell 从本地目录安装。

```powershell
python -m venv .venv
$python = (Resolve-Path .venv/Scripts/python.exe).Path
& $python -m pip install --no-index --find-links ./packages --require-hashes -r requirements.txt
```

## 史东薇尔城 · 接肢的追忆

[事件读取器](events/)按地图和调用位置核对发奖与教程指令。以葛瑞克为例，击败标志 `9101` 触发掉落表第 `10010` 行，追忆出自紧接着的第 `10011` 行。制作人员可以从导出的关联记录查到这次调用、首领血条和掉落栏位。

## 蒙流洞窟 · 帕奇的皮革套装

[逐件核查工具](evidence/)会核对事件、掉落行、地图物件及领取动作。以蒙流洞窟为例，开箱后帕奇才会出现，所以核查工具会沿宝箱触发标志找到帕奇的角色编号，再核对掉落物。制作人员可以从报告里查到每条取法的限制和待补证据。

## 盖利德 · 荒废废墟 · 托莉娜剑

[托莉娜剑的地窖入口](examples/forsaken-ruins/)用一段简化路网区分白雾和石门。试装目录须独立于样例目录。以下命令会核对配方列出的内容摘要，再生成候选和首次试装计划。

```powershell
$root = (New-Item -ItemType Directory -Path trial).FullName
$config = (Resolve-Path examples/forsaken-ruins/config.json).Path
$path = & $python -I -m scripts.stage_candidate --root $root --recipe examples/forsaken-ruins/recipe.json
$candidate = Join-Path $root $path
& $python -I -m scripts.data_change plan-install --root $root --candidate $candidate --config $config --out "$root/plan.json" --batch-id ruins-first
```

独立测试程序会读取同一份候选、计划和设置，并将报告保存为 `trial/acceptance.json`。[维护命令](data_maintenance/)会按规则版本和试装范围核对[场景清单](data_maintenance/)，再逐项核对报告里的版本、文件摘要和实际结果。试装通过后，才能用下面的命令启用候选。

```powershell
& $python -I -m scripts.data_change prepare --root $root --config $config --plan "$root/plan.json" --staging "$root/review" --acceptance "$root/acceptance.json"
& $python -I -m scripts.data_change initialize --root $root --config $config --prepared "$root/review/prepared-receipt.json"
& $python -I -m scripts.data_change inspect --root $root --config $config --batch-id ruins-first
```

## 从赐福到领取地点

在 Windows 上逐字节复刻第 35 版时，两次打包都请用 Python 3.12.16。Python 3.14.10 会改写压缩文件头的系统标记，连带改变路线索引里的文件摘要和整包清单。可用[发行检查](https://github.com/FrankeyLing/elden-ring-path-checks/blob/main/试装/发布同步.md)复核本机版和网站实际使用的清单。

已有完整地图和步行资料的安装目录可以用来制作静态分包。打包器按赐福起点分组，并把超过目标大小的单条路线独立装包。制作网页试装版时，先按[目录制作说明](catalog/)生成 `catalog.json`。打包器会核对三个输入文件的内容摘要，把目录压缩后写入清单，并登记解压后的准确字节数。

```powershell
& $python -I -m scripts.build_route_packs --root ./installation --output ./packed --program-version 1.0.0-alpha.43 --target 1048576 --catalog ./catalog.json --audit ./geometry --itineraries ./itineraries --connections ./connections
```

要提供折返与岔口预览，制作人员须按[路线核验说明](itineraries/)准备精选路线和连接证据。制作岔口时须输入同版的实测过点表及已核准的文件摘要，工具会核对玩家绕开障碍时经过的位置。打包器会逐条比对原路摘要、地形锚点和换层方向。

网站与离线版沿用同一条装配命令。制作网站资料时，须把私有资料仓同一版的 `publication.json`、`walk-review.json` 和 `waypoint-review.json` 放在同一个目录，并指定 `--player-only --publication ./publication.json`。工具会按交接版本核对目录摘要和完整物品清单。每件物品至少有一条可取得的路线或任务记录才能发布。装配时会核对清单中每层底图的来源、路径和内容摘要。网站和本机包都使用玩家指引登记的三张游戏底图。详见[发布输入](catalog/发布.md)。

内部试装使用空的输出目录，在上面的命令中加上 `--player-only --walk-review ./walk-review.json`。如果缺少路线复核文件，或文件与玩家快照不匹配，工具会在创建输出目录前停止。工具会保留已核验的目录、赐福间步行和旧书签映射。工具会按赐福登记表保留陨石坑出现后的改道。玩家只能沿登记方向走这些改道，因为地形变化后原路的岔口证据就失效了。工具会核对其余路线的换层证据，再用交付内容的摘要绑定对应的岔口记录。核查用的原表、地形面编号、旧搜索索引和目录以外的路线都留在制作环境。

工具会按沿途经过的导航面核对[瑟利亚的封印和返程](scripts/README.md#瑟利亚的封印和返程)及[海德要塞西方的地形](scripts/README.md#海德要塞西方的地形)。玩家包会沿用原路线编号，登记通行条件和经核实的返程距离。

内部试装也要把 `waypoint-review.json` 放在 `walk-review.json` 旁边。[赐福规则](scripts/grace_policy.py)从同一份路网读取传送资格与[途经地点](scripts/README.md#途经地点)。玩家从远处出发时，如果缺少逐步指引，地图可以列出核对过的途经地点。玩家必须确认本周目已点亮两端赐福且当前允许传送，规划器才会使用快速旅行。

玩家攻略中的[威达姆地下墓地](scripts/README.md#威达姆地下墓地的封印)缺少开门标记。工具核实雕像和雾门的事件后，会在两个步骤中写入同一标记，供玩家登记本周目的开门状态。

制作目录、标注路线和装包都从 [地图校准模块](scripts/map_calibration.py) 读取底图换算规则。跨图路线的每一段都会携带图层和底图原点。玩家端可以依次绘出换层前后的路线，并在两段之间断开连线。如果室内地图缺少校准依据，装包就会停止并报告地图编号。

同一对地点补齐地面轨迹后，制作人员要从复核表撤下该方向的旧参考和文字走法。制包时会按行走顺序核对每个场景的站位和换段动作，再把新路线交给原有的路线和接续证据写入流程。卡利亚城寨正门到城寨下部经过地图分块边界，城寨下部到上部要乘梯。两段在城寨下部的赐福接续。

禁域升降机的两根拉杆分处不同楼层。制作程序会核对上行方向、两根拉杆的高度和平台位置，将下层拉杆的塔内坐标写入换层记录的 `recall` 字段。若两根拉杆无法区分，制作就会中止。

清单中的 `projection: player` 标明了这份资料的内容范围。清单中的 `audience` 字段记录了资料的分发范围。`internal` 表示只供内部试装。

[命令目录](scripts/)列出了旧版迁移、离线调查、目录接入和故障排查入口。需要从游戏资料和来源证据重新制作路线时，请按[离线制作说明](authoring/)安装制作组件。

## 旧版资料的托管

如果几个版本共用一份底图，托管目录可以按文件内容保留一份副本。[旧版整理工具](stage_history.py)会核对每版公开清单、验收报告中的文件名集合和每个文件的内容摘要。旧版清单保留在原地址。Cloudflare Pages 会按[站内改写规则](https://developers.cloudflare.com/pages/configuration/redirects/#proxying)直接返回同一份文件，玩家程序可以继续使用原来的路径和摘要。

每个已发布版本都要提供原始公开包和对应的验收报告。输出目录必须是新目录。命令成功后，发布人员可以把当前版和回退版按原目录放入 `v`，并沿用站点原有的跨域访问设置。发布前应在预览站用旧版地址核对清单和文件内容，确认浏览器可以直接读取资源。

```sh
python -I -B stage_history.py --edition pack-a audit-a.json --edition pack-b audit-b.json --out site-data
```

## 代码许可

路线制作和维护工具采用 [MIT(麻省理工学院许可证, Massachusetts Institute of Technology License, 保留版权及许可声明即可修改和分发代码)](LICENSE)。第三方依赖保留各自的许可条款。地图底图、游戏素材和在线提供的资料另有使用范围。
