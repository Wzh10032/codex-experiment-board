// Offline UI smoke test and README renderer. No Codex state, local log, SSH or network reads.
// Run with Playwright and Chromium installed. Pass --render to write docs/preview.png.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");

const root = path.resolve(__dirname, "..");
const file = name => fs.readFileSync(path.join(root, "plugins/experiment-board", name), "utf8");
const app = file("panel.html").replace('<script src="./panel.js"></script>', () => "<script>"+file("panel.js")+"</script>");
const stamp = Date.parse("2025-05-06T06:20:00Z") / 1000;
const devices = (alias,loads) => ({
  id: alias, stamp, gpuOK:true, devices:loads.map(([owner,mem,util],index)=>({
    owner, index, used:mem*256, total:25600, util, used_samples:10, util_samples:10,
    last_used:mem ? (mem+2)*256 : 0, last_util:util ? util-4 : 0,
    users: owner==="idle" ? [] : [{name:owner==="own"?"demo_alex":"demo_blair",mine:owner==="own"}]
  }))
});
const servers=[
  devices("atlas", [["own",72,92],["own",56,88],["idle",0,0],["other",36,62],
    ["idle",0,0],["other",81,95],["other",44,61],["idle",0,0]]),
  devices("cedar", [["other",53,73],["idle",0,0],["own",82,96],["idle",0,0]])
];
let seed=91;
function noise(){
  seed=16807*seed%2147483647;
  return seed/2147483647-.5;
}
const curves={};
function experiment(key,title,server,cards,done,total,elapsed,remaining,metric,fn) {
  const points=Array.from({length:done},(_,i)=>[i+1,fn((i+1)/done)]);
  const series={[metric]:points,"train/grad_norm":points.map(([i])=>[i,1+noise()])};
  curves[key]={train:{source:"board_metrics.jsonl",when:stamp,series}};
  return {
    key,title,server,cards,project:key,phase:"训练",start:stamp-elapsed*60, seen:stamp,
    gpuOK:true,pid:101+done,root:"/example/runs/"+key,members:[],linkKey:key,
    progress:{phase:"训练",done,total,when:stamp,finish:stamp+remaining*60},
    trend:{count:2,keys:[metric],points:[points[points.length-1]]}
  };
}
const flowers=experiment("flowers","花卉分类 · 基线训练","atlas",[0,1],768,1000,125,38,"train/loss",
  x=>.23+1.6*Math.exp(-5*x)+noise()*.27);
const maze=experiment("maze","迷宫导航 · 策略优化","cedar",[2],480,800,84,56,"reward/mean",
  x=>.16+.66/(1+Math.exp(-8*(x-.51)))+noise()*.27);
const mock={
  stamp, servers, settings:servers.map(s=>({alias:s.id,outputs:"~/runs"})),
  active:[flowers,maze], services:[], history:[], totalHistory:0, invalid:[]
};
const shell='<!doctype html><meta charset="UTF-8"><style>'+
  '*{box-sizing:border-box}body{margin:0;display:flex;gap:18px;padding:18px;background:#e8edf0;font:12px system-ui}'+
  'section{background:white;border-radius:16px;overflow:hidden;box-shadow:0 1px 5px #0c253114;flex:1}'+
  'div{padding:12px 18px;background:#f6f8fa;color:#52606e;display:flex;justify-content:space-between}'+
  'section+section{background:#1e2023}section+section div{background:#272b30;color:#b9c3ce}'+
  'iframe{display:block;border:none;width:100%;height:930px}b{font-weight:600}</style>'+
  ['Loss','Reward'].map((label,i)=>'<section><div><b>'+label+'</b><span>模拟数据</span></div>'+
    '<iframe id="panel'+i+'" sandbox="allow-scripts"></iframe></section>').join("");

