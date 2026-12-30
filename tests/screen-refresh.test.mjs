import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";
import {runInNewContext} from "node:vm";

function screenFixture() {
  const app=readFileSync("nodehq/static/app.js","utf8");
  const start=app.indexOf("// The live server allows one capture per second.");
  const end=app.indexOf("async function fetchScreen() {");
  assert.ok(start>=0 && end>start);
  let now=0, seq=0;
  const timers=new Map();
  function element() {
    const classes=new Set();
    return {dataset:{},src:"",
      classList:{add:c=>classes.add(c),remove:c=>classes.delete(c),contains:c=>classes.has(c)},
      removeAttribute(){this.src="";},
      getAttribute(){return this.src||null;}};
  }
  const img=element(),card=element();
  card.classList.add("hidden");
  const requests=[];
  let status=200;
  const state={screenEnabled:true,fetchingScreen:false,demo:false,activeTab:"screen"};
  const context={
    state,Date,performance:{now:()=>now},
    qs:id=>id==="screen-snapshot-img"?img:card,
    URL:{createObjectURL:()=> "blob:frame-"+(++seq),revokeObjectURL(){}},
    setTimeout:(fn,ms)=>{const id=++seq;timers.set(id,{fn,at:now+ms});return id;},
    clearTimeout:id=>timers.delete(id),
    apiFetch:async()=>{
      requests.push(now);
      if(status!==200)return {ok:false,status,headers:{get:()=> "application/json"}};
      return {ok:true,status:200,headers:{get:()=> "image/png"},blob:async()=>({})};
    },
  };
  runInNewContext(app.slice(start,end),context);
  const flush=()=>new Promise(resolve=>setImmediate(resolve));
  async function advance(ms) {
    const target=now+ms;
    await flush();
    while(true){
      const next=[...timers.entries()].filter(([,t])=>t.at<=target).sort((a,b)=>a[1].at-b[1].at)[0];
      if(!next)break;
      timers.delete(next[0]);now=next[1].at;next[1].fn();await flush();
    }
    now=target;await flush();
  }
  return {context,img,card,requests,state,advance,setStatus:s=>{status=s;}};
}

test("screenRapidRefreshKeepsFrame",async function screenRapidRefreshKeepsFrame(){
  const f=screenFixture();
  await f.context.refreshScreenFrame();
  const first=f.img.src;
  for(let i=0;i<5;i++){await f.context.refreshScreenFrame();await f.advance(100);}
  assert.equal(f.requests.length,1);
  assert.equal(f.img.src,first);
  await f.advance(1200);
  assert.equal(f.requests.length,2);
  assert.ok(f.requests[1]-f.requests[0]>=1000);
  assert.equal(f.card.classList.contains("hidden"),true);
  assert.equal(f.img.classList.contains("hidden"),false);
});

test("screenRateLimitRetainsFrameAndStopsWhenLeaving",async function screenRateLimitRetainsFrameAndStopsWhenLeaving(){
  const f=screenFixture();
  await f.context.refreshScreenFrame();
  const first=f.img.src;
  await f.advance(1200);
  f.setStatus(429);
  await f.context.refreshScreenFrame();
  assert.equal(f.img.src,first);
  assert.equal(f.img.classList.contains("hidden"),false);
  assert.equal(f.card.classList.contains("hidden"),true);
  f.setStatus(200);
  await f.advance(1200);
  assert.equal(f.requests.length,3);
  assert.notEqual(f.img.src,first);
  await f.context.refreshScreenFrame();
  f.state.activeTab="connections";
  await f.advance(1200);
  assert.equal(f.requests.length,3);
  f.state.activeTab="screen";
  f.setStatus(403);
  await f.context.refreshScreenFrame();
  assert.equal(f.img.src,"");
  assert.equal(f.card.classList.contains("hidden"),false);
});

test("screenSlowFetchDelaysFollowup",async function screenSlowFetchDelaysFollowup(){
  const app=readFileSync("nodehq/static/app.js","utf8");
  const start=app.indexOf("// The live server allows one capture per second.");
  const end=app.indexOf("async function fetchScreen() {");
  assert.ok(start>=0 && end>start);
  let now=0, seq=0, resolveFetch=null;
  const timers=new Map(), requests=[];
  function element(){
    const classes=new Set();
    return {dataset:{},src:"",
      classList:{add:c=>classes.add(c),remove:c=>classes.delete(c),contains:c=>classes.has(c)},
      removeAttribute(){this.src="";},getAttribute(){return this.src||null;}};
  }
  const img=element(),card=element();
  card.classList.add("hidden");
  const state={screenEnabled:true,fetchingScreen:false,demo:false,activeTab:"screen"};
  const context={
    state,Date,performance:{now:()=>now},
    qs:id=>id==="screen-snapshot-img"?img:card,
    URL:{createObjectURL:()=> "blob:frame-"+(++seq),revokeObjectURL(){}},
    setTimeout:(fn,ms)=>{const id=++seq;timers.set(id,{fn,at:now+ms});return id;},
    clearTimeout:id=>timers.delete(id),
    apiFetch:()=>{
      requests.push(now);
      if(requests.length===1)return new Promise(r=>{resolveFetch=r;});
      return Promise.resolve({ok:true,status:200,headers:{get:()=> "image/png"},blob:async()=>({})});
    },
  };
  runInNewContext(app.slice(start,end),context);
  const flush=()=>new Promise(resolve=>setImmediate(resolve));
  const first=context.refreshScreenFrame();
  await flush();
  assert.equal(requests.length,1);
  now=500;
  await context.refreshScreenFrame();
  resolveFetch({ok:true,status:200,headers:{get:()=> "image/png"},blob:async()=>({})});
  await first;
  await flush();
  // 800ms after response completion (t=1300) is still within the 1s server limit; must wait for >=1200ms after response.
  const target1=1300;
  while(true){
    const next=[...timers.entries()].filter(([,t])=>t.at<=target1).sort((a,b)=>a[1].at-b[1].at)[0];
    if(!next)break;
    timers.delete(next[0]);now=next[1].at;next[1].fn();await flush();
  }
  assert.equal(requests.length,1);
  const target2=1700;
  while(true){
    const next=[...timers.entries()].filter(([,t])=>t.at<=target2).sort((a,b)=>a[1].at-b[1].at)[0];
    if(!next)break;
    timers.delete(next[0]);now=next[1].at;next[1].fn();await flush();
  }
  assert.equal(requests.length,2);
  assert.ok(requests[1]-500>=1200);
});
