# OvpnUserCli 实例：员工开通、交付与离职吊销

[使用手册](README.md) · [工具导航](../../README.md)

面向已有 OpenVPN 服务和 Easy-RSA CA 的管理员。本例为 alice 签发客户端材料、交给用户验收，再处理离职吊销和重新开通。工具管理证书和客户端文件，服务在线会话与业务授权仍由服务负责人管理。

- [先核对 CA 与服务](#1-先核对-ca-与服务)
- [开通和文件验收](#2-开通和文件验收)
- [交付与用户连接验收](#3-交付与用户连接验收)
- [离职或泄露后的吊销](#4-离职或泄露后的吊销)
- [中断恢复与重新开通](#5-中断恢复与重新开通)
- [不同布局及验证范围](#6-不同布局及验证范围)

## 1. 先核对 CA 与服务

在拥有目标 CA 台账读写权限的管理机执行；不要在员工电脑上执行。使用交付冻结程序，或 Python 3.8+ 源码与标准库；外部依赖是 Easy-RSA 3.0.7 和兼容 OpenSSL。CA 已初始化且有独立、可恢复、受权限保护的副本。本文不创建 CA，也不部署 OpenVPN。

默认布局及归属：

| 文件 | 来源与用途 |
| --- | --- |
| `/etc/openvpn/3.0.7/easyrsa` | 已安装 Easy-RSA 3.0.7 程序 |
| `/etc/openvpn/3.0.7/pki/` | 既有 CA、台账 index.txt、issued、private、crl.pem，禁止重建覆盖 |
| `/etc/openvpn/server/server.conf` | 现有服务配置，提供 proto/dev/TLS 文件引用 |
| `/etc/openvpn/client/alice/` | create 生成的用户输出，含私钥，按秘密材料管理 |
| `/var/log/openvpn/genovpnuser.log` | 工具日志，可用于追踪部分完成 |

服务负责人先确认 server.conf 的 dev/proto 与客户端入口，`crl-verify` 指向本 CA 的 CRL。相对 TLS key 路径须配显式绝对 `cd`，不能让工具猜测服务工作目录。支持 tls-auth/tls-crypt；tls-crypt-v2 拒绝签发，不能改成不匹配的安全模式硬做。

```bash
command -v OvpnUserCli
OvpnUserCli --help
OvpnUserCli check
```

逐条退出 0，输出的 CA、PKI、服务配置和 CRL 必须与工单一致。缺失权限或 CA 时停止，不通过初始化新 PKI 解决。check 不代表 VPN 连接成功。CA 在容器中时，必须挂载完整 PKI 和真实 server.conf，并核对路径与写入持久性。

## 2. 开通和文件验收

本例批准用户 CN 为 alice，VPN 入口 `vpn.example.internal:1194`；请替换为真实服务值。CN 是证书身份，先查是否已有同名用户：

```bash
OvpnUserCli status --user alice
```

新用户尚无证书可返回非零；保存结果并核对台账，不把未知错误等同“用户不存在”。已签发用户不重复 create、不删除其证书来重跑。

审批确认没有冲突后签发：

```bash
umask 077
OvpnUserCli create --user alice \
  --rhost vpn.example.internal --rport 1194
```

必须显式填 rhost/rport：工具保留的历史默认入口不适合客户现场。proto/dev 默认来自 server.conf；若服务明确为 UDP/TUN，且需要显式声明，可用下列组合替换上一条，而非重复签发：

```bash
OvpnUserCli create --user alice --rhost vpn.example.internal \
  --rport 1194 --proto udp --dev tun
```

只执行符合实际服务的一条。不能仅改客户端 proto/dev 就切换服务协议。create 退出 0 后核对本地材料：

```bash
OvpnUserCli status --user alice
openssl x509 -in /etc/openvpn/3.0.7/pki/issued/alice.crt \
  -noout -subject -serial -dates
grep -E '^(remote|proto|dev|ca|cert|key|tls-auth|tls-crypt|key-direction) ' \
  /etc/openvpn/client/alice/client.ovpn
```

CN=alice、有效期、serial、remote/proto/dev 和 TLS 引用须正确；引用文件存在且权限适当，不打印私钥或共享 TLS key。记录 CN、serial 和交付时间；这些是后续吊销时核对身份的依据。

## 3. 交付与用户连接验收

仅将 `/etc/openvpn/client/alice/` **整个用户目录**经批准的秘密交付通道给 alice；保持 client.ovpn 和引用文件的相对位置。不要只交一个 ovpn，也不要打包整个 PKI、CA 私钥或其它用户目录。

用户在实际办公网络按其 OpenVPN 客户端的配置导入方式连接，管理员按以下结果验收：

| 阶段 | 必须确认 | 不通过时 |
| --- | --- | --- |
| 文件材料 | 用户名、证书 serial、入口和 TLS 设置正确 | 停止交付，核对服务配置及此次输出 |
| VPN 新连接 | 客户端完成握手，服务端记录对应 CN/serial | 查双方时间/日志/CRL/协议和入口，不盲目重签 |
| 授权业务 | 能访问获准业务，未扩大授权范围 | 查路由、DNS、服务权限及网络策略 |

本地 status 只说明材料状态；VPN 已连通也不证明业务权限正确。首次失败保留脱敏日志和发生时间，不将私钥附进工单。用户验收后，管理员副本按客户秘密保留制度保存或安全回收。

## 4. 离职或泄露后的吊销

吊销是不可撤回的证书状态变更，不是临时冻结。先比对工单 CN/serial，再执行：

```bash
OvpnUserCli status --user alice
OvpnUserCli revoke --user alice
OvpnUserCli status --user alice
openssl crl -in /etc/openvpn/3.0.7/pki/crl.pem -noout -lastupdate -nextupdate
openssl crl -in /etc/openvpn/3.0.7/pki/crl.pem -noout -text
```

revoke 须退出 0；核对台账标为撤销、CRL 包含原 serial、更新时间和有效期正确，用户客户端输出已清理。CRL 是全 CA 共用文件，不要恢复旧 CRL 给其它用户造成撤销失效。

由服务负责人确认 `crl-verify` 实际读取新文件，必要时按已批准的服务管理规程生效。用原已撤销身份验证**新连接被拒绝**；若连接仍成功，先查服务读取路径和连接是否真的重新建立，不能只凭工具退出 0 关单。已有在线会话另行断开和核验；本工具不自动清理在线连接。

## 5. 中断恢复与重新开通

| 失败点 | 正确处理 |
| --- | --- |
| create 中断或报错 | 先查 CA 台账、issued/private 和本次目录，确认签发是否已经完成；保留材料，不先删证书重做 |
| revoke 已更新台账但 CRL 失败 | 保留台账及归档证书，重试同一 `OvpnUserCli revoke --user alice`；工具核对身份后继续 CRL 阶段 |
| 归档证书与台账 CN/serial 不一致 | 停止，交 PKI 管理员核对；不手改 index.txt 伪造成功 |
| 服务未加载 CRL | 优先修正服务读取/权限，不重建 CA，不恢复旧 CRL |

重新雇用或泄露后换新身份材料时，先确认旧证书撤销已生效，再执行第 2 节相同 create 命令。必须核对**新 serial**、重新交付新包、回收旧包；同 CN 新签发不等于恢复旧证书。保留原撤销记录。

## 6. 不同布局及验证范围

非默认 CA 布局由管理员先定位，不复制生产 CA 到新目录试错。例如真实布局为 `/srv/vpn` 时，在当前进程设置：

```bash
export GENOVPN_OPENVPN_BASE=/srv/vpn
export GENOVPN_EASYRSA_DIR=/srv/vpn/easy-rsa
export GENOVPN_CLIENT_DIR=/srv/vpn/client
export GENOVPN_LOG_DIR=/var/log/openvpn
OvpnUserCli check
```

核对 check 打印的实际 PKI/server.conf，再走开通主线，后文所有验收路径一起改。sudo/容器不保证继承变量。`GENOVPN_EASYRSA_VERSION` 默认 3.0.7，改值不构成新版本兼容结论。

- `--user` 可写为 `-u`，create/status/revoke 都适用；check 无用户参数。
- 根帮助 `OvpnUserCli --help` 选任务；各级 `check/create/status/revoke --help` 查本步参数，`-h` 同义。

既有实测使用 Easy-RSA 3.0.7/OpenSSL 1.1.1 的真实 PKI，覆盖签发、客户端材料、吊销、CRL 中断重试与密码学撤销拒绝；未以 VPN daemon 的实际握手签收客户连通性。本文第 3～4 节的服务与业务验证必须由客户现场完成并留记录。官方依据：[Easy-RSA 3.0.7](https://github.com/OpenVPN/easy-rsa/tree/v3.0.7)、[OpenVPN 2.6 手册](https://build.openvpn.net/man/openvpn-2.6/openvpn.8.html)。
