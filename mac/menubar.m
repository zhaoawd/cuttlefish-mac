#import <AppKit/AppKit.h>
#import <ApplicationServices/ApplicationServices.h>
#import <Carbon/Carbon.h>
#import "pasteboard.h"

static NSString *gPythonExe = nil;
static NSString *gCfctlPath = nil;
static NSString *gDeviceName = nil;
static NSString *gExtraPath = nil;
static NSDictionary<NSString *, NSString *> *gExtraEnv = nil;

static NSDictionary *loadBundleConfig(void) {
    NSString *cfgPath = [[NSBundle mainBundle] pathForResource:@"config" ofType:@"json"];
    if (cfgPath.length == 0) return nil;
    NSData *data = [NSData dataWithContentsOfFile:cfgPath];
    if (data.length == 0) return nil;
    id parsed = [NSJSONSerialization JSONObjectWithData:data options:0 error:nil];
    return [parsed isKindOfClass:[NSDictionary class]] ? (NSDictionary *)parsed : nil;
}

static NSString *mergedSearchPath(NSString *currentPath, NSString *extraPath) {
    NSMutableArray<NSString *> *entries = [NSMutableArray array];
    NSMutableSet<NSString *> *seen = [NSMutableSet set];
    NSArray<NSString *> *sources = @[
        currentPath ?: @"",
        extraPath ?: @"",
        @"/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    ];
    for (NSString *chunk in sources) {
        if (chunk.length == 0) continue;
        for (NSString *part in [chunk componentsSeparatedByString:@":"]) {
            if (part.length == 0 || [seen containsObject:part]) continue;
            [seen addObject:part];
            [entries addObject:part];
        }
    }
    return [entries componentsJoinedByString:@":"];
}

@interface CFMenubarController : NSObject <NSApplicationDelegate, NSMenuDelegate, NSOpenSavePanelDelegate>
@property(strong) NSStatusItem *statusItem;
@property(strong) NSMenu *menu;
@property(strong) dispatch_queue_t workerQueue;
@property(assign) BOOL refreshing;
@property(assign) BOOL menuOpen;
@property(assign) BOOL pendingRebuild;
@property(assign) BOOL busyAction;
@property(copy) NSString *busyMessage;
@property(assign) BOOL deviceOnline;
@property(assign) BOOL deviceRunning;
@property(assign) BOOL networkEnabled;
@property(assign) BOOL audioEnabled;
@property(copy) NSArray<NSDictionary *> *openWindows;
@property(copy) NSArray<NSString *> *installedApps;
@property(strong) NSTimer *pollTimer;
@property(assign) EventHotKeyRef hotKeyRef;
- (void)refreshState;
- (void)triggerQuickPaste:(id)sender;
@end

static CFMenubarController *gController = nil;

static OSStatus HotKeyHandler(EventHandlerCallRef nextHandler, EventRef event, void *userData) {
    (void)nextHandler;
    (void)event;
    (void)userData;
    dispatch_async(dispatch_get_main_queue(), ^{
        [gController triggerQuickPaste:nil];
    });
    return noErr;
}

static NSString *shortPackageLabel(NSString *pkg) {
    NSArray<NSString *> *parts = [pkg componentsSeparatedByString:@"."];
    NSString *tail = parts.lastObject ?: pkg;
    if (tail.length == 0) return pkg;
    return [NSString stringWithFormat:@"%@  (%@)", tail, pkg];
}

static BOOL focusAndRaise(pid_t pid, NSString *title) {
    NSRunningApplication *app = [NSRunningApplication runningApplicationWithProcessIdentifier:pid];
    if (!app || app.terminated) return NO;
    [app activateWithOptions:0];
    if (AXIsProcessTrusted() && title.length > 0) {
        AXUIElementRef element = AXUIElementCreateApplication(pid);
        CFTypeRef windows = NULL;
        if (AXUIElementCopyAttributeValue(element, kAXWindowsAttribute, &windows) == kAXErrorSuccess) {
            for (id item in (__bridge NSArray *)windows) {
                AXUIElementRef w = (__bridge AXUIElementRef)item;
                CFTypeRef value = NULL;
                if (AXUIElementCopyAttributeValue(w, kAXTitleAttribute, &value) != kAXErrorSuccess) continue;
                BOOL match = [(__bridge NSString *)value isEqualToString:title];
                CFRelease(value);
                if (!match) continue;
                AXUIElementSetAttributeValue(w, kAXMinimizedAttribute, kCFBooleanFalse);
                AXUIElementSetAttributeValue(element, kAXFrontmostAttribute, kCFBooleanTrue);
                AXUIElementPerformAction(w, kAXRaiseAction);
                break;
            }
            CFRelease(windows);
        }
        CFRelease(element);
    }
    for (int i = 0; i < 30; ++i) {
        if ([NSWorkspace sharedWorkspace].frontmostApplication.processIdentifier == pid) return YES;
        [[NSRunLoop currentRunLoop] runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.05]];
    }
    return NO;
}

