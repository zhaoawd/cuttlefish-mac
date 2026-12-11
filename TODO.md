# Android 共享 Web 版与 Mac 个人版实施计划

更新于 2026-12-11。范围依据是两种用途：内网用户通过浏览器接续操作同一台 Android VM（或由多宿主协调器按配额放置独立实例）；Mac 用户在自己的机器上运行 Android，并可将不同应用放到独立窗口。本文的勾选状态表示仓库已有实现及验收记录。历史实验、构建编号和日志位置见 [TASKS.md](TASKS.md)，复跑说明见 [README.md](README.md)。

## 交付目标与设计取舍

| 场景 | 用户可以完成什么 | 首版设计与主要代价 |
| --- | --- | --- |
| 内网 Web 共享版 | 登录、查看设备是否被占用、取得控制权、看到连续画面并操作；交接后下一人看到原应用和数据 | 建议先部署一台 ARM64 Linux/KVM 宿主和一台 CVD。一次一人控制，其他人只看占用状态。团队共享已登录的 Android 账号和应用数据。若需要个人数据隔离，应改用每人独立实例。 |
| Mac 个人版 | 在 Apple Silicon 上准备并启动本地设备，打开应用，用键盘和触控板操作；退出和重启后保留数据 | 保留已验证的 Cocoa 整屏入口。应用独立窗口先采用 Android 虚拟显示器和可测量的视频传输路径。兼容性和测量结果决定是否投入宿主 GPU 渲染或共享纹理。 |

建议按用户可完成的操作划分实现。两端共用镜像标识、目标实例校验、设备命令和诊断。Web 服务管理账号、控制权和媒体会话；Mac 客户端管理本地窗口、焦点和输入。Linux 的 WebRTC 与 Mac 的应用窗口可分别交付。单台共享 VM 可以固定实例号，首版无需集群调度。

### 执行位置和产品差异

