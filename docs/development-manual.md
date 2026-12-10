# 3、开发手册

本文档面向希望在社区或企业内部二次开发 kubeauto 的贡献者：说明**六仓如何并列开发**、如何本地跑通 `kubecli`、如何改版本/加组件、如何写测试与同步到控制节点。读完应能从零拉起开发环境并提交可验证的改动。

配套文档：

- [操作手册](./operations-manual.md)
- [技术白皮书总册](./technical-whitepaper.md)（分章见 [`whitepaper/`](./whitepaper/)，含证书/监控/CNI 等原理级说明）
- [技术栈导航与文档覆盖矩阵](./technology-stack-index.md)（集中入口、官方来源与章节质量门槛）
- 仓库入口：[README.md](../README.md)
- [中间件企业文档](./middleware/README.md)：Percona PXC、Apache Kafka、Redis、Prometheus、EFK/Loki 的独立接入、专项测试与客户文档入口
- [存储分路](./storage/README.md)：Ceph Tentacle 九个官方模块的独立知识文档入口；不继承 middleware 的文档或测试契约

> 开发前建议至少读完白皮书第 6（PKI）、8（CRI）、13（制品）、14（kubecli）章，避免改配置时破坏信任链或版本契约。

---

## 3.1、开发流程概览

```mermaid
flowchart LR
  YOU[开发者] --> CODE[改 kubeauto 逻辑<br/>或改某 Dockerfile 仓]
  CODE --> UNIT[跑单测]
  UNIT --> SYNC[sync 到控制节点]
  SYNC --> LAB[实验室装集群验证]
  LAB --> PR[提 PR / 发版]
```

关键约束：

1. **逻辑在 kubeauto，制品在五个 dockerfile 仓**；改镜像标签必须两边一起改。
2. **版本真相源是 `common/constants.py`**；六仓同步测试会对照 sibling 仓。
3. **集群现场数据在 `clusters/`、二进制在 `*-bin/`**，同步脚本会刻意排除它们。

---

## 3.2、推荐目录布局

将六个仓库放在同一父目录。同步测试从 `kubeauto` 的父目录发现 sibling
仓，不依赖固定绝对路径；当前开发机目录为 `/home/brinnatt/projects`：

```text
/home/brinnatt/projects/
├── kubeauto/                          # 本仓：CLI + Ansible
├── kubeauto-dockerfile/               # 产品镜像打包
├── kubeauto-k8s-bin-dockerfile/       # k8s 二进制包
├── kubeauto-ext-bin-dockerfile/       # 扩展二进制包
├── kubeauto-ext-bin-sp1-dockerfile/   # nginx/chrony/keepalived 源码包
└── kubeauto-ext-images-dockerfile/    # brinnatt/* 组件镜像
```

克隆示例（将组织/地址换成实际远程）：

```bash
mkdir -p ~/src/kubeauto-family && cd ~/src/kubeauto-family
git clone <url>/kubeauto.git
git clone <url>/kubeauto-dockerfile.git
git clone <url>/kubeauto-k8s-bin-dockerfile.git
git clone <url>/kubeauto-ext-bin-dockerfile.git
git clone <url>/kubeauto-ext-bin-sp1-dockerfile.git
git clone <url>/kubeauto-ext-images-dockerfile.git
```

若 sibling 仓不在旁边，`test_six_repo_version_sync` 会 skip，本地仍可跑其余单测，但**发版前务必六仓齐全跑一遍**。

---

## 3.3、kubeauto 仓库地图

```text
kubeauto/
├── kubecli.py                 # CLI 入口
├── runtime_hook.py            # 运行时钩子（打包相关）
├── controller/cluster/cli.py  # 子命令定义与分发
├── service/cluster/           # manager / downloader / registry / docker
├── common/                    # constants、mirrors、os、utils、ansible_python
├── model/                     # 预留模型
├── conf/config.yml            # 默认集群配置模板（含 Node Allocatable 等）
├── playbooks/                 # 01–07、10–11、90–99
├── roles/                     # prepare/etcd/runtime/master/node/cni/addon/…
├── requirements-control.txt   # 控制节点 Python 依赖
├── tests/
│   ├── unit/                  # 单元测试
│   ├── helpers/               # sync、验收脚本
│   ├── enterprise-test-matrix.yaml
│   └── run_unit_tests.sh
├── tools/                     # 周边运维小工具（非核心安装路径）
├── images/                    # 文档用架构图
└── docs/                      # 本手册所在目录
```

```mermaid
flowchart TB
  subgraph change_logic["改安装逻辑"]
    R[roles/xxx] --> P[playbooks]
    P --> C[controller 若需新子命令]
  end
  subgraph change_ver["改版本"]
    K[common/constants.py] --> T[templates / config.yml 占位符]
    K --> IMG[ext-images CI tag]
    K --> BIN[ext-bin / k8s-bin Dockerfile ENV]
  end
  subgraph change_dl["改下载集合"]
    CI[component_images] --> DL[downloader / CLI -E]
  end
```

---

## 3.4、开发环境准备

### 3.4.1、控制节点（推荐）

与交付一致的控制节点具备：

- Linux（Rocky / Ubuntu 等），Docker 可用
- Python **3.12**（优先；脚本会 `python3.12 || python3`）
- 能 SSH 到目标集群节点
- 磁盘足够存放镜像与二进制包

### 3.4.2、本机开发机

```bash
cd /path/to/kubeauto
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements-control.txt
# 若需跑全量单测，再装 unittest 已内置；无需额外测试框架
export PYTHONPATH=/path/to/kubeauto
python kubecli.py version
```

### 3.4.3、包装系统级 kubecli（可选）

```bash
sudo tee /usr/local/bin/kubecli >/dev/null <<'EOF'
#!/bin/bash
cd /usr/local/kubeauto
export PYTHONPATH=/usr/local/kubeauto
PY="$(command -v python3.12 || command -v python3)"
exec "$PY" /usr/local/kubeauto/kubecli.py "$@"
EOF
sudo chmod +x /usr/local/bin/kubecli
```

源码同步到已有控制节点时，直接使用：

```bash
bash tests/helpers/sync-kubeauto.sh ubuntu@192.168.x.x '<password>'
```