static BOOL pasteStringToWindow(pid_t pid, NSString *title, NSString *text) {
    if (text.length == 0) return NO;
    if (!focusAndRaise(pid, title)) return NO;
    NSPasteboard *pb = [NSPasteboard generalPasteboard];
    BOOL trusted = AXIsProcessTrusted();
    NSArray<NSArray<NSArray *> *> *previous = trusted ? cfSnapshotPasteboard(pb) : nil;
    NSInteger markedCount = cfSetTemporaryPasteString(pb, text, trusted);
    BOOL pasted = NO;
    if (trusted) {
        [[NSRunLoop currentRunLoop] runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.08]];
        CGEventSourceRef source = CGEventSourceCreate(kCGEventSourceStateHIDSystemState);
        // SDL2/scrcpy 在 macOS 下按左 Command (kVK_Command=55 + NX_DEVICELCMDKEYMASK=0x8) 识别 MOD=lsuper。
        CGEventFlags lcmdFlags = kCGEventFlagMaskCommand | (CGEventFlags)0x00000008;
        CGEventRef cmdDown = CGEventCreateKeyboardEvent(source, (CGKeyCode)55, true);
        CGEventRef keyDown = CGEventCreateKeyboardEvent(source, (CGKeyCode)9, true);
        CGEventRef keyUp = CGEventCreateKeyboardEvent(source, (CGKeyCode)9, false);
        CGEventRef cmdUp = CGEventCreateKeyboardEvent(source, (CGKeyCode)55, false);
        if (cmdDown && keyDown && keyUp && cmdUp) {
            CGEventSetFlags(cmdDown, lcmdFlags);
            CGEventSetFlags(keyDown, lcmdFlags);
            CGEventSetFlags(keyUp, lcmdFlags);
            CGEventSetFlags(cmdUp, 0);
            CGEventPost(kCGHIDEventTap, cmdDown);
            [[NSRunLoop currentRunLoop] runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.02]];
            CGEventPost(kCGHIDEventTap, keyDown);
            [[NSRunLoop currentRunLoop] runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.02]];
            CGEventPost(kCGHIDEventTap, keyUp);
            [[NSRunLoop currentRunLoop] runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.02]];
            CGEventPost(kCGHIDEventTap, cmdUp);
            pasted = YES;
        }
        if (cmdDown) CFRelease(cmdDown);
        if (keyDown) CFRelease(keyDown);
        if (keyUp) CFRelease(keyUp);
        if (cmdUp) CFRelease(cmdUp);
        if (source) CFRelease(source);
        [[NSRunLoop currentRunLoop] runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.30]];
        if (pasted && pb.changeCount == markedCount) {
            cfRestorePasteboard(pb, previous);
        }
    }
    return pasted;
}

@implementation CFMenubarController

- (instancetype)init {
    self = [super init];
    if (!self) return nil;
    _workerQueue = dispatch_queue_create("dev.cuttlefish.menubar.worker", DISPATCH_QUEUE_SERIAL);
    _openWindows = @[];
    _installedApps = @[];
    return self;
}

- (void)applicationDidFinishLaunching:(NSNotification *)note {
    (void)note;
    self.statusItem = [[NSStatusBar systemStatusBar] statusItemWithLength:NSVariableStatusItemLength];
    self.statusItem.autosaveName = @"CuttlefishMenubar";
    self.statusItem.visible = YES;
    self.menu = [[NSMenu alloc] initWithTitle:@"Cuttlefish"];
    self.menu.autoenablesItems = NO;
    self.menu.delegate = self;
    self.statusItem.menu = self.menu;
    [self updateStatusButton];
    [self rebuildMenu];
    [self registerGlobalHotKey];
    [[[NSWorkspace sharedWorkspace] notificationCenter] addObserver:self
                                                           selector:@selector(hostDidWake:)
                                                               name:NSWorkspaceDidWakeNotification
                                                             object:nil];
    [self refreshState];
    self.pollTimer = [NSTimer scheduledTimerWithTimeInterval:8.0
                                                      target:self
                                                    selector:@selector(refreshState)
                                                    userInfo:nil
                                                     repeats:YES];
}

