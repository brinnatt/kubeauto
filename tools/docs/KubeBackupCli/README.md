# KubeBackupCli：Kubernetes 配置备份与恢复

[返回工具导航](../../README.md) · [源码](../../k8stools/KubeBackupCli.py)

[完整生产实例：准备、执行、判断与恢复](kubebackup-example.md)

本工具导出 Kubernetes API 对象，并可在恢复时改写命名空间、镜像和环境变量。用于配置保护、应用迁环境及灾备重建中的配置阶段。PV/PVC 清单不含卷内文件，不能代替数据库备份、卷快照或 etcd 备份。


阅读导航：

- [按任务选择范围](#按任务选择范围)
- [准备与目标核对](#准备与目标核对)
- [平台备份与精确筛选](#平台备份与精确筛选)
- [主线：恢复到隔离的新命名空间](#主线恢复到隔离的新命名空间)
- [其它恢复组合](#其它恢复组合)
- [把调度补丁保存成文件并核对恢复结果](#把调度补丁保存成文件并核对恢复结果)
- [失败、恢复和清理](#失败恢复和清理)
- [参数速查与机制依据](#参数速查与机制依据)

## 按任务选择范围

| 任务 | 推荐组合 | 要另行准备 |
| --- | --- | --- |
| 业务变更前备份 | 单命名空间 + 明确 resources + 命名备份 | 数据恢复点、依赖对象清单 |
| 平台配置保护 | all-namespaces + include-crds + tar | 集群级读取权限、Secret 保护、足够空间 |
| 迁到新命名空间 | namespace/image/env 映射 + create-namespaces | 目标仓库镜像、DNS、数据和外部凭据 |
| 灾备集群已有平台对象 | skip-cluster-scoped + skip-crds | 同版本 CRD、控制器、StorageClass/RBAC |
| 修改工作负载调度 | merge-patch + merge-patch-kind | 目标节点标签及资源容量 |

## 准备与目标核对

在具备 API 权限的运维执行端运行；恢复权限比备份读取权限更高。推荐每次都明确指定 `--kubeconfig` 和 `--context`。显式提供任一项时读取 kubeconfig；都未提供才尝试 in-cluster，失败后用当前 context。不要用这个默认行为猜测生产目标。

源码环境建议 Python 3.12 虚拟环境，使用交付构建固定依赖 `kubernetes==35.0.0`、`PyYAML==6.0.3`、`tenacity==9.1.2`。客户端包版本不等于所有服务端版本都已验证，需核对现场 API 和配套交付范围。冻结程序内置 Python 依赖，仍需网络、kubeconfig 和凭据。

下面约定源 context 为 `prod-cluster`、业务命名空间为 `orders`；路径均在执行机。预先核对 kubeconfig 的服务器/身份、磁盘空间和业务数据备份，再建受控输出目录：

```bash
umask 077
mkdir -p /srv/k8s-backups
KubeBackupCli backup --kubeconfig /etc/kubeconfig/prod \
  --context prod-cluster -n orders \
  --resources deployments,statefulsets,services,configmaps,secrets,roles,rolebindings,ingresses,networkpolicies \
  --output-dir /srv/k8s-backups --backup-name orders-before-change --dry-run
```

预演仍访问 API、可写本地日志，但不创建备份子目录或 YAML。核对列举结果覆盖预期对象后，用相同命令去掉 `--dry-run`，可增加 `--tar`。已有同名输出时先保留并换唯一备份名，不覆盖历史恢复点。

正式完成必须退出 0，显示“备份操作成功完成”，并存在 `/srv/k8s-backups/orders-before-change/backup-metadata.json` 及相应 YAML。抽查关键 Deployment、Secret、Service 数量与源对象；标签过滤导致的空结果并不证明没有依赖。压缩包在输出根目录同级生成同名 `.tar.gz`，复制到独立存储并核对摘要。备份含 Secret，应按秘密数据保存。

## 平台备份与精确筛选

```bash
KubeBackupCli backup --kubeconfig /etc/kubeconfig/prod \
  --context prod-cluster --all-namespaces --include-crds --tar \
  --output-dir /srv/k8s-backups --backup-name platform-before-upgrade \
  --max-workers 8
```

默认资源包含常见工作负载、PV/PVC、Service、ConfigMap、Secret、Ingress 和 RBAC；并非所有 API 类型。`--include-crds` 另外导出全集群 CRD，并遍历 CR 实例，可能显著增加范围和耗时。它不安装目标控制器，也不保证导出的 CR 与目标控制器版本兼容。

应用级筛选例如：

```bash
KubeBackupCli backup --kubeconfig /etc/kubeconfig/prod \
  --context prod-cluster -n orders --resources deployments,services,configmaps,secrets \
  --label-selector 'app=orders-api,env=prod' \
  --output-dir /srv/k8s-backups --backup-name orders-api-only
```

API label/field 过滤与 `--include-names`/`--exclude-names` 精确名称过滤为 AND。include/exclude 互斥；不会自动沿 Deployment 引用补齐异名 ConfigMap/Secret/PVC，需列入依赖。field-selector 按资源类型受 API 限制，不要把只支持某资源的字段用于整组资源。

例如，只备份已登记的两个 ConfigMap，可先这样预演，再去掉 dry-run 落盘：

```bash
KubeBackupCli backup --kubeconfig /etc/kubeconfig/prod --context prod-cluster \
  -n orders --resources configmaps --include-names orders-config,orders-flags \
  --field-selector 'metadata.namespace=orders' \
  --output-dir /srv/k8s-backups --backup-name orders-config-only --dry-run
```

- 改为“同类对象除去一份临时配置”时，移除 include-names，换成 `--exclude-names orders-scratch`；名称是精确匹配，不是通配符。
- 排查某资源读取失败时，给该 backup 命令加 `--debug`，保留完整错误后核对权限与 API；调试输出可能含敏感对象内容，不直接贴到公共工单。

## 主线：恢复到隔离的新命名空间

目标集群先准备兼容 API/CRD、控制器、镜像、存储和已恢复的数据。此例将 `orders` 恢复为 `orders-dr`；目标平台对象由平台管理员统一管理，故跳过集群级对象和 CRD。目标仍可能包含 CR 实例，必须先安装相应 CRD。

```bash
KubeBackupCli restore --kubeconfig /etc/kubeconfig/dr --context dr-cluster \
  --backup-dir /srv/k8s-backups/orders-before-change \
  --namespace-mapping orders=orders-dr \
  --image-mapping 'registry.prod.internal/team/=registry.dr.internal/team/' \
  --env-mapping 'DB_HOST=mysql.orders-dr.svc.cluster.local' \
  --env-mapping 'DEPLOY_ENV=@k8s:metadata.namespace' \
  --skip-crds --skip-cluster-scoped --create-namespaces --dry-run
```

核对模拟日志中的目标 namespace、镜像和环境变量后，用同一命令去掉 `--dry-run`。此 dry-run 不执行服务端 apply，不证明目标 API 会接受所有对象。正式恢复使用 server-side apply，并强制处理字段冲突，可能覆盖同名对象的字段；优先使用隔离目标，覆盖现网前另存目标当前配置。

等待退出 0、“恢复操作成功完成”，再用目标 context 核对工作负载 rollout、Pod 事件、Service/Ingress、PVC 与业务读写。API apply 成功不是应用就绪；镜像前缀替换也不负责搬运镜像。未得到业务结果前不切换流量。

## 其它恢复组合

**保持原环境字符串。** `--namespace-mapping` 会改对象命名空间，并处理特定 NetworkPolicy namespaceSelector。默认 `--env-namespace-substitute auto` 还会改写 env.value 中符合规则的旧命名空间；不希望如此时显式加 `--env-namespace-substitute off`，需要更广字符串替换时先审查 `all`。valueFrom 引用不按字符串改写；`--env-mapping KEY=` 表示删除该变量，不能用它表达空字符串值。映射可重复；重复键不同值会拒绝。

**调整目标调度。** 在前述恢复组合上增加：

```bash
KubeBackupCli restore --kubeconfig /etc/kubeconfig/dr --context dr-cluster \
  --backup-dir /srv/k8s-backups/orders-before-change \
  --namespace-mapping orders=orders-dr --skip-crds --skip-cluster-scoped \
  --create-namespaces \
  --merge-patch '{"spec":{"template":{"spec":{"nodeSelector":{"pool":"business"}}}}}' \
  --merge-patch-kind Deployment --dry-run
```

patch 在映射后执行，仅作用于指定 Kind；复杂 affinity/volumes 使用补丁文件，别塞入长内联 JSON。列表为 merge patch 的整体替换语义，不能当作 strategic merge 自动合并。审阅后再去掉 dry-run。

**从 tar 恢复。** 先核对包摘要并检查成员路径，在独立受控目录解压可信归档，再将 `--backup-dir` 指向含 metadata 的备份根。工具不直接接受 tar 文件。若路径是多轮备份父目录，用 `--backup-name orders-before-change` 明确选择。

上述恢复样例还可以按下列现场条件调整，先保留 dry-run 审阅：

- 环境变量中保留原 namespace 字符串：增加 `--env-namespace-substitute off`。确需替换全部子串时才改为 `--env-namespace-substitute all`；默认 auto 用于受支持的名称边界替换，三种模式不要同时传。
- 多类工作负载使用同一补丁：在调度样例后重复 `--merge-patch-kind StatefulSet`。补丁文件用 `--merge-patch /srv/k8s-change/scheduling.json`，先保存合法 JSON；不要把 Deployment 的补丁盲用于其它结构。
- 从备份父目录选一轮：用 `--backup-dir /srv/k8s-backups --backup-name orders-before-change` 替换直接指向单轮的目录。
- 排查恢复失败：给 restore 命令增加 `--debug`，结合对象名定位；`--max-workers 1` 可以表达保守设置，但恢复仍串行，不因改成 8 就加速。
- `--create-namespace` 是 `--create-namespaces` 的别名；backup 中 `-n/-r/-o` 分别是 namespace/resources/output-dir 的短写。查任务语法执行 `KubeBackupCli backup --help` 或 `KubeBackupCli restore --help`，选任务执行 `KubeBackupCli --help`；各级 `-h` 同义。

## 把调度补丁保存成文件并核对恢复结果

要把恢复后的 orders-api 放到 `pool=business` 节点，不需要阅读源码拼 JSON。以下在运维执行机创建**输入补丁文件**；它与工具生成的备份 YAML、metadata 输出不同。先确认目标确有这个节点标签、镜像已就绪、所需数据已恢复，再准备：

```bash
umask 077
mkdir -p /srv/k8s-change
cat > /srv/k8s-change/scheduling.json <<'JSON'
{
  "spec": {
    "template": {
      "spec": {
        "nodeSelector": {"pool": "business"}
      }
    }
  }
}
JSON
kubectl --kubeconfig /etc/kubeconfig/dr --context dr-cluster \
  get nodes -l pool=business
KubeBackupCli restore --kubeconfig /etc/kubeconfig/dr --context dr-cluster \
  --backup-dir /srv/k8s-backups/orders-before-change \
  --namespace-mapping orders=orders-dr --skip-crds --skip-cluster-scoped \
  --create-namespaces --merge-patch /srv/k8s-change/scheduling.json \
  --merge-patch-kind Deployment --dry-run
```

`nodeSelector` 是目标 Pod 的调度条件，匹配不到节点会 Pending；预演只展示改写，不替客户验证调度容量。这个补丁会用于备份内**所有 Deployment**，不是只匹配 orders-api；如需不同配置，先把备份范围拆成明确任务。不要向该 JSON 添加 shell 注释或写成整份 Deployment：这里仅需合并片段。

审阅预演中的对象范围与补丁后，完整复用上一条 restore 命令去掉 `--dry-run`，每条命令单独检查退出码。正式成功后，用目标 context 做两层核对（将对象名替换为备份内实际名称）：

```bash
kubectl --kubeconfig /etc/kubeconfig/dr --context dr-cluster \
  -n orders-dr get deployment orders-api \
  -o jsonpath='{.spec.template.spec.nodeSelector}{"\n"}'
kubectl --kubeconfig /etc/kubeconfig/dr --context dr-cluster \
  -n orders-dr rollout status deployment/orders-api --timeout=300s
kubectl --kubeconfig /etc/kubeconfig/dr --context dr-cluster \
  -n orders-dr get pods -o wide
```

第一项应含 `"pool":"business"`，第二项应就绪，第三项用于核对实际节点；仍需独立业务查询。rollout 超时先查 Pod 事件与资源/镜像/卷，不在源环境继续修改或切流。restore 部分失败保持 `orders-dr` 隔离，按下节恢复流程处理；原始备份保持不变，补丁和本轮日志一起归档。

## 失败、恢复和清理

恢复不是事务：某个对象失败可能继续处理其它对象，最后统计失败。非零退出或连接中断时保留日志、对象名单和原始备份，查明已写入哪些对象；不要认为所有动作已回滚。修复 API、权限或依赖后，只对已确认的目标重新恢复并重新验业务。

新建隔离命名空间可在确认无共享资源、无新增业务数据且保留必要卷/恢复材料后，由平台管理员回收本次对象。覆盖既有对象则用变更前目标备份恢复，结合卷/数据库恢复点复验；本工具无法还原已被删除的卷内数据或外部系统状态。成功后按保留策略回收本轮解压目录、临时补丁和重复压缩包，保留正式备份、摘要及记录。

## 参数速查与机制依据

| 参数组 | 默认及搭配 |
| --- | --- |
| backup `-n/--namespace` / `--all-namespaces` | 必选一个；`-r/--resources` 指定逗号分隔类型；CRD 另用 include-crds |
| `--label-selector`、`--field-selector`、`--include-names`、`--exclude-names` | 显式依赖清单；名称列表逗号分隔，include/exclude 互斥；筛选后没有匹配对象时仍生成元数据并以 0 退出，API 或写盘失败仍以非 0 退出 |
| backup `-o/--output-dir`、`--backup-name`、`--tar` | 根默认 `/opt/k8s-backup`，默认时间戳命名；指定业务名便于恢复检索 |
| backup `--max-workers` | 默认 5，只控制落盘线程，不代表并行 API List 数 |
| restore `--backup-dir`、`--backup-name` | 必填目录；单轮根或父目录+名称 |
| restore `--namespace-mapping`、`--image-mapping`、`--env-mapping` | `旧=新`，可重复；镜像最长前缀优先，env 按变量名 |
| restore `--env-namespace-substitute` | 默认 auto，可 off/all；只处理映射后仍为 env.value 的字符串 |
| restore `--merge-patch`、`--merge-patch-kind` | 必须配对；文件优先，Kind 可重复 |
| restore `--skip-crds`、`--skip-cluster-scoped`、`--create-namespaces` | 控制目标资源范围；create-namespace 是同义别名 |
| restore `--max-workers` | 参数保留兼容，恢复按依赖顺序串行 apply，不获得并发加速 |
| 通用 `--kubeconfig`、`--context`、`--dry-run`、`--debug`、各级 `--help` | 显式目标、预演与诊断；调试日志按秘密资料管理 |

机制依据为 [Kubernetes API](https://kubernetes.io/docs/reference/using-api/api-concepts/)、[Server-Side Apply](https://kubernetes.io/docs/reference/using-api/server-side-apply/)、[JSON Merge Patch](https://kubernetes.io/docs/tasks/manage-kubernetes-objects/update-api-object-kubectl-patch/)。原生 API 能力与本工具的对象清理、映射和恢复顺序分开理解。[维护入口](../../README.md#维护与新增工具入口)列出版本矩阵与回归归属。