该脚本会 rsync 源码（排除 `.git`、`clusters/`、`*-bin/`、`down/` 等），安装/校验 `requirements-control.txt`，并刷新 `/usr/local/bin/kubecli` 包装脚本。

---

## 3.5、本地日常开发循环

### 3.5.1、改角色或 playbook

1. 在 `roles/<name>/` 改 tasks/templates/defaults。
2. 确认变量来自 `conf/config.yml` 或集群副本 `clusters/<c>/config.yml`，命名风格与现有大写变量一致。
3. 若新增 playbook 步骤，同步改 `controller/cluster/cli.py` 里 `setup` 的 step 帮助文案，并接到 `service/cluster/manager.py` 的步骤映射。
4. 单测能覆盖的逻辑尽量抽到 `common/` 或纯函数再测；纯 YAML 变更用实验室验证。

### 3.5.2、改 CLI

- 子命令注册：`controller/cluster/cli.py` 的 `_setup_*_command` / `_handle_*`。
- 业务实现放 `service/`，避免 CLI 文件膨胀。
- 补全逻辑依赖 argparse 定义，改选项后跑 `tests/unit/test_cli_completion.py`。

### 3.5.3、改默认配置

- 全局默认：`conf/config.yml`。
- 已创建的集群不会自动继承，需手动合并到 `clusters/<name>/config.yml`，或重建 `kubecli new`。
- Node Allocatable、CRI、CNI 相关项改动后，更新操作手册对应小节与单测期望值。

---

## 3.6、版本钉扎：如何正确升级一个组件

### 3.6.1、流程

```mermaid
sequenceDiagram
  participant Dev as 开发者
  participant Const as constants.py
  participant Img as ext-images
  participant Bin as k8s-bin / ext-bin
  participant Test as unit tests
  participant Lab as 实验室

  Dev->>Const: 改 v_xxx
  Dev->>Img: 改对应 Dockerfile 与 CI tag
  Dev->>Bin: 若涉及二进制包则改 ENV/COPY
  Dev->>Test: bash tests/run_unit_tests.sh
  Test-->>Dev: 六仓同步通过
  Dev->>Lab: download + setup 验证
```

### 3.6.2、检查清单

以升级 Calico 为例：

1. `common/constants.py`：`v_calico`（及依赖的镜像列表）。
2. `kubeauto-ext-images-dockerfile`：`calico-node` / `calico-cni` / `calico-kube-controllers` 的 Dockerfile 与 `catalog.json` 中的镜像 tag；发布入口及 runner 切换以该仓 `README.md` 为准。
3. `kubeauto-ext-bin-dockerfile`：若 `CALICOCTL_VER` 需对齐，一并修改。
4. 角色模板中勿写死旧 tag；用库存占位或常量渲染。
5. 跑：

```bash
cd /path/to/kubeauto
bash tests/run_unit_tests.sh
```

6. 控制节点：`kubecli download -E` 相关组件后，在干净节点上装网验证。

### 3.6.3、禁止事项

- 只改角色 YAML 里的镜像字符串、不改 `constants.py`。
- 只推 Docker Hub、不推 talkedu（或相反）导致拉取顺序失败。
- 在 systemd 模式下把 `kubeReservedCgroup` 写成 `/podruntime.slice`（会变成 `.slice.slice`）。

---

## 3.7、新增可选插件（addon）

日志平台的完整接入契约、互斥路线和 44 项专项矩阵见[EFK/Loki 开发手册](./middleware/efk/development-manual.md)。

最小闭环：

1. **镜像**：先盘点生产、升级、回滚、备份、压测和测试基础设施镜像；在 `kubeauto-ext-images-dockerfile` 对应功能目录增加（或复用）镜像，CI matrix 增加双推 tag。
2. **常量**：`KubeConstant` 增加版本字段；`component_images["mycomp"] = ["brinnatt/..."]`。
3. **角色**：`roles/cluster-addon/tasks/mycomp.yml` + templates；在 `tasks/main.yml` 按开关 `include_tasks`。
4. **配置**：`conf/config.yml` 增加 `mycomp_install: false` 等开关与必要变量。
5. **下载**：确认 `kubecli download -E mycomp` 能解析到 `component_images`。
6. **测试**：至少增加契约测试（镜像名 `brinnatt/`、版本与 CI 一致）；有条件补企业矩阵条目。
7. **文档**：操作手册插件表 + 白皮书插件节各补一行。

```mermaid
flowchart TD
  A[ext-images 构建 brinnatt/mycomp] --> B[constants + component_images]
  B --> C[cluster-addon task]
  C --> D[config.yml 开关]
  D --> E[单测 + 实验室 download/setup]
  E --> F[文档]
```

---

## 3.8、五个 Dockerfile 仓怎么改

### 3.8.1、kubeauto-dockerfile

- 从 GitHub release tag 拉源码，`python3 build.py` 打包进镜像。
- 构建环境 Rocky 8 + Python 3.12，保证 glibc 兼容 RHEL/Rocky 8+。
- 发版时：`KUBEAUTO_VER` 与 `v_kubeauto` 一致。

### 3.8.2、kubeauto-k8s-bin-dockerfile

- 产出控制面/节点二进制；tag 通常等于 `v_k8s_bin`（如 `v1.33.6`）。
- 升级 K8s 小版本：改下载脚本/ARG，重建并 dual-push，再改 kubeauto constants。

### 3.8.3、kubeauto-ext-bin-dockerfile

- 聚合 etcd、containerd、runc、CNI、helm、crictl、**nerdctl**（minimal）、calicoctl、cfssl，并 `COPY` sp1 产物。
- `EXT_BIN_VER` 必须等于 `v_extra_bin`；`NERDCTL_VER` 必须等于 `v_nerdctl`；嵌入的 `kubeauto-ext-bin-sp1:<tag>` 必须等于 `v_extra_bin_sp1`。
- **禁止**打包 `nerdctl-full`（会与本仓 containerd/runc/CNI 钉扎冲突）。

### 3.8.4、kubeauto-ext-bin-sp1-dockerfile

