# StarMigrtCli 实例：停写迁移 sales 并核对内容

[使用手册](README.md) · [工具导航](../../README.md)

面向 StarRocks DBA。本例将 StarRocks 3.5.7 的普通内表 sales 导出成 gzip SQL 文件，传到目标执行端，在新库 sales_new 导入并核对内容。它是停写全量迁移，不提供增量同步、整集群灾备或跨表事务快照。

- [范围、窗口和执行端](#1-范围窗口和执行端)
- [准备密码文件并检查范围](#2-准备密码文件并检查范围)
- [停写并导出](#3-停写并导出)
- [交接、导入和切换](#4-交接导入和切换)
- [结构与数据分开交付](#5-结构与数据分开交付)
- [多库、选表和连接调优](#6-多库选表和连接调优)
- [失败恢复及验证边界](#7-失败恢复及验证边界)

## 1. 范围、窗口和执行端

安装已交付冻结程序，或 Python 3.9+ 和 `PyMySQL==1.1.2`。执行机能连对应 FE 的 SQL 端口，默认9030，源/目标集群之间不必互通。文件和密码路径都是**执行机**路径，localhost 也属于执行机。

| 项目 | 本例值，须替换 |
| --- | --- |
| 源 FE / 库 | source-fe.example.internal:9030 / sales |
| 目标 FE / 新库 | target-fe.example.internal:9030 / sales_new |
| 身份 | migration_reader 有导出/元数据权限；migration_writer 有建库表/插入/验证权限 |
| 文件 | `/srv/starmigrt`，足够 SQL/gzip 与交接副本空间 |
| 秘密 | `/etc/starmigrt/source.password`、target.password，0600、属执行人 |

先核对普通内表、分区/副本/自动保留策略和目标节点容量；目标不接业务，同名目标表必须不存在。整个导出至校验/切流窗口，源选定表禁止写入/导入/DDL，等待在途任务完成；不以只读导出账号代替业务停写。

生产跨不可信网络时两端 FE 已启用 TLS，分别准备可信 CA 及与证书匹配的主机名，后续 dump/load 均加 `--ssl-ca /etc/starmigrt/source-ca.pem` 或 target-ca.pem。工具会校验 CA/主机身份并拒绝明文降级；未启用 TLS 的环境不能通过添加一份空 CA 文件解决。

## 2. 准备密码文件并检查范围

在源执行机以授权账户创建受限目录，用交互输入生成密码文件，不把口令放参数/历史：

```bash
umask 077
install -d -m 0700 /etc/starmigrt
mkdir -p /srv/starmigrt
read -rs -p '源StarRocks密码: ' SR_SOURCE_SECRET
printf '\n'
printf '%s\n' "$SR_SOURCE_SECRET" > /etc/starmigrt/source.password
unset SR_SOURCE_SECRET
chmod 600 /etc/starmigrt/source.password
StarMigrtCli --version
StarMigrtCli dump --host source-fe.example.internal --port 9030 \
  --user migration_reader --password-file /etc/starmigrt/source.password \
  --database sales --target-database sales_new --check
```

若执行人没有 /etc 写入权限由管理员先准备目录并授予明确权限；不用 sudo 丢失秘密变量。check 要求 rc=0 和 `STARMIGRT_CHECK_OK`，核对表范围、映射和版本。它不扫描业务行、不生成输出、不检查目标容量；`--check` 与 `--output` 不联用。

## 3. 停写并导出

完成第 1 节停写并登记业务基线后，在源执行机 Bash 创建唯一输出目录：

```bash
umask 077
STARMIGRT_RUN_DIR=$(mktemp -d /srv/starmigrt/sales-XXXXXXXX) || exit 1
StarMigrtCli dump --host source-fe.example.internal --port 9030 \
  --user migration_reader --password-file /etc/starmigrt/source.password \
  --database sales --target-database sales_new \
  --batch-rows 500 --batch-mib 1 --output "$STARMIGRT_RUN_DIR/sales-new.sql.gz"
```

dump 必须退出 0、有 `STARMIGRT_DUMP_OK tables=... rows=... file=... sha256=...`，表/行数与范围符合预期，工具才原子发布完整文件。`.gz` 自动压缩；不手写 SQL 或校验元数据，默认不覆盖文件。记录实际路径、标记与摘要：

```bash
cd "$STARMIGRT_RUN_DIR"
sha256sum sales-new.sql.gz > sales-new.sql.gz.sha256
sha256sum -c sales-new.sql.gz.sha256
```

保留源停写。动态分区表的含数据导出会在目标关闭自动分区，按文件末尾说明审阅恢复方式，避免历史分区被自动删除；活跃 TTL/retention 可能拒绝数据迁移，不能强行忽略，先按[专项边界](../../starrocks/starmigration/README.md#四结构数据和压缩)处理。

## 4. 交接、导入和切换

将 SQL.gz、摘要与本轮范围/业务基线经批准通道交给目标执行机。原导出机也能直接连目标时可用原文件，无需复制。以下在**目标执行机**独立开始，不依赖前文 shell 变量：

```bash
umask 077
install -d -m 0700 /etc/starmigrt
read -rs -p '目标StarRocks密码: ' SR_TARGET_SECRET
printf '\n'
printf '%s\n' "$SR_TARGET_SECRET" > /etc/starmigrt/target.password
unset SR_TARGET_SECRET
chmod 600 /etc/starmigrt/target.password
read -r -p '输入已交付sales-new.sql.gz的绝对路径: ' STARMIGRT_INPUT
: "${STARMIGRT_INPUT:?输入不能为空}"
test -s "$STARMIGRT_INPUT" || exit 1
cd "$(dirname "$STARMIGRT_INPUT")"
sha256sum -c "$(basename "$STARMIGRT_INPUT").sha256"
```

摘要必须与可信交付记录一致。目标库名已经写进导出文件，不在 load 再传 database/target-database。DBA 复核 sales_new 归属、同名表不存在、目标隔离后：

```bash
StarMigrtCli load --host target-fe.example.internal --port 9030 \
  --user migration_writer --password-file /etc/starmigrt/target.password \
  --input "$STARMIGRT_INPUT"
```

load 先完整核对文件与目标对象，再顺序执行 SQL；每条 INSERT 独立提交，不是整文件事务。最后要求 rc=0 和 `STARMIGRT_LOAD_OK ... verification=content`，列/行数/内容摘要都通过，再用应用原有 SQL 核对业务总额、关键记录、关联关系、权限、分区副本和只读请求。

目标未接受新写入前可按计划恢复源入口；目标已有新事务后不直接切回旧源。确认后才切流/放写，并按审阅结果恢复适用动态分区策略。gzip 文件 SHA 仅证明传输一致，不能替代 load 内容校验和业务结果。

## 5. 结构与数据分开交付

这是主线替代路线，不能在已经完整导入的 sales_new 上继续执行。本节使用另一个专用新库 `sales_split`，以**没有动态分区或活跃 TTL/retention**的普通内表为例。两次导出范围/映射完全相同，源从开始到最后验收保持停写/无DDL。若实际有自动分区策略，结构导出会保留定义，必须先暂停目标策略再导数据。

在能访问两端的同一执行机，已按第 2/4 节准备两份密码文件后，创建唯一目录：

```bash
umask 077
mkdir -p /srv/starmigrt
STARMIGRT_SPLIT_DIR=$(mktemp -d /srv/starmigrt/split-XXXXXXXX) || exit 1
StarMigrtCli dump --host source-fe.example.internal --user migration_reader \
  --password-file /etc/starmigrt/source.password \
  --database sales --target-database sales_split --schema-only \
  --output "$STARMIGRT_SPLIT_DIR/schema.sql"
StarMigrtCli load --host target-fe.example.internal --user migration_writer \
  --password-file /etc/starmigrt/target.password --input "$STARMIGRT_SPLIT_DIR/schema.sql"
```

逐条成功，第二条预期 `verification=columns`，此时只有结构，不能切流。核对目标表为空、结构正确后：

```bash
StarMigrtCli dump --host source-fe.example.internal --user migration_reader \
  --password-file /etc/starmigrt/source.password \
  --database sales --target-database sales_split --data-only \
  --output "$STARMIGRT_SPLIT_DIR/data.sql.gz"
StarMigrtCli load --host target-fe.example.internal --user migration_writer \
  --password-file /etc/starmigrt/target.password --input "$STARMIGRT_SPLIT_DIR/data.sql.gz"
```

最终 `verification=content` 与业务读回同时通过。data-only 不是增量追加，拒绝非空/结构不一致目标；不接受 replication-num，副本应在结构阶段决定。跨机交付时每个文件分别沿第 3～4 节校验摘要，不手改元数据绕过拒绝。

## 6. 多库、选表和连接调优

- **只迁选定表：**dump 用 `--database sales --table 'orders*' --exclude-table 'orders_tmp*' --target-database sales_new --check`；模式加引号、是 shell glob 不是 SQL LIKE。核对范围后 check 换 output，正式命令仍保留所有筛选，table/exclude-table 可重复。
- **多库改名：**用 `--databases sales audit --database-map sales=sales_new --database-map audit=audit_new --exclude-table 'sales.tmp_*'` 替换单库/target-database；先 check，再输出唯一文件。目标映射不能多对一，业务字符串不随库名修改。
- **所有可见库：**改为 `--all-databases --exclude-database scratch --exclude-database staging`，移除单库映射，先核对完整清单；不可见不代表不存在。
- **大行：**例如 `--batch-rows 500 --batch-mib 4`；两个上限分别限制行数和 UTF-8 SQL 大小，单行超限会停止，不截断。先测执行机内存、网络和窗口，不能承诺提高上限就更快。
- **副本：**含结构 dump 可加 `--replication-num 3`，先确认目标有效 BE 数量/容量；单副本不是生产推荐。
- **连接/超时：**两方向各自指定 `--port 19030 --connect-timeout 30 --query-timeout 7200`，秒；目标用其真实端口。需 TLS 分别加 source-ca/target-ca 的 ssl-ca，正式执行保留预检相同组合。
- **秘密变量：**可用 `--password-env SR_SOURCE_PASSWORD` 指定变量名（不是变量值）；先由秘密系统注入，load 用目标变量。未指定默认 SR_PASSWORD，password-file 优先，避免两个来源指向不同账号。
- **输出重名：**dump 拒绝覆盖已有文件，没有覆盖开关。改用本轮唯一新目录；不要删除唯一有效导出件来复用文件名。

## 7. 失败恢复及验证边界

check 拒绝时不导出；dump 失败保留首错并核对空间/范围/单行限制，工具回收本次 partial，稳定源重新导出。load 失败可能已提交部分数据，保持目标隔离、保留原文件和首错；DBA 核对专用目标后重建为空，再完整导入，不在部分目标上盲目续跑。

成功后保存 SQL、摘要和业务验收，按客户策略回收临时副本/密码文件；演练专用目标按资源清单回收，不能删除客户业务源。既有 3.5.7/PyMySQL1.1.2 实测覆盖结构/数据/全量、内容摘要与流式大表，另有 TLS 增量验证，不据此承诺跨版本或客户任意容量窗口。

`StarMigrtCli --help` 选任务，dump/load 各有 `--help`/`-h`；全部参数组合见[使用手册](README.md#细化迁移范围与连接方式)。官方依据：[StarRocks 3.5.7 INSERT](https://github.com/StarRocks/starrocks/blob/3.5.7/docs/en/sql-reference/sql-statements/loading_unloading/INSERT.md)、[PyMySQL 1.1.2](https://github.com/PyMySQL/PyMySQL/tree/v1.1.2)。
