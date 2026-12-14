# StarMigrtCli：StarRocks SQL 文件迁移

[返回工具导航](../../README.md) · [源码](../../starrocks/starmigration/StarMigrtCli.py) · [完整专项手册](../../starrocks/starmigration/README.md)

[完整生产实例：准备、执行、判断与恢复](starmigrt-example.md)

将 StarRocks 业务库表导出到单个 SQL 或 gzip 文件，再导入另一集群并自动比较内容。适用于 **StarRocks 3.5.7 普通内表**的停写全量迁移；不提供增量同步、整集群灾备或跨表事务快照。与 StarCli 独立，不需要先安装 StarCli。


阅读导航：

- [按任务选入口](#按任务选入口)
- [准备并检查范围](#准备并检查范围)
- [主线：停写、导出、传输、导入、切换](#主线停写导出传输导入切换)
- [其它常用组合](#其它常用组合)
- [分两次交付结构与数据](#分两次交付结构与数据)
- [细化迁移范围与连接方式](#细化迁移范围与连接方式)
- [异常停止与恢复](#异常停止与恢复)
- [参数参考与官方依据](#参数参考与官方依据)

## 按任务选入口

| 任务 | 参数组合/深入章节 |
| --- | --- |
| 同名库完整迁移 | 下文主线；dump database + output → load input |
| 选表、排除临时对象 | table/exclude-table，可重复并加引号；[选择库表](../../starrocks/starmigration/README.md#三选择库表) |
| 多库/可见业务库 | databases 或 all-databases；exclude-database 限定范围 |
| 目标改名 | 单库 target-database，多库 database-map |
| 结构/数据分开 | schema-only 先导入，data-only 后导入空结构 |
| 大行/长文本 | batch-rows + batch-mib；[窗口与资源](../../starrocks/starmigration/README.md#八大表迁移与窗口规划) |

## 准备并检查范围

执行端能访问所选 FE 的 SQL 端口（默认 9030），有受控文件空间。源码需要 Python 3.9+、`PyMySQL==1.1.2`；固定冻结程序按交付架构/摘要执行。源账号需 SELECT 和元数据可见性，目标需建库/建表/插入和查询权限。目标使用迁移专用新库，源/目标在导出至校验窗口都禁止业务写入和 DDL。

文件、报告和路径都属于执行端，源/目标集群无需互通。密码默认从 `SR_PASSWORD` 读取，未设置会交互询问；自动化优先使用 `--password-file`，文件属执行人且不高于 `0600`，优先于环境变量。需要 TLS 时两个方向各自加 `--ssl-ca /etc/starmigrt/ca.pem`，服务端须已经启用 TLS，并使用匹配证书的主机名；工具验证 CA/主机身份并拒绝明文降级。

以下使用实际可见源库 `sales` 和新目标 `sales_new`。先替换 FE、账号与密码文件，再检查元数据范围：

```bash
StarMigrtCli dump --host source-fe.example.internal --user migration_reader \
  --password-file /etc/starmigrt/source.password \
  --database sales --target-database sales_new --check
```

退出 0 且 `STARMIGRT_CHECK_OK` 表示版本/对象/映射元数据检查通过，不扫描业务行、不生成输出，也不检查目标容量。`--check` 不与 `--output` 同用。

## 主线：停写、导出、传输、导入、切换

暂停所选表的应用写入、导入、DDL、动态分区等变更，等待在途任务完成；保持到目标业务验证和切换结束。不能仅凭只读导出账号或两次行数相等证明源已经停写。

```bash
umask 077
mkdir -p /srv/starmigrt
StarMigrtCli dump --host source-fe.example.internal --user migration_reader \
  --password-file /etc/starmigrt/source.password \
  --database sales --target-database sales_new \
  --output /srv/starmigrt/sales-new.sql.gz
sha256sum /srv/starmigrt/sales-new.sql.gz
```

每条命令分别核对退出码。导出须有 `STARMIGRT_DUMP_OK tables=... rows=... file=... sha256=...`；文件名带 .gz 自动压缩，默认不覆盖。迁移到另一执行机后先核对文件 SHA256 与导出/传输记录一致，再导入：

```bash
StarMigrtCli load --host target-fe.example.internal --user migration_writer \
  --password-file /etc/starmigrt/target.password \
  --input /srv/starmigrt/sales-new.sql.gz
```

load 先完整校验文件和全部目标对象；含结构的文件遇到同名表会在建库/写入前拒绝。顺序执行 SQL，每条 INSERT 独立提交；完成后自动检查列、行数和内容摘要。退出 0 加 `STARMIGRT_LOAD_OK ... verification=content` 后，再执行关键业务查询、检查分区/副本/外部依赖并切流。只有自动行/内容校验还不能签收权限、容量和业务关联。

动态分区表的数据导出会在目标关闭自动分区，按文件末尾注释审阅保留范围后再恢复，防止刚导入的历史分区被删除。活跃 TTL/retention 表的数据迁移会被拒绝，先按专项手册确认支持边界。

## 其它常用组合

```bash
StarMigrtCli dump --host source-fe.example.internal --user migration_reader \
  --password-file /etc/starmigrt/source.password \
  --databases sales audit --exclude-table 'sales.tmp_*' \
  --database-map sales=sales_new --database-map audit=audit_new \
  --batch-rows 500 --batch-mib 4 --output /srv/starmigrt/business.sql.gz
```

模式为 shell 通配符，不是 SQL LIKE；加引号防止 shell 先展开。多个源库不能映到同一目标，映射不改业务字符串。副本默认保持源值，需要适配目标节点数时在含结构导出中显式 `--replication-num N`，单副本不是生产推荐。

结构/数据分两次时，将同一范围导出为 `--schema-only` 和 `--data-only` 两个独立文件，先 load 结构再 load 数据；两个模式互斥，数据模式只接受已有**空且结构一致**的目标表，不能拿来追加/同步现有业务表。源仍须维持一致窗口，完整命令见[专项步骤](../../starrocks/starmigration/README.md#四结构数据和压缩)。

## 分两次交付结构与数据

当客户要求先审阅建表结构、再搬运数据时，使用两份工具生成的文件。客户不需要手写 SQL 或 JSON 元数据。下面仍将 `sales` 迁到隔离的新库 `sales_new`，以没有动态分区和活跃 TTL/retention 的普通内表为例；全过程保持源停写、目标不接业务，每一步确认成功才执行下一步：

1. 导出结构，审阅库映射、表、分区和副本配置。目标不能已有同名表。

```bash
StarMigrtCli dump --host source-fe.example.internal --user migration_reader \
  --password-file /etc/starmigrt/source.password \
  --database sales --target-database sales_new --schema-only \
  --output /srv/starmigrt/sales-new-schema.sql
```

2. 将文件交给目标执行端，核对导出时的 SHA256，再加载结构。

```bash
StarMigrtCli load --host target-fe.example.internal --user migration_writer \
  --password-file /etc/starmigrt/target.password \
  --input /srv/starmigrt/sales-new-schema.sql
```

本步预期 `STARMIGRT_LOAD_OK ... verification=columns`：结构检查通过，**还没有业务数据**。不要据此切流。`--schema-only` 保留自动分区/保留策略定义，不会替客户暂停它们；若实际表含这些配置，DBA 须先按[结构与数据的专项边界](../../starrocks/starmigration/README.md#四结构数据和压缩)核对并暂停目标动态分区及其它自动删分区策略。`--data-only` 不会自动暂停已有目标的调度，活跃 TTL/retention 会被拒绝，不能带着这些配置直接执行下一步。

3. 用完全相同的库映射和表范围导出数据。不要在两次导出间修改源结构。

```bash
StarMigrtCli dump --host source-fe.example.internal --user migration_reader \
  --password-file /etc/starmigrt/source.password \
  --database sales --target-database sales_new --data-only \
  --output /srv/starmigrt/sales-new-data.sql.gz
```

4. 核对传输后的文件摘要，确认目标仍为空表且结构未变，再加载数据。

```bash
StarMigrtCli load --host target-fe.example.internal --user migration_writer \
  --password-file /etc/starmigrt/target.password \
  --input /srv/starmigrt/sales-new-data.sql.gz
```

两次 dump 各须退出 0 并有 `STARMIGRT_DUMP_OK`，两次 load 各须退出 0；最终必须有 `verification=content`，再按主线做业务读回。`--schema-only` 与 `--data-only` 互斥；`--data-only` 不生成结构，也不接受 `--replication-num`，副本配置应在结构阶段决定。文件末尾元数据用于校验，不得手改文件来绕过目标非空或摘要失败；确需改结构时重新评估并生成匹配的导出。

`sha256sum /srv/starmigrt/sales-new-data.sql.gz` 校验的是整个 gzip 文件，与 dump 输出的文件 SHA256 比较；load 的内容验证则针对表内容，两者不能互相替代。任一步失败都保持目标隔离，先查已经提交的对象和数据，按异常章节处理后重做，不能盲目重复第 4 步。

## 细化迁移范围与连接方式

### 选择一个业务子集或全部可见业务库

只迁 sales 中订单相关表、排除临时表时，先用 check 确认模式匹配结果：

```bash
StarMigrtCli dump --host source-fe.example.internal --port 9030 \
  --user migration_reader --password-file /etc/starmigrt/source.password \
  --database sales --table 'orders*' --exclude-table 'orders_tmp*' \
  --target-database sales_new --check
```

范围正确后移除 check，增加 `--output /srv/starmigrt/orders.sql.gz`，仍按主线停写、导出和导入。多次 `--table` 为更多包含模式，exclude-table 再排除匹配项。

- 需要所有可见业务库时，将 `--database sales` 换成 `--all-databases --exclude-database scratch --exclude-database staging`，移除单库 target-database；先 check 并核对完整范围。可见性受账号权限约束，不能据此判断看不到的库不存在。
- 只迁结构时，在完整 dump 命令加 `--schema-only` 并用独立 output 文件；仅数据加 `--data-only`，必须先准备空且结构相同的目标，二者不联用。load 仍由 input 中的库名/映射决定目标。
- 目标有三个适用 BE、希望建表副本设为三时，在含结构的 dump 加 `--replication-num 3`；不在 data-only/load 设置副本。

### 自定义连接、秘密变量和慢查询窗口

下例用于源 FE 已启用 TLS、可信 CA 和匹配主机名均已准备、查询窗口预计超过默认一小时时的预检：

```bash
StarMigrtCli dump --host source-fe.example.internal --port 19030 \
  --user migration_reader --password-env SR_SOURCE_PASSWORD \
  --ssl-ca /etc/starmigrt/source-ca.pem \
  --connect-timeout 30 --query-timeout 7200 --database sales --check
```

- `--password-env SR_SOURCE_PASSWORD` 是变量**名称**，先由秘密系统注入该变量；不写 `$SR_SOURCE_PASSWORD` 当参数值。使用 password-file 时文件优先，避免两个来源指向不同秘密。
- 正式 dump 保留相同连接组合并将 check 换成 output；load 同样支持 `--port`、`--password-env`、`--ssl-ca`、`--connect-timeout`、`--query-timeout`，按目标 FE 的端口、变量和 CA 填写，并使用 `--input /srv/starmigrt/orders.sql.gz`。秒数为正数，连接/查询超时分开控制，不承诺扩大超时就可完成窗口。
- `StarMigrtCli --version` 核对身份，`StarMigrtCli --help` 选 dump/load，`StarMigrtCli dump --help`、`StarMigrtCli load --help` 查具体参数；各级 `-h` 同义，帮助不连数据库。

## 异常停止与恢复

导出失败或正常中断时回收本次 `.partial`，不改源数据；查首错、范围、空间及单行大小，再从稳定源重新导出。batch-rows 默认 500、batch-mib 默认 1，分别限制行数和 UTF-8 语句字节；单行超限会停止，不截断，可评估后提高大小并重导。

导入失败可能已有独立提交的数据，不自动回滚，也不自动删除目标。保持目标隔离，保存首错和原文件，由 DBA 核对本次专用库/表后清理重建为空目标，再完整 load。禁止在部分导入目标上直接重复执行；也不通过 MySQL `--force` 忽略警告/错误。

切换前失败，源仍为权威，可按业务流程恢复源入口；目标已接收新写入后不能直接切回旧源，先保全新增数据。完成或撤销迁移后按资源清单回收临时目标、partial 与文件副本，保留必要 SQL/摘要和变更记录。

## 参数参考与官方依据

连接参数 dump/load 各自指定：host/user 必填，port 默认 9030，password-env 默认 SR_PASSWORD，password-file 优先，ssl-ca，connect-timeout 默认 15 秒、query-timeout 默认 3600 秒。库范围 database/databases/all-databases 三选一；table/exclude-table/exclude-database 可重复。dump 的 output/check、两种模式、库映射、批量和副本设置只在对应场景使用；load 只需连接及必填 input，不在 load 重新指定目标库。全参数及拒绝条件见[专项参数表](../../starrocks/starmigration/README.md#五参数参考)和各级 help，`--version` 核对工具身份。

官方依据：[StarRocks 3.5.7 INSERT](https://github.com/StarRocks/starrocks/blob/3.5.7/docs/en/sql-reference/sql-statements/loading_unloading/INSERT.md)、[SHOW CREATE TABLE](https://github.com/StarRocks/starrocks/blob/3.5.7/docs/en/sql-reference/sql-statements/table_bucket_part_index/SHOW_CREATE_TABLE.md)、[PyMySQL 1.1.2](https://github.com/PyMySQL/PyMySQL/tree/v1.1.2)。千万行样例证明其对应流式处理边界，不承诺客户任意数据量在固定窗口完成。[维护与回归入口](../../README.md#维护与新增工具入口)保留既有专项证据。
