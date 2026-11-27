// 只向 PID 和标题同时匹配的测试窗口发送操作。
#import <AppKit/AppKit.h>
#import <ApplicationServices/ApplicationServices.h>

static id readAttribute(AXUIElementRef element, CFStringRef key) {
    CFTypeRef result = NULL;
    AXUIElementCopyAttributeValue(element, key, &result);
    return CFBridgingRelease(result);
}

static BOOL pressButton(AXUIElementRef element, NSString *title) {
    if ([readAttribute(element,kAXRoleAttribute) isEqual:@"AXButton"] &&
        [readAttribute(element,kAXTitleAttribute) isEqual:title]) {
        return AXUIElementPerformAction(element,kAXPressAction)==kAXErrorSuccess;
    }
    for (id child in readAttribute(element,kAXChildrenAttribute)) {
        if (pressButton((__bridge AXUIElementRef)child,title)) return YES;
    }
    return NO;
}

static BOOL setField(AXUIElementRef element, NSString *text) {
    if ([readAttribute(element,kAXRoleAttribute) isEqual:@"AXTextField"]) {
        return AXUIElementSetAttributeValue(element,kAXValueAttribute,(__bridge CFStringRef)text)==kAXErrorSuccess;
    }
    for (id child in readAttribute(element,kAXChildrenAttribute)) {
        if (setField((__bridge AXUIElementRef)child,text)) return YES;
    }
    return NO;
}

static void postKey(pid_t pid, CGKeyCode code, CGEventFlags flags) {
    for (int i=0; i<2; i++) {
        CGEventRef event = CGEventCreateKeyboardEvent(NULL,code,i==0);
        CGEventSetFlags(event,flags);
        CGEventPostToPid(pid,event);
        CFRelease(event);
        [NSThread sleepForTimeInterval:.04];
    }
}

