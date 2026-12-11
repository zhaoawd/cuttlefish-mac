// macOS Apple Silicon 宿主 GPU (Metal) 渲染回读与跨进程 IOSurface 共享纹理对照原型。
// 编译:
//   xcrun clang -O2 -fobjc-arc -framework Foundation -framework AppKit -framework QuartzCore \
//     -framework Metal -framework IOSurface -framework CoreVideo -framework CoreMedia \
//     -framework VideoToolbox mac/shared_texture_proto.m -o .local-cf/tools/shared-texture-proto
#import <AppKit/AppKit.h>
#import <CoreMedia/CoreMedia.h>
#import <CoreVideo/CoreVideo.h>
#import <Foundation/Foundation.h>
#import <IOSurface/IOSurface.h>
#import <Metal/Metal.h>
#import <QuartzCore/QuartzCore.h>
#import <VideoToolbox/VideoToolbox.h>
#include <mach/mach_time.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <unistd.h>

static uint64_t monotonic_ns(void) {
    static mach_timebase_info_data_t info;
    if (info.denom == 0) {
        mach_timebase_info(&info);
    }
    return (uint64_t)((__uint128_t)mach_absolute_time() * info.numer / info.denom);
}

static double process_cpu_ms(void) {
    struct rusage ru;
    getrusage(RUSAGE_SELF, &ru);
    double u = (double)ru.ru_utime.tv_sec * 1000.0 + (double)ru.ru_utime.tv_usec / 1000.0;
    double s = (double)ru.ru_stime.tv_sec * 1000.0 + (double)ru.ru_stime.tv_usec / 1000.0;
    return u + s;
}

static int write_full(int fd, const void *buf, size_t len) {
    const uint8_t *p = (const uint8_t *)buf;
    while (len > 0) {
        ssize_t n = write(fd, p, len);
        if (n <= 0) return -1;
        p += n;
        len -= (size_t)n;
    }
    return 0;
}

static int read_full(int fd, void *buf, size_t len) {
    uint8_t *p = (uint8_t *)buf;
    while (len > 0) {
        ssize_t n = read(fd, p, len);
        if (n <= 0) return -1;
        p += n;
        len -= (size_t)n;
    }
    return 0;
}

typedef enum : uint32_t {
    MODE_IOSURFACE = 1,
    MODE_CPU_COPY  = 2,
    MODE_VT_H264   = 3,
    MODE_STOP      = 99,
} TransportMode;

typedef struct __attribute__((packed)) {
    uint32_t mode;
    uint32_t seq;
    uint32_t surface_id;
    uint32_t width;
    uint32_t height;
    uint32_t payload_bytes;
    uint64_t send_ns;
    uint8_t  expect_r;
    uint8_t  expect_g;
    uint8_t  expect_b;
    uint8_t  pad;
} FrameHeader;

typedef struct __attribute__((packed)) {
    uint32_t seq;
    uint32_t ok;
    uint64_t done_ns;
    double   consumer_cpu_ms;
    uint8_t  sampled_r;
    uint8_t  sampled_g;
    uint8_t  sampled_b;
    uint8_t  pad;
} FrameAck;

static NSString *const kShaderSource = @
"#include <metal_stdlib>\n"
"using namespace metal;\n"
"struct Uniforms {\n"
"    float4 color;\n"
"    float  angle;\n"
"};\n"
"struct VSOut {\n"
"    float4 pos [[position]];\n"
"    float4 col;\n"
"};\n"
"vertex VSOut vs_main(uint vid [[vertex_id]], constant Uniforms &u [[buffer(0)]]) {\n"
"    float2 base[6] = {\n"
"        float2(-1.0, -1.0), float2( 1.0, -1.0), float2(-1.0,  1.0),\n"
"        float2(-1.0,  1.0), float2( 1.0, -1.0), float2( 1.0,  1.0)\n"
"    };\n"
"    uint quad = vid / 6;\n"
"    float2 p = base[vid % 6];\n"
"    VSOut out;\n"
"    if (quad == 0) {\n"
"        // Full-frame deterministic sentinel background for exact BGRA color & tear check\n"
"        out.pos = float4(p, 0.5, 1.0);\n"
"        out.col = u.color;\n"
"    } else {\n"
"        // Multi-layer animated 3D/UI geometry workload in upper-left quadrant (keeps center pixel pure sentinel)\n"
"        float s = sin(u.angle + float(quad) * 0.13);\n"
"        float c = cos(u.angle + float(quad) * 0.13);\n"
"        float2 rot = float2(p.x * c - p.y * s, p.x * s + p.y * c) * 0.18;\n"
"        float2 center = float2(-0.55 + float(quad % 8) * 0.03, 0.55 - float((quad / 8) % 8) * 0.03);\n"
"        out.pos = float4(center + rot, 0.2, 1.0);\n"
"        out.col = u.color;\n"
"    }\n"
"    return out;\n"
"}\n"
"fragment float4 fs_main(VSOut in [[stage_in]]) {\n"
"    return in.col;\n"
"}\n";

typedef struct {
    float color[4];
    float angle;
    float pad[3];
} ShaderUniforms;

static IOSurfaceRef create_bgra_iosurface(uint32_t width, uint32_t height) {
    uint32_t bpp = 4;
    uint32_t bpr = ((width * bpp + 63) / 64) * 64;
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
    NSDictionary *props = @{
        (id)kIOSurfaceWidth: @(width),
        (id)kIOSurfaceHeight: @(height),
        (id)kIOSurfaceBytesPerElement: @(bpp),
        (id)kIOSurfaceBytesPerRow: @(bpr),
        (id)kIOSurfaceAllocSize: @(bpr * height),
        (id)kIOSurfacePixelFormat: @((uint32_t)'BGRA'),
        (id)kIOSurfaceIsGlobal: @YES,
    };
#pragma clang diagnostic pop
    return IOSurfaceCreate((__bridge CFDictionaryRef)props);
}

