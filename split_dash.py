"""Divide & conquer tab of the dashboard (http://127.0.0.1:8050/split) - read-only view of pump_sim.py split runs:

    python pump_sim.py 20k split5 budget20      -> state/sim_pump_20k_split5.json  (bots, vault, history)

Shows the family tree of bots (main bot -> sub-bots), what each holds, the vault, and every split / retire event.
"""
from paths import f as _path
import os
import re
import json
import glob
import time
import csv

CSV_DIR=os.path.dirname(_path('x.csv'))
SUPPLY=1e9

STATE_DIR=os.path.dirname(_path('x.json'))
LOG_DIR=os.path.dirname(_path('x.log'))
NAME_RE=re.compile(r'sim_pump[A-Za-z0-9_.]*_split\d+[A-Za-z0-9_.]*')


def _runs():
    out=[]
    for fp in glob.glob(os.path.join(STATE_DIR,'sim_pump*_split*.json')):
        name=os.path.basename(fp)[:-5]
        if NAME_RE.fullmatch(name):
            out.append((name,fp))
    return sorted(out,key=lambda x:-os.path.getmtime(x[1]))


def _tail(path,n=40):
    try:
        with open(path,'rb') as fh:
            fh.seek(0,2)
            size=fh.tell()
            fh.seek(max(0,size-20000))
            lines=fh.read().decode('utf-8','replace').splitlines()
        return lines[-n:]
    except OSError:
        return []


def run(name):
    fp=os.path.join(STATE_DIR,name+'.json')
    if not NAME_RE.fullmatch(name or '') or not os.path.exists(fp):
        return None
    try:
        with open(fp,encoding='utf-8') as fh:
            st=json.load(fh)
    except (OSError,ValueError):
        return None
    cap=float(st.get('cap') or 0)
    pnl=float(st.get('pnl') or 0)
    vault=float(st.get('vault') or 0)
    opens=[]
    for mint,q in (st.get('trades') or {}).items():
        try:
            val=float(q.get('tokens',0))*float(q.get('mark',0))
        except (TypeError,ValueError):
            val=0.0
        opens.append(dict(mint=mint,sym=q.get('sym','?'),bot=q.get('bot'),size=q.get('size',0),value=val,
                          fill_ts=q.get('fill_ts'),amm=bool(q.get('amm'))))
    events=(st.get('split_log') or [])[-200:]
    if any(not e.get('mc_buy') for e in events):       # older events: fill buy / sell market cap from the trades csv
        old={}
        try:
            with open(os.path.join(CSV_DIR,'sim_pump_trades'+name[len('sim_pump'):]+'.csv'),newline='',encoding='utf-8',errors='replace') as fh:
                for r in csv.DictReader(fh):
                    try:
                        old[r['mint']]=(float(r['entry'])*SUPPLY,float(r['exit'])*SUPPLY,r['t_fill'])
                    except (KeyError,ValueError):
                        pass
        except OSError:
            pass
        for e in events:
            if not e.get('mc_buy') and e.get('mint') in old:
                e['mc_buy'],e['mc_sell']=old[e['mint']][0],old[e['mint']][1]
                e['mc_buy_eff']=True
                if not e.get('t_buy'):
                    try:
                        from datetime import datetime
                        e['t_buy']=datetime.fromisoformat(old[e['mint']][2]).timestamp()
                    except ValueError:
                        pass                    # from the fill price incl. fees + price impact
    m=re.search(r'_split(\d+)',name)
    mtime=os.path.getmtime(fp)
    return dict(name=name,cap=cap,total=cap+pnl,vault=vault,max_subs=int(m.group(1)) if m else 5,
                bots=st.get('bots') or [],retired=st.get('retired') or [],open=opens,
                events=events,start=st.get('split_start'),
                paused=bool(st.get('paused')),running=time.time()-mtime<20,mtime=mtime,now=time.time(),
                log=_tail(os.path.join(LOG_DIR,name+'.log')))


