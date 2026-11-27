const {chromium}=require("playwright");
const fs=require("node:fs/promises");
const assert=require("node:assert/strict");
const {lanChromeArgs}=require("./lan_chrome.cjs");

async function until(page, predicate, timeout=30000) {
  const deadline=performance.now()+timeout;
  while(performance.now()<deadline){
    const result=await page.evaluate(predicate);
    if(result) return result;
    await page.waitForTimeout(60);
  }
  throw new Error("等待连接状态超时");
}

(async()=>{
  const [url,token,cert,out]=process.argv.slice(2);
  const browser=await chromium.launch({channel:"chrome",args:await lanChromeArgs(url,cert)});
  const report={ok:false,sessions:[]};
  try {
    const page=await browser.newPage();
    await page.goto(url);
    await page.locator("input[name=token]").fill((await fs.readFile(token,"utf8")).trim());
    await page.locator("#login button").click();
    const checkGrace=process.argv.includes("--check-grace");
    const idleSeries=process.argv.includes("--idle-series");
    assert(!(idleSeries && checkGrace));
    if(idleSeries){
      await page.locator("#identity").waitFor({state:"visible"});
      const configured=await page.evaluate(async()=>(await rpc("status")).sourceGraceMs);
      await page.waitForTimeout((configured ?? 60000)+500);
    }
    const count=checkGrace ? 14 : 12;
    for(let i=0;i<count;i++){
      if((checkGrace && i===12) || (idleSeries && i>0)) await page.waitForTimeout(report.graceMs+500);

      const started=performance.now();
      await page.locator("#acquire").click();
      const session={ok:false};
      try {
        const state=await until(page, async()=>{
          if (busy || !lease || document.querySelector("#release").hidden ||
              document.querySelector("video").readyState<2 || !pc || pc.connectionState!=="connected") return false;
          const stats=await pc.getStats();
          const decoded=[...stats.values()].some(v=>v.type==="inbound-rtp" && v.kind==="video" && v.framesDecoded>0);
          const state=await rpc("status");
          return decoded && state.mine && state.inputReady && state;
        });
        session.firstFrameAndInputMs=performance.now()-started;
        session.sourceReused=state.sourceReused;
        report.graceMs=state.sourceGraceMs;
        if(idleSeries) assert.equal(state.sourceReused,false);
        if(checkGrace){
          assert(report.graceMs>0 && report.graceMs<=60000);
          assert.equal(session.sourceReused,i>0 && i<12);
          if(i===12 || i===13) await page.evaluate(down=>rpc("key",{key:"ShiftLeft",down}),i===12);
        }
        session.ok=true;
      } catch(e){
        session.error=e.message;
        session.diagnostics=await page.locator("#connection").textContent();
        session.status=await page.evaluate(async()=>{
          const s=await rpc("status");
          return {phase:s.signaling, reused:s.sourceReused, upstream:s.upstream, downstream:s.downstream,
            packets:s.videoPackets, inputReady:s.inputReady, mine:s.mine, busy, videoState:document.querySelector("video").readyState};
        });
      }
      report.sessions.push(session);
      console.log(JSON.stringify({attempt:i+1,...session}));
      if(await page.evaluate(async()=>(await rpc("status")).mine)) await page.locator("#release").click();
      await until(page,async()=>!busy && !lease && !(await rpc("status")).owner &&
          !document.querySelector("#acquire").disabled);
      if(report.sessions.slice(-2).filter(s=>!s.ok).length===2) break;
    }
    assert(report.sessions.length===count && report.sessions.every(s=>s.ok),"至少一次连接失败");
    report.ok=true;
  }catch(e){report.error=e.message;throw e;}finally{
    await browser.close();await fs.writeFile(out,JSON.stringify(report,null,2)+"\n",{flag:"wx"});
  }
})().catch(e=>{console.error(e.message);process.exitCode=1;});
