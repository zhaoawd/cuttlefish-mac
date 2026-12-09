# 在 Apple Silicon Mac 上运行 Android 16：定位一次 M1 上的 Cuttlefish 启动故障

前阵子，我在 Apple Silicon Mac 上折腾 iOS VM。11 月 13 日，Meta 发布了 *Cuttlefish on Mac*，介绍他们如何把 AOSP 的 Android 虚拟设备框架 Cuttlefish 移植到 macOS，包括让 QEMU 通过 Hypervisor.framework 加速虚拟机，以及用 Cocoa 显示来宾画面。我也想在自己的 Mac 上运行 Android 16，尤其想把设置、时钟这样的应用分别放进独立窗口，让它们和其他 macOS 应用并排使用。[Meta 工程文章](https://engineering.fb.com/2026/11/13/android/cuttlefish-on-mac/)

我把这套工具整理成了开源项目 `cuttlefish-mac`。它使用 Meta 的 QEMU 9.2.3 和 Android CI 提供的 ARM64 镜像，可以直接启动 Android 16，无需安装 Android Studio。使用独立窗口模式时，QEMU 在后台运行，每个打开的 Android 应用使用单独的虚拟显示器，再由 scrcpy 显示为可缩放的 macOS 窗口。[项目仓库](https://github.com/zhaoawd/cuttlefish-mac)

![Android 16 的设置、时钟和文件在三个独立的 macOS 窗口中并排运行](assets/mac-multi-window.png)

![Cuttlefish 独立应用窗口演示](assets/demo.gif)

最值得记录的问题出现在跨机首装时。在开发机上已经能并排运行多个应用的配置，换到一台 16 GiB 内存的 Apple M1，Android 连第一次启动都没完成，`qemu.log` 还是空的。

## M1 启动故障：镜像里的 PCIe 地址与虚拟硬件不一致

原来的启动配置只列了一个启动设备：

```text
androidboot.boot_devices=4010000000.pcie
```

这个值告诉 Android 去哪个 PCIe 控制器下查找启动所需的块设备。在这台 M1 上，Hypervisor.framework 支持的来宾物理地址（IPA）宽度为 36 位，对应 64 GiB 地址空间。QEMU `virt` 机器的高位 PCIe ECAM 地址 `0x4010000000` 超出了这个范围，因此使用低位地址 `0x3f000000`，来宾看到的控制器名称也随之变成了 `3f000000.pcie`。

Android 启动配置仍然指向高位控制器。第一阶段 `init` 找不到 `/dev/block/by-name/super`，触发了 `InitFatalReboot`。这个故障发生在 Android 启动早期，宿主侧空的 `qemu.log` 没有给出足够的诊断信息。[M1 故障与修复记录](https://github.com/zhaoawd/cuttlefish-mac/blob/d32cc33/TASKS.md#L5-L13)

修复涉及两条启动路径。普通启动使用的 `phone.bootconfig` 和 recovery 生成的启动配置都改为声明两个设备：

```text
androidboot.boot_devices=4010000000.pcie,3f000000.pcie
```

我也把普通直启的 PL011 串口输出保存到实例目录下的 `kernel.log`。以后再遇到 QEMU 提前退出，可以同时检查宿主日志与来宾早期内核输出。回归测试检查两条路径的设备配置，以及传给 QEMU 的串口参数。[修复提交与回归测试](https://github.com/zhaoawd/cuttlefish-mac/commit/f9c00c4)

修复后，这台 M1 上的 `my-phone` 首次启动用时 **17 秒**（单次记录）。随后，`doctor` 检查通过，Android 设置应用可以在独立窗口打开和关闭，虚拟机也能正常关机。[M1 启动验收](https://github.com/zhaoawd/cuttlefish-mac/blob/d32cc33/TASKS.md#L7-L13)

## M1 实测：从全新克隆到整机睡眠恢复

这台 M1 运行 macOS 27.0、Python 3.14.4，测试前没有全局安装 QEMU、scrcpy、ninja 或 pkgconf。我从全新克隆的仓库开始，分步安装依赖、构建 QEMU、下载镜像并组装实例。各阶段记录如下。[首装记录](https://github.com/zhaoawd/cuttlefish-mac/blob/d32cc33/TASKS.md#L5-L12)

| 步骤 | M1 实测结果 |
|---|---|
| 安装 `scrcpy 5.0.1`，编译窗口助手和菜单栏应用 | 1 分 6 秒 |
| 获取并构建固定提交的 Meta QEMU 9.2.3 | 源码下载 40.41 MiB，配置 41 秒，编译安装 2 分 23 秒 |
| 获取 AOSP 镜像组装工具 | `external/avb` 935 KiB，`mkbootimg` 56 KiB |
| 下载 Android 16 CI 构建 `14781626` | ZIP 为 997.8 MiB，耗时 1 分 35 秒 |
| 组装 `my-phone` 实例并逐字节校验镜像 | 1 分 43 秒，镜像比较通过 |

按这次分步记录，首装约需 **8 分钟**。之后我把这些步骤整合进了 `cfctl.py setup`。在已经安装 Homebrew、Xcode Command Line Tools 和 Python 3.12 或更新版本的 Apple Silicon Mac 上，可以这样准备第一个实例。仓库建议至少预留 10 GiB 磁盘空间。[安装说明](https://github.com/zhaoawd/cuttlefish-mac/blob/main/README.zh-CN.md#快速开始)

```sh
git clone https://github.com/zhaoawd/cuttlefish-mac.git
cd cuttlefish-mac

python3 -B cfctl.py setup \
  --install-deps --build-qemu --download-image \
  --name my-phone --install-app --strict
```

安装完成后，可以从 `Cuttlefish.app` 菜单栏启动实例，也可以从命令行打开第一个独立窗口。有效的镜像缓存和已构建的 QEMU 可以复用；同名实例已存在时，`setup --name my-phone` 会报错。日常使用直接启动已有实例即可。[实例创建逻辑](https://github.com/zhaoawd/cuttlefish-mac/blob/d32cc33/setup_env.py#L629-L639)

```sh
python3 -B cfctl.py --device my-phone device start --app-windows
python3 -B cfctl.py --device my-phone window open --detach com.android.settings
```

在同一台 M1 上，我还做了一次物理宿主睡眠测试。虚拟机、设置窗口和菜单栏应用保持运行，`pmset` 记录到 Mac 进入 `Deep Idle`，**147 秒**后唤醒。唤醒后三个宿主进程的 PID 均未变化，Android 的 `boot_id` 没有变化，事先写入的标记文件也完好。解锁后，设置窗口恢复为 `visible`，编码进程的 `paused` 状态为 `false`，窗口重连计数为 `0`。最后我在原虚拟显示器上验证了焦点、滑动和截屏。[睡眠与唤醒验收记录](https://github.com/zhaoawd/cuttlefish-mac/blob/d32cc33/TASKS.md#L13)

## M5 Pro 实测：三个独立窗口同时滚动

窗口性能测试使用的是另一台机器，**Apple M5 Pro，机型标识 `Mac17,9`**。Android 来宾使用 4 个 vCPU、3072 MiB 内存和 SwiftShader 软件渲染。下面的帧率和延迟属于这组开发机实验，与前面的 M1 首装数据分开统计。[性能测试环境](https://github.com/zhaoawd/cuttlefish-mac/blob/d32cc33/TODO.md#L127-L133)

我想测的是三个窗口同时可见时，每个窗口实际显示了多少帧。测试让三个 Android 虚拟显示器分别以 720×1280 分辨率滚动固定列表，通过 VP8 和本机 ADB forward 传输。三个 macOS 窗口分开放置，用 ScreenCaptureKit 按宿主时钟逐秒统计可见画面的变化。每轮预热 30 秒，随后采样 120 秒。[实验设置与逐轮结果](https://github.com/zhaoawd/cuttlefish-mac/blob/d32cc33/PERFORMANCE.md#L192-L204)

| 轮次 | 窗口一逐秒最低 fps | 窗口二逐秒最低 fps | 窗口三逐秒最低 fps |
|---|---:|---:|---:|
| 第 1 轮，重建三个窗口 | 36 | 37 | 36 |
| 第 2 轮，重建三个窗口 | 37 | 37 | 37 |
| 第 3 轮，重建三个窗口 | 36 | 37 | 37 |
| 第 4 轮，从常规入口冷启动 | 35 | 34 | 36 |

四轮合计 **1,440 个单窗一秒样本**，全部达到 30 fps。冷启动复验中，第二个窗口有一秒降至 **34 fps**。这个结果覆盖三个同时可见、分开放置的固定列表窗口。窗口重叠时曾观察到呈现停顿；在另一组 H.264 对照中，即使同样关闭 QEMU 主窗口，三窗最低输出仍分别降至 20、5、21 fps。因此，复跑时需要把窗口位置、编码格式和负载一起记录下来。[冷启动结果与 H.264 对照](https://github.com/zhaoawd/cuttlefish-mac/blob/d32cc33/PERFORMANCE.md#L194-L208)

### 测输入延迟时，先发现了颜色错误

延迟测试用一个点击后变色的 Android 应用作为观测目标。最初，Android 截图显示蓝色，macOS 的 Cocoa 窗口采样却以红色为主。直启参数补上与 Darwin CVD 一致的 `-display cocoa,use-bgra=on` 后，单轮 100 次变色都能正确读回。[颜色问题与修正结果](https://github.com/zhaoawd/cuttlefish-mac/blob/d32cc33/TODO.md#L129-L133)

随后，我在 Cocoa 整屏和 scrcpy 独立窗口两条路径上各测三轮，每轮 100 次，600 次均成功读回。测试期间，同一台 Mac 上还有一个 Linux 对照实例在启动，宿主负载并不干净。计时从宿主发起 ADB 输入开始，到 ScreenCaptureKit 读到对应窗口变色为止，包含 ADB 进程启动、Android 输入处理、窗口呈现和捕获回调。[输入方法与原始分位数](https://github.com/zhaoawd/cuttlefish-mac/blob/d32cc33/TODO.md#L131-L141)

| 显示路径 | 三轮 P50 范围 | 三轮 P95 范围 |
|---|---:|---:|
| Cocoa 整屏 | 83.93–84.74 ms | 100.66–109.21 ms |
| scrcpy 独立窗口 | 99.86–110.69 ms | 129.32–138.60 ms |

独立窗口在三轮测试中的 P95 都高于整屏路径，逐轮差值为 26.75–37.75 ms。实验没有分别测量编码、缓冲、解码和合成耗时，因此还不能把差值归因于其中某个阶段。[测量范围](https://github.com/zhaoawd/cuttlefish-mac/blob/d32cc33/TODO.md#L133-L141)

## 当前版本适合怎样使用

目前我主要用它打开独立 Android 应用窗口、调试界面和运行自动化。菜单栏可以启动设备、选择应用；聚焦 Android 窗口后，按 `⌃⌥I` 可以通过 macOS 原生输入框发送中文或 Emoji。项目也提供本地 CLI，以及使用 Bearer Token 认证的回环 HTTP/WebSocket API。默认镜像为 AOSP Android 16 `userdebug`，不含 Google Play 或 GMS；当前来宾使用 SwiftShader，前面的列表滚动数据不能外推到重度 3D 游戏。[功能与镜像说明](https://github.com/zhaoawd/cuttlefish-mac/blob/main/README.zh-CN.md) · [进阶用法](https://github.com/zhaoawd/cuttlefish-mac/blob/d32cc33/docs/advanced.md)

这次跨机首装留下的一个具体改进，是让启动配置同时覆盖实际遇到的高、低两种 PCIe 地址，并默认保存早期串口日志。目前，M1 有首装、启动和整机睡眠恢复记录，M5 Pro 有桌面窗口与性能记录。M2、M3、M4 还缺逐机型首装报告。如果你在其中一台机器上试用，欢迎附上芯片型号、macOS 版本、首次启动结果和分步耗时；遇到启动失败时，实例目录中的 `kernel.log` 也能帮助定位问题。[项目仓库](https://github.com/zhaoawd/cuttlefish-mac) · [首装反馈模板](https://github.com/zhaoawd/cuttlefish-mac/issues/new?template=setup_report.yml)
