# Gateway API 开发与维护手册

本手册面向 kubeauto 维护者、制品维护者与测试工程师，说明新增网关的配置接口、官方依赖、协调与删除契约、验收入口和版本维护。需了解 Python、Ansible、Helm、Gateway API 及仓库交付规则。业务接入见[用户与运维手册](operations-manual.md)，控制与数据路径见[白皮书](technical-whitepaper.md)。

本手册说明当前实现及维护边界，不构成客户签收；新增组合须通过本手册的专项矩阵和最终干净验收。已有 Kubernetes 1.36.6 和 ingress-nginx 的验收身份不变。

目录：[接口与依赖](#接口与依赖) · [配置到资源](#配置到资源) · [协调与失败](#协调与失败) · [标准与扩展](#标准与扩展) · [制品来源](#制品来源) · [测试入口](#测试入口) · [版本维护](#版本维护) · [文档维护](#文档维护)。

## 接口与依赖

两个组件的独立性是产品契约：下载 Envoy Gateway 只选择控制器与 Envoy 镜像；下载 Traefik 只选择 Traefik 镜像。各自 tag 只执行本组件的 task，不调用另一个组件、CNI、存储或旧 ingress-nginx task。共用无状态渲染代码与标准 API 不构成组件之间的运行依赖。

| 入口或文件 | 职责 | 不承担的职责 |
| --- | --- | --- |
| `common/constants.py` | 五个固定版本与独立 component_images | 不将两套镜像集合合并 |
| `conf/config.yml` | 默认关闭的独立参数前缀 | 不追改现场已有 config |
| `service/cluster/manager.py` | new 配置的版本占位符替换 | 不在升级时静默改现场版本 |
| `controller/cluster/cli.py` | 版本展示与既有 download/setup 入口 | 不创建新控制流程 |
| `service/cluster/registry.py` | 固定镜像来源与本地 registry 准备 | 不把临时公共加速源写为生产默认 |
| `roles/cluster-addon/tasks/{envoy-gateway,traefik}.yml` | 通过真实配置执行本套入口 | 不串联其它组件的安装或卸载 |
| `roles/cluster-addon/files/gateway.py` | 配置校验、values/资源生成、所有权与协调 | 不作为常驻数据面或额外控制器 |
| `roles/cluster-addon/files/gateway/` | 随产品交付的固定 Chart、CRD、许可与 SHA | 不在运行时拉取 latest 安装脚本 |

运维入口为 `kubecli download -E <组件>` 和 `kubecli setup <集群> 07 --tags <组件>`。Python 脚本是 Ansible 调用的内部执行器，不能用“直接运行 Helm 成功”替代产品入口验收。

Traefik 的 provider 是声明来源：Docker/Swarm 使用容器或服务 labels，Consul/Nomad 使用服务 tags，KV 使用键值路径，File/HTTP 使用文件或端点返回的动态配置。Knative、Ingress 和 NGINX 兼容 provider 则监听各自 API。本项目仅采用 Gateway provider，不连接这些替代发现后端，也不自动读取旧 Ingress 的注解。上游文档中的 Docker/Swarm 安装与这些后端的示例因此不属于项目操作主线；公共路由、TLS、凭据、健康及恢复机制仍需独立理解。labels/tags 不应存放证书或密码，本项目用 Kubernetes Secret 管理 TLS 身份。

## 配置到资源

Traefik 将启动配置与动态路由配置分开：EntryPoint、provider、日志级别等属于启动配置，改变后需要进程重启；路由、服务与证书等由 provider 动态更新。启动配置的 file、CLI、环境变量三种方法不能混用；本项目由 Helm values 生成 CLI，不另加一份启动文件覆盖它。上游的动态更新机制不能直接证明本项目轮换或滚动更新没有连接中断，仍以对应现场场景为准。

`configuration()` 只读取所选前缀，两个开关都关闭时立即退出，不能调用 kubectl/helm 或创建运行目录。启用安装或卸载后校验固定版本、专属命名空间、2～10 副本、NodePort、端口范围、选择器和证书名；同时启用 install/uninstall 属于无效请求。

`values()` 只生成该控制器 values；`resources()` 只生成该组件的 Class/Gateway 以及 Envoy 所需 EnvoyProxy。Envoy Gateway 的 controllerName 是 `gateway.envoyproxy.io/kubeauto`，Traefik 使用其官方 `traefik.io/gateway-controller` 并筛选 Class 所有权标签。Class 附带对应 namespace 标签，避免改 namespace 后接管同名类。

Envoy Listener 使用 80/443，Traefik Listener 对应 Chart EntryPoint 的 8000/8443；二者对外均由各自 Service NodePort 暴露。不能把 Service 的 80/443 直接填为 Traefik 进程 EntryPoint 监听端口。测试必须渲染实际交付 Chart 校验这些关系，不能只测手写 values 字典。

Traefik 关闭 Ingress/CRD/NGINX provider、dashboard 和遥测，启用严格 TLS 选项。Chart 43.1.0 对 `crossProviderNamespaces: []` 使用模板 `with`，空集合不会生成 CLI 参数。上游 v3.7.21 的 `pkg/cli/loader_test.go` 明确区分未设置的 nil 与显式空名单：因此通过 `additionalArguments` 固定传入 `--providers.kubernetesgateway.crossprovidernamespaces=`，由渲染合同核对最终 Pod args。仅检查输入 YAML 含空列表无法证明拒绝生效。

TLS Secret 必须预先位于本套 namespace，类型为 kubernetes.io/tls 且包含 tls.crt/tls.key；存在性校验不等于密码学验证，实际证书链与域名由真实客户端验证。产品不把 Secret data 写入配置日志。

Traefik 的 provider namespace 与 Kubernetes namespace 是两个概念。`name@provider` 只选择配置来源，不授予跨 Kubernetes 命名空间权限。多 provider 的 precedence 也只在数值 priority 相同时解决路由冲突；Gateway provider 的默认优先级较高并不使它天然取得其它 provider 的资源。本项目仅启用 Gateway provider，不能通过添加跨 provider 名字绕过现有隔离。

## 协调与失败

安装按顺序执行：校验固定文件 SHA → 检查现有资源所有权、可用节点、Secret 和 NodePort → 检查全部已有 CRD/schema → 仅创建缺失 API → 安装本套 Helm release → 创建本套 Gateway 对象 → 等待当前代 Class/Gateway 条件与 Deployment 收敛。

已有 CRD 的比较覆盖固定 bundle 声明的字段，允许 API Server 增加默认值，但不允许已有字段内容不一致。不会使用 `--force-conflicts`、prune 或静默 schema 升降级。官方 Standard bundle 除 CRD 之外还含 safe-upgrades admission policy 与 binding，它们同样属于共享 API 维护边界，不能在控制器卸载时删掉。

重复同一入口用于收敛相同意图。安装失败或超时可能已创建部分对象，Helm 也可能保留失败 release；这不是“什么都没发生”。先保存真实对象/事件/release 状态，核对所有权、固定输入和业务现状，再重复同一组件入口。不要通过删除 namespace、Class 或 CRD 消除错误消息。

卸载首先检查所有已安装 Route 类型/ListenerSet 是否仍引用本控制器命名空间，以及其它 Gateway 是否使用本套 Class；存在引用时拒绝。之后删除自己的 Gateway/Class/EnvoyProxy，再卸载本套 Helm release。namespace、TLS Secret、标准与扩展 CRD 保留。卸载不要求本地 Chart 字节仍可读，现场恢复材料需独立保存。

condition 等待必须同时检查类型、True 与 observedGeneration=当前 generation；只检查旧状态为 True 会错误签署未收敛配置。脚本的 kubectl 请求有 30 秒请求超时，整体等待也有界；API 失联须保留部分完成状态，不能自动进入广泛重建。

## 标准与扩展

可移植业务面以 Standard HTTPRoute、GRPCRoute 和 ReferenceGrant 为基础。它们的匹配、跨命名空间授权、状态与协议语义由 Gateway API 和固定实现共同决定。核心、扩展、experimental 及实现专属 CRD 是不同支持层，不能用“支持 Gateway API”概括为全部等价。

本项目使用 EnvoyProxy 设置数据面镜像、副本、调度、PDB 和 Service；其 v1alpha1 是 Envoy 的实现接口，替换控制器时不能直接回放到 Traefik。其它 Envoy Policy 虽有 schema，不属于本次已验收用户操作面。Traefik Middleware/TraefikService 与其它 provider 不启用；不得为增加某个示例悄悄打开插件或增加进程内动态代码执行。

Traefik 的 IngressRoute、Middleware、ServersTransport、TraefikService、IngressRouteTCP/UDP、MiddlewareTCP、ServersTransportTCP、TLSOption 和 TLSStore 是另一套 CRD 接口，需要专属 provider 与 RBAC。它们的跨 namespace 允许开关、`name@provider` 标识和可选 safeNaming 不能替代标准 ReferenceGrant；IngressRoute.parentRefs 指向分层 IngressRoute，也不是 Gateway API 的父网关引用。分层路由仅根部配置入口/TLS，叶部提供服务，认证头须先由可信父层生成。官方旧例仍有 HeadersRegexp、TCP Host 等不适用 matcher，须以固定语法参考校正。当前项目关闭该 provider，不部署或消费这些 CRD。

Envoy 的历史设计页用于理解 Policy 附着和控制面取舍，不能直接作为当前 YAML 模板：例如早期设计只描述单个 `targetRef`，当前接口已有 `targetRefs` 等演进，字段以固定 v1.10 schema 为准。上游 `egctl` 可收集配置、分析状态和打开诊断界面，但本项目没有将其列为必需交付二进制；`experimental` 子命令也不保证向后兼容。日常维护沿本手册的产品入口和运维手册的 Kubernetes 只读检查执行，不额外依赖该工具。 控制器的可选 debounce 把密集事件合并，默认 after=100ms、max=10s，仅用于 Kubernetes provider；cacheSyncPeriod 默认 10 小时是资源同步周期，不能当作每次变更必须等待 10 小时。调大 xDS maxReceiveMessageSize 只改变代理向控制器发送请求的上限，不限制控制器下发配置大小；这些高级参数当前均由固定上游默认管理。

`egctl config` 读取代理运行配置或控制器内存快照，`x translate` 离线生成 IR/xDS，二者不能互相替代。离线 `--add-missing-resources` 会生成虚拟依赖，输出 Accepted 不证明真实 Service、Secret 或网络存在；教程尾部的旧字符串 Bootstrap 也须按当前对象类型校正。`x install/uninstall` 的 CRD 选项不能绕过本项目共享 API 的所有权与删除保护，dashboard 的回环端口也不应转发到公网。

维护时还须区分 EnvoyGateway 启动配置和 EnvoyProxy 数据面声明。前者配置控制器的 provider、controllerName 和遥测，后者供协调器生成代理基础设施；同为 `gateway.envoyproxy.io/v1alpha1` 不表示都能当作任意 Kubernetes 对象直接 apply。历史 config-api 设计中的 `foo: bar`、`networkPublishing` 和模板更新建议不是当前配置契约，参数和协调行为须以固定类型及本项目生成结果为准。上游另有 File/Host 的本机运行设计，本项目采用 Kubernetes 部署，不据此增加宿主代理进程。

代理 Bootstrap 是建立 xDS 连接等初始运行环境的配置。当前 `EnvoyProxy.spec.bootstrap` 是带类型的对象，支持 Replace、Merge、JSONPatch，已不同于早期设计的纯 YAML 字符串；Merge 不能覆盖列表内已有值，JSONPatch 按给定顺序执行。破坏 xDS 地址或 TLS 身份会使代理无法接收动态配置，且自定义 Bootstrap 不保证跨 minor 兼容。本项目不生成此覆盖项，不能为了临时增加指标就回放旧设计中的整段 Bootstrap。

EnvoyProxy 应先于引用它的 Gateway 建立，以减少协调期间缺配置的窗口。它还可定制 Deployment/Service、卷、优先级和过滤器顺序，属于平台权限；当前项目只生成已声明的基础设施字段。 上游 EnvoyProxy 配置按控制器默认、GatewayClass、Gateway 三层由粗到细选择；更具体声明未设 mergeType 时整体替换，不能默认继承父层镜像或安全字段。mergeBackends 与 mergeGateways 互斥，后端去重只处理满足条件的路由 backendRefs，不包括镜像或外部服务；指向后端的 BackendTrafficPolicy 仅在实际共享 cluster 的 Gateway 生效，并要求明确 mergeType。当前产品不启用这些合并方式。若以后引入 HPA，需提供指标服务，并由 HPA 接管副本数；外部伸缩器同样要求不设置 envoyDeployment.replicas。撤销已由控制器管理的该字段时，API 默认可能先把副本重置为 1，应先准备伸缩器并验证字段归属，不能把项目固定双副本配置与伸缩器同时作为权威。DualStack/PreferDualStack 也须与集群及后端 Service 地址族兼容，当前未因此新增双栈或自动伸缩验收面。

若未来维护 Wasm 制品，官方的 Docker/OCI 打包约定是从 scratch 开始，只做一次 COPY，形成包含模块的单层镜像；这不是本项目普通双架构运行镜像配方的直接替代。HTTP/OCI 远端模块和 EnvoyProxy 上注册的本地模块使用不同加载路径，本地路径须先由自定义镜像或卷提供。现有交付没有这些模块，不增加相应构建集合。

Extension Server 扩展的是控制面翻译过程，不能与每请求调用的外部鉴权混淆。Envoy Gateway watch 注册的资源，经 Route、Cluster、VirtualHost、HTTPListener、Secret 或 Translation hook 将上下文与 xDS 交给 gRPC 服务修改；服务的错误和延迟因此影响配置生效。当前版本可用 `extensionManagers` 按顺序串联多个服务，与早期“只支持单服务”的设计不同；它与单数形式互斥，各服务只收到自己注册的资源。扩展策略也不自动沿用内建 Policy 的合并与覆盖规则，冲突处理由扩展服务承担。

默认 hook 调用没有截止时间，连接未就绪会阻塞翻译；仅设置 `failOpen` 而不设置 `service.timeout` 不能使这种等待跳过。普通 hook 超时后可按每服务的 failOpen 决定跳过或拒绝翻译，Secret hook 错误则始终拒绝翻译、保留上一份有效配置；不能服务的证书应报告未解析原因，所有证书都未解析时对应 Listener 关闭连接，不借同端口通配 Listener 绕过。外部 Secret resolver 还须自行校验请求者有权取得所解析的密钥，ReferenceGrant 和已注册 kind 检查不能替它完成全部授权。

数据面动态模块又是另一条边界：`.so` 直接加载进 Envoy 进程，须核对模块与代理版本兼容、文件分发和进程权限，不能把 Wasm 的隔离假设套用到动态库。上游 Coraza 示例说明一种 WAF 扩展方式，不代表本项目已经交付 WAF；演示中的开发镜像和运行库参数不进入项目默认配置。

Lua 默认关闭，脚本在代理进程内运行，隔离强度不能按外部进程理解；Inline 与 ConfigMap 引用只是代码来源不同，filterContext 可按路由传参，不赋予脚本独立安全边界。外部 ext_proc 则以 gRPC 处理每请求的头或正文，processingMode 选择传输内容，空 request 对象表示传请求头，并不表示不处理。OPA sidecar 示例通过共享 Unix socket 执行授权，仍需先验签 JWT，再把经过验证的 claim 交给 OPA，filterOrder、socket 权限和策略就绪都影响正确性。把鉴权服务放进同一 Pod 减少网络暴露，但也把其资源、失败和更新耦合到代理 Pod。本项目不启用这些扩展。 ext_proc 默认单消息等待 200ms，shadowMode 只发送而不应用返回修改；FullDuplexStreamed 还要求关闭 failOpen。Lua Strict 校验在控制器内执行受限脚本，允许路径和环境变量是显式白名单；数据面动态库直接载入代理进程，三者的执行和失败边界不能互相套用。

Lua/Wasm/动态模块的 HTTP callout 可用 `EnvoyExtensionPolicy.spec.backends` 声明别名依赖，该能力默认关闭。别名只把当前请求选中路由的 metadata 映射为不透明 Cluster 名，不限制模块能访问的全部目的地，也不是 HTTP 身份头。扩展应在每个请求上下文中重新查找，不能跨请求缓存；SDK 借用的内存若需跨回调使用必须复制。父策略合并时空列表继承，非空列表整体替换，改变授权后端可能改变安全决策。引用无效时受影响路由返回 500，即使 Wasm 设 failOpen 也不放行；连接超时与单次 callout 的等待/重试仍分别由连接配置和扩展代码负责。本项目未启用这些接口，未来扩展须单独评审与验收。

Remote Infrastructure Provider 将代理和限速基础设施 IR 交给外部服务协调，创建/更新调用可能重试，服务必须幂等并承担部署、删除和状态回报。它是高权限的替代基础设施后端，IR 也随版本演进；不能用示例 sidecar 代替生产协调器。本项目沿用内建 Kubernetes provider，不引入远端部署依赖。

Envoy 可将来源身份写入 xDS metadata，并用于访问日志或 CEL 表达式。v1.10 文档将 Gateway 映射到 VirtualHost、HTTPRoute/GRPCRoute 映射到 Route、路由或扩展策略映射到 Cluster、Service/ServiceImport/Backend 映射到 LBEndpoints；这已超出早期 metadata 设计的映射范围，不应假定 TCP/UDP/TLS 的 filter chain 具有同样元数据。此类标注帮助定位配置来源，不提供鉴权；不要把 Secret 或凭据放入可能进入日志的 annotation，也不要把未来扩展计划当成当前日志字段保证。

扩展新功能前先检查两种实现是否有标准共同表达；若只能用专属扩展，须说明依赖、失败与恢复语义并单独验收。身份认证、限流和 WAF 都不能只测成功请求，还需拒绝、外部依赖失联和恢复后的业务验证。此原则不要求当前任务实现这些能力。

## 制品来源

双端相同 digest 证明两个地址承载相同字节，不自动证明签名身份。Envoy 上游对引入签名后的发行使用 cosign keyless，将多架构索引绑定到 GitHub release workflow 的 OIDC 身份并记录到 Rekor；核验必须匹配具体 tag 的 workflow identity 和 issuer，不能只验证任意可信签发者。本项目再打包的索引与上游索引不同，现有双端准入未验收 cosign 或重新签名，不把摘要一致写成已通过上游签名认证。

固定文件清单在 `roles/cluster-addon/files/gateway/sources.json`，运行前按 SHA256 校验。Envoy Gateway Chart 按固定官方源码与官方 make/helm 流程构建，替换官方构建占位符后使用 Helm v3.19.0 打包；这是源码构建产物，不能声称与官方 OCI 包字节相同。Traefik Chart 使用固定官方 43.1.0 release 包。两者保留许可。

| 运行镜像 | 上游来源 | 本次发布身份 |
| --- | --- | --- |
| Envoy Gateway | envoyproxy/gateway:v1.10.0 | brinnatt/envoy-gateway:v1.10.0 |
| Envoy 数据面 | envoyproxy/envoy:distroless-v1.40.2，固定官方 digest | brinnatt/envoy:distroless-v1.40.2 |
| Traefik | traefik:v3.7.21 | brinnatt/traefik:v3.7.21 |
| 测试协议夹具 | 已交付 json-mock Node 镜像 | brinnatt/json-mock:v1.3.1，复用并只读核验 |

新镜像配方归 `kubeauto-ext-images-dockerfile/platform/ingress/`，使用既有通用 selected 发布入口；本次只发布三个新增运行镜像，不重建复用夹具或其它组件镜像。正式现场门禁要求 TalkEdu 与 Docker Hub 两端 linux/amd64、linux/arm64 的 manifest/digest 证据，发布任务成功也不能替代双端回读。

本次测试复用既有控制端 registry 与 Kubernetes 二进制，不部署新 registry，不把旧工具/基础镜像列为新建集合。发现网络、认证或配额错误先定位环境，不据此扩大镜像构建范围。

## 测试入口

专属矩阵 `tests/gateway-test-matrix.yaml` 的 16 项覆盖本地、制品、安装、流量、安全、恢复、观测、并存、文档与最终干净回归。它不消费或重签既有 enterprise、middleware、tools 的 PASS。受影响的共享下载/CLI 合同另做最小验证；旧 Kubernetes 1.36.6 GA 不因此重跑。

```bash
bash tests/run_gateway_regression.sh status
bash tests/run_gateway_regression.sh static
bash tests/run_gateway_regression.sh disabled
bash tests/run_gateway_regression.sh validation
bash tests/run_gateway_regression.sh artifacts
```

本地 static 需要经校验的 Helm 3.19.0 与 Node 20，分别通过运行时 `GATEWAY_HELM`、`GATEWAY_NODE` 指定，参数不写入生产配置。协议夹具只使用 Node 标准库，离线合同在回环地址验证 HTTP、WebSocket 和 gRPC 帧往返，退出时回收进程；现场还须通过真实控制器验证。

现场分支先检查本地与制品前置 PASS，再同步源码至固定控制端独立目录，不覆盖已部署产品。固定集群 UID 必须匹配；取得共享主机/控制资源租约后，调用真实 download 与 setup。聚焦模块复用自有健康基线，不重复部署 Kubernetes。模块入口为 install、routing、tls、isolation、protocols、ha、lifecycle、observability、load、coexistence，按实际依赖运行并即时登记证据。

共享池租约由跳板侧的 `gateway-coordinator.sh` 持有，控制机只持有本机租约。协调进程沿跳板到控制机的方向启动并轮询持久状态，适用于现有单向 VPN；控制机不反连跳板。开发机断连、控制机暂时不可达或 exit/finalized 不一致时继续保留共享租约，只有本轮两个终态文件一致才释放。原始 coordinator 日志与控制机日志分别保留；发生不确定状态时先恢复同一运行的可观测性，不另起发布或清理任务争用原租约。

每个模块须有真实业务判据、durable rc=0、终态 fence、零失败标志和限定清理证明。单 Pod 故障会记录 20 次 HTTPS 探针的错误数与恢复观察，不能只凭后续 Ready 宣称无中断。load 固定每套 600 秒、4 并发、最多 25 RPS，以 CA/域名校验的 HTTPS 持久连接检查业务载荷、延迟、错误与 Pod 重启；不从该样本外推生产上限。

`bash tests/run_gateway_regression.sh cleanup` 是独立恢复出口，不要求镜像或其它矩阵已通过。它只清理保留 journal 绑定的自有测试资源，不重装集群、不擦盘。共享 CRD/admission policy 记录创建后的 UID，删除前证明 UID 未变、无外来自定义对象，再以 DeleteOptions UID precondition 删除；原有 API 必须保留原 UID。失败保留 journal 便于定位和限定重试，不能删除 journal 来跳过所有权保护。

最终入口 `bash tests/run_gateway_regression.sh full` 仅在除自身外全部适用项当前 PASS 时准入，包括文档；缺项在 SSH 前拒绝。它从新增网关自有资源干净安装开始，执行新增影响面所有现场模块并最终恢复初始边界。此处的 full 不调用 Kubernetes、CNI、存储及所有历史矩阵的全量回归。

原始日志在开发机 `~/.local/share/kubeauto/gateway-runs/<run-id>/` 与固定控制端对应独立运行目录。JSON 证据绑定输入文件摘要、日志摘要、durable exit/finalized 文件；原始运行日志不提交 Git，不把启动标志签为 PASS。

## 版本维护

新增功能沿主仓 dev 的已接受基线增量开发，完成新增影响面验收后才接收 dev；向正式版本接收时另核对适用性和既有证据，不整条合入无关 pin。镜像仓配方可独立维护，发布身份与源码验收分开。

安全维护使用固定版本的 release notes 与官方 GitHub security advisories 双重核对：公告与修复版本同时发布，但并非所有缺陷都有 CVE。Traefik 官方将配置及其 provider 视作可信输入，声明过的 namespace/provider 白名单仍是必须成立的边界；因此测试要同时覆盖允许引用和越权拒绝。扫描器命中依赖版本时先判断运行路径是否可达，不能把命中数量直接当作产品漏洞，也不能把没有公告解释为没有风险。上游贡献流程、漏洞报告和保密规则不产生本项目自动对外报告行为。

本项目使用官方镜像再打包，不自行构建 Traefik 二进制；上游 Go/make 的 unit/integration 入口供核实版本行为和维护上游补丁使用，不能代替本项目真实入口验收。Traefik 的版本检查和匿名统计是两个独立开关；当前 values 均设为 false，避免将“关闭匿名统计”误当成同时关闭周期版本联网查询。

不能将旧 v2 语法或监控清单直接套用到 v3：默认规则语法为 v3，`PathPrefix` 不再解释正则或路径占位符；连接数指标改为全局 `traefik_open_connections`，gRPC 指标按 `Grpc-Status` 计量，tracing 使用 OpenTelemetry。固定版本的教程也可能保留旧示例，例如旧 matcher、移除的中间件字段或重复 YAML 键；维护时按当前字段参考、schema 和 provider 行为校正，不照搬宽权限、`curl -k` 或在线 latest 安装。用户本轮排除旧现场迁移，兼容语法和卸载旧控制器的步骤不进入本次产品入口。

版本变更至少核对控制器安全公告/支持阶段、Gateway API minor/patch、Chart schema/RBAC、默认数据面镜像、CRD 存储/served 版本、监听器与协议行为、删除与恢复语义。固定源码中的测试和官方 conformance 能提供上游条件，不能直接签本项目组合 PASS。Traefik minor 支持窗口较短，需要持续维护；不把当前 patch 固定解释为永久不升级。

上游的 Go fuzzing/OSS-Fuzz 设计针对资源翻译和解析中的异常输入，目标是发现崩溃、内存泄漏等问题，并非承诺 100% 覆盖或消除漏洞。本项目不维护上游 fuzz 基础设施；若安全公告涉及翻译器或解析路径，应核对具体修复和受影响声明，再补本项目允许、拒绝与恢复合同，不能以“上游有 fuzz”替代回归。

升级 standard CRD 是共享接口变更，需清点所有消费者并评审 schema/存储版本/准入影响，不能借单控制器的安装入口执行。只有控制器 patch 变化且 schema/接口未变时才按差异复用适用证据；改变 Chart 模板或运行参数仍需补受影响的渲染与现场验证。不为一个网关重建所有外部镜像，不自动回归全部历史功能。

例如 Gateway API v1.6 将 TCPRoute/UDPRoute 提升到 v1，Standard 通道不再 served v1alpha2。Traefik 3.7 的实验通道仍 watch 旧 TCPRoute；若在 Standard CRD 下开启 experimentalChannel，整个 Gateway provider 都可能无法完成启动，进程继续运行也没有明确错误日志。本项目保持该开关关闭，不能为增加一条 TCP 路由直接打开。仅更改 YAML 的 apiVersion 也不等同于完成 storedVersion 迁移。该例说明升级前必须清点所有消费者及存储版本，本项目没有借新增网关执行既有对象迁移。上游 YAML、Argo CD 和 Flux 安装路径同样要求检查已有 Gateway API 的归属与兼容性，自动 prune、自愈或 `--force-conflicts` 不能直接照搬到本项目的共享 API 管理边界；本项目只采用固定 Helm 包与独立产品入口。

固定 Traefik 还在路由前拒绝 CONNECT（501）、不合法的 rootless request-target（400）及超过头值数量限制的 HTTP/1、HTTP/2 请求（431）。这些拒绝不一定进入访问日志，不能以访问日志为空推定请求未到达。Gateway 路由同等匹配按标准的创建时间和名称优先级决胜；生成的内部 router/service 名可能随 patch 改变，运维查询不应把历史哈希当成固定接口。版本变更时还需复核 Go TLS 默认、路径处理和指标单位，历史迁移页的旧默认须由后续修订校正，不在本轮执行旧现场迁移。

## 文档维护

正式手册为本文件、用户与运维手册和技术白皮书，官方来源覆盖与待处理主题在 `tests/evidence/gateway-sources.json` 同一记录增量维护。来源条目应标明四类官方手册的等价入口、版本/commit、正文去向、理解或排除依据；未读条目保持 pending，不能由关键词扫描自动标记已消化。

新手路径从规划、证书、配置、产品安装、Route/Grant 直到实际业务响应闭合；熟练运维从症状或维护任务定位最小检查、停止条件和恢复。文档评审与产品 GA 是不同证据；文档静态通过不能替代现场操作，旧现场未改动也不要求为文档重跑部署。

`bash tests/run_gateway_regression.sh status` 与文档验收分支共用检查：除评审记录本身，还校验其中引用的 README、技术栈索引及网关手册的实际 SHA256，并拒绝未关闭评审缺陷和未完成的来源目录。修改这些文档后，先按实际差异完成内容、读者路径与静态复核，再运行 `bash tests/run_gateway_regression.sh documentation` 更新 GW-15；不得只替换哈希。最终现场入口也使用同一检查，文档证据不一致时在访问实验室前停止。
