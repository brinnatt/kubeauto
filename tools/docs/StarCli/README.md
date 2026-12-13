# StarCli：StarRocks 部署、配置维护、启停与日志治理

[返回工具导航](../../README.md) · [生产实践示例](starcli-example.md) · [源码](../../starrocks/StarCli.py) · [日志运维专题](../../operations-manual.md#starclife-日志容量与审计留存) · [机制说明](../../starrocks/starrocks_mechanism.md)

面向 StarRocks 管理员，在已解压的安装包上部署 FE、BE 或 CN，并管理服务及集群成员。本文先给出三 FE、三 BE 的存算一体主线，再说明扩节点、只读巡检与日志容量。存算分离还需要对象存储和 FE 存储卷配置，不能只启动 CN 就视为部署完成。

已有实例需要改配置或正常启停时，直接进入[配置调整与日常生命周期](#已有实例配置调整与日常生命周期)，先建立完整成员清单，再预览、执行和验证。该维护入口的支持范围为 3.5.14、Linux amd64、StarCli 创建的 systemd 服务。


阅读导航：

- [生产实践示例](starcli-example.md)
- [选择场景](#选择场景)
- [准备主机、路径和端口](#准备主机路径和端口)
- [主线一：首台 FE 与初始认证](#主线一首台-fe-与初始认证)
- [主线二：两台 Follower 与三台 BE](#主线二两台-follower-与三台-be)
- [值班只查状态配置文件和结果怎么读](#值班只查状态配置文件和结果怎么读)
- [CN 与 FQDN 的专项边界](#cn-与-fqdn-的专项边界)
- [FE 日志容量：部署策略与只读诊断](#fe-日志容量部署策略与只读诊断)
- [幂等、失败与退役](#幂等失败与退役)
- [已有实例：配置调整与日常生命周期](#已有实例配置调整与日常生命周期)
- [参数组合速查](#参数组合速查)
- [官方与验证依据](#官方与验证依据)

## 选择场景

| 需求 | 使用路径 |
| --- | --- |
| 新建三节点生产集群 | 每台部署 FE，完成三成员后每台部署 BE，核对业务读写 |
| 新增 FE Follower | 新节点空 meta + helper-address + 原 FE 认证 |
| 新增 BE | 新节点独立 storage-root-path + 原 FE 地址；等待 tablet 分布 |
| CN 计算节点 | 已规划的 shared-data 集群 + CN；BE/CN 不在同机共存 |
| 日常健康查询 | 不带 deploy 的 status 专用配置 |
| 磁盘快速增长 | check-fe-logs，先辨日志类别、运行配置和真实文件系统 |
| 已有集群修改日志保留或其它静态配置 | [配置落盘、滚动生效与回退](#场景一已有三-fe-修改审计留存并逐台生效) |
| 逐台调 JVM、容量或其它允许不同的参数 | [节点差异与完整变更文件](#场景二按节点调整启动环境或容量参数) |
| 单节点或整个集群正常启停 | [在线单节点维护](#场景三只对一台-be-做日常启停)、[明确停服维护](#场景四单节点停服维护或集群整体停机后恢复) |
| 临时调整动态参数 | [FE 广播与运行值检查](#场景五在线临时调整动态参数)、[CN 参数与停服](#场景六已有-shared-data-fecn-的临时调参与停服维护) |
| 退役/重建 | 独立变更方案，clean/force 属破坏性生命周期操作 |

当前日志机制核对 StarRocks **3.5.12/3.5.14**，最新 FE/BE/CN 真实日志生命周期验证为 3.5.14、Linux amd64；其它历史版本保留各自验收身份。不要由一个角色或版本通过推定全部版本兼容。Compose 方案另见[专用手册](../../starrocks/starrocks-3.5.7/README.md)。

## 准备主机、路径和端口

各主机先准备固定版本、校验过摘要的官方安装包，解压到 `/usr/local/starrocks`，使其包含 `fe/`、`be/`；工具不下载包。准备兼容 JDK（本流程 17+）、系统依赖、MySQL 协议原生 `mysql` 客户端、服务用户/组 `starrocks`、目录权限与 systemd。源码需要 Python 3.9+ 和 `distro==1.9.0`；冻结程序仍需上述系统依赖。

下面用三台主机 `sr-01/02/03.example.internal`，同机各一 FE+BE。它节省主机但会叠加 CPU、内存、磁盘竞争；独立故障域按业务容量与可用性要求设计，不把三进程部署等同三故障域。优先让元数据、BE 数据、审计日志有明确磁盘预算。

| 角色 | 默认端口 | 关键路径与身份 |
| --- | --- | --- |
| FE | HTTP 8030、RPC 9020、SQL 9030、edit log 9010 | meta_dir，节点 IP/FQDN，日志目录 |
| BE | be 9060、HTTP 8040、heartbeat 9050、brpc 8060、starlet 9070 | storage_root_path，FE 中注册的 heartbeat 端点 |
| CN | be 9060、HTTP 8040、heartbeat 9050、brpc 8060 | CN 角色与存储卷/缓存规划；不能占用同机 BE |

节点互通及客户端端口放通按官方网络要求配置，不向非可信网络开放初始空口令 FE。`priority_networks` 选择实际 IPv4 服务网段；双网卡时务必明确，不能把 SSH 管理地址自动当作数据库身份。FQDN 模式必须事先保证所有节点稳定解析。

## 主线一：首台 FE 与初始认证

先由主机管理员核对 `/data` 是预期已挂载文件系统，当前容量、inode 和服务用户写权限满足预算。下列 JSON 保存为运维机 `/etc/starrocks/fe-01.json`、权限 `0600`，目录与 JDK 按目标主机实值调整。示例网段 `192.0.2.0/24` 必须替换。

```json
{
  "deploy": "fe",
  "starrocks_home": "/usr/local/starrocks",
  "meta_dir": "/data/starrocks-fe-meta",
  "java_home": "/usr/lib/jvm/java-17-openjdk",
  "priority_networks": "192.0.2.0/24",
  "default_replication_num": 3,
  "user": "starrocks",
  "group": "starrocks",
  "fe_log_min_free_mb": 20480,
  "fe_audit_expected_mount": "/data",
  "extra_config": {
    "audit_log_dir": "/data/starrocks-fe-audit",
    "audit_log_enable_compress": true,
    "audit_log_delete_age": "7d"
  }
}
```

`default_replication_num=3` 为新表默认副本数，不改变已有表，不表示 FE 数量；只有一台 BE 时不能据此成功建三副本表。日志 7d 是示例保留要求，需要更长审计期时先增加容量/归档，不能盲目缩短。

```bash
StarCli --config /etc/starrocks/fe-01.json \
  --target-host sr-01.example.internal --ssh-user root \
  --ssh-key /home/operator/.ssh/id_ed25519 --verify
```

首台新 FE 初始空密码只限受控初始化窗口。等待进程与 SQL 就绪；工具默认等待 FE SQL 就绪约 120 秒，超时先查目标服务日志、JDK、端口与磁盘，不能加 force 重建。首次成功后，通过受控编辑器在同一 JSON 增加 `root_password` 为新口令、`fe_host` 为 `127.0.0.1`、`fe_query_port` 为 9030，再执行：

```bash
StarCli --config /etc/starrocks/fe-01.json \
  --target-host sr-01.example.internal --ssh-user root \
  --ssh-key /home/operator/.ssh/id_ed25519 --setup
```

运行中的 FE 幂等跳过部署，setup 执行初始密码及部分全局变量设置；检查密码设置及每个变量的输出，再独立验证登录。它针对初始空密码，不是既有 root 密码轮换入口，也不是纯检查。后续连接使用新口令，禁止把明文密码写到共享命令行。当前工具 SQL 管理连接使用 root，`--user` 指的是 OS 服务用户，不能用它切换 SQL 账号。

## 主线二：两台 Follower 与三台 BE

基于首台配置分别准备 `fe-02.json`、`fe-03.json`：保持目标本机目录/日志策略，增加 `helper_address=sr-01.example.internal:9010`、`fe_host=sr-01.example.internal`、`fe_query_port=9030` 和已有 root_password。helper 使用 edit log 端口，fe_host 查询使用 SQL 端口，两者不能混用；新增 FE meta 必须为空且归新节点。

```bash
StarCli --config /etc/starrocks/fe-02.json --target-host sr-02.example.internal \
  --ssh-key /home/operator/.ssh/id_ed25519 --verify
StarCli --config /etc/starrocks/fe-03.json --target-host sr-03.example.internal \
  --ssh-key /home/operator/.ssh/id_ed25519 --verify
```

逐台核对加入及追赶，最终 `SHOW FRONTENDS` 应有三个 Alive 的 FE、一个 Leader、成员身份正确。多数派保护要求维护期间始终保留足够健康 FE；不要三台同时重启或同时更改配置。

BE 配置 `/etc/starrocks/be-01.json` 示例：

```json
{
  "deploy": "be",
  "starrocks_home": "/usr/local/starrocks",
  "storage_root_path": "/data/starrocks-be",
  "priority_networks": "192.0.2.0/24",
  "java_home": "/usr/lib/jvm/java-17-openjdk",
  "fe_host": "sr-01.example.internal",
  "fe_query_port": 9030,
  "root_password": "REPLACE_WITH_EXISTING_CONTROLLED_SECRET"
}
```

```bash
StarCli --config /etc/starrocks/be-01.json --target-host sr-01.example.internal \
  --ssh-key /home/operator/.ssh/id_ed25519 --verify
```

按每台路径准备 be-02/be-03 配置，对 sr-02/03 依次部署。多盘用引号保护的 `--storage-root-path '/data/disk1,medium:HDD;/data/disk2,medium:SSD'` 或对应 JSON 字符串，实际挂载、容量和服务用户权限先核对。不要让两个实例共用数据目录。

准备单独 `/etc/starrocks/status.json`，仅包含 fe_host、fe_query_port、root_password，**不含 deploy、setup、clean、force**：

```bash
StarCli --config /etc/starrocks/status.json --status
```

核对三个 BE Alive、磁盘容量和 tablet 状态，再通过专用验证库表完成写入、读取和副本核对。状态能查询不等于业务已恢复；示例数据/库表由 DBA 在确认专用后回收。新 BE 扩容沿相同配置主线，先查原集群健康、预留迁移空间，再等待数据分布并验证负载。

## 值班只查状态：配置文件和结果怎么读

值班人员只想确认成员，不应借用部署配置后猜哪些动作会运行。通过受控编辑器创建执行端 `/etc/starrocks/status.json`，权限 `0600`，内容完整示例如下；将占位口令替换为该集群已有受控密码，**不要原样使用占位值**：

```json
{
  "fe_host": "sr-01.example.internal",
  "fe_query_port": 9030,
  "root_password": "REPLACE_WITH_EXISTING_CONTROLLED_SECRET"
}
```

这是客户维护的输入配置，不是工具生成的报告。文件不含 deploy、setup、force 或 clean；在具有 mysql 客户端及 SQL 网络权限的运维机执行：

```bash
StarCli --config /etc/starrocks/status.json --status
```

此处不加 target-host，查询从运维机发起；fe_host 必须是运维机可达地址，不能照抄远程部署时代表目标本机的 `127.0.0.1`。通过 SSH 在节点执行时，连接与文件路径则属于那个目标节点，不能混用两种上下文。

status 依次展示 FRONTENDS、BACKENDS、COMPUTE NODES。按主线 shared-nothing 三节点布局核对：

| 输出 | 应核对什么 | 异常时停在哪里 |
| --- | --- | --- |
| FRONTENDS | 3 个预期 FE；Alive、角色及 Leader 信息正确，地址/端口与资产清单一致 | 缺成员或不存活先查该节点日志、磁盘和复制状态，不批量重启 |
| BACKENDS | 3 个预期 BE；Alive、磁盘容量与 tablet 分布符合部署和恢复状态 | 节点虽 Alive 但副本/容量异常时，不做退役或切流 |
| COMPUTE NODES | 本方案不部署 CN，空列表本身不算故障；shared-data 按其实际 CN 清单核对 | 不用增加 CN 来“消除空列表” |

这些是读回判断条件，不是工具保证所有部署都必须有三台。退出 0 只证明状态命令执行成功，仍须人工核对成员并用业务探针验证读写。不要向工单粘贴 status.json 中的密码。

同理，`--check-fe-logs` 的 `FE_LOG_CHECK` 是工具输出的诊断 JSON，客户无需提前编写。它检查的是指定 FE 本机目录和 SQL 运行值；`settings` 下各配置项的 `drift` 用于发现文件值与运行值不一致，`rotation_verified=false` 表示本轮只读检查没有制造轮转，不是“必须立刻重启”。需与退出码、异常说明及 `FE_LOG_CHECK_PASS` 一起判断，详见 [FE 日志容量与只读诊断](#fe-日志容量部署策略与只读诊断)。

## CN 与 FQDN 的专项边界

CN 目标机不得有 BE。本工具生成 CN 配置和加入成员，不自动完成 FE 的 run_mode、对象存储、存储卷、凭据及业务建表策略。实施前按[shared-data 官方部署](https://docs.starrocks.io/docs/deployment/shared_data/s3/)单独完成这些前提。基于 BE 配置另建 `/etc/starrocks/cn-01.json`，将 deploy 改为 cn、去掉 BE storage_root_path，保留实际 shared-data FE 地址/认证、安装/JDK 和节点网段，再在专用 CN 主机执行：

```bash
StarCli --config /etc/starrocks/cn-01.json --target-host cn-01.example.internal \
  --ssh-key /home/operator/.ssh/id_ed25519 --verify
```

随后核对 `SHOW COMPUTE NODES`、存储卷和真实写读。这个节点加入场景不作为从 shared-nothing 自动切换 shared-data 的方案。

使用 `--use-fqdn` 时，按官方 FQDN 模式要求预置 DNS/hostname；它可与 helper-address 同用，分别控制本机身份与加入入口。已有 IP 身份集群迁到 FQDN 是独立变更，不能靠给一个运行中节点追加开关自动完成。

## FE 日志容量：部署策略与只读诊断

`fe.audit.log` 记录接收 SQL 的 FE 上的审计 SQL，大批量 INSERT VALUES 会把长 VALUES 写入 Stmt。三台 FE 流量不同，日志增长可能相差很大。3.5.12/3.5.14 上游默认不压缩、保留 30d；普通 INFO/WARN 日志级别无法解决 SQL 审计增长。

StarCli 新安装推荐审计压缩和 7d，客户 extra_config 显式值优先。默认未指定外部路径仍落安装目录 fe/log；运行中旧部署幂等跳过，不会自动迁日志或改保留。`fe_audit_expected_mount` 验证实际挂载，`fe_log_min_free_mb` 默认 1024 MiB，仅检查当时余量，不是预留/配额。主线示例改为 20480 MiB；容量仍按每 FE 日峰值×保留天数，加活动文件/轮转与运维余量测算，不能先假定压缩比。

每个 FE 分别执行只读诊断，复用该节点部署 JSON 可保留部署类型，但不能再显式传部署/破坏性动作：

```bash
StarCli --config /etc/starrocks/fe-01.json --check-fe-logs \
  --target-host sr-01.example.internal --ssh-key /home/operator/.ssh/id_ed25519 \
  --fe-host 127.0.0.1 --fe-query-port 9030
```

检查在目标 FE 主机运行，SQL 端点也须对应本节点。查 `FE_LOG_CHECK` JSON 的目录/文件系统、按类型日期汇总的占用、文件值/运行值 drift 和异常。退出 0 加 `FE_LOG_CHECK_PASS` 才表示检查完整；SQL 不可达、漂移、权限不足或条目截断均非成功。它不读审计 SQL 正文；`rotation_verified=false` 表示本次没有制造真实轮转。

`fe.out` 不受审计轮转参数控制，上游默认不自动轮转；需要根据实际增长另行制定标准输出日志管理。时间留存和 roll_num 都不是目录容量硬上限，应告警文件系统余量、日增长及预计耗尽时间。已有集群目录迁移按[日志专题](../../operations-manual.md#容量判断告警和已有集群变更)保留配置、只转存已关闭归档、逐文件核验，FOLLOWER 逐台、LEADER 最后；任一节点未恢复就停，不批量重启。活动日志不能直接删除/截断。

## 幂等、失败与退役

多数角色端口/目录参数优先取显式 CLI，但 deploy、starrocks_home、user/group、远程 SSH 和部分 root_password 路径会优先取非空 JSON；不能用一条统一优先级猜测所有字段。生产每项只保留一个权威值，改身份/认证时直接核对专用 JSON。布尔开关没传不等于关闭 JSON true。status 若复用含 deploy 的 JSON 会进入部署后查询路径，所以值班使用单独 status 配置。check-fe-logs 是独立检查模式，可读取部署 JSON 但拒绝显式 deploy/clean/force/setup/status 组合。

部署失败保留服务、配置、元数据和首错，先查实际进程、成员注册和端口。中断可能已生成配置/加入成员，不能直接删除目录重来。配置写入采用同目录临时文件原子替换，旧配置生成唯一 backup；回滚时确认兼容、容量与多数派前提，逐台恢复已验证旧配置，再核对成员和业务，不能只换安装目录。

`--clean` 会移除成员并清理真实服务/目录；BE 清理涉及数据副本，须先按官方 decommission 流程迁走数据并确认剩余副本。FE 退役须保证多数派和非当前 Leader，不能把工具拒绝当作可跳过的提示。确认一个已退役节点/角色后，才使用显式命令，例如：

```bash
StarCli --config /etc/starrocks/be-01.json --target-host sr-01.example.internal \
  --ssh-key /home/operator/.ssh/id_ed25519 --clean
```

`--force` 是清理后重建，不是升级、日志维护或无损重启。安装日志目录外的审计归档不会被扩展进自动清理；客户仍须按保留策略管理它们。退役完成查成员列表、服务/端口和所属目录，保留独立恢复材料后再回收。

## 已有实例：配置调整与日常生命周期

这一入口的新增维护支持范围固定为 **StarRocks 3.5.14、Linux amd64、StarCli 创建的 systemd FE/BE/CN**。其它版本应保留原有已验收入口，不能由本次验证外推。它保持成员注册、元数据、数据和日志，不调用 clean/force。新维护能力的固定版本和真实验证范围见文末证据；其它版本、容器及外部监管进程不能直接视为同样适用。生产先准备业务恢复材料和维护窗口，检查文件系统余量，并在业务接入端做好重试与流量切换；进程优雅退出不等于所有长连接和事务都无中断。

维护的推荐顺序如下。文件写入和服务生效是两个独立阶段，便于先审阅再选择维护窗口。

```mermaid
flowchart LR
  A[完整清单与配置检查] --> B[configure --dry-run]
  B --> C[configure 保存备份并落盘]
  C --> D[restart 逐台生效]
  D --> E[check 与业务读写]
  D --> F[失败即停止后续节点]
  F --> G[核对状态与备份]
  G --> H[rollback 或 recover]
```

### 第一步：准备一份完整维护清单

单机和集群使用同一格式。单机 FE+BE 也应列出两个角色；三节点同机 FE+BE 列出六条。清单必须覆盖 `SHOW FRONTENDS`、`SHOW BACKENDS`、`SHOW COMPUTE NODES` 的真实全部成员，不能只写准备重启的那个节点。选择操作对象使用 `--role` 或 `--node`，检查范围仍保留完整集群。

在固定运维控制机创建 `/etc/starrocks-maintenance`，权限 `0700`；用受控编辑器保存下面的 `production.json`，权限 `0600`。将示例 IP、路径、SSH 私钥和数据库口令替换为真实值。此文件是维护输入，不能复用带有 deploy/clean/setup 的部署配置。

```json
{
  "cluster_name": "production",
  "state_dir": "/var/lib/starcli-maintenance/production",
  "ssh_user": "root",
  "ssh_port": 22,
  "ssh_key": "/root/.ssh/id_ed25519",
  "root_password": "替换为受保护的已有数据库口令",
  "consistent_keys": {
    "fe": ["audit_log_delete_age", "audit_log_enable_compress"]
  },
  "node_specific_keys": {
    "be": ["mem_limit"]
  },
  "nodes": [
    {"id":"fe1","role":"fe","host":"192.0.2.11","starrocks_home":"/usr/local/starrocks"},
    {"id":"fe2","role":"fe","host":"192.0.2.12","starrocks_home":"/usr/local/starrocks"},
    {"id":"fe3","role":"fe","host":"192.0.2.13","starrocks_home":"/usr/local/starrocks"},
    {"id":"be1","role":"be","host":"192.0.2.11","starrocks_home":"/usr/local/starrocks"},
    {"id":"be2","role":"be","host":"192.0.2.12","starrocks_home":"/usr/local/starrocks"},
    {"id":"be3","role":"be","host":"192.0.2.13","starrocks_home":"/usr/local/starrocks"}
  ]
}
```

- `id` 是运维选择器，后面的 `--node fe2` 对应这一项；不是 StarRocks 内部成员 ID。
- `host` 是 SSH 连接地址。如果数据库成员显示的是另一个业务 IP/FQDN，增加 `member_host`，填写成员列表原值；FE 管理连接需独立地址时增加 `sql_host`。不要把管理网地址猜成数据库成员身份。
- 单节点默认端口从目标已有配置读取；非默认安装路径分别填写各节点的真实路径，不会重写为示例值。
- 某节点 SSH 端口或账号不同，可在该节点对象中增加 `ssh_port`、`ssh_user`、`ssh_key` 覆盖公共连接设置。维护使用严格主机密钥检查，先核对并登记 known_hosts。
- `state_dir` 位于运维控制机，包含配置备份和恢复记录，须由执行用户独占、权限 `0700`。示例由 root 执行；普通运维账号可改为其私有目录，并仍通过 SSH 使用有管理权限的目标账号。不要放临时目录，不要删除失败记录来绕过恢复检查。

工具会核对 unit 的安装路径、启动命令、运行身份、真实进程和成员端点。目标需要 systemd、官方启停脚本；控制端和 FE 管理执行端需要可用的 MySQL 协议客户端。原生脚本执行还需要 Python 3.9+ 与 distro==1.9.0；远端按 python3.12/3.11/3.10/3.9/python3 选择符合版本要求的解释器，不满足时拒绝执行；冻结工具不需要目标预装 Python 依赖。远程执行使用与控制端对应的程序身份，不凭远端旧命令的名字推断其具备新能力。

### 第二步：先检查，再显式启用维护策略

首次接管应在集群能够正常连接时完成 prepare，再安排停机窗口。已经完成 prepare 的集群可以使用下面的 offline 停机与恢复流程；若从未接管就遇到全部 FE 停机，应先按既有恢复流程恢复 FE，再完成接管，不要删除记录或绕过成员校验。

```bash
StarCli --service status --cluster-config /etc/starrocks-maintenance/production.json
StarCli --service check --cluster-config /etc/starrocks-maintenance/production.json
StarCli --service prepare --cluster-config /etc/starrocks-maintenance/production.json --dry-run
StarCli --service prepare --cluster-config /etc/starrocks-maintenance/production.json
```

`status` 分开报告 unit、PID、维护策略和完整成员清单。集群不可达或清单不匹配会报告未知/拒绝并返回非零，不能把“本机 active”读成集群健康。`check` 对同角色全部显式原生参数做分类比较，再核对可读取的运行值；`check-pass` 才表示该次检查通过。

`prepare` 安装本工具专属 systemd 覆盖配置，启用对应角色的官方优雅停止路径，并取消维护超时后的自动 SIGKILL。它执行 daemon-reload 读取服务定义，**不会重启 StarRocks，也不会让应用重新读取 fe.conf**。已有外来 unit、目录不符或外来覆盖文件会拒绝自动接管；重复 prepare 不表示重复部署。首次接管也会记录原覆盖配置；本次 prepare 中断时，rollback 可恢复本次覆盖文件。

### 哪些配置应相同，哪些本来就不同

| 配置类别 | 判断及处理 |
| --- | --- |
| 同角色共同策略 | 同角色全部显式原生项默认比较；`consistent_keys` 可补充需要核对的默认项。日志保留、轮转策略等通常应统一 |
| 节点固有差异 | 元数据/数据/日志目录、端口、网络选择、JVM 启动环境等按节点独立核对，不要求 FE 与 BE 或不同节点的整个文件逐字相同 |
| 客户明确规划的其它差异 | 如不同容量 BE 的 mem_limit，列入 `node_specific_keys`；必须有容量规划依据，不能为消除告警把不明差异批量排除 |
| 身份和数据布局变更 | cluster_id、run_mode、数据路径、成员网络、端口、PID_DIR 等不能通过本维护变更入口迁移，需要对应专项方案 |
| 文件一致但运行值不同 | 可能尚未重启，或此前做过在线调整；工具会区分文件层、运行层、运行值与文件值，不把其中一层通过替代另一层 |

参数是否存在、是否动态可改由实际 3.5.14 元数据判断；基础类型检查不能替代官方对取值范围、内存预算和业务语义的要求。新工具参数及代表性配置场景的验收，不表示 StarRocks 数百个原生配置的所有取值都已逐项压测。

配置漂移并不等同于 FE 已发生脑裂。多数派和成员身份检查保护集群维护边界，配置检查解决共同策略偏离、未生效和错误作用范围等问题；两者都需要，不能互相代替。

### 场景一：已有三 FE 修改审计留存并逐台生效

先根据各 FE 的实际日峰值、审计要求和磁盘余量确定保留时间。以下只是将已确认的共同策略改为压缩并保留 7d，不清理活动日志，也不承诺容量硬上限。

保存 `/etc/starrocks-maintenance/audit-policy.json`：

```json
{
  "common": {
    "fe": {
      "audit_log_enable_compress": true,
      "audit_log_delete_age": "7d"
    }
  }
}
```

```bash
StarCli --service configure --cluster-config /etc/starrocks-maintenance/production.json \
  --change-file /etc/starrocks-maintenance/audit-policy.json --dry-run
StarCli --service configure --cluster-config /etc/starrocks-maintenance/production.json \
  --change-file /etc/starrocks-maintenance/audit-policy.json
StarCli --service restart --cluster-config /etc/starrocks-maintenance/production.json --role fe
StarCli --service check --cluster-config /etc/starrocks-maintenance/production.json
```

configure 先检查所有目标和变更后的完整文件计划，保存原配置和摘要，再逐节点原子写入，最后核对全部目标文件。`config-staged` 表示配置已落盘，**运行值尚未因此改变**；此时检查报告该项运行值与文件不一致属于待生效状态，不能当作已经完成。restart 先处理非 Leader FE，再处理计划生成时的 Leader；每台停止、启动、等待应用和成员就绪后才进入下一台。执行过程中仍逐台重新检查多数派，不能把初始顺序当作整个窗口内 Leader 永不变化的保证。任一节点失败或超时，后续节点停止推进。

完成后应同时满足：共同配置文件符合计划、各 FE 实际运行值一致、成员身份与多数派正常、业务连接和一条代表性读写通过。原有日志归档仍按实际轮转和留存机制处理，不能用重启代替日志增长观察。

- `--wait-timeout 600`：元数据追赶或排空较慢时，可在 restart 命令上明确延长等待预算；默认 300 秒。超时返回非零并保留状态，不自动强杀或进入下一台。
- `--node fe2`：只维护清单中的 fe2，但检查仍覆盖全体成员。统一变更的常规主线应完成整个角色的逐台生效；只维护一台不能宣称其它节点的新配置已经生效。

### 场景二：按节点调整启动环境或容量参数

共同值写入 common，确需差异的值放 nodes。配置值使用 JSON 字符串、数字或布尔值；原生数组配置按官方 fe.conf/be.conf/cn.conf 的文本格式填写字符串，不把 JSON 数组直接当成原生数组。下面的变更文件示例保留其它 FE 的 JVM 参数，只调整 fe2，并为两个不同容量 BE 指定不同 mem_limit；执行前要根据实际 JDK 和容量重新填写完整 JVM 参数，不能丢弃原有必要的 -D 或模块开放参数。

```json
{
  "nodes": {
    "fe2": {"JAVA_OPTS": "-Xms4g -Xmx4g -XX:+UseG1GC"},
    "be1": {"mem_limit": "60%"},
    "be2": {"mem_limit": "70%"}
  }
}
```

保存为 `/etc/starrocks-maintenance/node-capacity.json`，在已确认 FE/BE 余量和维护窗口后执行：

```bash
StarCli --service configure --cluster-config /etc/starrocks-maintenance/production.json \
  --change-file /etc/starrocks-maintenance/node-capacity.json --dry-run
StarCli --service configure --cluster-config /etc/starrocks-maintenance/production.json \
  --change-file /etc/starrocks-maintenance/node-capacity.json
StarCli --service restart --cluster-config /etc/starrocks-maintenance/production.json --role fe
StarCli --service restart --cluster-config /etc/starrocks-maintenance/production.json --role be
StarCli --service check --cluster-config /etc/starrocks-maintenance/production.json
```

每一步返回成功才继续；最后验证代表性业务读写和内存余量。逐节点差异会记录在维护策略中；不能用 nodes 覆盖 common 中已声明必须统一的同一个键。新日志目录必须事先真实挂载、准备好服务用户写权限和容量，工具不会把一个拼错的目录自动当成新的数据盘。

### 场景三：只对一台 BE 做日常启停

```bash
StarCli --service stop --cluster-config /etc/starrocks-maintenance/production.json --node be2
StarCli --service status --cluster-config /etc/starrocks-maintenance/production.json
StarCli --service start --cluster-config /etc/starrocks-maintenance/production.json --node be2
StarCli --service check --cluster-config /etc/starrocks-maintenance/production.json
```

默认 graceful 会检查剩余 FE 多数派及相关 BE/CN 可用性。BE 还需要副本健康及分区副本检查；检查通过是维护前提，不是业务零影响承诺。维护负责人还须核对表的 `write_quorum` 和客户端重试：例如两副本的多数派写入、或要求全部副本确认的写入，都可能因一台 BE 下线而无法继续；这种场景应先调整可靠性条件或采用明确的停写窗口，不能由进程优雅退出推定写入仍然可用。单 BE、单 CN 或剩余副本不足时，不应绕过保护去模拟在线维护：先增加可靠性条件，或安排明确停服窗口。

### 场景四：单节点停服维护或集群整体停机后恢复

单机部署把清单改为该主机实际存在的 FE 和 BE/CN；其它步骤不变。在业务已停止写入、恢复材料已核验的停服窗口，明确选择 offline：

```bash
StarCli --service stop --cluster-config /etc/starrocks-maintenance/production.json --stop-mode offline
StarCli --service status --cluster-config /etc/starrocks-maintenance/production.json
StarCli --service start --cluster-config /etc/starrocks-maintenance/production.json --stop-mode offline
StarCli --service check --cluster-config /etc/starrocks-maintenance/production.json
```

offline 明确接受停服影响，仍保留成员和数据，也不会变成 kill -9。完整停机后 status 可能因 FE 不可达返回非零，应结合逐节点停止状态判断；恢复时需要先启动足够 FE 才能形成多数派，不能要求第一台 FE 独自就绪后才允许启动第二台。最终核对完整成员、运行配置及业务，再恢复流量。

### 场景五：在线临时调整动态参数

reload 只调用官方动态配置接口，**不重新读取整份配置文件，也不持久化本次值**。例如临时把慢查询审计阈值调整为 7000 毫秒：

```json
{
  "scope": "fe-cluster",
  "common": {"fe": {"qe_slow_log_ms": 7000}}
}
```

保存为 `/etc/starrocks-maintenance/slow-query-runtime.json` 后：

```bash
StarCli --service reload --cluster-config /etc/starrocks-maintenance/production.json \
  --reload-file /etc/starrocks-maintenance/slow-query-runtime.json --dry-run
StarCli --service reload --cluster-config /etc/starrocks-maintenance/production.json \
  --reload-file /etc/starrocks-maintenance/slow-query-runtime.json
```

FE 官方接口会传播至其它存活 FE，因此必须声明 fe-cluster，不能把它当成只改 `--node fe2` 的接口。BE/CN 使用 `scope: "node"` 和 nodes 下的明确节点变更；共同角色值也可以放 common，但仍逐节点调用和读回。工具依据实际版本返回的参数元数据判断是否可动态修改；上游参数可修改不等于该参数业务效果已被本项目逐项实测。

`reload-verified` 表示本次目标运行值读回一致，不表示磁盘配置已经改变。共同参数名会保留在维护状态目录的一致性策略中；以后某一台 FE 重启恢复原值时，check 会报告运行值差异，重启命令也不会把该状态报为成功。发现差异后应选择下文的持久化或撤销流程，确认所有节点重新一致后再恢复流量。若要长期保留该值，另用 configure 显式落盘；重启恢复以持久配置为准。`audit_log_enable_compress`、`audit_log_delete_age` 等静态项不能使用 reload，应按场景一操作。`--change-file` 也可作为 reload 的变更文件入口，与 `--reload-file` 二选一。

如果目标是重启后仍保留 7000 毫秒，另存 `/etc/starrocks-maintenance/slow-query-persistent.json`：

```json
{"common":{"fe":{"qe_slow_log_ms":7000}}}
```

```bash
StarCli --service configure --cluster-config /etc/starrocks-maintenance/production.json \
  --change-file /etc/starrocks-maintenance/slow-query-persistent.json --dry-run
StarCli --service configure --cluster-config /etc/starrocks-maintenance/production.json \
  --change-file /etc/starrocks-maintenance/slow-query-persistent.json
StarCli --service restart --cluster-config /etc/starrocks-maintenance/production.json --role fe
StarCli --service check --cluster-config /etc/starrocks-maintenance/production.json
```

若已经因单台 FE 重启出现运行值差异，reload 会拒绝掩盖已有漂移。先用 status 对账；有失败记录且所有服务已退出过渡状态时，按[失败处理](#异常停止与恢复)执行 recover，再选择上述持久化流程。若只想撤销全部临时值、恢复原持久配置，则在明确停服窗口按[场景四](#场景四单节点停服维护或集群整体停机后恢复)完成整个角色或集群的 offline 停启，最后 check 和业务复验。不要只重启一台就宣布临时变更已全部撤销。

### 场景六：已有 shared-data FE/CN 的临时调参与停服维护

本场景面向已经配置好对象存储、能够正常读写的 3.5.14 FE/CN；维护入口不创建存储卷、不迁移对象存储身份。以下是一台主机上一个 FE、一个 CN 的完整清单示例。若实际是多 FE/CN，必须补齐全部真实成员，不能照抄两条清单来管理大集群。

保存 `/etc/starrocks-maintenance/cn-production.json`，目录权限 `0700`、文件权限 `0600`；替换地址、口令、私钥及安装路径：

```json
{
  "cluster_name": "cn-production",
  "state_dir": "/var/lib/starcli-maintenance/cn-production",
  "ssh_user": "root",
  "ssh_key": "/root/.ssh/id_ed25519",
  "root_password": "替换为已有数据库口令",
  "nodes": [
    {"id":"fe1","role":"fe","host":"192.0.2.11","starrocks_home":"/usr/local/starrocks"},
    {"id":"cn1","role":"cn","host":"192.0.2.11","starrocks_home":"/usr/local/starrocks"}
  ]
}
```

按[第二步](#第二步先检查再显式启用维护策略)的判据完成接管：

```bash
StarCli --service status --cluster-config /etc/starrocks-maintenance/cn-production.json
StarCli --service check --cluster-config /etc/starrocks-maintenance/cn-production.json
StarCli --service prepare --cluster-config /etc/starrocks-maintenance/cn-production.json --dry-run
StarCli --service prepare --cluster-config /etc/starrocks-maintenance/cn-production.json
```

要临时将 cn1 的扫描线程池调整为 6，保存 `/etc/starrocks-maintenance/cn-runtime.json`：

```json
{
  "scope": "node",
  "nodes": {"cn1": {"scanner_thread_pool_thread_num": 6}}
}
```

```bash
StarCli --service reload --cluster-config /etc/starrocks-maintenance/cn-production.json \
  --reload-file /etc/starrocks-maintenance/cn-runtime.json --node cn1 --dry-run
StarCli --service reload --cluster-config /etc/starrocks-maintenance/cn-production.json \
  --reload-file /etc/starrocks-maintenance/cn-runtime.json --node cn1
```

先按机器和业务并发预算确定线程数；6 是使用示例，不是生产推荐。成功后应看到 `reload-verified`，再验证一条实际对象存储表查询和负载变化。若效果不合适，在开始其它变更前执行 `--service rollback`，使用同一清单恢复本次运行原值。

需要持久修改 CN 日志轮转份数时，另保存 `/etc/starrocks-maintenance/cn-log-policy.json`：

```json
{"common": {"cn": {"sys_log_roll_num": 20}}}
```

```bash
StarCli --service configure --cluster-config /etc/starrocks-maintenance/cn-production.json \
  --change-file /etc/starrocks-maintenance/cn-log-policy.json --dry-run
StarCli --service configure --cluster-config /etc/starrocks-maintenance/cn-production.json \
  --change-file /etc/starrocks-maintenance/cn-log-policy.json
StarCli --service restart --cluster-config /etc/starrocks-maintenance/cn-production.json \
  --role cn --stop-mode offline
StarCli --service check --cluster-config /etc/starrocks-maintenance/cn-production.json
```

这里使用 offline 是因为示例只有一个 CN，重启期间无法继续提供查询计算，必须安排停服窗口。多 CN 的在线维护须先满足剩余节点健康和业务容量条件，才能采用默认 graceful。完成后重新查询原对象存储表、确认结果及业务连接，再恢复流量；对象仍存在不能单独证明业务已恢复。

### 异常停止与恢复

| 观察到的结果 | 应当采取的动作 |
| --- | --- |
| 清单、身份、文件或参数预检拒绝 | 修正明确差异后重新预览，不用 force/clean 绕过 |
| configure 中途失败 | 后续节点停止；保留 journal 和配置备份，status 核实后执行 rollback 恢复已写文件 |
| 停止超时，仍有原 PID/deactivating | 继续观察并排查排空/存储/连接问题；不要启动第二实例或删除 PID 文件 |
| 某节点已停，启动失败 | 保持后续节点不动；核对该节点日志和配置，需要时回退配置后明确启动 |
| reload 部分节点成功 | 保留每节点原值和完成记录，核实实际运行值，再用 rollback 恢复本次动态变更；不能假设请求失败意味着全部未生效 |
| 配置已被其它人员再次修改 | rollback 摘要不匹配会拒绝覆盖；先保全双方内容，按实际变更合并恢复 |

```bash
StarCli --service status --cluster-config /etc/starrocks-maintenance/production.json
StarCli --service rollback --cluster-config /etc/starrocks-maintenance/production.json
```

rollback 恢复当前记录中的配置文件、动态值或 prepare 覆盖文件，并不恢复业务数据、元数据或自动重启所有节点。文件回退后，仍需按集群健康和停服条件明确 start/restart，再 check 与业务复验。全部 FE 停机时，文件或维护策略的回退可显式追加 `--stop-mode offline`：此时仍核对原记录的完整清单、服务身份和文件摘要，但不要求停机中的 FE 接受 SQL；包含动态参数原值的回退仍须 FE 可连接，不能在离线状态伪造运行值已恢复。

如果失败操作没有需要回退的配置，而服务已退出过渡状态，运维人员完成状态对账后可执行 `--service recover` 关闭该次中断记录。明确停服且全部 FE 已停止时，recover 同样可追加 `--stop-mode offline` 做记录对账。recover 不修复服务、不替你确认业务成功，也不会把 deactivating 当成已停止。记录和历史备份应保留在固定控制机，不要换一个空 state_dir 逃避中断检查。

维护过程对目标服务加互斥保护；多名人员仍应通过同一运维控制机、同一清单和 state_dir 串行操作。各节点维护失败时先停止业务变更链，不能换到另一台控制机继续批量重启。


## 参数组合速查

### 非默认 FE 端口与 FQDN：新节点完整命令

客户端口规划与默认值冲突时，在**新建且目录为空**的 FE 节点上明确全部角色端口。例如第二台 FE 的直接参数写法如下；`/etc/starrocks/auth.json` 仅保存已有 root_password，不含 deploy/安装路径/动作/SSH 字段：

```bash
StarCli --config /etc/starrocks/auth.json --deploy fe \
  --starrocks-home /usr/local/starrocks --meta-dir /data/starrocks-fe-meta \
  --http-port 18030 --rpc-port 19020 --query-port 19030 --edit-log-port 19010 \
  --helper-address sr-01.example.internal:19010 \
  --fe-host sr-01.example.internal --fe-query-port 19030 \
  --priority-networks 192.0.2.0/24 --use-fqdn --default-replication-num 3 \
  --java-home /usr/lib/jvm/java-17-openjdk --user starrocks --group starrocks \
  --target-host sr-02.example.internal --ssh-user root --ssh-port 2222 \
  --ssh-key /home/operator/.ssh/id_ed25519 \
  --remote-workdir /var/tmp/starrocks-change-20261206 --verify
```

这是一套不同端口的部署方案，首台 FE 与防火墙也须预先按同一规划准备，不能直接加入前文默认端口集群。确认 DNS、hostname 与官方 FQDN 模式条件，部署后查成员地址和业务连接。

- `--http-port/--rpc-port/--query-port/--edit-log-port` 是新 FE 本机监听；`--fe-query-port` 是管理连接到已有 FE 的 SQL 端口，helper-address 使用那个 FE 的 edit log 端口。
- `--user/--group` 填目标机上已准备的 OS 服务身份，不是 SQL 用户；若 auth.json 还带同名字段，应先删除歧义，不能指望 CLI 覆盖。
- `--root-password "$SR_ROOT_PASSWORD"` 可在没有 JSON 认证值时提供已有 SQL root 密码；先安全注入变量，展开值会进入进程参数，生产优先受限 JSON。setup 的初始密码用途与日常管理登录不同，不能用此组合轮换既有密码。
- SSH 默认 22，`--ssh-port 2222` 适用于该次目标；`--remote-workdir` 是目标机交接程序/配置的目录，须专用可写并保护其中凭据。成功后由管理员核对无进程依赖，再回收本次交接文件，不清共享目录。
- 临时隔离节点已有独立身份核验、确需免严格 known_hosts 检查时才加 `--disable-ssh-host-check`；生产密钥变化先调查，不把此开关持久写进常用配置。

### 非默认 BE 端口与独立进程监管

在 BE 新节点按规划生成服务，复用原 FE 身份：

```bash
StarCli --config /etc/starrocks/auth.json --deploy be \
  --starrocks-home /usr/local/starrocks --storage-root-path /data/starrocks-be \
  --be-port 19060 --be-http-port 18040 --heartbeat-port 19050 \
  --brpc-port 18060 --starlet-port 19070 \
  --priority-networks 192.0.2.0/24 --java-home /usr/lib/jvm/java-17-openjdk \
  --fe-host sr-01.example.internal --fe-query-port 19030 \
  --target-host sr-02.example.internal --ssh-key /home/operator/.ssh/id_ed25519 --verify
```

- `--be-port/--be-http-port/--heartbeat-port/--brpc-port` 也用于 CN 的对应端口；CN 用 `--deploy cn` 并按前文 shared-data 专项准备，不能在该 BE 同机再启动。`--starlet-port` 是当前 BE 路径的配置选项，不作为 CN 端口覆盖入口。
- 已有外部进程监管、没有 systemd 的受控安装环境，在相应部署组合增加 `--no-systemd`；按工具输出的 start_fe/start_be/start_cn 命令交给既定监管器启动，先实际启动并独立验证再签收。该开关不会提供替代监管，也不能把未启动节点的部署输出当业务成功。
- 已完成退役、确认全部数据可删除且确需同路径重建时，在**完整角色、路径和认证配置**的部署命令增加 `--force`；这会先清理再部署，不是更新端口或修日志的方式。失败后保留恢复材料并核对真实成员/服务/目录，禁止对未知数据反复 force。
- 查询语法使用 `StarCli --help`（`-h` 同义）。只读值班继续使用独立 status 配置；上面带 deploy 的样例用于新节点变更，不用于巡检。

| 参数域 | 生产决策 |
| --- | --- |
| 角色/安装 | deploy fe/be/cn、starrocks-home、config；安装包提前解压 |
| FE | meta-dir、http/rpc/query/edit-log-port；helper-address 用 edit-log 端口；default-replication-num 是新表副本默认 |
| BE/CN | storage-root-path（BE）；be-port、be-http-port、heartbeat-port、brpc-port，BE 另有 starlet-port |
| 身份/环境 | priority-networks、use-fqdn、java-home、user/group（默认 starrocks）、no-systemd、verify |
| 管理连接 | fe-host、fe-query-port（默认 9030）、root-password；setup 仅初始化，status 独立配置，check-fe-logs 分 FE 检查 |
| 日常维护 | service prepare/status/check/configure/start/stop/restart/reload/rollback/recover；配合完整 cluster-config、role/node、变更文件、wait-timeout、stop-mode 和 dry-run，见[维护步骤](#已有实例配置调整与日常生命周期) |
| 退役重建 | clean、force；需确认数据可删除，不能代替日常启停或日志回收 |
| 远程 | target-host、`--ssh-user`、`--ssh-port`、`--ssh-key`（root/22/~/.ssh/id_rsa）、remote-workdir；默认主机身份校验，不常规使用 disable-ssh-host-check |
| JSON 专项 | extra_config 为对应角色原生配置，java_opts；FE 日志 min-free/mount 属工具预检，非原生 FE 参数 |

## 官方与验证依据

本次维护能力在隔离的 StarRocks 3.5.14、Linux amd64 环境通过工具自身的源码入口和 Rocky 8.10/glibc 2.28 冻结程序验证。客户可以用下表判断哪些结果与自己的变更相对应，再按前文步骤执行和复验。

| 验证条件 | 实际操作与观察结果 | 对生产操作的意义 |
| --- | --- | --- |
| 三 FE、三 BE，完整六成员清单 | 共同审计保留从 7d 改为 3d并启用压缩；fe2 单独调整 JVM；逐台重启、检查、回退后再次逐台生效，各维护检查点业务求和均为 303 | 共同策略覆盖全角色，合理节点差异独立保留；文件落盘、运行生效和业务恢复分别判断 |
| 三 FE 的动态参数 | 工具 reload 后，三台独立 SQL 查询均读到 qe_slow_log_ms=7000；仅重启 fe2 后读到 7000/5000/7000，命令与 check 均报告漂移；整群 offline 停启后恢复一致且业务仍为 303 | 临时运行值不会自动持久化；不能凭一次 reload 成功就认为以后重启也一致 |
| 单 FE、单 CN，S3 兼容对象存储 | CN 的 sys_log_roll_num=20 经落盘、重启和回退；动态 scanner_thread_pool_thread_num=6 经系统表独立读回；FE/CN 整体停启后原对象表查询仍为 303 | 单 CN 须安排停服；对象存在、进程存活和原表可查询是不同层面的检查 |
| 互斥、进程身份和失败恢复 | 真实锁冲突和错误 PID 被拒绝，停止超时返回失败；1 秒超时后原 PID 仍存在，过渡状态不能 recover；第三方改文件时 rollback 拒绝覆盖 | 失败后先保留现场和恢复记录，不强杀、不自动继续下一节点、不覆盖他人的变更 |

这些结果覆盖上述维护路径及代表性配置，不是生产容量、性能、所有原生参数取值或长时间稳定性的保证。实验室采用小内存配置；JVM、线程数和日志份数均须结合客户容量预算选择，不能把示例值直接作为生产推荐。验收矩阵、冻结摘要及原始记录入口见[统一维护入口](../../README.md#维护与新增工具入口)。

参见 [StarRocks 部署](https://docs.starrocks.io/docs/deployment/deployment_overview/)、[日志](https://docs.starrocks.io/docs/administration/management/logs/)、[3.5.14 Config.java](https://github.com/StarRocks/starrocks/blob/3.5.14/fe/fe-core/src/main/java/com/starrocks/common/Config.java)、[Log4jConfig.java](https://github.com/StarRocks/starrocks/blob/3.5.14/fe/fe-core/src/main/java/com/starrocks/common/Log4jConfig.java)。生命周期机制另参见固定 [FE 停止脚本](https://github.com/StarRocks/starrocks/blob/3.5.14/bin/stop_fe.sh)、[BE 停止脚本](https://github.com/StarRocks/starrocks/blob/3.5.14/bin/stop_be.sh)、[CN 停止脚本](https://github.com/StarRocks/starrocks/blob/3.5.14/bin/stop_cn.sh)、[FE 动态配置传播](https://github.com/StarRocks/starrocks/blob/3.5.14/fe/fe-core/src/main/java/com/starrocks/common/ConfigBase.java) 和 [BE 配置元数据](https://github.com/StarRocks/starrocks/blob/3.5.14/fe/fe-core/src/main/java/com/starrocks/catalog/system/information/BeConfigsSystemTable.java)。日志实测用小阈值和短 TTL 验证机制，不是生产吞吐或连续七天长稳承诺。开发/回归和原始证据见[统一维护入口](../../README.md#维护与新增工具入口)。
