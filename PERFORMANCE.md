# 单设备私有云手机性能与恢复验收

实验包含两个使用场景。Web 客户端为运行在服务端 Mac 上的 Chrome，通过该 Mac 的局域网 IPv4 访问单客户端 HTTPS 入口，媒体经 TCP 8791 到达 Lima。个人版使用同一 Mac 上的专用 Android 直启实例和 scrcpy 独立窗口。交互与帧间隔在同一观察端以单调时钟采样；运维脚本用 Bash 的 SECONDS 报告整秒耗时。物理 Wi-Fi 和屏幕发光延迟需要另外测量。

## Web 连接与设备交接

| 实验设置 | 结果 | 证据 |
| --- | --- | --- |
| 每个观看者分别与 CVD 从头协商 | 从 Lima 内直接请求 offer，连续五次的耗时为 2.8、8.4、105.7、152.9 毫秒和 33.57 秒。浏览器路径上也曾在等待 CVD offer 时超时。服务器内部延迟的原因未查明。 | 直接请求记录（`.local-cf/lan-test/offerlong.log`） · 浏览器失败记录（`.local-cf/lan-test/reconnect-series-01.json`） |
| 临时将公共 STUN 替换为只监听 VM 回环的 STUN 服务 | 前三次就绪，随后两次超过 30 秒。此更改未消除超时。实验结束后已恢复原信令程序。 | 连接记录（`.local-cf/lan-test/reconnect-loop-stun.json`） · 恢复记录（`.local-cf/lan-test/restore-stock.log`） |
| 保留健康的设备端连接 20 秒，浏览器逐次重建连接 | 仅请求视频关键帧时，静止画面出现过输入已就绪、30 秒仍未解码首帧。 | 静止画面记录（`.local-cf/lan-test/reconnect-warm-boundaries-03.json`） |
| 新观看者连接后再发送 CVD 原生显示刷新命令 | 连续 12/12 成功。首次 0.35 秒，11 次复用中最慢 12.02 秒。超出 20 秒空闲期和上一租约遗留按键后均新建上游连接，两次分别为 0.27、0.35 秒。每次均核对当前浏览器连接的解码统计和服务端输入状态。 | 14 次逐项记录（`.local-cf/lan-test/reconnect-display-refresh.json`） |
| 三个隔离浏览器上下文 | 排队优先权、主动重连保留租约与画面、管理员收回、旧输入拒绝及旧视频断开、下一位用户接手、租约到期全部通过。 | 三账号回归（`.local-cf/lan-test/queue-1795569367/result.json`） |
| 专用 Lima 服务端冷启动 | 启动恢复后网关和状态检查计时器均为 active。通过 HTTPS 用既有普通账号验证触摸变蓝、空格恢复、释放控制权；实际媒体候选为获准 Mac 的 IPv4、TCP 8791。 | 冷启动日志（`.local-cf/lan-test/final-cold-02.log`） · 浏览器验收（`.local-cf/lan-test/final-cold-browser.json`） |

复用只发生在网关内部。浏览器之间使用独立的 ICE、DTLS 和 SRTP 会话。空闲保留期会占用 CVD 到网关的媒体资源；节点默认配置及复跑入口见[共享网关说明](shared/README.md)。

## 固定负载与交互

