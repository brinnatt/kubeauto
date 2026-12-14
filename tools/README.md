# 独立工具：生产使用指南

这里的 11 个工具分别交付为独立命令，可按任务单独使用。先选择下表中的工具，再按其 README 的生产主线准备输入、预检、执行和复验。数据库备份、集群部署、网络策略和镜像分发各有自己的配置，不能互相替代。

## 按生产任务进入

| 你要完成的任务 | 专属 README | 完整实例 | 典型场景 |
| --- | --- | --- | --- |
| 定位网络间歇故障、留存变更前后测量 | [NetCheckCli](docs/NetCheckCli/README.md) | [生产实例](docs/NetCheckCli/netcheck-example.md) | ICMP 与 TCP 同测、长时间观测、网段分批、JSON 采集 |
| 为员工开通、查询、撤销 VPN 证书 | [OvpnUserCli](docs/OvpnUserCli/README.md) | [生产实例](docs/OvpnUserCli/ovpnuser-example.md) | 签发交付、离职吊销、CRL 补生成、重新签发 |
| 限制访问节点或 Pod 端口的来源 | [CalicoPolicyCli](docs/CalicoPolicyCli/README.md) | [生产实例](docs/CalicoPolicyCli/calicopolicy-example.md) | 节点监控端口、普通 Pod、两层联动、备份与撤回 |
| 备份 Kubernetes 配置或迁到新命名空间 | [KubeBackupCli](docs/KubeBackupCli/README.md) | [生产实例](docs/KubeBackupCli/kubebackup-example.md) | 业务配置备份、CRD、灾备恢复、镜像与环境改写 |
| 将容器镜像带入离线节点 | [KubePublishCli](docs/KubePublishCli/README.md) | [生产实例](docs/KubePublishCli/kubepublish-example.md) | 下载打包、离线分发、Docker→containerd、限定删除 |
| 部署或运维独立 Kafka KRaft 集群 | [KafkaCli](docs/KafkaCli/README.md) | [生产实例](docs/KafkaCli/kafka-example.md) | Controller/Broker 分离、Topic、消息验证、Broker 下线 |
| 把 MySQL 业务库迁到新实例 | [MigrationCli](docs/MigrationCli/README.md) | [生产实例](docs/MigrationCli/migration-example.md) | 单库、多库限并发、仅结构、GTID 目标、失败重试 |
| 做 MySQL 物理备份和时间点恢复 | [MyBackupCli](docs/MyBackupCli/README.md) | [生产实例](docs/MyBackupCli/mybackup-example.md) | 全备/增量/binlog、容器/二进制、主从隔离恢复 |
| 做 MySQL SQL 归档和每日定时备份 | [MyLogiBackupCli](docs/MyLogiBackupCli/README.md) | [生产实例](docs/MyLogiBackupCli/mylogibackup-example.md) | 库范围、三种压缩、timer、隔离恢复验证 |
| 部署或巡检 StarRocks 二进制集群 | [StarCli](docs/StarCli/README.md) | [生产实例](docs/StarCli/starcli-example.md) | 三 FE+BE、追加 FE/BE、CN 边界、FE 日志容量 |
| 把 StarRocks 普通内表迁到另一集群 | [StarMigrtCli](docs/StarMigrtCli/README.md) | [生产实例](docs/StarMigrtCli/starmigrt-example.md) | 停写全量、选库表、库名改写、gzip、结构/数据分开 |

另有 [StarRocks Compose 部署手册](starrocks/starrocks-3.5.7/README.md)，属于容器部署方案，与 StarCli 二进制部署分开使用。Compose 内部初始化脚本不是供客户独立调用的 CLI。

## 第一次使用：先确认程序与执行位置

文档以已安装到 PATH 的大写命令为例。请先从交付清单核对操作系统、CPU 架构和文件 SHA256，再安装相应程序；冻结文件直接执行。以下以 StarCli 为例，其它工具替换名称：

```bash
command -v StarCli
sha256sum /usr/local/bin/StarCli
/usr/local/bin/StarCli --help
```

路径以实际安装位置为准。源码更新不会自动更新生产上的冻结程序；遇到文档参数无法识别，先核对程序身份。源码运行时在仓库根目录把命令替换为 `python3 tools/<所属目录>/<工具名>.py`，例如 `python3 tools/starrocks/StarCli.py --help`。源码依赖见各 README；不要为了一个工具安装整套 kubeauto 运行环境。

