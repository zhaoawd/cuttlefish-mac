// 在网关上测量浏览器派发点击到视频帧变色的时间，保留每轮原始记录。
const fs=require("node:fs/promises");
const {chromium}=require("playwright");
(async()=>{
  const [url,keys,out,certFile]=process.argv.slice(2);
  const rounds = Number(process.env.CF_BENCH_ROUNDS || 3);
  if (!Number.isInteger(rounds) || rounds < 1 || rounds > 100) throw new Error("无效轮数");
  const {alpha}=JSON.parse(await fs.readFile(keys));
  const args=certFile ? await require("./lan_chrome.cjs").lanChromeArgs(url, certFile) : [];
  const browser=await chromium.launch({channel:"chrome", args});
  const report={ok:false,rounds:[],path:"gateway",url,browser:browser.version()};
  const page=await browser.newPage();
  try{
    await page.goto(url);
    await page.locator("input").first().fill(alpha);
    await page.getByRole("button",{name:"登录"}).click();
    await page.locator("#acquire").click();
    await page.waitForFunction(()=>!busy && document.querySelector("video").readyState>=2 &&
      document.querySelector("#connection").textContent.includes("输入已就绪"));
    for(let i=0;i<rounds;i++){
      const {durations:samples,acks}=await page.evaluate(async()=>{
        const video=document.querySelector("video");
        const surface=document.createElement("canvas");surface.width=surface.height=1;
        const ctx=surface.getContext("2d",{willReadFrequently:true});
        function color(){
          ctx.drawImage(video,Math.floor(video.videoWidth*.75),Math.floor(video.videoHeight*.5),1,1,0,0,1,1);
          const [r,g,b]=ctx.getImageData(0,0,1,1).data;
          if(b-Math.max(r,g)>100) return "blue";
          if(Math.max(r,g,b)<35)return "black";
          throw new Error("初始测试色不匹配");
        }
        let previous=color();
        const durations=[],acks=[];
        for(let trial=0;trial<100;trial++){
          const rect=video.getBoundingClientRect();
          const options={bubbles:true,pointerId:1,clientX:rect.left+rect.width/2,clientY:rect.top+rect.height/2};
          // 合成 PointerEvent 没有浏览器分配的活动指针，直接调用同一坐标换算与输入入口。
          const start=performance.now();
          const ack = Promise.all([touch(options,true),touch(options,false)]).then(results=>{
            if (!results.every(Boolean)) return null;
            return performance.now()-start;
          });
          await new Promise((resolve,reject)=>{
            let callback;
            const timer=setTimeout(()=>{video.cancelVideoFrameCallback(callback);reject(new Error("变色超时，试次 "+trial));},5000);
            function observed(){
              const current=color();
              if(current!==previous){clearTimeout(timer);previous=current;durations.push(performance.now()-start);resolve();}
              else callback=video.requestVideoFrameCallback(observed);
            }
            callback=video.requestVideoFrameCallback(observed);
          });
          acks.push(await ack);
        }
        return {durations,acks};
      });
      const sorted=[...samples].sort((a,b)=>a-b);
      if (acks.length!==100 || !acks.every(Number.isFinite)) throw new Error("输入应答样本不完整");
      const sortedAcks=[...acks].sort((a,b)=>a-b);
      report.rounds.push({samples_ms:samples,input_ack_ms:acks,p50_ms:sorted[49],p95_ms:sorted[94],
        ack_p50_ms:sortedAcks[49],ack_p95_ms:sortedAcks[94]});
    }
    await page.locator("#release").click();
    await page.waitForFunction(()=>document.querySelector("#state").textContent.includes("空闲"));
    report.ok=true;
  }catch(e){report.error=e.message;
    report.connection=await page.evaluate(()=>({message:document.querySelector("#message")?.textContent,
      diagnostic:document.querySelector("#connection")?.textContent,state:pc?.connectionState})).catch(()=>null);
    throw e;}finally{
    await fs.writeFile(out,JSON.stringify(report,null,2)+"\n",{flag:"wx"});
    await browser.close();
  }
})().catch(e=>{console.error(e.message);process.exitCode=1;});
