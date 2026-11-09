import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {createRequire} from "node:module";
import {resolve} from "node:path";
import vm from "node:vm";

const html=readFileSync(new URL("../watch_me/previews/network-test.html",import.meta.url),"utf8");
const script=readFileSync(new URL("../watch_me/previews/network-test.js",import.meta.url),"utf8");
const config={available:true,binary_version:"iperf 3.21",targets:[{name:"QLab B",ip:"192.168.0.8"}],runs:[]};
const graph={status:"inferred",reason:"One topology candidate",warnings:["Inferred topology, not a packet trace"],source:{name:"Mac watch.me",ip:"192.168.0.242",interface:"en12"},source_node_id:"mac",target_node_id:"qlab",path_node_ids:["mac","switch","qlab"],path_link_ids:["a","b"],nodes:[{id:"mac",name:"Mac watch.me",ip:"192.168.0.242",x:0,y:0},{id:"switch",name:"Rack201",ip:"192.168.100.201",x:240,y:120},{id:"qlab",name:"QLab B",ip:"192.168.0.8",mac:"02:00:00:00:00:08",x:480,y:0}],links:[{id:"a",from_device_id:"mac",to_device_id:"switch",status:"confirmed",confidence:90},{id:"b",from_device_id:"switch",to_device_id:"qlab",status:"observed",confidence:60}]};
function run(status="queued") {
  return {id:"test-1",status,created_at:"2026-11-09T12:00:00Z",started_at:"2026-11-09T12:00:01Z",request:{target:"192.168.0.8",port:5201,protocol:"TCP",direction:"send",duration:10,rate_mbps:50},source:{ip:"192.168.0.242"},samples:[],summary:{},error:"",directions:{send:{samples:[],summary:{}},receive:{samples:[],summary:{}}}};
}
function harness(options={}) {
  const elements=new Map(),timers=new Map(),requests=[];
  let activeElement=null,nextTimer=0,serverRun=run();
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
  for(const [id,value] of Object.entries({source:"Mac watch.me",target:"192.168.0.8",port:"5201",duration:"10",rate:"50"}))get(id).value=value;
  get("targetOptions").hidden=true;get("chart").dataset.chart="pills";
  const protocol={value:"TCP"},direction={value:"send"};
  const resultButtons=["send","receive"].map(value=>{const button=get(value+"ResultButton");button.dataset.resultDirection=value;return button;});
  const window={parent:null,location:{origin:"http://watch-me.test"},listeners:{},addEventListener(n,fn){(this.listeners[n]??=[]).push(fn);}};
  window.parent=window;
  const context=vm.createContext({
    Intl,Number,Blob,console,window,
    URL:{createObjectURL:()=>"blob:fixture",revokeObjectURL(){}},
    setTimeout:fn=>{const id=++nextTimer;timers.set(id,fn);return id;},clearTimeout:id=>timers.delete(id),
    ResizeObserver:class{observe(){}},
    document:{getElementById:get,createElement:()=>new Element(),createElementNS:()=>new Element(),createTextNode:text=>({textContent:text}),querySelectorAll:selector=>selector==="#historyRows .history-open"?get("historyRows").children.flatMap(row=>row.children[0]?.children||[]).filter(child=>child.className==="history-open"):selector==="[data-result-direction]"?resultButtons:[],querySelector:s=>s.includes("protocol")?protocol:direction,addEventListener(){},body:new Element(),get activeElement(){return activeElement;}},
    fetch:async(path,request={})=>{
      requests.push({path,...request});
      let data,status=200;
      if(options.offline)throw new Error("offline fixture");
      if(path==="/api/network-tests/config")data={...config,...options.config};
      else if(path.startsWith("/api/network-tests/path"))data=graph;
      else if(path==="/api/network-tests"&&request.method==="POST") {
        if(options.startError){data={detail:"server busy"};status=409;}
        else {serverRun=run();serverRun.request=JSON.parse(request.body);data=serverRun;}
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
  return {get,context,requests,direction,protocol,window,timers,read:code=>vm.runInContext(code,context),flush:()=>new Promise(setImmediate),setRun:value=>{serverRun=value;}};
}

test("real page has no fixture result or simulation and fixes the source to this Mac",()=>{
  new vm.Script(script);
  assert.match(html,/id="source"[^>]*readonly/);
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
  assert.match(h.get("targetAttachment").textContent,/Mac watch.me → Rack201 → QLab B/);
  assert.equal(h.get("pathMap").children.filter(e=>e.attributes.stroke==="#218a94").length,2);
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

test("browser verifies real API flow, map copy and narrow view without generating network traffic",{
  skip:!process.env.WATCH_ME_BROWSER_PROOF_DIR,timeout:60000
},async t=>{
  const {chromium}=createRequire(import.meta.url)(process.env.WATCH_ME_PLAYWRIGHT_MODULE||"/Users/francescos-dienstrechner/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright");
  const browser=await chromium.launch({headless:true,executablePath:process.env.WATCH_ME_CHROME_EXECUTABLE||"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"});
  try {
    for(const width of [1280,310]) {
      const page=await browser.newPage({viewport:{width,height:900}});
      const errors=[],writes=[];let record=null;
      page.on("pageerror",error=>errors.push(error.message));
      await page.route("http://watch-me.test/**",async route=>{
        const url=new URL(route.request().url()),method=route.request().method();
        if(url.pathname==="/preview/network-test")return route.fulfill({body:html,contentType:"text/html"});
        if(url.pathname==="/assets/network-test.js")return route.fulfill({body:script,contentType:"text/javascript"});
        if(url.pathname.includes("favicon"))return route.fulfill({status:204});
        if(url.pathname==="/api/network-tests/config")return route.fulfill({json:config});
        if(url.pathname==="/api/network-tests/path")return route.fulfill({json:graph});
        if(url.pathname==="/api/network-tests"&&method==="POST") {
          const request=route.request().postDataJSON();writes.push(request);record=run("running");record.request={...record.request,...request};record.samples=[{start:0,end:1,seconds:1,sent_bps:25000000,received_bps:null}];
          if(request.direction==="both") {
            record.directions.send={samples:record.samples,summary:{received_bps:24000000,received_bytes:3000000,seconds:1}};
            record.directions.receive={samples:[{start:0,end:1,seconds:1,sent_bps:null,received_bps:20000000}],summary:{received_bps:20000000,received_bytes:2500000,seconds:1}};
          }
          return route.fulfill({json:record});
        }
        if(url.pathname.endsWith("/cancel")){record={...record,status:"cancelled"};return route.fulfill({json:record});}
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
      await page.getByRole("radio",{name:"Both",exact:true}).check();
      await page.getByRole("button",{name:"Start test",exact:true}).click();
      await page.getByRole("button",{name:"Receive",exact:true}).click();
      await page.waitForFunction(()=>document.querySelector("#receivedRate").textContent==="20.00");
      assert.equal(writes[1].direction,"both");
      await page.getByRole("button",{name:"Stop test",exact:true}).click();
      await page.waitForFunction(()=>document.querySelector("#resultStatus").textContent==="Stopped");
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      await page.screenshot({path:resolve(process.env.WATCH_ME_BROWSER_PROOF_DIR,"real-speed-test-"+width+".png"),fullPage:true});
      assert.deepEqual(errors,[]);await page.close();
    }
  }finally{await browser.close();}
});
