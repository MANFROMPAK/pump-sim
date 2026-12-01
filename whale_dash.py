"""Whales tab of the dashboard (http://127.0.0.1:8050/whales) - reads what whale_find.py writes, read-only:

    csv/whales_scan.csv          python whale_find.py scan [n]        wallets profitable on many Movers coins
    csv/whales_<mint8>.csv       python whale_find.py <mint>          every wallet on one coin
    csv/whale_history_<w8>.csv   python whale_find.py history <w> [n] one wallet's recent trades on any coin
"""
from paths import f as _path
import os
import re
import csv
import glob

CSV_DIR=os.path.dirname(_path('x.csv'))
B58=re.compile(r'[1-9A-HJ-NP-Za-km-z]{32,44}')
FILE_RE=re.compile(r'(whales_[1-9A-HJ-NP-Za-km-z]{1,44}|whale_history_[1-9A-HJ-NP-Za-km-z]{1,44})\.csv')


def _num(v):
    if v in (None,''):
        return None
    if v in ('True','False'):
        return v=='True'
    try:
        x=float(v)
        return int(x) if x.is_integer() and 'e' not in v.lower() and '.' not in v else x
    except ValueError:
        return v


def _read(path):
    try:
        with open(path,newline='',encoding='utf-8') as fh:
            return [{k:_num(v) for k,v in r.items()} for r in csv.DictReader(fh)]
    except OSError:
        return []


def _files(pattern,skip=()):
    out=[]
    for fp in glob.glob(os.path.join(CSV_DIR,pattern)):
        name=os.path.basename(fp)
        if name in skip or not FILE_RE.fullmatch(name):
            continue
        try:
            with open(fp,encoding='utf-8') as fh:
                n=max(sum(1 for _ in fh)-1,0)
        except OSError:
            n=0
        out.append(dict(file=name,id=name.split('_')[-1][:-4],mtime=os.path.getmtime(fp),rows=n))
    return sorted(out,key=lambda x:-x['mtime'])


def overview():
    sp=os.path.join(CSV_DIR,'whales_scan.csv')
    scan=_read(sp)
    for r in scan:
        r['per_coin']=[dict(coin=c.rsplit(' ',1)[0],gain=_num(c.rsplit(' ',1)[1].rstrip('%').lstrip('+')))
                       for c in str(r.get('per_coin') or '').split(' | ') if ' ' in c]
    return dict(scan=scan,scan_mtime=os.path.getmtime(sp) if os.path.exists(sp) else None,
                coins=_files('whales_*.csv',skip=('whales_scan.csv',)),histories=_files('whale_history_*.csv'))


def read_file(name):
    """one coin / history csv by file name (only files whale_find.py writes, only inside csv/)"""
    if not name or not FILE_RE.fullmatch(name) or name=='whales_scan.csv':
        return None
    fp=os.path.join(CSV_DIR,name)
    return _read(fp) if os.path.exists(fp) else None


def run_args(req):
    """POST body -> whale_find.py arguments, validated (raises ValueError)"""
    k=req.get('kind')
    if k=='scan':
        n=int(req.get('n') or 25)
        if not 3<=n<=150:
            raise ValueError('number of coins must be 3-150')
        return ['scan',str(n)]
    addr=str(req.get('addr') or '').strip()
    if not B58.fullmatch(addr):
        raise ValueError('that is not a Solana address')
    if k=='coin':
        return [addr]
    if k=='history':
        n=int(req.get('n') or 300)
        if not 20<=n<=5000:
            raise ValueError('number of transactions must be 20-5000')
        return ['history',addr,str(n)]
    raise ValueError('unknown whale job')


