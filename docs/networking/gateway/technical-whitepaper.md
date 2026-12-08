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

这一分离也解释了配置为什么不是一次同步提交：Provider 发现资源后，Translator 检查 Listener 的协议、主机交集、绑定权限和引用，分别产生代理配置的中间表示与基础设施的中间表示；状态管理器再将判定写回 Kubernetes。历史 watching 设计使用进程内发布/订阅，把多次变化合并为最新快照，避免慢消费者积压每一个事件。它表达的是按最新声明持续收敛，不提供每次 YAML 提交都立即成为数据面版本的承诺。因此客户端应等待当前代状态并发起业务探针，不能用 API 写入顺序代替生效确认。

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

例如 `/orders/123` 使用 ReplacePrefixMatch 将 `/orders` 替换成 `/api`，后端收到 `/api/123`；ReplaceFullPath 则把整个路径替换掉，不保留 `/123`。同一规则不能同时使用重定向与 URLRewrite。标准的固定主机/路径改写也不同于 Envoy HTTPRouteFilter 的 RE2 正则、按请求头或后端 DNS 改写主机，这些专属扩展尚未进入项目操作面。原 Host 被放入 X-Forwarded-Host 也不意味着它已经可信。

头部修改需同时考虑方向与时序：`add` 追加现有值，`set` 替换，`remove` 删除；RequestHeaderModifier 不改返回客户端的响应，ResponseHeaderModifier 不改发往后端的请求。Envoy 的 ClientTrafficPolicy 还可在路由前改请求头、在返回前最终改响应头，晚期 set/remove 可以覆盖路由过滤器的结果；`addIfAbsent` 仅提供缺省值，不能强制安全策略。因此认证头不能依赖追加语义，安全响应头也不能只检查某一个中间层。本项目未封装这些全局策略。

WebSocket 先通过 HTTP Upgrade，再转为长连接；握手成功不能证明双向消息可用。gRPC 使用 HTTP/2 与帧、状态 trailers；HTTP 200 不足以证明 RPC 成功，还需 `grpc-status=0` 和业务载荷正确。本项目夹具分别校验双向回显和 gRPC 帧回传，项目现场结论仍待验收。下游 HTTPS 与上游加密是两段连接：终止 TLS 不自动为后端开启 mTLS。

GRPCRoute 可按服务与方法匹配，Exact 与正则的支持层不能混为一谈；gRPC-Web 又是客户端协议转换能力，不由一次 unary RPC 回传证明。Envoy 上游默认请求超时 15 秒可能截断长流，BackendTrafficPolicy 可分别设置整个响应等待、最大流时长和无活动超时；关闭总超时也不会自动回收闲置流。本项目没有交付统一的流式超时策略，当前 unary 验收不能外推到无限长流或 gRPC-Web。

还要区分“选哪个后端 Service”和“选该 Service 的哪个端点”。HTTPRoute 的 70/30 权重描述前一层；Envoy 默认 Least Request 算法按活动请求选择后一层端点，上游另有 Round Robin、Random、Consistent Hash 和基于 ORCA 后端负载报告的策略。保持会话亲和不等于复制会话数据，ORCA 没有负载报告时也不能凭空判断后端容量。本项目未开放 BackendTrafficPolicy 的算法调优，跨实现可移植性不能由一次权重测试推导到这些专属策略。

超时可能发生在后端已完成写入而响应尚未到达时。客户端应使用业务幂等键或事务查询处理结果未知，不能因为返回 504 就盲目重发扣款。Envoy 上游提供 HTTPRoute request/backendRequest 超时和重试配置，Traefik 也有相应传输与路由参数；它们的默认值、协议覆盖和扩展范围并不天然相同。本项目不额外承诺统一超时/重试策略，需按业务接口和后续验收明确配置。

## 安全边界

两套实现默认仅允许同命名空间 Route 绑定 Listener。它约束的是 Route→Gateway；后端跨命名空间引用由 ReferenceGrant 单独控制。Same 并不等于租户级网络隔离，也不限制有权限修改 Gateway 的管理员。

