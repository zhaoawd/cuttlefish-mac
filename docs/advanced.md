# Advanced Guide: Recovery, Darwin launch_cvd, AOSP Host Build & Linux KVM Parity

> Looking for the quick start? See [README.md](../README.md) (English) or [README.zh-CN.md](../README.zh-CN.md) (简体中文).

---

# cuttlefish-mac

**Apple Silicon Mac 开发者源码预览版** · [下载 v0.1.0-mac-preview.3 并查看发布说明](https://github.com/zhaoawd/cuttlefish-mac/releases/tag/v0.1.0-mac-preview.3) · [首次安装并启动 Android 手机](#启动-android-手机)

本机已通过 QEMU 直启和 Darwin `launch_cvd` 两条路径启动 Cuttlefish 的 Android 16 ARM64 phone，并在 Cocoa 窗口中验证设置首页。

## 启动 Android 手机

在仓库根目录使用 Python 3.12 或更新版本（Apple Silicon Mac 需已安装 Homebrew 与 Xcode Command Line Tools）。新机器首次安装可直接执行一条命令完成全流程（自动安装 `adb`/`scrcpy`/`lz4` 与 QEMU 构建依赖、编译安装 Meta QEMU 9.2.3、浅克隆 `< 1 MiB` 的 AOSP 组装工具、下载并校验 Android 16 构建 `14781626` 镜像 ZIP、组装 `my-phone` 实例并安装标准菜单栏应用 `~/Applications/Cuttlefish.app`；已缓存或已构建的产物会自动跳过）：

```sh
# 首次一键安装并创建 my-phone（新机总下载约 1.05 GiB，M1 实测约 8 分钟）
python3 -B cfctl.py setup --install-deps --build-qemu --download-image --name my-phone --install-app --strict
```

如需分步执行或使用本地已下载的设备镜像 ZIP：

```sh
# 仅检查环境并给出缺失依赖的修复命令
python3 -B cfctl.py setup --check-only
# 需要时通过 Homebrew 安装缺失的 adb、scrcpy 和 lz4
python3 -B cfctl.py setup --install-deps
# 使用已有 GUEST_ZIP 和 GUEST_SHA256 创建 my-phone 并安装菜单栏应用
python3 -B cfctl.py setup --strict --image "$GUEST_ZIP" --name my-phone --sha256 "$GUEST_SHA256" --install-app
```

在 Finder 中打开 `~/Applications/Cuttlefish.app`。点按菜单栏的 Cuttlefish 图标，确认实例名为 `my-phone`，选择「启动 Android（仅离线独立窗口）」。设备就绪后，在「打开应用」中选择设置。请保留源码目录和运行 setup 的 Python 环境，启动器会使用安装时记录的路径。

也可以用命令行操作同一实例。

```sh
python3 -B cfctl.py --device my-phone device start --app-windows
python3 -B cfctl.py --device my-phone window open --detach com.android.settings
python3 -B cfctl.py --device my-phone window close com.android.settings
python3 -B cfctl.py --device my-phone device stop
```

镜像组装仅需要 AOSP 的 `external/avb` 和 `system/tools/mkbootimg`（合计不足 1 MiB，无需同步整套 AOSP）。默认从 `.local-cf/aosp-volume/aosp` 查找，可用 `--aosp` 指定其他源码目录。设置 `QEMU_BINARY_DIR` 可指定包含 `qemu-system-aarch64` 和 `qemu-img` 的目录。

```sh
mkdir -p .local-cf/aosp-volume/aosp/external .local-cf/aosp-volume/aosp/system/tools
git clone --depth 1 --branch android-16.0.0_r1 \
  https://android.googlesource.com/platform/external/avb .local-cf/aosp-volume/aosp/external/avb
git clone --depth 1 --branch android-16.0.0_r1 \
  https://android.googlesource.com/platform/system/tools/mkbootimg .local-cf/aosp-volume/aosp/system/tools/mkbootimg
```

以下命令用于已有的默认实例 `original`。`start` 复用本实例的写入层，`verify` 唤醒设备并打开设置，`stop` 通过来宾系统正常关机。

```sh
python3 -B phone.py start
python3 -B phone.py verify
adb -s 127.0.0.1:16521 shell
python3 -B phone.py stop
```

重启 Mac 后，若设备卷尚未挂载，在仓库根目录执行以下命令，再启动手机。

```sh
hdiutil attach "$PWD/.local-cf/aosp.sparsebundle" -mountpoint "$PWD/.local-cf/aosp-volume" -nobrowse
```

本实例使用 4 个虚拟 CPU、3072 MiB 内存、720 × 1280 的 virtio-gpu 屏幕、Cocoa 窗口和软件图形渲染。ADB 仅监听 Mac 回环地址。脚本通过 Cuttlefish 的 hvc1 控制台把本机 ADB 公钥加入 userdebug 来宾。设备基础镜像和用户写入层位于 `.local-cf/aosp-volume/phone/`。

新启动的 Cocoa 窗口标题包含 ADB 端口。需要长期运行的自动化实例可在启动前设置 `CF_PHONE_DISPLAY=none`，例如 `CF_PHONE_DISPLAY=none python3 -B cfctl.py --device qa-one device start`。无窗口模式保留虚拟屏幕、ADB 截图、串口和 QMP。显示方式在 QEMU 启动时生效。再次启动同一写入层时，上一次非空串口日志保存在实例目录的 `boot.previous.log`。

这条启动路径直接装载 Android CI 的内核和 ramdisk。启动配置选择 F2FS userdata，并在第二块 GPT 磁盘中提供 FRP 分区。仅有 ADB 所需的本机网络转发。电话调制解调器和 Thread 网络缺少宿主后端，音频、相机与蓝牙未验收。

已有设备可直接使用。要从同一份 CI ZIP 新建设备目录，运行下列命令。准备脚本使用 AOSP 的 `avbtool.py`、`unpack_bootimg.py` 和本机的 `lz4`、`qemu-img`，临时裸盘和最终 QCOW2 会逐字节比较。默认 ADB 端口为 16521。需要同时启动一个独立实例时，用 `CF_ADB_PORT` 为它指定不同的本机端口。

```sh
export GUEST_ZIP="$PWD/.local-cf/aosp-volume/guest/aosp_cf_arm64_only_phone-img-14781626.zip"
export CF_PHONE="$PWD/.local-cf/aosp-volume/phone-new"
export GUEST_SHA256=e6bdd6ec3a3e20112bccc477a24b397fec3cb78e8aef5390bdddc8f12f77467b  # 构建 14781626
python3 -B prepare_phone.py "$GUEST_ZIP" "$CF_PHONE" --sha256 "$GUEST_SHA256"
python3 -B phone.py start
```

## 按实例安装 APK 和操作界面

在仓库根目录运行 `python3 -B cfctl.py`。内置的 `original` 对应原写入层和端口 16521，`recovered` 对应卷外恢复副本和端口 16522。命令使用本机 5037 上的 ADB 服务。设备操作须显式指定实例名，`device list` 列出内置实例和本机克隆。操作前会核对 QEMU 进程、监听端口和来宾启动状态。

```sh
python3 -B cfctl.py device list
python3 -B cfctl.py --device original device wait
python3 -B cfctl.py --device original app install --launch ./demo.apk
python3 -B cfctl.py --device original ui tree
python3 -B cfctl.py --device original ui click --id com.example.demo:id/continue_button
python3 -B cfctl.py --device original ui wait --text '完成'
python3 -B cfctl.py --device original screen capture result.png
```

| 命令 | 用法 |
| --- | --- |
| `device status`、`device wait` | 分别查询状态和等待系统启动。等待时只连接所选实例的 ADB 端口。 |
| `app install [--launch] base.apk [split.apk ...]` | 安装或保留数据升级。多个 APK 属于同一应用时一起传入，base APK 放在首位。`--launch` 用 SDK Build Tools 的 `aapt2` 读取包名。 |
| `app list`、`app launch PACKAGE`、`app uninstall PACKAGE` | 列出软件包、启动桌面入口、卸载应用。 |
| `input tap X Y`、`input swipe X1 Y1 X2 Y2`、`input key KEYCODE_BACK` | 坐标以 Android 截图像素为单位。 |
| `input text 'hello world'` | 向当前焦点输入文本，字符支持范围取决于 Android 的 `input text`。 |
| `ui find`、`ui wait`、`ui click` | 按 `--id`、`--text` 或 `--desc` 精确匹配 UI Automator 节点。点击要求唯一匹配。 |
| `ui set-text --desc 'Fixture input' 'hello world'` | 用 `--id`、`--desc` 或 `--focused` 替换普通 EditText 的内容，并逐字读回。中文和 emoji 需要下文的输入组件。 |
| `shell pm list packages -3`、`logs --lines 100` | 运行单条来宾命令或读取最近日志。 |
| `doctor` | 报告磁盘可用空间、ADB 和串口回显，查询新启动实例的 QMP 运行状态和块设备。原有进程继续运行时，缺少该接口会显示 `"qmp": null`。 |

全局参数放在子命令前，例如 `python3 -B cfctl.py --json --timeout 60 --device original device wait`。JSON 返回 `ok` 和 `result` 或 `error`，操作失败返回非零退出码。应用安装保留 Android 返回的签名或版本错误。

### Mac 上的应用独立窗口

只使用独立应用窗口时，可从关机状态执行 `python3 -B cfctl.py --device recovered device start --app-windows`（如需让直启实例访问外网 NAT 与 DNS，可附加 `--network`）。此模式保留 Android 主显示器，QEMU 在后台运行。新建的应用窗口默认使用 VP8 和本机 ADB forward。需要 Cocoa 整屏时可正常关机后使用 `device start` 启动。已有的 Cocoa 实例收到 `--app-windows` 请求时会提示切换条件。

该模式依次把前三个窗口放在主显示器的左侧、中央和右侧，关闭后释放位置。可用 `--placement left|center|right` 指定新窗口的位置。实际可见宽度取决于宿主桌面和应用纵横比；初始定位只设置坐标。第四个及后续窗口在三个位置均被占用时使用系统默认位置。

在 Mac 图形会话中，先启动所选实例。使用 `--detach`（`-d`）可在后台托管窗口并立即返回终端（不传 `--detach` 时保持前台运行，便于自动化采集日志）；`window launcher` 默认以 `--detach` 启动独立窗口，`window status` 查看当前存活窗口、布局槽位与最小化挂起状态。

```sh
open .local-cf/tools/Cuttlefish.app   # 或在运行 setup --install-app 后通过 Spotlight 打开 Cuttlefish
python3 -B cfctl.py --device recovered window menubar --detach
python3 -B cfctl.py --device recovered window open --detach com.android.settings
python3 -B cfctl.py --device recovered window open --detach --audio dev.cuttlefish.cfctl.fixture
python3 -B cfctl.py --device recovered window paste com.android.settings
python3 -B cfctl.py --device recovered window status
```

`cfctl setup` 会在 `.local-cf/tools/Cuttlefish.app` 生成标准 macOS `.app` 应用包（`CFBundleIdentifier` 为 `dev.cuttlefish.menubar`，附带本地 ad-hoc 签名与内置 `Contents/Resources/config.json` 默认实例配置；加 `--install-app` 可同步安装到 `~/Applications/Cuttlefish.app`，用 `--device <实例名>` 可指定默认目标实例）。既可直接从 Finder / Spotlight 打开 `Cuttlefish.app`，也可通过 `window menubar --detach` 指定任意实例常驻 macOS 顶部菜单栏：可直接启停 Android（支持 `--network` 外网模式）、点选已装应用开独立窗口、查看已打开窗口的运行/最小化挂起状态与音频开关；在任意 Android 窗口聚焦时按全局快捷键 **`⌃⌥I`（Ctrl+Option+I）** 或执行 `window paste 包名`，即可弹出系统原生输入法框，输入中文或 Emoji 后经由 `scrcpy` 粘贴到当前 Android 输入框，无需安装 `text.apk`。自动粘贴需要 macOS 辅助功能权限（因应用包具备固定路径与 `CFBundleIdentifier`，源码未变更时不会重复重签导致权限失效），粘贴前后会按 `NSPasteboardItem` 快照保存并还原原剪贴板中的文本、富文本、图片及文件引用（跳过系统延迟文件承诺类型，并将临时文本标记为瞬态）。若本机运行 Thaw、Ice 或 Bartender 等菜单栏管理工具，首次启动的菜单栏图标可能落入隐藏或始终隐藏分区，展开后即可点选或拖入常显区。

可在 `window open 包名` 后加 `--video-codec h264` 或 `--video-codec vp8` 指定新窗口的编码格式，加 `--audio` 启用该窗口音频转发。独立窗口默认开启最小化自动节流（窗口最小化超过 1 秒后挂起对应来宾 `scrcpy-server` 编码进程，恢复显示、聚焦或关闭时自动唤醒；需要原始基准对照时可加 `--no-auto-pause` 关闭）。`--detach` 模式同时默认开启断线自动重连（`adb` 服务中断后自动重启 ADB、重连设备并在原槽位恢复窗口，可用 `--no-auto-reconnect` 关闭）；常驻菜单栏 `window menubar` 亦注册了 macOS `NSWorkspaceDidWakeNotification` 唤醒重连钩子（已在 Apple M1 上通过 147 秒真实 `Deep Idle` 整机睡眠与唤醒恢复验收，QEMU、ADB、菜单栏与独立窗口均自动恢复且零断连）。当前测试镜像使用 Android 软件编码；在本机 scrcpy 5.0.1 上，H.264 可用 VideoToolbox 解码，VP8 使用软件解码。[运行条件与帧率](../PERFORMANCE.md#2026-11-26-mac-三窗的渲染编码和等待)

此入口使用 scrcpy 的新虚拟显示器和随窗口调整分辨率功能。包名须已安装且有可启动的 Activity；可从 `app list` 查看已安装的软件包。`window list` 仅列出有启动 Activity 的包。再次 `window open` 会聚焦已有窗口；`window close 包名` 关闭指定窗口。首次聚焦或关闭时使用 Xcode 命令行工具编译本地窗口助手。焦点切换可能需要授予 macOS 辅助功能权限。新窗口可指定 `--size 720x1280 --dpi 320`。可选的 `--max-fps 35` 设置捕获帧率上限，对已经打开的窗口需关闭后重新打开才生效。每个窗口有独立显示目标，默认关闭音频转发。独立窗口与 Cocoa 整屏共用同一 Android 实例。该命令仅在本地 CLI 提供。

开发环境使用 Apple Silicon 的 [scrcpy 5.0.1 官方包](https://github.com/Genymobile/scrcpy/blob/v5.0.1/doc/macos.md)。将校验通过的归档解包到 `.local-cf/tools/` 后，CLI 会读取 `.local-cf/tools/scrcpy-macos-aarch64-v5.0.1/scrcpy`。也可使用 PATH 中支持 `--new-display` 和 `--flex-display` 的 scrcpy。

### Unicode 输入与 v2rayNG 离线回归

在带 Android SDK 和 JDK 的宿主构建一次输入组件，并安装到需要输入中文的实例。可将同一份 `text.apk` 复制到 Linux 节点。构建默认使用 Build Tools 36.1.0 和 android-36.1，签名密钥保存在构建目录。下面的输入命令用于已打开且获得焦点的普通搜索框。

```sh
bash android/text/build.sh
python3 -B cfctl.py --device darwin-1 app install .local-cf/text-helper/text.apk
python3 -B cfctl.py --device darwin-1 ui set-text --focused '北京 A座 302🙂'
```

包含中文、emoji 或其他键盘映射范围外字符时，组件通过 Android 的 `ACTION_SET_TEXT` 替换文本，CLI 随后从控件树读取实际值进行核对。英文、数字、空格和 `._@+-` 沿用原输入方式。命令要求唯一匹配，拒绝密码框。自绘控件和 WebView 的可编辑性取决于应用公开的辅助功能节点。

实机回归使用英文 Android 16 测试实例和用户提供的 v2rayNG 2.3.14。脚本先校验 APK 的 SHA-256。目标实例须已启动，且尚未安装 v2rayNG 和输入组件。脚本自行安装并在结束时卸载两者。它打开配置搜索、写入并替换中文、清空搜索框，再返回应用首页核对断开连接状态。每次使用新的输出目录。

```sh
python3 -B tests/real_app.py run --device darwin-1 \
  --apk apks/v2rayNG_2.3.14_universal.apk --helper .local-cf/text-helper/text.apk \
  --observe original --observe recovered --out .local-cf/real-app/darwin
```

Linux 节点使用同一条 `run` 命令，将设备改为 `linux-1`，传入节点上相同的两个 APK 和输出目录，并省略 Mac 专属的两个 `--observe` 参数。Linux 回归通过 QMP 检查 KVM 是否启用。将两端的结果放到同一宿主后，可用以下命令比较。

```sh
python3 -B tests/real_app.py compare .local-cf/real-app/darwin/result.json .local-cf/real-app/linux/result.json
```

每端输出 `result.json` 和输入后的 `search.png`。场景失败时，脚本另行采集 `failure.xml`、`failure.png` 和最近 160 条 logcat 记录。报告记录采集错误及测试包的卸载结果。

双实例回归需要两个已就绪的直启实例、Android SDK 和 JDK。默认使用 Build Tools 36.1.0 和 android-36.1，可用 `ANDROID_HOME`、`CF_BUILD_TOOLS`、`CF_PLATFORM` 和 `JAVA_HOME` 指定。测试会在临时目录生成并签名测试 APK，安装到 original 后清理，核对 recovered 的应用列表和前台窗口。运行命令为 `CF_TEST_CLI=1 python3 -B -m unittest discover -s tests -p test_cli.py -v`。

QMP 故障回归使用已解包的 Android 内核和 ramdisk 启动独立的 HVF 实例。测试只挂接临时裸盘，用 QEMU 的 `blkdebug` 注入读错误，并检查 `query-status` 和 `query-block`。运行命令为 `CF_TEST_QMP=1 python3 -B -m unittest discover -s tests -p test_qmp.py -v`。

### 克隆和快照

从运行中的设备创建干净的测试实例时使用 `--clean`。它复制内核、ramdisk 和基础镜像，为副本新建 userdata 写入层和 FRP 磁盘。要保留已安装的应用和数据，先让源实例正常关机，再执行 `device clone NAME`。同一 APFS 卷上的文件优先采用写时复制。

```sh
python3 -B cfctl.py --device recovered device clone qa-one --clean
python3 -B cfctl.py --device qa-one device start
python3 -B cfctl.py --device qa-one app install --launch ./demo.apk
python3 -B cfctl.py --device qa-one device stop
python3 -B cfctl.py --device qa-one snapshot save installed
python3 -B cfctl.py --device qa-one device clone qa-two
python3 -B cfctl.py --device qa-two device start
```

克隆目录默认为 `.local-cf/instances/NAME/`。可通过 `CF_INSTANCE_HOME` 指定存储目录，后续 CLI 和 API 服务使用相同设置。工具从 16523 开始选择未分配的本机 ADB 端口，也可在克隆时指定 `--port`。任务可以并行操作不同实例。每个副本有独立的磁盘、控制套接字、端口和日志。

关机状态下可保存或恢复磁盘快照。快照包括内核、ramdisk、系统镜像、userdata 写入层和 FRP 磁盘。恢复时先复制并检查磁盘，再一次切换下次启动使用的磁盘目录。恢复后需要重新启动来宾。首次恢复会保留实例根目录中的初始磁盘文件。快照只保存磁盘状态。以下命令接续上例，操作已经关机的 `qa-one`。

```sh
python3 -B cfctl.py --device qa-one snapshot list
python3 -B cfctl.py --device qa-one snapshot restore installed
python3 -B cfctl.py --device qa-one device start
```

任务结束后可用 `snapshot delete NAME` 删除指定快照。对已经关机的克隆执行 `device delete` 会删除该实例及其快照。此命令仅接受由 `device clone` 创建的实例。

使用新版 `device clone --clean` 创建的 Darwin 直启实例可在运行时保存和恢复整机状态。两个可写磁盘均使用 qcow2，QEMU 将 RAM、CPU、虚拟设备以及磁盘状态保存在内部快照中。恢复会撤销该实例保存点之后的操作，并重新连接 ADB。快照可能包含应用内存中的数据，磁盘需为 RAM 和后续写入预留空间。本机一次 3072 MiB 来宾实验记录的虚拟机状态大小为 2.82 GiB。

```sh
python3 -B cfctl.py --device qa-one snapshot live-save before-install
python3 -B cfctl.py --device qa-one snapshot live-list
python3 -B cfctl.py --device qa-one snapshot live-restore before-install
python3 -B cfctl.py --device qa-one snapshot live-delete before-install
```

直启实例加载运行中快照失败时，先执行 `doctor` 查看 `result.qmp.query-status`（使用全局参数 `--json`）。如果来宾已暂停，使用 `device stop --force` 让 QEMU 退出。该命令跳过 Android 关机，未写入磁盘的数据可能丢失。随后可用 `snapshot restore NAME` 恢复已有的关机磁盘快照，再用 `device start` 启动。普通 `device stop` 仍请求 Android 正常关机。

保留 `persistent.raw` 的已有实例可继续使用关机磁盘快照。Darwin `launch_cvd` 的默认 QEMU 配置包含会阻止迁移的设备。需要运行中快照且允许外设断开时，可按下文启用 `--reconnect-snapshots`。在运行实例上执行 `cfctl.py --device darwin-1 --json doctor`，可从 `result.qmp.query-migrate.blocked-reasons` 查看 QEMU 报告的原因。该字段为空仅表示 QEMU 未报告迁移阻碍。已有的 CVD 冷恢复验收单独验证关机后的磁盘恢复。

### HTTP 和 WebSocket API

服务在前台运行，只监听本机回环地址。HTTP 使用 Python 标准库。需要 WebSocket 时，在已安装 `websockets==15.0.1` 的 Python 环境中增加 `--ws-port 8766`。端口设为 0 时由系统分配，服务在启动时打印地址。外部客户端可通过 SSH 端口转发接入。

```sh
export CF_API_TOKEN="$(openssl rand -hex 32)"
python3 -B cfctl.py api serve --port 8765
```

客户端与服务端使用同一 token。HTTP 接口和 WebSocket 握手均通过 `Authorization: Bearer` 请求头认证。下面的命令先把 APK 上传到服务端，再安装到已启动的 `qa-one`，最后下载截图。

```sh
api=http://127.0.0.1:8765
auth="Authorization: Bearer $CF_API_TOKEN"
curl -fsS -H "$auth" -T ./demo.apk "$api/v1/files/demo.apk"
curl -fsS -H "$auth" -H 'Content-Type: application/json' "$api/v1/command" \
  -d '{"device":"qa-one","args":["app","install","--launch","demo.apk"]}'
curl -fsS -H "$auth" -H 'Content-Type: application/json' "$api/v1/command" \
  -d '{"device":"qa-one","args":["screen","capture","qa-one.png"]}'
curl -fsS -H "$auth" "$api/v1/files/qa-one.png" -o qa-one.png
```

`POST /v1/command` 和 WebSocket 的 `/v1/command` 接受相同的 JSON 对象。`args` 为 CLI 子命令及其参数数组，`device` 指定实例，`timeout` 为可选秒数。WebSocket 每条文本消息执行一次命令，按发送顺序返回 JSON。操作成功返回 `ok`、`result`，操作失败返回 `ok: false`、`error`。HTTP 对执行失败返回 422。API 文件位于 `.local-cf/api-files/`，可用 `CF_API_FILES` 指定专用目录。并行任务应为上传文件和截图选择不同文件名。

UI 操作超时时，CLI 将控件树和截图保存到独立目录。直启实例的路径在 `.local-cf/artifacts/` 下，Cuttlefish 实例的路径在 `$CF_RUN/artifacts/` 下。每个诊断文件默认最多额外等待 5 秒，Linux TCG 模式为 60 秒。JSON 返回 `artifacts` 和 `capture_errors`。API 返回可通过认证下载的文件路径，若来宾失联，结果中记录采集失败的原因。

在两个直启实例在线时，可用 `CF_TEST_STABILITY_SECONDS=3600 python3 -B -m unittest discover -s tests -p test_stability.py -v` 观测一小时。测试每隔约 30 秒检查两台设备的进程 PID、端口归属、ADB、开机标志、串口回显和 QMP。

### 全量回归

GitHub Actions 配置在 push、pull request 或手动触发时运行 macOS 和 Linux 离线测试。以下硬件回归需要已准备的本机环境。

在 Apple Silicon 上启动 `original` 和 `recovered`，正常关闭独立的 `darwin-1`。准备 Android SDK、JDK、含 WebSocket 依赖的 Python、`fastboot` 和设备树工具 `fdtput`，在仓库根目录执行下面的命令。入口启用所有实机用例，任一用例跳过或失败均返回非零。默认使用仓库内的设备 ZIP、解包脚本及 120 秒稳定性采样，可通过 `GUEST_ZIP`、`UNPACK_BOOTIMG`、`CF_TEST_WORKDIR`、`CF_FDTPUT` 和 `CF_TEST_STABILITY_SECONDS` 指定本机路径或时长。

```sh
.local-cf/cli-venv/bin/python -B tests/macos_hardware.py
```

## 已验证的 Recovery 启动

本机可用 Meta QEMU 和 HVF 启动 Cuttlefish 的 Android 16 Recovery，并通过回环地址使用 ADB。该入口直接载入设备 ZIP 中的内核、vendor ramdisk 和通用 ramdisk。宿主构建进度见 [TASKS.md](../TASKS.md)。

设备镜像来自 Android CI 的 `aosp_cf_arm64_only_phone-userdebug` 构建 `14781626`。本地 ZIP 的 SHA-256 为 `e6bdd6ec3a3e20112bccc477a24b397fec3cb78e8aef5390bdddc8f12f77467b`。[Android CI 设备 ZIP](https://ci.android.com/builds/submitted/14781626/aosp_cf_arm64_only_phone-userdebug/latest/raw/aosp_cf_arm64_only_phone-img-14781626.zip)

```sh
export GUEST_ZIP="$PWD/.local-cf/aosp-volume/guest/aosp_cf_arm64_only_phone-img-14781626.zip"
export UNPACK_BOOTIMG="$PWD/.local-cf/aosp-volume/probe/unpack_bootimg.py"
python3 recovery.py "$GUEST_ZIP" --unpack-bootimg "$UNPACK_BOOTIMG" --adb-port 16520
```

待来宾串口出现 shell 提示符后，在串口内执行：

```sh
ifconfig eth0 10.0.2.15 netmask 255.255.255.0 up
setprop service.adb.tcp.port 5555
start adbd
```

在另一个 Mac 终端执行 `adb connect 127.0.0.1:16520`。用 `adb -s 127.0.0.1:16520 get-state` 检查 `recovery` 状态，用 `adb -s 127.0.0.1:16520 shell getprop ro.build.version.release` 读取版本。退出虚拟机时在串口内按 Ctrl-A 再按 X。

要重复执行相同的真实启动和 ADB 验证，可在设置上述两个环境变量后运行 `python3 -B -m unittest discover -s tests -v`。Recovery 测试使用临时回环端口、独立的 ADB 服务和临时密钥目录。设置 `CF_TEST_PHONE=1` 可同时运行正常系统测试，后者从 ZIP 创建独立设备，验证设置页并关机。

## Darwin launch_cvd 宿主入口

从仓库根目录执行。默认 QEMU 目录是 `.local-cf/qemu-install/bin`，可通过 `QEMU_BINARY_DIR` 指定其他安装目录。

```sh
./cf.sh hvf
```

该命令创建一台暂停的 ARM64 虚拟机，查询 QMP 状态后退出。成功时输出含有 `"status": "prelaunch"`。

本地无线验收使用包含 RIL 修复的 `.local-cf/radio-acceptance/cvd-host_package.tar.gz`。原始 Darwin 宿主包位于 `.local-cf/aosp-volume/aosp/out/host/darwin-x86/cvd-host_package.tar.gz`。`cf.sh` 默认复用 AOSP 卷外的 `.local-cf/run-darwin/`，可用 `CF_RUN` 指定其他目录。

首次启动需将 Darwin 宿主包和 ARM64 设备 ZIP 解压到同一个空目录。本次使用默认镜像参数时，首次启动实际占用约 24 GiB，主要来自磁盘组装时分配的区块。复用已有实例时可直接执行启动命令。

```sh
export CF_RUN="$PWD/.local-cf/run-darwin"
mkdir "$CF_RUN"
tar -xzf "$HOST_PACKAGE" -C "$CF_RUN"
unzip -q "$GUEST_ZIP" -d "$CF_RUN"
```

`HOST_PACKAGE` 和 `GUEST_ZIP` 分别为两个归档的本地路径。在 Mac 图形会话中执行以下命令。宿主需要绑定本机 Unix 套接字。验收通过回环地址连接 ADB，宿主包默认将转发端口 6520 绑定到所有 IPv4 接口。

```sh
./cf.sh start
./cf.sh verify
```

启动使用实例 1、QEMU、guest SwiftShader、slirp 和 vhost-user vsock。`verify` 等待 `sys.boot_completed=1`，检查 Android 版本和 ABI，然后通过 ADB 打开设置。如果 Cocoa 窗口仍显示锁屏，向上滑动后检查设置页。

正常关机使用实例 CLI。它核对 ADB 监听进程和来宾序列号，请求 Android 关机，等到本次内核日志出现 `reboot: Power down` 后停止宿主进程。

```sh
python3 -B cfctl.py --device darwin-1 device stop
```

## 源码与构建

- QEMU 固定到 `5bcef396b9e1fed3da3f7c296dd3853ea1e0dc8a`，版本为 9.2.3。[Meta QEMU](https://github.com/facebookincubator/qemu-wearables/tree/5bcef396b9e1fed3da3f7c296dd3853ea1e0dc8a)
- 宿主补丁固定到 `1dd3aa239e02cce10d79d80d68823181a64ce078`。Meta 的精简清单包含 274 个项目，默认标签为 `android-16.0.0_r1`，其中 WebViewBootstrap 使用 `main`。[宿主构建说明](https://github.com/facebookincubator/cuttlefish-wearables/tree/1dd3aa239e02cce10d79d80d68823181a64ce078)

### 重编链接了 SDL 的旧版 QEMU

如果打包脚本报告 QEMU 链接了 `libSDL2` 或 `libSDL3`，需要重新编译。旧安装只要通过版本检查，`setup --build-qemu` 就会跳过编译。在仓库根目录用新建的空目录作为 `CF_DATA_HOME`，并为这次构建取消 `QEMU_BINARY_DIR` 覆盖。以下命令使用 Python 3.12 或更高版本，以及下文列出的构建依赖。

```sh
qemu_build_home=$(mktemp -d) &&
env -u QEMU_BINARY_DIR CF_DATA_HOME="$qemu_build_home" python3 -B cfctl.py setup --build-qemu &&
python3 -B scripts/package_qemu.py --prefix "$qemu_build_home/qemu-install" --out "$qemu_build_home/qemu.tar.gz"
```

打包成功后，归档位于 `$qemu_build_home/qemu.tar.gz`。

### 手工构建 QEMU

在固定版本 QEMU 源码的空构建目录中配置。需要 Python（≥ 3.12）、Ninja、pkg-config、GLib、Pixman 和 Xcode 的 `Rez`、`SetFile`。所选源码包含 Meson wheel，Meson 可通过源码的 wrap 文件获取其余子项目。

构建前在 QEMU 源码根目录执行 `patch -p1 < "$PROJECT/patches/qemu-cocoa-quit-trace.patch"`，其中 `PROJECT` 指向本仓库。启动实例时设置 `CF_COCOA_QUIT_TRACE=1` 可记录 Cocoa 退出请求。直启实例将记录写入 `qemu.log`（早期内核串口输出保存在实例目录的 `kernel.log`）。窗口关闭路径记录 `action=window-close`，退出 Apple Event 提供发送 PID 时记录 `sender_pid`，通用退出路径记录 `request=terminate`。确认框返回后记录 `decision=quit` 或 `decision=cancel`。可用 `CF_TEST_COCOA_TRACE=1 python3 -B -m unittest discover -s tests -p test_cocoa.py -v` 验证独立无磁盘实例收到的发送 PID；追加 `CF_TEST_COCOA_WINDOW=1` 可同时验证关闭窗口后点击 Cancel 时的日志和 QMP 响应（窗口用例需要宿主授予测试进程 macOS 辅助功能权限）。

```sh
brew install ninja pkgconf glib pixman
PROJECT="$PWD"
QEMU_SRC="$PROJECT/.local-cf/qemu-src"
QEMU_PREFIX="$PROJECT/.local-cf/qemu-install"
git init "$QEMU_SRC"
git -C "$QEMU_SRC" fetch --depth 1 \
  https://github.com/facebookincubator/qemu-wearables.git 5bcef396b9e1fed3da3f7c296dd3853ea1e0dc8a
git -C "$QEMU_SRC" checkout --detach FETCH_HEAD
patch -d "$QEMU_SRC" -p1 < "$PROJECT/patches/qemu-cocoa-quit-trace.patch"
mkdir -p "$PROJECT/.local-cf/qemu-build" && cd "$PROJECT/.local-cf/qemu-build"
"$QEMU_SRC/configure" --prefix="$QEMU_PREFIX" --target-list=aarch64-softmmu \
  --enable-hvf --enable-cocoa --enable-vhost-user --enable-slirp \
  --disable-sdl --disable-sdl-image \
  --enable-tools --enable-fdt=internal --disable-docs
make -j8 && make install
```

本机的 `QEMU_PREFIX` 为仓库下的 `.local-cf/qemu-install`。构建时使用了 Python 3.13、项目内的 pkgconf 和 Ninja。dtc、libslirp、keycodemapdb 和两组浮点测试依赖使用固定版本 wrap 中记录的提交。

宿主源码应放在区分大小写的卷内。浅克隆时在空的 AOSP 目录执行以下命令，`PATCH_REPO` 指向固定提交的本地 Meta 补丁 Git 仓库。

```sh
repo init -u "$PATCH_REPO" -b 1dd3aa239e02cce10d79d80d68823181a64ce078 \
  -m minimal.xml --depth=1 --partial-clone --clone-filter=blob:none --no-clone-bundle
mkdir -p .repo/local_manifests
cp "$PROJECT_ROOT/manifests/darwin-sparse.xml" .repo/local_manifests/
repo sync -c -j6 --no-tags --fail-fast &&
  repo manifest -r -o aosp-base.xml &&
  python3 -B "$PROJECT_ROOT/apply_sparse.py"
```

`PROJECT_ROOT` 为本仓库的绝对路径。稀疏清单在首次检出前生效，只检出选定的 Clang 和 Rust 目录。需要支持 `sparse-path` 的 Android repo。Meta 的应用脚本会拒绝 Rust 的稀疏索引。本仓库的脚本检查 35 个项目的基线，单独检查 Rust 补丁所需的 `Android.bp`，再用 Meta 的 Git 辅助函数应用补丁。该脚本默认使用本机的目录布局。

本机的附加补丁选择现有的 SDK 26.5，并将仅提供 Linux 宿主变体的 SwiftShader 库及对应 ICD 清单限定在 Linux 宿主包。来宾使用设备镜像自带的 SwiftShader。Meta 的 Soong 补丁支持 SDK 26，并将工具路径改写到 `/var/select/developer_dir`。本机默认 SDK 为 27.0，该固定路径不存在。Command Line Tools 提供的 SDK 26.5 可通过 `DEVELOPER_DIR=/Library/Developer/CommandLineTools xcrun --sdk macosx26.5 --show-sdk-version` 验证。

```sh
git -C build/soong apply "$PROJECT_ROOT/patches/darwin-local-sdk.patch"
git -C device/google/cuttlefish apply "$PROJECT_ROOT/patches/darwin-guest-renderer.patch"
git -C device/google/cuttlefish apply "$PROJECT_ROOT/patches/darwin-keyboard-listener.patch"
git -C device/google/cuttlefish apply "$PROJECT_ROOT/patches/darwin-ril-fallback.patch"
git -C external/swiftshader apply "$PROJECT_ROOT/patches/darwin-llvm-config.patch"
export PATH="/opt/homebrew/opt/gnu-tar/libexec/gnubin:$PATH"
export CLANG_DEFAULT_DEBUG_LEVEL=debug_level_0
export LLVM_BINDGEN_PREBUILTS_VERSION=clang-r536225
source build/envsetup.sh &&
  lunch aosp_cf_arm64_phone-bp2a-userdebug &&
  m out/host/darwin-x86/cvd-host_package.tar.gz
```

## Cuttlefish 实例和跨宿主回归

在 macOS 上用 `darwin-1` 选择 Darwin 宿主包的实例 1，在 ARM64 Linux 上用 `linux-1` 选择 Linux 宿主包的实例 1。两者都从 `CF_RUN` 下的 Cuttlefish 配置读取实例目录、端口和来宾序列号。应用操作还会检查监听进程归属和 `sys.boot_completed`。克隆与磁盘快照使用前文所述的直启磁盘布局。

```sh
export CF_RUN="$PWD/.local-cf/run-darwin"
python3 -B cfctl.py --device darwin-1 device start
python3 -B cfctl.py --device darwin-1 app install --launch demo.apk
python3 -B cfctl.py --device darwin-1 doctor
python3 -B cfctl.py --device darwin-1 device stop
```

`device stop` 请求 Android 关机，等到内核日志新增 `reboot: Power down` 才调用宿主停止程序，并检查进程及 ADB 端口。Darwin 的键盘套接字补丁见上面的构建命令。更新已有运行目录时，需要在实例停止后把重新构建的 `bin/run_cvd` 安装到该目录。

测试包在装有 Android SDK 和 JDK 的一端生成一次。向另一端提供同一个 ZIP、测试包目录及本仓库代码。输出目录须为新目录。各宿主分别安装与其架构匹配的宿主包，分别运行本机 ADB 服务。Linux 目录内只组装实例 1。

```sh
python3 -B tests/parity.py prepare --image "$GUEST_ZIP" --bundle "$BUNDLE"
python3 -B tests/parity.py run --device darwin-1 --bundle "$BUNDLE" \
  --image "$GUEST_ZIP" --out "$DARWIN_RESULT" --observe original --observe recovered
```

在已安装 Cuttlefish 宿主依赖的 Linux 节点解压宿主包和设备 ZIP 后执行以下命令。`CF_RUN` 指向解压目录，`aapt2` 或 `aapt` 需在 PATH 中。将两端生成的 `result.json` 放到同一台机器执行 `compare`。

```sh
export PATH="$CF_RUN/bin:$PATH"
python3 -B cfctl.py --device linux-1 device start
python3 -B tests/parity.py run --device linux-1 --bundle "$BUNDLE" \
  --image "$GUEST_ZIP" --out "$LINUX_RESULT"
python3 -B cfctl.py --device linux-1 device stop
python3 -B tests/parity.py compare "$DARWIN_RESULT/result.json" "$LINUX_RESULT/result.json"
```

回归检查前台应用、文本输入、控件点击、升级后数据、异签名升级拒绝和拆分 APK。报告包含镜像与四个 APK 的 SHA-256、来宾构建指纹、宿主可执行文件摘要和各步耗时。截图保存在结果目录。Darwin 启停和写入层持久化另有回归，可在两个直启实例运行、`darwin-1` 已停止时执行。

本机 Darwin/HVF、Linux ARM64/TCG 和使用 2 MiB 大页的 Linux ARM64/KVM 节点已通过这六项检查。三种配置使用 Android CI 构建 14781626，设备 ZIP、四个 APK 的摘要和运行中系统的构建指纹一致。每轮测试结束时均确认测试包已卸载，Darwin 测试前后，两个直启对照实例各自的应用列表和前台窗口一致。

```sh
CF_TEST_DARWIN_CYCLE=1 python3 -B -m unittest discover -s tests -p test_cvd.py -v
```

### Linux WebRTC 测试实例

需要验证 Web 显示时，可在已经单独解包宿主工具和镜像的 Linux ARM64/KVM 运行目录选择 crosvm。首次启动读取 `CF_LINUX_VM_MANAGER`，已有运行目录沿用记录的管理器。切换管理器需另备运行目录，实例 1 共用的端口须空闲。crosvm 使用自己的内存和网络配置。下例中的 `CF_RUN` 指向已准备的独立测试目录。

```sh
env -u CF_KVM_HUGETLBFS -u CF_KVM_VIRT_WIFI CF_LINUX_VM_MANAGER=crosvm CF_LINUX_ACCEL=kvm \
  python3 -B cfctl.py --timeout 1200 --device linux-1 device start
python3 -B cfctl.py --device linux-1 device status
python3 -B cfctl.py --device linux-1 device stop
```

在本机专用 Lima 节点，先运行 `bash tests/linux-node.sh --crosvm-shmem-thp`。此选项将节点的共享内存透明大页策略设为 `force`，外层节点重启后恢复内核默认值。已在这一配置上验证 Android 启动、两次浏览器连接、触控、键盘和 Opus 音频。同一 Mac 作为浏览器客户端、Lima 作为服务端的 HTTPS 联调已通过，实际选中的媒体候选为 Mac 局域网地址上的 TCP 8791。跨物理设备的内网验收仍待进行。共享服务的构建、启动、管理及备份见[共享网关说明](../shared/README.md)。QEMU 的既有设备回归继续使用 `qemu_cli`。完整架构、实施状态和复跑入口见[平台 TODO](../TODO.md)，分场景实测和验证限制见[性能报告](../PERFORMANCE.md)。

### 在 Apple Silicon 本机部署 Linux 对照节点

本机采用 Lima 2.3.0、Virtualization.framework 和 Debian 13 ARM64。模板请求 4 个虚拟 CPU、6 GiB 内存和 40 GiB 稀疏磁盘。Mac 须支持嵌套虚拟化。在节点内运行的准备脚本检查 KVM API，安装 Cuttlefish 宿主依赖，并将专用 Btrfs 文件系统挂载到 `$HOME/cvd-qa`。QEMU 组装原始磁盘会写入大量零数据，运行目录使用 Zstandard 压缩。设备 ZIP 和两个宿主包均应保存在版本库之外或被忽略的目录内。

```sh
limactl start --tty=false --name=cf-qa tests/lima-arm64.yaml
limactl shell cf-qa -- mkdir -p project/tests
limactl copy cfctl.py cvd_host.py phone.py prepare_phone.py instance_store.py cf_api.py cf-qa:project/
limactl copy tests/linux-node.sh tests/parity.py cf-qa:project/tests/
limactl copy -r linux-tcg cf-qa:project/
limactl copy -r linux-kvm cf-qa:project/
limactl copy "$LINUX_HOST_PACKAGE" cf-qa:host.tar.gz
limactl copy "$GUEST_ZIP" cf-qa:guest.zip
limactl copy -r "$BUNDLE" cf-qa:bundle
limactl shell cf-qa -- bash project/tests/linux-node.sh
```

本次 Linux 宿主包取自 Android CI 构建 14781626，SHA-256 为 `fd6fb6fdbd7451759c2b654d715d3cb8e27a9ec278a8e183957b5fdad7f2c521`。首次解包前验证归档。后续启动可复用该运行目录。外层 Linux 重启后，重新运行 `tests/linux-node.sh` 挂载已有卷，再进入启停流程。首次变更用户组后，使用有新组权限的登录会话。Lima 的 SSH 连接若仍复用旧用户组，可在节点中执行 `sudo -iu "$USER"` 后继续。[Android CI 宿主包](https://ci.android.com/builds/submitted/14781626/aosp_cf_arm64_only_phone-userdebug/latest/raw/cvd-host_package.tar.gz) · [Cuttlefish 宿主依赖](https://github.com/google/android-cuttlefish) · [Lima VZ](https://lima-vm.io/docs/config/vmtype/vz/)

```sh
# 在 Linux 节点内的用户主目录执行
printf '%s  %s\n' fd6fb6fdbd7451759c2b654d715d3cb8e27a9ec278a8e183957b5fdad7f2c521 host.tar.gz \
  e6bdd6ec3a3e20112bccc477a24b397fec3cb78e8aef5390bdddc8f12f77467b guest.zip | sha256sum -c -
export CF_RUN="$HOME/cvd-qa" CF_LINUX_ACCEL=tcg
tar -xzf host.tar.gz -C "$CF_RUN"
unzip -q guest.zip -d "$CF_RUN"
cd project
export GUEST_ZIP="$HOME/guest.zip" BUNDLE="$HOME/bundle" LINUX_RESULT="$HOME/parity-result"
```

本机 Linux 的外层 vsock CID 为 3，内层实例使用 CID 16。Linux 启动命令采用官方包自带的 QEMU、来宾 SwiftShader、2 个虚拟 CPU 和 3072 MiB 内存。两个宿主均按各自配置中的 ADB 端口寻址。

原生 Linux 宿主默认使用 KVM。本机 Lima 对照节点使用 `CF_LINUX_ACCEL=tcg`，由同一宿主包的 QEMU 执行软件模拟。切换模式前先正常关闭 Android。Linux 对照报告中的 `kvm.enabled` 来自运行中实例的 QMP 查询。

### 本机嵌套 KVM 的大页配置

本次 KVM 验证使用 6 个外层虚拟 CPU 和 10 GiB 内存，Android 使用 2 个虚拟 CPU 和 3072 MiB 内存。按上述模板创建新 KVM 节点时，可在 `limactl start` 中加入 `--cpus=6 --memory=10`。下面的准备命令在专用 Linux 节点内挂载用户可写的 hugetlbfs，并为 Android 预留至少 1536 个 2 MiB 大页（3 GiB）。该内存池供 Linux 节点使用，预留期间会减少普通内存。节点重启后需重新准备。

```sh
# 在已解包宿主包和设备镜像的 Linux 节点内执行
cd ~/project
bash tests/linux-node.sh --kvm-hugepages
export CF_RUN="$HOME/cvd-qa" CF_LINUX_ACCEL=kvm CF_KVM_HUGETLBFS="$HOME/kvm-pages"
export PATH="$CF_RUN/bin:$PATH"
python3 -B cfctl.py --device linux-1 device start
python3 -B tests/parity.py run --device linux-1 --image "$GUEST_ZIP" --bundle "$BUNDLE" --out "$LINUX_RESULT"
python3 -B cfctl.py --device linux-1 device stop
# 将两份报告放在同一台机器后执行
python3 -B tests/parity.py compare "$DARWIN_RESULT/result.json" "$LINUX_RESULT/result.json" --linux-accel kvm
```

本次验证保留的 `cf-qa` 节点中，仓库脚本位于 `/mnt/parity/project`，通过首启验证的运行目录为 `$HOME/cvd-qa/kvm-fresh`。复用时先执行准备脚本挂载卷，再将 `CF_RUN` 和 `PATH` 指向这个已有运行目录及其 `bin`。同一 KVM 实例重启后连续运行三轮，首次安装测试 APK 耗时 0.31–0.45 秒，`ui set-text` 耗时 6.28–6.38 秒。较早的一轮 TCG 对照分别为 25.19 秒和 73.04 秒。两种模式的外层资源和测试时间不同。

原失败现场中，`cppreopts` 进程耗时 310 秒并以状态 0 结束。包管理器的等待上限为 100 秒，尝试写入 `sys.cppreopt=timed-out` 时返回 `Broken pipe`，随后 `system_server` 退出。改用专用大页后，同一 Android 构建在新的运行目录完成首次启动，包管理器记录 `cppreopts took 1872 ms`。QMP 返回 `query-kvm.enabled=true`，Linux 的 `/proc/<QEMU PID>/status` 显示 `HugetlbPages: 3145728 kB`。这些结果验证了本机可用的配置，旧现场属性连接断开的具体原因仍待确认。TCG 节点继续用超时倍率 50 做软件模拟对照。其他项目曾在嵌套 ARM64 环境中观察到 RAM 映射方式影响耗时。[Firecracker 嵌套实验记录](https://github.com/openai/tart/issues/1340)

Meta 描述了 Mac 开发与 Linux CI 共用 Cuttlefish 虚拟设备的工作流。本仓库用 Android 16 phone 镜像对照 APK 和 UI 行为。下面列出已用同一测试程序在 Darwin/HVF 与 Linux/KVM 复验的范围。[Meta 技术文章](https://engineering.fb.com/2026/11/13/android/cuttlefish-on-mac/)

### 本地硬件任务和设备能力

在带 Android SDK 的机器上将 `tests/apk/build.sh` 的输出放入新目录。将其中的 `v1.apk`、同一份 `text.apk` 和 v2rayNG 2.3.14 放到两个宿主可读的位置。测试开始前专用 Cuttlefish 实例须已停止。Mac 的两个直启对照实例保持在线。Linux 使用上文的大页、`CF_RUN` 和 `PATH` 配置。`device start` 会使用当前用户的 ADB 密钥启动或复用本机 5037 服务。

```sh
mkdir -p .local-cf/media-fixture
bash tests/apk/build.sh .local-cf/media-fixture
python3 -B tests/host_acceptance.py --fixture .local-cf/media-fixture/v1.apk \
  --apk apks/v2rayNG_2.3.14_universal.apk --helper .local-cf/text-helper/text.apk \
  --out .local-cf/acceptance-run
```

同一入口负责启动、真实应用回归、设备能力回归和来宾正常关机。每次指定新的输出目录。`result.json` 记录启停结果，`app/result.json` 和 `platform/result.json` 记录各断言。设备能力回归使用 `dev.cuttlefish.cfctl.fixture`，结束时卸载测试包。相机测试只读取图像尺寸和亮度平面的字节数。

| 项目 | 已验证的操作 | 验证范围 |
| --- | --- | --- |
| 图形 | 向 EGL 离屏表面绘制两层不同深度的三角形，读回中心像素 RGB 为 0、255、0 | 来宾 SwiftShader 软件渲染 |
| 音频 | 向 AudioTrack 写入 16000 帧静音 PCM，播放游标到达第 16000 帧 | Android 播放路径 |
| 相机 | 使用 Camera2 从相机 0 获取一帧 160 × 120 的 YUV 图像 | Android 来宾相机 |
| Wi-Fi、蓝牙 | 切换适配器状态并恢复初始值 | 两端的适配器状态读回 |
| Wi-Fi 数据 | 关联 VirtWifi，绑定 wlan0 收发随机数据，逐字节核对 1 MiB 下载和回传，并记录两个方向的耗时 | Android 应用与本地宿主之间的 TCP |
| 蜂窝网络 | 核对 SIM 注册，使用 Android 蜂窝 Network 向宿主网关收发数据并核对源地址 | 专用实例的 buried_eth0 与模拟调制解调器 |
| 模拟来电 | 用本地 modem_simulator 产生来电，Android 接听，模拟对端收到接听响应后挂断 | 验证空闲、振铃、摘机、空闲四个状态，语音媒体流另计 |
| 蓝牙 LE | 在系统设置与 Bumble 对端配对，加密 GATT 特征写入并读回 16 个随机字节，取消配对 | 可选独立回归 |
| Wi-Fi 公网访问 | 绑定 wlan0，向 Android 连通性检查端点发起 HTTPS 请求并验证状态码 204 | 可选独立回归 |

构建 14781626 的来宾 init 读取 `ro.boot.wifi_impl` 来启动 `setup_wifi`。Darwin 原配置提供了 `ro.boot.vendor.wifi_impl`，HAL 日志报告 `wlan0 (No such device)`。`cf.sh start` 现在同时传入 `androidboot.wifi_impl=virt_wifi`。重启后出现 `wlan0`，回归可重复启用和恢复 Wi-Fi。

硬件任务在 Linux/KVM 启动专用实例时启用 `CF_KVM_VIRT_WIFI=1`。该配置给来宾设置 `androidboot.wifi_impl=virt_wifi`，使用第三张 SLIRP 网卡提供 `VirtWifi`。普通 `device start` 仍使用原来的无线后端。单独复跑时，在实例已停止的情况下执行 `CF_KVM_VIRT_WIFI=1 python3 -B cfctl.py --device linux-1 device start`，然后执行 `python3 -B tests/platform_probe.py --device linux-1 --apk "$CF_FIXTURE_APK" --out "$OUT" --wifi-data`。Darwin 将设备名改为 `darwin-1`，使用现有的 SLIRP 启动配置。测试 APK 须从当前 `tests/apk` 重新构建，两端使用同一个文件。

Darwin 上，旧版 `assemble_cvd` 找不到移动网桥和 TAP 后，使用空值覆盖了 RIL 回退地址。应用 `darwin-ril-fallback.patch` 并重新构建宿主包后，模拟调制解调器向来宾提供 `10.0.2.15/24`。Linux 实例 1 的蜂窝地址为 `192.168.97.2/30`。测试 APK 分别绑定 Android Wi-Fi 和蜂窝 Network 的 SocketFactory，核对出口网卡和实际源地址。Wi-Fi 结束时核对已保存网络、关联和开关；吞吐采样的字节数和纳秒数保存在 `checks.wifi_data`。

两个无线扩展用例可以在已启动的英文专用实例上运行。先在宿主的独立 Python 环境安装 `bumble[android]==0.0.236`。用运行目录启动临时对端。脚本从启动器日志读取实际连接的 netsimd 实例号，通过相应的 INI 文件找到 gRPC 端口，并核对设备列表。已配置本机 SSH 转发时可用 `--port` 指定转发端口。程序打印本次测试对端的地址。在第二个终端运行检查，检查结束后在第一个终端按 Ctrl-C 关闭对端。Linux 使用 `linux-1` 和该节点的 APK 路径。

```sh
python -B tests/ble_peer.py --run "$CF_RUN"
python3 -B tests/platform_probe.py --device darwin-1 --apk "$CF_FIXTURE_APK" \
  --wifi-internet --cellular --ble-address "$PEER_ADDRESS" --out "$NEW_REPORT_DIR"
python3 -B tests/compare_hardware.py --platform-only "$DARWIN_REPORT/result.json" "$LINUX_REPORT/result.json"
```

在 Linux/KVM 测试节点启用 `CF_KVM_VIRT_WIFI=1` 后再启动 Android，可使用同一组无线检查。默认离线硬件任务验证本地收发；扩展用例访问 `https://connectivitycheck.gstatic.com/generate_204`，记录 HTTPS 结果。模拟蓝牙接入当前实例的 gRPC 端点，配对不会启用联系人共享。

U-Boot 和 Recovery 在 Darwin/HVF 与 Linux/KVM 上分别返回 `is-userspace: no` 和 `is-userspace: yes`。无盘 U-Boot 的 UDP、TCP 回归均显式设置 `ipaddr=10.0.2.15` 和 `serverip=10.0.2.2`。Recovery 的 TCP 回归从临时 GPT 的 `misc` 分区读取 `boot-fastboot`，由原厂 Recovery 进入 fastbootd；第二块虚拟网卡 eth1 使用回环端口转发。Linux 的 `CF_TEST_WORKDIR` 须可写。

```sh
export QEMU_BINARY_DIR="$CF_RUN/bin/aarch64-linux-gnu/qemu"
CF_TEST_FASTBOOT=1 CF_TEST_WORKDIR="$HOME" GUEST_ZIP="$GUEST_ZIP" UNPACK_BOOTIMG="$CF_RUN/bin/unpack_bootimg.py" \
  python3 -B -m unittest discover -s tests -p test_recovery.py -v
CF_TEST_FASTBOOT=1 python3 -B -m unittest discover -s tests -p test_fastboot.py -v
```

手动硬件工作流在默认分支运行同一 `host_acceptance.py` 入口。每个作业需要带 `self-hosted`、`ARM64`、`cuttlefish-lab` 和操作系统标签的专用 runner。工作流使用 Node.js 24，要求 Actions Runner 2.327.1 或更高版本。runner 环境提供 `CF_LAB`（外置测试资源目录的绝对路径）、`CF_APP_APK`、`CF_TEXT_APK`、`CF_FIXTURE_APK`，以及该宿主的 `CF_RUN`、PATH 和 KVM 配置。Mac 和 Linux 须预置相同的 APK。工作流只归档每端的三个 JSON 验收报告，保留三天。比较任务核对应用断言、来宾指纹、测试包摘要、Mac 对照实例、九项设备检查和正常关机。两端的结果目录也可在本机用 `python3 -B tests/compare_hardware.py DARWIN_DIR LINUX_DIR` 比较。2026-11-24 已用两个一次性 ARM64 runner 完成[远端调度和报告比较](https://github.com/zhaoawd/cuttlefish-mac/actions/runs/45358602330)。

### A/B OTA 与回退

`tests/ota_acceptance.py` 在独立运行目录的 Cuttlefish 实例 2、回环 ADB 端口 6521 上运行。使用单独解包的宿主包和设备镜像启动该实例，两端均可使用相同脚本。测试校验运行目录、来宾序列号、产品、OTA 类型及完整 ZIP 的 SHA-256。在 Darwin 将修复后的宿主包和 14781626 设备 ZIP 解包到同一个新目录；Linux 使用对应的 ARM64 宿主包。在本机嵌套 KVM 节点沿用前文的 `CF_KVM_HUGETLBFS`。以下命令使用不同的报告目录。两个官方 OTA 均为该产品的完整 A/B 更新包。[14781626 OTA](https://ci.android.com/builds/submitted/14781626/aosp_cf_arm64_only_phone-userdebug/latest/raw/aosp_cf_arm64_only_phone-ota-14781626.zip) · [14818820 OTA](https://ci.android.com/builds/submitted/14818820/aosp_cf_arm64_only_phone-userdebug/latest/raw/aosp_cf_arm64_only_phone-ota-14818820.zip)

```sh
bash tests/ota_host.sh start "$OTA_CVD_RUN"
python3 -B tests/ota_acceptance.py --run "$OTA_CVD_RUN" --ota "$OTA_14818820" --out "$UPGRADE_REPORT"
python3 -B tests/ota_acceptance.py --run "$OTA_CVD_RUN" --ota "$OTA_14781626" --out "$DOWNGRADE_REPORT"
bash tests/ota_host.sh stop "$OTA_CVD_RUN"
```

升级用例从 14781626 的 A 槽开始。它先应用新包，确认下次启动槽为 B，再用 `--reset_status` 恢复 A。第二次应用后重启，核对新指纹、实际槽位和 Virtual A/B 合并状态。旧包用例验证 Android 对普通旧版 OTA 的处理，`downgrade_rejected` 表示更新引擎返回 `kPayloadTimestampError` 且保留当前启动槽。

### Darwin CVD 运行中快照

在 Apple Silicon 上，为已解包、已停机的专用实例 1 设置 `CF_RUN`。第一次启动时加上 `--reconnect-snapshots`。此后，同一运行目录执行普通 `device start` 会继续使用该配置。

```sh
export CF_RUN="$RECONNECT_RUN"
python3 -B cfctl.py --device darwin-1 device start --reconnect-snapshots
python3 -B cfctl.py --device darwin-1 snapshot live-save before-update
python3 -B cfctl.py --device darwin-1 snapshot live-list
python3 -B cfctl.py --device darwin-1 snapshot live-restore before-update
python3 -B cfctl.py --device darwin-1 snapshot live-delete before-update
python3 -B cfctl.py --device darwin-1 device stop
```

保存和恢复都临时拔除 vsock、声卡和键盘，已有 ADB 会话会断开。CLI 等待新 ADB 连接就绪后才返回成功。快照包含来宾内存和三个可写磁盘。持久分区首次启动时转换为 `.cfctl-reconnect/persistent.qcow2`，随后持续写入该文件。备份时将整个运行目录作为一组保留。删除 `.cfctl-reconnect/` 会丢失新版持久分区，并导致其余磁盘与原始持久分区的状态可能不一致。

设备重新连接失败时，用 `doctor` 查看 QEMU 状态。QEMU 仍在运行时可执行 `snapshot live-reconnect` 重试。即使三个磁盘的快照名称不一致，也可以单独重连外设。名称不一致时，快照操作会报错，请保留三个磁盘供检查。如果加载失败且 QEMU 已暂停，保留磁盘，确认 `CF_RUN` 指向本次实例后执行 `python3 -B cfctl.py --device darwin-1 device stop --force` 通过 `stop_cvd` 停止宿主。此操作跳过来宾正常关机，可能丢失未落盘的数据。不要对部分恢复的内存执行 `cont`。

实机回归使用专用实例 1，会启停实例并创建和删除测试快照。用 `python3 -B tests/reconnect_snapshot.py --run "$RECONNECT_RUN"` 复跑。该用例检查跨 CVD 进程重启的快照恢复、来宾启动标识、内存与磁盘标记，以及保存和恢复时的 ADB 重连。已按住的按键、正在播放的音频和其他无线连接的连续性未经验证。

故障回归命令为 `python3 -B tests/reconnect_faults.py --run "$FRESH_RUN"`。`FRESH_RUN` 应为新解包的宿主包和来宾镜像目录。脚本会修改该目录的测试快照，检查加载失败时的 QMP 状态、ADB 状态和强制停机结果，再构造单盘快照并拔除 vsock，检查外设重连与快照一致性校验。运行结束后输出 JSON 报告。

在 Darwin 专用实例上复验磁盘冷恢复时，先在 A 槽写入测试标记，正常关闭 Android，等待 kernel.log 出现 `reboot: Power down`，然后对实例 2 执行 `stop_cvd` 并确认 6521 已关闭。在同一 APFS 卷用 `cp -cp` 复制 `cuttlefish_runtime.2` 下的 `overlay.img`、`persistent_composite_overlay.img` 和 `sdcard_overlay.img`。保留原运行目录与基盘路径。完成升级和合并后再次正常关机，将升级后的三个写入层移到另一个空目录，再将同一次冷备份的三个文件复制回原路径。启动后同时核对 `sys.boot_completed`、构建指纹、槽位与测试标记。

停机的专用实例也可使用以下冷恢复回归。脚本创建随机标记，保留恢复前后的写入层，验证恢复后的指纹、槽位和标记，并正常关机。备份目录须位于运行目录所在的文件系统。要在升级前后验证旧版本恢复，从 14781626 初态启动此回归，并追加 `--ota "$OTA_14818820"`。

```sh
python3 -B tests/ota_cold_restore.py --run "$OTA_CVD_RUN" --out "$NEW_CHECKPOINT_DIR"
```

### Mac 图形应用启动器和文本编辑

`python3 -B cfctl.py --device perf-baseline window launcher` 打开原生搜索框。输入包名片段后选择独立窗口或 Android 主显示器；同一包已有独立窗口时会聚焦。命令行可用 `--search` 预填筛选值。

当应用无法使用次显示器时，在启动器选择“在主显示器打开”。以 `device start --app-windows` 启动的直启实例会按需打开 Android 显示器 0 的 scrcpy 镜像。同一实例再次选择主显示器时复用该 Mac 窗口。关闭镜像窗口后，Android 继续运行。启动器会在宿主窗口出现后返回。

对于普通 Android EditText，可在独立窗口中聚焦输入框，再执行 `python3 -B cfctl.py --device perf-baseline window edit 包名`。该入口使用 Mac 原生文本框编辑完整文本，提交后由来宾辅助组件核对显示器、窗口、包名、字段与原有文本。取消时保留原值。使用前需通过 `android/text/build.sh` 构建并安装对应版本的 text.apk。
