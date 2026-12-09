from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import desktop_windows

ROOT = Path(__file__).resolve().parent.parent

HARNESS = r"""
#import <AppKit/AppKit.h>
#import "pasteboard.h"

#define CHECK(cond, msg) do { \
    if (!(cond)) { \
        fprintf(stderr, "FAIL: %s\n", msg); \
        return 1; \
    } \
} while (0)

int main(void) {
    @autoreleasepool {
        NSPasteboard *pb = [NSPasteboard pasteboardWithUniqueName];
        if (!pb) return 77;

        // 1. Empty clipboard round-trip
        [pb clearContents];
        NSArray *emptySnap = cfSnapshotPasteboard(pb);
        CHECK(emptySnap.count == 0, "empty snapshot count");
        cfSetTemporaryPasteString(pb, @"临时文本", YES);
        CHECK([[pb stringForType:NSPasteboardTypeString] isEqualToString:@"临时文本"], "temp string set");
        CHECK([pb dataForType:@"org.nspasteboard.TransientType"] != nil, "transient marker present");
        CHECK(cfRestorePasteboard(pb, emptySnap), "restore empty");
        CHECK(pb.pasteboardItems.count == 0, "restored clipboard is empty");

        // 2. Non-transient temporary paste string omits TransientType
        NSInteger countBefore = pb.changeCount;
        NSInteger marked = cfSetTemporaryPasteString(pb, @"手动粘贴", NO);
        CHECK(marked > countBefore, "changeCount incremented");
        CHECK(pb.changeCount == marked, "marked matches changeCount");
        CHECK([[pb stringForType:NSPasteboardTypeString] isEqualToString:@"手动粘贴"], "manual string set");
        CHECK([pb dataForType:@"org.nspasteboard.TransientType"] == nil, "no transient marker when false");

        // 3. Rich text (RTF + HTML + plain text) preserving bytes & type order
        NSData *rtfData = [@"{\\rtf1\\ansi Hello \\b Bold\\b0}" dataUsingEncoding:NSUTF8StringEncoding];
        NSData *htmlData = [@"<p>Hello <b>Bold</b></p>" dataUsingEncoding:NSUTF8StringEncoding];
        NSData *txtData = [@"Hello Bold" dataUsingEncoding:NSUTF8StringEncoding];
        NSPasteboardItem *rich = [NSPasteboardItem new];
        [rich setData:rtfData forType:NSPasteboardTypeRTF];
        [rich setData:htmlData forType:NSPasteboardTypeHTML];
        [rich setData:txtData forType:NSPasteboardTypeString];
        [pb clearContents];
        CHECK([pb writeObjects:@[rich]], "write rich item");

        NSArray<NSPasteboardType> *richBeforeTypes = [pb.pasteboardItems.firstObject.types copy];
        NSArray *richSnap = cfSnapshotPasteboard(pb);
        cfSetTemporaryPasteString(pb, @"中文🙂", YES);
        CHECK(cfRestorePasteboard(pb, richSnap), "restore rich item");
        CHECK(pb.pasteboardItems.count == 1, "rich item count");
        NSPasteboardItem *richOut = pb.pasteboardItems.firstObject;
        CHECK([[richOut dataForType:NSPasteboardTypeRTF] isEqualToData:rtfData], "rtf bytes preserved");
        CHECK([[richOut dataForType:NSPasteboardTypeHTML] isEqualToData:htmlData], "html bytes preserved");
        CHECK([[richOut dataForType:NSPasteboardTypeString] isEqualToData:txtData], "plain bytes preserved");
        NSUInteger rtfIdx = [richOut.types indexOfObject:NSPasteboardTypeRTF];
        NSUInteger htmlIdx = [richOut.types indexOfObject:NSPasteboardTypeHTML];
        NSUInteger txtIdx = [richOut.types indexOfObject:NSPasteboardTypeString];
        CHECK(rtfIdx != NSNotFound && htmlIdx != NSNotFound && txtIdx != NSNotFound, "all rich types present");
        if (![richOut.types isEqualToArray:richBeforeTypes]) {
            fprintf(stderr, "before=%s\nafter=%s\n",
                    richBeforeTypes.description.UTF8String, richOut.types.description.UTF8String);
            return 1;
        }

        // 4. Binary image (PNG + TIFF) + custom UTI
        const uint8_t pngBytes[] = {0x89, 'P', 'N', 'G', 0x0d, 0x0a, 0x1a, 0x0a, 0x00, 0x01, 0x02};
        const uint8_t tiffBytes[] = {'M', 'M', 0x00, 0x2a, 0x00, 0x00, 0x00, 0x08};
        const uint8_t customBytes[] = {0xde, 0xad, 0xbe, 0xef};
        NSData *pngData = [NSData dataWithBytes:pngBytes length:sizeof(pngBytes)];
        NSData *tiffData = [NSData dataWithBytes:tiffBytes length:sizeof(tiffBytes)];
        NSData *customData = [NSData dataWithBytes:customBytes length:sizeof(customBytes)];
        NSPasteboardType customType = @"dev.cuttlefish.test.binary";
        NSPasteboardItem *imgItem = [NSPasteboardItem new];
        [imgItem setData:pngData forType:NSPasteboardTypePNG];
        [imgItem setData:tiffData forType:NSPasteboardTypeTIFF];
        [imgItem setData:customData forType:customType];
        [pb clearContents];
        CHECK([pb writeObjects:@[imgItem]], "write image item");

        NSArray *imgSnap = cfSnapshotPasteboard(pb);
        cfSetTemporaryPasteString(pb, @"临时", YES);
        CHECK(cfRestorePasteboard(pb, imgSnap), "restore image item");
        CHECK([[pb dataForType:NSPasteboardTypePNG] isEqualToData:pngData], "png bytes preserved");
        CHECK([[pb dataForType:NSPasteboardTypeTIFF] isEqualToData:tiffData], "tiff bytes preserved");
        CHECK([[pb dataForType:customType] isEqualToData:customData], "custom binary preserved");

        // 5. Multiple file URLs + promised-file filtering
        NSPasteboardItem *file1 = [NSPasteboardItem new];
        [file1 setString:@"file:///tmp/cuttlefish-a.txt" forType:NSPasteboardTypeFileURL];
        [file1 setData:[@"public.plain-text" dataUsingEncoding:NSUTF8StringEncoding]
               forType:@"com.apple.pasteboard.promised-file-content-type"];
        NSPasteboardItem *file2 = [NSPasteboardItem new];
        [file2 setString:@"file:///tmp/cuttlefish-b.png" forType:NSPasteboardTypeFileURL];
        [pb clearContents];
        NSArray *fileItems = @[file1, file2];
        CHECK([pb writeObjects:fileItems], "write multi-file items");

        NSArray *filesSnap = cfSnapshotPasteboard(pb);
        cfSetTemporaryPasteString(pb, @"覆盖文本", YES);
        CHECK(cfRestorePasteboard(pb, filesSnap), "restore multi-file items");
        CHECK(pb.pasteboardItems.count == 2, "two file items restored");
        CHECK([[pb.pasteboardItems[0] stringForType:NSPasteboardTypeFileURL]
               isEqualToString:@"file:///tmp/cuttlefish-a.txt"], "file1 url preserved");
        CHECK([[pb.pasteboardItems[1] stringForType:NSPasteboardTypeFileURL]
               isEqualToString:@"file:///tmp/cuttlefish-b.png"], "file2 url preserved");
        CHECK([pb.pasteboardItems[0] dataForType:@"com.apple.pasteboard.promised-file-content-type"] == nil,
              "promised-file type skipped");

        [pb releaseGlobally];
        return 0;
    }
}
"""


class PasteboardTests(unittest.TestCase):
    def test_helper_digest_tracks_shared_header(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "helper.m"
            hdr = Path(tmp) / "pasteboard.h"
            src.write_text("int main(void) { return 0; }\n")
            hdr.write_text("#define V 1\n")
            first = desktop_windows._helper_digest(src, hdr)
            hdr.write_text("#define V 2\n")
            second = desktop_windows._helper_digest(src, hdr)
            self.assertNotEqual(first, second)

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("xcrun"), "需要 macOS 与 Xcode 命令行工具")
    def test_pasteboard_snapshot_and_restore_all_types(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            source = work / "test_pb.m"
            binary = work / "test_pb"
            source.write_text(HARNESS)
            subprocess.run(
                ["xcrun", "clang", "-fobjc-arc", "-Wall", "-Wextra", "-Werror",
                 "-I", str(ROOT / "mac"), "-framework", "AppKit",
                 str(source), "-o", str(binary)],
                check=True,
                timeout=30,
            )
            result = subprocess.run([str(binary)], capture_output=True, text=True, timeout=15)
            if result.returncode == 77:
                self.skipTest("当前环境无法访问 macOS 剪贴板服务")
            self.assertEqual(result.returncode, 0, msg=result.stderr)