Traefik 关闭 Kubernetes Ingress、Ingress CRD、NGINX 兼容 provider、dashboard 和匿名遥测，只启用 Gateway provider；按 GatewayClass 所有权标签过滤，并显式拒绝跨 provider 引用。启用 `strictTLSOptions`，TLS 私钥通过本命名空间 Secret 提供。关闭 provider 可以减少入口，但不能消除代理解析 HTTP/TLS 的风险。

Envoy 使用独立 controllerName，业务路由不依赖另一套实现。两套控制器仍需 Kubernetes RBAC 访问资源，不能把独立命名空间解释为对恶意集群管理员的隔离。生产要限制谁可以修改 GatewayClass、Gateway、ReferenceGrant、Secret 和网关命名空间内的 Route；跨团队资源配额和网络策略由平台安全策略负责。

Envoy 的威胁模型进一步区分了“能写 Route”和“能修改代理基础设施”。EnvoyProxy 的 Deployment/Service 等 patch 可以由控制器身份落地；如果业务人员能自由创建这类对象，可能借控制器权限注入不安全 Pod 配置。生产应由平台管理员维护 EnvoyProxy 和网关所在命名空间，业务人员仅维护被授权的 Route，不能把 Same Listener 当作防止权限提升的唯一措施。上游还提供关闭 `EnvoyProxyPatch`、准入字段白名单及 Pod Security 等控制，但本项目没有交付一套通用租户准入系统。授权方也必须控制 ReferenceGrant 的创建权限，否则跨命名空间引用保护可以被过度授权抵消。

Secret 保存的是敏感材料，不是加密保险箱：能读取 Secret 的身份仍可取得证书私钥。组织 CA、私钥保护、到期告警和轮换应形成闭环，实验室自行签发的证书不能直接成为客户生产 PKI。distroless 镜像减少 shell 和调试工具，非 root、只读根文件系统与 seccomp 降低容器内滥用空间，但均不替代漏洞修复。威胁模型里的发现和攻击树是特定时点的风险分析，不能当作当前固定版本存在可利用漏洞的证明；同样，版本更新也不能替代部署权限和业务探针复验。

业务 Listener 的证书与 Envoy 控制通道证书分开。默认 Chart 的 certgen 为控制器、代理等建立 TLS 身份；上游另可预先用 cert-manager 管理固定名称的 Secret，证书 DNS 名必须匹配 namespace 和集群域，certgen 对已有 Secret 保持不改。本项目使用固定 Chart 的默认路径，未交付组织 CA 接管控制通道或自动轮换服务，不能因业务证书轮换通过就推定控制通道 PKI 也已验收。

HTTP/2 还需要区分连接数和每连接并发流数：一个连接可以维持多个流，HPACK 压缩后的少量输入可能展开成较大的请求头并占用代理内存。Traefik 3.7.21 官方说明默认每请求头上限为 1 MiB、每连接并发流上限为 250；降低任一上限都可能拒绝合法的大头请求或高并发客户端，需要结合真实业务及前置设备限流验证。本项目当前未封装这两个调优参数，不能把 restricted Pod Security 或双副本解释为已经防御此类耗尽。

请求头的身份语义也取决于后端。Traefik 区分 `X-Auth-User`、`X_Auth_User` 和 `X.Auth.User`，部分 CGI/WSGI/PHP 后端却会把它们归一为同一变量；攻击者可利用别名绕过只覆盖规范头名的鉴权逻辑。上游 `aliasHeadersStrategy` 默认 `keep`，可选择 `delete` 或 `reject`，后两者也会影响合法的非规范头名。本项目未交付头部身份认证及该策略的配置入口，应用不得直接信任客户端身份头；新增可信身份注入时须将代理和后端的归一规则、拒绝路径一并评审和验收。

路径处理与消息长度也存在端到端边界。Traefik 默认归一化并清理路径中的点段与重复斜线，但默认允许若干编码保留字符；后端若再次解码或按不同规则解释分号、斜线，代理匹配与应用授权可能看到不同路径。业务授权应使用与最终处理一致的规范路径。默认流式代理会逐块检查 Content-Length，不能据此推导“完整正文验证后才发往后端”；全量 buffering 会增加内存和延迟，且未进入本项目配置面。

