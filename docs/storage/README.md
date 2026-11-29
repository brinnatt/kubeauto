# Kubeauto 存储分路

存储技术栈位于 `docs/storage/`，是与中间件完全独立的产品分路，使用独立产品入口、专项矩阵和清理边界。Longhorn 沿用中间件的三份正式手册，合并用户与运维内容；Ceph 保留已批准的九模块结构，并提供三份 kubeauto 产品手册。

## Longhorn

| 正式内容 | 文档入口 |
| --- | --- |
| 用户与运维 | [operations-manual.md](./longhorn/operations-manual.md) |
| 技术白皮书 | [technical-whitepaper.md](./longhorn/technical-whitepaper.md) |
| 开发与维护 | [development-manual.md](./longhorn/development-manual.md) |

Longhorn 1.12.1 面向动态持久卷及中间件存储，范围包括 V1 文件系统盘与 V2 裸块盘。[54 项专项矩阵](../../tests/longhorn-test-matrix.yaml)已全部通过，完整回归 56/56 阶段通过，达到项目 GA 技术验收标准；[验收证据](../../tests/evidence/longhorn-full-ga-20261103.json)覆盖两种引擎及最终清理，客户签收另行确认。已有中间件的 1.10.1 存储夹具不替代本分路验收。

## Ceph 产品手册与九模块

首次部署和业务使用从产品手册进入；需要深入理解 Ceph 时，再阅读对应九模块专题。

| 正式内容 | 文档入口 |
| --- | --- |
| 用户与运维 | [operations-manual.md](./ceph/operations-manual.md) |
| 产品技术白皮书 | [technical-whitepaper.md](./ceph/technical-whitepaper.md) |
| 开发与维护 | [development-manual.md](./ceph/development-manual.md) |

Ceph Tentacle 严格对应官方九个入口：

| # | Ceph 模块 | 本项目文档 |
|---:|---|---|
| 1 | Architecture | [01-architecture.md](./ceph/01-architecture.md) |
| 2 | Cephadm | [02-cephadm.md](./ceph/02-cephadm.md) |
| 3 | RADOS Storage Cluster | [03-rados.md](./ceph/03-rados.md) |
| 4 | CephFS | [04-cephfs.md](./ceph/04-cephfs.md) |
| 5 | RBD | [05-rbd.md](./ceph/05-rbd.md) |
| 6 | RADOS Gateway | [06-radosgw.md](./ceph/06-radosgw.md) |
| 7 | MGR | [07-mgr.md](./ceph/07-mgr.md) |
| 8 | MGR Dashboard | [08-mgr-dashboard.md](./ceph/08-mgr-dashboard.md) |
| 9 | Monitoring | [09-monitoring.md](./ceph/09-monitoring.md) |

## 官方基线

- 文档入口：[Ceph Tentacle](https://docs.ceph.com/en/tentacle/)
- 官方源代码分支：[ceph/ceph `tentacle`](https://github.com/ceph/ceph/tree/tentacle)
- 本次核验的官方提交：`76fba24cef67d9219f97eeaa68cd1a848da3f2b2`
- 九份正文按机制和客户任务重新组织官方内容。重复叙述可以合并，但官方概念、状态、配置语义、默认行为、命令、限制、警告和异常恢复分支必须在正文中得到实际解释，不能用目录或“已覆盖”声明代替。

```mermaid
flowchart LR
    A[Ceph Tentacle 官方文档/源码] --> B[逐项拆解官方事实]
    B --> C[架构与控制流提炼]
    B --> D[数据面与 API 提炼]
    B --> E[运维、安全、故障边界]
    C & D & E --> F[存储分路文档]
```

Ceph 的对象、块、文件接口共用 RADOS 数据平面；cephadm 负责集群生命周期，MGR/ Dashboard/ Monitoring 提供控制、管理和观测能力。Ceph 已完成 GA；[专项矩阵](../../tests/ceph-test-matrix.yaml)保留 28 项原 GA 运行记录，当前 Ceph 20.2.4 / CSI v3.17.2 / Kubernetes 1.36.6 组合通过官方兼容及差异分析、原证据复用和本跳必要补证完成升级验收，见[产品手册的验收依据](./ceph/operations-manual.md#版本与验证边界)。未受影响能力不重复回归，全部适用能力的 GA 要求保持不变；文档检查与客户现场签收另行记录。
