# MigrationCli：MySQL 业务库逻辑迁移

[返回工具导航](../../README.md) · [源码](../../mysqltools/MigrationCli.py) · [完整配置模板](../../mysqltools/migration_config.json.example) · [原生参数专题](../../mysqltools/operations-manual.md#迁移任务中的使用)

[完整生产实例：准备、执行、判断与恢复](migration-example.md)

用于从源 MySQL 通过 mysqldump 导出结构/数据，在目标导入并生成校验报告。支持单库或多库任务、分表/整库和并发限制。它不会冻结业务写入，不提供持续增量同步、自动切流或复制拓扑管理。


阅读导航：

- [按迁移目标选组合](#按迁移目标选组合)
- [准备：迁移窗口、凭据与客户端](#准备迁移窗口凭据与客户端)
- [主线：一个库从预检到切换](#主线一个库从预检到切换)
- [读取迁移报告决定能否切换](#读取迁移报告决定能否切换)
- [多库与资源控制](#多库与资源控制)
- [仅结构、GTID 与深度校验](#仅结构gtid-与深度校验)
- [失败处理与高风险组合](#失败处理与高风险组合)
- [参数组合速查](#参数组合速查)
- [官方依据与维护](#官方依据与维护)

## 按迁移目标选组合

| 任务 | 推荐选择 |
| --- | --- |
| 一次性完整迁库 | JSON 单任务 + 空目标 + dry-run + 停写全量 + 验证 |
| 多业务库同窗迁移 | migrations 多任务 + max-workers + 每目标主机限并发 |
| 新版本兼容预演 | 独立目标 + source.mode=structure_only，再完整演练 |
| GTID 复制目标准备 | replication-target + gtid-mode；由 DBA 单独处理复制坐标与连接 |
| 排查大库/客户端问题 | keep-dump-files + 报告目录 + 实际阶段 native-option |

当前业务回归版本为 MySQL **8.0.46、8.4.4、9.2.0**，以所属迁移路径证据为准；识别其它 VERSION 字符串不证明该路径已验收。MySQL 官方升级/降级限制仍适用，逻辑导入也不能消除语法、字符集、排序规则和程序对象差异。

## 准备：迁移窗口、凭据与客户端

在能访问源/目标 TCP 端口的运维执行端运行；localhost 是执行端自身。源码建议 Python 3.12 虚拟环境，固定 `PyMySQL==1.1.2`、`cryptography==45.0.5`；冻结程序包含 Python 依赖，仍需匹配路径的原生 mysql/mysqldump 客户端。工具预检会核对版本和策略，不能用 skip-version-check 替代兼容准备。

源账号需有导出及元数据读取权限，目标账号需建库/建表/导入和验证权限。目标使用本次专用空库，不与生产已有同名业务混用。预留未压缩/压缩 dump、报告和目标数据的峰值空间，备份源数据并明确业务切换/回退负责人。

分表迁移默认开启，库内逐表处理；不提供跨所有表的统一业务快照。应用、批处理、事件和 DDL 必须在约定窗口暂停，直到目标校验与切流完成。跨表一致性由这个窗口和业务验证保障，不能仅以单表 COUNT 相等判断。

## 主线：一个库从预检到切换

在受控执行目录保存 `orders-migration.json`，权限 `0600`；域名、版本前缀、库名和账号替换为资产实值。密码字段引用环境变量，避免放在命令历史中：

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
    "report_dir": "/srv/mysql-migration/orders-reports"
  },
  "migrations": [
    {
      "expected_source_version": "8.0.46",
      "expected_target_version": "8.4.4",
      "source": {
        "host": "mysql-source.example.internal", "port": 3306,
        "user": "migration_reader", "password": "${MYSQL_SOURCE_PASSWORD}",
        "database": "orders", "mode": "structure_and_data"
      },
      "target": {
        "host": "mysql-target.example.internal", "port": 3306,
        "user": "migration_writer", "password": "${MYSQL_TARGET_PASSWORD}",
        "database": "orders_new", "mode": "structure_and_data"
      }
    }
  ]
}
```

环境凭据由秘密系统注入或在当前受控 shell 交互读取；不要启用 shell trace。`ssl_mode` 同时控制 Python 预检与原生客户端：REQUIRED 必须使用 TLS，服务端不支持时在发送认证前拒绝；PREFERRED 优先使用 TLS，服务端未声明支持时允许明文；DISABLED 使用明文。这三种模式均不提供统一的 CA/主机身份验证，不能把加密等同于已验证服务器身份。本文主线在受控专网使用；需要跨不可信网络时，先单独验证两条连接的 TLS、CA、身份及拒绝降级条件，当前 CLI 没有统一的 CA/身份校验参数组合。

```bash
umask 077
mkdir -p /srv/mysql-migration/orders-reports
read -rs -p '源密码: ' MYSQL_SOURCE_PASSWORD
export MYSQL_SOURCE_PASSWORD
read -rs -p '目标密码: ' MYSQL_TARGET_PASSWORD
export MYSQL_TARGET_PASSWORD
MigrationCli -c orders-migration.json --dry-run --keep-dump-files
```

dry-run **实际连接两端**并执行预检，但不 dump/import；查看识别的版本、源/目标库、空库判断和将执行的命令。它不证明 native 参数已被真实导出/导入进程接受。任何检查失败就在这里停止，不加覆盖/跳过参数继续。

完成业务停写和最终源端核对后：

```bash
MigrationCli -c orders-migration.json --keep-dump-files --exact-row-count
```

等待导出、导入和验证完成，逐阶段观察日志与报告。退出 0、审计 JSON `summary.failed=0`、每任务 `status=completed`，数据任务 `validation.passed=true` 才算工具流程成功。随后核对业务总额/关联、视图/程序对象、权限和应用查询，确认字符集/DEFINER 处理符合预期，再切换流量。

目标未接受新写入前，失败可保持目标隔离并恢复源业务入口。切换后目标已经有新事务时，不直接切回旧源，应按业务增量处理/回退方案保全这些数据。完成后 `unset MYSQL_SOURCE_PASSWORD MYSQL_TARGET_PASSWORD`，按保留策略回收含业务数据的 dump；keep-dump-files 保留的文件不会因退出 shell 消失。

## 读取迁移报告，决定能否切换

`-c orders-migration.json` 是前面由客户准备的**输入配置**；`--report-dir` 是工具写结果的目录。完成后生成 `migration_report_YYYYMMDD_HHMMSS.json`，客户不需要手写报告。记录本轮日志给出的实际文件，不用“目录中最新文件”代替本轮身份；多任务或多轮共用目录时容易误读。

例如本轮日志登记的文件为下面路径时，在运维执行端读取（时间戳替换为实值；查看工具需 python3）：

```bash
python3 -m json.tool \
  /srv/mysql-migration/orders-reports/migration_report_20261207_100000.json
```

下面仅摘出**正式单任务成功报告的判断字段，数值为示意**；真实报告还含端点、版本、兼容策略及验证细节：

```json
{
  "summary": {
    "dry_run": false,
    "total": 1,
    "success": 1,
    "failed": 0,
    "exit_code": 0
  },
  "tasks": [
    {
      "status": "completed",
      "validation": {"passed": true}
    }
  ]
}
```

切换前按顺序核对：

1. 保存 MigrationCli **自身退出码**，必须为 0；再看报告，不能用查看文件命令的 `$?` 代替。
2. 报告源/目标的 `host`、`database` 与变更单相符；报告不包含端口，端口应从本轮配置和预检记录核对。确认 `summary.dry_run=false`、任务总数与本轮计划一致。预检报告即使成功也不证明迁移完成。
3. 每个预期任务都 completed，数据迁移任务 validation.passed 为 true；不是只看汇总 success。仅结构任务仍须核对 DDL，不以空表行数证明数据已迁。
4. 独立比较关键业务查询、关联关系和应用只读验证，明确切流后的写入归属，再切换入口。

任务失败时先看该任务的 `error`；若出现 `rollback`，核对是否已删除目标库或回收失败，不推测现场仍完整。报告缺失、任务数不符或进程被中断均按结果未知处理，保持目标隔离。报告可能包含端点、库表和错误信息，按受限运维材料归档；`--keep-dump-files` 留下的 SQL 另按业务数据保护。

## 多库与资源控制

在 migrations 中加入其它独立任务，每个目标 host/port/database 组合唯一。源/目标与上述配置同形，单任务 options 可覆盖全局。生产建议先保持每目标主机并发为 1，实测后再提高：

```bash
MigrationCli -c multi-db.json --dry-run \
  --max-workers 2 --max-workers-per-target-host 1
MigrationCli -c multi-db.json \
  --max-workers 2 --max-workers-per-target-host 1 --keep-dump-files
```

`multi-db.json` 是按上述结构扩展并审阅的完整文件，不是随工具自带的文件。max-workers 默认 2，上限 min(CPU,8)；增加任务并发不会把同一库内分表变成并行。dump/import 超时默认 86400/172800 秒，可按已测窗口设置 `--dump-timeout/--import-timeout`。关闭压缩会增加磁盘量；关闭 per-table 改成整库导出，需要重新评估一致性、空间和失败重试成本。

## 仅结构、GTID 与深度校验

仅结构：在单任务 JSON 的 `source.mode` 设为 `structure_only`（target 同步标明用途），使用独立空库。CLI `--structure-only` **只对 -s/-t 模式有效**，不会改写 JSON 中的 source.mode。先让目标接受 DDL 并核查对象，再设计完整迁移；不要向已创建结构的目标直接重跑完整迁移并跳过非空检查。

GTID：普通独立迁库用 off 或 auto；auto 对普通任务选 OFF，对 replication-target 选 COMMENTED。on 会写 SET GTID_PURGED，可能与目标既有集合冲突；commented 仅保留注释给 DBA 审核。`--replication-target` 不会建立复制通道，也不自动保证用于复制的跨表快照和坐标一致，不能把迁移成功当作 replica 已同步。

校验：`--exact-row-count` 增加精确 COUNT 成本；默认大表可能依赖 information_schema 估算。需要内容校验时评估 `--table-checksum`，它执行 CHECKSUM TABLE EXTENDED、增加扫描和锁影响，不是任意跨版本/存储引擎的业务等价性证明。业务账目与跨表约束仍需核对。

原生参数示例：

```bash
MigrationCli -c orders-migration.json --dry-run \
  --native-option mysqldump=--net-buffer-length=32768 \
  --native-option mysql=--connect-timeout=45
```

正式迁移需保留相同参数并去掉 dry-run；mysql 选项只作用于目标导入客户端，不改变 PyMySQL 预检。全局 options.native_options 与单任务同名字段按命令覆盖，任务空数组清除继承，CLI 随后追加到所有任务。回退参数需检查这三层，详见[路由专题](../../mysqltools/operations-manual.md#迁移任务中的使用)。

## 失败处理与高风险组合

| 现象 | 处理 |
| --- | --- |
| 预检连接/版本/目标非空失败 | 检查目标身份、客户端和空库前提，保留拒绝，不跳过 |
| dump 失败 | 源通常未改，查权限/DDL/空间；先确认停写，再从完整一致窗口重新导出 |
| import 或验证失败 | 目标可能部分写入；保留报告和 dump，隔离目标，确认是本次专用库后由 DBA 重建空库再迁 |
| 进程中断或目标断联 | 状态未知，查目标对象和报告；不能直接对非空目标重试 |
| 多库仅部分成功 | 按报告逐任务核对，保护成功目标；为失败任务生成明确的新配置和恢复窗口 |

`--force-overwrite`、`--skip-target-empty-check`、`--add-drop-table` 可能覆盖/删除现有目标；`--rollback-on-failure` 会 DROP 目标库。它们不能作为一般重试组合。确需使用前先独立备份目标、确认完全专用，并审阅最终选项；本文主线均保留非空保护和失败目标供排查。

## 参数组合速查

### 小型单库、仅验证结构：不用 JSON 的入口

已有自动化按单库连接串调用时，格式为 `host:port:database:user:password`。下面从已注入的秘密变量读取，先预检：

```bash
: "${MYSQL_SOURCE_PASSWORD:?请先注入源密码}"
: "${MYSQL_TARGET_PASSWORD:?请先注入目标密码}"
MigrationCli --source "mysql-source.example.internal:3306:orders:migration_reader:${MYSQL_SOURCE_PASSWORD}" \
  --target "mysql-target.example.internal:3306:orders_ddl_check:migration_writer:${MYSQL_TARGET_PASSWORD}" \
  --structure-only --ssl-mode REQUIRED --dry-run
```

`--source/--target` 可短写为 `-s/-t`，`--config` 可短写为 `-c`。展开的连接串可能被本机进程参数读取，生产首选前面的受限 JSON；不要把实际密码直接写入历史。password 的第 5 段起允许冒号，复杂输入仍用 JSON。结构审阅通过后去掉 dry-run 会真实建对象；完成 DDL 核验后回收该专用预演库。

### 大库窗口、归档可读性与内容验证

在主线 `-c orders-migration.json` 后按窗口添加以下组合，并先 dry-run，再在停写窗口正式迁移：

- 需要整库导出而非逐表：`--no-per-table`。同库整体由一个 dump 处理，失败重试粒度、空间峰值与默认分表不同；不是自动获得对非事务表或 DDL 的一致性保护。
- 导出存储/传输通道已有压缩且执行机 CPU 紧张：`--no-compress`；先确认未压缩文件有足够空间。
- 希望 SQL INSERT 显式包含列名便于审阅：`--complete-insert`；会增加文件体积，不自动兼容不同目标表结构。
- 已根据演练测得最长阶段耗时：`--dump-timeout 86400 --import-timeout 172800`，单位秒，正数；超时后按失败目标处理，不能只拉长超时掩盖卡住。
- 为变更单独留存报告：`--report-dir /srv/mysql-migration/change-20261206`，先建可写受控目录；与 `--keep-dump-files` 配合保留问题输入。
- 小到中型表需要更严格比对：`--exact-row-count --table-checksum`，分别是精确行数和 CHECKSUM TABLE EXTENDED；先评估扫描/锁成本，结果仍结合业务查询判定。
- 有意保留源 DEFINER，且目标账号及权限已按清单准备：`--no-fix-definer`；默认会改为 CURRENT_USER，关闭后可能因账号缺失或权限失败，必须核对视图、触发器、存储程序。

### 复制目标、TLS 策略与已知版本例外

这些设置同样放在 `-c <已审阅任务>.json` 后，不直接修改源/目标身份：

- 为 DBA 准备复制数据材料：`--replication-target --gtid-mode commented`；保留 GTID 注释供审阅，工具不接复制。`--gtid-mode auto` 会按是否 replication-target 自动选择；普通迁库可显式 `--gtid-mode off`，目标 GTID 集合已核实可接纳时才用 `--gtid-mode on`。
- 专网中要求 Python 预检及原生客户端均使用加密：`--ssl-mode REQUIRED`。`PREFERRED` 在服务端不支持 TLS 时允许明文；Python 连接已开始 TLS 握手后若失败，会停止，不重试明文。只有明确无需 TLS 的隔离环境才用 `DISABLED`；这些选项不能代替 CA 与主机身份校验。
- 已在匹配版本的隔离目标证明路径可用，但服务端特殊 VERSION 后缀触发版本检查时，先记录真实版本和兼容依据，才考虑 `--skip-version-check --dry-run`。这个开关只跳过版本门禁，其它保护仍生效；预检成功不新增该版本 GA。

### 专用可销毁目标：有意覆盖或失败后自动删库

适用于客户明确把目标当作可重建临时环境、有独立恢复材料且与其它业务隔离的任务。优先重建空库沿用主线；若流程确需覆盖，在专用 JSON 中固定目标后先运行 `MigrationCli -c disposable-target.json --force-overwrite --add-drop-table --dry-run`，核对端点/库名及 dump 计划，再在批准的窗口去掉 dry-run。

- `--force-overwrite` 允许非空目标通过检查；`--add-drop-table` 在导出 SQL 加 DROP TABLE，导入会删除同名表并重建。组合不代表能清除目标里源端没有的多余对象，也不提供事务回退。
- 如果受控流程必须完全跳过非空检查，可用 `--skip-target-empty-check` **替换** force-overwrite；它只跳检查，不自动清空目标、也不解决对象冲突。通常无需两者同用。
- 专用临时目标希望任一任务失败后删除该任务整个目标库时，加 `--rollback-on-failure`；这会执行 DROP DATABASE，包含可能原先就有的对象，名称虽叫 rollback 却不是恢复旧数据。不能用于必须保留现场的生产目标。
- 上述任一开关都不能用于修复“连错目标”“结果未知”或源未停写。正式执行失败后按报告核对目标状态，再从独立恢复材料恢复或重建，禁止追加导入碰运气。

首次选参数可先执行 `MigrationCli --guide` 看 JSON 层级及完整流程，执行 `MigrationCli --help-native` 看原生扩展限制，`MigrationCli --help`（`-h`）查当前语法；这些离线入口不和迁移命令混用。

| 参数域 | 默认与选择 |
| --- | --- |
| 配置/连接 | `-c/--config` 与 `-s/--source -t/--target` 两种入口；CLI 连接格式见 guide，生产优先 JSON+环境秘密 |
| 模式 | structure-only（仅 -s/-t）、no-per-table、no-compress、complete-insert、keep-dump-files |
| 并发/超时 | max-workers、max-workers-per-target-host、dump-timeout、import-timeout，按执行端及目标 IO 测量 |
| GTID/TLS | gtid-mode auto/off/on/commented、replication-target、ssl-mode DISABLED/PREFERRED/REQUIRED，默认 auto/PREFERRED |
| 保护/对象 | add-drop-table、force-overwrite、skip-target-empty-check、rollback-on-failure；no-fix-definer 关闭默认 CURRENT_USER 改写 |
| 验证/报告 | exact-row-count、table-checksum、report-dir（默认 ./logs）、skip-version-check（不能证明兼容） |
| 帮助/扩展 | dry-run、guide、help-native、native-option、help；先查 guide 中全局/任务/CLI 合并规则 |

## 官方依据与维护

参见 [MySQL 8.0 mysqldump](https://dev.mysql.com/doc/refman/8.0/en/mysqldump.html)、[MySQL 8.4 升级](https://dev.mysql.com/doc/refman/8.4/en/upgrading.html)、[GTID](https://dev.mysql.com/doc/refman/8.0/en/replication-gtids.html)、[PyMySQL 1.1.2 连接实现](https://github.com/PyMySQL/PyMySQL/blob/v1.1.2/pymysql/connections.py)。既有完整 guide 由 `MigrationCli --guide` 离线输出；[维护与回归](../../README.md#维护与新增工具入口)定位对应能力和证据，不承诺未经现场测量的容量或 RTO。
