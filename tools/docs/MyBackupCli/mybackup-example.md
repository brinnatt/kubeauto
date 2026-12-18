# MyBackupCli 实例：MySQL 全备、增量、binlog 与时间点恢复

[使用手册](README.md) · [工具导航](../../README.md)

面向有 MySQL、Linux 服务和文件系统管理权限的 DBA。本例为二进制单机建立物理备份链，归档已关闭 binlog，生成恢复计划，最后在批准停写窗口恢复并读回。**正式 restore 会停止实例并替换数据**，必须先在隔离同版本实例完成客户自己的恢复演练。

- [固定实例和恢复边界](#1-固定实例和恢复边界)
- [准备完整实例配置](#2-准备完整实例配置)
- [建立可恢复的备份链](#3-建立可恢复的备份链)
- [选恢复点并检查计划](#4-选恢复点并检查计划)
- [正式恢复和读回](#5-正式恢复和读回)
- [容器、复制和离线恢复](#6-容器复制和离线恢复)
- [保留策略与故障出口](#7-保留策略与故障出口)

## 1. 固定实例和恢复边界

本页推荐路线为 Linux amd64、Rocky 8.10/9.8、MySQL 8.0.33/8.0.46、PXB 8.0.35-36 的已验收单机边界。其它 MySQL 系列必须匹配其 XtraBackup 及独立路径，不能跨版本物理 copy-back。加密 keyring、外置 general tablespace/独立 undo/redo、Group Replication、Galera、多源复制不直接套用本页。

命令在真实数据库宿主机执行，需要交付的 MyBackupCli、原生 mysql/mysqlbinlog/xtrabackup 及解压依赖、本地 root 管理权限；冻结文件不内置这些客户端。实例 SQL、磁盘和被启停服务必须指向**同一实例**，SQL 能登录不证明可以安全恢复。

本例值如下，全部从真实实例核对后替换：

| 输入 | 本例值 |
| --- | --- |
| unit / socket | mysqld.service / `/data/mysql/mysql.sock` |
| datadir | `/data/mysql` |
| 外置 binlog / index | `/data/mysql-logs/mysql-bin.*` / `/data/mysql-logs/mysql-bin.index` |
| 独享备份根 | `/backup/mysql-orders`，与 data/binlog 不重叠 |
| 拓扑 | standalone，单机 |

操作前读取真实值并登记恢复所需身份：

```bash
mysql --socket=/data/mysql/mysql.sock -uroot -p -e \
  'SELECT VERSION(),@@server_uuid,@@datadir,@@socket,@@log_bin_basename,@@log_bin_index,@@gtid_mode; SHOW REPLICA STATUS\G'
systemctl cat mysqld.service
mysql --version
mysqlbinlog --version
xtrabackup --version
findmnt --target /backup
df -h /backup /data/mysql /data/mysql-logs
MyBackupCli --help-config
```

每条核对成功才继续，确认 SQL 路径、unit 启动参数和实际挂载一致；备份空间预算包含压缩链、独立副本、解压/prepare 工作副本、恢复数据和原目录保留，不能按压缩大小估算。备份/restore/purge 调度互斥，维护期间停止其它写目录任务。

## 2. 准备完整实例配置

宿主机管理员创建受限目录，配置由受控编辑器维护：

```bash
umask 077
install -d -m 0700 /etc/mysql
```

保存 `/etc/mysql/backup.conf`，虽后缀 conf，内容是 JSON，不允许 shell 注释；每个路径/服务名按第 1 节实值填写：

```json
{
  "backup_base": "/backup/mysql-orders",
  "mysql_user": "mysql_backup",
  "mysql_password": "REPLACE_WITH_BACKUP_ACCOUNT_SECRET",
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

```bash
chmod 600 /etc/mysql/backup.conf
```

DBA 已按对应 PXB 官方权限创建 mysql_backup；JSON 不负责创建账号。生产每次显式 `-c`，省略不会读取本文文件。password 置空时工具读取 `MYSQL_BACKUP_PASSWORD`，sudo/调度不保证继承变量，建议受限配置注入。线程和 prepare 内存应按容量调整，不是 MySQL buffer pool。

恢复另存 `/etc/mysql/backup-restore.conf`：逐项复制本实例路径、backup_base 和 topology，**只把 mysql_user/password 改成受控恢复管理员**（具备 SQL 写入/只读管理权限），权限同为 0600。不能把“恢复到新实例”理解为仅改 socket；改目标涉及服务、datadir、binlog 和备份链身份，必须重新完成第 1 节以及隔离演练。

## 3. 建立可恢复的备份链

以下是不同备份窗口的先后操作，不是要求生产立即无间隔跑三次；第一次演练可按计划插入受控业务标记。每步保存输出与 rc，首错停步：

```bash
sudo MyBackupCli full -c /etc/mysql/backup.conf
sudo MyBackupCli incr -c /etc/mysql/backup.conf
sudo MyBackupCli incr -c /etc/mysql/backup.conf
mysql --socket=/data/mysql/mysql.sock -umysql_backup -p -e 'FLUSH BINARY LOGS;'
sudo MyBackupCli binlog -c /etc/mysql/backup.conf
```

full/incr 退出 0，有 `.backup_ok`；增量 from_lsn/to_lsn 连续且归属选定全备。binlog **只归档已关闭日志**，FLUSH 需要对应权限；归档覆盖到预期恢复时点才满足 RPO，不能只看全备成功。失败目录不作为增量基线。

工具没有 timer install；使用客户已有调度系统按 RPO 安排 full/incr、日志关闭和 binlog 归档，互斥并监控空间。看 `/var/log/mysqlbackup.log` 和阶段心跳；可用 `MYSQLBACKUP_LOG_FILE` 指定受控日志位置。心跳存在不代表数据量持续增长，长时间不前进先查原生命令与 IO。

若需限制备份 IO，经演练确定参数后用：

```bash
sudo MyBackupCli full -c /etc/mysql/backup.conf \
  --native-option xtrabackup-backup=--throttle=100
```

这是替代 full，不必在同一窗口重复。检查日志 RUN、完成标记和链；原生参数查 `MyBackupCli --help-native`，不能覆盖工具控制的数据目录、凭据和复制坐标。

## 4. 物理恢复：没有 binlog 归档

当本次备份只保留全备，或保留了全备及增量但没有归档 binlog 时，使用 `--physical-only`。下面的命令适用于这两种链，`BACKUP_DATE` 必须是已核对的全备日期。工具会使用该全备及其有序增量，跳过 binlog 校验和重放。

```bash
sudo MyBackupCli checksum -c /etc/mysql/backup-restore.conf \
  --date "$BACKUP_DATE" --physical-only
sudo MyBackupCli restore-dry-run -c /etc/mysql/backup-restore.conf \
  --date "$BACKUP_DATE" --physical-only
sudo MyBackupCli restore -c /etc/mysql/backup-restore.conf \
  --date "$BACKUP_DATE" --physical-only --confirm-destructive-restore
```

全备单独存在时，计划中的 `incr` 应为空。全备加增量时，计划中的 `incr` 应按该全备链列出且顺序连续。两种情况下都不填写 `--binlog-start-time` 或 `--binlog-stop-time`。`status=READY` 只表示计划通过，恢复完成仍需看到成功标记、确认 SQL readiness，并读回业务数据。

## 4. 选恢复点并检查计划

本节开始已取得恢复批准：隔离业务入口、暂停所有应用/任务/事件写入、停止备份和 purge 调度，保留原实例及独立备份。记录业务误操作/事故时间和执行机时区，由 DBA 从备份坐标和 binlog 核实恢复范围，不直接复制示例日期。

在宿主机 Bash 交互输入所选全备的**实际日期目录**：

```bash
read -r -p '输入已核对全备日期YYYY-MM-DD: ' BACKUP_DATE
: "${BACKUP_DATE:?全备日期不能为空}"
sudo MyBackupCli checksum -c /etc/mysql/backup-restore.conf --date "$BACKUP_DATE"
sudo MyBackupCli restore-dry-run -c /etc/mysql/backup-restore.conf --date "$BACKUP_DATE"
sudo python3 -m json.tool "/backup/mysql-orders/restore_audit/$BACKUP_DATE/restore.plan.json"
```

三条依次成功，计划含本轮 generated、date、full、有序 incr、binlog_root、binlog、status=READY。核对完整链、正确实例、坐标连续和所需日志覆盖。`restore.plan.json` 是**工具输出**，不是手写输入；不改 READY 或目录来绕过检查。restore-dry-run 会写审计/日志/锁，但不解压/prepare、不停库、不 copy-back。

- checksum 验证归档完整性，不证明事故时点业务正确。
- READY 仅表示计划阶段通过，**数据库尚未恢复**。
- 当前未关闭/未归档的 binlog 不在保护范围；不以编号连续推断事件已覆盖。

## 5. 正式恢复和读回

DBA 根据物理快照坐标、连续归档及业务事故界限确定重放起止；起点不是随意取全备开始时间，stop 必须在不希望重放的事务之前。本文不提供可直接照抄的事故时间。

在第 4 节同一 shell 输入核对后的时点，并登记时区：

```bash
read -r -p '经binlog核对的起点YYYY-MM-DD HH:MM:SS: ' RECOVERY_START
read -r -p '业务确认的截止YYYY-MM-DD HH:MM:SS: ' RECOVERY_STOP
: "${RECOVERY_START:?重放起点不能为空}"
: "${RECOVERY_STOP:?截止不能为空}"
date '+%Y-%m-%d %H:%M:%S %z %Z'
sudo MyBackupCli restore -c /etc/mysql/backup-restore.conf --date "$BACKUP_DATE" \
  --confirm-destructive-restore \
  --binlog-start-time "$RECOVERY_START" --binlog-stop-time "$RECOVERY_STOP"
```

mysqlbinlog 按执行端时间解释时点，需与业务事件/服务端时间对齐。省略 stop 会重放到归档末尾，不适合误操作恢复。工具先复制原链到工作副本解压/prepare，再停实例、验证 SQL 不可用、保留原 data/binlog、copy-back、启库及重放。不要并行启动另一恢复或手工启库。

恢复启动时间不按固定分钟数判断。配置 `mysql_start_timeout_seconds` 默认值 `0` 时，工具持续等待目标 MySQL 接受 `SELECT 1`，直到成功或容器/systemd 明确失败；正整数才表示最长等待秒数。`docker start`、systemd active 和 `copy-back rc=0` 都不能单独作为恢复完成依据。

要求 rc=0 与 `MYSQL RESTORE COMPLETED SUCCESSFULLY!`，随后：

```bash
mysql --socket=/data/mysql/mysql.sock -uroot -p -e \
  'SELECT VERSION(),@@server_uuid,@@read_only,@@super_read_only; SHOW DATABASES;'
```

与记录的实例身份对照，并执行客户的关键表/业务读回：截止前记录存在、截止后误操作记录不存在、总额与关联正确、应用只读查询通过。未通过不开放写入。确认后恢复业务调度，**先新做 full**：

```bash
sudo MyBackupCli full -c /etc/mysql/backup.conf
```

restore 后旧链不能继续 incr/binlog；`lock/restore-needs-full` 是保护，不删除它“解锁”。原始备份没有被 prepare 消耗，按新历史建立保护周期。

## 6. 容器、复制和离线恢复

以下为不同边界的替代路径，先固定实际实例与恢复点：

| 场景 | 必须改变/确认 | 复验要求 |
| --- | --- | --- |
| 单 Docker MySQL | mysql_container 填真实容器名，host data/binlog/socket 与容器挂载一一对应，管理正确 daemon | 停容器后原 SQL 不可用，恢复后挂载和 SQL 身份一致 |
| primary-replica | 两端各自独享配置/备份根，topology=primary-replica | 恢复前复制/业务隔离，持久 skip_replica_start=ON |
| 异步双主 | 各端 topology=dual-primary，DBA 指定权威恢复点 | 事故后事务不能经对端复制回来，先重建其它成员 |
| 已停机二进制实例 | defaults_file 与 unit 直接 mysqld ExecStart 一致，不支持容器/wrapper | checksum/预演/恢复均加 offline-restore |

容器完整路径核对按[宿主机与容器路径规程](../../mysqltools/operations-manual.md#物理备份执行位置与路径)执行，不能在即将被停止的数据库容器内部执行整个恢复。复制恢复仅管理本地节点，`--confirm-replication-isolated` 表示管理员已经完成隔离，不是命令替你隔离；在正式 restore 上追加此参数。后续按[从权威点重建成员](../../mysqltools/operations-manual.md#从权威恢复点重建一主一从或异步双主)核对 UUID/GTID/坐标，不直接 START REPLICA 回连事故后源。

已停机实例满足上述条件时，配置额外字段 `"mysql_defaults_file": "/etc/my.cnf"` 须是真实 unit 使用的文件（路径不符则改实值）。完整替代调用：

```bash
sudo MyBackupCli checksum -c /etc/mysql/backup-restore.conf \
  --date "$BACKUP_DATE" --offline-restore
sudo MyBackupCli restore-dry-run -c /etc/mysql/backup-restore.conf \
  --date "$BACKUP_DATE" --offline-restore
sudo MyBackupCli restore -c /etc/mysql/backup-restore.conf \
  --date "$BACKUP_DATE" --offline-restore --confirm-destructive-restore \
  --binlog-start-time "$RECOVERY_START" --binlog-stop-time "$RECOVERY_STOP"
```

沿用第 4～5 节已核对的日期和时点；每步成功且 READY 才继续。复制节点最后一步再加 confirm-replication-isolated。普通在线实例不加 offline 开关规避 SQL 拒绝。

## 7. 保留策略与故障出口

| 首错阶段 | 动作 |
| --- | --- |
| 路径/版本/链/prepare 拒绝 | 停步保留首错和输入，不改链文件伪造成功 |
| 停 unit 后 SQL 仍可连接 | 启停对象与 SQL 对象不一致，禁止 copy-back，重新核对实例 |
| copy-back 失败 | 核对工具原目录回滚结果，失败则保持停库，不启半成品 |
| 启库/PITR 失败或进程中断 | 数据可能已替换/部分重放，保持隔离，保全现场后从原始完整链重做 |

保留原 `data.bak_<时间戳>`、外置 `.mysql-bin.before_restore_<时间戳>`、审计计划、原始链和独立副本，直到业务读回与恢复负责人确认；不先删唯一恢复材料腾空间。

日常归档到期回收示例（真实删除，无 dry-run）：

```bash
sudo MyBackupCli purge -c /etc/mysql/backup.conf --backup-days 15 --binlog-days 30
```

先核对客户追溯/RPO、独立副本和完整链依赖；保留天数默认15/30并非客户统一标准，不能手工按文件 mtime 拆删链。动作 rc=0/1/130 分别成功/失败/中断。`--config` 同 `-c`，`--date` 选实际全备链；离线帮助 `--help`/`-h`、`--help-config`、`--help-native` 查相应输入，不执行恢复。

既有真实验收覆盖上述 MySQL 8.0/PXB/OS、二进制单机/主从/异步双主、单容器、GTID OFF/ON 和 PITR；8.4 的独立证据不授权跨系列物理恢复。客户自己的库、RPO/RTO 和业务正确性须按本页演练与读回签收。官方依据：[PXB 版本](https://docs.percona.com/percona-xtrabackup/8.0/supported-versions.html)、[增量 prepare](https://docs.percona.com/percona-xtrabackup/8.0/prepare-incremental-backup.html)、[恢复](https://docs.percona.com/percona-xtrabackup/8.0/restore-a-backup.html)、[PITR](https://docs.percona.com/percona-xtrabackup/8.0/point-in-time-recovery.html)。
