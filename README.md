# cuttlefish-mac

**Run Android 16 ARM64 apps as separate native-feeling macOS windows on Apple Silicon — powered by Meta Cuttlefish & Hypervisor.framework (HVF), with zero Android Studio dependency.**

<p align="center">
  <strong>English</strong> · <a href="README.zh-CN.md">简体中文</a> · <a href="https://github.com/zhaoawd/cuttlefish-mac/releases/tag/v0.1.0-mac-preview.2">Download Preview (v0.1.0-mac-preview.2)</a> · <a href="#quick-start-one-command">Quick Start</a>
</p>

<p align="center">
  <a href="https://github.com/zhaoawd/cuttlefish-mac/actions/workflows/tests.yml"><img src="https://github.com/zhaoawd/cuttlefish-mac/actions/workflows/tests.yml/badge.svg" alt="Host unit tests"></a>
  <a href="https://github.com/zhaoawd/cuttlefish-mac/releases/tag/v0.1.0-mac-preview.2"><img src="https://img.shields.io/badge/release-v0.1.0--mac--preview.2-blue" alt="Preview Release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="License"></a>
  <img src="https://img.shields.io/badge/platform-Apple%20Silicon%20(M1%E2%80%93M4)-black" alt="Apple Silicon">
</p>

![Three Android 16 apps running side by side as independent macOS windows](docs/assets/mac-multi-window.png)

> Inspired by Meta's [*Cuttlefish on Mac*](https://engineering.fb.com/2026/11/13/android/cuttlefish-on-mac/) engineering post — turned into a batteries-included personal Mac launcher, multi-window desktop workflow, CLI/HTTP automation harness, and optional LAN shared-device gateway.

---

## Live Demo

![Two Android 16 virtual display windows running simultaneously](docs/assets/demo.gif)

*Left: Android 16 Settings (`Cuttlefish arm64 phone 64-bit only`, CI build `14781626`). Right: Clock running concurrently on a separate virtual display.*

---

## Why cuttlefish-mac?

| Capability | `cuttlefish-mac` | Android Studio Emulator |
| --- | --- | --- |
| **Zero Android Studio required** | Yes (Meta QEMU 9.2.3 + HVF + Python CLI) | Requires full SDK / Emulator stack |
| **Separate macOS window per Android app** | Yes (`--app-windows` via virtual displays + `scrcpy 5.0.1`) | Single phone frame only |
| **Menu bar launcher (`Cuttlefish.app`)** | Native AppKit `.app` bundle with start/stop/app picker | External IDE / AVD Manager |
| **Native macOS IME / CJK & Emoji input** | Global shortcut **`⌃⌥I`** with lossless clipboard restore | Limited ADB / emulator IME bridging |
| **Minimize auto-throttling & sleep/wake** | Auto-pauses minimized encoder; verified 147s M1 Deep Idle wake | Always-on unless manually paused |
| **Fast clones, offline & live VM snapshots** | APFS CoW clones + QCOW2 internal live snapshots (`savevm`) | AVD snapshots |
| **Automation & team sharing** | Local CLI + HTTP/WebSocket API + Go WebRTC LAN gateway | ADB only |

---

## Highlights

- **Apple M1–M4 compatible**: Automatically lists both high (`4010000000.pcie`, M2/M3/M4) and low (`3f000000.pcie`, M1 36-bit IPA) PCIe ECAM boot devices so the same assembled image boots out of the box across all Apple Silicon chips.
- **17-second boot on Apple M1**: Direct QEMU/HVF boot (4 vCPU, 3072 MiB RAM, F2FS userdata, compressed QCOW2 backing + CoW overlay).
- **Multi-window performance**: Verified **≥ 35 fps per window** across 3 concurrent 720×1280 scrolling windows in `--app-windows` mode (see [PERFORMANCE.md](PERFORMANCE.md)).
- **Resilient desktop lifecycle**:
  - Automatic pause/resume when windows are minimized or screen is locked.
  - Automatic ADB restart & window slot recovery on disconnects.
  - Verified **147-second hardware Deep Idle sleep & wake** on Apple M1 with zero VM reboot or window drop.
- **Lossless `⌃⌥I` quick paste**: Native macOS input box for Chinese/CJK/Emoji that snapshots and restores rich pasteboard items (text, RTF, PNG/TIFF images, file URLs) automatically.

---

## Quick Start (One Command)

### Prerequisites (Apple Silicon Mac)
- macOS on **Apple Silicon** (M1 / M2 / M3 / M4)
- **Homebrew**, **Xcode Command Line Tools** (`xcode-select --install`), and **Python ≥ 3.12** (`brew install python`)
- At least **10 GiB** free disk space (~4.1 GiB during build; ~2.0 GiB steady state after build cleanup)

### 1. Clone & One-Command Setup

