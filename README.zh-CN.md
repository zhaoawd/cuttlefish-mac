# cuttlefish-mac

**在 Apple Silicon Mac 上用原生体验把 Android 16 ARM64 应用跑成独立桌面窗口——基于 Meta Cuttlefish 与 Hypervisor.framework（HVF），无需安装 Android Studio。**

<p align="center">
  <a href="README.md">English</a> · <strong>简体中文</strong> · <a href="https://github.com/zhaoawd/cuttlefish-mac/releases/tag/v0.1.0-mac-preview.2">下载预览版（v0.1.0-mac-preview.2）</a> · <a href="#快速开始一条命令完成首装">快速开始</a>
</p>

<p align="center">
  <a href="https://github.com/zhaoawd/cuttlefish-mac/actions/workflows/tests.yml"><img src="https://github.com/zhaoawd/cuttlefish-mac/actions/workflows/tests.yml/badge.svg" alt="Host unit tests"></a>
  <a href="https://github.com/zhaoawd/cuttlefish-mac/releases/tag/v0.1.0-mac-preview.2"><img src="https://img.shields.io/badge/release-v0.1.0--mac--preview.2-blue" alt="Preview Release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="License"></a>
  <img src="https://img.shields.io/badge/platform-Apple%20Silicon%20(M1%E2%80%93M4)-black" alt="Apple Silicon">
</p>

![三个 Android 16 应用作为独立 macOS 窗口并排运行](docs/assets/mac-multi-window.png)

