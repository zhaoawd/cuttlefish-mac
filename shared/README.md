# 本机共享 Android 手机

浏览器通过同源 WebSocket 登录和申请设备。同一 CVD 运行目录只允许一个网关持有文件锁。持有租约后，网关作为 WebRTC 客户端连接 CVD，再与浏览器建立单独的 WebRTC 连接。网关转发 VP8 和 Opus 的 RTP 包，逐项检查触摸和按键操作。网关在 CVD 侧发送输入，并使用设备端提供的 device-control 通道向显示器 0 请求当前帧。浏览器没有直连这些通道的入口。释放、管理员收回或过期时，网关关闭该浏览器的媒体连接并撤销输入权限。默认同时关闭设备端连接。Android 实例保留应用和数据。

## Ubuntu 局域网试点

Ubuntu 可充当浏览器客户端或 Android 宿主。若目标是补上第二台物理客户端的验收，保留 Mac/Lima 现有服务，在另一台机器上安装 Chrome 或 Chromium，固定客户端的内网 IPv4。Mac 端用该地址更新单客户端白名单，并给浏览器配置信任的 HTTPS 证书。客户端访问 `https://<Mac 内网 IP>:9443/`，还需能连到 Mac 的 TCP 8791。用普通账号验证首帧、一次可观察的输入、重连和释放。与 Mac 同机的 Ubuntu VM 只覆盖虚拟网络。

若 Ubuntu 要承载 Android，本候选版配套的 Linux 宿主包和来宾镜像都是 ARM64，项目实机基线为 Debian 13 ARM64。Ubuntu ARM64 需在目标机验收。建议单设备试点预留 6 vCPU、12 GiB RAM 和 64 GiB 可用 SSD，这是部署预算；项目在嵌套 KVM 节点用过 6 vCPU、10 GiB。Intel/AMD 机器可直接参加客户端验收；作为 Android 宿主需要另行适配并验证 x86_64 宿主和来宾组合。

