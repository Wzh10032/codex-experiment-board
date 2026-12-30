"use strict";
const $ = id => document.getElementById(id);
const tabButtons = Array.from(document.querySelectorAll("[data-tab]"));
const pending = new Map();
const expanded = new Set();
const expandedInfo = new Set();
let data, tab = "active", cardFilter = null, bridgeReady = false, gone = false;
let sequence = 0, fetching = false, writing = false, toastTimer, lastFailure = "";
let sharedChannel, observer, localTimer, localReading=false, localPending=false, localFeedback=false;
let writeEpoch=0;
const NOW = () => Math.floor(Date.now()/1000);
const num = n => Number(n).toLocaleString("en-US");
const esc = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const time = (stamp, date=false) => {
  if (!stamp) return "—";
  const at=new Date(1000*stamp);
  const iso = new Date(at.getTime()-at.getTimezoneOffset()*60000).toISOString();
  return (date ? iso.slice(5,10).replace("-","/")+" " : "") + iso.slice(11,16);
};
function eta(stamp, reference){
  const day = n => Math.floor((n-new Date(n*1000).getTimezoneOffset()*60)/86400);
  const gap = day(stamp)-day(reference);
  return gap === 0 ? time(stamp) : gap === 1 ? "明天 "+time(stamp) : time(stamp,true);
}
function span(seconds){
  const m = Math.max(0,Math.floor(seconds/60)), h = Math.floor(m/60);
  if(h>=48) return Math.floor(h/24)+"天"+h%24+"时";
  if(h) return h+"时"+String(m%60).padStart(2,"0")+"分";
  return m ? m+"分" : "不足1分";
}
function notice(message){
  $("notify").textContent=message;
  $("notify").hidden=false;
  clearTimeout(toastTimer);
  toastTimer=setTimeout(()=>{$("notify").hidden=true},2600);
}
const arrow='<svg class="arrow" viewBox="0 0 16 16" width="14" height="14"><path d="m4 6 4 4 4-4"/></svg>';
// Server times and estimates refer to the last observation, even when the tab stays open.
const unknown = r => !r.manual && r.offline;
const finish = r => r.manual ? (r.duration ? r.start+r.duration : 0) : (!unknown(r) && r.progress?.finish || 0);
const where = r => esc(r.server);
function owner(r){
  if(r.manual) return where(r);
  if(unknown(r)) return where(r)+" · 最后可见 "+time(r.seen,true);
  return where(r)+" · "+(!r.gpuOK ? "GPU 待核实" : r.cards.length ? "GPU "+esc(r.cards.join("、")) : "未占用 GPU");
}
let gpuMetric="memory";
const gpuTips=new Map();
const gpuLabels={own:"我的",other:"他人",shared:"共用",idle:"空闲",unknown:"待核实"};
const percent=value=>value==null?"—":value>0 && value<.1?"<0.1%":Number(value.toFixed(1))+"%";
const gib=mib=>mib==null?"—":Number((mib/1024).toFixed(1))+"";
function gpuReadout(d,memory,util){
  const summary="显存 "+gib(d.used)+" / "+gib(d.total)+" GiB · "+percent(memory)+"　利用率 "+percent(util);
  if(d.used_samples==null || d.util_samples==null)return [summary];
  const counts=d.used_samples===10 && d.util_samples===10?"10 次有效":
    "有效样本 · 显存 "+d.used_samples+"/10 · 利用率 "+d.util_samples+"/10";
  return ["均值　"+summary,
    "末次　显存 "+gib(d.last_used)+" GiB　利用率 "+percent(d.last_util),
    counts+" · 间隔 2 秒"];
}
function machines(){
  gpuTips.clear();
  const rows=data.active.concat(data.services).filter(r=>!r.manual && !unknown(r));
  const used=new Set(rows.flatMap(r=>r.cards.map(c=>r.server+"/"+c)));
  const totals={own:0,other:0,shared:0,idle:0,unknown:0};
  const readings=data.servers.flatMap(h=>h.error?[]:h.devices || []);
  const averaged=readings.length && readings.every(d=>d.used_samples!=null && d.util_samples!=null);
  const subtitle=averaged?(readings.every(d=>d.used_samples===10 && d.util_samples===10)?"10 次均值":"有效样本均值"):"";
  const servers=data.servers.map(h=>{
    const off=!!h.error || !h.stamp;
    const slots=h.devices || [];
    const cards=slots.map(d=>{
      const i=d.index;
      const key=h.id+"/"+i;
      const owner=d.owner || "unknown";
      totals[owner]++;
      const memory=d?.used!=null && d.total>0 && d.used<=d.total ? 100*d.used/d.total : null;
      const util=d?.util ?? null;
      const level=gpuMetric==="memory"?memory:util;
      const filterable=used.has(key) && (owner==="own" || owner==="shared");
      const name=h.id+" · GPU "+i;
      const occupied=["own","other","shared"].includes(owner);
      const users=d?.users || [];
      const status=occupied && !users.length?"用户名待核实":gpuLabels[owner];
      const details=off?["服务器未连接"]:gpuReadout(d,memory,util);
      const note=d?.partial && users.length?"部分进程的用户名待核实":
        owner==="shared"?"填充表示整卡负载":filterable?"点击筛选我的任务":"";
      const accounts=users.map(u=>u.name+(u.mine?"（我）":"")).join("、");
      const label=[name,status,accounts,...details,note].filter(Boolean).join(" · ");
      gpuTips.set(key,{name,status,users,details,note});
      const selected=filterable && cardFilter===key;
      const attrs='class="socket '+owner+(selected?' picked':'')+(level==null?' unmeasured':'')+'" '+
        'style="--level:'+(level??0).toFixed(4)+'%" aria-label="'+esc(label)+'" data-gpu="'+esc(key)+'"';
      const content='<span>'+i+'</span>';
      return filterable?'<button '+attrs+' data-card="'+esc(key)+'" aria-pressed="'+selected+'">'+content+'</button>':
        '<span '+attrs+' tabindex="0" role="img">'+content+'</span>';
    }).join("");
    const count=Math.min(8,Math.max(1,slots.length));
    return '<div class="machine"><span class="row" title="'+esc(h.id)+'"><i class="dot '+(off?'off':'')+'"></i><span>'+esc(h.id)+'</span></span>'+
      '<div class="gpu-slots" style="--count:'+count+'">'+(cards || '<span class="sub">'+(off?"离线":"未检测到 NVIDIA GPU")+'</span>')+'</div></div>';
  });
  const legend=Object.entries(totals).filter(([,count])=>count).map(([key,count])=>{
    const label=totals.shared && key==="own"?"仅我":totals.shared && key==="other"?"仅他人":gpuLabels[key];
    return '<span><i class="swatch '+key+'"></i>'+label+' <b>'+count+'</b></span>';
  }).join("");
  const metric=(key,text)=>'<button data-gauge="'+key+'" aria-pressed="'+(gpuMetric===key)+'">'+text+'</button>';
  $("machines").innerHTML='<div class="machine-head"><span class="row"><b>GPU 占用</b>'+subtitle+'</span><div class="gpu-mode" role="group" aria-label="填充比例">'+
    metric("memory","显存占比")+metric("util","GPU 利用率")+'</div></div>'+servers.join("")+
    '<div class="gpu-legend">'+legend+'</div>'+
    '<div class="gpu-tip" aria-hidden="true" hidden></div>';
  $("machines").hidden=!data.servers.length;
}
function showGPU(e){
  const cell=e.target.closest(".socket");
  const tip=$("machines").querySelector(".gpu-tip");
  if(!tip || !cell)return;
  const {name,status,users,details,note}=gpuTips.get(cell.dataset.gpu);
  const accounts=users.map(u=>'<span class="gpu-account '+(u.mine?"own":"other")+'">'+
    esc(u.name)+(u.mine?"（我）":"")+'</span>').join("");
  tip.innerHTML='<div class="between"><b>'+esc(name)+'</b><div class="gpu-accounts">'+
    (accounts || esc(status))+'</div></div>'+
    details.slice(0,2).map(line=>'<div>'+esc(line)+'</div>').join("")+
    '<small>'+esc([details[2],note].filter(Boolean).join(" · "))+'</small>';
  tip.hidden=false;
}
function hideGPU(){
  const tip=$("machines").querySelector(".gpu-tip");
  if(tip)tip.hidden=true;
}
function progress(p){
  if(!p || !p.total || p.done<0) return "";
  const fraction = Math.min(1, p.done/p.total);
  const pct = (fraction===1 ? 100: Math.min(99.9,100*fraction)).toFixed(1);
  const unit = p.phase.includes("训练") ? " 步":p.phase.includes("评测") ? " 题":"";
  return '<div class="progress"><div class="between calc"><b>'+pct+'%</b><span>'+num(p.done)+' / '+num(p.total)+unit+'</span></div>'+
    '<div class="track" role="progressbar" aria-label="当前阶段" aria-valuemin="0" aria-valuemax="100" aria-valuenow="'+pct+'"><div class="fill" style="width:'+pct+'%"></div></div></div>';
}
function facts(k,v){
  return '<div class="facts"><span>'+esc(k)+'</span><span>'+esc(v)+'</span></div>';
}
function pathField(name,path){
  if(!path)return "";
  return '<label class="paths">'+name+'</label><input type="text" readonly class="path" aria-label="'+name+'" title="点击全选，然后使用 ⌘C 复制" value="'+esc(path)+'">';
}
// All charts use one local experiment snapshot. Scrubbing and filtering never query SSH.
const chartState = new Map();
const labels = new Map(Object.entries({
  loss:"Loss", "train/loss":"训练 Loss", "loss/total":"总 Loss",
  lr:"学习率", learning_rate:"学习率", grad_norm:"梯度范数", gradient_norm:"梯度范数",
  peak_GiB:"峰值显存 · GiB", seconds:"每步耗时 · 秒", rollout_seconds:"采样耗时 · 秒",
  "reward/count":"有效奖励数", "reward/trainer_std":"训练器奖励标准差", "eval/count":"评测样本数",
  "eval/paired_accuracy":"成对准确率", "policy/clip_fraction":"裁剪比例", "train/samples":"样本数",
  reward:"奖励", "reward/mean":"平均奖励", reward_mean:"平均奖励", "reward/std":"奖励标准差",
  "reward/format":"格式奖励", "reward/accuracy":"正确性奖励", "eval/accuracy":"评测准确率",
  "eval/loss":"评测 Loss", entropy:"策略熵", kl:"KL 散度", tokens:"Token 数"
}));
function metricName(key){
  return labels.get(key) || labels.get(key.replace(/^(train|policy)\//,"")) || key;
}
function metricValue(v,digits=4){
  if(!Number.isFinite(v))return "—";
  if(!v)return "0";
  if(Math.abs(v)<0.001 || Math.abs(v)>=1e5)return v.toExponential(digits-1).replace("e+","e");
  return String(Number(v.toPrecision(digits)));
}
function metricSummary(r){
  const t=r.trend;
  if(!t?.keys)return "";
  const summary=t.keys.map((key,i)=>{
    const label=/reward/.test(key)?"Reward":/loss/i.test(key)?"Loss":metricName(key);
    return '<span>'+esc(label)+' <b>'+metricValue(t.points[i][1])+'</b></span>';
  }).join("");
  return '<div class="metric-mini"><svg width="14" height="14" viewBox="0 0 16 16"><path d="M1 12.5h14M2 9l3-5 4 5 5-6"/></svg>'+
    summary+'<span class="metric-count">'+num(t.count)+' 项指标</span></div>';
}
function metricOptions(series,selected){
  const groups=new Map();
  for(const key of Object.keys(series)){
    const group=key.includes("/")?key.slice(0,key.lastIndexOf("/")):"训练指标";
    if(!groups.has(group))groups.set(group,[]);
    groups.get(group).push('<option value="'+esc(key)+'" '+(selected===key?"selected":"")+'>'+esc(metricName(key))+'</option>');
  }
  return Array.from(groups,([key,options])=>'<optgroup label="'+esc(key)+'">'+options.join("")+'</optgroup>').join("");
}
function preferred(series){
  const keys=Object.keys(series);
  const loss=["train/loss","loss","train_loss","loss/total"].find(k=>keys.includes(k)) || keys.find(k=>/loss/i.test(k));
  const reward=["reward/mean","train/reward","reward","reward_mean","rewards/mean"].find(k=>keys.includes(k)) || keys.find(k=>/reward/.test(k));
  const main=[loss,reward].filter(Boolean);
  return main.length?[...new Set(main)]:[keys[0]];
}
function movingMean(points,windowSize){
  let sum=0;
  return points.map(([step,v],i)=>{
    sum+=v;
    if(i>=windowSize)sum-=points[i-windowSize][1];
    return [step,sum/Math.min(i+1,windowSize)];
  });
}
function chartPlot(container,series,key,index,state,domain){
  const [start,end]=domain;
  const all=series[key], raw=all.filter(p=>p[0]>=start);
  const smoothed=state.smooth && all.length>=2;
  const avg=smoothed?movingMean(all,20).slice(all.length-raw.length):[];
  const title=metricName(key);
  const remove=index?'<button class="hide-plot" aria-label="关闭第二张图">×</button>':"";
  const color=/reward/.test(key)?"var(--brand)":index?"var(--gold)":"var(--train)";
  container.style.setProperty("--series",color);
  container.innerHTML='<div class="plot-head"><select aria-label="指标 '+(index+1)+'" title="'+esc(key)+'">'+
    metricOptions(series,key)+'</select><span class="reading"></span>'+remove+'</div>'+
    '<div class="plot-stats"><span class="step"></span><span class="mean"></span></div><div class="canvas"></div>';
  const select=container.querySelector("select");
  select.selectedOptions[0].textContent=title;
  const canvas=container.querySelector(".canvas");
  if(!raw.length){
    canvas.innerHTML='<div class="no-points">此范围内没有记录</div>';
    return null;
  }
  const values=raw.concat(avg).map(p=>p[1]);
  let lo=Math.min(...values), hi=Math.max(...values);
  const pad=(hi-lo)*.065 || Math.abs(hi)*.05 || 1;
  hi+=pad;
  lo-=pad;
  const x=s=>end===start?50:100*(s-start)/(end-start);
  const y=v=>100*(hi-v)/(hi-lo);
  const polyline=(points,css)=>'<polyline class="'+css+'" vector-effect="non-scaling-stroke" points="'+
    points.map(p=>(x(p[0])*5).toFixed(2)+','+y(p[1]).toFixed(2)).join(" ")+'"/>';
  const ticks=[hi,(lo+hi)/2,lo];
  const digits=[3,4,5].find(n=>new Set(ticks.map(t=>metricValue(t,n))).size===3) || 5;
  const grid=ticks.map((v,i)=>'<div class="hline" style="top:'+i*50+'%"><span>'+metricValue(v,digits)+'</span></div>').join("");
  const single=raw.length===1;
  const axis=start===end?'<span>Step '+num(start)+'</span>':'<span>'+num(start)+'</span><span>Step</span><span>'+num(end)+'</span>';
  canvas.innerHTML='<div class="plot" tabindex="0" role="slider" aria-label="'+esc(title)+'，左右键查看记录" aria-valuemin="'+
    raw[0][0]+'" aria-valuemax="'+raw[raw.length-1][0]+'">'+grid+
    '<svg viewBox="0 0 500 100" preserveAspectRatio="none" aria-hidden="true">'+
    polyline(raw,smoothed?"faint":"line")+(smoothed?polyline(avg,"line"):"")+'</svg>'+
    '<div class="cross"></div><i class="point"></i><div class="axis">'+axis+'</div></div>';
  const plot=canvas.querySelector(".plot");
  const marker=plot.querySelector(".point"), line=plot.querySelector(".cross");
  const reading=container.querySelector(".reading"), label=container.querySelector(".step");
  const mean=container.querySelector(".mean");
  let position=raw.length-1;
  function show(step){
    let i=raw.length-1;
    if(step!=null){
      // Use the closest actual observation for sparse metrics. Its label shows its own step.
      let a=0,b=i;
      while(a<b){const m=(a+b)>>1;if(raw[m][0]<step)a=m+1;else b=m}
      i=a>0 && Math.abs(raw[a-1][0]-step)<Math.abs(raw[a][0]-step)?a-1:a;
    }
    position=i;
    const [s,v]=raw[i];
    label.textContent=(step==null?"最新 · ":"")+"Step "+num(s)+(single?" · 仅 1 点":"");
    mean.textContent=smoothed?"均值 "+metricValue(avg[i][1]):"";
    reading.textContent=metricValue(v,5);
    reading.title=String(v);
    marker.style.left=line.style.left=x(s)+"%";
    marker.style.top=y(v)+"%";
    line.hidden=step==null;
    plot.setAttribute("aria-valuenow",s);
    plot.setAttribute("aria-valuetext","Step "+s+"，"+String(v));
  }
  show(null);
  return {plot,show,raw,position:()=>position};
}
function drawCharts(box,curves,state){
  const names=Object.keys(curves).sort((a,b)=>curves[b].when-curves[a].when);
  if(!names.includes(state.name))state.name=names[0];
  const stage=curves[state.name], series=stage.series, keys=Object.keys(series);
  if(!state.keys?.length || state.keys.some(k=>!keys.includes(k)))state.keys=preferred(series);
  const tracks=state.keys.map(k=>series[k]);
  const first=Math.min(...tracks.map(ps=>ps[0][0])), last=Math.max(...tracks.map(ps=>ps[ps.length-1][0]));
  const start=state.recent?Math.max(first,last-99):first;
  const single=first===last;
  const options=names.map(n=>'<option '+(state.name===n?"selected":"")+'>'+esc(n)+'</option>').join("");
  const stageMenu=names.length>1?'<select aria-label="训练阶段" class="stage">'+options+'</select>':
      state.name!=="train"?'<b class="stage">'+esc(state.name)+'</b>':"";
  const add=keys.length>1 && tracks.length===1?'<button class="add-plot">＋ 对照</button>':"";
  const smooth=single?"":'<button class="smooth" aria-pressed="'+state.smooth+'" title="显示最近 20 个记录点的移动平均，不足 20 点时取已有记录">20 点均线</button>';
  const recent=last-first<100?"":'<button class="recent" aria-pressed="'+state.recent+'">近 100 步</button>';
  const source=stage.source==="board_metrics.jsonl"?"训练上报":stage.source;
  box.innerHTML='<div class="chart-tools"><strong>训练曲线</strong>'+stageMenu+'<span></span>'+add+recent+smooth+'</div>'+
    tracks.map(()=>'<div class="chart"></div>').join("");
  // Redraw the source and notes without replacing the disclosure or its open state.
  const info=box.parentElement.querySelector(".chart-info");
  info.innerHTML='<div class="chart-base"><span title="'+esc(stage.source)+'">'+esc(source)+'</span><span>'+time(stage.when,true)+
    (stage.limited?" · 部分记录":"")+'</span></div>';
  const redraw=()=>drawCharts(box,curves,state);
  const plots=[];
  box.querySelectorAll(".chart").forEach((node,i)=>{
    const chart=chartPlot(node,series,state.keys[i],i,state,[start,last]);
    if(chart)plots.push(chart);
    node.querySelector("select").onchange=e=>{
      const prior=state.keys.indexOf(e.target.value);
      if(prior>=0)state.keys[prior]=state.keys[i];
      state.keys[i]=e.target.value;
      redraw();
    };
  });
  const update=s=>plots.forEach(chart=>chart.show(s));
  for(const chart of plots){
    const {plot,raw}=chart;
    const move=e=>{
      const rect=plot.getBoundingClientRect();
      const ratio=Math.max(0,Math.min(1,(e.clientX-rect.left)/rect.width));
      update(start+(last-start)*ratio);
    };
    plot.onpointerdown=plot.onpointermove=move;
    plot.onpointerleave=e=>{if(e.pointerType!=="touch")update(null)};
    plot.onblur=()=>update(null);
    plot.onkeydown=e=>{
      const i=chart.position();
      const next={ArrowLeft:i-1,ArrowRight:i+1,Home:0,End:raw.length-1}[e.key];
      if(next==null)return;
      e.preventDefault();
      update(raw[Math.max(0,Math.min(next,raw.length-1))][0]);
    };
  }
  const on=(selector,event,fn)=>{
    const control=box.querySelector(selector);
    if(control)control.addEventListener(event,e=>{fn(e);redraw()});
  };
  on("select.stage","change",e=>{state.name=e.target.value;state.keys=null});
  on(".smooth","click",()=>{state.smooth=!state.smooth});
  on(".recent","click",()=>{state.recent=!state.recent});
  on(".hide-plot","click",()=>state.keys.pop());
  on(".add-plot","click",()=>{
    const key=["reward/mean","reward","train/grad_norm","grad_norm",...keys].find(k=>keys.includes(k)&&!state.keys.includes(k));
    state.keys.push(key);
  });
}
async function openCharts(d,r){
  const box=d.querySelector(".charts");
  if(!box || box.dataset.ready)return;
  if(!r.trend?.keys){
    box.textContent=r.trend?"尚未读到可绘制的训练指标。可在底部查看如何接入训练指标。":
      "这份快照尚无训练曲线。点击上方「立即查询」读取已记录的指标。";
    return;
  }
  box.dataset.ready="loading";
  box.textContent="正在读取本机曲线…";
  try{
    const reply=await rpc("tools/call",{name:"board_curves",arguments:{key:r.key}});
    if(!box.isConnected || gone)return;
    const curves=reply?._meta?.curves;
    if(!curves || !Object.keys(curves).length)throw new Error(reply?.content?.[0]?.text || "本机暂无训练指标。");
    if(!chartState.has(r.key))chartState.set(r.key,{smooth:true,recent:false});
    drawCharts(box,curves,chartState.get(r.key));
    box.dataset.ready="yes";
  }catch(e){
    delete box.dataset.ready;
    box.textContent=e.message || "曲线读取失败，请折叠后重新展开。";
  }
}
function body(r){
  const show=!r.manual && !r.service && (r.trend?.keys || (!r.waiting && (r.phase?.includes("训练") || r.progress?.phase?.includes("训练"))));
  const charts=show?'<section class="charts" aria-label="训练曲线"></section>':"";
  let html="";
  if(r.linkKey){
    html+='<div class="origin"><span>发起对话</span>'+
      (r.origin?'<button data-open-origin title="打开「'+esc(r.origin.title)+'」"><span>'+esc(r.origin.title)+'</span> ↗</button>':'')+
      '<button data-edit-origin>'+(r.origin?'更改':'关联对话')+'</button></div>';
  }
  html+=facts("开始时间", time(r.start,true));
  if(tab==="history"){
    if(r.end && r.status!=="退出待核实")html+=facts("结束时间",time(r.end,true));
    if(r.pid)html+=facts("主进程",r.pid);
    if(r.rc!=null)html+=facts("退出码",r.rc);
    html+=facts("记录依据",r.proof);
    if(!r.manual)html+=pathField("输出目录",r.root);
  } else if(!r.manual){
    const p=r.progress;
    html+=facts("最近核验",time(r.seen,true));
    if(p?.since)html+=facts("阶段用时",span(r.seen-p.since));
    if(p?.when)html+=facts("进度更新",time(p.when,true));
    if(p?.source)html+=facts("进度来源",p.source);
    if(p?.basis && !unknown(r))html+=facts("估算依据",p.basis);
    if(r.pid)html+=facts("主进程 PID",r.pid);
    for(const m of r.members){
      const gpu=m.gpus.map(g=>"GPU "+esc(g.index)+(g.mib==null?"":" · "+(g.mib/1024).toFixed(1)+" GiB")).join(" / ");
      html+='<div class="member"><div><b>'+esc(m.script)+'</b><br><span class="sub">'+gpu+'</span></div><span class="pid">PID '+esc(m.pid)+'</span></div>';
    }
    html+=pathField("输出目录",r.root);
    const logs = new Set(r.members.map(m=>m.log).filter(Boolean));
    for(const log of logs) html+=pathField("日志",log);
  } else if(r.duration) html+=facts("预计总用时",span(r.duration));
  if(r.note)html+=facts("备注",r.note);
  if(tab==="active" && r.manual && r.start<=NOW()){
    html+='<div class="end-actions"><button class="bad" data-mark="issue">标记异常</button><button class="good" data-mark="done">标记完成</button></div>';
  }
  if(!show || !r.trend?.keys)return charts+html;
  return charts+'<details class="task-info"'+(expandedInfo.has(r.key)?" open":"")+'>'+
    '<summary>任务详情'+arrow+'</summary><div class="chart-info"></div>'+html+'</details>';
}
function item(r){
  const isHistory=tab==="history", last=!isHistory&&unknown(r);
  let tag, meta, text="", style="", pct="";
  if(isHistory){
    tag = r.rc ? "退出码 "+r.rc : r.status;
    const unconfirmed=r.status==="退出待核实";
    style=r.rc || r.status==="异常" ? "issue" : unconfirmed ? "watch":"";
    meta=where(r)+" · "+(unconfirmed ? "最后可见 "+time(r.last_seen,true) : r.end ? time(r.end,true) : "待归档");
    if(r.start && r.end && !unconfirmed) meta+=" · 用时 "+span(r.end-r.start);
    if(r.proof?.includes("对比已完成"))text='<div class="reason">对比结果已生成，主流程非零退出</div>';
  } else {
    tag=last?"待核实":r.service?"服务":r.manual?"手动":r.waiting?"等卡":r.phase;
    style=last || r.waiting || r.progress?.note?.includes("未变")?"watch":r.manual?"manual":r.phase?.includes("训练")?"train":"";
    meta=owner(r);
    const end=finish(r), now=r.manual?NOW():r.seen;
    const elapsed=r.start>now?"计划 "+time(r.start,true):"已用 "+span(now-r.start);
    let right="";
    if(last) right="估时已暂停";
    else if(r.service)right=r.pid?"PID "+esc(r.pid):"运行中";
    else if(r.waiting)right="等待空闲卡";
    else if(end>now)right='<b>约剩 '+span(end-now)+'</b> · '+eta(end,now);
    else if(end && r.manual)right="已过预计时间";
    else if(end)right="等待新进度";
    else right=esc(r.progress?.note || (r.manual?"未设时长":"暂无估时"));
    pct=progress(r.progress);
    text='<div class="foot'+(!pct?' gap':'')+'"><span>'+elapsed+'</span><span>'+right+'</span></div>';
  }
  const key=tab+":"+r.key;
  const tip=r.linkKey?' title="单击展开或收起 · 双击'+(r.origin?'打开「'+esc(r.origin.title)+'」':'关联发起对话')+'"':'';
  const icon=tip && r.origin?'<svg aria-hidden="true" class="has-origin" width="12" height="12" viewBox="0 0 16 16"><path d="M3 13 13 3M4.5 3H13v8.5"/></svg>':'';
  return '<details class="card '+style+'" data-key="'+esc(r.key)+'" data-link-key="'+esc(r.linkKey)+'" '+(expanded.has(key)?"open":"")+'>'+
    '<summary'+tip+'><div class="row"><div class="name">'+esc(r.title)+icon+'</div><span class="pill">'+esc(tag)+'</span>'+arrow+'</div>'+
    '<div class="meta">'+meta+'</div>'+pct+text+metricSummary(r)+'</summary><div class="details">'+body(r)+'</div></details>';
}
function updateHeader(){
  const stamp=data?.stamp?time(data.stamp,true):"暂无快照";
  $("sync").textContent=fetching?"GPU 采样 10 次 · 间隔 2 秒":data?.stamp?"上次查询 "+stamp:"尚未成功查询";
  $("queryLabel").textContent=fetching?"查询中…":"立即查询";
  $("refresh").setAttribute("aria-busy",String(fetching));
  const configured=!!data?.settings?.length;
  $("refresh").disabled=fetching || writing || !configured;
  $("settings").disabled=$("add").disabled=$("shared").disabled=fetching || writing || !data;
  $("welcome").hidden=!data || configured;
}
function render(){
  if(!data)return;
  updateHeader();
  const errors=[];
  if(lastFailure) errors.push(lastFailure);
  for(const h of data.servers){
    if(h.error)errors.push("服务器 "+h.id+" "+h.error+(h.stamp?"，最后核验 "+time(h.stamp,true):"，暂无快照"));
    else if(!h.gpuOK)errors.push("服务器 "+h.id+(h.devices?.length?" GPU 进程归属信息不完整":" GPU 信息暂不可用"));
  }
  if(data.invalid.length) errors.push("补充文件第 "+data.invalid.join("、")+" 行格式异常。");
  $("banner").textContent=errors.join("\n");
  $("banner").hidden=!errors.length;
  machines();
  for(const btn of tabButtons){
    const type=btn.dataset.tab;
    btn.setAttribute("aria-pressed",String(type===tab));
    if(type==="active")btn.firstChild.textContent=data.active.some(unknown)?"当前任务 ":"进行中 ";
    btn.querySelector(".count").textContent=type==="history"?data.totalHistory:data[type].length;
  }
  let rows=data[tab].slice();
  const mode=$("sort").value;
  if(tab==="active") rows.sort((a,b)=>{
    if(mode==="long")return a.start-b.start;
    if(mode==="recent")return b.start-a.start;
    return (finish(a)||Infinity)-(finish(b)||Infinity) || a.start-b.start;
  });
  $("sort").hidden=tab!=="active";
  $("search").hidden=rows.length<=5 && tab!=="history" && !$("search").value;
  if(cardFilter && !$("machines").querySelector(".picked"))cardFilter=null;
  $("clear").hidden=!cardFilter;
  if(cardFilter) rows=rows.filter(r=>!unknown(r) && r.cards?.some(i=>r.server+"/"+i===cardFilter));
  const q=$("search").value.trim().toLowerCase();
  if(q)rows=rows.filter(r=>[r.title,r.project,r.note,r.phase,r.server,r.status,r.pid,...(r.members||[]).map(m=>m.pid)].join(" ").toLowerCase().includes(q));
  const verified=data.active.filter(r=>!r.manual && !r.waiting && !unknown(r)).length;
  const wait=data.active.filter(r=>r.waiting&&!unknown(r)).length;
  const uncertain=data.active.filter(unknown).length;
  const counts=[verified?"运行 "+verified:"",wait?"等卡 "+wait:"",uncertain?"待核实 "+uncertain:""].filter(Boolean).join(" · ");
  $("caption").textContent=cardFilter?"服务器 "+cardFilter.split("/")[0]+" · GPU "+cardFilter.split("/")[1]:tab==="history"?"最近结束 · 本机时间":tab==="services"?"不计入实验数":counts?"快照 · "+counts:"任务列表";
  const placeholder=q || cardFilter?"没有匹配的任务":tab==="services"?"暂无常驻服务":tab==="history"?"还没有结束的任务":
    !data.settings?.length?"暂无任务":!data.stamp?"暂无快照，请点击「立即查询」":data.servers.some(h=>h.error)?"部分状态待核实":"上次查询未发现进行中的实验";
  // Sorting or syncing may replace the list before a native toggle event fires.
  for(const info of $("list").querySelectorAll(".task-info")){
    const card=info.closest(".card");
    if(card.open && info.open)expandedInfo.add(card.dataset.key);
    else expandedInfo.delete(card.dataset.key);
  }
  $("list").innerHTML=rows.length?rows.map(item).join(""):'<div class="empty">'+placeholder+'</div>';
  $("list").querySelectorAll("details.card").forEach((d,i)=>{
    const key=tab+":"+d.dataset.key;
    const toggle=()=>{
      if(!d.isConnected)return;
      if(d.open){expanded.add(key);openCharts(d,rows[i])}
      else{
        expanded.delete(key);
        const info=d.querySelector(".task-info");
        if(info)info.open=false;
      }
    };
    d.ontoggle=toggle;
    if(d.open)toggle();
  });
  $("hint").textContent=tab==="history"?(data.totalHistory>500?"仅显示最近 500 项":"仅依据退出回执和手动标记归档，未确认的退出单独注明。"):
    tab==="services"?"常驻服务的已用时间截至上次查询。":"时长与进度截至上次查询，预计剩余时间仅指当前阶段。";
  if(rows.some(r=>r.linkKey))$("hint").textContent+=" 双击任务卡片可回到发起对话。";

}

function post(payload){window.parent.postMessage({jsonrpc:"2.0",...payload},"*")}
function rpc(method,params={}){
  return new Promise((resolve,reject)=>{
    const id=++sequence;
    const timer=setTimeout(()=>{
      pending.delete(id);
      reject(new Error("未收到插件响应，请重新打开看板查看快照。"));
    },params.name==="board_query"?110000:15000);
    pending.set(id,{resolve,reject,timer});
    post({method,params,id});
  });
}
function theme(ctx={}){
  if(ctx.theme)document.documentElement.dataset.theme=ctx.theme;
}
function apply(result){
  if(result?.isError)throw new Error(result.content?.[0]?.text || "操作未完成");
  const snapshot=result?._meta?.board ?? result?.structuredContent?.board;
  if(!snapshot || !Array.isArray(snapshot.active))return false;
  // An edit or a failed query may have the same server timestamp as the prior snapshot.
  if(data && !lastFailure && JSON.stringify(data)===JSON.stringify(snapshot))return true;
  data=snapshot;
  lastFailure="";
  render();
  return true;
}
function failure(e){
  lastFailure=e.message || "同步失败，请重试。";
  if(data){render();return}
  $("banner").textContent=lastFailure;
  $("banner").hidden=false;
  $("sync").textContent="连接未完成";
  $("caption").textContent=bridgeReady?"暂无快照":"请在插件面板中打开";
}
async function commit(name,args={}){
  ++writeEpoch;
  const result=await rpc("tools/call",{name,arguments:args});
  if(!apply(result))throw new Error("未收到本机快照，请重新打开看板。");
  // Only a change signal crosses contexts. Each view reads the trusted local files for itself.
  if(!gone && sharedChannel)sharedChannel.postMessage("changed");
}
function scheduleLocalRead(feedback=false){
  if(!bridgeReady || gone)return;
  localPending=true;
  localFeedback ||= feedback===true;
  if(localTimer || localReading || fetching || writing || document.hidden)return;
  localTimer=setTimeout(readShared,60);
}
async function readShared(){
  localTimer=null;
  if(gone || fetching || writing || document.hidden)return;
  const epoch=writeEpoch, feedback=localFeedback;
  localPending=localFeedback=false;
  localReading=true;
  try{
    const result=await rpc("tools/call",{name:"board_snapshot",arguments:{}});
    if(gone || epoch!==writeEpoch)return;
    if(!apply(result))throw new Error("未能读取本机共享快照。");
    if(feedback)notice("已读取本机共享快照");
  }catch(e){
    if(!gone && epoch===writeEpoch)failure(e);
  }finally{
    localReading=false;
    if(localPending)scheduleLocalRead();
  }
}
function connectSharedViews(){
  // Sandboxed panels may not share an origin. Re-read on activation even without a channel.
  try{
    sharedChannel=new BroadcastChannel("codex-experiment-board-v1");
    sharedChannel.onmessage=e=>{if(e.data==="changed")scheduleLocalRead()};
  }catch{ /* isolated origin */ }
  const onVisible=()=>{if(!document.hidden)scheduleLocalRead()};
  document.addEventListener("visibilitychange",onVisible);
  window.addEventListener("pageshow",onVisible);
  window.addEventListener("focus",onVisible);
  if(typeof IntersectionObserver==="function"){
    observer=new IntersectionObserver(entries=>{
      if(entries.some(e=>e.isIntersecting))onVisible();
    });
    observer.observe(document.documentElement);
  }
  scheduleLocalRead();
}
function finishAction(){
  updateHeader();
  if(localPending)scheduleLocalRead();
}
// Only the explicit query button may contact the servers.
async function queryOnce(){
  if(!bridgeReady || fetching || writing || gone)return;
  fetching=true;
  updateHeader();
  try{
    await commit("board_query");
    const online=data.servers.filter(h=>!h.error).length;
    notice(online?"已更新 "+online+" / "+data.servers.length+" 台服务器":"查询失败，未更新快照");
  }catch(e){failure(e)}
  finally{fetching=false;finishAction()}
}
window.addEventListener("message",e=>{
  if(e.source!==window.parent || !e.data || e.data.jsonrpc!=="2.0")return;
  const m=e.data, r=pending.get(m.id);
  if(!m.method && r){
    clearTimeout(r.timer);
    pending.delete(m.id);
    if(m.error)r.reject(new Error("宿主未完成操作，请检查插件权限。"));
    else r.resolve(m.result);
    return;
  }
  if(m.method==="ui/notifications/tool-result"){
    // The host can replay a saved turn result. Use it only until the first local read.
    if(!data && !writeEpoch)try{apply(m.params)}catch(e){failure(e)}
  }else if(m.method==="ui/notifications/host-context-changed")theme(m.params);
  else if(m.method==="ui/resource-teardown" || m.method==="ping"){
    if(m.method==="ui/resource-teardown"){
      gone=true;
      clearTimeout(localTimer);
      observer?.disconnect();
      sharedChannel?.close();
    }
    if(m.id!==undefined)post({id:m.id,result:{}});
  }
});
async function connect(){
  if(window.parent===window)return failure(new Error("请从 Codex 对话的插件入口打开实验看板。"));
  try{
    const reply=await rpc("ui/initialize",{protocolVersion:"2026-01-26",
      appInfo:{name:"experiment-board",version:"1.1.0"},appCapabilities:{availableDisplayModes:["inline","fullscreen"]}});
    theme(reply.hostContext);
    bridgeReady=true;
    $("settings").hidden=$("refresh").hidden=$("add").hidden=$("shared").hidden=false;
    post({method:"ui/notifications/initialized",params:{}});
    connectSharedViews();
  }catch(e){failure(e)}
}
function choose(type){
  tab=type;
  cardFilter=null;
  $("search").value="";
  render();
}
for(const btn of tabButtons)btn.onclick=()=>choose(btn.dataset.tab);
$("machines").addEventListener("focusin",showGPU);
$("machines").addEventListener("focusout",hideGPU);
$("machines").onpointerover=showGPU;
$("machines").onpointerout=hideGPU;
$("machines").onkeydown=e=>{if(e.key==="Escape")hideGPU()};
$("machines").onclick=e=>{
  const choice=e.target.closest("[data-gauge]");
  if(choice){
    gpuMetric=choice.dataset.gauge;
    machines();
    $("machines").querySelector('[aria-pressed="true"][data-gauge]').focus({preventScroll:true});
    return;
  }
  const button=e.target.closest("[data-card]");
  if(!button){showGPU(e);return}
  const key=button.dataset.card;
  cardFilter=key===cardFilter?null:key;
  tab=data.active.some(r=>!unknown(r) && r.cards?.some(i=>r.server+"/"+i===key))?"active":"services";
  $("search").value="";
  render();
};
$("clear").onclick=()=>{cardFilter=null;render()};
$("search").oninput=render;
$("sort").onchange=render;
function addHost(host={}){
  const row=document.createElement("div");
  row.className="host-item";
  row.innerHTML='<label>SSH 别名<input required maxlength="63" autocomplete="off" placeholder="gpu-a"></label>'+
    '<label>远程输出目录<input required maxlength="300" autocomplete="off" placeholder="~/outputs"></label>'+
    '<button aria-label="移除服务器" title="移除服务器">×</button>';
  const [alias,outputs]=row.querySelectorAll("input");
  alias.value=host.alias || "";
  outputs.value=host.outputs || "~/outputs";
  row.querySelector("button").onclick=()=>{
    row.remove();
    $("moreHosts").disabled=false;
  };
  $("hosts").append(row);
  $("moreHosts").disabled=$("hosts").childElementCount>=8;
  return alias;
}
$("moreHosts").onclick=()=>addHost().focus();
$("setup").onclick=$("settings").onclick=()=>{
  if(!data || writing || fetching)return;
  $("settingsError").textContent="";
  $("hosts").replaceChildren();
  for(const host of data.settings)addHost(host);
  if(!data.settings.length)addHost();
  $("settingsDialog").showModal();
};
$("discard").onclick=()=>$("settingsDialog").close();
$("saveSettings").onclick=async()=>{
  if(writing || fetching)return;
  const servers=[];
  for(const row of $("hosts").children){
    const [alias,outputs]=row.querySelectorAll("input");
    if(!alias.reportValidity() || !outputs.reportValidity())return;
    servers.push({alias:alias.value.trim(),outputs:outputs.value.trim()});
  }
  $("saveSettings").disabled=writing=true;
  updateHeader();
  try{
    await commit("board_configure",{servers});
    $("settingsDialog").close();
    notice(servers.length?"已保存，点击「立即查询」读取服务器":"已移除服务器配置");
  }catch(e){$("settingsError").textContent=e.message}
  finally{$("saveSettings").disabled=writing=false;finishAction()}
};
$("add").onclick=()=>{
  $("err").textContent="";
  $("place").replaceChildren(...["本机",...data.settings.map(h=>h.alias),"其他"].map(s=>new Option(s,s)));
  $("dialog").showModal();
  $("taskName").focus();
};
$("dismiss").onclick=$("cancel").onclick=()=>$("dialog").close();
$("refresh").onclick=queryOnce;
$("shared").onclick=()=>scheduleLocalRead(true);
$("form").onkeydown=e=>{
  if(e.key==="Enter" && !e.isComposing && e.target.tagName==="INPUT"){
    e.preventDefault();
    $("save").click();
  }
};
$("save").onclick=async ()=>{
  if(!$("taskName").reportValidity() || !$("minutes").reportValidity())return;
  if(writing || fetching || !bridgeReady){$("err").textContent="正在连接，请稍后重试。";return}
  $("save").disabled=writing=true;
  updateHeader();
  try{
    await commit("board_add",{name:$("taskName").value, place:$("place").value,
      minutes:Number($("minutes").value||0),note:$("note").value});
    $("dialog").close();
    for (const inp of $("form").querySelectorAll("input"))inp.value="";
    $("place").selectedIndex=0;
    choose("active");
    notice("已加入手动任务");
  }catch(e){$("err").textContent=e.message}
  finally{$("save").disabled=writing=false;finishAction()}
};

const picker=$("threadDialog");
let editing=null, chosen="", searchVersion=0, searchTimer, opening=false;
function cardRow(card){
  return data?.[tab].find(r=>r.linkKey && r.linkKey===card?.dataset.linkKey);
}
async function openOrigin(r){
  if(!r || !bridgeReady || gone || opening)return;
  if(!r.origin)return pickThread(r,true);
  opening=true;
  try{
    const result=await rpc("tools/call",{name:"board_open_thread",arguments:{key:r.linkKey,threadId:r.origin.id}});
    if(result?.isError)throw new Error(result.content?.[0]?.text || "无法打开发起对话。");
  }catch(e){
    notice(e.message);
    scheduleLocalRead();
  }finally{opening=false}
}
function pickThread(r,openAfter=false){
  if(!r || !bridgeReady || picker.open || gone)return;
  editing={row:r,openAfter};
  $("threadTask").textContent=r.title+" · "+(r.origin?"当前关联「"+r.origin.title+"」":"请选择发起这次任务的对话");
  $("threadQuery").value="";
  $("unlinkThread").hidden=!r.origin;
  $("saveThread").textContent=openAfter?"关联并打开":r.origin?"更改":"关联";
  picker.showModal();
  $("threadQuery").focus();
  findThreads(0);
}
function findThreads(delay){
  const version=++searchVersion, query=$("threadQuery").value.trim();
  clearTimeout(searchTimer);
  chosen="";
  $("saveThread").disabled=true;
  $("threadError").textContent="";
  $("threadChoices").innerHTML='<div class="empty">查找本机对话…</div>';
  searchTimer=setTimeout(async()=>{
    try{
      const result=await rpc("tools/call",{name:"board_threads",arguments:{query}});
      if(!picker.open || version!==searchVersion)return;
      const list=result?._meta?.threads;
      if(!Array.isArray(list))throw new Error(result?.content?.[0]?.text || "未收到对话列表。");
      $("threadChoices").innerHTML=list.length?list.map(t=>
        '<button class="thread-option" type="button" aria-pressed="'+(t.id===editing.row.origin?.id)+'" data-thread="'+esc(t.id)+'">'+
        '<span>'+esc(t.title)+'</span><span class="sub">'+esc(t.project)+' · '+time(t.updated,true)+(t.archived?' · 已归档':'')+
        (t.id===editing.row.origin?.id?' · 当前关联':'')+'</span></button>').join(""):
        '<div class="empty">未找到对话，请搜索标题或粘贴本机对话链接。</div>';
      $("threadChoices").scrollTop=0;
    }catch(e){
      if(version===searchVersion){
        $("threadChoices").textContent="";
        $("threadError").textContent=e.message;
      }
    }
  },delay);
}
$("threadQuery").oninput=()=>findThreads(180);
$("threadChoices").onclick=e=>{
  const option=e.target.closest("[data-thread]");
  if(!option || writing)return;
  chosen=option.dataset.thread;
  for(const b of $("threadChoices").children)b.setAttribute("aria-pressed",String(b===option));
  $("saveThread").disabled=chosen===editing.row.origin?.id;
};
async function saveThread(threadId){
  if(writing || fetching || !editing){$("threadError").textContent="正在同步，请稍后重试。";return}
  const {row,openAfter}=editing;
  const key=row.linkKey;
  writing=true;
  for(const b of picker.querySelectorAll(".actions button,input"))b.disabled=true;
  updateHeader();
  try{
    await commit("board_set_thread",{key,threadId});
    picker.close();
    const updated=[...data.active,...data.services,...data.history].find(r=>r.linkKey===key);
    if(openAfter && threadId && updated?.origin?.id===threadId)await openOrigin(updated);
    else notice(threadId?"已关联发起对话":"已解除关联");
  }catch(e){$("threadError").textContent=e.message}
  finally{
    writing=false;
    for(const b of picker.querySelectorAll(".actions button,input"))b.disabled=false;
    $("saveThread").disabled=!chosen || chosen===row.origin?.id;
    finishAction();
  }
}
$("saveThread").onclick=()=>{if(chosen)saveThread(chosen)};
$("unlinkThread").onclick=()=>saveThread("");
$("cancelThread").onclick=()=>picker.close();
picker.oncancel=e=>{if(writing)e.preventDefault()};
picker.onclose=()=>{++searchVersion;clearTimeout(searchTimer);editing=null;$("threadChoices").textContent=""};

// Keep native keyboard activation. With a mouse wait briefly before expanding so
// a double click never collapses an open card or loads a chart unnecessarily.
const firstClicks=new WeakMap();
const interactive="button,a,input,select,textarea,label,.charts,.task-info>summary,.chart-info,.member,.paths,[contenteditable]";
$("list").addEventListener("click",e=>{
  const card=e.target.closest("details.card"), r=cardRow(card);
  if(!r || !bridgeReady)return;
  if(e.target.closest("[data-edit-origin]"))return pickThread(r);
  if(e.target.closest("[data-open-origin]")){if(e.detail<=1)openOrigin(r);return}
  if(!e.detail || !e.target.closest("summary") || e.target.closest(interactive))return;
  e.preventDefault();
  const previous=firstClicks.get(card);
  clearTimeout(previous?.timer);
  if(e.detail>1){
    if(previous)card.open=previous.open;
    return;
  }
  const open=card.open;
  const timer=setTimeout(()=>{if(card.isConnected && !gone)card.open=!open},260);
  firstClicks.set(card,{timer,open});
});
$("list").addEventListener("dblclick",e=>{
  const card=e.target.closest("details.card");
  if(!card || e.button!==0 || e.target.closest(interactive))return;
  const r=cardRow(card);
  if(!r || !bridgeReady)return;
  e.preventDefault();
  clearTimeout(firstClicks.get(card)?.timer);
  firstClicks.delete(card);
  openOrigin(r);
});
$("list").onclick=async e=>{
  if(e.target.classList.contains("path")){e.target.select();return}
  const button=e.target.closest("[data-mark]");
  if(!button || fetching || writing)return;
  const key=button.closest("details").dataset.key;
  const status=button.dataset.mark;
  writing=true;
  updateHeader();
  try{await commit("board_archive",{key,status});notice("手动任务已归档")}
  catch(e){notice(e.message)}
  finally{writing=false;finishAction()}
};
document.documentElement.dataset.theme=matchMedia("(prefers-color-scheme:dark)").matches?"dark":"light";
$("sync").textContent="正在连接插件…";
connect();
