# 运行目录解耦、预编译 QEMU 与镜像再分发说明

本文档说明 `feat/dist-and-data-home` 分支引入的三项分发与存储解耦能力。

## 1. 运行数据目录迁出 `.local-cf`

[cf_paths.py](../cf_paths.py) 统一解析所有运行数据（实例磁盘、QEMU 安装目录、下载缓存、`Cuttlefish.app` 构建产物、API 文件目录）的默认位置，按以下优先级生效：

1. 显式环境变量 `CF_DATA_HOME`（最高优先级，且由 `Cuttlefish.app` 的 `config.json` 透传给 Finder 启动进程）；
2. **向后兼容**：如果仓库根目录下已存在 `.local-cf`（包括目录或硬件回归 CI 创建的软链），自动继续使用 `.local-cf`；
3. **新环境默认目录**：
   - macOS：`~/Library/Application Support/CuttlefishMac`
   - Linux：`${XDG_DATA_HOME:-~/.local/share}/cuttlefish-mac`

已有 `.local-cf` 的老用户可通过以下命令安全迁出（会在迁移前检查是否存在运行中实例、残留 `qemu.pid`、软链或目标冲突）：

```sh
python3 -B cfctl.py setup --migrate-data
python3 -B cfctl.py setup --install-app
```

`cfctl.py --json setup --check-only` 的顶层字段新增 `data_home`，可直接查看当前生效的数据根目录。

## 2. 预编译可重定位 Meta QEMU 9.2.3（Apple Silicon）

### 打包（本机或 GitHub Actions）

- **本机打包**：
  ```sh
  python3 -B scripts/package_qemu.py \
    --prefix <data_home>/qemu-install \
    --out dist/cuttlefish-qemu-9.2.3-5bcef396b9e1-darwin-arm64.tar.gz
  ```
  脚本会自动完成：
  1. 递归收集 `qemu-system-aarch64` 与 `qemu-img` 依赖的全部非系统 `.dylib` 至 `lib/`；
  2. 使用 `install_name_tool` 全部改写为 `@loader_path` 相对引用，并经 `otool -L` 强制校验零 `/opt/homebrew` / `/usr/local` 残留；
  3. 剔除非 ARM64 的大型 EDK2/BIOS 固件（压缩后约 27 MiB）；
  4. 为所有 `.dylib` 与二进制重新签名，并在 `qemu-system-aarch64` 上保留 4 项 HVF / JIT / 音视频 entitlements，随后通过 `codesign --verify --strict` 与 `--version` 冒烟校验；
  5. 输出附带源码提交、补丁摘要与 SHA-256 的 `.tar.gz.json` 清单。
- **GitHub Actions 可复现构建**：手动触发 [`.github/workflows/dist-qemu.yml`](../.github/workflows/dist-qemu.yml)，可在 `macos-15` 上构建并打包 QEMU 与 AOSP 组装工具包（可选直接上传到指定 GitHub Release Tag）。

### 消费安装

```sh
# 方式 A：从本地预编译包安装（仅需 1 GiB 磁盘空间，免本机编译）
python3 -B cfctl.py setup \
  --qemu-archive cuttlefish-qemu-9.2.3-5bcef396b9e1-darwin-arm64.tar.gz \
  --qemu-sha256 <SHA256>

# 方式 B：从远端镜像 URL 安装（强制校验 SHA-256）
python3 -B cfctl.py setup \
  --qemu-url https://github.com/zhaoawd/cuttlefish-mac/releases/download/<TAG>/cuttlefish-qemu-9.2.3-5bcef396b9e1-darwin-arm64.tar.gz \
  --qemu-sha256 <SHA256>

# 方式 C：直接使用 manifests/dist.json 指向的公开资产（dist-assets-v1，已实测 2 分 23 秒完成下载安装与组装）
python3 -B cfctl.py setup --install-deps --prebuilt-qemu --download-image --name my-phone --install-app --strict
```

## 3. 镜像与 AOSP 组装工具再分发（`manifests/dist.json`）

- [manifests/dist.json](../manifests/dist.json) 已接入公开资产 Release [`dist-assets-v1`](https://github.com/zhaoawd/cuttlefish-mac/releases/tag/dist-assets-v1)，固定以下校验资产：
  - `cuttlefish-qemu-9.2.3-5bcef396b9e1-darwin-arm64.tar.gz`（32.8 MiB，`min_macos: 15.0`，GitHub Actions `macos-15` 构建）
  - `cuttlefish-aosp-tools-android-16.0.0_r1.tar.gz`（1.8 MiB）
  - `aosp_cf_arm64_only_phone-img-14781626.zip`（997.8 MiB，AOSP `userdebug`，无 GMS；主源 GitHub Releases，备用源 `ci.android.com`）
- 打包 `<1 MiB` 的 AOSP 组装工具包：
  ```sh
  python3 -B scripts/package_aosp_tools.py --out dist/cuttlefish-aosp-tools-android-16.0.0_r1.tar.gz
  ```
- 下载链路支持 **按序多源故障切换 + 跨次断点续传 + 强制 SHA-256 校验**：
  - 可通过 `--image-url <URL>` 或环境变量 `CF_GUEST_IMAGE_URL` 指定优先镜像源（失败时自动回退至 `manifests/dist.json` 中的上游 `ci.android.com`）；
  - 可通过 `CF_AOSP_TOOLS_URL` + `CF_AOSP_TOOLS_SHA256`（或写入 `manifests/dist.json`）优先拉取工具压缩包，不可用时自动回退到 `git clone --depth 1`。
