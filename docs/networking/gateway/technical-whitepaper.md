# Gateway API 网关技术白皮书

本手册面向平台架构师、安全负责人和运维人员，说明 Envoy Gateway 与 Traefik 的控制、转发和隔离机制，以及本项目如何保持两套实现独立。读者需了解 Kubernetes Service、命名空间、TLS 和 HTTP。业务操作见[用户与运维手册](operations-manual.md)，维护接口见[开发手册](development-manual.md)。

**验收状态：新增接入仍为候选，尚未取得本项目现场 GA。** Kubernetes 1.36.6 原 GA 保留；本文的官方机制不能代替新增组件的现场验收。版本组合及操作证据以[验证边界](operations-manual.md#验证边界)为准。

目录：[标准与实现](#标准与实现) · [控制与请求路径](#控制与请求路径) · [声明和状态](#声明和状态) · [路由与协议](#路由与协议) · [安全边界](#安全边界) · [故障与容量](#故障与容量) · [生命周期与扩展](#生命周期与扩展)。

## 标准与实现

Gateway API 是 Kubernetes SIG Network 维护的 API 规范；Envoy Gateway 和 Traefik 是实现规范的控制器。API 本身不监听业务端口，也不创建外部负载均衡设备。选择标准接口可以降低业务声明与某个控制器的绑定，但不保证实现永不退役，也不保证不同实现的扩展策略可以互换。

本项目主选 Envoy Gateway，备选 Traefik。两者分别拥有开关、镜像下载集合、Helm release、命名空间、GatewayClass、端口和卸载入口，默认均关闭。启用一套不要求安装另一套，也不要求停用既有 ingress-nginx。它们共用标准 API 的 schema，关系与两个应用共用 Kubernetes Service API 相同：共享接口定义不构成相互运行依赖。卸载控制器不删除共享 CRD。

| 层次 | Envoy Gateway | Traefik | 替代边界 |
| --- | --- | --- | --- |
| 业务声明 | HTTPRoute、GRPCRoute、ReferenceGrant | 相同标准对象 | 仅共同支持且已验证的字段可作为可移植契约 |
| 控制入口 | `kubeauto-envoy` GatewayClass | `kubeauto-traefik` GatewayClass | Class 与 Gateway 由各自入口维护 |
| 控制与转发 | Envoy Gateway 控制器 + 独立 Envoy 数据面 | Traefik 进程发现配置并转发请求 | 故障与资源模型不同，不能只比较 Pod 数 |
| 实现扩展 | EnvoyProxy；上游另有多种 Policy | 上游 Middleware、TraefikService 等 | 本项目只使用 EnvoyProxy 配置基础设施；不承诺扩展可互换 |
| 服务暴露 | 独立 NodePort | 独立 NodePort | 外部 VIP、DNS、设备由现场管理，不由另一套网关承载 |

“主选/备选”是平台选择顺序，不是自动故障切换关系。本项目不在两套网关之间安装额外调度器或共享状态服务，也不自动转移既有现场流量。

## 控制与请求路径

图中虚线表示配置协调，实线表示业务请求。两套网关只共享标准 API，流量不在它们之间串联。

```mermaid
flowchart TB
  CFG["本套 config.yml / kubecli"] -. 安装与声明 .-> API["Kubernetes Gateway API"]
  API -. watch .-> EG["Envoy Gateway 控制器"]
  API -. watch .-> TR["Traefik 副本"]
  EG -. xDS 配置 .-> EP["Envoy 数据面副本"]
  C1["主选入口 NodePort"] --> EP
  C2["备选入口 NodePort"] --> TR
  EP --> APP["已授权的业务 Service / 端点"]
  TR --> APP
```

Envoy Gateway 控制器不转发图中的业务请求；Traefik 则在同一进程内处理发现与转发。下表进一步区分路径与状态归属。

| 路径 | 顺序 | 谁保存权威状态 |
| --- | --- | --- |
| 通用声明 | 集群 `config.yml` → `kubecli setup ... 07 --tags <组件>` → 固定 Chart 与 Gateway 对象 → Kubernetes API | Kubernetes 保存资源；配置文件保存产品意图 |
| Envoy 控制 | API watch → Gateway API 翻译 → 中间表示 → xDS 配置 → Envoy | 控制器持续协调；Envoy 持有已接收的运行配置 |
| Envoy 请求 | 客户端 → 节点 NodePort → Envoy Listener → HTTP/gRPC 路由 → 后端 Service 对应端点 | 请求不经过 kubecli 或 Envoy Gateway 控制器 |
| Traefik 控制 | API watch → Gateway provider → 内存动态配置 → 路由器/服务 | Kubernetes 资源为声明源；每个 Traefik 副本独立发现和应用配置 |
| Traefik 请求 | 客户端 → 节点 NodePort → Traefik EntryPoint → 路由器 → 后端端点 | 请求由 Traefik 本身处理 |

Envoy 的控制器与代理分离：控制器短时不可用时，仍存活的 Envoy 可以继续使用已接收配置；新路由、端点和证书变化可能无法及时生效。不能把“当前请求成功”解释为控制面健康。Envoy 数据面 Pod 自身消失时，其连接仍可能中断，控制器存活也不会接管 TCP 连接。官方[系统设计](https://gateway.envoyproxy.io/community/design/system-design/)解释 Provider、Infra Manager 与 xDS 的职责；该设计文档中的历史表述需由 v1.10 的[部署模式](https://gateway.envoyproxy.io/v1.10/tasks/operations/deployment-mode/)校正。

Traefik 的路由发现和代理在同一进程。删除一个副本同时移除该副本的连接与配置缓存，其余健康副本继续服务；新副本仍需从 API 重建配置。它默认直接选择后端 Pod 端点，不能把 Service 的存在等同于请求必经 ClusterIP。上游 NativeLB 可以改为经过 Service IP，本项目不设置该扩展。[官方 Gateway provider](https://doc.traefik.io/traefik/v3.7/reference/install-configuration/providers/kubernetes/kubernetes-gateway/)与[路由配置](https://doc.traefik.io/traefik/v3.7/reference/routing-configuration/kubernetes/gateway-api/)给出该区别。

## 声明和状态

GatewayClass 决定由哪个实现协调。Gateway 定义监听器、TLS 证书和允许哪些 Route 绑定；HTTPRoute/GRPCRoute 定义匹配及后端。Service 名、namespace 和端口构成后端身份。ReferenceGrant 由被引用对象所在命名空间授权，不能由请求方单方面授予自己权限。

例如 `envoy-gateway-system/orders` HTTPRoute 引用 `orders/orders-api:8080`，即使 Route 的 `parentRefs` 合法，后端命名空间没有匹配授权时仍应出现 `ResolvedRefs=False`。添加只允许该来源命名空间引用指定 Service 的 ReferenceGrant 后，引用才可能成立。授权成立仍不说明 Service 有 Ready 端点。

| 观察值 | 可以得出的结论 | 下一步 |
| --- | --- | --- |
| API 请求成功 | schema 与 admission 已接受声明 | 等待控制器处理当前 generation |
| GatewayClass `Accepted=True` | 实现接受该类 | 检查 Gateway 监听器和基础设施 |
| Gateway `Programmed=True` | 控制器报告配置已编程 | 检查 Route 与真实请求 |
| Route `Accepted=True` | 路由被对应父 Gateway 接纳 | 同时检查该 parent 的 `ResolvedRefs` |
| Route `ResolvedRefs=False` | 至少一个引用不能使用 | 检查 reason、Service/Secret、ReferenceGrant |
| 真实业务响应正确 | 本次请求的网络、TLS、路由及后端链成立 | 核对其他入口、故障及恢复场景 |

每项 condition 的 `observedGeneration` 必须对应对象当前 `metadata.generation`；旧的 True 不能证明本次改动生效。Route 可以有多个 parent，各 parent 的结果分别判断。本项目安装等待当前代的 Class Accepted 与 Gateway Programmed；业务上线还必须核对 Route 和响应，不能只看安装成功标志。

## 路由与协议

Host 与路径共同决定 HTTPRoute 匹配。Exact `/orders` 只匹配该路径；PathPrefix `/orders` 按路径段匹配 `/orders/123`，不应匹配 `/orders-old`。更具体规则和同优先级冲突依 Gateway API 规范处理，不以 YAML 文件排列推断所有冲突结果。

RequestHeaderModifier 在转发前修改请求头；URLRewrite 改写发送给后端的路径或主机，浏览器地址不随之变化。RequestRedirect 返回重定向，客户端会建立新的请求。二者不能混为同一种发布手段。后端权重控制选择比例，70/30 不表示任意 10 个请求必定是 7/3，也不复制会话或数据库状态。

WebSocket 先通过 HTTP Upgrade，再转为长连接；握手成功不能证明双向消息可用。gRPC 使用 HTTP/2 与帧、状态 trailers；HTTP 200 不足以证明 RPC 成功，还需 `grpc-status=0` 和业务载荷正确。本项目夹具分别校验双向回显和 gRPC 帧回传，项目现场结论仍待验收。下游 HTTPS 与上游加密是两段连接：终止 TLS 不自动为后端开启 mTLS。

超时可能发生在后端已完成写入而响应尚未到达时。客户端应使用业务幂等键或事务查询处理结果未知，不能因为返回 504 就盲目重发扣款。Envoy 上游提供 HTTPRoute request/backendRequest 超时和重试配置，Traefik 也有相应传输与路由参数；它们的默认值、协议覆盖和扩展范围并不天然相同。本项目不额外承诺统一超时/重试策略，需按业务接口和后续验收明确配置。

## 安全边界

两套实现默认仅允许同命名空间 Route 绑定 Listener。它约束的是 Route→Gateway；后端跨命名空间引用由 ReferenceGrant 单独控制。Same 并不等于租户级网络隔离，也不限制有权限修改 Gateway 的管理员。

Traefik 关闭 Kubernetes Ingress、Ingress CRD、NGINX 兼容 provider、dashboard 和匿名遥测，只启用 Gateway provider；按 GatewayClass 所有权标签过滤，并显式拒绝跨 provider 引用。启用 `strictTLSOptions`，TLS 私钥通过本命名空间 Secret 提供。关闭 provider 可以减少入口，但不能消除代理解析 HTTP/TLS 的风险。

Envoy 使用独立 controllerName，业务路由不依赖另一套实现。两套控制器仍需 Kubernetes RBAC 访问资源，不能把独立命名空间解释为对恶意集群管理员的隔离。生产要限制谁可以修改 GatewayClass、Gateway、ReferenceGrant、Secret 和网关命名空间内的 Route；跨团队资源配额和网络策略由平台安全策略负责。

HTTP Flood、漏洞扫描、证书盗用和配置越权是不同问题。新控制器不能替代补丁管理、外部访问限流、凭据保护和应用安全。WAF、OIDC、JWT、外部鉴权、限速、插件与请求体检查都有各自依赖和失败模式，不能因上游支持就自动宣称本次已交付。Traefik 官方[多租户建议](https://doc.traefik.io/traefik/v3.7/security/multi-tenant-kubernetes/)强调专属实例与最小权限；本项目的 Same Listener 只是其中一个控制点。

## 故障与容量

默认每个控制器至少两个副本，Envoy 数据面也至少两个副本，按节点 hostname 分散并配置 PDB。PDB 约束自愿驱逐，不能阻止节点断电、直接删 Pod 或进程崩溃；两个副本若依赖同一外部设备，仍共享该设备故障域。

`externalTrafficPolicy=Cluster` 允许节点把流量转给其他节点的就绪端点，客户端原始源地址可能被改写；Local 只选择本节点就绪端点，入口设备必须仅投递到有健康网关副本的节点。Local 有利于保留来源地址，却不能使没有本地端点的节点自动可用。日志中 X-Forwarded-For 也不天然可信，需按真实前置代理来源配置和验证信任链。

Envoy 上游 graceful shutdown 会启动 listener drain、撤销健康、等待连接或超时；默认 drainTimeout 60 秒、minDrainDuration 10 秒。长连接和外部设备健康收敛仍会影响结果。Traefik 的进程生命周期也需结合 termination 和入口设备行为判断。项目不会从两个 Ready 副本推导“零中断”。

CPU 成本随 TLS 握手、请求率、头/体处理和过滤器增长；内存受并发连接、HTTP/2 流、缓存和配置规模影响。扩副本既增加容量，也增加 API watch、证书和路由状态副本。Envoy 控制面与数据面要分别观察，Traefik 要同时观察代理负载和配置处理。验收计划中的 10 分钟、4 并发、每套最多 25 请求/秒只用于有限稳定性验证，尚未形成性能结果，也不是生产容量或 SLA。

## 生命周期与扩展

项目把固定 Chart、CRD bundle 和校验清单随源码保存，运行时不从 latest 在线获取安装逻辑。标准 CRD 缺失时创建，已有定义必须匹配固定 schema；不静默升级、不强占 field manager、不在卸载时删除 CRD。标准 schema 的维护与控制器版本维护因此分开：前者涉及所有消费者，不能通过卸载一个实现来处理。

Envoy 上游提供 ClientTrafficPolicy、BackendTrafficPolicy、SecurityPolicy、Backend、HTTPRouteFilter、扩展服务、WASM/Lua/动态模块，以及外部鉴权、全局限速等能力。策略目标、优先级和外部服务可用性会直接改变失败行为。Traefik 上游提供 Middleware、TraefikService、ACME、多个 provider、可观测性输出和插件。本项目首版不开放这些扩展的 GA 操作面，Traefik CRD provider 明确关闭；Envoy 扩展 CRD 的存在也不表示全部策略已验收。

TCP/UDP/TLS passthrough、HTTP/3、多集群、Gateway 合并与 ListenerSet 委派、外部 LoadBalancer、自动证书签发及跨实现自动切换，均不在本次集成验收范围。了解这些能力有助于识别配置与依赖的变化，但不需要为当前新增网关把它们部署到实验室。

版本生命周期与项目生命力分别管理。固定 Traefik 3.7.21 在该版本官方支持表中处于安全维护阶段，不能称为长期 LTS；后续要在安全支持结束前评审新的 minor。任何实现失去维护时，标准 Route 降低替代成本，但替代仍需核对字段、策略、证书、入口设备和业务语义。本次不启动旧现场迁移。
