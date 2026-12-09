#ifndef CF_PASTEBOARD_H
#define CF_PASTEBOARD_H

#import <AppKit/AppKit.h>

static BOOL cfPasteboardTypeIsPromised(NSPasteboardType type) {
    if ([type hasPrefix:@"com.apple.pasteboard.promised-file"]) return YES;
    if ([type isEqualToString:@"com.apple.NSFilePromiseItemMetaData"]) return YES;
    if ([type isEqualToString:@"Apple files promise pasteboard type"]) return YES;
    return NO;
}

static NSArray<NSArray<NSArray *> *> *cfSnapshotPasteboard(NSPasteboard *pb) {
    NSMutableArray<NSArray<NSArray *> *> *items = [NSMutableArray array];
    for (NSPasteboardItem *item in pb.pasteboardItems) {
        NSMutableArray<NSArray *> *entries = [NSMutableArray array];
        for (NSPasteboardType type in item.types) {
            if (cfPasteboardTypeIsPromised(type)) continue;
            NSData *data = [item dataForType:type];
            if (!data) continue;
            [entries addObject:@[type, [data copy]]];
        }
        if (entries.count > 0) {
            [items addObject:entries];
        }
    }
    return items;
}

static BOOL cfRestorePasteboard(NSPasteboard *pb, NSArray<NSArray<NSArray *> *> *snapshot) {
    [pb clearContents];
    if (snapshot.count == 0) return YES;
    NSMutableArray<NSPasteboardItem *> *restored = [NSMutableArray arrayWithCapacity:snapshot.count];
    for (NSArray<NSArray *> *entries in snapshot) {
        NSPasteboardItem *item = [NSPasteboardItem new];
        BOOL hasAny = NO;
        for (NSArray *pair in entries) {
            NSPasteboardType type = pair[0];
            NSData *data = pair[1];
            if ([item setData:data forType:type]) {
                hasAny = YES;
            }
        }
        if (hasAny) {
            [restored addObject:item];
        }
    }
    if (restored.count == 0) return YES;
    return [pb writeObjects:restored];
}

static NSInteger cfSetTemporaryPasteString(NSPasteboard *pb, NSString *text, BOOL markTransient) {
    [pb clearContents];
    NSPasteboardItem *item = [NSPasteboardItem new];
    [item setString:text forType:NSPasteboardTypeString];
    if (markTransient) {
        [item setData:[NSData data] forType:@"org.nspasteboard.TransientType"];
    }
    [pb writeObjects:@[item]];
    return pb.changeCount;
}

#endif