def overview():
    return dict(runs=[n for n,_ in _runs()])


PAGE=r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>divide &amp; conquer</title>
<style>
/*SHARED_CSS*/
#tree{position:relative;overflow-x:auto;margin-top:14px}
#tree svg{display:block}
.node rect{fill:var(--surface-1);stroke:var(--border);stroke-width:1}
.node.hold rect{stroke:var(--series-1);stroke-width:1.5}
.node.dead{opacity:.45}
.node .nm{font-size:12px;fill:var(--text-secondary)}
.node .mo{font-size:17px;font-weight:600;fill:var(--text-primary)}
.node .st{font-size:11.5px;fill:var(--text-secondary)}
.node .st.hold{fill:var(--series-1);font-weight:600}
.edge{fill:none;stroke:var(--axis);stroke-width:1.5}
.elab{font-size:11px;fill:var(--text-secondary)}
.vnode rect{fill:var(--wash);stroke:var(--up);stroke-width:1.5}
.vedge{fill:none;stroke:var(--up);stroke-width:1;stroke-dasharray:3 3;opacity:.6}
.bar{display:flex;height:22px;border-radius:6px;overflow:hidden;border:1px solid var(--border);margin:8px 0 6px}
.bar div{height:100%;min-width:2px}
.bar .v{background:var(--up)}
.bar .b{background:var(--series-1)}
.bar .o{background:var(--series-2)}
.legend i.sq{width:10px;height:10px;border:0;border-radius:2px}
#line{position:relative;height:240px}
#line svg{display:block;width:100%;height:100%}
.pill{display:inline-block;font-size:11px;padding:1px 7px;border-radius:9px;background:var(--wash);color:var(--text-secondary)}
.pill.on{color:var(--up)}
.pill.off{color:var(--down)}
#ev th{white-space:nowrap}
.rec{margin-top:10px}
.rbar{height:6px;border-radius:3px;background:var(--grid);overflow:hidden}
.rbar div{height:100%;background:var(--up);width:0}
.rtxt{font-size:12px;color:var(--text-secondary);margin-top:5px}
.rtxt.done{color:var(--up);font-weight:600}
.tile.recovered{border-color:var(--up)}
</style></head>
<body><div class="viz-root">
<header>
  <h1>Divide &amp; conquer</h1>
  <nav class="tabs" aria-label="Pages"><a href="/">Exchange bots</a><a href="/pump">Pump.fun</a><a href="/whales">Whales</a><a href="/split" aria-current="page">Divide &amp; conquer</a></nav>
  <span class="sub" id="status">loading…</span>
</header>
<div class="filters"><label class="sub">run <select id="runsel"></select></label><span id="state"></span></div>
<div id="none" class="card" hidden>
  <h2>No divide &amp; conquer run yet</h2>
  <div class="note">Start one in a terminal: <code>python pump_sim.py 20k split5 budget20</code> - it shows up here within a few seconds.</div>
</div>
<div id="main" hidden>
<div class="tiles">
  <div class="tile"><div class="k">Total (bots + vault)</div><div class="v" id="t_total">–</div><div class="d" id="t_total_d"></div></div>
  <div class="tile"><div class="k">Vault (never traded)</div><div class="v up" id="t_vault">–</div><div class="d" id="t_vault_d"></div><div class="rec" id="rec"><div class="rbar"><div id="rfill"></div></div><div class="rtxt" id="rtxt"></div></div></div>
  <div class="tile"><div class="k">Money in bots</div><div class="v" id="t_bots">–</div><div class="d" id="t_bots_d"></div></div>
  <div class="tile"><div class="k">Bots alive</div><div class="v" id="t_alive">–</div><div class="d" id="t_alive_d"></div></div>
  <div class="tile"><div class="k">Trades</div><div class="v" id="t_tr">–</div><div class="d" id="t_tr_d"></div></div>
