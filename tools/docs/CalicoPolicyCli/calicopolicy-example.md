# CalicoPolicyCli 实例：限制监控端口并验证允许与拒绝

[使用手册与调优场景](README.md) · [工具导航](../../README.md)

面向 Kubernetes/Calico 平台管理员。本例只允许监控网访问节点 9100，保留管理链路；另给出普通 Pod 入口隔离的独立路线。完成标准包括策略读回、允许端成功、非允许端被拦以及原管理/业务访问正常。

- [选择流量层与执行器](#1-选择流量层与执行器)
- [准备和变更前基线](#2-准备和变更前基线)
- [节点端口变更](#3-节点端口变更)
- [数据面验收与撤回](#4-数据面验收与撤回)
- [普通 Pod 的独立路线](#5-普通-pod-的独立路线)
- [已有端点、etcd 和两层组合](#6-已有端点etcd-和两层组合)
- [故障出口与验证范围](#7-故障出口与验证范围)

## 1. 选择流量层与执行器

主机 IP/hostNetwork 服务选 host；普通 Pod 选 pod；两条路径同端口都需要限制才选 both。host 使用 Calico 的全局策略（GNP）和主机端点（HEP）；pod 使用 Kubernetes NetworkPolicy。选错层可能命令成功却没有保护目标。

| 现场 | 本页路线 | API 与凭据 |
| --- | --- | --- |
| Calico CRD 数据存储，节点 9100 | 第 2～4 节，`--executor kubectl` | kubeconfig 指定 context，有 GNP/HEP 权限 |
| Calico etcd 数据存储，节点 9100 | 第 6 节替换执行器 | 匹配版本 calicoctl、真实 datastore 配置和证书 |
| 普通 Pod 8080 | 第 5 节，固定 kubectl | 指定 namespace、有 NetworkPolicy 权限 |

工具不安装 Calico。源码用 Python 3.8+ 标准库，冻结程序仍需外部 kubectl/可选 calicoctl。全局 context/executor/客户端路径/日志参数写在子命令前。context 不控制 calicoctl.cfg 的 etcd 端点，须单独核对。

## 2. 准备和变更前基线

本例值：context `prod-cluster`，所有受管节点网卡 `ens192`，允许来源 `192.0.2.0/24`，节点 HTTP 9100 已正常监听。把这些值整体替换；允许来源以实际路由/NAT 后看到的源地址为准，不能只看测试机网卡 IP。HEP 按 Node 生成，作用范围不是执行机一台。

变更前保留可用的带外入口，由平台负责人冻结并保存相关既有策略、HEP、Profile、Tier；备份也存到独立介质。工具 `--backup` 是尽力备份，失败不阻止 apply，不能作为唯一恢复材料。

在管理机 Bash 准备唯一记录目录（本节到第 4 节同一 shell）：

```bash
umask 077
command -v CalicoPolicyCli
CalicoPolicyCli --version
mkdir -p /srv/calico-changes
CALICO_CHANGE_DIR=$(mktemp -d /srv/calico-changes/monitor-XXXXXXXX) || exit 1
CalicoPolicyCli --context prod-cluster --executor kubectl preflight
CalicoPolicyCli --context prod-cluster nodes
kubectl --context prod-cluster get hostendpoints.crd.projectcalico.org -o yaml \
  > "$CALICO_CHANGE_DIR/hostendpoints-before.yaml"
kubectl --context prod-cluster get globalnetworkpolicies.crd.projectcalico.org -o yaml \
  > "$CALICO_CHANGE_DIR/policies-before.yaml"
```

每条检查退出 0；输出不得为空或是权限错误页面。保存文件是只读诊断材料，恢复时仍需管理员确认受影响对象，不能把整个全集无审查覆盖回去。异构网卡按各 Node 的 `kubeauto.calico/host-interface` 注解明确配置，或选择正确兜底；不能用 auto 猜测。节点已有 HEP 时先评估是否改走第 6 节，避免重复管理。

在允许端、非允许端各准备一台批准的测试机，**变更前两端分别执行**（替换同一个真实节点 IP，所有节点逐台测）：

```bash
NODE_IP=192.0.2.11
curl --noproxy '*' --connect-timeout 3 --max-time 5 \
  --silent --show-error --output /dev/null --write-out 'HTTP=%{http_code}\n' \
  "http://$NODE_IP:9100/metrics"
```

两端原来均能得到正常响应（常见 HTTP 200），并记录 SSH、API→kubelet 日志/exec、业务访问基线。原来就不通不能用来证明新策略拒绝，先解决原故障。

## 3. 节点端口变更

先校验，再生成计划：

```bash
CalicoPolicyCli --context prod-cluster validate \
  --traffic-layer host --interface ens192 --port 9100 -a 192.0.2.0/24
CalicoPolicyCli --context prod-cluster --executor kubectl plan \
  --traffic-layer host --interface ens192 --port 9100 -a 192.0.2.0/24 \
  --policy-name monitor-9100
CalicoPolicyCli --context prod-cluster --executor kubectl apply \
  --traffic-layer host --interface ens192 --port 9100 -a 192.0.2.0/24 \
  --policy-name monitor-9100 --dry-run server
```

审阅 plan 的 selector、端点网卡、expectedIPs、来源与端口；server dry-run 只验证 API 接受，三条退出 0 也不证明实际流量正确。主线保留默认 allow Profile，让目标端口规则之外的流量交回原 Profile；仍需核对其它 Tier/GNP、failsafe、Profile 和路由的共同影响。

独立恢复材料可用、带外入口可达，且批准窗口已开始，才执行：

```bash
CalicoPolicyCli --context prod-cluster --executor kubectl apply \
  --traffic-layer host --interface ens192 --port 9100 -a 192.0.2.0/24 \
  --policy-name monitor-9100 --confirm --backup \
  --backup-dir "$CALICO_CHANGE_DIR/tool-backup" --apply-staged --post-verify
kubectl --context prod-cluster get globalnetworkpolicies.crd.projectcalico.org \
  monitor-9100 -o yaml
```

apply 退出 0 后再读回；分步 apply 是 GNP→HEP，不是事务。post-verify 是同源只读校验；不要把它当网络验收。

## 4. 数据面验收与撤回

在第 2 节相同两端、相同节点、同一 curl 命令复测：

| 路径 | 必须得到的结果 |
| --- | --- |
| 允许端 → 每个节点 9100 | TCP/HTTP 成功且监控持续抓取 |
| 非允许端 → 同一端口 | 连接失败/超时，没有 HTTP 响应 |
| SSH、API→kubelet、其它业务 | 与变更前基线一致 |

HTTP 401/403 说明请求到了应用，不是网络拒绝；连接拒绝也可能是服务停了，必须结合允许端成功和监听状态判断。任一管理链路或业务异常停止后续策略变更，使用带外入口恢复。

本次 `monitor-9100` 确认为**新建策略**时，可在审查影响后撤回该策略：

```bash
CalicoPolicyCli --context prod-cluster --executor kubectl delete \
  --traffic-layer host --policy-name monitor-9100 --port 9100 --confirm
```

默认保留 HEP。新创建 HEP 也可能影响其它策略，管理员须对照变更前清单核对归属和剩余依赖，再决定恢复或回收，不能只删 GNP 就认定完全恢复。若覆盖了既有对象，必须恢复已保存的原对象内容；删除不等于还原。恢复后再次测两端、监控和管理链路。

## 5. 普通 Pod 的独立路线

只在批准的 namespace `orders`、标签 `app=orders-api`、业务 8080 已有基线时使用。命名空间、标签来自实际清单。NetworkPolicy 选中 Pod 后会使其入站隔离，必须先梳理其它所需入站端口及既有策略；其它策略是允许规则的并集，可能继续放行非允许端。

在管理机创建独立目录并盘点：

```bash
umask 077
mkdir -p /srv/calico-changes
CALICO_POD_DIR=$(mktemp -d /srv/calico-changes/orders-XXXXXXXX) || exit 1
kubectl --context prod-cluster -n orders get pods -l app=orders-api -o wide
kubectl --context prod-cluster -n orders get networkpolicy -o yaml \
  > "$CALICO_POD_DIR/policies-before.yaml"
CalicoPolicyCli --context prod-cluster plan \
  --traffic-layer pod -n orders --pod-label app=orders-api \
  --port 8080 -a 192.0.2.0/24 --k8s-np-name orders-api-8080
CalicoPolicyCli --context prod-cluster apply \
  --traffic-layer pod -n orders --pod-label app=orders-api \
  --port 8080 -a 192.0.2.0/24 --k8s-np-name orders-api-8080 --dry-run server
```

标签必须只命中批准 Pod；复核整体端口设计与独立恢复材料后正式执行：

```bash
CalicoPolicyCli --context prod-cluster apply \
  --traffic-layer pod -n orders --pod-label app=orders-api \
  --port 8080 -a 192.0.2.0/24 --k8s-np-name orders-api-8080 \
  --confirm --backup --backup-dir "$CALICO_POD_DIR/tool-backup" --post-verify
kubectl --context prod-cluster -n orders get networkpolicy orders-api-8080 -o yaml
```

从允许/拒绝两端对每个实际 Pod 的 8080 和用户真实 Service/Ingress 路径做验证，确认源地址转换。覆盖既有对象先恢复原配置；本次新建策略撤回用：

```bash
CalicoPolicyCli --context prod-cluster delete --traffic-layer pod \
  -n orders --k8s-np-name orders-api-8080 --confirm
```

## 6. 已有端点、etcd 和两层组合

以下是主线的替代/调优，先 plan，再按相同范围做预演、执行和数据面复验：

- **复用平台 HEP：**host plan/apply 加 `--no-hostendpoint --policy-selector "node-role == 'monitor-host'"`，移除新建网卡需求；必须先读回证明标签只命中正确端点。validate 不接受 policy-selector，另查实际选择结果。
- **etcd：**host 的 preflight/plan/apply/delete 全局改为 `--executor calicoctl --calicoctl /usr/local/bin/calicoctl`，核对 calicoctl.cfg 的真实端点和证书。只支持 `--dry-run none`，不能沿用 server/client 预演；审阅 plan 后才正式 apply。Pod 部分仍通过 kubectl。
- **both：**当节点和 Pod 确实要保护同一 9100，在 host 组合改 `--traffic-layer both`，补 `-n orders --pod-label app=orders-api --k8s-np-name orders-api-9100`；先检查 Pod 服务也在 9100。staged 顺序 GNP→HEP→NetPol，失败时逐项对账，不假设全回滚。
- **网卡和顺序：**需要 ExternalIP 时加 `--include-external-ip`；端点前缀可用 `--hep-prefix monitor-hep`；已有专用 Tier 时可选 `--gnp-tier platform-security --policy-order 400`。这些改变作用面或先后关系，改名不自动清理旧端点。
- **Profile/转发/调优：**平台专用 Profile 用 `--hep-profile platform-host-allow`；只有管理路径有完整显式保障才选 `--no-default-allow-profile`。转发路径用 `--gnp-apply-on-forward`；版本支持且确需时加 `--gnp-performance-hint AssumeNeededOnEveryNode`。这些不是通用必选项，先按[具体约束](README.md#自建-hep-的网卡策略顺序与转发流量)审阅。
- **选择范围：**重复 `--pod-label tier=backend` 表达 AND；专用 namespace 全选才使用 `--pod-selector-all` 替换 label。双栈来源重复 `--allow-net 2001:db8:100::/64`，与 IPv4 各自验证。
- **调用端：**客户端不在 PATH 时子命令前加 `--kubectl /opt/bin/kubectl`；调试用 `--verbose`/`-v`；外部已完整采集时可加 `--no-log-file`。`--namespace` 同 `-n`，`--allow-net` 同 `-a`。
- **退役：**只有工具标签命中的全部 HEP 均可退役时才考虑 delete 加 `--delete-hostendpoints`，它不是只删除单条策略对应端点；先保存全量归属并审查其它依赖。

## 7. 故障出口与验证范围

API/RBAC 失败停在首错；部分 apply 保存已提交对象名，分别恢复 GNP/HEP/NetPol。不能通过放大 selector、关闭 Profile 保护或删除未知端点让门禁“通过”。退役或演练结束按对象清单回收本次资源，保留原策略、读回和两端验证记录。

既有数据面实测为 Kubernetes 1.33.6 六节点、Calico 3.28.4 etcd，覆盖 host/pod/both 允许与拒绝、分步失败恢复；另外有双执行器 API 证据。目标 Kubernetes 1.36/Calico 3.32.4 的接口适用性不等于同一数据面重新实测。正式变更须在现场按上述双端方法验证。

[全部参数场景](README.md#参数组合与调整约束)；离线查 `CalicoPolicyCli --help`，各子命令各自支持 `--help`/`-h`，不要把 plan 的全部参数传给 validate。官方依据：[Calico GNP](https://docs.tigera.io/calico/latest/reference/resources/globalnetworkpolicy)、[HEP](https://docs.tigera.io/calico/latest/reference/resources/hostendpoint)、[NetworkPolicy](https://kubernetes.io/docs/concepts/services-networking/network-policies/)。
