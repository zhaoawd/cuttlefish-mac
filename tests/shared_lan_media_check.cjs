// 在获准内网客户端上核对视频/音频编解码器、连续画面、770/1336 Hz Opus 音轨及租约内媒体重连。
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const {chromium} = require("playwright");
const {lanChromeArgs} = require("./lan_chrome.cjs");
const {prepareTone, readTone} = require("./web_audio.cjs");

async function main() {
  const [url, tokenFile, certFile, outPath] = process.argv.slice(2);
  const args = await lanChromeArgs(url, certFile);
  const browser = await chromium.launch({channel: "chrome", args});
  const result = {url, ok: false};
  const ctx = await browser.newContext();
  await ctx.addInitScript(() => {
    const Peer = window.RTCPeerConnection;
    window.observedPeers = [];
    window.RTCPeerConnection = class extends Peer {
      constructor(...a) { super(...a); window.observedPeers.push(this); }
    };
  });
  const page = await ctx.newPage();
  try {
    await page.goto(url);
    await page.locator("input[name=token]").fill((await fs.readFile(tokenFile, "utf8")).trim());
    await page.getByRole("button", {name: "登录"}).click();
    await page.locator("#acquire").click();
    await page.waitForFunction(() => !busy && document.querySelector("video").readyState >= 2 &&
      document.querySelector("#connection").textContent.includes("输入已就绪") &&
      document.querySelector("#connection").textContent.includes("已解码"), null, {timeout: 30000});

    await prepareTone(page, "observedPeers");
    await page.locator("video").click();
    const tone = await readTone(page);
    await page.waitForTimeout(1000);

    const mediaCheck = await page.evaluate(async () => {
      const stats = await pc.getStats();
      const rows = [...stats.values()];
      const findCodec = (id) => stats.get(id)?.mimeType || null;
      const vid = rows.find(r => r.type === "inbound-rtp" && r.kind === "video");
      const aud = rows.find(r => r.type === "inbound-rtp" && r.kind === "audio");
      const transport = rows.find(r => r.type === "transport" && r.selectedCandidatePairId);
      const pair = stats.get(transport?.selectedCandidatePairId);
      const local = stats.get(pair?.localCandidateId);
      const remote = stats.get(pair?.remoteCandidateId);
      return {
        videoCodec: findCodec(vid?.codecId),
        audioCodec: findCodec(aud?.codecId),
        videoFramesDecoded: vid?.framesDecoded || 0,
        audioPacketsReceived: aud?.packetsReceived || 0,
        audioBytesReceived: aud?.bytesReceived || 0,
        networkPath: {
          localProtocol: local?.protocol,
          remoteAddress: remote?.address,
          remotePort: remote?.port,
          remoteProtocol: remote?.protocol,
          rttSeconds: pair?.currentRoundTripTime,
        },
      };
    });
    result.media = mediaCheck;
    result.tone = tone;
    assert.equal(mediaCheck.videoCodec, "video/VP8");
    assert.equal(mediaCheck.audioCodec, "audio/opus");
    assert(mediaCheck.videoFramesDecoded >= 30, "连续解码帧数不足");
    assert(mediaCheck.audioPacketsReceived > 20, "未收到足够音频包");

    // Verify mid-lease media disconnect & reconnect via #reconnect button (keeps lease!)
    const beforeGen = (await page.evaluate(() => rpc("status"))).generation;
    const tRecon = performance.now();
    await page.locator("#reconnect").click();
    await page.waitForFunction(() => !busy && document.querySelector("video").readyState >= 2 &&
      document.querySelector("#connection").textContent.includes("输入已就绪") &&
      document.querySelector("#connection").textContent.includes("已解码"), null, {timeout: 30000});
    const afterStatus = await page.evaluate(() => rpc("status"));
    assert.equal(afterStatus.mine, true);
    assert.equal(afterStatus.generation, beforeGen);
    result.midLeaseReconnectMs = Math.round(performance.now() - tRecon);

    await page.locator("video").focus();
    await page.keyboard.press("Space"); // reset back to black
    await page.waitForTimeout(300);
    await page.locator("#release").click();
    await page.waitForFunction(() => document.querySelector("#state").textContent.includes("空闲"));
    result.ok = true;
  } catch (err) {
    result.error = err.message;
    throw err;
  } finally {
    await browser.close();
    await fs.writeFile(outPath, JSON.stringify(result, null, 2) + "\n", {flag: "wx"});
  }
}

main().catch(err => {
  console.error(err.message);
  process.exitCode = 1;
});