</div>
<div class="card">
  <h2>Where the money is</h2>
  <div class="bar" id="bar"></div>
  <div class="legend"><span><i class="sq" style="background:var(--up)"></i>vault</span><span><i class="sq" style="background:var(--series-1)"></i>bots waiting</span><span><i class="sq" style="background:var(--series-2)"></i>in a coin now (cost)</span></div>
</div>
<div class="card">
  <h2>Bot family tree</h2>
  <div class="note" style="margin-top:0">Arrows show which bot's profit started which sub-bot (the $ on the arrow). Once all sub-bots exist, profits top them up in turn (see "topped up" in the Bots table). Blue border = holding a coin now. Faded = retired (ran out of money). "vaulted" = how much of that bot's profit is now safe in the vault.</div>
  <div id="tree"></div>
</div>
<div class="card">
  <h2>Total vs vault over time</h2>
  <div class="legend"><span><i style="border-color:var(--series-1)"></i>total</span><span><i style="border-color:var(--up)"></i>vault</span><span><i style="border-color:var(--axis);border-top-style:dashed"></i>start</span></div>
  <div id="line"></div>
</div>
<div class="grid2">
  <div class="card"><h2>Split events</h2><div class="scroll"><table id="ev"></table></div></div>
  <div class="card"><h2>Bots</h2><div class="scroll"><table id="bt"></table></div></div>
</div>
<div class="card"><h2>Log</h2><pre id="log"></pre></div>
</div>
</div>
<script>
const $=s=>document.querySelector(s);
const NS='http://www.w3.org/2000/svg';
const money=v=>(v<0?'-$':'$')+Math.abs(v).toFixed(2);
const pct=v=>(v>0?'+':'')+v.toFixed(1)+'%';
const ago=t=>{const s=Math.max(0,Date.now()/1000-t);return s<60?Math.round(s)+'s ago':s<3600?Math.round(s/60)+' min ago':(s/3600).toFixed(1)+' h ago'};
const bname=id=>id===0?'Main bot':'Sub-bot #'+id;
function el(tag,txt,cls){const e=document.createElement(tag);if(txt!=null)e.textContent=txt;if(cls)e.className=cls;return e}
function sv(tag,attrs,txt){const e=document.createElementNS(NS,tag);for(const k in attrs)e.setAttribute(k,attrs[k]);if(txt!=null)e.textContent=txt;return e}
let RUN=null;