- (void)registerGlobalHotKey {
    EventTypeSpec eventType;
    eventType.eventClass = kEventClassKeyboard;
    eventType.eventKind = kEventHotKeyPressed;
    InstallApplicationEventHandler(&HotKeyHandler, 1, &eventType, NULL, NULL);
    EventHotKeyID hotKeyID;
    hotKeyID.signature = 'CFIM';
    hotKeyID.id = 1;
    // Ctrl + Option + I (kVK_ANSI_I = 34)
    RegisterEventHotKey(34, controlKey | optionKey, hotKeyID, GetApplicationEventTarget(), 0, &_hotKeyRef);
}

- (NSDictionary *)runCfctlJSON:(NSArray<NSString *> *)extraArgs timeout:(NSTimeInterval)timeout {
    NSTask *task = [NSTask new];
    task.executableURL = [NSURL fileURLWithPath:gPythonExe];
    NSMutableArray<NSString *> *args = [NSMutableArray arrayWithArray:@[
        @"-B", gCfctlPath, @"--json",
        @"--timeout", [NSString stringWithFormat:@"%.0f", timeout],
        @"--device", gDeviceName
    ]];
    [args addObjectsFromArray:extraArgs];
    task.arguments = args;
    NSMutableDictionary<NSString *, NSString *> *env =
        [[NSProcessInfo processInfo].environment mutableCopy];
    if (gExtraEnv.count > 0) {
        [gExtraEnv enumerateKeysAndObjectsUsingBlock:^(NSString *key, NSString *val, BOOL *stop) {
            (void)stop;
            if (key.length > 0 && val.length > 0 && env[key].length == 0) {
                env[key] = val;
            }
        }];
    }
    env[@"PATH"] = mergedSearchPath(env[@"PATH"], gExtraPath);
    task.environment = env;
    NSPipe *outPipe = [NSPipe pipe];
    task.standardOutput = outPipe;
    task.standardError = [NSFileHandle fileHandleWithNullDevice];
    NSError *err = nil;
    if (![task launchAndReturnError:&err]) {
        return @{@"ok": @NO, @"error": err.localizedDescription ?: @"launch failed"};
    }
    NSData *data = [[outPipe fileHandleForReading] readDataToEndOfFile];
    [task waitUntilExit];
    if (data.length == 0) {
        return @{@"ok": @NO, @"error": @"empty output"};
    }
    id parsed = [NSJSONSerialization JSONObjectWithData:data options:0 error:nil];
    if ([parsed isKindOfClass:[NSDictionary class]]) {
        return (NSDictionary *)parsed;
    }
    return @{@"ok": @NO, @"error": @"invalid json"};
}

- (void)updateStatusButton {
    NSStatusBarButton *button = self.statusItem.button;
    if (!button) return;
    NSString *symbolName = self.deviceOnline ? @"iphone" : @"iphone.slash";
    NSImage *img = [NSImage imageWithSystemSymbolName:symbolName accessibilityDescription:@"Cuttlefish Android"];
    if (img) {
        [img setTemplate:YES];
        button.image = img;
        button.imagePosition = NSImageLeft;
    }
    if (self.busyAction) {
        button.title = @" …";
    } else if (self.deviceOnline && self.openWindows.count > 0) {
        button.title = [NSString stringWithFormat:@" %lu", (unsigned long)self.openWindows.count];
    } else {
        button.title = @"";
    }
    button.toolTip = [NSString stringWithFormat:@"Cuttlefish (%@) · %@ · 快捷中文输入 ⌃⌥I",
                      gDeviceName, self.deviceOnline ? @"在线" : @"已关机"];
}

