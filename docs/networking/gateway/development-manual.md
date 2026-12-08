# Gateway API 开发与维护手册

本手册面向 kubeauto 维护者、制品维护者与测试工程师，说明新增网关的配置接口、官方依赖、协调与删除契约、验收入口和版本维护。需了解 Python、Ansible、Helm、Gateway API 及仓库交付规则。业务接入见[用户与运维手册](operations-manual.md)，控制与数据路径见[白皮书](technical-whitepaper.md)。

**新增实现仍为候选，现场与最终 GA 验收尚未完成。** 本手册说明当前实现及维护边界，不构成产品签收；已有 Kubernetes 1.36.6 和 ingress-nginx 的验收身份不变。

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

## 配置到资源

`configuration()` 只读取所选前缀，两个开关都关闭时立即退出，不能调用 kubectl/helm 或创建运行目录。启用安装或卸载后校验固定版本、专属命名空间、2～10 副本、NodePort、端口范围、选择器和证书名；同时启用 install/uninstall 属于无效请求。

`values()` 只生成该控制器 values；`resources()` 只生成该组件的 Class/Gateway 以及 Envoy 所需 EnvoyProxy。Envoy Gateway 的 controllerName 是 `gateway.envoyproxy.io/kubeauto`，Traefik 使用其官方 `traefik.io/gateway-controller` 并筛选 Class 所有权标签。Class 附带对应 namespace 标签，避免改 namespace 后接管同名类。

Envoy Listener 使用 80/443，Traefik Listener 对应 Chart EntryPoint 的 8000/8443；二者对外均由各自 Service NodePort 暴露。不能把 Service 的 80/443 直接填为 Traefik 进程 EntryPoint 监听端口。测试必须渲染实际交付 Chart 校验这些关系，不能只测手写 values 字典。

Traefik 关闭 Ingress/CRD/NGINX provider、dashboard 和遥测，启用严格 TLS 选项。Chart 43.1.0 对 `crossProviderNamespaces: []` 使用模板 `with`，空集合不会生成 CLI 参数。上游 v3.7.21 的 `pkg/cli/loader_test.go` 明确区分未设置的 nil 与显式空名单：因此通过 `additionalArguments` 固定传入 `--providers.kubernetesgateway.crossprovidernamespaces=`，由渲染合同核对最终 Pod args。仅检查输入 YAML 含空列表无法证明拒绝生效。

TLS Secret 必须预先位于本套 namespace，类型为 kubernetes.io/tls 且包含 tls.crt/tls.key；存在性校验不等于密码学验证，实际证书链与域名由真实客户端验证。产品不把 Secret data 写入配置日志。

## 协调与失败

安装按顺序执行：校验固定文件 SHA → 检查现有资源所有权、可用节点、Secret 和 NodePort → 检查全部已有 CRD/schema → 仅创建缺失 API → 安装本套 Helm release → 创建本套 Gateway 对象 → 等待当前代 Class/Gateway 条件与 Deployment 收敛。

已有 CRD 的比较覆盖固定 bundle 声明的字段，允许 API Server 增加默认值，但不允许已有字段内容不一致。不会使用 `--force-conflicts`、prune 或静默 schema 升降级。官方 Standard bundle 除 CRD 之外还含 safe-upgrades admission policy 与 binding，它们同样属于共享 API 维护边界，不能在控制器卸载时删掉。

重复同一入口用于收敛相同意图。安装失败或超时可能已创建部分对象，Helm 也可能保留失败 release；这不是“什么都没发生”。先保存真实对象/事件/release 状态，核对所有权、固定输入和业务现状，再重复同一组件入口。不要通过删除 namespace、Class 或 CRD 消除错误消息。

卸载首先检查所有已安装 Route 类型/ListenerSet 是否仍引用本控制器命名空间，以及其它 Gateway 是否使用本套 Class；存在引用时拒绝。之后删除自己的 Gateway/Class/EnvoyProxy，再卸载本套 Helm release。namespace、TLS Secret、标准与扩展 CRD 保留。卸载不要求本地 Chart 字节仍可读，现场恢复材料需独立保存。

condition 等待必须同时检查类型、True 与 observedGeneration=当前 generation；只检查旧状态为 True 会错误签署未收敛配置。脚本的 kubectl 请求有 30 秒请求超时，整体等待也有界；API 失联须保留部分完成状态，不能自动进入广泛重建。

## 标准与扩展

