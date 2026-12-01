# Ceph 用户与运维手册

本手册面向实施工程师、存储管理员和 Kubernetes 应用维护人员，提供从 kubeauto 配置到业务读写、巡检、变更与恢复的操作路径。读者需具备 Linux、SSH、磁盘和 PVC 基础；主机管理员负责磁盘授权，存储管理员负责 Ceph，应用负责人确认数据一致性和恢复点。

适用实现为 Ceph Tentacle **20.2.4**、独立 cephadm 集群及可选外置 Ceph-CSI，当前默认 CSI **v3.17.2**。当前 Kubernetes **1.36.6** 组合已按升级矩阵完成验收：保留原 GA，依据官方兼容性与版本差异分析复用未受影响证据，补齐本跳受影响项，见[版本与验证边界](#版本与验证边界)。使用已发布产品修订及其配对分支，不把 `dev` 源码当作已发布安装包。

九模块继续解释 Ceph 本身；本手册说明 kubeauto 的连续产品操作。[技术白皮书](technical-whitepaper.md)解释集成与选型，[开发手册](development-manual.md)解释配置、实现与维护。


<!-- CONFIG-HOSTS-ENTRY-V1 -->

## 配置入口：从 `kubecli new` 到两个配置文件

客户创建集群后，日常面对的配置入口只有目标目录下的 `config.yml` 和 `hosts`。例如：

```bash
kubecli new <cluster>
# 生成 clusters/<cluster>/config.yml 与 clusters/<cluster>/hosts
```

`kubecli new` 只是在创建时把仓库的 `conf/config.yml`、`conf/hosts.*` 模板和当前产品版本占位符复制、渲染到目标目录；之后编辑模板不会追改已经存在的集群。后续 `kubecli setup <cluster> 07`（或本手册指定的步骤）读取目标目录的这两份文件收敛资源。因此变更前先备份这两个文件，确认它们属于同一个集群，再执行配置校验和产品入口；不要只改仓库模板，也不要把手工改出的 Deployment、StatefulSet、CR 或 Helm values 当成长期配置。

### 两个文件分别控制什么

| 文件 | 客户填写的内容 | 影响范围与关联 | 变更后的判断 |
| --- | --- | --- | --- |
| `clusters/<cluster>/config.yml` | 开关、名称、版本、节点候选列表、存储、资源、凭据/Secret 名、备份和一次性请求 | 由 Ansible/Jinja 或组件角色渲染 Kubernetes 对象、主机准备和组件参数；同一个字段可能同时影响控制器、数据面、PVC、Service、监控和恢复条件 | 先看字段的默认值、允许范围和依赖字段，再执行对应 `kubecli setup`；`no`/`false` 通常表示“不再创建或不执行”，不等于自动卸载或删除已有数据 |
| `clusters/<cluster>/hosts` | Ansible 主机别名、`ansible_host`、SSH/解释器变量、Kubernetes 组，以及需要按主机声明的设备/主机名 | 决定谁被连接、哪些主机进入角色、主机名和磁盘身份是否能与 `config.yml` 中的候选列表对应；组成员会改变故障域、仲裁、调度和清理范围 | 用 `ansible-inventory -i ... --graph/--list` 检查最终组和变量；主机别名、节点名、地址或磁盘身份变化都要重新做身份与数据影响核对 |

配置不是“变量越多越好”：字段是产品公开接口才可以填写；组件版本占位符（例如 `__component_version__`）必须由同一发布修订的 `kubecli new` 生成，不能写成 `latest`、浮动分支或自行拼接的镜像标签。凭据值、私钥和访问令牌放在受控 Secret/密码库，`config.yml` 只保存产品要求的 Secret 名和 key。

### `hosts` 的通用读法

主机行左侧是**库存别名**，不是一定等于远端 Linux hostname。`ansible_host` 是 SSH 到达地址，`ansible_user`/`ansible_become` 控制连接和提权，`ansible_python_interpreter` 只决定 Ansible 使用的 Python；它们不自动成为 Kubernetes 节点名、Ceph daemon 名或客户端访问地址。`k8s_nodename` 是 Kubernetes 节点身份，必须在 `[kube_master]`/`[kube_node]` 中唯一且稳定；组件配置中的 `*_nodes` 通常引用这个 Kubernetes 节点名，而不是随意写 IP。

`[etcd]`、`[kube_master]`、`[kube_node]` 等组决定核心集群拓扑；同一主机可以属于多个组，但会叠加角色和资源消耗。组件没有专用 inventory 组时，先在 `hosts` 中声明主机，再在 `config.yml` 的候选列表引用它。修改组成员会影响调度、仲裁、副本和维护范围，不能只把一行挪到另一个组就当作扩容或缩容完成。

最小复核命令（只读）如下：

```bash
ansible-inventory -i "clusters/<cluster>/hosts" --graph
ansible-inventory -i "clusters/<cluster>/hosts" --list > /tmp/<cluster>-inventory.json
```

对照目标 `config.yml` 中的每个 `*_nodes`、`*_storage_nodes`、`*_es_nodes` 或设备声明，确认名称在 inventory 中存在且没有重复、拼写漂移或落入错误故障域。保存渲染前后的配置摘要和实际对象 UID；只看到 Pod `Running` 不能证明配置关系正确。

### 共同的变更顺序

1. 复制 `config.yml`、`hosts` 和当前对象/PVC/Secret 的非敏感身份；记录变更单、备份点、业务写入状态和回退条件。
2. 先改 `hosts` 的主机/组/稳定身份，再改 `config.yml` 中引用这些身份的列表或开关；不要让候选列表暂时指向不存在的别名。
3. 执行 inventory、YAML/字段范围和产品前置校验；任何失败先停在前置阶段。
4. 用本手册指定的 `kubecli setup` 产品入口收敛，按字段的影响范围等待控制面和数据面完成。
5. 复核实际节点/Pod/PVC/Secret/Service、监控、业务读写、数据摘要和清理边界；一次性请求完成后按本手册要求复位请求字段。

下面的组件说明解释本手册所用前缀字段的**用途、相互关系和影响范围**；完整默认值仍以本版本 `conf/config.yml` 和本手册“参数速查”为准。

### Ceph：`hosts` 先确定设备所有权，再由 `config.yml` 决定服务组合

Ceph 的主机行必须在 `[ceph]` 中声明；`ceph_hostname` 是 Ceph/cephadm 使用的远端真实主机名，必须等于该主机实际 `ansible_hostname`，不能把库存别名、IP 或任意显示名混进去。`ansible_host` 只是 SSH 地址。一个主机按需要重复出现在服务组中：

```ini
[ceph]
ceph-a ansible_host=192.0.2.11 ceph_hostname=ceph-a ceph_devices=/dev/disk/by-id/wwn-DISK_A ceph_device_ids=SERIAL_A
ceph-b ansible_host=192.0.2.12 ceph_hostname=ceph-b ceph_devices=/dev/disk/by-id/wwn-DISK_B ceph_device_ids=SERIAL_B
ceph-c ansible_host=192.0.2.13 ceph_hostname=ceph-c ceph_devices=/dev/disk/by-id/wwn-DISK_C ceph_device_ids=SERIAL_C

[ceph_bootstrap]
ceph-a
[ceph_mon]
ceph-a
ceph-b
ceph-c
[ceph_mgr]
ceph-a
ceph-b
[ceph_osd]
ceph-a
ceph-b
ceph-c
[ceph_rgw]
ceph-a
ceph-b
ceph-c
```

`ceph_devices` 是交给 OSD/LVM 的**整块数据盘路径列表**；当前产品生产准入只接受 `/dev/disk/by-id/...`。`/dev/sdb`、`/dev/vdb`、`/dev/nvme0n1` 这类内核枚举名可能在重启、HBA/virtio 控制器顺序改变、虚拟磁盘重新挂接或新增磁盘后指向另一块盘，因此不能作为生产声明。稳定路径的好处是设备身份跨重启可复核，仍必须在现场用 `readlink -f`、`lsblk` 和资产记录确认它指向未挂载、允许被接管的盘；by-id 本身不是擦盘授权。

### 磁盘身份分层：物理机、虚拟机和 NVMe

客户环境不一定能看到 WWN。判断标准是“能否得到**稳定路径 + 可复核硬件身份**”，而不是设备名称看起来是否稳定。按当前 kubeauto 的生产门禁，分层如下：

| 场景 | 现场可能看到的内容 | 当前产品结论 | 客户应如何处理 |
| --- | --- | --- | --- |
| 物理 SAS/SATA/FC 盘 | `by-id/wwn-*`、`by-id/scsi-*`、`by-id/ata-*`，并能从 `lsblk` 读到 SERIAL/WWN | 支持 | 选择实际唯一的 by-id 链接；`ceph_device_ids` 填同一块盘的 SERIAL 或 WWN，并保存资产对账结果 |
| 物理 NVMe 盘 | `by-id/nvme-eui.*` 或 `by-id/nvme-*`，且 `lsblk` 至少能读到非空 SERIAL 或 WWN | 支持 | 使用 NVMe 的 by-id 链接；不要把 `/dev/nvme0n1` 当永久身份。EUI 只作为路径和辅助对账信息，`ceph_device_ids` 仍填 `lsblk` 实际输出的 SERIAL 或 WWN。多 namespace 或控制器更换时逐一确认 namespace、容量和身份 |
| 虚拟磁盘，但虚拟化平台透传唯一 serial/WWN/WWID | 可能是 `by-id/virtio-*`、`by-id/scsi-*`、`by-id/wwn-*` 或 `by-id/nvme-*` | 支持，前提是每块盘身份唯一且重启/迁移后保持 | 让虚拟化管理员为每块数据盘设置稳定且不重复的 serial/WWN；在客户 VM 内重新盘点并用 `udevadm`、`readlink`、`lsblk` 三方核对后再写入 `hosts` |
| 虚拟磁盘只有 `/dev/disk/by-path/*` | 只能看到 PCI/virtio/SCSI 拓扑路径，没有 SERIAL/WWN，也没有 by-id | **当前产品生产不支持** | 不得把 by-path 填入 `ceph_devices`，也不得把路径字符串伪装成 `ceph_device_ids`。要求平台补充稳定 serial/WWN；若平台做不到，应停止该方案或改用已支持的物理盘/虚拟盘 |
| 只有 `/dev/sdX`、`/dev/vdX` 或 `/dev/nvmeXnY` | 只有内核枚举名 | **当前产品生产不支持** | 不得继续安装，不得删除 `ceph_device_ids` 绕过校验；先补齐稳定设备身份 |
| 设备是 `dm-*`、multipath、LVM PV、分区、带文件系统或有挂载/holder | `dm-name-*`、`dm-uuid-*`、`/dev/mapper/mpath*`、`lvm-pv-uuid-*`，或 `vdb1`/`nvme0n1p1` 等 | 不作为 OSD 原始盘 | 这些通常是系统根盘、swap、已有卷、FC/iSCSI 多路径设备或分区的派生视图；不要把它们当作新的 OSD 盘。当前准入还会拒绝根文件系统 backing device、分区、文件系统、挂载和未知 holder |

`/dev/disk/by-path` 表示“从哪条 PCI/SCSI/virtio 拓扑路径到达设备”，不是设备自身的唯一硬件身份。它在固定虚拟机上可能暂时不变，但控制器槽位、PCI 地址、总线枚举、迁移模板或磁盘重新挂接改变后可能指向另一块盘；因此它不能替代 SERIAL/WWN，也不能满足当前角色的生产断言。Ceph 上游文档中的 `paths` 示例是上游通用能力，不等于 kubeauto 的生产接口；本项目在进入 cephadm 前就拒绝 by-path。测试夹具中的 by-path 只用于模拟受控故障身份，不是客户生产例外。

NVMe 需要单独理解：`/dev/nvme0n1` 是控制器和 namespace 的内核编号，`nvme1n1` 不保证永远对应同一块盘；可接受的是 `/dev/disk/by-id/nvme-eui.*`、`nvme-*` 或平台生成的 `wwn-*`，并且 `ceph_device_ids` 必须与 `lsblk -dn -o SERIAL,WWN` 的实际值一致。EUI 只有在同样出现在 `lsblk` 的 SERIAL 或 WWN 列时才能作为 ID 提交；仅有 `udevadm` 的 EUI、只有 by-path 或 serial/WWN 为空，都不能建立当前产品要求的盘所有权。多路径 NVMe、`/dev/dm-*` 和 namespace 分区也不满足整盘 `TYPE=disk` 约束，不能通过改写路径或 ID 继续。

FC、iSCSI 或其他共享存储即使能生成 `by-id` 链接，也要先确认链接最终解析为当前产品接受的整块 `TYPE=disk`，而不是 multipath 的 `dm-*` 或带 holder 的映射设备。当前角色没有把多路径聚合设备作为生产 OSD 接口；如果现场必须使用多路径，应在提交前停止并取得该产品版本的明确支持结论，不能仅凭路径稳定或 `multipath -ll` 有输出继续安装。

下面的示例正是“虚拟化磁盘没有 WWN”的情况：`vdb`、`vdc`、`vdd` 是内核设备名，`udevadm` 只给出了 `by-path`，没有 `ID_SERIAL`、`ID_WWN` 或 `/dev/disk/by-id` 链接；`vda` 下的 `rlm-root`、`rlm-swap` 又是系统 LVM。该主机在补齐稳定虚拟磁盘身份前不能作为 OSD 主机提交。

建议对每个候选**整盘**逐项收集以下只读证据；`<device>` 只能替换为候选整盘，例如 `/dev/vdb` 或 `/dev/nvme0n1`，不能替换为分区：

```bash
device=/dev/vdb
lsblk -dn -o PATH,NAME,TYPE,SIZE,RO,FSTYPE,MOUNTPOINTS,MODEL,SERIAL,WWN "$device"
readlink -f -- "$device"
udevadm info --query=property --name="$device" \
  | grep -E '^(ID_SERIAL=|ID_SERIAL_SHORT=|ID_WWN=|ID_WWN_WITH_EXTENSION=|ID_PATH=|DEVLINKS=)'
resolved=$(readlink -f -- "$device")
for link in /dev/disk/by-id/* /dev/disk/by-path/*; do
  [ -L "$link" ] || continue
  [ "$(readlink -f -- "$link")" = "$resolved" ] || continue
  printf '%s -> %s\n' "$link" "$resolved"
done
```

只有同时满足“路径属于 `/dev/disk/by-id`、解析目标是预期整盘、`SERIAL` 或 `WWN` 非空、没有分区/文件系统/挂载/holder、身份在资产表中唯一”才可写入 `hosts`。如果输出只有 `by-path`，应把结果交给虚拟化管理员处理，而不是继续试装。

`ceph_device_ids` 是与 `ceph_devices` **按位置一一对应的硬件身份**（序列号或 WWN），用于二次核对“声明的路径仍是批准的那块盘”。两列表项数量必须相同、顺序必须相同；一台主机多块盘时用逗号分隔，例如 `path-A,path-B` 对应 `SERIAL_A,SERIAL_B`。路径存在但身份不匹配时应停止，不能删除 `ceph_device_ids` 或换成 `/dev/sdX` 绕过保护。`ceph_db_devices`/`ceph_db_device_ids` 是可选的独立 RocksDB/WAL 盘，不能与数据盘重叠；它改变性能、容量和故障域，仍须逐盘核验。

组的关系决定服务拓扑：`ceph_bootstrap` 只指定初始化入口；`ceph_mon` 决定监视器仲裁，生产通常为奇数且至少三个；`ceph_mgr` 决定管理平面冗余，至少两个；`ceph_osd` 决定哪些主机接管 `ceph_devices`；`ceph_rgw` 决定对象网关落在哪些主机，启用 RGW 时至少两个故障域。主机可以同时属于多个组，但会叠加 CPU、内存、网络和磁盘压力；把主机从组中删除不会自动迁移或删除已有 daemon。

`config.yml` 字段按以下关系理解：

| 字段组 | 包含字段 | 用途、关联和影响范围 |
| --- | --- | --- |
| 安装与版本 | `ceph_install`、`ceph_container_runtime`、`ceph_ver`、`ceph_upgrade_source_ver`、`ceph_image` | 选择是否执行 08、运行时和固定制品身份；`no` 不卸载，版本字段不能代替升级流程 |
| 网络与副本 | `ceph_public_network`、`ceph_cluster_network`、`ceph_replication_size` | 公共/复制网络和新建池默认副本；改网络需核对路由、MTU、证书和已有集群，副本数不批量改旧池 |
| 管理面与 RGW | `ceph_monitoring_install`、`ceph_dashboard_install`、`ceph_rgw_install`、`ceph_rgw_port`、`ceph_prometheus_image`、`ceph_alertmanager_image`、`ceph_node_exporter_image`、`ceph_grafana_image` | 创建监控、Dashboard、RGW 和端口；`ceph_rgw_port` 还影响代理、防火墙与客户端端点，镜像字段固定制品身份，关闭开关不等于删除已有服务 |
| CSI 接入 | `ceph_csi_install`、`ceph_csi_ver`、`ceph_csi_registrar_ver`、`ceph_csi_provisioner_ver`、`ceph_csi_attacher_ver`、`ceph_csi_resizer_ver`、`ceph_csi_snapshotter_ver`、`ceph_csi_namespace`、`ceph_csi_provisioner_replicas` | 只影响 Kubernetes CSI 控制器/节点插件；不安装 Ceph 数据面，必须有目标集群 kubeconfig 和合格内核，sidecar 版本必须与 CSI 版本兼容 |
| CSI 数据对象 | `ceph_csi_rbd_pool`、`ceph_csi_cephfs_name`、两个 StorageClass 字段 | 分别指定后端 pool、CephFS 和新 PVC 使用的类名；改名通常指向新对象，不搬迁旧 PVC/PV |
| CSI 安全 | `ceph_csi_client_key_type`、`ceph_csi_legacy_aes_risk_accepted` | `aes256k` 是默认强制路径；旧 `aes` 只能显式接受风险并核验宿主客户端，不因 Secret 能创建就代表挂载安全 |

完成配置后，先复核 `[ceph]` 的每条路径/身份和服务组闭合，再执行安装；任何未知盘、主机名不符、MON 数量不足或 CSI key type 不兼容都在前置阶段停止。

## 目录与任务入口

- [选择接口与部署路径](#选择接口与部署路径)：决定独立存储或附带 Kubernetes CSI。
- [准备主机、磁盘和制品](#准备主机磁盘和制品)：确定输入、权限与停止条件。
- [配置并安装 Ceph](#配置并安装-ceph)：建立库存、启用开关、核对集群身份。
- [启用 Kubernetes 存储](#启用-kubernetes-存储)：安装 CSI 并检查两种 StorageClass。
- [业务首次使用与持久性验收](#业务首次使用与持久性验收)：创建块卷或共享文件卷，写入、重建并读回。
- [对象存储与应用接入](#对象存储与应用接入)：确定 S3 端点、身份和对象校验。
- [上线、巡检与容量](#上线巡检与容量)：形成客户自己的上线记录。
- [生产变更与数据保护](#生产变更与数据保护)：扩容、维护、升级、备份、恢复与下线。
- [按现象排障](#按现象排障)：最小检查、停止与恢复出口。
- [参数速查](#参数速查)：找到配置位置和生效语义。
- [版本与验证边界](#版本与验证边界)：识别已有证据适用范围。

## 选择接口与部署路径

| 需求 | 选择 | 使用方式与边界 |
| --- | --- | --- |
| 数据库、单写文件系统或块设备 | RBD | 本手册演示 RWO 文件系统卷；普通 ext4 不提供多节点并发写语义 |
| 多节点共享目录 | CephFS | RWX 子卷；应用仍须处理文件锁、并发更新和一致性 |
| 通过 HTTP 存取对象 | RGW S3 | 应用使用对象 API；不能把 bucket 当成本地 POSIX 文件系统 |
| 虚拟化或直接使用 Ceph 客户端 | 独立 Ceph | CSI 可不安装；原生接口见[RBD](05-rbd.md)、[CephFS](04-cephfs.md)、[RGW](06-radosgw.md) |

推荐生产采用独立存储节点和独立计算节点。最小产品拓扑为三个 Ceph 主机、一个 bootstrap、奇数且至少三个 MON、至少两个 MGR、至少三个 OSD 主机；启用 RGW 时至少两个 RGW 主机。三个存储主机可以各承载 MON/MGR/OSD 等服务，但应核算共同故障域与资源竞争；三个 VM 位于同一物理宿主机不构成三个物理故障域。

新建独立 Ceph 时先走 `ceph_csi_install: "no"` 主线，无须搭建 Kubernetes。已有 kubeauto Kubernetes 集群要接入本项目管理的新 Ceph 时，在**现有集群目录**补充 Ceph 库存和配置，保留原 Kubernetes 组与 kubeconfig，跳过下文 `kubecli new`。本入口拒绝接管身份不符的既有 Ceph，不能用于任意外部集群的无条件导入。

## 准备主机、磁盘和制品

### 操作位置与输入

控制机使用与本次发布修订配对的 kubeauto，以下安装目录示例为 `/usr/local/kubeauto`。控制机管理员能够执行 `kubecli`、`ansible-inventory`、Python 3 和 `kubectl`；对存储主机具备 SSH 密钥及提权权限。配置含管理身份，目录权限限制为授权人员可读。客户记录下列输入，示例地址和磁盘身份不能直接投入现场。

| 输入 | 来源与确认人 | 继续条件 |
| --- | --- | --- |
| 产品修订、Ceph/CSI/sidecar 组合及镜像 digest | 发行清单；交付负责人 | 修订与源码/制品一致，目标架构镜像可取 |
| 主机地址、真实短主机名、OS、内核与 SSH 用户 | CMDB、实际主机；主机管理员 | 名称解析一致，`ceph_hostname` 等于实际 `ansible_hostname` |
| public/cluster CIDR 与端口策略 | 网络设计；网络管理员 | 所有客户端能访问 MON/OSD，存储节点可互通；cephadm 能 SSH 到受管主机 |
| 每块盘的 by-id 路径、SERIAL/WWN、容量和用途 | 资产清单及只读盘点；磁盘所有者；虚拟机还需虚拟化管理员确认磁盘身份配置 | 非系统盘、无其它业务，路径与批准身份一一对应；虚拟盘不能只有 by-path 或 `/dev/sdX`/`/dev/vdX`/`/dev/nvmeXnY` |
| 业务容量、增长、恢复空间与备份目标 | 业务与存储负责人 | 副本、重建和备份预算分别成立，备份不只保留在本集群 |
| Kubernetes 集群名、kubeconfig 与节点清单（启用 CSI 时） | 既有集群记录；平台管理员 | 客户端内核支持 secure msgr2 及所选 CephX key type |

在每台候选存储主机由主机管理员执行以下只读盘点，单条命令通常应在 30 秒内返回；不在此步骤清盘：

```bash
hostname -s
cat /etc/os-release
uname -r
lscpu
free -h
timedatectl
lsblk --bytes -o PATH,NAME,TYPE,SIZE,FSTYPE,MOUNTPOINTS,MODEL,SERIAL,WWN
ls -l /dev/disk/by-id/
ls -l /dev/disk/by-path/
```

对资产表中每一条候选路径，再执行 `lsblk`、`udevadm info`、`wipefs --no-act` 和 `swapon --show`，核对没有分区、签名、挂载、swap 或 holders，并确认 by-id 链接解析到同一整盘。没有签名不能证明盘上没有业务数据，仍须盘主授权。不能仅因报错提示“非空”就运行 `wipefs -a`；产品拒绝身份未知或外来 Ceph 数据是正确保护行为。BlueStore DB 独立盘是可选项，共用 DB 盘会扩大故障影响面，首次部署可不配置。

Ceph 主机需 systemd、时间同步、LVM2、可用 Python 和受支持容器运行时。kubeauto 可安装相应发行版前置包并选择已有 Podman/Docker；当前 cephadm 启动器实际要求能够运行固定制品的 **Python 3.8+**，不以旧安装说明中的 3.6 下限替代。OS 主版本、厂商回补和运行内核均须核对，不能只比较版本字符串；见[客户端安全准入](technical-whitepaper.md#客户端安全准入)。

### 制品准备

在控制机安装目录执行；已有有效制品可复用，先查看本修订的下载帮助与版本：

```bash
cd /usr/local/kubeauto
kubecli version
kubecli download --help
kubecli download -e
kubecli download -E ceph
sha256sum extra-bin/cephadm
```

20.2.4 cephadm 的预期 SHA256 为 `5b78c8d5772ef7c5c8619dac6ee0b36716b829338ea7a11c9f2b896626ab354f`。下载扩展二进制后必须与此值相同，失败停止；不能从 GitHub 单个 Python 文件替代正式可执行制品。

`-E ceph` 准备本修订列出的 Ceph、CSI、sidecar 和监控镜像；安装前分别验证**存储节点的 Ceph/监控源**和**计算节点的 CSI 源**可用。配置 `ceph_image` 与监控镜像优先使用 TalkEdu；CSI 模板使用产品内部 `registry.talkschool.cn:5000/brinnatt/` 路径，客户须按主产品镜像分发配置使其解析和信任正确。离线环境需提前准备同版本、同架构制品和系统包源，不能通过临时改用 `latest` 绕过缺失。下载失败先区分认证、网络、版本和校验问题，修复后重试该下载阶段；不要启动存储安装试探。

## 配置并安装 Ceph

### 创建或选择集群目录

新建独立存储配置时，在控制机执行：

```bash
cd /usr/local/kubeauto
export CLUSTER=ceph-prod
kubecli new "$CLUSTER"
```

成功后应出现 `clusters/ceph-prod/hosts` 和 `config.yml`。若目录已存在，先检查归属；不要删除原目录或另建同名记录冒充重装。已有 Kubernetes 集群直接将 `CLUSTER` 设为它的已登记名称，使用对应 `clusters/$CLUSTER/`，不执行 `new`。

编辑 `clusters/$CLUSTER/hosts`，保留现有公共变量及计算节点组，新增或修改 Ceph 组。下面是**待替换的库存示意**；`192.0.2.0/24` 是文档地址，`DISK_*` 是资产占位符，全部替换后再执行安装。每个主机别名在所有组保持一致，真实主机名也必须相符。

```ini
[ceph]
ceph-a ansible_host=192.0.2.11 ceph_hostname=ceph-a ceph_devices=/dev/disk/by-id/wwn-DISK_A ceph_device_ids=SERIAL_A
ceph-b ansible_host=192.0.2.12 ceph_hostname=ceph-b ceph_devices=/dev/disk/by-id/wwn-DISK_B ceph_device_ids=SERIAL_B
ceph-c ansible_host=192.0.2.13 ceph_hostname=ceph-c ceph_devices=/dev/disk/by-id/wwn-DISK_C ceph_device_ids=SERIAL_C

[ceph_bootstrap]
ceph-a
[ceph_mon]
ceph-a
ceph-b
ceph-c
[ceph_mgr]
ceph-a
ceph-b
[ceph_osd]
ceph-a
ceph-b
ceph-c
[ceph_rgw]
ceph-a
ceph-b
```

一台主机多块数据盘时，`ceph_devices` 与 `ceph_device_ids` 都是逗号分隔、顺序对应的列表；如需独立 DB 盘，另设 `ceph_db_devices` 与 `ceph_db_device_ids`，不得与数据盘重叠。SSH 用户、密钥和 Ansible Python 使用本项目既有 inventory 变量；不要将密码写入示例或共享日志。

在 `clusters/$CLUSTER/config.yml` 中修改已有字段，避免追加重复 YAML key：

```yaml
ceph_install: "yes"
ceph_public_network: "192.0.2.0/24"  # 替换为实际 public CIDR
ceph_cluster_network: ""             # 有独立复制网络时填实际 CIDR
ceph_replication_size: 3
ceph_rgw_install: "yes"
ceph_rgw_port: 8080
ceph_dashboard_install: "yes"
ceph_monitoring_install: "yes"
ceph_csi_install: "no"
```

版本及镜像字段保留当前已发布修订生成的精确值。`ceph_install` 默认关闭；仅编辑主仓 `conf/config.yml` 不会自动修改已存在的客户集群配置。OSD 声明是磁盘接管授权边界，安装会将批准盘交给 Ceph/LVM，盘上原有数据不能保留。

### 安装与身份核验

在控制机检查库存，确认只有批准的存储主机、磁盘和组，然后执行产品入口：

```bash
cd /usr/local/kubeauto
ansible-inventory -i "clusters/$CLUSTER/hosts" --graph
kubecli setup "$CLUSTER" 08
```

`08` 依次执行主机准入、cephadm bootstrap/服务协调和可选 CSI。正常输出应包含 `CEPH_CLUSTER_RECONCILE_PASS fsid=...`。产品等待 daemon 最长约 30 分钟、MON quorum 约 10 分钟、健康约 20 分钟，各阶段分别计时，不能把总执行时间当成其中一个超时。某阶段失败后停止；保留失败任务与对应 FSID，不删除 `/etc/ceph/kubeauto-owned-fsid`，不重复 bootstrap。

随后登录 **bootstrap 存储主机**，先用 `sudo -i` 进入 root 会话（已是 root 则跳过）。以下 `cephadm shell` 使用 20.2.4 容器内的 CLI；`ceph_cmd` 函数仅在本次会话定义，后续存储管理命令均在此会话使用：

```bash
set -euo pipefail
test -s /etc/ceph/kubeauto-owned-fsid
export CEPH_FSID="$(cat /etc/ceph/kubeauto-owned-fsid)"
ceph_cmd() { /usr/local/sbin/cephadm shell --fsid "$CEPH_FSID" -- ceph "$@"; }
ceph_cmd fsid
ceph_cmd versions
ceph_cmd quorum_status --format json-pretty
ceph_cmd orch ps --refresh
ceph_cmd osd tree
ceph_cmd -s
ceph_cmd health detail
```

现场记录应满足：返回 FSID 等于所有权文件；daemon 版本符合发行清单；所有声明 MON 已加入 quorum；声明 OSD 数量正确且 `up/in`；MGR 有 active/standby；PG 无 inactive/incomplete/unfound，正常业务基线为 `active+clean`。`HEALTH_WARN` 必须逐条解释并经客户接受，不能仅凭安装退出码或 `CEPH_CLUSTER_RECONCILE_PASS` 签收；当前角色允许 `HEALTH_WARN` 结束等待。

最后在**控制机**再次执行 `kubecli setup "$CLUSTER" 08`，并在 bootstrap 主机复查 FSID、MON/OSD 数量与业务。第二次执行应协调同一集群，不产生第二个 FSID；幂等不等于所有 Ansible task 都显示 `changed=0`。

## 启用 Kubernetes 存储

前提是选定 `clusters/$CLUSTER/` 中已有该 Kubernetes 集群的 `kubectl.kubeconfig`，inventory 包含实际 master/worker，节点 Ready，public 网络和所选内核安全能力可用。独立 Ceph 配置没有 kubeconfig 时，先按[主产品操作手册](../../operations-manual.md)完成目标 Kubernetes 的部署与核验，或回到已登记集群目录；本步骤不会创建 Kubernetes。

在同一配置中将 `ceph_csi_install` 改为 `"yes"`，保留推荐 `ceph_csi_client_key_type: "aes256k"` 和 `ceph_csi_legacy_aes_risk_accepted: "no"`。旧内核不支持时，优先更新受支持内核并重启复验；选择 `aes` 必须另行接受 CVE-2025-30156 风险，详见[CephX 迁移](03-rados.md#45-cephx-aes-到-aes256ktentacle-生产迁移合同)，不能为通过检查关闭 secure msgr2。

在控制机执行：

```bash
cd /usr/local/kubeauto
test -s "clusters/$CLUSTER/kubectl.kubeconfig"
export KUBECONFIG="$PWD/clusters/$CLUSTER/kubectl.kubeconfig"
kubectl config current-context
kubectl get nodes -o wide
kubecli setup "$CLUSTER" 08
kubectl -n ceph-csi get deploy,ds,pods
kubectl get storageclass ceph-rbd cephfs -o yaml
```

命名空间和类名若已定制，以上命令也须同步替换。CSI 的两个 Deployment 及两个 DaemonSet 全部可用；产品的 Helm 等待为每个 release 15 分钟，随后每个 workload rollout 等待 10 分钟。安装输出包含 `CEPH_CSI_RECONCILE_PASS fsid=...`，FSID 与前述记录一致。

默认创建 RBD pool `kubernetes-rbd`、CephFS `kubernetes-cephfs`、`csi` 子卷组、两个 CSI 身份和 Secret；Secret 值不应打印。两种类均允许扩容、回收策略为 **Delete**，RBD 为 ext4/`layering`，两种内核挂载均为 `ms_mode=secure`。删除 PVC 会触发后端数据删除；有保留需求的业务应先由管理员建立经审查的 Retain 类或修改目标 PV 策略，不能事后期待从已删除卷恢复。

## 业务首次使用与持久性验收

### 在应用自己的命名空间选择卷

下面在**控制机同一 KUBECONFIG 会话**执行，使用独立的 `ceph-example` 示例命名空间。先确认它不存在；若已存在，选择另一个新名字并同步修改示例，不接管现有资源。容量 2Gi 是演示输入，不代表生产容量建议。

```bash
kubectl get namespace ceph-example
```

仅当返回 `NotFound` 才继续；认证、超时等其它错误应停止。由应用维护者提供一个已批准且计算节点可拉取的固定 digest 镜像，内含 `/bin/sh`、`sha256sum`、`sync` 和 `sleep`。以下命令读入镜像身份并生成示例清单，避免随意使用上游 `latest`：

```bash
set -euo pipefail
read -r -p '已批准的客户端镜像 repository@sha256:...: ' CEPH_CLIENT_IMAGE
export CEPH_CLIENT_IMAGE
python3 - <<'PY'
import json, os, re
image = os.environ['CEPH_CLIENT_IMAGE']
if not re.fullmatch(r'[^\s]+@sha256:[0-9a-f]{64}', image):
    raise SystemExit('必须提供批准的固定 digest 镜像')
items = [{'apiVersion': 'v1', 'kind': 'Namespace',
          'metadata': {'name': 'ceph-example'}}]
for name, sc, mode in [('orders-data', 'ceph-rbd', 'ReadWriteOnce'),
                       ('shared-data', 'cephfs', 'ReadWriteMany')]:
    items.append({'apiVersion': 'v1', 'kind': 'PersistentVolumeClaim',
                  'metadata': {'name': name, 'namespace': 'ceph-example'},
                  'spec': {'storageClassName': sc, 'accessModes': [mode],
                           'resources': {'requests': {'storage': '2Gi'}}}})
items.append({'apiVersion': 'v1', 'kind': 'Pod',
              'metadata': {'name': 'storage-client', 'namespace': 'ceph-example'},
              'spec': {'containers': [{'name': 'client', 'image': image,
                       'command': ['/bin/sh', '-c', 'sleep 86400'],
                       'volumeMounts': [{'name': 'orders', 'mountPath': '/orders'},
                                        {'name': 'shared', 'mountPath': '/shared'}]}],
                       'volumes': [{'name': 'orders', 'persistentVolumeClaim':
                                    {'claimName': 'orders-data'}},
                                   {'name': 'shared', 'persistentVolumeClaim':
                                    {'claimName': 'shared-data'}}]}})
with open('ceph-example.json', 'w') as stream:
    json.dump({'apiVersion': 'v1', 'kind': 'List', 'items': items}, stream, indent=2)
PY
kubectl apply -f ceph-example.json
kubectl -n ceph-example wait --for=jsonpath='{.status.phase}'=Bound pvc/orders-data pvc/shared-data --timeout=5m
kubectl -n ceph-example wait --for=condition=Ready pod/storage-client --timeout=5m
```

定制过 StorageClass 名称时，生成清单前修改脚本中的 `ceph-rbd`、`cephfs`。超时先查 PVC/Pod 事件；不要删除重建 PVC 碰运气。预期两个 PVC 为 `Bound`，Pod 为 `Running/Ready`。这只证明供给和挂载，尚未证明业务持久性或跨节点 RWX。

### 写入、重建消费者并读回

在控制机写入两条演示业务记录，保存摘要，再只重建消费者，保留 PVC：

```bash
set -euo pipefail
kubectl -n ceph-example exec storage-client -- sh -ceu '
  printf "%s\n" "order-0001:paid" > /orders/order.txt
  printf "%s\n" "report-0001:ready" > /shared/report.txt
  sync
  sha256sum /orders/order.txt /shared/report.txt
' > ceph-example.expected.sha256
kubectl -n ceph-example delete pod storage-client --wait=true --timeout=2m
kubectl apply -f ceph-example.json
kubectl -n ceph-example wait --for=condition=Ready pod/storage-client --timeout=5m
kubectl -n ceph-example exec -i storage-client -- sh -ceu '
  sha256sum -c -
  cat /orders/order.txt /shared/report.txt
' < ceph-example.expected.sha256
```

成功输出应有两行 `...: OK`，内容仍为 `order-0001:paid` 和 `report-0001:ready`。重新创建消费者后不要再次执行前面的写入命令，否则覆盖旧内容会掩盖丢数据。生产数据库须另验事务、flush/fsync、备份和应用重连，本例的 `sync` 不是数据库一致性保证。

验证 CephFS 跨节点共享时，在控制机先列出原 Pod 所在节点和可用节点，选择**另一台通过 CSI 准入的 Ready 节点**：

```bash
kubectl -n ceph-example get pod storage-client -o wide
kubectl get nodes
read -r -p '另一台合格节点的实际 Kubernetes 名称: ' CEPH_READER_NODE
export CEPH_READER_NODE
kubectl get node "$CEPH_READER_NODE"
python3 - <<'PY' | kubectl apply -f -
import json, os
with open('ceph-example.json') as stream:
    source = json.load(stream)['items'][-1]
source['metadata']['name'] = 'shared-reader'
spec = source['spec']
spec['volumes'] = [v for v in spec['volumes'] if v['name'] == 'shared']
spec['containers'][0]['volumeMounts'] = [{'name': 'shared', 'mountPath': '/shared'}]
spec['affinity'] = {'nodeAffinity': {'requiredDuringSchedulingIgnoredDuringExecution':
    {'nodeSelectorTerms': [{'matchFields': [{'key': 'metadata.name',
      'operator': 'In', 'values': [os.environ['CEPH_READER_NODE']]}]}]}}}
print(json.dumps(source))
PY
kubectl -n ceph-example wait --for=condition=Ready pod/shared-reader --timeout=5m
kubectl -n ceph-example get pod storage-client shared-reader -o wide
kubectl -n ceph-example exec shared-reader -- cat /shared/report.txt
```

两 Pod 的实际 NODE 必须不同，读者输出应为 `report-0001:ready`；如要比对摘要，在两者执行 `sha256sum /shared/report.txt`，结果必须一致。不要让第二个节点挂载本例 `orders-data`，它是 RWO 普通文件系统。停止业务后清理第二个读者，保留其节点与校验结果。迁移生产应用也遵循“创建新消费者 → 校验 → 切流 → 保留恢复期 → 处置旧资源”，更换 StorageClass 不会搬迁已有数据。

PVC 扩容须先核对类允许扩容、集群容量和备份，再修改 `spec.resources.requests.storage`，等待 PVC/PV capacity 与容器内 `df -h` 都达到目标、事件无扩容错误；不能缩容，也不能用扩大声明弥补底层 full。快照、克隆及跨站复制按[RBD 数据保护](05-rbd.md#16-snapshot-dagclone-管理与应用一致性)、[CephFS 快照](04-cephfs.md#26-子卷服务空间策略与快照一致性)执行，不能假定已随本例安装 Kubernetes 快照 API 和控制器。

### 回收演示资源

应用负责人确认两份演示数据可以永久删除后，在控制机先记录 `kubectl -n ceph-example get pvc -o wide` 中的两个 PV 名；再删除 `storage-client`、`shared-reader` 和两个示例 PVC，等待 PVC 与对应 PV 消失，最后删除空命名空间。默认 Delete 会删除后端 image/subvolume，不能将这一清理用于生产卷。失败时保留 PVC/PV、finalizer、VolumeAttachment 和 CSI 日志，修复所属层；不要强删 finalizer。

演示结束后删除控制机上的 `ceph-example.json` 和摘要文件；实际业务卷与上线验收记录保留。不使用实验室 `lab-wipe` 或 `ceph-cleanup` 脚本处理客户数据。

## 对象存储与应用接入

RGW 启用不自动创建业务 S3 用户、bucket、TLS 入口或负载均衡。存储管理员先在 bootstrap 会话执行 `ceph_cmd orch ps --daemon_type rgw --refresh` 确认两个 RGW 运行，再由网络管理员提供经证书验证的 HTTPS 业务端点；默认 8080 是 daemon 监听端口，不能直接当成公网安全入口。RGW 不使用 CSI 的 CephX Secret；S3 使用独立 access/secret key、SigV4 和 bucket policy。

管理员按[RGW 用户、Account 与权限](06-radosgw.md#19-useraccountiam-对象与权限求值)建立限定租户/业务的身份，将密钥通过秘密管理渠道交给应用；不向业务发放 `client.admin` 或全局管理员密钥。首次接入在应用主机使用已批准版本的 S3 SDK/CLI，配置 HTTPS endpoint、CA 信任、项目约定 region 与 SigV4；IP 型端点通常需 path-style，virtual-host 模式需通配 DNS/证书匹配，详见[Frontend 与 URI](06-radosgw.md#16-frontenduri代理和连接生命周期)。

业务验收沿同一 bucket/key 连续执行：创建专用验收 bucket → PUT 有唯一对象名及已知 SHA256 的小文件 → GET 到新文件并比较摘要 → LIST 能找到该 key → 无权限身份被拒绝 → 经批准删除演示对象与空 bucket。写超时属于结果未知，先用 HEAD/GET 判断是否已成功，再按对象键、version ID 和应用幂等约定重试；不能把所有 403 都认定成密码错误，需同时检查时钟、签名头、代理改写和 policy。ETag 在 multipart/加密等场景不是通用 SHA256，不能代替业务内容校验。

以下为应用侧连续使用示例，在装有已批准 AWS CLI v2 的应用主机执行；管理员已通过秘密管理渠道配置 `ceph-app` profile 的专用身份、SigV4、region 和受信 CA。`S3_ENDPOINT` 来自已核验的业务 HTTPS 端点，`S3_BUCKET` 来自管理员批准的新 bucket 名；不能使用已有生产 bucket。本例不启用 versioning/Object Lock，采用端点默认 placement；需要指定 LocationConstraint 时先按该 zonegroup 的 API 名调整创建命令。

```bash
set -euo pipefail
aws --version
read -r -p '已核验的 RGW HTTPS endpoint: ' S3_ENDPOINT
read -r -p '已批准的新验收 bucket 名: ' S3_BUCKET
aws_ceph() { aws --profile ceph-app --endpoint-url "$S3_ENDPOINT" "$@"; }
aws_ceph s3api create-bucket --bucket "$S3_BUCKET"
printf '%s\n' 'invoice-0001:approved' > ceph-s3-source.txt
aws_ceph s3api put-object --bucket "$S3_BUCKET" --key invoice-0001.txt --body ceph-s3-source.txt
aws_ceph s3api head-object --bucket "$S3_BUCKET" --key invoice-0001.txt
aws_ceph s3api get-object --bucket "$S3_BUCKET" --key invoice-0001.txt ceph-s3-readback.txt
sha256sum ceph-s3-source.txt ceph-s3-readback.txt
cmp ceph-s3-source.txt ceph-s3-readback.txt
aws_ceph s3api list-objects-v2 --bucket "$S3_BUCKET" --prefix invoice-0001
```

任一步失败即停在该步，不串行继续删除；成功时两个摘要相同，`cmp` 返回 0，LIST 含 `invoice-0001.txt`。再由管理员提供一个明确无该 bucket 权限的 profile，执行同一 GET 并确认 `AccessDenied`，不能拿网络失败当成权限拒绝。完成记录后，获准删除演示数据才执行 `aws_ceph s3api delete-object --bucket "$S3_BUCKET" --key invoice-0001.txt`，随后 `delete-bucket --bucket "$S3_BUCKET"`；清理本地两个演示文件及按临时用途配置的 profile，不删除业务身份和正式验收记录。

原生 RGW 用户管理命令、生命周期、对象锁或 multisite 操作按[RGW 模块](06-radosgw.md)对应任务执行；这些能力不是 `ceph_rgw_install=yes` 自动完成的配置。上线前保存 endpoint、CA、身份授权范围、对象校验结果和密钥轮换/撤销责任人。

## 上线、巡检与容量

存储管理员在 bootstrap 主机使用已定义的 `ceph_cmd` 检查：

```bash
ceph_cmd -s
ceph_cmd health detail
ceph_cmd orch ps --refresh
ceph_cmd osd tree
ceph_cmd osd df tree
ceph_cmd df detail
ceph_cmd pg stat
ceph_cmd fs status
ceph_cmd mgr services
```

正常判断须同时覆盖控制面、数据面和业务：MON quorum 与声明一致，OSD `up/in`，PG 健康，无持续 slow ops，MDS 可用，CSI 全部就绪；然后对关键业务执行只读数据探针。Dashboard 可登录不表示卷可读写，`mgr services` 返回 URL 也不证明外部浏览器 TLS、权限和代理链正常。Dashboard 账号、最小角色、证书和监控接入见[Dashboard 模块](08-mgr-dashboard.md)、[监控模块](09-monitoring.md)。

三副本示意下，3 × 1 TiB 原始盘理论数据上限约 1 TiB，尚未扣除元数据、水位、倾斜和故障恢复余量；这不是可售容量。实际以 pool `MAX AVAIL`、最满 OSD、故障域及恢复后容量共同判断，副本数不能代替独立备份。生产阈值须早于 nearfull/backfillfull/full 并按增长率保留处理窗口，见[RADOS 容量水位](03-rados.md#10-容量和健康阈值)。

| 上线记录 | 成功与停止判据 |
| --- | --- |
| 产品修订、精确版本、FSID、库存和磁盘身份 | 与批准清单相同；未知设备或不同 FSID 停止 |
| MON/OSD/MGR/MDS/RGW 与 CSI 状态 | 声明数量、quorum、PG、rollout 均正确；逐条处理 WARN |
| RBD/CephFS/S3 业务 | 保存输入、摘要、重建读回和权限拒绝结果；只写“Bound”不够 |
| 容量和故障恢复预算 | 记录副本、故障域、最满盘、恢复峰值及增长窗口 |
| 监控与数据保护 | 告警可达、采样新鲜；备份独立、恢复已演练、密钥可恢复 |
| 幂等和恢复材料 | 第二次产品执行保留身份/数据；配置和恢复包妥善存放 |

## 生产变更与数据保护

每次变更先记录 FSID、配置/spec、版本、当前健康、业务摘要和恢复点，确定停止阈值及负责人。以下表格是入口分流；涉及真实数据的完整步骤继续对应模块，不能仅执行表中单条命令即视为完成。

| 任务 | 前提、执行与等待 | 停止、恢复和复验 |
| --- | --- | --- |
| 新增 OSD 主机/磁盘 | 主机与盘重新授权，核算重建余量；更新同一库存的 Ceph 组、by-id/身份，再由控制机执行 `kubecli setup "$CLUSTER" 08`；观察 OSD 与 PG | 不认识的新盘、容量不足或 PG 恶化即停止后续批次；已接收盘不能简单删配置视为回退。[扩容 Runbook](02-cephadm.md#34-生产-runbook扩容维护换盘升级) |
| 节点维护 | 先证明该批次可停、MON 仲裁与副本预算成立；按[主机生命周期](02-cephadm.md#7-主机生命周期)进入维护，一次一个故障域 | 拒绝结果不能用 `--force` 绕过；退出维护后核对 daemon/PG、业务数据和临时 flags，再开始下一台 |
| 换盘或退役 OSD | 先映射 OSD→宿主机→稳定盘身份，处理共享 DB 的所有受影响 OSD；按[OSD 删除与换盘](02-cephadm.md#14-osd-删除换盘与激活)等待安全迁出 | 不执行全盘扫描清除；迁出不满足、unfound 或 quorum 异常即停止；恢复后重新验数据、容量和清理范围 |
| Ceph/CSI 升级 | 固定目标组合、已验证升级路径与恢复点，分离 Ceph daemon 升级与 CSI Helm 变更；按[升级专题](02-cephadm.md#28-升级控制面顺序与业务批次)执行 | 修改 `ceph_ver` 或重新运行 `08` 不等于启动 daemon 升级；旧镜像/旧 YAML 不保证磁盘格式可降级。CSI 失败须核对 Helm/卷/凭据实际状态后恢复 |
| 密钥/证书轮换 | 保存身份、caps、依赖者和秘密分发路径，按[CephX 迁移](03-rados.md#45-cephx-aes-到-aes256ktentacle-生产迁移合同)或 Dashboard TLS 任务分批执行 | 新凭据的正向/拒绝验证通过后再撤销旧身份；不要通过编辑 Secret 单方面改变 MON 认证 |
| 业务恢复 | 恢复前停止写入并隔离旧写入者，选择一致的应用、卷、对象和密钥恢复点，在新对象/卷演练 | 校验业务账本与摘要、确认 RPO 后切流；源数据保留到回切窗口结束。不能以 `git checkout` 或重装 Ceph 代替恢复 |
| 下线 | 先停止应用、完成可恢复备份、核实所有 PVC/映射/客户端及所有者，再走[Service 删除与集群销毁](02-cephadm.md#33-service-删除与整集群销毁) | 关闭 `ceph_install` 只跳过执行，删 Kubernetes namespace 也不代表安全销毁 Ceph；未经逐项授权不运行 zap/rm-cluster |

备份至少覆盖两层：业务数据（数据库原生备份或一致性卷/文件/对象备份，存放独立故障域），以及控制面恢复资料（FSID、库存、版本、spec、配置、认证/密钥与证书、MON 恢复材料）。`Service Spec` 只记录编排意图，不是 MON/auth/config-key 或业务备份；运行中直接复制 RocksDB 目录也不构成一致备份。资料包及恢复验证见[控制面恢复资料包](02-cephadm.md#346-控制面恢复资料包与恢复演练)。

## 按现象排障

先保存故障时刻、FSID、业务错误、Pod/PVC/OSD 对象和只读输出；以下存储命令在 bootstrap `ceph_cmd` 会话执行，`kubectl` 在控制机同一 KUBECONFIG 执行。

| 现象 | 最小检查与证据分叉 | 处置与恢复判据 |
| --- | --- | --- |
| `08` 在磁盘准入拒绝 | 比对资产表、by-id、SERIAL/WWN、挂载/分区和所有权标记 | 配错则修正声明；身份/数据未知交盘主，不清盘；确认后只重试 `08` |
| cephadm 不可执行或 remote daemon 不起 | 失败 task、`cephadm version`、Python/运行时、时间与 cephadm→主机 SSH | 修环境或固定制品；不覆盖系统 Python、不拷贝源码脚本替代；daemon 与 quorum 恢复后复验业务 |
| PVC Pending | `kubectl -n ceph-example describe pvc orders-data`；核对 StorageClass、Secret 名、FSID、CSI provisioner 事件 | 区分类名、认证、pool/容量和控制器；修所属层，等待 Bound，不强删 PVC |
| Pod 挂载失败 | Pod 事件、nodeplugin 日志、实际节点内核、MON/OSD 网络、key type | secure msgr2 或 aes256k 不支持时更新合格内核；RBD 同时查旧 VolumeAttachment 与旧写入者，先隔离再恢复 |
| PG inactive/incomplete/unfound | `ceph_cmd health detail`、`ceph_cmd pg stat`、`ceph_cmd osd tree` | 停止扩缩/升级等变更，按[RADOS 故障 Runbook](03-rados.md#41-monosdpg-故障恢复-runbook)处理；不以降低 min_size 或标记 lost 强行恢复 |
| 延迟高但 OSD 仍 up/in | `ceph_cmd osd perf`，对应主机 `iostat -x 1 5`，结合 slow ops、网络和恢复/scrub | 慢盘、拥塞、热点和恢复竞争分别证明；up 不是健康证明；处置后对照同业务负载、确认写入和数据摘要 |
| S3 403 / SignatureDoesNotMatch | 客户端时间、端点、SigV4、代理保留的签名头、身份/policy | 修时钟、签名或授权；禁止先放宽 bucket policy；GET/hash 与越权拒绝都恢复才关闭 |
| 监控 WARN 不消失 | 关联 `health detail` 与指标时间戳、active MGR、采集链；查真实 warning code | 采集修复不能消除真实磁盘/认证故障；原因解除并观察新样本，再撤回临时配置 |

主机层日志和 Ceph 层状态分开读取；诊断凭据脱敏。结束后撤回本次临时 flags、调试级别、限流与故障注入，复查配置实际值、PG、业务数据及告警；“命令已提交”不等于协调完成。

## 参数速查

主配置位置为 `clusters/$CLUSTER/config.yml`；设备变量位于同目录 `hosts`。下表是项目字段，Ceph 全量参数、配置优先级和 effective value 见[RADOS 配置系统](03-rados.md#2-配置系统先判断值从哪一层来)。

| 字段 | 类型与项目默认 | 生效、依赖与风险 |
| --- | --- | --- |
| `ceph_install` | 字符串 yes/no；no | 控制整个 `08`；改 no 不卸载 |
| `ceph_ver` / `ceph_image` | 精确版本/镜像；20.2.4 | 生成配置来自发行修订；不等于原地升级控制器 |
| `ceph_container_runtime` | auto/podman/docker；auto | 准备时选已有或发行版运行时；不要用它随意替换运行中的引擎 |
| `ceph_public_network` | 必填 CIDR，可逗号分隔 | bootstrap 网络；创建后改值须按 Ceph 网络迁移流程，不能当作普通热更新 |
| `ceph_cluster_network` | CIDR；空 | 复制网络可选；地址/路由/MTU 要真实存在 |
| `ceph_replication_size` | 整数≥2且≤OSD 主机数；3 | bootstrap 默认 pool 副本数，不批量修改旧池；故障域须另核对 |
| `ceph_monitoring_install` / `ceph_dashboard_install` | yes/no；yes | 创建时选择及监控协调；改 no 不承诺删除既有服务 |
| `ceph_rgw_install` / `ceph_rgw_port` | yes/no、TCP 端口；yes/8080 | 至少两个 RGW 主机；端口变更需同步代理和客户端；不自动配置外部 TLS |
| `ceph_csi_install` | yes/no；no | yes 依赖实际 Kubernetes、kubeconfig、合格内核和网络 |
| `ceph_csi_client_key_type` | aes256k/aes；aes256k | 既有 key type 不匹配时拒绝；轮换须同时覆盖 MON、Secret 和客户端 |
| `ceph_csi_legacy_aes_risk_accepted` | yes/no；no | aes 必须显式 yes；不消除已知安全风险 |
| `ceph_csi_namespace` | DNS label；ceph-csi | 名称由 FSID 所有权保护；改名不是迁移现有卷/Secret |
| `ceph_csi_rbd_pool` / `ceph_csi_cephfs_name` | 对象名；kubernetes-rbd / kubernetes-cephfs | 自动创建对象；改名会指向新对象，不搬迁旧数据 |
| `ceph_csi_rbd_storage_class` / `ceph_csi_cephfs_storage_class` | 类名；ceph-rbd / cephfs | 影响新 PVC；默认 Delete，不自动设置为集群默认类 |
| `ceph_csi_provisioner_replicas` | 整数≥2；3 | Helm 控制器副本，与数据副本无关 |
| `ceph_devices` / `ceph_device_ids` | 逗号列表；无默认盘 | 主机变量；生产只接受 `/dev/disk/by-id`，与 SERIAL/WWN 逐项对应。`by-path`、`/dev/sdX`、`/dev/vdX`、`/dev/nvmeXnY` 不能替代；授权盘会被接管 |
| `ceph_db_devices` / `ceph_db_device_ids` | 可选逗号列表；空 | 共享 DB 盘要单独核算故障域及容量，不与 data 重叠 |

## 版本与验证边界

官方依据为 [Ceph v20.2.4 文档源码](https://github.com/ceph/ceph/tree/v20.2.4/doc)、[Cephadm 安装](https://docs.ceph.com/en/tentacle/cephadm/install/)、[Cephadm OSD 设备服务](https://docs.ceph.com/en/tentacle/cephadm/services/osd/)、[Ceph-CSI v3.17.2](https://github.com/ceph/ceph-csi/tree/v3.17.2)；Ceph 官方 OSD 文档说明路径过滤在 Linux/HBA 重新枚举时可能变化，并单独讨论 NVMe 非旋转设备；滚动页面的示例以固定 tag 和本产品配置校正。本产品的更严格生产边界以 `roles/ceph/tasks/prepare.yml` 为准：只接受 by-id 并再次核对 SERIAL/WWN。

[专项矩阵](../../../tests/ceph-test-matrix.yaml)保留 Ceph 20.2.4 / CSI v3.17.1 / Kubernetes 1.33.6 的 28 项原 GA 运行记录，覆盖独立安装、幂等、四类业务路径、安全、慢盘/下线差异、故障后校验、升级、监控与清理。升级后的验收由原 GA 证据、官方兼容性与差异分析、必要补证共同组成；原记录保留运行身份，不因版本号变化而整体失效，也不要求全部重跑。

| 验收依据 | 当前组合的承接方式 |
| --- | --- |
| 原 GA 存储与恢复能力 | 未受影响断言继续复用专项矩阵证据，不重新执行故障、灾备、性能及长稳深测 |
| 官方兼容性及项目差异 | [组合评审](../../../upgrade/v1.36.6/evidence/combination-review.json)核对 CSI v3.17.2 的 Kubernetes 1.34–1.36 测试范围、五项 sidecar 精确配套及保留的项目 Chart 补丁；Ceph 引擎、数据格式和本跳角色模板未变 |
| 当前目标版本验收 | [UPG-09](../../../upgrade/v1.36.6/evidence/UPG-09.json)已接受上述复用与差异结论；[UPG-15](../../../upgrade/v1.36.6/evidence/UPG-15.json)完成本跳冻结范围的最终验收，保留既有 GA 深测 |

因此，当前声明范围延续完整 GA，并不存在仅因 CSI 版本变化就将整套 Ceph 置为待验收的要求。证据复用不改写原性能数据的测量版本、硬件和负载，也不冒称本跳重新执行了 Ceph 全套现场深测。后续版本、内核、拓扑或项目代码变化时，先核对官方变更及实际依赖，仅对受影响或新增断言补证，全部适用项闭合后交付。客户现场按上面的版本、身份、业务和恢复判据验收。

本手册新增的是既有产品路径的使用说明，未新增自动化能力；本次文档修订没有重跑现场。九模块中的上游功能不全部是 kubeauto 已封装功能，不能因能读到专题就默认已安装 NFS、SMB、iSCSI、NVMe-oF、multisite 或快照控制器。