- (void)hostDidWake:(NSNotification *)note {
    (void)note;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(2.0 * NSEC_PER_SEC)), self.workerQueue, ^{
        if (self.deviceRunning) {
            [self runCfctlJSON:@[@"device", @"wait"] timeout:25];
        }
        dispatch_async(dispatch_get_main_queue(), ^{
            [self refreshState];
        });
    });
}

- (void)refreshState {
    if (self.refreshing) return;
    self.refreshing = YES;
    dispatch_async(self.workerQueue, ^{
        NSDictionary *doc = [self runCfctlJSON:@[@"doctor"] timeout:15];
        BOOL online = NO, running = NO, net = NO;
        if ([doc[@"ok"] boolValue] && [doc[@"result"] isKindOfClass:[NSDictionary class]]) {
            NSDictionary *res = doc[@"result"];
            online = [res[@"boot_completed"] boolValue];
            running = [res[@"qemu"] boolValue];
            net = [res[@"network"] boolValue];
        }
        NSArray *wins = @[];
        NSArray *apps = self.installedApps;
        if (running) {
            NSDictionary *wres = [self runCfctlJSON:@[@"window", @"status"] timeout:10];
            if ([wres[@"ok"] boolValue] && [wres[@"result"] isKindOfClass:[NSArray class]]) {
                wins = wres[@"result"];
            }
        }
        if (online) {
            NSDictionary *ares = [self runCfctlJSON:@[@"window", @"list"] timeout:10];
            if ([ares[@"ok"] boolValue] && [ares[@"result"] isKindOfClass:[NSArray class]]) {
                apps = ares[@"result"];
            }
        } else {
            apps = @[];
        }
        dispatch_async(dispatch_get_main_queue(), ^{
            BOOL changed = (self.deviceOnline != online || self.deviceRunning != running ||
                            self.networkEnabled != net ||
                            ![self.openWindows isEqualToArray:wins] ||
                            ![self.installedApps isEqualToArray:apps]);
            self.deviceOnline = online;
            self.deviceRunning = running;
            self.networkEnabled = net;
            self.openWindows = wins;
            self.installedApps = apps;
            self.refreshing = NO;
            [self updateStatusButton];
            if (changed) {
                if (self.menuOpen) {
                    self.pendingRebuild = YES;
                } else {
                    [self rebuildMenu];
                }
            }
        });
    });
}

- (void)runBackgroundAction:(NSString *)label args:(NSArray<NSString *> *)args timeout:(NSTimeInterval)timeout {
    if (self.busyAction) return;
    self.busyAction = YES;
    self.busyMessage = label;
    [self updateStatusButton];
    [self rebuildMenu];
    dispatch_async(self.workerQueue, ^{
        NSDictionary *res = [self runCfctlJSON:args timeout:timeout];
        BOOL ok = [res[@"ok"] boolValue];
        NSString *errMsg = ok ? nil : (res[@"error"] ?: @"操作失败");
        dispatch_async(dispatch_get_main_queue(), ^{
            self.busyAction = NO;
            self.busyMessage = nil;
            if (!ok && errMsg.length > 0) {
                NSAlert *alert = [NSAlert new];
                alert.messageText = label;
                alert.informativeText = errMsg;
                [NSApp activateIgnoringOtherApps:YES];
                [alert runModal];
            }
            [self refreshState];
        });
    });
}

- (void)startWithNetwork:(id)sender {
    (void)sender;
    [self runBackgroundAction:@"正在启动 Android（外网）…"
                         args:@[@"device", @"start", @"--app-windows", @"--network"]
                      timeout:240];
}

- (void)startOffline:(id)sender {
    (void)sender;
    [self runBackgroundAction:@"正在启动 Android（离线）…"
                         args:@[@"device", @"start", @"--app-windows"]
                      timeout:240];
}

- (void)stopDevice:(id)sender {
    (void)sender;
    [self runBackgroundAction:@"正在正常关机…" args:@[@"device", @"stop"] timeout:90];
}

- (void)openAppWindow:(NSMenuItem *)sender {
    NSString *pkg = sender.representedObject;
    if (pkg.length == 0) return;
    NSMutableArray<NSString *> *args = [NSMutableArray arrayWithArray:@[@"window", @"open", @"--detach"]];
    if (self.audioEnabled) [args addObject:@"--audio"];
    [args addObject:pkg];
    [self runBackgroundAction:[NSString stringWithFormat:@"正在打开 %@…", pkg] args:args timeout:30];
}