可移植业务面以 Standard HTTPRoute、GRPCRoute 和 ReferenceGrant 为基础。它们的匹配、跨命名空间授权、状态与协议语义由 Gateway API 和固定实现共同决定。核心、扩展、experimental 及实现专属 CRD 是不同支持层，不能用“支持 Gateway API”概括为全部等价。

本项目使用 EnvoyProxy 设置数据面镜像、副本、调度、PDB 和 Service；其 v1alpha1 是 Envoy 的实现接口，替换控制器时不能直接回放到 Traefik。其它 Envoy Policy 虽有 schema，不属于本次已验收用户操作面。Traefik Middleware/TraefikService 与其它 provider 不启用；不得为增加某个示例悄悄打开插件或增加进程内动态代码执行。

扩展新功能前先检查两种实现是否有标准共同表达；若只能用专属扩展，须说明依赖、失败与恢复语义并单独验收。身份认证、限流和 WAF 都不能只测成功请求，还需拒绝、外部依赖失联和恢复后的业务验证。此原则不要求当前任务实现这些能力。

## 制品来源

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

每个模块须有真实业务判据、durable rc=0、终态 fence、零失败标志和限定清理证明。单 Pod 故障会记录 20 次 HTTPS 探针的错误数与恢复观察，不能只凭后续 Ready 宣称无中断。load 固定每套 600 秒、4 并发、最多 25 RPS，以 CA/域名校验的 HTTPS 持久连接检查业务载荷、延迟、错误与 Pod 重启；不从该样本外推生产上限。

`bash tests/run_gateway_regression.sh cleanup` 是独立恢复出口，不要求镜像或其它矩阵已通过。它只清理保留 journal 绑定的自有测试资源，不重装集群、不擦盘。共享 CRD/admission policy 记录创建后的 UID，删除前证明 UID 未变、无外来自定义对象，再以 DeleteOptions UID precondition 删除；原有 API 必须保留原 UID。失败保留 journal 便于定位和限定重试，不能删除 journal 来跳过所有权保护。

最终入口 `bash tests/run_gateway_regression.sh full` 仅在除自身外全部适用项当前 PASS 时准入，包括文档；缺项在 SSH 前拒绝。它从新增网关自有资源干净安装开始，执行新增影响面所有现场模块并最终恢复初始边界。此处的 full 不调用 Kubernetes、CNI、存储及所有历史矩阵的全量回归。

原始日志在开发机 `~/.local/share/kubeauto/gateway-runs/<run-id>/` 与固定控制端对应独立运行目录。JSON 证据绑定输入文件摘要、日志摘要、durable exit/finalized 文件；原始运行日志不提交 Git，不把启动标志签为 PASS。

## 版本维护

当前候选从主仓 dev 的已接受基线增量开发，完成新增影响面验收后才接收 dev；向正式版本接收时另核对适用性和既有证据，不整条合入无关 pin。镜像仓配方可独立维护，发布身份与源码验收分开。

版本变更至少核对控制器安全公告/支持阶段、Gateway API minor/patch、Chart schema/RBAC、默认数据面镜像、CRD 存储/served 版本、监听器与协议行为、删除与恢复语义。固定源码中的测试和官方 conformance 能提供上游条件，不能直接签本项目组合 PASS。Traefik minor 支持窗口较短，需要持续维护；不把当前 patch 固定解释为永久不升级。

升级 standard CRD 是共享接口变更，需清点所有消费者并评审 schema/存储版本/准入影响，不能借单控制器的安装入口执行。只有控制器 patch 变化且 schema/接口未变时才按差异复用适用证据；改变 Chart 模板或运行参数仍需补受影响的渲染与现场验证。不为一个网关重建所有外部镜像，不自动回归全部历史功能。

## 文档维护

正式手册为本文件、用户与运维手册和技术白皮书，官方来源覆盖与待处理主题在 `tests/evidence/gateway-sources.json` 同一记录增量维护。来源条目应标明四类官方手册的等价入口、版本/commit、正文去向、理解或排除依据；未读条目保持 pending，不能由关键词扫描自动标记已消化。

新手路径从规划、证书、配置、产品安装、Route/Grant 直到实际业务响应闭合；熟练运维从症状或维护任务定位最小检查、停止条件和恢复。文档评审与产品 GA 是不同证据；文档静态通过不能替代现场操作，旧现场未改动也不要求为文档重跑部署。
