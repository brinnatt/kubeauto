# StarCli 生产实践：三 FE/三 BE 日常运维、日志治理与恢复

[返回 StarCli 手册](README.md)。本例把全新部署、已有集群接管、FE 日志治理、配置变更、生命周期和失败恢复串成一条生产路径。命令中的地址、口令、目录、密钥、容量和参数必须替换为客户现场已批准的值；示例值不是容量或 SLA 承诺。

本例面向具有 Linux、systemd、SSH 和数据库管理权限的实施/运维人员。新建路线完成后得到可查询和读写的三 FE/三 BE 集群；接管路线从现有服务读回身份，最终完成安全配置变更与业务复验。本文中的命令均为需替换现场输入的模板，不会自动生成客户资产、凭据、挂载或软件安装包。

阅读路径：

- [选择任务和版本](#1-先选择路径)
- [准备执行端与输入](#执行端和文件准备)
- [新建集群与业务读回](#3-新建三-fe三-be)
- [接管已有集群](#5-接管已有集群完整维护清单)
- [日志治理](#6-fe-日志占满磁盘先诊断再治理)
- [配置层与回退](#7-配置层动态参数与回退)
- [启停与恢复](#8-生命周期在线和停服两条路径)
- [FE/CN 专项](#9-shared-data-fecn)
- [故障出口](#10-故障处置和业务复验)
- [实测结果及边界](#11-实测边界和官方依据)

## 1. 先选择路径

| 现场目标 | 入口 | 关键停止条件 |
| --- | --- | --- |
| 全新三 FE/三 BE | 第 3 节，先 FE 仲裁再 BE 加入 | 数据目录必须确认为空，不能对已有目录 `--force` |
| 已有 StarCli 集群接管 | 第 5 节，单独创建维护清单 | 清单必须覆盖全部 FE/BE/CN，身份和路径先读回 |
| FE 日志占满磁盘 | 第 6 节只读检查，再做第 6 节配置变更 | 先确认挂载、日增长、审计要求和余量；不能直接删活动日志 |
| 单节点滚动维护 | [在线维护](#8-生命周期在线和停服两条路径) `graceful` | 剩余副本、FE 多数派和业务写入条件必须满足 |
| 整体停机或单节点无冗余 | [停服维护](#8-生命周期在线和停服两条路径) `offline` | 业务停写、恢复材料和回退路径已确认 |
| shared-data FE/CN | [FE/CN 维护](#9-shared-data-fecn) | 对象存储、存储卷和 CN 角色必须已由专项方案完成 |

本例固定验证边界是 StarRocks 3.5.14、Linux amd64、StarCli 创建的 systemd 服务。实测拓扑为三 FE/三 BE 和一 FE/一 CN 的 S3 兼容对象存储场景；不据此承诺生产吞吐、七天长稳或跨版本兼容。

## 2. 机制和安全边界

FE 负责元数据和 SQL，BE 保存存算一体数据，CN 负责 shared-data 计算。FE 多数派、BE 副本和业务连接分别是三个判断层。服务进程存活不能替代成员状态、tablet 副本和业务读写验证。

```mermaid
flowchart LR
  A["运维控制机：配置与恢复记录"] --> B["StarCli：清单、锁、摘要"]
  B --> F["FE：多数派与元数据"]
  B --> D["BE：副本与数据盘"]
  B --> C["CN：shared-data 计算"]
  F --> Q["SQL / SHOW 状态"]
  D --> Q
  C --> Q
  Q --> R["业务读写与副本复验"]
```

`--target-host` 决定安装包、Java、路径、systemd 和日志检查在哪台机器执行；`--fe-host` 是 BE/CN 加入集群时连接的 FE；`--helper-address` 使用已有 FE 的 edit-log 端口；`--fe-query-port` 是 SQL 管理端口。`--user/--group` 是操作系统服务身份，不是 SQL 用户。

生产必须使用已核验的 SSH host key 和私钥。`--disable-ssh-host-check` 只适合已隔离并完成指纹核验的临时诊断；不能写入常用生产配置。口令放受保护的 JSON 或秘密系统，避免直接出现在命令行和工单中。

### 执行端和文件准备

部署命令在运维机执行，经 SSH 到目标主机。维护的 `state_dir` 在运维机；安装包、JDK、systemd、meta 和 BE 存储目录在目标主机。SQL `--status` 不带 target-host 时从运维机连接 FE，运维机须有原生 mysql 客户端。各目标主机还需 Python 3.9+ 供远端维护探测；源码方式的 Python 依赖为 `distro==1.9.0`，冻结程序已内置该依赖。

本例资产映射如下，先整体替换，后文不能一半用域名、一半保留示例 IP。维护清单的 host 使用成员实际登记的 IP；SSH 主机名必须解析到对应 IP：

| 角色 | 可达主机名 | 对应 IPv4 | 数据路径 |
| --- | --- | --- | --- |
| fe1 / be1 | sr-01.example.internal | 192.0.2.11 | FE `/data/starrocks/fe/meta`；BE `/data/starrocks/be` |
| fe2 / be2 | sr-02.example.internal | 192.0.2.12 | 同一路径位于第二台主机，不是共享目录 |
| fe3 / be3 | sr-03.example.internal | 192.0.2.13 | 同一路径位于第三台主机，不是共享目录 |

由主机管理员核对 `/data` 是已批准的数据文件系统、目录归 `starrocks` 用户、安装包为校验过的 3.5.14，Java 17+ 可用。每台检查 `findmnt --target /data`、`df -h /data`、`df -i /data`、`id starrocks`，确认没有借用根盘、空间/inode 足够且没有未知旧 meta/data。FE 默认端口 8030/9020/9030/9010，BE 为 9060/8040/9050/8060/9070；节点间和管理入口按官方网络要求放通，初始空口令只允许在受控初始化窗口使用。

在运维机创建输入目录，文件由管理员用受控编辑器填写；不要把密码写入命令行、工单或 Git：

```bash
umask 077
install -d -m 0700 /etc/starrocks /etc/starrocks-maintenance
command -v StarCli
command -v mysql
StarCli --help
```

`--help` 用于核对交付程序具备本页入口；它不是安装或网络检查。保存每条 StarCli 命令的输出及真实退出码，首个非零即停止本段后续步骤。下列 JSON 都是客户准备的输入，除特别说明，路径均在运维机，文件权限 `0600`；正文后续的 `journal.json`、`policy.json` 才是工具输出。

### 首次查询前创建 status.json

`status.json` **由客户创建，工具不生成**，文件名可自选。已有集群从这里开始，填写一台运维机可达的现有 FE；新建集群先保存文件，待首台 FE 初始化后再查询。保存 `/etc/starrocks/status.json`：

```json
{
  "fe_host": "sr-01.example.internal",
  "fe_query_port": 9030,
  "root_password": "REPLACE_WITH_EXISTING_CONTROLLED_SECRET"
}
```

- `fe_host` 是 SQL 入口；`fe_query_port` 是查询端口，不是 HTTP 8030 或 edit-log 9010。
- `root_password` 是 StarRocks 数据库 root 的现有密码，不是 Linux 密码。此查询入口当前固定使用数据库 root。
- 只需连接一个正常 FE 即可查全部成员；不要列出三台地址拼成一个字符串。
- 不放 `deploy/setup/clean/force/target_host`，避免混入部署动作或改变查询位置。不借用部署 JSON。

```bash
chmod 600 /etc/starrocks/status.json
StarCli --config /etc/starrocks/status.json --status
```

输出依次为 FE、BE、CN 表。三 FE/三 BE 主线要求预期成员全部 Alive、一个 Leader、成员 IP/端口相符；没有 CN 时其空列表正常。退出 0 仅说明查询执行成功，不代表所有成员健康，更不代表业务已通过；连接失败停在此处核对网络、认证、mysql 客户端，不重跑部署。

## 3. 新建三 FE/三 BE

管理员先确认每台主机的 StarRocks 安装包摘要、Java、服务用户、挂载点、inode、容量和端口。示例使用 `sr-01/02/03.example.internal`，三台同机各一 FE+BE；独立故障域需要另行规划。

首台 FE 的输入 `/etc/starrocks/fe-01.json`（输入文件权限 0600）：

```json
{
  "deploy":"fe", "starrocks_home":"/usr/local/starrocks",
  "meta_dir":"/data/starrocks/fe/meta", "java_home":"/usr/lib/jvm/java-17-openjdk",
  "priority_networks":"192.0.2.0/24", "default_replication_num":3,
  "http_port":8030, "rpc_port":9020, "query_port":9030, "edit_log_port":9010,
  "user":"starrocks", "group":"starrocks",
  "fe_log_min_free_mb":20480,
  "fe_audit_expected_mount":"/data",
  "extra_config":{"audit_log_dir":"/data/starrocks/fe-audit","audit_log_enable_compress":true,"audit_log_delete_age":"7d"}
}
```

执行并验证：

```bash
StarCli --config /etc/starrocks/fe-01.json --target-host sr-01.example.internal --ssh-user root --ssh-key /root/.ssh/id_ed25519 --verify
```

首台部署成功后，在受控编辑器中给同一 `fe-01.json` 增加 `root_password`（准备设置的新密码）、`fe_host`（`127.0.0.1`）和 `fe_query_port`（`9030`），其它部署、路径和日志字段全部保留。当前 `--setup` 是部署后附加动作，不能独立省略 deploy；仅用于首台初始空口令窗口，不用于日常密码轮换。已运行的相同 FE 部署会跳过重建，然后执行 setup。

执行：

```bash
StarCli --config /etc/starrocks/fe-01.json --target-host sr-01.example.internal \
  --ssh-key /root/.ssh/id_ed25519 --setup
```

这一步针对首台初始空口令，不是日常密码轮换；逐项检查密码和变量设置输出，使用 `mysql -h sr-01.example.internal -P 9030 -uroot -p -e 'SHOW FRONTENDS;'` 交互验证新密码。确认只有预期 FE、Alive 且有 Leader 后，将 status.json 的 root_password 更新为同一新密码。

首台形成 Leader 后，复制为 `fe-02.json`、`fe-03.json`，每台使用独立 `meta_dir`，并填写已有 Leader 的管理信息。第二、三台配置在首台配置上保持共同日志策略，**不含 setup**；具体差异如下，不需要重新生成密码或 FE 身份：

| 输入文件 | deploy / meta_dir | 新增或替换字段 |
| --- | --- | --- |
| `/etc/starrocks/fe-02.json` | fe / `/data/starrocks/fe/meta`（第二台本地空目录） | helper_address=`sr-01.example.internal:9010`；fe_host=`sr-01.example.internal`；fe_query_port=9030；root_password=已有新密码 |
| `/etc/starrocks/fe-03.json` | fe / `/data/starrocks/fe/meta`（第三台本地空目录） | 与 fe-02 相同，命令 target-host 指第三台 |

所有地址和路径在部署前已替换为现场值。每条 verify 成功并确认成员加入后才执行下一条：

```bash
StarCli --config /etc/starrocks/fe-02.json --target-host sr-02.example.internal --ssh-key /root/.ssh/id_ed25519 --verify
StarCli --config /etc/starrocks/fe-03.json --target-host sr-03.example.internal --ssh-key /root/.ssh/id_ed25519 --verify
StarCli --config /etc/starrocks/status.json --status
```

确认 `SHOW FRONTENDS` 有三个 Alive 成员、Leader 正常且地址与资产清单一致，再部署 BE。BE 输入 `/etc/starrocks/be-01.json`：

```json
{
  "deploy":"be", "starrocks_home":"/usr/local/starrocks",
  "storage_root_path":"/data/starrocks/be",
  "priority_networks":"192.0.2.0/24", "java_home":"/usr/lib/jvm/java-17-openjdk",
  "be_port":9060, "be_http_port":8040, "heartbeat_port":9050, "brpc_port":8060, "starlet_port":9070,
  "fe_host":"sr-01.example.internal", "fe_query_port":9030,
  "user":"starrocks", "group":"starrocks",
  "root_password":"REPLACE_WITH_EXISTING_CONTROLLED_SECRET"
}
```

```bash
StarCli --config /etc/starrocks/be-01.json --target-host sr-01.example.internal --ssh-key /root/.ssh/id_ed25519 --verify
# 管理员先按同一JSON创建 be-02.json、be-03.json；各自主机的目录归各自实例
StarCli --config /etc/starrocks/be-02.json --target-host sr-02.example.internal --ssh-key /root/.ssh/id_ed25519 --verify
StarCli --config /etc/starrocks/be-03.json --target-host sr-03.example.internal --ssh-key /root/.ssh/id_ed25519 --verify
StarCli --config /etc/starrocks/status.json --status
```

三 BE 场景的 `default_replication_num=3`、业务表副本数、写入确认策略和磁盘余量必须一起规划。单 BE 场景应明确设置 `default_replication_num=1`，不能把三副本示例直接照搬。

### 用一条独立业务验证部署结果

由 DBA 确认 `starcli_acceptance` 是本次新建、可回收的专用库；若已存在则换唯一名称，不能覆盖已有业务。以下在运维机通过交互密码连接首台 FE：

```bash
mysql -h sr-01.example.internal -P 9030 -uroot -p
```

在该 SQL 会话逐条执行：

```sql
CREATE DATABASE starcli_acceptance;
CREATE TABLE starcli_acceptance.change_probe (
  id BIGINT NOT NULL,
  note VARCHAR(64)
) DUPLICATE KEY(id)
DISTRIBUTED BY HASH(id) BUCKETS 1
PROPERTIES ("replication_num" = "3");
INSERT INTO starcli_acceptance.change_probe VALUES (1, 'before-maintenance');
SELECT id, note FROM starcli_acceptance.change_probe ORDER BY id;
SHOW FRONTENDS;
SHOW BACKENDS;
```

SELECT 应返回一行 `1 / before-maintenance`（预期示意），三 BE 均 Alive、tablet 副本及磁盘正常，再进入维护。把这条确认写入保留到维护后，用同一 SELECT 读回，另写一条不同 id 检查新写入。建表失败先查可用 BE/副本/磁盘，不通过改成一副本绕开生产三副本要求。验收完成、确认库内只有本次数据后，DBA 才可 `DROP DATABASE starcli_acceptance;`；此 SQL 是明确删除专用验证数据，不作用于客户业务库。

## 4. 部署参数组合怎么选

| 生产场景 | 参数组合 | 判断和风险 |
| --- | --- | --- |
| 单盘 BE | `--storage-root-path /data/starrocks/be` | 先确认独立挂载；目录落根盘时停止 |
| 多盘冷热分层 | `--storage-root-path '/data1,medium:HDD;/data2,medium:SSD'` | 每个路径均须真实挂载且服务用户可写 |
| 非默认 FE 端口 | `--http-port`、`--rpc-port`、`--query-port`、`--edit-log-port` | 防火墙、helper 和客户端全部使用新值 |
| FQDN | `--use-fqdn`、稳定 DNS、`--priority-networks` | 不能把 SSH 管理地址自动当成员身份 |
| 非 systemd | `--no-systemd` | 需已有监管器接管工具输出的启动命令；不能当作没有监管 |
| 部署后初始化 | `--setup --root-password` | 仅用于初始密码和系统变量，不是日常密码轮换 |
| 远程执行 | `--target-host`、`--ssh-user`、`--ssh-port`、`--ssh-key`、`--remote-workdir` | 路径属于目标机，文件和密钥权限先核对 |
| 状态查询 | 单独 `status.json` + `--status` | 配置不含 deploy、clean、force、setup |
| 只读日志诊断 | `--check-fe-logs --starrocks-home --target-host` | 不制造轮转；以退出码和 `FE_LOG_CHECK_PASS` 判断 |

`--force` 会清理后重建，`--clean` 会移除成员和本地服务；这两个参数不属于普通升级、日志治理或启停流程。未知数据、未迁移 BE 副本和不明成员不能使用它们。

下面把容易被误用的开关放在完整场景中。`--setup` 只在首台 FE 完成部署后、已有初始空密码的受控窗口使用；`--no-systemd` 只适用于客户已经审核过的外部监管器；`--remote-workdir` 是目标机上的交接目录；`--dry-run` 只预检，不写配置、不启停服务：

```bash
# 首台 FE 部署成功后，在受控窗口设置初始 root 密码和系统变量
StarCli --config /etc/starrocks/fe-01.json --target-host sr-01.example.internal \
  --ssh-key /root/.ssh/id_ed25519 --setup

# 客户已有 supervisor 等监管器时，使用已完成第3节准备的BE配置
# 这是替代部署路线，不在已经运行的BE上重复执行
StarCli --config /etc/starrocks/be-01.json --target-host sr-01.example.internal \
  --ssh-key /root/.ssh/id_ed25519 --no-systemd

# 维护计划只读预览；通过后才去掉 --dry-run 执行
StarCli --service configure --cluster-config /etc/starrocks-maintenance/production.json \
  --change-file /etc/starrocks-maintenance/audit-policy.json --dry-run
```

`--clean` 和 `--force` 只用于已批准退役或确认数据可删除的重建场景，实际执行前必须完成备份、成员迁移和双人复核。下面命令仅展示参数组合，执行前必须替换目标和确认清单：

```bash
# 先从 FE/BE 集群完成官方退役和副本迁移，再清理本节点（破坏性）
# StarCli --config /etc/starrocks/be-retire.json --deploy be --target-host sr-03.example.internal --clean

# 仅在已确认原目录可删除、需要同路径重建时使用（破坏性）
# StarCli --config /etc/starrocks/be-rebuild.json --deploy be --target-host sr-03.example.internal --force --verify
```

`--disable-ssh-host-check` 不属于生产默认组合。只有在隔离实验或已由独立系统完成指纹核验的临时场景才可显式使用；生产中遇到指纹变化应先停下调查：

```bash
# 仅限隔离临时场景；生产不要复制此开关
# StarCli --config /etc/starrocks/fe-01.json --target-host sr-01.example.internal \
#   --ssh-key /root/.ssh/id_ed25519 --disable-ssh-host-check --dry-run
```

## 5. 接管已有集群：完整维护清单

已有集群不要重新 deploy、重新生成身份或重新 format。先从 `SHOW FRONTENDS`、`SHOW BACKENDS`、`SHOW COMPUTE NODES`、systemd unit 和实际 `fe.conf/be.conf/cn.conf` 交叉填写清单。维护文件 `/etc/starrocks-maintenance/production.json` 权限 0600，父目录 0700：

```json
{
  "cluster_name":"production",
  "state_dir":"/var/lib/starcli-maintenance/production",
  "ssh_user":"root", "ssh_port":22, "ssh_key":"/root/.ssh/id_ed25519",
  "root_password":"REPLACE_WITH_EXISTING_CONTROLLED_SECRET",
  "consistent_keys":{"fe":["audit_log_enable_compress","audit_log_delete_age"],"be":["sys_log_roll_num"]},
  "node_specific_keys":{"be":["mem_limit"]},
  "nodes":[
    {"id":"fe1","role":"fe","host":"192.0.2.11","starrocks_home":"/usr/local/starrocks"},
    {"id":"fe2","role":"fe","host":"192.0.2.12","starrocks_home":"/usr/local/starrocks"},
    {"id":"fe3","role":"fe","host":"192.0.2.13","starrocks_home":"/usr/local/starrocks"},
    {"id":"be1","role":"be","host":"192.0.2.11","starrocks_home":"/usr/local/starrocks"},
    {"id":"be2","role":"be","host":"192.0.2.12","starrocks_home":"/usr/local/starrocks"},
    {"id":"be3","role":"be","host":"192.0.2.13","starrocks_home":"/usr/local/starrocks"}
  ]
}
```

先只读接管，禁止跳过拒绝：

```bash
StarCli --service status --cluster-config /etc/starrocks-maintenance/production.json
StarCli --service check --cluster-config /etc/starrocks-maintenance/production.json
StarCli --service prepare --cluster-config /etc/starrocks-maintenance/production.json --dry-run
StarCli --service prepare --cluster-config /etc/starrocks-maintenance/production.json
```

`check` 验证完整成员、同角色共同配置、节点固有差异、服务身份、运行值和数据路径。文件相同但运行值不同表示尚未重启或曾被在线修改；不能只看配置文件宣布一致。`prepare` 只安装 StarCli 专属维护策略和优雅停止边界，不重启服务，也不让 FE/BE/CN 自动重新读取配置。

## 6. FE 日志占满磁盘：先诊断再治理

先保存独立诊断输入 `/etc/starrocks/fe-log-check.json`（0600），不复用带 deploy 的配置；下例 SQL 连接从目标机发出，查询本机 FE：

```json
{"starrocks_home":"/usr/local/starrocks","fe_host":"127.0.0.1","fe_query_port":9030,"root_password":"REPLACE_WITH_EXISTING_CONTROLLED_SECRET","user":"starrocks","group":"starrocks"}
```

在每台 FE 单独执行，第二、三台只改 target-host：

```bash
StarCli --config /etc/starrocks/fe-log-check.json --check-fe-logs \
  --target-host sr-01.example.internal --ssh-key /root/.ssh/id_ed25519
```

重点看 `FE_LOG_CHECK` 中的目录、文件系统、按类型的占用、文件层/运行层 `drift` 和余量。`fe.audit.log` 记录 SQL 审计，批量 INSERT 可能快速增长；`fe.out` 不受审计轮转参数控制。`rotation_verified=false` 只表示本次是只读检查，没有制造轮转。退出 0 且出现 `FE_LOG_CHECK_PASS` 才算检查完成；活动日志不能直接 `rm` 或 truncate。

在确认审计保留要求、日增长、挂载和容量后，先生成 `/etc/starrocks-maintenance/audit-policy.json`：

```json
{"common":{"fe":{"audit_log_enable_compress":true,"audit_log_delete_age":"7d"}}}
```

```bash
StarCli --service configure --cluster-config /etc/starrocks-maintenance/production.json \
  --change-file /etc/starrocks-maintenance/audit-policy.json --dry-run
StarCli --service configure --cluster-config /etc/starrocks-maintenance/production.json \
  --change-file /etc/starrocks-maintenance/audit-policy.json
StarCli --service restart --cluster-config /etc/starrocks-maintenance/production.json --role fe --wait-timeout 600
StarCli --service check --cluster-config /etc/starrocks-maintenance/production.json
```

`configure` 原子写入并保存原配置摘要；`dry-run` 不写入。`restart` 每次处理一个 FE，保留多数派，单台成功并读回后才继续。任一节点超时或业务读写失败，停止后续节点，保留 journal 和 backup；不要强杀、不要跳过漂移拒绝、不要直接删除日志。

## 7. 配置层、动态参数与回退

持久配置使用 `--change-file` 的 `common` 和 `nodes` 分组。共同策略放 `common`；容量或 JVM 等确需差异的节点值放 `nodes`，并在 `node_specific_keys` 备案。不能用 `nodes` 掩盖本应统一的安全、日志或成员策略。

在线临时参数使用 `--reload-file`，必须声明作用域。把下列 JSON 保存为 `/etc/starrocks-maintenance/slow-query-runtime.json`，这是客户输入：

```json
{"scope":"fe-cluster","common":{"fe":{"qe_slow_log_ms":7000}}}
```

```bash
StarCli --service reload --cluster-config /etc/starrocks-maintenance/production.json --reload-file /etc/starrocks-maintenance/slow-query-runtime.json --dry-run
StarCli --service reload --cluster-config /etc/starrocks-maintenance/production.json --reload-file /etc/starrocks-maintenance/slow-query-runtime.json
```

reload 只改变运行值，不持久化，也不重新读取整份配置文件；应逐 FE 查询实际运行值。要永久保留，改用 configure，再按第 8 节滚动重启。`audit_log_enable_compress`、`audit_log_delete_age` 等静态项不能用 reload。

### 失败回退与状态对账分别使用

`state_dir` 由工具维护 `journal.json`、配置备份和历史。它不是客户手写配置；保留完整目录，不能删除锁、编辑摘要来绕过保护。rollback 面向最近可回退记录，并不是任意历史事务选择器。在 reload 或 configure 之后，先决定接受或回退，再启动其它维护动作，避免新的 journal 覆盖最近操作入口。

动态参数效果不合适时，在开始其它维护前回退：

```bash
StarCli --service rollback --cluster-config /etc/starrocks-maintenance/production.json
StarCli --service check --cluster-config /etc/starrocks-maintenance/production.json
```

文件落盘失败或需撤回最近文件变更时，rollback 恢复原文件；它不会自动重启使旧文件生效。先核对输出 `rollback-files-complete`、实际服务与文件，再在足够多数派/副本条件下显式重启受影响角色并 check，最后业务读回。已开始其它维护、原记录不再是最近记录时，保全 history/备份，由负责人根据原配置制定新 configure 变更，不把旧 history 改名覆盖 journal。

若动作被中断但已核实无需回退、各服务不再 activating/deactivating，可单独对账：

```bash
StarCli --service status --cluster-config /etc/starrocks-maintenance/production.json
StarCli --service recover --cluster-config /etc/starrocks-maintenance/production.json
StarCli --service check --cluster-config /etc/starrocks-maintenance/production.json
```

recover 只关闭记录，不恢复配置、不启服务。服务未恢复时停在这里，先按下一节明确恢复需要的节点；不要把 recover 固定接在 rollback 后当作必跑步骤。

若回退摘要与当前文件不一致，工具会拒绝覆盖外部管理员的新变更。先保全双方内容、重新 check，再按审批后的值生成新变更文件。`recover` 只关闭中断记录，不保证服务已启动，也不代替业务读写复验。

## 8. 生命周期：在线和停服两条路径

在线单节点维护：

```bash
StarCli --service stop --cluster-config /etc/starrocks-maintenance/production.json --role be --node be2
StarCli --service status --cluster-config /etc/starrocks-maintenance/production.json
StarCli --service start --cluster-config /etc/starrocks-maintenance/production.json --role be --node be2
StarCli --service check --cluster-config /etc/starrocks-maintenance/production.json
```

多 FE/BE 在线维护必须满足多数派、剩余副本、业务写入确认和容量条件。单 FE、单 BE、单 CN 或副本不足时不要绕过保护，使用明确停服窗口：

```bash
StarCli --service stop --cluster-config /etc/starrocks-maintenance/production.json --stop-mode offline
StarCli --service status --cluster-config /etc/starrocks-maintenance/production.json --stop-mode offline
StarCli --service start --cluster-config /etc/starrocks-maintenance/production.json --stop-mode offline
StarCli --service check --cluster-config /etc/starrocks-maintenance/production.json
```

`--wait-timeout` 范围为 10～3600 秒，默认 300；超时不强杀、不自动继续下一节点。完整停机后第一台 FE 可能尚未形成多数派，按清单顺序启动足够 FE 后再做 status/check。进程 Active 不是业务恢复，必须完成代表性 SQL 读写、tablet/recovery 和客户端重连验证。

## 9. shared-data FE/CN

已经完成对象存储和存储卷规划的集群可接入 CN；StarCli 不创建对象存储、不迁移身份。清单必须包含全部 FE 和 CN。本段独立于三 FE/三 BE 案例，适用于已有的一 FE/一 CN；多节点现场必须填全部成员。先创建 `/etc/starrocks-maintenance/cn-production.json`（0700 父目录、0600 文件）：

```json
{"cluster_name":"cn-production","state_dir":"/var/lib/starcli-maintenance/cn-production","ssh_user":"root","ssh_key":"/root/.ssh/id_ed25519","root_password":"REPLACE_WITH_EXISTING_CONTROLLED_SECRET","nodes":[{"id":"fe1","role":"fe","host":"192.0.2.11","starrocks_home":"/usr/local/starrocks"},{"id":"cn1","role":"cn","host":"192.0.2.11","starrocks_home":"/usr/local/starrocks"}]}
```

将以下输入保存为 `/etc/starrocks-maintenance/cn-runtime.json`；6 只演示如何指定线程数，需按 CPU 和负载审批：

```json
{
  "scope": "node",
  "nodes": {"cn1": {"scanner_thread_pool_thread_num": 6}}
}
```

```bash
StarCli --service status --cluster-config /etc/starrocks-maintenance/cn-production.json
StarCli --service check --cluster-config /etc/starrocks-maintenance/cn-production.json
StarCli --service prepare --cluster-config /etc/starrocks-maintenance/cn-production.json --dry-run
StarCli --service prepare --cluster-config /etc/starrocks-maintenance/cn-production.json
StarCli --service reload --cluster-config /etc/starrocks-maintenance/cn-production.json --reload-file /etc/starrocks-maintenance/cn-runtime.json --node cn1 --dry-run
StarCli --service reload --cluster-config /etc/starrocks-maintenance/cn-production.json --reload-file /etc/starrocks-maintenance/cn-runtime.json --node cn1
```

需要撤销本轮运行值时，在其它维护前执行 `StarCli --service rollback --cluster-config /etc/starrocks-maintenance/cn-production.json` 并 check。单 CN 重启使用以下停服流程，先停止业务写入，确认对象存储和恢复材料可用：

```bash
StarCli --service restart --cluster-config /etc/starrocks-maintenance/cn-production.json \
  --role cn --node cn1 --stop-mode offline --wait-timeout 600
StarCli --service check --cluster-config /etc/starrocks-maintenance/cn-production.json
```

单 CN 没有计算冗余，执行中查询会受影响。动态线程参数先结合查询并发和 CPU 余量设定，再验证对象存储表查询。多 CN 可在剩余容量足够时逐台 graceful，但仍要逐节点读回。

## 10. 故障处置和业务复验

| 现象 | 先做什么 | 禁止做什么 | 成功判据 |
| --- | --- | --- | --- |
| check 拒绝配置漂移 | 保存 status、逐节点比对文件和运行值 | 不用 force/clean 覆盖 | 差异有审批，重新 check 通过 |
| configure 中途失败 | 保留 journal/backup，status 对账后 rollback | 不手工删 backup，不继续下一角色 | 文件摘要、服务、成员和读写恢复 |
| restart 超时 | 观察原 PID、服务状态和日志；延长 timeout 前先查原因 | kill -9、删除 PID、第二次启动 | 原服务明确 active/healthy 后再继续 |
| 日志仍增长 | 看 FE audit、普通日志、fe.out 和文件系统余量 | `rm fe.log` 或 truncate 活动文件 | 新策略运行值读回，容量趋势进入告警范围 |
| 回退拒绝外部变更 | 保全当前与事务两份内容，重新审查 | 强行覆盖管理员新改动 | 新事务生成并 check 通过 |

每次成功后都必须做四层复验：成员/服务状态、文件和运行配置、磁盘与日志增长、代表性 SQL 读写。StarCli 的退出 0 只代表工具动作满足自身判据，不代表业务 SLA、数据零丢失或自动完成灾备。

## 11. 实测边界和官方依据

2026-12-13 的项目验收（`tools-starcli-maintenance-final-20261213`，源码及 Rocky8 冻结程序）记录：StarCli 3.5.14 真实验证覆盖三 FE/三 BE 的逐台配置、启停、回退和 303 条业务读回，以及一 FE/一 CN S3 兼容对象存储的动态参数、停启、回退和业务读回。实验使用小规模隔离资源；不外推生产容量、吞吐、七天长稳和物理故障域。

官方依据：

- [StarRocks 部署总览](https://docs.starrocks.io/docs/deployment/deployment_overview/)
- [StarRocks 日志管理](https://docs.starrocks.io/docs/administration/management/logs/)
- [3.5.14 Config.java](https://github.com/StarRocks/starrocks/blob/3.5.14/fe/fe-core/src/main/java/com/starrocks/common/Config.java)
- [3.5.14 Log4jConfig.java](https://github.com/StarRocks/starrocks/blob/3.5.14/fe/fe-core/src/main/java/com/starrocks/common/Log4jConfig.java)
- [FE/BE/CN 官方停止脚本](https://github.com/StarRocks/starrocks/tree/3.5.14/bin)

完整矩阵和原始证据保存在项目验收入口；本文件只把已接受行为转换为客户可执行步骤，不要求客户阅读源码或内部日志。