```sh
git clone https://github.com/zhaoawd/cuttlefish-mac.git
cd cuttlefish-mac

# Installs missing adb/scrcpy/lz4 & QEMU build deps, compiles Meta QEMU 9.2.3,
# shallow-clones AOSP avb/mkbootimg (<1 MiB), downloads & verifies Android 16 CI build 14781626,
# assembles `my-phone`, and installs ~/Applications/Cuttlefish.app
python3 -B cfctl.py setup --install-deps --build-qemu --download-image --name my-phone --install-app --strict
```

> **What to expect on first run (measured on Apple M1, 16 GiB RAM, Python 3.14):**
> Total download **~1.05 GiB** (mostly the 997.8 MiB Android 16 CI ZIP) · Total wall time **~8 minutes** (including ~3 min QEMU compilation) · All steps are **idempotent** and reuse cached/built artifacts on re-runs.

### 2. Launch via Menu Bar App or CLI

- **Menu bar app**: Open `~/Applications/Cuttlefish.app` from Finder or Spotlight → click the Cuttlefish icon → **Start Android (App Windows)** → pick **Settings** under **Open App**.
  *(If you use Thaw / Ice / Bartender, expand the hidden menu bar section on first launch.)*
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
| `cfctl.py setup --check-only` | Inspect environment and print missing dependency remediations |
| `cfctl.py device list` | List all instances, ports, QEMU and ADB states |
| `cfctl.py --device my-phone device start [--app-windows] [--network]` | Boot instance (default: Cocoa full screen; `--app-windows`: headless + per-app windows) |
| `cfctl.py --device my-phone window list` | List launchable installed packages |
| `cfctl.py --device my-phone window open -d [--audio] [--video-codec h264\|vp8] PKG` | Open or focus an independent macOS window for `PKG` |
| `cfctl.py --device my-phone window paste PKG [--text '...']` | Send CJK/Unicode/Emoji via native macOS prompt (or `⌃⌥I` hotkey) |
| `cfctl.py --device my-phone app install [--launch] app.apk` | Install single or split APKs |
| `cfctl.py --device my-phone ui tree / click / set-text` | UI Automator inspection and interaction |
| `cfctl.py --device my-phone screen capture out.png` | Capture guest display PNG |
| `cfctl.py --device my-phone device clone qa-1 --clean` | Create an isolated APFS CoW clone on its own ADB port |
| `cfctl.py --device my-phone snapshot live-save / live-restore NAME` | Save/restore full running VM state (RAM + CPU + disks) |
| `cfctl.py --device my-phone doctor` | Check disk space, ADB, serial echo, QMP status, and block devices |
| `cfctl.py api serve --port 8765 [--ws-port 8766]` | Expose local Bearer-authenticated HTTP/WebSocket automation API |

Pass `--json` before any subcommand for machine-readable JSON output.

---

## Also Included: LAN Shared Android Gateway (Linux ARM64 / KVM)

In addition to the personal Mac edition, this repository includes a Go WebRTC shared gateway ([shared/README.md](shared/README.md)) that lets a team share a single persistent ARM64 KVM Cuttlefish device over HTTPS/WSS in the browser with exclusive control leases, waiting queue, session revocation, APK upload, and cold backup/restore.

---

## Known Limits & Scope

- **AOSP `userdebug` image (no Google Play / GMS)**: Default image is Android CI build `14781626` (`aosp_cf_arm64_only_phone-userdebug`).
- **Software rendering (Guest SwiftShader)**: Great for productivity apps, UI development, and automated QA; not intended for heavy 3D gaming.
- **Direct-boot peripherals**: Networking is loopback ADB by default (pass `--network` for SLIRP NAT/DNS). Telephony modem, Thread, camera, and Bluetooth are verified on full `launch_cvd` hosts rather than the minimal direct-boot path.
- **First-time build**: Currently compiles Meta QEMU 9.2.3 locally once (~3 min on M1). Feedback and first-install timings on **M2 / M3 / M4** are very welcome via [First-Time Setup Report](https://github.com/zhaoawd/cuttlefish-mac/issues/new?template=setup_report.yml)!

---

## Documentation

- [README.zh-CN.md](README.zh-CN.md) — 简体中文说明
- [docs/advanced.md](docs/advanced.md) — Full deep-dive: manual QEMU build, Recovery/Fastboot, Darwin `launch_cvd`, 274-repo AOSP sparse build, Linux ARM64/KVM hugepages, cross-host parity & hardware acceptance
- [PERFORMANCE.md](PERFORMANCE.md) — Benchmarks: input latency (P50/P95), 3-window per-second FPS verification, WebRTC latency, CPU/RSS profiles
- [shared/README.md](shared/README.md) — Go WebRTC LAN shared-device gateway setup & operations
- [TODO.md](TODO.md) & [TASKS.md](TASKS.md) — Roadmap, milestones, and verification logs
- [CONTRIBUTING.md](CONTRIBUTING.md) — Running unit tests (`python3 -B -m unittest discover -s tests -v`), hardware tests, and PR guidelines

## License

[MIT](LICENSE)
