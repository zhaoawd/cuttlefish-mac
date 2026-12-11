"use strict";
const el = id => document.getElementById(id);
let socket, serial = 0, lease = "", pc, timer, busy = false, pointer;
let proxyMode = false, proxyLogoutUrl = "";
const pending = new Map();
let offeredAt = 0, retries = 0, refreshAttempts = 0;
function rpc(action, data = {}) {
  if (socket?.readyState !== WebSocket.OPEN) return Promise.reject(new Error("连接已关闭"));
  const id = ++serial;
  return new Promise((resolve, reject) => {
    pending.set(id, {resolve, reject});
    socket.send(JSON.stringify({id, action, lease, ...data}));
  });
}
function closePeer() {
  pointer = undefined;
  if (pc) pc.close();
  pc = undefined;
  el("display_0").srcObject = null;
  el("display_0").hidden = el("capture").hidden = el("sound").hidden = true;
}
function stopMedia() {
  lease = "";
  retries = 0;
  closePeer();
}
async function mediaStatus(s) {
  const peer = pc;
  const label = el("connection");
  if (!peer || !s.mine) { label.textContent = ""; return; }
  const stats = await peer.getStats();
  if (pc !== peer) return;
  const rows = [...stats.values()];
  const transport = rows.find(v => v.type === "transport" && v.selectedCandidatePairId);
  const pair = stats.get(transport?.selectedCandidatePairId);
  const remote = stats.get(pair?.remoteCandidateId);
  const video = rows.find(v => v.type === "inbound-rtp" && v.kind === "video");
  label.textContent = [video?.framesDecoded ? "已解码 " + video.framesDecoded + " 帧" : "等待首帧",
    "设备连接 " + (s.upstream || "等待"), s.signaling === "wait for previous CVD session" && "等待上一设备会话结束", "收到视频包 " + (s.videoPackets || 0), s.inputReady ? "输入已就绪" : "等待输入通道", remote && [remote.protocol,remote.candidateType].join(" "),
    Number.isFinite(pair?.currentRoundTripTime) && "RTT " + Math.round(pair.currentRoundTripTime*1000) + " ms"].filter(Boolean).join(" · ");
}
function render(s) {
  if (!s.mine && lease) stopMedia();
  el("enqueue").hidden = s.mine || s.position > 0 || (!s.owner && !s.waiting);
  el("dequeue").hidden = !s.position;
  el("queue").textContent = s.position ? "排队位置 " + s.position : s.waiting ? "等待人数 " + s.waiting : "";
  el("release").textContent = s.waiting ? "交给下一位" : "释放控制权";
  el("reconnect").hidden = !s.mine;
  el("reconnect").disabled = el("release").disabled = busy;
  mediaStatus(s).catch(report);
  if (s.mine && pc && !busy && s.upstream === "connected" && s.inputReady &&
      el("display_0").readyState < 2 && refreshAttempts < 3 && performance.now()-offeredAt > 1500) {
    refreshAttempts++;
    rpc("refreshFrame").catch(report);
  }
  if (s.mine && pc && !busy && retries === 0 && performance.now()-offeredAt > 10000 &&
      (s.upstream === "connected" && (!s.inputReady || el("display_0").readyState < 2))) {
    retries++;
    connectMedia(true);
  }
  el("identity").textContent = s.user;
  el("state").textContent = [s.health, s.owner ? "当前控制者 · " + s.owner : "设备空闲"].join(" · ");
  el("acquire").disabled = !!s.owner || (s.waiting > 0 && s.position !== 1) || s.health !== "在线" || s.taskRunning;
  el("admin").hidden = s.role !== "admin";
  el("installSaved").disabled = !el("saved").value || !!s.owner || s.taskRunning || s.health !== "在线";
  if (s.lastJob) {
    const j = s.lastJob;
    el("task").textContent = [j.operation,j.state,j.error].filter(Boolean).join(" · ");
    if (j.operation === "doctor" && j.state === "succeeded" && el("diagnostic").dataset.id !== j.id) {
      el("diagnostic").dataset.id = j.id;
      rpc("diagnostic",{requestId:j.id}).then(v=>el("diagnostic").textContent=JSON.stringify(v,null,2)).catch(report);
    }
  }
  el("release").hidden = !s.mine; el("capture").hidden = !s.mine;
  el("revoke").dataset.generation = s.generation || "";
  el("revoke").hidden = s.role !== "admin" || !s.owner;
}
function report(error) { el("message").textContent = error.message; }
el("login").onsubmit = async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const token = form.elements.token.value;
  let localSession = false;
  form.querySelector("button").disabled = true;
  try {
    socket = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/session");
    await new Promise((ok, fail) => {socket.onopen = ok; socket.onerror = () => fail(new Error("无法连接共享服务"));});
    socket.onmessage = ({data}) => {
      const msg = JSON.parse(data), p = pending.get(msg.id);
      if (!p) return;
      pending.delete(msg.id);
      if (msg.error) p.reject(new Error(msg.error)); else p.resolve(msg.result);
    };
    socket.onclose = event => {
      clearInterval(timer);
      for (const p of pending.values()) p.reject(new Error("控制连接已断开"));
      pending.clear(); stopMedia(); el("device").hidden = true;
      if (proxyMode) {
        form.hidden = true;
        el("identity").textContent = "";
        el("message").textContent = event?.reason || "身份会话已结束或已撤销，请刷新重新登录";
        return;
      }
      form.hidden = false;
      if (localSession) location.reload();
    };
    const state = await rpc("login", {token});
    localSession = !!token;
    el("logout").hidden = !(localSession || (proxyMode && proxyLogoutUrl));
    form.reset(); form.hidden = true; el("device").hidden = false; el("message").textContent = "";
    if (state.role === "admin") await refreshFiles();
    render(state);
    timer = setInterval(async () => {
      if (busy) return;
      try { render(await rpc(lease ? "renew" : "status")); }
      catch (e) { stopMedia(); report(e); }
    }, Math.min(2000, state.ttlMs / 3));
  } catch (e) {report(e);} finally { form.querySelector("button").disabled = false; }
};
el("logout").onclick = () => {
  clearInterval(timer);
  stopMedia();
  el("device").hidden = true;
  if (proxyMode && proxyLogoutUrl) {
    socket.onclose = null;
    socket.close(1000);
    location.assign(proxyLogoutUrl);
    return;
  }
  socket.close(1000);
};
async function connectMedia(reconnect) {
  if (busy) return;
  busy = true;
  try {
    if (reconnect) {
      await rpc("resetMedia");
      closePeer();
    } else {
      lease = (await rpc("acquire")).lease;
      retries = 0;
      render(await rpc("status"));
    }
    offeredAt = performance.now();
    refreshAttempts = 0;
    const peer = new RTCPeerConnection();
    pc = peer;
    const video = el("display_0"), stream = new MediaStream();
    video.srcObject = stream;
    peer.ontrack = e => { stream.addTrack(e.track); video.hidden = false; video.play().catch(() => { el("sound").hidden = false; }); };
    peer.addTransceiver("video", {direction:"recvonly"});
    peer.addTransceiver("audio", {direction:"recvonly"});
    await peer.setLocalDescription(await peer.createOffer());
    const ans = await rpc("offer", {sdp:peer.localDescription.sdp});
    await peer.setRemoteDescription({type:"answer", sdp:ans.sdp});
    render(await rpc("status")); el("message").textContent = "";
  } catch (e) {
    if (lease) await rpc("release").catch(()=>{});
    stopMedia(); report(e);
  } finally {
    busy = false;
    el("reconnect").disabled = el("release").disabled = false;
  }
}
el("acquire").onclick = () => connectMedia(false);
el("reconnect").onclick = () => connectMedia(true);
for (const action of ["enqueue","dequeue"]) {
  el(action).onclick = () => rpc(action).then(render).catch(report);
}
el("release").onclick = () => rpc("release").then(render).catch(report);
el("revoke").onclick = () => rpc("revoke",{generation:el("revoke").dataset.generation}).then(render).catch(report);
el("sound").onclick = () => el("display_0").play().then(()=>{el("sound").hidden=true;}).catch(report);
const video = el("display_0");
function touch(e, down) {
  const rect = video.getBoundingClientRect();
  const coord = (p,len,px) => Math.max(0, Math.min(px-1, Math.floor(p * px / len)));
  return rpc("touch",{x:coord(e.clientX-rect.left,rect.width,video.videoWidth), y:coord(e.clientY-rect.top,rect.height,video.videoHeight), down}).catch(report);
}
video.onpointerdown = e => { if (pointer !== undefined) return; pointer=e.pointerId;video.focus();video.setPointerCapture(pointer);touch(e,true); };
video.onpointermove = e => { if (pointer === e.pointerId) touch(e,true); };
video.onpointerup = video.onpointercancel = e => { if (pointer !== e.pointerId) return; pointer=undefined;touch(e,false); };
video.onkeydown = video.onkeyup = e => { e.preventDefault(); if (!e.repeat) rpc("key",{key:e.code,down:e.type==="keydown"}).catch(report); };