| 路径与工作负载 | 实验设置 | 结果 |
| --- | --- | --- |
| Web 固定视频 | 720 × 480、30 fps 的 H.264 片段；浏览器接收 720 × 1280 的设备画面。三轮各预热 30 秒并采样 120 秒。 | 呈现回调 56.46、55.92、57.81 次/秒。三轮回调间隔 P95 均为 33.3 ms。回调可包含重复的源视频帧。三轮数据（`.local-cf/lan-test/web-scenes-cold/video.json`） |
| Web 固定 3D | OpenGL ES 旋转立方体；来宾记录 ANGLE/SwiftShader。预热与采样设置同上。 | 呈现回调 55.7、55.7、57.3 次/秒，P95 均为 33.3 ms。三轮数据（`.local-cf/lan-test/web-scenes-cold/3d.json`） · 渲染器（`.local-cf/lan-test/web-scenes-cold/3d.log`） |
| Mac ADB 输入到宿主窗口变色 | 相同设备、应用与像素。整屏 Cocoa 与应用独立窗口各三轮，每轮 100 次输入。 | 整屏各轮 P95 为 109.21、100.66、100.85 ms；独立窗口为 135.97、129.32、138.60 ms。[配对实验详情](TODO.md#当前实现与复跑入口) |

上述六轮视频和 3D 原始记录均达到采样时长，画面哈希样本发生变化。第一版外层运行脚本在采样后报错，退出码为 127，随后卸载测试包并恢复触摸页。失败记录和已有样本均已保留。运行日志（`.local-cf/lan-test/scenes-cold.log`）

## 验收范围

本机实验的功能要求包括新浏览器实际解码视频、30 秒内输入就绪、旧租约无法控制设备和已关闭的观看端停止接收。Mac 要求按包和显示器正确路由输入、取消编辑保留原值、关闭后释放虚拟显示器。测试使用独立编辑框完成了拼音选词“你好”、Unicode 和 emoji 写入以及取消组合。Mac 输入法实测（`.local-cf/lan-test/mac-ime-07/result.json`）

团队生产身份源、告警接收端和保留期仍待部署方配置，异机灾备暂缓。第二台物理客户端已验收有线内网，Mac 个人版已验收整机睡眠。Wi-Fi 空口和共享版 Lima 宿主睡眠仍待验收。宿主 GPU 或共享纹理的采用条件是分段采样能够定位到渲染或帧传输成本。现有整屏与独立窗口的端到端差值无法单独确定该成本。

建议用以下数值作为下一版本在本机的回归门槛。交互场景按单个控制者计算，分别保留三轮，每轮 100 次，不剔除超时。Web 的软件输入到视频变色 P95 暂定 220 ms，Mac 的 ADB 输入到窗口变色 P95 暂定 150 ms；依据为同机实验已测得的量级和每帧约 16.7 ms 的采样周期。固定视频和 3D 的 Web 呈现回调间隔 P95 暂定 40 ms。三窗活动负载另以每个活动应用 30 fps 为评测目标；Android 应用绘制、scrcpy 输出和 ScreenCaptureKit 窗口采样分别列数。以上是工程建议，真实内网交互目标和宿主内存预算仍需按部署负载确定。

## 复跑

所有输出使用新目录。Web 编译和采样从仓库根目录运行，`CF_WEB_URL`、`CF_TEST_TOKEN`、`CF_TLS_CERT` 分别指向获准的 HTTPS 地址、普通账号令牌文件和证书。Chrome 和 Playwright 使用本机已安装版本。CVD 需要运行，并已安装项目触摸测试应用。node 资源记录使用该 Lima 实验环境的 SSH 配置。

```sh
bash tests/workloads/build.sh "$NEW_APK_DIR"
CF_WORKLOAD_APK="$NEW_APK_DIR/workload.apk" CF_REPORT_DIR="$NEW_WEB_REPORT" \
  bash tests/workloads/run-web.sh
bash tests/shared_paired.sh http://127.0.0.1:8790 "$CF_WEB_URL" \
  "$TEST_ACCOUNTS_JSON" "$CF_TLS_CERT" "$NEW_PAIRED_REPORT"
node tests/shared_reconnect.cjs "$CF_WEB_URL" "$CF_TEST_TOKEN" "$CF_TLS_CERT" \
  "$NEW_RECONNECT_JSON" --idle-series
```

Mac 多窗口使用专用、已启动的个人版实例。需要已授予的辅助功能与屏幕录制权限。采样器只保存指定窗口的呈现时间。输入法用例针对已启用的拼音输入源；它会向专用编辑框送入 `nihao` 并确认候选。APK 只安装到专用测试实例，结束后卸载。

```sh
CF_BUILD_WINDOW_PEER=1 CF_BUILD_THIRD_WINDOW=1 bash tests/apk/build.sh "$NEW_FIXTURE_DIR"
bash android/text/build.sh "$TEXT_HELPER_DIR"
xcrun clang -fobjc-arc -framework AppKit -framework ApplicationServices \
  tests/mac_window_action.m -o "$ACTION_TOOL"
xcrun swiftc -O -parse-as-library tests/mac_window_color.swift -o "$OBSERVER"
python3 -B tests/mac_text_edit.py --device perf-baseline --apk "$NEW_FIXTURE_DIR/v1.apk" \
  --helper "$TEXT_HELPER_DIR/text.apk" --action-tool "$ACTION_TOOL" --pinyin --out "$NEW_IME_REPORT"
caffeinate -di python3 -B tests/mac_window_load.py --device perf-baseline --apks "$NEW_FIXTURE_DIR" \
  --action-tool "$ACTION_TOOL" --observer "$OBSERVER" --out "$NEW_MAC_REPORT"
```

`caffeinate` 仅在多窗采样期间防止系统因空闲息屏或睡眠。物理睡眠恢复另行验收。Linux 选定进程的 CPU 时间和 RSS 来自 `/proc`，Chrome 进程的累计 CPU 时间来自 DevTools，RSS 来自宿主 `ps`。跨进程相加的 RSS 包含共享映射，不能用作物理内存独占量。

## 间隔连接与未松开的按键

最终部署构建的三账号回归也验证了控制交接和旧媒体撤销。最新三账号报告（`.local-cf/lan-test/queue-1795570351/result.json`）

在每次申请前等待超过上游保留期，12 次均重新协商，12 次均通过。第一版测试在刚完成另一项浏览器操作后立即开始，首个样本正确地观察到复用；改为在首次申请前也等待保留期，保留了原始失败记录。12 次独立连接（`.local-cf/lan-test/idle-series-verified.json`） · 首次试验（`.local-cf/lan-test/idle-series-final.json`）

另一轮复验的前 12 次连续连接全部通过，但在新建不久的设备连接上留下未松开的按键后，下一次申请曾等待 CVD offer 超过 30 秒。网关现在为这种有待处理输入的情况关闭设备端连接，并将下一次 offer 的请求时间推迟至上一连接创建后最多 20 秒。该等待仅适用于配置了上游保留期的网关。回归中前 12 次连续连接、空闲期满及未松开按键三种情况均通过，最后一次耗时 19.78 秒。该处理会增加短租约在输入中断后的交接等待。修正前（`.local-cf/lan-test/warm-series-final.json`） · 修正后（`.local-cf/lan-test/dirty-cooldown-01.json`）

已部署至同机单客户端入口的版本也通过 14/14，未松开按键后的新连接用时 19.79 秒。独立冷连接实验的 12 个样本最慢为 0.40 秒。这些耗时从测试客户端申请控制权开始；Linux 节点和 Android 当时已经启动。部署入口复验（`.local-cf/lan-test/dirty-cooldown-deployed.json`） · 独立连接（`.local-cf/lan-test/idle-series-verified.json`）

整台 Lima VM 关机后的恢复测试使用专用测试节点，运行 `bash tests/lima_cold.sh 新报告目录`。设置 `CF_ADVERTISE_IP`，其余环境与 Web 负载相同。每轮在来宾 Android 正常关机后关闭外层 VM，再测量外层 VM 就绪、Android 与系统服务就绪和首次浏览器操作。运行期间共享手机会短暂离线。

## Mac 独立窗口的活动和最小化

每个显示器为 720 × 1280。每个阶段预热 30 秒、采样 120 秒。表内每列的两组数字分别来自第 03、04 次试验。QEMU CPU 为阶段采样中位数，100% 为一个宿主 CPU 核。Android 绘制速率按应用的 gfxinfo 计数差除以 120 秒近似，scrcpy 数字取程序逐秒报告的中位数。三个应用的顺序固定为 fixture、windowpeer、windowthird。

| 负载 | Android 应用绘制 fps | scrcpy 输出 fps | QEMU CPU |
| --- | --- | --- | --- |
| 一窗滚动 | 30.9；20.9 | 29；23 | 225%、93% |
| 一动两静 | 17.8/0/0；18.2/0/0 | 17/0/0；20/0/0 | 81%、77% |
| 三窗滚动 | 16.0/17.8/28.6；19.4/17.4/29.3 | 8/8/8；12/12/12.5 | 253%、262% |
| 三窗最小化 | 15.9/17.7/28.7；15.6/13.6/25.9 | 9/9/9；7/7/7 | 272%、245% |

三次完整试验均释放了三个虚拟显示器，最小化阶段的 ScreenCaptureKit 完整帧均为零。第 01 次只采集了窗口呈现和宿主进程；第 02 次在最小化时未找到测试窗口，保留前三个阶段。后两次使用精确窗口标题重试聚焦，并在试验期间保持宿主显示器唤醒。可见静态窗口也会收到宿主呈现回调，不能据此计算应用有效帧率。第 03、04 次三窗滚动时 QEMU RSS 的采样中位数分别为 3432、1145 MiB，关闭后三窗的单次读数为 2320、1973 MiB；这组读数不足以给出稳定内存预算。试验 01（`.local-cf/lan-test/mac-load-01/result.json`） · 试验 02（`.local-cf/lan-test/mac-load-02/result.json`） · 试验 03（`.local-cf/lan-test/mac-load-03/result.json`） · 试验 04（`.local-cf/lan-test/mac-load-04/result.json`）

第 04 次另采集 Android 进程累计 CPU 时间。三窗滚动期间连续 122 秒内，media.swcodec 约占 155% 来宾 CPU，surfaceflinger 约占 130%。三窗最小化期间连续 112 秒内分别约占 148%、130%。该结果说明最小化未使这两个进程停止工作；同一进程的累计 CPU 时间无法确定单帧停留在哪个队列。宿主 QEMU 和来宾进程使用不同的计量层级。逐进程原始采样（`.local-cf/lan-test/mac-load-04/guest-cpu.jsonl`）

## Web 输入路径配对

关闭个人版性能实例后，以同一台 Mac 的 Chrome 和同一媒体连接地址，按回环/HTTPS、HTTPS/回环、回环/HTTPS 的顺序运行。每次重新领取共享设备，然后在 Android 测试页上连续执行 100 次触摸变色。六轮全部完成，共 600 次。下表分别记录视频变色和网关确认发送输入的 P95，单位为毫秒。

| 控制路径 | 第 1 轮变色 / 确认 | 第 2 轮变色 / 确认 | 第 3 轮变色 / 确认 |
| --- | --- | --- | --- |
| 回环 HTTP | 187.7 / 1.4 | 173.2 / 1.0 | 176.5 / 1.1 |
| 同机局域网地址 HTTPS | 173.6 / 1.5 | 172.7 / 1.8 | 171.3 / 1.4 |

两组的三轮均低于本机建议的 220 ms 变色 P95 门槛。服务器应答只表示输入已提交到数据通道。该设计无法从两条控制路径的差值推算物理 Wi-Fi 延迟。六轮逐次记录（`.local-cf/lan-test/paired-control-final`）


复核本机候选版本门槛可运行 `python3 -B tests/performance_gate.py 模式 报告目录`。模式包括 `web-input`（两入口六轮）、`mac-input`（整屏及独立窗口六轮）、`web-frames`（两负载各三轮）及 `mac-windows`（一次三窗试验）。退出码 0 表示满足门槛，1 表示报告缺失或无效，2 表示有实测指标未达标。当前 Mac 三窗 720 × 1280 同时滚动未达到各窗 30 fps。

## 节点与浏览器资源复测

本轮使用 Mac17,9、macOS 27.2、Chrome 158.0.8127.88、Lima 6 vCPU 和 Android 16 构建 14781626。Web 服务端为 crosvm/KVM 嵌套虚拟化，来宾使用 SwiftShader。Chrome 通过同机局域网地址接收 VP8，选中的远端候选为 TCP 8791。CPU 百分比按进程 CPU 时间差计算，100% 为一个 CPU 核；Linux 全节点利用率另以六个 vCPU 的总时间为分母。每个场景三轮各预热 30 秒、采样 120 秒。节点统计还包含两轮间的预热。环境（`.local-cf/lan-test/web-scenes-final/environment.txt`）

固定视频复测三轮分别呈现 30.0、29.8、30.0 次/秒，P95 均为 50 ms，P99 均约 50.1 ms。VP8 码率为 2.50–2.51 Mbit/s，接收端统计每轮解码 3575–3599 帧，三轮的 framesDropped 增量均为零。Chrome 进程合计约占宿主 CPU 的 10.5–10.8%，每轮终点 RSS 合计 851–853 MiB。Lima 425 秒区间的总 CPU 利用率为 11.5%，crosvm、webRTC、共享网关分别约占 34.6%、19.3%、4.3% 的单核 CPU。末次采样三组进程 RSS 合计分别为 3361、91、27 MiB。浏览器原始记录（`.local-cf/lan-test/web-scenes-final/video.json`） · Linux 资源记录（`.local-cf/lan-test/web-scenes-final/video-node.jsonl`）

复测未满足预设的 40 ms 呈现间隔 P95。初次和复测的测试 APK 摘要与 Chrome 版本相同，但初次每轮解码约 7200 帧，复测约 3600 帧。源 H.264 片段为 30 fps；解码帧数包含串流层可能重复编码的画面。两批流的帧率为何不同，原因未查明。3D 场景中单独读取的 Android 显示模式为 60 Hz。初次视频（`.local-cf/lan-test/web-scenes-cold/video.json`） · 显示模式（`.local-cf/lan-test/web-scenes-final/display-sample.txt`）

固定 3D 复测三轮呈现回调为 56.0、55.7、57.2 次/秒，P95 为 33.4、33.4、33.3 ms，满足 40 ms 门槛。三轮 framesDropped 增量均为零，码率 2.49–2.50 Mbit/s，Chrome 进程 CPU 为 13.9–14.2%，各轮终点 RSS 合计 837–851 MiB。Lima 425 秒区间的总 CPU 利用率为 14.7%，crosvm、webRTC、共享网关分别约占 41.9%、27.1%、4.9% 的单核 CPU。3D 会话在首次读取传输统计时尚未取得候选对字段，单独保留为空。两种场景采样结束后，脚本成功卸载临时 APK 并恢复触摸页。3D 记录（`.local-cf/lan-test/web-scenes-final/3d.json`） · 节点记录（`.local-cf/lan-test/web-scenes-final/3d-node.jsonl`） · 运行日志（`.local-cf/lan-test/scenes-final.log`）

## 关机备份和本机恢复

本轮在共享 Android 新建了含 64 字节随机数据的标记，记录 SHA-256。关机 3 秒，导出 6.27 秒，归档大小 2,221,931,806 字节。传回 Mac 用时 5 秒，从 Mac 的只读共享目录核对摘要并在 Linux 新目录解包用时 7.65 秒。首次启动副本失败；Cuttlefish 组装要求数据卷另有 8,545,730,560 字节可用，当时可用 8,374,349,824 字节。原卷由 32 GiB 稀疏扩容到 36 GiB，原数据和恢复目录均保留。脚本的空间检查现已覆盖恢复目录、userdata.img 的启动余量和宿主根卷中的稀疏后端。计时报告目录（`.local-cf/lan-test/backup-timed-01`） · 首次启动日志（`.local-cf/lan-test/backup-timed.log`） · [复跑脚本](tests/lima_backup.sh)

扩容后的第一次启动使用仍在运行的外层 Linux，恢复副本的包管理服务已能读取 APK，但系统服务随后重启，启动未完成。将专用 Lima 正常关机并冷启动后，在同一个恢复目录上重新运行校验。副本启动、读取随机标记及应用、关机和复核原 overlay 摘要共 43 秒，全部通过。两次启动时的内存状态不同；前一次框架重启的原因未查明。复跑脚本采用冷启动的外层节点验收恢复副本。框架重启记录（`.local-cf/lan-test/backup-timed-01/clone-restart.log`） · 冷节点恢复结果（`.local-cf/lan-test/backup-timed-01/verify-cold.log`）

复跑命令为 `CF_ADVERTISE_IP=当前入口地址 bash tests/lima_backup.sh 新实验名称`。脚本在停机前核对空间，保留目标归档及恢复目录，结束时重新启动原实例和网关。仅验证现有恢复目录时，可从已关机的专用 cf-qa 运行[冷启动恢复用例](tests/lima_restore_cold.sh)；独立运行该用例后需按原媒体地址运行共享服务启动脚本。

原共享设备重新上线后，同一标记的 SHA-256 一致，浏览器通过首帧、触摸、键盘和释放检查，选中 TCP 8791。以关机日志和最终浏览器报告的宿主修改时间估算，从首次停机到能完成浏览器回归共约 996 秒，包含空间不足、排查和两次恢复尝试，不能作为正常恢复时长。异机存储未参与。源设备读回（`.local-cf/lan-test/backup-timed-01/source-marker-final.log`） · 最终网页验收（`.local-cf/lan-test/after-backup-browser.json`）

## 冷启动后的首帧与输入

首批三次外层冷启动均恢复了网关，前两次浏览器触摸通过，第三次收到视频后点击未变色。相同状态下再次测量，已辨认出测试页和输入通道，仍未变色。浏览器发送了中心位置的按下与抬起，Android 的触摸驱动出现同次事件。ADB 对相同位置的点击也未使应用收到输入。此时 Android 将位于应用上方的 NotificationShade 登记为覆盖整个显示器的可触摸窗口。重新唤醒 Android 虚拟屏幕并回到测试应用后，全屏遮挡消失，应用记录到点击，网页触摸也通过。为何该系统窗口在冷启动期间保持全屏可触摸，原因未查明。首批三轮（`.local-cf/lan-test/cold-three`） · 浏览器输入（`.local-cf/lan-test/cold-touch-observed.json`） · 触摸驱动（`.local-cf/lan-test/cold-touch-events.log`） · 窗口状态（`.local-cf/lan-test/cold-shade.log`） · 恢复后应用输入（`.local-cf/lan-test/cold-android-wake.log`） · 网页复验（`.local-cf/lan-test/after-android-wake-02.json`）

冷启动回归现在检查测试页的黄色帧计数、黑色背景和网关输入就绪状态，再发送真实指针事件，并保存网关对触摸与空格的应答、Android 应用输入日志及视频变色结果。准备脚本仅在专用测试来宾上运行，检查通知面板是否拦截触摸。常规网关登录和用户会话不会自动改变 Android 当前活动。[测试页准备](tests/lima_frame.sh) · [浏览器用例](tests/shared_lan.cjs)

修正测试页准备和首帧识别后三轮全部完成。外层 Lima 就绪均为 8 秒，Android 与服务随后分别用时 33、42、37 秒。从发起启动到回环网关可用为 41、50、46 秒。浏览器从领取到实际测试页首帧分别为 416、577、500 ms，从领取到首次触摸变色为 524、744、632 ms。三轮均验证空格恢复初始颜色和释放控制权。第一及第三轮准备测试页时检测并处理了通知面板遮挡；该准备时间位于网关就绪与浏览器申请之间。三轮服务、测试页及浏览器证据（`.local-cf/lan-test/cold-verified`）

## Mac 编码器释放与缓冲队列

在同一专用设备上执行短时分辨率对照。每个阶段先预热 5 秒，采集 3 秒 Android atrace，然后用 15 秒测量 scrcpy 输出。此短测用于核对过程与方向；发布门槛仍按前述 120 秒稳态实验评估。可在多窗口基准命令末尾加 `--trace-resources --size 720x1280 --warmup 5 --seconds 15`，再用 `python3 -B tests/mac_trace_report.py 报告目录` 汇总逐进程计数器。

在 720 × 1280 三个应用同时滚动时，Android 为三个 scrcpy 服务进程分别登记了 c2.android.avc.encoder；最小化后这三个进程仍持有编码资源。三个应用各自的 BLAST QueuedBuffer 计数在 1–3 之间，各自对应的编码输入 GraphicBufferSource 计数在 0–1 之间。上述范围只覆盖 3 秒跟踪中记录到的计数器变化；无法由此换算每帧的等待时间。关闭窗口后，三个虚拟显示器、三个服务进程及其活动视频编码资源均已消失。合成和编码内部缓冲的独占字节数未单独测得。资源与窗口回归（`.local-cf/lan-test/mac-resource-720x1280/result.json`） · 计数器汇总（`.local-cf/lan-test/mac-resource-720x1280/counters.json`） · [Android BLAST 实现](https://android.googlesource.com/platform/frameworks/native/+/92b2ae9ed29ca0d4fedbe4aac3489e3e495a20c2/libs/gui/BLASTBufferQueue.cpp)

短测中，720 × 1280 三窗的 scrcpy 中位输出为 18/20/18 fps，360 × 640 为 18/16/19 fps；QEMU CPU 的阶段中位数分别为 292%、148%。小尺寸三个 BLAST 计数的范围分别为 1–4、1–3、1–3，三个 GraphicBufferSource 计数均为 0–1，关闭后也没有残留测试显示器或活动编码器。分辨率减半时，每窗像素量变为四分之一；这次较低的 CPU 占用未伴随三个窗口达到 30 fps。实验顺序固定，各尺寸仅一轮短测，不能据此确定持续帧率的瓶颈。两轮日志包含 ScreenCaptureKit 找不到窗口或目标进程断开的通知；可见阶段均有呈现样本，最小化阶段按观察到的零完整帧记录。小尺寸试验（`.local-cf/lan-test/mac-resource-360x640/result.json`） · 计数器（`.local-cf/lan-test/mac-resource-360x640/counters.json`） · 运行日志（`.local-cf/lan-test/mac-resource-trials.log`）

## 2026-11-25 晚间复测

本机回环后端一开始可访问，局域网 HTTPS 入口当时没有监听，首次视频实验在页面导航阶段中止，临时 APK 已卸载。原转发进程退出的原因未查明。将同一转发器交给当前 Mac 登录会话的 launchd 托管后，网页通过首帧、触摸和键盘检查。主动终止转发进程一次后，观察到 PID 改变，随后同一账号再次完成浏览器回归。首次失败（`.local-cf/lan-test/buffer-abba-01/video.json`） · 重启前后 PID（`.local-cf/lan-test/relay-respawn.log`） · 重启后浏览器（`.local-cf/lan-test/relay-respawn-browser.json`）

在同一视频连接上，按“默认、60 ms、60 ms、默认”的顺序改变 Chrome 的 jitterBufferTarget。每段预热 5 秒、测量 20 秒，实测窗口平均抖动缓冲驻留时间分别为 35.9、49.1、49.7、21.2 ms。四段的呈现间隔 P95 分别为 33.3、33.4、33.3、33.4 ms，framesDropped 增量均为零。这组样本中的回调频率为 55.9–58.0 次/秒；此前 30 次/秒且 P95 达到 50 ms 的状态在本次短测中未复现。保留浏览器默认缓冲设置。复跑时给视频负载脚本传入 `--buffer-trial`。四段原始数据（`.local-cf/lan-test/buffer-abba-02/video.json`）

对已有 720 × 1280 的 atrace 按线程配对同步开始与结束标记。单窗时，应用 eglSwapBuffersWithDamageKHR 的 P95 为 5.27 ms；三窗滚动时三个应用分别为 50.27、53.99、18.59 ms。scrcpy 服务侧从 MediaCodec 获取输出缓冲的调用 P95 从单窗 32.36 ms 变为三窗 111.27–126.70 ms。该调用可等待上游产生新帧，结果包括等待及调度时间，不能单独据此计算 AVC 编码耗时。各阶段可能嵌套或并行，不能累加为端到端延迟。复跑命令为 `python3 tests/mac_trace_report.py 报告目录 --stages`。逐进程阶段结果（`.local-cf/lan-test/720-stages.json`）

同一专用 Mac 实例另做了一次 vCPU 对照。保持 720 × 1280、相同 APK、SwiftShader、编码器、窗口观察器以及 5 秒预热和 20 秒采样，先以 4 个 vCPU 启动，再关机后以 8 个 vCPU 启动。来宾报告的在线 CPU 分别为 0–3 和 0–7。三窗滚动时，4 vCPU 的 scrcpy 输出中位数分别为 37、37、37.5 fps，QEMU CPU 中位数为 248%；8 vCPU 为 8、7、8 fps 和 343%。每个配置只跑一遍，实验顺序固定，两次的宿主调度状况可能不同，不能将全部差异归因于 vCPU 数量。当前证据不支持把默认值从 4 改为 8。8 vCPU 只在本次实验通过 QEMU 启动参数临时设置。4 vCPU 数据（`.local-cf/lan-test/cpu-4/result.json`） · 8 vCPU 数据（`.local-cf/lan-test/cpu-8/result.json`） · 实验启动参数（`.local-cf/lan-test/8cpu-experiment/qemu-system-aarch64`）

正式三窗复测可在原多窗口命令末尾加 `--three-only`，沿用 30 秒预热与 120 秒采样。固定视频可用 `bash tests/workloads/run-web.sh --video-only` 单独跑三轮，再用 `python3 tests/performance_gate.py web-video 报告目录` 校验。Mac 三窗门槛现会拒绝 20 秒短测或低分辨率报告。[门槛回归](tests/test_performance_gate.py)

4 vCPU 的 120 秒稳态复测中，三个窗口输出中位数为 11、12、12 fps，未达到原定门槛。按连续的四组 30 个 scrcpy 报告统计，各窗在中间两组的中位数均为 37 fps，首、末两组约为 8.5–9.5 fps。短测能够覆盖高帧率时段，无法代表整轮稳态。相同时段内三个窗口的变化方向一致。宿主热状态查询未报告警告，单次查询不足以归因。稳态逐秒数据（`.local-cf/lan-test/mac-steady-followup/result.json`） · 宿主状态（`.local-cf/lan-test/steady-host-context.txt`）

保持默认缓冲设置后，Web 固定视频的三轮正式复测各预热 30 秒、测量 120 秒。三轮呈现间隔 P95 均为 33.3 ms，P99 均为 33.4 ms，全部满足 40 ms 门槛。浏览器收到 7200–7202 个解码帧，回调频率分别为 56.4、55.9、57.6 次/秒，framesDropped 增量均为零。媒体使用 VP8 和同机 TCP 8791。此前约 30 次/秒且 P95 为 50 ms 的记录仍有效；本轮通过发生在约 60 个解码帧/秒的状态，帧率差异的原因未查明。卸载负载包及恢复测试页后，普通账号再次通过实际触摸、键盘和释放检查。稳态视频（`.local-cf/lan-test/web-video-steady-followup/video.json`） · 入口复验（`.local-cf/lan-test/steady-final-browser.json`）

相同 4 vCPU、像素数、APK 和测量时长下，关闭三个 ScreenCaptureKit 观察器后，scrcpy 输出为 9/8/9 fps，QEMU CPU 中位数 309%；启用观察器的一轮为 11/12/12 fps、289%。两轮顺序固定、分别启动设备。去掉观察器后仍复现低帧率，现有证据不足以把它作为主要原因。无宿主捕获的稳态记录（`.local-cf/lan-test/mac-steady-no-observer/result.json`）

保持观察器关闭，在新窗口传入 `--max-fps 35`。同一稳态流程的三个窗口输出均为 10 fps，QEMU CPU 中位数为 297%。设置仅约束捕获上限，无法保证输出达到设定值。三组正式 Mac 对照均未达到每窗 30 fps，因此不把限帧设为默认，也没有足够的分段证据据此选择重写 GPU 后端或跨进程共享纹理路径。35 fps 上限的实测（`.local-cf/lan-test/mac-steady-cap35/result.json`）

## 2026-11-26 Mac 三窗的渲染、编码和等待

本次把稳定 30 fps 定义为三个 720 × 1280 窗口同时滚动，预热 30 秒后，每个窗口在随后 120 秒的每个一秒区间内均有至少 30 次画面变化。测试包、滚动速度和显示器像素数沿用既有基线。除 scrcpy 的逐秒计数外，ScreenCaptureKit 按窗口 PID 和标题匹配，按呈现时间戳分桶，对 72 × 128 采样图中央区域的像素逐帧比较。重复的画面不计数。该测量覆盖 WindowServer 捕获到的内容，显示面板的扫描输出尚未测量。正式验收与大流量 atrace 分轮执行。[采样程序](tests/mac_window_load.py) · [像素比较](tests/mac_window_color.swift) · [验收程序](tests/performance_gate.py)

下表使用同一 Android 跟踪区间的调度事件和 Codec2 完成回调。CPU 时间为进程全部线程在来宾 vCPU 上的运行时间之和，除以三路完成回调数；SurfaceFlinger 还服务主显示器。线程可运行等待指线程已经可以执行、尚未得到 CPU 的时间。跨线程累计值可能超过单帧墙钟时间。列内保留独立试验，快速和低速区间来自不同轮次。

| 实验设置 | 有效跟踪 | 三路完成回调数 | 三个应用 CPU ms/回调 | SurfaceFlinger CPU ms/回调 | media.swcodec CPU ms/回调 | 编码进程新建任务 | 编码进程切出次数 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Cocoa、H.264，较快区间 | 2.47 s | 246 | 3.93 | 8.77 | 6.80 | 756 | 608244 |
| Cocoa、VP8，较快区间 | 3.00 s | 339 | 3.76 | 8.43 | 3.77 | 0 | 3617 |
| Cocoa、VP8，低帧率区间 | 3.00 s | 136 | 15.71 | 37.74 | 19.60 | 0 | 2711 |

在 VP8 低帧率区间，三个应用 RenderThread 的 DrawFrames 墙钟 P95 为 85–98 ms，线程自身运行的 P95 为 4.1–4.8 ms，可运行等待为 20–58 ms，阻塞为 69–84 ms。各列独立取分位数，不可相加。渲染辅助线程的工作计入进程 CPU。三个 scrcpy 服务端的 dequeueOutputBuffer 墙钟 P95 为 110–132 ms，其中阻塞 P95 为 110–132 ms。编码本身的 CPU 成本须查 media.swcodec。切换编码器减轻了来宾编码进程调度负担；VP8 的 Mac 客户端日志显示回退到软件解码。快速和低速区间都存在合成开销，单独改变编码格式仍复现持续掉帧。H.264 调度（`.local-cf/lan-test/mac-sched-original/scheduling.json`） · VP8 调度（`.local-cf/lan-test/mac-sched-vp8/scheduling.json`） · 低帧率调度（`.local-cf/lan-test/mac-vp8-stability-01/scheduling.json`） · [调度分析程序](tests/mac_sched_report.py)

宿主采样中，四个繁忙 vCPU 对应的 QEMU 执行栈多位于 hv_vcpu_run。低速样本的四个繁忙辅助线程优先级为 4T。另一次 Cocoa 对照中，采样开始的 4T 对应约 10–12 fps，恢复到 31T 后多次观测到约 37 fps。这一轮的三个窗口最低实际画面变化为 5、5、7 fps。该实验传入的 QoS 环境变量值为 `1`，实验补丁检查的是 `user-initiated`，因此这份记录仅作为原调度策略的对照。Cocoa 用户活动实验使用 NSActivityUserInitiatedAllowingIdleSystemSleep，并以独立窗口的共享文件锁管理活动生命周期，日志记录了打开和最后关闭时的状态转换。在 H.264 对照中，活动期间仍出现 20T 和持续低帧率。当前未取得宿主每个 vCPU 的实际频率和核心驻留时间，无法由线程优先级单独确定 macOS 内部调度原因。宿主采样（`.local-cf/lan-test/mac-vp8-stability-01/qemu-sample.txt`） · 宿主优先级对照（`.local-cf/lan-test/mac-cocoa-qos-avc-01/result.json`） · Cocoa 用户活动对照（`.local-cf/lan-test/mac-activity-avc-visible-01/result.json`） · [Apple 对该活动选项的说明](https://developer.apple.com/documentation/foundation/processinfo/activityoptions/userinitiatedallowingidlesystemsleep)

无 QEMU 主窗口时还观察到另一类掉帧。一次 VP8 试验中，三个窗口均已收到图像。第一个窗口有一秒只呈现 1 帧，scrcpy 在同一条日志中报告跳过 35 帧。第二个窗口的相邻两条日志分别为 20 帧并跳过 15 帧、16 帧并跳过 23 帧；第三个窗口整轮最低 35 fps。前两个窗口的像素观测也出现下降。这次停顿发生在 Mac 客户端呈现阶段。此前两个使用默认 ADB reverse 的第三窗在建连阶段退出，均未开始正式采样，具体断开原因未查明。改用 scrcpy 的 ADB forward 后三窗建连成功。逐秒报告（`.local-cf/lan-test/mac-appwindows-forward-01/result.json`） · 窗口日志（`.local-cf/lan-test/mac-appwindows-forward-01/dev.cuttlefish.cfctl.fixture.log`） · 建连失败记录（`.local-cf/lan-test/mac-appwindows-verified-01/guest-startup.txt`）

复跑时使用本节前面编译的三个测试 APK 和窗口观察器，从已关机的专用 Mac 直启实例开始。每次设置新的输出目录。需要分析来宾线程时，另开一轮加 `--sched-trace`，用 `tests/mac_sched_report.py 输出目录` 汇总调度事件。

```sh
python3 -B cfctl.py --device perf-baseline device start --app-windows
caffeinate -di python3 -B tests/mac_window_load.py --device perf-baseline \
  --apks "$NEW_FIXTURE_DIR" --action-tool "$ACTION_TOOL" --observer "$OBSERVER" \
  --three-only --distinct --host-threads --out "$NEW_MAC_REPORT"
python3 -B tests/performance_gate.py mac-visible "$NEW_MAC_REPORT"
python3 -B cfctl.py --device perf-baseline device stop
```

### 独立窗口模式的正式结果

本机使用原版已安装的 QEMU、4 个 vCPU、SwiftShader 和同一组 APK。独立窗口模式使用后台 QEMU、VP8 和本机 ADB forward。三个 scrcpy 窗口分别放在主显示器左、中、右，测试期间同时可见，Android 继续按每窗 720 × 1280 渲染。第一次测量的三个 Mac 窗口边界均为 544 × 1000 点，左边界分别为 0、601、1202 点。三轮均重新创建三个显示器和客户端，预热 30 秒后连续测量 120 秒，最后验证三个显示器均已释放。宿主窗口边界（`.local-cf/lan-test/mac-spread-vp8-01/bounds.json`）

| 轮次 | 窗口一最低实际 fps | 窗口二最低实际 fps | 窗口三最低实际 fps | 三窗平均实际 fps 范围 | 实际帧间隔 P95 范围 | QEMU CPU 中位数 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 第 1 轮（`.local-cf/lan-test/mac-spread-vp8-01/result.json`） | 36 | 37 | 36 | 37.50 | 35.5–36.1 ms | 204.8% |
| 第 2 轮（`.local-cf/lan-test/mac-spread-vp8-02/result.json`） | 37 | 37 | 37 | 37.50 | 35.8–36.1 ms | 203.9% |
| 第 3 轮（`.local-cf/lan-test/mac-spread-vp8-03/result.json`） | 36 | 37 | 37 | 37.49–37.50 | 36.0–36.6 ms | 203.9% |

三轮共 1080 个“单窗口一秒”样本，全部达到 30 帧。第三轮单次最长呈现间隔为 50.6 ms。该结论覆盖可见窗口的固定列表滚动。在重叠状态下观测到的呈现停顿、不同桌面尺寸和任意应用负载需要分别衡量。同一组对照中，H.264 的 QEMU 无主窗口配置最低输出为 20、5、21 fps；仅将 QEMU 改为无主窗口也不足以保证达标。H.264 对照（`.local-cf/lan-test/mac-headless-avc-01/result.json`）

冷启动复验通过常规 `device start --app-windows` 和三次 `window open` 进入。命令未指定编码或初始位置。三个客户端均选用 c2.android.vp8.encoder，窗口左边界仍为 0、601、1202 点。其逐秒最低实际帧率为 35、34、36 fps，三窗帧间隔 P95 为 35.9–36.1 ms，单次最长观测间隔为 98.0 ms。四轮有像素观测的实测共 1440 个单窗一秒样本，均达到 30 帧。该门槛允许秒内的帧间隔波动。冷启动采样（`.local-cf/lan-test/mac-app-windows-cold-default/result.json`） · 逐窗验收（`.local-cf/lan-test/mac-app-windows-cold-default/gate.json`） · 实际位置（`.local-cf/lan-test/mac-app-windows-cold-default/bounds.json`）

同次启动继续验证了两个应用的点击、空格、滚动输入目标、最小化、恢复、两种尺寸调整、应用重启和关闭后另一个窗口继续交互。Android 记录两个显示器均已释放。输入与释放结果（`.local-cf/lan-test/mac-app-windows-input-release/result.json`）

最后一次正常关机后重新以 `--app-windows` 启动，关闭 ScreenCaptureKit 和调度跟踪，保留每窗 scrcpy 帧率输出。三窗各收到 120 条逐秒报告，三个窗口的最低值均为 37 fps。测试结束后，三个 Android 次显示器均已释放，专用 QEMU 已关机，测试端口已释放。这一轮只验证客户端输出。无采集器验收（`.local-cf/lan-test/mac-app-windows-no-capture/gate.json`） · 运行详情（`.local-cf/lan-test/mac-app-windows-no-capture/result.json`） · 关机状态（`.local-cf/lan-test/mac-app-windows-no-capture/stopped.json`）

离线回归命令为 `python3 -B -m unittest discover -s tests -p 'test_*.py'`。共 65 项，51 项通过，14 项因条件未启用而跳过。另行执行了上述 Mac 实机窗口和输入回归。离线回归日志（`.local-cf/lan-test/mac-three-unit.log`）

## 2026-12-11 多实例隔离、集群故障切换、IdP 实时撤权与共享纹理原型对照

所有实验在 Apple M5 Pro（`Mac17,9`、macOS 27.2）上执行。前两项在扩容至 54 GiB 稀疏 Btrfs 卷的 Lima `cf-qa`（6 vCPU、10 GiB RAM、Debian 13 ARM64 嵌套 KVM、`shmem_enabled=force`）上运行；图形原型在关闭 Lima 后的空载宿主上运行。

### Linux 双 `crosvm`/KVM 实例隔离与多宿主切换

| 场景 | 关键实测指标 | 原始证据与复跑入口 |
| --- | --- | --- |
| 同节点双 CVD 重启隔离 | `linux-1`（`6520`、CID `16`）启动 `28 s`、正常关机 `2.66 s`、冷重启 `29.91 s`；期间 `linux-2`（`6521`、CID `17`）保持原 `crosvm` PID `2143`、原 `boot_id` 与独立标记零中断 | `.local-cf/lan-test/multi-instance/result.json` · [`tests/lima_multi_instance.sh`](tests/lima_multi_instance.sh) |
| 多宿主配额放置与失联切换 | 同一 Lima 上两个逻辑宿主的心跳周期 `500 ms`、`heartbeat-ttl=2 s`、`max-per-host=1`；两用户隔离放置后第三用户触发配额拒绝（HTTP `409`）；Bob 先释放备用实例。终止 `host-a` 网关后 `2.01 s` 检出失联，Alice 再次申请时获得 `host-b/linux-2`。跨物理宿主故障和浏览器自动重连待测 | `.local-cf/lan-test/multi-cluster/result.json` · [`tests/lima_cluster.sh`](tests/lima_cluster.sh) |
| OIDC + PKCE 登录与实时撤权 | Chrome（Playwright）经 `cf-idp-proxy` 登录后 `1323 ms` 解码实机 VP8 首帧并就绪输入通道；调用 `/auth/backchannel-revoke` 后 到浏览器清空视频并隐藏设备页耗时 `7 ms`，随后确认旧会话失效、租约释放，队首用户接手并完成 IdP 登出 | `.local-cf/lan-test/idp-proxy/result.json` · [`tests/lima_idp_proxy.sh`](tests/lima_idp_proxy.sh) |
| 第二台物理机（Ubuntu）内网串流 | Ubuntu `x86_64`（`enp131s0` `192.168.50.116`）→ M5 Pro（`192.168.50.112:9443/8791`，ICMP RTT `3.09 ms`）；首帧 `331.0 ms`、输入就绪 `339.6 ms`、12/12 重连、租约内重连 `1310 ms`、`video/VP8` + `audio/opus` 770/1336 Hz 双音检出；3 × 100 次跨机触控变色 P50 `166.8 ms`、P95 `183.8 / 199.7 / 187.7 ms`（输入确认 P95 `6.9–8.5 ms`） | `.local-cf/lan-test/ubuntu-lan/` · [`tests/shared_lan.cjs`](tests/shared_lan.cjs) · [`tests/shared_lan_media_check.cjs`](tests/shared_lan_media_check.cjs) |

### Apple M5 Pro 宿主 Metal 渲染与跨进程 `IOSurface` 共享纹理对照

固定同一 Metal 渲染负载（720 × 1280 BGRA8，每帧 390 顶点的多层变换几何体 + 确定性色彩哨兵），分别在单进程用 Metal 纹理回读和 CGImage 构造模拟 `surfaceless` 回读开销（300 帧），以及在独立生产者/消费者双进程（`PID 87661 → 87662`）测量三种跨进程帧传输到 `CAMetalLayer` 呈现的延迟与 CPU 成本（各 300 帧，含 `720 × 1280 → 640 × 448` 在线缩放及内核回收校验）：

| 路径 | 传输+呈现 P50 | 传输+呈现 P95 | 渲染到呈现 P95 | 生产者 CPU/帧 | 消费者 CPU/帧 | 发送方向应用层字节/帧 | 色彩/同步错误 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Metal 纯 GPU 渲染（单进程基线） | — | — | 0.37 ms（硬件 0.059 ms） | 0.059 ms | — | 0 | 0 |
| Metal + 同步回读模拟 | — | — | 0.51 ms | 0.273 ms | — | 0（进程内 `3.52 MiB` 读取） | 0 |
| **跨进程 `IOSurface` 零拷贝** | **8.00 ms** | **13.82 ms** | **14.17 ms** | **0.220 ms** | **0.447 ms** | **36 B** | **0 / 0** |
| 跨进程 CPU 回读 + 套接字复制 | 8.03 ms | 14.97 ms | 15.48 ms | 1.695 ms | 2.193 ms | 3,686,436 B | 0 / 0 |
| 跨进程 `VideoToolbox` H.264 编解码 | 13.62 ms | 28.34 ms | 28.92 ms | 0.868 ms | 0.637 ms | 296 B | 0 / 0 |

关键结论：
1. **测量范围。** 双进程宿主原型中，IOSurface 与 VideoToolbox H.264 两条路径的 P95 分别为 `13.82 ms` 和 `28.34 ms`，差值为 `14.52 ms`。计时截至消费者完成 GPU 命令和中心像素回读。IOSurface 每帧发送 36 B，确认消息 28 B，双向应用层共 64 B。原型未接入 Android 编码器或 ADB。产品中独立窗口与整屏 Cocoa 的 P95 差值，以及采用共享纹理后的来宾 CPU 变化，仍需端到端对照。
2. **宿主 GPU 暂缓替换默认后端的依据**：QEMU 9.2.3 的 `virtio-gpu-rutabaga.c` 在 `rutabaga_cmd_create_resource_2d` 中未分配 `res->image` 且未接入 `rutabaga` 3D 状态保存，执行 `savevm` 会在 `virtio_gpu_save` 中解引用空指针并丢失 3D 上下文，直接破坏现有 `snapshot live-save/restore`。在三窗滚动已稳定 `≥ 34 fps` 的前提下，保留 SwiftShader 作为默认后端。原始样本位于 `.local-cf/lan-test/gpu-prototype/`，复跑命令见 [`tests/test_shared_texture_proto.py`](tests/test_shared_texture_proto.py)。
