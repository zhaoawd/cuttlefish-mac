// 采集实际呈现回调间隔和浏览器解码统计。测试场景应已在专用 Android 上前置。
const {chromium} = require("playwright");
const fs = require("node:fs/promises");
const assert = require("node:assert/strict");
const {lanChromeArgs} = require("./lan_chrome.cjs");
const {execFileSync} = require("node:child_process");

async function clientUsage(cdp) {
  const {processInfo} = await cdp.send("SystemInfo.getProcessInfo");
  const rows = execFileSync("ps", ["-p", processInfo.map(p=>p.id).join(","), "-o", "pid=,rss="],
    {encoding:"utf8"}).trim().split(/\n/);
  const memory = new Map(rows.map(line=>line.trim().split(/\s+/).map(Number)));
  return {processes:processInfo.map(p=>({pid:p.id,type:p.type,cpuSeconds:p.cpuTime,rssKiB:memory.get(p.id) ?? null}))};
}

async function measure(page, milliseconds) {
  return page.evaluate(async duration => {
    const video = document.querySelector("video");
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 16;
    const ctx = canvas.getContext("2d",{willReadFrequently:true});
    const intervals = [], signatures = new Set();
    let previous, sampleAt = 0, frames = 0;
    const begin = performance.now();
    const read = async () => {
      const stats = [...(await pc.getStats()).values()].find(s => s.type==="inbound-rtp" && s.kind==="video");
      return Object.fromEntries(["framesDecoded","framesDropped","totalDecodeTime","jitterBufferDelay",
        "jitterBufferEmittedCount","bytesReceived","packetsLost"].map(k=>[k,stats?.[k] ?? null]));
    };
    const before = await read();
    const elapsed = await new Promise((resolve,reject) => {
      let id;
      const timer = setTimeout(()=>{video.cancelVideoFrameCallback(id);reject(new Error("未收到连续视频帧"));},duration+5000);
      function frame(now,meta) {
        frames++;
        if (previous !== undefined) intervals.push(meta.expectedDisplayTime-previous);
        previous = meta.expectedDisplayTime;
        if (now >= sampleAt) {
          sampleAt = now+409;
          ctx.drawImage(video,0,0,16,16);
          signatures.add(ctx.getImageData(0,0,16,16).data.join(","));
        }
        if (now-begin >= duration) {clearTimeout(timer);resolve(now-begin);}
        else id=video.requestVideoFrameCallback(frame);
      }
      id=video.requestVideoFrameCallback(frame);
    });
    const sorted=[...intervals].sort((a,b)=>a-b);
    const percentile = p=>sorted[Math.ceil(sorted.length*p)-1];
    return {elapsed_ms:elapsed,observed_fps:frames*1000/elapsed,interval_ms:intervals,
      p95_ms:percentile(.95),p99_ms:percentile(.99),distinct_samples:signatures.size,
      width:video.videoWidth,height:video.videoHeight,before,after:await read()};
  },milliseconds);
}
async function main(){
  const [url,token,cert,mode,out,experiment]=process.argv.slice(2);
  assert(["video","3d"].includes(mode));
  assert(!experiment || experiment === "--buffer-trial");
  const browser=await chromium.launch({channel:"chrome",args:await lanChromeArgs(url,cert)});
  const report={ok:false,url,mode,browser:browser.version(),rounds:[]};
  try {
    const cdp=await browser.newBrowserCDPSession();
    const page=await browser.newPage();
    await page.goto(url);
    await page.locator("input[name=token]").fill((await fs.readFile(token,"utf8")).trim());
    await page.locator("#login button").click();
    await page.locator("#acquire").click();
    await page.waitForFunction(()=>document.querySelector("video").readyState>=2);
    // 同一连接内用 A/B/B/A 顺序对比默认策略与 60 ms 缓冲目标。
    const targets = experiment ? [null, 60, 60, null] : [null, null, null];
    for(const target of targets){
      if (experiment) await page.evaluate(value => {
        const rx = pc.getReceivers().find(r => r.track?.kind === "video");
        if (!rx || !("jitterBufferTarget" in rx)) throw new Error("当前浏览器不支持接收缓冲目标");
        rx.jitterBufferTarget = value;
        if (rx.jitterBufferTarget !== value) throw new Error("缓冲设置读回不符");
      }, target);
      await page.waitForTimeout(experiment ? 5000 : 30000);
      const before=await clientUsage(cdp);
      const r=await measure(page,experiment ? 20000 : 120000);
      if (experiment) r.jitterBufferTargetMs=target;
      r.browserUsage={before,after:await clientUsage(cdp)};
      report.rounds.push(r);
      assert(r.distinct_samples>=3 && r.after.framesDecoded>r.before.framesDecoded,"未观察到变化的解码画面");
    }
    report.transport = await page.evaluate(async()=>{
      const stats=await pc.getStats();
      const transport=[...stats.values()].find(s=>s.type==="transport" && s.selectedCandidatePairId);
      const pair=stats.get(transport?.selectedCandidatePairId);
      const remote=stats.get(pair?.remoteCandidateId);
      const inbound=[...stats.values()].find(s=>s.type==="inbound-rtp" && s.kind==="video");
      return {address:remote?.address,protocol:remote?.protocol,port:remote?.port,
        codec:stats.get(inbound?.codecId)?.mimeType,rttSeconds:pair?.currentRoundTripTime};
    });
    report.ok=true;
  } catch(e){report.error=e.message;throw e;}
  finally{await browser.close();await fs.writeFile(out,JSON.stringify(report)+"\n",{flag:"wx"});}
}
main().catch(e=>{console.error(e.message);process.exitCode=1;});
