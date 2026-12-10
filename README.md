# cuttlefish-mac

**Run Android 16 (ARM64) apps as separate macOS windows on Apple Silicon — AOSP Cuttlefish images on Meta's QEMU 9.2.3 port with Hypervisor.framework (HVF). No Android Studio required.**

<p align="center">
  <strong>English</strong> · <a href="README.zh-CN.md">简体中文</a> · <a href="https://github.com/zhaoawd/cuttlefish-mac/releases/tag/v0.1.0-mac-preview.3">Source Preview (v0.1.0-mac-preview.3)</a> · <a href="#quick-start">Quick Start</a>
</p>

<p align="center">
  <a href="https://github.com/zhaoawd/cuttlefish-mac/actions/workflows/tests.yml"><img src="https://github.com/zhaoawd/cuttlefish-mac/actions/workflows/tests.yml/badge.svg" alt="Host unit tests"></a>
  <a href="https://github.com/zhaoawd/cuttlefish-mac/releases/tag/v0.1.0-mac-preview.3"><img src="https://img.shields.io/badge/release-v0.1.0--mac--preview.3-blue" alt="Preview Release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="License"></a>
  <img src="https://img.shields.io/badge/platform-macOS%20on%20Apple%20Silicon-black" alt="macOS on Apple Silicon">
</p>

![Settings, Clock and Files from Android 16 running side by side as independent macOS windows](docs/assets/mac-multi-window.png)

> Inspired by Meta's [*Cuttlefish on Mac*](https://engineering.fb.com/2026/11/13/android/cuttlefish-on-mac/) engineering post, and packaged as a personal Mac launcher with a multi-window desktop workflow, a CLI/HTTP automation harness, and an optional LAN shared-device gateway.

---

## Live Demo

![Two Android 16 virtual display windows running simultaneously](docs/assets/demo.gif)

*Left: Android 16 Settings (`Cuttlefish arm64 phone 64-bit only`, CI build `14781626`). Right: Clock running concurrently on a separate virtual display.*

---

## Is it for you?

**cuttlefish-mac fits if you want to:**

- Put individual Android apps in their own resizable macOS windows, next to your other Mac apps (`--app-windows`: one Android virtual display per app, shown through `scrcpy 5.0.1`).
- Avoid installing Android Studio or the SDK emulator package — the stack is a Python CLI, a locally built Meta QEMU 9.2.3, and a public Android CI image.
- Start devices and open apps from a menu bar app (`Cuttlefish.app`).
- Type Chinese, other CJK text, or Emoji through a native macOS input box (`⌃⌥I`).
- Script the device through a local CLI or a Bearer-token HTTP/WebSocket API.

