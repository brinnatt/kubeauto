# Kubeauto delivery contract

These instructions apply to the entire repository.

## Start here

本文件是六仓共享交付规则的唯一维护入口；各仓 AGENTS.md 只补本仓职责、固定入口和差异。
兄弟仓文件不会因目录相邻而自动继承，进入任一兄弟仓须显式阅读本文件。
同一任务已读且未变的规则直接复用，不因互相引用反复通读。
用户当次授权优先；子目录规则细化所属路径，不能扩大授权、混用矩阵或削弱共享准入。
发现实质冲突时先核对当前分支的实现与权威来源，修正冲突后再执行相关动作，不自行任选一条。

| 任务 | 专用入口与验收归属 |
| --- | --- |
| 核心功能维护 | 下列核心测试入口与 `tests/enterprise-test-matrix.yaml` |
| 中间件 | `docs/middleware/delivery-playbook.md` 与所属组件矩阵、固定 runner |
| 独立工具 | [tools 边界](#independent-tools-boundary-and-delivery-path)、`tests/tools-test-matrix.yaml`、`tests/run_tools_regression.sh` |
| 既有组件维护、逐 minor 升级和版本交付 | 当前正式版本分支的 `upgrade/AGENTS.md`；升级专用材料归 `upgrade/` |
| 镜像或二进制打包 | 所属兄弟仓 AGENTS.md、README、有效 workflow 与清单 |
| 文档或提示词 | [文档标准](docs/documentation-quality-standard.md)，只做内容与必要静态检查 |

先判定本次任务归属，再读对应入口；读取入口不触发实现、构建或现场测试。
跨仓读取先核对配对分支，稳定 `master/main`、正式版本与 `dev` 的版本上下文见
[分支规则](#版本分支与交付收尾)。checkout 不匹配时先用 `git show <ref>:<path>`
读取对应版本，不擅自切换他人活动工作区，也不拿相邻仓的当前文件冒充配对版本。
稳定分支没有 `upgrade/` 时，先只读定位已授权的版本分支，不为读取入口补建目录。

任务涉及版本兼容、GA 状态或回归范围判断时（包括文档、提示词和制品维护），
在作结论前读取配对主仓所属版本的 `upgrade/AGENTS.md`、`release.yaml`、
`test-matrix.yaml` 及相关已接受证据；用现有 `upgrade/validate.py <目标矩阵> --status
--component <组件ID>` 集中核对目标 pin、官方依据、复用条件、差异补证和未关闭项。
稳定基线以所属产品矩阵和原 GA 证据为准，不为查询引入升级目录。
历史运行矩阵的版本、候选目录的 pending 或单份旧记录不能单独推翻目标版本已接受的
证据链；原 GA、目标适用性及差异补证沿现有验收契约判断，不因版本号或整仓 SHA
变化要求全量回归。原始证据已迁出时显式指定原验收 checkout 的 `--evidence-root`，
保持原输入与运行身份；读取失败先定位证据入口，不据此重置矩阵或宣布产品未 GA。
上述读取和只读校验不授权构建、发布或现场测试。

Before changing core code or running a core lab test, read:

1. `tests/README.md`
2. `tests/enterprise-test-matrix.yaml`
3. The relevant production code and unit/contract tests
4. The matching official documentation and source for the pinned component version

For a new middleware branch, also read and follow `docs/middleware/delivery-playbook.md`.

### 增量交付与范围判定

本节统一规定六仓的任务范围、制品复用和发布准入。各仓验收阶梯、交付规范及临时脚本均在本次用户授权范围内适用，不得自行增加全量构建或无关回归前置条件。

1. 六仓是兼容性审计单元。实际修改、构建、发布和回归按本次变更及已证明的依赖影响确定；“发布单元”“制品前置”“完整验收”均不授权重建全部镜像或回归无关功能。
2. 执行前区分本次新增、变化、已证明缺失或失效、可复用的制品，确定允许发布集合。外部镜像以完整 `image:tag` 为交付身份：核对目录映射及当前双端双架构 manifest 后复用，不要求历史发布记录或旧 digest 一直可读。仅一端缺失时按现有端 digest 补推，两端明确缺失才构建；既有 tag 不覆盖，打包修订使用新 tag。构建输入 fingerprint 只校验一次运行内 plan/run 一致性，不因 Git SHA 或历史指纹变化自动重建；只有前三类进入构建集合，不能将本组件消费的全部镜像直接当成重建集合。依赖未知先做影响分析；网络、认证或证据读取失败先定位原因，不得据此默认重建。
3. 任何可能触发发布的入口（含 tag 推送和失败重跑）执行前，在对话中列明仓库、分支、SHA、实际 mode、镜像名单与数量及必要性，并核对实际发布集合包含于允许集合。集合无法确定或越界时停止触发；`changed` 也须核对真实计划，不能只凭模式名判断。增量任务使用 `changed/selected`；会处理整仓的 `full` 或其它入口，仅在用户明确授权本次整仓全量范围后使用，不从“开始实现和回归”推定授权。通用发布器的模式验收可用明确授权的轻量镜像名单覆盖限定范围的 `full`，须先证明实际计划未越界；这只验收发布器机制，不签整仓镜像构建。模式名不等于重建集合，已满足复用条件的制品仍复用。
4. 完整验收覆盖本次交付的全部适用矩阵项；新增中间件仍须一次最终干净完整回归。既有有效依赖证据按执行效率契约复用，共享契约变化只补受影响场景，不降低验收覆盖，也不扩大到无关产品。仅修改文档或提示词时按文档契约检查。
5. 范围解释、选型和评审建议默认在对话中给出，不新建 `internal/`、方案稿或状态报告。正式矩阵、必要验收证据和最终客户文档仍按各自契约维护。已授权范围内自主推进；确需扩大范围时，先完成可独立完成的工作，再说明具体增量及依据，取得对应授权。

### 企业文档质量契约

编写、修订或评审技术文档及提示词，统一执行
[`docs/documentation-quality-standard.md`](docs/documentation-quality-standard.md)；
中间件另读交付规范第九章。官方研究、正文、迭代、验收和模板直接按该标准执行，
不在六仓 AGENTS.md 复制另一套质量规则。维护指引时先定位规则的主要归属，
修正原条款并保留引用；不以追加同义段落解决冲突，不把历史状态写成当前指令。

### Independent `tools/` boundary and delivery path

`tools/` is a separate product surface, not part of kubeauto core or any
middleware branch. Every Python file below `tools/` is a complete standalone
CLI and must remain independently buildable, runnable and supportable.

- A tool may use only the Python standard library and explicitly documented,
  pinned third-party packages required by that tool. It must not import or call
  `common/`, `controller/`, `model/`, `service/`, `kubecli.py`, `runtime_hook.py`,
  another repository, or another `tools/` script/module. Do not add a shared
  helper to make tools appear independent; duplicate a small local helper when
  that is the clearest standalone design.
- `tools-onefile.spec` must produce one executable per script. Its analysis
  path, hidden imports and data files must not pull kubeauto application
  modules. A tool change is reviewed as a tool release even when core code is
  unchanged.
- Tools use the dedicated matrix and runner in `tests/tools-test-matrix.yaml`
  and `tests/run_tools_regression.sh`. They do not consume, alter or inherit
  PASS evidence from `enterprise-test-matrix.yaml`, middleware matrices, or
  the core `run_enterprise_regression.sh` path. The core and middleware gates
  must not call a tools gate as an implicit prerequisite.
- For a new tool or a changed scenario, its affected matrix items remain
  `pending` until review approval; unchanged accepted evidence follows the
  shared reuse rules. No live mutation of that scope is allowed before approval.
  The review package must include the exact product
  command, expected marker, official documentation/source reference, fixture
  boundary, cleanup scope and smallest disproof command for every case.
- The tools ladder is: matrix/schema validation and AST import-boundary check;
  Python syntax/import smoke and focused deterministic tests; isolated CLI
  contract tests; applicable clean per-tool integration scenarios; the owning
  matrix's final clean affected-scope regression; then scoped cleanup verification.
  New tools qualify every applicable item; maintenance reuses unaffected evidence
  under the shared scope rules, without an implicit all-tools rerun. A failure stops at the
  first unmet prerequisite and is classified before code changes.
- Tool tests must exercise the tool's own CLI entry point. Direct `kubectl`,
  `docker`, database clients, SSH or broker commands are diagnostics/fixtures
  only and cannot replace tool evidence. External services and temporary
  fixtures are owned by the tools runner and are removed on success, failure
  and interruption.
- A tools delivery PASS requires current matrix evidence for every applicable
  item, durable runner `rc=0`, zero failure markers, all required success
  markers, SHA256/build provenance for frozen artifacts, and final
  `TOOLS_CLEAN_VERIFY_PASS`. Historical Tier3 `--help` evidence is not a tools
  delivery sign-off.

## Non-negotiable delivery rules

- Every feature that consumes external images must inventory its production, upgrade, rollback, backup, performance and test-infrastructure dependencies before live testing. Follow the scope and reuse rules above. For artifacts that need publication, add official-source, version-pinned Dockerfiles under the owning functional directory in `kubeauto-ext-images-dockerfile`, register the dual-push CI entries and pass the catalog validator. Reused and newly published artifacts must both have verified TalkEdu and Docker Hub manifests/digests before the normal live gate; do not discover missing images during live testing.
- Prefer `hub.talkedu.cn` and Huawei mirrors for the China delivery path; retain Docker Hub/upstream fallbacks. Downloads must be checksum-verified and atomically replaced so partial files cannot be accepted.
- Preserve the pinned accelerator and fallback configuration in already-delivered code unless a bug is proven with current evidence. For a newly added middleware branch, public accelerators and proxy mirrors are test-time, runtime-only aids because they may disappear or be blocked without notice; never persist a dynamically discovered accelerator in that branch's production code, CI, documentation or default configuration. Inject temporary test sources through non-persisted runtime parameters and verify checksums or manifest digests before use.
- Use the smallest readable, maintainable, Pythonic change consistent with upstream design.
- Prove a suspected defect at its owning product entry point through the cheapest sufficient deterministic reproduction or verified clean lab boundary. A healthy runner-owned baseline may be reused under the efficiency contract; do not require live testing to prove a syntax or deterministic CLI defect. Classify failures through the test-gate ladder.
- A failed attempted fix is not a new baseline. Remove its speculative code and lab residue before continuing.
- Track acceptance and schedule work through the matrix and evidence rules in
  [the execution-efficiency contract](#test-engineering-and-execution-efficiency-contract).
- Preserve the nine modular Ceph documents in `docs/storage/ceph/`; fix proven
  documentation bugs only, without restructuring or consolidation. Complement
  them with `operations-manual.md`, `technical-whitepaper.md` and
  `development-manual.md` for kubeauto product use, operations and maintenance.
  The nine modules are the mechanism reference, not a limit on the document count.

## Test-engineering and execution-efficiency contract

测试排程、依赖证据复用、验收汇报、首失败处理和最终验收的唯一规则正文在
[测试手册的执行契约](tests/README.md#test-gate-change-protocol)。涉及测试设计、
门禁或验收时读取该节；单纯文档/提示词维护不因此启动产品回归。

### Mandatory test-gate change ladder

门禁修改依次执行[测试手册的唯一阶梯](tests/README.md#mandatory-test-gate-change-ladder)，
本处保留历史链接入口，不复制步骤。矩阵必须保持全部适用能力的验收覆盖；
阶段性子项通过不代替完整交付。

## Fixed lab authority

测试前按所属 runner 取得主机、磁盘及共享资源租约；只读盘点不等于租约。
禁止借用外来集群或清理身份未知的资源，固定 runner 负责限定范围的前后复验。

- Development only: `192.168.47.129` (`brinnatt`); never use it as a test node.
- Jumper: `192.168.47.130` (`root`, Rocky Linux 8.10).
- Workers: `192.168.47.131-133` (`root`, Rocky Linux 8.10).
- Masters: `192.168.47.134-136` (`root`, Rocky Linux 8.10).
- Debian: `192.168.47.128` (`brinnatt`, passwordless sudo).
- Reserved-resource host: `192.168.47.137` (`root`, Rocky Linux 8.10, 8 CPU / about 16 GiB as currently provisioned).
- Ubuntu all-in-one/control/large-memory host: `192.168.47.138` (`ubuntu`, passwordless sudo).
- Anolis compatibility control: `192.168.47.141` (`root`, verified Anolis OS 23.3).
- openEuler compatibility control: `192.168.47.142` (`root`, verified openEuler 22.03 LTS-SP4).
- openSUSE compatibility control: `192.168.47.143` (`root`, verified openSUSE Leap 16.0).
- Supplemental large-capacity pool (available to this single Codex session for
  middleware, Prometheus, EFK and other resource-heavy tests):
  `192.168.122.2`, `192.168.122.217`, `192.168.122.243`, `192.168.122.246`,
  `192.168.122.193`, `192.168.122.210`, `192.168.122.216` (all currently
  Rocky Linux 9.8, `root`; `.2` is the control host and the other six form the
  disposable cluster pool). These hosts are not assigned to a permanent
  feature; the runner must lease them per scenario and prevent overlap.
- Ceph-priority shared pool (available to this single Codex session; each host
  has three additional test disks): `192.168.122.135` (`ceph-01`),
  `192.168.122.40` (`ceph-02`), `192.168.122.72` (`ceph-03`),
  `192.168.122.212` (`mceph-01`), `192.168.122.165` (`mceph-02`) and
  `192.168.122.238` (`mceph-03`) (all `root`). Prefer this pool for Ceph
  because its extra disks are reserved for destructive storage scenarios, but
  it remains a shared pool and may be leased to other tests when ownership,
  disk allowlists and cleanup boundaries do not overlap.
- Additional Ceph OS-qualification controls supplied by the delivery owner:
  Rocky Linux 10.2 `192.168.47.145` (`root`), Ubuntu 24.04
  `192.168.47.146` (`ly`, authorized root via sudo), and Ubuntu 26.04
  `192.168.47.147` (`ly`, authorized root via sudo). `192.168.47.145` remains
  Ceph-only. The delivery owner additionally authorized `.146` and `.147`
  for the shared Longhorn V2 pool below. Use BatchMode key authentication; do not persist
  their passwords. A qualification result requires the actual host OS and
  kernel to pass the secure msgr2 plus `aes256k` client probe.
- Longhorn V2 shared pool, explicitly authorized on 2026-10-20:
  `192.168.47.146` and `192.168.47.148` (Ubuntu 24.04.3), and
  `192.168.47.147` (Ubuntu 26.04), each with one additional 100 GiB raw disk.
  The supplied account is `ly` with administrative authority; existing root
  BatchMode keys are verified and preferred. Never persist supplied passwords.
  These hosts must be leased against overlapping Ceph qualification before
  mutation. Admit each disk by verified stable hardware identity, never merely
  its kernel device name. Read-only inventory is not a disk lease or V2 PASS.
- Independent Longhorn V2 DR target, explicitly authorized on 2026-10-20:
  `192.168.47.149` (Ubuntu 24.04, supplied account `ubuntu24` with sudo authority).
  Use the fixed runtime-only SSH/sudo bootstrap helpers and BatchMode keys;
  never persist the supplied password. Keep its cluster and lease independent
  from the `.146`–`.148` source. Verify actual memory, kernel >=6.7, an unused
  raw disk and stable hardware identity before admission; provisioning alone
  is not qualification or permission to wipe an unverified disk.
- `192.168.122.1` is permanently forbidden. Any address not explicitly listed
  in this section is forbidden as a test machine, inventory host, SSH target,
  Registry endpoint or fallback. Historical fixtures containing other
  `192.168.122.*` addresses must not be reused.
- Disable reserved resources on small-memory 131-136. Exercise the real 2 CPU + 4 GiB reservation behavior only on 137/138; keep the customer sizing baseline (16 CPU / 32 GiB) distinct from the smaller lab capacity.
- Use key authentication with `BatchMode=yes`. Do not copy the existing lab fallback credential into new files or print it in logs/output.
- Snapshot restores may remove SSH keys on all test hosts. Restore access through the fixed lab bootstrap helper using the runtime-only `LAB_SSH_PASSWORD`; never persist the fallback credential.

## Authoritative commands

- Unit tests: `bash tests/run_unit_tests.sh`
- Full autonomous delivery sign-off: `bash tests/run_enterprise_regression.sh --all-delivery`
- Core topology regression: `bash tests/run_enterprise_regression.sh`
- Live status: `bash tests/run_enterprise_regression.sh --status`
- Live log: `bash tests/run_enterprise_regression.sh --follow`
- Ansible OS compatibility probe/gate: `bash tests/run_enterprise_regression.sh --ansible-os-probe` / `--ansible-os-only`
- Cleanup: `bash tests/helpers/lab-wipe-nodes.sh`
- Cleanup verification: `bash tests/helpers/lab-wipe-nodes.sh --verify`

Use the fixed runner instead of ad-hoc SSH command sequences. It owns source sync, durable remote state, foreground streaming, heartbeat, diagnostics, cleanup, and evidence collection.

上述命令按所属矩阵、[执行效率契约](#test-engineering-and-execution-efficiency-contract)及
[测试门禁阶梯](#mandatory-test-gate-change-ladder)使用，不是每次任务的必跑清单。

Do not commit runtime logs, PID files, Python caches, remote cluster directories, or registry data. Preserve reusable knowledge in tests, helpers, the matrix, or documentation. 本地单元/合同测试（含直接调用 unittest 的聚焦测试）须在导入产品模块前将 `KUBEAUTO_LOG_DIR` 指向本轮临时目录，并在退出时回收；沿用 `tests/run_unit_tests.sh` 或 `upgrade/README.md` 的既有隔离方式，不把测试日志留在工作区。上游源码核对所需的 Git clone 放在工作区外；需保留在证据目录中的固定源码使用不含 `.git` 的快照，不遗留嵌套仓库或相应 IDE VCS 映射。已发布且可回读的正式证据不依赖诊断日志本身。未封存、调查中或仍被正式证据直接引用的原始材料不得作为临时垃圾删除，封存记录通过固定入口验证后才可按所属 runner 清理。

## 六仓协作与安全边界

请使用中文协作；适用资料与执行入口按本文件开头的任务分路读取。

本次任务首次进入六仓时，完成一次六仓信息审计：读取以下六份 AGENTS.md，检查各仓 `git status --short`、当前分支及 HEAD、本地独有提交和真实远端 ref，并阅读本次依赖所涉及的 Dockerfile、有效 workflow 和版本定义；按配对分支读取，后续仅按输入变化补查。审计时逐项确认未提交、未跟踪及未推送内容的归属、验收状态、目标分支和处置；不能把“原有改动已保留”当作交付关闭。属于已授权交付的有效变更须验证、明确暂存文件、提交并推送；其它活动任务的内容不得混入本次提交，须说明负责人或任务、存放入口及未纳入原因。归属不明时先查提交历史、矩阵、证据及实际消费者，不擅自删除、提交或宣称六仓已收尾；读取不等于授权修改。

| 仓库（均位于 `/home/brinnatt/projects`） | 权威职责与依赖 |
| --- | --- |
| `kubeauto` | 产品配置、版本常量、安装与运维入口、测试矩阵和实验室运行手册；`common/constants.py`、`conf/config.yml`、`tests/README.md`、`tests/enterprise-test-matrix.yaml` |
| `kubeauto-dockerfile` | 按 kubeauto release tag 构建产品运行镜像；Dockerfile、`.github/workflows/official-build.yml` |
| `kubeauto-k8s-bin-dockerfile` | Kubernetes 六项二进制；Dockerfile、`multi-platform-download.sh`、`.github/workflows/official-build.yml` |
| `kubeauto-ext-bin-dockerfile` | `/extra` 扩展二进制及校验清单；Dockerfile、下载脚本、workflow；依赖 sp1 固定制品 |
| `kubeauto-ext-bin-sp1-dockerfile` | `/ext-bin` 中 nginx、chrony、keepalived 编译制品；Dockerfile、workflow；由 ext-bin 消费 |
| `kubeauto-ext-images-dockerfile` | 外部组件及其运维、升级、测试镜像目录；Dockerfile、CI matrix、catalog validator、发布证据 |

各仓可以独立开发。跨仓变更先列出实际依赖映射、受影响版本/消费者、验证入口及清理边界，再按依赖顺序推进。缺少某仓、指引或依赖证据时先定位本地路径和现有文档，明确缺口，不自行假定兼容。

### 版本分支与交付收尾

本节是六仓分支、目录与收尾的单一规则，升级策略和兄弟仓入口引用本节，不另设副本。
发布通道要求用于新建或修改的入口；历史分支以本分支实际 README/workflow 为准，
提示词维护不授权迁移构建实现或改变旧版本 pin。

分支管理以避免误合、遗漏、丢失和错误发布，同时降低维护成本为目标。
验收依据是增量适用性、历史可追溯性、源码与制品及证据对应、远端持久保存和资源收尾；
图谱形状、合并节点数量或分支指针是否相同不作为质量判据。

- 默认稳定分支保留已交付的 Kubernetes `v1.33.6` 基线：主仓使用现有 `master`，其余仓使用 `main`，不为统一名字新增重复分支。它们只接收已核验适用的修复、优化与交付维护，禁止整条合并升级版或 dev 的组件 pin；升级专用镜像目录留在对应版本分支和 dev，原 GA 的精确 tag、构建输入及历史证据保留。
- `dev` 是开发与最新已接受成果的集成线，正式版本分支维护各自已接受基线；正式版本上的适用修复须带回 `dev`，`dev` 上的后续开发不自动进入正式版本。六仓一致性以版本组合、消费者 pin、精确源码、实际制品及证据对应为准，不要求各仓 SHA 相同，也不要求 `dev` 与正式分支长期保持相同目录内容。合入 `dev` 不等于客户生产验证，不自动晋升稳定分支或启动发布。

#### 先确定交付路径

| 本次任务 | 开发、验收与同步顺序 |
| --- | --- |
| Kubernetes 基线升级 | 从上一正式版本已接受并冻结的六仓精确组合建立目标版本分支，在目标分支完成升级与验收；验收后将适用成果合入 `dev`，保留正式版本分支及原交付身份。下一跳仍从上一正式版本最新已接受的维护基线建立，不从未验收的 `dev` 直接起步 |
| 不升级基线的新特性或通用维护 | 在 `dev` 开发并完成所属范围验收；需隔离时使用临时功能分支，验收后纳入 `dev`。进入正式版本前确认接收范围及该基线适用性，只纳入已接受的增量，完成必要的目标验证和维护记录 |
| 正式版本的生产缺陷修复 | 从所属正式版本基线修复并完成受影响验收，再将适用修复带回 `dev`；其它受影响版本分别判断和回移，不为修复旧版本引入 `dev` 的无关新功能 |

开始时在现有任务说明中明确路径、源基线、拟接收分支和验收范围；同步前固定源与目标
SHA，列出实际增量、排除项、证据复用或补测依据及合并方式的目的。说明放在对话、提交
说明或已有交付记录中，不另建重复报告。目标分支不因 `dev` 已通过某个功能而自动接收
其全部提交，也不因其它版本已接收而自动获得兼容结论。临时分支按隔离需要选择，
不作为必经步骤；专项任务和自动化分支的独立改动保留原归属。

#### 同步方式按适用性与祖先关系选择

同步前用 `git log --left-right --cherry-mark <目标>...<源>` 和 `git diff <目标> <源>` 核对双方独有提交、等价补丁、文件范围、组件 pin 和证据适用性，再确认祖先关系。先判断整个增量是否适用，再按下表选择；内容相同不能单独证明祖先关系，也不是必须合并的理由。

| 实际情况 | 执行方式与核验 |
| --- | --- |
| 源已是目标祖先，相关成果已纳入 | 不再提交或合并；用 `git merge-base --is-ancestor <源> <目标>` 核验 |
| 目标是源祖先，本次只需跟进已有成果 | 使用 `git merge --ff-only <源>`；快进完整保留历史，不创建多余节点 |
| 接收一批全部适用的成果，确需单独记录正式集成边界 | 说明该节点标记的功能纳入或正式版本验收范围后使用 `git merge --no-ff <源>`；即使能够快进也可保留有管理价值的边界，不仅因可快进就认定节点多余，也不为分支对齐机械创建节点 |
| 双方已经分叉，全部待合入增量适用且需要整合该历史 | 使用普通 `git merge --no-ff <源>`，保留双方原提交，审查合并结果 |
| 只有部分增量适用，例如从含新版功能的历史中提取通用规则 | 使用 `git cherry-pick -x <提交>` 或按目标上下文移植明确片段并记录来源；说明排除项及原因 |

正式版本产生适用于 `dev` 的独立修复时，按本表带回；仅接收 `dev` 已有成果且没有独立内容变化时，不为指针一致再制造合并。若需让 `dev` 承接该正式集成记录且没有独立新增提交，回同步使用 `--ff-only`，不得机械地再做一次 `--no-ff`。已有等价回移提交造成分叉时，只在该历史确需整合且双方增量全部适用后合并补齐祖先关系；不为图谱美观 reset、rebase、强推或重写已共享历史。独立正式分支、worktree 和工作区整洁不决定合并方式。

同步后复核实际文件差异和合并结果；完整合并或快进核对源为目标祖先，选择性回移核对来源、补丁和排除范围。没有改变已验收输入且目标适用的部分复用原证据；冲突解决、目标依赖或配置差异改变行为时，补受影响验证，源分支原有 PASS 不自动签署新结果，不因此重跑无关矩阵。快进拒绝、冲突或远端变化时停止对应同步，保留现场并重新审计；冲突只按已确认范围解决，范围外内容不得顺带纳入。恢复同步前重新固定输入与验证范围，不自动改用强制操作。

纯规则同步可以覆盖已授权的所有分支，包括旧正式版本、稳定分支及专项分支；先盘点本地与真实远端分支，再列明覆盖集合和逐分支结果。只同步规则文件或明确规则片段，保留各分支实现、版本 pin、workflow、release/tag 和原证据身份；冲突按本分支上下文解决，不整文件照搬含版本差异的指引，不整条合并新版功能。规则主文在主仓维护，兄弟仓只维护职责、差异和引用。历史分支缺少入口时补最小规则入口，不假称其拥有新 runner、目录或制品。纯规则变化只做内容与必要静态检查，不因此改签 GA、重跑产品或发布制品。

#### 版本基线与发布边界

- 下一跳从上一正式版本已接受并冻结的六仓精确组合建立。若需吸收 dev 已接受的新功能或通用交付改进，先盘点双方独有提交、组件 pin、消费者和证据适用性；仅在 dev 增量全部适用于该版本时保留双方历史合并，否则选择性回移。完成受影响合同及必要的最小验收后，在原正式版本分支记录维护基线，绑定六仓源码、实际制品及证据，再作为下一跳来源。不得删除重建旧分支、直接从未验收 dev 拉下一跳，或因结构变化整体作废历史证据；纯分支、目录或文档整理不触发全量构建与无关回归。原 release、源基线和现场记录保留原身份，新修订单独记录，不把源码冻结声称为新镜像发布。
- 稳定源码和旧制品是恢复材料，不构成 Kubernetes 原地降级保证。客户恢复必须使用升级前配置、证书、控制面快照及一致的业务/卷恢复点，按原组件已验收恢复路径执行；不得以切换 Git 分支或旧镜像替代数据与控制面恢复。

- 同一仓库、同一 Kubernetes 版本只维护一个正式版本分支。同仓发布与只读核验复用既有通用 workflow 的模式/job，版本和组件选择使用清单或参数；不得为单个组件或版本新增专属 workflow、发布脚本及重复 Dockerfile。镜像制品仓的通用入口须完整提供 `selected/changed/full/verify/readback`；新增组件维护目录和所属配方，不缩减既有模式或另建发布通道。不为规避 workflow 触发而长期保留 `-readback`、`-verify` 等同版本分支。确需临时分支或 worktree 时先说明隔离原因和回收条件；收尾时核对独立提交、内容归属、活动任务及证据引用，将有效改动纳入正式分支，再删除本次临时的本地和远端引用、移除干净的临时 worktree。历史证据保留原 SHA/run 身份，不随分支整理重签。
- 兄弟仓的组件行为夹具、模拟服务、故障注入和 smoke 归本仓 `tests/`；`upgrade/` 仅保留正式发布清单、配方、执行器及交付回读，不混入测试工具。主仓跨 minor 专用测试仍按 `upgrade/AGENTS.md` 归 `upgrade/tests/`；目录整理同步当前引用，历史证据保留原路径和身份。
- `kubeauto` 与 `kubeauto-dockerfile` 是产品开发与打包的一对；每条在维护的 Kubernetes 版本分支必须同名配对，并核对打包源码与该基线的对应关系。Kubernetes 分支名不等于产品 release tag；正式打包必须使用属于该基线的已发布产品修订，不覆盖旧 tag，也不把旧 tag 打出的镜像声称为新基线。六仓均须维护与主仓一致的正式 Kubernetes 版本分支，即使制品未变也建立同名分支，指向该版本核验采用的兼容源码；后续版本从上一正式版本延续，不从可能含其它新特性的 dev 盲目取基线。分支对齐不等于组件升级或制品发布，未变制品继续复用。
- 六仓默认官方 runner 优先：生效 `official-build.yml`、停用 `build.yml.official`；自建仅在官方配额不足时切换，生效 `self-build.yml`、停用 `build.yml.self`，始终只启用一条。两份配置须提供本仓相同能力并独立完成全部 job，所有步骤有用途注释；切换与前提见[开发手册](docs/development-manual.md#六仓发布与-runner-切换)。
- 六仓 Actions 统一由显式推送匹配的 Git tag 触发，生效 workflow 及备用模板均只声明 `push.tags`；不保留分支 push、定时或手动 dispatch 旁路。普通提交、合并及分支对齐不得启动 Actions。发布与独立只读 workflow 使用不相交的 tag 前缀；共用 workflow 必须显式选择只读 mode，核验失败不转为发布。tag 只选择明确版本或冻结名单，禁止回落为隐式整仓构建。tag 删除不执行发布，既有 tag 不移动、不覆盖。具体命名及参数归所属仓入口，打 tag 仍须满足既有发布集合与验收前置。

#### 交付以六仓处置和远端核验闭合

开发、测试、回归、文档和教案任务均须完成收尾；产品回归通过、完成本地提交、主仓干净或声称“其它仓没有本次改动”，均不能单独作为六仓交付完成的依据。

1. **核对归属与验证。** 对照首次六仓盘点，关闭本次及已授权历史遗留的每项有效变更，确认目标分支、适用证据及受影响检查。未纳入的其它活动任务须有明确归属和保留理由；不以全量回归代替归属核实，不为清空状态混提未验证内容。
2. **提交并推送。** 先审查明确的暂存文件和差异，提交到所属分支，再按本节选择同步方式。核对真实远端 SHA 及实际 workflow 触发条件后，以明确 refspec 推送授权分支，不使用隐式 `--all`、`--tags` 或强推。多分支推送列明逐项结果；同仓多 ref 需要同时生效时使用服务端支持的 `--atomic`，跨仓推送不具备整体原子性，部分成功时保留已成功身份并明确剩余项，不以改写历史回滚。随后通过相同 SSH 入口读取真实远端 ref，逐项确认提交已持久保存；本地 tracking 信息不代替远端读取。推送失败或被拒绝时保留真实状态、分类处理，不宣布完成，不因源码提交自动启动发布。
3. **清理物理目录。** 盘点未跟踪及被忽略的实际文件、嵌套 `.git`（含软链接）、IDE VCS 映射和已登记 worktree。ignore 不是清理措施；按归属回收本次临时文件、缓存、仓库、重复映射和过期 worktree，不通过新增 ignore 隐藏残留。保护已有用户改动和正式原始证据，不能为了空状态删除它们。
4. **保全证据与切分支复验。** 需保留且依赖分支内路径的原始证据放在仓库外、用途明确的隔离工作区，以已验收的精确提交使用 detached HEAD；迁移前后核对清单、内容摘要及原验收入口，记录存放入口与回收条件，不改签原身份。用户日常 checkout 不承载这类证据和运行目录。停止该 checkout 内的检查、构建和测试后，再串行切换相关正式分支和稳定 `master/main`，验证本轮残留不存在，最后回到约定分支。切分支、checkout、merge、cherry-pick、清理不得与同一 checkout 的检查或测试并行；并行只用于已证明不共享可变输入的独立工作区或仓库。发生文件读取竞态时先恢复正确上下文、单独复查，不能据此修改产品或作废 GA。
5. **报告实际结果。** 逐仓说明本次提交及目标分支、远端 SHA 核验、未提交/未推送内容的处置、临时资源和原证据保留情况；未覆盖范围明确列出。若仍有未解决的交付变更或推送失败，只报告已完成部分及具体缺口，不声称“六仓全部干净/交付完成”。一致性不靠制造合并节点、重写历史或重复构建获得。

Git 操作依据：[合并与快进](https://git-scm.com/docs/git-merge)、[选择性回移](https://git-scm.com/docs/git-cherry-pick)、[明确范围推送](https://git-scm.com/docs/git-push)。


## GitHub 认证与发布证据入口

本开发环境的 `ext-image-delivery` fine-grained GitHub 凭据位于 `/home/brinnatt/.ext-image-env`（应为文件属主私有、权限 `0600`）。它是受保护的凭据材料，**不是保证可 source 的 shell env 文件**。不得提交、复制到兄弟仓/远程节点、打印内容、启用 shell trace，或把 token 放入命令行、URL、日志和异常输出。

需要访问私有仓 Actions 时，先检查现有 `gh` 认证或该文件的存在与权限；在进程内存中读取并只向 `api.github.com` 的 Authorization header 注入凭据。使用 GitHub REST API 官方版本 `2022-11-28`；下载 artifact 的签名重定向 URL 时不转发 Authorization header。凭据名称不代表对所有仓都具备权限：核验目标仓最小读取/操作权限，401/403 分类为认证/授权问题，不当作网络不可达。已有授权内自主读取发布证据；不得因开发机 Docker Hub 不通就索要已提供的凭据、扩大 token 权限或重建成功制品。

Git 源码传输和 Actions API 使用不同认证边界。现有 `origin` 使用 GitHub SSH；先通过 `GIT_SSH_COMMAND='ssh -o BatchMode=yes -o ConnectTimeout=10' git ls-remote --heads origin` 核验目标分支和 SHA，再使用同一固定 Git 入口提交已验证的所属仓变更。Actions token 的仓库元数据即使显示 `push/admin`，也不能证明 token 获得 `contents=read/write`；遇到 `Resource not accessible by personal access token` 时检查 `X-Accepted-GitHub-Permissions`，并复用现有 SSH Git 认证，不索取重复凭据或扩大 token 权限。源码推送前审查明确文件列表，保留无关用户改动；普通分支推送后核对远端 ref/SHA，不等待不存在的 Actions；只有本次动作实际触发 workflow 时，才由 Actions 凭据读取并核验真实 run、SHA 和制品。

发布证据保留 run URL、结论、输入 fingerprint、两端双架构 digest、artifact SHA256 和 durable rc；失败先按所属仓阶梯定位，再按范围判定规则选择修复或重跑集合。凭据读取方法依照官方认证说明：https://docs.github.com/en/rest/authentication/authenticating-to-the-rest-api 。本地路径仅为认证入口，客户文档和镜像中不得包含它或任何秘密。