| 执行位置 | 操作前必须明确 |
| --- | --- |
| 运维机直接执行 | kubeconfig、证书、备份文件、客户端和输出路径均属于这台机器；NetCheck 测量这台机器的网络 |
| 数据库宿主机 | 物理备份还需读本地数据文件、socket，并管理真实服务或容器；能 SQL 登录不代表路径正确 |
| 独立工具容器 | 显式提供配置、凭据、归档、外部命令和挂载；容器里的 localhost、文件路径、systemd 与宿主机不同 |
| StarCli/KafkaCli 经 SSH | 安装包、JDK、服务用户、数据目录属于目标节点；SSH 地址与服务宣告地址分开填写 |

示例使用 `example.internal`、`192.0.2.0/24` 等文档地址，必须替换为客户资产清单中的实值。所有命令样例均是操作模板，本次文档编写没有在客户生产执行这些命令。

## 如何选择一条完整操作路径

首次实施按“准备 → 推荐主线 → 成功判断”阅读；日常值班从各文档的任务表直接进入；调整参数时查“参数组合”和当前程序的子命令帮助。每次操作记录目标、程序摘要、脱敏配置、退出码、输出文件及业务复验结果。

变更前保留当前配置和可用恢复点。预检通过只表示相应前置满足；部署还要查成员和业务，备份还要做恢复读回，网络策略还要从允许和拒绝两侧测通。非零退出或连接中断时，先确定哪些动作已经完成，再恢复或重试；不要把“没有看到成功输出”直接当作“现场没有变化”。各 README 明确部分完成时的处理方法。

密码、私钥、SQL 备份和 Secret 清单使用受控目录及权限，按客户保留周期归档。优先使用各工具已支持的交互、受限文件或秘密注入方式。退出 shell、`sudo`、systemd 和 SSH 都可能改变环境变量，不能假定调用端的凭据和路径自动传递到下一执行环境。

## 文件怎么准备，结果怎么接入值班流程

先分清参数指向的是**输入**还是**输出**。输入要按手册准备内容并核对权限；输出由工具生成，准备父目录即可，不要预先手写“成功报告”。同为 JSON，配置、补丁、迁移计划和巡检结果也不能互换。以下入口给出具体文件、命令和判据：

