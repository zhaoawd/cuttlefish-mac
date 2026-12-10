# cuttlefish-mac

**在 Apple Silicon Mac 上把 Android 16（ARM64）应用分别放进独立的 macOS 窗口——基于 AOSP Cuttlefish 镜像、Meta 移植的 QEMU 9.2.3 与 Hypervisor.framework（HVF），无需安装 Android Studio。**

<p align="center">
  <a href="README.md">English</a> · <strong>简体中文</strong> · <a href="https://github.com/zhaoawd/cuttlefish-mac/releases/tag/v0.1.0-mac-preview.3">源码预览版（v0.1.0-mac-preview.3）</a> · <a href="#快速开始">快速开始</a>
</p>

<p align="center">
  <a href="https://github.com/zhaoawd/cuttlefish-mac/actions/workflows/tests.yml"><img src="https://github.com/zhaoawd/cuttlefish-mac/actions/workflows/tests.yml/badge.svg" alt="Host unit tests"></a>
  <a href="https://github.com/zhaoawd/cuttlefish-mac/releases/tag/v0.1.0-mac-preview.3"><img src="https://img.shields.io/badge/release-v0.1.0--mac--preview.3-blue" alt="Preview Release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="License"></a>
  <img src="https://img.shields.io/badge/platform-macOS%20on%20Apple%20Silicon-black" alt="macOS on Apple Silicon">
</p>

![Android 16 的设置、时钟和文件作为三个独立 macOS 窗口并排运行](docs/assets/mac-multi-window.png)

