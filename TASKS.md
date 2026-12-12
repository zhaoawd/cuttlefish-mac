# Android 16 本机启动验证

Web 共享版与 Mac 个人版的功能清单、分阶段实施计划和性能评测见 [产品实施 TODO](TODO.md)。以下保留各项实验与验收记录。

### 2026-12-12 `linux-2` 大页回退因果验证与两层修复

在专用 `cf-qa`（6 vCPU、10 GiB RAM、Debian 13 ARM64 `6.12.118+deb13-cloud-arm64`，嵌套 KVM）上补做三轮 A-B-A 因果对照（`force1 → never1 → force2`）。三轮均在 `linux-1` 就绪后执行相同的 `sync` + `drop_caches=1`（使 `linux-2` 启动前 `MemFree` 稳定在 `6053–6092 MiB`、order 9–10 连续空闲块超 `4000 MiB`），唯一变量为 `linux-2` 启动前的 `shmem_enabled`：

| 轮次 | `linux-2` 策略 | 启动前 `MemFree` | `linux-2` 大页映射 | `compact_stall` 增量 | `boot_progress_pms_ready` | Android `boot_completed` | 命令耗时 | 结果 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `force1` | `force` | 6092 MiB | `3072 / 3072 MiB` | `+2` | 13.01 s | 22.52 s | 33.55 s | 通过（0 ANR） |
| `never1` | `never` | 6053 MiB | `0 / 3072 MiB` | `+0` | 431.72 s | 未到达 | 600.06 s | 超时 |
| `force2` | `force` | 6065 MiB | `3072 / 3072 MiB` | `+1` | 13.14 s | 22.62 s | 32.98 s | 通过（0 ANR） |

`never1` 全程 `oom_kill = 0`、`compact_stall = +0`、内存 PSI `0.0%`、I/O PSI `0.29%`（低于两轮 `force` 的 `1.09–1.17%`），2 vCPU 持续打满 `190%`，直接证实来宾 RAM 失去 2 MiB 大页映射并回退为 4 KiB 页本身即足以复现 600 秒启动超时。

进一步核查与 6.12 内核微实验排除了四条路线：`crosvm` 原生不支持 `hugetlbfs` / `MFD_HUGETLB`；`defrag=always` 与 `MADV_HUGEPAGE`（`crosvm --hugepages`）在 4 GiB 文件缓存占用下仍发生回退（`2858–2966 / 3072 MiB`）；单用 `compact_memory` 在 `MemFree ~2.5 GiB` 时规整失败；仅对 13 个 QA 文件调用 `POSIX_FADV_DONTNEED` 在第 2 轮即因非 QA 页缓存碎片退化至 201.30 秒并出现 ANR。

`72d6099` 落地两层修复：
1. `tests/lima/guest.sh`、`shared/lima-node.sh`、`tests/linux-node.sh` 挂载 `cf-validation.btrfs` 时改用 `losetup --find --show --direct-io=on`（挂载后立即 `losetup -d` 设为 `AUTOCLEAR`，并在失败或 `TERM` 路径回收 `loop_dev`），消除外层 ext4 双重页缓存。
2. `tests/lima/state.sh` 与 `shared/lima-node.sh` 在 `shmem_enabled=[force]` 且 `SwapTotal=0` 时，启动实例前若 `MemFree < 3584 MiB` 则按缺口字节写入 `/sys/fs/cgroup/memory.reclaim`（仅回收最冷文件页，保留热缓存），若 `/proc/buddyinfo` 的 order ≥ 9 连续大页块仍 `< 3200 MiB` 再触发一次 `/proc/sys/vm/compact_memory`。

在持续挂载压测（两轮之间不卸载 Btrfs）中，仅用 `direct-io=on` 的第 2 轮因 Btrfs 内部页缓存回退至 `2680 / 3072 MiB`、耗时 `114.29 s`；叠加第二层按需回收 `1.03 GiB` 冷页与规整后，连续大页块由 `2456 MiB` 恢复至 `3102 MiB`，`linux-2` 保持 `3050 / 3072 MiB` 大页与 `29.65 s` 启动（`PSI IO = 0.18%`，`linux-1` ADB 延迟 `59–66 ms`）。实验记录位于本机忽略目录 `.local-cf/lan-test/boot-causal-20261212/` 与 `.local-cf/lan-test/boot-fix-20261212/`。

修复后验证：
- 离线单测（Darwin/arm64）：`python3 -B -m unittest discover -s tests -v` 发现 146 项，130 项通过、16 项按条件跳过（含新增 `direct-io` 挂载/失败解绑与 `prepare_shmem_hugepages` 边界用例）。
- `cf-qa` 同会话连续 3 轮正式入口回归：`bash tests/lima_cluster.sh`（1m10s）→ `bash tests/lima_multi_instance.sh`（1m47s，`linux-1` 30 s、`linux-2` 29 s、`linux-1` 热重启 30.63 s 且 `linux-2` 零中断）→ `bash tests/lima_cluster.sh`（1m08s）均通过；另单独复跑 `bash tests/lima_idp_proxy.sh`（44 s，7 项浏览器与撤权检查通过，首帧媒体 1562 ms，撤权断开 6 ms）。报告保存在本机 `.local-cf/lan-test/verify-fix-20261212/`。结束后均核对节点无残留挂载、loop 设备或进程并正常关闭 `cf-qa` 至 `Stopped`。

### 2026-12-12 IdP 异常退出和 `linux-2` 连续启动调查

在 `52337c6` 的运行器上执行新增用例 `test_idp_browser_failure_distinguishes_clean_and_failed_teardown`。浏览器退出码为 23 时，运行器跳过 `done`，来宾将 EOF 视为断连并收到 TERM。即使恢复成功，调用方仍收到 `IdP guest setup or cleanup failed`。修复后，网关就绪的情况下，浏览器异常退出也会通知来宾结束。恢复成功时保留浏览器退出码，恢复失败时通过异常上下文保留浏览器异常。