**The Android Studio Emulator is a better fit if you need** Google Play / GMS images, host-GPU-accelerated graphics, or tight IDE integration. cuttlefish-mac uses an AOSP `userdebug` image with SwiftShader software rendering (see [Known Limits](#known-limits--scope)).

---

## Highlights

- **Handles both PCIe layouts Apple Silicon hosts expose**: the boot config lists both the high (`4010000000.pcie`) and the low (`3f000000.pcie`) PCIe ECAM controller. QEMU falls back to the low address when HVF only offers a 36-bit guest physical address (IPA) space, as on Apple M1, so the same assembled image boots on both kinds of host. Verified on Apple M1 and Apple M5 Pro; M2–M4 reports are still wanted.
- **17-second first boot on Apple M1** (one recorded run): direct QEMU/HVF boot with 4 vCPU, 3072 MiB RAM, F2FS userdata, and a compressed QCOW2 base image plus a copy-on-write overlay.
- **Three windows at ≥ 30 fps**: on an Apple M5 Pro (`Mac17,9`), three visible, non-overlapping 720×1280 windows scrolling a fixed list were sampled every second for 4 × 120 s. All 1,440 per-window seconds reached 30 fps; the lowest was 34 fps (VP8, SwiftShader). See [PERFORMANCE.md](PERFORMANCE.md).
- **Desktop lifecycle**:
  - Minimizing a window pauses its guest encoder; restoring or focusing it resumes. Encoders also pause while the screen is locked.
  - Detached windows (`window open --detach`, or windows opened from the menu bar) restart ADB and reconnect in their original display slot after an ADB disconnect.
  - Host sleep tested on Apple M1: after 147 s of `Deep Idle`, the QEMU, window, and menu bar processes kept their PIDs, Android's `boot_id` was unchanged, and the window resumed with 0 reconnects.
- **`⌃⌥I` paste helper**: a global hotkey opens a native macOS input box and sends the text to the focused Android window. When macOS Accessibility permission is granted for auto-paste, your clipboard is snapshotted and restored afterwards (including rich text, images, and file references); without that permission, the text stays on the clipboard and a dialog prompts you to press `⌘V` manually.

---

## Quick Start

### Prerequisites

- macOS on **Apple Silicon** (tested on M1 and M5 Pro)
- **Homebrew**, **Xcode Command Line Tools** (`xcode-select --install`), and **Python ≥ 3.12** (`brew install python`)
- Allow **16 GiB** free on the image destination volume and, if QEMU needs to be built, on the build volume. Downloading the pinned image requires **1 GiB** free on the cache volume. A verified cached ZIP can be reused.

### 1. Clone and set up

```sh
git clone https://github.com/zhaoawd/cuttlefish-mac.git
cd cuttlefish-mac

# Installs missing adb/scrcpy/lz4 and QEMU build deps, builds Meta QEMU 9.2.3,
# shallow-clones AOSP avb/mkbootimg (<1 MiB), downloads and verifies Android 16 CI build 14781626,
# assembles the `my-phone` instance, and installs ~/Applications/Cuttlefish.app
python3 -B cfctl.py setup --install-deps --build-qemu --download-image --name my-phone --install-app --strict
```

> **What to expect:**
> - **Apple M1 (16 GiB RAM, macOS 27.0, Python 3.14.4):** about **1 GiB** of downloads (mostly the 997.8 MiB Android image ZIP) and about **8 minutes** in total (~3 minutes configuring and compiling QEMU), recorded by running the same steps one at a time on a fresh clone before they were combined into `setup`.
> - **Apple M5 Pro (macOS 27.2, Python 3.14.5):** the combined one-command `setup` above ran end-to-end in **3 minutes 21 seconds** (with Homebrew formulae already present; QEMU fetch/configure/build took 69 s, image download 85 s, assembly + verify 42 s), peaking at **13.8 GiB** temporary disk use and settling at **2.7 GiB**.
>
> **Re-running:** the downloaded image and the built QEMU are verified and reused. `--name` will not overwrite an existing instance, so on a later run pick a new name, or omit `--download-image --name …` to only check or repair dependencies.

### 2. Launch from the menu bar or the CLI

- **Menu bar app**: open `~/Applications/Cuttlefish.app` from Finder or Spotlight → click the **Cuttlefish** menu bar item → **启动 Android（仅离线独立窗口）** (start, app windows, offline) or **启动 Android（独立窗口 + 外网）** (with outbound network) → when the device is ready, choose **Settings** under **打开应用** (Open App) or install your own `.apk` files via **安装 APK…**.
  *The menu is currently Chinese-only. If you use Thaw / Ice / Bartender, expand the hidden menu bar section on first launch.*
- **CLI**:

```sh
python3 -B cfctl.py --device my-phone device start --app-windows   # add --network for outbound internet
python3 -B cfctl.py --device my-phone window open --detach com.android.settings
python3 -B cfctl.py --device my-phone window open --detach com.android.deskclock
python3 -B cfctl.py --device my-phone window status
python3 -B cfctl.py --device my-phone window close com.android.settings
python3 -B cfctl.py --device my-phone device stop
```

---

## Essential CLI Reference

| Command | Description |
| --- | --- |
| `cfctl.py setup --check-only` | Inspect the environment and print fixes for missing dependencies |
| `cfctl.py device list` | List all instances, ports, QEMU and ADB states |
| `cfctl.py --device my-phone device start [--app-windows] [--network]` | Boot an instance (default: one Cocoa window with the full screen; `--app-windows`: headless QEMU + per-app windows) |
| `cfctl.py --device my-phone window list` | List installed packages that have a launchable activity |
| `cfctl.py --device my-phone window open -d [--audio] [--video-codec h264\|vp8] PKG` | Open or focus an independent macOS window for `PKG` |
| `cfctl.py --device my-phone window paste PKG [--text '...']` | Send CJK / Unicode / Emoji text, from a native macOS input box or `--text` (same as `⌃⌥I`) |
| `cfctl.py --device my-phone app install [--launch] app.apk` | Install single or split APKs (`--launch` requires local `aapt2` or `aapt`; plain `app install` does not) |
| `cfctl.py --device my-phone ui tree / click / set-text` | UI Automator inspection and interaction (non-ASCII / Emoji `set-text` requires `text.apk` from `android/text/build.sh` in the guest; `window paste` / `⌃⌥I` does not) |
| `cfctl.py --device my-phone screen capture out.png` | Capture the guest display as PNG |
| `cfctl.py --device my-phone device clone qa-1 --clean` | Create an isolated QCOW2 copy-on-write clone on its own ADB port (clean userdata without apps installed in `my-phone`) |
| `cfctl.py --device qa-1 snapshot live-save / live-restore NAME` | Save / restore full running VM state (RAM + CPU + disks); start a clean QCOW2 clone such as `qa-1` first (`setup` creates a raw `persistent.raw` disk) |
| `cfctl.py --device my-phone doctor` | Check disk space, ADB, serial echo, QMP status, and block devices |
| `cfctl.py api serve --port 8765 [--ws-port 8766]` | Serve the local Bearer-authenticated HTTP/WebSocket automation API |

Add `--json` right after `cfctl.py` (before the command group) for machine-readable JSON output.

---

## Also Included: LAN Shared Android Gateway (Linux ARM64 / KVM)

Besides the personal Mac edition, this repository includes a Go WebRTC gateway ([shared/README.md](shared/README.md)) that lets a team share one persistent ARM64 KVM Cuttlefish device in the browser over HTTPS/WSS, with exclusive control leases, a waiting queue, session revocation, APK upload, and cold backup/restore.

---

## Known Limits & Scope

- **AOSP `userdebug` image, no Google Play / GMS**: the default image is Android CI build `14781626` (`aosp_cf_arm64_only_phone-userdebug`).
- **Software rendering (SwiftShader in the guest)**: fine for everyday apps, UI development, and automated testing; the scrolling benchmarks above do not carry over to heavy 3D games.
- **Direct-boot peripherals**: networking is loopback ADB only by default (`--network` adds SLIRP NAT/DNS). The telephony modem and Thread have no host backend in the direct-boot path, and camera and Bluetooth are not verified there; those are covered only by the full `launch_cvd` regression (see [docs/advanced.md](docs/advanced.md)).
- **One-time QEMU build**: setup compiles Meta QEMU 9.2.3 locally (~3 min on M1).
- **Hardware coverage**: first-install, boot, and sleep/wake are verified on Apple M1; windows and performance on Apple M5 Pro. If you try it on **M2 / M3 / M4**, please share your chip, macOS version, first-boot result, and step timings via the [First-Time Setup Report](https://github.com/zhaoawd/cuttlefish-mac/issues/new?template=setup_report.yml). If boot fails, attach `kernel.log` from the instance directory.

---

## Documentation

- [README.zh-CN.md](README.zh-CN.md) — 简体中文说明
- [docs/apple-silicon-android16-retrospective.zh-CN.md](docs/apple-silicon-android16-retrospective.zh-CN.md) — Retrospective (Chinese): the Apple M1 PCIe boot failure, first-install timings, sleep/wake, and multi-window measurements
- [docs/advanced.md](docs/advanced.md) — Deep dive: manual QEMU build, Recovery/Fastboot, Darwin `launch_cvd`, 274-repo AOSP sparse build, Linux ARM64/KVM hugepages, cross-host parity & hardware acceptance
- [PERFORMANCE.md](PERFORMANCE.md) — Benchmarks: input latency (P50/P95), 3-window per-second FPS, WebRTC latency, CPU/RSS profiles
- [shared/README.md](shared/README.md) — Go WebRTC LAN shared-device gateway setup & operations
- [TODO.md](TODO.md) & [TASKS.md](TASKS.md) — Roadmap, milestones, and verification logs
- [CONTRIBUTING.md](CONTRIBUTING.md) — Running unit tests (`python3 -B -m unittest discover -s tests -v`), hardware tests, and PR guidelines

## License

[MIT](LICENSE)