> 灵感来自 Meta 工程文章 [*Cuttlefish on Mac*](https://engineering.fb.com/2026/11/13/android/cuttlefish-on-mac/)。本项目在此基础上做成 Mac 个人启动器，提供多应用独立窗口、CLI / HTTP 自动化接口，以及可选的团队内网 WebRTC 共享手机网关。

---

## 实机演示

![两个 Android 16 虚拟显示器独立窗口并行交互演示](docs/assets/demo.gif)

*左窗：Android 16 设置（`Cuttlefish arm64 phone 64-bit only`，CI 构建 `14781626`）；右窗：在另一个虚拟显示器上同时运行的时钟。*

---

## 适合谁用

**适合以下需求：**

- 把单个 Android 应用放进可缩放的独立 macOS 窗口，和其他 Mac 应用并排使用（`--app-windows`：每个应用一个 Android 虚拟显示器，由 `scrcpy 5.0.1` 显示）。
- 不想安装 Android Studio 或 SDK 模拟器组件：整套工具由 Python CLI、本机编译的 Meta QEMU 9.2.3 和公开的 Android CI 镜像组成。
- 从菜单栏应用（`Cuttlefish.app`）启动设备、打开应用。
- 通过 macOS 原生输入框向 Android 发送中文或 Emoji（`⌃⌥I`）。
- 用本机 CLI 或带 Bearer Token 认证的 HTTP / WebSocket API 做自动化。

**以下情况更适合 Android Studio 自带的模拟器：** 需要 Google Play / GMS 镜像、宿主 GPU 加速图形，或与 IDE 深度集成。本项目使用 AOSP `userdebug` 镜像和 SwiftShader 软件渲染（见[当前边界与已知限制](#当前边界与已知限制)）。

---

## 亮点特性

- **兼容 Apple Silicon 的两种 PCIe 布局**：启动配置同时声明高位（`4010000000.pcie`）与低位（`3f000000.pcie`）PCIe ECAM 控制器。当 HVF 只提供 36 位来宾物理地址（IPA）空间时（如 Apple M1），QEMU 会改用低位地址；同时声明两者后，同一份组装好的镜像在两类宿主上都能启动。已在 Apple M1 与 Apple M5 Pro 上验证，M2–M4 仍待实测反馈。
- **Apple M1 首次开机 17 秒**（单次记录）：QEMU/HVF 直启，4 vCPU、3072 MiB 内存、F2FS userdata、压缩 QCOW2 基础镜像 + 写时复制覆盖层。
- **三窗同时滚动均 ≥ 30 fps**：在 Apple M5 Pro（`Mac17,9`）上，三个同时可见、互不重叠的 720×1280 窗口滚动固定列表，按秒统计 4 轮 × 120 秒。全部 1,440 个“单窗一秒”样本都达到 30 fps，最低 34 fps（VP8、SwiftShader）。详见 [PERFORMANCE.md](PERFORMANCE.md)。
- **桌面生命周期管理**：
  - 窗口最小化后挂起对应的来宾编码进程，恢复或聚焦时自动唤醒；锁屏期间同样挂起。
  - 后台窗口（`window open --detach` 或从菜单栏打开的窗口）在 ADB 断开后会自动重启 ADB，并在原显示槽位重连。
  - 已在 Apple M1 上测试整机睡眠：`Deep Idle` 147 秒后唤醒，QEMU、独立窗口与菜单栏三个进程 PID 不变，Android `boot_id` 不变，窗口恢复且重连次数为 0。
- **`⌃⌥I` 快捷粘贴**：全局快捷键弹出 macOS 原生输入框，把文字发送到当前聚焦的 Android 窗口；已授予 macOS 辅助功能权限时会自动粘贴并按 `NSPasteboardItem` 快照还原原剪贴板（包括富文本、图片和文件引用），未授权时则会保留文本在剪贴板中并弹窗提示手动按 `⌘V`。

---

## 快速开始

### 环境前提

- **Apple Silicon Mac**（已在 M1 与 M5 Pro 上测试）
- 已安装 **Homebrew**、**Xcode Command Line Tools**（`xcode-select --install`）与 **Python ≥ 3.12**（`brew install python`）
- 镜像目标卷需有 **16 GiB** 可用空间。需要构建 QEMU 时，构建卷也需有 **16 GiB** 可用空间。下载指定版本的镜像时，缓存卷需有 **1 GiB** 可用空间；已有 ZIP 通过校验后可直接复用。

### 1. 克隆仓库并完成首装

```sh
git clone https://github.com/zhaoawd/cuttlefish-mac.git
cd cuttlefish-mac

# 补齐 adb/scrcpy/lz4 及 QEMU 构建依赖，编译安装 Meta QEMU 9.2.3，
# 浅克隆 <1 MiB 的 AOSP 组装工具（avb/mkbootimg），下载并校验 Android 16 CI 构建 14781626，
# 组装 my-phone 实例，并安装 ~/Applications/Cuttlefish.app
python3 -B cfctl.py setup --install-deps --build-qemu --download-image --name my-phone --install-app --strict
```

> **预期耗时与空间：**
> - **Apple M1（16 GiB 内存、macOS 27.0、Python 3.14.4）**：下载约 **1 GiB**（主要是 997.8 MiB 的 Android 镜像 ZIP），总计约 **8 分钟**（其中 QEMU 配置与编译约 3 分钟）；这组数据来自在全新克隆上逐步执行相同步骤的记录，当时尚未合并进 `setup`。
> - **Apple M5 Pro（macOS 27.2、Python 3.14.5）**：上述合并版单命令完整执行耗时 **3 分 21 秒**（Homebrew 依赖已就绪；QEMU 拉取/配置/编译 69 秒、镜像下载 85 秒、组装校验 42 秒），组装峰值占用 **13.8 GiB**，完成后稳态 **2.7 GiB**。
>
> **重复执行**：已下载的镜像和已编译的 QEMU 会校验后复用。`--name` 不会覆盖已有实例，再次执行时请换一个实例名；只想检查或修复依赖时，去掉 `--download-image --name …` 即可。

### 2. 启动与日常使用

- **菜单栏应用**：在 Finder / Spotlight 打开 `~/Applications/Cuttlefish.app` → 点击菜单栏中的 **Cuttlefish** → 选择「启动 Android（仅离线独立窗口）」，需要联网时选「启动 Android（独立窗口 + 外网）」→ 设备就绪后，在「打开应用」中选择设置，或通过「安装 APK…」直接选择本地 `.apk` 安装。
  *如果使用 Thaw / Ice / Bartender 等菜单栏管理工具，首次启动时需展开隐藏区。*
- **命令行**：

```sh
python3 -B cfctl.py --device my-phone device start --app-windows   # 需要来宾联网时追加 --network
python3 -B cfctl.py --device my-phone window open --detach com.android.settings
python3 -B cfctl.py --device my-phone window open --detach com.android.deskclock
python3 -B cfctl.py --device my-phone window status
python3 -B cfctl.py --device my-phone window close com.android.settings
python3 -B cfctl.py --device my-phone device stop
```

---

## 常用 CLI 速查

| 命令 | 用途 |
| --- | --- |
| `cfctl.py setup --check-only` | 仅检查环境，并给出缺失依赖的修复建议 |
| `cfctl.py device list` | 列出所有实例、端口、QEMU 与 ADB 状态 |
| `cfctl.py --device my-phone device start [--app-windows] [--network]` | 启动实例（默认用一个 Cocoa 窗口显示整屏；`--app-windows` 为后台 QEMU + 独立应用窗口） |
| `cfctl.py --device my-phone window list` | 列出有可启动 Activity 的已安装应用包名 |
| `cfctl.py --device my-phone window open -d [--audio] [--video-codec h264\|vp8] 包名` | 为指定应用打开或聚焦独立窗口 |
| `cfctl.py --device my-phone window paste 包名 [--text '...']` | 弹出原生输入框或用 `--text` 直接发送中文 / Emoji（与 `⌃⌥I` 相同） |
| `cfctl.py --device my-phone app install [--launch] app.apk` | 安装单个或拆分 APK（普通安装无需额外工具；`--launch` 需要本机 `aapt2` 或 `aapt`） |
| `cfctl.py --device my-phone ui tree / click / set-text` | UI Automator 控件树查询、点击与文本写入（`set-text` 写入中文 / Emoji 需在来宾安装 `android/text/build.sh` 生成的 `text.apk`；`window paste` / `⌃⌥I` 无需此项） |
| `cfctl.py --device my-phone screen capture out.png` | 截取来宾屏幕 PNG |
| `cfctl.py --device my-phone device clone qa-1 --clean` | 创建使用独立 ADB 端口的干净 QCOW2 写时复制克隆实例（不含源实例已安装的应用和数据） |
| `cfctl.py --device qa-1 snapshot live-save / live-restore 名称` | 保存 / 恢复运行中的整机状态（内存 + CPU + 磁盘）；需先启动 `device clone --clean` 创建的 QCOW2 实例（`setup` 默认使用 `persistent.raw`） |
| `cfctl.py --device my-phone doctor` | 检查磁盘空间、ADB、串口回显、QMP 运行状态与块设备 |
| `cfctl.py api serve --port 8765 [--ws-port 8766]` | 启动带 Bearer Token 认证的本机 HTTP / WebSocket 自动化接口 |

在 `cfctl.py` 之后、命令组之前加 `--json`，即可输出结构化 JSON。

---

## 附带能力：内网共享手机网关（Linux ARM64 / KVM）

除 Mac 个人版外，仓库还包含基于 Go 的内网 WebRTC 共享网关（[shared/README.md](shared/README.md)）。团队成员可以在浏览器中通过 HTTPS / WSS 排队领取同一台持久 ARM64 KVM Cuttlefish 设备的独占控制权，支持会话撤销与交接、APK 上传、管理员任务和关机冷备份恢复。

---

## 当前边界与已知限制

- **AOSP `userdebug` 镜像，无 Google Play / GMS**：默认使用 Android CI 构建 `14781626`（`aosp_cf_arm64_only_phone-userdebug`）。
- **来宾软件渲染（SwiftShader）**：适合日常应用、界面调试和自动化 UI 测试；上面的列表滚动数据不能外推到重度 3D 游戏。
- **直启路径的外设范围**：默认只有本机回环 ADB 端口转发（加 `--network` 启用 SLIRP NAT/DNS）。电话调制解调器和 Thread 在直启路径中没有宿主后端，相机与蓝牙在直启路径中未验收；这几项仅在完整 `launch_cvd` 路径的回归中覆盖（见 [docs/advanced.md](docs/advanced.md)）。
- **首次需本机编译 QEMU**：Meta QEMU 9.2.3 在 M1 上配置加编译约 3 分钟。
- **硬件覆盖**：首装、启动和整机睡眠恢复已在 Apple M1 上验证；独立窗口与性能数据来自 Apple M5 Pro。如果你在 **M2 / M3 / M4** 上试用，欢迎通过[首装实测反馈模板](https://github.com/zhaoawd/cuttlefish-mac/issues/new?template=setup_report.yml)附上芯片型号、macOS 版本、首次启动结果和分步耗时；启动失败时请附上实例目录中的 `kernel.log`。

---

## 进阶文档索引

- [README.md](README.md) — English Documentation
- [docs/apple-silicon-android16-retrospective.zh-CN.md](docs/apple-silicon-android16-retrospective.zh-CN.md) — 复盘：Apple M1 PCIe 启动故障定位、首装分步耗时、整机睡眠恢复与多窗性能实测
- [docs/advanced.md](docs/advanced.md) — 完整进阶文档：手工构建 QEMU、Recovery / Fastboot、Darwin `launch_cvd`、274 仓库 AOSP 稀疏构建、Linux ARM64/KVM 大页调优与跨宿主回归
- [PERFORMANCE.md](PERFORMANCE.md) — 量化性能报告：输入延迟（P50/P95）、三窗逐秒帧率、WebRTC 延迟与 CPU/RSS 采样
- [shared/README.md](shared/README.md) — Go 内网 WebRTC 共享网关部署与运维手册
- [TODO.md](TODO.md) 与 [TASKS.md](TASKS.md) — 产品路线图、验收里程碑与实机实验记录
- [CONTRIBUTING.md](CONTRIBUTING.md) — 离线单测（`python3 -B -m unittest discover -s tests -v`）、硬件回归与 PR 指南

## 许可证

[MIT](LICENSE)
