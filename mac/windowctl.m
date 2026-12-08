#import <AppKit/AppKit.h>
#import <ApplicationServices/ApplicationServices.h>

@interface AppFilter : NSObject <NSSearchFieldDelegate>
@property(copy) NSArray<NSString *> *packages;
@property(strong) NSPopUpButton *choices;
@property(strong) NSAlert *alert;
- (void)filter:(NSString *)query;
@end
@implementation AppFilter
- (void)filter:(NSString *)query {
    NSString *previous = self.choices.titleOfSelectedItem;
    [self.choices removeAllItems];
    for (NSString *package in self.packages) {
        if (query.length == 0 || [package localizedCaseInsensitiveContainsString:query])
            [self.choices addItemWithTitle:package];
    }
    if (previous) [self.choices selectItemWithTitle:previous];
    BOOL enabled = self.choices.numberOfItems > 0;
    self.alert.buttons[0].enabled = enabled;
    self.alert.buttons[1].enabled = enabled;
}
- (void)controlTextDidChange:(NSNotification *)n {
    [self filter:[n.object stringValue]];
}
@end

static int chooseApp(int argc, char **argv) {
    if (argc < 5) return 2;
    [NSApplication sharedApplication];
    [NSApp setActivationPolicy:NSApplicationActivationPolicyRegular];
    [NSApp finishLaunching];
    NSAlert *alert = [NSAlert new];
    alert.messageText = @"Android 应用";
    [alert addButtonWithTitle:@"打开独立窗口"];
    [alert addButtonWithTitle:@"在主显示器打开"];
    [alert addButtonWithTitle:@"取消"];
    NSView *view = [[NSView alloc] initWithFrame:NSMakeRect(0,0,380,64)];
    NSSearchField *search = [[NSSearchField alloc] initWithFrame:NSMakeRect(0,36,380,26)];
    search.placeholderString = @"搜索包名";
    search.stringValue = @(argv[2]);
    NSPopUpButton *choices = [[NSPopUpButton alloc] initWithFrame:NSMakeRect(0,0,380,28) pullsDown:NO];
    NSMutableArray *packages = [NSMutableArray array];
    for (int i=4; i<argc; i++) [packages addObject:@(argv[i])];
    __attribute__((objc_precise_lifetime)) AppFilter *filter = [AppFilter new];
    filter.packages = packages;
    filter.choices = choices;
    filter.alert = alert;
    search.delegate = filter;
    [filter filter:search.stringValue];
    [view addSubview:search];
    [view addSubview:choices];
    alert.accessoryView = view;
    alert.window.title = @"Android 应用";
    [alert.window setInitialFirstResponder:search];
    if (!strcmp(argv[3],"main")) alert.window.defaultButtonCell = alert.buttons[1].cell;
    [NSApp activateIgnoringOtherApps:YES];
    NSModalResponse button = [alert runModal];
    if (button == NSAlertFirstButtonReturn || button == NSAlertSecondButtonReturn) {
        printf("%s %s\n",button == NSAlertFirstButtonReturn ? "window" : "main",
               choices.titleOfSelectedItem.UTF8String);
    }
    search.delegate = nil;
    return 0;
}

static int editText(void) {
    [NSApplication sharedApplication];
    [NSApp setActivationPolicy:NSApplicationActivationPolicyRegular];
    [NSApp finishLaunching];
    NSData *bytes = [NSFileHandle.fileHandleWithStandardInput readDataToEndOfFile];
    NSString *original = [[NSString alloc] initWithData:bytes encoding:NSUTF8StringEncoding];
    if (!original) return 2;
    NSAlert *alert = [NSAlert new];
    alert.messageText = @"编辑 Android 输入框";
    [alert addButtonWithTitle:@"提交"];
    [alert addButtonWithTitle:@"取消"];
    NSTextField *field = [[NSTextField alloc] initWithFrame:NSMakeRect(0,0,360,28)];
    field.stringValue = original;
    alert.accessoryView = field;
    alert.window.title = alert.messageText;
    [alert.window setInitialFirstResponder:field];
    [NSApp activateIgnoringOtherApps:YES];
    if ([alert runModal] != NSAlertFirstButtonReturn) return 0;
    NSData *answer = [NSJSONSerialization dataWithJSONObject:@{@"text":field.stringValue}
        options:0 error:nil];
    [NSFileHandle.fileHandleWithStandardOutput writeData:answer];
    return 0;
}

static BOOL hasWindowInList(pid_t pid, CGWindowListOption options) {
    NSArray *windows = CFBridgingRelease(CGWindowListCopyWindowInfo(options, kCGNullWindowID));
    for (NSDictionary *window in windows) {
        if ([window[(id)kCGWindowOwnerPID] intValue] == pid &&
            [window[(id)kCGWindowLayer] intValue] == 0) return YES;
    }
    return NO;
}

