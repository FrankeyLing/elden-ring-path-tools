# 试装目录制作

制作命令会从冻结的玩家目录、路线索引和地图登记表提取地点与奖励。运行环境需要 Node.js 22.18 或更新版本，并须安装 `@elden-ring-path/program` 的 `1.0.0-alpha.4` 版本。可以把本目录复制到独立工作目录，从本机安装包安装程序依赖，再执行命令。

```sh
npm install --offline --no-save --ignore-scripts --no-fund --no-audit ./elden-ring-path-program-1.0.0-alpha.4.tgz
node compile.mjs ./input/data ./catalog.json
python -I -m scripts.build_route_packs --root ./input --output ./candidate --catalog ./catalog.json --program-version 1.0.0-alpha.4
```

制作器会先核对物品和来源的双向引用，并检查每个地点的标记是否落在对应底图内。地下底图保留原有裁切与拼接偏移。缺少定位的赐福只保留名称和区域。验收时，可以用“熏火教堂”检查同名赐福有无被误合并。

## 试装范围

目录保留本机试装所需的名称、获取方式、地点和指引。制作器会列出待查位置、存档位置和路线未到达目的地的记录数。候选中的 `recorded` 表示记录了中间衔接，例如托莉娜剑的雕像、楼梯和石门。检查人员须逐处核对通行条件。

制作器将三份输入的摘要写入目录。装包前会重新核对这三份文件，只要文件字节发生变化，装包就会停止。出错后应对照目录中的 `inputs` 重新检查冻结目录。新生成的清单只允许内部试装。
