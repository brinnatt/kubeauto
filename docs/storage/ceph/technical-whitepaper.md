# Ceph 产品技术白皮书

本白皮书面向架构师、存储管理员和应用负责人，解释 kubeauto 怎样把 Ceph Tentacle **20.2.4** 组织成独立存储产品，并通过可选 Ceph-CSI 向 Kubernetes 提供块与共享文件卷。读者需理解 Linux、网络、持久卷和故障域。部署与操作从[用户与运维手册](operations-manual.md)进入，实现维护见[开发手册](development-manual.md)。

现有九模块是 Ceph 核心技术体系的完整专题入口，本白皮书沿产品选择、安装、I/O、故障与恢复串起这些知识，不取代或重排九模块。当前默认 CSI v3.17.2；当前组合按已接受的升级结论承接原 GA，专项原始测量保留 v3.17.1 的运行身份，详见[版本与能力选择](#版本与能力选择)。

## 目录与阅读路径

- [产品与技术体系](#产品与技术体系)：定位九模块和三类业务接口。
- [控制面与数据面](#控制面与数据面)：理解 kubeauto、cephadm、CSI 和 Ceph daemon 的分工。
- [从 PVC 到业务确认](#从-pvc-到业务确认)：区分供给成功、挂载成功与数据持久化。
- [可靠性与故障域](#可靠性与故障域)：解释仲裁、副本、慢盘和恢复。
- [客户端安全准入](#客户端安全准入)：判断加密传输、密钥与权限的独立条件。
- [容量、性能与观测](#容量性能与观测)：解释空间预算与已测数据。
- [数据保护与生命周期](#数据保护与生命周期)：划清快照、备份、升级和恢复边界。
- [版本与能力选择](#版本与能力选择)：识别上游能力、项目封装与验证。

## 产品与技术体系

Ceph 以 RADOS 为共享数据平面，向应用提供三种不同语义。RBD 把逻辑块地址映射到对象，适合数据库和虚拟机；CephFS 由 MDS 协调目录、权限与客户端缓存，客户端直接访问数据对象；RGW 将 HTTP S3/Swift 请求翻译成对象及元数据操作。共享底层意味着容量、网络、磁盘与恢复压力会相互影响，接口隔离不等于物理资源隔离。

| 客户问题 | 九模块中的主要解释 | 本产品的选择 |
| --- | --- | --- |
| 对象放哪里、如何确认与恢复 | [架构](01-architecture.md)、[RADOS](03-rados.md) | 多主机、显式磁盘清单、默认三副本，需核实实际 CRUSH 故障域 |
| 谁部署和维护 daemon | [Cephadm](02-cephadm.md)、[MGR](07-mgr.md) | kubeauto 提供配置和准入，cephadm 持续协调服务 |
| 数据库卷、共享目录或对象 API | [RBD](05-rbd.md)、[CephFS](04-cephfs.md)、[RGW](06-radosgw.md) | 可选 RBD/CephFS CSI 与 RGW；按业务语义选择 |
| 怎么观察健康与性能 | [Dashboard](08-mgr-dashboard.md)、[Monitoring](09-monitoring.md) | 监控镜像固定版本，指标与业务探针互证 |

这里的“独立”指 Ceph 不由 Kubernetes 中的 Rook/Operator 管理，存储 daemon 由存储主机上的容器与 systemd 承载。Kubernetes 控制面失效时，Ceph daemon 不因此被删除；但已有卷的实际 I/O、应用可用性以及新建/重调度 Pod 仍受客户端状态、网络、节点和 Kubernetes 控制面的各自条件限制，不能把存储独立推导为业务不受影响。

## 控制面与数据面

下图回答“业务写入是否经过 kubeauto 或 CSI 控制器”。实线表示业务数据或其直接协议链；虚线表示配置、协调与供给。

```mermaid
flowchart TB
  K["kubecli + 集群配置/库存"] -. 准入与服务声明 .-> A["cephadm / MGR orchestrator"]
  A -. 协调 daemon .-> C["MON / MGR / OSD / MDS / RGW"]
  K -. 配置 Helm 与身份 .-> CSI["Ceph-CSI controller / nodeplugin"]
  CSI -. 创建 image 或 subvolume 并挂载 .-> VOL["PV / 内核卷客户端"]
  APP["Pod 业务 I/O"] --> VOL
  VOL --> OSD["RADOS OSD 数据与副本"]
  FS["CephFS 元数据请求"] --> MDS["MDS"]
  MDS --> OSD
  S3["S3 客户端"] --> RGW["RGW HTTP / SigV4"]
  RGW --> OSD
```

kubeauto 不是常驻数据代理。安装阶段把主机、网络、服务、卷驱动和凭据配置好后，业务通过内核客户端或 RGW 访问 Ceph。CSI controller 负责供给、附着等控制操作；nodeplugin 帮 kubelet 映射和挂载，持续块/文件 I/O 不穿过其 provisioner Deployment。RBD 数据无需 MDS；CephFS 的名称空间与缓存协调需要 MDS，数据对象则由客户端直接访问 OSD。

安装分三个阶段：`prepare` 检查拓扑、设备身份与内核安全能力，准备包和固定 cephadm；`cluster` 生成并持久保存 FSID、bootstrap、提交明确服务 spec，等待 daemon/quorum；`csi` 读取同一 FSID、MON 地址与 CSI 身份，通过两个 Helm release 协调 Kubernetes 资源。请求被接受只是控制面进展，不表示后台服务或业务数据已可用。

产品以 `/etc/ceph/kubeauto-owned-fsid` 绑定集群所有权，以命名空间 `kubeauto.io/ceph-fsid` 标签保护 CSI 归属。重试时复用同一身份并拒绝接管外来状态。这使安装重试有界；它不能将中途产生的磁盘数据自动“回滚”为未使用状态。失败后保留 FSID 和证据比删标记重装更安全，操作出口见[身份核验](operations-manual.md#安装与身份核验)。

## 从 PVC 到业务确认

以 `orders-data` 为例，应用选 `ceph-rbd`，controller 按类中的 FSID、pool 与 Secret 创建 RBD image，PV 保存卷身份；kubelet 调用 nodeplugin 通过 secure msgr2 映射并挂载 ext4。对于 `shared-data`，相同控制关系创建 CephFS `csi` 组中的子卷，数据通过文件客户端共享，而不是为每个 Pod 单独复制一个目录。

```mermaid
sequenceDiagram
  participant U as 应用声明
  participant K as Kubernetes / CSI
  participant C as Ceph image 或 subvolume
  participant N as 节点内核客户端
  participant O as Primary / 副本 OSD
  U->>K: PVC + StorageClass
  K->>C: 认证并创建后端卷
  C-->>K: 卷身份
  K-->>U: PVC Bound
  K->>N: 映射、挂载并启动消费者
  U->>N: 写入并要求持久化
  N->>O: 对象写入与持久化协议
  O-->>N: 满足当前复制协议的确认
  N-->>U: 返回应用 I/O 结果
```

`Bound` 说明资源绑定，`Ready` 说明容器就绪；两者都不能证明“原有业务数据仍在”。应用若未发出正确 flush/fsync，进程级成功可能只到客户端缓存；网络超时也可能发生在后端已写入之后，形成结果未知。数据库需依据自身事务/日志恢复语义处理，不能盲目重复非幂等写。操作手册因此保存原始摘要、重建消费者后仅执行读回，再对账，避免重新写入掩盖丢失。

RADOS 对象在 pool/namespace/object 身份下，经 PG 和 CRUSH 决定 acting set。Primary 协调有序写入和副本协议；副本处于正常或降级状态时的确认条件与可写条件要结合 pool size/min_size、PG 状态及 epoch 理解。`size=3` 是目标副本数，不能解释成任何时刻每次成功写入都有三个健康物理副本。详见[复制池一次写入](01-architecture.md#11-复制池的一次写入)、[PG 与 peering](01-architecture.md#10-up-setacting-setprimary-与-peering)。

CephFS 的 RWX 只说明多个客户端可以访问文件系统；应用文件锁、原子 rename 和业务事务仍由其协议负责。RBD 文件模式 RWO 不能直接给多个主机同时写普通 ext4；原始块 RWX 的存在也不使上层文件系统自动成为集群文件系统。业务选择必须先由访问语义决定，再选 StorageClass。

## 可靠性与故障域

MON 使用多数派维护集群地图与认证等权威状态；三 MON 可以容忍一个 MON 故障，不能同时失去两个。MGR 的 active/standby 保护管理与模块可用性；MGR 不承载所有 RADOS 业务数据。OSD 副本与 CRUSH 的 host/rack 等规则共同决定数据故障域，不能只数 daemon。三个 OSD 在同主机只能覆盖部分设备故障，无法提供三个主机隔离。

副本复制、故障发现、恢复和应用连续性是四件事。OSD `up/in` 只表示它仍参与集群；慢盘可持续接收请求，却拖慢所涉及 PG 的确认路径。标记 down/out 后系统有机会绕过或重建，但消耗剩余副本、容量与恢复带宽。不能因此采取“延迟高就下线全部慢盘”；多点下线可能使 PG 不可用或数据不可恢复。

恢复时，peering 确定可作为权威的对象历史，recovery/backfill 补齐内容；scrub 比较副本，不能凭空恢复所有副本都已丢失的数据。集群从故障到 `active+clean` 的时间取决于数据规模、空闲容量、带宽、磁盘与恢复调度，不在本产品中承诺一个固定秒数。一次只改变一个已证明的因果层，并同时核验业务确认账本和 Ceph 状态。

### 慢盘与下线的实际对照

2026-10-10 专项运行 `ceph-module-20261010T110759Z-775905` 使用六台 Rocky 9 存储主机与分离的六台 Rocky 8 Kubernetes 计算主机，Ceph 20.2.4 / CSI v3.17.1 / Kubernetes 1.33.6。固定慢盘场景向选中 OSD 的自有后端注入延迟，对同一 PG 进行 32 MiB 写入，并校验 RBD、CephFS、S3 等业务路径；这是实验室故障模拟，不是物理坏盘寿命测试。

| 场景 | 统计口径 | 样本数 | P95 / P99 |
| --- | --- | ---:| ---:|
| 固定慢盘前 | 每次 32 MiB 目标 PG 写入的采样耗时 | 18 | 7,197 / 7,197 ms |
| 固定慢盘期间 | 同请求、同采样方法；OSD 仍 up/in | 18 | 58,487 / 58,487 ms |
| 间歇慢盘前 | 该独立场景的健康组 | 18 | 7,920 / 7,920 ms |
| 间歇慢盘期间 | 三轮 ON/OFF 的同类写入组 | 18 | 50,362 / 50,362 ms |

原始输出分别为 `CEPH_FIXED_SAMPLE phase=healthy ... p99=7197`、`phase=slow ... p99=58487`，以及 `CEPH-14` 的健康/间歇组。来源是[专项矩阵](../../../tests/ceph-test-matrix.yaml) CEPH-13/14 绑定的同次日志（原行 8688、16712、18767），日志 SHA256 为 `dcd77a4a37153e23257595dfddc83d25253c4b336a93edd5020fa123ac432d84`。小样本使用 nearest-rank，P95/P99 均落在最大样本，不能据此推断生产尾延迟分布或 SLA，也不能将不同场景的两组健康值拼成同一个基线。

这些结果说明“OSD 仍在线”不足以证明业务健康。它支持按设备 await/queue、OSD 延迟、PG 与业务共同诊断；没有证明强制下线总能改善性能。设备慢、恢复竞争、scrub、网络延迟、热点和 DB/WAL 争用的区分见[RADOS 诊断](03-rados.md#23-monosd-与-pg-的证据化排障)及[监控指标](09-monitoring.md)。

## 客户端安全准入

产品配置 `auth_*_required=cephx`，并将 `ms_cluster_mode`、`ms_service_mode`、`ms_client_mode` 设为 `secure`。CephX 确认身份与授权，Messenger v2 secure 保护传输，它们都不等于磁盘静态加密。RGW 的 HTTPS/SigV4 和 Dashboard TLS/用户角色又是独立安全面，不能拿 CSI 成功代替外部 HTTP 安全验收。

20.2.4 默认 CSI key type 为 `aes256k`，旧内核可能仅支持旧 CephX `aes`，甚至不支持 secure msgr2。项目在存储主机发生变更前，检查所有声明 Kubernetes 节点的实际内核模块特征；厂商可能回补能力，因此不以 `uname -r` 大小单独判定。推荐更新并实际启动合格内核；仅旧 aes 场景须显式接受 CVE-2025-30156 风险，而 secure msgr2 始终不可退让。

已有 `client.csi-rbd` 或 `client.csi-cephfs` 的 key type 不符时，产品拒绝复用，避免“配置已改但 Secret/客户端未换”的假安全。轮换必须覆盖 MON 认证、授权、Secret 和新旧客户端，按[CephX 生产迁移](03-rados.md#45-cephx-aes-到-aes256ktentacle-生产迁移合同)分阶段验证，不删除身份再试运气。

CSI 的 CephFS 管理身份具有跨子卷协调所需权限，不能直接发给租户作为细粒度业务身份；应用只引用 PVC，租户边界还依赖 Kubernetes RBAC、namespace、配额、Secret 读取权限与 CephFS 自身 caps。S3 则按 bucket/account/policy 单独授权；默认安装 RGW 不自动建立业务访问策略。

## 容量、性能与观测

容量规划至少算四本账：逻辑业务量、数据保护开销、故障后重建余量、快照/备份及元数据增长。复制池名义可用量可用“原始容量 ÷ 副本数”估算，但 pool 的实际可用容量受最满 OSD、故障域与水位约束。三副本与数据库三成员叠加时，原始占用可能接近九份逻辑数据，还未计恢复峰值；两层复制保护不同状态，不能机械删除任意一层。

CephFS 小文件可能先受 MDS 元数据能力与缓存召回约束，RBD 的随机写受网络、副本确认与 BlueStore 影响，RGW 对象数量、bucket index 和 multipart 也会形成不同瓶颈。吞吐低时应先确定请求大小、并发、客户端确认口径、缓存与恢复背景，不能只调整 `osd_memory_target` 或放大重试。

同次 CEPH-25 记录 `count=15 mean=3761.67 p95=5130 p99=5130 max=5130`，单位毫秒。该计时包围串行混合业务 `business_once`，包括 CLI/SSH/exec、RADOS、RBD、CephFS 和 S3 的调用成本；它是回归期间对照用的**整组操作耗时**，不是单块 I/O 延迟、数据库事务延迟或 Ceph 生产性能上限。没有该测量口径就不能把 5,130 ms 写成“Ceph P99”。本产品也没有从此日志测得一个可外推的 IOPS/带宽承诺。

监控按三层关联：主机设备和网络解释资源；Ceph PG/OSD/MDS/RGW 解释协议状态；应用账本、错误与确认延迟解释客户影响。`ceph_health_status` 为 WARN 时要查看具体 health code；一次告警注入被解除后，基线若仍有获准的旧密钥 warning，聚合健康不一定回到 0。CEPH-27 记录了 `OSDMAP_FLAGS` 指标 0→1→0，而整体健康回到原接受基线；不能把“数值没归零”直接当成恢复失败，也不能用接受基线掩盖新 warning。

## 数据保护与生命周期

快照通常仍依赖同一集群及其密钥，不是独立故障域备份。RBD 快照/克隆、CephFS 快照/镜像和 RGW versioning/multisite 的保留与一致性各不相同：块快照需要应用 quiesce 才能声称应用一致，异步镜像存在 RPO，误删也可能被同步。复制和快照不替代离线或独立站点备份。

下图把正常维护、异常停止与恢复的权威点分开。任何进入写入或格式变更的阶段，都不能以切回 Git 分支作为逆操作。

```mermaid
stateDiagram-v2
  state "已验基线" as Baseline
  state "准备完成" as Prepared
  state "变更中" as Changing
  state "已复验" as Verified
  state "已停止" as Stopped
  state "已恢复" as Recovered
  [*] --> Baseline
  Baseline --> Prepared: 健康/预算/备份与恢复点已确认
  Prepared --> Changing: 批次变更与业务观测
  Changing --> Verified: 服务/数据/临时状态均复验
  Changing --> Stopped: 数据/仲裁/容量判据不满足
  Stopped --> Recovered: 隔离写入并按一致恢复点恢复
  Recovered --> Verified: 校验业务与控制面身份
  Verified --> Baseline: 保存结果并关闭变更
```

恢复包括业务数据与控制面身份两个部分。库存、Service Spec 和配置只能重建编排意图；没有 MON/auth/config-key、卷身份、业务数据和解密材料，不能保证恢复原集群。运行中直接复制 RocksDB 不是一致备份。客户须预先选择原版本、原控制面与一致业务恢复点，演练后再承诺 RPO/RTO；[操作手册](operations-manual.md#生产变更与数据保护)提供生产任务入口。

## 版本与能力选择

| 层次 | 已有依据 | 不能据此声称 |
| --- | --- | --- |
| Ceph 技术知识 | 九模块引用的 Tentacle 官方基线，固定 v20.2.4 文档与源码增量 | 所有上游接口均被本产品自动安装 |
| 原 GA 产品验证 | 20.2.4 / CSI v3.17.1 / Kubernetes 1.33.6 的专项记录与 OS 资格；未受影响断言继续复用 | 任意内核、混合部署、300 OSD 或目标版本实测性能都已通过 |
| 当前组合 GA 承接 | v3.17.2 官方 Kubernetes 1.34–1.36 测试表、[项目组合评审](../../../upgrade/v1.36.6/evidence/combination-review.json)、已接受的 [UPG-09](../../../upgrade/v1.36.6/evidence/UPG-09.json) 与本跳最终 [UPG-15](../../../upgrade/v1.36.6/evidence/UPG-15.json) | 将复用证据改签为本跳 Ceph 全套深测，或将项目验收代替客户现场签收 |
| 本次文档修订 | 既有实现、原始输出、静态检查和作者读者路径复核 | 新跑产品 GA 或客户已经签收 |

升级保持全部适用能力的 GA 要求。先按官方兼容范围、发布差异和项目实际接口判断影响：未受影响能力承接原证据，受影响或新增断言补齐必要验证，再形成当前组合的完整结论。当前 1.36.6 升级验收已按此方式闭合，原专项矩阵保留旧运行版本不表示当前产品降为待验收；不因整仓 SHA 或版本号变化重跑全部深测。

CSI v3.17.2 官方仍将部分能力标为 Alpha，例如 NFS/NVMe-oF、组快照和部分访问模式；不能因驱动本身有正式 release 就把每项功能都称为 GA。kubeauto 当前封装的是 RBD 与 CephFS 固定 Chart 路径，快照 API/controller、镜像灾备、NFS/SMB/iSCSI/NVMe-oF 和 RGW multisite 都要按专题及独立验证边界判断。

官方技术依据包括 [Ceph 架构](https://docs.ceph.com/en/tentacle/architecture/)、[v20.2.4 文档](https://github.com/ceph/ceph/tree/v20.2.4/doc)、[v20.2.4 cephadm 协调源码](https://github.com/ceph/ceph/blob/v20.2.4/src/pybind/mgr/cephadm/serve.py)、[v3.17.2 能力与版本表](https://github.com/ceph/ceph-csi/blob/v3.17.2/README.md)。Ceph 原文与九模块的许可说明沿用各模块末尾的 CC BY-SA 3.0；此处依据机制重新组织说明，未改变原九模块的内容和许可。
