# NetCheckCli 实例：网络变更前后对比与巡检告警

[使用手册与参数场景](README.md) · [工具导航](../../README.md)

面向负责网络和业务接入的运维人员。本例从应用所在网络测量节点 ICMP 和业务 TCP 端口，保存本轮结果，再用相同条件做变更后对比。完成后能够区分“执行失败”“网络质量未达程序阈值”和“测量通过”，并把 JSON 接入巡检系统。

- [准备位置、目标与文件](#1-准备位置目标与文件)
- [预检与第一次测量](#2-预检与第一次测量)
- [读懂 JSON 和退出码](#3-读懂-json-和退出码)
- [变更后复测与间歇故障](#4-变更后复测与间歇故障)
- [网段、并发和其它组合](#5-网段并发和其它组合)
- [失败处理和验证边界](#6-失败处理和验证边界)

## 1. 准备位置、目标与文件

在需要评价网络路径的执行机运行。应用在容器内时，宿主机测量不能代表容器路由、DNS 和 ICMP 权限。确认已安装匹配 OS/架构的 NetCheckCli；ICMP 还需系统 ping 及发包权限。后续 python3 仅用于查看 JSON。

本例地址须整体替换为批准的资产：节点 `192.0.2.11`、应用 `app.example.internal:443`。一个是 ICMP 目标，一个是 TCP 建连目标；443 成功不代表 HTTPS 证书、认证或业务响应正常。所有自选目标显式加 `--no-default-nodes`，避免连同内置地址一起测试。

在执行机 Bash 中创建唯一目录；后续第 2～4 节保持同一 shell：

```bash
umask 077
command -v NetCheckCli
NetCheckCli --version
command -v ping
mkdir -p /srv/netcheck
NETCHECK_CHANGE_DIR=$(mktemp -d /srv/netcheck/change-XXXXXXXX) || exit 1
mkdir -p "$NETCHECK_CHANGE_DIR/before" "$NETCHECK_CHANGE_DIR/after"
printf '本轮记录目录：%s\n' "$NETCHECK_CHANGE_DIR"
```

把路径登记在变更单，退出 shell 后重新设置为登记值。`--report-dir` 放工具生成的 txt；`--json-summary` 指向工具生成的结果，**客户不写 JSON 内容，也不创建空摘要**；`--log-file` 是滚动日志输出。父目录需可写，每轮不用旧结果文件。

## 2. 预检与第一次测量

先确认范围和文件前置：

```bash
NetCheckCli --no-default-nodes --duration 600 \
  --report-dir "$NETCHECK_CHANGE_DIR/before" \
  --log-file "$NETCHECK_CHANGE_DIR/before/netcheck.log" \
  --json-summary "$NETCHECK_CHANGE_DIR/before/summary.json" \
  --dry-run 192.0.2.11 app.example.internal:443
```

必须退出 0，计划中两个目标正确。dry-run 不探测，也不生成测量摘要；它可能创建日志。拒绝时修复目标/目录/ping 后重新预检，不能把旧摘要当作本次结果。

正式观察 600 秒，并保留工具原始退出码；`if` 也适用于已启用 `set -e` 的调用脚本：

```bash
if NetCheckCli --no-default-nodes --duration 600 \
  --report-dir "$NETCHECK_CHANGE_DIR/before" \
  --log-file "$NETCHECK_CHANGE_DIR/before/netcheck.log" \
  --json-summary "$NETCHECK_CHANGE_DIR/before/summary.json" \
  192.0.2.11 app.example.internal:443 \
  >"$NETCHECK_CHANGE_DIR/before/console.log" 2>&1; then
  NETCHECK_BEFORE_RC=0
else
  NETCHECK_BEFORE_RC=$?
fi
printf 'NetCheckCli退出码=%s\n' "$NETCHECK_BEFORE_RC"
cat "$NETCHECK_CHANGE_DIR/before/console.log"
python3 -m json.tool "$NETCHECK_CHANGE_DIR/before/summary.json"
```

运行中可另开终端查看上述日志，等待完整窗口；Ctrl-C/SIGTERM 会停止并返回 1，已收集的部分结果不签完整窗口。不要通过 `|| true` 忽略失败，也不要将控制台输出重定向成 summary.json。

## 3. 读懂 JSON 和退出码

成功摘要的**格式示意**如下，时间和结论以实际输出为准：

```json
{
  "version": "1.3.1",
  "overall_ok": true,
  "target_count": 2,
  "failed_targets": [],
  "notes": [],
  "generated_at": "2026-12-14T10:10:00.000000"
}
```

`target_count` 应为 2；`overall_ok` 是程序阈值结论，`failed_targets` 定位目标，`notes` 解释无数据、成功率或延迟原因。generated_at 是执行端本地时间，不带时区；工单另记时区。摘要不含每个目标的全部延迟样本，详细数值查本轮 txt/日志。

| 工具结果 | 值班判定 |
| --- | --- |
| rc=0，合法本轮摘要、目标数正确且 overall_ok=true | 测量完成并达到程序阈值，继续做应用探针 |
| rc=2，合法本轮摘要且 overall_ok=false | 测量完成但质量不通过，按 notes 定位；先不做网络变更 |
| rc=1、无摘要、摘要损坏或目标数错误 | 执行失败/中断或采集不完整，不能当健康 |
| rc=2，只有参数错误而无本轮摘要 | 参数解析拒绝，不是网络测量结论 |

ICMP 失败样本比例上限 5%、平均延迟 100 ms、抖动 50 ms；TCP 成功率至少 95%、平均延迟 200 ms。这些是内置判据，ICMP 样本失败比例不等同逐包丢包率，也不替代客户业务 SLO。

仅收集 JSON 的短巡检可独立运行以下完整命令；目录每次新建，替换两个真实端点：

```bash
umask 077
mkdir -p /srv/netcheck
NETCHECK_RUN_DIR=$(mktemp -d /srv/netcheck/run-XXXXXXXX) || exit 1
if NetCheckCli --no-default-nodes -d 60 --no-log-file --no-report-file \
  --json-summary "$NETCHECK_RUN_DIR/summary.json" \
  app.example.internal:443 db.example.internal:3306 \
  >"$NETCHECK_RUN_DIR/console.log" 2>&1; then
  NETCHECK_RC=0
else
  NETCHECK_RC=$?
fi
printf '原始退出码=%s，目录=%s\n' "$NETCHECK_RC" "$NETCHECK_RUN_DIR"
```

巡检平台同时检查原始 rc、合法 JSON、预期 target_count=2、overall_ok=true 和空 failed_targets；文件缺失/陈旧也应告警。[可直接使用的字段检查脚本](README.md#第三步让巡检系统同时判断进程和摘要)提供严格类型判断。关闭 txt/滚动日志不会关闭显式 JSON，控制台文件仍用于调查前置失败。

## 4. 变更后复测与间歇故障

变更前基线和业务探针均可接受后再执行批准的网络变更。第 1 节同一 shell，在同一执行位置复测：

```bash
if NetCheckCli --no-default-nodes --duration 600 \
  --report-dir "$NETCHECK_CHANGE_DIR/after" \
  --log-file "$NETCHECK_CHANGE_DIR/after/netcheck.log" \
  --json-summary "$NETCHECK_CHANGE_DIR/after/summary.json" \
  192.0.2.11 app.example.internal:443; then
  NETCHECK_AFTER_RC=0
else
  NETCHECK_AFTER_RC=$?
fi
printf '变更后退出码=%s\n' "$NETCHECK_AFTER_RC"
python3 -m json.tool "$NETCHECK_CHANGE_DIR/after/summary.json"
```

比较两轮 txt 中的失败、延迟、抖动和无数据目标，目标数、时长、并发及执行网络应一致；再测真实应用请求。异常按原网络变更方案恢复，再另起一轮测量。NetCheckCli 不修改网络，无自身配置回退动作。

- 偶发故障需要更长窗口：将同一命令改为 `--duration 7200 --verbose`（`-v` 同义），输出放新建 incident 目录，避免覆盖 before/after。
- 同时定位 DNS 与端口：在目标列表增加 `db.example.internal db.example.internal:3306`，注意预期目标数随之改变。

## 5. 网段、并发和其它组合

需要盘点一小段网段时，在已创建的独立报告目录先预演：

```bash
mkdir -p /srv/netcheck/subnet-check
NetCheckCli --no-default-nodes --duration 900 --max-expand 64 \
  --max-icmp-workers 8 --report-dir /srv/netcheck/subnet-check \
  --dry-run 192.0.2.0/27 192.0.2.40-47
```

数量与批准清单一致才去掉 dry-run。CIDR 按 IPv4 hosts 展开，范围与重叠地址去重。默认 max-expand=1024，仅限制命令行 ICMP 目标；workers 默认 64。线程较少且目标较多时需足够时长完成采样，不能只提高上限来绕过误扩。单个 IPv6 可用于 ICMP；TCP 只接受单一冒号的域名/IPv4:port，不接受 IPv6 TCP、网段端口展开。

- 统一日志目录：启动前设置 `NETCHECK_LOG_DIR=/var/log/netcheck` 并保证可写；相对 `--log-file incident.log` 仅取文件名落该目录，绝对路径则明确定位。
- 自动化默认值可用 `NETCHECK_MAX_EXPAND`、`NETCHECK_MAX_ICMP_WORKERS`；显式 CLI 优先。`NETCHECK_MAX_DURATION_SEC` 控制单轮时长上限，默认约 30 天；正常测试无需改大。
- 查语法用 `NetCheckCli --help`（`-h`）；`--duration` 可短写 `-d`。帮助、版本命令独立执行。

## 6. 失败处理和验证边界

ping 失败先区分权限、输出解析、禁 ICMP 和实际网络故障；TCP 失败核对监听/路由/防火墙，不能认为一定是丢包。无数据、超时和中断都保留本轮记录，修复后另起一轮。归档完成后只回收本轮唯一目录，按保留策略管理日志，不清空共享 /srv/netcheck。

既有参数验收使用真实 loopback ping、CIDR/区间/域名去重、TCP 监听/拒绝以及信号中断，验证源码和冻结程序的报告/摘要/清理；不据此评价客户的远程网络。本文步骤本轮进行了接口与静态核对，客户现场测量结果须留在客户变更记录中。

机制依据：[Python subprocess](https://docs.python.org/3.12/library/subprocess.html)、[socket](https://docs.python.org/3.12/library/socket.html)。全部参数的场景选择与限制见[使用手册](README.md#参数组合速查)。
