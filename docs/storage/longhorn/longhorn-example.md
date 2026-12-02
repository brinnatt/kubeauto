# Longhorn 部署与业务使用实例：V1 文件系统盘与 V2 裸盘

本例面向实施人员、存储管理员和业务运维人员，使用 **Kubernetes v1.36.6、Longhorn 1.12.2，以及基于 kubeauto v0.1.10 的 Longhorn Python 兼容修订源码**。从 `kubecli new` 生成的 `hosts`、`config.yml` 出发，解释怎样选择磁盘、为独立集群选择引擎、接入业务卷，并完成快照、备份恢复和节点维护。产品概念与选型见[技术白皮书](technical-whitepaper.md)，参数及其它生产任务见[用户与运维手册](operations-manual.md#任务索引)。

**产品修订前提**：本文实践通过真实源码 CLI 验证，保留的原 v0.1.10 发布二进制没有包含本次修复。修订将 CPU mask 的置位计数改为兼容 Python 3.9 的等价实现，避免 Rocky 控制环境在重复 `setup 09` 时触发 `int.bit_count` 错误。客户执行下列 `kubecli` 命令前，应确认所用产品修订已包含此修复；源码验收不代表旧二进制已更新。本例不提供临时覆盖发布文件的客户操作，具体源码、制品及验收身份见[本轮矩阵](../../../upgrade/v1.36.6/longhorn-practice.yaml)。

地址、节点名和磁盘身份对应本次实际环境。客户应以自己的资产清单替换，不能把本例路径当作磁盘接管授权。V1 文件系统准备、V2 空盘授权、证书签发和独立备份服务分别由其管理人员负责；`setup 09` 负责验证、安装与协调，不替管理员擦除未知磁盘。

## 使用路线

1. [先看环境与边界](#环境与请求路径)，选择 V1 或 V2 的独立集群路线。
2. [确认磁盘身份](#磁盘怎么选择和准备)，准备 V1 挂载点或 V2 未使用整盘。
3. [修改两个配置文件](#准备-hosts-与-configyml)，核对节点、资源、类和凭据的关联。
4. [安装并判断健康](#安装与幂等)，随后执行[业务卷实例](#业务卷从创建到跨节点重新挂载)。
5. 按需使用[扩容与快照](#在线扩容与快照恢复)、[linked clone](#v2-linked-clone)、[独立备份](#全量增量备份与新卷恢复)和[节点维护](#节点正常维护)。

## 环境与请求路径

### 本例主机分工

本例有两个独立 Kubernetes v1.36.6 集群，分别运行一种数据引擎。V1 在 `192.168.122.243` 管理，目录为 `/usr/local/kubeauto/clusters/k8s-dev`；保留原四节点，增加三台 Rocky 存储节点。V2 在 `192.168.47.146` 管理，目录为 `/usr/local/kubeauto/clusters/longhorn-v2-practice`；三台 Ubuntu 新建自己的控制面、etcd 和工作节点。两个集群的配置、证书、kubeconfig 和业务对象分别管理。

| 地址 | Kubernetes 名称 | 本例职责 |
| --- | --- | --- |
| 192.168.122.243 | master-01 | 管理入口、etcd、控制面、内网镜像缓存；禁止业务调度 |
| 192.168.122.246 | master-02 | 控制面；禁止业务调度 |
| 192.168.122.210 | worker-01 | 原有工作节点，保留 |
| 192.168.122.193 | worker-02 | 原有工作节点，保留 |
| 192.168.122.135 | lh-v1-1 | V1 数据盘与 V1 卷客户端 |
| 192.168.122.40 | lh-v1-2 | V1 数据盘与 V1 卷客户端 |
| 192.168.122.72 | lh-v1-3 | V1 数据盘与 V1 卷客户端 |
| 192.168.47.146 | lh-v2-1 | V2 etcd、控制面、工作节点、AIO 裸盘与卷客户端 |
| 192.168.47.147 | lh-v2-2 | V2 etcd、控制面、工作节点、AIO 裸盘与卷客户端 |
| 192.168.47.148 | lh-v2-3 | V2 etcd、控制面、工作节点、AIO 裸盘与卷客户端 |

V1 三台为 Rocky Linux 9.8，内核 `5.14.0-687.10.1.el9_8.0.1.x86_64`，各 16 个 CPU、约 15.2 GiB 内存、一块 100 GiB 数据盘。V2 的 `.146`、`.148` 为 Ubuntu 24.04.3／`7.0.0-44-generic`，`.147` 为 Ubuntu 26.04／`7.0.0-42-generic`；各 4 个 CPU、约 7.2–7.7 GiB 实际内存、一块 100 GiB 数据盘。磁盘均是虚拟块设备，不用内核名称推断具体虚拟化平台或物理故障域。

两个存储池各有三台节点，卷的三个副本分别分布到池内三台。两个引擎使用不同的数据盘和节点；同一个卷不会同时使用 V1 和 V2，也不会自动在两个池之间迁移。每个集群有自己的 Longhorn Manager、CSI 和快照控制器。同名 StorageClass 或 namespace 只在所属集群内有效。Ubuntu 经 VPN 主动访问 .243 的镜像缓存即可；.243 无需反向 SSH 到 Ubuntu，V2 管理与节点维护由 .146 本地发起。生产节点之间仍须满足本集群 Kubernetes 和 Longhorn 所需的双向通信条件。

```mermaid
flowchart TB
    C1[".243：k8s-dev 的 hosts 与 config.yml"] --> K1["本地 kubecli setup k8s-dev 09"]
    C2[".146：longhorn-v2-practice 的 hosts 与 config.yml"] --> K2["本地 kubecli setup longhorn-v2-practice 09"]
    K1 --> L1["V1 集群：Manager 与 CSI"]
    K2 --> L2["V2 集群：Manager 与 CSI"]
    A1["V1 Pod 与 PVC"] --> E1["V1 engine"]
    A2["V2 Pod 与 PVC"] --> E2["V2 SPDK engine 与 NVMe/TCP"]
    L1 --> E1
    L2 --> E2
    E1 --> D1["三台 Rocky：独立 ext4 上的副本文件"]
    E2 --> D2["三台 Ubuntu：AIO 裸盘上的副本"]
    L2 -.-> R[".243：已有镜像缓存"]
    E1 --> B1[".243：独立 HTTPS 测试对象库"]
    E2 --> B2[".146：独立 HTTPS 测试对象库"]
```

PVC 经 CSI 创建 Longhorn 卷；Pod 所在节点的引擎提供块设备访问并与副本交互。RWX 另由 share-manager 提供 NFS 共享，业务端看到文件共享，底层仍是相应引擎的复制卷。控制机负责配置和镜像缓存，不是所有业务 I/O 的中转站；备份对象库也不在普通读写的数据路径中。

### 怎样理解本例的容量与可用性

每池原始容量为 300 GiB，三副本下逻辑数据容量的简单上限约 100 GiB；文件系统、快照、元数据、水位和重建余量会继续占用空间。V1、V2 的空间不能合并计算为某个卷可用的 200 GiB。本例使用 2 GiB 起步、部分扩容到 4 GiB 的验证卷，不能据此承诺实际业务的吞吐或时延。

V1 Kubernetes 只有一个 etcd 成员，两个 master 不代表完整控制面高可用；V2 为三个 etcd／控制面成员，但与存储和业务共用三台小规格主机。三个存储 VM 也可能共享物理宿主机、阵列、电源或网络；三台 VM 上的三个副本不自动成为三个物理故障域。生产应分别规划控制面仲裁、镜像仓冗余、存储故障域、重建网络及独立备份。

## 磁盘怎么选择和准备

### V1 与 V2 的准备方式不同

| 项目 | V1 文件系统盘 | V2 AIO 裸盘 |
| --- | --- | --- |
| 管理员交付给产品的对象 | 已挂载的独立 ext4/xfs 文件系统目录 | 已授权且未使用的可写整盘 |
| 本例 | `/data/longhorn`，ext4 | `longhorn_block_disks` 中逐台声明的 by-id 路径 |
| 稳定身份 | 底层盘 SERIAL 加文件系统 UUID；产品再绑定集群 UID、节点 UID | by-id、真实 SERIAL/WWN、容量；产品再绑定集群 UID、节点 UID |
| 能否提前格式化 | 由盘主准备文件系统和持久挂载 | 不能格式化、分区、挂载或用作 swap |
| 产品如何保存数据 | 挂载点中的 Longhorn 副本文件 | SPDK 管理裸盘上的存储布局 |
| 最重要的停止条件 | 路径落到根盘、未挂载、UUID 或归属改变 | 身份不符、已有签名/分区/holder 或未知数据 |

V1 的路径是**目录**，V2 的 path 是**块设备**，二者不能互换。仅创建 `/data/longhorn` 目录而没有挂载独立盘，会把数据写到系统盘，产品会拒绝。V2 磁盘被接收后出现 Longhorn 自有元数据属于正常运行状态，不能重新清空它来满足“初装空盘”的条件。

### 本例逐盘身份

| 节点 | by-id 路径 | `identity`／SERIAL | 用途 |
| --- | --- | --- | --- |
| lh-v1-1 | `/dev/disk/by-id/virtio-serial-ceph-01-d1` | `serial-ceph-01-d1` | ext4，挂载 `/data/longhorn` |
| lh-v1-2 | `/dev/disk/by-id/virtio-serial-ceph-02-d1` | `serial-ceph-02-d1` | ext4，挂载 `/data/longhorn` |
| lh-v1-3 | `/dev/disk/by-id/virtio-serial-ceph-03-d1` | `serial-ceph-03-d1` | ext4，挂载 `/data/longhorn` |
| lh-v2-1 | `/dev/disk/by-id/scsi-36000c292b1dff02d87d8ecfff129b68f` | `6000c292b1dff02d87d8ecfff129b68f` | V2 AIO 裸盘 |
| lh-v2-2 | `/dev/disk/by-id/scsi-36000c29477cd8bc575db9909d5e68523` | `6000c29477cd8bc575db9909d5e68523` | V2 AIO 裸盘 |
| lh-v2-3 | `/dev/disk/by-id/scsi-36000c291151ae8bf1378c3493902d84e` | `6000c291151ae8bf1378c3493902d84e` | V2 AIO 裸盘 |

前三个路径保留原资产 serial 中的 `ceph` 字样，它只是磁盘身份的一部分，不表示仍在使用 Ceph。本次在确认原集群无业务卷后，按原 FSID 原生退役 Ceph，才重新分配磁盘；客户已有数据时必须先完成迁移、备份与退役批准，不能照本例直接改作 Longhorn。其它数据盘未列入 Longhorn 配置，系统盘始终排除。

V1 三盘的持久挂载如下；UUID 是文件系统身份，不能复制到客户的另一块盘上：

| 节点 | 文件系统 UUID | `/etc/fstab` 对应项 |
| --- | --- | --- |
| lh-v1-1 | `3ae8d660-7b69-4b8c-bb8c-8275b5902d78` | `UUID=3ae8d660-7b69-4b8c-bb8c-8275b5902d78 /data/longhorn ext4 defaults 0 2` |
| lh-v1-2 | `93a0e452-76cf-4d84-a5a4-6c1c17b05186` | `UUID=93a0e452-76cf-4d84-a5a4-6c1c17b05186 /data/longhorn ext4 defaults 0 2` |
| lh-v1-3 | `93801a0c-8306-4617-98ee-132efd618232` | `UUID=93801a0c-8306-4617-98ee-132efd618232 /data/longhorn ext4 defaults 0 2` |

### 物理盘、virtio、SCSI 与 NVMe 怎么选

| 客户设备场景 | 选择方法 | 判断与限制 |
| --- | --- | --- |
| 物理 SATA/SAS/SCSI 盘 | 选实际存在的 `by-id/wwn-*`、`scsi-*` 或 `ata-*`，核对 SERIAL/WWN 与资产表 | 路径是寻址方式，identity 是同一盘的独立身份校验；路径文本不必等于 SERIAL |
| virt-manager 新增 virtio 虚拟盘 | 在虚拟化平台持久配置唯一 serial，来宾实际出现 `by-id/virtio-*` 后再接收 | 不要求为了获得 WWN 改总线；serial 在迁移、重启和恢复中应保持，不能给两块盘重复填写同一个值 |
| 虚拟 SCSI/SATA 盘 | 使用来宾实际生成且可稳定解析的 by-id，再核对实际 SERIAL/WWN | 改总线可能改变驱动、路径、启动顺序和性能；总线类型本身不保证有 WWN，也不证明数据安全 |
| NVMe 单 namespace | 核对实际 namespace 的稳定 by-id，例如 `nvme-eui.*`，及其 SERIAL/WWN | `/dev/nvme0n1` 只是枚举名；不能只看到 NVMe 型号就认为通过身份准入 |
| NVMe 多 namespace | 每个 namespace 分别登记路径、容量、namespace 身份和 SERIAL/WWN | 多个 namespace 可能共享控制器 SERIAL。必须能独立区分目标 namespace，身份不足就停止 |
| 只有 by-path 或 `/dev/sdb`、`/dev/vdb` | V2 当前生产入口不接受，先补稳定身份 | by-path 表示访问拓扑，换槽位或控制器后可能指向别处；内核枚举名也会变化。不能把 `path:` 测试例外带入生产 |
| multipath、LVM/dm、分区、Longhorn 输出设备 | 不作为本例 V2 AIO 整盘输入 | 不能改个链接名称绕过 TYPE、holder 和嵌套设备检查 |

本例 V2 使用 `disk_driver: aio`，由内核驱动保留磁盘访问，SPDK 通过 AIO 访问块设备。即使底层是 NVMe，设备路径也不等于应把 `disk_driver` 改成 `nvme`；PCI 直通、VFIO 解绑与驱动选择有不同生命周期，不在这条 AIO 产品入口内。NVMe/TCP 还用于 V2 卷的客户端访问协议，不要求后端盘一定是 NVMe。

### 每台存储主机安装前的只读核对

以下以 **lh-v2-1 的 root 会话**为例，路径来自已批准的资产表。其它节点替换为自己那一行，不能循环擦除“看起来空闲”的所有盘：

```bash
device=/dev/disk/by-id/scsi-36000c292b1dff02d87d8ecfff129b68f
readlink -f -- "$device"
lsblk -b -o PATH,TYPE,SIZE,RO,FSTYPE,MOUNTPOINTS,MODEL,SERIAL,WWN "$device"
udevadm info --query=property --name="$device"
wipefs --no-act "$device"
swapon --show
resolved=$(readlink -f -- "$device")
ls -l "/sys/class/block/${resolved##*/}/holders/"
findmnt -n -o SOURCE /
```

本例该盘当前解析到 `/dev/sdb`、100 GiB，SERIAL 与表中一致，WWN 为该 SERIAL 加 `0x` 前缀；初装前无分区、签名、挂载、swap 和 holder。`/dev/sda` 是系统盘。若任一条件不符，停在这里，保存输出并由盘主核实，不能用 `wipefs -a` 或删除分区来“修复检查”。

V1 盘由管理员按磁盘变更单完成文件系统初始化后，执行下面的挂载检查。本例不提供可直接复制的格式化命令，避免把另一块盘或旧数据误当作空盘：

```bash
findmnt --mountpoint /data/longhorn -o TARGET,SOURCE,FSTYPE,UUID,OPTIONS
df -hT /data/longhorn
findmnt --verify --verbose
```

要求独立 ext4/xfs、`rw`、UUID 对应同一资产盘，容量满足预期且不是根文件系统。上线前安排维护窗口验证持久挂载；运行中产品还会记录与当前集群、节点绑定的文件系统收据及 kubelet 挂载保护。

## 准备 hosts 与 config.yml

### 选择目录、保存原输入

V1 管理命令在 **root@192.168.122.243** 执行，V2 管理命令在 **root@192.168.47.146** 执行。现有 `k8s-dev` 已创建，直接编辑它；新客户仅在同名目录不存在时运行 `kubecli new k8s-dev`，该命令只生成输入，不代表已安装集群。

先在对应控制机设置本 shell 的参数。**.243 使用 `cluster=k8s-dev; engine=v1`；.146 使用 `cluster=longhorn-v2-practice; engine=v2`**。下面通用命令只操作当前这一集群，不能在 .243 的 kubeconfig 下寻找 V2 对象。V1 的管理变量在 .243 设置：

```bash
cluster=k8s-dev
engine=v1
```

在 .146 则使用：

```bash
cluster=longhorn-v2-practice
engine=v2
```

尚未生成输入时，先在上述所属控制机运行 `kubecli new "$cluster"`；已有目录不得重建。生成完成后保存原输入：

```bash
cd /usr/local/kubeauto
example_backup="/root/$cluster-before-longhorn-$(date +%Y%m%dT%H%M%S)"
install -d -m 0700 "$example_backup"
cp -p "clusters/$cluster/hosts" "clusters/$cluster/config.yml" "$example_backup/"
```

已建立核心集群时再检查现状；尚未建核心的 V2 在下一段 `setup 90` 成功后执行：

```bash
export KUBECONFIG="/usr/local/kubeauto/clusters/$cluster/kubectl.kubeconfig"
kubectl get nodes -o wide
kubectl get pv
```

V2 在 .146 通过 `kubecli new longhorn-v2-practice` 生成自己的两个输入文件，配置下面的三节点角色和网段，再经 `kubecli setup longhorn-v2-practice 90` 建立必要核心。该阶段保持 `longhorn_install: 'no'`，核心 Ready 后才进入 Longhorn 安装。V2 使用 `SERVICE_CIDR="10.87.0.0/16"`、`CLUSTER_CIDR="172.31.0.0/16"`，不能与客户既有路由冲突。

后续新的 shell 应按所在控制机重新设置所属集群的 `KUBECONFIG`。现有 Kubernetes 的证书、网络、节点与其它组件参数均以原集群配置为准，不能用另一套完整模板覆盖。`config.yml` 中每个键只保留一个定义，避免 YAML 后值覆盖前值。

### hosts：哪些主机是 Kubernetes 节点

以下是**本例 Kubernetes 角色段的最终配置片段**，不替代文件中已有的其它组与 `[all:vars]`。地址是 Ansible inventory 主机键；`k8s_nodename` 才是 Kubernetes Node 名。`longhorn_storage_nodes`、`longhorn_v2_nodes` 与 block_disks 的键要使用前者，Pod 的 `nodeSelector` 使用后者。

```ini
[etcd]
192.168.122.243

[kube_master]
192.168.122.243 k8s_nodename='master-01'
192.168.122.246 k8s_nodename='master-02'

[kube_node]
192.168.122.210 k8s_nodename='worker-01'
192.168.122.193 k8s_nodename='worker-02'
192.168.122.135 k8s_nodename='lh-v1-1'
192.168.122.40 k8s_nodename='lh-v1-2'
192.168.122.72 k8s_nodename='lh-v1-3'
```

V2 的角色段放在 **.146 的独立 hosts**，不能追加到上面的 V1 inventory：

```ini
[etcd]
192.168.47.146 k8s_nodename='lh-v2-1'
192.168.47.147 k8s_nodename='lh-v2-2'
192.168.47.148 k8s_nodename='lh-v2-3'

[kube_master]
192.168.47.146 k8s_nodename='lh-v2-1'
192.168.47.147 k8s_nodename='lh-v2-2'
192.168.47.148 k8s_nodename='lh-v2-3'

[kube_node]
192.168.47.146 k8s_nodename='lh-v2-1'
192.168.47.147 k8s_nodename='lh-v2-2'
192.168.47.148 k8s_nodename='lh-v2-3'

```

两份 hosts 均保留生成模板中的 `[all:vars]`。V2 设置 `CONTAINER_RUNTIME="containerd"`、`CLUSTER_NETWORK="calico"`、`PROXY_MODE="ipvs"` 和上述独立网段；`cluster_dir` 必须指向自身集群目录，不能指向 `k8s-dev`。

Longhorn 不需要 `[longhorn]` 专用组。候选主机先属于实际 Kubernetes 节点，再由 config 选择哪些提供 V1 或 V2 存储；未选中的 worker 可以是客户端，但挂载 V2 卷还必须满足 V2 客户端的内核及模块条件。不能将 Rocky 的旧内核客户端直接用于本例 V2 卷。

本例 V1 三台存储机由产品逐台加入已有 V1 集群。例如，只有在对应 Node 尚不存在且地址/名称未被其它对象使用时，才执行：

```bash
cd /usr/local/kubeauto
kubecli add-node k8s-dev 192.168.122.135 lh-v1-1
```

按表逐台完成其余两台，已有节点不重复添加。`add-node` 管理对应 inventory 与节点配置；不同 add-node 不并发写同一份 hosts。Ubuntu 使用本机兼容 Python，Rocky 使用已安装的 Python 3.12；产品会探测并选择相应 Ansible 执行环境，不把开发机 Python 路径写成所有节点的解释器。

### config.yml：本例存储声明

下列 V1、V2 片段分别合并到所属控制机的 `clusters/$cluster/config.yml`，保留现有 Kubernetes 与其它应用字段。Ceph 已退役，本例保留 `ceph_install: 'no'`；已有其它存储产品的客户先核实业务依赖，不能照抄这一退役状态。

V1 配置片段（.243）：

```yaml
ceph_install: 'no'
longhorn_install: 'yes'
longhorn_action: present
longhorn_version: 1.12.2
longhorn_namespace: longhorn-system
longhorn_image_prefix: registry.talkschool.cn:5000/brinnatt
longhorn_data_engines:
- v1
longhorn_allow_engine_coexistence: false
longhorn_storage_nodes:
- 192.168.122.135
- 192.168.122.40
- 192.168.122.72
longhorn_data_path: /data/longhorn
longhorn_min_disk_gib: 20
longhorn_v2_nodes: []
longhorn_block_disks: {}
longhorn_v2_cpu_mask: '0x1'
longhorn_v2_cpu_cores: 0
longhorn_v2_cpu_reservation_percentage: 25
longhorn_v2_memory_mib: 2048
longhorn_v2_hugepages: true
longhorn_v2_interrupt_mode: false
longhorn_v2_iobuf_large_pool_size: 1024
longhorn_v2_iobuf_small_pool_size: 8192
longhorn_v2_rebuild_bandwidth_limit: null
longhorn_default_replica_count: 3
longhorn_grpc_tls_required: true
longhorn_snapshot_controller: managed
longhorn_storage_classes:
- name: longhorn-v1
  data_engine: v1
  clone_mode: full-copy
  replicas: 3
  fs_type: ext4
  reclaim_policy: Retain
  default: false
  encrypted: false
  encryption_secret: ''
  recurring_jobs: []
longhorn_backup_target: ''
longhorn_backup_secret: ''
longhorn_recurring_jobs: []
longhorn_requests: []
```

V2 配置片段（.146，核心建立后启用 Longhorn）：

```yaml
ceph_install: 'no'
longhorn_install: 'yes'
longhorn_action: present
longhorn_version: 1.12.2
longhorn_namespace: longhorn-system
longhorn_image_prefix: registry.talkschool.cn:5000/brinnatt
longhorn_data_engines:
- v2
longhorn_allow_engine_coexistence: false
longhorn_storage_nodes: []
longhorn_data_path: /data/longhorn
longhorn_min_disk_gib: 20
longhorn_v2_nodes:
- 192.168.47.146
- 192.168.47.147
- 192.168.47.148
longhorn_block_disks:
  192.168.47.146:
  - name: data-1
    path: /dev/disk/by-id/scsi-36000c292b1dff02d87d8ecfff129b68f
    identity: 6000c292b1dff02d87d8ecfff129b68f
    disk_driver: aio
    storage_reserved: 0
  192.168.47.147:
  - name: data-1
    path: /dev/disk/by-id/scsi-36000c29477cd8bc575db9909d5e68523
    identity: 6000c29477cd8bc575db9909d5e68523
    disk_driver: aio
    storage_reserved: 0
  192.168.47.148:
  - name: data-1
    path: /dev/disk/by-id/scsi-36000c291151ae8bf1378c3493902d84e
    identity: 6000c291151ae8bf1378c3493902d84e
    disk_driver: aio
    storage_reserved: 0
longhorn_v2_cpu_mask: '0x1'
longhorn_v2_cpu_cores: 0
longhorn_v2_cpu_reservation_percentage: 25
longhorn_v2_memory_mib: 2048
longhorn_v2_hugepages: true
longhorn_v2_interrupt_mode: false
longhorn_v2_iobuf_large_pool_size: 1024
longhorn_v2_iobuf_small_pool_size: 8192
longhorn_v2_rebuild_bandwidth_limit: null
longhorn_default_replica_count: 3
longhorn_grpc_tls_required: true
longhorn_snapshot_controller: managed
longhorn_storage_classes:
- name: longhorn-v2
  data_engine: v2
  clone_mode: full-copy
  replicas: 3
  fs_type: ext4
  reclaim_policy: Retain
  default: false
  encrypted: false
  encryption_secret: ''
  recurring_jobs: []
- name: longhorn-v2-linked
  data_engine: v2
  clone_mode: linked-clone
  replicas: 3
  fs_type: ext4
  reclaim_policy: Retain
  default: false
  encrypted: false
  encryption_secret: ''
  recurring_jobs: []
longhorn_backup_target: ''
longhorn_backup_secret: ''
longhorn_recurring_jobs: []
longhorn_requests: []
K8S_VER: 1.36.6
CLUSTER_NAME: longhorn-v2-practice
REGISTRY_HOST_IP: 192.168.122.243
KUBE_RESERVED_ENABLED: 'no'
SYS_RESERVED_ENABLED: 'no'
```

`storage_reserved: 0` 是本例小数据量实践的配置，含义为不再为这块盘显式扣除固定字节数，不是允许写满盘。调度水位、快照增长和恢复空间仍要计算；生产根据容量模型设置预留，见[容量与卷扩容](operations-manual.md#容量与卷扩容)。

### 配置怎样关联、改动会影响什么

| 字段 | 本例意义与作用范围 | 调整前要判断的后果 |
| --- | --- | --- |
| `longhorn_install`／`longhorn_action` | 启用本分路，`present` 持续协调声明 | `no` 是跳过管理，不是卸载；卸载和退役使用各自明确入口 |
| `version`／`image_prefix` | 选固定 Chart 和匹配镜像清单；本例前缀指向 `.243` 的内网 registry | 镜像源改变须核对同一制品身份，不能只换 tag。已有实例不会因拉到任意镜像就自动兼容 |
| `data_engines`／`allow_engine_coexistence` | 每集群只选一种引擎，本例两处均禁止同集群共存 | 删除引擎声明不迁移卷。已有卷未退出前不能禁用其引擎 |
| `storage_nodes`／`data_path` | 三台 V1 节点及每台相同挂载目录 | 改目录不是移动数据；改 UUID、挂载点或归属会被拒绝 |
| `v2_nodes`／`block_disks` | 三台 V2 节点，每台单独声明一块盘 | 节点键、路径和 identity 必须属于同一主机；删声明不能替代盘退役 |
| `name`／`path`／`identity` | name 是该节点的盘配置名；path 寻址；identity 校验当前真实 SERIAL/WWN | 换盘即使保留同一路径也不是原盘；不能把新身份写进去就跳过退役与重建 |
| `disk_driver`／`storage_reserved` | AIO 访问方式；该盘显式容量预留，单位字节 | 不属于文件系统路径，也不是卷的副本数或 CPU 预留 |
| `storage_classes` | 用户创建 PVC 时选择的卷策略 | 影响使用该类创建的卷；修改类不能假设自动改变已有卷。不可变项需要新类与迁移 |
| `replicas`／`default_replica_count` | 类指定三副本；默认值用于未单独指定的相关路径 | 副本需要三个满足引擎、标签、容量与反亲和的节点，不能靠填 3 创造容量 |
| `fs_type`／`encrypted` | 本例文件系统为 ext4，未启用加密卷 | gRPC mTLS 不等于卷静态加密或副本数据加密。加密需独立密钥保护和恢复方案 |
| `reclaim_policy` | `Retain` 保留删除 PVC 后的后端数据 | 删除 Pod/PVC 不等于盘空间已释放，详见末尾回收路径 |
| `default: false` | 不改变集群默认 StorageClass，业务显式选类 | 漏填类名的 PVC 可能使用其它默认类，必须沿 PV 核对实际 provisioner |
| `clone_mode` | V2 普通类 full-copy；linked 类保留父子依赖 | linked 子卷不是独立备份，父卷与入口快照受删除保护 |
| `snapshot_controller` | `managed` 管理固定版本的 CSI 快照系统 | 已有外来快照系统不能自动接管，应按手册选择 external 并核对版本/模式 |
| `requests`／`recurring_jobs` | 本例默认空；显式请求执行快照、备份等任务 | 请求是不可变操作身份，同名异参应拒绝；不能把创建请求误当作周期计划 |
| `backup_target`／`backup_secret` | 默认不接对象库，后续单独声明 URL 与 Secret 引用 | 对象库需独立故障域、TLS、权限和恢复验证；凭据不写入 config |

表内省略共同前缀 `longhorn_` 的字段均仍使用配置块中的完整键名。

### V2 的 CPU、普通内存与大页预算

`cpu_mask: '0x1'` 表示允许 CPU ID 0 运行一个 reactor；`0x3` 表示 CPU ID 0、1 两个 reactor。`cpu_cores: 0` 使用固定 mask 模式，不是零 CPU，也不代表独占核。`reservation_percentage: 25` 按每台 Node 的 Allocatable CPU 计算 Instance Manager CPU 请求；本例 4 CPU、无测试池预留时得到 1 CPU，覆盖一个 reactor。生产若选择 `0x3`，25% 请求至少需要 8 个可分配 CPU，另外仍须为控制器、系统与业务留余量。1.12.2 的生产建议与更大资源模型见[官方最佳实践](https://longhorn.io/docs/1.12.2/best-practices/)；本例单 reactor 是复用小规格测试池的功能实践配置，不能据此下调生产 sizing。

V2 每台预留 **1024 个 2 MiB 页，共 2 GiB**，与 `memory_mib: 2048` 对应。大页不能再用于普通内存分配；kubelet 的 Allocatable 已扣除大页及预留，计算时不要重复扣除。产品还要求满足普通内存余量检查，但准入下限不是高负载容量保证。

本例在三台 Ubuntu 用 `/etc/sysctl.d/90-kubeauto-longhorn-v1366.conf` 持久声明 `vm.nr_hugepages = 1024`，在加入 kubelet 前申请并读回实际页数。生产优先按发行版在启动时预留，避免运行时碎片导致分配不足；写入目标值不等于成功获得页池。只读检查见[原运维手册的 V2 准入](operations-manual.md#v2-aio-的节点与裸盘准入)。

V2 独立集群的三台主机均为小规格测试机，本例复用原 GA 的 `KUBE_RESERVED_ENABLED: 'no'`、`SYS_RESERVED_ENABLED: 'no'`。这两个值在 V2 建群前设置，只作用于该独立集群；V1 保留其原资源配置。生产应按实际控制面、etcd、存储和业务负载配置系统预留，并配置足够资源，不能照搬关闭预留的测试条件。

## 安装与幂等

### 凭据和镜像前置

先核对主机存储服务。本例 Ubuntu `.146`、`.148` 初始运行 `multipathd.service` 与 `multipathd.socket`，但没有 multipath 映射；`.147` 未安装这两个单元。产品会拒绝运行中的 multipath 服务，以避免其错误接管 Longhorn 设备。不要因系统盘使用 LVM 就认定在使用 multipath，二者应分别核对。

主机管理员先只读检查服务、`multipathd show maps json`（仅服务正在运行时）、`lsblk` 和现有 SAN/iSCSI 使用情况。有映射、消费者或用途不明就停止，不按本例停服务。确认这两台为已授权的独立测试节点、无 multipath 消费者后，本次夹具记录原状态，按 **socket → service** 顺序停止服务，保留原配置与开机启用状态；节点维护重启后再次核对无映射并停止，不将重启后的活跃状态误当作产品缺陷。

生产须由主机管理员确定持久化策略，并按官方要求排除 Longhorn 设备或在确认完全不用 multipath 后停用对应服务。本产品当前入口仍要求服务不活跃，不能以配置了排除规则为由跳过检查；需要共存的 SAN 主机不直接套用本例。只执行一次 stop 不保证重启后仍停止，维护前后都须复验。此条件与 [原手册的主机依赖边界](operations-manual.md#客户端依赖与数据目录)一并确认。

镜像缓存已准备时，直接复用，不重复下载。本例 registry 地址为 `registry.talkschool.cn:5000`，解析到 `.243`；应从所有节点验证其可达。新客户需要准备镜像时，产品入口为 `kubecli download -E longhorn`，不能用旧版本的镜像替代本例 pin。Manager 与 Instance Manager 使用该版本已交付的 `v1.12.2-kubeauto.1` 修订，其它镜像按产品清单选取，不自行改回上游同名 tag。

管理员在初装前提供 `longhorn-grpc-tls`，包含 `ca.crt`、`tls.crt`、`tls.key`。证书 CN `longhorn-backend`，支持 serverAuth/clientAuth；SAN 覆盖 `longhorn-backend`、`longhorn-frontend`、`longhorn-engine-manager`、`longhorn-replica-manager`、`longhorn-csi` 的短名、`.longhorn-system`、`.longhorn-system.svc` 名称，以及 `127.0.0.1`。CA 私钥保留在组织 PKI；本例短期专用测试 CA 不用于客户生产。

在控制机准备由 PKI 安全交付的三个文件，目录 `/var/lib/kubeauto/longhorn/credentials` 权限 0700，文件 0600。核对有效期、链和密钥匹配后，执行下面的**首次创建**；同名 namespace 或 Secret 已存在就停止核对归属，不能自动覆盖或补标签接管：

```bash
export KUBECONFIG="/usr/local/kubeauto/clusters/$cluster/kubectl.kubeconfig"
credential_dir=/var/lib/kubeauto/longhorn/credentials
for name in ca.crt tls.crt tls.key; do test -s "$credential_dir/$name" || exit 1; done
openssl verify -CAfile "$credential_dir/ca.crt" "$credential_dir/tls.crt"
openssl x509 -in "$credential_dir/tls.crt" -noout -dates -ext subjectAltName
kubectl create namespace longhorn-system
kubectl label namespace longhorn-system app.kubernetes.io/managed-by=kubeauto kubeauto.io/component=longhorn
kubectl -n longhorn-system create secret generic longhorn-grpc-tls --type=kubernetes.io/tls \
  --from-file="ca.crt=$credential_dir/ca.crt" \
  --from-file="tls.crt=$credential_dir/tls.crt" \
  --from-file="tls.key=$credential_dir/tls.key"
```

不要输出 Secret 的 data。产品前置还会检查双向 TLS 握手、用途、SAN、密钥与剩余有效期；文件存在或 Secret 创建成功本身不能替代该检查。mTLS 保护的是管理 gRPC，不能把它描述成完整业务链路加密。

### 通过产品入口安装

分别确认 V1 七个节点、V2 三个节点均为目标版本且 Ready、挂载/裸盘/资源预算合格后，在控制机执行：

```bash
cd /usr/local/kubeauto
export KUBECONFIG="/usr/local/kubeauto/clusters/$cluster/kubectl.kubeconfig"
kubecli setup "$cluster" 09
kubectl -n longhorn-system get pods -o wide
kubectl -n longhorn-system get nodes.longhorn.io
kubectl get storageclass -o wide
kubectl get volumesnapshotclass longhorn-snapshot -o yaml
```

成功须同时具备：产品命令零失败退出；预期控制器与 CSI 就绪；V1 集群仅三个指定文件系统盘节点可供存储，并有 longhorn-v1 类；V2 集群仅三个指定裸盘节点可供存储，并有 longhorn-v2 和 longhorn-v2-linked 类；所属类 driver 均为 `driver.longhorn.io`，引擎/副本/回收策略与声明一致；快照类 `parameters.type: snap`、`deletionPolicy: Retain`。仅 Pod Running 不证明卷可写，下一节还要验证真实数据。

产品命令超时或失败就停在该出口，保留命令输出、Pod 事件与原生对象状态，按[异常判断](#异常判断与恢复出口)分类。不要反复重装、重建镜像或清空数据盘。健康后再次执行同一 `setup 09` 应保持 namespace、Secret、CRD、StorageClass、Longhorn Node、业务卷身份和无配置变化时的 Helm revision；已有业务确认数据也应保持。

## 业务卷从创建到跨节点重新挂载

### 两种引擎各创建一个独立卷

两种引擎的业务清单分别保存在自己的控制机。每份清单只含本集群的 namespace、PVC 与 Pod；示例客户端使用已有镜像，正式业务替换为自己的应用与一致性校验。`lh-target` 已存在且归属不明时先停止核对。

**V1：保存为 `longhorn-business-v1.yml`，在 .243 提交：**

```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: lh-target
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: rwo-v1
  namespace: lh-target
spec:
  accessModes:
  - ReadWriteOnce
  storageClassName: longhorn-v1
  resources:
    requests:
      storage: 2Gi
---
apiVersion: v1
kind: Pod
metadata:
  name: rwo-v1
  namespace: lh-target
spec:
  nodeSelector:
    kubernetes.io/hostname: lh-v1-1
  containers:
  - name: client
    image: registry.talkschool.cn:5000/brinnatt/redis-documentation-client:3.11.17-redis6.4.0-cli8.10.2
    command:
    - python3
    - -c
    - import time; time.sleep(86400)
    volumeMounts:
    - name: data
      mountPath: /data
  volumes:
  - name: data
    persistentVolumeClaim:
      claimName: rwo-v1
```

**V2：保存为 `longhorn-business-v2.yml`，在 .146 提交：**

```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: lh-target
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: rwo-v2
  namespace: lh-target
spec:
  accessModes:
  - ReadWriteOnce
  storageClassName: longhorn-v2
  resources:
    requests:
      storage: 2Gi
---
apiVersion: v1
kind: Pod
metadata:
  name: rwo-v2
  namespace: lh-target
spec:
  nodeSelector:
    kubernetes.io/hostname: lh-v2-1
  containers:
  - name: client
    image: registry.talkschool.cn:5000/brinnatt/redis-documentation-client:3.11.17-redis6.4.0-cli8.10.2
    command:
    - python3
    - -c
    - import time; time.sleep(86400)
    volumeMounts:
    - name: data
      mountPath: /data
  volumes:
  - name: data
    persistentVolumeClaim:
      claimName: rwo-v2
```

```bash
kubectl apply --dry-run=server -f "longhorn-business-$engine.yml"
kubectl apply -f "longhorn-business-$engine.yml"
kubectl -n lh-target wait --for=condition=Ready "pod/rwo-$engine" --timeout=900s
kubectl -n lh-target get pvc,pod -o wide
```

各自 PVC 应 Bound，Pod Ready，业务 Pod 位于指定池。PVC 绑定后沿 `PVC.spec.volumeName → PV.spec.csi.volumeHandle → Longhorn Volume` 核对，不能把 PVC 名直接当作 Longhorn 卷名。下面及后续 V2 专用清单在 **.146** 执行，先设置 `cluster=longhorn-v2-practice`、`engine=v2` 与其 KUBECONFIG；V1 对应命令在 .243 执行：

```bash
pv=$(kubectl -n lh-target get pvc rwo-v2 -o jsonpath='{.spec.volumeName}')
test -n "$pv" || exit 1
volume=$(kubectl get pv "$pv" -o jsonpath='{.spec.csi.volumeHandle}')
test -n "$volume" || exit 1
kubectl get pv "$pv" -o yaml
kubectl -n longhorn-system get volumes.longhorn.io "$volume" -o yaml
kubectl -n longhorn-system get engines.longhorn.io,replicas.longhorn.io -l "longhornvolume=$volume" -o yaml
```

要求 PV driver 正确、claimRef UID 对应原 PVC、卷引擎为 V2、robustness 为 healthy、三个运行副本分别在 `lh-v2-1/2/3`，引擎的三个副本模式为 RW。标签选择无输出时按 `spec.volumeName` 进一步核对原生对象，不能把空列表解释为通过。

### 写入、确认与重新挂载

以下在每个 Pod 写一个专用验证文件并 fsync，同时对目录 fsync，保存返回摘要。它只证明该文件的确认字节，不是数据库事务备份：

```bash
pod="rwo-$engine"
kubectl -n lh-target exec "$pod" -- python3 -c '
import hashlib,os
data=b"longhorn-business-confirmed\n"*65536
with open("/data/customer-confirmed.bin","wb",buffering=0) as f:
    assert f.write(data)==len(data)
    os.fsync(f.fileno())
d=os.open("/data",os.O_RDONLY)
os.fsync(d)
os.close(d)
print(len(data),hashlib.sha256(data).hexdigest())'
```

跨节点重新挂载前，记录 PVC/PV/卷 UID 与文件摘要，停止原应用写入。本例在所属控制机保存原 Pod，生成同一 PVC 的新消费者；V1 从 `lh-v1-1` 移至 `lh-v1-2`，V2 从 `lh-v2-1` 移至 `lh-v2-2`：

```bash
kubectl -n lh-target get pod "rwo-$engine" -o json > "rwo-$engine-before.json"
python3 - "$engine" <<'PYCODE'
import json,sys
engine=sys.argv[1]
assert engine in ('v1','v2')
old=json.load(open('rwo-'+engine+'-before.json'))
assert old['metadata']['name']=='rwo-'+engine
spec=old['spec']
spec.pop('nodeName',None)
spec['nodeSelector']={'kubernetes.io/hostname':'lh-'+engine+'-2'}
obj={'apiVersion':'v1','kind':'Pod',
     'metadata':{'name':'remount-'+engine,'namespace':'lh-target'},'spec':spec}
with open('remount-'+engine+'.json','w') as f:json.dump(obj,f)
PYCODE
kubectl create --dry-run=server -f "remount-$engine.json"
kubectl -n lh-target delete pod "rwo-$engine" --wait=true --timeout=600s
kubectl create -f "remount-$engine.json"
kubectl -n lh-target wait --for=condition=Ready "pod/remount-$engine" --timeout=900s
```

这一步只替换本例单 Pod 消费者，保留原 PVC。Deployment、StatefulSet 等控制器管理的正式业务应通过其声明与调度策略迁移，不能直接复制受控 Pod 来制造第二个写者。

新 Pod 最长等待 900 秒 Ready，再只读校验：

```bash
pod="remount-$engine"
kubectl -n lh-target exec "$pod" -- python3 -c '
import hashlib
data=open("/data/customer-confirmed.bin","rb").read()
assert data==b"longhorn-business-confirmed\n"*65536
print(len(data),hashlib.sha256(data).hexdigest())'
```

要求与原摘要相同、PVC/PV/卷身份保持，三个副本恢复健康。RWO 表示单节点读写，不应同时在两个节点启动写者；遇到 Multi-Attach 要先确认旧挂载/旧节点状态，不能强制剥离仍在写入的卷。

### RWX：两台客户端共同读写

本例使用 `rwx-v1`、`rwx-v2`，分别选择同引擎类，`accessModes: [ReadWriteMany]`、2 GiB；每卷创建两个 Pod，分别在其池的第 1、2 台节点。可复用上面的清单结构，明确修改 claimName、类、访问模式和 Pod 名；V2 客户端仍限定 Ubuntu 池。

下面在当前集群创建两个 RWX 客户端；先确认同名对象不存在且 namespace 属于本例。文件名与对象名均带当前引擎：

```bash
cat > "longhorn-rwx-$engine.yml" <<YAML
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: rwx-$engine
  namespace: lh-target
spec:
  accessModes: [ReadWriteMany]
  storageClassName: longhorn-$engine
  resources:
    requests:
      storage: 2Gi
---
apiVersion: v1
kind: Pod
metadata:
  name: rwx-a-$engine
  namespace: lh-target
spec:
  nodeSelector:
    kubernetes.io/hostname: lh-$engine-1
  containers:
    - name: client
      image: registry.talkschool.cn:5000/brinnatt/redis-documentation-client:3.11.17-redis6.4.0-cli8.10.2
      command: [python3, -c, 'import time; time.sleep(86400)']
      volumeMounts:
        - {name: data, mountPath: /data}
  volumes:
    - name: data
      persistentVolumeClaim: {claimName: rwx-$engine}
---
apiVersion: v1
kind: Pod
metadata:
  name: rwx-b-$engine
  namespace: lh-target
spec:
  nodeSelector:
    kubernetes.io/hostname: lh-$engine-2
  containers:
    - name: client
      image: registry.talkschool.cn:5000/brinnatt/redis-documentation-client:3.11.17-redis6.4.0-cli8.10.2
      command: [python3, -c, 'import time; time.sleep(86400)']
      volumeMounts:
        - {name: data, mountPath: /data}
  volumes:
    - name: data
      persistentVolumeClaim: {claimName: rwx-$engine}
YAML
kubectl apply --dry-run=server -f "longhorn-rwx-$engine.yml"
kubectl apply -f "longhorn-rwx-$engine.yml"
kubectl -n lh-target wait --for=condition=Ready "pod/rwx-a-$engine" "pod/rwx-b-$engine" --timeout=900s
kubectl -n lh-target exec "rwx-a-$engine" -- python3 -c 'import os; f=open("/data/a.bin","wb",buffering=0); f.write(b"from-a"); os.fsync(f.fileno()); f.close()'
kubectl -n lh-target exec "rwx-b-$engine" -- python3 -c 'assert open("/data/a.bin","rb").read()==b"from-a"; print("A_TO_B_PASS")'
kubectl -n lh-target exec "rwx-b-$engine" -- python3 -c 'import os; f=open("/data/b.bin","wb",buffering=0); f.write(b"from-b"); os.fsync(f.fileno()); f.close()'
kubectl -n lh-target exec "rwx-a-$engine" -- python3 -c 'assert open("/data/b.bin","rb").read()==b"from-b"; print("B_TO_A_PASS")'
```

两个 Pod Ready 后，由 A 写 `a.bin` 并 fsync、B 读回；再由 B 写 `b.bin` 并 fsync、A 读回。还需检查对应 share-manager 为 running、endpoint 为 `nfs://...`，并核对底层卷三副本健康。跨节点互见与数据摘要才是共享能力的判断依据；只看到 PVC Bound 不能证明 NFS 客户端依赖、网络和访问权限正确。应用应自行协调同文件并发写入，RWX 不替代数据库锁或分布式锁。

## 在线扩容与快照恢复

### 将原 RWO 卷从 2 GiB 扩至 4 GiB

在已保存确认数据、三副本健康且磁盘有快照与重建余量时，仅修改所属集群原 PVC 的请求为 `4Gi`。保持同一 PVC，不删除重建；不能缩回 2 GiB 来回退。先预检，再提交同一补丁：

```bash
kubectl -n lh-target patch pvc "rwo-$engine" --type=merge \
  -p '{"spec":{"resources":{"requests":{"storage":"4Gi"}}}}' --dry-run=server
kubectl -n lh-target patch pvc "rwo-$engine" --type=merge \
  -p '{"spec":{"resources":{"requests":{"storage":"4Gi"}}}}'
```

同步保存正式业务声明中的 PVC 容量。上文已经把消费者换为 `remount-$engine`，不要重新 apply 包含旧 `rwo-$engine` Pod 的整份初始清单，否则会重新创建旧消费者。业务 Pod 保持运行，最多等待 600 秒，再检查：

```bash
kubectl -n lh-target get pvc "rwo-$engine"
kubectl -n lh-target exec "remount-$engine" -- df -B1 /data
```

要求 PVC status capacity 为 4 GiB、后端卷容量同步增长、文件系统总容量超过旧 2 GiB 边界，本例要求超过 3 GiB，原文件摘要保持。文件系统元数据会占用空间，`df` 不必等于 4,294,967,296 字节；不能仅以 PVC spec 已变为 4Gi 判定扩容完成。

### 用快照前后不同字节证明恢复点

先让业务 flush 或进入明确的一致性窗口。普通文件可写 `point.bin` 为“before”并 fsync，再创建 CSI 快照。以下为 V2 清单，保存为 `longhorn-point-v2.yml`；V1 使用新快照名 `point-v1` 与源 PVC `rwo-v1`：

```yaml
apiVersion: snapshot.storage.k8s.io/v1
kind: VolumeSnapshot
metadata:
  name: point-v2
  namespace: lh-target
spec:
  volumeSnapshotClassName: longhorn-snapshot
  source:
    persistentVolumeClaimName: rwo-v2
```

```bash
kubectl apply --dry-run=server -f longhorn-point-v2.yml
kubectl apply -f longhorn-point-v2.yml
kubectl -n lh-target wait --for=jsonpath='{.status.readyToUse}'=true volumesnapshot/point-v2 --timeout=600s
kubectl -n lh-target get volumesnapshot point-v2 -o yaml
```

ready 后才将源卷 `point.bin` 写为“after”并 fsync。然后创建 `snapshot-restore-v2`，选择 `longhorn-v2`、4 GiB、数据源为该快照：

```yaml
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: snapshot-restore-v2
  namespace: lh-target
spec:
  accessModes: [ReadWriteOnce]
  storageClassName: longhorn-v2
  resources:
    requests:
      storage: 4Gi
  dataSource:
    apiGroup: snapshot.storage.k8s.io
    kind: VolumeSnapshot
    name: point-v2
```

用新的同池 Pod 挂载恢复 PVC。恢复卷须为独立 PVC/PV/原生卷，读到原确认文件及“before”；源卷仍读到“after”。两者三副本健康后，才证明这条恢复路径闭合。恢复不覆盖源卷，恢复目标未通过业务核验前不能切换流量。单卷文件时间边界也不能外推成多卷数据库的事务一致性。

```mermaid
sequenceDiagram
    participant A as 源业务卷
    participant S as 快照或备份恢复点
    participant B as 新恢复卷
    A->>A: 写 before 并 fsync
    A->>S: 创建并等待就绪或完成
    A->>A: 写 after 并 fsync
    S->>B: 创建新 PVC 并恢复
    B->>B: 应读到 before
    A->>A: 应仍读到 after
```

## V2 linked clone

本节仅在 .146 的 `longhorn-v2-practice` 执行，使用该集群 kubeconfig；V1 集群没有 linked 类。

`longhorn-v2-linked` 用于快速派生与源卷保留依赖的工作副本；要独立保存的数据使用 full-copy 或外部备份。源为已扩至 4 GiB 的 `rwo-v2`，创建如下子 PVC，并用新的 V2 Pod 挂载：

```yaml
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: linked-v2
  namespace: lh-target
spec:
  accessModes: [ReadWriteOnce]
  storageClassName: longhorn-v2-linked
  resources:
    requests:
      storage: 4Gi
  dataSource:
    kind: PersistentVolumeClaim
    name: rwo-v2
```

核对子卷初始确认数据与源一致，再只改子卷中的专用文件，源卷摘要必须保持。控制面还需核对 cloneStatus 的源卷/入口快照，以及三个子副本与三个父副本的真实对应关系；仅创建速度快不能证明是 linked clone。

父卷和入口快照在子卷依赖期间受删除保护。生产不得尝试真实删除来“测试保护”，可读依赖状态；本轮使用服务端 dry-run 验证拒绝且原对象无 deletionTimestamp。取消子卷时先停止消费者，再依 Retain 路径删除子 PVC/PV/原生子卷，确认依赖退出后才处理父卷或入口快照。嵌套工作副本及更完整维护契约见[linked clone 手册](operations-manual.md#v2-linked-clone-与嵌套工作副本)。

## 全量增量备份与新卷恢复

### 独立对象库与凭据

每个集群使用自己的独立 MinIO 测试服务：V1 endpoint 为 `https://192.168.122.243:23521`，V2 为 `https://192.168.47.146:23521`，两处 bucket 均为 `lh-target-backup-20261201a`，对象并不共享；其数据不位于 Longhorn 或已退役的 Ceph 上。它是便于验证的独立服务边界，与各自 Kubernetes 控制机仍共享机器，不能作为生产异地灾备设计。客户应选择自己的独立对象库、受控凭据、CA、容量和保留策略。

本例 Secret 名 `lh-target-backup`，放在 `longhorn-system`，包含 `AWS_ACCESS_KEY_ID`、`AWS_SECRET_ACCESS_KEY`、`AWS_ENDPOINTS`、`AWS_CERT`、`VIRTUAL_HOSTED_STYLE`。凭据来自对象库管理员的受限文件，不进入 Git、命令行参数或日志。`AWS_CERT` 是对象库服务端 CA，不能用不相关的 gRPC CA 替代；证书 SAN 要匹配实际 endpoint，禁止关闭 TLS 验证。

创建 Secret 前按[配置独立备份目标](operations-manual.md#配置独立备份目标)生成专用 CA 副本：只去除 PEM 首尾空白，保留内部换行；凭据字段也不得含首尾空白。未经处理的 PEM 常带末尾换行，会被备份目标 webhook 拒绝。沿该手册创建 Secret 时，本例名称使用 `lh-target-backup`，`backup.env` 的 endpoint 使用所在集群上表地址，并加入 `VIRTUAL_HOSTED_STYLE=false`；这表示以路径形式访问 bucket，须与对象库配置匹配。

对象库可达、TLS 和 bucket 权限均核对后，把下面片段合并到 config，经原入口收敛：

```yaml
longhorn_backup_target: s3://lh-target-backup-20261201a@us-east-1/
longhorn_backup_secret: lh-target-backup
```

```bash
cd /usr/local/kubeauto
kubecli setup "$cluster" 09
kubectl -n longhorn-system get backuptargets.longhorn.io default -o yaml
```

要求 backuptarget available、URL 与 Secret 引用正确且无错误。服务不可达、证书/权限错误时先恢复对象库或凭据，不删除本地副本、不把失败备份当作恢复点。

### 通过 config 发起全量与增量

本节 V2 示例均在 .146 的 V2 kubeconfig 下执行；V1 在 .243 使用自身 config、Secret、endpoint 与原生卷。先沿原 PVC/PV 找到源原生卷名：

```bash
pv=$(kubectl -n lh-target get pvc rwo-v2 -o jsonpath='{.spec.volumeName}')
test -n "$pv" || exit 1
volume=$(kubectl get pv "$pv" -o jsonpath='{.spec.csi.volumeHandle}')
test -n "$volume" || exit 1
printf '%s\n' "$volume"
```

在应用一致性点写入并确认备份前数据，把下面**请求模板**中的 `VOLUME_FROM_PV` 替换为刚核对的完整卷名，然后合并为 config 的 `longhorn_requests`。不能把字面占位符直接提交：

```yaml
longhorn_requests:
  - kind: snapshot
    name: lhp-snap-v2-full
    volume: VOLUME_FROM_PV
  - kind: backup
    name: lhp-backup-v2-full
    snapshot: lhp-snap-v2-full
    mode: full
```

运行 `kubecli setup "$cluster" 09`，核对 Backup 状态 `Completed`、progress 100、无 error、源卷与快照身份正确；服务端 accepted 不代表备份完成。完成后保存不可变请求身份，将 `longhorn_requests` 恢复为空列表。后续专用文件内容变化并 fsync 后，用新名称 `lhp-snap-v2-incremental`、`lhp-backup-v2-incremental` 和 `mode: incremental` 发起第二次请求。V1 同理，名称中的 `v2` 改为 `v1`，volume 来自 `rwo-v1` 的 PV。

“增量”描述上传和复用块的方式，不保证耗时一定比全量短。卷大小、变化块分布、扫描/比较、对象库访问、压缩及共享资源负载都会影响时间；逻辑卷大小或完整块映射也不等于本次重新上传了全部数据。本轮通过对象库元数据的 `IsIncremental`、新上传/重上传字节及每个引用对象的可读性核对两种模式，而不是只凭日志名称或目录大小。

### 从每个备份创建独立恢复卷

备份完成后，再改源卷同一验证文件为“备份后”并确认。恢复使用预置 VolumeSnapshotContent，把 `bak://原生卷名/备份名` 导入 CSI，然后由新 PVC 恢复。下面是 **V2 全量备份的模板**，将 `VOLUME_FROM_PV` 替换为前述真实卷名；源 namespace、快照名、content 名需保持一致：

```yaml
apiVersion: snapshot.storage.k8s.io/v1
kind: VolumeSnapshot
metadata:
  name: backup-point-v2-full
  namespace: lh-target
spec:
  volumeSnapshotClassName: longhorn-snapshot
  source:
    volumeSnapshotContentName: lhp-backup-content-v2-full
---
apiVersion: snapshot.storage.k8s.io/v1
kind: VolumeSnapshotContent
metadata:
  name: lhp-backup-content-v2-full
spec:
  driver: driver.longhorn.io
  deletionPolicy: Retain
  volumeSnapshotClassName: longhorn-snapshot
  volumeSnapshotRef:
    name: backup-point-v2-full
    namespace: lh-target
  source:
    snapshotHandle: bak://VOLUME_FROM_PV/lhp-backup-v2-full
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: backup-restore-v2-full
  namespace: lh-target
spec:
  accessModes: [ReadWriteOnce]
  storageClassName: longhorn-v2
  resources:
    requests:
      storage: 4Gi
  dataSource:
    apiGroup: snapshot.storage.k8s.io
    kind: VolumeSnapshot
    name: backup-point-v2-full
```

用批准的业务发布入口提交，先等待 snapshot readyToUse，最多 600 秒；再由新的 V2 Pod 挂载新 PVC，最多等待 900 秒 Ready 和恢复完成。实际自动化还绑定快照 UID，避免同名对象替换。依次验证 V1/V2 的全量、增量四个恢复点：原确认文件一致，恢复卷读到各自“备份前”版本，源卷仍读到“备份后”版本，恢复卷身份独立、三副本健康。

任何一个恢复点失败都不能切换业务；保留源卷、备份和目标错误状态，先查 handle、引擎、容量、凭据、引用块与调度。对象存在、Completed 或某个恢复卷 Ready 都不能单独代替字节校验。本轮不销毁全部源副本、不执行全站 DR；这不会重置原已接受的灾备证据。完整生产计划、保留与恢复路线见[备份与恢复手册](operations-manual.md#备份与恢复)。

## 节点正常维护

一次只维护一个故障域，先确认所有卷 healthy、三个 RW 副本、当前没有重建/驱逐/快照删除或 purge，备份与业务恢复点有效。**Longhorn 1.12.2 官方特别提示避免在 V2 快照删除/purge 期间重启 Instance Manager 或节点**，本例也按这一边界串行执行。

本例维护各池第 3 台 `lh-v1-3`、`lh-v2-3`，它们有副本、没有本例业务 Pod。以 V2 为例，控制机执行正常驱逐，最长 1800 秒；失败就停，不使用 force 或禁用 eviction 绕过 PDB：

```bash
export KUBECONFIG="/usr/local/kubeauto/clusters/$cluster/kubectl.kubeconfig"
kubectl drain lh-v2-3 --ignore-daemonsets --delete-emptydir-data --timeout=1800s
```

`--delete-emptydir-data` 会丢弃节点上被驱逐 Pod 的 emptyDir 数据，生产先核实应用允许。确认驱逐完成、该节点没有仍附着的卷后，由主机管理员执行批准重启。不得在 drain 未完成或附着状态不明时继续重启。

主机回来后核对同一 machine-id、新 boot-id、同一 Kubernetes Node UID、Ready；V1 复验相同 UUID 的持久挂载，V2 复验完整大页、模块和原裸盘身份。随后控制机执行：

```bash
kubectl wait --for=condition=Ready node/lh-v2-3 --timeout=600s
kubectl uncordon lh-v2-3
kubectl get node lh-v2-3
```

等待所有相关卷恢复三个健康 RW 副本，再核对业务确认数据，才结束这一台的维护。下一台必须等这一台恢复；节点 Ready 本身不证明存储副本恢复。超时保留该节点 cordon，停止后续维护，诊断原盘、挂载、大页、资源与副本状态。完整维护路径见[计划重启和滚动维护](operations-manual.md#计划重启和滚动维护)。

## 异常判断与恢复出口

| 观察到的现象 | 先查什么 | 停止与恢复边界 |
| --- | --- | --- |
| by-id 不存在或 identity 不匹配 | 资产表、虚拟机持久 serial、udev、实际解析目标 | 不改成 sdX/by-path 绕过；由盘主恢复原身份或走换盘流程 |
| V1 目录落到根盘或 UUID 变化 | findmnt、fstab、文件系统 UUID、挂载保护 | 保持业务停写，恢复原盘原挂载；不在新空目录启动副本 |
| V2 资源前置拒绝 | Node Allocatable、mask、请求百分比、大页实际页数、内核及模块 | 按资源预算修环境；不降低检查或重建镜像 |
| Pod Pending | describe Pod 事件、池选择、CPU/内存/大页、PVC 绑定 | 修正调度前提，不把未调度解释为卷损坏；保留原 PVC |
| 镜像拉取失败 | 精确 image:tag、缓存 manifest、节点 DNS/网络与认证 | 复用已发布制品；链路/认证故障不是重新构建理由 |
| RWX 挂载或交叉读失败 | NFS 依赖、share-manager endpoint、网络、权限 | 先恢复共享入口；不格式化底层卷 |
| 单副本 degraded | 原生卷、engine replicaModeMap、失败副本/节点、重建余量 | 保持其它健康副本，不做第二个故障操作；恢复三副本后复验业务字节 |
| 快照/备份失败 | 当前错误、依赖、源卷健康、对象库 TLS/权限/引用块 | 保留原卷与已接受恢复点；失败目标不接业务 |
| linked 父卷删除被拒绝 | cloneStatus、入口快照与子卷依赖 | 属于保护行为；先按顺序退出子卷，不强删 finalizer |
| 重启后 Ready 但卷不 healthy | 持久挂载/大页、盘身份、IM 状态、资源及副本重建 | 不继续下一台维护，先恢复同一盘与三副本 |

在控制机保存相关 namespace 的事件、Pod 状态，以及目标 Volume/Engine/Replica/Snapshot/Backup 的 YAML；故障前后分别记录 UID 和时间。诊断包应排除 Secret 内容、私钥和凭据。先区分产品行为、测试断言及环境条件，只有在所属产品入口证明缺陷后，才界定修复与受影响补测。

## 回收验证卷与进入生产

本例三个类均为 Retain。删除业务时，先停止写者、确认备份与保留策略，然后按 **Pod → CSI Snapshot/Content → 子卷 → PVC → PV → 原生卷及其快照** 的依赖关系逐个核对；实际删除顺序还须遵守 linked 依赖和快照保留策略。PVC 删除后 PV 可能 Released，原生卷仍在，不等于空间已释放。

删除原生卷属于不可逆数据删除，必须从 PVC/PV 保存的 volumeHandle、UID 与资产授权确认目标，确保无 Pod、PV、linked 子卷或其它消费者。使用运维手册的[下线与保留](operations-manual.md#下线与保留)流程；不使用按 namespace 批量清全部卷、强删 finalizer、擦裸盘或清空挂载点来“收尾”。只删除快照且它仍直接作为 volume-head 的父层时，可能等待卷生命周期继续处理，不据此直接认定泄漏。

临时备份服务须在所有要求保留的恢复点迁出或明确批准销毁后再回收；先清本次备份对象、解除本次 backup target/Secret 引用，再删除本次服务与已确认归属的目录。正式客户备份库不属于这种临时回收范围。

最后在每个控制机通过各自的 `kubecli setup "$cluster" 09` 做健康收敛，确认无临时 cordon、故障规则、临时请求和测试卷残留；保留 Kubernetes、健康 Longhorn 安装、正式配置及镜像缓存。生产接入前将小规格实验室资源、对象库和故障域替换为客户批准设计，配置变更仍经产品入口与应用数据复验，不把本例机器资源当成统一生产推荐。

## 实践结果与依据

本轮 8 组实践已在 V1 与 V2 组合闭合。原 Longhorn 54 项 GA 保留其原运行版本、输入与身份；本例补充 Kubernetes v1.36.6 的代表路径实践，不改签历史记录，也不声称重新跑过原 54 项。

下表列出本例 V1 与 V2 的实际结果；两池分别执行，不能互相代签。

| 实践 | 本例观察结果 | 客户如何理解 |
| --- | --- | --- |
| 安装与重复执行 | 第二次产品收敛保持对象 UID、Helm revision 和确认数据 | 配置未变时不应反复重建安装或业务卷 |
| RWO 与 RWX | RWO 从 lh-v1-1 重挂到 lh-v1-2 后原卷与数据保持；RWX 两客户端交叉读写通过 | 显式选择同池节点，并验证实际字节，不能只看 PVC Bound |
| 在线扩容与快照 | 原卷从 2 GiB 扩至 4 GiB，文件系统总容量为 4,152,066,048 字节；新恢复卷保留 before，源卷保留 after | 文件系统容量不等于卷标称字节数；恢复点有明确时间边界 |
| 单远端副本故障 | 恢复三个健康副本后，198 条确认写记录、12,976,128 字节逐条校验一致 | 结果成立于单副本故障边界，不外推成同时多盘故障或零中断承诺 |
| 节点正常维护 | lh-v1-3 drain、重启、恢复后，1,018 条确认写记录、66,715,648 字节校验一致，磁盘 UUID 保持 | Node Ready 后还需等副本恢复并核对原盘与业务数据 |
| 全量备份与新卷恢复 | `IsIncremental=false`；新上传 1,600,888 字节、重上传 198,446 字节；125 个去重后的引用对象逐一可读且有大小与摘要，新卷数据点正确 | 传输字节为备份压缩流口径，不能当作逻辑卷大小 |
| 增量备份与新卷恢复 | `IsIncremental=true`；新上传 72,812 字节、重上传 0 字节；127 个去重后的引用对象逐一可读且有大小与摘要，新卷数据点正确 | 完整恢复引用包含旧块复用，本次只上传变化所需的块 |
| V2 安装与重复执行 | 三台 Ubuntu 均为 v1.36.6 Ready；第二次 setup 09 保持对象 UID、Helm revision 与确认数据；V2 使用 by-id SCSI 裸盘、AIO、2 GiB 大页和单 reactor | 先完成节点资源、盘身份和 multipath 前置，再判断安装幂等；不能以 Pod Running 单独代替卷验证 |
| V2 RWO 与 RWX | RWO 从 lh-v2-1 重挂到 lh-v2-2 后卷身份和确认数据保持；两个 RWX 客户端交叉读写及 share-manager NFS 通过 | RWO 仍需单写者；RWX 仍需应用级并发协调 |
| V2 扩容与 CSI 快照 | 2 GiB 扩至 4 GiB，文件系统总容量 **4,152,066,048** 字节；恢复卷读到快照前数据，源卷保留快照后数据 | 恢复卷独立，容量和时间点需分别核对 |
| V2 linked clone | 三对子副本父子关系、写隔离和 cloneStatus 通过；父卷及入口快照删除保护拒绝 dry-run | linked clone 依赖父卷，不替代独立备份 |
| V2 单远端副本故障 | 189 条确认写、12,386,304 字节逐条校验；零错误/重试，恢复三个健康副本 | 结论限定为单远端副本故障 |
| V2 节点维护 | lh-v2-3 drain、重启、恢复后，1,046 条确认写、68,550,656 字节一致；machine-id、Node UID、by-id 盘身份和 1024 个大页保持 | 节点 Ready 后仍要等副本恢复；维护租约续验复用了同一次重启 |
| V2 全量与增量备份恢复 | 全量 `IsIncremental=false`，新上传 892,836 字节；增量 `IsIncremental=true`，新上传 97,762 字节。两者均分别恢复到独立新卷；对象元数据、每个引用对象和恢复字节均核对，限定清理通过 | 传输字节为压缩流口径；增量不保证耗时更短，完整恢复引用可能复用全量对象 |

表中 V1 两个备份的逻辑卷均为 4 GiB，块映射均有 160 项；多项映射可能引用相同内容对象，所以去重对象数与映射数不同。增量备份也必须描述完整恢复所需的数据，映射看起来完整不表示重新上传全量。不要在对象库直接删除“看起来属于旧备份”的共享块，应通过 Longhorn 生命周期管理其引用。这些小数据量功能结果不构成吞吐、备份时长或生产 RPO/RTO 保证。

官方依据采用 [Longhorn 1.12.2 发布说明](https://github.com/longhorn/longhorn/releases/tag/v1.12.2)、[安装要求](https://longhorn.io/docs/1.12.2/deploy/install/)、[最佳实践](https://longhorn.io/docs/1.12.2/best-practices/)与项目已核验的对应源码和补丁。产品声明、版本组合及实践证据见[本轮矩阵](../../../upgrade/v1.36.6/longhorn-practice.yaml)；机制、其它功能与开发维护分别按原三份手册定位，不因本例新增而重排旧手册。
