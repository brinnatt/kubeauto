# KubePublishCli 实例：把一个交付版本带入离线 Kubernetes 节点

[使用手册](README.md) · [工具导航](../../README.md)

面向镜像交付和节点运维人员。本文从联网机拉取一个精确镜像，导出 tar、核对传输摘要，再在离线机通过 SSH 加载到两个 containerd 节点，最后按主机读回镜像。工具不推送 Registry，不发布 Deployment，也不转换 CPU 架构。

- [准备资产与运行时](#1-准备资产与运行时)
- [联网端下载与打包](#2-联网端下载与打包)
- [交接到离线运维机](#3-交接到离线运维机)
- [分发并逐节点验收](#4-分发并逐节点验收)
- [任务 JSON 与其它组合](#5-任务-json-与其它组合)
- [失败、回收与验证边界](#6-失败回收与验证边界)

## 1. 准备资产与运行时

选择发布清单中已验收的完整 image:tag/digest；本例 `registry.example.internal/team/orders:1.4.2` 需替换，目标 `worker-01/02.example.internal` 也需替换。本例所有节点与打包机架构相同；本地 save 通常只携带已拉取的平台内容，不保证多架构。

| 位置 | 需要准备 |
| --- | --- |
| 联网打包机 | KubePublishCli、Docker、仓库原生登录态、足够镜像层/tar空间 |
| 离线运维机 | KubePublishCli、SSH/SCP、可信 tar 与摘要、部署密钥 |
| 每台目标节点 | 可直接执行的 nerdctl、正确 containerd socket、k8s.io namespace、可加载权限 |

源码用 Python 标准库（推荐已验证 Python 3.12）；冻结程序仍需外部运行时/SSH/SCP。目标 `deploy` 账号必须能直接执行 nerdctl，`--ssh-user` 不自动 sudo。私钥 `/home/deploy/.ssh/id_ed25519` 属部署账号且 0600，known_hosts 已经独立核验；正常生产不关闭 host key 检查。

本例以 root 管理的打包/离线执行机创建 `/srv/image-packages`，随后使用能访问相应文件与运行时的管理员账号运行命令；若改为 deploy 执行，先由管理员授予该目录权限。所有包目录是执行机路径，不是节点数据目录。

## 2. 联网端下载与打包

在联网机 Bash 创建每轮独立目录：

```bash
umask 077
command -v KubePublishCli
KubePublishCli --help
docker version
mkdir -p /srv/image-packages
IMAGE_PACKAGE_DIR=$(mktemp -d /srv/image-packages/orders-1.4.2-XXXXXXXX) || exit 1
KubePublishCli --local-runtime docker \
  --download registry.example.internal/team/orders:1.4.2 \
  --pack registry.example.internal/team/orders:1.4.2 \
  --output-dir "$IMAGE_PACKAGE_DIR"
```

工具没有 dry-run；本条真实拉取/打包，执行前审查精确清单。必须退出 0，下载、打包两阶段均成功。记录工具日志给出的**实际 tar 路径**；不要猜文件名，也不要用“目录最新文件”。在同一 shell 通过受控交互填写该路径：

```bash
read -r -p '输入本轮日志中的tar绝对路径: ' IMAGE_TAR
: "${IMAGE_TAR:?tar路径不能为空}"
test -s "$IMAGE_TAR" || exit 1
test "$(dirname "$IMAGE_TAR")" = "$IMAGE_PACKAGE_DIR" || exit 1
cd "$IMAGE_PACKAGE_DIR"
IMAGE_TAR_NAME=$(basename "$IMAGE_TAR")
sha256sum "$IMAGE_TAR_NAME" > "$IMAGE_TAR_NAME.sha256"
sha256sum -c "$IMAGE_TAR_NAME.sha256"
docker image inspect registry.example.internal/team/orders:1.4.2
```

登记文件名、大小、SHA256、源镜像 ID、可用 RepoDigests、OS/Architecture。tar 摘要是文件身份，镜像 ID 和 Registry manifest digest 是不同对象，不能互换。保留精确 tag 来源，即使 save/load 不保留 RepoDigests 也能追溯。

## 3. 交接到离线运维机

通过客户批准的离线介质/传输通道交付 tar、同名 `.sha256` 和镜像清单，不携带仓库口令或私钥。在离线机把两文件放同一独立目录，核对登记的文件名；在该机 Bash 设置实际值：

```bash
umask 077
read -r -p '输入离线机上已交付tar的绝对路径: ' IMAGE_TAR
: "${IMAGE_TAR:?tar路径不能为空}"
test -s "$IMAGE_TAR" || exit 1
cd "$(dirname "$IMAGE_TAR")"
IMAGE_TAR_NAME=$(basename "$IMAGE_TAR")
sha256sum -c "$IMAGE_TAR_NAME.sha256"
```

必须 OK、退出 0，并与工单可信摘要一致才继续；摘要文件也来自可信交付渠道。不要为了通过验证自己给损坏包重算“正确摘要”。tar 是工具生成的输入归档，不由客户手写 JSON 或创建空 tar。

## 4. 分发并逐节点验收

以下在离线运维机、第 3 节同一 shell 执行；替换两台主机和密钥路径：

```bash
KubePublishCli --remote-runtime nerdctl --namespace k8s.io \
  --distribute worker-01.example.internal worker-02.example.internal \
  --tar "$IMAGE_TAR" --ssh-user deploy \
  --ssh-key /home/deploy/.ssh/id_ed25519
```

要求退出 0、成功主机数等于 2，并逐台确认 load 成功。k8s.io 是 **containerd namespace**，不是业务 Kubernetes namespace。加载到 default 不保证 kubelet 能使用。

在**每台目标节点**以有运行时权限的身份执行读回（原生命令只做诊断/验收）：

```bash
nerdctl --namespace k8s.io images --digests
nerdctl --namespace k8s.io image inspect registry.example.internal/team/orders:1.4.2
```

镜像名称/tag、镜像 ID、OS/Architecture 与交付清单一致；RepoDigests 若存在也核对。再由原应用发布流程启动/更新 Pod，检查实际 image、imagePullPolicy、节点架构和业务探针。分发成功不等于发布成功；本工具不改工作负载，也不保证现场 Registry 可达。

若目标是 Docker，只将 `--remote-runtime nerdctl --namespace k8s.io` 换为 `--remote-runtime docker`，逐节点读回用 `docker image inspect`。不要将两套运行时的镜像缓存混同。

## 5. 任务 JSON 与其它组合

重复交付可用**客户准备的操作输入**。在联网执行机受控目录保存 `/srv/image-packages/orders-publish.json`，内容完整如下：

```json
{
  "download": ["registry.example.internal/team/orders:1.4.2"],
  "pack": ["registry.example.internal/team/orders:1.4.2"],
  "distribute": ["worker-01.example.internal", "worker-02.example.internal"]
}
```

这条路线要求联网机能直接 SSH 到目标，和前面的离线中转是**替代路线**，不必重复执行。确认发布清单、密钥和权限后：

```bash
KubePublishCli --config /srv/image-packages/orders-publish.json \
  --local-runtime docker --remote-runtime nerdctl --namespace k8s.io \
  --output-dir "$IMAGE_PACKAGE_DIR" --ssh-user deploy \
  --ssh-key /home/deploy/.ssh/id_ed25519
```

本条沿用第 2 节的本轮目录；新任务要新建目录。JSON 只读取 download/pack/distribute/delete，运行时、namespace、SSH、tar、目录仍走 CLI。非空 CLI 列表覆盖同名 JSON 列表；空开关不是取消其它 JSON 操作，单目的任务用单目的配置。

- **不再拉取：**本地已有精确镜像，去掉 download，保留 pack/distribute；先核对镜像身份。
- **SSH 端口：**一批节点统一端口加 `--ssh-port 2222`；单机写 `worker-01.example.internal:2222`，显式端口优先。先列出批准的展开清单，再考虑引号内的 `'worker-{01..03}.example.internal'` 或 IPv4末段区间。
- **临时身份例外：**仅在隔离主机身份已独立核实但尚无 known_hosts 时，单次加 `--disable-ssh-host-check`；不要用于绕过生产密钥变化。
- **归档回收：**独享临时目录、恢复包已另存后才加 `--cleanup`；它仅在成功后回收符合规则的旧 `images_batch_*.tar`，不清理显式 tar，也不等于删除目录全部内容。

## 6. 失败、回收与验证边界

若部分节点已 load 而后续失败，保存逐节点状态及 tar 摘要；修复该节点 SSH/空间/权限后，只向未完成节点用同一可信 `--tar` 重试。坏包先阻断，后续节点不要继续；不通过重打 tag 或删除已成功节点镜像“回滚”。业务回退用原发布版本。

镜像退役与分发分开执行。确认目标没有容器使用该版本、存在可重新加载的独立包后，远端删除示例：

```bash
KubePublishCli --remote-runtime nerdctl --namespace k8s.io \
  --delete registry.example.internal/team/orders:1.4.2 \
  --delete-hosts worker-01.example.internal worker-02.example.internal \
  --ssh-user deploy --ssh-key /home/deploy/.ssh/id_ed25519
```

delete 不与 download/pack/distribute 混用；不指定 delete-hosts 就删本地所选运行时。只清联网机本地镜像时：

```bash
KubePublishCli --local-runtime docker \
  --delete registry.example.internal/team/orders:1.4.2
```

先归档正式包和记录，再回收本轮临时目录，不把其它版本包一起删除。已有实测覆盖源码/冻结程序与 Docker/nerdctl 的真实拉取、导出、SSH load/delete、坏包首错和重试；不签任意平台转换或应用上线。官方依据：[Docker save](https://docs.docker.com/reference/cli/docker/image/save/)、[load](https://docs.docker.com/reference/cli/docker/image/load/)、[nerdctl 2.1.2](https://github.com/containerd/nerdctl/blob/v2.1.2/docs/command-reference.md)。[全参数组合](README.md#参数组合与依据)。
