import AppKit
import CoreGraphics
import CoreMedia
import Foundation
import ScreenCaptureKit

// 只采集指定测试进程的一个窗口；输出测试色变化，不保存图像。
final class ColorObserver: NSObject, SCStreamOutput, SCStreamDelegate {
    private let cadence = ["--cadence", "--distinct"].contains(CommandLine.arguments.last ?? "")
    private let distinct = CommandLine.arguments.last == "--distinct"
    private var lastPixels: Data?
    private var previous: String?
    private var lastDiagnostic = ""
    private let diagnostics = ProcessInfo.processInfo.environment["CF_TEST_COLOR_DIAGNOSTICS"] == "1"

    func stream(_ stream: SCStream, didOutputSampleBuffer sample: CMSampleBuffer,
                of type: SCStreamOutputType) {
        guard type == .screen, sample.isValid, let image = sample.imageBuffer else { return }
        if cadence {
            guard let attachments = CMSampleBufferGetSampleAttachmentsArray(sample, createIfNecessary: false)
                    as? [[SCStreamFrameInfo: Any]],
                  let raw = attachments.first?[.status] as? Int,
                  SCFrameStatus(rawValue: raw) == .complete else { return }
            if distinct {
                guard CVPixelBufferLockBaseAddress(image, .readOnly) == kCVReturnSuccess else { return }
                defer { CVPixelBufferUnlockBaseAddress(image, .readOnly) }
                guard let base = CVPixelBufferGetBaseAddress(image) else { return }
                let stride = CVPixelBufferGetBytesPerRow(image)
                let width = CVPixelBufferGetWidth(image)
                let height = CVPixelBufferGetHeight(image)
                // 比较窗口中央的滚动内容，排除标题栏、边框、状态栏与行末填充。
                var pixels = Data()
                for y in height / 4 ..< height * 3 / 4 {
                    pixels.append(base.advanced(by: y * stride + width / 8 * 4)
                        .assumingMemoryBound(to: UInt8.self), count: width / 2 * 4)
                }
                if pixels == lastPixels { return }
                lastPixels = pixels
            }
            let pts = sample.presentationTimeStamp.seconds
            if pts.isFinite { print(pts); fflush(stdout) }
            return
        }
        guard CVPixelBufferLockBaseAddress(image, .readOnly) == kCVReturnSuccess else { return }
        defer { CVPixelBufferUnlockBaseAddress(image, .readOnly) }
        guard let base = CVPixelBufferGetBaseAddress(image) else { return }
        let width = CVPixelBufferGetWidth(image)
        let height = CVPixelBufferGetHeight(image)
        let stride = CVPixelBufferGetBytesPerRow(image)
        var blue = 0, black = 0
        for y in 2...8 {
            for x in 2...8 {
                let offset = height * y / 10 * stride + width * x / 10 * 4
                let pixel = base.advanced(by: offset).assumingMemoryBound(to: UInt8.self)
                if pixel[3] < 200 { continue }
                if Int(pixel[0]) - Int(max(pixel[1], pixel[2])) > 100 { blue += 1 }
                if max(pixel[0], max(pixel[1], pixel[2])) < 35 { black += 1 }
            }
        }
        let pixel = base.advanced(by: height / 2 * stride + width * 3 / 4 * 4)
            .assumingMemoryBound(to: UInt8.self)
        let diagnostic = "black=\(black) blue=\(blue) bgra=\(pixel[0]),\(pixel[1]),\(pixel[2]),\(pixel[3])"
        if diagnostics && lastDiagnostic != diagnostic {
            lastDiagnostic = diagnostic
            fputs(diagnostic + "\n", stderr)
        }
        let color: String
        if blue >= 20 {
            color = "blue"
        } else if black >= 30 && blue == 0 {
            color = "black"
        } else {
            return
        }
        if color != previous {
            previous = color
            print(color)
            fflush(stdout)
        }
    }

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        fputs("\(error)\n", stderr)
        exit(1)
    }
}

@main
struct WindowColor {
    @MainActor static func main() async throws {
        _ = NSApplication.shared
        guard CGPreflightScreenCaptureAccess() else {
            fputs("读取测试窗口需要 macOS 屏幕录制权限\n", stderr)
            exit(77)
        }
        if CommandLine.arguments.dropFirst() == ["--check"] { return }
        guard (CommandLine.arguments.count == 3 || (CommandLine.arguments.count == 4 &&
               ["--cadence", "--distinct"].contains(CommandLine.arguments.last ?? ""))),
              let pid = Int32(CommandLine.arguments[1]) else {
            fputs("需要 PID 和窗口标题\n", stderr)
            exit(2)
        }
        let content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
        let windows = content.windows.filter {
            $0.owningApplication?.processID == pid && $0.title == CommandLine.arguments[2]
        }
        guard windows.count == 1 else {
            fputs("未找到唯一匹配的可见测试窗口\n", stderr)
            exit(1)
        }
        let config = SCStreamConfiguration()
        config.width = 72
        config.height = 128
        config.pixelFormat = kCVPixelFormatType_32BGRA
        config.minimumFrameInterval = CMTime(value: 1, timescale: 120)
        config.showsCursor = false
        let observer = ColorObserver()
        let stream = SCStream(filter: SCContentFilter(desktopIndependentWindow: windows[0]),
                              configuration: config, delegate: observer)
        try stream.addStreamOutput(observer, type: .screen,
                                   sampleHandlerQueue: DispatchQueue(label: "cf.test.window-color"))
        try await stream.startCapture()
        while !Task.isCancelled { try await Task.sleep(nanoseconds: 1_000_000_000) }
    }
}