static id<MTLRenderPipelineState> build_pipeline(id<MTLDevice> device) {
    NSError *err = nil;
    id<MTLLibrary> lib = [device newLibraryWithSource:kShaderSource options:nil error:&err];
    if (!lib) {
        fprintf(stderr, "Metal shader compile error: %s\n", err.localizedDescription.UTF8String);
        exit(1);
    }
    MTLRenderPipelineDescriptor *desc = [[MTLRenderPipelineDescriptor alloc] init];
    desc.vertexFunction = [lib newFunctionWithName:@"vs_main"];
    desc.fragmentFunction = [lib newFunctionWithName:@"fs_main"];
    desc.colorAttachments[0].pixelFormat = MTLPixelFormatBGRA8Unorm;
    id<MTLRenderPipelineState> pso = [device newRenderPipelineStateWithDescriptor:desc error:&err];
    if (!pso) {
        fprintf(stderr, "Metal PSO error: %s\n", err.localizedDescription.UTF8String);
        exit(1);
    }
    return pso;
}

static void render_workload(id<MTLCommandQueue> queue, id<MTLRenderPipelineState> pso,
                            id<MTLTexture> target, uint32_t seq, uint8_t r, uint8_t g, uint8_t b,
                            double *gpu_ms_out) {
    MTLRenderPassDescriptor *rp = [MTLRenderPassDescriptor renderPassDescriptor];
    rp.colorAttachments[0].texture = target;
    rp.colorAttachments[0].loadAction = MTLLoadActionClear;
    rp.colorAttachments[0].storeAction = MTLStoreActionStore;
    rp.colorAttachments[0].clearColor = MTLClearColorMake(0, 0, 0, 1);

    ShaderUniforms u = {
        .color = { (float)r / 255.0f, (float)g / 255.0f, (float)b / 255.0f, 1.0f },
        .angle = (float)seq * 0.05f,
    };

    id<MTLCommandBuffer> cb = [queue commandBuffer];
    id<MTLRenderCommandEncoder> enc = [cb renderCommandEncoderWithDescriptor:rp];
    [enc setRenderPipelineState:pso];
    [enc setVertexBytes:&u length:sizeof(u) atIndex:0];
    // 1 background quad + 64 transformed geometry quads = 390 vertices per frame
    [enc drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:6 * 65];
    [enc endEncoding];
    [cb commit];
    [cb waitUntilCompleted];
    if (gpu_ms_out && cb.GPUEndTime > cb.GPUStartTime) {
        *gpu_ms_out = (cb.GPUEndTime - cb.GPUStartTime) * 1000.0;
    }
}

static NSArray<NSNumber *> *percentiles_ms(NSArray<NSNumber *> *samples) {
    NSArray<NSNumber *> *sorted = [samples sortedArrayUsingSelector:@selector(compare:)];
    NSUInteger n = sorted.count;
    if (n == 0) return @[@0, @0, @0];
    NSUInteger i50 = (NSUInteger)((n - 1) * 0.50);
    NSUInteger i95 = (NSUInteger)((n - 1) * 0.95);
    NSUInteger i99 = (NSUInteger)((n - 1) * 0.99);
    return @[sorted[i50], sorted[i95], sorted[i99]];
}

// H.264 encoder/decoder context helpers for VideoToolbox comparison mode
@interface VTH264Encoder : NSObject
@property (nonatomic, assign) VTCompressionSessionRef session;
@property (nonatomic, strong) NSMutableData *packetBuffer;
@property (nonatomic, assign) uint32_t width;
@property (nonatomic, assign) uint32_t height;
@end

static void vt_encode_cb(void *outputCallbackRefCon, void *sourceFrameRefCon, OSStatus status,
                         VTEncodeInfoFlags infoFlags, CMSampleBufferRef sampleBuffer) {
    if (status != noErr || !sampleBuffer) return;
    VTH264Encoder *enc = (__bridge VTH264Encoder *)outputCallbackRefCon;
    CMFormatDescriptionRef fmt = CMSampleBufferGetFormatDescription(sampleBuffer);
    CFArrayRef attachments = CMSampleBufferGetSampleAttachmentsArray(sampleBuffer, false);
    BOOL notSync = NO;
    if (attachments && CFArrayGetCount(attachments) > 0) {
        CFDictionaryRef dict = CFArrayGetValueAtIndex(attachments, 0);
        notSync = CFDictionaryContainsKey(dict, kCMSampleAttachmentKey_NotSync);
    }
    if (!notSync && fmt) {
        size_t pcount = 0;
        CMVideoFormatDescriptionGetH264ParameterSetAtIndex(fmt, 0, NULL, NULL, &pcount, NULL);
        for (size_t i = 0; i < pcount; i++) {
            const uint8_t *pset = NULL;
            size_t plen = 0;
            if (CMVideoFormatDescriptionGetH264ParameterSetAtIndex(fmt, i, &pset, &plen, NULL, NULL) == noErr) {
                uint32_t tag = 0x01000000; // big-endian 00 00 00 01 in memory: write bytes explicitly
                const uint8_t sc[4] = {0, 0, 0, 1};
                (void)tag;
                [enc.packetBuffer appendBytes:sc length:4];
                [enc.packetBuffer appendBytes:pset length:plen];
            }
        }
    }
    CMBlockBufferRef block = CMSampleBufferGetDataBuffer(sampleBuffer);
    size_t totalLen = 0;
    char *dataPtr = NULL;
    if (block && CMBlockBufferGetDataPointer(block, 0, NULL, &totalLen, &dataPtr) == noErr) {
        size_t offset = 0;
        const uint8_t sc[4] = {0, 0, 0, 1};
        while (offset + 4 <= totalLen) {
            uint32_t nalLen = 0;
            memcpy(&nalLen, dataPtr + offset, 4);
            nalLen = CFSwapInt32BigToHost(nalLen);
            offset += 4;
            if (offset + nalLen > totalLen) break;
            [enc.packetBuffer appendBytes:sc length:4];
            [enc.packetBuffer appendBytes:dataPtr + offset length:nalLen];
            offset += nalLen;
        }
    }
}

