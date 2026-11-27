const { prepareTone, readTone } = require("./web_audio.cjs");
// 在已打开 FrameActivity 的专用 CVD 上验证浏览器实际收到的画面及输入。
const { chromium } = require("playwright");
const fs = require("node:fs/promises");
const path = require("node:path");

async function sampleSession(page, url, mode) {
  const started = performance.now();
  await page.goto(url, { waitUntil: "domcontentloaded" });
  const video = page.locator("video#display_0");
  await video.waitFor({ timeout: 45000 });
  async function waitColor(expected) {
    await page.waitForFunction(color => {
      const v = document.querySelector("video#display_0");
      if (!v || v.readyState < 2) return false;
      const canvas = document.createElement("canvas");
      canvas.width = canvas.height = 1;
      const ctx = canvas.getContext("2d", { willReadFrequently: true });
      ctx.drawImage(v, Math.floor(v.videoWidth * .75), Math.floor(v.videoHeight / 2),
                    1, 1, 0, 0, 1, 1);
      const [r, g, b] = ctx.getImageData(0, 0, 1, 1).data;
      return color === "blue" ? b - Math.max(r, g) > 100 : Math.max(r, g, b) < 35;
    }, expected, { timeout: 10000 });
  }
  await page.waitForFunction(() => {
    const v = document.querySelector("video#display_0");
    return v?.readyState >= 2 && v.videoWidth > 0;
  }, null, { timeout: 15000 });
  const firstFrameMs = performance.now() - started;
  const videoOnly = mode === "--video-only";
  let tone;
  if (videoOnly) {
    await page.waitForFunction(() => document.querySelector("video#display_0")
      .getVideoPlaybackQuality().totalVideoFrames >= 2);
  } else {
    await waitColor("black");
    if (mode === "--audio") {
      await prepareTone(page, "testPeers");
    }
    await video.click();
    if (mode === "--audio") {
      tone = await readTone(page);
    }
    await waitColor("blue");
    await page.locator("#device-displays").focus();
    await page.keyboard.press("Space");
    await waitColor("black");
  }
  const media = await page.evaluate(async () => {
    const result = [];
    for (const peer of window.testPeers) {
      const stats = await peer.getStats();
      for (const entry of stats.values()) {
        if (entry.type === "inbound-rtp") {
          result.push({ kind: entry.kind, codec: stats.get(entry.codecId)?.mimeType,
                        framesDecoded: entry.framesDecoded, packetsReceived: entry.packetsReceived,
                        packetsLost: entry.packetsLost, framesDropped: entry.framesDropped });
        }
        if (entry.type === "transport" && entry.selectedCandidatePairId) {
          const pair = stats.get(entry.selectedCandidatePairId);
          const local = stats.get(pair.localCandidateId);
          const remote = stats.get(pair.remoteCandidateId);
          result.push({ protocol: local?.protocol, localType: local?.candidateType,
                        remoteType: remote?.candidateType, rttSeconds: pair.currentRoundTripTime });
        }
      }
    }
    return result;
  });
  if (!media.some(v => v.kind === "video" && v.framesDecoded >= 2)) {
    throw new Error("浏览器未报告连续解码的视频帧");
  }
  return videoOnly ? { firstFrameMs, media } : { firstFrameMs, media, touchChangedColor: true, keyChangedColor: true, tone };
}

async function main() {
  const [url, out, mode] = process.argv.slice(2);
  const videoOnly = mode === "--video-only";
  if ((mode && !videoOnly && mode !== "--audio") || !url || !out || new URL(url).protocol !== "https:") {
    throw new Error("用法：node tests/web_display.cjs HTTPS_CLIENT_URL NEW_REPORT_DIRECTORY [--video-only|--audio]");
  }
  await fs.mkdir(out);
  const report = { ok: false, url, mode: mode?.slice(2) || "interaction", sessions: [], consoleErrors: [] };
  let browser;
  try {
    const proxy = process.env.CF_TEST_SOCKS_PROXY;
    browser = await chromium.launch({
      channel: "chrome", headless: true,
      proxy: proxy ? { server: proxy, bypass: "<-loopback>" } : undefined,
      args: proxy ? ["--force-webrtc-ip-handling-policy=disable_non_proxied_udp"] : [],
    });
    report.browser = browser.version();
    report.proxy = proxy || null;
    const context = await browser.newContext({
      ignoreHTTPSErrors: process.env.CF_TEST_SELF_SIGNED === "1",
    });
    await context.addInitScript(() => {
      window.testPeers = [];
      const Peer = window.RTCPeerConnection;
      window.RTCPeerConnection = class extends Peer {
        constructor(...args) { super(...args); window.testPeers.push(this); }
      };
    });
    for (let i = 0; i < 2; ++i) {
      const page = await context.newPage();
      page.on("requestfailed", req => {
        const url = new URL(req.url());
        report.consoleErrors.push(`${req.failure()?.errorText} ${url.origin}${url.pathname}`);
      });
      page.on("pageerror", error => report.consoleErrors.push(error.message));
      page.on("console", msg => {
        if (msg.type() === "error") report.consoleErrors.push(msg.text().slice(0, 400));
      });
      try {
        report.sessions.push(await sampleSession(page, url, mode));
      } finally {
        report.lastPageState = await page.evaluate(() => ({
          video: [...document.querySelectorAll("video")].map(v => [v.id, v.readyState, v.videoWidth]),
          peers: window.testPeers?.map(p => [p.connectionState, p.iceConnectionState]),
          audio: [...document.querySelectorAll("audio")].map(a => ({id:a.id, paused:a.paused, ready:a.readyState})),
          audioContext: window.testAudio?.context.state, peak: window.testPeak,
        })).catch(() => null);
        await page.close();
      }
    }
    report.ok = true;
  } catch (error) {
    report.error = error.message;
    throw error;
  } finally {
    if (browser) await browser.close();
    await fs.writeFile(path.join(out, "result.json"), JSON.stringify(report, null, 2) + "\n");
  }
}

main().catch(error => { console.error(error.message); process.exitCode = 1; });