| 客户疑问 | 直接查看 |
| --- | --- |
| 网络巡检的 JSON 怎么写、怎么告警？ | [NetCheck：输出格式、通过/失败示例与采集脚本](docs/NetCheckCli/README.md#生成-json-并接入自动巡检)，JSON 由工具写入 |
| VPN 给员工交付哪些文件？吊销后能否立即断线？ | [OvpnUser：证书、配置与真实连接验收](docs/OvpnUserCli/README.md#客户拿到哪些文件如何验收) |
| 策略 apply 成功，怎样证明真的拦住了？ | [Calico：变更前基线和允许/拒绝两端验证](docs/CalicoPolicyCli/README.md#怎样验证真正允许和拒绝了流量) |
| 恢复时的调度 JSON 谁来写，怎样确认已生效？ | [KubeBackup：补丁文件与 Deployment 读回](docs/KubeBackupCli/README.md#把调度补丁保存成文件并核对恢复结果) |
| 镜像 tar、文件摘要和节点上的镜像如何对应？ | [KubePublish：交付清单与各节点读回](docs/KubePublishCli/README.md#从交付包到节点读回的交接清单) |
| Kafka 的 properties 和指标 JSON 有什么区别？ | [Kafka：认证输入与采集结果判据](docs/KafkaCli/README.md#准备客户端认证文件读懂巡检-json) |
| MySQL 迁移报告成功，是否可以直接切流？ | [Migration：本轮报告与业务切换条件](docs/MigrationCli/README.md#读取迁移报告决定能否切换) |
| 物理恢复计划为 READY，是否已恢复？ | [MyBackup：计划输出与正式恢复读回](docs/MyBackupCli/README.md#恢复计划是输出不是客户手写配置) |
| 手工逻辑备份成功，如何保证每日计划沿用同一范围？ | [MyLogiBackup：预检、备份、timer 安装与读回](docs/MyLogiBackupCli/README.md#把一次成功备份完整带入每日计划) |
| StarRocks 值班查状态，需要哪些配置？ | [StarCli：最小状态配置与结果含义](docs/StarCli/README.md#值班只查状态配置文件和结果怎么读) |
| StarRocks 结构和数据分开迁，如何衔接？ | [StarMigrt：四步文件交接与最终内容验证](docs/StarMigrtCli/README.md#分两次交付结构与数据) |

“命令执行成功”“检查通过”“可以切业务”是不同阶段：保存本轮命令和真实退出码，确认输出属于本轮、对象和范围正确，再完成各 README 要求的业务复验。文件缺失、报告损坏或中断不能按成功处理；含部分提交的迁移/部署先核实状态，再决定恢复或重试。

## 版本和验证边界

参数回归覆盖的是已登记的命令上下文、默认/非默认行为和拒绝边界，生产能力还受对应版本、系统、拓扑和依赖限制。各专属 README 列出适用边界；不能由全部参数已回归推导出任意参数组合或任意上游版本都适用。使用已交付清单与其配套手册，不把开发分支当成新发行包。

深入机制和操作条件可查 [通用运维手册](operations-manual.md)、[MySQL 运维手册](mysqltools/operations-manual.md)、[StarRocks 机制说明](starrocks/starrocks_mechanism.md)。各工具保留官方资料链接，便于核对现场版本。

## 维护与新增工具入口

本节面向维护者；客户使用入口是上面的任务表。

| 内容 | 单一归属 | 变更时同步事项 |
| --- | --- | --- |
| 独立实现、实际参数与帮助 | 每个 `.py` CLI | 独立依赖、各级帮助、配置优先级、拒绝条件 |
| 客户操作路径 | `tools/docs/<工具名>/README.md` | 场景命令、输入、判断、失败/恢复、版本和官方来源；在本页登记导航 |
| 深入机制或跨工具专题 | 现有 `operations-manual.md` 等 | 专属 README 精确链接，避免复制两份恢复规程 |
| 能力/参数验收 | [工具矩阵](../tests/tools-test-matrix.yaml)、[参数清单](../tests/tools-parameter-coverage.json) | 按 [独立工具契约](../AGENTS.md#independent-tools-boundary-and-delivery-path) 与 [测试执行契约](../tests/README.md#test-gate-change-protocol) 复用未受影响证据 |
| 自动化与证据 | [固定 runner](../tests/run_tools_regression.sh)、`tests/evidence/` | 原始日志、输入身份、durable rc、成功/清理标记；不以帮助成功替代业务验收 |

新增工具先确定独立职责、依赖与配置入口，再添加专属 README 和同目录的 `*-example.md`。实例沿一个客户任务给出完整输入、连续步骤、结果和恢复；README 保留全参数的场景化参考，两者互链，并在上表同时登记。每个公开参数都要落到具体场景：必需项写入完整命令，可选项在样例下用列表解释何时追加、填写样例、联用与互斥；各级子命令、别名、位置参数及特殊帮助也不能遗漏。参数速查表只辅助检索，不替代场景用法。推荐依次写“用途与边界、任务索引、首次准备、完整生产主线、其它场景、参数组合、故障与恢复、版本及官方依据”；按工具实际机制调整，不能只复制模板。场景变更先评审所属矩阵，再按固定阶梯验证；纯文档更新按[文档质量标准](../docs/documentation-quality-standard.md)检查内容、链接和命令，不自动启动实验室或全工具回归。

定位既有开发与回归时，在工具矩阵按下列 ID 搜索；对应项给出固定命令、预期标记与证据，不自行拼接现场测试命令。

| 工具 | 业务矩阵 ID 前缀 | 参数条目 |
| --- | --- | --- |
| NetCheckCli | TL-NET- | TL-PAR-01 |
| OvpnUserCli | TL-OVPN- | TL-PAR-02 |
| CalicoPolicyCli | TL-CAL- | TL-PAR-03 |
| KubeBackupCli | TL-KB- | TL-PAR-04 |
| KubePublishCli | TL-KP- | TL-PAR-05 |
| KafkaCli | TL-KAF- | TL-PAR-06 |
| MigrationCli | TL-MIG- | TL-PAR-07 |
| MyBackupCli | TL-MBK- | TL-PAR-08 |
| MyLogiBackupCli | TL-MLB- | TL-PAR-09 |
| StarCli | TL-SR- | TL-PAR-10 |
| StarMigrtCli | TL-SD- | TL-PAR-11 |

跨工具边界与最终汇总归 TL-X-、TL-PAR-12。需要查询当前验收状态时使用 `bash tests/run_tools_regression.sh --status`，该查询不启动业务回归。