两套实现的安全默认值也不能互相类推。例如 Envoy Gateway 默认拒绝带下划线的请求头，HTTP/1 可表现为 400、HTTP/2 可表现为流重置；Traefik 的上述别名策略默认保留。依赖非规范头名的应用应在接口评审时识别差异，不能为了消除一个 400 就直接放宽整个入口的保护。上游可通过 ClientTrafficPolicy 改变该行为，但它仍未进入本项目已验收配置面。

Host 的规范化也不能从旧入口推断。Envoy 默认不会移除域名末尾的点，`example.com.` 因此可能不匹配声明的 `example.com`；ClientTrafficPolicy 可改变这一点，却不属于本项目当前配置项。CONNECT 则把 HTTP 请求升级为到后端的隧道，改变了可检查的请求边界；本项目未开放通用正向代理或 CONNECT 扩展，不能把普通 HTTPS 终止和隧道转发视作同一种能力。

TLS 最低版本、密码套件和密钥交换还受固定二进制的 Go 运行库影响。Traefik 官方默认最低 TLS 1.2；放宽旧版本、显式覆盖套件或曲线可能改变安全性与客户端兼容性。本项目不提供 TLSOption CRD provider，也未验收后量子强制协商，不能将上游算法说明当作本次交付保证。证书校验、域名、旧协议拒绝及证书轮换分别由实际客户端验收。

Envoy 上游本地限速按每个代理实例独立计数，扩副本会改变总额度；全局限速通过外部 Rate Limit Service 及 Redis 等存储共享额度，并引入额外可用性依赖。即使 Policy 指向 Gateway，额度仍按每条路由计量。两者同时使用时请求先过本地检查、再过全局检查。本项目未部署这些策略或服务；验收中的每套 25 RPS 是测试客户端节流，不能当作网关已具备生产抗攻击限速。