PAGE=r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>whales</title>
<style>/*SHARED_CSS*/
.wtabs{margin-bottom:16px}
.ctl{display:flex;flex-wrap:wrap;gap:12px;align-items:center;font-size:13px;margin:8px 0 12px}
.ctl label{display:inline-flex;align-items:center;gap:6px;color:var(--text-secondary)}
.ctl input[type=number],.ctl input[type=search],.ctl input[type=text]{font:inherit;font-size:13px;color:var(--text-primary);background:var(--surface-1);border:1px solid var(--border);border-radius:6px;padding:6px 8px}
.ctl input[type=number]{width:72px}
th.sort{cursor:pointer;user-select:none}
th.sort:hover{color:var(--text-primary)}
th.sort[aria-sort]{color:var(--text-primary);font-weight:600}
.wal{font:12.5px ui-monospace,Consolas,monospace}
.wal a{color:var(--series-1);text-decoration:none}.wal a:hover{text-decoration:underline}
button.mini{padding:2px 7px;font-size:11.5px;cursor:pointer;margin-left:6px;color:var(--text-secondary);background:transparent}
button.mini:hover{color:var(--text-primary)}
.flag{display:inline-block;font-size:11.5px;padding:1px 7px;border-radius:999px;margin-right:4px;border:1px solid var(--border);color:var(--text-secondary)}
.flag.bad{color:var(--down);border-color:var(--down)}
.flag.ok{color:var(--up);border-color:var(--up)}
tr.main{cursor:pointer}
tr.main:hover,tr.open{background:var(--wash)}
tr.detail td{white-space:normal;background:var(--wash);padding:10px 12px}
.chip{display:inline-block;font-size:12px;padding:3px 8px;border-radius:6px;margin:0 6px 6px 0;background:var(--surface-1);border:1px solid var(--border)}
.scroll.tall{max-height:620px}
thead th{position:sticky;top:0;background:var(--surface-1);z-index:1}
.runbox .lrow{margin-top:6px}
.muted{color:var(--text-secondary)}
</style></head>
<body><div class="viz-root">
<header><h1>cryptobot</h1>
  <nav class="tabs" aria-label="Pages"><a href="/">Exchange bots</a><a href="/pump">Pump.fun</a><a href="/whales" aria-current="page">Whales</a><a href="/split">Divide &amp; conquer</a></nav>
  <span class="sub" id="status">loading...</span></header>

<nav class="tabs wtabs" aria-label="Whale views">
  <a href="#scan" id="v-scan">Multi-coin scan</a><a href="#coin" id="v-coin">One coin</a><a href="#history" id="v-history">Wallet history</a>
</nav>

