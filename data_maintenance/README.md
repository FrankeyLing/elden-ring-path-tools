# 托莉娜剑 · 版本切换与恢复

[试装样例](../examples/forsaken-ruins/)记录了入口封印、石门和领取点。维护程序会先核对本地的通行规则、候选清单和测试报告，再把准备结果写入 `prepared-receipt.json`。如果有人在验收后修改了文件，核对时就会报出不一致的项目。

[签收程序](release_records.py)按规则版本和使用范围保存整组用例的内容摘要。荒废废墟的样例须包含四种开门情形，地图试装须包含王城与灰城两种状态。即使报告同时删掉用例和结果，剩下的用例也无法通过摘要核对。每个场景都要逐条核对通行边和阻断边。耗用钥匙的数量必须是整数，并与路线上的实际消耗一致。调整预期时，维护者应先独立核对测试仓的完整用例，再更新对应的摘要并重跑试装。

试装前，维护者要从已核验的安装包和测试仓取得三份摘要，写入配置的 `acceptanceRevisions`。测试仓的 `python -I -B scripts/check_release_candidate.py --scope fixture --print-revisions` 可列出样例所用的程序、工具和测试摘要。王城试装使用 `--scope trial`。工具会在生成报告、准备和启用时核对配置，并从封存文件重算节点、边、路线偏好和锚点数量。更换测试脚本或安装包后要重新核对配置。

| 操作场景 | 命令 | 核查位置 |
| --- | --- | --- |
| 空目录第一次启用 | `python -I -m scripts.data_change initialize --help` | 首次启用后，`inspect` 返回的序号为 1 |
| 已启用旧版，需要换版 | `python -I -m scripts.data_change activate --help` | `--expected-active` 指向开始试装前保存的版本，防止覆盖其他批次 |
| 换回已验证的旧版 | `python -I -m scripts.data_change rollback --help` | 回退记录会指向旧内容，并分配新的启用序号 |
| 切换时意外中断 | `python -I -m scripts.data_change recover --help` | 核查 `.local-work/data-maintenance` 下的事务记录和活动清单 |

试装的完整命令见[开发工具首页](../README.md)。验收报告只对写入报告的那份计划有效。出现版本冲突时，应从当前启用版本重新生成计划并验收。
