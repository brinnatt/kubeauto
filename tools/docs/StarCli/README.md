# StarCli：StarRocks 部署、巡检与 FE 日志治理

[返回工具导航](../../README.md) · [源码](../../starrocks/StarCli.py) · [日志运维专题](../../operations-manual.md#starclife-日志容量与审计留存) · [机制说明](../../starrocks/starrocks_mechanism.md)

面向 StarRocks 管理员，在已解压的安装包上部署 FE、BE 或 CN，并管理服务及集群成员。本文先给出三 FE、三 BE 的存算一体主线，再说明扩节点、只读巡检与日志容量。存算分离还需要对象存储和 FE 存储卷配置，不能只启动 CN 就视为部署完成。


阅读导航：

- [选择场景](#选择场景)
- [准备主机、路径和端口](#准备主机路径和端口)
- [主线一：首台 FE 与初始认证](#主线一首台-fe-与初始认证)
- [主线二：两台 Follower 与三台 BE](#主线二两台-follower-与三台-be)
- [值班只查状态配置文件和结果怎么读](#值班只查状态配置文件和结果怎么读)
- [CN 与 FQDN 的专项边界](#cn-与-fqdn-的专项边界)
- [FE 日志容量：部署策略与只读诊断](#fe-日志容量部署策略与只读诊断)
- [幂等、失败与退役](#幂等失败与退役)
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
| 退役/重建 | 独立变更方案，clean/force 属破坏性生命周期操作 |

当前日志机制核对 StarRocks **3.5.12/3.5.14**，最新 FE/BE/CN 真实日志生命周期验证为 3.5.14、Linux amd64；其它历史版本保留各自验收身份。不要由一个角色或版本通过推定全部版本兼容。Compose 方案另见[专用手册](../../starrocks/starrocks-3.5.7/README.md)。

## 准备主机、路径和端口

各主机先准备固定版本、校验过摘要的官方安装包，解压到 `/usr/local/starrocks`，使其包含 `fe/`、`be/`；工具不下载包。准备兼容 JDK（本流程 17+）、系统依赖、MySQL 协议原生 `mysql` 客户端、服务用户/组 `starrocks`、目录权限与 systemd。源码需要 Python 3.8+ 和 `distro==1.9.0`；冻结程序仍需上述系统依赖。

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
| 生命周期 | clean、force；都不是日志回收或滚动升级入口 |
| 远程 | target-host、`--ssh-user`、`--ssh-port`、`--ssh-key`（root/22/~/.ssh/id_rsa）、remote-workdir；默认主机身份校验，不常规使用 disable-ssh-host-check |
| JSON 专项 | extra_config 为对应角色原生配置，java_opts；FE 日志 min-free/mount 属工具预检，非原生 FE 参数 |

## 官方与验证依据

参见 [StarRocks 部署](https://docs.starrocks.io/docs/deployment/deployment_overview/)、[日志](https://docs.starrocks.io/docs/administration/management/logs/)、[3.5.14 Config.java](https://github.com/StarRocks/starrocks/blob/3.5.14/fe/fe-core/src/main/java/com/starrocks/common/Config.java)、[Log4jConfig.java](https://github.com/StarRocks/starrocks/blob/3.5.14/fe/fe-core/src/main/java/com/starrocks/common/Log4jConfig.java)。日志实测用小阈值和短 TTL 验证机制，不是生产吞吐或连续七天长稳承诺。开发/回归和原始证据见[统一维护入口](../../README.md#维护与新增工具入口)。