@implementation VTH264Encoder
- (instancetype)initWithWidth:(uint32_t)w height:(uint32_t)h {
    if ((self = [super init])) {
        _width = w;
        _height = h;
        _packetBuffer = [NSMutableData data];
        OSStatus st = VTCompressionSessionCreate(NULL, (int32_t)w, (int32_t)h, kCMVideoCodecType_H264,
                                                 NULL, NULL, NULL, vt_encode_cb, (__bridge void *)self, &_session);
        if (st != noErr) return nil;
        VTSessionSetProperty(_session, kVTCompressionPropertyKey_RealTime, kCFBooleanTrue);
        VTSessionSetProperty(_session, kVTCompressionPropertyKey_AllowFrameReordering, kCFBooleanFalse);
        VTCompressionSessionPrepareToEncodeFrames(_session);
    }
    return self;
}
- (NSData *)encodeIOSurface:(IOSurfaceRef)surface pts:(int64_t)pts {
    [self.packetBuffer setLength:0];
    CVPixelBufferRef pb = NULL;
    CVPixelBufferCreateWithIOSurface(NULL, surface, NULL, &pb);
    if (!pb) return nil;
    CMTime t = CMTimeMake(pts, 60);
    VTCompressionSessionEncodeFrame(_session, pb, t, kCMTimeInvalid, NULL, NULL, NULL);
    VTCompressionSessionCompleteFrames(_session, kCMTimeInvalid);
    CVPixelBufferRelease(pb);
    return [self.packetBuffer copy];
}
- (void)dealloc {
    if (_session) {
        VTCompressionSessionInvalidate(_session);
        CFRelease(_session);
    }
}
@end

@interface VTH264Decoder : NSObject
@property (nonatomic, assign) VTDecompressionSessionRef session;
@property (nonatomic, assign) CMVideoFormatDescriptionRef formatDesc;
@property (nonatomic, assign) CVPixelBufferRef latestBuffer;
@end

static void vt_decode_cb(void *decompressionOutputRefCon, void *sourceFrameRefCon, OSStatus status,
                         VTDecodeInfoFlags infoFlags, CVImageBufferRef imageBuffer,
                         CMTime presentationTimeStamp, CMTime presentationDuration) {
    if (status != noErr || !imageBuffer) return;
    VTH264Decoder *dec = (__bridge VTH264Decoder *)decompressionOutputRefCon;
    if (dec.latestBuffer) CVPixelBufferRelease(dec.latestBuffer);
    dec.latestBuffer = CVPixelBufferRetain(imageBuffer);
}