int main(int argc, char **argv) {
    @autoreleasepool {
        if (!AXIsProcessTrusted()) {
            fprintf(stderr, "操作测试窗口需要 macOS 辅助功能权限\n");
            return 77;
        }
        if (argc == 2 && !strcmp(argv[1], "--check")) return 0;
        if (argc != 4) return 2;
        char *end = NULL;
        long pid = strtol(argv[1], &end, 10);
        if (*end || pid <= 1 || pid > INT_MAX) return 2;
        NSString *title = [NSString stringWithUTF8String:argv[2]];
        NSString *action = [NSString stringWithUTF8String:argv[3]];
        id application = CFBridgingRelease(AXUIElementCreateApplication((pid_t)pid));
        for (id item in readAttribute((__bridge AXUIElementRef)application, kAXWindowsAttribute)) {
            AXUIElementRef window = (__bridge AXUIElementRef)item;
            if ([action isEqual:@"ime-confirm"] || [action isEqual:@"ime-cancel"]) {
                [[NSRunningApplication runningApplicationWithProcessIdentifier:(pid_t)pid] activateWithOptions:0];
                AXUIElementSetAttributeValue((__bridge AXUIElementRef)application,kAXFrontmostAttribute,kCFBooleanTrue);
                AXUIElementPerformAction(window,kAXRaiseAction);
                for (int i=0;i<20 && [NSWorkspace sharedWorkspace].frontmostApplication.processIdentifier!=pid;i++)
                    [NSThread sleepForTimeInterval:.05];
                if ([NSWorkspace sharedWorkspace].frontmostApplication.processIdentifier != pid) return 1;
                postKey((pid_t)pid,0,kCGEventFlagMaskCommand);
                CGKeyCode keys[] = {45,34,4,0,31}; // n i h a o
                for (int k=0; k<5; k++) postKey((pid_t)pid,keys[k],0);
                [NSThread sleepForTimeInterval:.3];
                BOOL confirm = [action isEqual:@"ime-confirm"];
                postKey((pid_t)pid,confirm ? 49 : 53,0);
                [NSThread sleepForTimeInterval:.2];
                return !pressButton(window,confirm ? @"提交" : @"取消");
            }
            if ([action isEqual:@"submit-unicode"] || [action isEqual:@"cancel-unicode"]) {
                BOOL submit = [action isEqual:@"submit-unicode"];
                if (!setField(window,submit ? @"窗口中文🙂" : @"取消后的测试文本")) return 1;
                return !pressButton(window,submit ? @"提交" : @"取消");
            }
            if ([action isEqual:@"choose-main"] || [action isEqual:@"choose-window"]) {
                return !pressButton(window,[action isEqual:@"choose-main"] ? @"在主显示器打开" : @"打开独立窗口");
            }
            if (![readAttribute(window, kAXTitleAttribute) isEqual:title]) continue;
            if ([action isEqual:@"close"]) {
                id button = readAttribute(window, kAXCloseButtonAttribute);
                return !button || AXUIElementPerformAction((__bridge AXUIElementRef)button,
                                                          kAXPressAction) != kAXErrorSuccess;
            }
            if ([action isEqual:@"resize"] || [action isEqual:@"landscape"]) {
                CGSize size = [action isEqual:@"landscape"] ? CGSizeMake(640, 480) : CGSizeMake(480, 640);
                id value = CFBridgingRelease(AXValueCreate(kAXValueCGSizeType, &size));
                return AXUIElementSetAttributeValue(window, kAXSizeAttribute,
                                                     (__bridge CFTypeRef)value) != kAXErrorSuccess;
            }
            if ([action isEqual:@"minimize"] || [action isEqual:@"restore"]) {
                return AXUIElementSetAttributeValue(window,kAXMinimizedAttribute,
                    [action isEqual:@"minimize"] ? kCFBooleanTrue : kCFBooleanFalse) != kAXErrorSuccess;
            }
            if ([action isEqual:@"space"]) {
                if ([NSWorkspace sharedWorkspace].frontmostApplication.processIdentifier != pid) return 1;
                for (int i=0; i<2; i++) {
                    CGEventRef e = CGEventCreateKeyboardEvent(NULL, 49, i==0);
                    CGEventPostToPid(pid, e);
                    CFRelease(e);
                    [NSThread sleepForTimeInterval:.05];
                }
                return 0;
            }
            BOOL scroll = [action isEqual:@"scroll"];
            if (!scroll && ![action isEqual:@"click"]) return 2;
            NSRunningApplication *target = [NSRunningApplication runningApplicationWithProcessIdentifier:pid];
            [target activateWithOptions:0];
            AXUIElementSetAttributeValue((__bridge AXUIElementRef)application, kAXFrontmostAttribute, kCFBooleanTrue);
            if (AXUIElementPerformAction(window, kAXRaiseAction) != kAXErrorSuccess) {
                fprintf(stderr, "无法前置测试窗口\n"); return 1;
            }
            for (int i = 0; i < 20 && !target.active; ++i) [NSThread sleepForTimeInterval:0.05];
            if (!target.active) { fprintf(stderr, "测试进程未取得前台焦点\n"); return 1; }
            NSArray *list = CFBridgingRelease(CGWindowListCopyWindowInfo(
                kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements, kCGNullWindowID));
            for (NSDictionary *info in list) {
                if ([info[(id)kCGWindowOwnerPID] intValue] != pid ||
                    ![info[(id)kCGWindowName] isEqual:title]) continue;
                CGRect bounds;
                if (!CGRectMakeWithDictionaryRepresentation(
                        (__bridge CFDictionaryRef)info[(id)kCGWindowBounds], &bounds)) return 1;
                CGPoint center = CGPointMake(CGRectGetMidX(bounds), CGRectGetMidY(bounds));
                int number = [info[(id)kCGWindowNumber] intValue];
                // 命中测试会排除鼠标穿透的透明窗口。
                id desktop = CFBridgingRelease(AXUIElementCreateSystemWide());
                AXUIElementRef hit = NULL;
                pid_t hitPID = 0;
                AXUIElementCopyElementAtPosition((__bridge AXUIElementRef)desktop, center.x, center.y, &hit);
                if (hit) { AXUIElementGetPid(hit, &hitPID); CFRelease(hit); }
                if (hitPID != pid) { fprintf(stderr, "点击位置属于其他进程\n"); return 1; }
                if (scroll) {
                    CGWarpMouseCursorPosition(center);
                    CGEventRef move=CGEventCreateMouseEvent(NULL,kCGEventMouseMoved,center,kCGMouseButtonLeft);
                    CGEventPost(kCGHIDEventTap,move);
                    CFRelease(move);
                    [NSThread sleepForTimeInterval:0.1];
                    for (int phase=0; phase<3; phase++) {
                        CGEventRef e=CGEventCreateScrollWheelEvent(NULL,kCGScrollEventUnitPixel,1,phase==2?0:60);
                        CGEventSetLocation(e,center);
                        CGEventSetIntegerValueField(e,kCGScrollWheelEventScrollPhase,
                            phase==0?kCGScrollPhaseBegan:phase==1?kCGScrollPhaseChanged:kCGScrollPhaseEnded);
                        CGEventPost(kCGHIDEventTap,e);
                        CFRelease(e);
                        [NSThread sleepForTimeInterval:0.08];
                    }
                    return 0;
                }
                CGEventType events[] = {kCGEventMouseMoved, kCGEventLeftMouseDown, kCGEventLeftMouseUp};
                for (int i = 0; i < 3; ++i) {
                    CGEventRef e = CGEventCreateMouseEvent(NULL, events[i], center, kCGMouseButtonLeft);
                    CGEventSetIntegerValueField(e, kCGMouseEventWindowUnderMousePointer, number);
                    CGEventSetIntegerValueField(e, kCGMouseEventWindowUnderMousePointerThatCanHandleThisEvent, number);
                    CGEventPost(kCGHIDEventTap, e);
                    CFRelease(e);
                    [NSThread sleepForTimeInterval:0.06];
                }
                return 0;
            }
        }
        fprintf(stderr, "未找到目标测试窗口\n");
        return 1;
    }
}