- (void)focusWindowItem:(NSMenuItem *)sender {
    NSString *pkg = sender.representedObject;
    if (pkg.length == 0) return;
    [self runBackgroundAction:[NSString stringWithFormat:@"正在聚焦 %@…", pkg]
                         args:@[@"window", @"open", @"--detach", pkg]
                      timeout:15];
}

- (void)closeWindowItem:(NSMenuItem *)sender {
    NSString *pkg = sender.representedObject;
    if (pkg.length == 0) return;
    [self runBackgroundAction:[NSString stringWithFormat:@"正在关闭 %@…", pkg]
                         args:@[@"window", @"close", pkg]
                      timeout:15];
}

- (void)openLauncher:(id)sender {
    (void)sender;
    dispatch_async(self.workerQueue, ^{
        [self runCfctlJSON:@[@"window", @"launcher"] timeout:120];
        dispatch_async(dispatch_get_main_queue(), ^{
            [self refreshState];
        });
    });
}

- (BOOL)panel:(id)sender shouldEnableURL:(NSURL *)url {
    (void)sender;
    NSNumber *isDir = nil;
    if ([url getResourceValue:&isDir forKey:NSURLIsDirectoryKey error:nil] && isDir.boolValue) {
        return YES;
    }
    return [url.pathExtension.lowercaseString isEqualToString:@"apk"];
}

- (void)installAPK:(id)sender {
    (void)sender;
    if (self.busyAction || !self.deviceOnline) return;
    NSOpenPanel *panel = [NSOpenPanel openPanel];
    panel.title = @"选择要安装的 APK";
    panel.prompt = @"安装";
    panel.canChooseFiles = YES;
    panel.canChooseDirectories = NO;
    panel.allowsMultipleSelection = YES;
    panel.delegate = self;
    [NSApp activateIgnoringOtherApps:YES];
    if ([panel runModal] != NSModalResponseOK) return;
    NSMutableArray<NSString *> *paths = [NSMutableArray array];
    for (NSURL *url in panel.URLs) {
        if ([url.pathExtension.lowercaseString isEqualToString:@"apk"] && url.path.length > 0) {
            [paths addObject:url.path];
        }
    }
    if (paths.count == 0) {
        NSAlert *alert = [NSAlert new];
        alert.messageText = @"未选择有效的 APK 文件";
        alert.informativeText = @"请选择一个或多个 .apk 文件。";
        [NSApp activateIgnoringOtherApps:YES];
        [alert runModal];
        return;
    }
    NSMutableArray<NSString *> *args = [NSMutableArray arrayWithArray:@[@"app", @"install"]];
    [args addObjectsFromArray:paths];
    NSString *label = paths.count == 1
        ? [NSString stringWithFormat:@"正在安装 %@…", paths.firstObject.lastPathComponent]
        : [NSString stringWithFormat:@"正在安装 %lu 个 APK…", (unsigned long)paths.count];
    self.busyAction = YES;
    self.busyMessage = label;
    [self updateStatusButton];
    [self rebuildMenu];
    dispatch_async(self.workerQueue, ^{
        NSDictionary *res = [self runCfctlJSON:args timeout:180];
        BOOL ok = [res[@"ok"] boolValue];
        NSString *errMsg = ok ? nil : (res[@"error"] ?: @"APK 安装失败");
        dispatch_async(dispatch_get_main_queue(), ^{
            self.busyAction = NO;
            self.busyMessage = nil;
            [self refreshState];
            NSAlert *alert = [NSAlert new];
            if (ok) {
                alert.messageText = @"APK 安装完成";
                alert.informativeText = paths.count == 1
                    ? [NSString stringWithFormat:@"已安装 %@，可在菜单栏「打开应用」中启动。", paths.firstObject.lastPathComponent]
                    : [NSString stringWithFormat:@"已安装 %lu 个 APK 文件，可在菜单栏「打开应用」中启动。", (unsigned long)paths.count];
            } else {
                alert.messageText = @"APK 安装失败";
                alert.informativeText = errMsg;
            }
            [NSApp activateIgnoringOtherApps:YES];
            [alert runModal];
        });
    });
}

- (void)toggleAudio:(id)sender {
    (void)sender;
    self.audioEnabled = !self.audioEnabled;
    [self rebuildMenu];
}

