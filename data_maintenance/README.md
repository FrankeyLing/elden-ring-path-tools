# 托莉娜剑 · 版本切换与恢复

[试装样例](../examples/forsaken-ruins/)记录了入口封印、石门和领取点。维护程序会先核对本地的通行规则、候选清单和测试报告，再把准备结果写入 `prepared-receipt.json`。如果有人在验收后修改了文件，核对时就会报出不一致的项目。

| 操作场景 | 命令 | 核查位置 |
| --- | --- | --- |
| 空目录第一次启用 | `python -I -m scripts.data_change initialize --help` | 首次启用后，`inspect` 返回的序号为 1 |
| 已启用旧版，需要换版 | `python -I -m scripts.data_change activate --help` | `--expected-active` 指向开始试装前保存的版本，防止覆盖其他批次 |
| 换回已验证的旧版 | `python -I -m scripts.data_change rollback --help` | 回退记录会指向旧内容，并分配新的启用序号 |
| 切换时意外中断 | `python -I -m scripts.data_change recover --help` | 核查 `.local-work/data-maintenance` 下的事务记录和活动清单 |

试装的完整命令见[开发工具首页](../README.md)。验收报告只对写入报告的那份计划有效。出现版本冲突时，应从当前启用版本重新生成计划并验收。
