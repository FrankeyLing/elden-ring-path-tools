# 试装目录制作

制作命令会从冻结的玩家目录、路线索引和地图登记表提取地点与奖励。运行环境需要 Node.js 22.18 或更新版本，并须安装 `@elden-ring-path/program` 的 `1.0.0-alpha.9` 版本。可以把本目录复制到独立工作目录，从本机安装包安装程序依赖，再执行命令。

```sh
npm install --offline --no-save --ignore-scripts --no-fund --no-audit ./elden-ring-path-program-1.0.0-alpha.9.tgz
node --test compile.test.mjs
node compile.mjs ./input/data ./all.json
```

制作器会先核对物品和来源的双向引用，并检查每个地点的标记是否落在对应底图内。地下底图保留原有裁切与拼接偏移。缺少定位的赐福只保留名称和区域。验收时，可以用“熏火教堂”检查同名赐福有无被误合并。

## 逐件筛选

维护者先用 `all.json` 完成[地图核验](../authoring/cartography/geometry/)和[逐件核查](../evidence/)，将两份报告分别写入 `geometry` 与 `review` 目录。随后用同一批输入生成内部试装目录。筛选命令会复算原目录的摘要，并核对报告中的物品编号、地点、路线、领取记录和奖励。报告与输入不一致时，命令会退出。

```sh
node compile.mjs ./input/data ./catalog.json --evidence ./review --geometry ./geometry
python -I -m scripts.build_route_packs --root ./input --output ./candidate --catalog ./catalog.json --audit ./geometry --program-version 1.0.0-alpha.9
```

如果两个地点共用一条路线，但只有东侧可取头盔，制作器会把头盔写进东侧地点的 `eligibleItems`。玩家查询头盔时，程序只会列出东侧。回归用例会交换两个地点的奖励并重算筛选文件的摘要，检查制作器能否从逐件记录中发现错配。

## 地图核验与赐福

带地图复核记录的候选须指定 `--audit`，参数指向[地图核验](../authoring/)输出的目录。装包器核对版本、未压缩目录摘要、拒绝数以及地点、路线、坐标变换三份报告的摘要，再把汇总报告摘要写入候选清单。在本机试装中，当前规则只覆盖经过交叉核对并有地图位置的室外赐福。其余赐福的传送资格保留为未核实。程序必须核对本周目的两端点亮记录与玩家对本次传送条件的确认。

## 试装范围

目录保留本机试装所需的名称、获取方式、地点和指引。制作器会列出待查位置、存档位置和路线未到达目的地的记录数。候选中的 `recorded` 表示记录了中间衔接，例如托莉娜剑的雕像、楼梯和石门。检查人员须逐处核对通行条件。

制作器将三份输入的摘要写入目录。装包前会重新核对这三份文件，只要文件字节发生变化，装包就会停止。出错后应对照目录中的 `inputs` 重新检查冻结目录。新生成的清单只允许内部试装。
