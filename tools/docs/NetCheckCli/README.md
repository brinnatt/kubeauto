# NetCheckCli：网络稳定性检查

[返回工具导航](../../README.md) · [源码](../../NetCheckCli.py)

[完整生产实例：准备、执行、判断与恢复](netcheck-example.md)

用于从当前执行端持续观测 IP/域名的 ICMP 和业务端口的 TCP 连接，适合变更前后对比、排查偶发丢包及生成值班报告。它检测 TCP 建连，不执行 HTTP、SQL 或业务认证；容器中运行时测到的是该容器的网络路径。


阅读导航：

- [选择场景](#选择场景)
- [准备与首次测量](#准备与首次测量)
- [间歇故障：同时观察网络和端口](#间歇故障同时观察网络和端口)
- [网段探测与资源控制](#网段探测与资源控制)
- [生成 JSON 并接入自动巡检](#生成-json-并接入自动巡检)
- [结果如何判断](#结果如何判断)
- [参数组合速查](#参数组合速查)
- [依据与支持边界](#依据与支持边界)

## 选择场景

| 任务 | 推荐组合 |
| --- | --- |
| 首次确认目标与前置 | `--no-default-nodes --dry-run` + 明确目标 |
| 网络变更前后对比 | 相同目标、执行端、时长及并发；分开报告目录 |
| 排查间歇故障 | ICMP+TCP、较长 `--duration`、JSON 摘要 |
| 多节点网络盘点 | CIDR/末段区间 + `--max-expand` + `--max-icmp-workers` |
| 接入监控任务 | JSON 摘要 + 退出码 + 独立报告路径 |

## 准备与首次测量

源码需要 Python 3.8+、标准库；ICMP 需要系统 `ping` 可执行及当前账户具备发包权限。冻结程序也需要系统 ping。用网络设备和业务资产清单确定待测地址、业务端口、执行位置和观测窗口。

生产自选目标始终加 `--no-default-nodes`：否则还会测量源码内置节点。以下假定 `app.example.internal:443` 是真实业务端点、`192.0.2.11` 是其网络节点；把它们替换后执行。目录属于运维执行端，预先创建并限制访问：

```bash
umask 077
mkdir -p /srv/netcheck/before
NetCheckCli --no-default-nodes --duration 600 \
  --report-dir /srv/netcheck/before \
  --json-summary /srv/netcheck/before/summary.json \
  --dry-run 192.0.2.11 app.example.internal:443
```

退出 0、计划中的目标数量正确且前置通过后，使用同一命令去掉 `--dry-run` 正式测量。预检不会探测连通性，可能创建日志；JSON 的父目录须已存在且可写。持续 600 秒后查控制台结论、报告文件和 JSON；目标数必须与计划一致。每条命令单独查看退出码，不被后续查看文件的命令覆盖。

变更后将输出目录改为 `/srv/netcheck/after`，保持执行端和探测参数不变，再测一次。比较失败样本、延迟和无数据目标；路由、DNS 或容器网络变化也可能解释结果差异。

## 间歇故障：同时观察网络和端口

```bash
mkdir -p /srv/netcheck/incident
NetCheckCli --no-default-nodes --duration 7200 \
  --report-dir /srv/netcheck/incident \
  --json-summary /srv/netcheck/incident/summary.json \
  --log-file /srv/netcheck/incident/netcheck.log --verbose \
  192.0.2.11 db.example.internal db.example.internal:3306
```

IP 与域名 ICMP 有助于区分名称解析和网络路径；3306 只说明能否建连，数据库登录/查询另做业务探针。程序按自己的周期重复采样，ping 每批 3 次、超时 2 秒，TCP 超时 2 秒；不是每秒对每个目标都有一个样本。等待期间查看滚动日志；不要同时大量并发启动相同网段的探测。

- `--verbose` 可短写为 `-v`，用于这类排障长测；日常定时检查通常省略，减少调试输出。

## 网段探测与资源控制

```bash
NetCheckCli --no-default-nodes --duration 900 \
  --max-expand 64 --max-icmp-workers 8 \
  --report-dir /srv/netcheck/incident --dry-run \
  192.0.2.0/27 192.0.2.40-47
```

审阅展开数量后去掉 `--dry-run`。CIDR 按 IPv4 `hosts()` 展开并去重；末段区间仅用于 IPv4。展开上限默认 1024，限制命令行 ICMP 地址总数，不含内置节点；更大的范围应分批执行。ICMP 工作线程默认 64，少量线程会分片轮询多个目标，时长不足可能没有完整样本。TCP 仅接受 IPv4/域名的 `host:port`，不支持 IPv6 TCP 或网段端口组合；IPv6 可作为单个 ICMP 目标。

## 生成 JSON 并接入自动巡检

`--json-summary FILE` 的 `FILE` 是**本轮结果的输出文件路径**，不是输入配置。客户不用预先编写 JSON，也不用先创建空文件；创建可写父目录即可，工具在测量结束时生成摘要。文件已存在会被覆盖，所以每轮使用独立目录。`--dry-run` 只做预检，不生成测量摘要；不要拿上次留下的 JSON 判断本轮。

### 第一步：测量两个业务端口并保留退出码

以下在运维执行机的 Bash 中执行。将两个端点替换为客户批准的业务地址；示例观察 60 秒，适合短巡检，间歇故障仍使用前面的长窗口。`python3` 只用于后续读取结果，不是冻结程序的运行依赖。

```bash
umask 077
mkdir -p /srv/netcheck
NETCHECK_RUN_DIR=$(mktemp -d /srv/netcheck/run-XXXXXXXX) || exit 1
if NetCheckCli --no-default-nodes --duration 60 \
  --no-log-file --no-report-file \
  --json-summary "$NETCHECK_RUN_DIR/summary.json" \
  app.example.internal:443 db.example.internal:3306 \
  >"$NETCHECK_RUN_DIR/console.log" 2>&1; then
  NETCHECK_RC=0
else
  NETCHECK_RC=$?
fi
printf '退出码=%s，结果目录=%s\n' "$NETCHECK_RC" "$NETCHECK_RUN_DIR"
cat "$NETCHECK_RUN_DIR/console.log"
```

这里关闭工具自己的滚动日志和 txt 报告，但通过 shell 留下本轮控制台记录，便于调查前置失败。`if` 能在启用了 `set -e` 的脚本中保留非零退出码；不要在命令后先执行 `cat` 再用 `$?`，那会得到 cat 的状态。不要用 `|| true` 把失败变成成功，也不要直接把工具标准输出重定向为 `summary.json`：标准输出还包含日志和文字报告。

### 第二步：读取文件，理解通过与失败

在同一 shell 查看生成结果：

```bash
python3 -m json.tool "$NETCHECK_RUN_DIR/summary.json"
```

下面是**通过时的格式示意**，时间和结果须以本轮输出为准：

```json
{
  "version": "1.3.1",
  "overall_ok": true,
  "target_count": 2,
  "failed_targets": [],
  "notes": [],
  "generated_at": "2026-12-07T10:01:00.123456"
}
```

| 字段 | 客户如何使用 |
| --- | --- |
| `version` | 生成摘要的工具版本，便于核对采集端升级前后的格式 |
| `overall_ok` | 布尔值；本程序所有目标的质量判据是否通过，不代表 HTTP/SQL 业务正常 |
| `target_count` | 去重后的目标数，包含无样本目标；本例应为 2，多测或漏测均需调查 |
| `failed_targets` | 未通过的目标列表，用来定位告警对象 |
| `notes` | 失败原因，包括无数据、成功率、延迟或抖动；不是原始逐次采样记录 |
| `generated_at` | 执行机本地时间，字符串不带时区偏移；跨时区汇总另记录执行机时区 |

例如其中一个端口完全不可达时，摘要可能是：

```json
{
  "version": "1.3.1",
  "overall_ok": false,
  "target_count": 2,
  "failed_targets": ["db.example.internal:3306"],
  "notes": ["db.example.internal:3306: TCP 成功率 0.0% (阈值 ≥95.0%)"],
  "generated_at": "2026-12-07T10:01:00.123456"
}
```

这是格式与含义示意，不是客户现场实测。摘要只含结论，没有每个目标的延迟、成功次数或原始样本；要分析这些细节，保留 txt 报告和日志，不能从这个 JSON 还原时间曲线。文件不存在/损坏时先看控制台记录，按采集失败处理，不能当作“没有失败目标”。

### 第三步：让巡检系统同时判断进程和摘要

下例承接第一步的同一轮变量。它检查退出码、JSON 类型、预期目标数 2 与通过结论，避免仅凭 `overall_ok=true` 掩盖中断、报告写入失败或目标数量错误。摘要没有全部目标名称，目标身份还须通过本轮命令和控制台记录核对：

```bash
python3 - "$NETCHECK_RUN_DIR/summary.json" "$NETCHECK_RC" <<'PY'
import json
import sys
from pathlib import Path

try:
    result = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    rc = int(sys.argv[2])
    valid = (
        isinstance(result, dict)
        and type(result.get("overall_ok")) is bool
        and type(result.get("target_count")) is int
        and isinstance(result.get("failed_targets"), list)
        and isinstance(result.get("notes"), list)
    )
    if not valid:
        raise ValueError("摘要字段缺失或类型不正确")
except (OSError, ValueError) as error:
    print("采集失败:", error, file=sys.stderr)
    sys.exit(1)

if result["target_count"] != 2:
    print("目标数不符合计划:", result["target_count"], file=sys.stderr)
    sys.exit(1)
for note in result["notes"]:
    print(note)
if rc == 0 and result["overall_ok"] and not result["failed_targets"]:
    print("网络巡检通过；继续使用业务探针验证应用")
    sys.exit(0)
print("巡检未通过或执行未完成，工具退出码:", rc, file=sys.stderr)
sys.exit(2 if rc == 2 and not result["overall_ok"] else 1)
PY
```

采集系统保存工具原始退出码、摘要和控制台文件，避免把上述后处理状态冒充原始状态。退出 2 还可能来自参数解析错误，须同时有合法本轮摘要和失败说明才能认定质量不合格。Ctrl-C/SIGTERM 返回 1，即使已生成的部分摘要为 true，也不能签完整 60 秒窗口。定时执行使用绝对程序路径、明确 DNS/路由与权限，并防止同一批目标的任务重叠；按客户策略归档和清理每轮目录。

## 结果如何判断

| 结果 | 含义与行动 |
| --- | --- |
| 退出 0 | 测量完成且达到本程序全部阈值；继续核对业务探针和客户 SLO |
| 退出 2 | 完成但质量不合格；检查 JSON/报告中的目标、无数据和阈值原因。参数解析错误也可能由 argparse 返回 2，须结合错误输出区分 |
| 退出 1 | 前置/执行错误或用户中断；保留错误和已生成的部分报告，修复后另起一轮 |

ICMP 的失败/无统计样本占比上限为 5%，平均延迟告警线 100 ms、抖动 50 ms；TCP 成功率要求至少 95%，平均延迟告警线 200 ms。它们是程序判据，不能由 CLI 改成客户自定义 SLO。ICMP 的失败样本比例不等于逐包丢包率；防火墙禁 ping 时应结合 TCP 与业务验证。没有采样的目标会标为无数据并使质量检查不通过，不能作为健康目标忽略。

按 Ctrl-C 或发送 SIGTERM 可请求停止，程序收回工作线程并保留已生成报告，返回 1。中断结果只能签已观测窗口。测量不改变目标配置，无需回滚；确认报告已转存后，按保留策略删除本轮输出，避免直接清空共享日志目录。

## 参数组合速查

### 自动化只收集 JSON，不留本地重复文件

监控系统已经接收标准输出、只需 JSON 供后处理时：

```bash
NetCheckCli --no-default-nodes --duration 60 \
  --no-log-file --no-report-file \
  --json-summary /srv/netcheck/incident/probe.json app.example.internal:443
```

- `--no-log-file` 关闭本地日志文件；`--no-report-file` 关闭 txt 报告，两者都不关闭控制台或显式 JSON。目录先建好，每轮换唯一文件名；排障需要详细历史时沿用前面的完整留档组合。
- 位置参数 `targets` 就是命令末尾的目标列表，空格分隔；例如 `192.0.2.11 app.example.internal:443`，不需要写单词 targets。
- 接班核对程序时执行 `NetCheckCli --version`，查写法执行 `NetCheckCli --help`（同义短写 `-h`）；两者独立执行，不和探测任务混用。`--duration` 可短写为 `-d`，如 `-d 600`。

| 参数组 | 默认、作用与搭配 |
| --- | --- |
| 目标、`--no-default-nodes` | 位置参数可多个；自选生产目标要显式关闭内置目标 |
| `-d/--duration` | 秒，默认 7200；正数，默认单轮上限 30 天；按采样覆盖选择 |
| `--max-expand`、`--max-icmp-workers` | 默认 1024、64；前者防止误扩，后者限制 ICMP 线程数 |
| `--report-dir`、`--json-summary` | txt 默认当前目录；JSON 默认不写。自动化为每轮提供独立路径 |
| `--log-file`、`--verbose` | 默认 `./logs/netcheck.log`，10 MiB 轮转、5 份备份；相对 log-file 只取文件名放日志目录 |
| `--no-log-file`、`--no-report-file` | 关闭相应文件，控制台仍输出；JSON 由自身开关控制 |
| `--dry-run`、`--version`、`--help` | 参数/前置计划、程序版本和帮助 |

启动前可用 `NETCHECK_LOG_DIR`、`NETCHECK_MAX_EXPAND`、`NETCHECK_MAX_ICMP_WORKERS`、`NETCHECK_MAX_DURATION_SEC` 设置相应默认或时长上限。CLI 对展开和并发的显式值优先；不要为绕过误扩提示直接提高上限。

## 依据与支持边界

实现使用 [Python subprocess](https://docs.python.org/3.12/library/subprocess.html)、系统 ping 与 socket TCP 建连；摘要查看示例使用 [Python json.tool](https://docs.python.org/3.12/library/json.html#module-json.tool)。当前源码版本 1.3.1；不同系统 ping 输出、执行权限和网络位置会影响结果。开发/回归归属见[统一维护入口](../../README.md#维护与新增工具入口)，不要把网络测量通过当作上层业务验收。