async function loadRuns(){
  let ov;try{ov=await (await fetch('/api/split')).json()}catch(e){$('#status').textContent='dashboard not reachable';return}
  const sel=$('#runsel');const cur=sel.value;
  if(sel.options.length!==ov.runs.length||[...sel.options].some((o,i)=>o.value!==ov.runs[i])){
    sel.innerHTML='';ov.runs.forEach(n=>sel.append(new Option(n.replace('sim_pump_',''),n)));
    if(ov.runs.includes(cur))sel.value=cur}
  $('#none').hidden=ov.runs.length>0;$('#main').hidden=!ov.runs.length;
  if(ov.runs.length)await load(sel.value)
}
async function load(name){
  let d;try{d=await (await fetch('/api/split/run?name='+encodeURIComponent(name))).json()}catch(e){return}
  if(!d||d.error)return;RUN=d;render(d)
}
function render(d){
  const holding={};d.open.forEach(o=>{if(o.bot!=null)holding[o.bot]=o});
  const inBots=Math.max(d.total-d.vault,0);
  const inCoins=d.open.reduce((a,o)=>a+(+o.size||0),0);
  const trades=d.events.length;const wins=d.events.filter(e=>e.pnl>0).length;
  $('#status').textContent='updated '+ago(d.mtime)+' · refreshes every 3 s';
  const stt=$('#state');stt.innerHTML='';
  stt.append(el('span',d.paused?'paused (kill switch)':d.running?'running':'not running',d.paused?'pill off':d.running?'pill on':'pill off'));
  const ch=d.total-d.cap;
  $('#t_total').textContent=money(d.total);$('#t_total').className='v '+(ch>0?'up':ch<0?'down':'');
  $('#t_total_d').textContent='started '+money(d.cap)+' · '+(ch>=0?'+':'')+money(ch)+' ('+pct(d.cap?ch/d.cap*100:0)+')';
  $('#t_vault').textContent=money(d.vault);$('#t_vault_d').textContent=d.total>0?Math.round(d.vault/d.total*100)+'% of total is safe':'';
  const got=d.cap>0?Math.min(d.vault/d.cap,1):0,rt=$('#rtxt');
  $('#rfill').style.width=(got*100)+'%';
  if(d.cap>0&&d.vault>=d.cap){rt.textContent='✓ Initial investment recovered successfully ('+money(d.cap)+')';rt.className='rtxt done';$('#t_vault').closest('.tile').classList.add('recovered')}
  else{rt.textContent=money(Math.max(d.cap-d.vault,0))+' left to recover your initial '+money(d.cap)+' ('+Math.round(got*100)+'%)';rt.className='rtxt';$('#t_vault').closest('.tile').classList.remove('recovered')}
  $('#t_bots').textContent=money(inBots);$('#t_bots_d').textContent=d.open.length+' coin'+(d.open.length===1?'':'s')+' held now';
  $('#t_alive').textContent=d.bots.length;$('#t_alive_d').textContent='1 main + up to '+d.max_subs+' sub · '+d.retired.length+' retired';
  $('#t_tr').textContent=trades;$('#t_tr_d').textContent=trades?Math.round(wins/trades*100)+'% won · '+wins+' W / '+(trades-wins)+' L':'none closed yet';
  // money bar
  const bar=$('#bar');bar.innerHTML='';const tot=Math.max(d.vault+inBots,1e-9);
  [['v',d.vault,'vault'],['b',Math.max(inBots-inCoins,0),'bots waiting'],['o',Math.min(inCoins,inBots),'in a coin now']].forEach(([c,v,t])=>{
    if(v<=0)return;const x=el('div',null,c);x.style.width=(v/tot*100)+'%';x.title=t+': '+money(v);bar.append(x)});
  drawTree(d,holding);drawLine(d);tables(d,holding);
  $('#log').textContent=d.log.join('\n');
}
function drawTree(d,holding){
  const all=[...d.bots.map(b=>({...b,dead:false})),...d.retired.map(b=>({...b,dead:true}))];
  const box=$('#tree');box.innerHTML='';
  if(!all.length){box.append(el('div','no bots yet','empty'));return}
  const kids={};all.forEach(b=>{const p=b.parent==null?'root':b.parent;(kids[p]=kids[p]||[]).push(b)});
  Object.values(kids).forEach(a=>a.sort((x,y)=>x.id-y.id));
  const W=168,H=76,GX=22,GY=58;let leaf=0;const pos={};let maxDepth=0;
  const roots=(kids.root||[]).concat(all.filter(b=>b.parent!=null&&!all.some(x=>x.id===b.parent)));
  function place(b,depth){maxDepth=Math.max(maxDepth,depth);const ch=kids[b.id]||[];
    if(!ch.length){pos[b.id]={x:leaf*(W+GX),y:depth*(H+GY)};leaf++}
    else{ch.forEach(c=>place(c,depth+1));const xs=ch.map(c=>pos[c.id].x);pos[b.id]={x:(Math.min(...xs)+Math.max(...xs))/2,y:depth*(H+GY)}}}
  roots.forEach(r=>place(r,0));
  const treeW=Math.max(leaf,1)*(W+GX),width=treeW+20,height=(maxDepth+1)*(H+GY)+10;
  const svg=sv('svg',{width,height,viewBox:`-4 -4 ${width} ${height}`,role:'img','aria-label':'bot family tree'});
  // parent -> child
  all.forEach(b=>{if(b.parent==null||!pos[b.parent])return;const a=pos[b.parent],c=pos[b.id];
    const x1=a.x+W/2,y1=a.y+H,x2=c.x+W/2,y2=c.y,my=(y1+y2)/2;
    svg.append(sv('path',{class:'edge',d:`M${x1} ${y1} C ${x1} ${my}, ${x2} ${my}, ${x2} ${y2-4}`}));
    svg.append(sv('path',{d:`M${x2-4} ${y2-8} L${x2} ${y2-2} L${x2+4} ${y2-8}`,class:'edge'}));
    svg.append(sv('text',{class:'elab',x:x2+6,y:my+4},'+'+money(b.seed||0)))});
  all.forEach(b=>{const p=pos[b.id],h=holding[b.id];
    const g=sv('g',{class:'node'+(b.dead?' dead':h?' hold':''),transform:`translate(${p.x},${p.y})`});
    g.append(sv('rect',{width:W,height:H,rx:8}));
    g.append(sv('text',{class:'nm',x:10,y:17},bname(b.id)+(b.trades?` · ${b.wins||0}W/${b.trades-(b.wins||0)}L`:'')));
    g.append(sv('text',{class:'mo',x:10,y:40},b.dead?'retired':money(b.money)));
    g.append(sv('text',{class:'st'+(h?' hold':''),x:10,y:60},b.dead?('vaulted '+money(b.vaulted||0)):h?('holding '+h.sym.split('.')[0]):('waiting · vaulted '+money(b.vaulted||0))));
    const t=sv('title',{},`${bname(b.id)}\nstarted with ${money(b.seed||0)}\nprofit/loss ${money(b.pnl||0)}\ntopped up ${money(b.topped||0)}\nsent to vault ${money(b.vaulted||0)}`);g.append(t);
    svg.append(g)});
  box.append(svg);
}
function drawLine(d){
  const box=$('#line');box.innerHTML='';
  const pts=[{t:d.start||(d.events[0]?d.events[0].t-60:d.now),total:d.cap,vault:0}].concat(d.events.map(e=>({t:e.t,total:e.total,vault:e.vault_now})));
  pts.push({t:d.now,total:d.total,vault:d.vault});
  if(pts.length<3){box.append(el('div','the line starts after the first closed trade','empty'));return}
  const w=box.clientWidth||800,h=240,L=48,R=10,T=10,B=24;
  const t0=pts[0].t,t1=pts[pts.length-1].t,vmax=Math.max(...pts.map(p=>p.total),d.cap)*1.08;
  const X=t=>L+(t-t0)/Math.max(t1-t0,1)*(w-L-R),Y=v=>T+(1-v/vmax)*(h-T-B);
  const svg=sv('svg',{viewBox:`0 0 ${w} ${h}`,role:'img','aria-label':'total and vault over time'});
  for(let i=0;i<=4;i++){const v=vmax*i/4;svg.append(sv('line',{x1:L,x2:w-R,y1:Y(v),y2:Y(v),stroke:'var(--grid)'}));
    svg.append(sv('text',{x:L-6,y:Y(v)+4,'text-anchor':'end','font-size':11,fill:'var(--text-secondary)'},'$'+v.toFixed(0)))}
  svg.append(sv('line',{x1:L,x2:w-R,y1:Y(d.cap),y2:Y(d.cap),stroke:'var(--axis)','stroke-dasharray':'4 4'}));
  const path=k=>pts.map((p,i)=>(i?'L':'M')+X(p.t).toFixed(1)+' '+Y(p[k]).toFixed(1)).join(' ');
  svg.append(sv('path',{d:path('vault'),fill:'none',stroke:'var(--up)','stroke-width':2}));
  svg.append(sv('path',{d:path('total'),fill:'none',stroke:'var(--series-1)','stroke-width':2}));
  const fmt=t=>new Date(t*1000).toLocaleTimeString([],{hour:'2-digit',minute:'2-digit'});
  svg.append(sv('text',{x:L,y:h-6,'font-size':11,fill:'var(--text-secondary)'},fmt(t0)));
  svg.append(sv('text',{x:w-R,y:h-6,'font-size':11,fill:'var(--text-secondary)','text-anchor':'end'},fmt(t1)));
  box.append(svg);
}
function tables(d,holding){
  const ev=$('#ev');ev.innerHTML='<thead><tr><th>buy time</th><th>sell time</th><th>bot</th><th>coin</th><th class="r">bought at</th><th class="r">sold at</th><th class="r">held</th><th class="r">result</th><th>what happened</th></tr></thead>';
  const tb=el('tbody');
  if(!d.events.length){const tr=el('tr');const td=el('td','no closed trades yet','empty');td.colSpan=9;tr.append(td);tb.append(tr)}
  d.events.slice().reverse().forEach(e=>{const tr=el('tr');
    const tm=t=>t?new Date(t*1000).toLocaleTimeString():'–';
    tr.append(el('td',tm(e.t_buy)),el('td',tm(e.t)),el('td',bname(e.bot)));
    const c=el('td');const a=el('a',e.sym.split('.')[0]);if(e.mint){a.href='https://pump.fun/coin/'+e.mint;a.target='_blank';a.rel='noopener'}c.append(a);tr.append(c);
    const mc=v=>v?'$'+Math.round(v).toLocaleString():'–';
    const b=el('td',mc(e.mc_buy),'r');if(e.mc_buy_eff)b.title='from the fill price (incl. fee + price impact)';tr.append(b);
    const sd=el('td',mc(e.mc_sell),'r '+(e.mc_sell&&e.mc_buy?(e.mc_sell>e.mc_buy?'up':'down'):''));
    if(e.mc_sell&&e.mc_buy)sd.title=pct((e.mc_sell/e.mc_buy-1)*100)+' market cap change';tr.append(sd);
    const hs=e.t_buy?Math.round(e.t-e.t_buy):null;tr.append(el('td',hs==null?'–':hs<120?hs+'s':Math.round(hs/60)+' min','r'));
    tr.append(el('td',money(e.pnl)+' ('+pct(e.pct)+')','r '+(e.pnl>0?'up':'down')));
    tr.append(el('td',e.retired?'bot retired':e.topup!=null?`${money(e.vault)} to vault, ${money(e.vault)} → tops up sub-bot #${e.topup}`:e.new_bot!=null?`${money(e.vault)} to vault, ${money(e.vault)} → new sub-bot #${e.new_bot}`:e.vault>0?`${money(e.vault)} to vault`:'loss: bot shrinks'));
    tb.append(tr)});ev.append(tb);
  const bt=$('#bt');bt.innerHTML='<thead><tr><th>bot</th><th>from</th><th class="r">money</th><th class="r">W / L</th><th class="r">topped up</th><th class="r">to vault</th><th>now</th></tr></thead>';
  const b2=el('tbody');
  [...d.bots,...d.retired.map(b=>({...b,dead:true}))].forEach(b=>{const tr=el('tr');const h=holding[b.id];
    tr.append(el('td',bname(b.id)),el('td',b.parent==null?'start':bname(b.parent)),el('td',b.dead?'–':money(b.money),'r'),
      el('td',(b.wins||0)+' / '+((b.trades||0)-(b.wins||0)),'r'),el('td',b.topped?'+'+money(b.topped):'–','r'),el('td',money(b.vaulted||0),'r up'),
      el('td',b.dead?'retired':h?'holding '+h.sym.split('.')[0]:'waiting'));
    b2.append(tr)});bt.append(b2);
}
$('#runsel').onchange=()=>load($('#runsel').value);
window.addEventListener('resize',()=>{if(RUN)drawLine(RUN)});
loadRuns();setInterval(loadRuns,3000);
</script>
</body></html>"""
