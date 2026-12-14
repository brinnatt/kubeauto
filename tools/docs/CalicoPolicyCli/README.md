# CalicoPolicyCli：按来源限制 TCP 端口

[返回工具导航](../../README.md) · [源码及机制说明](../../k8stools/CalicoPolicyCli.py)

[完整生产实例：准备、执行、判断与恢复](calicopolicy-example.md)

用于限制哪些 CIDR 可以访问节点或普通 Pod 的一个 TCP 端口。主机层使用 Calico GlobalNetworkPolicy（GNP）与 HostEndpoint（HEP），Pod 层使用 Kubernetes NetworkPolicy。主机/hostNetwork 流量与普通 Pod 流量走不同路径，选错层会导致未防护或误拦截。


阅读导航：

- [先选数据路径和执行器](#先选数据路径和执行器)
- [主线：限制节点监控端口](#主线限制节点监控端口)
- [怎样验证真正允许和拒绝了流量](#怎样验证真正允许和拒绝了流量)
- [普通 Pod：仅保护选中的业务](#普通-pod仅保护选中的业务)
- [etcd 模式与两层联动](#etcd-模式与两层联动)
- [撤回或处理部分完成](#撤回或处理部分完成)
- [参数组合与调整约束](#参数组合与调整约束)
- [官方依据](#官方依据)

## 先选数据路径和执行器

| 现场目标 | 参数组合 | 前置 |
| --- | --- | --- |
| 节点 IP 上的 9100 | `--traffic-layer host --interface <实际网卡>` | 显式 `--executor`，确认全部节点网卡/注解 |
| 普通 Pod 的业务端口 | `--traffic-layer pod -n <命名空间> --pod-label key=value` | 支持 NetworkPolicy 的 CNI，固定使用 kubectl |
| 两条路径都要限制 | `--traffic-layer both` + 上述两组定位参数 | 两套权限、两套恢复材料和分步验证 |

主机层的执行器由 Calico **数据存储方式**决定：Kubernetes CRD 模式选 `kubectl`；etcd 模式选 `calicoctl`，使用实际 `/etc/calico/calicoctl.cfg` 和匹配版本客户端。Calico Pod 在运行不证明 Kubernetes API 上存在 GNP/HEP CRD。`--context` 不能替代对 calicoctl 数据存储端点和证书的核对。

源码需要 Python 3.8+、标准库，执行端需 kubectl，以及主机层所选 calicoctl。全局选项写在子命令**前**。显式 context、命名空间、来源地址和网卡均来自生产资产/访问清单；`-a` 必须包含监控、管理和节点之间实际需要的源地址，尤其要考虑 NAT 后地址。保留独立的带外访问途径和变更前策略，任何一步不满足就不 apply。

## 主线：限制节点监控端口

示例为 CRD 模式的 `prod-cluster`；只允许监控网 `192.0.2.0/24` 访问节点 9100。将 context、网段和 `ens192` 替换为真实值。HEP 会按节点生成，不是只作用于运行命令的那一台机器。

```bash
CalicoPolicyCli --context prod-cluster --executor kubectl preflight
CalicoPolicyCli --context prod-cluster nodes
CalicoPolicyCli --context prod-cluster validate \
  --traffic-layer host --interface ens192 --port 9100 -a 192.0.2.0/24
CalicoPolicyCli --context prod-cluster --executor kubectl plan \
  --traffic-layer host --interface ens192 --port 9100 -a 192.0.2.0/24 \
  --policy-name monitor-9100
```

审阅标准输出中的 selector、HEP、网卡、来源和端口。plan 只输出 YAML，不提交；本地可能记录日志。异构网卡应先由管理员在各 Node 上声明 `kubeauto.calico/host-interface`，或提供明确兜底网卡；不能写 `auto` 猜测。

CRD 模式可再做服务端预演：

```bash
CalicoPolicyCli --context prod-cluster --executor kubectl apply \
  --traffic-layer host --interface ens192 --port 9100 -a 192.0.2.0/24 \
  --policy-name monitor-9100 --dry-run server
```

预演通过，且独立恢复材料可读后，在维护窗口正式执行：

```bash
CalicoPolicyCli --context prod-cluster --executor kubectl apply \
  --traffic-layer host --interface ens192 --port 9100 -a 192.0.2.0/24 \
  --policy-name monitor-9100 --confirm --backup \
  --backup-dir /srv/calico-backups/change-monitor-9100 \
  --apply-staged --post-verify
```

等待退出 0，核对日志、实际 GNP/HEP 和 validate 结果。`--post-verify` 只是同源只读校验；随后从允许网段和列表外各一台受控测试端访问 9100，核对监控抓取，同时验证 SSH、API→kubelet 日志/exec 等关键管理路径。任一异常停止其它策略变更，从带外入口恢复。

默认 HEP 使用 `projectcalico-default-allow` Profile；GNP 先允许目标来源、拒绝同端口其它来源，末尾 Pass 交给 Profile 处理其余流量。最终效果还受其它 GNP/Tier/Profile、failsafe 和路由影响。Pod 的标准 NetworkPolicy 是叠加允许模型，其它策略可能扩大允许范围，不能只看本工具对象就断言已经封闭端口。

## 怎样验证真正允许和拒绝了流量

以主线节点 9100 上的 HTTP `/metrics` 为例，变更前准备两台受控测试端：一台经实际路由/NAT 后属于允许网段，另一台不属于允许清单。两端都需要 curl；先确认监听服务正常，在**两台测试端分别**设置同一个真实节点 IP 并执行：

```bash
NODE_IP=192.0.2.11
curl --noproxy '*' --connect-timeout 3 --max-time 5 \
  --silent --show-error --output /dev/null --write-out 'HTTP=%{http_code}\n' \
  "http://$NODE_IP:9100/metrics"
```

这是连通性诊断，不是 CalicoPolicyCli 的替代入口。`--noproxy '*'` 避免误测代理路径。变更前两端应都能成功访问并返回预期 HTTP 状态（常见为 200）；若原来就不通，先排查路由、监听和既有策略，不能据此验证新规则。对无 HTTP 的服务，应替换为该协议的实际客户端，不能把 curl 超时直接视作成功拒绝。

正式 apply 后，用原两端、相同节点和命令再测；多节点逐一登记结果：

| 测试对象 | 预期结果 | 不符合时 |
| --- | --- | --- |
| 允许端 → 受保护节点 9100 | curl 退出 0，HTTP 状态及响应符合变更前基线；监控继续抓取 | 停止后续变更，经带外入口核对源地址、HEP、网卡和策略，必要时按撤回章节恢复 |
| 非允许端 → 同一节点 9100 | TCP 建连失败或超时，无 HTTP 响应；结合服务仍监听和策略读回确认拦截 | 若还能访问，检查其它 Tier/failsafe/端点选择与真实流量路径，不能宣布已封闭 |
| 原有 SSH、API→kubelet 与业务路径 | 与基线一致 | 恢复原配置并复测，不能只保住监控而损坏管理链路 |

HTTP 401/403 是应用返回的响应，证明连接仍然到达服务，不能当作网络策略成功拒绝。连接拒绝也可能源于服务停止；应结合允许端成功、实际监听和同窗口记录判断。`--post-verify`、对象存在和服务端 dry-run 都不能代替这组数据面验证。

## 普通 Pod：仅保护选中的业务

示例保护 `orders` 中 `app=orders-api` 的 8080；先确认标签确实命中预期 Pod，以及业务是否还需要其它入站端口。

```bash
CalicoPolicyCli --context prod-cluster plan \
  --traffic-layer pod -n orders --pod-label app=orders-api \
  --port 8080 -a 192.0.2.0/24 --k8s-np-name orders-api-8080
CalicoPolicyCli --context prod-cluster apply \
  --traffic-layer pod -n orders --pod-label app=orders-api \
  --port 8080 -a 192.0.2.0/24 --k8s-np-name orders-api-8080 \
  --dry-run server
```

审阅通过后用相同参数将 `--dry-run server` 替换为 `--confirm --backup --post-verify`。标准 NetworkPolicy 选中 Pod 后会影响其入站隔离，不只是“不碰其它端口”；已有业务端口必须纳入整体策略设计。不要为了省事使用 `--pod-selector-all`，它会选择该命名空间全部 Pod，且同时指定时覆盖 `--pod-label`。

确认策略覆盖的所有业务端口和恢复材料后，正式调用与读回为：

```bash
CalicoPolicyCli --context prod-cluster apply \
  --traffic-layer pod -n orders --pod-label app=orders-api \
  --port 8080 -a 192.0.2.0/24 --k8s-np-name orders-api-8080 \
  --confirm --backup --backup-dir /srv/calico-backups/change-orders-8080 \
  --post-verify
kubectl --context prod-cluster -n orders get networkpolicy orders-api-8080 -o yaml
kubectl --context prod-cluster -n orders get pods -l app=orders-api -o wide
```

核对 selector 和实际命中的 Pod；按上节方法从允许/非允许测试端访问这些 Pod 的真实 8080 服务，并测客户实际使用的 Service/Ingress 路径。若经过节点或代理发生源地址转换，应以策略实际看到的源地址为准。其它 NetworkPolicy 会叠加放行，不能只查本工具生成的一条策略。

## etcd 模式与两层联动

主机层把全局 `--executor kubectl` 替换为 `--executor calicoctl --calicoctl /usr/local/bin/calicoctl`，先确认数据存储配置，再按 `preflight → validate → plan → apply` 执行。calicoctl 路径不支持 client/server dry-run，审阅 plan 后才使用默认 `--dry-run none` 正式变更。

both 场景在主机组合基础上补齐 `-n orders --pod-label app=orders-api --k8s-np-name orders-api-9100`，并将 `--traffic-layer host` 改为 `both`。仅当节点和 Pod 确实都需保护同一端口时使用。`--apply-staged` 顺序为 GNP→HEP→NetPol，前两者走所选执行器，最后走 kubectl；三步不是事务，前一步成功后仍可能后续失败。

## 撤回或处理部分完成

先查本次输出和实际对象，保存已经创建/更新的资源名。`--backup` 是尽力备份，失败不会阻止 apply，不能作为唯一恢复依据。

新建策略需要撤回时，确认与其它规则关系后按原名称删除，例如：

```bash
CalicoPolicyCli --context prod-cluster --executor kubectl delete \
  --traffic-layer host --policy-name monitor-9100 --port 9100 --confirm
CalicoPolicyCli --context prod-cluster delete \
  --traffic-layer pod -n orders --k8s-np-name orders-api-8080 --confirm
```

删除只按名称及工具标签，不根据 `-a` 或网卡选择对象。默认不删除 HEP；`--delete-hostendpoints` 会删除本工具标签命中的 HEP，可能影响其它端口策略，不能用于单条策略常规回退。覆盖了旧对象时，删除新策略不等于恢复原策略，应从已验证的原配置恢复：Kubernetes 对象用指定 context 的 `kubectl apply -f <原策略文件>`，etcd Calico 对象用正确配置的 `calicoctl apply -f <原Calico文件>`，both 分别恢复。重新抽测允许/拒绝、监控和管理链路后再关闭工单。

## 参数组合与调整约束

### 已有 HostEndpoint：只生成策略，不接管端点

平台已维护 HEP、且这些 HEP 带有 `node-role == 'monitor-host'` 标签时，可以复用端点。先从实际 Calico 数据存储读回标签和归属，再预览：

```bash
CalicoPolicyCli --context prod-cluster --executor kubectl plan \
  --traffic-layer host --no-hostendpoint \
  --policy-selector "node-role == 'monitor-host'" \
  --port 9100 -a 192.0.2.0/24 --policy-name existing-hep-monitor
```

确认 selector 只命中预期 HEP 后，将 plan 换成 apply，增加 `--dry-run server` 审阅；正式执行再换成 `--confirm --backup --post-verify`。不指定 selector 会拒绝，不能用 `all()` 扩大到未知端点。validate 可保留 `--no-hostendpoint` 表达跳过工具 HEP 校验，但不接受 policy-selector，必须另行核对已有 HEP 的选择结果。

### 自建 HEP 的网卡、策略顺序与转发流量

下面仍以主线 host 的 plan 为基础，按实际需求添加；复核后的同一参数集合用于 apply。以下选项不是要求全部启用：

- 同一工具要用可辨认的端点名：加 `--hep-prefix monitor-hep`。它影响新建 HEP 名称；改前缀可能留下旧端点，先盘点，不能把改名当迁移。validate 不接受前缀参数，另行核对实际对象。
- Node 的 ExternalIP 也属于实际受保护接口：加 `--include-external-ip`，将其纳入 expectedIPs；plan/apply/validate 保持一致，不能把公网 IP 存在等同于接口可达。
- 组织已有专用 Tier：加 `--gnp-tier platform-security --policy-order 400`；Tier 须存在并已审阅顺序。较小 order 更早评估，会改变与其它策略的关系；validate 不接收这两个选项，另查生成及实际 GNP。
- 确需限制经过主机转发的流量：加 `--gnp-apply-on-forward`；先用实际路由/Service 路径证明流量经过本端点，避免把转发路径误当主机入站。
- 平台确认该策略在所有节点都必需且 Felix 版本支持该提示：加 `--gnp-performance-hint AssumeNeededOnEveryNode`；可重复，值交给 Felix 校验。它是数据面优化提示，不是放行规则，也不证明吞吐提升。
- 使用平台自有 Profile：加 `--hep-profile platform-host-allow`；名称必须指向已核实的 Profile。完全由显式策略承担其余访问时，才改用 `--no-default-allow-profile`；plan/apply/validate 保持同一 Profile 选择，并先确认管理链路。移除默认 allow 不能代替完整访问设计。
- 双栈来源清单：重复 `-a 2001:db8:100::/64`（`-a` 即 `--allow-net`）；必须同时核对实际 IPv6 网络和 HEP。重复不是覆盖已有网段。

### 整命名空间隔离与端点退役

专用 namespace 的全部 Pod 都执行同一入口策略时，可以在 Pod 样例中把 `--pod-label app=orders-api` 换为 `--pod-selector-all`。plan/apply/validate 用同一范围；标签筛选可用重复的 `--pod-label app=orders-api --pod-label tier=backend` 表达 AND。不要在共享 namespace 上用全选试错。

这些命令中的 `-n orders` 可写为 `--namespace orders`；plan/apply/validate/delete 的 Pod 范围都使用同一明确命名空间。both 场景也保留它，不能省略而依赖当前 kubectl namespace。

delete 接受 pod-label/pod-selector-all、allow-net/interface 以兼容命令写法，但删除依据仍是对象名/工具标签，不能用这些参数缩小已经命名的策略。完整退役工具管理的全部相关 HEP、确认没有其它规则依赖后，才给 host delete 增加 `--delete-hostendpoints`；此操作覆盖工具标签命中的端点，先保存全部配置并保留带外恢复入口。

### 调用端与预演方式变化

- 客户端不在 PATH 时，在子命令前加 `--kubectl /opt/bin/kubectl`；etcd 模式对应 `--calicoctl /opt/bin/calicoctl`，不能把两者地址配置混为一谈。
- 仅检查客户端渲染时，apply 使用 `--dry-run client`；API 接受性检查用 `--dry-run server`；正式写入为默认 `none`，可显式写 `--dry-run none`，并保留 confirm/backup/复验。calicoctl 仅接受 none，先读 plan。
- 定位调用错误时在子命令前加 `--verbose`（`-v` 同义）；日志已由外部采集且无需本地副本时加 `--no-log-file`，控制台仍输出。日常变更保留本地日志。
- 接班时执行 `CalicoPolicyCli --version`；根 `--help` 选任务，`preflight/plan/validate/apply/delete/nodes --help` 分别查该步参数（每次只选一个子命令，`-h` 同义）。这也能避免把 plan 专用选项带给 validate。

| 参数组 | 默认与适用场景 |
| --- | --- |
| `--context`、`--executor`、`--kubectl`、`--calicoctl` | context 必填；host/both 的 plan/apply/delete 显式执行器；路径可覆盖 |
| `--traffic-layer`、`-n/--namespace`、`--pod-label`、`--pod-selector-all` | 层必填；pod/both 指定命名空间和选择器；label 可重复且为 AND |
| `-a/--allow-net`、`--port` | CIDR 可重复，双栈分条；端口默认 9100；不是多端口防火墙配置器 |
| `--interface`、`--include-external-ip` | 明确网卡，后者把 ExternalIP 纳入 HEP expectedIPs |
| `--policy-name`、`--k8s-np-name`、`--hep-prefix` | 固定变更对象名；HEP 前缀默认 kubeauto-hep，删除时仍要核对工具标签范围 |
| `--no-hostendpoint`、`--policy-selector` | 复用已有 HEP 时使用，须证明 selector 命中预期端点；不会自动创建缺失端点 |
| `--policy-order`、`--gnp-tier` | order 默认 500；会改变策略优先关系，先审计现有 Tier/策略 |
| `--hep-profile`、`--no-default-allow-profile` | 默认 projectcalico-default-allow；移除它可能影响其它主机入站 |
| `--gnp-apply-on-forward`、`--gnp-performance-hint` | 转发流量及性能提示属于 Calico 专项调优，按对应版本和实际数据路径审阅 |
| `--confirm`、`--backup`、`--backup-dir`、`--apply-staged`、`--post-verify` | apply 正式变更闭环；不能消除中间态或代替数据面抽测 |
| `--dry-run none/client/server` | apply，默认 none；calicoctl 仅 none |
| `--verbose/-v`、`--no-log-file`、`--version`、`--help` | 本地可观测性及帮助；生产保留日志，避免长期设置环境授权 `CALICO_HOST_FW_CONFIRM` |

validate 刻意只接受影响校验结论的子集，不接受 policy-name/order 等全部 plan 参数；按 `validate --help` 或 apply 后打印的命令执行。

## 官方依据

参见 [Calico GNP](https://docs.tigera.io/calico/latest/reference/resources/globalnetworkpolicy)、[HostEndpoint](https://docs.tigera.io/calico/latest/reference/resources/hostendpoint)、[Kubernetes NetworkPolicy](https://kubernetes.io/docs/concepts/services-networking/network-policies/)。现场以实际 Calico、Kubernetes 和数据存储方式核对；上游 latest 页面不扩大本工具的已验证版本范围。[维护与回归](../../README.md#维护与新增工具入口)保留既有证据身份。
