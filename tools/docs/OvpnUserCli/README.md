# OvpnUserCli：OpenVPN 用户证书管理

[返回工具导航](../../README.md) · [源码](../../OvpnUserCli.py)

[完整生产实例：准备、执行、判断与恢复](ovpnuser-example.md)

面向管理既有 OpenVPN 服务的管理员，按真实 Easy-RSA PKI 签发、查询和吊销客户端证书。它不安装 VPN 服务，也不代替在线会话管理。签发结果包含私钥，交付和回收同样属于生产操作。


阅读导航：

- [选择场景](#选择场景)
- [准备：操作的是哪一个 CA](#准备操作的是哪一个-ca)
- [开通并交付用户](#开通并交付用户)
- [客户拿到哪些文件如何验收](#客户拿到哪些文件如何验收)
- [吊销：离职或私钥泄露](#吊销离职或私钥泄露)
- [重新开通及自定义路径](#重新开通及自定义路径)
- [参数、日志与失败判断](#参数日志与失败判断)
- [官方依据与维护](#官方依据与维护)

## 选择场景

| 任务 | 操作顺序 |
| --- | --- |
| 新员工开通 | `check` → `create` → `status` → 安全交付 → 实际连接验证 |
| 员工离职/密钥泄露 | `status` → `revoke` → 服务端 CRL 生效核对 → 会话处置 |
| CRL 生成中断 | 保留 CA 台账 → 重试同名 `revoke` → 核对 CRL |
| 吊销后重新签发 | 确认旧证书已撤销 → `create` → 仅交付新包 |
| 自定义目录/工具容器 | 先设置 `GENOVPN_*`，完整挂载 PKI 与服务配置，再执行相同主线 |

## 准备：操作的是哪一个 CA

源码需要 Python 3.8+、标准库；执行端需要兼容的 OpenSSL、Easy-RSA **3.0.7** 和归属明确的 PKI。管理员需读写 CA 台账、证书目录和客户端输出目录；操作前保留权限受控的 PKI 恢复副本。不要初始化或覆盖生产 CA 来满足预检。

默认布局：

```text
/etc/openvpn/3.0.7/easyrsa
/etc/openvpn/3.0.7/pki/       CA、index.txt、issued、private、crl.pem 等
/etc/openvpn/server/server.conf
/etc/openvpn/client/         按用户名输出
```

服务端配置须包含实际 dev/proto、加密和认证设置，支持 `tls-auth` 或 `tls-crypt`；`tls-crypt-v2` 会在签发前拒绝，不能把服务端 unwrap key 交给客户端。TLS 文件写相对路径时，配置中须有显式的绝对 `cd`，工具不会猜服务启动目录。CRL 应由 `crl-verify` 指向该 CA 生成的文件。

```bash
OvpnUserCli check
```

核对输出的 Easy-RSA、PKI、server.conf 和 CRL 路径确属目标服务，检查缺失项再继续。检查不代表 VPN 连通，也不替客户创建 CA。容器运行须挂载完整 PKI 和 server.conf，不能只挂一个 `ca.crt`。

## 开通并交付用户

以下为 `alice` 开通账户；VPN 入口域名、端口、协议来自实际服务和防火墙配置。**显式填写地址与端口**，避免使用工具中保留的历史默认入口：

```bash
OvpnUserCli create --user alice \
  --rhost vpn.example.internal --rport 1194
OvpnUserCli status --user alice
```

`proto/dev` 默认取自 server.conf；只有已核对服务配置时才增加 `--proto udp --dev tun` 等覆盖。客户端输出在默认 `/etc/openvpn/client/alice/`，包含 `client.ovpn` 及配套证书/私钥/TLS key。命令成功后核对用户 CN、证书有效期、台账状态和输出文件；通过受控通道仅交付该用户目录，禁止发送整个 PKI。

- 服务明确要求 UDP/TUN 时，上一条 create 可写成 `OvpnUserCli create --user alice --rhost vpn.example.internal --rport 1194 --proto udp --dev tun`；TCP 或 TAP 必须填写该服务实际配置，不能只改客户端来切换服务模式。
- `--user` 可短写为 `-u`，create/revoke/status 都适用；check 没有用户参数。查看某一步语法可分别执行 `OvpnUserCli check --help`、`OvpnUserCli create --help`、`OvpnUserCli revoke --help`、`OvpnUserCli status --help`；根命令 `OvpnUserCli --help` 用于选任务，各级 `-h` 与 `--help` 同义。

用户导入配置后，从实际办公网络连接并验证被授权的业务路径。证书文件存在、`status` 能定位证书，只代表本地材料状态；连接仍依赖服务端配置、路由、时间、DNS 和权限。连接失败先保留客户端/服务端时间与日志，不通过反复重签证书排查网络问题。

## 客户拿到哪些文件，如何验收

`--rhost`、`--rport`、`--proto` 和 `--dev` 是**写进客户端配置的连接参数**；填写成功不证明该入口已经开放。默认目录下本次交付的是 `/etc/openvpn/client/alice/`，`client.ovpn` 是客户端导入入口，配套文件必须保持工具生成的相对位置。用自定义 `GENOVPN_CLIENT_DIR` 时，以实际输出为准，不把默认目录的旧包交给用户。

在 CA 管理机、签发成功后核对：

```bash
OvpnUserCli status --user alice
openssl x509 -in /etc/openvpn/3.0.7/pki/issued/alice.crt \
  -noout -subject -serial -dates
grep -E '^(remote|proto|dev|ca|cert|key|tls-auth|tls-crypt|key-direction) ' \
  /etc/openvpn/client/alice/client.ovpn
```

应看到 CN 为 alice、有效期正确，remote 是本次指定域名/端口，proto/dev 与服务一致；TLS 参数与服务端模式相配。只查看配置引用，不打印私钥或共享 TLS key 正文。通过受控渠道交付整个 alice 目录，客户按其 OpenVPN 客户端的配置导入方式使用，不能只复制 client.ovpn 而漏掉引用文件。

交接按两步验收：先由用户在真实办公网络完成 VPN 连接，再访问获准业务。连接成功但业务不通，查路由、DNS、网络权限及服务端策略；不先重签证书。签发结果先留给管理员检查，不能把 CA 私钥、其它用户目录或全量 PKI 一起打包。

撤销也有两层结果：工具更新 CA/CRL 后，由服务负责人确认服务端读取新 CRL，再用已撤销身份验证**新连接被拒绝**；已在线会话另行处置。记录用户名、serial、时间和连接结果即可，工单不附私钥。工具的 status 是本地证书状态，不是客户已经连通或已经下线的证明。

## 吊销：离职或私钥泄露

先记录待撤销证书 CN/serial，确认操作对象：

```bash
OvpnUserCli status --user alice
OvpnUserCli revoke --user alice
OvpnUserCli status --user alice
```

`revoke` 调用 CA 吊销并生成新的全 CA 共用 CRL，同时清理该用户客户端配置。核对 CA 台账为撤销状态、CRL 更新时间和其中的 serial，并确认服务端 `crl-verify` 使用的就是新文件。必要时由 OpenVPN 服务负责人按现场服务管理流程加载 CRL、断开已在线会话；工具不自动保证这些会话立即断开。

如生成 CRL 时中断，CA 可能已经完成吊销而服务仍使用旧 CRL。保留台账和归档证书，重试**同一用户**的 `revoke`；工具核对 CA 记录及归档 CN/serial 后继续。归档身份不一致就停止，交给 PKI 管理员修复；不能手改 index.txt 伪造成功。

吊销没有“撤销吊销”的安全回退。业务仍需使用时重新签发新证书，保留旧吊销记录；不能恢复旧 CRL 让泄露证书重新有效。

## 重新开通及自定义路径

旧证书吊销且 CRL 已生效后：

```bash
OvpnUserCli create --user alice \
  --rhost vpn.example.internal --rport 1194
OvpnUserCli status --user alice
```

核对是新 serial，再交付新目录并回收旧包。该流程使用同 CN 新签发，不是调用 Easy-RSA renew。失败时先查台账和文件是否已生成，禁止盲删 issued/private 后重跑。

非默认布局在进程启动前配置，例如管理员已确认对应文件位于 `/srv/vpn`：

```bash
export GENOVPN_OPENVPN_BASE=/srv/vpn
export GENOVPN_EASYRSA_DIR=/srv/vpn/easy-rsa
export GENOVPN_CLIENT_DIR=/srv/vpn/client
export GENOVPN_LOG_DIR=/var/log/openvpn
OvpnUserCli check
```

环境只影响当前进程及其子进程；`sudo` 或容器中需显式、受控地提供相同路径。`GENOVPN_EASYRSA_VERSION` 默认 3.0.7，修改变量不构成新 Easy-RSA 版本兼容证明。

## 参数、日志与失败判断

| 参数/入口 | 作用与约束 |
| --- | --- |
| `check` | 检查环境、CA 及服务配置，无用户名参数 |
| `create --user/-u` | 必填用户；稳定、唯一的证书 CN，按帮助校验规则命名 |
| `--rhost`、`--rport` | 写入客户端 remote；程序默认保留旧入口 `61.187.64.38:11940`，客户须覆盖 |
| `--proto`、`--dev` | 默认跟随 server.conf；覆盖必须与实际服务一致 |
| `status --user` | 查询指定用户的本地台账和材料，不是服务端在线状态 |
| `revoke --user` | 改 CA 台账和 CRL，清理客户端材料；不可当作临时禁用 |
| 各级 `--help` | 根帮助及 `create/revoke/status/check --help` 可离线查阅 |

日志默认 `/var/log/openvpn/genovpnuser.log`。出现非零退出或错误时，先保存脱敏日志、用户名、serial 和文件状态；签发/吊销可能部分完成。只清理本次已确认无效的客户端输出，不删除 CA 台账及 revoked 归档。成功交付后按客户秘密材料制度保存或安全回收输出包。

## 官方依据与维护

流程对应 [Easy-RSA 3.0.7 文档与源码](https://github.com/OpenVPN/easy-rsa/tree/v3.0.7)、[OpenVPN 2.6 配置手册](https://build.openvpn.net/man/openvpn-2.6/openvpn.8.html) 的 TLS 与 CRL 配置。更换 CA、Easy-RSA 或 VPN 安全模式需要单独核对兼容性，不属于本工具自动迁移能力。开发和回归见[维护入口](../../README.md#维护与新增工具入口)。
