import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {createRequire} from "node:module";
import {resolve} from "node:path";
import vm from "node:vm";

const html=readFileSync(new URL("../watch_me/previews/network-test.html",import.meta.url),"utf8");
const script=readFileSync(new URL("../watch_me/previews/network-test.js",import.meta.url),"utf8");
const config={available:true,binary_version:"iperf 3.21",targets:[{name:"QLab B",ip:"192.168.0.8"}],runs:[]};
const qnap={name:"QNAP TS-431X2",ip:"192.168.0.241",port:5201};
const qlab={id:"qlab-b",name:"QLab B",ip:"192.168.0.8",available:true,target:qnap};
const remoteConfig={...config,origins:[{id:"local",name:"Mac watch.me",available:true},qlab]};
const graph={status:"inferred",reason:"One topology candidate",warnings:["Inferred topology, not a packet trace"],source:{name:"Mac watch.me",ip:"192.168.0.242",interface:"en12"},source_node_id:"mac",target_node_id:"qlab",path_node_ids:["mac","switch","qlab"],path_link_ids:["a","b"],nodes:[{id:"mac",name:"Mac watch.me",ip:"192.168.0.242",x:0,y:0},{id:"switch",name:"Rack201",ip:"192.168.100.201",x:240,y:120},{id:"qlab",name:"QLab B",ip:"192.168.0.8",mac:"02:00:00:00:00:08",x:480,y:0}],links:[{id:"a",from_device_id:"mac",to_device_id:"switch",status:"confirmed",confidence:90},{id:"b",from_device_id:"switch",to_device_id:"qlab",status:"observed",confidence:60}]};
const remoteGraph={...graph,source:{name:qlab.name,ip:qlab.ip},source_node_id:"qlab",target_node_id:"qnap",
  path_node_ids:["qlab","switch","qnap"],path_link_ids:["b","c"],
  nodes:[...graph.nodes,{id:"qnap",name:qnap.name,ip:qnap.ip,x:480,y:240}],
  links:[...graph.links,{id:"c",from_device_id:"switch",to_device_id:"qnap",status:"confirmed",confidence:90}]};