@implementation VTH264Decoder
- (CVPixelBufferRef)decodeAnnexB:(const uint8_t *)bytes length:(size_t)len {
    if (_latestBuffer) {
        CVPixelBufferRelease(_latestBuffer);
        _latestBuffer = NULL;
    }
    // Parse Annex-B start codes 00 00 00 01
    NSMutableArray<NSData *> *nals = [NSMutableArray array];
    size_t i = 0;
    while (i + 4 <= len) {
        if (bytes[i] == 0 && bytes[i+1] == 0 && bytes[i+2] == 0 && bytes[i+3] == 1) {
            size_t start = i + 4;
            size_t next = start;
            while (next + 4 <= len && !(bytes[next] == 0 && bytes[next+1] == 0 && bytes[next+2] == 0 && bytes[next+3] == 1)) {
                next++;
            }
            if (next + 4 > len) next = len;
            [nals addObject:[NSData dataWithBytes:bytes + start length:next - start]];
            i = next;
        } else {
            i++;
        }
    }
    NSData *sps = nil, *pps = nil;
    NSMutableData *avcc = [NSMutableData data];
    for (NSData *nal in nals) {
        if (nal.length == 0) continue;
        uint8_t nt = ((const uint8_t *)nal.bytes)[0] & 0x1F;
        if (nt == 7) sps = nal;
        else if (nt == 8) pps = nal;
        else if (nt == 1 || nt == 5) {
            uint32_t beLen = CFSwapInt32HostToBig((uint32_t)nal.length);
            [avcc appendBytes:&beLen length:4];
            [avcc appendData:nal];
        }
    }
    if (sps && pps) {
        const uint8_t *ptrs[2] = { sps.bytes, pps.bytes };
        size_t sizes[2] = { sps.length, pps.length };
        CMVideoFormatDescriptionRef newFmt = NULL;
        if (CMVideoFormatDescriptionCreateFromH264ParameterSets(NULL, 2, ptrs, sizes, 4, &newFmt) == noErr) {
            if (!_session || !_formatDesc || !VTDecompressionSessionCanAcceptFormatDescription(_session, newFmt)) {
                if (_session) {
                    VTDecompressionSessionInvalidate(_session);
                    CFRelease(_session);
                    _session = NULL;
                }
                NSDictionary *attrs = @{
                    (id)kCVPixelBufferPixelFormatTypeKey: @(kCVPixelFormatType_32BGRA),
                    (id)kCVPixelBufferMetalCompatibilityKey: @YES,
                    (id)kCVPixelBufferIOSurfacePropertiesKey: @{},
                };
                VTDecompressionOutputCallbackRecord cb = { vt_decode_cb, (__bridge void *)self };
                VTDecompressionSessionCreate(NULL, newFmt, NULL, (__bridge CFDictionaryRef)attrs, &cb, &_session);
            }
            if (_formatDesc) CFRelease(_formatDesc);
            _formatDesc = newFmt;
        }
    }
    if (!_session || !_formatDesc || avcc.length == 0) return NULL;
    CMBlockBufferRef block = NULL;
    void *copyBuf = malloc(avcc.length);
    memcpy(copyBuf, avcc.bytes, avcc.length);
    CMBlockBufferCreateWithMemoryBlock(NULL, copyBuf, avcc.length, kCFAllocatorMalloc, NULL, 0, avcc.length, 0, &block);
    CMSampleBufferRef sb = NULL;
    const size_t sampleSize = avcc.length;
    CMSampleBufferCreateReady(NULL, block, _formatDesc, 1, 0, NULL, 1, &sampleSize, &sb);
    if (sb) {
        VTDecompressionSessionDecodeFrame(_session, sb, 0, NULL, NULL);
        VTDecompressionSessionWaitForAsynchronousFrames(_session);
        CFRelease(sb);
    }
    if (block) CFRelease(block);
    return _latestBuffer;
}
- (void)dealloc {
    if (_latestBuffer) CVPixelBufferRelease(_latestBuffer);
    if (_session) {
        VTDecompressionSessionInvalidate(_session);
        CFRelease(_session);
    }
    if (_formatDesc) CFRelease(_formatDesc);
}
@end