`7760bea` 在 Darwin/arm64 上使用 Python 3.12.13 和 3.14.5 分别运行 `python3 -B -m unittest discover -s tests -v`，每次 144 项，129 通过、15 条件跳过。[PR 检查](https://github.com/zhaoawd/cuttlefish-mac/actions/runs/48953981659) 中 Python 3.12 在 macOS 15 和 Ubuntu 24.04 各发现 144 项，分别跳过 15、17 项，其余通过。Go 四个包的竞态检测、静态检查和两个交叉构建目标均通过。

从停止的专用 `cf-qa` 启动 Lima，依次执行 `bash tests/lima_cluster.sh <新报告>`、`bash tests/lima_idp_proxy.sh <新报告>`、`bash tests/lima_cluster.sh <新报告>`。各轮间保持 Lima 运行，每轮结束时两个 CVD 均停止。未改变 600 秒超时。独立 SSH 每 5 秒采集 Lima 的 `/proc/vmstat`、`/proc/pressure` 和主要 crosvm 进程的 `smaps_rollup`。另用 Android 事件日志和 CVD 的 `kernel.log`、`launcher.log` 区分就绪阶段。

冷启动集群验收通过。测试 IdP 与 Chrome 的七项检查通过。两轮均生成 `ok=true` 报告，外层采样命令在验收结束后因向 zsh 只读变量 `status` 赋值返回 1。修正外层命令后，连续运行的集群验收在 `linux-2` 的 `launch_cvd` 等待 599.964 秒后失败。两个实例均正常关机，独立连接确认验收锁可获取、卷已卸载、ADB 无监听、服务与定时器均为 inactive。

| 事件 | linux-1 | linux-2 |
| --- | ---: | ---: |
| `boot_progress_system_run`（Android 启动后秒数） | 11.022 | 135.183 |
| `boot_progress_ams_ready`（Android 启动后秒数） | 14.068 | 218.782 |
| 首条 `sys.boot_completed=1` 触发的 init 动作（内核日志秒数） | 20.049 | 409.778 |
| `VIRTUAL_DEVICE_BOOT_STARTED`（Lima 本地时间） | 16:44:36 | 16:54:30 |
| `VIRTUAL_DEVICE_BOOT_COMPLETED`（Lima 本地时间） | 16:44:37 | 超时前未记录 |

`linux-2` 的 SystemUI 和电话进程均出现启动 ANR。16:52:37 发起的 ADB 复核已读到 `sys.boot_completed=1`。16:54:39 左右启动命令超时，16:54:45 才记录 `VIRTUAL_DEVICE_BOOT_PENDING: Bluetooth`。这次超时发生在 Android 设置启动属性之后、Cuttlefish 报告完成之前。蓝牙等待记录不能解释更早的多阶段延迟。

在同一次 Lima 运行中，另用临时夹具在 `linux-1` 就绪后、`linux-2` 启动前向 `/proc/sys/vm/compact_memory` 写入一次 `1`。第二实例仍出现 SystemUI 和电话进程启动 ANR。内核日志在 355.162 秒记录首条启动完成属性触发的 init 动作，441.251 秒记录 `VIRTUAL_DEVICE_BOOT_STARTED`，443.687 秒记录 `VIRTUAL_DEVICE_BOOT_COMPLETED`。按启动命令前后读取的整秒时间戳计算，`cvd 2 start` 耗时约 464 秒，集群用例通过。

| 集群实验 | 第二实例 crosvm 启动后 16–20 秒的 `ShmemPmdMapped` | Lima 全节点 `thp_file_fallback` 增量 | 结果 |
| --- | ---: | ---: | --- |
| 冷启动 | 2746 MiB | 199 | 通过 |
| 连续运行，IdP 验收后 | 2090 MiB | 610 | 超时 |
| 连续运行，单次内存规整后 | 2082 MiB | 616 | 通过 |

三轮的 `oom_kill` 增量均为 0。超时轮的 Lima CPU、内存和 I/O 压力 `some avg10` 采样最大值分别为 4.45%、0.00%、0.20%。这些指标只覆盖外层 Linux。两次连续运行时映射量接近，结果不同。启动缓慢的根本原因未查明。大页映射减少与启动变慢有关的解释仍是待验证假设。下一步可在固定预热顺序下重复对照，核实各轮实际映射量是否拉开差距，并分别计时 Android 启动及 Cuttlefish 完成事件。保留原启动超时和内存策略。

报告和采样保存在本机 `.local-cf/lan-test/boot-investigation-1797064802792/`（`cold.json`、`idp.json`、`warm.log`、`warm-markers.log`、`warm-end.log`、`warm-stop.log`、`compact.log`、`compact-end.log`、`*.samples`）。结束后核对两个 CVD 已停止、数据卷已卸载、网关服务和节点报告定时器均为 inactive，节点仅监听 DNS 和 SSH。关闭 `cf-qa` 后 `limactl list` 显示 `Stopped`。

### 2026-12-11 至 12 日 Lima 失败退出恢复复验

| 检查 | 实验设置与结果 |
| --- | --- |
| 本地 Python 套件 | Darwin/arm64，Python 3.12.13 与 3.14.5 分别执行 `python3 -B -m unittest discover -s tests -v`。各发现 143 项，128 项通过，15 项按条件跳过，包含单独启用的真实 SSH 断连用例。 |
| 实例恢复 | 离线故障注入覆盖初始已就绪和已停止的实例在启动中途失败、初始已处于半启动状态、实例归属冲突，以及启动命令返回成功但实例仍未就绪。检查清理退出码和最终实例状态。 |
| 挂载与标记 | 挂载替身在记录挂载后向来宾脚本发送 `TERM`，验证本次挂载已卸载、异源挂载保留。双实例脚本通过命令替身写入两个标记，随后注入报告失败和一个实例离线，验证已有同名文件内容、两个实例的标记清理和运行状态。 |
| 入口与 SSH | 在空共享目录中执行三个仓库入口，核对 SSH 选中的脚本、用例、文件内容和构建目标。将入口还原到 `9453b00` 后，三个子用例分别失败。离线测试还在删除宿主暂存副本后分别注入 HUP、标准输入 EOF 和管道保持打开但心跳中断，检查实例与服务恢复。 |

在 `cf-qa` 上另建 128 MiB 临时 Btrfs 镜像。挂载命令成功返回、脚本执行下一条命令之前发送 TERM，来宾脚本以 143 退出，复核挂载点已卸载（`.local-cf/lan-test/review-lima-recovery/mount-term.log`）。半启动的两种初始状态和已有 Android 文件保留由离线故障注入覆盖。GitHub Actions 通过 unittest discovery 收集离线用例，本轮完整套件结果来自 macOS。

专用节点 `cf-qa` 的双实例首轮在启动 `linux-2` 时退出 1。清理输出记录一次正常关机和一次强制停止，两次均确认宿主进程停止且端口关闭。下一项实机检查取得验收锁后确认节点空闲。首轮启动缓慢的原因未查明。正常关闭并重新启动 Lima 后，双实例复跑通过。`linux-1` 正常关机耗时 5.19 s，重启耗时 41.74 s。`linux-2` 在此过程中保持 PID 2131、原 `boot_id` 和标记内容（`.local-cf/lan-test/review-lima-recovery/multi-retry.json`）。

真实 SSH 断连回归在 `linux-1` 启动就绪后删除宿主暂存目录，终止本轮 SSH 客户端，再用独立连接获取验收锁。复核 QA 数据卷已卸载，无活动的 `run_cvd` 或 `crosvm`，端口 5037 无监听，网关服务和节点报告定时器均为 inactive。首轮依赖 EOF 或 HUP。客户端退出后，曾观察到来宾继续等待读取。完整试次耗时 155.91 s。最终版本每 5 s 发送心跳，来宾连续 30 s 未读到心跳时请求退出。Bash 可能在前台命令结束后才执行清理。该版本的完整断连试次耗时 78.59 s，含启动与复核（`.local-cf/lan-test/review-lima-recovery/disconnect-final.log`）。

最终版本的测试 IdP 与本机 Chrome 完成 7 项浏览器检查（`.local-cf/lan-test/review-lima-recovery/idp-final.json`）。在同一节点随后执行集群用例时，`linux-2` 的 `launch_cvd` 在 599.97 s 后超时，验收返回非零。清理输出记录两次正常关机。独立 SSH 检查确认数据卷已卸载，两个 systemd 单元均为 inactive，节点仅监听 DNS 和 SSH。正常关闭并重新启动 Lima 后，使用相同的 600 s 启动超时复跑集群入口通过。两个逻辑宿主均就绪，配额拒绝返回 HTTP 409，网关失联检测耗时 2.01 s，重新申请获配备用实例（`.local-cf/lan-test/review-lima-recovery/cluster-final-cold.json`）。

最后核对两个 CVD 均已停止、QA 卷已卸载、网关服务与定时器均为 inactive，节点仅监听 DNS 和 SSH（`.local-cf/lan-test/review-lima-recovery/final-state.log`）。随后正常关闭 `cf-qa`，`limactl list` 返回测试前的 `Stopped`。

### 2026-12-11 共享网关评审修复与本地 CI 复跑

| 检查 | 环境与命令 | 结果 |
| --- | --- | --- |
| Python 离线套件 | Darwin/arm64，Python 3.12.13 和 3.14.5 分别执行 `python3 -B -m unittest discover -s tests -v` | 每次发现 132 项，118 项通过、14 项条件跳过。含共享纹理原型编译和 Lima 回归夹具的离线检查。 |
| Wheel 外部安装 | macOS，使用本地 setuptools 执行 `pip wheel --no-index --no-build-isolation --no-deps`，再运行 `bash tests/wheel_setup.sh <wheel>` | 从源码归档构建成功。独立虚拟环境中的 `cfctl --json setup --check-only` 通过。 |
| 原生辅助程序 | macOS，按 [CI 工作流](.github/workflows/tests.yml) 调用 `xcrun clang` 和 `xcrun swiftc` | 六个目标均生成可执行文件。 |
| Go 静态检查和竞态检测 | Darwin/arm64，`go -C shared vet ./...` 和 `go -C shared test -race -count=1 ./...` | 四个包通过。回归覆盖登录事务与浏览器绑定、严格身份声明映射、上传期间撤权和管理命令的实例目录。 |
| Go 构建 | `CGO_ENABLED=0`，Linux/arm64 构建 `./...`，Darwin/arm64 构建 `./cmd/lan-relay` | 两个目标通过。 |

GitHub Actions 工作流在 macOS 15 和 Ubuntu 24.04 使用 Python 3.12，Go 竞态测试在 Ubuntu 24.04 执行。本轮记录限于本地执行结果。Ubuntu CI 矩阵与生产团队身份源仍待对应环境验证。

本轮在专用 Lima 节点 `cf-qa` 运行以下回归。三套夹具还从干净的 Git 归档单独准备，所需 Linux/arm64 二进制均构建成功。离线回归覆盖测试成功与中途失败两种退出状态，检查原先运行和停止的实例、服务和定时器能否恢复。

- 双实例回归中，`linux-1` 正常关机耗时 7.32 s，重启耗时 144.25 s。`linux-2` 在同伴关机和重启后均保持 PID 4317、原 `boot_id` 和独立数据标记。首轮清理发现测试启动的 ADB 占用数据卷；补充进程归属检查与退出处理后，复跑完成并卸载数据卷。报告位于 `.local-cf/lan-test/review-fixes/multi.json`。
- 集群回归在同一 Lima 节点注册两个逻辑宿主。第三人申请取得 HTTP 409；Bob 释放备用实例。脚本停止 Alice 对应的网关后，2.01 s 检出失联，Alice 再次申请获得 `host-b/linux-2`。报告位于 `.local-cf/lan-test/review-fixes/cluster.json`。
- 测试身份源与 Chrome 完成七项浏览器检查。领取后 1501 ms 观察到可解码媒体和输入就绪；发起撤权后 11 ms 观察到旧页面隐藏并清空视频，随后验证旧会话返回 401、次席接手、登出释放租约。报告位于 `.local-cf/lan-test/review-fixes/idp.json`。

三项实机回归结束后，节点仅监听 DNS 和 SSH，QA 数据卷已卸载。共享网关服务及节点报告定时器均为 inactive。以上记录只覆盖测试身份源、单台 Lima 和本机浏览器；有线跨机、Mac 睡眠与 GPU 原型沿用下文历史报告。

### 2026-12-11 多实例/多宿主集群、团队 IdP 实时撤权、跨物理机 Ubuntu 内网串流与宿主 GPU/共享纹理原型实测

- **第二台物理机（Ubuntu `x86_64`）跨机内网串流验收**（`192.168.50.116` `enp131s0` → Apple M5 Pro `192.168.50.112:9443/8791`，ICMP RTT `2.53 / 3.09 / 3.61 ms`）：
  - 在 M5 Pro 签发含 `IP:192.168.50.112` SAN 的 ECDSA 证书并启动单客户端 `lan-relay`（仅放行 `192.168.50.116`），实测非白名单源地址被拒绝。
  - 在 Ubuntu（Chrome `158.0.8127.88`）执行 [shared_lan.cjs](tests/shared_lan.cjs)：首帧 `331.0 ms`、输入就绪 `339.6 ms`、首次点击变蓝 `478.5 ms`、空格恢复黑色并释放，ICE 选中 `192.168.50.112:8791/tcp`（RTT `3 ms`）。
  - 执行 [shared_reconnect.cjs](tests/shared_reconnect.cjs)：12/12 连续建连与释放通过（首轮冷连 `328.4 ms`，后续 11 次复用 `281.2–594.3 ms`）。
  - 执行 [shared_lan_media_check.cjs](tests/shared_lan_media_check.cjs)：核对 `video/VP8`（223 帧）与 `audio/opus`（119 包 / 6343 B，48 kHz 检出 770 Hz `-73.1 dB` 与 1336 Hz `-72.3 dB` 双音，基线 `-100 dB`），并验证租约内 `#reconnect` 媒体重连（`1310 ms`，保留同一 `generation`）。
  - 执行 [shared_benchmark.cjs](tests/shared_benchmark.cjs)（3 × 100 次跨机触控变色）：三轮 P50 均为 `166.8 ms`，P95 为 `183.8 / 199.7 / 187.7 ms`（网关输入确认 P50 `4.6–5.2 ms`、P95 `6.9–8.5 ms`），全部低于 `220 ms` 门槛。报告归档于 `.local-cf/lan-test/ubuntu-lan/`。

- **多 CVD 实例参数化与同节点双 `crosvm`/KVM 隔离验收**（Apple M5 Pro + Lima `cf-qa`）：
  - 在 [cvd_host.py](cvd_host.py)、[cfctl.py](cfctl.py)、[cvd_snapshot.py](cvd_snapshot.py)、[cf.sh](cf.sh)、[shared/node_report.py](shared/node_report.py)、[shared/cold_backup.py](shared/cold_backup.py) 及 Go 共享网关（[shared/jobs.go](shared/jobs.go)、[shared/main.go](shared/main.go)、[shared/media.go](shared/media.go)）解除 `1`/`cvd-1`/`linux-1`/`8443` 硬编码，支持 `1..64` 实例号、`CF_RUN_<N>`、ADB `6520+N-1`、`vsock_guest_cid=15+N` 及独立/共享 WebRTC 信令端口自动识别。
  - 在 `cf-qa` 上以 Btrfs reflink 准备 `web-crosvm-02`，实测 `linux-1`（`6520`、CID `16`、`cvd-1`）与 `linux-2`（`6521`、CID `17`、`cvd-2`）同时在线并各自挂载 `cf-shared`（`8790`/`8890`）；执行 `linux-1` 正常关机（`2.66s`）与冷重启（`29.91s`，PID `4096 → 4776`，`boot_id` 更新且持久标记保留）全过程中，`linux-2` 保持原 `crosvm` PID `2143`、原 `boot_id` 及独立用户标记零中断。报告：`.local-cf/lan-test/multi-instance/result.json`，复跑：`bash tests/lima_multi_instance.sh <report.json>`。
- **多宿主集群注册、容量配额放置与失联故障切换验收**：
  - 新增 [`shared/cmd/cf-cluster`](shared/cmd/cf-cluster/main.go) 与网关心跳上报 [`shared/cluster_reporter.go`](shared/cluster_reporter.go)（上报实时 CVD 健康态、租约占用与 `Statfs` 数据卷可用字节）。
  - 在同一 Lima 节点 `cf-qa` 的两个逻辑宿主上验证 `host-a/linux-1` 与 `host-b/linux-2` 注册就绪：`alice` 与 `bob` 分别放置到两个实例且粘性重连生效；第三用户 `charlie` 在单宿主配额满时被 HTTP `409` 拒绝；Bob 先释放备用实例。终止 `host-a` 网关后用 `2.01 s` 检出失联（`heartbeat-ttl=2s`），`alice` 再次申请时获配 `host-b/linux-2`（`failover=true`）。报告：`.local-cf/lan-test/multi-cluster/result.json`，复跑：`bash tests/lima_cluster.sh <report.json>`。
- **团队 IdP (OIDC + PKCE) 认证代理与实时后台撤权端到端验收**：
  - 新增 [`shared/cmd/cf-idp-proxy`](shared/cmd/cf-idp-proxy/main.go)（标准 OIDC Discovery、Authorization Code + PKCE `S256`、HMAC-SHA256 会话 Cookie、客户端伪造头剥离、Unix `0600` 套接字反向代理与可选媒体门控），并在 `cf-shared` 增加活跃 WebSocket 会话表与私有控制端点 `/auth/revoke`、`/auth/reload-accounts` 及前端代理登出交互（[shared/ui/app.js](shared/ui/app.js)）。
  - 通过本机 Chrome（Playwright）+ `cf-qa` 实机 WebRTC 验收：未登录伪造 `X-CF-Verified-User: admin` 返回 `401`、外部访问 `/auth/revoke` 返回 `403`、TCP `8790` 关闭；`alpha` 经 OIDC 登录后 `1323 ms` 解码实机 VP8 视频并就绪输入通道，`bravo` 入队等待；触发 `/auth/backchannel-revoke` 撤权 `alpha` 后 至浏览器清空视频、隐藏设备页并保留代理登录模式耗时 `7 ms`。随后确认旧会话失效、租约释放，`bravo` 接手实机视频流并通过 `#logout` 完成 IdP 登出。报告：`.local-cf/lan-test/idp-proxy/result.json`，复跑：`bash tests/lima_idp_proxy.sh <report.json>`。
- **宿主 Metal 渲染与跨进程 `IOSurface` 共享纹理原型评测**（关闭 Lima 后的干净 Apple M5 Pro）：
  - 新增 [`mac/shared_texture_proto.m`](mac/shared_texture_proto.m) 与 [`tests/test_shared_texture_proto.py`](tests/test_shared_texture_proto.py)。实测 720×1280 Metal 渲染硬件耗时 P50 `0.035 ms` / P95 `0.059 ms`，在原型中模拟 `surfaceless` 同步回读（`3.52 MiB/帧`）后墙钟 P95 `0.514 ms`、CPU 开销增至 `4.7×`，且定位到 QEMU 9.2.3 `virtio-gpu-rutabaga.c` 在 `savevm` 时的 `res->image` 空指针崩溃与 3D 状态未序列化缺陷，决定暂不替换默认 `virtio-gpu-pci`/SwiftShader。
  - 双进程跨进程对照（各 300 帧）：`IOSurface` 零拷贝每帧发送 36 B、接收确认 28 B，传输+呈现 P95 `13.82 ms`（较 `VideoToolbox` H.264 硬件编解码 `28.34 ms` 降低 `14.52 ms`，双端 CPU `0.67 ms/帧` vs 回读复制 `3.89 ms/帧` / H.264 `1.51 ms/帧`），并通过 中心像素容差检查、`720×1280 → 640×448` 动态缩放旧面回收与关窗最终内核回收校验。报告：`.local-cf/lan-test/gpu-prototype/{gpu_render_bench,shared_texture_bench}.json`。

### 2026-12-11 `v0.1.0-mac-preview.3` 候选版（`4415284`）合并版一键首装与空 `HOME` 验收

- 在 Apple M5 Pro（macOS 27.2、Python 3.14.5）上从提交 `4415284` 的 `git archive` 干净目录执行合并版单命令 `python3 -B cfctl.py --json setup --install-deps --build-qemu --download-image --name my-phone --install-app --app-dir <tmp>/Applications --strict`：
  - 首轮验收捕获阻断 Bug：macOS `patch 2.0-12u11-Apple` 对未打补丁的 QEMU 源码执行 `patch -p1 --dry-run -R -s` 时会向 `/dev/tty` 询问 `Unreversed (or previously applied) patch detected! Ignore -R? [y]` 并阻塞卡死。修复为 [setup_env.py](setup_env.py) 的 `apply_patch_file()`（使用 `-f`/`-N`/`-i`、`stdin=DEVNULL` 与显式 `timeout`）并补跑真实 `patch` 的非交互/幂等/冲突单测（提交 `4415284`）。
  - 修复后在干净导出目录完整跑通合并版单命令，退出码 `0`、`stdout` 纯净 JSON，`Cuttlefish.app` 绑定 `"device": "my-phone"`，`device list` 仅列 `["my-phone"]`。总计 **200.91s（3m21s）**（`scrcpy`/`ninja`/`pkgconf`/`glib` 在前次中断轮次中已安装，该步约 72s 未计入本轮）：QEMU 拉取与打补丁 `7.7s`、配置 `27.7s`、编译安装（`-j15`）`33.7s`、下载并校验构建 `14781626`（997.8 MiB）`85.0s`、浅克隆 AOSP `avb`/`mkbootimg` `3.1s`、组装 `my-phone` 并逐字节校验 `Images are identical.` `41.9s`、编译并安装 `windowctl`/`Cuttlefish.app` `1.0s`。
  - 全程 0.5s 轮询磁盘空间记录：卷可用空间最大降幅 **13.764 GiB**（出现在 `199.68s` 的 `qemu-img compare` 时刻），`.local-cf` 峰值实际分配块 **13.776 GiB**，完成后回落至 **2.706 GiB**。据此将 `setup_env.py` 磁盘预检阈值从 `10 GiB` 上调至 `16 GiB` 并在构建/下载/组装前提前阻断。
  - 首启、独立窗口交互、关机与空 `$HOME` ADB 授权实测：停掉本机 `adb` 守护进程并用空目录作为 `$HOME` 重置干净写入层，执行 `device start --app-windows` 在无 Cocoa 窗口下零人工干预自动生成 `~/.android/adbkey.pub` 并直连（首次开机 `21.72s`，常驻 `adb` 轮次 `20.44s`）；`doctor` 全绿（`0.17s`）；`window open --detach com.android.settings`（`0.64s`，`state=visible`、`placement=left`、虚拟显示器 `Display #2`）完成滑动输入、708 KiB 截屏与 `/data/local/tmp` 标记读写验证；随后 `window close`（`0.09s`）与 `device stop`（`3.22s`，`qemu=false`、`owns_port=false`）全部通过。

### 2026-12-09 Apple M1 外部首装验证与一键 Beta 引导

- 在另一台 Apple M1（16 GiB RAM、macOS 27.0、Python 3.14.4、无全局 QEMU / `scrcpy` / `ninja` / `pkgconf`）上全新 `git clone` 走完完整首装路径：
  - `cfctl.py setup --install-deps`（1m6s）通过 Homebrew 自动安装 `scrcpy 5.0.1` 并编译 `windowctl` 与 `Cuttlefish.app`。
  - 从固定提交 `5bcef396b9e1fed3da3f7c296dd3853ea1e0dc8a` 拉取 Meta QEMU 9.2.3（40.41 MiB）、打补丁、配置（41s）并编译安装（2m23s），`./cf.sh hvf` 冒烟通过。
  - 浅克隆 `external/avb`（935 KiB）与 `system/tools/mkbootimg`（56 KiB），下载构建 `14781626` 镜像 ZIP（997.8 MiB，1m35s），组装 `my-phone` 实例（1m43s，逐字节校验 `Images are identical.`），安装 `~/Applications/Cuttlefish.app`。
- 实测发现并修复 Apple M1 必现启动阻断 Bug：M1 的 HVF 最大 IPA 为 36-bit，QEMU `hw/arm/virt.c` 回退到低位 PCIe ECAM `3f000000.pcie`，原 `manifests/phone.bootconfig` 与 `recovery.py` 硬编码 `4010000000.pcie` 导致 `first_stage_init` 找不到 `/dev/block/by-name/super` 触发 `InitFatalReboot` 且 `qemu.log` 为空。改为 `androidboot.boot_devices=4010000000.pcie,3f000000.pcie`（同时兼容 M1 与 M2/M3/M4）并在 `phone.py` 中通过 `-serial file:kernel.log` 保存早期内核串口日志后，`my-phone` 首次开机 17s，`doctor`、`window open/close com.android.settings`（`720x1280/160` 独立窗口）及优雅关机全部通过（提交 `f9c00c4`）。
- 为降低外部 Beta 首装门槛，在 `cfctl.py setup` 中新增 `--build-qemu`、`--download-image` 与 AOSP 组装工具自动浅克隆（全部支持幂等跳过、SHA-256 校验与原子落盘），使新机可一条命令完成全流程准备。
- 整机睡眠与唤醒恢复实机验收通过（Apple M1、macOS 27.0）：启动 `my-phone`（`--app-windows`，QEMU PID `20627`）、独立窗口 `com.android.settings`（PID `20893`）与 `~/Applications/Cuttlefish.app`（PID `20912`），记录来宾 `boot_id=64e3ee90-d8a6-4f62-af54-9ab3e39db33c` 与标记文件。宿主机经 `pmset` 证实于 `17:30:53` 进入 `Deep Idle` 休眠 147 秒、`17:33:20` 硬件唤醒。唤醒后三进程 PID 均不变、`doctor` 全绿、`boot_id` 与标记完好；锁屏期间自动节流挂起并在解锁后自动恢复（`state=visible`, `paused=false`, `reconnects=0`），虚拟显示器 2 焦点、滑动输入与 695 KiB 截屏均通过，随后正常关窗与关机（`qemu=false`, `owns_port=false`）。

### 2026-12-09 Mac 源码预览版验收

- 在提交 `efea480` 的干净源码副本上应用本轮修改，以 Python 3.13.13、QEMU 9.2.3、scrcpy 5.0.1 和 Xcode 命令行工具运行。镜像使用本地缓存的 Android CI 构建 14781626 ZIP，摘要与 README 一致。AOSP 工具使用 android16-release 的 avb `5ac0c3a`、mkbootimg `808ecd0`。本轮复用了宿主依赖，重新编译了两个 Mac 助手。
- `setup --strict --image … --name preview --port 18624` 在空注册目录完成组装和注册。另在空目录运行 `--json setup --strict`，验证自动端口分配和完整标准输出可由 JSON 解析器读取。首装输出和镜像比较日志位于 `.local-cf/preview-review/install-json.json`、`install-json.log`。
- 在干净源码目录运行 `python -B -m unittest discover -s tests -v`，88 项中 75 项通过、13 项条件跳过。并发注册回归覆盖自动端口、同一显式端口及同名实例竞争。日志位于 `.local-cf/preview-review/unit.log`。
- 专用实例经 HVF 首次启动、安装测试 APK、写入随机标记。正常关机重启后读回标记和应用，验证点击反馈。独立应用窗口使用次显示器，断开该实例的 ADB 后恢复到原槽位。首轮使用缓存 APK 时未能读到目标输入框，随后用当前源码重建测试 APK 和读回工具，分别通过 CLI 粘贴及菜单栏快捷键发送中文与 emoji，并从目标输入框核对。报告位于 `.local-cf/preview-review/` 的 `hardware.json`、`paste.json` 和 `menu-retry.json`。
- 菜单栏启动与单实例复用通过。初轮通过菜单点选应用的自动化验收未取得目标菜单项，复查定位到本机菜单栏管理工具 Thaw 启用了 `AlwaysHidden` 分区，导致 macOS 27.2 `MenuBarAgent` 将新状态栏项折叠隐藏（`AXExtrasMenuBar` 返回无值）；同期修复了 `mac/menubar.m` 在菜单打开期间异步刷新重建菜单、`autoenablesItems` 覆盖禁用态与启动生命周期问题，并嵌入 `Info.plist`。展开 Thaw 始终隐藏区后，实机点选 `Cuttlefish` 菜单栏图标 →「打开应用」→ `com.android.settings`，确认独立窗口在 `left` 槽位变为 `visible`。
- 快捷粘贴改由 `mac/pasteboard.h` 按 `NSPasteboardItem` 全类型快照保存与还原原剪贴板（保留富文本、PNG/TIFF 图片、多文件 URL 及自定义二进制类型，跳过延迟文件承诺类型并标记临时文本为瞬态）。新增 `tests/test_pasteboard.py` 验证真实 AppKit `NSPasteboard` 往返，并在 `recovered` 上实机验证 `window paste` 后 PNG 与 RTF 字节保持完整。整机睡眠与唤醒仍未验收。最终状态为 `qemu=false`、`owns_port=false`。

### 单客户端联调与节点运维

- [x] 本机 Chrome 作为客户端，Lima 作为服务端。HTTPS 入口及本机回环入口均已实际登录、取得画面、点击变蓝、空格恢复黑色并释放控制权。ICE 实际选中的目标为 Mac 的局域网地址、TCP 8791。HTTPS（`.local-cf/lan-test/mac-after-reset.json`） · 回环网页（`.local-cf/lan-test/mac-user-entry.json`）
- [x] Linux 用户级 systemd 网关和状态采集定时器均为 active，节点报告写入运行目录，磁盘余量不足有单独的失败退出码。实验使用运行时单元。节点及服务（`.local-cf/lan-test/service-check.log`）
- [x] Mac 双窗口可见及最小化各采样 120 秒，各 25 组。另测横向尺寸与呈现、应用进程重启后显示器归属，以及关闭后释放两个显示器。资源采样（`.local-cf/lan-test/mac-resources/result.json`） · 横向与重启（`.local-cf/lan-test/mac-landscape/result.json`）
- [x] 同机 HTTPS 入口三轮各 100 次浏览器触摸至视频变色采样全部完成。P50 分别为 166.9、166.9、166.8 ms，P95 分别为 183.9、199.9、183.7 ms。此轮关闭 Mac 个人版测试 VM，Lima 服务端、Mac 转发和 Chrome 均在同一物理机。结果不含 Wi-Fi 空口传输。原始样本（`.local-cf/lan-test/latency.json`）
- [ ] 跨物理设备 Wi-Fi 空口性能待测（有线内网已于 2026-12-11 由第二台物理机 Ubuntu 客户端验收）；生产团队身份源待接入。

### 共享 Web 与 Mac 个人版首轮实施

- [x] 同一 Mac 的 Lima 节点采用共享内存透明大页后，crosvm 的 Android 已就绪。Chrome 连续两次收到 VP8/Opus，点击变蓝、空格变黑和 770/1336 Hz 双音均通过。本机媒体报告（`.local-cf/performance/web-thp-tone-end/result.json`）
- [x] 本地共享网关完成三账号验收，覆盖并发申请、管理员收回、旧连接失效、新控制者读回原画面、诊断任务幂等、APK 上传安装和租约过期。浏览器检出了经网关转发的 770/1336 Hz 双音。控制与交接记录（`.local-cf/performance/shared-release/result.json`）
- [x] Mac 的可启动应用列表、重复打开聚焦、按包关闭和双窗输入已通过实机回归。桌面记录（`.local-cf/performance/windows-desktop-pixel/result.json`）
- [x] `window open` 已在单台 Mac VM 打开两个应用。回归核对了点击目标、缩放后的纹理尺寸及关闭一个窗口后的输入。双窗口记录（`.local-cf/performance/windows-final/result.json`）
- [x] Cocoa 已修正红蓝通道顺序。整屏和应用独立窗口各完成三轮输入采样，每轮 100 次；来宾滚动与两条显示路径的数值见 [TODO](TODO.md#性能评测)。
- [x] Linux CLI 可选择 crosvm，并根据父进程、Android VM 的控制套接字、ADB 端口及来宾序列号核对实例。浏览器首次连接已读到 VP8 帧。浏览器报告（`.local-cf/performance/web-crosvm-media/result.json`）
- [x] 专用 Android 的关机备份已保存到 Mac。从 Mac 副本恢复到 Linux 新数据目录，经独立挂载命名空间启动，读回 APK 与数据标记，原写入层 SHA-256 一致。恢复结果（`.local-cf/performance/shared-lab/restore-verified-02.log`）
- [x] 使用新的 Mac 实例目录完成设备 ZIP 校验、首次安装、应用安装与写入、关机重启和持久数据复核。首次安装日志（`.local-cf/performance/first-install.log`）
- [x] 本机共享网关 3 × 100 次浏览器输入至解码视频变色测量完成。每轮 P95 为 117.4、117.5、117.4 ms。原始样本（`.local-cf/performance/shared-lab/latency.json`）
- [x] 管理员从浏览器启动 Android 并确认在线，耗时 29.41 秒。关机并确认状态耗时 3.27 秒。两项均提交了相同标识的重复请求。启动（`.local-cf/performance/shared-lab/admin-start.json`） · 关机（`.local-cf/performance/shared-lab/admin-stop.json`）
- [x] 共享网关通过 Go 竞态检测与静态检查，身份代理用例覆盖账号映射、缺失、未知和重复身份，以及本地凭据模式。Python 离线用例 57 项，44 项通过，13 项按环境跳过。离线记录（`.local-cf/performance/remaining-offline.log`）
- [ ] 目标内网有线可达性与媒体延迟已于 2026-12-11 由第二台物理机（Ubuntu）验收；生产环境真实团队身份源待指定。


- [x] 在本机编译 Meta QEMU 9.2.3。验证 HVF、Cocoa、slirp 和 vhost-user 均被编入。
- [x] 用 HVF 创建虚拟机并读取 QMP 状态。加载 AOSP ARM64 Cuttlefish U-Boot，串口打印版本并识别 512 MiB 内存。
- [x] Meta 的 19 项离线测试通过。在线补丁检查覆盖 35 个项目、130 个补丁。
- [x] 在仓库内创建上限 74 GiB 的区分大小写 APFS 稀疏卷。连同卷外工具和构建产物，本次实验总预算为 80 GiB。
- [x] 获取 Android CI 构建 14781626 的 ARM64 设备 ZIP，验证 11 个条目的 CRC，并记录 SHA-256。该目标的 build.prop 标明 Android 16、API 36、BP4A.251205.006。
- [x] 使用实际 ZIP 启动 Android Recovery 并执行 ADB 回归。状态为 `recovery`，来宾版本为 `16`，硬件名为 `cutf_cvm`，ABI 为 `arm64-v8a`。
- [x] Meta QEMU/HVF 加载 Cuttlefish 正常系统。Cocoa 已创建可见窗口，ADB 报告 Android 16、arm64-v8a、cutf_cvm、sys.boot_completed=1。设置首页截图为 720 × 1280。
- [x] 保存镜像组装入口和启动脚本。正常关机后用同一写入层重启，再次从 ADB 打开设置。
- [x] 完成 AOSP 的 274 项目精简同步并导出修订清单。lunch 报告 HOST_OS=darwin。
- [x] 应用并核对 35 个项目的 130 个 Meta 补丁。独立临时卷内目录的全新设备首次启动和 Recovery 两项回归通过。
- [x] 构建 Darwin 宿主包。本机 SDK 26.5 的 Soong 引导测试通过，已补全五个工作树并生成 Ninja 构建图。宿主包目标为 `out/host/darwin-x86/cvd-host_package.tar.gz`；本机的 `hosttar` 会引用没有生成规则的 `darwin-arm64` 路径。
- [x] 编译验证已通过 Rust bindgen 阶段。SwiftShader 附带的 LLVM 16 在 Darwin 上使用其 configs/darwin/include；宿主打包使用已有 GNU tar。
- [x] 使用 Darwin `launch_cvd` 启动实例。旧卷仅剩 125 MiB，复制 `super.img` 至少还需约 668 MiB，APFS 全量预分配返回 `ENOSPC`。在 AOSP 卷外的独立目录 `.local-cf/run-darwin/` 组装成功。
- [x] Darwin 实例的 ADB 报告 Android 16、`arm64-v8a` 和 `sys.boot_completed=1`。在 Cocoa 窗口中观察到设置首页。由 ADB 请求来宾关机，内核报告 `reboot: Power down`，QMP 报告 `guest-shutdown`，随后停止宿主进程并确认端口 6520 关闭。
- [x] 回收已关机实例的组合磁盘全零区块，SHA-256 校验一致。运行目录实际占用从约 23.6 GiB 降至约 8.8 GiB，复用该目录重启后再次通过 ADB 和设置页验证。验收记录见 `.local-cf/logs/darwin-*.log`，Cocoa 截图为 `.local-cf/logs/darwin-cocoa-settings.png`。

构建产物、源码和日志位于 `.local-cf/`。AOSP 卷的挂载点为 `.local-cf/aosp-volume/`。查看同步日志用 `.local-cf/logs/repo-sparse.log`，查看卷内剩余空间用 `df -h .local-cf/aosp-volume`。

## Android 实例 CLI

- [x] 按名称选择直启实例，分别报告 QEMU、ADB 和系统启动状态。
- [x] 支持单个和拆分 APK 安装、保留数据升级、启动、应用列表和卸载。
- [x] 支持输入、截图、日志、shell，并用测试 APK 核对恢复副本的应用列表和前台窗口。
- [x] 支持按控件查询、等待、点击和替换文本。独立测试实例已验证 QMP 运行状态、暂停和块设备读错误。
- [x] P1 验证同一 UI 流程在两个独立实例上运行。超时可下载控件树和截图；断开所选实例的 ADB 后仍能查询 QMP 和串口。
- [x] P2 提供经过 Bearer token 认证的本机 HTTP 和 WebSocket 命令接口，复用 CLI 的实例路由和执行逻辑。HTTP 支持上传 APK、下载截图和诊断文件。
- [x] P2 提供干净克隆、关机后保留应用数据的克隆、磁盘快照保存与恢复。两个临时副本并行运行，各自使用独立的 ADB 端口和写入层。测试结束后可删除快照和已关机的克隆。

## Cuttlefish 编排与跨宿主对照

- [x] 核对 Darwin 运行配置、实例注册记录、进程树、ADB 监听者和设备序列号。
- [x] 生成一次性共享测试包，固定 Android CI 14781626 的设备 ZIP 和四个 APK 的 SHA-256。
- [x] 用相同命令验证 Darwin 两次正常启停、应用升级、UI、对照实例隔离和重启后的数据。
- [x] 在 Apple Silicon 上部署 Debian ARM64 节点，验证 KVM API 12、QEMU/KVM、内外层独立 vsock CID 和 ADB。嵌套 KVM 首启时 `system_server` 退出，该测试节点已正常关机。
- [x] 同一 Linux 宿主包通过 QEMU/TCG 启动 Android 16，验证正常关机、仓库 CLI 重启和来宾超时倍率 50。
- [x] Darwin/HVF 与 Linux ARM64/TCG 使用同一设备 ZIP 和四个 APK。两端的构建指纹和六项应用断言一致，均已验证测试包卸载。报告分别位于 `.local-cf/parity/darwin-matched/result.json` 和 `.local-cf/parity/linux/result.json`。

## 遗留问题复验

- [x] 核对两台直启实例的退出记录。00:14:23 和 00:14:33 的 Cocoa `terminate:` 均收到 `NSTerminateNow`。退出请求的发起方仍未确定。两台实例重新启动后，08:21 的进程检查显示各自 PID 已持续存在超过 8 小时。
- [x] 在独立实例上验证 Cocoa、无窗口启动、设置页、截图、上一次串口日志保留和正常关机。双实例 PID、ADB、串口和 QMP 的 120 秒定时采样通过。
- [x] 在独立 Linux 运行目录复验嵌套 KVM 首次启动。使用 2 MiB hugetlbfs 映射 3072 MiB 来宾 RAM 后，同一 CI 镜像完成首启、六项应用回归和正常关机。仓库 CLI 重启后连续三轮对照通过，报告在 `.local-cf/residual/kvm-release*.json`。
- [x] 添加 macOS/Linux 离线测试工作流，并在两种宿主本地运行同一测试命令。Mac 启用各项实机条件后的 22 项回归全部通过，记录位于 `.local-cf/residual/macos-full.log`。

## 真实 APK 与 Unicode 输入

- [x] 用 v2rayNG 2.3.14 的本地配置搜索框验证按焦点选择 EditText、输入中文及 emoji、替换、清空、拒绝非输入控件，并检查返回应用首页后的状态。
- [x] Darwin/HVF 实测通过，测试前后 original 和 recovered 的应用列表及前台窗口一致。首次使用系统返回键的失败记录包含控件树、截图和 logcat。最终流程使用应用内返回按钮并检查所属包名。
- [x] Linux ARM64/KVM 完成相同场景，QMP 报告 KVM 已启用。两端应用 APK 与输入组件的 SHA-256、Android 构建指纹及搜索断言一致，均已卸载测试包。cf-tcg 的应用列表摘要和前台窗口复核一致。两端报告分别位于 `.local-cf/real-app/darwin-release/result.json` 和 `.local-cf/real-app/linux-release/result.json`。

## 本地硬件验收与待办

- [x] 修复 Cuttlefish 冷启动依赖手动启动 ADB 的问题。cf-qa 初始 5037 无监听，启动后仅监听 127.0.0.1，重复启动、APK 搜索和正常关机通过。
- [x] 修复 14781626 的 Darwin Wi-Fi 初始化参数。原始日志显示 HAL 未找到 wlan0，修复后 init 执行 setup_wifi，六项设备能力回归通过。
- [x] 两端实测同一份测试 APK 的深度缓冲渲染、AudioTrack 静音播放、Camera2 一帧 YUV、Wi-Fi 与蓝牙状态切换恢复、模拟 SIM 注册。两端报告位于 `.local-cf/local-acceptance/job-{darwin,linux}/platform/result.json`。
- [x] 无磁盘 Recovery 在 Darwin/HVF 和 Linux/KVM 通过 ADB 核验。配套 U-Boot 在两端均通过 Fastboot/UDP 只读查询 `is-userspace: no`。独立测试日志位于 `.local-cf/local-acceptance/*-fastboot-release.log`。
- [x] 串行硬件入口在两端完成启动、真实应用回归、设备检查和正常关机。两端报告经本地比较通过；actionlint 检查两份工作流通过。Mac 全量 unittest 的 26 项零跳过，新增的第 27 项 Fastboot 在同机单独通过。
- [x] U-Boot 设置 `serverip=10.0.2.2` 后，Darwin/HVF 与 Linux/KVM 均在 SLIRP 回环转发上通过 Fastboot/TCP 和 UDP 查询。Linux 独立 TAP 的 IPv4、IPv6 TCP 也通过。原厂 Recovery 从临时 misc 分区读取 `boot-fastboot` 后，在两端返回 `is-userspace: yes`。
- [x] Darwin/HVF 与本机 Linux/KVM 在 VirtWifi 上完成本地 TCP 双向收发。APK 使用 Wi-Fi Network，双方校验独立的 64 字节随机数据并核对 wlan0 源地址。每端恢复原有 Wi-Fi 开关、关联状态和已保存网络列表。正式报告位于 `.local-cf/wifi-data/job-{darwin,linux}/platform/result.json`。Linux 验收显式选择 virt_wifi，原有 mac80211_hwsim 模式仍用于常规启动。
- [x] 修复 Darwin 宿主的 RIL 默认地址被空值覆盖的问题。修复前来宾蜂窝 IPv4 为 `255.255.255.255/31`；修复后为 `10.0.2.15/24`，Linux TAP 来宾为 `192.168.97.2/30`。两端分别通过明确绑定蜂窝 Network 的双向 TCP 校验。
- [x] 两端使用本地调制解调器控制套接字发起模拟来电。来宾经历空闲、振铃、摘机和空闲，模拟对端收到 Android 接听响应。语音媒体质量未测。
- [x] 两端通过系统设置与临时 Bumble 对端配对，在要求加密的 GATT 特征上写入并读回 16 个随机字节，随后取消配对。Wi-Fi 通过 1 MiB 双向逐字节校验、耗时采样和公网 HTTPS 204 检查。两端十项能力报告位于 `.local-cf/radio-acceptance/{darwin,linux}-verified/result.json`。
- [x] 更新串行硬件任务，比较九项离线设备检查、真实 APK、隔离和正常关机。报告位于 `.local-cf/radio-acceptance/job-{darwin,linux}/`。
- [x] 在独立 Darwin/HVF 和 Linux/KVM 实例 2 实测官方 14781626 → 14818820 A/B 更新、重启前取消更新、从 B 槽启动和快照合并。合并后普通 14781626 包返回 `kPayloadTimestampError (51)`，活动槽保持 B。两端报告位于 `.local-cf/radio-acceptance/ota-official-release/` 和 `.local-cf/radio-acceptance/linux-ota/`。
- [x] Darwin 冷恢复后实际启动 14781626 A 槽，更新前写入的测试标记一致。Linux 在 14818820 B 槽的冷恢复测试中撤销了关机前对标记的修改。两个流程均保留了恢复前的写入层。
- [x] macOS 完整实机套件运行 30 项，全部通过。随后增加的第 31 项离线回归复现默认 netsim.ini 指向旧进程的情况，验证按启动器记录选择端点、拒绝其他来宾。新版离线套件 22 项通过，9 项按硬件条件跳过。

## Darwin 端口归属、运行中快照、Cocoa 退出诊断与远端 CI

- [x] 修复 Darwin 端口归属查询。实机回归使用的 Python 3.13 执行 `netstat` 时退出码为 0，标准输出和标准错误均为空。直启实例与 `launch_cvd` 改用 `nettop` 查询监听 PID，分别核对 QEMU PID 和登记的 `run_cvd` 进程树。独立监听实测覆盖 IPv4、IPv6 同端口多 PID 和端口关闭。记录见 端口复现（`./.local-cf/followup/port-ownership-repro.log`）。
- [x] 在 Apple Silicon 上用两个 qcow2 可写磁盘启动独立 Android 直启实例。QEMU 9.2.3 保存 2.82 GiB 虚拟机状态。修改来宾 tmpfs 和 userdata 中的随机标记后恢复，启动标识与两个标记均等于保存时的值。正式 CLI 回归还验证同名冲突、快照列举、删除、ADB 重连和正常关机。
- [x] 2026-11-24 在独立 Darwin/HVF 直启克隆上损坏内部快照的 VM 状态流头，再通过 CLI 加载。QEMU 报错，`doctor` 读回 `running: false`。`device stop --force` 经 QMP 退出 QEMU，确认进程退出、PID 文件消失和端口关闭。恢复此前的关机磁盘快照后，Android 正常启动，测试标记恢复。回归用例为 `tests/test_instances.py` 的 `test_failed_loadvm_can_force_stop_and_restore_offline`。
- [x] `doctor` 读取 QMP `query-migrate`。本机 Linux ARM64 节点确认嵌套 KVM 已启用，报告 vhost-user 后端和输入设备的迁移阻碍，随后完成 Android 正常关机。记录位于 `.local-cf/followup/linux.log`。
- [x] 为 Cocoa 增加可选退出诊断。独立无磁盘实例收到定向退出 Apple Event，记录的发送 PID 与测试进程一致。记录位于 `.local-cf/followup/cocoa-test.log`。

### 后续验收

- [x] GitHub 托管的 macos-15 和 ubuntu-24.04 离线测试已通过。提交 `58d11e0` 的两端结果见 [Host unit tests #45357179653](https://github.com/zhaoawd/cuttlefish-mac/actions/runs/45357179653)。
- [x] 2026-11-24 在 Apple Silicon Mac 和本机 Lima ARM64 节点上注册两个一次性 runner，运行提交 `b485143` 的硬件验收。两端九项设备检查、真实应用回归、正常关机和报告比较均通过。作业结束后仓库级 runner 数量为 0，测试实例已关机。报告见 [GitHub Actions](https://github.com/zhaoawd/cuttlefish-mac/actions/runs/45358602330)，本地副本位于 `.local-cf/ci-hardware/reports-45358602330/`。

### 后续独立特性

默认设备配置的 Darwin `launch_cvd` 运行中整机快照尚未通过。宿主挂起路径要求 crosvm；QEMU 报告两个 vhost-user 后端缺少 `LOG_SHMFD`，并列出 virtio-sound、vhost-user-vsock 和 vhost-user-input 的迁移限制。现有流程支持关机磁盘恢复。当使用场景要求恢复内存并保持外设连接时，再验证设备和后端的状态恢复。证据见 `.local-cf/radio-acceptance/qmp-migration.json`。

2026-11-24 在新组装的实例 2 上运行 `python3 -B tests/vsock_snapshot.py --run RUN_DIR`。同一条 ADB-over-vsock 流在保存请求前后依次读回序号 1、2，并校验了各自的随机数据。`savevm` 返回 `State blocked by non-migratable device`，指出 vhost-user-input。探针在保存被拒绝时返回 2；只有保存、恢复及原连接恢复后序号验证均通过时才返回 0。另用 128 MiB HVF 实例、临时 qcow2 和单独的 vhost-user-vsock 设备复测，保存被 vsock 设备自身拒绝，QMP 同时报告后端缺少 LOG_SHMFD。相同的 128 MiB 对照实例移除 vsock 后，保存和加载均成功，记录在 `.local-cf/vsock-control-result.json`。CVD 恢复后的连接状态尚未验证。两组带 vsock 的记录分别在 `.local-cf/vsock-probe-result.json` 和 `.local-cf/vsock-only-result.json`。

使用 `python3 -B tests/vsock_minimal.py` 可重复运行 128 MiB HVF 对照实验。脚本另行启动同一版本的独立后端，查询 `VHOST_USER_GET_PROTOCOL_FEATURES`。本机返回 `0x200`，未公布 `LOG_SHMFD` 或 `DEVICE_STATE`。无 vsock 组保存和加载成功，带 vsock 组在保存时被拒绝，脚本退出码为 2。记录见 `.local-cf/vsock-minimal-result.json`。QEMU 的内核 vhost-vsock 实现在加载后通过公共函数安排 transport reset，当前 vhost-user-vsock 实现没有注册该恢复函数。方案 A 允许恢复后重新建立 vsock 和 ADB 连接。

2026-11-24 在独立的 Darwin CVD 实例 2 上验证了方案 A。实验启动器将 vsock、声卡和键盘分别接到热插拔端口。在保存和加载时，来宾完成设备拔除，QEMU 暂时使用三个 qcow2 写入层。保存后写入新标记，加载后重新枚举设备并通过新 ADB 会话读回数据。启动标识、tmpfs 和 userdata 标记均恢复；保存和加载前各自打开的 ADB 流均已关闭。加载后新建的 AudioTrack 播放了 16000 帧，Android 重新列出 vhost-user 键盘。实验未验证跨快照保持播放、按键状态或宿主其他无线连接。实验记录见 `.local-cf/reconnect/verified.json`、`audio.log` 和 `input.log`（同目录）。

正式 CLI 已支持在专用 Darwin CVD 实例 1 上用 `device start --reconnect-snapshots` 启用此模式，并支持在来宾暂停时通过 `device stop --force` 经 `stop_cvd` 强制停机。2026-11-24 通过 `tests/reconnect_snapshot.py` 完成实机回归。保存后正常关机，重新启动 CVD，加载同名快照后，来宾启动标识、内存和磁盘标记均恢复。保存和加载均关闭旧 ADB 会话，新连接可执行命令。同名保存和加载已删除快照均被拒绝。记录见 `.local-cf/cli-reconnect/result.json`。

2026-11-24 在独立 Darwin CVD 实例 1 上执行 `tests/reconnect_faults.py`。修改停机测试盘上的快照迁移流头后，加载返回 `Error -22 while loading VM state`，QMP 为 `restore-vm`、`running=false`，ADB 为 offline。`device stop --force` 停止宿主并释放端口。另在 SD 卡单独创建快照并拔除 vsock，ADB shell 无法执行命令；`live-reconnect` 后新会话读回随机标记，加载单盘快照被一致性检查拒绝，实例随后正常关机。该用例构造了部分保存后的磁盘状态。报告见 `.local-cf/reconnect-faults/result.json`。

### 已知问题

00:14 的两次 Cocoa 退出已定位到 AppKit 确认退出。第二个实例此前获得键盘焦点，并出现一次 Apple Event 端口查询。发送方未查明。需要调查复发时，在启动前设置 `CF_COCOA_QUIT_TRACE=1`，检查 `qemu.log` 中的退出路径和可用的发送 PID。

2026-11-24 在独立无磁盘 Cocoa 实例上实测关闭窗口并点击 Cancel。日志记录 `action=window-close` 和 `decision=cancel`，随后 QMP 仍报告 `prelaunch`。同批定向 Apple Event 发送 PID 回归也通过。历史退出原因未查明。

### macOS 完整实机回归

2026-11-23 在 Apple Silicon 上用 `.local-cf/cli-venv/bin/python -B tests/macos_hardware.py` 执行 35 项用例，耗时 490.599 秒，退出码 0，35 项通过，零失败、零错误、零跳过。覆盖 `launch_cvd` 两轮启停、直启运行中快照、Cocoa 退出事件发送 PID、HTTP/WebSocket、Recovery、Fastboot，以及 120 秒双直启实例稳定性采样。记录见 完整实机日志（`./.local-cf/followup/port-ownership-macos-hardware.log`）。

实机回归前只读复核了 16521、16522，两个长期实例均未运行，ADB 未连接，无 QMP 套接字，也未发现可见的 QEMU 窗口。回归使用两个临时直启副本，长期实例磁盘未改动。测试结束后临时副本已正常关机，16521、16522 和 6520 均无监听。记录见 回归前复核（`./.local-cf/followup/port-ownership-controls.log`） 和 回归后复核（`./.local-cf/followup/port-ownership-after.log`）。

## 启动恢复、桌面入口与共享交接

- [x] 已用同一运行实例两次启动，复用原设备和端口。专用 Linux 节点冷启动后完成数据卷核对和 Android 就绪检查，网关及计时器从运行时单元恢复，Chrome 通过 HTTPS 读到画面并完成触摸与键盘操作。冷启动（`.local-cf/lan-test/cold-start.log`） · 服务恢复（`.local-cf/lan-test/cold-resume.log`） · 浏览器报告（`.local-cf/lan-test/cold-browser.json`）
- [x] 图形启动器支持按包名筛选，使用固定方向测试应用验收了独立窗口打开、次显示器拒绝和主显示器入口。启动器实测（`.local-cf/lan-test/launcher.json`）
- [x] 三个本地账号验证队列优先领取、普通用户操作、媒体撤销及租约过期。Go 用例验证重复排队、旧令牌与队首领取超时。首轮交接（`.local-cf/lan-test/queue-1795566031/result.json`）
- [x] 已复现并分别验证交接修正。早期多次建立媒体会话时曾观察到浏览器侧连接成功且网关仍在等待 CVD 返回 offer。另一次观察到输入就绪但播放器尚无首帧。两类现象分别保留证据，原因未查明。信令记录（`.local-cf/lan-test/signal-observation.log`） · 浏览器连接记录（`.local-cf/lan-test/queue-1795566437/result.json`）
- [x] 使用 `tests/mac_text_edit.py --pinyin` 验证 Mac 原生编辑框选词、提交、取消和 Android 输入框读回。实测保留了“你好”和“窗口中文🙂”。记录（`.local-cf/lan-test/mac-ime-07/result.json`）
- [x] 完成 Web 固定视频及旋转立方体各三轮采样；记录浏览器帧间隔、解码和抽样变化。外层脚本退出码和清理结果见性能报告。视频（`.local-cf/lan-test/web-scenes-cold/video.json`） · 3D（`.local-cf/lan-test/web-scenes-cold/3d.json`）
- [x] 关机备份和恢复增加可选 JSON 耗时及归档大小记录。小型真实归档的恢复和摘要失败回归已通过。用户已决定本轮暂缓异机灾备和整机睡眠。[回归](tests/test_cold_backup_report.py)
- [x] Mac 通过宿主拼音选词、Unicode/emoji 提交和取消，Android 独立显示器读回结果一致。实机报告（`.local-cf/lan-test/mac-ime-07/result.json`）
- [x] 新增可选的网关设备端连接保留和 CVD 原生显示刷新。在 20 秒配置下通过了 12 次连续连接、保留期满后重建和有按键未松开时重建。三账号交接回归验证旧媒体停止、旧令牌拒绝和下一位用户继续操作。14 次连接（`.local-cf/lan-test/reconnect-display-refresh.json`） · 交接（`.local-cf/lan-test/queue-1795569367/result.json`）
- [x] 冷启动实验中，回环转发既可由 SSH master 也可由该 VM 的 Lima hostagent 持有。启动器校验两者的 PID 并处理创建监听时的竞争。一次全流程已从专用 VM 关机运行到 Chrome 触摸及键盘通过。冷启动（`.local-cf/lan-test/final-cold-02.log`） · 媒体验证（`.local-cf/lan-test/final-cold-browser.json`）
- [x] 完成三轮完整多窗采样、12 次独立冷连接及 Web 两入口共 600 次变色对照。三窗同时滚动未达到每窗 30 fps。[运行条件与首版报告](PERFORMANCE.md)
- [x] 最终测试入口在每次间隔超过保留期时连续 12 次新建设备连接。短租约有未释放输入时的再次申请曾在 CVD offer 阶段超时，增加受限的等待后通过 14 项边界测试。独立连接（`.local-cf/lan-test/idle-series-verified.json`） · 短租约测试（`.local-cf/lan-test/dirty-cooldown-01.json`）

- [x] 提供任务和诊断保留期预览与离线执行。隔离测试核对网关锁、到期范围、重复执行以及只剩请求标识时拒绝重放。真实节点保留期尚未设置。

- [x] 完成真实冷备份导出、Mac 本地传输、新目录恢复、随机数据校验及原服务恢复。首次因空间不足启动失败，扩容后冷启动外层节点完成全流程，异常停机时间单列。[性能与恢复报告](PERFORMANCE.md)
- [x] 冷启动首轮发现 Android 通知面板拦截实际触摸。测试页准备增加输入窗口校验，复测三轮均完成浏览器触摸、键盘和释放，网关就绪时间为 41、50、46 秒。复测（`.local-cf/lan-test/cold-verified`）
- [x] 两种 Mac 窗口分辨率实测编码资源、逐应用缓冲计数和关闭后的释放。短测中降低分辨率时 QEMU CPU 下降，三窗未达到每窗 30 fps。测试结束后个人版实例已正常关机。[报告](PERFORMANCE.md#mac-编码器释放与缓冲队列)

## 单客户端入口维护及性能复测

- [x] 恢复 Mac 的单客户端 HTTPS 入口，验证 launchd 在转发进程退出后重新绑定 HTTPS 和媒体端口。白名单仍只允许当前 Mac。浏览器复验（`.local-cf/lan-test/relay-respawn-browser.json`）
- [x] 独立高阈值磁盘检查生成低空间报告并触发本地 journal 告警。实际网关及磁盘阈值未中断或修改。回归日志（`.local-cf/lan-test/disk-alert-verified-02.log`）
- [x] 比较浏览器默认和 60 ms 缓冲目标，记录应用与编码输出调用耗时。性能门槛检查已拒绝将短时或低分辨率三窗报告作为正式达标样本。[性能报告](PERFORMANCE.md#2026-11-25-晚间复测)

- [x] 完成 4/8 vCPU 同机短时对照及默认 4 vCPU 的 120 秒三窗复测。稳态输出中位数 11/12/12 fps。保持默认 vCPU 配置。
- [x] Web 固定视频三轮正式复测 P95 均为 33.3 ms，随后通过网页操作回归。该次接收约 60 个解码帧/秒；历史 30 fps 样本的差异原因未查明。
- [x] Mac 三窗关闭 ScreenCaptureKit 后仍未达标。实现逐窗口可选捕获上限，并验证 35 fps 上限下三个窗口各输出 10 fps，默认配置保留。专用个人版实例已正常关机。

## 2026-11-26 Mac 三窗逐秒帧率

- [x] 在相同三个滚动应用、每窗 720 × 1280 下对照 H.264、VP8。保存 Android 渲染调用、线程调度、编码输出和宿主帧率，新增同步阶段的运行、可运行等待与阻塞时间统计。
- [x] 将三窗验收改为检查每个窗口的每秒帧数。新增 ScreenCaptureKit 测试模式，比较窗口中央滚动区域的像素，按宿主时钟统计每个完整秒的画面变化次数。
- [x] 无 QEMU 主窗口、VP8 的首次 120 秒试验中，三个窗口的逐秒画面变化最低值均为 35 fps。
- [x] 保留 Cocoa 主窗口并声明用户活动的 H.264、VP8 对照均记录到低于 30 fps 的区间。实验补丁保存在本地测试目录。
- [x] 无 QEMU 主窗口的 VP8 测试还复现了 Mac 客户端跳过已收到的帧。增加窗口初始位置选择，保留原始 Android 像素数。分开放置后的首轮三个窗口实际逐秒最低值为 36、37、36 fps。
- [x] 三轮重建窗口以及一次常规入口冷启动均通过逐秒像素验收，合计 1440 个单窗一秒样本。通过默认自动放置、输入、调整大小和资源释放实测。[正式结果](PERFORMANCE.md#独立窗口模式的正式结果)
- [x] 日常运行条件下再次冷启动，关闭屏幕采集器和调度跟踪，三个窗口各 120 条逐秒输出的最低值均为 37 fps。专用实例已正常关机。客户端门槛（`.local-cf/lan-test/mac-app-windows-no-capture/gate.json`） · 关机确认（`.local-cf/lan-test/mac-app-windows-no-capture/stopped.json`）

## 2026-11-26 窗口兼容性、共享账号退出与告警

- [x] 在专用 Mac 实例验证系统设置与 v2rayNG 使用两个独立显示器并调整横向布局。为独立窗口模式增加按需打开、按实例复用的主显示器镜像，验证真实应用切换及测试应用拒绝后的回退，正常关闭专用实例。真实应用记录（`.local-cf/lan-test/real-windows-05/result.json`） · 回退记录（`.local-cf/lan-test/launcher-headless-fallback.json`）
- [x] 本地账号可从设备页退出。三账号回环用例验证退出排队、释放租约、清空管理界面和另一会话接手。Lima 单客户端 HTTPS 入口已更新并通过同机退出、视频和输入复测。角色与退出（`.local-cf/lan-test/logout-roles-01.json`） · HTTPS 退出（`.local-cf/lan-test/logout-lan-01.json`） · 触摸和键盘（`.local-cf/lan-test/post-logout-input.json`）
- [x] 为 systemd 节点失败告警提供可选 webhook。在专用 Lima 节点用回环接收器返回一次 503，核对重试成功及事件标识。实际外部告警接收端待指定。演练日志（`.local-cf/lan-test/webhook-drill-01.log`）
