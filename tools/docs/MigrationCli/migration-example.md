# MigrationCli 实例：MySQL orders 单库迁移、验收与切换

[使用手册](README.md) · [工具导航](../../README.md)

面向 MySQL DBA 和业务切换负责人。本例把 MySQL 8.0.46 的 orders 迁入独立 8.4.4 实例的空库 orders_new，保留 dump 与审计报告，验收后才切流。工具不冻结源写入，不提供持续增量同步或自动业务回退。

- [准备窗口与目标](#1-准备窗口与目标)
- [完整输入与秘密注入](#2-完整输入与秘密注入)
- [预检、停写和正式迁移](#3-预检停写和正式迁移)
- [读报告并决定是否切流](#4-读报告并决定是否切流)
- [多库和仅结构路线](#5-多库和仅结构路线)
- [按窗口选择可选参数](#6-按窗口选择可选参数)
- [失败、恢复及验证范围](#7-失败恢复及验证范围)

## 1. 准备窗口与目标

在能访问两端数据库的运维机执行，安装冻结程序与匹配路径的 mysql/mysqldump；源码使用 Python 3.12、PyMySQL 1.1.2、cryptography 45.0.5。客户端不是冻结程序内置功能，预检识别版本不等于支持任意升级路径。

| 输入 | 本例值，须替换 |
| --- | --- |
| 源 | mysql-source.example.internal:3306，orders，8.0.46 |
| 目标 | mysql-target.example.internal:3306，orders_new，8.4.4，专用且无对象 |
| 源账号 | migration_reader，拥有全部选定对象的导出/元数据权限 |
| 目标账号 | migration_writer，可建库表、导入及验证 |
| 文件 | 运维机 `/srv/mysql-migration`，含受限配置、dump 和报告 |

DBA 先核对版本、字符集/排序规则、表/视图/触发器/程序对象、DEFINER 和目标容量；准备独立备份及应用切流/回退窗口。默认分表逐表处理，不能提供跨表统一快照；暂停应用、批处理、事件、导入和 DDL，等待在途事务结束，并保持至目标校验/切换结束。只读源账号不能证明业务已停写。

本例使用受控专网、已启用 TLS 的两端。`ssl_mode=REQUIRED` 强制加密，但工具没有贯穿 Python 预检和原生客户端的统一 CA/主机身份验证配置；不适合直接据此签署不可信网络上的服务器身份认证。TLS 失败先诊断，不能降级明文继续。

## 2. 完整输入与秘密注入

在运维机 Bash 中准备目录：

```bash
umask 077
command -v MigrationCli
MigrationCli --guide
mkdir -p /srv/mysql-migration
MIGRATION_RUN_DIR=$(mktemp -d /srv/mysql-migration/orders-XXXXXXXX) || exit 1
mkdir -p "$MIGRATION_RUN_DIR/reports"
printf '本轮目录：%s\n' "$MIGRATION_RUN_DIR"
```

在受控编辑器中把下面完整 JSON 保存为 **`$MIGRATION_RUN_DIR/orders.json` 对应的实际路径**。report_dir 改成刚打印的本轮目录下 reports（JSON 不展开这个 shell 变量），端点与版本也替换为真实值。密码的 `${...}` 是本工具支持的环境引用，保留字面形式：

```json
{
  "options": {
    "per_table": true,
    "compress_dump": true,
    "gtid_mode": "off",
    "ssl_mode": "REQUIRED",
    "max_workers": 2,
    "max_workers_per_target_host": 1,
    "rollback_on_failure": false,
    "report_dir": "/srv/mysql-migration/REPLACE_WITH_THIS_RUN/reports"
  },
  "migrations": [
    {
      "expected_source_version": "8.0.46",
      "expected_target_version": "8.4.4",
      "source": {
        "host": "mysql-source.example.internal",
        "port": 3306,
        "user": "migration_reader",
        "password": "${MYSQL_SOURCE_PASSWORD}",
        "database": "orders",
        "mode": "structure_and_data"
      },
      "target": {
        "host": "mysql-target.example.internal",
        "port": 3306,
        "user": "migration_writer",
        "password": "${MYSQL_TARGET_PASSWORD}",
        "database": "orders_new",
        "mode": "structure_and_data"
      }
    }
  ]
}
```

本节之后保持同一 shell。使用秘密系统注入或交互输入，不启用 shell trace：

```bash
chmod 600 "$MIGRATION_RUN_DIR/orders.json"
python3 -m json.tool "$MIGRATION_RUN_DIR/orders.json"
read -rs -p '源数据库密码: ' MYSQL_SOURCE_PASSWORD
printf '\n'
read -rs -p '目标数据库密码: ' MYSQL_TARGET_PASSWORD
printf '\n'
export MYSQL_SOURCE_PASSWORD MYSQL_TARGET_PASSWORD
```

python3 仅检查 JSON 语法，不能检查目标身份；配置内 report_dir、端点、库名和版本需人工复核。不要把密码写进终端历史或把配置上传工单。

## 3. 预检、停写和正式迁移

```bash
MigrationCli --config "$MIGRATION_RUN_DIR/orders.json" \
  --dry-run --keep-dump-files --exact-row-count
```

本条实际连接源/目标检查版本、权限、对象、空目标及计划，不 dump/import。必须退出 0 且输出端点/库名符合工单；不要用 skip/force 通过拒绝。原生参数在 dry-run 中仅显示计划，不证明外部程序接受。

完成第 1 节停写，记录源关键表行数和业务总额/关联约束。在批准窗口正式运行并保存 rc：

```bash
if MigrationCli --config "$MIGRATION_RUN_DIR/orders.json" \
  --keep-dump-files --exact-row-count \
  >"$MIGRATION_RUN_DIR/console.log" 2>&1; then
  MIGRATION_RC=0
else
  MIGRATION_RC=$?
fi
printf 'MigrationCli退出码=%s\n' "$MIGRATION_RC"
cat "$MIGRATION_RUN_DIR/console.log"
```

长任务在另一终端观察日志；等待导出、导入、验证全部完成。不要在第一个 dump 完成时就切流。保留文件会占空间且包含业务数据，事前预算压缩/未压缩和目标导入的峰值空间。

## 4. 读报告并决定是否切流

工具生成 `migration_report_YYYYMMDD_HHMMSS.json`；这是**输出报告**，不是客户编写的配置。用本轮日志给出的确切路径，在同一 shell 读取：

```bash
read -r -p '输入本轮正式迁移报告的绝对路径: ' MIGRATION_REPORT
: "${MIGRATION_REPORT:?报告路径不能为空}"
python3 -m json.tool "$MIGRATION_REPORT"
```

以下为需检查字段的**节选格式示意**，不是真实现场结果：

```json
{
  "summary": {"dry_run": false, "total": 1, "success": 1, "failed": 0, "exit_code": 0},
  "tasks": [{"status": "completed", "validation": {"passed": true}}]
}
```

同时满足原始 rc=0、报告属于本轮正式执行、summary.dry_run=false、任务数=1、failed=0、任务 completed 和 validation.passed=true；源/目标 host/database 与配置一致。报告不含端口，端口从本轮配置/预检核对。预检报告成功不能冒充迁移完成。

随后用客户原有 SQL/应用验收脚本核对关键表、业务总额和关联、视图/触发器/存储程序、字符集/DEFINER 与权限，测试应用只读请求。新目标未接受写入前，按切流计划开放入口；目标已经有新事务后不能直接切回旧源，须按业务增量保全方案恢复。

验收后 `unset MYSQL_SOURCE_PASSWORD MYSQL_TARGET_PASSWORD`，归档受限报告、确切 dump 路径和摘要，按保留策略清理。保留 dump 不等于已有可用灾备，仍需独立备份。

## 5. 多库和仅结构路线

### 同窗两个库

本节是主线的替代输入，不在单库迁完后重复导入同一目标。两端同上，但本例另设空目标 `orders_batch`、`audit_batch`。保存独立 `/srv/mysql-migration/multi-db.json`（权限 0600），完整内容如下：

```json
{
  "options": {
    "ssl_mode": "REQUIRED", "gtid_mode": "off",
    "max_workers": 2, "max_workers_per_target_host": 1,
    "report_dir": "/srv/mysql-migration/multi-reports", "rollback_on_failure": false
  },
  "migrations": [
    {
      "expected_source_version": "8.0.46", "expected_target_version": "8.4.4",
      "source": {"host": "mysql-source.example.internal", "port": 3306, "user": "migration_reader", "password": "${MYSQL_SOURCE_PASSWORD}", "database": "orders", "mode": "structure_and_data"},
      "target": {"host": "mysql-target.example.internal", "port": 3306, "user": "migration_writer", "password": "${MYSQL_TARGET_PASSWORD}", "database": "orders_batch", "mode": "structure_and_data"}
    },
    {
      "expected_source_version": "8.0.46", "expected_target_version": "8.4.4",
      "source": {"host": "mysql-source.example.internal", "port": 3306, "user": "migration_reader", "password": "${MYSQL_SOURCE_PASSWORD}", "database": "audit", "mode": "structure_and_data"},
      "target": {"host": "mysql-target.example.internal", "port": 3306, "user": "migration_writer", "password": "${MYSQL_TARGET_PASSWORD}", "database": "audit_batch", "mode": "structure_and_data"}
    }
  ]
}
```

```bash
mkdir -p /srv/mysql-migration/multi-reports
MigrationCli -c /srv/mysql-migration/multi-db.json --dry-run \
  --max-workers 2 --max-workers-per-target-host 1 --keep-dump-files --exact-row-count
```

第 2 节秘密变量须仍在当前 shell。核对两个不同目标，停写两库并保持一致窗口后，用相同命令去掉 dry-run。验收任务数必须为 2；一项失败不代表另一项回滚，逐任务核对，保护已成功目标。

### 只验证结构

JSON 中仅将所需任务的 `source.mode` 改为 `structure_only` 并改用新空目标 `orders_ddl_check`，先 dry-run，再正式执行和 DDL/对象核对；不据空表判断数据迁移成功。

没有 JSON 的旧自动化可用如下入口（展开密码可被本机进程参数读取，生产首选前述 JSON）：

```bash
: "${MYSQL_SOURCE_PASSWORD:?请注入源密码}"
: "${MYSQL_TARGET_PASSWORD:?请注入目标密码}"
MigrationCli --source "mysql-source.example.internal:3306:orders:migration_reader:${MYSQL_SOURCE_PASSWORD}" \
  --target "mysql-target.example.internal:3306:orders_ddl_check:migration_writer:${MYSQL_TARGET_PASSWORD}" \
  --structure-only --ssl-mode REQUIRED --dry-run
```

`--structure-only` 仅用于 source/target 连接串入口；JSON 用 source.mode。`-s/-t/-c` 是 source/target/config 的别名。

## 6. 按窗口选择可选参数

以下追加到已审阅的 `MigrationCli -c <实际配置>`，预检与正式执行保持相同参数：

- **整库导出：**`--no-per-table`；改变重试粒度和空间峰值，不替代停写/DDL窗口。CPU 紧张且空间足够可选 `--no-compress`；需要显式列名可加 `--complete-insert`，体积增加。
- **长阶段：**`--dump-timeout 86400 --import-timeout 172800`，秒，先按演练测得时长设置。超时仍可能留下部分目标，不能以无限加大代替诊断。
- **深度校验：**`--exact-row-count --table-checksum` 会增加扫描/锁成本；CHECKSUM TABLE EXTENDED 不保证所有跨版本引擎等价，仍做业务查询。
- **原生客户端：**`--native-option mysqldump=--net-buffer-length=32768 --native-option mysql=--connect-timeout=45`，重复开关路由各阶段；mysql 参数不控制 Python 预检。配置全局/任务 native_options 与 CLI 有合并规则，先查 `MigrationCli --help-native`。
- **保留 DEFINER：**已有目标账号与权限且需保持定义时加 `--no-fix-definer`；默认改为 CURRENT_USER，两者都需核对业务权限。
- **复制材料：**`--replication-target --gtid-mode commented` 仅准备材料，不建复制；`auto/off/on` 依目标 GTID 状态审阅，on 不能盲目用于已有事务目标。
- **报告目录：**`--report-dir /srv/mysql-migration/change-reports` 先建可写目录，用于覆盖本轮输出位置。
- **TLS/版本例外：**REQUIRED 强制加密，PREFERRED 在服务未声明 TLS 时可明文；DISABLED 仅适用明确允许的隔离场景。`--skip-version-check` 只能处理已有兼容证明的特殊 VERSION 字符串，不能新增兼容范围。

**可销毁目标专题：**普通生产迁移保持非空保护。`--force-overwrite` 允许非空目标通过，`--skip-target-empty-check` 完全跳过检查，`--add-drop-table` 在导入删除同名表；`--rollback-on-failure` 会 DROP 整个目标库，不是恢复旧数据。确需这些参数时，先独立备份并证明目标可销毁，按[覆盖与删库场景](README.md#专用可销毁目标有意覆盖或失败后自动删库)单独审批和预演，不能用于本文主线失败后的通用重试。

## 7. 失败、恢复及验证范围

预检失败停在连接/版本/权限/空库问题；dump 失败保持源停写并检查首错/空间；import 或验证失败保持目标隔离，可能已有部分提交。保留报告与原 dump，DBA 确认专用目标后重建空库再完整迁移，不在结果未知的非空库上追加导入。回源只适用于目标尚未接收新写入的窗口。

既有真实证据覆盖 8.0.46→8.4.4→9.2.0 路径、结构/数据、并发、整库/分表、GTID、原生 argv 和失败重试；TLS 另有差异验证。它不证明任意版本方向、任意 SQL 对象或客户业务切换已验收。本文本轮只核对接口/文档，复用相关产品证据。

官方依据：[mysqldump](https://dev.mysql.com/doc/refman/8.0/en/mysqldump.html)、[MySQL 8.4 升级](https://dev.mysql.com/doc/refman/8.4/en/upgrading.html)、[PyMySQL 1.1.2](https://github.com/PyMySQL/PyMySQL/blob/v1.1.2/pymysql/connections.py)。[更多参数场景](README.md#参数组合速查)；`--guide`、`--help-native`、`--help`/`-h` 为独立离线入口。
