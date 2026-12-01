# Ceph 部署与业务使用实例：六台 KVM 存储主机接入 Kubernetes

本例面向实施与运维人员，使用 kubeauto **v0.1.10 / Kubernetes v1.36.6 / Ceph 20.2.4 / Ceph-CSI v3.17.2**，从 `kubecli new` 生成的 `hosts`、`config.yml` 走到业务卷可写、可重新挂载、可判断健康。需要具备 Linux 磁盘、SSH、Kubernetes Pod/PVC 基础；第一次接触 Ceph 可先读[技术白皮书的产品与技术体系](technical-whitepaper.md#产品与技术体系)。

地址、主机名、磁盘 SERIAL、StorageClass 名和最终参数来自 2026-12-01 的实际部署。客户复用时必须替换为自己的资产清单，并逐盘确认；复制本例地址不会获得对任何磁盘的接管授权。磁盘一旦被接收为 OSD，其空间将用于 Ceph 数据，不能再作为普通业务盘挂载。

## 目录与使用路线

- [环境与请求路径](#环境与请求路径)：了解机器、角色、容量和部署边界。
- [磁盘身份怎么选](#磁盘身份怎么选)：区分物理盘、virtio 与 NVMe，确认路径和身份。
- [准备两个配置文件](#准备两个配置文件)：完整 `hosts`、Ceph 配置及参数关联。
- [安装与健康判断](#安装与健康判断)：新建与已有 Kubernetes 分路执行。
- [业务卷从创建到重新挂载](#业务卷从创建到重新挂载)：RBD、CephFS 示例及清理。
- [异常时在哪里停止](#异常时在哪里停止)：身份、调度、镜像、内核和健康故障。
- [进入生产后的变更](#进入生产后的变更)：维护、迁移、换盘与恢复入口。
- [验证范围与依据](#验证范围与依据)：本例实际证明了什么。

## 环境与请求路径

### 主机与服务

控制机 `192.168.122.243` 的产品目录为 `/usr/local/kubeauto`，集群目录为 `clusters/k8s-dev`；它同时提供已准备好的内网镜像缓存。Kubernetes 保留原选定的四节点布局：

| 主机地址 | Kubernetes 名称 | 角色与说明 |
| --- | --- | --- |
| 192.168.122.243 | master-01 | 控制机、etcd、控制平面、镜像缓存 |
| 192.168.122.246 | master-02 | 控制平面 |
| 192.168.122.210 | worker-01 | 可调度工作节点，本例业务卷消费者 |
| 192.168.122.193 | worker-02 | 可调度工作节点 |

四节点实际为 Rocky Linux 9.8、内核 `5.14.0-687.10.1.el9_8.0.1.x86_64`、containerd 2.3.7；两个 master 为 `Ready,SchedulingDisabled`，两个 worker 为 `Ready`。是否支持 Ceph 安全客户端由实际内核能力探测决定，不能只比较内核主版本号。

| 存储主机地址 | 实际短主机名 | 服务分工 | 三块数据盘 SERIAL |
| --- | --- | --- | --- |
| 192.168.122.135 | es-dr-135 | bootstrap、MON、MGR、OSD、RGW | serial-ceph-01-d1 / d2 / d3 |
| 192.168.122.40 | es-dr-40 | MON、MGR、OSD、RGW | serial-ceph-02-d1 / d2 / d3 |
| 192.168.122.72 | es-dr-72 | MON、OSD | serial-ceph-03-d1 / d2 / d3 |
| 192.168.122.212 | es-data-212 | OSD | serial-mceph-01-d1 / d2 / d3 |
| 192.168.122.165 | rocky9-worker1 | OSD | serial-mceph-02-d1 / d2 / d3 |
| 192.168.122.238 | rocky9-worker2 | OSD | serial-mceph-03-d1 / d2 / d3 |

表中的 `d2 / d3` 均延续同一行的完整前缀，例如第二台的第二块盘是 `serial-ceph-02-d2`。完整值见后文 `hosts`，不要把缩写写入配置。`rocky9-worker1` 等是存储 VM 的真实主机名，与 Kubernetes 的 `worker-01` 是不同机器，不需要为统一命名而改名。

MON 保存集群映射并形成仲裁，MGR 负责管理协调，OSD 保存数据，RGW 提供对象接口。bootstrap 是首次建立 Ceph 与管理入口的主机；它不是所有业务 I/O 的中转点。CephFS 的 MDS（文件元数据服务）由产品在启用 CephFS 接入时配置，本例最终有两个 MDS daemon，不另建 `[ceph_mds]` 组。

```mermaid
flowchart LR
    CFG["控制机 .243：hosts 与 config.yml"] --> CLI["kubecli：配置与编排"]
    CLI --> ADM["Ceph 主机：cephadm / Podman"]
    CLI --> CSI["Kubernetes：Ceph-CSI"]
    PVC["业务 PVC：ceph-rbd / cephfs"] --> CSI
    CSI --> CEPH["MON / MGR：发现与卷管理"]
    APP["worker 上的业务 Pod"] --> CLIENT["节点内核：RBD / CephFS 客户端"]
    CLIENT --> OSD["六台存储主机：18 个 OSD"]
    CLIENT --> MDS["CephFS MDS：文件元数据"]
    ADM --> CEPH
    ADM --> OSD
```

图中配置入口负责声明、安装与协调；PVC 通过 CSI 创建后端卷，业务挂载后的数据由节点客户端直接访问 Ceph。CephFS 另向 MDS 请求文件元数据，文件内容仍写到 OSD。因此控制机上的镜像仓不可用会影响拉取与重建，却不等于所有已挂载卷立刻停止 I/O；具体可用性还取决于节点、仲裁和存储副本。

### 可以照用的部分与需要重新规划的部分

- 本例有 18 块各 100 GiB 的数据盘，原始容量 1800 GiB；三副本下数据容量的简单理论上限约为 600 GiB，尚未扣除元数据、分配开销、水位与恢复余量。RBD、CephFS、RGW 共用这批 OSD，不能各自都按 600 GiB 承诺容量。
- Ceph public 网络为 `192.168.122.0/24`，未分离 cluster 网络；客户端流量和副本恢复共享网络。生产需按吞吐、时延、重建峰值规划独立或共享网络及隔离策略。
- Ceph 的 host 故障域看到六台 VM；VM 可能位于同一物理宿主机或共用后端存储。三副本不自动获得三个物理故障域，更不等于独立备份。
- Kubernetes 只有一个 etcd 成员。本例可以验证存储接入，不能把两个 master 解读成完整 Kubernetes 高可用；生产控制面、etcd、负载均衡与镜像仓冗余按主产品规划。
- 两个可调度 worker 对应每类 CSI provisioner 两副本。生产选择三副本时，至少准备三个满足其调度条件的节点，不能仅增加数字。

容量、故障域和备份的选型依据见[可靠性与故障域](technical-whitepaper.md#可靠性与故障域)、[容量性能与观测](technical-whitepaper.md#容量性能与观测)。本例不提供物理磁盘性能或客户 SLA 承诺。

## 磁盘身份怎么选

### 本例：保留 virtio，给虚拟盘提供稳定 SERIAL

初始 KVM 虚拟盘只有 `/dev/vdb` 与 `/dev/disk/by-path/...`，没有 SERIAL/WWN，不能满足当前产品的磁盘准入。虚拟化管理员为每块数据盘添加唯一、持久的 serial 后，客体内实际出现：

```text
/dev/disk/by-id/virtio-serial-ceph-01-d1 -> ../../vdb
/dev/disk/by-id/virtio-serial-ceph-01-d2 -> ../../vdc
/dev/disk/by-id/virtio-serial-ceph-01-d3 -> ../../vdd
```

第一块盘的 `lsblk -dn -o SERIAL /dev/vdb` 实际值为 `serial-ceph-01-d1`。因此 `ceph_devices` 填完整 by-id 路径，`ceph_device_ids` 填这个 SERIAL，**不带**路径中的 `virtio-` 前缀。磁盘重启后即使内核枚举名变化，稳定链接仍应指向同一虚拟盘；产品还会再次比较 SERIAL/WWN，避免“路径存在但已指向另一盘”。

不必为了取得 WWN 而把 virtio 改为 SATA 或 SCSI。libvirt 对磁盘支持 `<serial>`，virtio-blk 可向客体报告 serial；切换总线会改变驱动、枚举与设备路径，且选择 SCSI 本身不会凭空生成唯一身份。由虚拟化管理员在持久域定义中设置 serial，按其变更流程决定是否需要关机生效，再在客体盘点。示意配置只展示身份字段，不是可直接覆盖整份虚拟机 XML 的模板：

```xml
<disk type='file' device='disk'>
  <!-- 保留平台原有 driver、source、target、address 等字段 -->
  <serial>serial-ceph-01-d1</serial>
</disk>
```

SERIAL 是虚拟化平台提供的身份，不是不可伪造的硬件证明。克隆 VM、迁移、重新挂接和恢复快照时必须保留正确磁盘与 serial 的配对，克隆出的新盘要分配新身份；不能给不同磁盘复用同一 serial。本例只重启一台代表存储主机验证了稳定性，未执行跨宿主机迁移。

### 其它客户场景

| 场景 | 路径与 ID 的选法 | 必须核对的边界 |
| --- | --- | --- |
| 物理 SATA/SAS/FC 整盘 | 选择实际存在的 `by-id/wwn-*`、`ata-*` 或 `scsi-*`，ID 填同一盘 `lsblk` 的 SERIAL 或 WWN | 路径文本不必等于 ID；WWN 格式如有 `0x` 前缀，以实际 `lsblk` 值为准，逐盘核对资产与解析目标 |
| KVM virtio 虚拟盘 | 本例 `by-id/virtio-*` + 平台提供的稳定 SERIAL | 同一资产生命周期保持身份；虚拟化底层的数据保护与故障域另行规划 |
| 虚拟 SCSI/SATA 或透传盘 | 用客体实际生成的 by-id，配合客体读到的 SERIAL/WWN | 不能只因换了总线就认为合格；仍核对驱动、持久配置与迁移行为 |
| NVMe 单 namespace | 优先实际存在且唯一的 `by-id/nvme-eui.*` 等 namespace 稳定链接；ID 仍取 `lsblk` 的 SERIAL/WWN | `/dev/nvme0n1` 是枚举名。只有 EUI 链接、但 SERIAL/WWN 均为空时，当前产品仍无法准入 |
| NVMe 多 namespace | 每个 namespace 分别核对 by-id、namespace 身份、容量及 `lsblk` 的 SERIAL/WWN | 控制器 SERIAL 可能被多个 namespace 共用，不能单靠它证明唯一性；需能区分 namespace 的实际身份。没有足够身份时停止，不编造 ID |
| 只有 by-path 或 sdX/vdX/nvmeXnY | 当前生产入口不接受 | by-path 是访问拓扑，槽位和控制器变化可改变目标；内核名是枚举结果，均不能替代设备身份 |
| multipath、LVM/dm 映射或分区 | 不属于本例当前生产 OSD 整盘入口 | by-id 链接最终仍须满足角色的 `TYPE=disk` 及无外来 holder 等条件；不能靠改链接名称绕过 |

上游 Ceph 能接受的通用设备路径比 kubeauto 生产准入更广。这里的限制来自本产品在 cephadm 前执行的所有权保护。物理 WWN 与 NVMe 是配置选择说明，本次现场实际覆盖的是 virtio SERIAL，不把未运行的硬件场景写成实测。

### 写配置前逐盘只读核对

在**对应存储主机**执行；以下示例仅针对 `.135` 第一块盘，其余 17 块按资产表逐盘替换。首次安装前要求盘主明确授权整盘接管，同时确认没有分区、文件系统、swap、挂载及外来 holder：

```bash
device=/dev/disk/by-id/virtio-serial-ceph-01-d1
readlink -f -- "$device"
lsblk -o PATH,TYPE,SIZE,RO,FSTYPE,MOUNTPOINTS,MODEL,SERIAL,WWN "$device"
udevadm info --query=property --name="$device"
wipefs --no-act "$device"
swapon --show
resolved=$(readlink -f -- "$device")
ls -l "/sys/class/block/${resolved##*/}/holders/"
findmnt -n -o SOURCE /
```

本例安装前解析到 `/dev/vdb`、`TYPE=disk`、100 GiB、`RO=0`、SERIAL 与资产表一致，数据盘无分区、签名或挂载；系统盘 `/dev/vda` 及其 LVM 根卷排除。磁盘显示空闲不等于已取得盘主授权。

安装后 OSD 会创建 LVM/BlueStore 状态，此时不能再要求它“空盘”。产品按已登记 FSID 校验所属 OSD；不要清理这些签名来让初始检查通过。路径、身份或所有权不明时停在这里，保留输出交盘主核实。

## 准备两个配置文件

### 选择集群目录并保存原配置

以下控制机命令均在 `/usr/local/kubeauto` 执行。**本次 `k8s-dev` 已由用户创建，直接使用，不再运行 `new`。** 新客户只有在同名目录不存在时才执行：

```bash
cd /usr/local/kubeauto
kubecli new k8s-dev
```

`new` 只生成配置，不代表集群已安装。以后修改实际集群目录中的文件，修改仓库模板不会追改它。已有 Kubernetes 要接入时保留现有集群名、Kubernetes inventory、kubeconfig、证书及其它生成配置，禁止用本例全文件替换现有配置。

在选定的集群目录上保存受限备份，再编辑：

```bash
cd /usr/local/kubeauto
example_backup="/root/k8s-dev-config-$(date +%Y%m%dT%H%M%S)"
install -d -m 0700 "$example_backup"
cp -p clusters/k8s-dev/hosts clusters/k8s-dev/config.yml "$example_backup/"
chmod 0600 "$example_backup/hosts" "$example_backup/config.yml"
```

配置备份用于恢复声明，不包含 Ceph 数据，也不能代替业务备份或 etcd 恢复点。失败时先区分配置写错与已创建资源；恢复文件不会自动撤销磁盘接管或删除后端卷。

### `hosts`：机器、服务角色与磁盘所有权

下面是本例最终库存的有效内容，保留空组以兼容生成模板。新环境可以按此理解布局；已有集群只补 Ceph 组及确有需要的主机变量。

```ini
[etcd]
192.168.122.243

[kube_master]
192.168.122.243 k8s_nodename='master-01'
192.168.122.246 k8s_nodename='master-02'

[kube_node]
192.168.122.210 k8s_nodename='worker-01'
192.168.122.193 k8s_nodename='worker-02'

[ceph]
192.168.122.135 ceph_hostname='es-dr-135' ceph_devices='/dev/disk/by-id/virtio-serial-ceph-01-d1,/dev/disk/by-id/virtio-serial-ceph-01-d2,/dev/disk/by-id/virtio-serial-ceph-01-d3' ceph_device_ids='serial-ceph-01-d1,serial-ceph-01-d2,serial-ceph-01-d3' ansible_python_interpreter=/usr/bin/python3.12
192.168.122.40 ceph_hostname='es-dr-40' ceph_devices='/dev/disk/by-id/virtio-serial-ceph-02-d1,/dev/disk/by-id/virtio-serial-ceph-02-d2,/dev/disk/by-id/virtio-serial-ceph-02-d3' ceph_device_ids='serial-ceph-02-d1,serial-ceph-02-d2,serial-ceph-02-d3' ansible_python_interpreter=/usr/bin/python3.12
192.168.122.72 ceph_hostname='es-dr-72' ceph_devices='/dev/disk/by-id/virtio-serial-ceph-03-d1,/dev/disk/by-id/virtio-serial-ceph-03-d2,/dev/disk/by-id/virtio-serial-ceph-03-d3' ceph_device_ids='serial-ceph-03-d1,serial-ceph-03-d2,serial-ceph-03-d3' ansible_python_interpreter=/usr/bin/python3.12
192.168.122.212 ceph_hostname='es-data-212' ceph_devices='/dev/disk/by-id/virtio-serial-mceph-01-d1,/dev/disk/by-id/virtio-serial-mceph-01-d2,/dev/disk/by-id/virtio-serial-mceph-01-d3' ceph_device_ids='serial-mceph-01-d1,serial-mceph-01-d2,serial-mceph-01-d3' ansible_python_interpreter=/usr/bin/python3.12
192.168.122.165 ceph_hostname='rocky9-worker1' ceph_devices='/dev/disk/by-id/virtio-serial-mceph-02-d1,/dev/disk/by-id/virtio-serial-mceph-02-d2,/dev/disk/by-id/virtio-serial-mceph-02-d3' ceph_device_ids='serial-mceph-02-d1,serial-mceph-02-d2,serial-mceph-02-d3' ansible_python_interpreter=/usr/bin/python3.12
192.168.122.238 ceph_hostname='rocky9-worker2' ceph_devices='/dev/disk/by-id/virtio-serial-mceph-03-d1,/dev/disk/by-id/virtio-serial-mceph-03-d2,/dev/disk/by-id/virtio-serial-mceph-03-d3' ceph_device_ids='serial-mceph-03-d1,serial-mceph-03-d2,serial-mceph-03-d3' ansible_python_interpreter=/usr/bin/python3.12

[ceph_bootstrap]
192.168.122.135

[ceph_mon]
192.168.122.135
192.168.122.40
192.168.122.72

[ceph_mgr]
192.168.122.135
192.168.122.40

[ceph_osd]
192.168.122.135
192.168.122.40
192.168.122.72
192.168.122.212
192.168.122.165
192.168.122.238

[ceph_rgw]
192.168.122.135
192.168.122.40

[harbor]

[ex_lb]

[chrony]

[all:vars]
SECURE_PORT="6443"

CONTAINER_RUNTIME="containerd"

CLUSTER_NETWORK="calico"

PROXY_MODE="ipvs"

SERVICE_CIDR="10.68.0.0/16"

CLUSTER_CIDR="172.20.0.0/16"

NODE_PORT_RANGE="30000-32767"

CLUSTER_DNS_DOMAIN="cluster.local"

bin_dir="/usr/local/bin"

base_dir="/usr/local/kubeauto"

cluster_dir="{{ base_dir }}/clusters/k8s-dev"

ca_dir="/etc/kubernetes/ssl"

k8s_nodename=''

ansible_user=root

ansible_python_interpreter=/usr/bin/python3.12
```

如何理解这些字段：

| 字段或组 | 本例含义 | 关联与影响 |
| --- | --- | --- |
| 行首 IP | Ansible 的 inventory 主机身份，同时作为连接地址 | 在服务组重复引用时必须用同一身份，不能一处写 IP、一处另写别名导致成为两台主机 |
| `ansible_host` | 本例直接以 IP 为身份，因此省略 | 使用 `ceph-a ansible_host=192.168.122.135` 时，后续角色组重复 `ceph-a`，而不是 IP；不要同时保留原 IP 主机形成重复声明 |
| `ceph_hostname` | 远端实际短主机名，如 `es-dr-135` | 必须等于事实探测的 `ansible_hostname`；作为 cephadm 主机身份与 OSD placement，不能当作任意显示名 |
| `ceph_devices` | 被接管的整块数据盘路径，逗号分隔 | 本例每台三块，每盘一个 OSD；顺序与 ID 配对，不是 glob，不写 `/dev/vd[bcd]` |
| `ceph_device_ids` | 前述每块盘的精确 SERIAL 或 WWN | 数量、顺序一一对应。路径正确但 ID 错误也会被拒绝；不能填 `ID_PATH` 或手工创造的标签 |
| `ceph_db_devices` / `ceph_db_device_ids` | 可选独立 BlueStore DB 设备及身份，本例未设置 | 不与数据盘重叠；共享 DB 盘会扩大故障影响面，需另算容量与寿命，详见[DB/WAL](02-cephadm.md#134-dbwalslots加密与-class) |
| `[ceph]` | 六台 Ceph 主机全集 | 服务角色组必须是其子集；不同组是同一批主机的角色选择 |
| `[ceph_bootstrap]` | `.135`，只设一个 | 首次建立与后续管理入口，不代表业务流量集中经过它 |
| `[ceph_mon]` / `[ceph_mgr]` | 三 MON 仲裁、两 MGR | 本产品要求奇数且至少三 MON、至少两 MGR；MGR 两个不表示同时有两个 active |
| `[ceph_osd]` / `[ceph_rgw]` | 六台存储、两台对象网关 | 不在 OSD 组的主机不声明数据盘；启用 RGW 时至少两个角色主机，但业务入口仍需规划 TLS/负载均衡 |
| `ansible_user` | SSH 管理账号，本例 root | 采用已有 BatchMode 密钥认证，不把密码或私钥写进库存 |
| `ansible_python_interpreter` | 本例 `/usr/bin/python3.12` | 远端执行 Ansible 模块的解释器；本例使用发行版提供的 Python，不替换系统默认解释器，客户应按实际已验收发行版选择 |
| `k8s_nodename` | Kubernetes Node 名称 | 与 Ceph 的 `ceph_hostname` 不同；本例存储与计算分离，不把 Ceph 主机加入 worker 组 |
| `SERVICE_CIDR` / `CLUSTER_CIDR` | Service `10.68.0.0/16`、Pod `172.20.0.0/16` | 不能与主机、Ceph 网络重叠；已有 Kubernetes 不借本次 Ceph 配置变更这些网段 |
| `base_dir` / `cluster_dir` | 产品目录与当前集群配置目录 | 集群名称、路径及 kubeconfig 必须指向同一部署；保留生成字段关系 |

例如第一台的第三条配对是：`virtio-serial-ceph-01-d3` 路径 ↔ `serial-ceph-01-d3` 身份。若列表顺序调换，必须两列同步调整；不能把三块盘只配一个 ID。

### `config.yml`：最终配置与阶段开关

以下列出本次最终全部 `ceph_` 字段。它们是现有 `config.yml` 中对应字段的替换值，**不是整份文件**；保留 `CLUSTER_NAME: k8s-dev`、其它产品字段与已生成版本，不追加同名键。

```yaml
ceph_install: "yes"
ceph_container_runtime: "podman"
ceph_ver: "20.2.4"
ceph_upgrade_source_ver: "20.2.3"
ceph_public_network: "192.168.122.0/24"
ceph_cluster_network: ""
ceph_replication_size: 3
ceph_monitoring_install: "yes"
ceph_dashboard_install: "yes"
ceph_rgw_install: "yes"
ceph_rgw_port: 8080
ceph_image: "192.168.122.243:5000/brinnatt/ceph:v20.2.4"
ceph_prometheus_image: "192.168.122.243:5000/brinnatt/ceph-prometheus:v3.6.0"
ceph_alertmanager_image: "192.168.122.243:5000/brinnatt/ceph-alertmanager:v0.28.1"
ceph_node_exporter_image: "192.168.122.243:5000/brinnatt/ceph-node-exporter:v1.9.1"
ceph_grafana_image: "192.168.122.243:5000/brinnatt/ceph-grafana:12.3.1"
ceph_csi_install: "yes"
ceph_csi_client_key_type: "aes256k"
ceph_csi_legacy_aes_risk_accepted: "no"
ceph_csi_ver: "v3.17.2"
ceph_csi_namespace: "ceph-csi"
ceph_csi_rbd_pool: "kubernetes-rbd"
ceph_csi_cephfs_name: "kubernetes-cephfs"
ceph_csi_rbd_storage_class: "ceph-rbd"
ceph_csi_cephfs_storage_class: "cephfs"
ceph_csi_provisioner_replicas: 2
ceph_csi_registrar_ver: "v2.16.0"
ceph_csi_provisioner_ver: "v6.2.0"
ceph_csi_attacher_ver: "v4.11.0"
ceph_csi_resizer_ver: "v2.1.0"
ceph_csi_snapshotter_ver: "v8.5.0"
```

| 参数 | 为什么这样选、会影响什么 |
| --- | --- |
| `ceph_install` | `yes` 才进入 Ceph 安装协调；改 `no` 不是卸载，不会回收已有 OSD 或数据 |
| `ceph_container_runtime` | 存储主机以 Podman 运行 cephadm daemon；与 Kubernetes 的 containerd 是两套运行面，不冲突 |
| `ceph_ver` / `ceph_image` | 固定 cephadm 与 Ceph daemon 的目标版本/镜像。本例新建 20.2.4，不在此例中发起升级 |
| `ceph_upgrade_source_ver` | 既有升级流程的来源约束，本例保留生成的 20.2.3；不表示本次先安装了旧版，不是触发升级的开关 |
| `ceph_public_network` | MON、OSD 对客户端通信所用 Ceph 网络 CIDR；须能从 Kubernetes 客户端到达，不是 Pod CIDR |
| `ceph_cluster_network` | 本例空字符串，复制/恢复共用 public 网络；填独立 CIDR 前先配好各存储主机网卡、路由、MTU、防火墙与带宽 |
| `ceph_replication_size` | 三副本；影响新建池的副本策略、可用容量和恢复流量。不能以降低副本数解决 nearfull，也不能把改值当成已验证的无损变更 |
| `ceph_monitoring_install` / 四个监控镜像 | 启用 cephadm 管理的 Prometheus、Alertmanager、Node Exporter、Grafana；不是 Kubernetes 中的监控栈。关闭开关不保证自动删除既有服务 |
| `ceph_dashboard_install` | 启用管理界面；账号、TLS 与访问控制仍需单独落实，不能仅因返回 URL 就视为可对外开放 |
| `ceph_rgw_install` / `ceph_rgw_port` | 两台主机部署对象网关，8080 是该网关端口；不自动创建业务 S3 用户、HTTPS 入口或多站点复制 |
| `ceph_csi_install` | 最终 `yes` 接入本集群；**首次仅安装 Ceph 时先设 `no`**，否则缺 kubeconfig 会失败。阶段路线见下一节 |
| `ceph_csi_client_key_type` | `aes256k`，要求实际客户端支持相应 CephX 密钥；与 secure msgr2 内核探测一起形成客户端准入 |
| `ceph_csi_legacy_aes_risk_accepted` | `no`，不允许以旧密钥例外绕过安全要求。内核探测失败先定位，不为了安装成功改成接受风险 |
| `ceph_csi_ver` / 五个 sidecar 版本 | 固定 CSI 与注册、供给、挂接、扩容、快照控制相关 sidecar 镜像；成套使用已接受组合，不单独追随 latest |
| `ceph_csi_namespace` | CSI 控制器、节点插件与相关配置/Secret 所在命名空间；不是业务 PVC 命名空间 |
| `ceph_csi_rbd_pool` | RBD 卷的后端池 `kubernetes-rbd`；与下方 StorageClass 名不是同一对象，不能因业务命名改变就直接换池 |
| `ceph_csi_cephfs_name` | 文件系统 `kubernetes-cephfs`；包含元数据与数据池，文件卷通过 CSI 使用该文件系统 |
| 两个 `*_storage_class` | 业务 PVC 选择 `ceph-rbd` 或 `cephfs`；不要给现有 PVC 简单改名或改后端以尝试迁移数据 |
| `ceph_csi_provisioner_replicas` | 每类 provisioner 设 2。本版 Chart 要求同类副本按 hostname 强制反亲和，两个可调度 worker 放不下第三个副本；改成 3 前需第三个合格节点 |

CSI 包含 snapshotter sidecar 不代表已经安装 Kubernetes 快照 CRD/controller，也不等于已有独立备份。相关机制见[从 PVC 到业务确认](technical-whitepaper.md#从-pvc-到业务确认)。

### 复用现有镜像缓存

本例 Ceph daemon 与监控镜像指向 `192.168.122.243:5000/brinnatt/...`；CSI 与业务演示镜像使用产品既有 `registry.talkschool.cn:5000/brinnatt/...`，由本例环境解析/配置访问同一缓存。不能只改 Ceph 的五个镜像字段，就认为 CSI 的仓库也随之改变。

控制机缓存已准备好，本次核对 Registry manifest 的 config digest 与已有本机镜像 ID 一致后直接复用，没有重下一套 Ceph 镜像。客户复用前由镜像管理员确认这两个地址的解析、端口、架构、固定 tag 与内容均可达。存储主机 Podman 的本例专用 HTTP 内网缓存声明为：

```toml
# /etc/containers/registries.conf.d/kubeauto-by-id-local-cache.conf
[[registry]]
location="192.168.122.243:5000"
insecure=true
```

该声明只放宽这个内网 Registry 的传输；客户生产优先使用受信 TLS 镜像仓与 CA。它与 Ceph 数据面的 secure msgr2 是不同通道，不要把 Registry 的 HTTP 选项解释为关闭 Ceph 加密，也不要全局关闭镜像 TLS 检查。缓存本身是本例单点，生产需规划恢复与冗余。镜像准备的通用入口见[制品准备](operations-manual.md#制品准备)。

## 安装与健康判断

### 先选择路线

| 当前状态 | 本次应走的入口 | 出口 |
| --- | --- | --- |
| 只有 `new` 生成的配置，还没有 Kubernetes | `ceph_csi_install: "no"` → `08` → Ceph 健康 → `ceph_csi_install: "yes"` 与 provisioner=2 → `90` | 新建本例四节点 Kubernetes 并接入已建 Ceph |
| 原 Kubernetes 已 Ready，有正确 kubeconfig | 保留 Kubernetes 配置，`ceph_csi_install: "yes"` → `08` | 只协调 Ceph/CSI，不重复运行全安装 `90` |
| 外来 Ceph、旧身份不符或盘已被其它业务使用 | 停止，查所有权与接管/迁移路径 | 本例不提供强行接管入口 |

`08` 是产品 Ceph 步骤，`90` 是全安装入口，只在本例选定的新建 Kubernetes 路线使用。执行前核对 `hosts` 的组、IP、真实短主机名、逐盘配对，`config.yml` 中开关、目标版本与集群名；先保存配置，再执行入口。不要为了得到“干净”状态重装已经就绪的 Kubernetes。

### 新建路线第一阶段：仅安装 Ceph

在控制机编辑 `clusters/k8s-dev/config.yml`，将 `ceph_csi_install` 暂设为 `"no"`，其它 Ceph 字段使用前文值；此时还没有 kubeconfig。确认部署授权、磁盘与镜像检查完成，然后执行：

```bash
cd /usr/local/kubeauto
kubecli setup k8s-dev 08
```

命令会准备主机、建立集群并提交服务声明。返回成功后仍需等待后台编排和数据恢复收敛；在 **bootstrap 主机 `192.168.122.135`** 以管理员执行以下只读核验：

```bash
CEPH_FSID=$(cat /etc/ceph/kubeauto-owned-fsid)
ceph_cmd() { /usr/local/sbin/cephadm shell --fsid "$CEPH_FSID" -- ceph "$@"; }
ceph_cmd fsid
ceph_cmd versions
ceph_cmd quorum_status --format json-pretty
ceph_cmd orch ps --refresh
ceph_cmd osd tree
ceph_cmd -s
ceph_cmd health detail
```

必须检查 FSID 与本部署记录一致、三个 MON 形成 quorum、18 个 OSD 全部 `up/in`、全部 PG 为 `active+clean`（可同时出现后台 `scrubbing`/`deep`）、最终 `HEALTH_OK`。`active+clean+scrubbing` 是健康校验过程，不是副本丢失；`degraded`、`undersized`、`inconsistent`、`repair`、持续 slow ops 或健康告警不能忽略。

本例门禁最多等待 30 分钟收敛；这不是承诺所有客户集群都应在 30 分钟内完成。超时即停止后续部署，保存 `health detail`、PG/OSD/编排状态，按异常表处理，不通过放宽健康条件签收。

回到控制机再执行一次正常 `kubecli setup k8s-dev 08`，核对同一 FSID 和同一 OSD ID/UUID，不应产生第二个集群。幂等是协调原有资源，部分 task 仍可能显示 changed。**本次已完成该验证，阅读本例无需再重复测试。**

### 新建路线第二阶段：建立 Kubernetes 并接入 CSI

在控制机恢复最终 `ceph_csi_install: "yes"`，确认 `ceph_csi_provisioner_replicas: 2`，保留用户原选四节点和其它生成参数：

```bash
cd /usr/local/kubeauto
kubecli setup k8s-dev 90
```

本例已完成安装并就绪；不要在当前保留环境再次执行此命令。已有 Ready Kubernetes 选择前表的 `08` 路线。

安装结束在控制机设置当前 shell 的上下文并检查：

```bash
cd /usr/local/kubeauto
export KUBECONFIG="$PWD/clusters/k8s-dev/kubectl.kubeconfig"
kubectl get nodes -o wide
kubectl -n ceph-csi get deploy,ds,pods -o wide
kubectl get storageclass ceph-rbd cephfs -o yaml
```

成功要求四节点版本精确为 v1.36.6 且 Ready、两类 provisioner 各 2 副本可用、节点插件达到其 DaemonSet 的期望就绪数，没有 Pending/拉取失败；两个 StorageClass 指向对应 CSI 驱动和本集群 FSID。`reclaimPolicy: Delete` 表示删除 PVC 后可删除后端卷，后文清理前必须理解它。

本例最终 Ceph FSID 为 `dd3cc2c2-836f-40d3-9802-aa3a8bde75bc`，MON 3、MGR 2、OSD 18、MDS 2、RGW 2，健康 `HEALTH_OK`；监控 daemon 也全部 running。FSID 是本例生成结果，客户新建会不同，**不得把此 FSID 写到客户配置中冒认同一集群**。

管理地址从 bootstrap 的 `ceph_cmd mgr services` 查询；Dashboard 的凭据、证书及角色按[Dashboard 模块](08-mgr-dashboard.md)管理，不打印管理密钥到共享终端或文档。RGW 8080 是部署端口，业务使用须按[对象存储与应用接入](operations-manual.md#对象存储与应用接入)创建最小权限用户和受保护端点；本次卷验证没有额外签收 S3 业务路径。

## 业务卷从创建到重新挂载

### 选择卷类型并创建演示资源

RBD 提供块卷，`ReadWriteOnce`（RWO）限制为单节点读写挂载，常用于数据库等单写者业务；它不是严格的单 Pod 排他锁。CephFS 提供文件卷，`ReadWriteMany`（RWX）允许多节点挂载，适合共享文件；多个写入者仍需应用自己处理并发与一致性。数据库是否可放共享文件系统取决于其官方要求，不由 RWX 标签保证。

以下是与实测相同的两类 1 GiB PVC 和同节点读写方式，演示 namespace 改为 `ceph-demo`，避免与已清理的验收对象混淆。它是可复用的客户操作示例，没有为改名再次跑现场。执行者须有创建该 namespace、PVC、Pod 的权限，并确认名称未被现有业务占用：

```bash
kubectl get namespace ceph-demo
```

只有明确返回 `NotFound` 才继续；网络、认证失败或已有对象都应停止。保存下面内容为 `ceph-demo.yaml`：

```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: ceph-demo
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: rbd-data
  namespace: ceph-demo
spec:
  accessModes: [ReadWriteOnce]
  storageClassName: ceph-rbd
  resources:
    requests:
      storage: 1Gi
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: cephfs-data
  namespace: ceph-demo
spec:
  accessModes: [ReadWriteMany]
  storageClassName: cephfs
  resources:
    requests:
      storage: 1Gi
---
apiVersion: v1
kind: Pod
metadata:
  name: storage-client
  namespace: ceph-demo
spec:
  nodeSelector:
    kubernetes.io/hostname: worker-01
  containers:
    - name: client
      image: registry.talkschool.cn:5000/brinnatt/busybox:1.37
      command: [sh, -c, "sleep 86400"]
      volumeMounts:
        - {name: rbd, mountPath: /rbd}
        - {name: cephfs, mountPath: /cephfs}
  volumes:
    - name: rbd
      persistentVolumeClaim:
        claimName: rbd-data
    - name: cephfs
      persistentVolumeClaim:
        claimName: cephfs-data
```

`storageClassName` 选择的是前文配置生成的类名；没有依赖默认 StorageClass。`worker-01` 是本例已合格节点，客户替换为自己的合格节点或按业务调度策略去掉该选择器。演示程序空闲等待 24 小时，仅用于手工验证，不是长期运行的业务 Deployment。

```bash
kubectl apply -f ceph-demo.yaml
kubectl -n ceph-demo wait --for=condition=Ready pod/storage-client --timeout=15m
kubectl -n ceph-demo get pvc,pod -o wide
```

两个 PVC 应为 `Bound`、Pod Ready；超时停止写入，按异常表检查事件，不能仅凭 PVC Bound 断定挂载和业务 I/O 正常。

### 写入并保存可复验的摘要

在控制机执行。该标记专用于演示，不覆盖任何已有业务文件：

```bash
kubectl -n ceph-demo exec storage-client -- sh -ceu \
  'printf %s "ceph-demo-v1366" | tee /rbd/marker /cephfs/marker >/dev/null; sync'
printf %s 'ceph-demo-v1366' | sha256sum
kubectl -n ceph-demo exec storage-client -- sha256sum /rbd/marker /cephfs/marker
```

两个文件摘要都应等于本地 `printf` 生成的预期摘要。`sync` 使演示写入落到文件系统同步路径，但不等同于验证任意数据库事务、断电一致性或异地备份。本例实测使用验收 run ID 作为标记，两个卷摘要均为 `6c9dd3e40f4b77fd1c5fd2f5a7bf80f4948a7133ab70c4d8250f30afab6b1089`；这里演示字符串不同，预期摘要也应重新计算。

### 只重建 Pod，保留 PVC

```bash
kubectl -n ceph-demo delete pod storage-client --wait=true
kubectl apply -f ceph-demo.yaml
kubectl -n ceph-demo wait --for=condition=Ready pod/storage-client --timeout=15m
kubectl -n ceph-demo exec storage-client -- sha256sum /rbd/marker /cephfs/marker
```

只删除 Pod，不删除 PVC。新 Pod 挂回原卷后摘要应保持一致，证明数据不依附于旧容器可写层。挂载失败或摘要不一致时停止业务写入，保留 PVC、PV、事件和原始数据，不通过删 PVC 重建来“修好”。此示例单 Pod 挂载 RWX 卷不等于多节点并发语义验证。

本次另外实际重启了存储主机 `.135`，验证 boot ID 已变化、磁盘身份与 OSD ID/UUID、FSID 保持，之后重建消费者，两卷摘要仍一致。此事实可用于理解恢复路径；它不是要求客户在首次部署教程中额外执行生产重启。

### 演示结束后只清理自己的对象

本例两个 StorageClass 的回收策略为 `Delete`。**删除演示 PVC/namespace 会触发后端卷与数据回收**；确认数据不再需要且 namespace 中只有本次演示对象后才执行。生产数据先按备份恢复流程保护，不能照抄删除。

```bash
kubectl -n ceph-demo get pvc,pods
rbd_demo_pv=$(kubectl -n ceph-demo get pvc rbd-data -o jsonpath='{.spec.volumeName}')
cephfs_demo_pv=$(kubectl -n ceph-demo get pvc cephfs-data -o jsonpath='{.spec.volumeName}')
test -n "$rbd_demo_pv" && test -n "$cephfs_demo_pv"
kubectl get pv "$rbd_demo_pv" "$cephfs_demo_pv"
```

先核对两个 PV 的 claimRef 指向 `ceph-demo` 对应 PVC、策略为 Delete；只有核对成功才继续：

```bash
kubectl delete namespace ceph-demo --wait=true --timeout=10m
kubectl wait --for=delete "pv/$rbd_demo_pv" --timeout=10m
kubectl wait --for=delete "pv/$cephfs_demo_pv" --timeout=10m
```

成功是 namespace 与两 PV 都消失，Ceph 仍健康。若卡在 Terminating，保留 CSI 与回收事件检查原因，不直接移除 finalizer。本次验收 namespace `ceph-by-id-qualification` 与其两 PV 已按此边界清理；实际 Kubernetes/Ceph 集群、缓存及正式配置保留。

## 异常时在哪里停止

| 现象 | 最小证据与原因分叉 | 处理、恢复与复验 |
| --- | --- | --- |
| `08` 拒绝路径或身份 | 在对应存储主机对同一路径读取 `readlink -f`、`lsblk`、`udevadm`，对照资产与 hosts 顺序 | 配错则恢复正确配对；没有身份交虚拟化管理员补齐；盘上有外来数据停止。禁止用测试例外、伪造 by-id 或擦盘绕过，确认后只重试 `08` |
| 主机名/FSID 所有权不符 | 对照实际短 hostname、`ceph_hostname`、原部署 FSID 和 `/var/lib/ceph` 状态 | 不把外来集群当空白主机；确认属于本部署后修正声明，外来资源转迁移方案，不删所有权标记试装 |
| 第三个 provisioner Pending | 控制机 `kubectl -n ceph-csi describe pod <实际Pod名>`，检查调度事件、节点 cordon/taint、hostname 反亲和 | 本例仅两个 worker，使用副本 2 后正常 `08` 协调；若生产要求 3，增加第三个合格节点。不要删除强制反亲和或随意开放 master 调度 |
| ImagePullBackOff / cephadm 拉镜像失败 | 对照具体 daemon/Pod 的镜像地址；检查 `.243:5000` 与 `registry.talkschool.cn:5000` 的解析、连通、CA、manifest 和架构 | 修复缓存/信任与访问链后重试受影响入口；保留已有缓存，不因客户端拉取失败就重建全部镜像 |
| secure msgr2 / aes256k 探测失败 | 保存产品内核探测输出，核对实际 OS、内核、模块及目标客户端 | 采用该版本明确兼容的内核/OS 路线后重试；不降低密钥类型或接受旧加密风险来换通过 |
| `MON_CLOCK_SKEW` | bootstrap `ceph_cmd health detail`，相关主机 `chronyc tracking`、`chronyc sources -v` | 修复时间源并等待警告消失，不调大阈值掩盖。本例重启后有瞬态警告，最终等到 HEALTH_OK 才通过 |
| OSD/PG 在部署后未收敛 | 查看 `ceph_cmd orch ps --refresh`、`ceph_cmd osd tree`、`ceph_cmd health detail` 与故障主机 systemd 日志 | 仲裁配置更新可能触发 daemon 重配置；瞬态恢复需观察。持续失败、数据不一致或超时即停止后续阶段，按[Cephadm 诊断](02-cephadm.md#29-故障诊断先找控制层再找实例层)定位，不能把持续重启当正常 |
| PVC Pending、Pod 挂载失败 | `kubectl -n ceph-demo describe pvc rbd-data`、`describe pod storage-client`，对应 CSI 日志，Ceph 健康 | 区分供给、调度、凭据、网络和节点客户端；保留 PVC 与数据，修复后重新等待 Ready、读回摘要 |
| 已写文件摘要不符 | 停止写入，保存预期值、读回值、PVC/PV 身份、事件与后端健康 | 不重建空卷掩盖错误；按业务一致性与备份流程在隔离目标恢复，摘要和业务检查通过后才切流 |

日志可包含连接信息与秘密，分享前脱敏；不要在诊断中输出 keyring、CSI Secret 或 kubeconfig 凭据。配置错误且尚未创建资源时可恢复保存的两文件；资源已部分创建时先检查当前状态与所有权，再协调修正后的声明，不能用恢复文件冒充完整回滚。

## 进入生产后的变更

| 任务 | 本例带来的判断 | 后续操作入口 |
| --- | --- | --- |
| 单主机维护 | 三 MON 中一次维护一台仍需先核对仲裁、健康与恢复余量；不要同时重启多个角色主机 | [主机维护](02-cephadm.md#342-主机维护)，维护后复核 by-id/ID、OSD、quorum、PG、CSI 与业务摘要 |
| VM 迁移或重新挂盘 | 稳定 SERIAL 必须跟随正确虚拟盘；迁移后的网络、时钟与物理故障域也可能变化 | 迁移前保存平台盘映射与身份表，按维护窗口单台操作；迁移后重新只读盘点，身份不明立即停止后续批次。本次未实测迁移 |
| 更换坏盘 | 新盘应有新身份；沿用旧 serial 冒充原盘会破坏资产与所有权核验 | [故障盘替换](02-cephadm.md#343-故障盘替换)，确认可安全移除、恢复余量、授权新盘并更新两列配对，不运行清盘命令猜测修复 |
| 扩容 | 新主机/新盘需重新授权，新增容量会触发数据重分布 | [新增主机与容量](02-cephadm.md#341-新增主机与容量)，批次观察，故障域和 DB 盘同时核算 |
| 备份恢复 | 副本用于可用性，误删会复制到各副本；Delete 回收也不是备份 | [生产变更与数据保护](operations-manual.md#生产变更与数据保护)，独立保存数据、配置、密钥和恢复点，先隔离恢复演练再切流 |
| 后续升级 | 当前正常入口的证据与原功能 GA、升级兼容证据合用；按官方差异补受影响项 | [版本升级](02-cephadm.md#344-版本升级)、[修改验证与发行](development-manual.md#修改验证与发行)，不得把换版本或切分支当成数据降级方案 |

上线记录至少包含批准的磁盘身份表、最终两配置文件的受限备份、Ceph FSID、节点与组件版本、健康/容量/业务校验结果、备份恢复点及责任人。本例现场结果可指导配置，不代替客户现场的容量、故障域、安全入口和应用恢复验收。

## 验证范围与依据

本次使用已发布 kubeauto v0.1.10 的实际 CLI、原 Ceph role 和预下载镜像，没有修改产品实现。补齐七阶段：环境/身份与缓存核对、真实入口拒绝错误 SERIAL、正常 18 OSD 安装、重复执行保持身份、Kubernetes/CSI 两类卷读写、代表存储节点重启后的身份与数据复验、限定对象回收与最终健康核验。全部通过，并通过持久化退出码、成功标记与执行快照摘要的独立证据检查。

原 Ceph 28 项 GA 与 v1.36.6 已接受的升级适用性证据继续按原运行身份复用。本次新增的是正常生产 by-id/SERIAL 入口的现场闭环，没有把历史测试映射盘例外当成真实 WWN 验收，也没有重跑无关备份、性能或全部故障场景。本次覆盖 virtio SERIAL；物理 WWN、NVMe、跨宿主机迁移、RWX 多节点并发和新 S3 业务没有由本次新增实测签收。

官方依据与项目边界：

- [Ceph v20.2.4 OSD 服务](https://github.com/ceph/ceph/blob/v20.2.4/doc/cephadm/services/osd.rst)：设备准入、路径选择与 OSD 声明；[设备源码](https://github.com/ceph/ceph/blob/v20.2.4/src/ceph-volume/ceph_volume/util/device.py)解析普通设备链接到实际块设备，by-id 与 WWN 不是不同存储引擎。
- [libvirt 磁盘定义](https://libvirt.org/formatdomain.html#hard-drives-floppy-disks-cdroms)：平台磁盘 serial/wwn 字段与总线约束。virtio SERIAL 是本例真实可用路径，不能由“没有 WWN”推导为必须换总线。
- [Ceph PG 状态](https://github.com/ceph/ceph/blob/v20.2.4/doc/rados/operations/pg-states.rst)：区分正常后台 scrub 与不健康 PG。
- [Ceph-CSI v3.17.2 RBD 示例](https://github.com/ceph/ceph-csi/blob/v3.17.2/examples/rbd/storageclass.yaml)、[CephFS 示例](https://github.com/ceph/ceph-csi/blob/v3.17.2/examples/cephfs/storageclass.yaml)：StorageClass 的池/文件系统、凭据、挂载与回收语义。实际部署值以 kubeauto 当前配置和模板为准。

需要进一步理解时，按问题进入[运维手册](operations-manual.md)、[技术白皮书](technical-whitepaper.md)、[开发手册](development-manual.md)及[九模块索引](../README.md)，无需在本例重新拼装底层命令。