> 灵感来自 Meta 工程文章 [*Cuttlefish on Mac*](https://engineering.fb.com/2026/11/13/android/cuttlefish-on-mac/)，在此基础上封装成开箱即用的 Mac 个人桌面启动器、多应用独立窗口工作流、CLI / HTTP 自动化工具链，以及可选的团队内网 WebRTC 共享手机网关。

---

## 实机演示

![两个 Android 16 虚拟显示器独立窗口并行交互演示](docs/assets/demo.gif)

*左窗：Android 16 设置页（`Cuttlefish arm64 phone 64-bit only`，CI 构建 `14781626`）；右窗：独立虚拟显示器中并行运行的时钟应用。*

---

## 核心差异对比

| 能力 | `cuttlefish-mac` | Android Studio Emulator |
| --- | --- | --- |
| **免装 Android Studio** | 是（Meta QEMU 9.2.3 + HVF + Python CLI） | 需安装完整 SDK / Emulator |
| **每个 Android 应用独立 Mac 窗口** | 是（`--app-windows`，虚拟显示器 + `scrcpy 5.0.1`） | 仅单一手机整屏窗口 |
| **原生菜单栏常驻应用（`Cuttlefish.app`）** | 原生 AppKit `.app`，一键启停、打开应用与查看状态 | 需手动开 IDE / AVD Manager |
| **原生中文 / Emoji 输入体验** | 全局快捷键 **`⌃⌥I`** 弹出系统输入法框，自动无损还原原剪贴板 | 依赖模拟器桥接或辅助输入法 |
| **最小化节流与整机休眠恢复** | 窗口最小化自动挂起编码；已在 M1 实测 147s 深睡零断连唤醒 | 需手动暂停 |
| **克隆、离线快照与运行中整机快照** | APFS 写时复制克隆 + QCOW2 内存/磁盘运行中快照 | AVD 快照 |
| **自动化与团队共享** | 本机 CLI + HTTP/WebSocket API + 内网浏览器共享网关 | 仅 ADB |

---

## 亮点特性

- **全系 Apple Silicon（M1–M4）开箱兼容**：`bootconfig` 同时声明高位（`4010000000.pcie`，M2/M3/M4）与低位（`3f000000.pcie`，M1 36-bit IPA）PCIe ECAM，同一份镜像跨芯片直接开机。
- **Apple M1 实测 17 秒开机**：QEMU/HVF 直启 Android 16 ARM64（4 vCPU、3072 MiB 内存、F2FS userdata、压缩 QCOW2 基盘 + CoW 写入层）。
- **三窗并排流畅实测**：`--app-windows` 模式下三个 720×1280 滚动窗口逐秒实测均 **≥ 35 fps**（详见 [PERFORMANCE.md](PERFORMANCE.md)）。
- **面向日常常驻的稳定性设计**：
  - 窗口最小化或锁屏后自动挂起对应来宾编码进程，回到桌面自动唤醒；
  - ADB 意外断开时自动重启服务并在原槽位恢复窗口；
  - 已在 Apple M1 实测 **147 秒真实 `Deep Idle` 整机深睡唤醒**，QEMU、ADB、菜单栏与独立窗口零重启、零断连恢复。
- **无损剪贴板快捷粘贴（`⌃⌥I`）**：粘贴前后按 `NSPasteboardItem` 快照完整保存并还原原剪贴板中的文本、富文本、图片及文件引用。

---

## 快速开始（一条命令完成首装）

### 环境前提（Apple Silicon Mac）
- **Apple Silicon Mac**（M1 / M2 / M3 / M4）
- 已安装 **Homebrew**、**Xcode Command Line Tools**（`xcode-select --install`）与 **Python ≥ 3.12**（`brew install python`）
- 磁盘预留至少 **10 GiB** 可用空间（构建期约占 4.1 GiB，清理构建临时目录后常驻约 2.0 GiB）

### 1. 克隆仓库并一键首装

```sh
git clone https://github.com/zhaoawd/cuttlefish-mac.git
cd cuttlefish-mac

# 一键补齐 adb/scrcpy/lz4 及 QEMU 构建依赖、编译安装 Meta QEMU 9.2.3、
# 浅克隆 <1 MiB 的 AOSP 组装工具、下载校验 Android 16 CI 构建 14781626 镜像、
# 组装 my-phone 实例并安装 ~/Applications/Cuttlefish.app
python3 -B cfctl.py setup --install-deps --build-qemu --download-image --name my-phone --install-app --strict
```

> **Apple M1（16 GiB RAM / Python 3.14）实测参考**：
> 首次总下载约 **1.05 GiB**（其中 Android 16 镜像 ZIP 为 997.8 MiB），总耗时约 **8 分钟**（含 QEMU 编译约 3 分钟）。所有步骤均支持**幂等跳过与缓存复用**，重复执行不会重复下载或编译。

### 2. 启动与日常使用

- **菜单栏应用**：在 Finder / Spotlight 打开 `~/Applications/Cuttlefish.app` → 点击菜单栏 Cuttlefish 图标 → 选择「启动 Android（仅离线独立窗口）」→ 就绪后在「打开应用」中选择设置。
  *（如使用 Thaw / Ice / Bartender 等菜单栏管理工具，首次启动时展开隐藏区即可拖入常显区。）*
- **命令行操作**：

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
| `cfctl.py setup --check-only` | 仅检查环境并给出缺失依赖修复建议 |
| `cfctl.py device list` | 列出所有实例、端口、QEMU 与 ADB 状态 |
| `cfctl.py --device my-phone device start [--app-windows] [--network]` | 启动实例（默认 Cocoa 整屏；`--app-windows` 为独立应用窗口模式） |
| `cfctl.py --device my-phone window list` | 列出所有可启动的已安装应用包名 |
| `cfctl.py --device my-phone window open -d [--audio] [--video-codec h264\|vp8] 包名` | 为指定应用打开或聚焦独立窗口 |
| `cfctl.py --device my-phone window paste 包名 [--text '...']` | 弹出原生输入法框或直接粘贴中文 / Emoji（桌面聚焦时按 `⌃⌥I`） |
| `cfctl.py --device my-phone app install [--launch] app.apk` | 安装单个或拆分 APK |
| `cfctl.py --device my-phone ui tree / click / set-text` | UI Automator 控件树查询、点击与文本写入 |
| `cfctl.py --device my-phone screen capture out.png` | 截取来宾屏幕 PNG |
| `cfctl.py --device my-phone device clone qa-1 --clean` | 创建独立端口的 APFS 写时复制克隆实例 |
| `cfctl.py --device my-phone snapshot live-save / live-restore 名称` | 保存/恢复运行中整机状态（内存 + CPU + 磁盘） |
| `cfctl.py --device my-phone doctor` | 诊断磁盘空间、ADB、串口回显、QMP 运行状态与块设备 |
| `cfctl.py api serve --port 8765 [--ws-port 8766]` | 启动带 Bearer Token 认证的本机 HTTP / WebSocket 自动化接口 |

任意子命令前加 `--json` 即可输出结构化 JSON。

---

## 附带能力：内网共享手机网关（Linux ARM64 / KVM）

除 Mac 个人版外，仓库还包含基于 Go 的内网 WebRTC 共享网关（[shared/README.md](shared/README.md)），支持团队成员在浏览器中排队领取同一台持久 Android 设备的独占控制权，含媒体撤销交接、APK 上传、管理员任务与关机冷备恢复。

---

## 当前边界与已知限制

- **AOSP `userdebug` 镜像（无 Google Play / GMS）**：默认使用 Android CI 构建 `14781626`（`aosp_cf_arm64_only_phone-userdebug`）。
- **来宾软件渲染（SwiftShader）**：适合日常 App、开发调试和自动化 UI 测试，不适合重度 3D 手游。
- **直启外设范围**：默认仅开启本机回环 ADB 端口转发（加 `--network` 启用外网 NAT/DNS）；调制解调器、Thread、相机与蓝牙仅在完整 `launch_cvd` 路径验收过。
- **首次需本机编译一次 QEMU**：M1 实测约 3 分钟；非常欢迎 **M2 / M3 / M4** 用户通过 [首装实测反馈模板](https://github.com/zhaoawd/cuttlefish-mac/issues/new?template=setup_report.yml) 分享首装耗时与兼容性！

---

## 进阶文档索引

- [README.md](README.md) — English Documentation
- [docs/advanced.md](docs/advanced.md) — 完整进阶文档：手工构建 QEMU、Recovery / Fastboot、Darwin `launch_cvd`、274 仓库 AOSP 稀疏构建、Linux ARM64/KVM 大页调优与跨宿主回归
- [PERFORMANCE.md](PERFORMANCE.md) — 量化性能报告：输入延迟（P50/P95）、三窗逐秒帧率验收、WebRTC 延迟与 CPU/RSS 采样
- [shared/README.md](shared/README.md) — Go 内网 WebRTC 共享网关部署与运维手册
- [TODO.md](TODO.md) 与 [TASKS.md](TASKS.md) — 产品路线图、验收里程碑与完整实机实验记录
- [CONTRIBUTING.md](CONTRIBUTING.md) — 离线单测（`python3 -B -m unittest discover -s tests -v`）、硬件回归与 PR 指南

## 许可证

[MIT](LICENSE)
