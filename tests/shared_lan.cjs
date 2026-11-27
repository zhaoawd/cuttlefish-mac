// 从验收客户端运行。只信任本次测试指定的证书公钥。
const assert = require("node:assert/strict");
const { lanChromeArgs } = require("./lan_chrome.cjs");
const fs = require("node:fs/promises");
const { chromium } = require("playwright");

async function waitColor(page, blue, requireFixture = false) {
  await page.waitForFunction(({blue, requireFixture}) => {
    const v = document.querySelector("video");
    if (!v.videoWidth || v.readyState < 2) return false;
    const c = document.createElement("canvas");
    c.width = c.height = 1;
    const ctx = c.getContext("2d");
    ctx.drawImage(v, Math.floor(v.videoWidth * 0.75), Math.floor(v.videoHeight / 2), 1, 1, 0, 0, 1, 1);
    const [r, g, b] = ctx.getImageData(0, 0, 1, 1).data;
    if (requireFixture) {
      // 测试页上半部显示黄色帧计数。黑屏和 Android 启动画面不能作为首帧。
      c.width = 180;
      c.height = 160;
      ctx.drawImage(v, 0, 0, v.videoWidth, v.videoHeight / 2, 0, 0, c.width, c.height);
      const rgba = ctx.getImageData(0, 0, c.width, c.height).data;
      let yellow = 0;
      for (let i = 0; i < rgba.length; i += 4) {
        if (Math.min(rgba[i], rgba[i+1]) > 135 && Math.min(rgba[i], rgba[i+1]) - rgba[i+2] > 55) yellow++;
      }
      if (yellow < 5) return false;
    }
    return blue ? b - Math.max(r, g) > 100 : Math.max(r, g, b) < 35;
  }, {blue, requireFixture}, {timeout: 20000});
}

async function main() {
  const [address, token, certFile, output, expectedMedia] = process.argv.slice(2);
  const url = new URL(address);
  let args;
  if (url.protocol === "http:" && url.hostname === "127.0.0.1" && certFile === "-") {
    args = ["--no-proxy-server"];
  } else {
    args = await lanChromeArgs(address, certFile);
  }
  const browser = await chromium.launch({channel:"chrome", args});
  const result = {url: url.origin, ok:false};
  const page = await browser.newPage();
  const inputs = new Map();
  page.on("websocket", ws => {
    ws.on("framesent", ({payload}) => {
      const r = JSON.parse(payload);
      if (r.action === "touch" || r.action === "key") {
        inputs.set(r.id, {action:r.action, x:r.x, y:r.y, key:r.key, down:r.down});
      }
    });
    ws.on("framereceived", ({payload}) => {
      const r = JSON.parse(payload);
      if (inputs.has(r.id)) inputs.get(r.id).ok = !r.error && r.result === true;
    });
  });
  try {
    await page.goto(url.origin);
    await page.locator("input[name=token]").fill((await fs.readFile(token,"utf8")).trim());
    await page.getByRole("button",{name:"登录"}).click();
    const started=performance.now();
    await page.locator("#acquire").click();
    result.stage = "first frame";
    await waitColor(page, false, true);
    result.firstFrameMs=performance.now()-started;
    result.stage = "input ready";
    await page.waitForFunction(async () => {
      const state = await rpc("status");
      return state.mine && state.inputReady;
    }, null, {timeout: 20000, polling: 100});
    result.frameAndInputReadyMs=performance.now()-started;
    result.stage = "touch";
    await page.locator("video").click();
    await waitColor(page, true);
    result.firstTouchConfirmedMs=performance.now()-started;
    result.stage = "keyboard";
    await page.keyboard.press("Space");
    await waitColor(page, false);
    result.media = await page.evaluate(async () => {
      const stats = await pc.getStats();
      const transport = [...stats.values()].find(s => s.type === "transport" && s.selectedCandidatePairId);
      const pair = stats.get(transport?.selectedCandidatePairId);
      const remote = stats.get(pair?.remoteCandidateId);
      const video = [...stats.values()].find(s => s.type === "inbound-rtp" && s.kind === "video");
      return {address: remote?.address, port:remote?.port, protocol:remote?.protocol,
        frames:video?.framesDecoded, rttSeconds:pair?.currentRoundTripTime};
    });
    assert.equal(result.media.address, expectedMedia || url.hostname);
    assert.equal(result.media.protocol, "tcp");
    assert(result.media.frames >= 2);
    await page.locator("#release").click();
    await page.waitForFunction(() => document.querySelector("#state").textContent.includes("空闲"));
    result.ok = true;
    delete result.stage;
  } catch (error) {
    result.error = error.message;
    result.browser = await page.evaluate(async () => ({
      message: document.querySelector("#message")?.textContent,
      state: pc?.connectionState,
      ice: pc?.iceConnectionState,
      candidates: pc?.remoteDescription?.sdp.split("\r\n").filter(l => l.startsWith("a=candidate:")),
      width: document.querySelector("video").videoWidth,
      stats: pc && [...(await pc.getStats()).values()].filter(s => s.type === "candidate-pair" || s.type === "inbound-rtp")
        .map(s => ({type:s.type,state:s.state,frames:s.framesDecoded,bytes:s.bytesReceived}))
    })).catch(() => null);
    throw error;
  } finally {
    result.inputs = [...inputs.values()];
    await browser.close();
    await fs.writeFile(output, JSON.stringify(result,null,2)+"\n",{flag:"wx"});
  }
}
main().catch(e => {console.error(e.message);process.exitCode=1;});