- 源码编译 nginx（stream）、chrony、keepalived。
- 仅在需要改 LB/校时组件版本时动此仓，然后 bump sp1 与 ext-bin。

### 3.8.5、kubeauto-ext-images-dockerfile

- 根目录仅按 `platform/`、`middleware/`、`tooling/` 分域，每个叶目录一个镜像；不得继续平铺组件目录。
- 中间件主镜像位于 `middleware/<component>/`，该功能专属的升级、回滚、性能和测试基础设施镜像位于同目录的 `test-support/` 或 `test-storage/`。
- 新功能应先完成所需镜像的官方版本锁定和双推，再进行现场回归；临时公共代理不能替代固定物料仓。
- CI matrix 的 `tag:` 是同步测试的对照源，`python3 scripts/validate_catalog.py` 必须证明 Dockerfile 与矩阵一一对应。
- 所有对外标签使用 `brinnatt/<name>:<tag>`；CI 同时推送到 `hub.talkedu.cn/kubeauto/<name>:<tag>`。

---

## 六仓发布与 runner 切换

本节面向六仓维护者：先理解一次发布如何固定输入，再按各仓 README 发起请求。
默认使用 GitHub 官方 runner；自建 runner 是官方计算配额不足时的备用执行环境。
两条入口共用本仓发布脚本和版本清单，每条均可独立完成全部 job，不调用另一条 workflow。
切换 runner 不改变产品版本、镜像范围或验收要求。

### 先认清源码、请求和制品

Git 分支承载某个 Kubernetes 基线的维护源码；产品 release tag 标识已冻结的产品修订，
例如 `v0.1.12`，与 Kubernetes 分支 `v1.36.6` 含义不同。
发布请求 tag 标识一次操作，固定执行脚本的提交与明确名单；镜像 tag 则标识实际交付物。
请求 tag 可以增加，已有产品和镜像 tag 不覆盖、不移动。