static int run_consumer_worker(const char *sock_path) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        [NSApp setActivationPolicy:NSApplicationActivationPolicyAccessory];

        int fd = socket(AF_UNIX, SOCK_STREAM, 0);
        struct sockaddr_un addr;
        memset(&addr, 0, sizeof(addr));
        addr.sun_family = AF_UNIX;
        strncpy(addr.sun_path, sock_path, sizeof(addr.sun_path) - 1);
        if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
            perror("consumer connect");
            return 1;
        }

        id<MTLDevice> device = MTLCreateSystemDefaultDevice();
        id<MTLCommandQueue> queue = [device newCommandQueue];

        uint32_t curW = 720, curH = 1280;
        NSWindow *window = [[NSWindow alloc] initWithContentRect:NSMakeRect(40, 40, curW / 2.0, curH / 2.0)
                                                       styleMask:NSWindowStyleMaskBorderless
                                                         backing:NSBackingStoreBuffered
                                                           defer:NO];
        CAMetalLayer *layer = [CAMetalLayer layer];
        layer.device = device;
        layer.pixelFormat = MTLPixelFormatBGRA8Unorm;
        layer.framebufferOnly = NO; // allow center-pixel BGRA verification on presented drawable
        layer.displaySyncEnabled = NO; // measure pure transport + GPU present latency without VSync quantization
        layer.drawableSize = CGSizeMake(curW, curH);
        window.contentView.wantsLayer = YES;
        window.contentView.layer = layer;
        [window orderBack:nil];

        IOSurfaceID cachedSurfaceID = 0;
        IOSurfaceRef cachedSurface = NULL;
        id<MTLTexture> cachedSharedTex = nil;
        id<MTLTexture> cpuUploadTex = nil;
        NSMutableData *payload = [NSMutableData data];
        VTH264Decoder *decoder = [[VTH264Decoder alloc] init];
        CVMetalTextureCacheRef texCache = NULL;
        CVMetalTextureCacheCreate(NULL, NULL, device, NULL, &texCache);

        while (1) {
            @autoreleasepool {
                FrameHeader hdr;
                if (read_full(fd, &hdr, sizeof(hdr)) != 0) break;
                if (hdr.mode == MODE_STOP) break;

                if (hdr.payload_bytes > 0) {
                    [payload setLength:hdr.payload_bytes];
                    if (read_full(fd, payload.mutableBytes, hdr.payload_bytes) != 0) break;
                }

                if (hdr.width != curW || hdr.height != curH) {
                    curW = hdr.width;
                    curH = hdr.height;
                    [window setContentSize:NSMakeSize(curW / 2.0, curH / 2.0)];
                    layer.drawableSize = CGSizeMake(curW, curH);
                    cpuUploadTex = nil;
                    cachedSharedTex = nil;
                    if (cachedSurface) {
                        CFRelease(cachedSurface);
                        cachedSurface = NULL;
                        cachedSurfaceID = 0;
                    }
                }

                id<MTLTexture> srcTex = nil;
                CVMetalTextureRef cvMetalTex = NULL;

                if (hdr.mode == MODE_IOSURFACE) {
                    if (hdr.surface_id != cachedSurfaceID || !cachedSharedTex) {
                        cachedSharedTex = nil;
                        if (cachedSurface) {
                            CFRelease(cachedSurface);
                            cachedSurface = NULL;
                        }
                        cachedSurface = IOSurfaceLookup(hdr.surface_id);
                        if (!cachedSurface) {
                            FrameAck ack = { .seq = hdr.seq, .ok = 0, .done_ns = monotonic_ns() };
                            write_full(fd, &ack, sizeof(ack));
                            continue;
                        }
                        cachedSurfaceID = hdr.surface_id;
                        MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm
                                                                                                      width:hdr.width
                                                                                                     height:hdr.height
                                                                                                  mipmapped:NO];
                        td.usage = MTLTextureUsageShaderRead | MTLTextureUsageRenderTarget;
                        cachedSharedTex = [device newTextureWithDescriptor:td iosurface:cachedSurface plane:0];
                    }
                    srcTex = cachedSharedTex;
                } else if (hdr.mode == MODE_CPU_COPY) {
                    if (!cpuUploadTex) {
                        MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm
                                                                                                      width:hdr.width
                                                                                                     height:hdr.height
                                                                                                  mipmapped:NO];
                        td.usage = MTLTextureUsageShaderRead;
                        cpuUploadTex = [device newTextureWithDescriptor:td];
                    }
                    [cpuUploadTex replaceRegion:MTLRegionMake2D(0, 0, hdr.width, hdr.height)
                                    mipmapLevel:0
                                      withBytes:payload.bytes
                                    bytesPerRow:hdr.width * 4];
                    srcTex = cpuUploadTex;
                } else if (hdr.mode == MODE_VT_H264) {
                    CVPixelBufferRef pb = [decoder decodeAnnexB:payload.bytes length:hdr.payload_bytes];
                    if (pb && texCache) {
                        CVMetalTextureCacheCreateTextureFromImage(NULL, texCache, pb, NULL, MTLPixelFormatBGRA8Unorm,
                                                                  hdr.width, hdr.height, 0, &cvMetalTex);
                        if (cvMetalTex) srcTex = CVMetalTextureGetTexture(cvMetalTex);
                    }
                }

                uint8_t px[4] = {0, 0, 0, 0};
                uint32_t ok = 0;
                if (srcTex && srcTex.width == hdr.width && srcTex.height == hdr.height) {
                    id<CAMetalDrawable> drawable = [layer nextDrawable];
                    if (drawable) {
                        id<MTLCommandBuffer> cb = [queue commandBuffer];
                        id<MTLBlitCommandEncoder> blit = [cb blitCommandEncoder];
                        [blit copyFromTexture:srcTex
                                  sourceSlice:0
                                  sourceLevel:0
                                 sourceOrigin:MTLOriginMake(0, 0, 0)
                                   sourceSize:MTLSizeMake(hdr.width, hdr.height, 1)
                                    toTexture:drawable.texture
                             destinationSlice:0
                             destinationLevel:0
                            destinationOrigin:MTLOriginMake(0, 0, 0)];
                        [blit endEncoding];
                        [cb presentDrawable:drawable];
                        [cb commit];
                        [cb waitUntilCompleted];

                        // Read back center pixel from presented drawable to verify BGRA fidelity & sync!
                        [drawable.texture getBytes:px
                                       bytesPerRow:4
                                        fromRegion:MTLRegionMake2D(hdr.width / 2, hdr.height / 2, 1, 1)
                                       mipmapLevel:0];
                        ok = 1;
                    }
                }
                if (cvMetalTex) CFRelease(cvMetalTex);

                FrameAck ack = {
                    .seq = hdr.seq,
                    .ok = ok,
                    .done_ns = monotonic_ns(),
                    .consumer_cpu_ms = process_cpu_ms(),
                    .sampled_r = px[2], // BGRA8Unorm in memory: B=px[0], G=px[1], R=px[2], A=px[3]
                    .sampled_g = px[1],
                    .sampled_b = px[0],
                };
                if (write_full(fd, &ack, sizeof(ack)) != 0) break;
            }
        }

        // Release all consumer GPU/IOSurface resources on window close
        cachedSharedTex = nil;
        cpuUploadTex = nil;
        decoder = nil;
        if (cachedSurface) {
            CFRelease(cachedSurface);
            cachedSurface = NULL;
        }
        if (texCache) CFRelease(texCache);
        [window orderOut:nil];
        close(fd);
        fflush(NULL);
        _exit(0);
    }
}

