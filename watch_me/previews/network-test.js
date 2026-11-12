const isEmbedded = Boolean(window.parent && window.parent !== window);
if (isEmbedded) {
  document.body.classList.add("is-embedded");
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && !event.defaultPrevented) {
      event.preventDefault();
      window.parent.postMessage({type: "watch.me:speed-test-close"}, window.location.origin);
    }
  });
}

/*
 * Icon geometry from the locally bundled Lucide library, ISC License.
 * Copyright (c) 2026 Lucide Icons and Contributors.
 * Permission to use, copy, modify, and/or distribute this software for any
 * purpose with or without fee is hereby granted, provided that the above
 * copyright notice and this permission notice appear in all copies.
 * THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES
 * WITH REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF
 * MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR
 * ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES
 * WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN AN
 * ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT OF
 * OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THIS SOFTWARE.
 * Feather-derived icons: Copyright (c) 2013-present Cole Bemis, MIT License.
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */
const icons = {
  ArrowLeft: [["path", {d: "m12 19-7-7 7-7"}], ["path", {d: "M19 12H5"}]],
  ArrowRight: [["path", {d: "M5 12h14"}], ["path", {d: "m12 5 7 7-7 7"}]],
  ArrowLeftRight: [["path", {d: "M8 3 4 7l4 4"}], ["path", {d: "M4 7h16"}], ["path", {d: "m16 21 4-4-4-4"}], ["path", {d: "M20 17H4"}]],
  Monitor: [["rect", {width: "20", height: "14", x: "2", y: "3", rx: "2"}], ["line", {x1: "8", x2: "16", y1: "21", y2: "21"}], ["line", {x1: "12", x2: "12", y1: "17", y2: "21"}]],
  Play: [["path", {d: "M5 5a2 2 0 0 1 3.008-1.728l11.997 6.998a2 2 0 0 1 .003 3.458l-12 7A2 2 0 0 1 5 19z"}]],
  Square: [["rect", {width: "18", height: "18", x: "3", y: "3", rx: "2"}]],
  Download: [["path", {d: "M12 15V3"}], ["path", {d: "M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"}], ["path", {d: "m7 10 5 5 5-5"}]],
  ChevronDown: [["path", {d: "m6 9 6 6 6-6"}]],
  Check: [["path", {d: "M20 6 9 17l-5-5"}]]
};
icons.Maximize = [["path", {d:"M8 3H5a2 2 0 0 0-2 2v3M16 3h3a2 2 0 0 1 2 2v3M21 16v3a2 2 0 0 1-2 2h-3M8 21H5a2 2 0 0 1-2-2v-3"}]];
const $ = (id) => document.getElementById(id);
const number = (value, digits = 2) => new Intl.NumberFormat("en-GB", {minimumFractionDigits: digits, maximumFractionDigits: digits}).format(value);
const svgNS = "http://www.w3.org/2000/svg";
function svgNode(tag, attrs) {
  const node = document.createElementNS(svgNS, tag);
  Object.entries(attrs).forEach(([key, value]) => node.setAttribute(key, value));
  return node;
}
function icon(name) {
  const node = svgNode("svg", {viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": "1.7", "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true", class: "icon"});
  icons[name].forEach(([tag, attrs]) => node.append(svgNode(tag, attrs)));
  return node;
}
document.querySelectorAll("[data-icon]").forEach((el) => {
  const node = icon(el.dataset.icon);
  if (el.id) node.id = el.id;
  el.replaceWith(node);
});


const activeStatuses = new Set(["queued", "running"]);
const statusNames = {queued:"Starting",running:"Running",succeeded:"Completed",failed:"Failed",cancelled:"Stopped",interrupted:"Interrupted"};
const finite = value => typeof value === "number" && Number.isFinite(value);
const displayNumber = (value, digits=2) => finite(value) ? number(value,digits) : "n/a";
let currentRun=null, activeTestId=null, pollTimer=null, retryTimer=null, pending=false, capabilities=null, pageClosed=false;
let hostCatalog=[], history=[], contextGeneration=0, contextTimer=null, resultGeneration=0;
let selectedTarget=null, operationGeneration=0, displayDirection="send";
let originId="local", pathSource=null;
let pathData=null, pathView=null, pathDrag=null;
let pathMessage="Topology not loaded", pathScope=null, pathRunId=null, pathViewKey=null, pathRenderedGraph=null;
let cols=32, cells=[];
const rows=8;
const directions={send:"send",receive:"receive",both:"bidirectional"};
const origins=new Map([["local",{id:"local",name:"Mac watch.me",available:false}]]);
const drafts=new Map();
const rateLimit=direction=>direction==="both"?100:200;
const routeArrow=direction=>direction==="receive"?"←":direction==="both"?"↔":"→";
const routeColors=new Map([
  ["coherent","var(--path-coherent)"],["partial","var(--path-partial)"],["ambiguous","var(--path-ambiguous)"]
]);
const evidenceLabels=new Map([
  ["coherent","SNMP: coherent"],["partial","SNMP: partial"],["ambiguous","SNMP: ambiguous"],
  ["collecting","SNMP: collecting evidence"],["unavailable","SNMP evidence unavailable"]
]);

function showError(message="") {
  $("testError").textContent=message;
  $("testError").hidden=!message;
}
async function api(path, options={}) {
  const response=await fetch(path,{cache:"no-store",...options});
  let data;
  try { data=await response.json(); } catch { throw new Error("Invalid response from watch.me"); }
  if(!response.ok) {
    const detail=typeof data.detail==="string" ? data.detail : "Request failed ("+response.status+")";
    throw new Error(detail);
  }
  return data;
}
function resolveHost(value) {
  const text=String(value).trim();
  if(selectedTarget&&text===selectedTarget.name)return selectedTarget;
  const matches=hostCatalog.filter(host=>host.name.toLowerCase()===text.toLowerCase()||host.ip===text);
  if(matches.length===1) return matches[0];
  const parts=text.split(".");
  if(parts.length!==4||parts.some(part=>!/^\d{1,3}$/.test(part)||Number(part)>255)) return null;
  const ip=parts.map(Number).join(".");
  return hostCatalog.find(host=>host.ip===ip)||{name:ip,ip};
}
function selection() {
  const origin=origins.get(originId), remote=originId==="qlab-b";
  const host=remote ? origin.target : resolveHost($("target").value);
  return {origin,host,port:remote ? origin.target?.port : Number($("port").value),duration:Number($("duration").value),
    protocol:document.querySelector('input[name="protocol"]:checked').value,
    direction:document.querySelector('input[name="direction"]:checked').value,rate_mbps:Number($("rate").value)};
}
function originUnavailable({origin,host,port}) {
  if(!capabilities)return "The speed test service is unavailable";
  if(origin.id==="qlab-b") {
    if(!origin.available)return origin.error||"QLab B SSH access is not configured";
    if(!host?.ip||port!==5201)return "The fixed QNAP destination is not configured";
  } else if(!origin.available)return capabilities.error||"iperf3 is unavailable on this Mac";
  return "";
}
function updateControls() {
  const picked=selection(), remote=originId==="qlab-b", busy=Boolean(activeTestId)||pending;
  const unavailable=capabilities ? originUnavailable(picked) : "";
  $("source").disabled=busy||!capabilities;
  $("testSettings").disabled=busy;
  $("target").readOnly=remote;
  $("target").disabled=busy||remote;
  $("targetToggle").disabled=busy||remote;
  $("targetToggle").hidden=remote;
  $("port").readOnly=remote;
  document.querySelectorAll("#historyRows .history-open").forEach(button=>{button.disabled=busy;});
  $("runButton").disabled=pending||(!activeTestId&&(!capabilities||Boolean(unavailable)));
  $("runButton").classList.toggle("running",Boolean(activeTestId));
  $("runButton").replaceChildren(icon(activeTestId?"Square":"Play"),Object.assign(document.createElement("span"),{textContent:activeTestId?"Stop test":"Start test"}));
  $("iperfVersion").textContent=remote ? (unavailable?"Remote unavailable":"SSH configured · Unverified") :
    capabilities?.binary_version||capabilities?.version||(capabilities?"iperf3 unavailable":"Checking iperf3");
  $("originStatus").textContent=unavailable;
  $("originStatus").hidden=!unavailable;
  $("routeSourceMeta").textContent=remote ? picked.origin.ip||"Source address unavailable" :
    pathSource?.ip ? pathSource.ip+(pathSource.interface?" · "+pathSource.interface:"") :
      capabilities?"Local interface unavailable":"Checking local interface";
  $("routeTargetMeta").textContent=picked.host ? picked.host.ip+":"+picked.port : "Unknown IPv4 address";
  $("routeProtocol").textContent=picked.protocol+" · "+(picked.direction==="both"?"2 streams":"1 stream");
  const arrow=icon(picked.direction==="receive"?"ArrowLeft":picked.direction==="both"?"ArrowLeftRight":"ArrowRight");
  arrow.id="routeArrow"; $("routeArrow").replaceWith(arrow);
  $("rateValue").textContent=picked.rate_mbps+" Mbit/s";
}
function syncRateLimit() {
  const max=rateLimit(selection().direction);
  $("rate").max=max;
  if(Number($("rate").value)>max)$("rate").value=max;
  $("rateMax").textContent=max+" Mbit/s";
}
function applyDraft(draft) {
  $("target").value=draft.target;
  selectedTarget=draft.selectedTarget||null;
  $("port").value=draft.port;
  $("duration").value=draft.duration;
  $("target").setCustomValidity("");
  $("port").setCustomValidity("");
  $("duration").setCustomValidity("");
  document.querySelectorAll('input[name="protocol"], input[name="direction"]').forEach(input=>{
    if(input.value===draft[input.name])input.checked=true;
  });
  syncRateLimit();
  $("rate").value=draft.rate_mbps;
}
function switchOrigin(id) {
  if(id===originId||!origins.has(id))return;
  drafts.set(originId,{...selection(),target:$("target").value,selectedTarget,port:$("port").value,duration:$("duration").value});
  originId=id;
  $("source").value=id;
  const target=origins.get(id).target;
  applyDraft(drafts.get(id)||{target:target?.name||target?.ip||"",port:target?.port||"",duration:1,rate_mbps:1,protocol:"TCP",direction:"send"});
  targetPicker.close();
}
function restoreActiveRun(run) {
  const request=run.request;
  if(!request?.target)return;
  switchOrigin(request.origin||"local");
  const remote=originId==="qlab-b";
  const host=remote ? origins.get(originId).target : resolveHost(request.target);
  applyDraft({...request,target:host?.name||request.target,selectedTarget:remote?null:host,port:remote?host?.port||"":request.port});
}
function requestPathSoon() {
  clearTimeout(contextTimer);
  contextGeneration++;
  pathSource=null; pathData=null; pathMessage="Reading current topology";renderPath();updateControls();
  contextTimer=setTimeout(()=>refreshPath(),300);
}
async function refreshPath() {
  clearTimeout(contextTimer);
  const picked=selection(), generation=++contextGeneration;
  if(!picked.host?.ip) {
    pathData=null;pathSource=null;pathMessage="Destination IPv4 address is unknown";renderPath();updateControls();return;
  }
  pathMessage="Reading current topology";renderPath();
  try {
    const remote=picked.origin.id==="qlab-b";
    const query="target="+encodeURIComponent(picked.host.ip)+(remote?"&origin=qlab-b":"");
    const data=await api("/api/network-tests/path?"+query);
    if(generation!==contextGeneration) return;
    if(remote&&(!picked.origin.ip||data.source?.ip!==picked.origin.ip))throw new Error("Topology for QLab B is unavailable");
    pathData=data; pathSource=data.source;renderPath();updateControls();
  } catch(error) {
    if(generation!==contextGeneration) return;
    pathData=null; pathSource=null; pathMessage=error.message;renderPath();updateControls();
  }
}
function bindTargetPicker() {
  const input=$("target"), menu=$("targetOptions"), toggle=$("targetToggle");
  let options=[], active=-1;
  function close() {
    menu.hidden=true; input.setAttribute("aria-expanded","false");toggle.setAttribute("aria-expanded","false");
    input.removeAttribute("aria-activedescendant");active=-1;
  }
  function choose(host) {
    if(host) {selectedTarget=host;input.value=host.name;}
    close();updateControls();requestPathSoon();
  }
  function open() {
    if(input.disabled) return;
    const query=input.value.trim().toLowerCase();
    const known=hostCatalog.some(host=>host.name.toLowerCase()===query||host.ip===query);
    const matches=hostCatalog.filter(host=>known||!query||host.name.toLowerCase().includes(query)||host.ip.includes(query));
    options=matches.map((host,index)=>{
      const option=document.createElement("button");
      option.type="button";option.id="target-option-"+index;option.setAttribute("role","option");option.setAttribute("aria-selected","false");
      option.append(document.createTextNode(host.name));
      const detail=document.createElement("small");detail.textContent=host.ip;option.append(detail);
      option.addEventListener("pointerdown",event=>event.preventDefault());
      option.addEventListener("click",()=>choose(host));return option;
    });
    const manual=resolveHost(input.value);
    if(manual&&!matches.some(host=>host.ip===manual.ip)) {
      const option=document.createElement("button");option.type="button";option.id="target-option-manual";
      option.setAttribute("role","option");option.textContent="Use "+manual.ip;
      option.addEventListener("pointerdown",event=>event.preventDefault());
      option.addEventListener("click",()=>choose(manual));options.push(option);
    }
    if(!options.length) {
      const empty=document.createElement("span");empty.textContent="No matching host";menu.replaceChildren(empty);
    } else menu.replaceChildren(...options);
    menu.hidden=false;active=-1;input.setAttribute("aria-expanded","true");toggle.setAttribute("aria-expanded","true");
  }
  input.addEventListener("focus",open);
  input.addEventListener("input",()=>{selectedTarget=null;input.setCustomValidity("");updateControls();requestPathSoon();open();});
  input.addEventListener("keydown",event=>{
    if(event.key==="Escape"&&!menu.hidden) {event.preventDefault();close();}
    else if(["ArrowDown","ArrowUp"].includes(event.key)) {
      event.preventDefault();if(menu.hidden)open();if(!options.length)return;
      active=(active+(event.key==="ArrowDown"?1:-1)+options.length)%options.length;
      options.forEach((option,index)=>option.setAttribute("aria-selected",String(index===active)));
      input.setAttribute("aria-activedescendant",options[active].id);options[active].scrollIntoView?.({block:"nearest"});
    } else if(event.key==="Enter"&&!menu.hidden&&active>=0) {event.preventDefault();options[active].click();}
  });
  toggle.addEventListener("pointerdown",event=>event.preventDefault());
  toggle.addEventListener("click",()=>{if(menu.hidden){input.focus();open();}else close();});
  $("targetPicker").addEventListener("focusout",event=>{if(!$("targetPicker").contains(event.relatedTarget))close();});
  document.addEventListener("pointerdown",event=>{if(!$("targetPicker").contains(event.target))close();});
  return {close,open};
}
const targetPicker=bindTargetPicker();

function chartData(run) {
  const chosen=run?.request?.direction==="both" ? run.directions?.[displayDirection] : run;
  const samples=Array.isArray(chosen?.samples) ? chosen.samples : [];
  const receiver=samples.some(sample=>finite(sample.received_bps));
  return {samples,summary:chosen?.summary||{},role:receiver?"receiver":"sender",
    key:receiver?"received_bps":"sent_bps",note:run?.request?.direction==="both"?" · "+displayDirection+" direction":""};
}
function drawChart() {
  const data=chartData(currentRun), duration=currentRun?.request?.duration||Number($("duration").value);
  const peak=Math.max(0,...data.samples.map(sample=>finite(sample[data.key])?sample[data.key]/1e6:0));
  const maximum=Math.max(10,Math.ceil(Math.max(peak,(currentRun?.request?.rate_mbps||Number($("rate").value))*1.2)/10)*10);
  const bins=Array.from({length:cols},(_,index)=>{
    const start=index*duration/cols,end=(index+1)*duration/cols;
    const values=data.samples.filter(sample=>sample.end>start&&sample.start<end&&finite(sample[data.key])).map(sample=>sample[data.key]/1e6);
    return values.length?Math.max(...values):null;
  });
  $("axisMax").textContent=number(maximum,0);$("axisMid").textContent=number(maximum/2,0);
  [["axisQuarter",.25],["axisHalf",.5],["axisThreeQuarter",.75],["axisEnd",1]].forEach(([id,fraction])=>{$(id).textContent=number(duration*fraction,1)+" s";});
  cells.forEach((cell,index)=>{
    const column=index%cols,row=rows-1-Math.floor(index/cols),value=bins[column];
    cell.classList.toggle("active",finite(value)&&value/maximum*rows>row);
    cell.dataset.sample=finite(value)?column:-1;
    cell.dataset.value=finite(value)?value:"";
  });
  const label=data.samples.length ? data.role+" intervals"+data.note+"; peak per time bucket, "+duration+" seconds" : "No throughput measurements";
  $("pillGrid").setAttribute("aria-label",label);
  $("lineChart").setAttribute("aria-label",label);
  let path="", gap=true;
  data.samples.forEach(sample=>{
    const value=sample[data.key];
    if(!finite(value)){gap=true;return;}
    const x=Math.max(0,Math.min(1000,(sample.start+sample.end)/2/duration*1000)),y=195-Math.min(1,value/1e6/maximum)*190;
    path+=(gap?"M":"L")+x+","+y+" ";gap=false;
  });
  $("linePath").setAttribute("d",path);
  $("linePoints").replaceChildren();
}
function resizeChart() {
  const width=$("plotArea").getBoundingClientRect().width-32;
  if(width<=0)return;
  cols=Math.max(10,Math.min(40,Math.floor(width/17)));
  $("pillGrid").style.setProperty("--cols",cols);
  cells=Array.from({length:rows*cols},(_,index)=>{
    const cell=document.createElement("span");cell.className="pill";cell.dataset.column=index%cols;
    cell.setAttribute("aria-hidden","true");return cell;
  });
  $("pillGrid").replaceChildren(...cells);
  $("lineChart").style.height=(((width-(cols-1)*3)/cols/1.58)*rows+(rows-1)*3)+"px";
  drawChart();
}
function runHosts(run) {
  const request=run.request||{}, recorded=run.source||{};
  const origin=origins.get(request.origin||"local");
  const sourceName=recorded.name&&recorded.name!=="local" ? recorded.name : origin?.name;
  const source=sourceName&&recorded.ip&&sourceName!==recorded.ip ?
    sourceName+" ("+recorded.ip+")" : sourceName||recorded.ip||"Unknown source";
  const targetName=request.target&&origin?.target?.ip===request.target ? origin.target.name : null;
  const address=request.target ? request.target+(request.port?":"+request.port:"") : "Unknown destination";
  const target=targetName ? targetName+" ("+address+")" : address;
  return source+" "+routeArrow(request.direction)+" "+target;
}
function renderResult() {
  const data=chartData(currentRun), summary=data.summary, request=currentRun?.request;
  const status=currentRun?.status||"empty";
  $("resultDirectionTabs").hidden=request?.direction!=="both";
  document.querySelectorAll("[data-result-direction]").forEach(button=>button.setAttribute("aria-pressed",String(button.dataset.resultDirection===displayDirection)));
  $("resultStatus").dataset.state=status;
  $("resultStatus").textContent=statusNames[status]||"Not run";
  const latest=data.samples.filter(sample=>finite(sample[data.key])).at(-1);
  $("currentRate").textContent=displayNumber(latest?latest[data.key]/1e6:null);
  $("chartKicker").textContent="Throughput · "+data.role+" intervals"+data.note;
  $("chartLegend").textContent=data.samples.length?data.role:"No measurements";
  $("receivedRate").textContent=displayNumber(finite(summary.received_bps)?summary.received_bps/1e6:null);
  $("receivedRateLabel").textContent="Received throughput"+data.note;
  $("receivedBytes").textContent=displayNumber(finite(summary.received_bytes)?summary.received_bytes/1e6:null,1);
  $("elapsedTime").textContent=displayNumber(summary.seconds);
  const udp=request?.protocol==="UDP";
  $("lossLabel").textContent=udp?"UDP loss (%)":"TCP retransmissions";
  $("retransmits").textContent=displayNumber(udp?summary.lost_percent:summary.retransmits,udp?2:0);
  $("sampleInfo").textContent=data.samples.length+" measured intervals";
  $("chartSource").textContent=currentRun ? "iperf3 · "+new Date(currentRun.started_at||currentRun.created_at).toLocaleString("en-GB") : "No test selected";
  $("resultParameters").textContent=request ? request.protocol+" · "+directions[request.direction]+" · "+request.rate_mbps+" Mbit/s · "+request.duration+" s" : "No test selected";
  $("resultHosts").textContent=currentRun ? runHosts(currentRun) : "No test selected";
  $("downloadResult").disabled=!currentRun||activeStatuses.has(status);
  const elapsed=data.samples.length?Math.max(...data.samples.map(sample=>finite(sample.end)?sample.end:0)):0;
  $("progress").style.transform="scaleX("+(status==="succeeded"?1:Math.min(1,request?elapsed/request.duration:0))+")";
  $("footerMeta").textContent=request ? "Configured target: "+request.rate_mbps+" Mbit/s / direction" : "Ready to collect real measurements";
  if(currentRun?.error)showError(currentRun.error);
  drawChart();
  renderPath();
}
function renderHistory() {
  $("historyCount").textContent=history.length+" tests";
  const nodes=history.map(run=>{
    const row=document.createElement("tr"), request=run.request||{}, summary=run.summary||{};
    const first=document.createElement("td"), button=document.createElement("button");
    button.type="button";button.className="history-open";button.textContent=runHosts(run);
    button.disabled=Boolean(activeTestId)||pending;
    button.addEventListener("click",()=>selectRun(run.id));
    first.append(button);row.append(first);
    const received=request.direction==="both" ? "Send "+displayNumber(finite(run.directions?.send?.summary?.received_bps)?run.directions.send.summary.received_bps/1e6:null)+" / Receive "+displayNumber(finite(run.directions?.receive?.summary?.received_bps)?run.directions.receive.summary.received_bps/1e6:null) : displayNumber(finite(summary.received_bps)?summary.received_bps/1e6:null);
    const seconds=request.direction==="both" ? "Send "+displayNumber(run.directions?.send?.summary?.seconds)+" / Receive "+displayNumber(run.directions?.receive?.summary?.seconds) : displayNumber(summary.seconds);
    [new Date(run.created_at).toLocaleString("en-GB"),(request.protocol||"")+" · "+(directions[request.direction]||""),received+" Mbit/s",seconds+" s",statusNames[run.status]||run.status].forEach(value=>{
      const cell=document.createElement("td");cell.textContent=value;row.append(cell);
    });
    return row;
  });
  if(!nodes.length) {
    const row=document.createElement("tr"),cell=document.createElement("td");cell.colSpan=6;cell.textContent="No tests recorded";row.append(cell);nodes.push(row);
  }
  $("historyRows").replaceChildren(...nodes);
}
async function refreshHistory() {
  const data=await api("/api/network-tests");history=data.runs||[];renderHistory();
}
async function refreshHistorySafely() {
  try {await refreshHistory();}
  catch(error){$("testStatusNote").textContent="History unavailable: "+error.message;}
}
async function selectRun(id) {
  if(activeTestId||pending)return;
  const generation=++resultGeneration;
  try {
    const run=await api("/api/network-tests/"+encodeURIComponent(id));
    if(generation!==resultGeneration||activeTestId||pending)return;
    currentRun=run;pathScope=null;displayDirection="send";showError();renderResult();
  }catch(error){if(generation===resultGeneration&&!activeTestId&&!pending)showError(error.message);}
}
function schedulePoll() {
  clearTimeout(pollTimer);
  if(activeTestId&&!pageClosed)pollTimer=setTimeout(pollActive,750);
}
async function pollActive() {
  const id=activeTestId;if(!id)return;
  try {
    const run=await api("/api/network-tests/"+encodeURIComponent(id));
    if(activeTestId!==id)return;
    currentRun=run;
    $("testStatusNote").textContent="";
    if(!activeStatuses.has(run.status)) {
      activeTestId=null;
      updateControls();
    }
    renderResult();
    if(!activeTestId)await refreshHistorySafely();
  }catch(error){$("testStatusNote").textContent="Live updates unavailable: "+error.message;}
  finally{schedulePoll();}
}
async function submitTest(event) {
  event.preventDefault();if(pending)return;
  const operation=++operationGeneration;
  if(activeTestId) {
    const cancellingId=activeTestId;
    pending=true;updateControls();
    try {
      const run=await api("/api/network-tests/"+encodeURIComponent(cancellingId)+"/cancel",{method:"POST"});
      if(operation!==operationGeneration||(activeTestId&&activeTestId!==cancellingId))return;
      currentRun=run;
      if(!activeStatuses.has(run.status))activeTestId=null;
      showError();renderResult();await refreshHistorySafely();
    }catch(error){if(operation===operationGeneration)showError(error.message);}
    finally{if(operation===operationGeneration){pending=false;updateControls();schedulePoll();}}
    return;
  }
  const picked=selection();
  const unavailable=originUnavailable(picked);
  if(unavailable){showError(unavailable);return;}
  if(!picked.host){$("target").setCustomValidity("Select a host or enter a valid IPv4 address.");$("target").reportValidity();return;}
  if(!Number.isInteger(picked.port)||picked.port<1||picked.port>65535){$("port").setCustomValidity("Enter a port between 1 and 65535.");$("port").reportValidity();return;}
  if(!Number.isInteger(picked.duration)||picked.duration<1||picked.duration>30){$("duration").setCustomValidity("Enter a duration between 1 and 30 seconds.");$("duration").reportValidity();return;}
  if(!Number.isInteger(picked.rate_mbps)||picked.rate_mbps<1||picked.rate_mbps>rateLimit(picked.direction)){
    showError("Bandwidth limit is out of range for this direction");return;
  }
  pending=true;resultGeneration++;displayDirection="send";currentRun=null;showError();targetPicker.close();updateControls();renderResult();
  try {
    const request={target:picked.host.ip,port:picked.port,protocol:picked.protocol,direction:picked.direction,duration:picked.duration,rate_mbps:picked.rate_mbps};
    if(picked.origin.id==="qlab-b")request.origin=picked.origin.id;
    const run=await api("/api/network-tests",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify(request)});
    if(operation!==operationGeneration){
      if(activeStatuses.has(run.status))fetch("/api/network-tests/"+encodeURIComponent(run.id)+"/cancel",{method:"POST",keepalive:true}).catch(()=>{});
      return;
    }
    currentRun=run;activeTestId=activeStatuses.has(run.status)?run.id:null;
    await refreshHistorySafely();
  }catch(error){if(operation===operationGeneration)showError(error.message);}
  finally{if(operation===operationGeneration){pending=false;updateControls();renderResult();schedulePoll();}}
}

function setMapView(view) {
  pathView=view;$("pathMap").setAttribute("viewBox",[view.x,view.y,view.width,view.height].join(" "));
}
function mapLayer() {
  const result=Boolean(currentRun&&(pathScope ? pathScope==="result" : currentRun.route_evidence));
  const evidence=result ? currentRun.route_evidence : null;
  const graph=result ? evidence?.graph : pathData;
  const nodes=Array.isArray(graph?.nodes)?graph.nodes:[];
  const edges=Array.isArray(graph?.links)?graph.links:[];
  const color=result ? routeColors.get(evidence?.status) : "#218a94";
  const pathIds=new Set(color ? (result ? evidence.link_ids : graph?.path_link_ids)||[] : []);
  const nodeIds=new Set(result ? edges.filter(edge=>pathIds.has(edge.id)).flatMap(edge=>[edge.from_device_id,edge.to_device_id]) : graph?.path_node_ids||[]);
  return {result,evidence,graph,nodes,edges,color,pathIds,nodeIds};
}
function fitPath(all=false) {
  const {nodes,nodeIds}=mapLayer();
  if(!nodes.length)return;
  const routeNodes=!all&&nodeIds.size>1?nodes.filter(node=>nodeIds.has(node.id)):[];
  const selected=routeNodes.length?routeNodes:nodes;
  const minX=Math.min(...selected.map(node=>node.x)), minY=Math.min(...selected.map(node=>node.y));
  const maxX=Math.max(...selected.map(node=>node.x+180)),maxY=Math.max(...selected.map(node=>node.y+66));
  let width=Math.max(300,maxX-minX+120),height=Math.max(200,maxY-minY+120);
  const svg=$("pathMap"),ratio=svg.clientWidth/Math.max(1,svg.clientHeight)||2;
  if(width/height<ratio)width=height*ratio;else height=width/ratio;
  setMapView({x:(minX+maxX-width)/2,y:(minY+maxY-height)/2,width,height});
}
function zoomPath(factor,point) {
  if(!pathView)return;
  const width=Math.max(100,Math.min(100000,pathView.width*factor)),scale=width/pathView.width;
  const center=point||{x:pathView.x+pathView.width/2,y:pathView.y+pathView.height/2};
  setMapView({x:center.x+(pathView.x-center.x)*scale,y:center.y+(pathView.y-center.y)*scale,width,height:pathView.height*scale});
}
function renderPathGraph({result,evidence,nodes,edges,color,pathIds,nodeIds}) {
  const svg=$("pathMap");svg.replaceChildren();
  const byId=new Map(nodes.map(node=>[node.id,node]));
  const supported=new Set(evidence?.supported_link_ids||[]);
  for(const edge of edges) {
    const from=byId.get(edge.from_device_id),to=byId.get(edge.to_device_id);if(!from||!to)continue;
    const highlighted=pathIds.has(edge.id);
    const line=svgNode("line",{x1:from.x+90,y1:from.y+33,x2:to.x+90,y2:to.y+33,stroke:highlighted?color:"#b9bfba","stroke-width":highlighted?3:1.2,"vector-effect":"non-scaling-stroke",opacity:highlighted?1:.55});
    if(highlighted&&result)line.setAttribute("data-route-link",edge.id);
    const observed=supported.has(edge.id);
    if(highlighted&&result ? !observed : edge.stale||edge.status==="pending"||Number(edge.confidence)<75)line.setAttribute("stroke-dasharray","5 4");
    const title=svgNode("title",{});title.textContent=[
      highlighted&&result ? (observed?"Supported by SNMP counters":"Not confirmed by SNMP counters") : "",
      edge.evidence||"Topology observation"
    ].filter(Boolean).join(" · ");
    line.append(title);svg.append(line);
  }
  for(const node of nodes) {
    const highlighted=!result&&nodeIds.has(node.id),group=svgNode("g",{}),rect=svgNode("rect",{x:node.x,y:node.y,width:180,height:66,rx:4,fill:highlighted?"#e2f0ee":"#f9faee",stroke:highlighted?"#218a94":"#aeb6ac","stroke-width":highlighted?2:1,"vector-effect":"non-scaling-stroke"});
    const title=svgNode("title",{});title.textContent=node.name+" · "+node.ip;group.append(title,rect);
    const name=svgNode("text",{x:node.x+10,y:node.y+24,fill:"#181919","font-size":13,"font-family":"system-ui","font-weight":600});
    name.textContent=node.name.length>22?node.name.slice(0,21)+"…":node.name;
    const ip=svgNode("text",{x:node.x+10,y:node.y+45,fill:"#59645b","font-size":11,"font-family":"monospace"});
    ip.textContent=node.ip||"Unknown IP";group.append(name,ip);svg.append(group);
  }
}
function renderPath() {
  const runId=currentRun?.id||null;
  if(runId!==pathRunId){pathScope=null;pathRunId=runId;}
  const layer=mapLayer(),{result,evidence,graph,nodes,pathIds}=layer;
  const viewKey=result ? JSON.stringify([runId,Boolean(nodes.length),...pathIds]) : pathData;
  if(viewKey!==pathViewKey){pathViewKey=viewKey;pathView=null;pathDrag=null;}
  const renderedGraph=(result ? evidence : graph)||null;
  if(renderedGraph!==pathRenderedGraph){pathRenderedGraph=renderedGraph;renderPathGraph(layer);}
  $("pathResultScope").disabled=!currentRun;
  $("pathResultScope").setAttribute("aria-pressed",String(result));
  $("pathSelectionScope").setAttribute("aria-pressed",String(!result));
  $("pathScopeLabel").textContent=result ? "Recorded test: "+runHosts(currentRun) : "Current selection: topology estimate";
  $("pathTools").hidden=!nodes.length;
  $("pathEmpty").hidden=Boolean(nodes.length);
  $("pathEmpty").textContent=result
    ? (evidence?.status==="collecting"?"Waiting for a topology snapshot":"No topology snapshot saved for this test")
    : "No topology snapshot for the current selection";
  const counts=Number.isInteger(evidence?.ports_sampled)&&Number.isInteger(evidence?.ports_supported)
    ? evidence.ports_supported+" of "+evidence.ports_sampled+" sampled ports supported the route" : "";
  const statusText=result ? [
    evidenceLabels.get(evidence?.status)||"No SNMP evidence recorded", evidence?.reason, counts,
    nodes.length&&!/not a packet trace/i.test(evidence?.reason||"") ? "Port counters are not a packet trace" : ""
  ].filter(Boolean).join(" · ") : graph ? [
    graph.status==="inferred"?"Inferred path":graph.status==="ambiguous"?"Ambiguous topology estimate":"Path unknown",
    graph.reason,...(graph.warnings||[])
  ].filter(Boolean).join(" · ") : pathMessage;
  const status=$("pathEvidence");
  if(status.textContent!==statusText)status.textContent=statusText;
  const selectionNodes=new Map((pathData?.nodes||[]).map(node=>[node.id,node]));
  const target=selectionNodes.get(pathData?.target_node_id);
  $("targetInterface").textContent=target?.mac||"Unknown";
  $("targetAttachment").textContent=pathData?.path_node_ids?.length ? pathData.path_node_ids.map(id=>selectionNodes.get(id)?.name||id).join(" → ") : pathData?.reason||"Unknown";
  if(!pathView)fitPath();
}
const svg=$("pathMap");
svg.addEventListener("wheel",event=>{
  event.preventDefault();if(!pathView)return;
  const rect=svg.getBoundingClientRect();
  zoomPath(event.deltaY>0?1.15:1/1.15,{x:pathView.x+(event.clientX-rect.left)/rect.width*pathView.width,y:pathView.y+(event.clientY-rect.top)/rect.height*pathView.height});
},{passive:false});
svg.addEventListener("pointerdown",event=>{
  if(event.button!==0||!pathView)return;
  pathDrag={id:event.pointerId,x:event.clientX,y:event.clientY,view:{...pathView}};
  svg.setPointerCapture(event.pointerId);
});
svg.addEventListener("pointermove",event=>{
  if(!pathDrag||event.pointerId!==pathDrag.id)return;
  const rect=svg.getBoundingClientRect();
  setMapView({...pathDrag.view,x:pathDrag.view.x-(event.clientX-pathDrag.x)/rect.width*pathDrag.view.width,y:pathDrag.view.y-(event.clientY-pathDrag.y)/rect.height*pathDrag.view.height});
});
svg.addEventListener("pointerup",()=>{pathDrag=null;});
svg.addEventListener("pointercancel",()=>{pathDrag=null;});
$("pathZoomIn").addEventListener("click",()=>zoomPath(1/1.3));
$("pathZoomOut").addEventListener("click",()=>zoomPath(1.3));
$("pathFit").addEventListener("click",()=>fitPath(true));
$("pathResultScope").addEventListener("click",()=>{
  if(currentRun){pathScope="result";renderPath();}
});
$("pathSelectionScope").addEventListener("click",()=>{pathScope="selection";renderPath();});
$("testForm").addEventListener("submit",submitTest);
$("source").addEventListener("change",()=>{
  if(activeTestId||pending||!capabilities) {$("source").value=originId;return;}
  switchOrigin($("source").value);
  showError();requestPathSoon();if(!currentRun)drawChart();
});
$("port").addEventListener("input",()=>{$("port").setCustomValidity("");updateControls();});
$("rate").addEventListener("input",()=>{updateControls();if(!currentRun)drawChart();});
$("duration").addEventListener("input",()=>{$("duration").setCustomValidity("");if(!currentRun)drawChart();});
document.querySelectorAll('input[name="protocol"], input[name="direction"]').forEach(input=>input.addEventListener("change",()=>{
  syncRateLimit();updateControls();
}));
document.querySelectorAll("[data-chart-mode]").forEach(button=>button.addEventListener("click",()=>{
  $("chart").dataset.chart=button.dataset.chartMode;
  document.querySelectorAll("[data-chart-mode]").forEach(item=>item.setAttribute("aria-pressed",String(item===button)));
  $("plotTooltip").hidden=true;
  if(button.dataset.chartMode==="map")fitPath();else resizeChart();
}));
document.querySelectorAll("[data-result-direction]").forEach(button=>button.addEventListener("click",()=>{
  displayDirection=button.dataset.resultDirection;renderResult();
}));
$("downloadResult").addEventListener("click",()=>{
  if(!currentRun||activeStatuses.has(currentRun.status))return;
  const blob=new Blob([JSON.stringify(currentRun,null,2)],{type:"application/json"});
  const url=URL.createObjectURL(blob),link=document.createElement("a");link.href=url;link.download="watch.me-speed-test-"+currentRun.id+".json";link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
});
$("pillGrid").addEventListener("pointermove",event=>{
  const cell=event.target.closest(".pill"),tooltip=$("plotTooltip");
  if(!cell||Number(cell.dataset.sample)<0){tooltip.hidden=true;return;}
  tooltip.hidden=false;tooltip.textContent=displayNumber(Number(cell.dataset.value))+" Mbit/s · "+chartData(currentRun).role+" peak";
  const rect=$("chart").getBoundingClientRect();tooltip.style.left=Math.max(70,Math.min(rect.width-70,event.clientX-rect.left))+"px";tooltip.style.top=(event.clientY-rect.top-10)+"px";
});
$("pillGrid").addEventListener("pointerleave",()=>{$("plotTooltip").hidden=true;});
window.addEventListener("pagehide",()=>{
  pageClosed=true;clearTimeout(pollTimer);clearTimeout(contextTimer);clearTimeout(retryTimer);contextGeneration++;resultGeneration++;operationGeneration++;
  if(activeTestId)fetch("/api/network-tests/"+encodeURIComponent(activeTestId)+"/cancel",{method:"POST",keepalive:true}).catch(()=>{});
});
new ResizeObserver(resizeChart).observe($("plotArea"));
async function initialize() {
  clearTimeout(retryTimer);
  pending=true;updateControls();
  try {
    const config=await api("/api/network-tests/config");
    capabilities=config;hostCatalog=config.targets||[];history=config.runs||[];
    origins.get("local").available=config.available;
    for(const origin of config.origins||[]) {
      if(origin.id==="local"||origin.id==="qlab-b")origins.set(origin.id,origin);
    }
    $("source").replaceChildren(...Array.from(origins.values(),origin=>
      Object.assign(document.createElement("option"),{value:origin.id,textContent:origin.name})));
    $("source").value=originId;
    const active=history.find(run=>activeStatuses.has(run.status));
    renderHistory();
    if(active) {
      activeTestId=active.id;
      currentRun=active;
      restoreActiveRun(active);
    }
    if(history.length) {
      currentRun=await api("/api/network-tests/"+encodeURIComponent((active||history[0]).id));
      if(activeStatuses.has(currentRun.status)) {
        activeTestId=currentRun.id;restoreActiveRun(currentRun);
      } else activeTestId=null;
    }
  }catch(error){
    showError(error.message);
    if(!capabilities&&!pageClosed)retryTimer=setTimeout(initialize,5000);
  }finally{
    pending=false;updateControls();renderResult();schedulePoll();
    if(capabilities&&!pageClosed)refreshPath();
  }
}
updateControls();resizeChart();renderResult();initialize();
