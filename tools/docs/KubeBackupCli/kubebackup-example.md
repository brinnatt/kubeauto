# KubeBackupCli 实例：备份 orders 配置并恢复到隔离环境

[使用手册](README.md) · [工具导航](../../README.md)

面向有 Kubernetes API 备份/恢复权限的平台管理员。本例在源集群导出应用对象，校验并保存备份，再在灾备集群的新命名空间恢复、改写镜像和环境变量，最后验证应用。PV/PVC 清单不含卷内数据，数据库、卷、etcd 和外部服务要另有恢复点。

- [准备与范围设计](#1-准备与范围设计)
- [备份预演和正式保存](#2-备份预演和正式保存)
- [准备恢复输入与预演](#3-准备恢复输入与预演)
- [正式恢复和业务验收](#4-正式恢复和业务验收)
- [平台备份与筛选组合](#5-平台备份与筛选组合)
- [失败、清理和实测范围](#6-失败清理和实测范围)

## 1. 准备与范围设计

在能访问两端 API 的运维机执行。安装冻结程序及用于诊断的 kubectl；源码需匹配已交付依赖 `kubernetes==35.0.0`、`PyYAML==6.0.3`、`tenacity==9.1.2`（建议 Python 3.12）。显式提供 kubeconfig/context，避免使用当前默认集群。

本例输入清单如下，均由客户提供并整体替换：

| 项目 | 源 | 目标 |
| --- | --- | --- |
| kubeconfig 文件（执行机） | `/etc/kubeconfig/prod` | `/etc/kubeconfig/dr` |
| context | `prod-cluster` | `dr-cluster` |
| 应用 namespace | `orders` | 全新、专用 `orders-dr` |
| 应用 Deployment | `orders-api` | 恢复后同名 |
| 镜像仓库前缀 | `registry.prod.internal/team/` | `registry.dr.internal/team/`，镜像已另行分发 |
| 数据库地址 | 原应用配置 | `mysql.orders-dr.svc.cluster.local`，已独立恢复 |

先核对两份 kubeconfig 的 server/账号，确认目标没有已有同名业务。平台 CRD/控制器、StorageClass、集群 RBAC 和业务数据由平台管理员预先恢复；本例跳过这些集群级对象。若业务引用 PVC、ServiceAccount、证书、CR 实例等，应先形成依赖清单，纳入单独恢复任务；名称筛选不会自动补依赖。

```bash
umask 077
command -v KubeBackupCli
kubectl --kubeconfig /etc/kubeconfig/prod --context prod-cluster -n orders get deployments,services
kubectl --kubeconfig /etc/kubeconfig/dr --context dr-cluster get namespaces
mkdir -p /srv/k8s-backups /srv/k8s-change
KUBE_BACKUP_NAME="orders-$(date +%Y%m%d-%H%M%S)"
printf '本轮备份名：%s\n' "$KUBE_BACKUP_NAME"
```

记录实际备份名，主线保持同一 shell。后文 `backup-metadata.json` 和 YAML/tar 是**工具输出**；scheduling.json 是客户编写的**输入补丁**，两者不能互换。输出含 Secret，目录/独立副本均按秘密资料保护。

## 2. 备份预演和正式保存

本例备份无持久卷的 orders-api 配置；工作负载及依赖资源范围固定如下：

```bash
KubeBackupCli backup --kubeconfig /etc/kubeconfig/prod --context prod-cluster \
  -n orders --resources deployments,services,configmaps,secrets,roles,rolebindings,ingresses,networkpolicies \
  --output-dir /srv/k8s-backups --backup-name "$KUBE_BACKUP_NAME" --dry-run
```

预演实际访问 API，不创建本轮备份子目录/YAML；可能写本地日志。核对对象数及清单，不漏引用。通过后正式执行完整命令：

```bash
KubeBackupCli backup --kubeconfig /etc/kubeconfig/prod --context prod-cluster \
  -n orders --resources deployments,services,configmaps,secrets,roles,rolebindings,ingresses,networkpolicies \
  --output-dir /srv/k8s-backups --backup-name "$KUBE_BACKUP_NAME" --tar
```

要求退出 0 和“备份操作成功完成”；检查 `/srv/k8s-backups/$KUBE_BACKUP_NAME/backup-metadata.json`、各类 YAML 和源对象清单相符。压缩包是同级 `$KUBE_BACKUP_NAME.tar.gz`。逐条检查：

```bash
test -s "/srv/k8s-backups/$KUBE_BACKUP_NAME/backup-metadata.json"
python3 -m json.tool "/srv/k8s-backups/$KUBE_BACKUP_NAME/backup-metadata.json"
cd /srv/k8s-backups
sha256sum "$KUBE_BACKUP_NAME.tar.gz" > "$KUBE_BACKUP_NAME.tar.gz.sha256"
sha256sum -c "$KUBE_BACKUP_NAME.tar.gz.sha256"
```

将归档及摘要转存独立介质，确认转存后摘要一致。不能把空资源列表或未返回错误的压缩过程当完整备份。

如在另一台运维机恢复，先传 tar/摘要，执行 `sha256sum -c`，审阅 `tar -tf` 无绝对/越界路径后解压到独立空目录。`--backup-dir` 指向**含 metadata 的目录**，不接受 tar 文件。接下来的主线假定仍在原运维机，目录未改变。

## 3. 准备恢复输入与预演

目标 `orders-dr` 保持隔离，先确认镜像、数据库、业务秘密和网络可用。本例给全部 Deployment 增加 nodeSelector；目标节点须有 `pool=business`，并且资源容量足够。保存完整输入补丁：

```bash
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
kubectl --kubeconfig /etc/kubeconfig/dr --context dr-cluster get nodes -l pool=business
```

没有匹配节点就停步；预演不会证明可调度。补丁按 Kind 作用于备份内所有 Deployment，不只某个名字；本例范围若有不同需求先拆任务。JSON Merge Patch 中列表是整体替换，不是自动逐项合并。

保持第 1 节实际 KUBE_BACKUP_NAME，先预演：

```bash
: "${KUBE_BACKUP_NAME:?请设置第2节登记的真实备份名}"
KubeBackupCli restore --kubeconfig /etc/kubeconfig/dr --context dr-cluster \
  --backup-dir "/srv/k8s-backups/$KUBE_BACKUP_NAME" \
  --namespace-mapping orders=orders-dr \
  --image-mapping 'registry.prod.internal/team/=registry.dr.internal/team/' \
  --env-mapping 'DB_HOST=mysql.orders-dr.svc.cluster.local' \
  --env-mapping 'DEPLOY_ENV=@k8s:metadata.namespace' \
  --skip-crds --skip-cluster-scoped --create-namespaces \
  --merge-patch /srv/k8s-change/scheduling.json --merge-patch-kind Deployment --dry-run
```

检查命名空间、镜像和 env 改写符合应用契约。DEPLOY_ENV 的示例是注入目标 namespace 的 Downward API 引用；应用不使用它时移除此映射。DB_HOST 不会修改 Secret/ConfigMap 内任意字符串，需单独核对；恢复的 Secret 也不能未经审批直接沿用生产凭据。

dry-run 只是模拟改写，不执行服务端 apply；API 不兼容、配额或权限问题仍可能在正式恢复才出现。正式 restore 使用强制处理字段冲突的 Server-Side Apply，可能覆盖目标同名对象，故主线只恢复到新隔离范围。

## 4. 正式恢复和业务验收

预演批准后执行同一完整输入，去掉 dry-run：

```bash
KubeBackupCli restore --kubeconfig /etc/kubeconfig/dr --context dr-cluster \
  --backup-dir "/srv/k8s-backups/$KUBE_BACKUP_NAME" \
  --namespace-mapping orders=orders-dr \
  --image-mapping 'registry.prod.internal/team/=registry.dr.internal/team/' \
  --env-mapping 'DB_HOST=mysql.orders-dr.svc.cluster.local' \
  --env-mapping 'DEPLOY_ENV=@k8s:metadata.namespace' \
  --skip-crds --skip-cluster-scoped --create-namespaces \
  --merge-patch /srv/k8s-change/scheduling.json --merge-patch-kind Deployment
```

保存工具原始退出码；必须为 0 且“恢复操作成功完成”，才进入读回：

```bash
kubectl --kubeconfig /etc/kubeconfig/dr --context dr-cluster \
  -n orders-dr get deployment orders-api -o yaml
kubectl --kubeconfig /etc/kubeconfig/dr --context dr-cluster \
  -n orders-dr rollout status deployment/orders-api --timeout=300s
kubectl --kubeconfig /etc/kubeconfig/dr --context dr-cluster \
  -n orders-dr get pods,services,ingresses,networkpolicies -o wide
```

核对 namespace、镜像、env、nodeSelector，rollout 就绪；再验证 Service/Ingress、网络策略、数据库连接及应用读写。目标未有业务结果前不切流；配置 apply 成功不等于数据恢复完成。含 PVC 的其它任务须独立确认卷内数据和访问模式。

## 5. 平台备份与筛选组合

以下是独立任务，选择前确认权限/范围；正式执行前先加 dry-run 核对：

- **平台配置：**`KubeBackupCli backup --kubeconfig /etc/kubeconfig/prod --context prod-cluster --all-namespaces --include-crds --tar --output-dir /srv/k8s-backups --backup-name platform-before-upgrade --max-workers 8`。include-crds 会遍历全 CRD/CR，大幅增加范围，不等于已安装目标控制器；换唯一备份名避免混轮。
- **只取指定配置：**backup 用 `-n orders --resources configmaps --include-names orders-config,orders-flags --field-selector 'metadata.namespace=orders'`，并保留本轮 output-dir/name。排除模式改为 `--exclude-names orders-scratch`，与 include 互斥。 筛选结果可以为空，此时仍会写入备份元数据并成功退出；只有 API、写盘或校验发生错误才失败。
- **按应用标签：**增加 `--label-selector 'app=orders-api,env=prod'`；label/field/name 筛选为 AND，不补缺少标签的 Secret/ConfigMap。field-selector 受各 API 类型限制。
- **保留环境字符串：**restore 加 `--env-namespace-substitute off`；默认 auto 按支持边界替换，`all` 更广，先审查。`--env-mapping OLD_VAR=` 是删除变量，不能表达空值。
- **其它工作负载补丁：**确认相同结构后重复 `--merge-patch-kind StatefulSet`。备份父目录选择可写 `--backup-dir /srv/k8s-backups --backup-name "$KUBE_BACKUP_NAME"`。
- **诊断与别名：**backup/restore 加 `--debug` 定位失败对象，日志按秘密材料保护。backup `-n/-r/-o` 同 namespace/resources/output-dir；restore `--create-namespace` 同 create-namespaces。恢复 `--max-workers 1` 只表达兼容参数，实际串行，不提高并发。

各任务帮助 `KubeBackupCli backup --help`、`KubeBackupCli restore --help`（`-h` 同义）用于选择语法，不代替恢复读回。

## 6. 失败、清理和实测范围

恢复不是事务，某个对象失败后其它对象可能已完成。非零退出、断联或中断都保存失败对象和实际写入清单；修复依赖/权限后只对确认过的隔离目标重试。不要换 context 盲目重跑，也不要把 dry-run 当作回滚。

新建隔离目标撤销时，由平台管理员确认没有共享对象/新业务写入，先保留所需卷和数据，再按本次清单回收；覆盖原对象时用变更前目标备份及配套数据恢复点恢复。成功后保留正式备份、摘要和业务结果，仅回收本轮临时解压/补丁副本，不删除唯一恢复材料。

既有真实双 API Server 验证覆盖六类对象和 CRD 往返、context 优先、403、部分失败重试、immutable 拒绝与映射读回；未签卷数据、CNI 数据面和业务应用就绪。本文应用 rollout/业务验证是客户实施的必要步骤，不能以历史对象 roundtrip 代签。

官方依据：[Kubernetes API](https://kubernetes.io/docs/reference/using-api/api-concepts/)、[Server-Side Apply](https://kubernetes.io/docs/reference/using-api/server-side-apply/)。完整机制与参数组合见[使用手册](README.md#参数速查与机制依据)。