async function test(){
  const browser=await chromium.launch({headless:true,executablePath:process.env.CHROMIUM_PATH,
    args:["--disable-background-networking","--disable-component-update"]});
  try{
    const page=await browser.newPage({viewport:{width:880,height:1040},timezoneId:"Asia/Shanghai",deviceScaleFactor:1});
    page.setDefaultTimeout(5000);
    const errors=[];
    page.on("pageerror",error=>errors.push(error.message));
    await page.route("**/*",route=>{
      const url=route.request().url();
      if(url==="https://test.invalid/")return route.fulfill({contentType:"text/html",body:shell});
      if(url==="https://panel.invalid/")return route.fulfill({contentType:"text/html",body:app});
      return route.abort();
    });
    await page.goto("https://test.invalid/");
    await page.evaluate(({mock,curves})=>{
      window.calls=[];
      document.querySelectorAll("iframe").forEach((frame,i)=>{
        let board={stamp:0, servers:[], settings:[], active:[], history:[], totalHistory:0, services:[],invalid:[]};
        const send=msg=>frame.contentWindow.postMessage({jsonrpc:"2.0",...msg},"*");
        window.addEventListener("message",e=>{
          if(e.source!==frame.contentWindow)return;
          const {id,method,params}=e.data;
          if(method==="ui/initialize")send({id,result:{hostContext:{theme:i?"dark":"light"}}});
          if(method==="ui/notifications/initialized")send({method:"ui/notifications/tool-result",params:{_meta:{board}}});
          if(method!=="tools/call")return;
          const {name,arguments:args}=params;
          window.calls.push(name);
          if(name==="board_configure")board.settings=args.servers;
          if(name==="board_query")board=mock;
          if(name==="board_curves")send({id,result:{_meta:{curves:curves[args.key]}}});
          else send({id,result:{_meta:{board}}});
        });
        frame.src="https://panel.invalid/";
      });
    },{mock,curves});
    const at=(i,s)=>page.frameLocator("#panel"+i).locator(s);
    const count=name=>page.evaluate(n=>window.calls.filter(x=>x===n).length,name);
    for(const i of [0,1]){
      await at(i,"#setup").click();
      await at(i,".host-item input").first().fill("atlas");
      await at(i,"#moreHosts").click();
      await at(i,".host-item").last().locator("input").first().fill("cedar");
      await at(i,"#saveSettings").click();
      await at(i,"#settingsDialog").waitFor({state:"hidden"});
      assert.equal(await count("board_query"),i);
      await at(i,"#refresh").click();
      await at(i,".machine").first().waitFor();
      assert.equal(await at(i,".socket").count(),12);
      assert.match(await at(i,".machine-head").innerText(),/10 次均值/);
      const load=at(i,'[data-gpu="atlas/0"]');
      assert.match(await load.getAttribute("style"),/72\.0000%/);
      assert.match(await load.getAttribute("aria-label"),/末次.*88%/);
      if(i){
        await at(i,'[data-gauge="util"]').click();
        assert.match(await load.getAttribute("style"),/92\.0000%/);
        await at(i,"#sort").selectOption("recent");
      }
      const card=at(i,"details.card").first();
      assert.equal(await card.getAttribute("data-key"),i?"maze":"flowers");
      await card.locator(":scope > summary").click();
      await card.locator(".chart").waitFor();
      assert.equal(await card.locator(".task-info").evaluate(node=>node.open),false);
      await at(i,"#notify").waitFor({state:"hidden"});
    }
    await page.mouse.move(1,1);
    const heights=await Promise.all([0,1].map(i=>at(i,"#list").evaluate(el=>el.getBoundingClientRect().bottom)));
    await page.evaluate(h=>document.querySelectorAll("iframe").forEach(frame=>frame.style.height=h+"px"),
      Math.ceil(Math.max(...heights))+18);
    if(process.argv.includes("--render")){
      const box=await page.locator("body").boundingBox();
      await page.screenshot({path:path.join(root,"docs/preview.png"),clip:box,animations:"disabled"});
    }
    await at(0,'[data-gpu="atlas/3"]').hover();
    const tip=await at(0,".gpu-tip").innerText();
    assert.match(tip,/demo_blair/);
    assert.match(tip,/均值.*36%.*62%/);
    assert.match(tip,/末次.*58%/);
    assert.match(tip,/10 次有效.*间隔 2 秒/);
    const first=at(0,"details.card").first();
    await first.locator(".task-info summary").click();
    await first.locator(".origin").waitFor();
    await first.locator(".smooth").click();
    assert(await first.locator(".origin").isVisible());
    await first.locator(".task-info summary").click();
    assert.equal(await first.locator(".origin").isVisible(),false);
    assert.equal(await count("board_query"),2);
    assert.deepEqual(errors,[]);
    console.log("Passed settings, explicit refresh, variable GPU counts, two charts, hover and details.");
  }finally{await browser.close()}
}
test().catch(err=>{console.error(err);process.exitCode=1});