<!-- SCAN -->
<section id="s-scan" hidden>
  <div class="tiles" id="scantiles"></div>
  <div class="card">
    <div class="cardhead"><h2>Wallets that made money on several coins</h2><span class="sub" id="scansub"></span></div>
    <div class="note">Each row = one wallet that finished (sold out) at least 3 coins from the pump.fun Movers list. Click a row for its per-coin results.
      Flags: <b>sniper</b> = bought within 5 s of launch (launch-block bots / creator bundles, can't be copied);
      <b>insider</b> = got tokens without buying on some coins; <b>small sample</b> = only 3 coins.</div>
    <div class="ctl">
      <label>Search <input type="search" id="q" placeholder="wallet or coin"></label>
      <label>Min coins <input type="number" id="mincoins" min="3" value="3"></label>
      <label>Min win % <input type="number" id="minwin" min="0" max="100" value="0"></label>
      <label><input type="checkbox" id="nosnipe"> hide snipers</label>
      <label><input type="checkbox" id="noinsider"> hide insiders</label>
      <span class="sub" id="shown"></span>
    </div>
    <div class="scroll tall"><table id="scantbl"></table></div>
  </div>
</section>

<!-- COIN -->
<section id="s-coin" hidden>
  <div class="ctl"><label>Coin file <select id="coinsel"></select></label><span class="sub" id="coinsub"></span></div>
  <div class="tiles" id="cointiles"></div>
  <div class="card">
    <div class="cardhead"><h2>Every wallet on this coin</h2></div>
    <div class="note">P&amp;L = SOL back from sells + tokens still held at the last price - SOL spent. Entry = seconds after the coin's first trade.</div>
    <div class="ctl">
      <div class="seg" role="group" id="coinfilter">
        <button data-f="clean" aria-pressed="true">Real traders</button><button data-f="closed">Finished trades</button>
        <button data-f="insider">Insiders</button><button data-f="all">All</button></div>
      <label>Search <input type="search" id="cq" placeholder="wallet"></label>
      <span class="sub" id="cshown"></span>
    </div>
    <div class="scroll tall"><table id="cointbl"></table></div>
  </div>
</section>

<!-- HISTORY -->
<section id="s-history" hidden>
  <div class="ctl"><label>Wallet <select id="histsel"></select></label><span class="sub" id="histsub"></span></div>
  <div class="tiles" id="histtiles"></div>
  <div class="card">
    <div class="cardhead"><h2>Coins this wallet traded</h2></div>
    <div class="ctl"><label><input type="checkbox" id="onlyclosed" checked> finished trades only</label></div>
    <div class="scroll tall"><table id="histtbl"></table></div>
  </div>
</section>

<div class="card runbox">
  <h2>Run whale_find.py</h2>
  <div class="note">Opens a new PowerShell window (read-only, public data). The page picks up the new CSV when it's done - refreshes every 15 s.</div>
  <div class="lrow"><label>Scan Movers coins <input type="number" id="r_n" value="25" min="3" max="150" style="width:70px"></label>
    <button class="cont" id="r_scan">Run scan</button></div>
  <div class="lrow"><label>Coin address <input type="text" id="r_mint" size="46" placeholder="mint address"></label>
    <button class="cont" id="r_coin">Analyse coin</button></div>
  <div class="lrow"><label>Wallet <input type="text" id="r_wal" size="46" placeholder="wallet address"></label>
    <label>last <input type="number" id="r_hn" value="300" min="20" max="5000" style="width:80px"> txs</label>
    <button class="cont" id="r_hist">Wallet history</button></div>
  <div class="note" id="r_msg"></div>
</div>
</div>
<script>
const $=s=>document.querySelector(s);
const el=(t,txt,c)=>{const e=document.createElement(t);if(txt!=null)e.textContent=txt;if(c)e.className=c;return e};
const short=w=>w?w.slice(0,6)+'…'+w.slice(-4):'';
const f=(x,d=2)=>x==null||x===''?'-':Number(x).toLocaleString(undefined,{minimumFractionDigits:d,maximumFractionDigits:d});
const pct=x=>x==null||x===''?'-':(x>0?'+':'')+f(x,0)+'%';
const sol=x=>x==null?'-':(x>0?'+':'')+f(x,2);
const cls=x=>x>0?'up':x<0?'down':'';
const ago=t=>{if(!t)return'never';const s=Date.now()/1000-t;return s<90?Math.round(s)+' s ago':s<5400?Math.round(s/60)+' min ago':s<172800?Math.round(s/3600)+' h ago':Math.round(s/86400)+' days ago'};
const dt=t=>t?new Date(t*1000).toLocaleString([], {month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'}):'-';
let OV=null, VIEW='scan';

function tile(box,k,v,d,c){const t=el('div',null,'tile');t.append(el('div',k,'k'));const vv=el('div',v,'v'+(c?' '+c:''));t.append(vv);if(d)t.append(el('div',d,'d'));box.append(t)}
function walletCell(w){
  const td=el('td',null,'wal');const a=el('a',short(w));a.href='https://solscan.io/account/'+w;a.target='_blank';a.rel='noopener';a.title=w;td.append(a);
  const b=el('button','copy','mini');b.onclick=e=>{e.stopPropagation();navigator.clipboard.writeText(w);b.textContent='copied';setTimeout(()=>b.textContent='copy',1200)};td.append(b);
  const h=el('button','history','mini');h.title='run whale_find.py history on this wallet';h.onclick=e=>{e.stopPropagation();$('#r_wal').value=w;$('#r_wal').scrollIntoView({behavior:'smooth',block:'center'});$('#r_wal').focus()};td.append(h);
  return td}

// generic sortable table. cols: [label, key, render(row)->string|Node, right-aligned?, class(row)]
function sortable(tbl,cols,rows,state,onRow){
  tbl.innerHTML='';const th=el('thead');const tr=el('tr');
  cols.forEach(c=>{const h=el('th',c[0],(c[3]?'r ':'')+(c[1]?'sort':''));
    if(c[1]){if(state.key===c[1])h.setAttribute('aria-sort',state.dir>0?'ascending':'descending');h.textContent=c[0]+(state.key===c[1]?(state.dir>0?' ▲':' ▼'):'');
      h.onclick=()=>{state.dir=state.key===c[1]?-state.dir:-1;state.key=c[1];state.redraw()}}
    tr.append(h)});th.append(tr);tbl.append(th);
  const k=state.key,d=state.dir;
  const rs=[...rows].sort((a,b)=>{const x=a[k],y=b[k];if(x==null)return 1;if(y==null)return -1;return (x>y?1:x<y?-1:0)*d});
  const tb=el('tbody');
  rs.slice(0,state.limit||600).forEach(r=>{const row=el('tr');cols.forEach(c=>{const v=c[2](r);
      if(v instanceof Node&&v.tagName==='TD'){row.append(v);return}
      const td=el('td',null,(c[3]?'r ':'')+(c[4]?c[4](r):''));if(v instanceof Node)td.append(v);else td.textContent=v;row.append(td)});
    if(onRow)onRow(row,r,cols.length);tb.append(row)});
  if(!rs.length){const row=el('tr');const td=el('td','nothing matches','empty');td.colSpan=cols.length;row.append(td);tb.append(row)}
  tbl.append(tb);return rs.length}

// ---------- scan ----------
const SS={key:'avg_gain',dir:-1,redraw:()=>drawScan()};
const OPEN=new Set();
function flags(r){const s=el('span');
  if(r.launch_buys>0)s.append(el('span','sniper ×'+r.launch_buys,'flag bad'));
  if(r.insider_coins>0)s.append(el('span','insider ×'+r.insider_coins,'flag bad'));
  if(r.avg_hold_min<1)s.append(el('span','<1 min holds','flag bad'));
  if(r.coins<=3)s.append(el('span','small sample','flag'));
  if(!r.launch_buys&&!r.insider_coins&&r.win_rate>=75&&r.coins>=4)s.append(el('span','worth a look','flag ok'));
  return s}
function drawScan(){
  const rows=OV.scan;const box=$('#scantiles');box.innerHTML='';
  $('#scansub').textContent=OV.scan_mtime?'whales_scan.csv · updated '+ago(OV.scan_mtime):'no scan yet';
  if(!rows.length){$('#scantbl').innerHTML='';box.append(el('div','No whales_scan.csv yet - press "Run scan" below.','empty'));return}
  const clean=rows.filter(r=>!r.launch_buys&&!r.insider_coins);
  const perfect=rows.filter(r=>r.win_rate>=100);
  const best=[...clean].sort((a,b)=>b.pnl_sol-a.pnl_sol)[0];
  tile(box,'Wallets found',rows.length,'finished ≥3 coins');
  tile(box,'Clean wallets',clean.length,'no sniper / insider flags');
  tile(box,'100% win rate',perfect.length,'of '+rows.length);
  if(best)tile(box,'Top clean P&L',sol(best.pnl_sol)+' SOL',short(best.wallet)+' · '+best.coins+' coins',cls(best.pnl_sol));
  const q=$('#q').value.trim().toLowerCase(),mc=+$('#mincoins').value||0,mw=+$('#minwin').value||0,ns=$('#nosnipe').checked,ni=$('#noinsider').checked;
  const fr=rows.filter(r=>r.coins>=mc&&r.win_rate>=mw&&(!ns||!r.launch_buys)&&(!ni||!r.insider_coins)
    &&(!q||r.wallet.toLowerCase().includes(q)||r.per_coin.some(c=>c.coin.toLowerCase().includes(q))));
  const cols=[['Wallet','wallet',r=>walletCell(r.wallet)],['Coins','coins',r=>r.coins,1],['Win %','win_rate',r=>f(r.win_rate,0)+'%',1],
    ['Avg gain','avg_gain',r=>pct(r.avg_gain),1,r=>cls(r.avg_gain)],['Median','median_gain',r=>pct(r.median_gain),1,r=>cls(r.median_gain)],
    ['P&L SOL','pnl_sol',r=>sol(r.pnl_sol),1,r=>cls(r.pnl_sol)],['Spent SOL','spent_sol',r=>f(r.spent_sol),1],
    ['Entry (s)','med_entry_s',r=>f(r.med_entry_s,0),1],['Hold (min)','avg_hold_min',r=>f(r.avg_hold_min,1),1],['Trades','trades',r=>r.trades,1],
    ['Flags',null,r=>flags(r)]];
  const n=sortable($('#scantbl'),cols,fr,SS,(row,r,nc)=>{row.className='main'+(OPEN.has(r.wallet)?' open':'');
    row.onclick=()=>{OPEN.has(r.wallet)?OPEN.delete(r.wallet):OPEN.add(r.wallet);drawScan()};
    if(OPEN.has(r.wallet)){setTimeout(()=>{const d=el('tr',null,'detail');const td=el('td');td.colSpan=nc;
      td.append(el('div','Per coin (finished trades):','muted'));const w=el('div');w.style.marginTop='6px';
      r.per_coin.forEach(c=>{const ch=el('span',null,'chip');ch.append(c.coin+' ');ch.append(el('b',pct(c.gain),cls(c.gain)));w.append(ch)});
      td.append(w);d.append(td);row.after(d)})}});
  $('#shown').textContent=n+' of '+rows.length+' shown'}

// ---------- one coin ----------
const CS={key:'pnl',dir:-1,redraw:()=>drawCoin()};let COIN=[],CF='clean';
async function loadCoin(){
  const v=$('#coinsel').value;if(!v){COIN=[];drawCoin();return}
  try{COIN=await (await fetch('/api/whales/file?f='+encodeURIComponent(v))).json()}catch(e){COIN=[]}
  const m=OV.coins.find(c=>c.file===v);$('#coinsub').textContent=m?m.rows+' wallets · updated '+ago(m.mtime):'';drawCoin()}
function drawCoin(){
  const box=$('#cointiles');box.innerHTML='';
  if(!OV.coins.length){$('#cointbl').innerHTML='';box.append(el('div','No coin files yet - paste a coin address below and press "Analyse coin".','empty'));return}
  const rs=COIN,ins=rs.filter(r=>r.insider),clean=rs.filter(r=>r.clean),win=clean.filter(r=>r.pnl>0),fin=rs.filter(r=>r.closed);
  tile(box,'Wallets',rs.length,clean.length+' real traders');
  tile(box,'Real traders in profit',clean.length?f(win.length/clean.length*100,0)+'%':'-',win.length+' of '+clean.length);
  tile(box,'Insiders / bundles',ins.length,'made '+sol(ins.reduce((s,r)=>s+(r.pnl||0),0))+' SOL',ins.length?'down':'');
  const top=[...clean].sort((a,b)=>b.pnl-a.pnl)[0];
  if(top)tile(box,'Best real trader',sol(top.pnl)+' SOL',short(top.wallet)+' · '+pct(top.gain_pct),cls(top.pnl));
  const q=$('#cq').value.trim().toLowerCase();
  const fr=rs.filter(r=>(CF==='all'||(CF==='clean'&&r.clean)||(CF==='closed'&&r.closed)||(CF==='insider'&&r.insider))&&(!q||r.wallet.toLowerCase().includes(q)));
  const st=r=>r.insider?el('span','insider','flag bad'):r.entry_s<5?el('span','sniper','flag bad'):r.closed?el('span','sold out','flag'):el('span','holding','flag');
  const cols=[['Wallet','wallet',r=>walletCell(r.wallet)],['Spent','spent',r=>f(r.spent),1],['Back + held','back',r=>f((r.back||0)+(r.held_value||0)),1],
    ['P&L SOL','pnl',r=>sol(r.pnl),1,r=>cls(r.pnl)],['Gain','gain_pct',r=>pct(r.gain_pct),1,r=>cls(r.gain_pct)],['Buys','buys',r=>r.buys,1],['Sells','sells',r=>r.sells,1],
    ['Entry (s)','entry_s',r=>f(r.entry_s,0),1],['Hold (min)','hold_min',r=>f(r.hold_min,1),1],['First trade','first',r=>dt(r.first)],['Status',null,st]];
  const n=sortable($('#cointbl'),cols,fr,CS);$('#cshown').textContent=(n>600?'first 600 of ':'')+n+' wallets'}
$('#coinfilter').onclick=e=>{const b=e.target.closest('button');if(!b)return;CF=b.dataset.f;
  [...$('#coinfilter').children].forEach(x=>x.setAttribute('aria-pressed',x===b));drawCoin()};

// ---------- history ----------
const HS={key:'last',dir:-1,redraw:()=>drawHist()};let HIST=[];
async function loadHist(){
  const v=$('#histsel').value;if(!v){HIST=[];drawHist();return}
  try{HIST=await (await fetch('/api/whales/file?f='+encodeURIComponent(v))).json()}catch(e){HIST=[]}
  const m=OV.histories.find(c=>c.file===v);$('#histsub').textContent=m?'updated '+ago(m.mtime):'';drawHist()}
function drawHist(){
  const box=$('#histtiles');box.innerHTML='';
  if(!OV.histories.length){$('#histtbl').innerHTML='';box.append(el('div','No wallet histories yet - paste a wallet below and press "Wallet history" (or use the history button on a scan row).','empty'));return}
  const fin=HIST.filter(r=>r.closed),g=fin.map(r=>r.gain).sort((a,b)=>a-b),w=g.filter(x=>x>0).length;
  const tot=fin.reduce((s,r)=>s+r.back-r.spent,0);
  tile(box,'Coins traded',HIST.length,fin.length+' finished');
  tile(box,'Win rate',g.length?f(w/g.length*100,0)+'%':'-',w+' of '+g.length);
  tile(box,'Average gain',g.length?pct(g.reduce((a,b)=>a+b,0)/g.length):'-','median '+(g.length?pct(g[Math.floor(g.length/2)]):'-'));
  tile(box,'Total P&L',sol(tot)+' SOL','finished trades',cls(tot));
  const rows=$('#onlyclosed').checked?fin:HIST;
  const coin=r=>{const a=el('a',short(r.mint),'coinlink');a.href='https://pump.fun/coin/'+r.mint;a.target='_blank';a.rel='noopener';a.title=r.mint;return a};
  sortable($('#histtbl'),[['Coin','mint',coin],['Spent SOL','spent',r=>f(r.spent,3),1],['Back SOL','back',r=>f(r.back,3),1],
    ['P&L SOL','pnl',r=>sol(r.pnl),1,r=>cls(r.pnl)],['Gain','gain',r=>r.closed?pct(r.gain):'open',1,r=>r.closed?cls(r.gain):'muted'],
    ['Hold (min)','hold_min',r=>f(r.hold_min,1),1],['Bought','first',r=>dt(r.first)],['Last trade','last',r=>dt(r.last)]],rows,HS)}

// ---------- shell ----------
function fillSel(sel,list,label){const cur=sel.value;sel.innerHTML='';
  list.forEach(c=>{const o=el('option',label(c));o.value=c.file;sel.append(o)});
  if(list.some(c=>c.file===cur))sel.value=cur;return sel.value!==cur}
async function refresh(){
  try{OV=await (await fetch('/api/whales')).json()}catch(e){$('#status').textContent='dashboard not reachable';return}
  $('#status').textContent='updated '+new Date().toLocaleTimeString();
  const c1=fillSel($('#coinsel'),OV.coins,c=>c.id+'…  ('+c.rows+' wallets, '+ago(c.mtime)+')');
  const c2=fillSel($('#histsel'),OV.histories,c=>c.id+'…  ('+c.rows+' coins, '+ago(c.mtime)+')');
  drawScan(); if(VIEW==='coin'&&(c1||!COIN.length))await loadCoin(); else if(VIEW==='coin')drawCoin();
  if(VIEW==='history'&&(c2||!HIST.length))await loadHist(); else if(VIEW==='history')drawHist()}
function show(){VIEW=(location.hash||'#scan').slice(1);if(!['scan','coin','history'].includes(VIEW))VIEW='scan';
  ['scan','coin','history'].forEach(v=>{$('#s-'+v).hidden=v!==VIEW;$('#v-'+v).toggleAttribute('aria-current',v===VIEW);if(v===VIEW)$('#v-'+v).setAttribute('aria-current','page')});
  if(OV){if(VIEW==='coin')loadCoin();if(VIEW==='history')loadHist()}}
window.addEventListener('hashchange',show);
$('#coinsel').onchange=loadCoin;$('#histsel').onchange=loadHist;$('#onlyclosed').onchange=drawHist;$('#cq').oninput=drawCoin;
['#q','#mincoins','#minwin','#nosnipe','#noinsider'].forEach(s=>$(s).addEventListener('input',drawScan));
async function run(body,btn){btn.disabled=true;$('#r_msg').textContent='starting...';
  try{const r=await fetch('/api/whales/run',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    const j=await r.json();$('#r_msg').textContent=j.msg}catch(e){$('#r_msg').textContent='failed: dashboard not reachable'}
  btn.disabled=false}
$('#r_scan').onclick=e=>run({kind:'scan',n:+$('#r_n').value},e.target);
$('#r_coin').onclick=e=>run({kind:'coin',addr:$('#r_mint').value.trim()},e.target);
$('#r_hist').onclick=e=>run({kind:'history',addr:$('#r_wal').value.trim(),n:+$('#r_hn').value},e.target);
show();refresh().then(show);setInterval(refresh,15000);
</script>
</body></html>"""
