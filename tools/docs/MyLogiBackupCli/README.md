# MyLogiBackupCli：MySQL SQL 备份与定时归档

[返回工具导航](../../README.md) · [源码](../../mysqltools/MyLogiBackupCli.py) · [环境及原生参数专题](../../mysqltools/operations-manual.md#逻辑备份的执行环境与定时配置)

[完整生产实例：准备、执行、判断与恢复](mylogibackup-example.md)

用于把选定数据库通过 mysqldump 导出，生成含 SQL 与 SHA256 的压缩归档，并可安装每日 systemd timer。适合逻辑数据保护和可移植 SQL 留档；它没有 restore 子命令，恢复由 DBA 使用原生 MySQL 客户端在隔离目标执行。


阅读导航：

- [场景选择](#场景选择)
- [准备并设置登录路径](#准备并设置登录路径)
- [主线：选库、预检和一次成功备份](#主线选库预检和一次成功备份)
- [排除库、压缩与原生参数](#排除库压缩与原生参数)
- [每天备份：安装、观察、修改与移除](#每天备份安装观察修改与移除)
- [把一次成功备份完整带入每日计划](#把一次成功备份完整带入每日计划)
- [隔离恢复演练](#隔离恢复演练)
- [环境覆盖、失败与参数速查](#环境覆盖失败与参数速查)
- [官方依据与维护](#官方依据与维护)

## 场景选择

| 需求 | 参数组合 |
| --- | --- |
| 首次开通备份 | setup-login → preflight → backup |
| 仅备份业务库 | `--database orders audit`，在预检和备份中保持一致 |
| 全库排除临时库 | `--exclude-database scratch`，先核对实际选择清单 |
| 降低/调整归档压缩成本 | `--compression gz/bz2/xz`，比较窗口、CPU 和空间 |
| 每天固定时间执行 | timer install + 完整库范围/压缩/原生参数，再查真实运行结果 |
| 需要恢复验证 | 校验归档 → 解出 SQL → 隔离目标导入 → 业务读回 |

## 准备并设置登录路径

在 root 管理的宿主机或已准备客户端/独立备份挂载的工具容器执行。源码仅用标准库，Python 3.8+；冻结程序也需要原生 `mysql`、`mysqldump`、`mysql_config_editor`。只支持 MySQL 8.0+，mysql/mysqldump 与服务端主次版本须相同；当前回归为 8.0.46、8.4.4、9.2.0。MariaDB 或“版本接近”的客户端不能据此代替。

默认客户端在 `/usr/local/bin/`，凭据在 `/root/.mylogin.cnf`（root、`0600`），备份根 `/backups` 必须是真实独立挂载点，日志 `/var/log/mysql_backup.log`。先检查挂载来源和空间：

```bash
findmnt --target /backups
df -h /backups
sudo MyLogiBackupCli setup-login --host 192.0.2.21 --port 3306 \
  --user mysql_backup --login-path mysql-backup
```

将 IPv4 地址替换为目标实值，密码交互输入。核对 `MYSQL_BACKUP_LOGIN_PATH_OK` 中端点和账号。设置登录路径写入本地凭据，不创建数据库账号；先按 MySQL mysqldump 权限说明配置备份账号。预留未压缩 SQL、压缩和回读的峰值空间，运行时空间预估不是容量保证。

## 主线：选库、预检和一次成功备份

```bash
sudo MyLogiBackupCli preflight --login-path mysql-backup \
  --database orders audit --compression gz
sudo MyLogiBackupCli backup --login-path mysql-backup \
  --database orders audit --compression gz
```

第一条要求退出 0 并出现 `MYSQL_BACKUP_PREFLIGHT_OK`，核对 databases、实例和空间。preflight 不写数据库，但会创建/设为 `0700` 的实例备份目录并写日志，不能当作完全无文件副作用的检查。第二条要求退出 0 与 `MYSQL_BACKUP_OK archive=... scope=... sha256=...`；仅有 lock 或 preflight 标记不算备份完成。

归档位于 `/backups/mysql-<host>_<port>-backups/`，实际文件名从完成输出取。程序先导出临时 SQL，再压缩、回读验证，最后原子发布 `.tar.gz/.tar.bz2/.tar.xz`，每个归档含 SQL 与同名 `.sha256`。结果 SHA256 对应 SQL 内容；需要传输归档时另计算整个归档的 SHA256。

每个相同备份范围最多保留 **3 个成功归档**，按数量而非天数轮转。切换库选择会形成不同 scope，不等于所有范围共同只留三份。需要长期留存时在下一轮轮换前复制到客户独立归档系统、核对摘要，并监控所有范围总占用。

## 排除库、压缩与原生参数

默认会覆盖可见业务库并按实现处理系统库，不默认排除账号库。先查看 preflight 的实际清单，不把它当作“所有库都一定存在且可见”。排除临时库示例：

```bash
sudo MyLogiBackupCli preflight --exclude-database scratch --compression xz
sudo MyLogiBackupCli backup --exclude-database scratch --compression xz
```

压缩格式改变 CPU、时间与包后缀，不改变数据库一致性。对非 InnoDB 表和备份期间 ALTER/DROP/RENAME/TRUNCATE 单独安排一致性窗口；single-transaction 不能隔离 DDL。错误 1412 不能仅凭文字认定唯一是 TRUNCATE，需结合服务端和 DDL 时间线定位。

安全参数需同时作用于查询和导出，例如已配置好服务端证书与系统信任时：

```bash
sudo MyLogiBackupCli backup --database orders \
  --native-option mysql=--ssl-mode=VERIFY_IDENTITY \
  --native-option mysqldump=--ssl-mode=VERIFY_IDENTITY
```

若登录路径使用 IP，证书还须包含对应 IP 身份。按现场提供可信 CA；仅要求加密而不验身份不能替代此条件。`mysql=...` 只管预检查询，`mysqldump=...` 只管导出；多参数重复开关，值用 `=`。`--extended-insert` 仅改变 SQL 组织，不解决 DDL 干扰。完整约束查 `--help-native`。

## 每天备份：安装、观察、修改与移除

以下在真实 systemd 宿主机执行，`--exec-path` 为实际安装的冻结程序绝对路径；不是 `.py` 路径：

```bash
sudo MyLogiBackupCli timer install --at 01:01 \
  --exec-path /usr/local/bin/MyLogiBackupCli \
  --login-path mysql-backup --database orders audit --compression gz
sudo MyLogiBackupCli timer status
```

核对 `MYSQL_BACKUP_TIMER_INSTALLED`、`MYSQL_BACKUP_TIMER_OK` 和下次触发时间。timer 状态正常不证明备份已运行，触发后查 service journal、退出结果、`MYSQL_BACKUP_OK` 和新归档摘要：

```bash
sudo systemctl status mysql-logi-backup.service mysql-logi-backup.timer
sudo journalctl -u mysql-logi-backup.service --since today
```

时刻按宿主机 systemd 时区解释；确认与备份窗口一致。timer 设置 Persistent=true，错过触发时刻后可能补跑，应把补跑负载纳入维护窗口判断。

修改时重新 install，并再次提供完整库范围、压缩与原生参数；不继承上次手工 backup 的选项。回退为原已验证参数集重新安装。暂停计划：

```bash
sudo MyLogiBackupCli timer remove
```

退出 0 且出现 `MYSQL_BACKUP_TIMER_REMOVED` 表示定时器已停用，两个 unit 文件已移除，systemd 已重新加载。正在运行的备份可通过 service journal 确认结果，历史归档保留。普通工具容器内无 systemd 时请在宿主机管理定时任务。

## 把一次成功备份完整带入每日计划

例如只备份 orders、排除 audit、使用 gz 和两个明确原生参数，不要仅记住“安装 timer”，却漏掉手工命令的选项。以下承接前面的 mysql-backup 登录路径，在同一真实 systemd 宿主机逐条执行，每条成功后再继续：

```bash
sudo MyLogiBackupCli preflight --login-path mysql-backup \
  --database orders audit --exclude-database audit --compression gz \
  --native-option mysql=--connect-timeout=30 \
  --native-option mysqldump=--net-buffer-length=32768
sudo MyLogiBackupCli backup --login-path mysql-backup \
  --database orders audit --exclude-database audit --compression gz \
  --native-option mysql=--connect-timeout=30 \
  --native-option mysqldump=--net-buffer-length=32768
sudo MyLogiBackupCli timer install --at 02:30 \
  --exec-path /usr/local/bin/MyLogiBackupCli --login-path mysql-backup \
  --database orders audit --exclude-database audit --compression gz \
  --native-option mysql=--connect-timeout=30 \
  --native-option mysqldump=--net-buffer-length=32768
sudo systemctl cat mysql-logi-backup.service mysql-logi-backup.timer
sudo MyLogiBackupCli timer status
```

预检最终清单应只有 orders。查看 unit 的 ExecStart 必须保留同一登录路径、范围、压缩和原生参数，timer 的时刻应为宿主机本地 02:30；同时核对程序和凭据路径属于实际 root 执行环境。时刻可更换，但不要把正在进行的备份窗口与补跑任务重叠。

计划还没触发时，“已安装”只能证明调度配置完成。先按下一节校验刚才手工生成的归档并做隔离恢复；首次计划触发后，再查 journal、实际成功归档及摘要。若计划失败而手工成功，优先比较 unit 环境、路径、账号、挂载及命令选项，不通过删锁或换 LOCK_FILE 强行并发运行。

## 隔离恢复演练

选择实际成功归档，复制到专用恢复目录并核对传输前后归档摘要。先 `tar -tf` 检查可信内容仅为 SQL 和摘要，确认无绝对路径/越界成员，再解压到空目录；以下输入是上面生成并确认的归档路径：

```bash
: "${ARCHIVE:?请设置已核对的成功归档绝对路径}"
umask 077
mkdir -p /srv/mysql-restore-check
tar -tf "$ARCHIVE"
tar -xf "$ARCHIVE" -C /srv/mysql-restore-check
```

在该目录检查归档实际 SQL 文件名，随后把**单个 SQL 的文件名**填到 SQL_NAME，例如从清单复制而不是猜时间戳。以下仍在恢复执行机的同一 shell 操作：

```bash
: "${SQL_NAME:?请设置刚才tar清单中的单个SQL文件名不含目录}"
cd /srv/mysql-restore-check
sha256sum -c "$SQL_NAME.sha256"
```

输出应为对应 SQL 的 `OK` 且退出 0，才可继续。这里 `.sha256` 是工具随 SQL 生成的**校验输出**，不是要客户编写的配置；不要用通配符同时选择多个恢复点。每轮用新的空恢复目录，若目录里已有旧 SQL，先保留并另选目录，不把不同归档混解到一起。

预先准备并隔离可接受被该 SQL 修改的 MySQL 目标，客户端版本匹配，配置专用 `mysql-restore-check` 登录路径指向目标。SQL 含库级定义，默认范围可能还含账号库；DBA 先审查 SQL 与库名，不能直接导入现网或凭借客户端位置参数假定改成新库。以下由原生客户端承担恢复：

```bash
: "${SQL_FILE:?请设置解压并校验的单个SQL绝对路径}"
mysql --login-path=mysql-restore-check < "$SQL_FILE"
```

不加 `--force` 忽略错误。导入成功后查关键表行数、摘要、程序对象、账号及应用只读查询，再判断该备份可恢复。失败会留下部分目标数据，保持隔离，保留首错，重建经确认的专用目标后从头恢复，不能在不明目标上反复追加导入。演练结束由 DBA 按资源清单回收专用目标和临时 SQL，保留正式归档和演练记录。

## 环境覆盖、失败与参数速查

### 复用已验证参数到计划任务

手工验证后，把库范围、压缩、登录路径和原生参数完整带到 timer。例如窗口偏向较低压缩资源成本、经实测选用 bz2 时：

```bash
sudo MyLogiBackupCli preflight --login-path mysql-backup \
  --database orders audit --exclude-database audit --compression bz2 \
  --native-option mysql=--connect-timeout=30 \
  --native-option mysqldump=--net-buffer-length=32768
```

这里最终范围应只有 orders，先以 preflight 清单确认，再把 preflight 换为 backup 完成一次归档读回。安装计划时改为 `timer install --at 02:30 --exec-path /usr/local/bin/MyLogiBackupCli` 并保留后面全部参数；不是把 preflight 单词也带入 timer。压缩由实测选择，gz/bz2/xz 都支持，不保证 bz2 在所有主机都更省资源。

- `--database` 与 `--exclude-database` 在 preflight、backup、timer install 三处可重复并连续多值；组合含义是从选择结果中排除，避免以为有 database 就忽略 exclude。
- 查安装依赖时执行 `MyLogiBackupCli --version`；根 `--help` 选任务，`setup-login/preflight/backup --help`、`timer --help` 及 `timer install/status/remove --help` 查相应层级，每次只选一个路径（`-h` 同义）。
- 查原生参数规则可单独执行 `MyLogiBackupCli --help-native`，也可执行 `MyLogiBackupCli preflight --help-native`、`MyLogiBackupCli backup --help-native`、`MyLogiBackupCli timer install --help-native`；这些帮助入口离线输出规则，不执行备份或安装。

| 参数/环境 | 默认与作用 |
| --- | --- |
| setup-login `--host/--port/--user/--login-path` | host/user 必填；端口 3306；登录路径 mysql-backup |
| preflight/backup/timer install `--database`、`--exclude-database` | 可连续多值、重复；预检清单为最终范围 |
| 上述三入口 `--compression`、`--native-option` | gz/bz2/xz，默认 gz；原生路由在各入口独立声明 |
| timer install `--at`、`--exec-path` | 默认 01:01；程序绝对路径必填 |
| `MYLOGI_MYSQL_BIN/MYSQLDUMP_BIN/MYSQL_CONFIG_EDITOR` | 对应 `/usr/local/bin/mysql`、mysqldump、mysql_config_editor |
| `MYLOGI_BACKUP_MOUNT/LOGIN_FILE/LOCK_FILE/LOG_FILE` | `/backups`、`/root/.mylogin.cnf`、`/run/lock/mysql_backup.lock`、`/var/log/mysql_backup.log` |
| `--version`、各级 `--help`、`--help-native` | 离线身份、参数和原生扩展查询 |

环境覆盖在进程启动前生效，空字符串不回退。timer 不保存调用 shell 的临时 `MYLOGI_*`：非默认路径需由管理员给生成 service 配置持久 systemd 环境并核验 ExecStart 后再运行，不能只看手工备份成功。多任务使用同一互斥锁，避免跨任务更换 LOCK_FILE 绕过保护。

`MYSQL_BACKUP_FAILED` 或非零退出先查首错、客户端版本、挂载、空间和 DDL。工具回收本轮 partial/子进程，不自动重试或发布失败包；保留此前成功归档。中断不是新恢复点，源数据不被导出流程改写，无需回滚源。长任务查看表阶段及导出/压缩/校验心跳，区分正常耗时与卡住。

## 官方依据与维护

依据 [MySQL mysqldump](https://dev.mysql.com/doc/refman/8.0/en/mysqldump.html)、[mysql_config_editor](https://dev.mysql.com/doc/refman/8.0/en/mysql-config-editor.html)、[systemd.timer](https://www.freedesktop.org/software/systemd/man/latest/systemd.timer.html)。恢复、库选择与原生扩展详见[专题手册](../../mysqltools/operations-manual.md)；[维护入口](../../README.md#维护与新增工具入口)记录当前版本/证据，逻辑归档成功不等于客户数据恢复已签收。
