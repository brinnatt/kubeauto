# KafkaCli 生产维护实践：调参、滚动生效与恢复

[返回 KafkaCli 手册](README.md)。本文把部署、写入确认、配置变更、维护和恢复串成一个连续案例。首次实施先走第 1～4 节；已有集群从第 5 节接管；出现异常直接查第 9 节。所有 JSON 均明确标注输入或输出，不需要阅读源码拼参数。

本文面向 Linux/Kafka 运维人员，要求已掌握分区、副本和变更窗口。推荐路线是“确认执行环境 → 新建或登记既有集群 → 消息基线 → 一次变更 → 读回 → 接受或回退”。本文主线为已验证的本地存储维护，不把部署认证改造或 Kafka 升级混进日常启停。

- [环境、版本和客户映射](#1-本例环境与能说明什么)
- [副本与维护余量](#2-一次写入与一次维护分别依赖什么)
- [全新集群安装](#3-准备并建立集群)
- [消息、认证和巡检](#4-先验证一条业务通路)
- [已有集群独立接管](#5-登记维护清单并先做检查)
- [单机与集群启停](#6-日常启停单节点与集群)
- [文件及动态调参](#7-修改配置先判断作用层再执行)
- [回退和业务复验](#8-使用事务回退并核对原业务数据)
- [故障处置](#9-异常时停在哪里怎样恢复)
- [实测结果](#10-本次实测结果与边界)

## 1. 本例环境与能说明什么

真实验证使用 Apache Kafka **4.3.1**、KRaft、Linux amd64、Rocky Linux 8.10、OpenJDK 17.0.21.1。控制机运行源码和 Rocky 8 冻结版 KafkaCli，通过 SSH 管理 systemd 服务。先单独验证一台 combined 节点，再建立独立的三 Controller、三 Broker 集群，二者不共用 cluster ID 或数据目录。

| 主机 | 集群角色及 node.id | 实测内存 | 集群监听 |
| --- | --- | --- | --- |
| 192.168.47.137 | Controller 1、Broker 4；维护执行端 | 约 7.5 GiB | 19093、19092 |
| 192.168.47.131 | Controller 2、Broker 5 | 约 3.5 GiB | 19093、19092 |
| 192.168.47.132 | Controller 3、Broker 6 | 约 3.5 GiB | 19093、19092 |

每进程测试堆为 192～256 MiB，只用于本例的少量消息和功能核验。它不构成生产内存、吞吐、长稳或物理故障域建议。生产应分离 Controller 与 Broker 的资源和故障域，按峰值写入、保留周期、副本、恢复流量与 OS page cache 规划。

本维护入口只验收 Kafka 4.3.1 本地存储集群，启用分层存储（`remote.log.storage.system.enable=true`）时会拒绝接管。官方 4.3 升级说明在 4.3.2 中列出 KAFKA-20732 的修复：分层存储在 leader 切换后，按大小保留可能删除仍应保留的本地与远端数据。分层存储客户须单独评估官方修复及升级方案，不能套用本例的保留策略变更；本例不升级生产版本。

实验使用隔离网络的 PLAINTEXT 监听。客户跨不可信网络须使用已验收的 TLS/SASL 集群和管理客户端文件；不能从本例推定安全协议改造已完成。维护入口复用现有客户端认证，不负责在线迁移认证协议、成员身份或磁盘位置。

实验目录是 `/tmp/kafka-maintenance-live`，独占测试服务名是 `kafkacli-maintenance-c1` 等；测试结束全部回收。下文客户操作使用持久路径和正常部署服务名，映射如下，不能把临时实验目录用作生产数据目录：

| 用途 | 本次真实实验 | 下文客户部署示例 |
| --- | --- | --- |
| Kafka 发行包 | `/tmp/kafka-maintenance-live/kafka` | `/opt/kafka` |
| 节点数据 | `data-c1`、`data-b1` 等独立目录 | `/data/kafka/controller`、`/data/kafka/broker` |
| 私有维护事务 | `/tmp/kafka-maintenance-live/state` | `/var/lib/kafkacli` |
| Controller / Broker 服务 | `kafkacli-maintenance-cN` / `bN` | `kafka-controller-N` / `kafka-broker-N` |
| 管理 SSH | 测试专属临时密钥，结束删除 | 客户批准的管理私钥和已核验 known_hosts |

下面的地址保留实际实验拓扑，迁移到客户现场时替换为客户的主机、端口、目录、服务账号与身份。不得将本例 cluster ID、目录 UUID 或测试密钥混入已有生产集群。

## 2. 一次写入与一次维护分别依赖什么

Controller 仲裁管理元数据；Broker 保存分区数据。生产者向分区 leader 发送记录，`acks=all` 等待 ISR 的确认；`min.insync.replicas` 决定此时允许写入的最小 ISR 数。三副本、最小 ISR 为 2 且三副本均已追平时，逐台维护有一个副本的余量。副本已经缺失或某 Topic 只有一个副本，就不能直接套用这个判断。

```mermaid
flowchart LR
    Admin["维护执行端：完整清单与事务"] --> SSH["SSH：核对身份、配置和 systemd"]
    SSH --> C["Controller 1、2、3：KRaft 元数据仲裁"]
    SSH --> B["Broker 4、5、6：分区副本"]
    App["生产者：acks=all"] --> L["分区 Leader"]
    L --> R["ISR：同步副本确认"]
    R --> ACK["满足确认条件后响应生产者"]
    B --> L
    C --> B
```

维护前检查当前集群成员、Controller 进程、仲裁追平、Broker 登记与分区 ISR。滚动时每次只停止一个节点，恢复健康后才处理下一个。身份一致不等于所有配置内容逐字相同：`node.id`、监听地址和数据目录可以不同；同角色共同策略和动态覆盖必须一致。

若生产者遇到超时，结果可能未知；不能仅因工具返回失败就认定消息没写入。应用重试、幂等生产者、业务去重和消费位点由业务协议负责。本例用唯一消息账本核对维护前已确认的记录，不把工具执行成功扩大为业务恰好一次保证。

## 3. 准备并建立集群

已有健康集群请直接进入第 5 节，**不要重跑 deploy 接管**。下面只适用于全新、独立、空数据目录。每台主机先由管理员准备：校验过的 Kafka 4.3.1 发行包、Java 17+、`kafka` 用户/组、数据盘、KafkaCli、SSH 与已核验主机指纹。安装目录 `/opt/kafka` 在每台实际执行端存在，管理执行端也需要 Kafka/JDK 来调用官方客户端脚本。

在维护执行端以有管理权限的账号创建输入目录并核对程序：

```bash
umask 077
install -d -m 0700 /etc/kafka /srv/kafka-change /var/lib/kafkacli
command -v KafkaCli
java -version
KafkaCli --help
```

`/opt/kafka` 是已校验发行包，不是工具下载目录。每台主机检查 `findmnt --target /data/kafka`、`df -h /data/kafka`、`id kafka`，确认数据路径为独享空目录，不能因目录为空就删除其父盘数据。SSH 身份须已经核验并登记 known_hosts。只在初始化新集群时执行以下 UUID 生成；每条生成命令退出 0 才继续，记录结果并核对三个目录 UUID 互不相同。

在维护执行端设置以下输入，目录和密钥须事先存在：

```bash
C1=192.168.47.137
C2=192.168.47.131
C3=192.168.47.132
ADMIN_KEY=/root/.ssh/id_ed25519
KAFKA_HOME=/opt/kafka
BROKERS="$C1:19092,$C2:19092,$C3:19092"
QUORUM="$C1:19093,$C2:19093,$C3:19093"
CLUSTER_ID="$($KAFKA_HOME/bin/kafka-storage.sh random-uuid)"
D1="$($KAFKA_HOME/bin/kafka-storage.sh random-uuid)"
D2="$($KAFKA_HOME/bin/kafka-storage.sh random-uuid)"
D3="$($KAFKA_HOME/bin/kafka-storage.sh random-uuid)"
INITIAL="1@$C1:19093:$D1,2@$C2:19093:$D2,3@$C3:19093:$D3"
```

`CLUSTER_ID` 三台共用，D1～D3 是每台独立的目录 UUID，不能相互复制。将它们登记在客户的变更记录中。它们是新集群初始化输入；已有集群的真实身份从受控资产记录、`meta.properties` 和 Quorum 输出交叉核对，不能重新生成。

本例一次声明三个初始选民。首批 Controller 在全部启动前可能暂不能形成仲裁；在这一阶段只核对各节点进程与监听，三台全部加入后再验 Quorum。也可按 [README 的逐台动态加入主线](README.md#主线一逐台建立-controller-仲裁)实施，两种初始化路径不能混用。

```bash
KafkaCli --target-host "$C1" --ssh-user root --ssh-key "$ADMIN_KEY" \
  --deploy controller --controller-scope cluster --kafka-home "$KAFKA_HOME" \
  --node-id 1 --cluster-id "$CLUSTER_ID" --initial-controllers "$INITIAL" \
  --controller-quorum-bootstrap-servers "$QUORUM" --metadata-log-dir /data/kafka/controller-metadata \
  --advertised-host "$C1" --controller-listen-host 0.0.0.0 --controller-listen-port 19093 \
  --log-dirs /data/kafka/controller --user kafka --group kafka
KafkaCli --target-host "$C2" --ssh-user root --ssh-key "$ADMIN_KEY" \
  --deploy controller --controller-scope cluster --kafka-home "$KAFKA_HOME" \
  --node-id 2 --cluster-id "$CLUSTER_ID" --initial-controllers "$INITIAL" \
  --controller-quorum-bootstrap-servers "$QUORUM" --metadata-log-dir /data/kafka/controller-metadata \
  --advertised-host "$C2" --controller-listen-host 0.0.0.0 --controller-listen-port 19093 \
  --log-dirs /data/kafka/controller --user kafka --group kafka
KafkaCli --target-host "$C3" --ssh-user root --ssh-key "$ADMIN_KEY" \
  --deploy controller --controller-scope cluster --kafka-home "$KAFKA_HOME" \
  --node-id 3 --cluster-id "$CLUSTER_ID" --initial-controllers "$INITIAL" \
  --controller-quorum-bootstrap-servers "$QUORUM" --metadata-log-dir /data/kafka/controller-metadata \
  --advertised-host "$C3" --controller-listen-host 0.0.0.0 --controller-listen-port 19093 \
  --log-dirs /data/kafka/controller --user kafka --group kafka
```

三个 Controller 具备仲裁后，按同一身份部署三个 Broker。以下是 Broker 4；另两台分别将目标、宣告地址改为 C2/C3，node-id 改为 5/6：

```bash
KafkaCli --target-host "$C1" --ssh-user root --ssh-key "$ADMIN_KEY" \
  --deploy broker --kafka-home "$KAFKA_HOME" --node-id 4 --cluster-id "$CLUSTER_ID" \
  --controller-quorum-bootstrap-servers "$QUORUM" --advertised-host "$C1" \
  --broker-listen-host 0.0.0.0 --broker-listen-port 19092 \
  --log-dirs /data/kafka/broker --user kafka --group kafka \
  --extra-properties '{"offsets.topic.replication.factor":3,"transaction.state.log.replication.factor":3,"transaction.state.log.min.isr":2,"min.insync.replicas":2}'
```

同一 shell 中，第二、三台 Broker 的完整调用如下，每条成功后才继续：

```bash
KafkaCli --target-host "$C2" --ssh-user root --ssh-key "$ADMIN_KEY" \
  --deploy broker --kafka-home "$KAFKA_HOME" --node-id 5 --cluster-id "$CLUSTER_ID" \
  --controller-quorum-bootstrap-servers "$QUORUM" --advertised-host "$C2" \
  --broker-listen-host 0.0.0.0 --broker-listen-port 19092 \
  --log-dirs /data/kafka/broker --user kafka --group kafka \
  --extra-properties '{"offsets.topic.replication.factor":3,"transaction.state.log.replication.factor":3,"transaction.state.log.min.isr":2,"min.insync.replicas":2}'
KafkaCli --target-host "$C3" --ssh-user root --ssh-key "$ADMIN_KEY" \
  --deploy broker --kafka-home "$KAFKA_HOME" --node-id 6 --cluster-id "$CLUSTER_ID" \
  --controller-quorum-bootstrap-servers "$QUORUM" --advertised-host "$C3" \
  --broker-listen-host 0.0.0.0 --broker-listen-port 19092 \
  --log-dirs /data/kafka/broker --user kafka --group kafka \
  --extra-properties '{"offsets.topic.replication.factor":3,"transaction.state.log.replication.factor":3,"transaction.state.log.min.isr":2,"min.insync.replicas":2}'
KafkaCli --kafka-home "$KAFKA_HOME" --bootstrap-server "$BROKERS" --status
```

最后检查仲裁 leader/voters 和 Broker 列表，与 1/2/3 和 4/5/6 对应；任何节点缺失先诊断，不继续创建生产 Topic。这里 `--extra-properties` 是部署时的 JSON 输入，不是后续动态配置接口。内部 Topic 的副本数必须符合 Broker 数量；三 Broker 的示例不要直接用于单 Broker。部署失败先保留错误和磁盘身份，禁止用 `clean-data`、删除 `meta.properties` 或反复 format 修复不明故障。

## 4. 先验证一条业务通路

在维护执行端创建专用验证 Topic。`--replication-factor 3` 需要三台 Broker 已就绪：

```bash
KafkaCli --kafka-home "$KAFKA_HOME" --bootstrap-server "$BROKERS" \
  --topic-create --topic orders-maintenance-check --partitions 3 --replication-factor 3
KafkaCli --kafka-home "$KAFKA_HOME" --bootstrap-server "$BROKERS" \
  --topic-describe --topic orders-maintenance-check
KafkaCli --kafka-home "$KAFKA_HOME" --bootstrap-server "$BROKERS" \
  --produce --topic orders-maintenance-check --message 'change-order-0001'
KafkaCli --kafka-home "$KAFKA_HOME" --bootstrap-server "$BROKERS" \
  --consume --topic orders-maintenance-check --consumer-group change-check-before --max-messages 1
```

每个分区的 Leader 必须有效，ISR 与 Replicas 相同；消费输出应包含这次唯一消息。保留该 Topic，在维护完成后换一个新的消费组再次读取同一条消息。新组使用工具的 earliest 逻辑；复用已消费的组会从其提交位点继续等待，不能据此误判消息丢失。

### 已有安全集群：先准备客户端文件

安全集群给本节全部业务/指标命令追加 `--command-config /etc/kafka/admin-client.properties`。该文件是客户输入，不由 metrics 生成。下面为已启用 SASL_SSL + PLAIN、服务端不要求客户端证书的示例；向平台管理员领取实际协议、账号、CA truststore，不把它用于不同协议的 Controller 监听：

```properties
security.protocol=SASL_SSL
sasl.mechanism=PLAIN
sasl.jaas.config=org.apache.kafka.common.security.plain.PlainLoginModule required username="monitor" password="REPLACE_WITH_REAL_PASSWORD";
ssl.truststore.type=JKS
ssl.truststore.location=/etc/kafka/client.truststore.jks
ssl.truststore.password=REPLACE_WITH_TRUSTSTORE_PASSWORD
ssl.endpoint.identification.algorithm=https
```

通过受控编辑器保存为 0600，truststore 必须在执行端真实存在，证书匹配 Broker 宣告名。properties 不展开 shell 环境变量；特殊口令按 JAAS/properties 转义。SCRAM 或双向 TLS 必须使用对应配置，不能照抄此模板。这里复用已有安全集群，未将本例 PLAINTEXT 实验宣称为新安全部署实测。

```bash
KafkaCli --kafka-home /opt/kafka --bootstrap-server "$BROKERS" \
  --command-config /etc/kafka/admin-client.properties --group-list
KafkaCli --kafka-home /opt/kafka --bootstrap-server "$BROKERS" \
  --command-config /etc/kafka/admin-client.properties --metrics-json
```

`--metrics-json` 输出到控制台，不需要手写 JSON；日志可能同流输出，不能把整个 stdout 当纯 JSON。各段 `ok=true` 表示采集成功，还须检查 `partition_health.under_replicated_partitions=0`、Quorum 与资产一致、lag 满足业务预算。任一 `ok=false` 保留 error，先修认证/端点/权限；不要把缺失值当零。对明文隔离实验省略 command-config，不创建虚假的认证文件。

## 5. 登记维护清单并先做检查

维护清单是新的独立 **JSON 输入文件**，与旧部署 `--config` 文件分开。 变更窗口内应由一名负责人冻结其它手工/API 配置变更；工具的维护锁协调使用本入口的操作，不能阻止其它管理员直接调用 Kafka 或修改文件。发现外部变更时先停步审阅，不能用重试覆盖。既有集群从已批准的资产和节点配置填写，不猜测编号或路径。本节可独立执行，**不依赖前面新建时的变量**。在维护执行端核对每台实际 unit、配置文件中的 node.id/角色、各磁盘 `meta.properties` 的 cluster.id，以及 Kafka Quorum 的成员。若现场身份不是下表 1～6，先完整修改 JSON，不仅替换 cluster_id。

设置本节管理端点；新集群使用前面登记的 ID，已有集群输入刚核对的真实 ID，**不要运行 random-uuid**：

```bash
C1=192.168.47.137
C2=192.168.47.131
C3=192.168.47.132
KAFKA_HOME=/opt/kafka
BROKERS="$C1:19092,$C2:19092,$C3:19092"
read -r -p '输入已核对的实际cluster.id: ' CLUSTER_ID
: "${CLUSTER_ID:?cluster.id不能为空}"
umask 077
install -d -m 0700 /etc/kafka /var/lib/kafkacli
```

下面生成完整输入 `/etc/kafka/maintenance.json`；只有这个 shell heredoc 展开变量。节点地址仍须与上面三个端点一并替换，文件保存后复核：

```bash
install -d -m 0700 /var/lib/kafkacli
umask 077
cat > /etc/kafka/maintenance.json <<EOF
{
  "schema": 1,
  "cluster_id": "$CLUSTER_ID",
  "client_home": "/opt/kafka",
  "bootstrap_server": "$BROKERS",
  "state_dir": "/var/lib/kafkacli",
  "ssh": {
    "user": "root", "port": 22,
    "key": "/root/.ssh/id_ed25519",
    "known_hosts": "/root/.ssh/known_hosts"
  },
  "nodes": [
    {"name":"c1","host":"192.168.47.137","role":"controller","node_id":1,"kafka_home":"/opt/kafka","config":"/opt/kafka/config/controller-1.properties","service":"kafka-controller-1"},
    {"name":"b1","host":"192.168.47.137","role":"broker","node_id":4,"kafka_home":"/opt/kafka","config":"/opt/kafka/config/server-broker-4.properties","service":"kafka-broker-4"},
    {"name":"c2","host":"192.168.47.131","role":"controller","node_id":2,"kafka_home":"/opt/kafka","config":"/opt/kafka/config/controller-2.properties","service":"kafka-controller-2"},
    {"name":"b2","host":"192.168.47.131","role":"broker","node_id":5,"kafka_home":"/opt/kafka","config":"/opt/kafka/config/server-broker-5.properties","service":"kafka-broker-5"},
    {"name":"c3","host":"192.168.47.132","role":"controller","node_id":3,"kafka_home":"/opt/kafka","config":"/opt/kafka/config/controller-3.properties","service":"kafka-controller-3"},
    {"name":"b3","host":"192.168.47.132","role":"broker","node_id":6,"kafka_home":"/opt/kafka","config":"/opt/kafka/config/server-broker-6.properties","service":"kafka-broker-6"}
  ]
}
EOF
KafkaCli --maintenance check --maintenance-inventory /etc/kafka/maintenance.json
KafkaCli --maintenance status --maintenance-inventory /etc/kafka/maintenance.json
```

`service` 填 unit 名，不带 `.service`。KafkaCli 生成的普通 unit 符合此入口的监管契约；自定义服务必须使用 Kafka 启动脚本直接执行指定配置，`Restart=on-failure` 且成功退出码含 143。维护不接管 nohup、容器、包装 shell 或不明进程。各受管主机还须有可用的 `python3`（远端维护程序使用标准库，已在本例 Python 3.6.8 和 3.12.16 上执行）；维护执行端运行源码时沿 README 的 Python 3.8+ 与依赖要求，使用冻结版时不依赖执行端 Python。

安全集群在 JSON 根级补上 `"command_config":"/etc/kafka/admin-client.properties"`。文件在**维护执行端**，包含客户端协议、身份与证书引用；各节点服务端配置仍在各节点。SSH 用户须具备节点读取、配置原子替换及 systemd 管理权限；不自动关闭主机指纹检查，不自动 sudo。

`check` 成功输出 `KAFKA_MAINTENANCE_CHECK_PASS nodes=6`；`status` 输出脱敏节点状态和文件 SHA256。任一节点身份、配置共同项、动态覆盖或健康不满足条件就停步。单节点筛选也必须登记完整集群，不能删掉“不想操作”的节点逃避一致性检查。

`status` 的 JSON 是**输出**：`health.voters` 是当前 Controller 编号，`health.brokers` 是已登记在线 Broker 编号，`health.leader_id` 是当前仲裁 leader；`nodes` 每项给出 `name/role/node_id/active/config_sha256`。摘要用于逐节点核对变更前后文件，并不要求不同节点的完整文件摘要相同。清单节点失败、健康不满足条件或命令非零时，不会生成可当作完整健康结果的 JSON；先按第 9 节诊断，不把空输出当作正常。

共同配置检查支持工具生成的 UTF-8 `key=value` 格式，保留注释。重复键、续行、转义键等有歧义的 properties 会拒绝，先按 Kafka 官方语义审阅并整理，不通过忽略校验继续操作。该入口不替客户推断任意历史手工文件的含义。

## 6. 日常启停：单节点与集群

先看一台 Broker 的重启计划，再执行。计划会读取全清单及当前状态；它不会启停，也不证明稍后执行一定成功：

```bash
KafkaCli --maintenance restart --maintenance-inventory /etc/kafka/maintenance.json \
  --maintenance-node b1 --maintenance-timeout 300 --maintenance-dry-run
KafkaCli --maintenance restart --maintenance-inventory /etc/kafka/maintenance.json \
  --maintenance-node b1 --maintenance-timeout 300
```

不带 `--maintenance-node` 就逐台滚动管理完整清单：Broker 在前，Controller 在后，并将当前 Controller leader 放到最后。每个节点恢复后重新检查集群健康。返回 `KAFKA_MAINTENANCE_NODE_PASS b1` 表示该节点维护闭环完成；最后必须有 `KAFKA_MAINTENANCE_PASS action=restart`，再进行业务读回。中途失败时前面已完成的节点保留现状，不把“部分完成”当作整集群成功。

单节点 stop 默认仍要求副本与仲裁余量；start 复用原数据身份，不做 format、不重新部署：

```bash
KafkaCli --maintenance stop --maintenance-inventory /etc/kafka/maintenance.json --maintenance-node b1
KafkaCli --maintenance start --maintenance-inventory /etc/kafka/maintenance.json --maintenance-node b1
```

整集群 stop 是业务中断动作，先停止/排空上游写入，确认维护窗口和应用重试策略，再显式执行：

```bash
KafkaCli --maintenance stop --maintenance-inventory /etc/kafka/maintenance.json --maintenance-outage
KafkaCli --maintenance start --maintenance-inventory /etc/kafka/maintenance.json
KafkaCli --maintenance check --maintenance-inventory /etc/kafka/maintenance.json
```

`--maintenance-outage` 表达已安排停机窗口，允许整集群停止或单机重启；它不绕过磁盘身份、服务身份和配置一致性。start 先拉起 Controller，再启动 Broker，等集群完整恢复才成功。

停止向受核验的 MainPID 发送 SIGTERM，并等待其退出，避免 systemd 停止超时后升级 SIGKILL。`--maintenance-timeout` 为 10～3600 秒，默认 300，作用于每个节点启停/健康等待，**不是整条命令总耗时上限**。超时不会强杀进程，工具返回非零并停止后续节点；按第 9 节恢复。

单机 combined 也使用同一入口，清单只保留一个 `role=standalone` 节点，配置为 `server-standalone.properties`、服务为 `kafka-standalone`。它没有仲裁/副本容错，restart、configure 和 stop 必须带 `--maintenance-outage`；不要把单机停机窗口解释成无感维护。

单机客户可使用下面的完整清单，而不必从集群 JSON 猜测删哪些字段。保存为 `/etc/kafka/maintenance-single.json`，把 `cluster_id` 替换为这台已有单机的真实身份；本例单机使用 29092/29093，与三 Controller 集群独立：

```json
{
  "schema": 1,
  "cluster_id": "替换为该单机真实的22字符cluster-id",
  "client_home": "/opt/kafka",
  "bootstrap_server": "192.168.47.137:29092",
  "state_dir": "/var/lib/kafkacli-single",
  "ssh": {
    "user": "root", "port": 22,
    "key": "/root/.ssh/id_ed25519",
    "known_hosts": "/root/.ssh/known_hosts"
  },
  "nodes": [
    {"name":"single","host":"192.168.47.137","role":"standalone","node_id":11,"kafka_home":"/opt/kafka","config":"/opt/kafka/config/server-standalone.properties","service":"kafka-standalone"}
  ]
}
```

```bash
KafkaCli --maintenance check --maintenance-inventory /etc/kafka/maintenance-single.json
KafkaCli --maintenance restart --maintenance-inventory /etc/kafka/maintenance-single.json \
  --maintenance-node single --maintenance-outage --maintenance-timeout 300
```

单机文件变更输入保存为 `/etc/kafka/single-change.json`：

```json
{"standalone":{"queued.max.requests":600}}
```

```bash
KafkaCli --maintenance configure --maintenance-inventory /etc/kafka/maintenance-single.json \
  --maintenance-change-file /etc/kafka/single-change.json --maintenance-outage --maintenance-dry-run
KafkaCli --maintenance configure --maintenance-inventory /etc/kafka/maintenance-single.json \
  --maintenance-change-file /etc/kafka/single-change.json --maintenance-outage
KafkaCli --maintenance check --maintenance-inventory /etc/kafka/maintenance-single.json
```

configure 自带重启，单机期间中断业务。先安排停写、保存配置和独立数据恢复材料，成功后独立生产/消费读回；要回退使用输出的真实事务路径。单机的节点编号、端口和服务必须与实际部署对应，不复制三 Controller 集群的身份。

## 7. 修改配置：先判断作用层，再执行

Kafka 配置优先级为：**单 Broker 动态覆盖 → 集群动态默认值 → server.properties → Kafka 默认值**。Topic 自己的保留/副本策略还可覆盖相应 Broker 默认。因而“把所有文件改成一样再重启”不必然得到相同有效值。

| 需求 | 入口与结果 | 何时不能照做 |
| --- | --- | --- |
| 调整请求队列上限 | configure 改同角色文件并逐台重启 | 已有配置漂移、无副本余量、文件存在外部变更 |
| 调整 Broker 线程池 | reload 写集群动态默认值，逐 Broker 读回，不重启 | 单 Broker 留有更高优先级覆盖；变更超过 Kafka 允许的倍率 |
| 撤销测试动态值 | reload 的 delete 删除动态覆盖，恢复继承 | 必须确认继承值；删除覆盖不是删除数据或删除配置文件 |
| 改 node.id / cluster.id / 角色 / 数据路径 / 认证协议 | 按专项迁移方案 | 本通用维护入口明确拒绝，不能塞进 change JSON 绕过 |

### 文件调参并滚动生效

保存 `/etc/kafka/file-change.json`，这是**输入**。角色对象中的所有配置应用于该角色的全部节点，不能用单节点筛选悄悄制造策略分叉：

```json
{"broker":{"queued.max.requests":700,"auto.create.topics.enable":false}}
```

先检查计划，确认所需停机余量，再执行：

```bash
KafkaCli --maintenance configure --maintenance-inventory /etc/kafka/maintenance.json \
  --maintenance-change-file /etc/kafka/file-change.json --maintenance-dry-run
KafkaCli --maintenance configure --maintenance-inventory /etc/kafka/maintenance.json \
  --maintenance-change-file /etc/kafka/file-change.json
```

程序先把原配置、摘要和变更意图写入 `state_dir` 中的私有事务 JSON，再以原子替换和摘要比对写入各节点文件。全部文件完成后，仅重启实际改动的角色节点。身份、监听、存储及其它配置和注释保留；文件已是目标值时不额外重启。

当前文件层封装如下；没有列出的参数不能通过这个入口修改：

| 配置 | 类型、单位与范围 | 含义和恢复注意 |
| --- | --- | --- |
| `queued.max.requests` | 整数，请求数，1～2147483647；官方默认 500 | 网络线程等待处理的请求队列上限；增大增加内存/排队风险 |
| `socket.request.max.bytes` | 整数，字节，1～2147483647；官方默认 104857600 | 单请求接收上限，与客户端消息和内存规划共同核对 |
| `log.retention.hours` | 整数，小时，-1～2147483647；官方默认 168 | Broker 保留默认；可能被 ms/minutes、动态值和 Topic 覆盖；缩短后删除的历史数据不能靠配置回退找回 |
| `auto.create.topics.enable` | JSON 布尔；官方默认 true | 关闭自动创建，业务上线前须显式建 Topic |

将已支持键的值设为 JSON `null` 表示从该角色文件删除此键，恢复其它配置层的继承；不是给 Java 写入字符串 `null`。Controller/standalone 角色也可用相应角色对象，但参数是否作用于该角色应按官方职责判断。值的上下限是接口校验范围，不是生产推荐值。

### 动态调参及撤销覆盖

例如 Broker `num.io.threads` 当前为默认 8，先缩小到 4 做受控验证。Kafka 对部分线程池限制单次变化在当前值的一半到两倍之间，不能从 8 一次跳到 1。

保存 `/etc/kafka/dynamic-change.json`：

```json
{"set":{"num.io.threads":4}}
```

```bash
KafkaCli --maintenance reload --maintenance-inventory /etc/kafka/maintenance.json \
  --maintenance-change-file /etc/kafka/dynamic-change.json --maintenance-dry-run
KafkaCli --maintenance reload --maintenance-inventory /etc/kafka/maintenance.json \
  --maintenance-change-file /etc/kafka/dynamic-change.json
```

这里 reload 是受控调用 Kafka 动态配置接口，**不发送 SIGHUP、不重启、不把整份文件当动态配置重读**。写入后检查集群默认值和每台 Broker 的有效值；单 Broker 更高优先级覆盖会拒绝变更，不能在输出成功时仍让部分节点继续使用其它值。

当前动态入口支持 `num.io.threads`、`num.network.threads`、`background.threads`、`min.insync.replicas`、`message.max.bytes`、`log.segment.bytes`、`log.retention.ms`、`log.retention.bytes`。数值均为 JSON 整数：线程数/最小 ISR 至少 1，消息字节数至少 0，段大小至少 14 字节，保留时间毫秒/保留字节数可为 -1 表示无限。实际合法性还由 Kafka 校验；上线前按官方配置和容量规划取值，不按校验最小值做生产推荐。

调小保留时间或保留字节数可能永久删除历史日志段；配置回退无法恢复已经删除的数据。Topic 层保留设置不会被此 Broker 默认变更覆盖。修改 `min.insync.replicas` 前核对所有业务 Topic 的副本与写入确认策略，增大后可能降低故障时的写入可用性。

若只想撤销本次测试覆盖，保存 `/etc/kafka/dynamic-delete.json`：

```json
{"delete":["num.io.threads"]}
```

```bash
KafkaCli --maintenance reload --maintenance-inventory /etc/kafka/maintenance.json \
  --maintenance-change-file /etc/kafka/dynamic-delete.json
```

delete 的键须确实存在于集群动态默认覆盖。程序逐台确认默认覆盖已消失、无单 Broker 覆盖，并检查有效值的来源已恢复为文件或 Kafka 默认；不能只查默认覆盖列表为空就提前报告完成。若文件没有设置它，本例继承官方默认 8；不能对有自定义文件值的客户也承诺恢复到 8。set/delete 可在一个 JSON 中组合，但同一键不能同时出现在两者。 启用 ELR（Eligible Leader Replicas）时，Kafka 禁止删除集群级 `min.insync.replicas`；工具先读功能级别并在写入前拒绝。该键应使用 set 恢复已批准的原值，或回退原事务。无法确认 ELR 状态时同样停步；不能为删一个覆盖而关闭 ELR。 官方 describe 可能把未显式设置的 `log.retention.ms` 显示为 `null`、不列同义来源；这不等于不保留或无限保留。此时按 `log.retention.minutes`、再按 `log.retention.hours` 继承，维护读回会核对这一完整链路。分钟/小时为 -1 时保留无限语义，不换算为负毫秒数。

## 8. 使用事务回退，并核对原业务数据

configure 和 reload 会输出一行：

```text
KAFKA_MAINTENANCE_TRANSACTION /var/lib/kafkacli/<实际时间与事务标识>.json
```

这是工具产生的**输出备份文件**，包含原始配置，按秘密资料保管，权限为 0600、目录为 0700。取命令打印的实际路径，不自行编造 JSON，不修改备份摘要。不要把整个事务文件上传到公开工单。

```bash
read -r -p '输入本次工具打印的事务绝对路径: ' KAFKA_TRANSACTION
: "${KAFKA_TRANSACTION:?事务路径不能为空}"
test -f "$KAFKA_TRANSACTION" || exit 1
KafkaCli --maintenance rollback --maintenance-inventory /etc/kafka/maintenance.json \
  --maintenance-transaction "$KAFKA_TRANSACTION" --maintenance-dry-run
KafkaCli --maintenance rollback --maintenance-inventory /etc/kafka/maintenance.json \
  --maintenance-transaction "$KAFKA_TRANSACTION"
KafkaCli --maintenance check --maintenance-inventory /etc/kafka/maintenance.json
```

文件配置回退恢复原文件并滚动生效；动态配置回退恢复原覆盖，原来没有覆盖的键会被删除。清单身份必须与事务一致，文件或动态值已被外部修改时拒绝覆盖，不能用回退抹掉其它管理员的操作。先处理较新的事务，再处理较早的事务；较早事务不能跨过较新变更强行回退。

单机回退涉及重启，同样追加 `--maintenance-outage`。文件变更中断后，事务可能处于 `needs-recovery`；保留清单、事务和错误，核对各节点当前摘要是否属于事务记录的前/后状态，再从同一事务恢复。网络断开时不能因没看到成功输出就再次盲发。

最后用新消费组读取第 4 节维护前已确认的消息：

```bash
KafkaCli --kafka-home "$KAFKA_HOME" --bootstrap-server "$BROKERS" \
  --consume --topic orders-maintenance-check --consumer-group change-check-after --max-messages 1
```

应再次读到 `change-order-0001`，同时确认 Quorum、ISR、业务消费延迟和应用错误率。新消息可写、维护命令返回 0、旧消息仍可读分别证明不同的事情，不能互相替代。验证结束且确认没有其它消费者依赖时，才删除专用 Topic：

```bash
KafkaCli --kafka-home "$KAFKA_HOME" --bootstrap-server "$BROKERS" \
  --topic-delete --topic orders-maintenance-check
```

## 9. 异常时停在哪里、怎样恢复

| 现象 | 含义 | 下一步 |
| --- | --- | --- |
| 清单/磁盘身份/服务身份不匹配 | 操作对象未能证明 | 停止，核对真实节点、cluster ID、配置与 unit；不 format、不删除数据 |
| 同角色共同项或动态覆盖不同 | 存在未批准差异或测试残留 | 保存各端配置与来源，决定哪些差异应保留；按专项审阅消除漂移，再 check |
| ISR 不足或停一台后不能满足最小 ISR | 缺少维护余量 | 先恢复副本，或安排停机窗口；不连续重启试错 |
| stop 超时、提示未强杀 | 原进程可能仍活着，后续节点未处理 | 查 systemd 状态和 Kafka 日志、磁盘 I/O、连接与控制面；先恢复该节点，禁止批量 kill -9 |
| 动态接口超时 | 服务端可能已经接受变更 | 查原事务、describe 默认和逐 Broker 有效值；确认后再恢复，不盲重发 |
| 回退拒绝外部变更 | 当前值已超出事务已知前/后状态 | 由变更负责人合并审阅；保留新值与原备份，不改摘要绕过检查 |
| 维护锁已存在 | 另一维护尚在运行，或执行端中断遗留 | 先查执行进程、事务文件和节点当前状态，确认原操作结束后再按锁 owner 和该 cluster ID 人工处理；不自动删除不明锁 |
| 健康恢复但业务仍失败 | 基础健康不等于业务 SLO | 检查客户端重连/重试、ACL、Topic 覆盖、消费组位点和 lag，必要时按事务恢复 |

不要用 `--deploy` 重跑覆盖配置、用 `--clean` 代替 stop、用 `--clean-data` 清空身份来解决维护失败。它们分别是部署与卸载接口，语义不同。

## 10. 本次实测结果与边界

2026-12-13 已完成本节第 1 节环境中的独立资格回归及一次最终干净回归；最终使用当前源码和 Rocky 8/glibc 2.28 冻结版，执行结束与清理退出码均为 0。验收入口是主仓 `tests/evidence/tools-kafka-maintenance-final-20261213.json`，源码、制品 SHA256、逐命令原始输出和限定清理记录共同绑定。

| 真实任务 | 同轮结果与判断 |
| --- | --- |
| 单机重启、文件调参/回退、停启 | 成功；无窗口重启按预期拒绝；维护前确认的 9 条消息完整读回 |
| 三 Controller、三 Broker 单节点与全清单滚动 | 成功；每台恢复后才处理下一台，未修改的 Controller 不因 Broker 文件变更而重启 |
| 文件层全部 4 个支持键 | 同批修改后逐节点独立读回；回退后各节点原始文件字节完全恢复 |
| 动态层全部 8 个支持键 | 8 键 set/回退及 7 键 delete 完成；ELR 下 min.insync.replicas 删除在写入前拒绝。逐 Broker 核对有效值及来源，进程 PID 不变 |
| 漂移与外部修改 | 重复/不一致文件、单 Broker 动态覆盖、回退覆盖外部变更均按预期拒绝 |
| 停止超时故障注入 | 暂停本轮单机进程后，10 秒维护超时返回非零，进程仍存在、没有强杀；恢复后原消息可读 |
| 整群停机与恢复 | 无停机窗口拒绝；显式 stop/start 成功，原有 9 条消息全部读回，新消息读写通过 |
| 测试资源回收 | 自有 unit、进程、临时目录和临时 SSH 授权已回收并复验 |

这些是少量消息的功能与恢复验证。其它既有部署、认证和业务入口复用原适用 GA 证据；本轮不声称重新覆盖 TLS 迁移、版本升级、真实负载容量、长时间稳定性或业务 SLO。

## 官方依据

- [Kafka 4.3 Broker 配置与 Dynamic Update Mode](https://kafka.apache.org/43/configuration/broker-configs/)：配置作用层、优先级、类型和范围。
- [基础运维与优雅停机](https://kafka.apache.org/43/operations/basic-kafka-operations/)：停止、分区副本与确认。
- [KRaft 运维](https://kafka.apache.org/43/operations/kraft/)：集群身份、选民、元数据与仲裁。
- [Kafka 设计](https://kafka.apache.org/43/design/design/)：复制、确认、失败和投递语义。
- [Kafka 4.3 升级说明](https://kafka.apache.org/43/getting-started/upgrade/)：4.3.1/4.3.2 修复及分层存储 KAFKA-20732 边界。
- [4.3.1 ConfigCommand](https://github.com/apache/kafka/blob/4.3.1/core/src/main/scala/kafka/admin/ConfigCommand.scala) 与 [DynamicBrokerConfig](https://github.com/apache/kafka/blob/4.3.1/core/src/main/scala/kafka/server/DynamicBrokerConfig.scala)：动态配置输出、增量变更、验证及覆盖。

- [4.3.1 ConfigurationControlManager](https://github.com/apache/kafka/blob/4.3.1/metadata/src/main/java/org/apache/kafka/controller/ConfigurationControlManager.java)：ELR 启用时禁止删除集群 min.insync.replicas，禁止单 Broker 更改该项。
