# Gateway API 用户与运维手册

本手册面向 Kubernetes 平台管理员、应用维护人员和发布负责人，提供两套独立网关的规划、配置、业务接入、巡检与恢复路径。需具备 kubeconfig、Service、TLS 和命名空间权限基础。[白皮书](technical-whitepaper.md)解释转发机制，[开发手册](development-manual.md)解释固定版本与维护接口。

**新增接入尚未取得本项目现场 GA；本文是候选功能的操作契约。** 生产使用须等待[验证边界](#验证边界)中新增组件适用项全部接受。Kubernetes 1.36.6 原有 GA 和既有 ingress-nginx 功能保留，本文不要求迁移或升级任何旧现场。

目录：[方案与版本](#方案与版本) · [上线规划](#上线规划) · [配置入口](#配置入口) · [独立安装](#独立安装) · [接入一个业务](#接入一个业务) · [常用路由](#常用路由) · [巡检与排障](#巡检与排障) · [证书与副本维护](#证书与副本维护) · [备份与恢复](#备份与恢复) · [卸载](#卸载) · [参数速查](#参数速查) · [验证边界](#验证边界)。

## 方案与版本

Envoy Gateway 为主选，Traefik 为备选。选一套即可对外提供业务，两套也可通过不同 Class 与端口独立并存。这里的备选不意味着自动故障切换，也不要求同时运行两套。

| 项目 | 主选 | 备选 |
| --- | --- | --- |
| 产品 tag / Ansible tag | `envoy-gateway` | `traefik` |
| 控制器 | Envoy Gateway v1.10.0 | Traefik v3.7.21 |
| 数据面 | Envoy distroless-v1.40.2 | 同一 Traefik 进程 |
| Chart | 固定 v1.10.0 源码构建包 | 官方 43.1.0 包 |
| 默认命名空间 | `envoy-gateway-system` | `traefik-system` |
| GatewayClass | `kubeauto-envoy` | `kubeauto-traefik` |
| Gateway 名 | 本命名空间 `kubeauto` | 本命名空间 `kubeauto` |
| HTTP / HTTPS NodePort | 30080 / 30443 | 31080 / 31443 |

共同 API 为 Gateway API **v1.6.3 Standard**。Traefik 3.7.21 文档明确对应此版本；Envoy Gateway 1.10.0 配套为 1.6.1，本项目采用同 minor 的 1.6.3 patch，组合适用性必须由项目验收确认。固定版本不代表永久支持；特别是 Traefik 3.7 已进入安全维护阶段，版本维护需持续评审。

## 上线规划

本次交付使用 NodePort，不安装云负载均衡控制器、MetalLB、外部 VIP 或 DNS 自动化。现场负载均衡设备可把正式 80/443 转发到所选网关的 NodePort；其健康探测、TLS 终止位置和端口转发由现场确定。对外入口不得把一套网关的 Service 指向另一套网关。

上线前由平台管理员确认：

1. 至少两个不同节点 Ready、可调度、无拒绝调度污点，并与所选 `node_selector` 匹配。两副本需分散在两个节点；资源不足时应等待或停止，不能把副本减为 1 来获得生产验收。
2. 两个 NodePort 在集群所有 Service 中未被占用，防火墙和入口设备允许所需路径。避免把管理、metrics 或内部 xDS 端口开放到公网。
3. 业务后端已有可用的 Service 和 Ready 端点；网关不替应用建立数据库或恢复数据。
4. 使用客户域名的有效证书链、匹配私钥和可信根；私钥由受控系统提供，不提交 Git。HTTPS 默认不会凭空生成受信任证书。
5. 拥有创建 Gateway API CRD 与控制器 RBAC 的集群管理权限，并明确后续业务人员可修改的 Route/ReferenceGrant 范围。
6. 制品已按固定 tag 和架构准备好。网关命名空间使用 restricted Pod Security；应用接入不得通过放宽该策略解决无关镜像问题。

默认 `external_traffic_policy: Cluster` 允许入口节点转到其他节点的就绪端点，客户端源地址可能改写。若改为 Local，入口设备必须只投递给本节点有健康网关 Pod 的节点；两个副本并不覆盖每一个 worker。选择前先读[故障与容量](technical-whitepaper.md#故障与容量)。

## 配置入口

在安装该版本产品的管理机上操作。新集群用 `kubecli new <cluster>` 生成 `clusters/<cluster>/config.yml` 与 `hosts`；已有集群直接使用自己的两个文件，不重建集群。`conf/config.yml` 是模板，修改模板不会追改现场集群配置。

本节后续例子使用一个已经存在且已验收的集群 `prod`。`hosts` 保留原集群的真实库存；本次只执行 addon 的独立 tag，不运行核心部署步骤。管理机应有同一产品修订提供的 `kube-bin/kubectl`、`extra-bin/helm` 与 kubeconfig。

```bash
cd /usr/local/kubeauto
export KUBECONFIG="$PWD/clusters/prod/kubectl.kubeconfig"
export PATH="$PWD/kube-bin:$PWD/extra-bin:$PATH"
kubectl config current-context
kubectl get nodes
kubectl get services -A
```

先核对集群身份、节点、现有命名空间和端口，再备份 `config.yml` 与 `hosts` 到受控变更目录。`prod` 是本文示例名，实际操作中统一替换为已存在的目标集群，不能把它当成创建新集群的命令。

## 独立安装

以下主线只安装 Envoy Gateway；Traefik 使用本节末尾的等价配置与入口。

### 准备本套网关的命名空间与证书

本例域名为 `orders.example.com`。先确认 `envoy-gateway-system` 不存在；存在时检查其 `kubeauto.io/gateway-component` 所有权，不得给外来命名空间补标签来绕过拒绝。

```bash
kubectl get namespace envoy-gateway-system --ignore-not-found
```

仅在不存在时创建专用命名空间。保存为 `gateway-namespace.yaml`：

```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: envoy-gateway-system
  labels:
    kubeauto.io/gateway-component: envoy-gateway
    pod-security.kubernetes.io/enforce: restricted
    pod-security.kubernetes.io/enforce-version: v1.36
```

```bash
kubectl create -f gateway-namespace.yaml
kubectl create secret tls gateway-tls -n envoy-gateway-system --cert=/secure/orders-fullchain.pem --key=/secure/orders-key.pem --dry-run=client -o yaml | kubectl apply --server-side --field-manager=kubeauto-gateway-certificates -f -
kubectl get secret gateway-tls -n envoy-gateway-system
```

`/secure/...` 是客户凭据系统提供的路径，须预先存在，fullchain 包含正确证书链。不要输出 Secret 的 data 或私钥。命名空间由此明确归属该组件；产品卸载会保留命名空间及证书。

### 配置并执行产品入口

编辑目标 `clusters/prod/config.yml` 中已有字段，保留产品生成的固定版本值：

```yaml
envoy_gateway_install: "yes"
envoy_gateway_uninstall: "no"
envoy_gateway_ver: "v1.10.0"
envoy_gateway_namespace: envoy-gateway-system
envoy_gateway_replicas: 2
envoy_gateway_node_selector:
  kubernetes.io/os: linux
envoy_gateway_service_type: NodePort
envoy_gateway_http_node_port: 30080
envoy_gateway_https_node_port: 30443
envoy_gateway_external_traffic_policy: Cluster
envoy_gateway_tls_secret: gateway-tls
```

若生产只有部分 worker 可承载入口，在这些节点上预先设置现场认可的专用标签，然后把该标签加入 selector。选择器必须匹配至少两个合格节点；不要选中控制面后再删除其污点。

```bash
kubecli download -E envoy-gateway
kubecli setup prod 07 --tags envoy-gateway
kubectl get gatewayclass kubeauto-envoy -o yaml
kubectl get gateway kubeauto -n envoy-gateway-system -o yaml
kubectl get deployments,pods,services,pdb -n envoy-gateway-system -o wide
```

下载入口仅准备 Envoy Gateway 和 Envoy 的固定镜像。安装缺失的标准/扩展 CRD，安装本套控制器，创建本套 GatewayClass/Gateway/EnvoyProxy，并等待当前代状态。出现 `GATEWAY_INSTALL_PASS component=envoy-gateway` 才表示产品安装入口收敛；还须确认控制器与数据面 Ready、副本分布和端口，再接入业务。

已有标准 schema 不匹配时入口停止，不自动升级 CRD；资源已有外来所有权或 NodePort 冲突时也停止。此时保留当前资源，按[排障表](#巡检与排障)定位，不删除其它控制器或修改共享 schema 来强行通过。

Traefik 的同等入口如下。先按相同步骤创建 `traefik-system`，所有权值为 `traefik`，证书在该命名空间独立创建；配置 `traefik_install: "yes"`、`traefik_uninstall: "no"`、`traefik_tls_secret: gateway-tls`，版本固定为 v3.7.21，默认端口为 31080/31443。

```bash
kubecli download -E traefik
kubecli setup prod 07 --tags traefik
kubectl get gatewayclass kubeauto-traefik -o yaml
kubectl get gateway kubeauto -n traefik-system -o yaml
kubectl get deployments,pods,services,pdb -n traefik-system -o wide
```

不需要下载 Envoy 镜像或启用 Envoy Gateway。两套组件的开关都为 no 时入口不安装、不卸载，也不会替另一套实现做操作。

## 接入一个业务

贯穿示例假定应用负责人已在 `orders` 命名空间部署 `orders-api` Service，端口 8080，`/health` 返回应用健康响应。此处消费既有业务接口，不新增验证镜像或替应用部署系统。先检查真实端点：

```bash
kubectl get service orders-api -n orders -o yaml
kubectl get endpointslices -n orders -l kubernetes.io/service-name=orders-api
```

本项目 Gateway 默认仅接受本命名空间 Route。为使跨命名空间后端引用可控，由 `orders` 的管理员保存以下 `orders-grant.yaml`，仅允许指定网关命名空间内 HTTPRoute 引用本 Service：

```yaml
apiVersion: gateway.networking.k8s.io/v1beta1
kind: ReferenceGrant
metadata:
  name: orders-from-envoy
  namespace: orders
spec:
  from:
    - group: gateway.networking.k8s.io
      kind: HTTPRoute
      namespace: envoy-gateway-system
  to:
    - group: ""
      kind: Service
      name: orders-api
```

网关管理员保存 `orders-route.yaml`：

```yaml
apiVersion: gateway.networking.k8s.io/v1
kind: HTTPRoute
metadata:
  name: orders
  namespace: envoy-gateway-system
spec:
  parentRefs:
    - name: kubeauto
      sectionName: https
  hostnames:
    - orders.example.com
  rules:
    - matches:
        - path:
            type: PathPrefix
            value: /
      backendRefs:
        - name: orders-api
          namespace: orders
          port: 8080
```

```bash
kubectl apply --server-side -f orders-grant.yaml
kubectl apply --server-side -f orders-route.yaml
kubectl get httproute orders -n envoy-gateway-system -o yaml
```

在对应 parent 下检查当前代 `Accepted=True` 和 `ResolvedRefs=True`。不要只检查 kubectl 的 apply 成功。随后在可达节点地址上验证完整 HTTPS 链；`192.0.2.10` 是文档示例地址，替换为真实可达且符合入口策略的节点，`/secure/customer-ca.pem` 为证书信任链对应 CA：

```bash
curl --fail --show-error --cacert /secure/customer-ca.pem   --resolve orders.example.com:30443:192.0.2.10   https://orders.example.com:30443/health
```

必须得到客户应用定义的健康响应，且证书域名和 CA 校验通过。再从正式入口设备路径验证 `https://orders.example.com/health`，确认 DNS、443→30443 转发和 Host/SNI。不能用 `curl -k` 作为上线证据。

采用 Traefik 时，Grant 的来源 namespace、Route namespace 改为 `traefik-system`，Grant 名改为 `orders-from-traefik`，验证端口改为 31443；Gateway 名仍是各自命名空间内的 `kubeauto`。各自保留独立声明，不要求改动另一套已有路由。

没有授权时预期 `ResolvedRefs=False`，不应返回成功业务响应。修复权限后既检查状态收敛，也重做业务探针。回收测试或取消本次暴露时，只删除本次 Route 和无其它消费者的精确 Grant；后端 Service 与应用保持原有归属。

## 常用路由

以下是对上述 `orders` Route 的独立变更片段，修改前保存完整原声明，应用后都要复核当前代状态和正常/拒绝路径。Route 本身由应用/网关变更流程维护，不写入网关 Helm Chart。

| 需求 | 修改位置 | 业务判据与恢复 |
| --- | --- | --- |
| 仅匹配 `/health` | `matches.path.type: Exact`，value `/health` | `/health` 成功，`/health/child` 不命中该规则；恢复旧 Route |
| 发布 `/api` 到后端 `/` | PathPrefix `/api`；URLRewrite `ReplacePrefixMatch: /` | 后端收到去前缀路径，`/api-other` 不命中；恢复旧声明 |
| 添加审计标识头 | RequestHeaderModifier 的 set 列表 | 后端可观察指定头，不信任客户端自报身份；恢复旧声明 |
| 两个版本分流 | 两 backendRefs 指向已存在的两个 Service，weight 70/30 | 样本覆盖两个版本、错误率符合业务门限；异常时权重恢复到原版本 |

需要公开 HTTP 时应另建只绑定 `http` Listener 的 Route，并以 RequestRedirect 引导至 HTTPS；主线 Route 只绑定 https，避免复制业务明文入口。若客户端直接使用 NodePort，重定向必须显式选择对应 HTTPS NodePort，不能默认跳到未提供服务的节点 443；正式入口设备对外为 443 时采用正式端口。

WebSocket 使用同一 HTTPRoute，在客户端校验 Upgrade、双向消息和断线重连。gRPC 业务使用 GRPCRoute，后端 Service 端口应按实际协议声明 `appProtocol: kubernetes.io/h2c` 或经过已验收的上游 TLS 配置；HTTP 200 之外还需核对 grpc-status 和业务返回。gRPC 跨命名空间后端授权须单独使用 `from.kind: GRPCRoute`，HTTPRoute Grant 不替它授权。

Timeout、重试、WAF、OIDC/JWT、限流和插件属于额外策略面，本次未验收，不把上游示例直接作为生产已支持配置。它们的适用条件见[白皮书边界](technical-whitepaper.md#生命周期与扩展)。

## 巡检与排障

管理机沿用[配置入口](#配置入口)的 kubeconfig。日常先检查 Class/Gateway/Route 当前代条件、网关副本与节点分散、应用端点和真实 HTTPS 探针，再看日志与指标。Pod Running 不能替代业务结果。

```bash
kubectl get gatewayclass
kubectl get gateway,httproute,grpcroute -n envoy-gateway-system -o yaml
kubectl get pods,services,pdb -n envoy-gateway-system -o wide
kubectl get events -n envoy-gateway-system --sort-by=.lastTimestamp
kubectl get deployments -n envoy-gateway-system
```

从 Deployment 列表取实际控制器/数据面名称后查看日志，例如 `kubectl logs -n envoy-gateway-system deployment/<实际名称> --all-containers --tail=100`。Traefik 使用自己的命名空间。metrics Service 仅供受控管理网络访问；本次不自动安装 Prometheus 或 ServiceMonitor。访问日志应可定位实际请求，采集系统需脱敏 URL、身份及业务数据，不能因输出 JSON 就视为已完成审计。

| 现象 | 最小只读检查与分叉 | 处置与复验 |
| --- | --- | --- |
| 安装拒绝 schema | 比较错误点、已有 CRD `spec` 与固定 bundle，核对所有消费者 | 停止安装；另行评审共享 API 维护。本组件不强制覆盖 |
| 命名空间/Class 外来所有权 | 读取 UID、labels、controllerName 和 namespace 标签 | 不改标签接管；确认正确集群及专属资源名称后再执行 |
| NodePort 冲突 | `kubectl get services -A -o yaml` 查实际占用者 | 仅修改本套空闲端口和对应入口设备，重复产品入口及业务验证 |
| Pod Pending | describe Pod 的事件、selector、节点 taint、资源和拓扑约束 | 修复本组件资源/合格节点，保留两故障域；不顺带修改 CNI/存储 |
| ImagePullBackOff | describe Pod、完整 image:tag、节点拉取路径和固定镜像 manifest | 重新执行本组件 download，排除网络/认证问题，不以不存在版本重打标签 |
| Gateway 已就绪但 404 | Route parent/sectionName、Host、路径与 generation | 修复声明；验证正常和不匹配 Host/路径两个方向 |
| Route 引用错误 / 5xx | ResolvedRefs reason、Service/EndpointSlice、Grant 及目标端口 | 恢复精确后端或最小授权，再检查当前代状态和真实业务 |
| HTTPS 失败 | 不加 `-k` 检查域名、SNI、有效期、CA、Secret 类型和 Listener | 替换正确证书；等候实际证书切换并重做客户端校验 |
| 单节点入口失败 | Local 策略下本节点是否有 Ready 数据面端点 | 修入口设备健康节点集合；恢复时同时测其它入口与业务 |
| 配置长期不生效 | observedGeneration、控制器日志、API 连通性和资源权限 | 区分声明拒绝与控制器失联；恢复原声明或权限后等候当前代收敛 |

诊断不执行全局 wipe、不删除共享 CRD，也不通过重装 Kubernetes 处理网关配置错误。故障期间保存配置摘要、对象 UID/状态、事件及日志，私钥与 kubeconfig 不进入公开工单。

## 证书与副本维护

证书轮换先从客户证书系统取得新链与匹配私钥，核对域名、有效期和信任链，将旧版本保存在受控凭据备份中。在同一个 Secret 上替换内容：

```bash
kubectl create secret tls gateway-tls -n envoy-gateway-system --cert=/secure/orders-new-fullchain.pem --key=/secure/orders-new-key.pem --dry-run=client -o yaml | kubectl apply --server-side --field-manager=kubeauto-gateway-certificates -f -
```

使用不会输出敏感 YAML 的受控终端，避免 shell tracing 与命令管道日志泄漏。控制器通过 watch 收敛；完成标准是客户端实际读到新证书，CA/域名校验通过且业务正常，不能仅凭 Secret resourceVersion 已改变。若信任链或证书内容不正确，恢复原 Secret 并重复验证；CA 轮换需要客户端信任分阶段配合，不包含在本次证书内容轮换承诺中。

扩缩副本修改本套 `*_replicas` 后只执行本套 `07 --tags`。允许 2～10，需有相应资源和合格节点；PDB 不等于可忽略可用容量。确认 Deployment 收敛、Pod 分布、Ready 端点及请求恢复后结束。应用幂等、重连、长连接和维护窗口由业务负责人确认，不能承诺每条连接无损。

## 备份与恢复

网关保存声明和证书，不保存应用数据库。备份至少包括本集群 config.yml/hosts、GatewayClass/Gateway/Route/Grant 原始声明、EnvoyProxy、固定 Chart 与 CRD 校验清单，以及加密保存的 TLS Secret 与对应密钥管理记录。还要保存入口设备/DNS 配置和该产品修订身份。普通 `kubectl get -o yaml` 含 status 与服务端字段，恢复时使用经审查的声明，不直接回放 resourceVersion/uid/status。

| 故障范围 | 恢复顺序 | 完成判据 |
| --- | --- | --- |
| 单 Route 误改 | 恢复该 Route 原声明，确认后端/Grant 未变 | 当前代 Accepted/ResolvedRefs 和业务读回一致 |
| Secret 误改 | 恢复受控证书版本 | 客户端证书身份、信任及业务均通过 |
| 控制器意外移除 | 保留共享 CRD与业务声明，执行本套产品入口收敛控制器 | Class/Gateway/Route 当前代状态与入口请求恢复 |
| 仅本套网关卸载后恢复 | 复用保留命名空间/Secret，打开 install、关闭 uninstall，再执行本套入口；恢复合法 Route/Grant | 证书、授权、流量均验证 |
| 整个 Kubernetes 集群丢失 | 先按既有集群已验收恢复路径恢复 API、凭据及应用，再恢复网关声明与证书 | 集群身份、后端数据与完整入口链分别验证 |

恢复期间不要盲目降级标准 CRD，也不要以切 Git 分支替代集群/应用恢复。若产品命令超时，结果可能部分完成：先查现有对象、Helm release 状态和业务，再决定重复同一入口；固定名字与所有权检查支持收敛，但不会自动撤销业务变更。

## 卸载

卸载只针对一个实现。先在变更窗口停止该入口的新流量，确认无业务仍引用其 GatewayClass/Gateway，备份并显式移除或解除本套 Route/ListenerSet 引用。没有确认这些依赖前不要执行卸载，也不要为了绕过保护批量删除 Route。

以 Envoy Gateway 为例，设置 `envoy_gateway_install: "no"`、`envoy_gateway_uninstall: "yes"`，执行：

```bash
kubecli setup prod 07 --tags envoy-gateway
kubectl get gatewayclass kubeauto-envoy --ignore-not-found
kubectl get gateway kubeauto -n envoy-gateway-system --ignore-not-found
helm list -n envoy-gateway-system --all
kubectl get crds
```

产品发现 Route 仍引用该控制器命名空间，或其它 Gateway 仍使用本套 Class 时拒绝卸载。成功时仅移除自己的 Gateway、Class、EnvoyProxy 与 Helm release；保留命名空间、Secret、标准和扩展 CRD。保留资源由客户生命周期流程决定，不能随意删除共享 schema。

随后确认另一套网关及既有 ingress-nginx 的业务探针不受影响，将 uninstall 复位为 no。Traefik 使用自己的字段和 tag；不会调用 Envoy Gateway 卸载。恢复见上节，不以重装整个项目代替单组件恢复。

## 参数速查

下表字段均在 `clusters/<cluster>/config.yml`，前缀分别为 `envoy_gateway_` 与 `traefik_`。版本值由产品生成；配置修改后执行所属组件的 setup 收敛，不自动热改本地文件。

| 后缀 | 类型 / 范围 | 本项目默认 | 作用与约束 |
| --- | --- | --- | --- |
| install / uninstall | yes/no 或布尔值 | no / no | 互斥；都关闭表示不操作，不表示删除 |
| ver | 固定字符串 | 表中版本 | 拒绝 latest 与未经维护接受的版本 |
| namespace | DNS label，2～40 字符 | 各自系统命名空间 | 专属所有权；禁止 kube-system、default、ingress-nginx 等保留名；投产后不以改名搬迁资源 |
| replicas | 整数 2～10 | 2 | 控制器及 Envoy 数据面副本；至少两个合格节点 |
| image_prefix | registry/路径，不带 scheme | registry.talkschool.cn:5000/brinnatt | 仅影响本套镜像；私仓认证与可达性需现场落实 |
| node_selector | 非空字符串映射 | kubernetes.io/os: linux | 选择合格节点，影响调度；不能用单节点标签满足双故障域 |
| service_type | NodePort | NodePort | 本次不接入外部 LoadBalancer 控制器 |
| http_node_port / https_node_port | 不同整数，30000～32767 | 主选 30080/30443，备选 31080/31443 | 全集群不可冲突，入口设备端口同步维护 |
| external_traffic_policy | Cluster / Local | Cluster | Local 要求入口节点有本地就绪端点；源地址语义不同 |
| tls_secret | 空串或 Secret 名 | 空串 | 空串只创建 HTTP Listener；生产 HTTPS 必须预先创建本命名空间 TLS Secret |

不要在这些字段之外添加臆造参数。上游高级能力及其本项目边界见[白皮书](technical-whitepaper.md#生命周期与扩展)，版本、制品和 schema 维护见[开发手册](development-manual.md#版本维护)。

## 验证边界

新增组件的验收入口为 `bash tests/run_gateway_regression.sh status`，矩阵为 [gateway-test-matrix.yaml](../../../tests/gateway-test-matrix.yaml)。它只覆盖两套网关的新增影响面，不调用既有产品全量回归。

当前本地已验证固定 schema、两 Chart 实际渲染、Ansible tag 隔离、默认关闭、参数/所有权拒绝、陈旧状态拒绝、卸载引用保护、镜像准备调用范围、UID 清理及 durable 终态拒绝合同。HTTP/WebSocket/gRPC 夹具只完成本地协议往返，不代表流量已经通过现场网关。

制品双端核验、现场安装/路由/TLS/隔离/协议/故障/生命周期/观测/稳定性/并存、完整官方资料研究与文档签收、最终干净完整回归均未完成。本文不包含实测性能数字，不对外宣称新增组合 GA。最终回归的完整范围仅为新增网关适用项，从新增组件干净安装开始，复用原有 1.36.6 集群。
