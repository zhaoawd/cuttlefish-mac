// 在离线实验实例上通过管理员会话执行幂等的启停任务。
const {chromium}=require("playwright");
const fs=require("node:fs/promises");
const assert=require("node:assert/strict");
(async()=>{
  const [url,keys,operation,report]=process.argv.slice(2);
  assert(["start","stop"].includes(operation));
  const {admin}=JSON.parse(await fs.readFile(keys));
  const browser=await chromium.launch({channel:"chrome"});
  const result={ok:false,operation};
  const started=performance.now();
  try{
    const page=await browser.newPage();
    await page.goto(url);await page.locator("input[name=token]").fill(admin);
    await page.getByRole("button",{name:"登录"}).click();await page.locator("#device").waitFor();
    const job=await page.evaluate(async op=>{
      const requestId=crypto.randomUUID();
      const args={requestId,operation:op};
      const [a,b]=await Promise.all([rpc("job",args),rpc("job",args)]);
      if(a.id!==b.id || a.started!==b.started)throw new Error("任务重复");
      return a;
    },operation);
    while(performance.now()-started<1200000){
      const state=await page.evaluate(()=>rpc("status"));
      if(state.lastJob?.id===job.id && state.lastJob.state!=="running"){
        assert.equal(state.lastJob.state,"succeeded",state.lastJob.error);
        assert.equal(state.health,operation==="start"?"在线":"已关机");
        result.job=state.lastJob;result.health=state.health;result.ok=true;break;
      }
      await new Promise(r=>setTimeout(r,1000));
    }
    assert(result.ok,"设备任务超时");
  }catch(e){result.error=e.message;throw e;}finally{
    result.elapsedMs=performance.now()-started;
    await fs.writeFile(report,JSON.stringify(result,null,2)+"\n",{flag:"wx"});await browser.close();
  }
})().catch(e=>{console.error(e.message);process.exitCode=1;});
