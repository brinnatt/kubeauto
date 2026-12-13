# KafkaCli：独立 Kafka KRaft 集群部署与运维

[返回工具导航](../../README.md) · [源码](../../kafka/KafkaCli.py) · [JSON 模板](../../kafka/kafka.json.example) · [生产维护实践](kafka-example.md)

KafkaCli 调用 Kafka 发行包中的官方脚本，生成角色配置并可创建 systemd 服务。本文主线采用 Controller 与 Broker 分离的三加三布局，随后完成 Topic 和消息读写验证。它是独立二进制部署工具，与 Kubernetes 中间件安装入口分开。


阅读导航：

- [任务导航](#任务导航)
- [生产规划与执行前提](#生产规划与执行前提)
- [主线一：逐台建立 Controller 仲裁](#主线一逐台建立-controller-仲裁)
- [主线二：部署 Broker 并验证消息](#主线二部署-broker-并验证消息)
- [单机隔离预演](#单机隔离预演)
- [安全接入、日常巡检和批量操作](#安全接入日常巡检和批量操作)
- [准备客户端认证文件，读懂巡检 JSON](#准备客户端认证文件读懂巡检-json)
- [Broker 下线：先迁分区再停服务](#broker-下线先迁分区再停服务)
- [幂等、失败和卸载](#幂等失败和卸载)
- [参数组合索引](#参数组合索引)
- [官方依据与维护](#官方依据与维护)

## 任务导航

| 任务 | 路径与组合 |
| --- | --- |
| 新建生产集群 | 下文逐台 Controller → 加入仲裁 → Broker → 消息验证 |
| 启停、滚动重启、文件调参、动态调参和回退 | [生产维护实践](kafka-example.md)：先完整清单 check，再计划、执行、读回和恢复 |
| 接管日常只读巡检 | status、topic/group 查询、metrics，显式 bootstrap 与认证 |
| 新业务开通 | topic-create + 分区/副本 + describe + produce/consume |
| 扩 Broker | 新的全局 node-id + 原 cluster-id + 原 Quorum，再独立规划分区迁移 |
| Broker 下线 | generate → 审批计划 → execute → verify → 原节点卸载 |
| 批量实施 | 先验证单节点参数和依赖，再使用经审阅 nodes 的 batch |

## 生产规划与执行前提

当前固定业务验收版本为 Kafka **4.3.1**。脚本可识别部分其它 KRaft 版本，但不由版本识别推定完整兼容；本文的动态仲裁流程以此版本为准。各目标节点先安装校验过的 Kafka 发行包、兼容 JDK（4.x 至少 Java 17，本文路径示例用 JDK 21）、服务用户/组，并准备独立磁盘。工具不下载安装包和 JDK。

源码使用 Python 3.8+、`distro==1.9.0`；冻结程序仍需系统 SSH/SCP、Kafka/JDK 和 systemd。远程先尝试目标已安装的 `kafkacli`，需要时交接源码或冻结文件；源码方式远端也需 Python/依赖。路径、Java、用户、配置与数据均属于**实际执行节点**。普通容器不具备宿主机 systemd；`--no-systemd` 只能用于有明确进程监管方式的场景。

| 主机角色 | node-id | 服务地址 | 数据目录示例 |
| --- | --- | --- | --- |
| controller-1/2/3.example.internal | 1/2/3 | 各自 9093 | `/var/kafka/metadata-log`、`/var/kafka/controller-log` |
| broker-1/2/3.example.internal | 4/5/6 | 各自 9092 | `/var/kafka/logs` |

node-id 在整个集群全局唯一；三个角色不能各自从 1 重编。`cluster.id` 全集群一致；每节点的存储 directory ID 则不同。`--target-host` 是 SSH 地址，`--advertised-host` 是 Kafka 对外宣告地址，后者必须被节点和客户端解析、访问。监听 `0.0.0.0` 不能用作 advertised 地址。

下面在运维机的同一 shell 执行，替换域名、安装和密钥路径；SSH 用户需具备部署服务权限，host key 预先登记：

```bash
QUORUM=controller-1.example.internal:9093,controller-2.example.internal:9093,controller-3.example.internal:9093
BROKERS=broker-1.example.internal:9092,broker-2.example.internal:9092,broker-3.example.internal:9092
```

先确认三台 Controller 互通、Broker 能访问 Quorum、客户端能访问 advertised 端点；核对所有数据目录为空且归本次新集群。对已有数据，先核对 `meta.properties` 的 cluster.id/node.id，不使用 generate 或清理参数重新定义已有集群。

## 主线一：逐台建立 Controller 仲裁

以下明文监听示例仅在已隔离且经过授权的集群网络使用；有 TLS/认证要求时先完成后文安全组合的规划，在全部相关节点一致配置，不能先暴露公网再补认证。

首台空盘：

```bash
KafkaCli --target-host controller-1.example.internal --ssh-user root \
  --ssh-key /home/operator/.ssh/id_ed25519 \
  --deploy controller --controller-scope cluster --kafka-home /opt/kafka \
  --java-home /usr/lib/jvm/java-21-openjdk \
  --advertised-host controller-1.example.internal --controller-listen-host 0.0.0.0 \
  --controller-listen-port 9093 --node-id 1 \
  --controller-quorum-bootstrap-servers "$QUORUM" \
  --metadata-log-dir /var/kafka/metadata-log --log-dirs /var/kafka/controller-log \
  --generate-cluster-id --verify
```

等待格式化和服务就绪，将输出的 cluster.id 原样登记到配置管理；不要把下一台的 directory ID 当作 cluster ID。单台阶段尚无三成员容错，先完成后续仲裁再开放业务。后续同 shell 设定已登记值：

```bash
: "${CLUSTER_ID:?请设置首台输出并登记的实际cluster.id}"
KafkaCli --target-host controller-2.example.internal \
  --ssh-key /home/operator/.ssh/id_ed25519 \
  --deploy controller --controller-scope cluster --kafka-home /opt/kafka \
  --java-home /usr/lib/jvm/java-21-openjdk \
  --advertised-host controller-2.example.internal --controller-listen-host 0.0.0.0 \
  --node-id 2 --cluster-id "$CLUSTER_ID" --join-quorum \
  --controller-quorum-bootstrap-servers "$QUORUM" \
  --metadata-log-dir /var/kafka/metadata-log --log-dirs /var/kafka/controller-log --verify
KafkaCli --target-host controller-2.example.internal \
  --ssh-key /home/operator/.ssh/id_ed25519 \
  --quorum-add-controller --kafka-home /opt/kafka \
  --bootstrap-controller controller-1.example.internal:9093 \
  --command-config /opt/kafka/config/controller-2.properties
```

新节点先以 observer 启动，再用新节点实际生成的 Controller 配置加入动态仲裁；如生成文件名不同，使用该节点部署输出的实值。该文件属于目标机，不是调用端同名文件。认证集群还需确保文件中具有管理员连接所需安全属性。

第二台完成后，对第三台重复两条命令，将 target/advertised 改为 controller-3、node-id 改 3、command-config 改为 `/opt/kafka/config/controller-3.properties`。不要跳过 add-controller。最后只读查询：

```bash
KafkaCli --target-host controller-1.example.internal \
  --ssh-key /home/operator/.ssh/id_ed25519 --status --kafka-home /opt/kafka \
  --bootstrap-controller "$QUORUM"
```

核对 leader、三个 voter、cluster ID 和追赶状态。仅进程存在或 TCP 通不能证明已经加入选民。任何节点失败就停止后续部署，保留已格式化目录和首错；先核对身份及日志，不通过抹盘修复配置问题。

另一种首批初始化方式是所有首批节点使用相同 `--initial-controllers id@host:port:directoryId,...` 和显式 `--cluster-id`，每节点 directoryId 独立，且不加 join-quorum。它与逐台加入是两套初始化流程，不能拼在同一条命令中。已有集群恢复也不重新初始化仲裁。

## 主线二：部署 Broker 并验证消息

三 Controller 健康后部署第一台 Broker：

```bash
KafkaCli --target-host broker-1.example.internal \
  --ssh-key /home/operator/.ssh/id_ed25519 \
  --deploy broker --kafka-home /opt/kafka --java-home /usr/lib/jvm/java-21-openjdk \
  --advertised-host broker-1.example.internal --broker-listen-host 0.0.0.0 \
  --broker-listen-port 9092 --node-id 4 --cluster-id "$CLUSTER_ID" \
  --controller-quorum-bootstrap-servers "$QUORUM" --log-dirs /var/kafka/logs \
  --extra-properties '{"default.replication.factor":"3","offsets.topic.replication.factor":"3","transaction.state.log.replication.factor":"3","transaction.state.log.min.isr":"2","min.insync.replicas":"2"}' \
  --verify
```

同样对 broker-2/3 执行，分别使用 node-id 5/6、各自 advertised/target 地址。三副本、min ISR=2 是三 Broker 的保护策略示例，须结合客户端 `acks=all`、事务需求和故障预算设计；不能套到单 Broker，不能承诺任何故障下零丢失。

在安装 Kafka 客户端脚本的运维执行机运行以下命令；如在跳板机经 SSH 执行，为每条加同一 `--target-host broker-1.example.internal --ssh-key ...`，所有文件路径也随之属于 broker-1：

```bash
KafkaCli --kafka-home /opt/kafka --bootstrap-server "$BROKERS" \
  --topic-create --topic orders-check --partitions 6 --replication-factor 3
KafkaCli --kafka-home /opt/kafka --bootstrap-server "$BROKERS" \
  --topic-describe --topic orders-check
KafkaCli --kafka-home /opt/kafka --bootstrap-server "$BROKERS" \
  --produce --topic orders-check --message 'change-20261206-001'
KafkaCli --kafka-home /opt/kafka --bootstrap-server "$BROKERS" \
  --consume --topic orders-check --consumer-group orders-change-check --max-messages 1
```

检查 Topic 分区数、副本列表、leader 与 ISR；消费到本次唯一消息后才确认业务通路。示例应使用专用空验证 Topic，已有消息可能先被读到。produce 返回错误或断线可能属于结果未知，先查消息再决定是否重发；工具不为应用实现去重。完成后确认无消费者依赖，再用 `--topic-delete --topic orders-check` 加相同连接参数删除验证 Topic，删除数据不可回滚。

## 单机隔离预演

若仅为隔离的兼容预演，可在专用主机使用 combined 角色；它没有三 Controller/三 Broker 的故障容错，不能当作上述生产集群的缩写：

```bash
KafkaCli --deploy standalone --kafka-home /opt/kafka \
  --java-home /usr/lib/jvm/java-21-openjdk --advertised-host kafka-check.example.internal \
  --node-id 1 --log-dirs /var/kafka-check/logs --generate-cluster-id --verify
```

仅用于新建空目录，记录其独立 cluster ID，并按前述专用 Topic 验证消息。预演结束保留必要结果，确认无业务依赖后按该 standalone 角色和路径办理卸载；数据删除需独立确认，不能让这套身份混入生产仲裁。

## 安全接入、日常巡检和批量操作

客户端优先使用实际执行端权限受控的 `--command-config /etc/kafka/admin-client.properties`。优先级为显式/环境 command-config → CLI/环境 SASL 用户密码 → 已生成 `config/kafkacli.client.properties`。TLS/SASL 参数由该 Kafka 版本解释；文件路径与密码字段按秘密资料保护。

Broker 部署支持 `--deploy-sasl-plain` 和 `--deploy-sasl-ssl`，后者还需目标端真实 keystore/truststore、口令和匹配主机名。Controller 使用这些开关时只生成面向 Broker 的客户端认证配置，**仲裁监听仍是 CONTROLLER:PLAINTEXT**；它们不为整个集群一键启用 TLS。Controller 网络须受控隔离，仲裁链路加密需要按官方文档单独设计并核对配置，不能由本内置模板推定已经完成。

口令可由 `KAFKA_SASL_PASSWORD`、`KAFKA_SSL_KEYSTORE_PASSWORD`、`KAFKA_SSL_KEY_PASSWORD`、`KAFKA_SSL_TRUSTSTORE_PASSWORD` 等受控环境注入；远程交接不能假定会继承调用 shell。PLAIN 机制配 SASL_PLAINTEXT 不提供传输加密；跨不可信网络的 Broker 客户端选 SASL_SSL。已有集群安全改造须按滚动变更方案执行，不通过对所有节点重复 deploy 试错。

下列查询都使用相同 bootstrap 和客户端配置：

```bash
KafkaCli --kafka-home /opt/kafka --bootstrap-server "$BROKERS" \
  --command-config /etc/kafka/admin-client.properties --group-list
KafkaCli --kafka-home /opt/kafka --bootstrap-server "$BROKERS" \
  --command-config /etc/kafka/admin-client.properties \
  --group-describe --consumer-group orders-worker
KafkaCli --kafka-home /opt/kafka --bootstrap-server "$BROKERS" \
  --command-config /etc/kafka/admin-client.properties --metrics-json
```

文本/JSON 指标保留各段结果；任何段失败返回 1，不能丢弃失败段只引用成功字段。纯 Controller 阶段 Broker 相关指标失败可能符合拓扑现状，应先检查 Quorum，待 Broker 完成再验全部指标。没有 kafka-home 的 status 仅 TCP 检查，且 bootstrap 多地址仅对首项做 TCP 前置，不证明完整集群健康。

JSON 中的显式 CLI 值优先于同名配置，再到默认。`--batch --config cluster.json` 按 nodes 顺序串行执行，预检全部目标，任一节点失败即停，已完成节点不回滚。附带模板含待替换 cluster ID，也没有替客户完成逐台 add-controller；**不能复制后直接整份执行**。先完成首台、登记 cluster ID，再组织各阶段节点集合，按本主线检查仲裁出口后推进 Broker。

## 生产维护：先检查清单，再调参和管理生命周期

Kafka 4.3.1、Linux amd64、systemd 的日常维护使用独立入口；已有部署、Topic、消息和卸载入口保留原语义。不要通过重复 `--deploy` 来重启，也不要用 `--clean` 代替 stop。

完整步骤、所有输入 JSON、单机与三 Controller/三 Broker 案例、事务回退、失败恢复和真实结果集中在 [kafka-example.md](kafka-example.md)。维护清单与旧部署 JSON 分开，不与 `--deploy`、`--clean`、旧 `--status`、`--target-host` 等参数混用：

```bash
# maintenance.json 是客户填写的完整集群清单；格式和字段来源见实践第 5 节。
KafkaCli --maintenance check --maintenance-inventory /etc/kafka/maintenance.json
KafkaCli --maintenance status --maintenance-inventory /etc/kafka/maintenance.json
KafkaCli --maintenance restart --maintenance-inventory /etc/kafka/maintenance.json \
  --maintenance-node b1 --maintenance-timeout 300 --maintenance-dry-run
KafkaCli --maintenance restart --maintenance-inventory /etc/kafka/maintenance.json \
  --maintenance-node b1 --maintenance-timeout 300
# 可选：去掉 --maintenance-node 后逐台滚动完整集群；不会同时重启所有节点。
# 单机 restart/configure/rollback、整集群 stop：先安排业务停机窗口，显式加 --maintenance-outage。
```

维护检查包括全局 node.id、磁盘 cluster.id、服务与进程身份、同角色共同配置、动态覆盖、完整仲裁与 Broker 成员及 ISR。监听地址和数据路径等合法节点差异保留。部分历史文件格式、非 systemd 服务、纯 Controller 阶段及安全/身份/磁盘迁移不属于该入口；明确拒绝时按实践的恢复出口处理，不绕过检查。

| 客户场景 | 参数与输入 | 结果与恢复 |
| --- | --- | --- |
| 停一台再启动 | `--maintenance stop/start --maintenance-node b1` | 仍核对完整清单与副本余量；不 format、不卸载 |
| 整集群停机窗口 | `--maintenance stop --maintenance-outage`，随后 `start` | stop 明确中断业务；start 先 Controller 后 Broker 并等健康 |
| 文件配置滚动生效 | `--maintenance configure --maintenance-change-file file-change.json`；例如 `{"broker":{"queued.max.requests":700}}` | 同角色一致变更，私有事务备份，原子写入，实际改动节点滚动恢复 |
| 不重启动态调参 | `--maintenance reload --maintenance-change-file dynamic-change.json`；例如 `{"set":{"num.io.threads":4}}` | 写集群动态默认值并逐 Broker 读回；不会把文件强行当成动态配置重读 |
| 撤销动态覆盖 | 同上，输入 `{"delete":["num.io.threads"]}` | 恢复文件/官方默认继承；须先核对继承值 |
| 回退或恢复中断变更 | `--maintenance rollback --maintenance-transaction <实际输出路径>.json` | 使用工具生成的原备份；拒绝覆盖其它管理员的新修改 |

上述动作均需 `--maintenance-inventory`。`--maintenance-dry-run` 只读预检；`--maintenance-timeout` 为每节点/健康等待的秒数，范围 10～3600，默认 300，超时停止后续节点且不强杀。文件层与动态层的已支持配置、单位、范围、优先级及保留策略风险见实践第 7 节；不能把未知配置任意塞入 JSON。

## 准备客户端认证文件，读懂巡检 JSON

`--command-config` 指向客户准备的 **Java properties 输入文件**，不是 JSON，也不是 KafkaCli 自动生成的巡检报告。已有集群应向平台管理员领取与监听协议、SASL 机制和证书匹配的文件。下面仅适用于已启用 SASL_SSL、PLAIN 用户认证、服务端不要求客户端证书的 Broker；其它机制不能直接套用：

```properties
security.protocol=SASL_SSL
sasl.mechanism=PLAIN
sasl.jaas.config=org.apache.kafka.common.security.plain.PlainLoginModule required username="monitor" password="REPLACE_WITH_REAL_PASSWORD";
ssl.truststore.type=JKS
ssl.truststore.location=/etc/kafka/client.truststore.jks
ssl.truststore.password=REPLACE_WITH_TRUSTSTORE_PASSWORD
ssl.endpoint.identification.algorithm=https
```

将它保存为 `/etc/kafka/admin-client.properties`，通过受控编辑器替换口令，文件只允许执行账号读取（通常 `0600`）。truststore 文件也必须实际存在于执行端，且包含受信任 CA。properties 不会像 shell 一样自动展开 `$KAFKA_SASL_PASSWORD`；口令中的引号、反斜杠按 JAAS/properties 语法转义。不要把示例占位值留到正式调用，也不要把文件内容或口令放入工单。

先用上一节 `--group-list` 核对 Broker 客户端接入，再执行指标采集。`--metrics-json` 是**输出到控制台的 JSON**，没有要求客户先写 JSON 文件。程序可能同时输出日志，尤其经 SSH 交接时；不要直接将整个标准输出重定向成文件后当纯 JSON 解析。以下为实际字段的节选示意：

```json
{
  "partition_health": {
    "ok": true,
    "under_replicated_partitions": 1,
    "topics": {}
  }
}
```

这里 `ok=true` 仅表示副本指标**采集成功**，仍有 1 个副本不足分区，不能判健康。完整结果应逐项核对：

| 结果段 | 判断与下一步 |
| --- | --- |
| `bootstrap_server`、`bootstrap_controller`、`timestamp` | 与本轮对象一致；时间为 UTC，避免误用旧记录 |
| `broker_connect`、`quorum` | 各段 `ok=true`；核对仲裁 leader、voters 与已登记成员，而非只验证端口 |
| `partition_health` | `ok=true` 后再检查 `under_replicated_partitions=0`；非零用 Topic describe 定位并跟踪 ISR |
| `topic_inventory`、`consumer_group_inventory` | `ok=true` 后与业务清单比较，零对象不一定符合客户预期 |
| `consumer_lag` | `ok=true` 后按业务消费延迟预算判断，采集命令不会替客户定义 lag 告警阈值 |

任一段 `ok=false`，保存该段 `error`，先排查其认证、权限、端点和官方脚本，不把采集失败当“指标为零”。命令退出 0 只代表各段采集完成；业务健康还需上表判据及生产/消费验证。本节指标示例不传 `--bootstrap-controller`，仲裁查询也经已认证的 Broker 入口发起。对本工具默认的明文 Controller 监听，不要把 Broker 的 SASL_SSL 文件直接用于直连 Controller；只有监听协议与认证配置匹配时才另行指定 Controller 查询入口。

## Broker 下线：先迁分区再停服务

在实际安装 Kafka CLI 的执行端准备受控计划目录，确认剩余 Broker 的容量与副本容错。以下 `5,6` 是迁移的**目标 Broker 列表**，意味着拟移走 4；不是要下线的编号列表：

```bash
KafkaCli --kafka-home /opt/kafka --bootstrap-server "$BROKERS" \
  --broker-decommission-generate --broker-list 5,6
```

可用 `--topics-to-move-json-file /srv/kafka-change/topics.json` 限定范围，文件须事先存在。保存工具输出中的 **Proposed partition reassignment configuration** 为 `/srv/kafka-change/proposed.json`，另存 Current 配置作为回退输入。检查所有拟下线节点的分区均被覆盖，且副本数适配目标数；三副本集群只有两台剩余 Broker 时先扩容第三台目标，再重做计划，不能直接套用本两目标示例。

`--topics-to-move-json /srv/kafka-change/topics.json` 是同义写法；JSON 结构为 `{"version":1,"topics":[{"topic":"orders"}]}`，按实际 Topic 清单填写。不要把 Proposed 的分区重分配 JSON 错当作 Topic 选择文件。

```bash
KafkaCli --kafka-home /opt/kafka --bootstrap-server "$BROKERS" \
  --broker-decommission-execute --reassignment-json-file /srv/kafka-change/proposed.json \
  --throttle 1048576
KafkaCli --kafka-home /opt/kafka --bootstrap-server "$BROKERS" \
  --broker-decommission-verify --reassignment-json-file /srv/kafka-change/proposed.json
```

限速单位字节/秒，数值按迁移预算选择。verify 显示进行中时继续观察，不停止 Broker；全部完成、ISR 恢复、原节点无待迁分区且消费者正常后才办理停机。`--preferred-replica-election` 是 leader 调整，不能代替副本搬迁。回退分配同样需要容量和健康前提，使用保留的 Current JSON 重新执行并核验，不承诺瞬间撤回。

## 幂等、失败和卸载

deploy 可重复，但会生成配置、format `--ignore-formatted`、改属主并重启服务；它不是只读检查。metadata/log 目录 cluster ID 冲突须先查来源；format 失败或 SSH 中断可能已写部分元数据，禁止自动清空未知数据。保留原服务/config/meta.properties，核对实际进程和数据后选择恢复原配置或重试同身份部署。

只在节点已退出业务且数据恢复材料可用时，用完整角色/路径定位卸载，例如已退役 broker-1：

```bash
KafkaCli --target-host broker-1.example.internal \
  --ssh-key /home/operator/.ssh/id_ed25519 --clean --deploy broker \
  --node-id 4 --kafka-home /opt/kafka --log-dirs /var/kafka/logs
```

`--clean` 默认删除本工具 unit/生成配置，保留数据；`--clean-data` 或 clean/clean-first 联用 force 会抹数据，不能作为磁盘告警处理。Controller 退役涉及仲裁成员移除，不能直接套 Broker 卸载。本工具没有公开 remove-controller 子命令，须使用匹配版本官方仲裁维护流程。

## 参数组合索引

### 新 Broker 使用 SASL_SSL

以下在 broker-1 **本机**执行，用于新集群第一次部署的认证方案；其余 Broker 和 Controller 的客户端连接设置须一致准备。keystore 含该节点私钥与匹配 advertised 主机名的证书，truststore 含可信 CA，文件属服务用户、权限受控。先从秘密系统安全注入环境，执行前检查未缺值：

```bash
: "${KAFKA_SASL_PASSWORD:?请注入服务账号密码}"
: "${KAFKA_SSL_KEYSTORE_PASSWORD:?请注入keystore密码}"
: "${KAFKA_SSL_TRUSTSTORE_PASSWORD:?请注入truststore密码}"
KafkaCli --deploy broker --kafka-home /opt/kafka \
  --java-home /usr/lib/jvm/java-21-openjdk --user kafka --group kafka \
  --node-id 4 --cluster-id "$CLUSTER_ID" \
  --controller-quorum-bootstrap-servers "$QUORUM" \
  --advertised-host broker-1.example.internal --broker-listen-host 0.0.0.0 \
  --broker-listen-port 9092 --log-dirs /var/kafka/logs \
  --deploy-sasl-ssl --kafka-user kafka_admin --kafka-sasl-mechanism PLAIN \
  --ssl-keystore-path /etc/kafka/pki/broker-1.p12 \
  --ssl-truststore-path /etc/kafka/pki/ca.p12 --verify
```

部署后核对生成文件和证书链，使用匹配的 command-config 重做 Topic/消息闭环，同时证明未认证客户端被拒绝。SASL 用户认证不自动完成按业务隔离的 ACL 设计；仲裁链路仍按前述边界单独保护。

- `--kafka-password`、`--ssl-keystore-password`、`--ssl-truststore-password` 分别可显式接收秘密值；生产优先使用同名用途的 `KAFKA_SASL_PASSWORD`、`KAFKA_SSL_KEYSTORE_PASSWORD`、`KAFKA_SSL_TRUSTSTORE_PASSWORD`，避免明文进入进程参数。SSH 时按实际执行端注入/受限配置，不假定继承本机环境。
- 私钥口令不同于 keystore 时，另设 `KAFKA_SSL_KEY_PASSWORD`，或显式 `--ssl-key-password`；省略时用 keystore 口令。`--ssl-keystore-path/--ssl-truststore-path` 也可由 `KAFKA_SSL_KEYSTORE_PATH/KAFKA_SSL_TRUSTSTORE_PATH` 提供。
- 封闭专网的认证演练确需明文传输时，可将 deploy-sasl-ssl 换成 `--deploy-sasl-plain` 并移除 ssl-*，仍提供账号密码；它与 SSL 开关互斥，PLAIN 凭据不具备链路加密保护。
- 访问已有 SCRAM 集群、且没有更高优先级 command-config 时，客户端查询组合增加 `--kafka-user orders_reader --kafka-sasl-mechanism SCRAM-SHA-512` 并注入密码；SCRAM-SHA-256 同理。`--deploy-sasl-*` 的服务端模板仅支持 PLAIN，不能用它创建 SCRAM 服务端账号；需要 TLS/精确安全属性时优先 command-config。

### 清点对象、读配置和批量消息验证

下列命令在已具备 Kafka 脚本和认证文件的同一运维执行端运行，保留前面定义的 BROKERS：

```bash
KafkaCli --kafka-home /opt/kafka --bootstrap-server "$BROKERS" \
  --command-config /etc/kafka/admin-client.properties --topic-list
KafkaCli --kafka-home /opt/kafka --bootstrap-server "$BROKERS" \
  --command-config /etc/kafka/admin-client.properties \
  --config-describe-broker --config-entity-name 4
KafkaCli --kafka-home /opt/kafka --bootstrap-server "$BROKERS" \
  --command-config /etc/kafka/admin-client.properties \
  --config-describe-topic --config-entity-name orders-check
KafkaCli --kafka-home /opt/kafka --bootstrap-server "$BROKERS" \
  --command-config /etc/kafka/admin-client.properties \
  --produce --topic orders-check --input-file /srv/kafka-change/messages.txt
```

- config-entity-name 在 Broker 查询填实际 broker ID，在 Topic 查询填实际 Topic 名；describe 输出是配置视图，不是写配置入口。
- input-file 在实际执行端提前保存，每行一条验证消息；与 `--message` 二选一。以独立 consumer-group 消费，`--max-messages` 设成实际消息条数，逐条核对唯一标识；最多 100000，不要在真实业务 Topic 注入测试垃圾。
- 清理验证 Topic 使用相同连接/认证，加 `--topic-delete --topic orders-check`；确认消费者已退出，删除不可回滚。
- 查看普通健康与文本指标分别使用 `--status`、`--metrics`，替换上面查询动作即可；结构化采集用前述 `--metrics-json`。Controller 状态选 `--bootstrap-controller "$QUORUM"`，Broker/Topic 选 bootstrap-server，不把两者当同一种端口。
- 只做已审阅的首选副本 leader 调整时，用 `--preferred-replica-election` 加相同连接/认证；它可能触发 leader 变化，先查 ISR 和负载，在维护窗口执行后重新 describe，不是健康检查或分区迁移替代品。

### 同阶段批量扩 Broker

Controller 和原集群已健康、Broker 4 已完成后，可把本次待加的 Broker 5/6 写成独立 `brokers-add.json`。下面 cluster ID 用前面记录的实值替换，目标安装包、JDK、账号和空数据目录均须已准备：

```json
{
  "deploy": "broker",
  "kafka_home": "/opt/kafka",
  "java_home": "/usr/lib/jvm/java-21-openjdk",
  "cluster_id": "REPLACE_WITH_RECORDED_CLUSTER_ID",
  "controller_quorum_bootstrap_servers": "controller-1.example.internal:9093,controller-2.example.internal:9093,controller-3.example.internal:9093",
  "broker_listen_host": "0.0.0.0",
  "log_dirs": "/var/kafka/logs",
  "nodes": [
    {"target_host": "broker-2.example.internal", "node_id": 5, "advertised_host": "broker-2.example.internal"},
    {"target_host": "broker-3.example.internal", "node_id": 6, "advertised_host": "broker-3.example.internal"}
  ]
}
```

```bash
KafkaCli --batch --config brokers-add.json --verify \
  --ssh-user root --ssh-port 2222 --ssh-key /home/operator/.ssh/id_ed25519 \
  --remote-workdir /var/tmp/kafka-change-20261206
```

- 这是主线明文隔离网络的扩 Broker 样例；安全集群应先在 JSON/实际执行端补齐相同认证与证书策略，不能混入不同 listener 协议。batch 按序执行，失败后按节点核对，保留已成功成员，不把全部节点强制重装。
- 节点级 ssh_user/ssh_port/ssh_key/remote_workdir/disable_ssh_host_check 会覆盖公共 SSH 设置。remote-workdir 是交接程序/配置的目标机目录，可能含凭据，成功后按文件归属及进程依赖回收本次文件。
- 临时隔离目标已有独立身份核验时，才加 `--disable-ssh-host-check`；普通生产保留 known_hosts 检查。target-host 显式端口优先于 ssh-port。

### 已有元数据、首次选民与自定义监听

这些选项改变初始化或环境判断，不能与主线任意叠加：

- 同身份保留磁盘重装服务时，对 standalone/controller 用 `--use-disk-cluster-id` **替换** cluster-id/generate-cluster-id，先读回所有 meta.properties 确认一致；空盘不能用，Broker 仍显式 cluster-id。它不会恢复丢失的多数派元数据。
- 首次同时初始化三个选民：使用 `--controller-scope cluster --cluster-id "$CLUSTER_ID" --initial-controllers "$INITIAL_CONTROLLERS"` 替换逐台加入组合。提前用匹配发行包的 `kafka-storage.sh random-uuid` 为每节点生成独立 directoryId，令 INITIAL_CONTROLLERS 为 `1@controller-1.example.internal:9093:<节点1的directoryId>,2@controller-2.example.internal:9093:<节点2的directoryId>,3@controller-3.example.internal:9093:<节点3的directoryId>`，替换其中占位值。每台使用相同完整列表和 cluster ID，不加 join-quorum/generate/use-disk；格式化及身份核对失败就停。首台短期单选民模式由主线的 controller-scope single 表达，不用于长期生产拓扑。
- 既有定制安装包无法自动识别版本：先核对发行包和官方兼容条件，再在同一部署组合加 `--assume-kafka-version 4.3.1` 提供版本依据。仅在已证明版本可用而自动检查受环境干扰时才考虑 `--skip-kraft-version-check`；不能用它把不支持的动态仲裁变成受支持。
- 由外部监管进程、无需 systemd：给完整 deploy 加 `--no-systemd`，它只写配置/format；按输出用 `kafka-server-start.sh <实际生成配置>` 启动并交给监管器。启动前不加 verify 冒充健康，启动后单独 status/Quorum/消息验证。
- 需要自定义 listener 的隔离新 Broker：在明文主线增加 `--listeners 'PLAINTEXT://0.0.0.0:19092'`，同步 `--broker-listen-port 19092` 及实际 advertised 规划；使用自定义名称时必须在 `--extra-properties` 补齐 listener.security.protocol.map、inter.broker.listener.name 和 Controller 协议映射。先审阅最终 properties；不与自动 deploy-sasl-* 模板拼接。
- 服务身份不同于默认 kafka 时，在完整 deploy 增加 `--user kafka_svc --group kafka_svc`；账号组先建，检查目录权限，不能把 OS 用户当 Kafka SASL 用户。

### 专用节点卸载再装，或明确销毁数据

只有节点已退出业务、Broker 数据迁走/Controller 仲裁已安全移除且恢复材料可用时，才调整前文 clean 组合：

- 想先移除 unit/生成配置、保留数据再部署：以完整 deploy 组合增加 `--clean-first`，不同时传 clean；身份及数据目录必须与原节点一致。
- 确认连同数据销毁：在 clean 或 clean-first 后增加 `--clean-data`。`--force` 与这两种清理动作联用也会删除数据，通常选一个明确表达意图，不叠加以“更彻底”。force 单独不是无损重启或日志清理。
- clean-first 后部署失败时，现场可能已有格式化或部分服务变化，先保存首错、meta.properties 和目录状态，再恢复原服务/配置或从既定恢复材料重建；不使用生成新 cluster ID 试错。

选择操作可先执行 `KafkaCli --help`（`-h` 同义），再选一个动作组合；不要将 topic-delete、重分配或 clean 混入日常指标命令。

| 参数域 | 参数与决策 |
| --- | --- |
| 角色/身份 | deploy standalone/controller/broker；node-id、cluster-id/generate-cluster-id/use-disk-cluster-id；三种 cluster ID 来源互斥 |
| 仲裁 | controller-scope、controller-quorum-bootstrap-servers、initial-controllers/join-quorum、quorum-add-controller；避免混用初始化和加入 |
| 存储/监听 | kafka-home、log-dirs、metadata-log-dir；advertised-host、controller/broker-listen-host/port（9093/9092）；listeners、extra-properties 需补齐协议映射 |
| 环境与校验 | java-home、user/group（kafka）、no-systemd、verify、assume-kafka-version、skip-kraft-version-check；跳过版本检查不证明兼容 |
| 远程/批量 | target-host、`--ssh-user`、`--ssh-port`、`--ssh-key`（root/22/~/.ssh/id_rsa）、remote-workdir、batch/config；disable-ssh-host-check 非常规选择 |
| 客户端安全 | command-config、`--kafka-user`、`--kafka-password`、`--kafka-sasl-mechanism`（默认 PLAIN）；deploy-sasl-plain/ssl；`--ssl-keystore-path`、`--ssl-keystore-password`、`--ssl-key-password`、`--ssl-truststore-path`、`--ssl-truststore-password` |
| 只读/配置 | status、metrics/metrics-json；`--config-describe-broker`、`--config-describe-topic` + config-entity-name；bootstrap-server/controller |
| 业务对象 | `--topic-create`、`--topic-delete`、`--topic-describe`、`--topic-list` + topic；partitions/replication-factor 默认 1/1，生产显式设置；group-list/describe + consumer-group |
| 消息 | produce/consume + topic；message 或 input-file；max-messages 默认 1，范围 1～100000 |
| 分区/清理 | broker-decommission-generate/execute/verify、broker-list、topics-to-move-json-file（别名 topics-to-move-json）、reassignment-json-file、throttle、preferred-replica-election；clean/clean-data/clean-first/force |

全部精确选项写法见 `KafkaCli --help`。生产长任务观察实时输出与服务日志；`KAFKA_CLI_TIMEOUT` 调整客户端调用超时，不代替故障诊断。日志目录可用 `KAFKA_LOG_DIR` 指定。

## 官方依据与维护

依据 [Kafka 4.3 文档](https://kafka.apache.org/43/documentation.html)、[4.3.1 源码](https://github.com/apache/kafka/tree/4.3.1)，重点为 KRaft StorageTool、动态仲裁、advertised listeners、认证和分区迁移。Kafka 上游的完整集群运维能力不等于本 CLI 全部提供；固定版本与 [tools 验收入口](../../README.md#维护与新增工具入口)共同约束交付范围。