const pathURL="/api/network-tests/path?target="+qnap.ip+"&origin=qlab-b";
const savedGraph={...graph,nodes:graph.nodes.map(node=>({...node,x:node.x+1000})),links:[
  ...graph.links,{id:"outside",from_device_id:"mac",to_device_id:"qlab",status:"confirmed",confidence:90}
]};
function evidence(status,overrides={}) {
  const coherent=status==="coherent";
  return {status,reason:"Recorded port deltas",graph:savedGraph,link_ids:["a","b"],supported_link_ids:coherent?["a","b"]:["a"],
    ports_sampled:4,ports_supported:coherent?4:2,...overrides};
}
function run(status="queued") {
  return {id:"test-1",status,created_at:"2026-11-09T12:00:00Z",started_at:"2026-11-09T12:00:01Z",request:{target:"192.168.0.8",port:5201,protocol:"TCP",direction:"send",duration:10,rate_mbps:50},source:{ip:"192.168.0.242"},samples:[],summary:{},error:"",directions:{send:{samples:[],summary:{}},receive:{samples:[],summary:{}}}};
}
function forRequest(request,status="queued") {
  const result={...run(status),request};
  if(request.origin==="qlab-b")result.source=remoteGraph.source;
  return result;
}
const remoteRequest={origin:"qlab-b",target:qnap.ip,port:qnap.port,protocol:"TCP",direction:"send",duration:1,rate_mbps:1};
function harness(options={}) {
  const elements=new Map(),timers=new Map(),requests=[];
  let activeElement=null,nextTimer=0,serverRun=options.initialRun||run();
  class Element {
    constructor(id="") {
      this.id=id;this.children=[];this.attributes={};this.dataset={};this.listeners={};this.value="";this.textContent="";this.hidden=false;this.disabled=false;this.style={setProperty(){}};
      const classes=new Set();this.classList={add:n=>classes.add(n),remove:n=>classes.delete(n),contains:n=>classes.has(n),toggle:(n,on)=>on?classes.add(n):classes.delete(n)};
      this.clientWidth=800;this.clientHeight=340;
    }
    setAttribute(n,v){this.attributes[n]=String(v);}
    getAttribute(n){return this.attributes[n]??null;}
    removeAttribute(n){delete this.attributes[n];}
    addEventListener(n,fn){(this.listeners[n]??=[]).push(fn);}
    fire(n,details={}){const e={target:this,preventDefault(){this.defaultPrevented=true;},...details};for(const fn of this.listeners[n]||[])fn(e);return e;}
    append(...items){this.children.push(...items);}
    replaceChildren(...items){this.children=items;}
    replaceWith(node){if(node.id)elements.set(node.id,node);}
    focus(){activeElement=this;this.fire("focus");}
    click(){this.fire("click");}
    contains(node){return node===this||this.children.includes(node);}
    getBoundingClientRect(){return {width:800,height:340,left:0,top:0};}
    setCustomValidity(s){this.validityMessage=s;}
    reportValidity(){return !this.validityMessage;}
    querySelector(){return null;}
    scrollIntoView(){}
    setPointerCapture(){}
  }
  const get=id=>{if(!elements.has(id))elements.set(id,new Element(id));return elements.get(id);};
  for(const match of html.matchAll(/\bid="([^"]+)"/g))get(match[1]);
  for(const [id,value] of Object.entries({source:"local",target:"192.168.0.8",port:"5201",duration:"10",rate:"50"}))get(id).value=value;
  get("targetOptions").hidden=true;get("chart").dataset.chart="pills";
  const protocol={value:"TCP"},direction={value:"send"};
  const radios=Object.entries({protocol:["TCP","UDP"],direction:["send","receive","both"]}).flatMap(([name,values])=>
    values.map(value=>{
      const input=Object.assign(new Element(),{name,value}),group=name==="protocol"?protocol:direction;
      Object.defineProperty(input,"checked",{get:()=>group.value===value,set:checked=>{if(checked)group.value=value;}});
      return input;
    }));
  const resultButtons=["send","receive"].map(value=>{const button=get(value+"ResultButton");button.dataset.resultDirection=value;return button;});
  const window={parent:null,location:{origin:"http://watch-me.test"},listeners:{},addEventListener(n,fn){(this.listeners[n]??=[]).push(fn);}};
  window.parent=window;
  const context=vm.createContext({
    Intl,Number,Blob,console,window,
    URL:{createObjectURL:()=>"blob:fixture",revokeObjectURL(){}},
    setTimeout:fn=>{const id=++nextTimer;timers.set(id,fn);return id;},clearTimeout:id=>timers.delete(id),
    ResizeObserver:class{observe(){}},
    document:{getElementById:get,createElement:()=>new Element(),createElementNS:()=>new Element(),createTextNode:text=>({textContent:text}),querySelectorAll:selector=>selector==="#historyRows .history-open"?get("historyRows").children.flatMap(row=>row.children[0]?.children||[]).filter(child=>child.className==="history-open"):selector==="[data-result-direction]"?resultButtons:selector.startsWith("input[name=")?radios:[],querySelector:s=>s.includes("protocol")?protocol:direction,addEventListener(){},body:new Element(),get activeElement(){return activeElement;}},
    fetch:async(path,request={})=>{
      requests.push({path,...request});
      let data,status=200;
      if(options.offline)throw new Error("offline fixture");
      if(path==="/api/network-tests/config")data={...config,...options.config};
      else if(path.startsWith("/api/network-tests/path"))data=options.pathResponse ? await options.pathResponse(path) : path===pathURL?remoteGraph:graph;
      else if(path==="/api/network-tests"&&request.method==="POST") {
        if(options.startError){data={detail:"server busy"};status=409;}
        else {
          if(options.startResponse)await options.startResponse;
          serverRun=forRequest(JSON.parse(request.body));data=serverRun;
        }
      } else if(path.endsWith("/cancel")){
        if(options.cancelResponse)await options.cancelResponse;
        serverRun={...serverRun,status:"cancelled"};data=serverRun;
      }
      else if(path==="/api/network-tests") {
        if(options.historyError){data={detail:"history unavailable"};status=503;}
        else data={runs:requests.some(r=>r.method==="POST")?[serverRun]:[]};
      }
      else data=serverRun;
      return {ok:status<400,status,json:async()=>data};
    }
  });
  vm.runInContext(script,context);
  return {get,context,requests,direction,protocol,radios,window,timers,
    chooseOrigin:id=>{get("source").value=id;get("source").fire("change");},
    read:code=>vm.runInContext(code,context),flush:()=>new Promise(setImmediate),setRun:value=>{serverRun=value;}};
}