- (void)pasteToSpecificPackage:(NSMenuItem *)sender {
    NSString *pkg = sender.representedObject;
    for (NSDictionary *row in self.openWindows) {
        if ([row[@"package"] isEqualToString:pkg]) {
            [self promptAndPasteToRecord:row];
            return;
        }
    }
}

- (void)triggerQuickPaste:(id)sender {
    (void)sender;
    pid_t frontPid = [NSWorkspace sharedWorkspace].frontmostApplication.processIdentifier;
    NSDictionary *target = nil;
    for (NSDictionary *row in self.openWindows) {
        if ([row[@"pid"] intValue] == frontPid) {
            target = row;
            break;
        }
    }
    if (!target && self.openWindows.count > 0) {
        target = self.openWindows.firstObject;
    }
    if (!target) {
        NSAlert *alert = [NSAlert new];
        alert.messageText = @"暂无已打开的 Android 应用窗口";
        alert.informativeText = @"请先从菜单栏打开一个 Android 应用窗口，再按 ⌃⌥I 发送中文。";
        [NSApp activateIgnoringOtherApps:YES];
        [alert runModal];
        return;
    }
    [self promptAndPasteToRecord:target];
}

- (void)promptAndPasteToRecord:(NSDictionary *)record {
    NSString *pkg = record[@"package"] ?: @"";
    pid_t pid = (pid_t)[record[@"pid"] intValue];
    NSString *title = [NSString stringWithFormat:@"%@ · %@", gDeviceName, pkg];

    NSAlert *alert = [NSAlert new];
    alert.messageText = [NSString stringWithFormat:@"发送中文 / 文本 → %@", pkg];
    alert.informativeText = @"使用系统输入法输入后按 Enter，将通过剪贴板秒速粘贴至目标 Android 输入框。";
    [alert addButtonWithTitle:@"粘贴发送"];
    [alert addButtonWithTitle:@"取消"];
    NSTextField *field = [[NSTextField alloc] initWithFrame:NSMakeRect(0, 0, 380, 28)];
    field.placeholderString = @"输入中文、英文或 Emoji…";
    alert.accessoryView = field;
    alert.window.title = @"Android 快捷输入";
    [alert.window setInitialFirstResponder:field];
    [NSApp activateIgnoringOtherApps:YES];
    if ([alert runModal] != NSAlertFirstButtonReturn) return;
    NSString *text = field.stringValue;
    if (text.length == 0) return;

    if ([record[@"paused"] boolValue]) {
        // 先经由 cfctl 唤醒被最小化挂起的窗口
        dispatch_sync(self.workerQueue, ^{
            [self runCfctlJSON:@[@"window", @"open", @"--detach", pkg] timeout:10];
        });
    }
    BOOL pasted = pasteStringToWindow(pid, title, text);
    if (!pasted && !AXIsProcessTrusted()) {
        NSAlert *hint = [NSAlert new];
        hint.messageText = @"文本已复制到剪贴板";
        hint.informativeText = @"未授予辅助功能权限，请在目标 Android 窗口中按 ⌘V 粘贴（授予权限后可自动粘贴）。";
        [NSApp activateIgnoringOtherApps:YES];
        [hint runModal];
    }
}

