# MyLogiBackupCli 实例：orders 每日 SQL 备份与隔离恢复

[使用手册](README.md) · [工具导航](../../README.md)

面向 MySQL DBA 和 Linux 运维。本例设置无明文命令行口令的 login-path，完成一次 orders/audit 备份、校验并恢复到隔离实例，再安装相同参数的每日 systemd 计划。备份成功和 timer 安装成功是不同结果，最终需有真实归档及恢复读回。

- [准备执行端和范围](#1-准备执行端和范围)
- [设置凭据与第一次备份](#2-设置凭据与第一次备份)
- [归档交接和隔离恢复](#3-归档交接和隔离恢复)
- [安装与验收每日任务](#4-安装与验收每日任务)
- [调整参数和非默认环境](#5-调整参数和非默认环境)
- [故障处理与实测边界](#6-故障处理与实测边界)

## 1. 准备执行端和范围

在 root 管理的宿主机执行，默认客户端 `/usr/local/bin/{mysql,mysqldump,mysql_config_editor}` 已安装。mysql/mysqldump 的主次版本必须与目标服务端相同，本文以已验收 MySQL 8.0.46 为例；8.4.4/9.2.0 用各自客户端及对应交付范围。MariaDB 客户端不能替代。

源码仅用 Python 3.8+ 标准库；冻结程序也需要上述客户端。`/backups` 必须是**独立真实挂载点**，不能只是根盘新目录；容量包含未压缩 SQL、压缩包、回读和历史范围。工具容器可手工备份，但无真实 systemd 时不使用 timer。

| 项目 | 本例输入/默认，需核对 |
| --- | --- |
| 数据库端点 | 192.0.2.21:3306，替换为真实 IPv4 |
| 备份账号 | mysql_backup，已具备 mysqldump 所需权限 |
| 备份范围 | orders 和 audit，检查所有表引擎/DDL窗口 |
| 本地凭据 | root 的 `/root/.mylogin.cnf`，0600 |
| 备份根/日志 | `/backups` / `/var/log/mysql_backup.log` |
| timer 程序 | `/usr/local/bin/MyLogiBackupCli`，已核对制品摘要 |

```bash
command -v MyLogiBackupCli
MyLogiBackupCli --version
findmnt --mountpoint /backups
df -h /backups
/usr/local/bin/mysql --version
/usr/local/bin/mysqldump --version
```

核对挂载来源、容量、程序身份，任一不满足停在此处。mysqldump 的 single-transaction 不隔离 DDL，非 InnoDB 表另有一致性限制；安排 ALTER/DROP/RENAME/TRUNCATE 禁止窗口及非事务表策略，不仅靠“工具成功”证明跨表一致。

## 2. 设置凭据与第一次备份

由 DBA 在真实数据库预先创建最小权限账号，工具不会创建数据库用户。在宿主机交互录入口令，不写命令历史：

```bash
sudo MyLogiBackupCli setup-login --host 192.0.2.21 --port 3306 \
  --user mysql_backup --login-path mysql-backup
```

必须退出 0 且 `MYSQL_BACKUP_LOGIN_PATH_OK` 的端点/账号正确；确认凭据文件属 root、权限 0600。随后完整复用范围/压缩选项：

```bash
sudo MyLogiBackupCli preflight --login-path mysql-backup \
  --database orders audit --compression gz
sudo MyLogiBackupCli backup --login-path mysql-backup \
  --database orders audit --compression gz
```

第一条 rc=0、`MYSQL_BACKUP_PREFLIGHT_OK`，核对最终 databases、版本、空间。preflight 会创建/设为0700的实例目录并写日志，不是纯打印。第二条 rc=0、`MYSQL_BACKUP_OK archive=... scope=... sha256=...`，记录真实 archive 路径和 scope。

归档路径默认 `/backups/mysql-<host>_<port>-backups/`；程序先生成临时 SQL，再压缩、回读验证、原子发布成功包。每个相同 scope **最多保留3个成功归档，按数量而非天数**。切换范围会产生不同 scope，总空间另监控；长期留档须在后续轮换前转存独立存储。

## 3. 归档交接和隔离恢复

工具没有 restore 子命令。DBA 先准备**全新、隔离、可销毁的同兼容版本恢复实例**；绝不对业务源恢复。dump 包含 CREATE DATABASE/USE 等库级语句，给 mysql 加另一个默认库名不能防止写进 SQL 指定的库；账号库也可能在其它范围中被导出，导入前审阅范围。

在备份机 Bash 从本轮完成日志填入真实归档路径，计算**整个归档**的交接摘要：

```bash
read -r -p '输入MYSQL_BACKUP_OK给出的归档绝对路径: ' ARCHIVE
: "${ARCHIVE:?归档不能为空}"
test -s "$ARCHIVE" || exit 1
cd "$(dirname "$ARCHIVE")"
ARCHIVE_NAME=$(basename "$ARCHIVE")
sha256sum "$ARCHIVE_NAME" > "$ARCHIVE_NAME.sha256"
sha256sum -c "$ARCHIVE_NAME.sha256"
```

将包和摘要经受控通道交给恢复机，保存备份时的业务核对基线。`MYSQL_BACKUP_OK` 的 sha256 和包内摘要针对 SQL 内容，不是 tar 文件；两种校验各司其职。

在恢复机 Bash 输入交付到该机的归档实值，使用唯一空目录：

```bash
umask 077
read -r -p '输入恢复机上归档绝对路径: ' ARCHIVE
: "${ARCHIVE:?归档不能为空}"
cd "$(dirname "$ARCHIVE")"
ARCHIVE_NAME=$(basename "$ARCHIVE")
sha256sum -c "$ARCHIVE_NAME.sha256"
mkdir -p /srv/mysql-restore-check
MYLOGI_RESTORE_DIR=$(mktemp -d /srv/mysql-restore-check/run-XXXXXXXX) || exit 1
tar -tf "$ARCHIVE"
```

摘要 OK、rc=0，且 tar 清单仅含本次 SQL 与同名摘要、没有绝对/越界路径后，才继续：

```bash
tar -xf "$ARCHIVE" -C "$MYLOGI_RESTORE_DIR"
read -r -p '输入刚才清单中单个SQL文件名（不含目录）: ' SQL_NAME
: "${SQL_NAME:?SQL文件名不能为空}"
cd "$MYLOGI_RESTORE_DIR"
test -s "$SQL_NAME" || exit 1
sha256sum -c "$SQL_NAME.sha256"
```

不要用通配符选多个恢复点，也不将旧 SQL 混在此目录。包内 `.sha256` 是工具输出，不能自行改成新摘要绕过错误。

在恢复机以同一个 root 身份，通过原生客户端设置独立恢复登录路径，填写**真实隔离目标**（以下 IPv4 是占位，须替换）：

```bash
sudo /usr/local/bin/mysql_config_editor set --login-path=mysql-restore-check \
  --host=192.0.2.22 --port=3306 --user=restore_admin --password
sudo /usr/local/bin/mysql --login-path=mysql-restore-check -e \
  'SELECT VERSION(),@@hostname,@@port,@@server_uuid;'
```

确认输出绝不是源实例，审阅 SQL 范围和隔离目标已有内容。校验正确后由原生客户端导入：

```bash
sudo /usr/local/bin/mysql --login-path=mysql-restore-check < "$MYLOGI_RESTORE_DIR/$SQL_NAME"
```

不加 `--force` 忽略 SQL 错误。rc=0 后运行客户业务验收 SQL，对照备份窗口的关键表行数/摘要/总额、程序对象及应用只读请求；仅导入命令成功不签业务可恢复。失败会有部分数据，保持隔离并保留首错，DBA 重建明确可销毁目标后从头导入。

## 4. 安装与验收每日任务

回到**备份宿主机**。手工备份已成功并完成上述恢复验证后，使用同一参数装 timer，例为宿主机本地 02:30：

```bash
sudo MyLogiBackupCli timer install --at 02:30 \
  --exec-path /usr/local/bin/MyLogiBackupCli \
  --login-path mysql-backup --database orders audit --compression gz
sudo systemctl cat mysql-logi-backup.service mysql-logi-backup.timer
sudo MyLogiBackupCli timer status
```

须有 `MYSQL_BACKUP_TIMER_INSTALLED`、`MYSQL_BACKUP_TIMER_OK`；unit ExecStart 指向正确程序、登录路径、两库范围、gz，定时按宿主机时区。Persistent=true 可能在错过时刻后补跑，维护窗口需考虑这份负载。

“已安装/active”不等于已经执行过。第一次实际触发后检查：

```bash
sudo systemctl status mysql-logi-backup.service mysql-logi-backup.timer
sudo journalctl -u mysql-logi-backup.service --since today
```

必须有本次触发的实际 `MYSQL_BACKUP_OK`、新归档、摘要及 service 成功结果。status 中一次性 service 完成后 inactive 可以正常，关键看本次执行 rc 与归档，不只看进程常驻。

修改计划重新 install，**再次提供全部参数**，不继承上一次手工命令；回退也是按原验收参数重新安装。暂停/退役计划：

```bash
sudo MyLogiBackupCli timer remove
```

确认命令退出 0 并输出 `MYSQL_BACKUP_TIMER_REMOVED`。用 `sudo systemctl list-timers --all mysql-logi-backup.timer` 核对列表中已无该任务。如移除时备份正在执行，可用 `sudo journalctl -u mysql-logi-backup.service --no-pager -n 30` 确认该次备份结果。历史归档保留。

## 5. 调整参数和非默认环境

- **排除库：**preflight/backup/timer install 都可用 `--database orders audit --exclude-database audit`，最终只备 orders。仅用 `--exclude-database scratch` 则从默认可见范围排除，先看清单，不假定“默认仅业务库”。
- **压缩：**三处保持 `--compression gz`，也可选 bz2/xz，先比较窗口/CPU/空间并恢复验证，不承诺某格式总更省资源。
- **原生扩展：**三处同样追加 `--native-option mysql=--connect-timeout=30 --native-option mysqldump=--net-buffer-length=32768`；查询与导出各自路由，不互相代替。改动后先 preflight→backup→恢复→timer。
- **TLS 身份：**服务已配 CA 与匹配证书时，查询和导出均加 `--ssl-mode=VERIFY_IDENTITY` 对应 native-option，并提供其客户端所需 CA；IP 登录需证书 IP 身份。仅加密不等于验证服务器身份。

非默认原生客户端/挂载路径可在进程启动前设 `MYLOGI_MYSQL_BIN`、`MYLOGI_MYSQLDUMP_BIN`、`MYLOGI_MYSQL_CONFIG_EDITOR`、`MYLOGI_BACKUP_MOUNT`；凭据/日志/锁分别用 `MYLOGI_LOGIN_FILE`、`MYLOGI_LOG_FILE`、`MYLOGI_LOCK_FILE`。空变量不会回退默认，不随便换锁绕过互斥。

timer 不保存调用 shell 的这些变量。若客户端已安装于 `/opt/mysql/bin`，管理员可为 service 持久配置如下**systemd 输入**；这不是 shell 脚本，真实文件必须存在且可执行：

```ini
[Service]
Environment=MYLOGI_MYSQL_BIN=/opt/mysql/bin/mysql
Environment=MYLOGI_MYSQLDUMP_BIN=/opt/mysql/bin/mysqldump
Environment=MYLOGI_MYSQL_CONFIG_EDITOR=/opt/mysql/bin/mysql_config_editor
```

通过 `sudo systemctl edit mysql-logi-backup.service` 写入后执行 daemon-reload，读回 unit 的 Environment，按同一环境重新验证手工备份及首次定时执行。挂载/凭据/锁等其它覆盖也由管理员纳入相同持久环境，不凭 shell export 推测 timer 已继承。

## 6. 故障处理与实测边界

`MYSQL_BACKUP_FAILED`、非零退出或归档缺失都停步，查首错、版本、挂载、空间、DDL 和权限。1412 不只对应单一 TRUNCATE 原因，结合服务端时间线定位；不自动重试掩盖一致性问题。手工成功而 timer 失败优先比对 root 环境、路径、凭据、挂载和 ExecStart，不删锁并发重跑。

导出不会修改源数据；失败包不发布为成功归档，保留以前成功包。完成后按记录回收隔离恢复实例和本轮解压 SQL，正式备份和恢复记录按保留策略转存，保护凭据/SQL 内容。

既有实测覆盖 MySQL 8.0.46/8.4.4/9.2.0、gz/bz2/xz、真实恢复读回和 systemd 定时触发；不替客户签收自己的数据和时区/调度环境。`--help-native`、`--version`、根/子命令 `--help`（`-h`）是离线查询，preflight/backup/timer install 也各有 help-native。完整[参数场景](README.md#环境覆盖失败与参数速查)。官方依据：[mysqldump](https://dev.mysql.com/doc/refman/8.0/en/mysqldump.html)、[mysql_config_editor](https://dev.mysql.com/doc/refman/8.0/en/mysql-config-editor.html)、[systemd.timer](https://www.freedesktop.org/software/systemd/man/latest/systemd.timer.html)。