test("real page has no fixture result or simulation and labels the source select",()=>{
  new vm.Script(script);
  assert.match(html,/<label[^>]*for="source">Source<\/label>/);
  assert.match(html,/<select id="source"[^>]*>/);
  assert.match(html,/connect-src 'self'/);
  assert.match(html,/script-src 'self'/);
  assert.match(html,/type="module" src="\/assets\/network-test.js/);
  assert.match(html,/data-chart-mode="map"/);
  assert.doesNotMatch(html+script,/Simulate test|updateSimulation|simulationRecord|const realTest|49\.99|62521344/);
});
test("initialization only reads real capabilities, history and topology",async()=>{
  const h=harness();await h.flush();
  assert.ok(h.requests.some(r=>r.path==="/api/network-tests/config"));
  assert.equal(h.requests.some(r=>r.method==="POST"),false);
  assert.equal(h.get("receivedRate").textContent,"n/a");
  assert.equal(h.get("currentRate").textContent,"n/a");
  assert.equal(h.get("resultStatus").textContent,"Not run");
  assert.equal(h.get("routeSourceMeta").textContent,"192.168.0.242 · en12");
  assert.equal(h.get("historyCount").textContent,"0 tests");
});
test("known destinations and manual IPv4 addresses resolve without guessing names",async()=>{
  const h=harness();await h.flush();
  assert.equal(h.context.resolveHost(" qlab b ").ip,"192.168.0.8");
  assert.equal(h.context.resolveHost("192.168.000.008").name,"QLab B");
  assert.equal(h.context.resolveHost("192.168.1.17").name,"192.168.1.17");
  for(const value of ["","unknown","999.1.1.1","192.168.1","::1","-c bad"])assert.equal(h.context.resolveHost(value),null);
});
test("Start submits exact bounded parameters and Stop calls cancellation, never a synthetic timer",async()=>{
  const h=harness();await h.flush();
  await h.context.submitTest({preventDefault(){}});
  const start=h.requests.find(r=>r.path==="/api/network-tests"&&r.method==="POST");
  assert.deepEqual(JSON.parse(start.body),{target:"192.168.0.8",port:5201,protocol:"TCP",direction:"send",duration:10,rate_mbps:50});
  assert.equal(h.read("activeTestId"),"test-1");
  assert.equal(h.get("receivedRate").textContent,"n/a");
  assert.equal(h.get("target").disabled,true);
  await h.context.submitTest({preventDefault(){}});
  assert.ok(h.requests.some(r=>r.path.endsWith("/test-1/cancel")&&r.method==="POST"));
  assert.equal(h.read("activeTestId"),null);
  assert.equal(h.get("resultStatus").textContent,"Stopped");
  assert.equal(h.get("historyRows").children[0].children[0].children[0].disabled,false);
});
test("missing samples remain unknown and valid measured zero remains zero",async()=>{
  const h=harness();await h.flush();
  await h.context.submitTest({preventDefault(){}});
  const measured=run("running");measured.samples=[{start:0,end:1,seconds:1,sent_bps:0,received_bps:null}];h.setRun(measured);
  await h.context.pollActive();
  assert.equal(h.get("currentRate").textContent,"0.00");
  assert.equal(h.get("receivedRate").textContent,"n/a");
  const done={...measured,status:"succeeded",summary:{received_bps:12300000,received_bytes:1537500,seconds:1,retransmits:0}};
  h.setRun(done);await h.context.pollActive();
  assert.equal(h.get("receivedRate").textContent,"12.30");
  assert.equal(h.get("retransmits").textContent,"0");
  assert.equal(h.read("activeTestId"),null);
});
test("failed starts and unavailable service never become completed tests",async()=>{
  const h=harness({startError:true});await h.flush();await h.context.submitTest({preventDefault(){}});
  assert.equal(h.read("currentRun"),null);assert.equal(h.get("resultStatus").textContent,"Not run");
  assert.equal(h.get("testError").textContent,"server busy");
  const unavailable=harness({config:{available:false,error:"iperf missing"}});await unavailable.flush();
  assert.equal(unavailable.get("runButton").disabled,true);
  assert.equal(unavailable.requests.some(r=>r.method==="POST"),false);
});
test("path graph retains real coordinates and explicitly warns that it is inferred",async()=>{
  const h=harness();await h.flush();
  assert.equal(h.read("pathData.status"),"inferred");
  assert.match(h.get("pathEvidence").textContent,/not a packet trace/);
  assert.match(h.get("pathScopeLabel").textContent,/Current selection/);
  assert.match(h.get("targetAttachment").textContent,/Mac watch.me → Rack201 → QLab B/);
  assert.equal(h.get("pathMap").children.filter(e=>e.attributes.stroke==="#218a94").length,2);
});

test("recorded route verdict controls the color, with unsupported highlighted links dashed",async()=>{
  for(const status of ["coherent","partial","ambiguous"]) {
    const result={...run("succeeded"),route_evidence:evidence(status)};
    const h=harness({config:{runs:[result]},initialRun:result});await h.flush();
    const [supported,unconfirmed,other]=h.get("pathMap").children;
    assert.equal(supported.getAttribute("x1"),"1090");
    assert.equal(supported.getAttribute("stroke"),"var(--path-"+status+")");
    assert.equal(unconfirmed.getAttribute("stroke"),"var(--path-"+status+")");
    assert.equal(other.getAttribute("stroke"),"#b9bfba");
    assert.equal(supported.getAttribute("stroke-dasharray"),null);
    assert.equal(unconfirmed.getAttribute("stroke-dasharray"),status==="coherent"?null:"5 4");
    assert.match(supported.children[0].textContent,/Supported by SNMP/);
    assert.match(h.get("pathEvidence").textContent,new RegExp("SNMP: "+status));
    assert.match(h.get("pathEvidence").textContent,/[24] of 4 sampled ports/);
    assert.equal(h.get("pathResultScope").getAttribute("aria-pressed"),"true");
    assert.equal(h.requests.some(r=>r.method==="POST"),false);
  }
});

test("form edits and late topology responses do not replace the saved graph or verdict",async()=>{
  const result={...run("succeeded"),route_evidence:evidence("partial")};
  const h=harness({config:{...remoteConfig,runs:[result]},initialRun:result});await h.flush();
  h.chooseOrigin("qlab-b");await h.context.refreshPath();
  const map=h.get("pathMap");
  assert.equal(map.children[0].getAttribute("x1"),"1090");
  assert.match(h.get("pathScopeLabel").textContent,/Recorded test: Mac watch.me .*192\.168\.0\.8/);
  assert.match(h.get("pathEvidence").textContent,/SNMP: partial/);
  h.get("pathSelectionScope").click();
  assert.match(h.get("pathScopeLabel").textContent,/Current selection/);
  assert.equal(map.children.filter(edge=>edge.getAttribute("stroke")==="#218a94").length,2);
  assert.equal(map.children.filter(edge=>edge.getAttribute("data-route-link")).length,0);
  h.get("pathResultScope").click();
  assert.equal(map.children[0].getAttribute("stroke"),"var(--path-partial)");
  const previous={...run("succeeded"),id:"other-run",route_evidence:evidence("ambiguous",{graph:remoteGraph,link_ids:["c"]})};
  h.setRun(previous);await h.context.selectRun(previous.id);
  const painted=map.children.filter(edge=>edge.getAttribute("data-route-link"));
  assert.deepEqual(painted.map(edge=>edge.getAttribute("data-route-link")),["c"]);
  assert.equal(painted[0].getAttribute("stroke"),"var(--path-ambiguous)");
  assert.equal(h.get("target").value,qnap.name);
});

test("missing, legacy and unavailable evidence never borrows a measured route",async()=>{
  for(const recorded of [undefined,evidence("collecting"),evidence("unavailable"),evidence("unavailable",{graph:null}),evidence("coherent",{graph:null})]) {
    const result={...run("succeeded"),route_evidence:recorded};
    const h=harness({config:{runs:[result]},initialRun:result});await h.flush();
    h.get("pathResultScope").click();
    assert.equal(h.get("pathMap").children.some(edge=>edge.getAttribute("data-route-link")||edge.getAttribute("stroke")==="#218a94"),false);
    assert.equal(h.get("pathEmpty").hidden,Boolean(recorded?.graph));
    if(!recorded?.graph)assert.equal(h.get("pathMap").children.length,0);
    if(!recorded)assert.match(h.get("pathEvidence").textContent,/No SNMP evidence recorded/);
    if(recorded?.status==="unavailable")assert.match(h.get("pathEvidence").textContent,/SNMP evidence unavailable/);
  }
});

test("live updates replace collecting with the verdict and preserve the user's map scope",async()=>{
  const h=harness();await h.flush();await h.context.submitTest({preventDefault(){}});
  h.setRun({...run("running"),route_evidence:evidence("collecting")});await h.context.pollActive();
  assert.match(h.get("pathEvidence").textContent,/collecting evidence/);
  assert.equal(h.get("pathMap").children.filter(edge=>edge.getAttribute("data-route-link")).length,0);
  h.get("pathSelectionScope").click();
  h.setRun({...run("succeeded"),route_evidence:evidence("coherent")});await h.context.pollActive();
  assert.equal(h.get("pathSelectionScope").getAttribute("aria-pressed"),"true");
  h.get("pathResultScope").click();
  assert.match(h.get("pathEvidence").textContent,/SNMP: coherent/);
  assert.equal(h.get("pathMap").children.filter(edge=>edge.getAttribute("stroke")==="var(--path-coherent)").length,2);
});
test("closing the page requests cancellation of an active real test",async()=>{
  const h=harness();await h.flush();await h.context.submitTest({preventDefault(){}});
  h.window.listeners.pagehide[0]();await h.flush();
  assert.ok(h.requests.some(r=>r.path.endsWith("/cancel")&&r.keepalive===true));
});

test("a failed history refresh cannot hide completion or lose control of the active test",async()=>{
  const h=harness({historyError:true});await h.flush();await h.context.submitTest({preventDefault(){}});
  assert.equal(h.read("activeTestId"),"test-1");
  h.setRun(run("succeeded"));await h.context.pollActive();
  assert.equal(h.read("activeTestId"),null);
  assert.equal(h.get("resultStatus").textContent,"Completed");
  assert.match(h.get("testStatusNote").textContent,/History unavailable/);
});

test("offline initialization remains retryable and never starts traffic",async()=>{
  const options={offline:true},h=harness(options);await h.flush();
  assert.equal(h.get("runButton").disabled,true);
  assert.ok(h.timers.size>0);
  options.offline=false;await h.context.initialize();
  assert.equal(h.get("runButton").disabled,false);
  assert.equal(h.requests.some(r=>r.method==="POST"),false);
});

test("duplicate host names retain the exact selected destination IP",async()=>{
  const h=harness({config:{targets:[{name:"Twin",ip:"192.168.0.7"},{name:"Twin",ip:"192.168.0.8"}]}});
  await h.flush();h.get("target").value="Twin";h.get("target").focus();h.get("targetOptions").children[1].click();
  assert.equal(h.context.resolveHost("Twin").ip,"192.168.0.8");
  await h.context.submitTest({preventDefault(){}});
  assert.equal(JSON.parse(h.requests.find(r=>r.method==="POST").body).target,"192.168.0.8");
  h.get("target").value="Twin";h.get("target").disabled=false;h.get("target").fire("input");
  assert.equal(h.context.resolveHost("Twin"),null);
});

test("late cancellation keeps operation ownership until its response settles",async()=>{
  let finish;
  const h=harness({cancelResponse:new Promise(resolve=>{finish=resolve;})});await h.flush();
  await h.context.submitTest({preventDefault(){}});
  const cancelling=h.context.submitTest({preventDefault(){}});await h.flush();
  h.setRun(run("succeeded"));await h.context.pollActive();
  assert.equal(h.read("pending"),true);
  assert.equal(h.get("runButton").disabled,true);
  await h.context.submitTest({preventDefault(){}});
  assert.equal(h.requests.filter(r=>r.path==="/api/network-tests"&&r.method==="POST").length,1);
  finish();await cancelling;
  assert.equal(h.read("pending"),false);
  await h.context.submitTest({preventDefault(){}});
  assert.equal(h.read("activeTestId"),"test-1");
});

test("bidirectional results expose independent send and receive measurements",async()=>{
  const h=harness();await h.flush();h.direction.value="both";await h.context.submitTest({preventDefault(){}});
  const result=run("succeeded");result.request.direction="both";
  result.directions.send={samples:[{start:0,end:1,sent_bps:10000000,received_bps:null}],summary:{received_bps:9000000,received_bytes:1125000,seconds:1}};
  result.directions.receive={samples:[{start:0,end:1,sent_bps:null,received_bps:20000000}],summary:{received_bps:20000000,received_bytes:2500000,seconds:1}};
  h.setRun(result);await h.context.pollActive();
  assert.equal(h.get("resultDirectionTabs").hidden,false);
  assert.equal(h.get("receivedRate").textContent,"9.00");
  h.get("receiveResultButton").click();
  assert.equal(h.get("receivedRate").textContent,"20.00");
  assert.match(h.get("receivedRateLabel").textContent,/receive direction/);
  assert.match(h.get("historyRows").children[0].children[3].textContent,/Send 9.00 \/ Receive 20.00/);
});

test("QLab B uses its fixed target, low initial limits, and a separate local draft",async()=>{
  const h=harness({config:{...remoteConfig,targets:[{name:"Twin",ip:"192.168.0.7"},{name:"Twin",ip:"192.168.0.8"}]}});await h.flush();
  h.get("target").value="Twin";h.get("target").focus();h.get("targetOptions").children[1].click();
  h.get("port").value="5202";h.get("duration").value="20";h.get("rate").value="75";
  h.protocol.value="UDP";h.direction.value="receive";
  h.chooseOrigin("qlab-b");
  assert.equal(h.get("target").value,qnap.name);
  assert.equal(h.get("target").disabled,true);
  assert.equal(h.get("targetToggle").hidden,true);
  assert.equal(h.get("port").readOnly,true);
  assert.equal(Number(h.get("port").value),5201);
  assert.equal(Number(h.get("duration").value),1);
  assert.equal(Number(h.get("rate").value),1);
  assert.equal(h.get("iperfVersion").textContent,"SSH configured · Unverified");
  await h.context.refreshPath();
  assert.equal(h.requests.at(-1).path,pathURL);
  assert.match(h.get("targetAttachment").textContent,/QLab B → Rack201 → QNAP/);
  assert.equal(h.requests.some(r=>r.method==="POST"),false);
  await h.context.submitTest({preventDefault(){}});
  const start=h.requests.find(r=>r.path==="/api/network-tests"&&r.method==="POST");
  assert.deepEqual(JSON.parse(start.body),remoteRequest);
  assert.equal(h.get("source").disabled,true);
  h.chooseOrigin("local");
  assert.equal(h.get("source").value,"qlab-b");
  await h.context.submitTest({preventDefault(){}});
  h.chooseOrigin("local");
  assert.equal(h.get("source").disabled,false);
  assert.equal(h.get("target").value,"Twin");
  assert.equal(h.context.resolveHost("Twin").ip,"192.168.0.8");
  assert.equal(h.get("targetToggle").hidden,false);
  assert.equal(h.get("port").readOnly,false);
  await h.context.submitTest({preventDefault(){}});
  const local=h.requests.filter(r=>r.path==="/api/network-tests"&&r.method==="POST").at(-1);
  assert.deepEqual(JSON.parse(local.body),{target:"192.168.0.8",port:5202,protocol:"UDP",direction:"receive",duration:20,rate_mbps:75});
});

test("unconfigured QLab B cannot start, while its availability is independent of local iperf",async()=>{
  const error="QLab B SSH access is not configured";
  const h=harness({config:{origins:[remoteConfig.origins[0],{...qlab,available:false,error}]}});await h.flush();
  h.chooseOrigin("qlab-b");
  assert.equal(h.get("runButton").disabled,true);
  assert.equal(h.get("originStatus").textContent,error);
  await h.context.submitTest({preventDefault(){}});
  assert.equal(h.requests.some(r=>r.method==="POST"),false);
  h.chooseOrigin("local");
  assert.equal(h.get("runButton").disabled,false);
  const remoteOnly=harness({config:{available:false,binary_version:null,origins:[{...remoteConfig.origins[0],available:false},qlab]}});await remoteOnly.flush();
  assert.equal(remoteOnly.get("runButton").disabled,true);
  remoteOnly.chooseOrigin("qlab-b");
  assert.equal(remoteOnly.get("runButton").disabled,false);
});

test("origin cannot change while a remote start is pending",async()=>{
  let finish;
  const h=harness({config:remoteConfig,startResponse:new Promise(resolve=>{finish=resolve;})});await h.flush();
  h.chooseOrigin("qlab-b");
  const starting=h.context.submitTest({preventDefault(){}});
  assert.equal(h.get("source").disabled,true);
  h.chooseOrigin("local");
  assert.equal(h.get("source").value,"qlab-b");
  finish();await starting;
  assert.equal(h.get("source").disabled,true);
});

test("reopening an active remote run restores origin and exact settings",async()=>{
  const active=forRequest({...remoteRequest,protocol:"UDP",direction:"both",duration:7,rate_mbps:93},"running");
  const h=harness({config:{...remoteConfig,runs:[active]},initialRun:active});await h.flush();
  assert.equal(h.get("source").value,"qlab-b");
  assert.equal(h.get("source").disabled,true);
  assert.equal(h.get("testSettings").disabled,true);
  assert.equal(h.get("target").value,qnap.name);
  assert.equal(h.protocol.value,"UDP");
  assert.equal(h.direction.value,"both");
  assert.equal(Number(h.get("duration").value),7);
  assert.equal(Number(h.get("rate").value),93);
  assert.equal(Number(h.get("rate").max),100);
  assert.equal(h.get("rateMax").textContent,"100 Mbit/s");
  assert.equal(h.requests.at(-1).path,pathURL);
  assert.equal(h.requests.some(r=>r.method==="POST"),false);
  h.setRun({...active,status:"succeeded"});await h.context.pollActive();
  assert.equal(h.get("source").disabled,false);
  h.get("rate").value="101";
  await h.context.submitTest({preventDefault(){}});
  assert.equal(h.requests.some(r=>r.method==="POST"),false);
});

test("history and selected topology keep their own endpoints and directions",async()=>{
  const previous=forRequest({...remoteRequest,direction:"receive"},"succeeded");
  const h=harness({config:{...remoteConfig,runs:[previous]},initialRun:previous});await h.flush();
  assert.equal(h.get("source").value,"local");
  assert.equal(h.get("target").value,"192.168.0.8");
  const hosts="QLab B (192.168.0.8) ← QNAP TS-431X2 (192.168.0.241:5201)";
  assert.equal(h.get("resultHosts").textContent,hosts);
  assert.equal(h.get("historyRows").children[0].children[0].children[0].textContent,hosts);
  h.chooseOrigin("qlab-b");await h.context.refreshPath();
  const local=run("succeeded");local.id="local-run";h.setRun(local);
  await h.context.selectRun(local.id);
  assert.equal(h.get("resultHosts").textContent,"Mac watch.me (192.168.0.242) → 192.168.0.8:5201");
  assert.equal(h.get("source").value,"qlab-b");
  assert.equal(h.get("routeSourceMeta").textContent,qlab.ip);
  assert.equal(h.get("target").value,qnap.name);
  assert.match(h.get("targetAttachment").textContent,/QLab B → Rack201 → QNAP/);
});

test("remote topology discards delayed local paths and rejects a local-source response",async()=>{
  let resolveLocal;
  const localPath=new Promise(resolve=>{resolveLocal=resolve;});
  const options={config:remoteConfig,pathResponse:path=>path===pathURL?remoteGraph:localPath};
  const h=harness(options);await h.flush();h.chooseOrigin("qlab-b");await h.context.refreshPath();
  resolveLocal(graph);await h.flush();
  assert.equal(h.read("pathData.source.ip"),qlab.ip);
  assert.equal(h.get("routeSourceMeta").textContent,qlab.ip);
  options.pathResponse=()=>graph;await h.context.refreshPath();
  assert.equal(h.get("pathMap").children.length,0);
  assert.equal(h.get("targetAttachment").textContent,"Unknown");
  assert.match(h.get("pathEvidence").textContent,/Topology for QLab B is unavailable/);
});

test("browser verifies both origins, map copy and narrow view using intercepted requests only",{
  skip:!process.env.WATCH_ME_BROWSER_PROOF_DIR&&!process.env.WATCH_ME_BROWSER_TEST,timeout:60000
},async()=>{
  const {chromium}=createRequire(import.meta.url)(process.env.WATCH_ME_PLAYWRIGHT_MODULE||"/Users/francescos-dienstrechner/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright");
  const browser=await chromium.launch({headless:true,args:["--disable-background-networking","--host-resolver-rules=MAP * ~NOTFOUND"],executablePath:process.env.WATCH_ME_CHROME_EXECUTABLE||"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"});
  try {
    for(const width of [1280,310]) {
      const page=await browser.newPage({viewport:{width,height:900},serviceWorkers:"block"});
      const errors=[],writes=[],paths=[];let record=null;
      page.on("pageerror",error=>errors.push(error.message));
      await page.route("**/*",async route=>{
        const url=new URL(route.request().url()),method=route.request().method();
        if(url.origin!=="http://watch-me.test")return route.abort();
        if(url.pathname==="/preview/network-test")return route.fulfill({body:html,contentType:"text/html"});
        if(url.pathname==="/assets/network-test.js")return route.fulfill({body:script,contentType:"text/javascript"});
        if(url.pathname.includes("favicon"))return route.fulfill({status:204});
        if(url.pathname==="/api/network-tests/config")return route.fulfill({json:remoteConfig});
        if(url.pathname==="/api/network-tests/path") {
          const path=url.pathname+url.search;paths.push(path);
          return route.fulfill({json:path===pathURL?remoteGraph:graph});
        }
        if(url.pathname==="/api/network-tests"&&method==="POST") {
          const request=route.request().postDataJSON();writes.push(request);record=forRequest(request,"running");
          record.samples=[request.direction==="receive"
            ? {start:0,end:1,seconds:1,sent_bps:null,received_bps:1042136}
            : {start:0,end:1,seconds:1,sent_bps:25000000,received_bps:null}];
          if(request.direction==="both") {
            record.directions.send={samples:record.samples,summary:{received_bps:24000000,received_bytes:3000000,seconds:1}};
            record.directions.receive={samples:[{start:0,end:1,seconds:1,sent_bps:null,received_bps:20000000}],summary:{received_bps:20000000,received_bytes:2500000,seconds:1}};
          }
          return route.fulfill({json:record});
        }
        if(url.pathname.endsWith("/cancel")){
          record={...record,status:"cancelled"};
          if(writes.length===1)record.route_evidence=evidence("partial");
          return route.fulfill({json:record});
        }
        if(url.pathname==="/api/network-tests")return route.fulfill({json:{runs:record?[record]:[]}});
        if(url.pathname==="/api/network-tests/test-1")return route.fulfill({json:record});
        return route.fulfill({status:404});
      });
      await page.goto("http://watch-me.test/preview/network-test");
      await page.getByRole("button",{name:"Start test",exact:true}).waitFor({state:"visible"});
      await page.waitForFunction(()=>!document.querySelector("#runButton").disabled);
      assert.equal(await page.locator("#receivedRate").textContent(),"n/a");
      assert.equal(writes.length,0);
      await page.getByRole("button",{name:"Start test",exact:true}).click();
      await page.getByRole("button",{name:"Stop test",exact:true}).waitFor();
      assert.equal(writes.length,1);
      assert.equal("origin" in writes[0],false);
      await page.waitForFunction(()=>document.querySelector("#currentRate").textContent==="25.00");
      assert.equal(await page.locator("#receivedRate").textContent(),"n/a");
      await page.getByRole("button",{name:"Map",exact:true}).click();
      await page.waitForFunction(()=>document.querySelector("#pathMap").children.length>=5);
      assert.equal(await page.locator("#pathMap line[stroke='#218a94']").count(),2);
      assert.match(await page.locator("#pathEvidence").textContent(),/not a packet trace/);
      const graphWidth=await page.locator("#pathMap").evaluate(el=>el.getBoundingClientRect().width);
      assert.ok(graphWidth>100);
      await page.getByRole("button",{name:"Stop test",exact:true}).click();
      await page.waitForFunction(()=>document.querySelector("#resultStatus").textContent==="Stopped");
      assert.equal(await page.locator("#historyRows .history-open").isDisabled(),false);
      const recordedLine=page.locator("#pathMap line[data-route-link='a']");
      assert.equal(await recordedLine.evaluate(line=>getComputedStyle(line).stroke),"rgb(153, 112, 0)");
      assert.match(await page.getByRole("img",{name:/Recorded test/}).getAttribute("aria-describedby"),/pathEvidence/);
      assert.match(await page.locator("#pathEvidence").textContent(),/SNMP: partial/);
      if(process.env.WATCH_ME_BROWSER_PROOF_DIR)
        await page.locator(".network-path").screenshot({path:resolve(process.env.WATCH_ME_BROWSER_PROOF_DIR,"snmp-partial-"+width+".png")});
      await page.locator("#target").fill("192.168.1.17");
      await page.waitForFunction(()=>document.querySelector("#routeTargetMeta").textContent.startsWith("192.168.1.17"));
      assert.equal(await recordedLine.getAttribute("x1"),"1090");
      await page.getByRole("button",{name:"Current selection",exact:true}).click();
      assert.equal(await recordedLine.count(),0);
      await page.locator("#historyRows .history-open").click();
      await recordedLine.waitFor({state:"attached"});
      assert.match(await page.locator("#pathEvidence").textContent(),/SNMP: partial/);
      for(const [status,stroke] of [["ambiguous","rgb(179, 49, 57)"],["coherent","rgb(34, 113, 68)"]]) {
        record={...record,route_evidence:evidence(status)};
        await page.locator("#historyRows .history-open").click();
        await page.waitForFunction(status=>document.querySelector("#pathEvidence").textContent.includes("SNMP: "+status),status);
        assert.equal(await recordedLine.evaluate(line=>getComputedStyle(line).stroke),stroke);
        if(process.env.WATCH_ME_BROWSER_PROOF_DIR)
          await page.locator(".network-path").screenshot({path:resolve(process.env.WATCH_ME_BROWSER_PROOF_DIR,"snmp-"+status+"-"+width+".png")});
      }
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      await page.locator("#target").fill("192.168.0.8");
      await page.getByRole("radio",{name:"Both",exact:true}).check();
      await page.getByRole("button",{name:"Start test",exact:true}).click();
      await page.getByRole("button",{name:"Receive",exact:true}).click();
      await page.waitForFunction(()=>document.querySelector("#receivedRate").textContent==="20.00");
      assert.equal(writes[1].direction,"both");
      await page.getByRole("button",{name:"Stop test",exact:true}).click();
      await page.waitForFunction(()=>document.querySelector("#resultStatus").textContent==="Stopped");
      const source=page.getByRole("combobox",{name:"Source",exact:true});
      await page.locator("#target").fill("192.168.1.17");
      await page.locator("#port").fill("5202");
      await source.selectOption("qlab-b");
      assert.equal(await page.locator("#target").inputValue(),qnap.name);
      assert.equal(await page.locator("#target").isDisabled(),true);
      assert.equal(await page.locator("#port").evaluate(input=>input.readOnly),true);
      assert.equal(await page.locator("#duration").inputValue(),"1");
      assert.equal(await page.locator("#rate").inputValue(),"1");
      assert.equal(writes.length,2);
      await page.waitForFunction(()=>document.querySelector("#targetAttachment").textContent.includes("QNAP TS-431X2"));
      assert.ok(paths.includes(pathURL));
      assert.equal(await page.locator("#pathMap line[stroke='#218a94']").count(),2);
      await page.getByRole("radio",{name:"Receive",exact:true}).check();
      await page.getByRole("button",{name:"Start test",exact:true}).click();
      await page.getByRole("button",{name:"Stop test",exact:true}).waitFor();
      assert.deepEqual(writes[2],{...remoteRequest,direction:"receive"});
      assert.equal(await source.isDisabled(),true);
      await page.getByRole("button",{name:"Stop test",exact:true}).click();
      await page.waitForFunction(()=>!document.querySelector("#source").disabled);
      assert.match(await page.locator("#historyRows .history-open").textContent(),/QLab B .* ← QNAP TS-431X2/);
      assert.match(await page.locator("#chartLegend").textContent(),/receiver/);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      if(process.env.WATCH_ME_BROWSER_PROOF_DIR) {
        await page.screenshot({path:resolve(process.env.WATCH_ME_BROWSER_PROOF_DIR,"qlab-speed-test-"+width+".png"),fullPage:true});
      }
      await source.selectOption("local");
      assert.equal(await page.locator("#target").inputValue(),"192.168.1.17");
      assert.equal(await page.locator("#port").inputValue(),"5202");
      assert.match(await page.locator("#resultHosts").textContent(),/QLab B .* ← QNAP TS-431X2/);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      if(process.env.WATCH_ME_BROWSER_PROOF_DIR) {
        await page.screenshot({path:resolve(process.env.WATCH_ME_BROWSER_PROOF_DIR,"real-speed-test-"+width+".png"),fullPage:true});
      }
      assert.deepEqual(errors,[]);await page.close();
    }
  }finally{await browser.close();}
});