document.querySelectorAll("[data-op]").forEach(button => {
  button.onclick = async () => {
    button.disabled = true;
    try {
      const job = await rpc("job",{operation:button.dataset.op, requestId:crypto.randomUUID()});
      el("task").textContent = job.operation + " · " + job.state;
    } catch (e) {report(e);} finally {button.disabled = false;}
  };
});

el("capture").onclick = () => {
  if (!lease || !video.videoWidth) return;
  const canvas=document.createElement("canvas");
  canvas.width=video.videoWidth;canvas.height=video.videoHeight;
  canvas.getContext("2d").drawImage(video,0,0);
  canvas.toBlob(blob=>{
    if(!blob) return;
    const a=document.createElement("a");
    a.href=URL.createObjectURL(blob);a.download="android-screen.png";a.click();
    setTimeout(()=>URL.revokeObjectURL(a.href),1000);
  });
};
async function refreshFiles(selected) {
  const names = await rpc("files");
  const list = el("saved");
  list.replaceChildren(...names.map(name => new Option(name, name)));
  if (selected) list.value = selected;
}
function installSaved(name) {
  return rpc("job", {requestId:crypto.randomUUID(), operation:"install/" + name});
}
el("installSaved").onclick = async () => {
  el("installSaved").disabled = true;
  try { await installSaved(el("saved").value); }
  catch (e) { report(e); }
};
el("install").onclick = async () => {
  const f=el("apk").files[0];
  if(!f) return;
  el("install").disabled=true;
  try {
    await rpc("upload",{name:f.name,size:f.size});
    for(let i=0; i<f.size; i+=32768) {
      const bytes=new Uint8Array(await f.slice(i,i+32768).arrayBuffer());
      await rpc("chunk",{data:btoa(String.fromCharCode(...bytes))});
    }
    const saved=await rpc("finish");
    el("task").textContent="已上传 " + saved.name;
    await refreshFiles(saved.name);
    await installSaved(saved.name);
  } catch(e){report(e);} finally{el("install").disabled=false;}
};

fetch("/auth-mode").then(r=>r.json()).then(({proxy, logoutUrl})=>{
  if (proxy) {
    proxyMode = true;
    proxyLogoutUrl = logoutUrl || "";
    el("login").elements.token.required=false;
    el("login").hidden=true;
    el("login").requestSubmit();
  }
}).catch(report);