1. 在专用节点执行 `uname -m`、`free -h`、`df -h "$HOME"`、`ip -br -4 addr` 和 `ls -l /dev/kvm`。预期为 `aarch64`。虚拟机需要外层提供嵌套 KVM。按 [AOSP 宿主安装说明](https://source.android.com/docs/devices/cuttlefish/get-started)安装 Cuttlefish 宿主依赖和用户组，安装本项目需要的 `python3 lsof unzip adb`。重新登录后在普通用户身份下执行下列检查，预期输出 12。

   ```sh
   python3 -c 'import fcntl, os; print(fcntl.ioctl(os.open("/dev/kvm", os.O_RDWR), 0xae00))'
   ```

2. 将同版本源码、Linux ARM64 网关和转发器、构建 14781626 的 `host.tar.gz` 和 `guest.zip` 放到节点。宿主包、来宾 ZIP 的官方链接及 SHA-256 见[根目录说明](../README.md#在-apple-silicon-本机部署-linux-对照节点)。在新的空目录解包。宿主依赖和 Android 镜像分别安装。仓库的 `tests/linux-node.sh` 会创建实验用 Btrfs 卷，`--crosvm-shmem-thp` 会改整台节点的内核参数，这两项是 Lima 实验配置。

   ```sh
   # 假定两个归档在家目录，当前目录是候选版源码根目录。
   export CF_RUN="$HOME/cvd-pilot" CF_LINUX_VM_MANAGER=crosvm CF_LINUX_ACCEL=kvm
   (
     set -eu
     cd "$HOME"
     printf '%s  %s\n' fd6fb6fdbd7451759c2b654d715d3cb8e27a9ec278a8e183957b5fdad7f2c521 host.tar.gz \
       e6bdd6ec3a3e20112bccc477a24b397fec3cb78e8aef5390bdddc8f12f77467b guest.zip | sha256sum -c -
     mkdir -m 700 "$CF_RUN"
     tar -xzf host.tar.gz -C "$CF_RUN"
     unzip -q guest.zip -d "$CF_RUN"
   ) && export PATH="$CF_RUN/bin:$PATH" && \
     python3 -B cfctl.py --timeout 1200 --device linux-1 device start && \
     python3 -B cfctl.py --device linux-1 doctor
   ```

3. 固定 Ubuntu 和唯一获准客户端的私网 IPv4，准备包含 Ubuntu 地址 IP SAN、客户端信任的 TLS 证书。以下命令从源码根目录运行，两个服务各占一个终端。两个终端均使用同一组环境变量，`BIN_DIR` 指向已解包的 Linux 可执行文件目录，`SERVER_IP`、`CLIENT_IP`、`TLS_CERT`、`TLS_KEY` 使用实际值。账号生成命令只在首次运行。试点防火墙仅允许指定客户端访问 TCP 9443 和 8791，原始 CVD、ADB 和网关后端端口只供节点内部使用。节点上的转发器直接连接回环网关。

   ```sh
   # 终端一，沿用上一步的 CF_RUN 和 PATH。
   python3 shared/accounts.py "$HOME/cf-pilot-accounts" pilot=user handoff=user
   "$BIN_DIR/cf-shared" -run "$CF_RUN" -cfctl "$PWD/cfctl.py" \
     -accounts "$HOME/cf-pilot-accounts/accounts.json" -advertise-ip "$SERVER_IP" -source-grace 20s
   ```

   ```sh
   # 终端二
   "$BIN_DIR/lan-relay" -bind "$SERVER_IP" -client "$CLIENT_IP" -cert "$TLS_CERT" -key "$TLS_KEY"
   ```

4. 在独立客户端打开 `https://<Ubuntu 内网 IP>:9443/`，用各自的 token 在隔离浏览器会话中登录。核对首帧、触控、键盘、音频和断线重连，释放后由另一账号接手，旧会话应失去输入和视频。浏览器的 ICE 选中地址应为 Ubuntu 内网 IP 的 TCP 8791。需要开机托管时，使用下文的 systemd 单元；上述前台命令用于首次验收。

## 在隔离节点启动

在有 Go 的开发机上构建程序。下面的交叉编译目标与仓库使用的 ARM64 Lima 节点一致。

```sh
(cd shared && CGO_ENABLED=0 GOOS=linux GOARCH=arm64 go build -o /tmp/cf-shared .)
python3 shared/accounts.py /tmp/cf-test-accounts alpha=user bravo=user admin=admin
```

把二进制和生成的 `accounts.json` 放到测试节点，三个 `.token` 文件供对应用户登录。每个账号使用独立的随机凭据，服务端只读取摘要。点击“退出登录”关闭本标签页的控制连接，网关释放该连接的租约或排队位置。页面重新载入并清空媒体、身份及管理数据。已在本机单客户端 HTTPS 入口验收。团队身份源的登出与撤权待接入后验收。

在测试节点准备独立的 CVD 宿主工具和 Android 镜像，并将 `CF_RUN` 指向运行目录。CVD 提供服务端证书 `usr/share/webrtc/certs/server.crt`。网关固定校验该证书，连接回环地址上的 CVD。首次组装及启动沿用项目 CLI。本机嵌套环境的准备方式见[Linux 节点说明](../README.md#linux-webrtc-测试实例)。

```sh
export PATH="$CF_RUN/bin:$PATH"
export CF_LINUX_VM_MANAGER=crosvm CF_LINUX_ACCEL=kvm
python3 -B cfctl.py --timeout 1200 --device linux-1 device start
/path/to/cf-shared -run "$CF_RUN" -cfctl "$PWD/cfctl.py" -accounts /path/to/accounts.json
```

打开 `http://127.0.0.1:8790/`。8790 是页面与会话端口，8791 是媒体 ICE TCP 端口。两者默认仅监听 Linux 回环。本机 Lima 若已将两个地址转发到 Mac，可直接访问。手工转发时应将两个端口分别绑定到客户端回环地址并保持相同的媒体端口。访问原始 CVD 的 8443、ADB 和其他后端端口应限于节点内部。对真实网段开放服务还需要配置媒体可达性及身份认证。

## 接入已有身份代理

网关支持由同机身份代理完成登录。代理应先验证团队用户，删除客户端传入的 `X-CF-Verified-User`，再以稳定的账号标识设置该请求头。代理需保留原始 Host 和 WebSocket Upgrade，并在客户端一侧提供 HTTPS。网关从账号清单精确匹配名称和角色。代理模式的清单可只包含 `Name` 和 `Role` 两个字段，角色为 `user` 或 `admin`。

启动时增加 `-proxy-socket /绝对路径/session.sock`（可选 `-proxy-logout-url /auth/logout`）。网关在权限为 0700 的私有目录创建 0600 的 Unix 套接字，HTTP 和 WebSocket 仅在该套接字提供服务。代理进程需要访问它的权限。授权网段就绪后，用 `-media-ip` 选择节点的具体 IPv4 地址。如果客户端经地址转换访问，再用 `-advertise-ip` 指定可达的 IPv4 地址，并将 TCP 媒体端口映射到同一端口号。

仓库内置标准 OIDC + PKCE（`S256`）认证反向代理 `./cmd/cf-idp-proxy`，可在节点本地终止 HTTPS、完成团队身份源登录、剥离客户端伪造的 `X-CF-Verified-User` / `X-CF-Proxy-Control`，并通过私有 Unix 套接字连接网关；同时提供后台实时撤权端点 `POST /auth/backchannel-revoke`（需 `CF_IDP_REVOKE_TOKEN` Bearer 令牌），触发后立即调用网关私有 `/auth/revoke` 切断目标用户活跃 WebSocket、关闭 WebRTC PeerConnection 并释放控制权租约（无需重启服务；修改账号清单后也可通过私有套接字 `POST /auth/reload-accounts` 热重载并驱逐已移除账号）：

```sh
(cd shared && CGO_ENABLED=0 go build -o /tmp/cf-idp-proxy ./cmd/cf-idp-proxy)
CF_IDP_REVOKE_TOKEN="$REVOKE_SECRET" /tmp/cf-idp-proxy \
  -bind "$SERVER_IP:9443" -cert "$TLS_CERT" -key "$TLS_KEY" \
  -proxy-socket /run/user/1000/cf-shared/session.sock \
  -issuer "https://idp.example.internal" -client-id cf-web \
  -redirect-url "https://$SERVER_IP:9443/auth/callback"
```

回调需要发起登录的浏览器持有该事务的短期 Cookie。账号映射只读取 `-user-claim` 指定的字符串声明，默认使用 `preferred_username`。生产身份源应为该声明提供非空且唯一的账号标识，网关按此值匹配账号清单。

本机 Lima + Playwright Chrome 的测试身份源登录、串流中撤权、次席接手与登出回归入口为 `bash tests/lima_idp_proxy.sh 新报告.json`。

## 多实例与多宿主集群

同一 Linux 宿主运行多台独立 Cuttlefish 实例时，为每台实例准备独立的运行目录，分别以 `CF_RUN`（或 `CF_RUN_1`）、`CF_RUN_2` … `CF_RUN_<N>`（`1..64`）指向对应目录，`cfctl.py --device linux-<N>` 会自动按实例号分配 `--base_instance_num=<N>`、ADB 端口 `6520+N-1`、`vsock_guest_cid=15+N`、`cvd-<N>` 及独立 WebRTC 信令端口 `8443+N-1`。`cf-shared` 会从 `$CF_RUN/cuttlefish/assembly/cuttlefish_config.json` 自动识别目标设备与信令端口（亦可用 `-device`、`-cvd-id`、`-cvd-webrtc-port` 显式覆盖）。双实例并发与单台重启隔离回归见 `bash tests/lima_multi_instance.sh 新报告.json`。

需要跨多台实例或多台物理宿主做用户隔离放置与节点容灾时，启动协调器 `./cmd/cf-cluster`，并在各 `cf-shared` 节点传入 `-cluster-url` 与 `-node-id`：

```sh
(cd shared && CGO_ENABLED=0 go build -o /tmp/cf-cluster ./cmd/cf-cluster)
CF_CLUSTER_NODE_TOKEN="$NODE_TOK" CF_CLUSTER_CLIENT_TOKEN="$CLIENT_TOK" \
  /tmp/cf-cluster -bind 127.0.0.1:8780 -heartbeat-ttl 15s -max-per-host 2 -min-free-gib 2

CF_CLUSTER_NODE_TOKEN="$NODE_TOK" /path/to/cf-shared -run "$CF_RUN_2" -cfctl "$PWD/cfctl.py" \
  -accounts /path/to/accounts.json -port 8890 -media-port 8891 \
  -cluster-url http://127.0.0.1:8780 -node-id host-b -public-url "https://host-b.internal:9444"
```

客户端或上层入口通过 `POST /api/placements/acquire`（`{"user":"alice"}`）取得满足单宿主并发配额与磁盘余量阈值的粘性实例地址；当某宿主心跳超时或状态异常时，`cf-cluster` 自动将受影响用户的下次请求故障切换至存活宿主（`failover: true`）。本机双节点实机回归见 `bash tests/lima_cluster.sh 新报告.json`。

三个 Lima 回归入口使用已配置的 `cf-qa`、`/mnt/parity` 只读共享目录和 QA CVD 数据卷。先准备 `web-crosvm-01`、测试账号清单和设备镜像；首次创建 `web-crosvm-02` 时，双实例用例会按需将专用 QA 卷扩至 54 GiB，随后可运行集群用例。入口从当前检出复制测试脚本和 Python 模块，构建 Linux/arm64 网关及对应工具。IdP 用例使用本机回环端口 8943、8910、18991，需要 Chrome 和 Playwright；可用 `CF_PLAYWRIGHT_PYTHON` 指定装有 Python Playwright 的解释器。节点一次执行一个用例。来宾先把本轮夹具复制到自己的临时目录，再记录实例和服务状态。初始实例须已停止或 Android 已就绪。双实例用例会重启第一台 Android 实例。

用例退出时，来宾清理本轮的隔离标记，按初始状态恢复并复查实例，重新启动先前处于 active 的服务或定时器。恢复失败会返回非零退出码。SSH 断连后的清理使用来宾临时目录中的文件。离线故障用例和专用节点的实测范围见[验收记录](../TASKS.md)。

## 使用与存储

- 用户取得控制权后可触摸、拖动、输入受支持的按键，并保存当前视频帧为 PNG。截图保存到操作人的浏览器下载目录。释放控制权后下一位用户可继续操作原来的 Android 界面。
- 管理员可收回当前租约、启动、关机、采集诊断及上传 APK。改变设备状态的任务要求设备已释放。一次只运行一个后台任务，重复的请求标识返回原任务。节点每四秒核对一次 VM 实际状态。服务重启后租约失效，未完成任务标为中断，管理员可查看实际状态后提交新请求。
- 每个管理员拥有独立 APK 目录。单包上限 128 MiB，每账号最多 64 个文件、256 MiB。已完成的上传保留到管理员离线清理，同名文件会被拒绝。设备释放后，管理员可从已上传列表选择同一文件重新安装。客户端断开时回收部分上传，服务重启时也会回收未完成的上传。诊断仅供管理员查看。任务及诊断保存在 `$CF_RUN/.cf-shared`，控制权变化记录在网关标准错误输出。
- 默认租约为 45 秒，浏览器有连接时续约。测试可用 `-lease 9s` 验证超时。该服务目前按单台 Android、默认显示器和单控制者设计。

## 关机备份与恢复

在专用 Linux 节点关闭网关，使用 `cfctl device stop` 正常关机，再运行下列命令。导出要求运行目录无活动实例，同时取得网关锁和生命周期锁。目标目录必须为新目录。GNU tar 与 zstd 保存稀疏磁盘、镜像、宿主包、CVD 配置和来宾持久状态。节点管理记录、日志、运行时管道和套接字不进入设备备份。

```sh
python3 -B shared/cold_backup.py export "$CF_RUN" "$NEW_BACKUP_DIR"
python3 -B shared/cold_backup.py restore "$BACKUP_ON_SEPARATE_STORAGE" "$NEW_DATA_DIR"
```

将备份目录完整复制到独立存储后，从该副本恢复。恢复程序在临时目录核对归档 SHA-256、逐项检查路径并恢复文件，全部成功后才使用目标目录名。备份含 Android 数据与测试设备密钥，需要私有存储权限。CVD 复合磁盘和写入层会记录绝对路径；启动恢复副本时，将新的数据卷挂载到清单记录的原路径。本仓库在隔离的 Linux 挂载命名空间完成此步骤。[恢复实机用例](../tests/shared_restore.sh)

## 回归

`go test -race ./...` 在 `shared` 目录运行。三账号浏览器测试使用 Playwright 和 Chrome，凭据 JSON 的键为 `alpha`、`bravo`、`admin`，值为对应测试凭据。测试先在专用来宾打开 `dev.cuttlefish.cfctl.fixture/.FrameActivity` 的黑色页面。每次运行使用新的报告目录。

```sh
node tests/shared_web.cjs http://127.0.0.1:8790 "$TEST_LOGINS" "$NEW_REPORT" --expiry
node tests/shared_admin.cjs http://127.0.0.1:8790 "$TEST_LOGINS" stop "$NEW_STOP_REPORT"
```

`--expiry` 需要 5–15 秒的测试租约。设置 `CF_FIXTURE_APK` 可同时测试 APK 分块上传、摘要及安装结果。设置 `CF_TEST_PORTAL_AUDIO=1` 并以 `--ez test_audio true` 启动测试页，可检查共享网关的浏览器端测试音。启停回归只用于专用实例。

## 单客户端局域网联调

Lima 使用 NAT 时，可在 Linux 上保持网页、媒体监听在回环，仅对浏览器发布 Mac 的局域网媒体地址。用现有测试账号清单中一个普通用户的记录作为 `$TEST_ACCOUNTS`。在已启动的 CVD 节点运行网关。

```sh
/path/to/cf-shared -run "$CF_RUN" -cfctl "$CF_CLI" -accounts "$TEST_ACCOUNTS" -advertise-ip "$MAC_LAN_IP"
```

在 Mac 上建立到该 Lima 实例的两个本地 SSH 转发。下列命令适用于本仓库的 cf-qa。若已有回环监听，先核对归属并复用。网页代理在 Mac 终止 TLS，媒体使用独立的 WebRTC DTLS 连接。两个外部端口均在转发前校验 TCP 连接源地址。`CLIENT_IP` 使用指定测试客户端的局域网 IPv4。使用同一台 Mac 预检时将其设为 `MAC_LAN_IP`。为 HTTPS 提供包含 Mac 地址 IP SAN 的证书和私钥。

```sh
ssh -F .local-cf/lima/cf-qa/ssh.config -O forward \
  -L 127.0.0.1:8790:127.0.0.1:8790 -L 127.0.0.1:8791:127.0.0.1:8791 lima-cf-qa
(cd shared && go build -o "$RELAY_BINARY" ./cmd/lan-relay)
"$RELAY_BINARY" -bind "$MAC_LAN_IP" -client "$CLIENT_IP" -cert "$TLS_CERT" -key "$TLS_KEY"
```

客户端打开 `https://<Mac IPv4>:9443/`。原始 CVD 和 ADB 不需要设置端口转发。使用 Mac 自身作为唯一允许的客户端时，也可在该 Mac 打开 `http://127.0.0.1:8790/` 并登录。媒体仍经指定的局域网地址。浏览器回归在独立 Chrome 进程固定本次证书公钥，可核对解码、触控、键盘、释放以及 ICE 实际选中的地址。运行回归前，在专用 Android 设备进入测试应用，将 FrameActivity 冷启动到黑色初始画面；若设备处于滑动锁屏，先唤醒并上滑。联调结束后退出 relay 并用相同转发参数执行 `ssh -O cancel`。

```sh
node tests/shared_lan.cjs "https://$MAC_LAN_IP:9443" "$USER_TOKEN_FILE" "$TLS_CERT" "$NEW_REPORT"
```

## 节点状态和磁盘告警

在 Linux 节点以运行 CVD 的用户执行。阈值由部署方指定。本例为 2 GiB。报告分别记录 Android 数据卷与系统卷、节点名、运行目录、设备状态，以及在线核实的 Android 构建指纹。设备离线时，历史构建附带最后核实时间。数据卷或系统卷余量低于阈值时，命令返回 2。设备查询错误返回 1。

```sh
python3 -B shared/node_report.py --run "$CF_RUN" --cfctl "$CF_CLI" --minimum-gib 2 \
  --output "$CF_RUN/.cf-shared/node-inventory.report"
```

[用户级 systemd 单元](deploy)提供网关托管及五分钟检查。将单元安装到 `~/.config/systemd/user/`，在 `~/.config/cf-shared/node.env` 以绝对路径设置 `CF_GATEWAY`、`CF_RUN`、`CF_CLI`、`CF_ACCOUNTS`、`CF_REPORT`、`CF_MINIMUM_GIB`。可选项 `CF_GATEWAY_ARGS` 传入媒体发布参数。若 CVD 使用自带的 ADB 等工具，显式设置含运行目录 bin 的 PATH。挂载 Android 数据卷、准备测试宿主的 KVM 配置后执行 `systemctl --user daemon-reload` 和 `systemctl --user enable --now cf-shared.service cf-node-report.timer`。通过 `journalctl --user -u cf-shared -u cf-node-report` 查看网关和磁盘告警。停止网关保留 Android；关机使用设备管理操作。外层 Linux 重启后需重新准备挂载与 KVM 配置。本次 Lima 联调仅加载运行时单元。

## 启动现有的 Mac 本机实验节点

对于已准备好的 cf-qa 数据卷、宿主包、共享账号清单及本仓库的 Lima 配置，可从仓库根目录运行以下命令。首次构建在 shared 内执行 `CGO_ENABLED=0 GOOS=linux GOARCH=arm64 go build -o ../.local-cf/parity/share/cf-shared-handoff .`。账号清单位于只读共享目录的 web-lan-alpha.json。此入口沿用已部署的实验设备。

```sh
bash shared/lima-start.sh
```

启动命令检查卷归属、KVM、共享内存大页和 Android 状态，复用已有服务与 SSH 转发。外层节点重新启动且缺少网关单元时，命令在节点运行时目录加载网关和磁盘检查定时器。页面通过 Mac 回环 8790 访问。已配置单客户端 LAN 转发器时，可在冷启动前以 `CF_ADVERTISE_IP` 指定 Mac 的媒体地址。已有服务仍使用它启动时的参数。

设备占用时普通用户可排队或取消排队；同一账号限一个队列位置。释放或撤销后，队首获得一个租约时长的领取期限。队首断线、取消或逾期时轮到下一人。浏览器显示上游连接状态、收到的视频包、已解码帧数、输入通道状态和可获得的 RTT。持有人可以重连媒体并保留租约。

关机导出和恢复命令都支持可选参数 `--report 新文件路径`，记录成功状态、操作耗时和成功时的压缩归档字节数。报告应保存在源目录和目标目录以外。导出时长包含打包和计算摘要，恢复时长包含校验和解包；另行记录关机、跨机传输及恢复后启动耗时。

### 快速交接

可使用 `-source-grace 20s` 减少短时间内反复向 CVD 请求 SDP offer 的次数。浏览器每次新建 WebRTC 连接。只要尚有按下的触点或按键、输入发送缓冲区非空、上游未连接或没有收到视频包，网关就会关闭设备端连接。满足复用条件时，上游在空闲期继续向网关传输编码数据；此时没有浏览器接收这些包。到期后关闭上游。新持有者连接成功后，网关请求 VP8 关键帧并发送固定的显示刷新命令。浏览器等待首帧时可重试刷新，网关限制请求频率。默认值为零，允许的范围为零到一分钟。Lima 测试启动脚本为该节点指定 20 秒。

可用 `node tests/shared_reconnect.cjs HTTPS地址 测试令牌文件 证书 新报告.json` 核对当前连接已解码视频和输入通道就绪。增加 `--check-grace` 可从新启动的网关验证首轮新建、连续 11 次复用、超过保留期后重建，以及上一位用户遗留按键后的重建；该模式需要正的保留时长。增加 `--idle-series` 可对每次间隔超过保留期的 12 个连接单独验收。

若刚创建的上游连接在触点或按键仍按下、或输入缓冲仍有数据时结束，启用保留期的网关会关闭该连接。再次申请可立即取得租约；新的 CVD offer 请求最早在上一连接创建时间加上保留期后发出，此等待上限为 20 秒。页面显示等待状态。已持续使用超过该时长的连接没有额外等待。

启动时可设置 `CF_LIMA_TIMINGS=/新路径/boot.json`。报告记录 Lima 就绪、来宾 Android 与服务准备、总计到 Web 入口就绪的整秒耗时。浏览器可交互时间由 `tests/shared_lan.cjs` 独立测量，分别从申请控制权计至首帧和首次触摸变色。

同机恢复演练可运行 `bash tests/lima_backup.sh 新实验名称`。该脚本用于仓库的专用 cf-qa 配置。先读取测试标记摘要，再停止网关和 Android，导出到 Linux 新目录，通过 SSH 将归档复制到 Mac，并从 Mac 只读共享目录恢复到 Linux 新目录。演练核对恢复后标记、测试应用和原写入层摘要，结束时重新启动原服务。归档在 `.local-cf/parity/share/web-实验名称/`，耗时和 Linux 副本路径在 `.local-cf/lan-test/实验名称/`。演练全程在同一台 Mac，不包含异机存储。

### 任务与诊断保留期

在节点上运行 `python3 shared/retention.py "$CF_RUN" --job-days 90 --diagnostic-days 30` 查看符合条件的已结束任务和诊断数量。天数仅作示例，部署者可指定更短的诊断保留期。默认只预览。确定保留期后，关闭网关，在相同命令末尾加 `--apply` 执行，再正常启动网关。清理要求取得该实例的网关锁。已过期任务只保留请求标识和过期状态，客户端重试旧标识时会被拒绝。运行中的任务、应用文件和备份不参与此清理。

专用测试 Android 冷启动后若已有画面且输入通道就绪，但应用收不到点击，可检查 `adb -s 127.0.0.1:6520 shell dumpsys input`。本机一次失败中，NotificationShade 在应用窗口上方占据 720 × 1280 的全部可触摸区域，ADB 点击同样没有到达应用。测试来宾重新息屏、唤醒、解锁并回到测试应用后恢复。[复现记录与核对步骤](../PERFORMANCE.md#冷启动后的首帧与输入) 日常使用时先核对当前显示的系统界面；专用测试页准备脚本会切换应用，只用于测试节点。

### Mac 登录会话内的单客户端转发

准备好现有证书、私钥和转发器后，设置 `CF_ADVERTISE_IP` 为 Mac 的内网地址、`CF_CLIENT_IP` 为唯一获准的客户端地址，运行 `bash shared/lima-lan.sh start`。同机验收时两个变量填同一个 Mac 地址。使用 `bash shared/lima-lan.sh status` 查看当前登录会话的任务，`bash shared/lima-lan.sh stop` 撤下监听。launchd 在转发进程退出后负责重新启动；plist 位于仓库实验目录，注销后需重新执行启动命令。Lima 后端仍通过 `shared/lima-start.sh` 启动。切换白名单时，先停止任务并移走旧 plist，再按新授权启动。

### Linux 本地告警

`cf-node-report.service` 检查失败时触发 `cf-node-alert@.service`。使用 `journalctl --user -t cf-node-alert -p err` 读取来源单元、退出状态和 invocation ID。单元默认将告警写入本机 journal。

接收端支持 JSON POST 时，可把 [alert-webhook.conf](deploy/alert-webhook.conf) 安装为用户单元目录中的 `cf-node-alert@.service.d/10-webhook.conf`，在 `~/.config/cf-shared/alert.env` 设置 `CF_ALERT_SENDER` 为 [alert_webhook.py](alert_webhook.py) 的节点绝对路径、`CF_ALERT_URL` 为接收地址，随后执行 `systemctl --user daemon-reload`。环境文件使用 0600 权限。外部地址使用 HTTPS，回环 IP 可使用 HTTP。请求体包含 `unit`、`result`、`exit_code`、`status` 和 `invocation`。接收端可按 `invocation` 去重。连接错误、HTTP 429 和 5xx 最多尝试三次，最终失败会使告警单元失败，原 journal 事件保留。

在本仓库的专用 Lima 节点执行 `bash tests/lima_alert.sh`，测试程序为独立的高阈值检查启动回环接收器。接收器第一次返回 503，第二次返回 204。测试核对两次请求和 journal 的 invocation ID，结束后清理本次单元配置。接入实际告警系统时需单独验收接收和通知。