static BOOL axWindowMinimized(pid_t pid, const char *title) {
    if (!AXIsProcessTrusted()) return NO;
    AXUIElementRef element = AXUIElementCreateApplication(pid);
    CFTypeRef windows = NULL;
    BOOL minimized = NO;
    if (AXUIElementCopyAttributeValue(element, kAXWindowsAttribute, &windows) == kAXErrorSuccess) {
        for (id item in (__bridge NSArray *)windows) {
            AXUIElementRef w = (__bridge AXUIElementRef)item;
            CFTypeRef value = NULL;
            if (AXUIElementCopyAttributeValue(w, kAXTitleAttribute, &value) != kAXErrorSuccess) continue;
            BOOL match = [(__bridge NSString *)value isEqualToString:@(title)];
            CFRelease(value);
            if (!match) continue;
            CFTypeRef state = NULL;
            if (AXUIElementCopyAttributeValue(w, kAXMinimizedAttribute, &state) == kAXErrorSuccess) {
                minimized = CFEqual(state, kCFBooleanTrue);
                CFRelease(state);
            }
            break;
        }
        CFRelease(windows);
    }
    CFRelease(element);
    return minimized;
}

// 只聚焦已核对进程中的指定窗口。正常关闭使用应用自己的退出处理。
int main(int argc, char **argv) {
    @autoreleasepool {
        if (argc == 2 && !strcmp(argv[1], "desktop")) {
            NSScreen *screen = NSScreen.screens.firstObject;
            if (!screen) return 1;
            NSRect frame = screen.visibleFrame;
            printf("%.0f %.0f %.0f %.0f\n", NSMinX(frame), NSMaxY(screen.frame) - NSMaxY(frame),
                   NSWidth(frame), NSHeight(frame));
            return 0;
        }
        if (argc == 2 && !strcmp(argv[1],"edit")) return editText();
        if (argc > 1 && !strcmp(argv[1],"choose")) return chooseApp(argc,argv);
        if (argc != 4) return 2;
        char *end;
        long pid = strtol(argv[1], &end, 10);
        if (*end || pid <= 1 || pid > INT_MAX) return 2;
        if (!strcmp(argv[2],"visible")) {
            return hasWindowInList((pid_t)pid, kCGWindowListOptionOnScreenOnly) ? 0 : 1;
        }
        NSRunningApplication *app = [NSRunningApplication runningApplicationWithProcessIdentifier:(pid_t)pid];
        if (!strcmp(argv[2],"state")) {
            if (!app || app.terminated) {
                puts("gone");
                return 1;
            }
            if (axWindowMinimized((pid_t)pid, argv[3])) {
                puts("minimized");
                return 0;
            }
            if (hasWindowInList((pid_t)pid, kCGWindowListOptionOnScreenOnly)) {
                puts("visible");
                return 0;
            }
            if (hasWindowInList((pid_t)pid, kCGWindowListOptionAll)) {
                puts("minimized");
                return 0;
            }
            puts("none");
            return 0;
        }
        if (!app) return 1;
        if (!strcmp(argv[2],"close")) return [app terminate] ? 0 : 1;
        if (strcmp(argv[2],"focus")) return 2;
        [app activateWithOptions:0];
        if (AXIsProcessTrusted()) {
            AXUIElementRef element = AXUIElementCreateApplication((pid_t)pid);
            CFTypeRef windows = NULL;
            if (AXUIElementCopyAttributeValue(element,kAXWindowsAttribute,&windows)==kAXErrorSuccess) {
                for (id item in (__bridge NSArray *)windows) {
                    AXUIElementRef w = (__bridge AXUIElementRef)item;
                    CFTypeRef value = NULL;
                    if (AXUIElementCopyAttributeValue(w,kAXTitleAttribute,&value)!=kAXErrorSuccess) continue;
                    BOOL match = [(__bridge NSString *)value isEqualToString:@(argv[3])];
                    CFRelease(value);
                    if (!match) continue;
                    AXUIElementSetAttributeValue(w,kAXMinimizedAttribute,kCFBooleanFalse);
                    AXUIElementSetAttributeValue(element,kAXFrontmostAttribute,kCFBooleanTrue);
                    AXUIElementPerformAction(w,kAXRaiseAction);
                    break;
                }
                CFRelease(windows);
            }
            CFRelease(element);
        }
        for (int i=0; i<30; ++i) {
            if ([NSWorkspace sharedWorkspace].frontmostApplication.processIdentifier == pid) return 0;
            [[NSRunLoop currentRunLoop] runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.05]];
        }
        fprintf(stderr,"目标窗口未获得焦点，请检查 macOS 辅助功能权限\n");
        return 1;
    }
}
