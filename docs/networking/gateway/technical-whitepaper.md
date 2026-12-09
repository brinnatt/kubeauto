# Gateway API 网关技术白皮书

本手册面向平台架构师、安全负责人和运维人员，说明 Envoy Gateway 与 Traefik 的控制、转发和隔离机制，以及本项目如何保持两套实现独立。读者需了解 Kubernetes Service、命名空间、TLS 和 HTTP。业务操作见[用户与运维手册](operations-manual.md)，维护接口见[开发手册](development-manual.md)。

Kubernetes 1.36.6 原 GA 保留；本文的官方机制不能代替新增组件的现场验收。版本组合、实际结果和生产准入以[验证边界](operations-manual.md#验证边界)为准。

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

经过 ClusterIP 时，代理复用到后端的连接仍可能使请求长期落在相同 Pod，不能按请求总数推导 Kubernetes 均匀分配。TraefikService 还能在 Service 之上组合加权、基于来源地址的 HRW、镜像或故障接管；多层 Cookie 亲和需在每个选择层分别配置。HRW 用哈希减少路由状态，既不能识别 NAT 后的独立用户，也不复制后端状态。当前 Gateway 接入没有启用这些专属资源。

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

当前代 Accepted 也不表示所有代理副本已经同时切换。Traefik 在生成路由配置时更新 Route 状态，之后才将配置交给动态配置通道；配置分发和请求处理存在时间差。声明变更后应在有界窗口内确认新的业务结果，再检查不匹配路径等拒绝行为；超过窗口仍不收敛时停止变更并定位。故障与稳定性统计则持续记录真实错误，不能套用这种等待来抹去失败请求。

## 路由与协议

### 匹配、改写与响应处理

Host 与路径共同决定 HTTPRoute 匹配。Exact `/orders` 只匹配该路径；PathPrefix `/orders` 按路径段匹配 `/orders/123`，不应匹配 `/orders-old`。更具体规则和同优先级冲突依 Gateway API 规范处理，不以 YAML 文件排列推断所有冲突结果。

这与 Traefik 通用路由表达式的同名 matcher 不完全相同：通用 `PathPrefix` 按字符前缀匹配，可包含 `/orders-old`，通用 router 的默认优先级按规则字符串长度计算。Gateway provider 负责把标准资源翻译为内部路由，客户应按 HTTPRoute 的语义配置和验收，不能拿通用表达式的长度排序解释标准优先级。通用 ClientIP matcher 也不读取 X-Forwarded-For；不能把改写该头当作改变来源匹配的依据。

Traefik 还先规范化路径，再执行默认开启的路径清理：`/foo/%2E%2E/bar` 会成为 `/bar`，保留字符如 `%2F` 在匹配时保持编码。固定版本默认仍允许多种保留字符编码；若后端再次解码，代理与应用可能对目标路径产生不同理解，需要按业务协议评审，不能简单关闭 sanitizePath 来兼容错误客户端。Gateway provider 的回源协议也按标准判断：固定 v3.7.21 不再因 Service 端口为 443 或名称以 https 开头而自动启用 HTTPS，需 appProtocol 或 BackendTLSPolicy。专属 CRD provider 的端口推断规则不能套到这里。

RequestHeaderModifier 在转发前修改请求头；URLRewrite 改写发送给后端的路径或主机，浏览器地址不随之变化。RequestRedirect 返回重定向，客户端会建立新的请求。二者不能混为同一种发布手段。后端权重控制选择比例，70/30 不表示任意 10 个请求必定是 7/3，也不复制会话或数据库状态。

例如 `/orders/123` 使用 ReplacePrefixMatch 将 `/orders` 替换成 `/api`，后端收到 `/api/123`；ReplaceFullPath 则把整个路径替换掉，不保留 `/123`。同一规则不能同时使用重定向与 URLRewrite。标准的固定主机/路径改写也不同于 Envoy HTTPRouteFilter 的 RE2 正则、按请求头或后端 DNS 改写主机，这些专属扩展尚未进入项目操作面。原 Host 被放入 X-Forwarded-Host 也不意味着它已经可信。

头部修改需同时考虑方向与时序：`add` 追加现有值，`set` 替换，`remove` 删除；RequestHeaderModifier 不改返回客户端的响应，ResponseHeaderModifier 不改发往后端的请求。Envoy 的 ClientTrafficPolicy 还可在路由前改请求头、在返回前最终改响应头，晚期 set/remove 可以覆盖路由过滤器的结果；`addIfAbsent` 仅提供缺省值，不能强制安全策略。因此认证头不能依赖追加语义，安全响应头也不能只检查某一个中间层。本项目未封装这些全局策略。

自定义错误页又是响应处理。Envoy Response Override 默认同时匹配代理本地拒绝与后端响应，source=Local/Backend 才限定来源；状态码列表按任一匹配，组合的请求头、响应头等条件则须同时成立，部分本地响应没有请求头可供匹配。其 redirect 由代理在内部取得目标响应，不能按标准 RequestRedirect 的浏览器跳转解释。错误正文或状态被改写后仍须保留可定位的日志与告警，不能把统一错误页视为认证或后端故障已恢复。本项目未启用此策略。

Traefik 专属路径中间件也不能与标准 URLRewrite 等同：AddPrefix 添加前缀，StripPrefix/StripPrefixRegex 去除前缀并写入 X-Forwarded-Prefix，ReplacePath/ReplacePathRegex 改写路径并保存 X-Replaced-Path；应用生成静态资源链接时仍须理解外部前缀。正则替换使用 Go 展开规则，例如 `${1}x` 与 `$1x` 含义不同，YAML 双引号内还需正确转义。RedirectRegex/RedirectScheme 则让客户端重新请求，后者在前置代理后依赖可信转发协议头。项目当前仅交付矩阵中的标准过滤器，不额外启用这些中间件。

### 长连接与协议转换

WebSocket 先通过 HTTP Upgrade，再转为长连接；握手成功不能证明双向消息可用。gRPC 使用 HTTP/2 与帧、状态 trailers；HTTP 200 不足以证明 RPC 成功，还需 `grpc-status=0` 和业务载荷正确。本项目 GW-09 在两套实际控制器上分别通过双向回显及 unary gRPC 帧、trailer 与载荷回传，之后恢复 HTTP 业务；这不证明任意长连接无损。下游 HTTPS 与上游加密是两段连接：终止 TLS 不自动为后端开启 mTLS。

GRPCRoute 可按服务与方法匹配，Exact 与正则的支持层不能混为一谈；gRPC-Web 又是客户端协议转换能力，不由一次 unary RPC 回传证明。Envoy 上游默认请求超时 15 秒可能截断长流，BackendTrafficPolicy 可分别设置整个响应等待、最大流时长和无活动超时；关闭总超时也不会自动回收闲置流。本项目没有交付统一的流式超时策略，当前 unary 验收不能外推到无限长流或 gRPC-Web。

同一 Listener 不能把主机名相交的 HTTPRoute 与 GRPCRoute 当作可合并规则。固定 Standard 规范要求只接纳其中一类，先按创建时间、再按 namespace/name 决胜；Traefik 对被拒绝者报告 `Accepted=False / HostnameConflict`。生产应为两类业务规划互不相交的主机名并提供匹配证书，不能用创建顺序作为流量切换方案。项目协议验收分别建立两类声明，验证后恢复 HTTP 路由，不承诺重叠声明同时生效。

上游的 gRPC-JSON transcoder 是协议转换扩展，需包含 imports 的 protobuf descriptor，仅放在 HTTPRoute 规则级；转换后仍使用该 HTTPRoute 的后端与策略，不自动采用同服务 GRPCRoute 的策略。它与改写路径、重定向、直接响应等组合存在冲突，descriptor 无效可使规则返回 500，部分非法描述甚至会被代理拒绝。当前项目只验证原生 gRPC，不把转换扩展纳入可替代性承诺。

HTTP/3 也分客户端与回源两段。Envoy 对客户端启用 QUIC 时须暴露相应 UDP 端口，通告的端口应是客户可达的外部端口；回源 HTTP/3 则另需已验证的 TLS。Auto 会与 TCP 竞速并允许回退，Always 没有这种回退，即使如此主动健康检查仍走 TCP。自动利用后端 Alt-Svc 又受目标端口、主机设置及过滤器次序约束，不能只给 Listener 加一个开关就宣称端到端 HTTP/3。本项目只交付当前矩阵中的 HTTP/HTTPS、WebSocket 和原生 gRPC 路径。

TCPRoute 按 Listener 与 sectionName 绑定连接，UDPRoute 转发数据报，均不能使用 HTTP 的路径或头部解释其选择。Envoy 的 UDP 后端看到代理地址与端口；官方 TCP/UDP 教程中的旧 v1alpha2 示例也不能直接套用到本项目固定 Standard schema。它们与 HTTP/3 的 UDP 传输不是同一个产品入口，当前均未开放项目操作面。

Traefik 的通用 TCP router 在相同 EntryPoint 上先于 HTTP router 匹配，宽泛规则可能截走 HTTP 流量。HostSNI 依据 TLS 握手名称，普通 TCP 只能用特殊的 `HostSNI(*)` 匹配全部；v3 通配符 `*.example.com` 仅覆盖直接一级子域。TCP TLS 默认终止后发送明文，passthrough 才保留原加密；回源 TLS 与 PROXY protocol 分别由 transport 设置，不能从入口 TLS 推断。TCP 中间件可按来源 IP 拒绝连接或限制并发连接，超限关闭连接，没有 HTTP 429；半关闭连接的 terminationDelay 控制最终释放，负值可能长期占用资源。这些通用接口不是当前标准 Gateway 入口的可用参数。

Traefik UDP router 不匹配 Host、SNI 或 URL，按 EntryPoint 交给一个 UDP service；代理仍保存临时会话以转发回包，空闲超时会回收会话。TCP/UDP 加权选择的是子服务，零权重退出轮转，负权重会使相关配置失效；并非把任意 HTTP 规则换成 UDP 就能保留其语义。当前产品没有启用这些 L4 路由或专属 provider。

### 分流、端点选择与跨集群边界

流量分权与请求镜像也有不同副作用。权重是占全部权重之和的比例，并非必须合计 100；无效后端所占份额可能返回 500，而不是自动转给健康后端。镜像则复制请求、忽略镜像响应，仍可能在目标执行写操作或泄露身份材料；主请求成功不能证明镜像处理成功。按 JWT claim 分流时，兜底路由和最终路由都必须受同一认证保护，否则客户端可能伪造转换后的身份头。当前接入主线使用普通标准路由，不交付这些专属认证扩展。

还要区分“选哪个后端 Service”和“选该 Service 的哪个端点”。HTTPRoute 的 70/30 权重描述前一层；Envoy 默认 Least Request 算法按活动请求选择后一层端点，上游另有 Round Robin、Random、Consistent Hash 和基于 ORCA 后端负载报告的策略。保持会话亲和不等于复制会话数据，ORCA 没有负载报告时也不能凭空判断后端容量。本项目未开放 BackendTrafficPolicy 的算法调优，跨实现可移植性不能由一次权重测试推导到这些专属策略。

ORCA 报告由各代理本地用于加权轮询；缺少有效指标的端点按等权处理，不能把报告缺失当成端点故障。带外 gRPC 报告可单独设置端口和 authority，报告周期应短于指标过期时间。按区域选择端点又依赖正确的 zone 标签与足够的可用区域：Envoy 的 preferLocal 与 weightedZones 互斥，哈希和 ORCA 仅支持后者，区域选择仍可能回退，并非强制数据驻留隔离。按请求头覆盖端点也只能选择有效端点，找不到时回到负载均衡选择。上述机制均未在本项目启用。

跨集群 ServiceImport 不是普通 Service 的另一种拼写；它需要 MCS 控制器、跨集群发现与网络等基础设施。Envoy 官方示例依赖 Submariner，不能只创建 ServiceImport 就推定后端可达。本项目的标准 Route 仅引用当前集群已授权的 Service，不部署跨集群基础设施。

### 超时、重放与结果未知

超时可能发生在后端已完成写入而响应尚未到达时。客户端应使用业务幂等键或事务查询处理结果未知，不能因为返回 504 就盲目重发扣款。Envoy 上游提供 HTTPRoute request/backendRequest 超时和重试配置，Traefik 也有相应传输与路由参数；它们的默认值、协议覆盖和扩展范围并不天然相同。本项目不额外承诺统一超时/重试策略，需按业务接口和后续验收明确配置。

Traefik 的 Retry 默认针对尚未把请求写给后端的网络错误；显式 `status` 才增加按 HTTP 状态码重试的路径，且默认不对 POST、PATCH、LOCK 开启这一状态码重放。禁用网络错误重试却不提供 status 会导致配置拒绝。请求体超过重放缓冲上限会关闭状态码重试，不等同于 Buffering 的 413 请求大小策略。上游参考页开头“收到任意响应即停止”只概括默认情形，不能覆盖新增 status 参数；该差异已按固定版本源码校正。重试预算、请求体上限和幂等性须一起评审。

## 安全边界

### 声明权限与管理面

两套实现默认仅允许同命名空间 Route 绑定 Listener。它约束的是 Route→Gateway；后端跨命名空间引用由 ReferenceGrant 单独控制。Same 并不等于租户级网络隔离，也不限制有权限修改 Gateway 的管理员。

Traefik 关闭 Kubernetes Ingress、Ingress CRD、NGINX 兼容 provider、dashboard 和匿名遥测，只启用 Gateway provider；按 GatewayClass 所有权标签过滤，并显式拒绝跨 provider 引用。启用 `strictTLSOptions`，TLS 私钥通过本命名空间 Secret 提供。关闭 provider 可以减少入口，但不能消除代理解析 HTTP/TLS 的风险。

固定 Traefik 对被跨 provider 名单拒绝的内部服务引用，会报告当前代 `ResolvedRefs=False / RefNotPermitted` 并丢弃对应路由；该入口没有其它匹配规则时返回 404。它不同于一个已经匹配、但后端缺失的普通 Service 路由。安全排障须同时核对对象的拒绝原因和真实响应，不能要求所有引用错误都返回相同的 5xx。

管理 API、dashboard 和 debug/pprof 是独立暴露面，可能显示完整动态配置、错误和依赖关系。仅给页面加认证而遗漏 `/api` 不构成保护，自定义 basePath 也不兼容 insecure 模式。当前项目不开放这些入口，日常诊断使用限定权限的 Kubernetes 对象、控制器日志和业务探针；不能为了查看路由而临时公开管理端口。

Envoy 使用独立 controllerName，业务路由不依赖另一套实现。两套控制器仍需 Kubernetes RBAC 访问资源，不能把独立命名空间解释为对恶意集群管理员的隔离。生产要限制谁可以修改 GatewayClass、Gateway、ReferenceGrant、Secret 和网关命名空间内的 Route；跨团队资源配额和网络策略由平台安全策略负责。

Envoy 的威胁模型进一步区分了“能写 Route”和“能修改代理基础设施”。EnvoyProxy 的 Deployment/Service 等 patch 可以由控制器身份落地；如果业务人员能自由创建这类对象，可能借控制器权限注入不安全 Pod 配置。生产应由平台管理员维护 EnvoyProxy 和网关所在命名空间，业务人员仅维护被授权的 Route，不能把 Same Listener 当作防止权限提升的唯一措施。上游还提供关闭 `EnvoyProxyPatch`、准入字段白名单及 Pod Security 等控制，但本项目没有交付一套通用租户准入系统。授权方也必须控制 ReferenceGrant 的创建权限，否则跨命名空间引用保护可以被过度授权抵消。

Secret 保存的是敏感材料，不是加密保险箱：能读取 Secret 的身份仍可取得证书私钥。组织 CA、私钥保护、到期告警和轮换应形成闭环，实验室自行签发的证书不能直接成为客户生产 PKI。distroless 镜像减少 shell 和调试工具，非 root、只读根文件系统与 seccomp 降低容器内滥用空间，但均不替代漏洞修复。威胁模型里的发现和攻击树是特定时点的风险分析，不能当作当前固定版本存在可利用漏洞的证明；同样，版本更新也不能替代部署权限和业务探针复验。

### 入口、客户端与后端的 TLS 身份

TLS 握手先于 HTTP 路由，证书由 SNI 选择，后续 Host 匹配不能修正握手时的错误证书。Traefik 的 `strictTLSOptions` 处理同主机的 TLS 策略冲突：启用后拒绝构建冲突路由；`sniStrict` 则拒绝无 SNI 或无匹配证书的连接，二者作用不同。通用 Traefik TLSOption/TLSStore 的 `default` 可跨命名空间影响实例，不构成命名空间隔离。其 router 一旦定义自己的 tls 段，会整体替代 EntryPoint TLS 默认，而不是逐字段继承。本项目关闭 CRD provider，不能直接用这些专属对象变更当前 Gateway Listener。

未来评审双向 TLS 时，还须检查认证模式：RequestClientCert 可以没有证书，RequireAnyClientCert 要求证书但不验证签发者，RequireAndVerifyClientCert 才同时要求并校验。OCSP stapling 提供证书状态响应，不代替客户端的域名、有效期及吊销策略；其缓存不跨 Traefik 重启。SPIFFE 可为回源提供工作负载身份，但首次身份未取得时会阻塞启动，且每个传输配置仍需显式启用。这些额外依赖未进入本项目当前认证范围。

业务 Listener 的证书与 Envoy 控制通道证书分开。默认 Chart 的 certgen 为控制器、代理等建立 TLS 身份；上游另可预先用 cert-manager 管理固定名称的 Secret，证书 DNS 名必须匹配 namespace 和集群域，certgen 对已有 Secret 保持不改。本项目使用固定 Chart 的默认路径，未交付组织 CA 接管控制通道或自动轮换服务，不能因业务证书轮换通过就推定控制通道 PKI 也已验收。

Envoy 的入口 HTTPS、客户端 mTLS 和回源 TLS 是三个分别配置的信任关系。入口由 Listener 的 certificateRefs 提供服务端身份；客户端 mTLS 另用 ClientTrafficPolicy 的 clientValidation 指定信任 CA。回源由 BackendTLSPolicy 校验后端 CA 和名称，后端证书须包含正确 SAN；要让代理再向后端出示客户端证书，还需 EnvoyProxy.backendTLS.clientCertificateRef，或为已启用的 Backend 扩展分别提供证书。Backend 的 TLS 配置优先于代理默认值，而同一 Backend 上与 BackendTLSPolicy 重叠的字段又以 BackendTLSPolicy 为准。EnvoyProxy 的客户端证书引用只允许同命名空间，ReferenceGrant 也不能放宽此限制。仅把 Service 端口改为 443 不会完成这些配置，入口 TLS 的成功也不能证明回源已加密或认证。这些额外认证路径未进入当前项目验收范围。

Envoy 可按 SNI 选择同一 Listener 的多张证书，也能从 Secret 的 tls.ocsp-staple 字段附加 OCSP 响应；证书仍须覆盖所服务名称。TLS Listener 终止原始 TCP 后可用 TCPRoute 选择单后端，或用 TLSRoute 按 SNI 分流；这与 HTTPS 加 HTTPRoute 的七层路由不同。Passthrough 则保留密文，由后端终止 TLS，代理不能检查加密后的 HTTP 路径。本项目只交付本文操作主线中的 HTTP/HTTPS 与标准路由，不将这些上游模式自动纳入 GA。

外部 SDS 证书引用默认关闭，启用开关也不会自动安装身份服务或挂载其 Unix socket。gateway.envoyproxy.io/sds Secret 保存 url 和 secretName，由 SDS 按代理身份授权实际密钥访问；能创建或引用该 Secret 的用户可能请求此代理身份获准的所有资源，互不信任的租户需分离代理及身份。SPIRE 示例还依赖 SPIFFE CSI、信任域和后端身份匹配，本项目没有部署这些依赖。Backend 的 insecureSkipVerify 则直接跳过后端证书校验，不应作为生产证书故障的恢复办法。

TLS 最低版本、密码套件和密钥交换还受固定二进制的 Go 运行库影响。Traefik 官方默认最低 TLS 1.2；放宽旧版本、显式覆盖套件或曲线可能改变安全性与客户端兼容性。本项目不提供 TLSOption CRD provider，也未验收后量子强制协商，不能将上游算法说明当作本次交付保证。证书校验、域名、旧协议拒绝及证书轮换分别由实际客户端验收。

### 头部、路径与来源地址

HTTP/2 还需要区分连接数和每连接并发流数：一个连接可以维持多个流，HPACK 压缩后的少量输入可能展开成较大的请求头并占用代理内存。Traefik 3.7.21 官方说明默认每请求头上限为 1 MiB、每连接并发流上限为 250；降低任一上限都可能拒绝合法的大头请求或高并发客户端，需要结合真实业务及前置设备限流验证。本项目当前未封装这两个调优参数，不能把 restricted Pod Security 或双副本解释为已经防御此类耗尽。

请求头的身份语义也取决于后端。Traefik 区分 `X-Auth-User`、`X_Auth_User` 和 `X.Auth.User`，部分 CGI/WSGI/PHP 后端却会把它们归一为同一变量；攻击者可利用别名绕过只覆盖规范头名的鉴权逻辑。上游 `aliasHeadersStrategy` 默认 `keep`，可选择 `delete` 或 `reject`，后两者也会影响合法的非规范头名。本项目未交付头部身份认证及该策略的配置入口，应用不得直接信任客户端身份头；新增可信身份注入时须将代理和后端的归一规则、拒绝路径一并评审和验收。

路径处理与消息长度也存在端到端边界。Traefik 默认归一化并清理路径中的点段与重复斜线，但默认允许若干编码保留字符；后端若再次解码或按不同规则解释分号、斜线，代理匹配与应用授权可能看到不同路径。业务授权应使用与最终处理一致的规范路径。默认流式代理会逐块检查 Content-Length，不能据此推导“完整正文验证后才发往后端”；全量 buffering 会增加内存和延迟，且未进入本项目配置面。

两套实现的安全默认值也不能互相类推。例如 Envoy Gateway 默认拒绝带下划线的请求头，HTTP/1 可表现为 400、HTTP/2 可表现为流重置；Traefik 的上述别名策略默认保留。依赖非规范头名的应用应在接口评审时识别差异，不能为了消除一个 400 就直接放宽整个入口的保护。上游可通过 ClientTrafficPolicy 改变该行为，但它仍未进入本项目已验收配置面。

Host 的规范化也不能从旧入口推断。Envoy 默认不会移除域名末尾的点，`example.com.` 因此可能不匹配声明的 `example.com`；ClientTrafficPolicy 可改变这一点，却不属于本项目当前配置项。CONNECT 则把 HTTP 请求升级为到后端的隧道，改变了可检查的请求边界；本项目未开放通用正向代理或 CONNECT 扩展，不能把普通 HTTPS 终止和隧道转发视作同一种能力。

来源地址授权还取决于前置网络。HTTP 的 X-Forwarded-For 或自定义头只能在确定可信跳数、并由可信入口覆盖时使用；直接允许公网客户端伪造这些头会绕过地址规则。TCP/UDP 没有 HTTP 头，UDP 也不能沿用 TCP PROXY protocol。GeoIP 另外依赖本地 MaxMind 数据库及其更新、挂载和客户端 IP 检测，数据库分类不等于可靠身份。本项目未启用地址或地域策略，不为这些扩展引入数据库或测试依赖。 Traefik 的 trustedIPs 与 PROXY protocol 也属于这条信任链，不应开启全信任模式；它可接受带或不带 PROXY 前导的连接，与 Envoy 默认启用该协议后的强制前导不同。

### 认证、授权与浏览器保护

Envoy API Key 扩展把 Secret 中的 client ID 与密钥映射到路由配置，从声明的头、查询参数或 Cookie 取值；缺失或未知密钥返回 401，已认证身份也不自动拥有所有业务权限。固定数据面 v1.40.2 对头值开头的大小写精确 `Bearer ` 会去掉该前缀，Secret 仍保存裸密钥；官方 Gateway 教程“不自动去前缀”的表述与该源码不符。查询参数还可能进入日志，不宜用来携带生产密钥；sanitize 与身份头转发须另行配置。本项目未启用 API Key 扩展，不把这项源码校正写成已交付认证入口。

Envoy 的 SecurityPolicy 将认证与授权分开。JWT 验签依赖可信 JWKS、签发者及目标路由，解码 payload 并不证明身份；按 claim 授权还要求同一策略先验证 JWT，再按默认动作、规则、角色和 scope 判断。普通头部与 HTTP method 的授权规则只比较输入，不能把客户端自己提供的 x-user-id 当作已认证身份。BasicAuth 使用 Secret 的 .htpasswd 数据，固定版本任务文档限定 SHA 哈希，并要求 HTTPS；不能将 Traefik 支持的密码格式直接套用到 Envoy。这些策略尚未成为本项目的配置或验收能力。

外部鉴权把 HTTP/gRPC 认证服务加入每请求路径，依赖的 TLS、延迟与失联行为须一并评审。Envoy 的 bodyToExtAuth 会缓冲正文，默认上限 32768 字节，超限返回 413；二进制正文可在 gRPC 模式用 packAsBytes，HTTP 模式不能设置它。反方向的 credentialInjection 则是代理向后端出示预存凭据，并不认证入口用户；默认不覆盖已有 Authorization，overwrite 会改变信任边界，gRPC 只支持在规则级引用。未来启用时应限制凭据适用后端和日志，不能把演示回显令牌用作生产诊断。

Traefik 的扩展认证同样需要保护身份材料。BasicAuth/DigestAuth 在 Kubernetes 中引用 Secret，BasicAuth 的普通 basic-auth Secret 中用户名和密码不是哈希存储；Secret 的 base64 也不是加密。ForwardAuth 由外部服务的 2xx 决定放行，认证响应头可覆盖请求中的同名头；默认转发全部请求头，启用正文转发还会破坏流式传输，未限制请求和认证响应体时有内存耗尽风险。自定义错误页也会引入另一后端：未配置 `errorRequestHeaders` 时可能把 Authorization、Cookie 一并转发，显式空列表则不转发头部。未来启用前必须评审信任域、头部白名单、TLS 与失败拒绝行为。

CORS 的浏览器访问控制不能代替服务端身份认证。Traefik Headers 中间件可直接回复预检，不经过应用；自定义头会覆盖同名头，空值用于删除。PassTLSClientCert 只是按已有 mTLS 策略把证书信息放进请求头，不自行建立客户端认证，完整 PEM 还可能超过后端头部限制。EncodedCharacters 可限制编码后的斜线、反斜线等歧义字符；开放前须核对代理与应用对同一 URL 的解释，避免两层解析结果不同。这些中间件均未进入当前项目的 GA 操作面。

Envoy CORS 的允许来源包括 scheme 和端口，RE2 表达式匹配完整 origin；OPTIONS 未匹配路由时预检策略也不会执行。CORS 由浏览器实施，不能阻止非浏览器直接调用。CSRF 策略处理的是 POST/PUT/DELETE/PATCH，额外来源校验只比较 host 和端口、不比较 scheme；GET/HEAD/OPTIONS 不受此检查。shadowFraction 表示仅观察而不拒绝的比例，100% shadow 不构成已开启阻断。二者不能替代业务自身的身份与操作授权。

OIDC 将浏览器重定向至身份提供方，回调和退出路径必须命中受保护 Route，生产回调使用 HTTPS。Cookie 域扩大到父域会扩大共享会话范围；删除重建 SecurityPolicy 可能改变默认 Cookie 后缀而结束会话。固定版本支持大令牌分块，最多 8 个 Cookie，超限登录返回 503；分块也可能触发请求头总量限制。清除网关 Cookie 不自动结束身份提供方会话，需另配置或发现 end-session endpoint；退出后落到受保护页面又可能触发登录。当前项目不部署身份提供方，也不承诺这些会话行为已在本项目验收。 JWT 的 optional 仅容忍缺失令牌，仍拒绝无效令牌；failOpen 连无效令牌也放行，不能单独作为认证保护。OIDC 的 passThroughAuthHeader 只用于另由 JWT 验证的机器请求，不能成为带任意 Authorization 即跳过全部认证的约定。

Envoy 上游本地限速按每个代理实例独立计数，扩副本会改变总额度；全局限速通过外部 Rate Limit Service 及 Redis 等存储共享额度，并引入额外可用性依赖。即使 Policy 指向 Gateway，额度仍按每条路由计量。两者同时使用时请求先过本地检查、再过全局检查。本项目未部署这些策略或服务；验收中的每套 25 RPS 是测试客户端节流，不能当作网关已具备生产抗攻击限速。

HTTP Flood、漏洞扫描、证书盗用和配置越权是不同问题。新控制器不能替代补丁管理、外部访问限流、凭据保护和应用安全。WAF、OIDC、JWT、外部鉴权、限速、插件与请求体检查都有各自依赖和失败模式，不能因上游支持就自动宣称本次已交付。Traefik 官方[多租户建议](https://doc.traefik.io/traefik/v3.7/security/multi-tenant-kubernetes/)强调专属实例与最小权限；本项目的 Same Listener 只是其中一个控制点。

## 故障与容量

### 副本、入口网络与连接退出

默认每个控制器至少两个副本，Envoy 数据面也至少两个副本，按节点 hostname 分散并配置 PDB。PDB 约束自愿驱逐，不能阻止节点断电、直接删 Pod 或进程崩溃；两个副本若依赖同一外部设备，仍共享该设备故障域。

`externalTrafficPolicy=Cluster` 允许节点把流量转给其他节点的就绪端点，客户端原始源地址可能被改写；Local 只选择本节点就绪端点，入口设备必须仅投递到有健康网关副本的节点。Local 有利于保留来源地址，却不能使没有本地端点的节点自动可用。日志中 X-Forwarded-For 也不天然可信，需按真实前置代理来源配置和验证信任链。

这还不同于代理到后端是否使用客户端地址。Envoy 的 L4 设计采用非透明代理，后端看到代理的源地址与端口；将 Service 设成 Local 不会把这段连接变成透明代理。透明转发需要额外网络权限和使回包经过代理的路由，仍不等于保留原客户端端口。本项目没有引入这类权限或回程路由改造。

Envoy 上游 graceful shutdown 会启动 listener drain、撤销健康、等待连接或超时；默认 drainTimeout 60 秒、minDrainDuration 10 秒。长连接和外部设备健康收敛仍会影响结果。Traefik 的进程生命周期也需结合 termination 和入口设备行为判断。项目不会从两个 Ready 副本推导“零中断”。

本项目在既有 Kubernetes 1.36.6 集群、两个 worker 上各布置副本，经产品入口安装后，分别删除一个自有 Pod，并从 NodePort 连续发起 20 次校验 CA、域名及载荷的 HTTPS 请求。GW-10 聚焦验收得到以下结果：

| 单 Pod 故障对象 | 失败请求 / 探针数 | 完成探针与副本就绪等待 |
| --- | --- | --- |
| Envoy Gateway 控制器 | 0 / 20 | 7.77 秒 |
| Envoy 数据面 | 0 / 20 | 10.83 秒 |
| Traefik | 0 / 20 | 12.06 秒 |

这段时间包含探针采样与 rollout 等待，不是业务中断时长或 RTO。各 Deployment 随后的滚动重启及真实业务复验也通过；样本没有覆盖节点断电、入口设备失效或任意长连接无损。完整输入和原始日志由[GW-10 证据](../../../tests/evidence/gateway-ha.json)绑定，生产仍须按自己的故障域与业务重连要求制定维护窗口。

### 请求处理与资源预算

CPU 成本随 TLS 握手、请求率、头/体处理和过滤器增长；内存受并发连接、HTTP/2 流、缓存和配置规模影响。扩副本既增加容量，也增加 API watch、证书和路由状态副本。Envoy 控制面与数据面要分别观察，Traefik 要同时观察代理负载和配置处理。

GW-13 在既有 Kubernetes 1.36.6、amd64 集群的两个 worker 上运行，每套网关保持双副本；同一管理机同时对两套 NodePort 发起 GET `/load`，各 4 并发、最多 25 请求/秒、持续 600 秒。客户端使用校验 CA/域名的 HTTPS 持久连接，逐请求检查 HTTP 200 与 JSON 后端身份，错误单独计入且不能由后续成功覆盖。该聚焦运行得到：

| 网关 | 成功 / 失败请求 | P50 / P95 / P99（毫秒） | 实际采样时长 |
| --- | --- | --- | --- |
| Envoy Gateway / Envoy | 14,988 / 0 | 3.28 / 4.63 / 6.13 | 600.08 秒 |
| Traefik | 14,988 / 0 | 3.54 / 4.96 / 6.74 | 600.08 秒 |

两套运行前后的 Running Pod UID 与重启计数保持一致，随后业务基线复验通过。[GW-13 证据](../../../tests/evidence/gateway-load.json)保留原始结果、输入与持久终态。这是客户端节流下的小响应稳定性样本；没有测量饱和吞吐、资源峰值、大正文、混合业务或长流，因此不能作为产品性能排名、生产容量或 SLA。现场容量评估应按实际报文、TLS握手比例、连接/流数及后端时延分层观察资源，单项调整后用相同业务负载复验，异常时恢复原配置。

完整请求缓冲会等待正文收齐才转发。Envoy BackendTrafficPolicy 的 BufferAndLimit 超限返回 413，对 WebSocket 或 gRPC 流可能一直等不到完整请求；LimitOnly 只约束后续过滤器实际缓冲的字节，不是所有流量的正文大小限制。响应压缩用 CPU 换带宽，Envoy 的 compressor 取代已弃用的 compression 字段，默认最小正文 30 字节，并会移除强 ETag、保留弱 ETag。启用前应评审流式协议、资源预算和缓存语义，当前项目未开启这些策略。

会话保持只改变路由选择，不复制应用会话或数据。Envoy 的 Cookie 持久化使用 Path=/，同主机规则若使用相同 sessionName 会相互覆盖，省略名称可生成唯一名称；Cookie 到期或目标失效后仍需应用处理重连和会话恢复。硬件 TLS 加速还要求 contrib 镜像、QAT 设备或 CryptoMB 指令以及相应调度，不能从普通 distroless 镜像获得；上游示例前后压测并发不同，其倍率不构成本项目容量依据。这些调优均未进入当前交付配置。

Envoy 的过载管理还可能在 Pod 仍 Ready 时拒绝请求。v1.10 默认 Bootstrap 为每个代理设置跨 Listener 的 50,000 下游连接上限；配置容器内存 limit 时，堆监控上限为它的 80%，在该堆上限的 95% 尝试释放空闲堆、98% 对新 HTTP 请求返回 `503 envoy overloaded`。本项目为代理设置 512Mi limit，对应的后一个堆阈值约为 401Mi，这是按官方默认公式计算，尚非项目负载实测。容器总内存还包括线程栈等非堆内存，不能直接按 Kubernetes 内存百分比判断动作是否已触发；就绪和指标 Listener 会绕过过载管理，故巡检必须保留业务探针。

连接保护同样要按协议理解。Envoy 启用 PROXY protocol 后，未带相应前导的连接会被重置，因此必须同时约束前置设备和直连路径；TCP keepalive 只探测连接存活，不能证明 HTTP 请求实际复用了连接。请求接收超时返回 408，头部大小超限返回 431；官方 ClientTrafficPolicy 教程一处写成 428，与其响应示例不一致。连接缓冲软限也不是完整正文大小上限，同端口合并的明文监听器对部分连接参数只能在 Gateway 层统一配置。本项目当前不开放这些策略参数。

### 后端故障与请求保护

后端失败接管也有观察窗口。Envoy 的 fallback Backend 与被动健康检测结合，先观察上游失败再把请求交给备用端点，首个失败请求不因此自动变成成功。延迟和中止注入则主动制造 HTTP/gRPC 故障，用于限定场景下验证客户端恢复；它不是生产默认保护，也不能用探针的预期错误证明后端实际失效。本项目未开启 fallback 或故障注入策略。 备用优先级的分流还受健康端点比例与 overprovisioning 影响，不能把单个端点失败解释为全部流量立即切换；backendPriority 只允许附在 backendRef，规则级统一设置优先级没有接管意义。

这些保护也不是同一类限流。ClientTrafficPolicy 的连接限制计数不跨代理同步，HTTP Listener 与 HTTPS/TLS Listener 的计数共享方式也不同；BackendTrafficPolicy 的熔断分别限制上游连接、并行请求和等待队列，队列溢出可快速返回 503；带宽限制则暂停正文传输、等待令牌恢复，通常表现为变慢。后两者按代理及相应后端/路由计量，给 Gateway 附策略不等于整个网关共享一个额度。本项目没有开放这些策略的调优入口，扩副本不能视为保持全局配额不变。 另有 AdmissionControl 根据滑动窗口成功率按概率拒绝请求，默认窗口 30 秒、最低成功率 95%、最大拒绝比例 80%；它与固定 RPS、连接熔断是不同机制，当前同样未开启。

Envoy 的本地请求限流按代理副本及路由计量，Distinct 选择器还为不同来源值分别建立令牌桶。每条规则每路由的缓存最多保存 10,000 项，重启或淘汰后再次出现的值会重新获得满桶，因此高基数来源不断变化时不能据此保证严格用户配额。IPv4 CIDR 也不覆盖 IPv6。需要跨副本共享配额时，上游使用外部限流服务与 Redis，带来新的认证、可用性和容量依赖；默认路由间仍各自计量，显式 shared 才跨路由共享桶。路由级策略若不声明合并可替换网关级策略，平台保护不能仅依赖业务自觉继承。按 JWT claim 分桶须先完成验签，按任意客户端头分桶则容易被伪造。本项目未引入限流服务或 Redis，不把这些能力列为已验收防护。

Traefik 上游 RateLimit 是令牌桶：`average / period` 决定补充速率，`burst` 决定突发量，average 为 0 表示不限速。固定 v3.7.21 的字段参考及源码包含 Redis 后端，可在副本间共享令牌；未配置 Redis 时仅在本进程计数，Redis 操作错误会返回 500，并非自动放行。官网产品比较表仍将“Distributed Rate Limit”列为商业能力，因此不能用这张表概括该版本的 Redis 实现，也不能据此承诺商业支持。InFlightReq 则限制进行中的请求，默认按 Host 分组，超额返回 429；RateLimit 默认按远端地址分组。按头部或 X-Forwarded-For 分组必须先建立可信来源链，`excludedIPs` 用于选择来源，不能当作免限流白名单。本项目未配置这些策略或 Redis 依赖。

Traefik CircuitBreaker 只观察中间件链中其后的结果，各路由实例独立，经关闭、打开、逐步恢复三个状态变化；与主动探测某个端点不是同一机制。Buffering 会先读取完整请求，越过内存阈值后可能使用磁盘，限额之外请求返回 413、过大响应返回 500，因此不能直接用于无限长流。Compress 按编码协商、正文大小和类型决定压缩，不处理 application/grpc；额外的 CPU、内存、磁盘成本都须纳入容量评审，不能只统计副本数。

TraefikService 镜像默认把完整请求体缓存在内存且不设大小上限；maxBodySize 超限后跳过镜像，不是拒绝主请求。按响应状态触发的 failover 则要缓冲并重放请求，maxRequestBodyBytes 超限返回 413，不能与 Retry 的超限行为混同。接管前主服务可能已经产生写入，仍需业务幂等保障。本项目不启用这些扩展或其无上限缓冲默认值。

Traefik 的端点算法同样不能从 Service 权重推导：默认 WRR 用加权轮转，P2C 比较随机两个端点的活动量，Least-Time 综合首字节时间、活动量与权重。主动健康检查按周期探测 HTTP 状态或 gRPC SERVING，被动检测依赖真实请求失败并在窗口过后恢复候选资格；后者不能证明应用已恢复。多层服务的健康状态传播还要求相应父子层都配置检查。当前项目依据 Kubernetes 就绪端点和实际业务探针验收，未交付这些调优参数。

## 生命周期与扩展

### 固定 API 与发行维护

项目把固定 Chart、CRD bundle 和校验清单随源码保存，运行时不从 latest 在线获取安装逻辑。标准 CRD 缺失时创建，已有定义必须匹配固定 schema；不静默升级、不强占 field manager、不在卸载时删除 CRD。标准 schema 的维护与控制器版本维护因此分开：前者涉及所有消费者，不能通过卸载一个实现来处理。

版本生命周期与项目生命力分别管理。固定 Traefik 3.7.21 在该版本官方支持表中处于安全维护阶段，不能称为长期 LTS；后续要在安全支持结束前评审新的 minor。任何实现失去维护时，标准 Route 降低替代成本，但替代仍需核对字段、策略、证书、入口设备和业务语义。本次不启动旧现场迁移。

### 证书自动化的外部依赖

Traefik 自动签发采用静态声明的 certificate resolver，再由动态路由引用。申请域名可从 Host 规则推导，也可用 `tls.domains.main` 和 `sans` 明确指定，包括通配符；域名选择不解决多个副本之间的 ACME 状态协调。其内建 ACME 不自动为 Gateway API Listener 签发证书，上游对此建议采用 cert-manager 等独立证书控制器。本项目使用预置 Kubernetes TLS Secret，证书签发由现场负责，不将开源 ACME 能力解释为已交付分布式自动续期。证书轮换仍按运维手册验证新证书、域名和真实业务响应。

自动签发还需要外部验证路径：HTTP-01 和 TLS-ALPN-01 分别要求 CA 能访问正式 80、443，通配符只支持 DNS-01，需要管理 DNS 凭据和 TXT 传播。`certificatesDuration` 用于计算续期时机，不改变 CA 实际签发时长；签发服务不可达时可能继续使用过期证书或默认证书，代理仍有响应不等于证书有效。Tailscale resolver 又依赖其 daemon 及专属域名，不能作为普通公网域名的透明回退。这些依赖未加入本项目默认安装。

### Traefik 扩展与发行边界

本次 Traefik 是开源 Proxy 发行版。官网同一目录还包含 Hub 专属 API key、JWT/OIDC、HMAC、LDAP、OPA 和 Coraza WAF 配置，不能直接套用为本发行版的内建能力。开源 Proxy 可通过插件扩展某些功能，但插件引入额外代码、信任与维护责任，本项目没有启用。Hub 的商业支持、API 管理和性能宣传也不构成本次交付保证。

上游 Gateway API 的 ExtensionRef 可引用 Traefik Middleware，专属 TraefikService 也可作为后端实现 cookie 粘滞，但标准引用框架不使这些对象成为跨控制器可移植的接口。路由级 middleware 先于服务级执行，改变顺序会改变认证头或改写结果。另有只面向 IngressRoute 的多层路由：父路由执行中间件、不选服务，子路由再按处理后的请求选后端；这与标准 Route 绑定 Gateway 的 `parentRefs` 语义不同。本项目不启用 CRD provider 或这些扩展。即使以后使用 cookie 粘滞，后端丢失时仍须处理会话恢复，不能用稳定命中某个 Pod 代替会话数据保护。

开源插件也有不同执行模型：Yaegi 在进程内解释 Go，支持 middleware 和 provider；WASM 编译为模块，目前用于 middleware。模块隔离不能替代插件来源审查和资源约束。另一项 FastProxy 属于实验性代理实现，遇到 HTTP/2 上游会回退常规代理，且存在 tracing 和 OTel 指标限制；因此上游的性能说明不能外推到所有协议和监控场景。本项目未启用这些实验入口，保留固定版本的常规代理路径。

例如为插件开放宿主目录，会把文件访问能力交给该插件；允许不安全的 WASM 执行选项又会改变原有隔离假设。上游插件安装要求静态声明模块名与版本，可配置 hash 校验，WASM 另有环境变量、挂载和 `useUnsafe` 选项。挂载时拒绝越界符号链接只保护这一条路径，不能证明插件代码可信。使用本地插件虽不必经过公共目录，也仍需管理代码来源、版本和权限；因此插件不能作为临时修复路由问题的随手开关。

### Envoy 后端与代码扩展

Envoy 的 Backend 扩展解决标准 Service 之外的后端寻址，默认不启用。v1.10 可表示 IP、FQDN、Unix 域套接字和同命名空间 KubernetesService，但 HTTPRoute 不能直接使用其中的 Unix 套接字类型。FQDN 由代理解析，缺少 Kubernetes EndpointSlice 提供的就绪、区域和端点排空语义；KubernetesService 类型则保留原有端点发现。套接字的创建、挂载和生命周期仍由管理员负责，声明 Backend 不会自动准备这些基础设施。

更宽泛的 DynamicResolver 可按请求 Host 或 SNI 决定目的地，默认拒绝 localhost/loopback 仍不足以防止访问其它内部地址。开放这种能力前必须同时评审谁能写声明、目的地授权和出站网络限制，否则入口代理可能成为越权访问内网的通道。上游也支持 Service 配合 FQDN EndpointSlice 路由外部服务；这些是能力边界说明，本项目未交付外部后端或动态目的地的 GA 操作路径。

EnvoyExtensionPolicy 在代理请求链中加入 Wasm、Lua 或外部处理等逻辑；不同于它，EnvoyPatchPolicy 直接修改生成的 xDS。后者默认关闭，资源命名和底层代理 API 的演进使它始终是不稳定接口。v1.10 默认启用新的 xDS 命名方式，旧补丁按历史 Listener 名和数组下标定位可能失效；错误或恶意补丁还可能注入代码、访问内网及读取代理凭据。本项目未开启该接口，不能把它当作规避标准配置限制的生产捷径。

Wasm 的分发也是一条独立供应链。远端 HTTP/OCI 模块先由控制器取得并缓存，再供代理下载，不是代理原生执行一个普通容器镜像；缓存失效、下载失败和首次加载都会影响可用性。设计用 mTLS、命名空间凭据及不可猜测的下载 URL 保护私有模块，但管理员取得 config dump 后仍可能看到下载地址。本地注册模块可避开远端下载，文件却必须由镜像或卷预先提供，声明本身不负责分发。未来启用时需固定代码摘要、审查访问权限及加载失败行为，不能只验证“增加了一个响应头”。

### 策略层级与部署模式

Envoy 上游提供 ClientTrafficPolicy、BackendTrafficPolicy、SecurityPolicy、Backend、HTTPRouteFilter、扩展服务、WASM/Lua/动态模块，以及外部鉴权、全局限速等能力。策略目标、优先级和外部服务可用性会直接改变失败行为。Traefik 上游提供 Middleware、TraefikService、ACME、多个 provider、可观测性输出和插件。本项目首版不开放这些扩展的 GA 操作面，Traefik CRD provider 明确关闭；Envoy 扩展 CRD 的存在也不表示全部策略已验收。

理解 Envoy 扩展时，先判断策略作用于连接哪一侧：ClientTrafficPolicy 管客户端到 Listener 的 TLS、连接和协议；BackendTrafficPolicy 管代理到后端的连接、负载与弹性；SecurityPolicy 管认证、授权和跨域。直接 targetRefs 限于策略所在命名空间；targetSelectors 可显式选择受监视的其它命名空间，但被选目标所在命名空间仍须以 ReferenceGrant 授权，否则忽略该目标。更具体的 Route/rule 或 Listener 策略优先，同级冲突通常先比较创建时间、再比较名称。Gateway 自有 Listener 和 ListenerSet 的 Listener 是不同的兄弟作用域。BackendTrafficPolicy、SecurityPolicy 未指定 `mergeType` 时采用最具体策略，并非自动累加全部父策略；显式 StrategicMerge 与 JSONMerge 对数组的处理也不同。安全策略合并后，Secret/后端引用仍按最初声明该字段的策略命名空间解析。增加路由级策略因此可能替换平台默认保护，必须评审实际有效配置及修改权限；本项目当前不向业务开放这些策略的 GA 入口。

部署模式同样影响隔离边界。Envoy 默认把数据面资源放在控制器命名空间；上游 Gateway Namespace Mode 改为在每个 Gateway 的命名空间创建资源，需要跨命名空间基础设施权限，代理到控制器的认证也改为服务端 TLS 加投射 ServiceAccount JWT。它与 Merged Gateways 不能同时使用。Merged Gateways 把多个 Gateway 的监听器合入一组代理，减少资源同时扩大共享故障面；新部署的监听器委派，上游优先建议标准 ListenerSet。本项目采用专属命名空间内单 Gateway 的默认模式，未开放上述替代模式或委派接口，不以多个标准对象的存在声称具有强租户隔离。

TCP/UDP/TLS passthrough、HTTP/3、多集群、Gateway 合并与 ListenerSet 委派、外部 LoadBalancer、自动证书签发及跨实现自动切换，均不在本次集成验收范围。了解这些能力有助于识别配置与依赖的变化，但不需要为当前新增网关把它们部署到实验室。