static NSDictionary *run_gpu_render_bench(int frames) {
    id<MTLDevice> device = MTLCreateSystemDefaultDevice();
    id<MTLCommandQueue> queue = [device newCommandQueue];
    id<MTLRenderPipelineState> pso = build_pipeline(device);
    uint32_t w = 720, h = 1280;

    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm
                                                                                  width:w
                                                                                 height:h
                                                                              mipmapped:NO];
    td.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
    td.storageMode = MTLStorageModeShared;
    id<MTLTexture> tex = [device newTextureWithDescriptor:td];

    // Warmup
    for (int i = 0; i < 15; i++) {
        render_workload(queue, pso, tex, (uint32_t)i, 30, 120, 220, NULL);
    }

    // 1. Metal GPU render only
    NSMutableArray<NSNumber *> *gpuOnlyLat = [NSMutableArray arrayWithCapacity:(NSUInteger)frames];
    NSMutableArray<NSNumber *> *gpuHwTimes = [NSMutableArray arrayWithCapacity:(NSUInteger)frames];
    double cpu0 = process_cpu_ms();
    for (int i = 0; i < frames; i++) {
        uint64_t t0 = monotonic_ns();
        double hw = 0;
        render_workload(queue, pso, tex, (uint32_t)i, 16, 128, 240, &hw);
        uint64_t t1 = monotonic_ns();
        [gpuOnlyLat addObject:@((double)(t1 - t0) / 1e6)];
        if (hw > 0) [gpuHwTimes addObject:@(hw)];
    }
    double gpuOnlyCpuPerFrame = (process_cpu_ms() - cpu0) / frames;

    // 2. Metal GPU render + synchronous Pixman/CPU readback + CGImageCreate (virtio-gpu-rutabaga surfaceless path)
    NSMutableData *cpuBuf = [NSMutableData dataWithLength:w * h * 4];
    CGColorSpaceRef cs = CGColorSpaceCreateDeviceRGB();
    NSMutableArray<NSNumber *> *readbackLat = [NSMutableArray arrayWithCapacity:(NSUInteger)frames];
    double cpu1 = process_cpu_ms();
    uint8_t checkPx[4] = {0};
    for (int i = 0; i < frames; i++) {
        uint64_t t0 = monotonic_ns();
        render_workload(queue, pso, tex, (uint32_t)i, 16, 128, 240, NULL);
        [tex getBytes:cpuBuf.mutableBytes
          bytesPerRow:w * 4
           fromRegion:MTLRegionMake2D(0, 0, w, h)
          mipmapLevel:0];
        CGDataProviderRef dp = CGDataProviderCreateWithData(NULL, cpuBuf.bytes, w * h * 4, NULL);
        CGImageRef img = CGImageCreate(w, h, 8, 32, w * 4, cs,
                                       kCGBitmapByteOrder32Little | kCGImageAlphaNoneSkipFirst,
                                       dp, NULL, false, kCGRenderingIntentDefault);
        if (i == frames - 1) {
            memcpy(checkPx, (const uint8_t *)cpuBuf.bytes + ((h / 2) * w + (w / 2)) * 4, 4);
        }
        CGImageRelease(img);
        CGDataProviderRelease(dp);
        uint64_t t1 = monotonic_ns();
        [readbackLat addObject:@((double)(t1 - t0) / 1e6)];
    }
    double readbackCpuPerFrame = (process_cpu_ms() - cpu1) / frames;
    CGColorSpaceRelease(cs);

    NSArray<NSNumber *> *pGpu = percentiles_ms(gpuOnlyLat);
    NSArray<NSNumber *> *pHw = percentiles_ms(gpuHwTimes);
    NSArray<NSNumber *> *pReadback = percentiles_ms(readbackLat);

    return @{
        @"ok": @YES,
        @"gpu_device": device.name ?: @"unknown",
        @"has_unified_memory": @(device.hasUnifiedMemory),
        @"resolution": @"720x1280",
        @"frames": @(frames),
        @"bgra_pixel_verified": @(checkPx[2] == 16 && checkPx[1] == 128 && checkPx[0] == 240),
        @"metal_gpu_only": @{
            @"wall_p50_ms": pGpu[0],
            @"wall_p95_ms": pGpu[1],
            @"wall_p99_ms": pGpu[2],
            @"gpu_hw_p50_ms": pHw[0],
            @"gpu_hw_p95_ms": pHw[1],
            @"cpu_ms_per_frame": @(gpuOnlyCpuPerFrame),
        },
        @"metal_rutabaga_surfaceless_readback": @{
            @"wall_p50_ms": pReadback[0],
            @"wall_p95_ms": pReadback[1],
            @"wall_p99_ms": pReadback[2],
            @"cpu_ms_per_frame": @(readbackCpuPerFrame),
            @"readback_bytes_per_frame": @(w * h * 4),
        },
    };
}