| 实现 | Android 在哪里执行 | 管理和交互单位 |
| --- | --- | --- |
| 本项目共享版 | 自管 ARM64 Linux/KVM 上的 Cuttlefish；本机验证使用 Lima 嵌套虚拟化 | 多个用户排队操作同一个持久设备，一次一位控制者。网关在交接时撤销旧媒体与输入。 |
| 本项目 Mac 个人版 | Apple Silicon 上的本地 Android VM | 一个用户、一套 Android 数据。每个应用可有一个虚拟显示器和 Mac 窗口。 |
| 华为云 CPH | 产品文档所述架构使用云端 ARM 服务器、GPU 和 MonBox 容器 | 按服务器规格提供多台云手机，通过管理控制台或 API 管理。[厂商架构说明](https://support.huaweicloud.com/productdesc-cph/cph_prod_0002.html) |
| Android Studio Emulator | 开发者电脑上的 Android Virtual Device | 每个 AVD 独立保存用户数据，可选择设备配置和 API 级别进行开发测试。[Android 官方说明](https://developer.android.com/studio/run/emulator) |
| AndroMeld 官网介绍的手机连接模式 | 应用继续在配对的 Android 手机上执行 | Mac 显示独立应用窗口，并回传输入。官网列有 USB、Wi-Fi 和远程连接。[官方说明](https://andromeld.catchingnow.com/) |

### 两套客户端的运行路径

```text
内网浏览器 ── HTTPS/WSS ── 单客户端入口 ── 网关身份、队列、独占租约 ── 设备管理任务
    └──── WebRTC / ICE TCP ───────────── 网关 RTP 转发 ── Cuttlefish WebRTC ── Android
                                            └── 校验租约后转发输入
Mac 启动器 ── cfctl ── 在目标虚拟显示器启动 Android 应用
    └── 每个应用的 scrcpy 窗口 ← Mac 解码与呈现 ← 编码视频 ← Android 显示器输出
```

共享网关沿用 CVD 的编码媒体，浏览器端每份租约有独立连接。Mac 独立窗口实际使用了 Android AVC 软件编码、Mac VideoToolbox 解码和 Metal 呈现。整屏 Cocoa 入口可单独使用。两端共用设备生命周期和应用操作接口，窗口管理和网页认证各有自己的状态。[网关实现](shared/media.go) · [窗口实现](desktop_windows.py) · [性能报告](PERFORMANCE.md)

## 本机交付进度

最终验收时，原共享设备和节点检查计时器均在线，现有普通账号通过浏览器触摸、键盘和释放测试；个人版性能实例已关机。三轮 Lima 冷启动均可操作，关机归档已在新目录启动并读回随机标记。Web 固定视频晚间三轮 P95 均为 33.3 ms，满足本机门槛；此前 30 fps 串流下的 50 ms 仍待解释。Mac 独立窗口模式三轮同时滚动已达到每窗每秒至少 30 个不同画面，Cocoa 主窗口同时开启的对照仍有掉帧。真实第二台物理客户端有线内网串流及 Mac 个人版整机睡眠已验收；Wi-Fi 空口延迟、生产团队身份源、实际告警接收端、部署保留期与异机灾备（以及共享版 Lima 节点睡眠）仍取决于目标环境或依用户决定暂缓。最终网页检查（`.local-cf/lan-test/final-user-entry.json`） · 运行服务（`.local-cf/lan-test/final-services.log`） · [完整性能与恢复结果](PERFORMANCE.md)

| 交付项 | 实际结果 | 证据 |
| --- | --- | --- |
| 本机 CVD WebRTC | 同一 Apple Silicon Mac 的 Chrome 连续两次建立连接。首帧 1.61、1.37 秒；两次点击变蓝、空格变黑，收到 VP8 视频和含 770/1336 Hz 目标音的 Opus 音轨。专用 Lima 节点使用共享内存透明大页策略 `force`。 | 原始样本（`.local-cf/performance/web-thp-tone-end/result.json`） |
| 共享控制 | 网关转发编码后的 RTP 包，校验用户输入，持有两端的 WebRTC 连接。三账号测试验证并发申请、撤销后旧输入被拒绝、保留的旧媒体断开、接手后原画面可继续操作，以及过期释放。已从经网关转发的浏览器音轨检出测试双音。 | 浏览器报告（`.local-cf/performance/shared-release/result.json`） · [运行说明](shared/README.md) |
| 设备任务与数据 | 网关保存请求标识、操作人、任务状态和结果，核对实际设备状态。已验证管理员启停、重复请求、诊断读取、上传摘要和 APK 安装。启动和关机各测一次，浏览器观测为 29.41 秒和 3.27 秒。已将关机备份保存到 Mac，再从该备份在 Linux 新目录恢复启动，读回应用和数据标记，原写入层校验一致。 | [备份与恢复用例](tests/shared_restore.sh) · 恢复记录（`.local-cf/performance/shared-lab/restore-verified-02.log`） |
| Mac 首次准备 | 新目录校验构建 14781626 的设备 ZIP，检查工具和解压空间，完成磁盘组装。第一次启动安装 APK 并写数据标记，关机后再次启动读回二者。 | 实机日志（`.local-cf/performance/first-install.log`） |
| Mac 窗口管理 | 新增可启动应用列表、按包聚焦和关闭、新窗口尺寸与密度。双窗口测试覆盖不同应用的首个按键、滚动、点击、尺寸变化和一窗关闭后另一窗继续工作。两窗关闭后，Android 释放了两个虚拟显示器。 | 桌面回归（`.local-cf/performance/windows-desktop-pixel/result.json`） |

共享网关在同一 Mac 的 Chrome 与 Lima 嵌套节点间完成 3 轮变色回归，每轮 100 次。浏览器提交触摸到解码视频变色的 P50 为 116.2、116.5、116.6 ms，P95 为 117.4、117.5、117.4 ms。该测量包括网关、Android 和视频返回路径，未覆盖物理输入、屏幕发光或目标内网。Mac 两种窗口的采样从 ADB 开始，计时范围不同。原始样本（`.local-cf/performance/shared-lab/latency.json`） · [采样程序](tests/shared_benchmark.cjs)

同机客户端联调已通过。Chrome 使用 Mac 的局域网 IPv4 建立 HTTPS/WSS 连接，登录既有普通测试账号，在同一地址选中 TCP 8791 媒体候选，完成点击变蓝、空格恢复黑色和释放。两个入口只接收配置的单一源地址。另从回环源地址连接这两个局域网端口，连接均在转发前关闭。Mac 用户也可使用回环网页入口。物理网络传输和接入点策略仍待跨设备验证。浏览器与 ICE 记录（`.local-cf/lan-test/mac-after-reset.json`） · Mac 用户入口记录（`.local-cf/lan-test/mac-user-entry.json`）

Mac 两个静态应用窗口在可见和最小化状态各采样 120 秒，每个窗口每种状态采样 25 次。可见时两个 scrcpy 进程 RSS 分别为 84.1–98.0、92.8–106.5 MiB，最小化时为 69.3–89.7、63.6–93.6 MiB。两种状态下两个进程的 `ps %cpu` 样本中位数均为 0.0%。这些数值只覆盖 scrcpy 客户端进程和本次采样时段。关闭后 Android 已释放两个虚拟显示器。复跑时给 `tests/mac_windows.py` 增加 `--sample-seconds 120`。原始采样（`.local-cf/lan-test/mac-resources/result.json`）

同机 HTTPS 入口三轮各 100 次浏览器触摸至视频变色采样全部完成。P50 分别为 166.9、166.9、166.8 ms，P95 分别为 183.9、199.9、183.7 ms。此轮关闭 Mac 个人版测试 VM，Lima 服务端、Mac 转发和 Chrome 均在同一物理机。结果不含 Wi-Fi 空口传输。原始样本（`.local-cf/lan-test/latency.json`）

## 已有功能

- [x] **运行环境。** QEMU/HVF 直启和 Darwin CVD 均已启动 Android 16 ARM64；Linux ARM64 的 KVM 和 TCG 路径已有验收。Linux KVM 记录包含 Lima 嵌套环境，生产目标机的容量仍待测。[启动和构建说明](README.md) · [宿主管理](cvd_host.py)
- [x] **设备管理与诊断。** 按实例名启停、等待系统就绪，核对监听进程和端口归属；CVD 另核对来宾序列号。ADB、串口、QMP 和内核日志可区分宿主运行、Android 启动和来宾关机状态。[设备命令](cfctl.py) · [CVD 回归](tests/test_cvd.py)
- [x] **应用与输入。** APK 和拆分包安装、升级、卸载，应用启动，点击、滑动、按键、控件查找、Unicode 文本替换、截图和日志。真实 APK 已在 Darwin 和 Linux 上执行同一流程。[真实应用回归](tests/real_app.py)
- [x] **本机自动化接口。** HTTP 和 WebSocket 共用 CLI 命令执行逻辑，支持 Bearer token、APK 上传和诊断文件下载。服务以单个 token 和共享文件目录工作，WebSocket 返回命令结果。共享网关单独提供用户身份、浏览器媒体流和控制权。[本机 API](cf_api.py)
- [x] **实例和快照。** Mac 直启实例支持独立克隆、写入层、关机快照；符合磁盘格式要求的实例支持运行中快照。专用 Darwin CVD 可在断开并重连外设的模式下恢复内存和磁盘。Linux CVD 有冷恢复实验，通用实例 CLI 的克隆和关机快照仍限于直启磁盘布局。[实例存储](instance_store.py) · [CVD 快照](cvd_snapshot.py) · [冷恢复验收](tests/ota_cold_restore.py)
- [x] **设备与系统回归。** 已覆盖 Recovery、Fastboot、A/B OTA、真实应用、软件渲染、音频、相机、Wi-Fi、蓝牙 LE 及模拟蜂窝的具体场景。已有离线 CI、双宿主硬件验收和双直启实例稳定性采样。图形用例验证离屏像素，音频用例验证播放游标；二者均不能给出浏览器交互延迟。[设备验收](tests/host_acceptance.py) · [报告比较](tests/compare_hardware.py) · [稳定性测试](tests/test_stability.py)

## 实施计划与缺失模块

### 阶段一：建立基线，验证两条显示路径

- [x] **共用测试环境。** 专用直启克隆、输入变色与固定速度滚动页面、来宾帧时间采样和宿主窗口变色回归已通过。报告含 APK 摘要、来宾指纹及 QEMU 参数。下文列出复跑命令和采样边界。
- [x] **本机 Web 串流。** Chrome 在已启动的 CVD 上完成两次连接、触控、键盘和音频回归。
- [x] **目标内网串流。** 已于 2026-12-11 使用真实第二台物理客户端 Ubuntu `x86_64`（`kolarU`、`enp131s0` `192.168.50.116`、Chrome `158.0.8127.88`）通过局域网访问 Apple M5 Pro（`192.168.50.112`、`lan-relay` 单客户端白名单 `9443`/`8791`，非白名单源地址被拒绝，ICMP RTT 平均 `3.09 ms`）完成全量验收：首帧 `331.0 ms`、输入就绪 `339.6 ms`、首次触摸变蓝 `478.5 ms`、空格恢复黑色并释放；核对 `video/VP8`（223 帧连续解码）与 `audio/opus`（48 kHz 检出 770/1336 Hz 双音，`-73.1 / -72.3 dB`，信噪比 > 26 dB）、ICE TCP 候选 `192.168.50.112:8791`（RTT `3–4 ms`）；12/12 连续重连（首轮 `328.4 ms`，复用 `281–594 ms`）与租约内重连（`1310 ms`）全部通过；3 × 100 次跨机触控变色延迟 P50 均为 `166.8 ms`，P95 为 `183.8 / 199.7 / 187.7 ms`（均低于 `220 ms` 门槛）。当前 Linux 启动参数已打开 WebRTC，Darwin 默认关闭。原始报告（`.local-cf/lan-test/ubuntu-lan/`） · [Linux 启动实现](cvd_host.py) · [媒体与音轨校验](tests/shared_lan_media_check.cjs)
- [x] **Mac 应用独立窗口。** 已在一台 VM 上按包打开两个独立显示器，核对两应用的点击记录和显示器 ID、调整窗口后的来宾尺寸与解码纹理，以及关闭一个窗口后另一个应用继续响应。实测使用 Android 软件 AVC 编码、Mac VideoToolbox 解码和 Metal 呈现。[双窗口回归](tests/mac_windows.py) · 本机验收记录（`.local-cf/performance/windows-live-log/result.json`）

嵌套 Linux 的 QEMU/KVM 对照中，浏览器 Chrome 已发现 `cvd-1`、ICE 已连接，等待 45 秒后视频元素仍为空，控制台报告 `Unknown display id: 0`。启动日志给出 QEMU 输出 `-vnc 127.0.0.1:544`，WebRTC 同时监听 Wayland 套接字。尚缺 QEMU 向该套接字提交帧的证据。浏览器报告（`.local-cf/performance/web-lima-01/result.json`） · 宿主日志摘要（`.local-cf/performance/web-lima-01/host.txt`）

独立的 crosvm 对照采用相同构建和来宾 SwiftShader。启动参数将显示输出接到 `frames.sock`；Chrome 首次连接在 2.07 s 收到可解码画面，统计记录 3 个 VP8 帧，第二次连接 45 s 超时。该来宾的 ADB 已在线并通过序列号核对。启动约 698 s 时 Android 包管理服务仍未注册，日志记录 Zygote 的 JIT 线程收到 SIGABRT。框架失败和重连失败各自的原因未查明。该次实验未完成应用点击、键盘和音频验收。后续本机实验的两次完整连接已通过，见上表；早期 Zygote 异常的根因未单独证实。需要判断问题是否与嵌套虚拟化有关时，可在原生 ARM64/KVM 宿主上做对照。性能与容量在实际部署硬件上测量。浏览器媒体报告（`.local-cf/performance/web-crosvm-media/result.json`） · crosvm 日志摘要（`.local-cf/performance/web-crosvm-boot/host.txt`）

两条显示路径可并行验证。Linux 浏览器串流可用即可推进 Web 版；Mac 创建虚拟显示器成功之后，仍须验证呈现、焦点和帧时间。若目标 App 拒绝在次显示器启动或内容受保护，应记录应用和具体表现，并保留整屏入口。

### 阶段二：交付一台内网共享手机

- [x] **本机账号与设备页。** 三账号回环测试覆盖未登录页面、普通用户的管理权限限制、管理员的安装包列表、排队退出和持有人退出。接手者收到画面且输入通道就绪。单客户端 HTTPS 入口完成退出、重新领取及后续触摸和键盘复测。设备健康状态与领取条件另有模拟节点回归。回环角色回归（`.local-cf/lan-test/logout-roles-01.json`） · HTTPS 退出回归（`.local-cf/lan-test/logout-lan-01.json`） · [状态用例](shared/main_test.go)
- [ ] **团队登录。** 受信 Unix 套接字身份映射、内置 OIDC + PKCE S256 认证代理 [`cf-idp-proxy`](shared/cmd/cf-idp-proxy/main.go)、网关私有控制端点实时撤权（`/auth/revoke`、`/auth/reload-accounts`）及代理模式登出交互均已实现，并通过本机 Chrome（Playwright）+ 实机 WebRTC 串流回归（首帧与输入就绪 `1323 ms`，撤权请求到浏览器清空视频并隐藏设备页 `7 ms`，随后验证退租，队列次席接手与 IdP 登出、伪造头 `401` 与内部端点 `403` 隔离均通过，报告位于 `.local-cf/lan-test/idp-proxy/result.json`）。待接入目标环境真实团队身份源 Issuer URL 后完成生产上线验收。[复跑脚本](tests/lima_idp_proxy.sh)
- [x] **独占控制与会话撤销。** 按设备保存控制者、租约期限和会话代次。验证两人同时申请时只有一人成功；主动释放、断线过期或管理员收回后，撤销旧媒体会话、输入通道及未执行的控制命令。用两个浏览器证明旧标签页无法继续看画面或输入，接手者可继续原有 Android 任务。
- [x] **单设备状态与后台任务。** 网关按 CVD 目录绑定设备并核对实际状态，串行执行启停、安装与诊断。任务记录含请求标识、操作人、结果与耗时。重启回归覆盖中断任务和重复请求。启动（`.local-cf/performance/shared-lab/admin-start.json`） · 关机（`.local-cf/performance/shared-lab/admin-stop.json`） · [回归用例](shared/main_test.go)
- [x] **实验节点资产记录。** 记录 Lima 节点、CVD 数据目录、实例名及经设备校验后取得的 Android 构建指纹。离线报告保留同一设备最后核实的构建和时间。报告与定时检查（`.local-cf/lan-test/service-check.log`）
- [x] **APK、截图与关机恢复。** 上传文件按管理员划分目录并限制容量，截图下载到当前浏览器，诊断由管理员读取。备份包含设备镜像和持久数据，已在新目录恢复启动并读回标记。
- [ ] **备份运维。** 本轮按用户决定暂缓异机灾备。同机测量完整导出、传输、恢复和停机耗时；已提供按天预览和离线清理的[可配置保留策略](shared/retention.py)，过期任务保留防止重复执行所需的请求标识。实际保留天数待运行方指定。本轮备份保存在承载 Lima 的同一台 Mac。
- [x] **Lima 节点运行维护。** 用户级 systemd 运行网关，每五分钟采集节点状态和磁盘余量。以高于实测余量的阈值验证命令退出码 2。运行说明包括节点准备、日志查询和单客户端 HTTPS 接入。[部署说明](shared/README.md)
- [x] **告警投递。** Lima 的独立阈值检查触发错误级 journal 事件和可选 JSON webhook。回环接收器首次返回 503，重试返回 204。两次请求和 journal 的 invocation ID 一致。演练记录（`.local-cf/lan-test/webhook-drill-01.log`） · [部署配置](shared/README.md#linux-本地告警)
- [ ] **目标部署验收。** 在实际部署宿主上测量容量，核对实际告警系统收到并通知。宿主、容量目标和接收端待部署方指定。

- [x] **排队与交接。** 等待者按申请顺序领取；重复排队保持原位置，队首离开或领取超时后顺延。浏览器可在保留租约时重建媒体连接。三账号排队和撤销已通过。修正后，部署入口通过 14 项连接与交接检查，独立新建连接通过 12/12；历史失败保留在[性能报告](PERFORMANCE.md)。[队列回归](shared/main_test.go) · 浏览器交接（`.local-cf/lan-test/queue-1795566031/result.json`）
- [x] **本机服务恢复。** Lima 冷启动后核对数据卷与 KVM，启动 Android、网关和节点检查计时器，恢复 Mac 回环转发。已实测重启后 HTTPS 触摸与键盘操作。[启动脚本](shared/lima-start.sh) · 浏览器记录（`.local-cf/lan-test/cold-browser.json`）

### 阶段三：交付 Mac 个人版

- [x] **本地安装与启动。** 提供镜像选择或准备入口，核对校验值、磁盘空间和所需工具；显示启动进度、可操作状态和失败原因。用新的用户数据目录完成首次启动、安装 APK、关机和重启，核对数据保留。
- [x] **普通应用窗口与重启。** 可列表、启动、聚焦和关闭窗口。实测从竖向 480 × 608 调整为横向 640 × 448，解码纹理随尺寸变化。冷重启测试应用后仍使用同一虚拟显示器，两个应用都能继续接收输入。窗口重启报告（`.local-cf/lan-test/mac-landscape/result.json`）
- [x] **窗口兼容性。** Android 设置和 v2rayNG 2.3.14 分别在次显示器打开，宿主纹理由 720 × 1280 调整为 640 × 448。测试在 v2rayNG 所属显示器关闭首次通知权限提示并为本次安装固定拒绝状态。两个应用经启动器切回显示器 0 时复用同一可见镜像。固定方向测试应用显式拒绝次显示器后也通过该入口回退。真实应用（`.local-cf/lan-test/real-windows-05/result.json`） · 拒绝后的回退（`.local-cf/lan-test/launcher-headless-fallback.json`）
- [x] **物理宿主睡眠与唤醒（Mac 个人版）。** 2026-12-09 在 Apple M1（macOS 27.0）上完成真实 147 秒 `Deep Idle` 整机睡眠与唤醒验收（`pmset` 记录 `17:30:53 → 17:33:20`）：QEMU、ADB、QMP、串口、`Cuttlefish.app` 及 `com.android.settings` 独立窗口均零重启/零断连恢复，锁屏期间自动挂起编码并在解锁后自动恢复，来宾 `boot_id` 与数据标记完好，唤醒后虚拟显示器 2 焦点、滚动与截屏均正常。共享版 Lima 节点整机睡眠仍未验收。
- [x] **输入与桌面集成。** 双窗口实测覆盖按窗口点击、滚动、键盘和缩放。独立编辑框支持宿主输入法选词后提交到已聚焦的普通 Android EditText，核对来宾窗口、控件路径和原值。已实测中文、emoji、选词确认和取消。输入法组合发生在 Mac 编辑框内。输入法回归（`.local-cf/lan-test/mac-ime-07/result.json`）
- [x] **呈现与资源释放。** 已测单窗、三窗活动、静止及最小化时的应用绘制、scrcpy 输出、宿主呈现与 CPU/RSS。短时跟踪记录了逐应用缓冲计数；关闭后按 PID 与显示器 ID 验证虚拟显示器、服务进程和活动编码器已释放。内部缓冲字节数尚不可见。[数据与限制](PERFORMANCE.md#mac-编码器释放与缓冲队列)

### 阶段四：按测量结果选择优化与扩展

| 待办 | 启动条件 | 完成条件或暂缓依据 |
| --- | --- | --- |
| [x] 宿主 GPU 渲染原型 | 阶段一或三显示来宾 SwiftShader 绘制占用主要帧时间，且导致目标负载不达标 | 已在 Apple M5 Pro 实测 Metal 硬件渲染 720×1280（GPU P50 `0.035 ms` / P95 `0.059 ms`；模拟 `surfaceless` 同步回读 `3.52 MiB/帧` 后墙钟 P95 `0.514 ms`、CPU 增至 `4.7×`），并核查来宾 `14781626` 内置 `vulkan.ranchu.so` 与 `composer.ranchu.apex`。源码复核发现 Meta QEMU 9.2.3 的 `virtio-gpu-rutabaga.c` 未序列化 3D 上下文，且 2D 资源未分配 `res->image` 会在 `savevm` 时触发空指针崩溃、破坏 `snapshot live-save/restore`；同时独立窗口由 `scrcpy` 虚拟显示器软编主导而非主显示器 `virtio-gpu`。结论：**暂不替换默认后端**，保留 SwiftShader 与完整快照/睡眠能力。实测报告（`.local-cf/lan-test/gpu-prototype/gpu_render_bench.json`） |
| [x] 本地共享纹理原型 | 本地独立窗口的编码、回读或排队占用主要延迟 | 已构建双进程 [`mac/shared_texture_proto.m`](mac/shared_texture_proto.m) 原型与回归 [`tests/test_shared_texture_proto.py`](tests/test_shared_texture_proto.py)，固定 Apple M5 Pro Metal 后端对照 `IOSurface` 零拷贝、`getBytes:` 回读+套接字复制、`VideoToolbox` H.264 硬件编解码三条路径（各 300 帧 + `720×1280 → 640×448` 动态缩放）。宿主原型的 `IOSurface` 路径每帧发送 36 B，接收确认 28 B；应用层免去 3.52 MiB 像素复制。来宾编码 CPU 收益待测。原型传输+呈现 P95 由 H.264 的 `28.34 ms` 降至 `13.82 ms`（净省 `14.52 ms`），双端总 CPU 由 `3.89 ms/帧`（回读复制）/ `1.51 ms/帧`（硬件编解码）降至 `0.67 ms/帧`，中心像素均在各路径的判定容差内、缩放旧面与关窗最终 `IOSurface` 内核回收全部通过。同时确认 macOS 默认禁止非全局 `IOSurfaceID` 跨进程查找，产品化须走 XPC/Mach port 传递与来宾 `virtio-gpu` blob 映射。实测报告（`.local-cf/lan-test/gpu-prototype/shared_texture_bench.json`） |
| [x] 多 VM 与多宿主 | 需要用户数据隔离，或单宿主实测容量不能满足需求 | 已参数化 Python/Shell/Go 全栈 CVD 实例号（`1..64`）、`CF_RUN_<N>` 目录、ADB 端口（`6520+N-1`）、`vsock_guest_cid`（`15+N`）与 WebRTC 信令端口（`8443+N-1`），并在本机 Lima 实测 `linux-1` 与 `linux-2` 并发运行及 `linux-1` 关机重启（`2.66s + 29.91s`）期间 `linux-2` PID、`boot_id` 与隔离数据零中断（`.local-cf/lan-test/multi-instance/result.json`）。新增集群协调器 [`cf-cluster`](shared/cmd/cf-cluster/main.go) 与网关 `-cluster-url` 心跳上报，在同一 Lima 上验证两个逻辑宿主注册、配额满时拒绝申请（HTTP `409`）和粘性放置。备用实例释放后，协调器用 `2.01 s` 检出网关失联；用户再次申请时获得备用实例。实机报告位于 `.local-cf/lan-test/multi-cluster/result.json`。磁盘余量阈值由 [Go 单元测试](shared/cmd/cf-cluster/main_test.go)覆盖。[双实例回归](tests/lima_multi_instance.sh) · [集群回归](tests/lima_cluster.sh) |

AndroMeld 官网描述了实体手机执行 Android 应用、Mac 显示独立窗口的模式。从逐应用窗口这一现象无法判断本地 VM 的帧传输方式。[产品说明及 FAQ](https://andromeld.catchingnow.com/)

本机安装的 AndroMeld 2.0.0 还包含 Android Runtime.xpc。检查该服务的动态链接可见 Virtualization.framework、libgfxstream_backend、Metal 和 VideoToolbox；其 Frameworks 目录还包含 libMoltenVK 和 libvulkan。以上证据支持安装包具备虚拟化和宿主图形后端，但仅凭动态链接无法确定某次窗口会话是否使用其中任何一条路径。可在已安装的 Mac 上用以下命令复核。

```sh
runtime='/Applications/AndroMeld.app/Contents/XPCServices/Android Runtime.xpc/Contents'
otool -L "$runtime/MacOS/Android Runtime"
ls "$runtime/Frameworks"
```

逐窗口显示路由、加速来宾绘制、把渲染结果送入宿主窗口是三个可分别改变的步骤。Android 可以在指定 display ID 打开应用，同时继续把该显示器合成到编码器的输入 Surface；本项目当前即使用此路径。即使 gfxstream 将来宾绘制交给宿主 GPU，呈现仍可能经历复制、编码或同步等待。若采用跨进程共享纹理，还需核实纹理所有权、完成栅栏，以及窗口关闭后的资源释放。AndroMeld 本地 VM 是否逐窗采用这种方式、节省多少延迟均待运行时验证。当前本项目已测得多窗软件编码和合成有显著 CPU 开销，绝对数值见性能报告；未做两产品同负载对照。

## 性能评测

### 当前实现与复跑入口

2026-11-24 至 25 日在 Mac17,9、Android 构建 14781626、QEMU/HVF、4 vCPU、3072 MiB、SwiftShader 下测试。原 Cocoa 配置的 720 × 1280 滚动场景三轮分别采集 4497、4498、4498 个来宾帧，回调丢失均为 0。Android 报告刷新率 37.496 Hz，各轮绘制耗时 P95 分别为 20.71、5.93、5.88 ms，第一轮偏高的原因未查明。三轮报告（`.local-cf/performance/cocoa-scroll-01/result.json`）

输入测试同时发现原 Cocoa 配置交换了红、蓝通道。Android 截图蓝色，窗口采样为红色占主导；直启采用与 Darwin CVD 一致的 `use-bgra=on` 后，100 次变色全部读回，P50 为 85.08 ms，P95 为 107.27 ms。指标包含 ADB 进程启动、Android 输入、窗口显示和捕获回调，不代表物理输入到像素发光的延迟。本轮同时启动过本机 Linux 实验节点，后续性能对照应固定宿主负载。修正前报告（`.local-cf/performance/input-color-check/result.json`） · 修正后原始样本（`.local-cf/performance/input-confirmed-01/result.json`）

同一副本随后使用相同测试 APK，在 720 × 1280 两条路径上各测三轮，每轮 100 次，600 次均成功。每轮用相同的 ADB 命令定向写入相应显示器，再用 ScreenCaptureKit 读取对应窗口。运行顺序为整屏→独立窗口、独立窗口→整屏、整屏→独立窗口；同期 Linux 对照实例正在启动。下表各项单位为 ms。

| 轮次 | 整屏 P50 | 整屏 P95 | 独立窗口 P50 | 独立窗口 P95 |
| --- | ---: | ---: | ---: | ---: |
| 1 | 84.74 | 109.21 | 109.63 | 135.97 |
| 2 | 83.93 | 100.66 | 99.86 | 129.32 |
| 3 | 84.51 | 100.85 | 110.69 | 138.60 |

独立窗口每轮 P95 比整屏高 26.75–37.75 ms。编码、缓冲、解码与合成没有分别计时，两种方式的鼠标事件路由也未包含在该指标中。每轮原始样本在 `.local-cf/performance/paired-{1,2,3}-{cocoa,window}/result.json`。

- Mac 的专用直启副本使用 `device clone --clean` 创建；已有设备的应用与数据保存在各自写入层中。执行期间选择独立且已启动的测试实例。下例以 `perf-baseline` 为实例名。构建输出与每个报告分别使用新目录。

```sh
mkdir -p .local-cf/performance/fixture
CF_BUILD_WINDOW_PEER=1 bash tests/apk/build.sh .local-cf/performance/fixture
python3 -B tests/frame_benchmark.py --device perf-baseline \
  --apk .local-cf/performance/fixture/v1.apk --out .local-cf/performance/scroll
xcrun swiftc -parse-as-library tests/mac_window_color.swift -o .local-cf/performance/window-color
python3 -B tests/mac_input_benchmark.py --device perf-baseline \
  --apk .local-cf/performance/fixture/v1.apk --observer .local-cf/performance/window-color \
  --out .local-cf/performance/input
# 用同一 APK 将 --path window 与 --path cocoa 分别写入新的报告目录。
xcrun clang -fobjc-arc -framework AppKit -framework ApplicationServices \
  tests/mac_window_action.m -o .local-cf/performance/window-action
python3 -B tests/mac_windows.py --device perf-baseline \
  --apk .local-cf/performance/fixture/v1.apk --peer .local-cf/performance/fixture/peer.apk \
  --action-tool .local-cf/performance/window-action --out .local-cf/performance/two-windows
```

- [来宾帧时间采样](tests/frame_benchmark.py)默认运行三轮，每轮预热 30 秒、采样 120 秒，原始帧数据写入 `round-*.txt`。刷新周期取自运行时实测，区分回调丢失、来宾窗口绘制耗时和宿主最终呈现。使用 `--mode static` 可测静止负载。
- [Cocoa 输入采样](tests/mac_input_benchmark.py)向已校验的专用设备写入 ADB 点击，用 ScreenCaptureKit 只读取对应 QEMU 窗口中的测试色。指标覆盖宿主发送命令到收到颜色通知，包含 Android 输入及屏幕采集开销。需要屏幕录制权限；每次采样保留时长，超时单独记录。双窗口输入回归另需 macOS 辅助功能权限。
- 浏览器回归需要 Playwright 和 Chrome。在已启动专用 CVD 的默认显示器打开测试 APK 的 `.FrameActivity`，从测试客户端执行 `node tests/web_display.cjs HTTPS_CLIENT_URL NEW_REPORT_DIRECTORY`。每次连接检查视频实际解码、点击变蓝和空格恢复黑色，关闭标签页后再连接。末尾加 `--video-only` 可在来宾启动期间只检查媒体；启用音频的用例用 `am start -n dev.cuttlefish.cfctl.fixture/.FrameActivity --ez test_audio true` 打开测试页，末尾加 `--audio` 检查点击后浏览器收到的双音频率 770 和 1336 Hz。仅本机隔离测试使用 `CF_TEST_SELF_SIGNED=1` 与可选的 `CF_TEST_SOCKS_PROXY`。[浏览器回归](tests/web_display.cjs)

### 对照与负载

| 对照 | 固定条件与变量 | 回答的问题 |
| --- | --- | --- |
| Mac Cocoa 整屏 / Mac 独立窗口 | 同一 Mac、镜像、SwiftShader、应用、实际渲染像素和负载；改变输出路径 | 增加虚拟显示器、编码、解码与窗口呈现后，交互延迟和资源占用变化多少？ |
| Linux Web | 固定目标服务器、浏览器版本和客户端，先测有线内网，再用同一负载测目标 Wi-Fi；记录 RTT、丢包及直连或中继 | 首帧、输入延迟和卡顿是否受编码、网络或客户端解码限制？ |
| 单窗口 / 多窗口 | Mac 测单窗口、一动两静、三窗同时滚动和全部最小化；每个窗口保持相同实际像素 | 消耗随活动像素量还是窗口总数增长？窗口关闭后能否回到稳定基线？ |
| 候选 GPU 或共享纹理 | 每轮仅改变渲染后端或帧传输方式，同配置重复原始基线 | 性能变化来自哪一段？是否引入画面错误或功能回退？ |

工作负载包括静态文本、固定速度列表滚动、输入后变色、固定视频片段和可复现的 3D 场景。分别记录冷启动、热启动、首次连接和重连。Web 首版的多人测试测量申请冲突和交接时间；可同时运行多少台独立 VM 属于后续容量实验。

### 指标、采集与交付物

| 指标 | 采集方法 | 报告内容 |
| --- | --- | --- |
| 启动与连接 | 同一观察端用单调时钟记录启动请求、ADB 就绪、系统启动完成、首个可见帧、首个输入响应 | 分别报告 VM 启动耗时、已启动 VM 的连接耗时和重连耗时。列出失败次数。 |
| 端到端交互延迟 | 使用输入后变色的页面，按事件序号匹配输入与呈现。软件时间戳记录到呈现回调；需要测到物理屏幕时用外部高速摄像同时拍输入指示和屏幕 | 分别报告软件延迟与物理端到端延迟的 P50、P95。不同设备时钟未经同步时，不直接相减。 |
| 流畅度与分段耗时 | Android 采集 Perfetto/FrameTimeline，Mac 采集呈现与编解码时间，Web 采集 WebRTC 统计；按可获得的帧号或时间关联，缺失阶段留空 | 有效呈现 FPS、P95/P99 帧间隔、超过目标帧预算的比例、丢帧数与队列深度。静态场景单列重复呈现和空闲开销。 |
| 计算、存储与网络 | 分开采集 VM、宿主服务和客户端 CPU、内存，记录 GPU 时间、软硬件编解码器、实际分辨率、码率、磁盘增长；可用时记录功耗和温度 | 报告空闲、稳态、峰值及每增加一个活动窗口的增量。独立列出客户端开销，注明 CPU 百分比口径。 |
| 稳定性与恢复 | 重复打开关闭窗口、交接控制权、断网重连、重启控制服务与恢复备份。持续采样进程、端口、会话数、内存和数据标记 | 报告成功次数/总次数、最大恢复时间、资源是否持续增长，以及重连或交接后有无旧会话残留。 |

- [x] **保存可重复执行的基准。** 复用现有测试 APK 和 unittest/实机任务入口，增加固定操作脚本与采样程序。每轮保存代码提交、镜像指纹、硬件型号、OS、物理或嵌套宿主、渲染后端、窗口实际像素、刷新率和网络条件。产出原始样本、摘要和失败记录。
- [x] **本机首轮性能基线。** 已测两套 Mac 输入路径、四个 Mac 窗口负载、Web 两入口 600 次输入、视频与 3D 两批各三轮、独立连接、队列交接、三轮整台 Lima 冷启动及本机冷恢复。失败轮次与后续复测分开保存。跨设备网络和物理显示延迟另行验收。[实测结果](PERFORMANCE.md)
- [x] **本机回归门槛。** [评测程序](tests/performance_gate.py)按原始报告校验 Web 交互 P95 220 ms、Mac 交互 P95 150 ms、固定负载呈现间隔 P95 40 ms 和 720 × 1280 三窗各 30 fps。两套交互、3D 和晚间固定视频复测通过，Mac 独立窗口模式的三次 120 秒滚动实测均通过逐秒像素变化门槛。生产内网的并发、允许的延迟和内存预算仍由部署目标决定。
- [x] **保存首版报告。** [性能与恢复验收](PERFORMANCE.md)记录实验设置、原始样本、失败试次和验证限制。分开报告浏览器回调、scrcpy 输出和应用绘制。


### 本机候选版本验收

以下条件用于同一台 Mac、同一镜像和单设备实验配置。团队上线时还需单独确定目标网络、设备和并发。

| 项目 | 验收条件 | 当前证据 |
| --- | --- | --- |
| Web 连接稳定性 | 连续 12 次领取、收到首帧、输入通道就绪并释放；每次 30 秒内就绪，逐次保留失败阶段 | [重复连接用例](tests/shared_reconnect.cjs)；曾记录等待 CVD offer 和有输入通道但缺少首帧两种现象 |
| 固定视频及 3D | 每种场景三轮，各预热 30 秒、采样 120 秒；记录浏览器解码、画面变化和呈现帧间隔 | [测试应用](tests/workloads/Player.java) · [采样程序](tests/shared_frames.cjs) |
| Mac 三窗口 | 比较一窗滚动、一动两静、三窗滚动和全部最小化；三窗正式验收逐秒要求每窗至少 30 个不同画面，并记录客户端帧率、CPU、RSS 和显示器释放 | [多窗口采样](tests/mac_window_load.py) |
| Mac 输入法 | 在目标次显示器的普通输入框读回中文及 emoji；本机输入法确认候选词后写入，取消编辑保留原值 | [原生编辑框回归](tests/mac_text_edit.py)；目前使用独立 AppKit 编辑框 |

固定 H.264 视频源为 720 × 480、30 fps，浏览器接收 720 × 1280 的 Android 显示画面。三轮视频回调频率分别为 56.46、55.92、57.81 次/秒，三轮帧间隔 P95 都为 33.3 ms。抽样像素在每轮都有变化。浏览器可以重复呈现同一源帧，此指标只描述显示串流。采样数据（`.local-cf/lan-test/web-scenes-cold/video.json`） · 实验环境（`.local-cf/lan-test/web-scenes-cold/environment.txt`）

控制路径对照使用同一媒体端口，按回环/HTTPS、HTTPS/回环、回环/HTTPS 的顺序每个入口各执行三轮。单轮保留 100 次输入及浏览器对网关响应的计时。网关响应表示输入已送入数据通道；来宾实际处理仍需以画面变化确认。每次连接失败单独计入报告。[对照脚本](tests/shared_paired.sh)

固定 3D 场景使用 OpenGL ES 绘制旋转立方体，来宾日志报告 ANGLE/SwiftShader。三轮浏览器呈现回调频率为 55.7、55.7、57.3 次/秒，P95 均为 33.3 ms。两种场景共六轮均完成，测试脚本在采样后另报命令未找到，外层退出码为 127；清理日志记录了测试包卸载和触摸页恢复。3D 原始数据（`.local-cf/lan-test/web-scenes-cold/3d.json`） · 运行日志（`.local-cf/lan-test/scenes-cold.log`）
