const { prepareTone, readTone } = require("./web_audio.cjs");
// 使用三个隔离的浏览器上下文验证共享设备。运行前在 Android 打开黑色的 FrameActivity。
const {chromium} = require("playwright");
const fs = require("node:fs/promises");
const path = require("node:path");
const assert = require("node:assert/strict");

async function color(page, blue) {
  await page.waitForFunction(blue => {
    const v = document.querySelector("video");
    if (!v?.videoWidth || v.readyState < 2) return false;
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 1;
    const ctx = canvas.getContext("2d");
    ctx.drawImage(v, v.videoWidth*.75, v.videoHeight*.5,1,1,0,0,1,1);
    const [r,g,b]=ctx.getImageData(0,0,1,1).data;
    return blue ? b-Math.max(r,g)>100 : Math.max(r,g,b)<35;
  }, blue, {timeout:20000});
}
async function waitState(page, predicate, timeout) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const state = await page.evaluate(()=>rpc("status"));
    if (predicate(state)) return state;
    await new Promise(resolve=>setTimeout(resolve,150));
  }
  throw new Error("等待共享设备状态变化超时");
}
async function main() {
  const [url, credentials, out, expiryMode] = process.argv.slice(2);
  const keys=JSON.parse(await fs.readFile(credentials));
  await fs.mkdir(out,{mode:0o700});
  const report={ok:false,steps:[]};
  const browser=await chromium.launch({channel:"chrome",headless:true});
  const pages=[];
  try {
    for (const name of ["alpha","bravo","admin"]) {
      const ctx=await browser.newContext();
      await ctx.addInitScript(()=>{
        const Peer=window.RTCPeerConnection;
        window.observedPeers=[];
        window.RTCPeerConnection=class extends Peer {
          constructor(...args){super(...args);window.observedPeers.push(this);}
          // 保留客户端连接，以独立检查服务端撤销了媒体。
          close(){}
        };
      });
      const p=await ctx.newPage();
      pages.push(p);
      await p.goto(url);
      await p.locator("input[name=token]").fill(keys[name]);
      await p.getByRole("button",{name:"登录"}).click();
      await p.locator("#device").waitFor();
    }
    const [a,b,admin]=pages;
    const guestDenied = await a.evaluate(async()=>{
      try {await rpc("job",{requestId:crypto.randomUUID(),operation:"start"});return false;}catch{return true;}
    });
    assert.equal(guestDenied,true);
    await a.waitForFunction(()=>!document.querySelector("#acquire").disabled,null,{timeout:20000});
    const attempts=await Promise.all([a,b].map(p=>p.evaluate(async()=>{
      try{const result=await rpc("acquire");return result.lease;}catch{return "";}
    })));
    assert.equal(attempts.filter(Boolean).length,1);
    const winner=attempts.findIndex(Boolean);
    const next = pages[1-winner];
    await next.locator("#enqueue").click();
    assert.equal(await next.evaluate(async()=> (await rpc("status")).position),1);
    await pages[winner].evaluate(async l=>{await rpc("release",{lease:l});},attempts[winner]);
    const reserved = await admin.evaluate(async()=>{
      try { await rpc("acquire"); return false; } catch { return true; }
    });
    assert(reserved);
    await next.evaluate(async()=>{const l=await rpc("acquire");await rpc("release",{lease:l.lease});});
    report.steps.push("FIFO queue reserved device for next session", "concurrent acquisition granted once");
    await a.locator("#acquire").click();
    await color(a,false);
    await a.waitForFunction(()=>document.querySelector("#connection").textContent.includes("输入已就绪") && document.querySelector("#connection").textContent.includes("已解码"));
    if (process.env.CF_TEST_PORTAL_AUDIO) await prepareTone(a, "observedPeers");
    await a.locator("video").click();
    if (process.env.CF_TEST_PORTAL_AUDIO) report.tone = await readTone(a);
    await color(a,true);
    const oldLease=await a.evaluate(()=>lease);
    const peerCount = await a.evaluate(()=>window.observedPeers.length);
    await a.locator("#reconnect").click();
    await a.waitForFunction(previous=>window.observedPeers.length>previous && !busy,peerCount);
    await color(a,true);
    assert.equal(await a.evaluate(()=>lease),oldLease);
    report.steps.push("media reconnected with original lease and guest state");
    report.steps.push("first user changed guest color");
    await admin.locator("#revoke").click();
    const rejected=await a.evaluate(async l=>{
      try{await rpc("key",{lease:l,key:"Space",down:true});return false;}catch{return true;}
    },oldLease);
    assert.equal(rejected,true);
    await a.waitForFunction(()=>window.observedPeers.at(-1)?.iceConnectionState.match(/failed|disconnected|closed/),null,{timeout:45000});
    report.steps.push("old media disconnected and old input rejected");
    await b.locator("#acquire").click();
    await color(b,true);
    await b.locator("video").focus();
    await b.keyboard.press("Space");
    await color(b,false);
    report.steps.push("second user resumed guest and changed color with key");
    const packets=await b.evaluate(async()=>{
      const stats=await window.observedPeers.at(-1).getStats();
      return [...stats.values()].filter(r=>r.type==="inbound-rtp").map(r=>({
        kind:r.kind, codec:stats.get(r.codecId)?.mimeType, packets:r.packetsReceived, frames:r.framesDecoded
      }));
    });
    assert(packets.some(r=>r.kind==="video" && r.frames>=2));
    report.media=packets;
    await b.locator("#release").click();
    await b.waitForFunction(()=>document.querySelector("#state").textContent.includes("空闲"));
    const jobId = await admin.evaluate(async()=>{
      const id=crypto.randomUUID();
      const [one,two]=await Promise.all([rpc("job",{requestId:id,operation:"doctor"}), rpc("job",{requestId:id,operation:"doctor"})]);
      if(one.id!==two.id || one.started!==two.started) throw new Error("重复请求生成了另一个任务");
      return id;
    });
    await waitState(admin,s=>s.lastJob?.id===jobId && s.lastJob.state==="succeeded",30000);
    const diagnostic=await admin.evaluate(id=>rpc("diagnostic",{requestId:id}),jobId);
    assert(diagnostic && Object.keys(diagnostic).length>0);
    report.steps.push("admin diagnostic job persisted and deduplicated");
    if(process.env.CF_FIXTURE_APK){
      const bytes=await fs.readFile(process.env.CF_FIXTURE_APK);
      const expected=require("node:crypto").createHash("sha256").update(bytes).digest("hex");
      const name="fixture-"+require("node:crypto").randomUUID()+".apk";
      const id=await admin.evaluate(async({name,data,size,expected})=>{
        await rpc("upload",{name,size});
        for(let i=0;i<data.length;i+=32768) await rpc("chunk",{data:data.slice(i,i+32768)});
        const saved=await rpc("finish");
        if(saved.sha256!==expected) throw new Error("APK 摘要不符");
        const task=await rpc("job",{operation:"install/"+name,requestId:crypto.randomUUID()});
        return task.id;
      },{name,data:bytes.toString("base64"),size:bytes.length,expected});
      await waitState(admin,s=>s.lastJob?.id===id&&s.lastJob.state==="succeeded",60000);
      report.steps.push("admin APK upload checksum and installation verified");
    }
    if(expiryMode==="--expiry"){
      await b.locator("#acquire").click();
      await color(b,false);
      const ttl=await b.evaluate(async()=>{
        const state=await rpc("status");
        clearInterval(timer);
        return state.ttlMs;
      });
      assert(ttl<=15000,"租约过期回归需要 5–15 秒的测试租约");
      await waitState(admin,s=>!s.owner,ttl+10000);
      await b.waitForFunction(()=>/failed|disconnected|closed/.test(window.observedPeers.at(-1).iceConnectionState),null,{timeout:45000});
      report.steps.push("lease expiry closed retained media and freed device");
    }
    report.ok=true;
  } catch(e) {
    report.error=e.message;
    report.pages=await Promise.all(pages.map(p=>p.evaluate(()=>({
      status:document.querySelector("#state")?.textContent,message:document.querySelector("#message")?.textContent,connection:document.querySelector("#connection")?.textContent,
      peers:window.observedPeers.map(x=>[x.connectionState,x.iceConnectionState]),video:document.querySelector("video")?.videoWidth
    })).catch(()=>null)));
    throw e;
  } finally {
    await browser.close();
    await fs.writeFile(path.join(out,"result.json"),JSON.stringify(report,null,2)+"\n");
  }
}
main().catch(e=>{console.error(e.message);process.exitCode=1;});