static NSDictionary *run_shared_texture_bench(const char *self_bin, int frames) {
    char sock_template[] = "/tmp/cf-shtex-XXXXXX";
    char *tmpdir = mkdtemp(sock_template);
    if (!tmpdir) {
        perror("mkdtemp");
        exit(1);
    }
    NSString *sockPath = [NSString stringWithFormat:@"%s/ipc.sock", tmpdir];

    int srv = socket(AF_UNIX, SOCK_STREAM, 0);
    struct sockaddr_un addr;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    strncpy(addr.sun_path, sockPath.UTF8String, sizeof(addr.sun_path) - 1);
    if (bind(srv, (struct sockaddr *)&addr, sizeof(addr)) != 0 || listen(srv, 1) != 0) {
        perror("producer bind/listen");
        exit(1);
    }

    pid_t child = fork();
    if (child == 0) {
        close(srv);
        execl(self_bin, self_bin, "--consumer-worker", sockPath.UTF8String, NULL);
        _exit(127);
    }

    int conn = accept(srv, NULL, NULL);
    if (conn < 0) {
        perror("producer accept");
        exit(1);
    }

    id<MTLDevice> device = MTLCreateSystemDefaultDevice();
    id<MTLCommandQueue> queue = [device newCommandQueue];
    id<MTLRenderPipelineState> pso = build_pipeline(device);

    NSMutableDictionary *modesOut = [NSMutableDictionary dictionary];
    IOSurfaceID initialSurfaceID = 0;
    IOSurfaceID resizedSurfaceID = 0;
    BOOL oldSurfaceReleasedOnResize = NO;
    BOOL resizeVerified = NO;

    TransportMode modes[3] = { MODE_IOSURFACE, MODE_CPU_COPY, MODE_VT_H264 };
    NSString *modeNames[3] = { @"iosurface_zero_copy", @"cpu_readback_socket_copy", @"videotoolbox_h264_codec" };

    for (int m = 0; m < 3; m++) {
        TransportMode mode = modes[m];
        uint32_t w = 720, h = 1280;
        IOSurfaceRef surf = create_bgra_iosurface(w, h);
        IOSurfaceID sid = IOSurfaceGetID(surf);
        if (mode == MODE_IOSURFACE) initialSurfaceID = sid;

        MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm
                                                                                      width:w
                                                                                     height:h
                                                                                  mipmapped:NO];
        td.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
        id<MTLTexture> tex = [device newTextureWithDescriptor:td iosurface:surf plane:0];
        NSMutableData *cpuBytes = [NSMutableData dataWithLength:w * h * 4];
        VTH264Encoder *vtEnc = (mode == MODE_VT_H264) ? [[VTH264Encoder alloc] initWithWidth:w height:h] : nil;

        // Warmup 10 frames
        for (int i = 0; i < 10; i++) {
            render_workload(queue, pso, tex, (uint32_t)i, 20, 100, 200, NULL);
            NSData *pkt = nil;
            uint32_t pbytes = 0;
            if (mode == MODE_CPU_COPY) {
                [tex getBytes:cpuBytes.mutableBytes bytesPerRow:w * 4 fromRegion:MTLRegionMake2D(0, 0, w, h) mipmapLevel:0];
                pbytes = w * h * 4;
            } else if (mode == MODE_VT_H264) {
                pkt = [vtEnc encodeIOSurface:surf pts:i];
                pbytes = (uint32_t)pkt.length;
            }
            FrameHeader hdr = { .mode = mode, .seq = (uint32_t)i, .surface_id = sid, .width = w, .height = h,
                                .payload_bytes = pbytes, .send_ns = monotonic_ns(),
                                .expect_r = 20, .expect_g = 100, .expect_b = 200 };
            write_full(conn, &hdr, sizeof(hdr));
            if (mode == MODE_CPU_COPY) write_full(conn, cpuBytes.bytes, pbytes);
            else if (mode == MODE_VT_H264 && pbytes > 0) write_full(conn, pkt.bytes, pbytes);
            FrameAck ack;
            read_full(conn, &ack, sizeof(ack));
        }

        NSMutableArray<NSNumber *> *transportLat = [NSMutableArray arrayWithCapacity:(NSUInteger)frames];
        NSMutableArray<NSNumber *> *e2eLat = [NSMutableArray arrayWithCapacity:(NSUInteger)frames];
        double prodCpuStart = process_cpu_ms();
        double consCpuStart = 0, consCpuEnd = 0;
        uint64_t totalIPCBytes = 0;
        int colorMismatches = 0;
        int syncFailures = 0;

        for (int i = 0; i < frames; i++) {
            uint8_t er = (uint8_t)(24 + (i * 37) % 200);
            uint8_t eg = (uint8_t)(40 + (i * 53) % 180);
            uint8_t eb = (uint8_t)(60 + (i * 71) % 170);

            uint64_t tRender0 = monotonic_ns();
            render_workload(queue, pso, tex, (uint32_t)(100 + i), er, eg, eb, NULL);

            uint64_t tTransport0 = monotonic_ns();
            NSData *pkt = nil;
            uint32_t pbytes = 0;
            if (mode == MODE_CPU_COPY) {
                [tex getBytes:cpuBytes.mutableBytes bytesPerRow:w * 4 fromRegion:MTLRegionMake2D(0, 0, w, h) mipmapLevel:0];
                pbytes = w * h * 4;
            } else if (mode == MODE_VT_H264) {
                pkt = [vtEnc encodeIOSurface:surf pts:(100 + i)];
                pbytes = (uint32_t)pkt.length;
            }
            FrameHeader hdr = {
                .mode = mode, .seq = (uint32_t)(100 + i), .surface_id = sid,
                .width = w, .height = h, .payload_bytes = pbytes, .send_ns = tTransport0,
                .expect_r = er, .expect_g = eg, .expect_b = eb,
            };
            write_full(conn, &hdr, sizeof(hdr));
            if (mode == MODE_CPU_COPY) write_full(conn, cpuBytes.bytes, pbytes);
            else if (mode == MODE_VT_H264 && pbytes > 0) write_full(conn, pkt.bytes, pbytes);
            totalIPCBytes += sizeof(hdr) + pbytes;

            FrameAck ack;
            if (read_full(conn, &ack, sizeof(ack)) != 0) {
                fprintf(stderr, "consumer closed prematurely\n");
                exit(1);
            }
            if (i == 0) consCpuStart = ack.consumer_cpu_ms;
            consCpuEnd = ack.consumer_cpu_ms;

            if (!ack.ok || ack.seq != hdr.seq) syncFailures++;
            int tol = (mode == MODE_VT_H264) ? 28 : 0; // H.264 YUV420 lossy tolerance vs exact bit-accurate BGRA
            if (abs((int)ack.sampled_r - (int)er) > tol ||
                abs((int)ack.sampled_g - (int)eg) > tol ||
                abs((int)ack.sampled_b - (int)eb) > tol) {
                colorMismatches++;
            }
            [transportLat addObject:@((double)(ack.done_ns - tTransport0) / 1e6)];
            [e2eLat addObject:@((double)(ack.done_ns - tRender0) / 1e6)];
        }
        double prodCpuPerFrame = (process_cpu_ms() - prodCpuStart) / frames;
        double consCpuPerFrame = (frames > 1) ? (consCpuEnd - consCpuStart) / (frames - 1) : 0.0;

        // Live dynamic resize verification (720x1280 -> 640x448) on MODE_IOSURFACE!
        if (mode == MODE_IOSURFACE) {
            uint32_t nw = 640, nh = 448;
            IOSurfaceRef newSurf = create_bgra_iosurface(nw, nh);
            resizedSurfaceID = IOSurfaceGetID(newSurf);
            MTLTextureDescriptor *ntd = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm
                                                                                           width:nw
                                                                                          height:nh
                                                                                       mipmapped:NO];
            ntd.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
            id<MTLTexture> newTex = [device newTextureWithDescriptor:ntd iosurface:newSurf plane:0];

            // Drop producer references to old 720x1280 texture & IOSurface
            tex = nil;
            CFRelease(surf);
            surf = newSurf;
            tex = newTex;
            sid = resizedSurfaceID;

            render_workload(queue, pso, tex, 9999, 210, 45, 130, NULL);
            FrameHeader rhdr = {
                .mode = MODE_IOSURFACE, .seq = 9999, .surface_id = resizedSurfaceID,
                .width = nw, .height = nh, .payload_bytes = 0, .send_ns = monotonic_ns(),
                .expect_r = 210, .expect_g = 45, .expect_b = 130,
            };
            write_full(conn, &rhdr, sizeof(rhdr));
            FrameAck rack;
            read_full(conn, &rack, sizeof(rack));
            resizeVerified = (rack.ok == 1 && rack.sampled_r == 210 && rack.sampled_g == 45 && rack.sampled_b == 130);

            // Consumer also dropped old 720x1280 IOSurface on resize -> verify kernel reclaimed initialSurfaceID!
            IOSurfaceRef probeOld = IOSurfaceLookup(initialSurfaceID);
            oldSurfaceReleasedOnResize = (probeOld == NULL);
            if (probeOld) CFRelease(probeOld);
        }

        NSArray<NSNumber *> *pTrans = percentiles_ms(transportLat);
        NSArray<NSNumber *> *pE2E = percentiles_ms(e2eLat);
        modesOut[modeNames[m]] = @{
            @"transport_present_p50_ms": pTrans[0],
            @"transport_present_p95_ms": pTrans[1],
            @"transport_present_p99_ms": pTrans[2],
            @"render_to_present_p50_ms": pE2E[0],
            @"render_to_present_p95_ms": pE2E[1],
            @"render_to_present_p99_ms": pE2E[2],
            @"producer_cpu_ms_per_frame": @(prodCpuPerFrame),
            @"consumer_cpu_ms_per_frame": @(consCpuPerFrame),
            @"avg_ipc_bytes_per_frame": @((double)totalIPCBytes / frames),
            @"color_mismatches": @(colorMismatches),
            @"sync_failures": @(syncFailures),
        };

        vtEnc = nil;
        tex = nil;
        if (surf) CFRelease(surf);
    }

    // Instruct consumer window to close and exit, then verify final IOSurface is reclaimed by kernel
    FrameHeader stopHdr = { .mode = MODE_STOP };
    write_full(conn, &stopHdr, sizeof(stopHdr));
    close(conn);
    close(srv);
    int status = 0;
    waitpid(child, &status, 0);
    unlink(sockPath.UTF8String);
    rmdir(tmpdir);

    IOSurfaceRef probeFinal = IOSurfaceLookup(resizedSurfaceID);
    BOOL finalSurfaceReleased = (probeFinal == NULL);
    if (probeFinal) CFRelease(probeFinal);

    BOOL allModesClean = YES;
    for (NSString *k in modesOut) {
        NSDictionary *m = modesOut[k];
        if ([m[@"color_mismatches"] intValue] != 0 || [m[@"sync_failures"] intValue] != 0) {
            allModesClean = NO;
        }
    }

    return @{
        @"ok": @((BOOL)(WIFEXITED(status) && WEXITSTATUS(status) == 0 && allModesClean && resizeVerified &&
                 oldSurfaceReleasedOnResize && finalSurfaceReleased)),
        @"producer_pid": @(getpid()),
        @"consumer_pid": @(child),
        @"cross_process": @(getpid() != child),
        @"gpu_device": device.name ?: @"unknown",
        @"frames_per_mode": @(frames),
        @"dynamic_resize_720x1280_to_640x448_verified": @(resizeVerified),
        @"old_iosurface_reclaimed_on_resize": @(oldSurfaceReleasedOnResize),
        @"final_iosurface_reclaimed_on_window_close": @(finalSurfaceReleased),
        @"modes": modesOut,
    };
}

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        if (argc == 3 && strcmp(argv[1], "--consumer-worker") == 0) {
            return run_consumer_worker(argv[2]);
        }
        int frames = 200;
        if (argc >= 3) {
            frames = atoi(argv[2]);
            if (frames < 20) frames = 20;
        }
        NSDictionary *report = nil;
        if (argc >= 2 && strcmp(argv[1], "gpu-render-bench") == 0) {
            report = run_gpu_render_bench(frames);
        } else if (argc >= 2 && strcmp(argv[1], "shared-texture-bench") == 0) {
            report = run_shared_texture_bench(argv[0], frames);
        } else {
            fprintf(stderr, "用法: %s {gpu-render-bench|shared-texture-bench} [FRAMES]\n", argv[0]);
            return 2;
        }
        NSData *json = [NSJSONSerialization dataWithJSONObject:report options:NSJSONWritingPrettyPrinted error:nil];
        fwrite(json.bytes, 1, json.length, stdout);
        fputc('\n', stdout);
        return [report[@"ok"] boolValue] ? 0 : 1;
    }
}