- (void)rebuildMenu {
    [self.menu removeAllItems];
    NSString *statusText = self.busyAction
        ? (self.busyMessage ?: @"执行中…")
        : (self.deviceOnline
            ? (self.networkEnabled ? @"在线 · 外网已开启" : @"在线 · 离线模式")
            : (self.deviceRunning ? @"启动中…" : @"已关机"));
    NSMenuItem *header = [[NSMenuItem alloc] initWithTitle:[NSString stringWithFormat:@"%@ · %@", gDeviceName, statusText]
                                                    action:nil
                                             keyEquivalent:@""];
    header.enabled = NO;
    [self.menu addItem:header];
    [self.menu addItem:[NSMenuItem separatorItem]];

    if (!self.deviceRunning) {
        NSMenuItem *startNet = [[NSMenuItem alloc] initWithTitle:@"启动 Android（独立窗口 + 外网）"
                                                          action:@selector(startWithNetwork:)
                                                   keyEquivalent:@""];
        startNet.target = self;
        startNet.enabled = !self.busyAction;
        [self.menu addItem:startNet];

        NSMenuItem *startOff = [[NSMenuItem alloc] initWithTitle:@"启动 Android（仅离线独立窗口）"
                                                          action:@selector(startOffline:)
                                                   keyEquivalent:@""];
        startOff.target = self;
        startOff.enabled = !self.busyAction;
        [self.menu addItem:startOff];
    } else {
        NSMenuItem *quickInput = [[NSMenuItem alloc] initWithTitle:@"发送中文 / 文本到窗口… (⌃⌥I)"
                                                            action:@selector(triggerQuickPaste:)
                                                     keyEquivalent:@""];
        quickInput.target = self;
        quickInput.enabled = self.openWindows.count > 0;
        [self.menu addItem:quickInput];

        NSMenuItem *openSub = [[NSMenuItem alloc] initWithTitle:@"打开应用" action:nil keyEquivalent:@""];
        NSMenu *appsMenu = [[NSMenu alloc] initWithTitle:@"打开应用"];
        NSMenuItem *searchItem = [[NSMenuItem alloc] initWithTitle:@"搜索并打开应用…"
                                                            action:@selector(openLauncher:)
                                                     keyEquivalent:@""];
        searchItem.target = self;
        [appsMenu addItem:searchItem];
        if (self.installedApps.count > 0) {
            [appsMenu addItem:[NSMenuItem separatorItem]];
            for (NSString *pkg in self.installedApps) {
                NSMenuItem *item = [[NSMenuItem alloc] initWithTitle:shortPackageLabel(pkg)
                                                              action:@selector(openAppWindow:)
                                                       keyEquivalent:@""];
                item.target = self;
                item.representedObject = pkg;
                [appsMenu addItem:item];
            }
        }
        openSub.submenu = appsMenu;
        openSub.enabled = self.deviceOnline && !self.busyAction;
        [self.menu addItem:openSub];

        NSMenuItem *installApkItem = [[NSMenuItem alloc] initWithTitle:@"安装 APK…"
                                                                action:@selector(installAPK:)
                                                         keyEquivalent:@""];
        installApkItem.target = self;
        installApkItem.enabled = self.deviceOnline && !self.busyAction;
        [self.menu addItem:installApkItem];

        [self.menu addItem:[NSMenuItem separatorItem]];
        NSString *winHeader = [NSString stringWithFormat:@"已打开窗口 (%lu)", (unsigned long)self.openWindows.count];
        NSMenuItem *wh = [[NSMenuItem alloc] initWithTitle:winHeader action:nil keyEquivalent:@""];
        wh.enabled = NO;
        [self.menu addItem:wh];
        for (NSDictionary *row in self.openWindows) {
            NSString *pkg = row[@"package"] ?: @"";
            BOOL paused = [row[@"paused"] boolValue];
            NSString *slot = [row[@"placement"] isKindOfClass:[NSString class]] ? row[@"placement"] : @"";
            NSString *badge = paused ? @"◐" : @"●";
            NSString *suffix = paused ? @"已挂起" : @"运行中";
            NSString *label = slot.length > 0
                ? [NSString stringWithFormat:@"%@ %@ [%@ · %@]", badge, pkg, slot, suffix]
                : [NSString stringWithFormat:@"%@ %@ [%@]", badge, pkg, suffix];
            NSMenuItem *wItem = [[NSMenuItem alloc] initWithTitle:label
                                                           action:@selector(focusWindowItem:)
                                                    keyEquivalent:@""];
            wItem.target = self;
            wItem.representedObject = pkg;
            NSMenu *sub = [[NSMenu alloc] initWithTitle:pkg];
            NSMenuItem *f = [[NSMenuItem alloc] initWithTitle:@"聚焦窗口" action:@selector(focusWindowItem:) keyEquivalent:@""];
            f.target = self;
            f.representedObject = pkg;
            NSMenuItem *p = [[NSMenuItem alloc] initWithTitle:@"发送中文到此窗口…" action:@selector(pasteToSpecificPackage:) keyEquivalent:@""];
            p.target = self;
            p.representedObject = pkg;
            NSMenuItem *c = [[NSMenuItem alloc] initWithTitle:@"关闭窗口" action:@selector(closeWindowItem:) keyEquivalent:@""];
            c.target = self;
            c.representedObject = pkg;
            [sub addItem:f];
            [sub addItem:p];
            [sub addItem:[NSMenuItem separatorItem]];
            [sub addItem:c];
            wItem.submenu = sub;
            [self.menu addItem:wItem];
        }

        [self.menu addItem:[NSMenuItem separatorItem]];
        NSMenuItem *audioItem = [[NSMenuItem alloc] initWithTitle:@"新窗口启用音频转发"
                                                           action:@selector(toggleAudio:)
                                                    keyEquivalent:@""];
        audioItem.target = self;
        audioItem.state = self.audioEnabled ? NSControlStateValueOn : NSControlStateValueOff;
        [self.menu addItem:audioItem];

        NSMenuItem *stopItem = [[NSMenuItem alloc] initWithTitle:@"正常关机"
                                                          action:@selector(stopDevice:)
                                                   keyEquivalent:@""];
        stopItem.target = self;
        stopItem.enabled = !self.busyAction;
        [self.menu addItem:stopItem];
    }

    [self.menu addItem:[NSMenuItem separatorItem]];
    NSMenuItem *refresh = [[NSMenuItem alloc] initWithTitle:@"刷新状态"
                                                     action:@selector(refreshState)
                                              keyEquivalent:@"r"];
    refresh.target = self;
    [self.menu addItem:refresh];

    NSMenuItem *quit = [[NSMenuItem alloc] initWithTitle:@"退出菜单栏"
                                                  action:@selector(terminate:)
                                           keyEquivalent:@"q"];
    quit.target = NSApp;
    [self.menu addItem:quit];
}

