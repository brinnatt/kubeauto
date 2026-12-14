# KubePublishCli：容器镜像打包与分发

[返回工具导航](../../README.md) · [源码](../../k8stools/KubePublishCli.py)

[完整生产实例：准备、执行、判断与恢复](kubepublish-example.md)

用于下载明确的镜像、从本地运行时导出 tar，并通过 SSH 分发后在目标运行时加载。适用于离线交付、预热镜像和节点补包。名称中的 Publish 不表示推送到镜像仓库；它不发布 Kubernetes 工作负载，也不改镜像架构。


阅读导航：

- [选择交付路径](#选择交付路径)
- [准备与输入核对](#准备与输入核对)
- [主线：分发到 containerd Kubernetes 节点](#主线分发到-containerd-kubernetes-节点)
- [离线现场：只分发已交付 tar](#离线现场只分发已交付-tar)
- [保存可审计的一次性任务 JSON](#保存可审计的一次性任务-json)
- [从交付包到节点读回的交接清单](#从交付包到节点读回的交接清单)
- [失败重试、清理与删除](#失败重试清理与删除)
- [参数组合与依据](#参数组合与依据)

## 选择交付路径

| 场景 | 组合 |
| --- | --- |
| 联网端准备离线包 | download + pack + 独立 output-dir |
| 本地已存在镜像，直接送到节点 | pack + distribute + 明确 local/remote-runtime |
| 离线现场已有 tar | distribute + tar |
| Docker 打包，containerd 节点加载 | local-runtime docker + remote-runtime nerdctl + namespace k8s.io |
| 限定回收镜像 | delete；远程另加 delete-hosts，单独工单执行 |

## 准备与输入核对

源码使用标准库；推荐已验证的 Python 3.12 环境或交付的冻结程序。执行端需要所选 docker/nerdctl、SSH/SCP；目标端需要所选运行时及加载权限。镜像清单须来自发布交付清单，使用完整 registry/repository:tag 或 digest；确认镜像有目标 CPU 架构。普通 save/load 只搬本地可用内容，不能据此声称一个 tar 包含所有架构。

SSH 使用专用密钥，私钥 `0600`，目标 host key 先通过受信任途径登记。执行账户需有远程运行时权限；`--ssh-user` 不自动获得 sudo。保留主机密钥检查，`--disable-ssh-host-check` 只用于已评估的受控例外。

示例镜像 `registry.example.internal/team/orders:1.4.2` 必须替换为真实交付身份，`worker-01.example.internal` 为目标节点。归档目录属于执行端，空间需容纳未压缩镜像层和归档：

```bash
umask 077
mkdir -p /srv/image-packages/orders-1.4.2
KubePublishCli --local-runtime docker \
  --download registry.example.internal/team/orders:1.4.2 \
  --pack registry.example.internal/team/orders:1.4.2 \
  --output-dir /srv/image-packages/orders-1.4.2
```

仓库认证通过执行端运行时原生登录流程预先完成，不把口令写在 JSON。等待下载与打包均成功、退出 0，再记录输出 tar 的实际路径和 `sha256sum`。本工具没有 dry-run；执行前审阅完整命令/JSON，不用空开关模拟预检。

## 主线：分发到 containerd Kubernetes 节点

已有本地 Docker 镜像时可以一次打包并分发：

```bash
KubePublishCli --local-runtime docker --remote-runtime nerdctl \
  --namespace k8s.io \
  --pack registry.example.internal/team/orders:1.4.2 \
  --distribute worker-01.example.internal worker-02.example.internal \
  --output-dir /srv/image-packages/orders-1.4.2 \
  --ssh-user deploy --ssh-key /home/deploy/.ssh/id_ed25519
```

目标账户必须能直接执行 nerdctl 并访问相应 containerd socket。`k8s.io` 是 containerd 命名空间，不是 Kubernetes 业务 namespace；装到错误命名空间可能出现“镜像已加载但 kubelet 仍拉取失败”。Docker 模式不使用 containerd namespace。

完成时核对“分发完成：成功主机数/总数”、所有远端 load 结果和退出 0。再在各目标用对应 runtime 检查镜像 tag/digest/架构，最后由应用部署流程验证实际 Pod 使用的镜像和业务探针。传输成功不等于 load 成功，load 成功也不等于应用发布成功。

## 离线现场：只分发已交付 tar

先在离线执行端核对归档 SHA256 与交付清单，明确指定文件：

```bash
KubePublishCli --remote-runtime nerdctl --namespace k8s.io \
  --distribute worker-01.example.internal:2222 worker-02.example.internal:2222 \
  --tar /srv/image-packages/orders-1.4.2/images-reviewed.tar \
  --ssh-user deploy --ssh-key /home/deploy/.ssh/id_ed25519
```

`images-reviewed.tar` 是交付后登记的实际文件名；把命令改成打包日志里的文件。不要依靠输出目录自动挑包，以免误用历史文件。目标语法为 `host[:port]`；可用 `'worker-{01..03}.example.internal'` 或 IPv4 末段区间，但大批量执行前先核对展开范围；显式 host:port 优先于默认 `--ssh-port 22`。

- 一批主机统一使用 2222 时，也可把列表写成无端口主机名，再加 `--ssh-port 2222`；个别主机的显式 host:port 仍优先。
- 临时隔离主机尚未加入受信 known_hosts、且已有独立身份核验时，才在该次分发命令加 `--disable-ssh-host-check`。它关闭严格主机检查，不能用来跳过生产主机密钥变化的调查；常规分发保持默认。
- 对独享的临时打包目录，已另存恢复包且允许工具按其规则回收归档时，可给成功的 pack/distribute 组合增加 `--cleanup`；本节显式 tar 交付不靠它清理客户归档。

## 保存可审计的一次性任务 JSON

将下面保存为执行端 `orders-publish.json`，仅放本次操作集合：

```json
{
  "pack": ["registry.example.internal/team/orders:1.4.2"],
  "distribute": ["worker-01.example.internal:2222", "worker-02.example.internal:2222"]
}
```

```bash
KubePublishCli --config orders-publish.json \
  --local-runtime docker --remote-runtime nerdctl --namespace k8s.io \
  --output-dir /srv/image-packages/orders-1.4.2 \
  --ssh-user deploy --ssh-key /home/deploy/.ssh/id_ed25519
```

JSON 只读取 `download/pack/distribute/delete`，其它配置放 CLI。非空 CLI 列表覆盖 JSON 同名列表；空 `--pack` 等开关可复用 JSON 列表，**不取消 JSON 中的其它操作**。为了只打包，使用只含 pack 的文件，不在多操作配置后加空开关猜测范围。

## 从交付包到节点读回的交接清单

`--config orders-publish.json` 是客户准备的**操作输入**，`--tar` 也是输入归档；`--output-dir` 是打包结果目录。三者不能互换。前节 JSON 只有操作列表，不把 SSH 凭据、namespace 或运行时放进它等待工具读取；这些仍通过完整 CLI 指定。

联网端完成打包后，从日志登记单个实际 tar 文件名，将它连同摘要交付。例如已登记文件确为 `images-reviewed.tar` 时，在包所在目录执行：

```bash
cd /srv/image-packages/orders-1.4.2
sha256sum images-reviewed.tar > images-reviewed.tar.sha256
```

将两份文件经批准通道传到离线运维机的同一目录后，先在该目录运行 `sha256sum -c images-reviewed.tar.sha256`，必须为 OK 且退出 0，再执行前面的 `--distribute ... --tar ...`。这里的文件名是交付登记值；工具自动包名不固定叫 images-reviewed.tar，不要创建空 tar 来满足命令。

目标加载后，在**每台目标节点**以具备运行时权限的账号核对。containerd 节点使用：

```bash
nerdctl --namespace k8s.io images --digests
nerdctl --namespace k8s.io image inspect registry.example.internal/team/orders:1.4.2
```

Docker 目标改用 `docker image inspect registry.example.internal/team/orders:1.4.2`。核对仓库/tag、镜像 ID、可用 RepoDigests、OS/Architecture 与打包端登记值一致。某些 save/load 路径不保留 RepoDigests，不能把归档 SHA256、镜像 ID 和 manifest digest 当成同一个值；归档摘要保证文件传输一致，镜像身份与架构另行核对。

工单按主机记录“SSH 到达 / load 成功 / 镜像身份正确 / 应用验证”四项。某主机失败只重试那台；镜像存在但 Pod 拉取失败时先查 namespace、镜像名称、拉取策略和节点架构。节点加载不涉及修改 Deployment，应用上线/回退继续走原发布流程。

## 失败重试、清理与删除

分发不是事务，首个失败可能留下已经加载成功的节点。非零退出或 SSH 中断先保存失败节点、远程输出与 tar 摘要，逐节点查已加载身份；修复空间/权限/连接后仅向未完成节点重发相同可信归档。不要为回滚分发先删除所有节点的镜像；应用回退通过原发布版本执行，镜像清理另行安排。

`--cleanup` 仅在所有操作成功后清理符合工具规则的旧自动生成 `images_batch_*.tar`，不等于删除全部文件，也不清理由 `--tar` 明确提供的包。若本轮包是恢复材料，先独立归档再决定是否开启；共享输出目录不适合用作自动清理范围。

应用已退役且确认镜像没有被容器使用后，才单独删除指定版本：

```bash
KubePublishCli --remote-runtime nerdctl --namespace k8s.io \
  --delete registry.example.internal/team/orders:1.4.2 \
  --delete-hosts worker-01.example.internal worker-02.example.internal \
  --ssh-user deploy --ssh-key /home/deploy/.ssh/id_ed25519
```

不指定 delete-hosts 时删除本地所选运行时的镜像。delete 不能与 download/pack/distribute 混合。删除前保留可重新加载的归档或仓库来源；删除失败查占用与权限，不把强制删除当作发布回退。

只回收联网打包机的本地镜像时使用 `KubePublishCli --local-runtime docker --delete registry.example.internal/team/orders:1.4.2`，此时不带 delete-hosts。现场选择组合前执行 `KubePublishCli --help`（`-h` 同义），帮助不进行拉取或删除。

## 参数组合与依据

| 参数组 | 默认与约束 |
| --- | --- |
| `--download`、`--pack`、`--distribute`、`--delete` | 多值空格分隔；选择本次实际操作，delete 独立 |
| `--local-runtime`、`--remote-runtime` | 均默认 docker；只接受 docker/nerdctl |
| `--namespace` | 默认 k8s.io，作用于 nerdctl |
| `--config`、`--output-dir`、`--tar` | 输出默认 ./packed_images；tar 必须与分发组合；生产给唯一目录和明确包 |
| `--ssh-user`、`--ssh-port`、`--ssh-key` | 默认 root、22、~/.ssh/id_rsa；示例改为专用账户/密钥 |
| `--delete-hosts`、`--cleanup`、`--disable-ssh-host-check` | 分别是远端删除范围、归档回收、主机身份校验例外；不默认启用 |
| `--help` | 当前程序全部选项和补充组合 |

依据 [Docker save](https://docs.docker.com/reference/cli/docker/image/save/)、[load](https://docs.docker.com/reference/cli/docker/image/load/)、[nerdctl 命令参考](https://github.com/containerd/nerdctl/blob/v2.1.2/docs/command-reference.md)。现场运行时版本/架构以交付组合为准，文档不新增跨架构转换能力。[维护入口](../../README.md#维护与新增工具入口)登记回归和扩展要求。