| 仓库 | 请求入口与产物 | 发布器和本仓操作说明 |
| --- | --- | --- |
| kubeauto | `vX.Y.Z`；编排修订 `vX.Y.Z+build.N` 仍绑定原产品 tag 的精确源码；交付双架构 kubecli 的八项资产 | `.github/scripts/release_assets.py`；下文的产品二进制说明 |
| kubeauto-dockerfile | `artifacts-*` / `verify-artifacts-*`；产品镜像 tag 与清单中产品 tag、源码 SHA 对应，三端交付 | [README](../../kubeauto-dockerfile/README.md#通用按需发布) |
| kubeauto-k8s-bin-dockerfile | 同上；同版本六项 Kubernetes 二进制，双端交付 | [README](../../kubeauto-k8s-bin-dockerfile/README.md#通用按需发布) |
| kubeauto-ext-bin-dockerfile | 同上；`/extra` 扩展二进制，消费清单固定的 sp1，双端交付 | [README](../../kubeauto-ext-bin-dockerfile/README.md#通用按需发布) |
| kubeauto-ext-bin-sp1-dockerfile | 同上；nginx、chrony、keepalived 的 `/ext-bin`，双端交付 | [README](../../kubeauto-ext-bin-sp1-dockerfile/README.md#通用按需发布) |
| kubeauto-ext-images-dockerfile | `images-*`；catalog 中明确的外部镜像，双端交付 | [README](../../kubeauto-ext-images-dockerfile/README.md#2-a-方案github-actions) |

五个镜像仓的 `selected/changed/full` 都先选择候选，再按当前 manifest 决定复用、补推或构建。
`full` 不等于强制重编，但整仓范围仍需明确授权；`verify/readback` 只读，失败也不会转成发布。
主仓发布的是二进制 Release，不套用镜像仓的五种模式；其只读核验使用
`verify-product-vX.Y.Z-操作编号`，不会进入 Release 写入路径。
四个制品镜像仓的请求 `selected` 为 JSON 字符串数组；ext-images 为逗号分隔字符串，
应直接采用所属 README 的完整实例，不能在仓库之间照抄请求格式。

一次镜像请求经过“合同检查 → 登录前准入并列名单 → 读取各端身份并冻结计划 → 执行 → 回读”。
多个 job 之间使用输出或 Registry 暂存制品交接，正式二进制使用 Release 草稿交接。
Actions Artifact 仅保存短期诊断副本；自建 runner 也共享账号的 Artifact 存储额度，
所以换 runner 只解决计算资源问题，不会清空存储或使 Artifact 免费。

### 默认布局与执行环境

| 状态 | 官方文件 | 自建文件 | 会执行的路径 |
| --- | --- | --- | --- |
| 默认 | `.github/workflows/official-build.yml` | `.github/workflows/build.yml.self` | 官方 |
| 官方配额不足 | `.github/workflows/build.yml.official` | `.github/workflows/self-build.yml` | 自建 |

GitHub 只执行 `.github/workflows/` 下的 `.yml` 或 `.yaml` 文件，因此停用文件不触发。
生效配置和备用模板使用相同 tag 过滤及互斥组，仍必须只启用一条，避免同一请求重复执行。
普通分支 push 和合并不触发，没有定时或手动 dispatch 旁路；删除 tag 不发布。
正在运行的任务使用其原 tag 冻结的 workflow，后续改名不会把任务转移到另一台机器。

主仓官方构建使用 `ubuntu-24.04` 与 `ubuntu-24.04-arm` 原生 CPU，
编译置于固定摘要的 Rocky Linux 8.10 容器内，保持 glibc 2.28 构建边界。
自建路径使用本仓 `self-hosted / Linux / X64` 与 `ARM64` runner，
需要 Python 3.12 及不高于 glibc 2.28 的构建环境；prepare 和最终发布也在自建机器运行。
PyInstaller 不打包 glibc，因此不能直接用新版 Ubuntu 的系统 glibc 编译后声称兼容 Rocky 8。

四个制品镜像仓自建需要本仓可调度的 `self-hosted / Linux / X64 / kubeauto-pack` runner，
Python 3.12、Git、Docker 和可运行特权 binfmt/QEMU 的权限。必须在 runner 服务的实际
PATH 中执行 `python3 --version` 并确认是 3.12；只安装了 `python3.12` 不代表
`python3` 已指向它。各仓每次运行使用独立 Docker 登录目录，避免共享主机上的
登录与登出互相影响。官方与自建均用 QEMU 打包双架构。
runner 是仓库级注册；仅在 ext-images 中 online，不能证明其它四仓也可用。
ext-images 的固定 Python、QEMU、源码准备和 `ext-images` 标签前提以其
[Runner 说明](../../kubeauto-ext-images-dockerfile/README.md#6-runner)为准。

五个镜像仓共用一台自建主机时，各自的 runner 服务、工作目录和 Docker 登录目录独立，
Docker daemon 和物理 CPU、内存、磁盘仍然共享。GitHub 的 concurrency 仅在本仓内生效，
同名组不会形成跨仓队列。五仓发布入口配置 `queue: max`，每仓最多保留100个等待请求，
按开始等待该并发组的顺序处理，并不保证 tag 推送顺序；超出上限的新请求会被取消。
排队由 GitHub 自动执行，不要求发版人员先观察或等待上一请求；发布完成仍须以每个 run 的
最终状态和制品回读为准。runner 负责领取 job，不负责五仓共享主机的总容量控制。

自建路径在实际编译和 BuildKit 构建前，使用主机相同用户下
`$HOME/.local/share/kubeauto-build-slots/0.lock`、`1.lock` 的内核文件锁，
最多同时准入两个重构建；不同仓竞争空闲槽，不承诺跨仓 FIFO。此控制由发布程序执行，
不依赖客户自觉限制并发。`KUBEAUTO_BUILD_SLOT_DIR` 由 workflow 的 step 设置；
五个 runner 必须使用同一目录，ARM 准备容器将该目录原路径挂载，不能各自另建队列。
等待每 30 秒输出 `BUILD_SLOT_WAIT`，最多等待两小时；取得和释放分别输出
`BUILD_SLOT_ACQUIRED`、`BUILD_SLOT_RELEASED`。失败、取消和进程退出会释放文件锁，
锁文件存在不表示锁仍被持有，不要删除锁文件来“解锁”，否则会破坏互斥。
只读核验、完整制品复用和单端补推不占重构建槽；它们仍受本仓任务调度约束。

该自建配置按 16 vCPU、32 GiB 内存及至少 300 GB 可用构建盘规划；
每个独立 BuildKit builder 限制为 7 CPU、12 GiB，ARM 源码准备容器采用相同上限，
为宿主机及并行回读保留余量。容量不足先停止接收新构建，保存当前 run 和日志，
不要通过移除限额或清空共享缓存绕过失败。任务结束由各自 action 回收自己的 builder；
禁止共享主机全局 `docker system prune`。若主机失电或强杀，先核对旧 run、容器及
builder 已结束，再提交恢复请求；内核锁释放本身不能证明远端构建已回收。
官方路径不设置槽目录，不依赖此主机；产品版本、制品范围及官方优先规则保持一致。

### 自动排队、容量边界与验收口径

两个控制层都自动执行；下面按实际状态定位等待、运行和恢复出口。

| 读到的状态 | 实际含义 | 正常动作或停止条件 |
| --- | --- | --- |
| GitHub `pending` / `queued` | 平台尚未放行或 runner 尚未领取；还没有本地构建 | 无需重复提交；核对请求 tag、SHA 和 runner 在线状态 |
| `BUILD_SLOT_WAIT` | job 已领取，但两个重构建槽被占用 | 每 30 秒心跳；最多等两小时，超时明确失败，不抢占其它任务 |
| `BUILD_SLOT_ACQUIRED` | 本进程取得槽，开始其拥有的重构建 | 看编译/下载/推送进展；成功仍须等待最终回读 |
| run `success` 且内容/摘要验证通过 | 本次冻结范围完成 | 按本仓 README 保存 run、精确名单、双架构摘要和内容证据 |
| run `cancelled` / `failure` | 请求没有完整交付，即使已存在部分镜像层 | 保存失败身份；重新读取两端，复用已完成制品，只补缺失端或未完成项 |

当前验收主机为 16 vCPU、约 31.14 GiB 实际可见内存、约 493 GiB 系统盘。
五仓压力样本为完整产品镜像、Kubernetes 六项二进制包、单组件 Helm 包、单组件 chrony
源码编译包和 busybox 载体，各三个请求；它验证这些配方及请求峰值，不等于全目录冷构建。
客户端回读须从每个发布端按架构摘要实际拉取，检查文件、ELF 架构和版本，产品包还须在
Rocky 8 / glibc 2.28 环境执行入口。manifest 一致或 Actions 页面绿色不能代替这些检查。

已完成样本的持槽时间可帮助估算变更窗口。下表仅包含这些固定配方的实际编译/构建与
推送，不含 GitHub 同仓排队、槽外等待、前置合同及最终回读；网络、依赖下载和源码规模
都会改变耗时。完整产品镜像采用 QEMU、Rocky 8 和全部工具打包，不能按 busybox 的速度估算。

| 样本 | 已观测持槽时间 | 使用时的判断 |
| --- | --- | --- |
| 完整 kubeauto 产品镜像 | 约 31.3–32.8 分钟（三个完成样本） | 同仓三个不同新版本会串行，安排窗口时累计构建时间和等待，不将两个槽当成同仓并行 |
| Kubernetes 六项二进制包 | 约 3.9–4.2 分钟 | 官方下载、校验与双架构发布；依赖网络速度 |
| ext-bin 单组件 Helm 包 | 约 1.3–1.5 分钟 | 包组合仍验证保留内容；不是全组件冷构建时间 |
| sp1 单组件 chrony 源码包 | 约 8.4–9.3 分钟 | 两架构真实编译；不是 nginx/keepalived 全组件估算 |
| busybox 载体 | 约 10–11 秒 | 此持槽阶段仅构建，跨仓排队和双端复制另计 |

这些请求的实际槽外等待样本最高约 734 秒；同仓队列等待可更长。超过两小时槽等待会
失败，GitHub 平台队列和 job 时限另受 workflow 与平台限制；不能靠无限重跑满足交付窗口。
客户签收前按实际配方规模、峰值提交数量和网络，确认可接受的等待窗口；本表不签署时延 SLA。

容量样本另以两个离线 ARM64 容器实际编译、写内存、写文件并逐字节复核，测试入口和
拒绝/清理条件见 [共享主机容量测试](../../kubeauto-ext-images-dockerfile/tests/README.md#共享自建主机容量验收)。
先取得同一组两个构建槽再施压，禁止额外压力任务绕过准入叠加。内存指标使用
`MemTotal−MemAvailable`，包含宿主全部消费者；Docker CPU 100% 表示一个逻辑 CPU。
最终独占双槽容量样本中，两个 worker 各完成至少 300 秒编译负载，加文件与内存复核
总计约 334/334 秒；71 个编译重叠窗口样本的 Docker CPU 合计峰值约 14.95 核，宿主已用
内存峰值约 22.70 GiB、最低可用内存约 8.44 GiB，最低剩余盘约 435.01 GiB。
两个容器退出码均为 0、无 OOM，内存逐页和文件 SHA256 复核通过。该窗口仍允许槽外的
只读回验，CPU 峰值统计包括这些容器；两个压力容器的限额合计仍为 14 核，不能把
采样瞬时峰值解释为持续 CPU 利用率。
这些实测建立已验证负载边界，不构成所有配方的速度、长稳或客户 SLA 保证。
精确输入、请求、耗时、资源样本、失败与恢复边界见
[共享 runner 验收证据](../upgrade/v1.36.6/evidence/shared-runner-ga.json)。

首次实施者按前述文件表选择默认官方入口，配额不足才切换自建，并使用本仓精确请求
发布；熟练运维从 run 找到 tag/SHA、计划和槽心跳即可定位等待层。容量不足或磁盘告警
时停止提交新请求；已有任务由平台保留。若需取消，在 GitHub 取消具体 run，不删除锁文件。
主机异常恢复后，先确认旧 run、对应进程、专属容器和 builder 已停止，再核验两端摘要，
用新的请求或原 SHA 的合规失败重跑恢复。成功制品保持原摘要，不删除正式 tag 重新构建。
源码修复必须使用新 SHA、新请求；重跑旧 run 仍使用旧代码。限定清理完成后再恢复接收请求。

镜像仓登录凭据都配置在本仓 **Settings → Secrets and variables → Actions**，
沿用本仓 README 的 Secret 名称；不用另一仓的登录态，也不把密码写入 workflow。
产品镜像仓额外保留 GHCR，使用该仓 `GITHUB_TOKEN` 的 packages 写权限。
主仓 Release 使用 contents 写权限；产品源码身份和 tag 必须在首次写入前核实。

### 配额不足时切换，恢复后切回

操作位置为需要切换的仓库根目录，权限为该分支维护和显式 tag 发布权限。
先等待该仓所有发布请求结束，在 GitHub **Settings → Actions → Runners** 确认备用
runner online 且标签与本仓配置匹配，并核对磁盘、网络和 registry Secrets。
不在一条请求运行中再提交相同镜像的另一条请求。

确认工作树干净并位于已授权的目标分支后，整体提交以下两个改名：

```bash
git status --short
git branch --show-current
git mv .github/workflows/official-build.yml .github/workflows/build.yml.official
git mv .github/workflows/build.yml.self .github/workflows/self-build.yml
git diff --cached --stat
```

此时应只存在 `self-build.yml` 一份生效文件。检查差异和本仓合同，通过后提交并以明确
分支 refspec 推送；分支推送本身不会执行。先按该仓 README 用**已有制品的限定名单**
创建新的只读核验请求，确认其 job 实际落在自建 runner，且双端或三端双架构回读成功，
再提交已经审查的增量发布请求。核验失败时停在当前阶段，不回落为全量发布。

官方配额恢复后，在同一目标分支执行相反改名：

```bash
git mv .github/workflows/self-build.yml .github/workflows/build.yml.self
git mv .github/workflows/build.yml.official .github/workflows/official-build.yml
git diff --cached --stat
```

再次确认只有 `official-build.yml` 生效，执行合同后提交推送并做限定只读核验。
主仓使用独立前缀 `verify-product-vX.Y.Z-操作编号` 做二进制核验：绑定已有产品
tag，在两架构重新构建并验证 CLI，再回读已公开的八项资产，全程不创建、上传或公开
Release。示例 `verify-product-v0.1.12-runner-check-20261209` 必须绑定已审查的编排提交，
只核验 `v0.1.12` 的原源码；它不发布镜像，也不覆盖旧二进制。
切换失败可按相反改名恢复入口；不删除已经发布的制品，也不移动已有请求 tag。

### 判断结果和处理失败

主仓先固定产品 tag 对应的源码 SHA，再创建或复用未公开草稿。
两架构分别执行 `build.py --kubecli-only`，验证 `version --short`、`version`、
`setup --help`、`upgrade --help`，生成独立二进制、tar.gz 和各自 SHA256，共八项资产。
上传前与最终公开前都校验摘要、ELF 架构和压缩包内唯一文件；既有资产内容不符则拒绝覆盖。
只有两架构全部通过、八项资产回读完整，才将草稿公开。独立 tools 不随此入口构建。

镜像仓以发布器退出码、冻结计划的每项结果和所有目标端的双架构 manifest 为准。
产品镜像还校验归档源码摘要与清单绑定的精确 SHA；`build success` 单独不能证明六仓匹配。
出现认证或网络错误时停止对应动作，保留请求 tag、run URL、源码 SHA、计划、
已完成制品与真实退出状态，按本仓 README 恢复；不能把读取失败认作镜像缺失而重建。

四个制品镜像仓原始 Actions 日志保留 `PUBLICATION_EVIDENCE_BEGIN/END` 包围的计划、
退出状态与源码记录；ext-images 保留自身流式日志和 Registry 暂存身份。
诊断上传提示额度不足时先查看真正发布步骤：若发布器失败，按其首个错误处置；
若只有可选诊断上传失败，不能把它解释为制品发布失败并重复构建。
自建主机断电时恢复该 runner 后判断旧任务终态，成功制品继续复用；不重建 Kubernetes。

发布编排修改只回归受影响的请求、拒绝、交接、执行环境和回读功能；
镜像与产品输入未变的现场 GA 按原证据复用。接收其它分支前仍核对增量适用性，
不把 dev 的新版组件 pin 合入稳定基线。

依据：[GitHub workflow 语法](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax)、
[自建 runner 注册](https://docs.github.com/en/actions/how-tos/manage-runners/self-hosted-runners/add-runners)、
[QEMU action](https://github.com/docker/setup-qemu-action/tree/v3)、
[Buildx action](https://github.com/docker/setup-buildx-action/tree/v3)、
[PyInstaller 6.16.0 的 GNU/Linux 兼容边界](https://pyinstaller.org/en/v6.16.0/usage.html#making-gnu-linux-apps-forward-compatible)。

---

## 3.9、测试指南

### 3.9.1、单元测试

```bash
cd /path/to/kubeauto
bash tests/run_unit_tests.sh
# 或
PYTHONPATH=. python3 -m unittest discover -s tests/unit -v
```

常见用例：

| 文件 | 覆盖点 |
|------|--------|
| `test_six_repo_version_sync.py` | 六仓版本一致 |
| `test_kube_reserved.py` | Node Allocatable 默认与 cgroup 名 |
| `test_brinnatt_image_contract.py` | 镜像命名契约 |
| `test_registry_pull_sources.py` / `test_talkedu_mirror.py` | 拉取顺序 |
| `test_cri_dockerd.py` / `test_docker_daemon.py` | Docker 运行时 |
| `test_cli_completion.py` | 补全 |
| `test_role_image_mapping.py` | 角色镜像映射 |

### 3.9.2、企业回归矩阵

见 `tests/enterprise-test-matrix.yaml`。按场景（aio、多 master、docker 运行时、Prometheus 等）在实验室勾选执行；自动化入口可参考 `tests/run_enterprise_regression.sh`（以仓库当前脚本为准）。

### 3.9.3、Node Allocatable 现场验收

```bash
bash tests/helpers/verify-node-reserved.sh clusters/<cluster>/kubectl.kubeconfig
```

---

## 3.10、实验室验证最小路径

假设控制节点已同步源码，Docker 可用：

```bash
# 1. 下载默认二进制与基础镜像
kubecli download -D

# 2. 新建集群配置并编辑 hosts / config.yml
kubecli new demo
# 编辑 clusters/demo/hosts 、 clusters/demo/config.yml

# 3. 一键安装（或分步 01→07）
kubecli setup demo 90

# 4. 验收
export KUBECONFIG=/usr/local/kubeauto/clusters/demo/kubectl.kubeconfig
kubectl get nodes
kubectl get pods -A
```

可选组件：

```bash
kubecli download -E prometheus
# 打开 clusters/demo/config.yml 中 prom_install，并为生产设置 prom_storage_class
kubecli setup demo 07
```

销毁重来：

```bash
kubecli destroy demo
# 确认节点干净后再 setup
```

更细的运维步骤见[操作手册](./operations-manual.md)。

---

## 3.11、代码风格与约定

1. **中文文档编号风格**：与现有 README/手册一致，使用 `1、` / `1.1、` / `1.1.1、`。
2. **配置变量**：库存与 `config.yml` 多用 `UPPER_SNAKE`；Ansible 角色内遵循现有命名。
3. **镜像**：一律 `brinnatt/<name>:<tag>`；部署拼接私仓前缀，不在角色里写死 Docker Hub。
4. **Python**：控制路径面向 3.12；避免依赖系统自带过旧 python3。
5. **安全**：不要把真实密码、kubeconfig、证书提交进 git；`clusters/` 应保持本地。
6. **最小改动**：修 bug / 加功能时不顺手大重构无关角色。

---

## 3.12、提交与发版建议（社区向）

### 3.12.1、PR 建议结构

- **标题**：说明动机（fix / feat / docs / chore）。
- **正文**：改了哪些仓、版本是否 bump、如何测试。
- **六仓变更**：若跨仓，在 PR 中列出各仓 PR/commit 链接，或使用同一发布说明。

### 3.12.2、发版顺序（推荐）

```mermaid
flowchart TD
  A[固定六仓源码与受影响范围] --> B[核验已有制品并确定可复用集合]
  B --> C[按依赖顺序发布确需变化的外部及二进制镜像]
  C --> D[发布精确源码的产品二进制与必要产品镜像]
  D --> E[核对六仓版本组合及实际制品身份]
  E --> F[完成受影响范围验收并保存发布证据]
```

### 3.12.3、文档同步

任何用户可见行为变化（默认开关、版本、命令）应同时更新：

- `docs/operations-manual.md`（怎么操作）
- `docs/technical-whitepaper.md`（为什么 / 架构）
- 本开发手册（若影响开发流程）
- 根 `README.md`（版本表与入口摘要）

同时更新 [`technology-stack-index.md`](./technology-stack-index.md) 的导航与覆盖状态。技术栈文档不得只增加官网链接或参数表；最低内容包括能力边界、锁定版本、架构/数据流、项目实现、操作与回滚、安全、容量/可观测性、故障树、真实验收和官方源码依据。完整门槛见该索引第 4 节。

---

## 3.13、常见问题（开发向）

**Q：单测报 sibling 缺失？**  
A：把五个 dockerfile 仓放到与 kubeauto 同级；或接受 skip，但发版前补齐。

**Q：改了角色，控制节点没变化？**  
A：是否执行了 `sync-kubeauto.sh`？是否改的是 `clusters/` 里旧副本而非 `conf/` 或 roles？

**Q：download 失败？**  
A：检查 Docker、talkedu/Hub 网络、tag 是否已构建；对照 `constants.py` 与 CI tag。

**Q：Prometheus 安装时 apiserver 内存不足？**  
A：确认未误开 `SYS_RESERVED_ENFORCE=yes` 且预留小于控制面峰值；见操作手册 §1.1.4。

**Q：如何只测 Python 逻辑不装集群？**  
A：`bash tests/run_unit_tests.sh` 即可覆盖契约与常量；安装路径仍需实验室。

---

## 3.14、下一步阅读

1. 先通读[技术白皮书](./technical-whitepaper.md) §2.2–§2.3，建立六仓与流水线图景。  
2. 按[操作手册](./operations-manual.md)在实验室完整装一次 aio。  
3. 选一个小改动（文档或常量注释）走通：改代码 → 单测 → sync → 验证 → PR。

欢迎在此基础上扩展角色与镜像；保持**版本单一真相源**与**brinnatt 镜像契约**，是本项目可维护开源的底线。
`)

---

## 3.15、关键子系统的代码导航（深入）

本章把「要改某能力时从哪几个文件下手」写死，避免在仓库里盲搜。

### 3.15.1、改证书 / PKI

| 目的 | 文件 |
|------|------|
| CA 有效期、profile | `conf/config.yml`（`CA_EXPIRY`/`CERT_EXPIRY`）、`roles/deploy/templates/ca-*.j2` |
| admin/CM/scheduler/proxy kubeconfig | `roles/deploy/tasks/create-*-kubeconfig.yml` |
| apiserver SAN | `roles/kube-master/templates/kubernetes-csr.json.j2`，`MASTER_CERT_HOSTS` |
| kubelet 证 | `roles/kube-node/tasks/create-kubelet-kubeconfig.yml` |
| 轮换流程 | `playbooks/96.update-certs.yml`，`ClusterManager.renew_ca_certs` |
| SA 是否独立密钥 | **当前复用 CA**（`kube-apiserver.service.j2`）；若改为独立 sa.key 需同步改 master 模板与分发列表 |

原理见白皮书 [第 6 章](./whitepaper/06-pki-certificates.md)。

### 3.15.2、改 apiserver / 控制面参数

1. 编辑 `roles/kube-master/templates/kube-*.service.j2`
2. 需要的新变量放入 `conf/config.yml` + 角色 `vars/`
3. 多 master 行为保持 `serial: 1`（`90.setup.yml` / `04.kube-master.yml`），除非你有替代竞态方案并完成 HA 测试
4. 改完后至少：单 master aio + 三 master 实验室各装一次

### 3.15.3、改 CRI

| 运行时 | 入口 |
|--------|------|
| containerd | `roles/containerd/templates/config.toml.j2`、`certs.d/**/hosts.toml.j2` |
| docker | `roles/docker/templates/daemon.json.j2`、`cri-dockerd.service.j2` |
| kubelet 插座 | `roles/kube-node/templates/kubelet.service.j2` |
| pause 版本 | `v_pause` → 占位 `__pause__` → `SANDBOX_IMAGE` |

升级 containerd/runc 往往在 **ext-bin Dockerfile**，不在 kubeauto 常量字段——改完 bump `v_extra_bin` 并跑六仓同步测试。

### 3.15.4、改 CNI

1. `roles/<cni>/` 模板与 tasks  
2. `conf/config.yml` 中该 CNI 段落  
3. `component_images` / ext-images CI tag  
4. `06.network.yml` 条件已按 `CLUSTER_NETWORK` 互斥，新增 CNI 需加 when 分支  
5. 清理逻辑：安装后删除 `10-default.conf`；切换 CNI 的 clean 路径要在 `roles/clean` 验证  

### 3.15.5、改监控栈

1. Chart 文件：`roles/cluster-addon/files/kube-prometheus-stack-*.tgz`  
2. Values：`templates/prometheus/values.yaml.j2`（镜像、NodePort、存储类）  
3. 版本：`v_promchart` + `component_images["prometheus"]` + ext-images CI  
4. etcd 抓取证书任务在 `tasks/prometheus.yml`——改 CA 轮换时确认 Secret 重建  
5. Chart tgz 与 `.prov` 必须校验 SHA256 和签名，镜像必须先完成 TalkEdu/Docker Hub 双推并核对 manifest digest
6. 使用 `bash tests/run_enterprise_regression.sh --prometheus-only` 验证全新安装、幂等、HA/PDB/PVC、Targets/Rules、Grafana、告警触发/恢复、失败恢复、升级回滚、Pod 重建和 PromQL 并发
7. 实验室须按容量规划验证 Node Allocatable，观察 apiserver 是否被监控栈资源峰值挤压

Prometheus 扩展遵循与 Kafka/PXC 相同的可选组件契约：`prom_thanos_install`、`prom_adapter_install`、`prom_blackbox_install` 默认 `"no"`，且依赖 `prom_install: "yes"`。安装入口由 `roles/cluster-addon/tasks/prometheus-optional.yml` 统一收敛，固定 Chart/镜像先通过制品门禁；卸载使用显式 `prom_optional_uninstall: "yes"`，不自动删除 PVC。三份客户文档必须同步描述开关、原理、使用路径和回滚边界。

### 3.15.6、改下载与私仓

| 类 | 文件 |
|----|------|
| CLI 开关 | `controller/cluster/cli.py` `_setup_download_command` |
| 编排 | `service/cluster/downloader.py` |
| 拉取顺序 | `service/cluster/registry.py` `_ensure_image_local` / `_talkedu_mirror` |
| 组件清单 | `KubeConstant.component_images` |

新增 `-E` 组件：先保证 ext-images 能构建出 `brinnatt/name:tag`，再写入 `component_images`，再写 addon 任务。

### 3.15.7、改 OpenEBS / 持久化存储

OpenEBS 不是一个镜像或一个版本号。当前项目的版本链是 umbrella chart `4.3.2` → LocalPV Hostpath `4.3.0` + LVM LocalPV `1.7.0`，升级时必须分别核对依赖 chart、镜像和参数语义。

| 目的 | 文件/仓库 |
|------|-----------|
| umbrella 版本 SSOT | `common/constants.py` 的 `v_openebs` |
| 客户默认配置 | `conf/config.yml` 的 `openebs_*` |
| Helm 安装与等待 | `roles/cluster-addon/tasks/openebs.yml` |
| 子 chart values/镜像覆盖 | `roles/cluster-addon/templates/openebs/values.yaml.j2` |
| LVM StorageClass | `roles/cluster-addon/templates/openebs/sc.yaml.j2` |
| vendored 官方 chart | `roles/cluster-addon/files/openebs-4.3.2.tgz` |
| 下载镜像集合 | `KubeConstant.component_images["openebs"]` |
| 上游到 brinnatt 映射 | `service/cluster/registry.py` |
| 镜像构建 | sibling `kubeauto-ext-images-dockerfile` 中 OpenEBS/CSI 目录与 workflow |
| 数据面门禁 | `tests/helpers/delivery-gap-retest.sh` |
| 架构/运维文档 | `docs/whitepaper/16-storage-openebs.md`、操作手册 §1.3.4 |

修改前先解包或直接读取 vendored chart 的 `Chart.yaml`、子 chart `values.yaml` 和 templates，再对照相同 tag 的官方源码。不要用 umbrella `4.3.2` 推断所有镜像也应是 `4.3.2`；官方依赖就是 Hostpath `4.3.0`、LVM `1.7.0`、linux-utils `4.2.0`。

当前 LVM SC 的几个开发约束：

1. `volgroup` 与 `vgpattern` 同时存在时，v1.7.0 `NewVolumeParams` 用精确 `volgroup` 覆盖 pattern；修改任一字段前必须加参数契约测试。
2. `thinProvision: "yes"` 会创建/复用 `<VG>_thinpool`；不能把首次测试 PVC 的大小写成固定默认 pool 大小。
3. `WaitForFirstConsumer`、CSI capacity tracking 和 `allowedTopologies` 共同影响调度；部分节点 VG 场景必须有正向和负向现场测试。
4. `openebs_lvm_enabled: "no"` 必须完全关闭 LVM 子 chart、等待任务和 LVM SC，同时保留 Hostpath。
5. 安装 Ready 只证明控制面存活。门禁必须创建 PVC/Pod 并完成 Bound、挂载、写、读、删除回收。
6. 任何清理逻辑必须限定测试 PVC/LV；不得用 VG 级通配删除作为自动化回收。

最小测试组合：

| 场景 | 必测结果 |
|------|----------|
| Hostpath-only | 无 LVM Controller/SC；Hostpath R/W 通过 |
| 所有候选节点同名 VG | LVMNode 上报、LVM PVC R/W、容量/拓扑正确 |
| 部分节点有 VG + allowedTopologies | 允许节点成功，禁止节点不可调度且无错误 LV |
| 所有节点无 VG | 安装诊断明确；LVM PVC 可审计地失败，Hostpath 不受影响 |
| thin pool 逼近阈值 | 告警/扩容流程有效，无静默写满 |
| PVC 删除 | PV、LVMVolume CR、测试 LV/目录按 reclaimPolicy 回收且无越界删除 |

OpenEBS 相关镜像或 chart 改动属于六仓发布变更，至少运行 `bash tests/run_unit_tests.sh`、六仓同步契约和当前固定全交付门禁；不能只做 Helm template 静态检查后签字。

### 3.15.8、改 local-path / NFS / Nacos / RocketMQ

这些组件的原理和验收合同见白皮书第 17 章。改动时不能只看 Pod：local-path/NFS 要测真实跨 Pod/节点读写和回收；Nacos 要使用外部 MySQL 官方 schema 做配置发布/读取；RocketMQ 要等待 CR 异步协调后做 topic、生产、消费和重启持久性。

| 组件 | 代码入口 | 特别门禁 |
|------|----------|----------|
| local-path | `tasks/local-storage.yml`、`templates/local-storage/` | 官方 v0.0.31 不执行容量硬限制；helper teardown 删除边界 |
| NFS provisioner | `tasks/nfs-provisioner.yml`、`templates/nfs-provisioner/` | 已有 NFS export 前置、跨节点 R/W、`archiveOnDelete` |
| Nacos | `tasks/nacos.yml`、`templates/nacos/` | 外部 MySQL schema、三节点强反亲和、JVM/认证/持久性 |
| RocketMQ | `tasks/rocketmq.yml`、`templates/rocketmq/` | chart 0.1.0/app 0.3.0、异步 reconcile、master/replica 语义、消息 E2E |

---

## 3.16、Playbook 与角色对照表（开发速查）

| Playbook | 主要角色 | 开发时注意 |
|----------|----------|------------|
| 01.prepare | chrony, deploy, prepare | deploy 在 localhost；改证书必测 |
| 02.etcd | etcd | 扩容状态 `existing` |
| 03.runtime | docker \| containerd | 与 kubelet endpoint 一致 |
| 04.kube-master | kube-lb, kube-master, kube-node | serial |
| 05.kube-node | kube-lb, kube-node | 仅非 master worker |
| 06.network | 五选一 CNI | 互斥 |
| 07.cluster-addon | cluster-addon | 显式 KUBECONFIG |
| 10.ex-lb | ex-lb | VIP 进 SAN |
| 90.setup | 上述串联 | 与分步等价 |
| 91–95,96,99 | 生命周期 | destroy 会删 clusters 目录 |

---

## 3.17、调试技巧

```bash
# 只跑某一步并打开 ansible 详细日志
kubecli setup demo 04 -vvv   # 若 CLI 把 remainder 传给 ansible；否则在 manager 层传 extra_args

# 查看渲染后的清单（安装后）
ls clusters/demo/yml/
ls clusters/demo/ssl/

# 节点上确认 unit 与证书
systemctl cat kube-apiserver
openssl x509 -in /etc/kubernetes/ssl/kubernetes.pem -noout -text | grep -A1 'Subject Alternative'

# 确认 Allocatable
bash tests/helpers/verify-node-reserved.sh clusters/demo/kubectl.kubeconfig
```

改 Jinja 后若节点行为不变：检查是否改到了 `conf/config.yml` 而集群仍用旧的 `clusters/*/config.yml`。

---

## 3.18、开源贡献者最小可行 PR 示例

**示例 A：只修文档**  
改 `docs/whitepaper/` 某章笔误 → 跑无需集群；PR 说明「docs only」。

**示例 B： bump pause**  
1. `v_pause`  
2. ext-images `pause` Dockerfile + CI tag  
3. 单测  
4. 实验室 `download -X` 后看 `SANDBOX_IMAGE`  
5. PR 链到 ext-images 变更  

**示例 C：新增 addon 开关**  
按 §3.7 闭环；PR 必须含：constants、component_images、role task、config 默认 false、单测、操作手册一行、白皮书第 12 章一行。