- (void)menuWillOpen:(NSMenu *)menu {
    (void)menu;
    self.menuOpen = YES;
    [self refreshState];
}

- (void)menuDidClose:(NSMenu *)menu {
    (void)menu;
    self.menuOpen = NO;
    if (self.pendingRebuild) {
        self.pendingRebuild = NO;
        [self rebuildMenu];
    }
}

@end

int main(int argc, char **argv) {
    @autoreleasepool {
        NSMutableArray<NSString *> *positional = [NSMutableArray array];
        for (int i = 1; i < argc; ++i) {
            NSString *arg = @(argv[i]);
            if ([arg hasPrefix:@"-psn_"]) continue;
            [positional addObject:arg];
        }
        NSDictionary *cfg = loadBundleConfig();
        if ([cfg[@"path"] isKindOfClass:[NSString class]]) {
            gExtraPath = cfg[@"path"];
        }
        if ([cfg[@"env"] isKindOfClass:[NSDictionary class]]) {
            NSMutableDictionary<NSString *, NSString *> *extra = [NSMutableDictionary dictionary];
            [(NSDictionary *)cfg[@"env"] enumerateKeysAndObjectsUsingBlock:^(id k, id v, BOOL *stop) {
                (void)stop;
                if ([k isKindOfClass:[NSString class]] && [v isKindOfClass:[NSString class]]) {
                    extra[k] = v;
                }
            }];
            gExtraEnv = extra;
        }
        if (positional.count == 3) {
            gPythonExe = positional[0];
            gCfctlPath = positional[1];
            gDeviceName = positional[2];
        } else if (positional.count == 0 &&
                   [cfg[@"python"] isKindOfClass:[NSString class]] &&
                   [cfg[@"cfctl"] isKindOfClass:[NSString class]] &&
                   [cfg[@"device"] isKindOfClass:[NSString class]]) {
            gPythonExe = cfg[@"python"];
            gCfctlPath = cfg[@"cfctl"];
            gDeviceName = cfg[@"device"];
            NSString *bundleId = [NSBundle mainBundle].bundleIdentifier;
            if (bundleId.length > 0) {
                pid_t myPid = [NSProcessInfo processInfo].processIdentifier;
                for (NSRunningApplication *app in [NSRunningApplication runningApplicationsWithBundleIdentifier:bundleId]) {
                    if (app.processIdentifier != myPid && !app.terminated) {
                        return 0;
                    }
                }
            }
        } else {
            fprintf(stderr, "用法: Cuttlefish <python> <cfctl.py> <device>（或通过 Cuttlefish.app 内置配置启动）\n");
            return 2;
        }
        [NSApplication sharedApplication];
        [NSApp setActivationPolicy:NSApplicationActivationPolicyAccessory];
        gController = [CFMenubarController new];
        NSApp.delegate = gController;
        [NSApp run];
    }
    return 0;
}
