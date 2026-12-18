# MyBackupCli：MySQL 物理备份、增量与 PITR

[返回工具导航](../../README.md) · [源码](../../mysqltools/MyBackupCli.py) · [完整配置模板](../../mysqltools/mybackup.conf.example) · [深入运维手册](../../mysqltools/operations-manual.md)

[完整生产实例：准备、执行、判断与恢复](mybackup-example.md)

面向数据库管理员，通过 XtraBackup、归档 binlog 和受审计的恢复计划保护单个 MySQL 实例。备份读取真实数据文件；恢复会停止目标、替换数据并重放日志。先在隔离实例完成恢复演练，再对生产使用已确认的恢复路径。


阅读导航：

- [选择场景与边界](#选择场景与边界)
- [准备：同时核对实例、文件与启停对象](#准备同时核对实例文件与启停对象)
- [主线：建立全备、增量和日志保护](#主线建立全备增量和日志保护)
- [主线：指定恢复点并生成计划](#主线指定恢复点并生成计划)
- [恢复计划是输出不是客户手写配置](#恢复计划是输出不是客户手写配置)
- [复制拓扑、停机目标与性能参数](#复制拓扑停机目标与性能参数)
- [异常恢复与归档回收](#异常恢复与归档回收)
- [参数与深入依据](#参数与深入依据)

## 选择场景与边界

| 需求 | 配置/命令组合 | 关键限制 |
| --- | --- | --- |
| 单机二进制实例 | topology=standalone、真实 systemd unit、full/incr/binlog | SQL 路径与本机文件一致 |
| 单 MySQL Docker 容器 | mysql_container + 宿主机 bind 路径 | 管理实际 Docker daemon；不用宿主机 mysqld unit |
| 主从或异步双主备份 | primary-replica/dual-primary、各节点独立配置 | 复制线程/坐标检查；不自动选择权威节点 |
| 恢复至历史时刻 | checksum → restore-dry-run → restore + 起止时间 | 停写隔离、完整链与连续 binlog |
| 二进制实例已停机 | offline-restore + 真实 defaults-file | 仅受支持的直接 mysqld systemd 启动路径 |
| 归档保留 | purge + backup-days/binlog-days | 删除不可撤回，先核对所有恢复点依赖 |

当前 MySQL 8.0 深入流程已验证 AMD64、Rocky 8.10/9.8、8.0.33/8.0.46、PXB 8.0.35-36，含二进制单机/主从/异步双主及单容器边界；其它系列需匹配对应 XtraBackup 与其独立验证。Galera、Group Replication、多源复制、跨版本物理恢复、keyring 加密、外置 general tablespace/独立 undo/redo 不属于本文可直接套用流程。

## 准备：同时核对实例、文件与启停对象

使用交付冻结文件，或标准库源码（建议已验证的 Python 3.12）。执行端还需 `mysql`、`mysqlbinlog`、匹配版本的 `xtrabackup` 及解压依赖；原生客户端不随冻结文件自动提供。备份账号按 XtraBackup 权限要求配置，恢复另用具备 SQL 写入、只读管理和本地启停/文件权限的管理员账号。

在目标宿主机读取 SQL 实值、配置文件及实际 service/container。以下以二进制单机为例；socket 和 unit 须来自本机实际安装配置：

```bash
mysql --socket=/data/mysql/mysql.sock -uroot -p -e \
  'SELECT VERSION(),@@server_uuid,@@datadir,@@socket,@@log_bin_basename,@@log_bin_index,@@gtid_mode; SHOW REPLICA STATUS\G'
systemctl cat mysqld.service
mysql --version
mysqlbinlog --version
xtrabackup --version
MyBackupCli --help-config
```

配置必须来自核对后的实值，不能靠目录名推测。容器宿主机路径可能与 SQL 中的容器路径不同，按[挂载核对流程](../../mysqltools/operations-manual.md#物理备份执行位置与路径)建立对应；不要用软链接掩盖错误路径。完整恢复不能在即将被停止的数据库容器内执行。

下面保存为 `/etc/mysql/backup.conf`，先确认目录均属本实例，密码通过受控编辑器填写，文件属执行人、权限 `0600`。正式配置可从完整模板生成，保留其解释字段：

```json
{
  "backup_base": "/backup/mysql-orders",
  "mysql_user": "mysql_backup",
  "mysql_password": "REPLACE_WITH_CONTROLLED_SECRET",
  "mysql_socket": "/data/mysql/mysql.sock",
  "mysql_service": "mysqld.service",
  "mysql_container": "",
  "mysql_datadir": "/data/mysql",
  "mysql_binlog_dir": "/data/mysql-logs",
  "mysql_binlog_prefix": "mysql-bin",
  "mysql_binlog_index": "/data/mysql-logs/mysql-bin.index",
  "mysql_topology": "standalone",
  "xtrabackup_parallel": 4,
  "xtrabackup_compress_threads": 4,
  "xtrabackup_use_memory": "1G",
  "xtrabackup_lock_ddl": "AUTO",
  "mysql_start_timeout_seconds": 0
}
```

生产始终显式 `-c`，省略不会自动读取这个文件。空密码字段会从执行端 `MYSQL_BACKUP_PASSWORD` 取值，两者都空则拒绝；sudo/计划任务不保证继承调用 shell。备份根须独立、不与 data/binlog 重叠，每实例独享。空间预算包括压缩链、工作副本、解压/prepare、恢复数据和保留原目录，不能只按压缩包大小准备。

## 主线：建立全备、增量和日志保护

按备份窗口逐条执行，每步核对退出 0 与完成日志后再继续：

```bash
sudo MyBackupCli full -c /etc/mysql/backup.conf
sudo MyBackupCli incr -c /etc/mysql/backup.conf
sudo MyBackupCli incr -c /etc/mysql/backup.conf
mysql --socket=/data/mysql/mysql.sock -umysql_backup -p -e 'FLUSH BINARY LOGS;'
sudo MyBackupCli binlog -c /etc/mysql/backup.conf
```

全备/增量应有 `.backup_ok`，增量 LSN 连续并归属最近有效全备。失败目录不能作为新基线。`binlog` 只归档已关闭日志；需要刷新权限关闭物理快照坐标所在日志后再归档，不能只看到 full 成功就承诺可恢复到任意时刻。

长期计划按 RPO 分别安排 full、incr、日志关闭和 binlog 归档，保留独立副本；本工具没有 timer install 命令。客户用现有调度系统运行以上公开命令，避免备份、恢复和 purge 相互干扰。长期任务默认每 30 秒输出阶段心跳，查看 `/var/log/mysqlbackup.log`（可由 `MYSQLBACKUP_LOG_FILE` 覆盖）的原生命令进度；心跳存在也不等于数据量在增长。

## 物理恢复：只有全备或全备加增量

源实例和目标实例可以启用 binlog。若备份周期没有归档 binlog，使用 `--physical-only` 恢复物理数据，不填写 binlog 起止时间。该模式只验证并恢复选定的全备和有序增量链，不读取、不重放 binlog。

只有全备时，先确认该日期的全备目录存在且没有增量链：

```bash
sudo MyBackupCli checksum -c /etc/mysql/backup-restore.conf \
  --date "$BACKUP_DATE" --physical-only
sudo MyBackupCli restore-dry-run -c /etc/mysql/backup-restore.conf \
  --date "$BACKUP_DATE" --physical-only
sudo MyBackupCli restore -c /etc/mysql/backup-restore.conf \
  --date "$BACKUP_DATE" --physical-only --confirm-destructive-restore
```

全备加增量时，工具按该全备所属链准备并恢复有序增量：

```bash
sudo MyBackupCli checksum -c /etc/mysql/backup-restore.conf \
  --date "$BACKUP_DATE" --physical-only
sudo MyBackupCli restore-dry-run -c /etc/mysql/backup-restore.conf \
  --date "$BACKUP_DATE" --physical-only
sudo MyBackupCli restore -c /etc/mysql/backup-restore.conf \
  --date "$BACKUP_DATE" --physical-only --confirm-destructive-restore
```

两条路径都要求 checksum 和 restore-dry-run 生成 `status=READY` 计划。正式 restore 只有在 copy-back、目标实例启动并接受 `SELECT 1` 后才输出 `MYSQL RESTORE COMPLETED SUCCESSFULLY!`。成功后仍要读回关键业务数据，并先重新建立一次全备，再继续新的增量或 binlog 周期。

## 主线：指定恢复点并生成计划

在恢复窗口停止应用写入、隔离流量、暂停定时备份和 purge。另建 `/etc/mysql/backup-restore.conf`，与原配置保持路径/实例/topology/backup_base 相同，改用恢复管理员凭据，仍为 `0600`。先选择实际全备日期并保留该链所有依赖：

```bash
: "${BACKUP_DATE:?请设置所选全备的实际YYYY-MM-DD日期}"
sudo MyBackupCli checksum -c /etc/mysql/backup-restore.conf --date "$BACKUP_DATE"
sudo MyBackupCli restore-dry-run -c /etc/mysql/backup-restore.conf --date "$BACKUP_DATE"
sudo cat "/backup/mysql-orders/restore_audit/$BACKUP_DATE/restore.plan.json"
```

核对计划 `status=READY`、full/incr/binlog 都属于选定链，文件完整、坐标连续。restore-dry-run 生成计划，不执行解压、prepare 或真实恢复；不要手改计划绕过拒绝。日期和审计目录以实际 backup_base 为准。

DBA 根据快照坐标、归档 binlog 和事故时间确认重放起点、截止点，统一执行端时区；起点不能随意设为全备开始时间，截止点须避免重放误操作：

```bash
: "${RECOVERY_START:?请设置经binlog核对的重放起点YYYY-MM-DD HH:MM:SS}"
: "${RECOVERY_STOP:?请设置业务确认的截止时间YYYY-MM-DD HH:MM:SS}"
date '+%Y-%m-%d %H:%M:%S %z %Z'
sudo MyBackupCli restore -c /etc/mysql/backup-restore.conf --date "$BACKUP_DATE" \
  --confirm-destructive-restore \
  --binlog-start-time "$RECOVERY_START" --binlog-stop-time "$RECOVERY_STOP"
```

起止时间是执行端 mysqlbinlog 解释的时间，须与事件记录对齐；省略 stop 会重放到归档末尾，不用于有明确事故截止的恢复。工具先复制原始备份到工作副本解压/prepare，随后停实例、确认 SQL 不可用、保存原目录并 copy-back、启库和 PITR。

退出 0 且显示 `MYSQL RESTORE COMPLETED SUCCESSFULLY!` 后，用业务查询检查截止前记录存在、截止后记录不存在、关键表摘要/总额和应用只读查询。未通过读回前不开放写入。恢复后必须新做一次 full，才可继续 incr/binlog；`lock/restore-needs-full` 是新历史保护，不能删除它续旧链。

恢复后的启动等待以 MySQL 接受 `SELECT 1` 为完成条件，不以 `docker start` 或 systemd 返回成功作为完成条件。`mysql_start_timeout_seconds` 默认 `0`，表示持续等待 SQL readiness，适合启动时间随数据量、崩溃恢复和存储性能变化的实例。填写正整数时作为最长等待秒数，超时会失败并禁止恢复成功标记。等待期间查看阶段心跳和 MySQL 原生日志，若容器进入 `exited` 或 systemd 进入 `failed/dead`，工具立即失败。

## 恢复计划是输出，不是客户手写配置

`-c /etc/mysql/backup-restore.conf` 是客户维护的实例配置，`--date` 选择实际全备日期；`restore-dry-run` 校验备份链与所需日志并生成**恢复计划输出**，可能创建审计目录、日志和锁，不是无副作用的参数打印。它不解压或 prepare 备份，也不停库、覆盖数据目录；工作副本的解压和 prepare 在正式恢复阶段执行。不要创建空计划或手改 `status` 绕过校验，也不要将计划当作 `-c` 的输入。

主线 backup_base 为 `/backup/mysql-orders`，所选日期已在同一 shell 设置为 BACKUP_DATE 时，计划路径为：

```bash
: "${BACKUP_DATE:?请设置已选全备的实际YYYY-MM-DD日期}"
sudo python3 -m json.tool \
  "/backup/mysql-orders/restore_audit/$BACKUP_DATE/restore.plan.json"
```

python3 仅用于查看 JSON。计划包含 `date`、`generated`、`full`、`incr`、`binlog_root`、`binlog`、`status`；full 是实际全备目录，incr 是有序增量目录列表，binlog 指已归档日志序列，status=READY 表示计划阶段完成，**不是数据库已经恢复**。应核对：

- date 与选择一致，generated 对应本轮；full/incr 属正确实例和同一条完整链，不能拼其它实例的同日备份。
- 所需 binlog 覆盖计划恢复时间，不能以序号连续推定包含尚未关闭/尚未归档日志。起止时间还须按前节 PITR 规程核对时区与业务边界。
- 计划绑定的配置、备份链和目标身份没有变化。更改目录、目标或恢复点后重新走 checksum/restore-dry-run，不编辑旧计划继续 restore。

正式 restore 完成后，在目标实例分别核对 `@@server_uuid`、业务表和时间点前后标记，按原拓扑决定是否以及如何恢复复制。READY、`.backup_ok` 或一次 checksum 通过，都不能替代这些恢复读回。失败保留计划、审计、原目录和原始备份，按下节处理；不能为了腾空间先删除唯一恢复材料。

## 复制拓扑、停机目标与性能参数

主从两端都显式 `mysql_topology=primary-replica`；异步双主各端用 `dual-primary`，分别配置本地目录和实例。恢复复制节点还需持久 `skip_replica_start=ON`、按现场隔离两端复制及业务，并在 restore 中增加 `--confirm-replication-isolated`。工具只恢复本节点，不自动切主、重接或选择哪端数据为准。

恢复后若重新接到保留了事故后事务的对端，会把那些事务再次带回。要恢复整个系统的历史点，应从已确认权威恢复点重建其它成员，再按[复制重建规程](../../mysqltools/operations-manual.md#从权威恢复点重建一主一从或异步双主)核对 UUID、GTID/上游坐标、双向读回和新备份周期。此步骤不能缩成“恢复成功后 start replica”。

二进制 systemd 实例已停机时，按[离线恢复条件](../../mysqltools/operations-manual.md#已停机的二进制实例如何恢复)填写 `mysql_defaults_file`，在 checksum、restore-dry-run、restore **三步都加** `--offline-restore`。真实 ExecStart 需直接执行 mysqld 并指向该 defaults 文件；容器和自定义 wrapper 不能套用。原配置无法证明安全时停在拒绝点。

### 已停机实例的完整调用

已停机且满足前述离线条件的实例，完整三步调用如下；配置须包含已核实的 mysql_defaults_file，并始终指向同一实例：

```bash
sudo MyBackupCli checksum -c /etc/mysql/backup-restore.conf \
  --date "$BACKUP_DATE" --offline-restore
sudo MyBackupCli restore-dry-run -c /etc/mysql/backup-restore.conf \
  --date "$BACKUP_DATE" --offline-restore
sudo MyBackupCli restore -c /etc/mysql/backup-restore.conf \
  --date "$BACKUP_DATE" --offline-restore --confirm-destructive-restore \
  --binlog-start-time "$RECOVERY_START" --binlog-stop-time "$RECOVERY_STOP"
```

逐步核对摘要和 READY 计划，任何拒绝都停止；最后一条会覆盖数据，仍需隔离、恢复点和业务读回。复制节点在线或离线恢复均在最后一条增加 `--confirm-replication-isolated`，表示管理员已经完成复制/业务隔离，不是让工具替管理员隔离。

在备份窗口需要限制 IO 时，使用以下原生扩展组合：

```bash
sudo MyBackupCli full -c /etc/mysql/backup.conf \
  --native-option xtrabackup-backup=--throttle=100
```

值按实际 XtraBackup 定义和窗口选择，检查日志 `RUN:`、退出码及备份结果。`--help-native` 列出允许/拒绝边界；不要用原生参数覆盖数据目录、凭据、复制坐标和工具保护选项。阶段名为 mysql、mysqlbinlog、xtrabackup-backup/prepare/decompress/copy-back，多参数重复开关，不是任意 shell 字符串。

## 异常恢复与归档回收

| 首个失败位置 | 停步和恢复出口 |
| --- | --- |
| 版本、路径、链、解压/prepare | 尚未覆盖原实例，保留首错，修复输入后重新审计 |
| 停服务后 SQL 仍可用 | 连接对象与启停对象不一致；核对 socket、容器 ID/daemon 或 unit，禁止覆盖 |
| copy-back | 工具尝试回滚原 data/binlog；回滚失败保持停库，按保存目录核对，不能启动半成品 |
| 启库或 PITR | 可能已替换数据、导入部分事务；保持隔离，从完整原始备份重新恢复，不盲目追加重放 |
| 进程中断/连接断开 | 结果未知，先查服务、计划和目录，保存原始日志再决定重试 |

原数据同级 `data.bak_<时间戳>`、外置 binlog 中 `.mysql-bin.before_restore_<时间戳>` 是恢复材料。完成读回、独立副本和恢复点确认后才按变更单回收，排障期间保留。原始备份不在 prepare 中消耗。

常规保留示例：

```bash
sudo MyBackupCli purge -c /etc/mysql/backup.conf --backup-days 15 --binlog-days 30
```

默认 15/30 天，按客户 RPO/追溯要求调整；purge 无预演，会删除过期归档并保护必要全备基线。执行前核对独立副本和所有依赖，不手删某些 mtime 旧的表空间文件。退出码 0/1/130 分别表示成功/失败/中断。

## 参数与深入依据

接管实例时先分别执行 `MyBackupCli --help-config` 和 `MyBackupCli --help-native`，前者用于对照现场配置，后者用于选择备份/恢复阶段原生参数；`MyBackupCli --help`（`-h` 同义）查动作和确认开关。`-c /etc/mysql/backup.conf` 也可写为 `--config /etc/mysql/backup.conf`，不必更换配置内容。

动作只有 full、incr、binlog、checksum、restore-dry-run、restore、purge；公共 `-c/--config` 明确配置，`--date` 选择链，起止时间及两种恢复确认只在对应恢复场景使用。`--help-config` 查全部 JSON 默认/空值规则，`--help-native` 查扩展，`--help` 查命令。并行线程和 prepare 内存属于 XtraBackup，不是 MySQL buffer pool，也不保证固定恢复时长。

官方依据：[PXB 8.0 支持版本](https://docs.percona.com/percona-xtrabackup/8.0/supported-versions.html)、[增量 prepare](https://docs.percona.com/percona-xtrabackup/8.0/prepare-incremental-backup.html)、[copy-back](https://docs.percona.com/percona-xtrabackup/8.0/restore-a-backup.html)、[PITR](https://docs.percona.com/percona-xtrabackup/8.0/point-in-time-recovery.html)。详细配置、容器路径、复制重建和参数路由继续以[深入运维手册](../../mysqltools/operations-manual.md)为专题入口；[维护与回归](../../README.md#维护与新增工具入口)区分产品证据和客户演练。
