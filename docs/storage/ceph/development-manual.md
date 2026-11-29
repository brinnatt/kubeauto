# Ceph 开发与维护手册

本手册面向维护 kubeauto Ceph 分路的 Python/Ansible 开发者、测试及发行人员，说明产品入口、上游接口、配置映射、所有权、幂等、制品和验证边界。读者需掌握 Python、Ansible/Jinja、Helm、Kubernetes CSI 与 Ceph 基础。业务实施使用[用户与运维手册](operations-manual.md)，机制选择使用[技术白皮书](technical-whitepaper.md)，Ceph 内部专题继续查九模块。

当前实现固定 Ceph 20.2.4，默认 Ceph-CSI v3.17.2；仓内保留校验过的 3.17.1 RBD/CephFS Chart，按配置覆盖为已核对的 3.17.2 driver 与配套 sidecar。Chart 文件名、driver 镜像 tag、Kubernetes 版本和历史矩阵版本是四个不同身份，维护时逐项核对，不能仅按文件名推断现场版本。

## 目录与任务入口

- [入口与代码职责](#入口与代码职责)：定位修改归属。
- [配置到资源的映射](#配置到资源的映射)：理解输入、生成物与作用域。
- [上游接口与维护合同](#上游接口与维护合同)：理解命令、错误、异步及凭据语义。
- [所有权、幂等与失败恢复](#所有权幂等与失败恢复)：保护原集群和客户磁盘。
- [平台兼容与安全](#平台兼容与安全)：解释 OS、Python、内核及密钥准入。
- [制品与六仓依赖](#制品与六仓依赖)：确定实际受影响配方与消费者。
- [修改、验证与发行](#修改验证与发行)：使用固定入口及有效证据。
- [文档维护与官方依据](#文档维护与官方依据)：保持三手册和九模块的职责。

## 入口与代码职责

`kubecli setup <cluster> 08` 与 `ceph` 别名映射到 `playbooks/08.ceph.yml`。Python 管理层读取 `clusters/<cluster>/hosts` 和 `config.yml`，并通过已有 Ansible runner 执行三个 play；不应另增 SSH 循环或第二套 Ceph 生命周期控制器。

| 位置（相对主仓） | 职责 | 修改时的首要不变量 |
| --- | --- | --- |
| `controller/cluster/cli.py`、`service/cluster/manager.py` | CLI 映射、配置生成、runner | `08/ceph` 一致，客户集群配置优先，错误退出不能被吞掉 |
| `common/constants.py`、`conf/config.yml`、`conf/hosts.multi-node` | 版本与字段模板 | 精确版本、默认关闭、稳定设备身份、三种角色组集合一致 |
| `playbooks/08.ceph.yml`、`roles/ceph/tasks/main.yml` | prepare→cluster→csi | 禁用时不采集事实、不产生存储状态；CSI 失败不得再次 bootstrap |
| `prepare.yml`、`host-prerequisites.yml`、`cephadm.yml` | 主机、磁盘、运行时、cephadm | 外来状态拒绝、固定校验和、发行版包管理及私有启动器 |
| `client-preflight.yml`、`files/kernel-client-check.py` | 计算节点内核与 key type | 全部声明节点检查，准入发生在存储变更前，secure 不回退 |
| `cluster.yml`、`templates/*spec*`、`bootstrap.conf.j2` | FSID、SSH、服务与 Ceph 对象 | 一个 bootstrap、明确 placement、显式设备，提交后等待真实收敛 |
| `csi.yml`、两个 CSI values 模板 | namespace/Secret/Chart/rollout | 同一 FSID、两个 release 不冲突、密钥只经内存和 stdin |
| `tests/ceph-test-matrix.yaml`、`tests/helpers/ceph-*` | 独立验收与自有清理 | 测试身份/设备/租约不进入产品默认值，不借用其它矩阵 PASS |

产品不修改 cephadm 管理的内部数据库来实现新功能。优先采用版本固定的官方 CLI/配置/Service Spec；需要扩展 MGR 模块时，先读[MGR 开发接口](07-mgr.md#12-module-开发模型命令配置通知和退出)，不能把内部 Python 方法视为稳定公共 API。

## 配置到资源的映射

`kubecli new` 从 `conf/` 复制模板，替换 `__ceph__`、`__ceph_csi__` 等占位符，写入客户集群目录；此后修改仓库模板不自动改动既有配置。参数的客户取值和限制见[参数速查](operations-manual.md#参数速查)。

| 输入 | 转换/接口 | 目标资源与边界 |
| --- | --- | --- |
| Ceph inventory 组、`ceph_hostname` | host/service spec | host addr/label、MON/MGR/RGW placement；主机名须与事实相同 |
| data/DB by-id 与身份列表 | root backing-disk 检查、lsblk/pvs、ceph-volume 归属检查 | 只接收逐项授权盘，DB/data 不重叠；已有数据须属于同一 FSID |
| public/cluster CIDR、副本数 | `bootstrap.conf.j2` | 首次 bootstrap 配置；不自动完成现有集群网络/旧 pool 迁移 |
| FSID 文件与 `ceph fsid` | 双向身份核对 | Ceph 及 CSI namespace 同属一个 FSID |
| MON dump 中的 v2 地址 | `csiConfig` | 去掉地址尾 nonce，保留地址/端口；客户端依赖真实可达网络 |
| RBD pool、CephFS 名称 | rbd pool init、fs volume create、csi 子卷组 | 幂等创建对象；命名变更不是数据迁移 |
| 两个 CSI CephX key | `kubectl create secret ... --from-file=userKey=/dev/stdin`，再 server-side apply | namespace 内的 csi-rbd-secret/csi-cephfs-secret；no_log，禁止落日志/argv |
| CSI/sidecar 镜像与参数 | 两个 vendored Chart + values | 两组 ConfigMap 名分离，外部 Secret，Delete/扩容/secure 内核挂载 |

镜像模板将 RBD 设置为 `imageFeatures: layering`、ext4 和 `mapOptions: krbd:ms_mode=secure`；CephFS 使用 `kernelMountOptions: ms_mode=secure`。新增 features、mounter、加密或访问模式会改变内核/客户端与数据接口要求，必须独立核对官方能力表和已有数据，不能仅因 Helm 能渲染就认为可交付。

## 上游接口与维护合同

### Ceph CLI、Service Spec 与异步协调

使用固定 v20.2.4 的 `cephadm bootstrap/shell`、`ceph orch`、`ceph auth`、`rbd` 与 CephFS volumes 接口。机器读取尽量使用 `--format json`，解析语义字段，而不依赖本地化表头；`Scheduled` 或返回 rc=0 通常只说明请求被接受，必须随后查询 daemon/quorum/PG/业务状态。

上游 cephadm `serve.py` 持续刷新状态并协调服务；调用返回与实际 daemon 生效存在时间差。代码为等待设置明确的 retries/delay，失败输出区分“请求失败”和“请求已接受但未收敛”。不要通过重复创建、更换 service_id、删除 FSID 等手段掩盖超时。相同 spec 重试只能协调同一意图；改了设备或服务布局的请求属于新变更。

CephFS `fs volume create` 经 orchestrator 创建 MDS 等资源，创建成功不代表文件业务已可用。RBD `pool init` 初始化应用标记，不等于完成客户端挂载。对这类接口必须分别验证控制面结果与客户的数据读写/恢复。

### CSI、Chart 与 Kubernetes 所有权

CSI `CreateVolume` 等操作依赖调用身份和稳定对象参数实现重复请求的幂等；controller 与 node 阶段分开。PV 的卷身份、FSID、pool/fsName 等一旦承载数据就不能任意重写。修改类名、Secret 名或 namespace 也不会迁移存量 PV，应按旧对象保留、新对象验证、业务切换的顺序处理。

两个 Chart 的发布名、ConfigMap 名、挂载和 namespace 必须不冲突。当前 Helm 使用 `upgrade --install --atomic --wait --timeout 15m`，然后四个 workload 分别等待 rollout；atomic 仅覆盖 Helm 对象恢复，不保证已在 Ceph 侧创建的业务对象、凭据或数据也被撤销。操作失败须检查两端真实状态。

官方开发参考为 [CSI v3.17.2 RBD 示例](https://github.com/ceph/ceph-csi/blob/v3.17.2/examples/rbd/storageclass.yaml)、[CephFS 示例](https://github.com/ceph/ceph-csi/blob/v3.17.2/examples/cephfs/storageclass.yaml)及[升级合同](https://github.com/ceph/ceph-csi/blob/v3.17.2/docs/ceph-csi-upgrade.md)。生产配置采用项目模板，不直接复制上游示例中 `default` namespace 或占位 clusterID。

### 应用 API 与错误语义

业务 RBD/librbd、CephFS、S3 与 librados 是不同接口。S3 PUT 超时后先按 key/version 判定已写入与否；CephFS 写入要考虑缓存、锁及 fsync；RBD 必须服从 watcher/exclusive-lock、块设备和文件系统语义。不要给所有错误统一无限重试。各 API 的一致性、幂等与开发边界见[RADOS Python 合同](03-rados.md#53-libradospython可开发可重试可验收的接口合同)、[librbd API](05-rbd.md#26-librbd-api-与自动化错误模型)、[CephFS POSIX](04-cephfs.md#17-posix-语义charmap-与-lazyio)、[S3 API](06-radosgw.md#21-s3-api从-service-到-object-lock-的行为矩阵)。

## 所有权、幂等与失败恢复

首次安装先生成并保存 `/etc/ceph/kubeauto-owned-fsid`，再 bootstrap。已有配置、daemon 目录、设备 LVM 标签或 namespace 归属不符时拒绝；标记格式错误也拒绝。不能为“兼容旧环境”删掉这些保护，不能推断同名目录就是本产品所有。

重试行为应证明：FSID 未变、声明服务收敛、已有卷与凭据保持、业务摘要一致。`changed=0`、日志出现 pass 字符串或 API 对象存在都不是全部幂等证据。已有 cluster 无法访问时不应再次 bootstrap，因为网络故障不证明旧数据不存在。

产品安装失败保留已产生的自有状态供诊断；实验室失败则由固定 runner 按 journal、FSID、设备 allowlist 清理。不能在产品 role 的失败分支自动 zap，也不能对客户执行测试 cleanup。新错误修复失败后回收推测性代码和该轮测试自有污染，不将失败状态设成新基线。

## 平台兼容与安全

OS 包由发行版包管理器安装，不能替换系统 Python 链接满足控制端 Ansible。当前启动器将校验不变的 cephadm 放在 `/usr/local/libexec/kubeauto/cephadm`，对其选择实际可执行的 Python 3.8+；控制端 Ansible 与远程 cephadm Python 是不同契约。Ubuntu 26 的 GNU `install` 兼容路径只暴露在 cephadm 私有命令目录，不改变全系统实现。

容器运行时 auto 优先已有 Podman/Docker，否则按发行版准备；Podman 2.2.1 被明确拒绝。主机发行版可安装容器不代表内核 CSI 已合格。`kernel-client-check.py` 检查实际模块的 secure msgr2/aes256k 特征，需保存真实运行内核的结果；镜像 rootfs smoke 不能替代宿主内核测试。

20.2.4 CephX 默认 aes256k。原 `aes` 路径只有显式风险接受才允许，且只在创建旧身份的有限区间打开 `mon_auth_allow_insecure_key`，`always` 关闭。已有身份 key type 不符必须明确轮换；不能重新生成密钥再盲目覆盖生产 Secret。固定源码依据为 [AuthMonitor.cc](https://github.com/ceph/ceph/blob/v20.2.4/src/mon/AuthMonitor.cc)，安全迁移依据见九模块。

## 制品与六仓依赖

| 仓库 | Ceph 实际依赖 | 维护与复用边界 |
| --- | --- | --- |
| `kubeauto` | 配置、role、vendored Chart、CLI、矩阵与文档 | 决定行为和消费者，不自行改兄弟仓 pin |
| `kubeauto-dockerfile` | 与产品 release tag 配对的运行包 | 源码和已发布修订匹配；文档变更不要求重打镜像 |
| `kubeauto-k8s-bin-dockerfile` | 可选 CSI 消费的 Kubernetes 二进制 | 同 minor/patch 组合核对，不把 Ceph 维护升级成全平台构建 |
| `kubeauto-ext-bin-dockerfile` | `/extra` 中的校验固定 cephadm/Helm 等 | cephadm 的 SHA256 在消费侧再次验证；不能从相邻分支借制品冒充 |
| `kubeauto-ext-bin-sp1-dockerfile` | ext-bin 的既有基础编译依赖 | Ceph 文档和普通 role 维护通常不改变它 |
| `kubeauto-ext-images-dockerfile` | Ceph、CSI、sidecar、监控、测试镜像与 catalog | 官方来源、固定 image:tag、双端双架构身份；已有有效制品复用 |

依赖盘点覆盖正常安装、升级源/目标、恢复、监控、备份及测试支持；只有新增、改变或已证明缺失/失效的项进入构建范围。精确源、Dockerfile、catalog、有效 workflow 和两端 manifest 要按配对分支核对，版本同名不自动证明制品存在或兼容。

## 修改、验证与发行

先读取根 AGENTS、`tests/README.md` 执行契约和所属矩阵；明确产品缺陷、测试门禁、环境/制品问题。以最小反证证明根因，再选择对应修改。版本升级另遵守当前正式版本分支 `upgrade/AGENTS.md`，不能由文档工作隐式触发。

| 修改类型 | 最小起点 | 后续验收 |
| --- | --- | --- |
| 文档、图与不影响行为的解释 | 内容/读者路径、链接、命令语法、实际图形渲染 | 复用适用操作证据，不启动集群或整套 GA |
| CLI/role/模板或断言 | 聚焦 deterministic 合同、Jinja/YAML/官方 Chart 渲染 | 固定 runner 的受影响场景，核验 marker、durable rc、失败数与清理 |
| OS/Python/内核 | 实际发行版、内核、启动器和 secure 客户端 | 所属 OS 资格入口，不能拿包安装 smoke 代签 |
| 镜像/二进制 | catalog/recipe/校验/manifest 合同 | 精确允许集合发布或复用，再运行受影响产品场景 |

本地聚焦测试的标准隔离方式如下，先设置日志目录再导入产品模块，退出回收：

```bash
cd /path/to/kubeauto
CEPH_UNIT_LOG_DIR="$(mktemp -d /tmp/kubeauto-ceph-unit.XXXXXX)"
trap 'rm -rf "$CEPH_UNIT_LOG_DIR"' EXIT
export KUBEAUTO_LOG_DIR="$CEPH_UNIT_LOG_DIR"
export PYTHONDONTWRITEBYTECODE=1
.venv/bin/python -m unittest tests.unit.test_ceph_delivery tests.unit.test_storage_documentation -v
```

现场入口以矩阵为准：`bash tests/run_enterprise_regression.sh --ceph-static-only` 先做静态；`--ceph-probe` 做固定范围准入；其余聚焦能力按运行手册；`--ceph-only` 是独立 Ceph 完整产品验收，不能仅为更新手册或版本号变化运行。runner 负责固定主机/磁盘租约、前后检查、实时日志、诊断、自有清理和证据。

版本维护执行[升级验收与证据复用](../../../upgrade/acceptance.md#3-逐主张决定最小补证)：先核对固定版本官方兼容范围、发布说明及代码差异，映射到项目 API、参数、模板、补丁与数据格式；未受影响的原 GA 断言保持有效，仅对受影响或新增断言补最小合同及必要现场验证。全部适用项的验收覆盖不得减少，禁止因版本号、整仓 SHA 或宽粒度指纹变化而一刀切重跑。当前 CSI v3.17.2 / Kubernetes 1.36.6 已由 [UPG-09](../../../upgrade/v1.36.6/evidence/UPG-09.json)接受原证据复用及差异结论，并纳入 [UPG-15](../../../upgrade/v1.36.6/evidence/UPG-15.json)最终验收；保留 28 项矩阵的原运行身份不等于当前 GA 缺失。

对生效 workflow 的任何发布请求，先说明仓库/分支/SHA/mode/实际镜像集合及必要性；只推显式匹配的请求 tag，普通分支提交不触发发布。最终证据保留真实 run、精确版本、制品 digest、日志摘要、durable rc=0、零失败、成功 marker 与限定清理。不能用一次 build success 代签 Ceph 数据和恢复行为。

## 文档维护与官方依据

三手册分别承载连续产品操作、集成机制和开发维护；九模块保持原文件、结构和解释深度，仅修已证明的事实或图形 bug。引用应落到具体任务章节；产品参数不要在九份原理模块中复制成多套表。产品 GA、作者文档检查、图形实际渲染和客户签收分开记录。

官方资料分类复用九模块的 Tentacle 基线；本产品增量以 v20.2.4 的 [Cephadm](https://github.com/ceph/ceph/tree/v20.2.4/doc/cephadm)、[RADOS 操作/API](https://github.com/ceph/ceph/tree/v20.2.4/doc/rados)、[架构](https://github.com/ceph/ceph/blob/v20.2.4/doc/architecture.rst)和 [Ceph 开发资料](https://github.com/ceph/ceph/tree/v20.2.4/doc/dev)核对接口，CSI 采用 v3.17.2 的固定官方文档与 Chart。上游贡献流程、未采用语言绑定和其它后端可按实际边界排除；共用的错误、权限、数据及恢复语义不能随之排除。来源读取、项目映射和缺口登记在正式文档证据中，不把链接列表当作已完成阅读或客户可执行正文。