HTTP Flood、漏洞扫描、证书盗用和配置越权是不同问题。新控制器不能替代补丁管理、外部访问限流、凭据保护和应用安全。WAF、OIDC、JWT、外部鉴权、限速、插件与请求体检查都有各自依赖和失败模式，不能因上游支持就自动宣称本次已交付。Traefik 官方[多租户建议](https://doc.traefik.io/traefik/v3.7/security/multi-tenant-kubernetes/)强调专属实例与最小权限；本项目的 Same Listener 只是其中一个控制点。

## 故障与容量

默认每个控制器至少两个副本，Envoy 数据面也至少两个副本，按节点 hostname 分散并配置 PDB。PDB 约束自愿驱逐，不能阻止节点断电、直接删 Pod 或进程崩溃；两个副本若依赖同一外部设备，仍共享该设备故障域。

`externalTrafficPolicy=Cluster` 允许节点把流量转给其他节点的就绪端点，客户端原始源地址可能被改写；Local 只选择本节点就绪端点，入口设备必须仅投递到有健康网关副本的节点。Local 有利于保留来源地址，却不能使没有本地端点的节点自动可用。日志中 X-Forwarded-For 也不天然可信，需按真实前置代理来源配置和验证信任链。

这还不同于代理到后端是否使用客户端地址。Envoy 的 L4 设计采用非透明代理，后端看到代理的源地址与端口；将 Service 设成 Local 不会把这段连接变成透明代理。透明转发需要额外网络权限和使回包经过代理的路由，仍不等于保留原客户端端口。本项目没有引入这类权限或回程路由改造。

Envoy 上游 graceful shutdown 会启动 listener drain、撤销健康、等待连接或超时；默认 drainTimeout 60 秒、minDrainDuration 10 秒。长连接和外部设备健康收敛仍会影响结果。Traefik 的进程生命周期也需结合 termination 和入口设备行为判断。项目不会从两个 Ready 副本推导“零中断”。

CPU 成本随 TLS 握手、请求率、头/体处理和过滤器增长；内存受并发连接、HTTP/2 流、缓存和配置规模影响。扩副本既增加容量，也增加 API watch、证书和路由状态副本。Envoy 控制面与数据面要分别观察，Traefik 要同时观察代理负载和配置处理。验收计划中的 10 分钟、4 并发、每套最多 25 请求/秒只用于有限稳定性验证，尚未形成性能结果，也不是生产容量或 SLA。

Envoy 的过载管理还可能在 Pod 仍 Ready 时拒绝请求。v1.10 默认 Bootstrap 为每个代理设置跨 Listener 的 50,000 下游连接上限；配置容器内存 limit 时，堆监控上限为它的 80%，在该堆上限的 95% 尝试释放空闲堆、98% 对新 HTTP 请求返回 `503 envoy overloaded`。本项目为代理设置 512Mi limit，对应的后一个堆阈值约为 401Mi，这是按官方默认公式计算，尚非项目负载实测。容器总内存还包括线程栈等非堆内存，不能直接按 Kubernetes 内存百分比判断动作是否已触发；就绪和指标 Listener 会绕过过载管理，故巡检必须保留业务探针。

这些保护也不是同一类限流。ClientTrafficPolicy 的连接限制计数不跨代理同步，HTTP Listener 与 HTTPS/TLS Listener 的计数共享方式也不同；BackendTrafficPolicy 的熔断分别限制上游连接、并行请求和等待队列，队列溢出可快速返回 503；带宽限制则暂停正文传输、等待令牌恢复，通常表现为变慢。后两者按代理及相应后端/路由计量，给 Gateway 附策略不等于整个网关共享一个额度。本项目没有开放这些策略的调优入口，扩副本不能视为保持全局配额不变。

## 生命周期与扩展

项目把固定 Chart、CRD bundle 和校验清单随源码保存，运行时不从 latest 在线获取安装逻辑。标准 CRD 缺失时创建，已有定义必须匹配固定 schema；不静默升级、不强占 field manager、不在卸载时删除 CRD。标准 schema 的维护与控制器版本维护因此分开：前者涉及所有消费者，不能通过卸载一个实现来处理。

本次 Traefik 是开源 Proxy 发行版。官网同一目录还包含 Hub 专属 API key、JWT/OIDC、分布式限速、HMAC、LDAP、OPA 和 Coraza WAF 配置，不能直接套用为本发行版的内建能力。开源 Proxy 可通过插件扩展某些功能，但插件引入额外代码、信任与维护责任，本项目没有启用。Hub 的商业支持、API 管理和性能宣传也不构成本次交付保证。

开源插件也有不同执行模型：Yaegi 在进程内解释 Go，支持 middleware 和 provider；WASM 编译为模块，目前用于 middleware。模块隔离不能替代插件来源审查和资源约束。另一项 FastProxy 属于实验性代理实现，遇到 HTTP/2 上游会回退常规代理，且存在 tracing 和 OTel 指标限制；因此上游的性能说明不能外推到所有协议和监控场景。本项目未启用这些实验入口，保留固定版本的常规代理路径。

例如为插件开放宿主目录，会把文件访问能力交给该插件；允许不安全的 WASM 执行选项又会改变原有隔离假设。上游插件安装要求静态声明模块名与版本，可配置 hash 校验，WASM 另有环境变量、挂载和 `useUnsafe` 选项。挂载时拒绝越界符号链接只保护这一条路径，不能证明插件代码可信。使用本地插件虽不必经过公共目录，也仍需管理代码来源、版本和权限；因此插件不能作为临时修复路由问题的随手开关。

Envoy 的 Backend 扩展解决标准 Service 之外的后端寻址，默认不启用。v1.10 可表示 IP、FQDN、Unix 域套接字和同命名空间 KubernetesService，但 HTTPRoute 不能直接使用其中的 Unix 套接字类型。FQDN 由代理解析，缺少 Kubernetes EndpointSlice 提供的就绪、区域和端点排空语义；KubernetesService 类型则保留原有端点发现。套接字的创建、挂载和生命周期仍由管理员负责，声明 Backend 不会自动准备这些基础设施。

更宽泛的 DynamicResolver 可按请求 Host 或 SNI 决定目的地，默认拒绝 localhost/loopback 仍不足以防止访问其它内部地址。开放这种能力前必须同时评审谁能写声明、目的地授权和出站网络限制，否则入口代理可能成为越权访问内网的通道。上游也支持 Service 配合 FQDN EndpointSlice 路由外部服务；这些是能力边界说明，本项目未交付外部后端或动态目的地的 GA 操作路径。

EnvoyExtensionPolicy 在代理请求链中加入 Wasm、Lua 或外部处理等逻辑；不同于它，EnvoyPatchPolicy 直接修改生成的 xDS。后者默认关闭，资源命名和底层代理 API 的演进使它始终是不稳定接口。v1.10 默认启用新的 xDS 命名方式，旧补丁按历史 Listener 名和数组下标定位可能失效；错误或恶意补丁还可能注入代码、访问内网及读取代理凭据。本项目未开启该接口，不能把它当作规避标准配置限制的生产捷径。

Wasm 的分发也是一条独立供应链。远端 HTTP/OCI 模块先由控制器取得并缓存，再供代理下载，不是代理原生执行一个普通容器镜像；缓存失效、下载失败和首次加载都会影响可用性。设计用 mTLS、命名空间凭据及不可猜测的下载 URL 保护私有模块，但管理员取得 config dump 后仍可能看到下载地址。本地注册模块可避开远端下载，文件却必须由镜像或卷预先提供，声明本身不负责分发。未来启用时需固定代码摘要、审查访问权限及加载失败行为，不能只验证“增加了一个响应头”。

Envoy 上游提供 ClientTrafficPolicy、BackendTrafficPolicy、SecurityPolicy、Backend、HTTPRouteFilter、扩展服务、WASM/Lua/动态模块，以及外部鉴权、全局限速等能力。策略目标、优先级和外部服务可用性会直接改变失败行为。Traefik 上游提供 Middleware、TraefikService、ACME、多个 provider、可观测性输出和插件。本项目首版不开放这些扩展的 GA 操作面，Traefik CRD provider 明确关闭；Envoy 扩展 CRD 的存在也不表示全部策略已验收。

理解 Envoy 扩展时，先判断策略作用于连接哪一侧：ClientTrafficPolicy 管客户端到 Listener 的 TLS、连接和协议；BackendTrafficPolicy 管代理到后端的连接、负载与弹性；SecurityPolicy 管认证、授权和跨域。策略只能直接选择本命名空间目标，更具体的 Route/rule 或 Listener 策略优先，同级冲突通常先比较创建时间、再比较名称。Gateway 自有 Listener 和 ListenerSet 的 Listener 是不同的兄弟作用域。BackendTrafficPolicy、SecurityPolicy 未指定 `mergeType` 时采用最具体策略，并非自动累加全部父策略；显式 StrategicMerge 与 JSONMerge 对数组的处理也不同。安全策略合并后，Secret/后端引用仍按最初声明该字段的策略命名空间解析。增加路由级策略因此可能替换平台默认保护，必须评审实际有效配置及修改权限；本项目当前不向业务开放这些策略的 GA 入口。

TCP/UDP/TLS passthrough、HTTP/3、多集群、Gateway 合并与 ListenerSet 委派、外部 LoadBalancer、自动证书签发及跨实现自动切换，均不在本次集成验收范围。了解这些能力有助于识别配置与依赖的变化，但不需要为当前新增网关把它们部署到实验室。

部署模式同样影响隔离边界。Envoy 默认把数据面资源放在控制器命名空间；上游 Gateway Namespace Mode 改为在每个 Gateway 的命名空间创建资源，需要跨命名空间基础设施权限，代理到控制器的认证也改为服务端 TLS 加投射 ServiceAccount JWT。它与 Merged Gateways 不能同时使用。Merged Gateways 把多个 Gateway 的监听器合入一组代理，减少资源同时扩大共享故障面；新部署的监听器委派，上游优先建议标准 ListenerSet。本项目采用专属命名空间内单 Gateway 的默认模式，未开放上述替代模式或委派接口，不以多个标准对象的存在声称具有强租户隔离。

版本生命周期与项目生命力分别管理。固定 Traefik 3.7.21 在该版本官方支持表中处于安全维护阶段，不能称为长期 LTS；后续要在安全支持结束前评审新的 minor。任何实现失去维护时，标准 Route 降低替代成本，但替代仍需核对字段、策略、证书、入口设备和业务语义。本次不启动旧现场迁移。
