"""Mini live dashboard for the bots / simulators.

    python dashboard.py            then open http://127.0.0.1:8050

Reads the files the bots write (nothing is changed): Bitget simulator runs (sim_bitget*.json/.csv/.log)
and Alpaca paper bots (state*.json, trades_live*.csv, bot*.log). Local only: listens on 127.0.0.1.
While it runs it samples each run's live equity (incl. open trades) every 5 s into <run>_equity.csv,
so the live line keeps its history between dashboard restarts.
"""
from paths import f as _path, migrate
import os
import csv
import json
import time
import threading
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlparse,parse_qs

HERE=os.path.dirname(os.path.abspath(__file__))
PORT=int(os.getenv('DASH_PORT','8050'))
EXIT_FEE=0.001      # used only to estimate open-trade value on Bitget sims (taker fee at exit)
ALP_MAKER=0.0015    # Alpaca crypto fee, limit orders
ALP_TAKER=0.0025    # Alpaca crypto fee, market orders

RUNS={}
for m,suf in [('normal',''),('fast','_fast'),('hf','_hf'),('high','_high')]:
    RUNS[f'bitget{suf}']=dict(kind='bitget',label=f'Bitget simulator - {m}',state=f'sim_bitget{suf}.json',
                               trades=f'sim_bitget_trades{suf}.csv',log=f'sim_bitget{suf}.log')
    RUNS[f'bitget_fut{suf}']=dict(kind='bitget',fut=True,label=f'Bitget FUTURES simulator - {m}',state=f'sim_bitget_fut{suf}.json',
                                   trades=f'sim_bitget_trades_fut{suf}.csv',log=f'sim_bitget_fut{suf}.log')
    RUNS[f'alpaca{suf}']=dict(kind='alpaca',label=f'Alpaca paper bot - {m}',state=f'state{suf}.json',
                               trades=f'trades_live{suf}.csv',log=f'bot{suf}.log')
for m,desc in [('memeA','+2% / -2% stop, 30 min'),('memeB','+2%, no stop, 4 h'),('memeC','+2%, no stop, hold until hit')]:
    RUNS[m]=dict(kind='bitget',fut=True,label=f'Meme {m[-1]}: {desc}',state=f'sim_bitget_fut_{m}.json',
                 trades=f'sim_bitget_trades_fut_{m}.csv',log=f'sim_bitget_fut_{m}.log')
for b,secs in (('D',60),('E',30),('F',15)):
    RUNS[f'meme{b}']=dict(kind='bitget',fut=True,label=f'Meme {b}: full balance, new trade every {secs} s',state=f'sim_bitget_fut_meme{b}.json',
                          trades=f'sim_bitget_trades_fut_meme{b}.csv',log=f'sim_bitget_fut_meme{b}.log')
RUNS['pump']=dict(kind='bitget',group='pump',label='Pump.fun sniper - buys at launch',state='sim_pump.json',
                  trades='sim_pump_trades.csv',log='sim_pump.log')
for mc in ('5k','10k'):
    RUNS[f'pump_{mc}']=dict(kind='bitget',group='pump',label=f'Pump.fun sniper - buys at ${mc} market cap',state=f'sim_pump_{mc}.json',
                            trades=f'sim_pump_trades_{mc}.csv',log=f'sim_pump_{mc}.log')
for mc in ('5k','10k'):
    RUNS[f'pump_{mc}_nostop']=dict(kind='bitget',group='pump',label=f'Pump.fun sniper - ${mc} market cap, NO stop-loss',
                                   state=f'sim_pump_{mc}_nostop.json',trades=f'sim_pump_trades_{mc}_nostop.csv',log=f'sim_pump_{mc}_nostop.log')
    RUNS[f'pump_mayhem_{mc}_nostop']=dict(kind='bitget',group='pump',label=f'MAYHEM sniper - ${mc} market cap, NO stop-loss',
                                          state=f'sim_pump_mayhem_{mc}_nostop.json',trades=f'sim_pump_trades_mayhem_{mc}_nostop.csv',
                                          log=f'sim_pump_mayhem_{mc}_nostop.log')
RUNS['pump_10k_nostop_allin']=dict(kind='bitget',group='pump',label='Pump.fun sniper - $10k, NO stop-loss, ALL-IN compounding',
                                   state='sim_pump_10k_nostop_allin.json',trades='sim_pump_trades_10k_nostop_allin.csv',
                                   log='sim_pump_10k_nostop_allin.log')
RUNS['pump_mayhem']=dict(kind='bitget',group='pump',label='MAYHEM sniper - buys at launch',state='sim_pump_mayhem.json',
                         trades='sim_pump_trades_mayhem.csv',log='sim_pump_mayhem.log')
for mc in ('5k','10k'):
    RUNS[f'pump_mayhem_{mc}']=dict(kind='bitget',group='pump',label=f'MAYHEM sniper - buys at ${mc} market cap',
                                   state=f'sim_pump_mayhem_{mc}.json',trades=f'sim_pump_trades_mayhem_{mc}.csv',log=f'sim_pump_mayhem_{mc}.log')
# any other pump.fun sniper you start (python pump_sim.py 20k nostop allin, mayhem 11k ...) shows up on the pump.fun page
# automatically - checked again every few seconds, so a new run appears without restarting the dashboard
import glob as _glob
import re as _re


def pump_label(suf):
    """'mayhem_11k_nostop_allin_holders20' -> readable label, or None if it isn't a pump_sim file name"""
    m=_re.fullmatch(r'(?:(mayhem|movers)_?)?(\d+(?:\.\d+)?k?)?(_nostop)?(?:_sl(\d+))?(?:_tp(\d+))?(?:_size(\d+(?:\.\d+)?))?(_allin)?(_fresh)?(_guard)?(?:_holders(\d+))?(?:_dev(\d+))?(?:_devsold(\d+))?(?:_top(\d+))?(?:_top20sum(\d+))?(?:_bundle(\d+))?(?:_jump(\d+))?(_sellheavy)?(?:_buyers(\d+))?(?:_hold(\d+))?(?:_age(\d+))?(?:_watch(\d+))?(_instant)?(?:_?(live))?',suf) or _re.fullmatch(r'(?:(mayhem|movers)_?)?(\d+(?:\.\d+)?k?)?(_nostop)?(?:_sl(\d+))?(?:_tp(\d+))?(?:_size(\d+(?:\.\d+)?))?(_allin)?(_fresh)?(_guard)?(?:_holders(\d+))?(?:_dev(\d+))?(?:_devsold(\d+))?(?:_top(\d+))?(?:_top20sum(\d+))?(?:_bundle(\d+))?(?:_jump(\d+))?(_sellheavy)?(?:_buyers(\d+))?(?:_hold(\d+))?(?:_age(\d+))?(?:_watch(\d+))?(_instant)?(?:_?(live))?','_'+suf)   # launch-mode files: no leading _
    if not m or not any(m.groups()):
        return None
    mh,mc,ns,sl,tp,sz,ai,fr,gd,hd,dv,ds,tq,ts,bd,jp,shv,byr,hl,ag,wt,ins,lv=m.groups()
    parts=[('LIVE (REAL MONEY) ' if lv else '')+('MAYHEM sniper' if mh=='mayhem' else 'MOVERS sniper' if mh=='movers' else 'Pump.fun sniper')+(f' - buys at ${mc} market cap' if mc else ' - buys from the Movers list' if mh=='movers' else ' - buys at launch')]
    if ns:
        parts.append('NO stop-loss')
    if sl:
        parts.append(f'-{sl}% stop-loss')
    if tp:
        parts.append(f'+{tp}% target')
    if sz:
        parts.append(f'${sz} per trade')
    if ai:
        parts.append('ALL-IN compounding')
    if fr:
        parts.append('fresh rise only')
    if gd:
        parts.append('mayhem guard')
    if hd:
        parts.append(f'{hd}+ holders')
    if dv:
        parts.append(f'dev holds max {dv}%')
    if ds:
        parts.append('buys only after the dev sold '+('everything' if ds=='100' else f'{ds}%+'))
    if tq:
        parts.append(f'no wallet holds over {tq}%')
    if ts:
        parts.append(f'top 20 wallets hold at most {ts}% together')
    if bd:
        parts.append(f'same-block wallet groups hold at most {bd}%')
    if jp:
        parts.append(f'no one-candle pumps over +{jp}%')
    if shv:
        parts.append('only when selling > buying (last 60s)')
    if byr:
        parts.append(f'{byr}+ buyers in last 60s')
    if hl:
        parts.append('NO time limit' if hl=='0' else f'sells after {hl}s')
    if ag:
        parts.append(f'coin {ag}s+ old')
    if wt:
        parts.append(f'watches each coin {wt} min')
    if ins:
        parts.append('instant buy')
    return ', '.join(parts)


def discover_pump():
    for f in _glob.glob(os.path.join(HERE,'state','sim_pump_*.json')):
        suf=os.path.basename(f)[len('sim_pump_'):-len('.json')]
        k=f'pump_{suf}'
        if k in RUNS:
            continue
        lab=pump_label(suf)
        if lab:
            RUNS[k]=dict(kind='bitget',group='pump',label=lab,state=f'sim_pump_{suf}.json',
                         trades=f'sim_pump_trades_{suf}.csv',log=f'sim_pump_{suf}.log')
            LIVE.setdefault(k,[])
    for f in _glob.glob(os.path.join(HERE,'state','sim_funding_hl*.json')):  # funding_sim.py paper funding-rate bots (Hyperliquid)
        suf=os.path.basename(f)[len('sim_funding'):-len('.json')]
        k='funding'+suf
        if k in RUNS:
            continue
        opts=suf[len('_hl'):].replace('_',' ').strip()
        RUNS[k]=dict(kind='bitget',fut=True,state=f'sim_funding{suf}.json',trades=f'sim_funding{suf}_trades.csv',
                     log=f'sim_funding{suf}.log',label='Funding-rate bot (Hyperliquid perps, paper)'+(f' - {opts}' if opts else ', up to 10x'))
        LIVE.setdefault(k,[])
    for f in _glob.glob(os.path.join(HERE,'state','sim_copy_*.json')):       # copy_sim.py paper copy-traders
        name=os.path.basename(f)[len('sim_copy_'):-len('.json')]
        k=f'copy_{name}'
        if k in RUNS:
            continue
        tpm=_re.search(r'_tp(\d+)',name)
        how=f', copies buys only, sells at +{tpm.group(1)}%' if tpm else ', copies buys and sells'
        RUNS[k]=dict(kind='bitget',group='pump',state=f'sim_copy_{name}.json',trades=f'sim_copy_trades_{name}.csv',
                     log=f'sim_copy_{name}.log',label=f'Copy-trade (paper) - follows wallet {name.split("_")[0]}...'+how)
        LIVE.setdefault(k,[])
    for f in _glob.glob(os.path.join(HERE,'state','sim_pump2_*.json')):      # pump_sim2.py launch snipers
        mode=os.path.basename(f)[len('sim_pump2_'):-len('.json')]
        k=f'pump2_{mode}'
        mm=_re.fullmatch(r'(asap|strict)(?:_tp(\d+(?:\.\d+)?))?(?:_sl(\d+(?:\.\d+)?))?',mode)
        if k in RUNS or not mm:
            continue
        RUNS[k]=dict(kind='bitget',group='pump',state=f'sim_pump2_{mode}.json',trades=f'sim_pump2_trades_{mode}.csv',
                     log=f'sim_pump2_{mode}.log',label='Launch sniper #2 - buys new coins immediately'
                     +(', only in candle 2-3' if mm.group(1)=='strict' else '')+f', +{mm.group(2) or 10}% target'
                     +(f', -{mm.group(3)}% stop-loss' if mm.group(3) else ', no stop-loss'))
        LIVE.setdefault(k,[])


LIVE={}
discover_pump()
RUNS['claude']=dict(kind='bitget',label='Claude trend bot (4h, Bitget spot)',state='sim_claude.json',
                    trades='sim_claude_trades.csv',log='sim_claude.log')
for _k in RUNS:
    LIVE.setdefault(_k,[])
LOCK=threading.Lock()


def p(name):
    return _path(name)              # csv/ logs/ state/ by file type (see paths.py)


def read_json(name):
    try:
        with open(p(name)) as f:
            return json.load(f)
    except Exception:
        return None


def read_csv(name):
    try:
        with open(p(name),newline='',encoding='utf-8',errors='replace') as f:
            return list(csv.DictReader(f))
    except Exception:
        return []


def tail(name,n=40):
    try:
        with open(p(name),'rb') as f:
            f.seek(0,2)
            size=f.tell()
            f.seek(max(0,size-20000))
            lines=f.read().decode('utf-8','replace').splitlines()
        return lines[-n:]
    except Exception:
        return []


def iso_to_ts(s):
    from datetime import datetime
    try:
        return datetime.fromisoformat(s).timestamp()
    except Exception:
        return None


def snapshot(key):
    """everything the page needs for one run"""
    r=RUNS[key]
    st=read_json(r['state']) or {}
    rows=read_csv(r['trades'])
    cap=float(st.get('cap',100) or 100)
    trades=[]
    for x in rows:
        if r['kind']=='bitget':
            t1=iso_to_ts(x.get('t_exit',''))
            mint=x.get('mint') or ((x.get(None) or [''])[0] if r.get('group')=='pump' else '')
            trades.append(dict(t=t1,sym=x['sym'],mint=mint,side='Short' if x.get('side')=='short' else 'Long',
                               entry=float(x['entry']),exit=float(x['exit']),size=float(x['size_usdt']),
                               net=float(x['net_pct']),pnl=float(x['pnl']),why=x['why']))
        else:
            # Alpaca bots log P&L BEFORE fees. Alpaca crypto fees: 0.15% maker (limit buy, target sell), 0.25% taker
            # (market sells on stop / time exit). The buy fee comes out of the coins received, so the coins actually
            # bought cost qty / (1 - 0.15%) x entry; the sell fee comes out of the dollars received.
            t1=iso_to_ts(x.get('t1',''))
            e,xx,q=float(x['entry']),float(x['exit']),float(x['qty'])
            sell_fee=ALP_MAKER if x['why']=='tp' else ALP_TAKER
            cost=q*e/(1-ALP_MAKER)
            pnl=q*xx*(1-sell_fee)-cost
            trades.append(dict(t=t1,sym=x['sym'],side='Long',entry=e,exit=xx,size=cost,net=pnl/cost*100,pnl=pnl,why=x['why']))
    trades=[t for t in trades if t['t']]
    trades.sort(key=lambda t:t['t'])
    if r['kind']=='bitget':
        realized=cap+float(st.get('pnl',0) or 0)
    else:
        realized=cap+sum(t['pnl'] for t in trades)
    opn=[]
    unreal=0.0
    for c,t in (st.get('trades') or {}).items():
        stage=t.get('stage','?')
        e=t.get('e',t.get('entry'))
        mark=t.get('mark')
        size=t.get('size') or ((t.get('qty') or 0)*(e or 0))
        u=None
        short=t.get('side')=='short'
        if stage=='open' and e and mark and size:
            fee=0.0006 if r.get('fut') else EXIT_FEE
            move=(e-mark*(1+fee))/e if short else mark*(1-fee)/e-1
            u=size*float(t.get('lev',1) or 1)*(move-float(t.get('fund',0) or 0))
            unreal+=u
        since=t.get('fill_ts') or t.get('tfill') or t.get('ts')
        opn.append(dict(key=c,force=bool(t.get('force')),stuck=bool(t.get('stuck')),
                        sym=(t.get('sym') or c)+(' - ON PUMPSWAP: SELL IN PHANTOM' if t.get('stuck') else ''),side='Short' if short else 'Long',stage=stage,entry=e,mark=mark,size=size,stop=t.get('stop'),tp=t.get('tp'),
                        upnl=u,upct=(u/size*100) if u is not None and size else None,since=since,lim=t.get('lim')))
    curve=[]
    eq=cap
    start=trades[0]['t']-60 if trades else None
    if start:
        curve.append([start,cap])
    for t in trades:
        eq+=t['pnl']
        curve.append([t['t'],round(eq,4)])
    wins=[t for t in trades if t['pnl']>0]
    gw=sum(t['pnl'] for t in trades if t['pnl']>0)
    gl=-sum(t['pnl'] for t in trades if t['pnl']<=0)
    peak,mdd=cap,0.0
    for _,v in curve:
        peak=max(peak,v)
        mdd=min(mdd,(v-peak)/peak*100)
    stats=dict(capital=cap,realized=round(realized,4),live=round(realized+unreal,4),unreal=round(unreal,4),n=len(trades),
               pf=(gw/gl if gl>0 else (None if not trades else 99)),mdd=mdd,last=trades[-1]['t'] if trades else None,
               pnl=round(realized-cap,4),avg_usd=(sum(t['pnl'] for t in trades)/len(trades)) if trades else None,
               win=(len(wins)/len(trades)*100) if trades else None,
               avg=(sum(t['net'] for t in trades)/len(trades)) if trades else None,
               best=max((t['pnl'] for t in trades),default=None),worst=min((t['pnl'] for t in trades),default=None),
               exits={k:sum(1 for t in trades if (t['why'] or '').split(' ')[0] in ((k,'target') if k=='tp' else (k,))) for k in ('tp','stop','time')},
               rugs=sum(1 for t in trades if t['net']<=-50))
    return dict(key=key,label=r['label'],kind=r['kind'],stats=stats,curve=curve,open=opn,
                paused=bool(st.get('paused')),kill_base=float(st.get('kill_base',cap) or cap),
                trades=list(reversed(trades[-300:])),log=tail(r['log']),now=time.time(),
                note=('P&L is net of the pump.fun trading fee, Solana network fees and price impact (simulated, paper only).' if r.get('group')=='pump'
                      else 'P&L is net of Bitget futures fees and funding (simulated). Size = margin; with leverage the position is larger.' if r.get('fut')
                      else 'P&L is net of Bitget fees (simulated).' if r['kind']=='bitget'
                      else 'P&L is after Alpaca fees (0.15% on limit orders, 0.25% on market sells), computed from the fill prices.'))


def alerts():
    """live coins the bot can't sell (finished the bonding curve -> PumpSwap): you have to sell them in Phantom"""
    out=[]
    for fp in _glob.glob(p('sim_pump_x.json').replace('sim_pump_x.json','sim_pump*.json')):
        try:
            st=json.load(open(fp,encoding='utf-8'))
        except Exception:
            continue
        name=os.path.basename(fp)
        for m,t in (st.get('trades') or {}).items():
            if t.get('stuck'):
                out.append(dict(file=name,run=name[:-5],sym=t.get('sym') or m,mint=t.get('mint') or m,size=t.get('size'),
                                since=t.get('stuck_ts') or t.get('fill_ts'),live=bool(t.get('live'))))
    return out


def _mtime(name):
    """last-changed time of a bot file, 0 if it is missing (it can vanish at any moment, e.g. Delete moves it)"""
    try:
        return os.path.getmtime(p(name))
    except OSError:
        return 0


def available(group=None):
    """runs that have files; group='pump' -> pump.fun snipers only, group='main' -> everything else"""
    return [dict(key=k,label=r['label'],mtime=max(_mtime(f) for f in (r['state'],r['trades'],r['log'])))
            for k,r in list(RUNS.items()) if (os.path.exists(p(r['state'])) or os.path.exists(p(r['trades'])))
            and (group is None or r.get('group','main')==group)]


PROOF_N=100   # trades a bot needs before its results mean much


def open_logs():
    """normalized paths of every log file a python process has open right now (= bots that are running), or None if unknown"""
    try:
        import psutil
        out=set()
        for pr in psutil.process_iter(['name']):
            try:
                if 'python' in (pr.info['name'] or '').lower() and pr.pid!=os.getpid():
                    out.update(os.path.normcase(f.path) for f in pr.open_files() if f.path.lower().endswith('.log'))
            except Exception:
                continue
        return out
    except Exception:
        return None


OPEN_LOGS={'set':None,'t':0}     # refreshed by the sampler thread every ~5 s


def refresh_open_logs():
    s=open_logs()
    if s is not None:
        OPEN_LOGS.update(set=s,t=time.time())


def leaderboard(group=None):
    rows=[]
    live_logs=OPEN_LOGS['set'] if time.time()-OPEN_LOGS['t']<20 else open_logs()
    for a in available(group):
        k=a['key']
        try:
            s=snapshot(k)['stats']
        except Exception:
            continue
        r=RUNS[k]
        logf=p(r['log'])
        lm=_mtime(r['log'])
        age=time.time()-lm if lm else None
        beat=(read_json(r['state']) or {}).get('beat')
        if beat:                                     # bots that write a heartbeat (the 4h trend bot logs only hourly)
            age=time.time()-float(beat)
        limit=180
        n=s['n']
        if n==0:
            proof='no trades yet'
        elif n<PROOF_N:
            proof=f'{n}/{PROOF_N} trades - too early'
        elif s['avg']>0 and (s['pf'] or 0)>1:
            proof='PASSING so far (keep testing)'
        else:
            proof='FAILING: loses on average'
        rows.append(dict(key=k,label=r['label'],n=n,win=s['win'],avg=s['avg'],avg_usd=s['avg_usd'],pnl=s['pnl'],
                         live=s['live'],ret=(s['live']/s['capital']-1)*100,pf=s['pf'] if n else None,mdd=s['mdd'],
                         last=s['last'],running=(os.path.normcase(os.path.abspath(logf)) in live_logs) if live_logs is not None else (age is not None and age<limit),paused=bool((read_json(r['state']) or {}).get('paused')),
                         rerun=(lambda c:' '.join(['python',c[0]]+c[1]) if c else None)(rerun_cmd(k)),proof=proof,rugs=s['rugs'],exits=s['exits'],
                         open=len([1 for _ in (read_json(r['state']) or {}).get('trades',{})])))
    rows.sort(key=lambda x:(-(x['pnl'] or 0)))
    return rows


def eqfile(key):
    return p(f'{key}_equity.csv')


def sampler():
    for k in RUNS:   # reload history written by earlier dashboard sessions
        try:
            with open(eqfile(k)) as f:
                LIVE[k]=[[float(a),float(b)] for a,b in (l.strip().split(',') for l in f if l.strip())][-20000:]
        except Exception:
            pass
    last_write={}
    while True:
        try:
            discover_pump()                  # pick up pump sims started after the dashboard
        except Exception:
            pass
        try:
            runs=available()
        except Exception:
            runs=[]
        for a in runs:                       # one bad/vanishing bot must never stop this thread (it feeds the charts)
            k=a['key']
            try:
                s=snapshot(k)['stats']
                now=time.time()
                with LOCK:
                    LIVE.setdefault(k,[]).append([now,s['live']])
                    LIVE[k]=LIVE[k][-20000:]
                if now-last_write.get(k,0)>=15 and (os.path.exists(p(RUNS[k]['state'])) or os.path.exists(p(RUNS[k]['trades']))):
                    last_write[k]=now        # (skip a bot that was just deleted, so its chart file isn't recreated)
                    with open(eqfile(k),'a') as f:
                        f.write(f'{now:.0f},{s["live"]:.4f}\n')
            except Exception:
                continue
        try:
            refresh_open_logs()
        except Exception:
            pass
        time.sleep(5)


# ---------- launcher: start bots from the dashboard (the "Start a bot" card) ----------
import sys as _sys
import subprocess as _sp
EXCHANGE_PRESETS=[
    ('bot','bot.py',[],'Alpaca paper - 15m capitulation scalp, rare trades'),
    ('bot_fast','bot.py',['fast'],'Alpaca paper - 1m dip scalp, +0.7% / -1%, 30 min'),
    ('bot_hf','bot.py',['hf'],'Alpaca paper - 1m loose dip scalp on ~32 coins, +0.5% / -0.6%, 10 min'),
    ('bitget','bitget_sim.py',[],'Bitget spot - 15m capitulation scalp, 8 big coins'),
    ('bitget_fast','bitget_sim.py',['fast'],'Bitget spot - 1m dip scalp'),
    ('bitget_hf','bitget_sim.py',['hf'],'Bitget spot - 1m loose dip scalp, top coins by volume'),
    ('bitget_high','bitget_sim.py',['high'],'Bitget spot - 1m dips on any coin with $100k+/day, +3% / -2%, 30 min'),
    ('bitget_high_fut','bitget_sim.py',['high','futures'],'Bitget futures - same as high, long + short'),
    ('memeA','bitget_sim.py',['memeA'],'Meme A - 50 most volatile coins, +2% / -2% stop, 30 min'),
    ('memeB','bitget_sim.py',['memeB'],'Meme B - +2% target, no stop, 4 h'),
    ('memeC','bitget_sim.py',['memeC'],'Meme C - +2% target, no stop, hold until hit'),
    ('memeD','memeD_sim.py',[],'Meme D - sell + rebuy with the full balance every 60 s'),
    ('memeE','memeD_sim.py',['E'],'Meme E - same, every 30 s'),
    ('memeF','memeD_sim.py',['F'],'Meme F - same, every 15 s'),
    ('claude','claude_sim.py',[],'Claude trend bot - 4h trend following on 8 big coins'),
]


def pump_args(f):
    """dashboard form -> pump_sim.py arguments (validated; raises ValueError with a readable message)"""
    a=[]
    if f.get('mayhem') and f.get('movers'):
        raise ValueError('choose Mayhem or Movers coins, not both')
    if f.get('mayhem'):
        a.append('mayhem')
    elif f.get('movers'):
        a.append('movers')
    mc=str(f.get('mcap') or '').strip().lower().replace('$','').replace(',','')
    if mc:
        if not _re.fullmatch(r'\d{1,7}(\.\d{1,2})?k?',mc):
            raise ValueError('market cap must look like 20k or 15000')
        a.append(mc)
    stop=str(f.get('stop') or 'default')
    if stop=='none':
        a.append('nostop')
    elif stop!='default':
        if not stop.isdigit() or not 0<int(stop)<100:
            raise ValueError('stop-loss % must be a whole number from 1 to 99')
        if int(stop)!=30:
            a.append(f'sl{int(stop)}')
    tp=str(f.get('tp') or '10').strip()
    if not tp.isdigit() or not 0<int(tp)<1000:
        raise ValueError('target % must be a whole number from 1 to 999')
    if int(tp)!=10:
        a.append(f'tp{int(tp)}')
    live=bool(f.get('live'))
    if live:
        if f.get('confirm_live') is not True:
            raise ValueError('LIVE start was not confirmed')
        from dotenv import dotenv_values
        if not (dotenv_values(os.path.join(HERE,'.env')).get('PUMP_WALLET_KEY') or '').strip():
            raise ValueError('LIVE needs a wallet: put PUMP_WALLET_KEY=<private key of a NEW Phantom account> in .env first')
    sz=str(f.get('size') or '').strip().replace('$','')
    if sz and not f.get('allin'):
        try:
            v=float(sz)
        except ValueError:
            raise ValueError('trade size must be a dollar amount like 10 or 2.5')
        if not 0<v<=1e6:
            raise ValueError('trade size must be more than $0')
        if v!=(5 if live else 2):          # (defaults: $2 paper, $5 live)
            a.append(f'size{v:g}')
    if f.get('allin'):
        a.append('allin')
    if f.get('fresh') and mc:
        a.append('fresh')
    if f.get('guard') and f.get('mayhem'):
        a.append('guard')
    h=str(f.get('holders') or '0').strip()
    if not h.isdigit() or int(h)>10000:
        raise ValueError('min holders must be a whole number')
    if int(h)>0:
        a.append(f'holders{int(h)}')
    dv=str(f.get('dev') or '0').strip()
    if not dv.isdigit() or int(dv)>99:
        raise ValueError('max dev holding must be a whole number of % (0-99, 0 = off)')
    if int(dv)>0:
        a.append(f'dev{int(dv)}')
    jp=str(f.get('jump') or '0').strip()
    if not jp.isdigit() or int(jp)>1000:
        raise ValueError('max one-candle jump must be a whole number of % (0-1000, 0 = off)')
    if int(jp)>0 and mc:
        a.append(f'jump{int(jp)}')
    ag=str(f.get('age') or '0').strip()
    if not ag.isdigit() or int(ag)>3600:
        raise ValueError('min coin age must be a whole number of seconds (0-3600)')
    if int(ag)>0 and mc:
        a.append(f'age{int(ag)}')
    if f.get('instant') and mc:
        a.append('instant')
    mx=str(f.get('maxpos') or '').strip()
    if mx:
        if not mx.isdigit() or not 0<int(mx)<=1000:
            raise ValueError('max open trades must be a whole number from 1 to 1000')
        if not f.get('allin'):
            a.append(f'max{int(mx)}')
    bg=str(f.get('budget') or '').strip().replace('$','')
    if bg:
        try:
            v=float(bg)
        except ValueError:
            raise ValueError('budget must be a dollar amount like 20')
        if not 0<v<=1e6:
            raise ValueError('budget must be more than $0')
        a.append(f'budget{v:g}')
    if live:
        a.append('live')
    return a


def running_bots():
    """[(script, [args])] for every bot python process on this computer"""
    import psutil
    out=[]
    for pr in psutil.process_iter(['name','cmdline']):
        try:
            c=pr.info['cmdline'] or []
            if not c or 'python' not in os.path.basename(c[0]).lower():
                continue
            for i,x in enumerate(c[1:],1):
                b=os.path.basename(x).lower()
                if b.endswith('.py'):
                    out.append((b,[y.lower() for y in c[i+1:]]))
                    break
        except Exception:
            continue
    return out


def bot_processes(key):
    """the python process(es) running this bot: found by its log file, which every bot keeps open while it runs"""
    import psutil
    logf=os.path.normcase(os.path.abspath(p(RUNS[key]['log'])))
    out=[]
    for pr in psutil.process_iter(['name']):
        try:
            if 'python' not in (pr.info['name'] or '').lower() or pr.pid==os.getpid():
                continue
            if any(os.path.normcase(f.path)==logf for f in pr.open_files()):
                out.append(pr)
        except Exception:
            continue
    return out


def stop_bot(key):
    """stop a running bot (like Ctrl+C: its open trades stay saved in its state file and resume on restart)"""
    import psutil
    procs=bot_processes(key)
    if not procs:
        return False,'not running (nothing to stop)'
    for pr in procs:
        try:
            par=pr.parent()
            pr.terminate()
            pr.wait(5)
            # close the PowerShell window too, but only one the dashboard's Run button opened
            if par and 'powershell' in par.name().lower() and 'RawUI.WindowTitle' in ' '.join(par.cmdline()):
                par.terminate()
        except psutil.NoSuchProcess:
            pass
        except Exception as e:
            return False,f'could not stop: {e}'
    refresh_open_logs()              # so the leaderboard shows it stopped right away
    return True,f'stopped: {RUNS[key]["label"]}'


def delete_bot(key):
    """remove a STOPPED bot from the dashboard: its state, trades, log and chart history are moved to deleted/<time>_<bot>/
    (not erased - move them back to restore it, or empty the deleted folder to get rid of them for good)"""
    import shutil
    if bot_processes(key):
        return False,'it is running - press Stop first'
    r=RUNS[key]
    names=[r['state'],r['trades'],r['log'],f'{key}_equity.csv',r['state'][:-5]+'.sell',r['state'][:-5]+'.continue']
    files=[p(n) for n in names if os.path.exists(p(n))]
    if not files:
        return False,'no files found for this bot'
    dest=os.path.join(HERE,'deleted',time.strftime('%Y%m%d_%H%M%S')+'_'+key)
    os.makedirs(dest,exist_ok=True)
    for f in files:
        shutil.move(f,os.path.join(dest,os.path.basename(f)))
    with LOCK:
        LIVE[key]=[]
    return True,f'deleted: {r["label"]} ({len(files)} files moved to deleted/{os.path.basename(dest)})'


def launch(script,args):
    """start one bot in its own PowerShell window (stays open if the bot crashes, so you can read why)"""
    cmd=' '.join(['python',script]+args)
    for sc,ar in running_bots():
        if sc==script and (sorted(ar)==sorted([x.lower() for x in args]) if script=='pump_sim.py' else ar==[x.lower() for x in args]):
            return False,f'already running: {cmd}'
        if script=='bot.py' and sc=='bot.py':
            return False,'an Alpaca bot is already running - run only one at a time (they share one paper account)'
    title=cmd.replace("'","")
    ps=(f"$host.ui.RawUI.WindowTitle='{title}'; Set-Location -LiteralPath '{HERE}'; "
        f"& '{_sys.executable}' {script} {' '.join(args)}")
    _sp.Popen(['powershell','-NoExit','-NoProfile','-Command',ps],cwd=HERE,creationflags=getattr(_sp,'CREATE_NEW_CONSOLE',0))
    return True,f'started in a new window: {cmd}'


# leaderboard run key -> the command that runs it (for the Rerun button)
RUN_TO_PRESET={'alpaca':'bot','alpaca_fast':'bot_fast','alpaca_hf':'bot_hf','bitget':'bitget','bitget_fast':'bitget_fast',
               'bitget_hf':'bitget_hf','bitget_high':'bitget_high','bitget_fut_high':'bitget_high_fut','memeA':'memeA',
               'memeB':'memeB','memeC':'memeC','memeD':'memeD','memeE':'memeE','memeF':'memeF','claude':'claude'}


def rerun_cmd(key):
    """(script, args) that starts this run again with the same settings and files, or None if unknown"""
    if key in RUN_TO_PRESET:
        pr=[x for x in EXCHANGE_PRESETS if x[0]==RUN_TO_PRESET[key]]
        return (pr[0][1],list(pr[0][2])) if pr else None
    if key=='pump':
        return ('pump_sim.py',[])
    if key=='pump_mayhem':
        return ('pump_sim.py',['mayhem'])
    m2=_re.fullmatch(r'pump2_(asap|strict)(?:_tp(\d+(?:\.\d+)?))?(?:_sl(\d+(?:\.\d+)?))?',key)
    if m2:
        return ('pump_sim2.py',(['strict'] if m2.group(1)=='strict' else [])+([f'tp{m2.group(2)}'] if m2.group(2) else [])
                +([f'sl{m2.group(3)}'] if m2.group(3) else []))
    if not key.startswith('pump_'):
        return None
    m=_re.fullmatch(r'(?:(mayhem|movers)_?)?(\d+(?:\.\d+)?k?)?(_nostop)?(?:_sl(\d+))?(?:_tp(\d+))?(?:_size(\d+(?:\.\d+)?))?(_allin)?(_fresh)?(_guard)?(?:_holders(\d+))?(?:_dev(\d+))?(?:_devsold(\d+))?(?:_top(\d+))?(?:_top20sum(\d+))?(?:_bundle(\d+))?(?:_jump(\d+))?(_sellheavy)?(?:_buyers(\d+))?(?:_hold(\d+))?(?:_age(\d+))?(?:_watch(\d+))?(_instant)?(?:_?(live))?',key[5:]) or _re.fullmatch(r'(?:(mayhem|movers)_?)?(\d+(?:\.\d+)?k?)?(_nostop)?(?:_sl(\d+))?(?:_tp(\d+))?(?:_size(\d+(?:\.\d+)?))?(_allin)?(_fresh)?(_guard)?(?:_holders(\d+))?(?:_dev(\d+))?(?:_devsold(\d+))?(?:_top(\d+))?(?:_top20sum(\d+))?(?:_bundle(\d+))?(?:_jump(\d+))?(_sellheavy)?(?:_buyers(\d+))?(?:_hold(\d+))?(?:_age(\d+))?(?:_watch(\d+))?(_instant)?(?:_?(live))?','_'+key[5:])   # launch-mode files: no leading _
    if not m or not any(m.groups()):
        return None
    mh,mc,ns,sl,tp,sz,ai,fr,gd,hd,dv,ds,tq,ts,bd,jp,shv,byr,hl,ag,wt,ins,lv=m.groups()
    a=([mh] if mh else [])+([mc] if mc else [])+(['nostop'] if ns else [])+([f'sl{sl}'] if sl else [])+([f'tp{tp}'] if tp else [])
    a+=([f'size{sz}'] if sz else [])+(['allin'] if ai else [])+(['fresh'] if fr else [])+(['guard'] if gd else [])+([f'holders{hd}'] if hd else [])+([f'dev{dv}'] if dv else [])+([f'devsold{ds}'] if ds else [])+([f'top{tq}'] if tq else [])+([f'top20sum{ts}'] if ts else [])+([f'bundle{bd}'] if bd else [])+([f'jump{jp}'] if jp else [])+(['sellheavy'] if shv else [])+([f'buyers{byr}'] if byr else [])+([f'hold{hl}'] if hl else [])+([f'age{ag}'] if ag else [])+([f'watch{wt}'] if wt else [])+(['instant'] if ins else [])+(['live'] if lv else [])
    return ('pump_sim.py',a)


class H(BaseHTTPRequestHandler):
    def log_message(self,*a):
        pass

    def send(self,code,body,ctype):
        b=body.encode() if isinstance(body,str) else body
        self.send_response(code)
        self.send_header('Content-Type',ctype)
        self.send_header('Cache-Control','no-store')
        self.send_header('Content-Length',str(len(b)))
        try:
            self.end_headers()
            self.wfile.write(b)
        except (ConnectionAbortedError,ConnectionResetError,BrokenPipeError):
            pass                     # the browser closed the request (page refreshed / tab switched) - nothing to do

    def do_GET(self):
        u=urlparse(self.path)
        q=parse_qs(u.query)
        group=(q.get('group') or [None])[0]
        if group not in ('main','pump'):
            group=None
        if u.path in ('/','/pump','/pump/'):
            from dotenv import dotenv_values
            try:
                bud=f"{float(dotenv_values(os.path.join(HERE,'.env')).get('PUMP_LIVE_BUDGET') or 20):g}"
            except ValueError:
                bud='20'
            return self.send(200,PAGE.replace('__BUDGET__',bud),'text/html; charset=utf-8')
        if u.path in ('/whales','/whales/'):
            return self.send(200,WHALE_PAGE,'text/html; charset=utf-8')
        if u.path in ('/split','/split/'):
            return self.send(200,SPLIT_PAGE,'text/html; charset=utf-8')
        if u.path=='/api/split':
            return self.send(200,json.dumps(split_dash.overview()),'application/json')
        if u.path=='/api/split/run':
            d=split_dash.run((q.get('name') or [''])[0])
            if d is None:
                return self.send(404,'{"error":"unknown run"}','application/json')
            return self.send(200,json.dumps(d),'application/json')
        if u.path=='/api/alerts':
            return self.send(200,json.dumps(alerts()),'application/json')
        if u.path=='/api/whales':
            return self.send(200,json.dumps(whale_dash.overview()),'application/json')
        if u.path=='/api/whales/file':
            rows=whale_dash.read_file((q.get('f') or [''])[0])
            if rows is None:
                return self.send(404,'{"error":"unknown file"}','application/json')
            return self.send(200,json.dumps(rows),'application/json')
        if u.path=='/favicon.ico':
            return self.send(204,b'','image/x-icon')
        if u.path=='/api/leaderboard':
            return self.send(200,json.dumps(dict(rows=leaderboard(group),now=time.time(),proof_n=PROOF_N)),'application/json')
        if u.path=='/api/presets':
            return self.send(200,json.dumps([dict(id=i,cmd=' '.join(['python',sc]+ar),desc=d) for i,sc,ar,d in EXCHANGE_PRESETS]),'application/json')
        if u.path=='/api/runs':
            return self.send(200,json.dumps(sorted(available(group),key=lambda a:-a['mtime'])),'application/json')
        if u.path=='/api/data':
            k=(q.get('run') or [''])[0]
            if k not in RUNS:
                return self.send(404,'{"error":"unknown run"}','application/json')
            d=snapshot(k)
            # a bot that was reset (its files deleted and recreated) must not show the old run's live line
            sf=p(RUNS[k]['state'])
            try:
                born=os.path.getctime(sf)-5
            except OSError:
                born=0
            with LOCK:
                d['live']=[pt for pt in LIVE.get(k,[]) if pt[0]>=born]
            return self.send(200,json.dumps(d),'application/json')
        self.send(404,'not found','text/plain')

    def do_POST(self):
        u=urlparse(self.path)
        if u.path not in ('/api/sell','/api/continue','/api/launch','/api/stop','/api/rerun','/api/delete','/api/whales/run'):
            return self.send(404,'not found','text/plain')
        # only the dashboard page itself may press the button (blocks other websites from posting here)
        origin=self.headers.get('Origin','')
        if origin and urlparse(origin).netloc!=self.headers.get('Host',''):
            return self.send(403,'{"error":"wrong origin"}','application/json')
        if 'application/json' not in (self.headers.get('Content-Type') or ''):
            return self.send(415,'{"error":"json only"}','application/json')
        try:
            n=min(int(self.headers.get('Content-Length') or 0),10000)
            req=json.loads(self.rfile.read(n) or b'{}')
        except Exception:
            return self.send(400,'{"error":"bad request"}','application/json')
        if u.path=='/api/whales/run':
            try:
                ok,msg=launch('whale_find.py',whale_dash.run_args(req))
            except (ValueError,TypeError) as e:
                ok,msg=False,str(e)
            except Exception as e:
                ok,msg=False,f'could not start: {e}'
            return self.send(200 if ok else 409,json.dumps(dict(ok=ok,msg=msg)),'application/json')
        if u.path=='/api/delete':
            k=req.get('run')
            if k not in RUNS:
                return self.send(404,json.dumps(dict(ok=False,msg='unknown bot')),'application/json')
            try:
                ok,msg=delete_bot(k)
            except Exception as e:
                ok,msg=False,f'could not delete: {e}'
            return self.send(200 if ok else 409,json.dumps(dict(ok=ok,msg=msg)),'application/json')
        if u.path=='/api/rerun':
            k=req.get('run')
            c=rerun_cmd(k) if k in RUNS else None
            if c and 'live' in c[1] and req.get('confirm_live') is not True:
                return self.send(409,json.dumps(dict(ok=False,msg='LIVE restart was not confirmed')),'application/json')
            if not c:
                return self.send(404,json.dumps(dict(ok=False,msg='cannot work out how to start this bot - use Start a bot')),'application/json')
            try:
                ok,msg=launch(*c)
            except Exception as e:
                ok,msg=False,f'could not start: {e}'
            return self.send(200 if ok else 409,json.dumps(dict(ok=ok,msg=msg)),'application/json')
        if u.path=='/api/stop':
            k=req.get('run')
            if k not in RUNS:
                return self.send(404,json.dumps(dict(ok=False,msg='unknown bot')),'application/json')
            ok,msg=stop_bot(k)
            return self.send(200 if ok else 409,json.dumps(dict(ok=ok,msg=msg)),'application/json')
        if u.path=='/api/launch':
            try:
                if req.get('kind')=='pump':
                    script,args='pump_sim.py',pump_args(req)
                else:
                    pr=[x for x in EXCHANGE_PRESETS if x[0]==req.get('preset')]
                    if not pr:
                        raise ValueError('unknown bot')
                    script,args=pr[0][1],list(pr[0][2])
                ok,msg=launch(script,args)
            except ValueError as e:
                ok,msg=False,str(e)
            except Exception as e:
                ok,msg=False,f'could not start: {e}'
            return self.send(200 if ok else 409,json.dumps(dict(ok=ok,msg=msg)),'application/json')
        k=req.get('run')
        if k not in RUNS or RUNS[k].get('group')!='pump':
            return self.send(404,'{"error":"unknown pump run"}','application/json')
        if u.path=='/api/continue':
            with open(p(RUNS[k]['state'][:-5]+'.continue'),'w') as f:
                json.dump(dict(t=time.time()),f)
            return self.send(200,json.dumps(dict(ok=True)),'application/json')
        out=dict(all=bool(req.get('all')),mints=[str(m) for m in (req.get('mints') or [])][:100],t=time.time())
        with open(p(RUNS[k]['state'][:-5]+'.sell'),'w') as f:
            json.dump(out,f)
        return self.send(200,json.dumps(dict(ok=True)),'application/json')


PAGE=r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>cryptobot dashboard</title>
<style>
.viz-root{color-scheme:dark;--page:#0b0b0b;--surface-1:#191919;--text-primary:#efefef;
 --text-secondary:#9c9c9c;--grid:#303030;--axis:#474747;--border:rgba(255,255,255,0.10);--series-1:#338ced;--series-2:#e76624;--up:#53c556;--down:#eb6263;--wash:rgba(51,140,237,0.12)}
html{color-scheme:dark;background:#0b0b0b}
*{box-sizing:border-box}
body{margin:0;font-family:system-ui,-apple-system,"Segoe UI",sans-serif;background:var(--page);color:var(--text-primary)}
.viz-root{min-height:100vh;background:var(--page);padding:20px 24px 40px;max-width:1240px;margin:0 auto}
header{display:flex;align-items:baseline;gap:16px;flex-wrap:wrap;margin-bottom:16px}
h1{font-size:18px;font-weight:600;margin:0}
.sub{color:var(--text-secondary);font-size:13px}
.filters{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin-bottom:16px}
select,button{font:inherit;font-size:13px;color:var(--text-primary);background:var(--surface-1);border:1px solid var(--border);border-radius:6px;padding:6px 10px}
.seg{display:inline-flex;border:1px solid var(--border);border-radius:6px;overflow:hidden}
.seg button{border:0;border-radius:0;padding:6px 12px;background:var(--surface-1);cursor:pointer}
.seg button[aria-pressed="true"]{font-weight:600;background:var(--wash)}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;margin-bottom:16px}
.tile{background:var(--surface-1);border:1px solid var(--border);border-radius:10px;padding:14px 16px}
.tile .k{font-size:12px;color:var(--text-secondary);margin-bottom:6px}
.tile .v{font-size:26px;font-weight:600;line-height:1.1}
.tile .d{font-size:12px;color:var(--text-secondary);margin-top:4px}
.card{background:var(--surface-1);border:1px solid var(--border);border-radius:10px;padding:16px;margin-bottom:16px}
.card h2{font-size:14px;font-weight:600;margin:0 0 4px}
.legend{display:flex;gap:16px;font-size:12px;color:var(--text-secondary);margin:6px 0 8px;flex-wrap:wrap}
.legend span{display:inline-flex;align-items:center;gap:6px}
.legend i{display:inline-block;width:16px;height:0;border-top:2px solid}
#chart{position:relative;height:300px}
#chart svg{display:block;width:100%;height:100%}
.tip{position:absolute;pointer-events:none;background:var(--surface-1);border:1px solid var(--border);border-radius:8px;padding:8px 10px;font-size:12px;
 box-shadow:0 4px 14px rgba(0,0,0,.5);display:none;white-space:nowrap;z-index:2}
.tip .t{color:var(--text-secondary);margin-bottom:4px}
.tip .row{display:flex;align-items:center;gap:8px}
.tip .row b{font-size:13px}
.tip .row i{display:inline-block;width:12px;border-top:2px solid}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:16px}
@media (max-width:900px){.grid2{grid-template-columns:1fr}}
table{width:100%;border-collapse:collapse;font-size:12.5px}
th{text-align:left;font-weight:500;color:var(--text-secondary);padding:6px 8px;border-bottom:1px solid var(--grid)}
td{padding:6px 8px;border-bottom:1px solid var(--grid);font-variant-numeric:tabular-nums;white-space:nowrap}
td.r,th.r{text-align:right}
.up{color:var(--up)}.down{color:var(--down)}
td.side{font-weight:600;font-size:12px;color:var(--text-primary)}
.scroll{max-height:360px;overflow:auto}
pre{margin:0;font:12px/1.5 ui-monospace,Consolas,monospace;color:var(--text-secondary);white-space:pre-wrap;word-break:break-word;max-height:300px;overflow:auto}
.empty{color:var(--text-secondary);font-size:13px;padding:8px 0}
.stale{opacity:.55;transition:opacity .2s}
.note{font-size:12px;color:var(--text-secondary);margin-top:8px}
.tabs{display:inline-flex;gap:4px;border:1px solid var(--border);border-radius:8px;padding:3px;background:var(--surface-1)}
.tabs a{font-size:13px;color:var(--text-secondary);text-decoration:none;padding:5px 12px;border-radius:6px}
.tabs a[aria-current="page"]{color:var(--text-primary);font-weight:600;background:var(--wash)}
.tabs a:hover{color:var(--text-primary)}
#lb tbody tr{cursor:pointer}
#lb tbody tr:hover{background:var(--wash)}
#lb tbody tr.sel{background:var(--wash);font-weight:600}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px;vertical-align:middle}
.dot.on{background:#0aac23}.dot.off{background:var(--axis)}
td.rank{color:var(--text-secondary)}
.cardhead{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:4px}
.cardhead h2{margin:0}
button.sell{background:var(--down);color:#fff;border-color:var(--down);font-weight:600;cursor:pointer;padding:4px 10px}
.killcard{border-color:var(--down)}
[hidden]{display:none!important}
.lrow{display:flex;flex-wrap:wrap;gap:12px;align-items:center;margin-top:10px;font-size:13px}
.lrow label{display:inline-flex;align-items:center;gap:6px;color:var(--text-secondary)}
.lrow input{font:inherit;font-size:13px;color:var(--text-primary);background:var(--surface-1);border:1px solid var(--border);border-radius:6px;padding:6px 8px}
.lrow input[type=checkbox]{padding:0}
.lrow code{font:12.5px ui-monospace,Consolas,monospace;background:var(--wash);padding:6px 10px;border-radius:6px}
button.cont{background:var(--up);color:#fff;border-color:var(--up);font-weight:600;cursor:pointer;padding:6px 12px}
button.cont:disabled{opacity:.6;cursor:default}
label.livechk{color:var(--down);font-weight:600}
button.cont.livego{background:var(--down);border-color:var(--down)}
button.stopbtn{margin-left:8px;padding:2px 8px;font-size:12px;cursor:pointer;color:var(--down);border-color:var(--down);background:transparent}
button.stopbtn:disabled{opacity:.6;cursor:default}
button.rerunbtn{margin-left:8px;padding:2px 8px;font-size:12px;cursor:pointer;color:var(--up);border-color:var(--up);background:transparent}
button.rerunbtn:disabled{opacity:.6;cursor:default}
a.coinlink{color:var(--series-1);text-decoration:none;font-weight:500}
a.coinlink:hover{text-decoration:underline}
button.delbtn{margin-left:6px;padding:2px 8px;font-size:12px;cursor:pointer;color:var(--text-secondary);border-color:var(--border);background:transparent}
button.delbtn:hover{color:var(--down);border-color:var(--down)}
button.delbtn:disabled{opacity:.6;cursor:default}
button.sell:disabled{opacity:.6;cursor:default}
</style></head>
<body><div class="viz-root">
<header><h1>cryptobot</h1>
  <nav class="tabs" aria-label="Pages"><a href="/" id="tab-main">Exchange bots</a><a href="/pump" id="tab-pump">Pump.fun</a><a href="/whales" id="tab-whales">Whales</a><a href="/split">Divide &amp; conquer</a></nav>
  <span class="sub" id="status">connecting...</span></header>
<div class="card launch" id="launch">
  <h2>Start a bot</h2>
  <div class="lrow" id="lpump" hidden>
    <label>Coins <select id="l_mayhem" title="Normal: brand-new launches. Mayhem: new mayhem-mode coins. Movers: coins on pump.fun's Movers list (explore page) - old or new, moving fast right now; only ones still on the bonding curve"><option value="">Normal</option><option value="mayhem">Mayhem</option><option value="movers">Movers</option></select></label>
    <label>Buy at market cap <input id="l_mcap" placeholder="e.g. 20k (empty = at launch)" size="22"></label>
    <label>Stop-loss <select id="l_stop"><option value="default">-30% (default)</option><option value="none">none</option><option value="custom">custom %</option></select></label>
    <label id="l_slwrap" hidden>% <input id="l_sl" type="number" min="1" max="99" value="50" style="width:64px"></label>
    <label>Target % after fees <input id="l_tp" type="number" min="1" max="999" value="10" style="width:64px"></label>
    <label class="chk"><input type="checkbox" id="l_allin"> All-in (compounding)</label>
    <label id="l_freshwrap" title="Any in range: also buys coins that ran up and fell back into the range. Fresh rise only: only coins seen below your level that are now rising into it for the first time">Buy <select id="l_fresh"><option value="">any coin in range</option><option value="1">fresh rise only</option></select></label>
    <label id="l_sizewrap" title="dollars per trade; max open trades = budget / size (up to 50)">Trade size $ <input id="l_size" type="number" min="0.1" step="any" value="2" style="width:72px"></label>
    <label class="chk" id="l_guardwrap" hidden title="skip coins whose mayhem agent is paused/completed; sell when it pauses mid-trade"><input type="checkbox" id="l_guard"> Mayhem guard</label>
    <label>Min holders <input id="l_holders" type="number" min="0" value="0" style="width:72px"></label>
    <label title="never buy a coin whose creator (dev) wallet holds more than this % of the supply at buy time - big dev bags get dumped (rugs). 0 = off">Max dev holding % <input id="l_dev" type="number" min="0" max="99" value="0" style="width:72px"></label>
    <label id="l_jumpwrap" hidden title="never buy a coin whose market cap rose more than this % in ONE ~1s candle (one big buyer holding the bag - it crashes when they sell). 0 = off">Max 1-candle jump % <input id="l_jump" type="number" min="0" max="1000" value="0" style="width:72px"></label>
    <label id="l_agewrap" hidden title="never buy a coin that reaches the market cap sooner than this many seconds after launch (too-fast pumps mostly crash). 0 = off">Min coin age (s) <input id="l_age" type="number" min="0" max="3600" value="0" style="width:72px"></label>
    <label class="chk" id="l_instwrap" hidden title="buy at once at the market price the moment the coin enters the buy range (no ~1 s wait for the next price read)"><input type="checkbox" id="l_instant"> Instant market buy</label>
    <label id="l_maxwrap" title="most trades open at the same time (empty = automatic: budget / trade size)">Max open trades <input id="l_max" type="number" min="1" max="1000" placeholder="auto" style="width:72px"></label>
    <label id="l_budgetwrap" title="start balance (paper) / most dollars the bot may use in total (live). Filled from PUMP_LIVE_BUDGET in .env; empty = what this bot used last time ($100 for a new paper bot). The -15% kill switch counts from it">Budget $ <input id="l_budget" type="number" min="1" step="any" value="__BUDGET__" style="width:72px"></label>
    <label class="chk livechk" title="REAL money: every buy and sell is a real Solana transaction from the wallet in .env (PUMP_WALLET_KEY). Budget/limits: PUMP_LIVE_BUDGET, PUMP_LIVE_MAX_TRADE in .env"><input type="checkbox" id="l_live"> LIVE (real money)</label>
  </div>
  <div class="lrow" id="lex" hidden>
    <label>Bot <select id="l_preset"></select></label>
  </div>
  <div class="lrow"><code id="l_cmd"></code><button id="l_run" class="cont">Run</button><span class="sub" id="l_msg"></span></div>
</div>
<div class="card" id="lbruncard">
  <h2 id="lbruntitle">Running now</h2>
  <div class="scroll" id="lbrun" style="max-height:none"></div>
</div>
<div class="card" id="lbcard">
  <h2 id="lbtitle">Leaderboard</h2>
  <div class="sub" style="margin-bottom:8px" id="lbsub"></div>
  <div class="scroll" id="lb" style="max-height:none"></div>
</div>
<div class="filters">
  <select id="run" aria-label="Run"></select>
  <div class="seg" role="group" aria-label="Time range" id="range">
    <button data-r="3600">1h</button><button data-r="21600">6h</button><button data-r="86400">24h</button><button data-r="0" aria-pressed="true">All</button>
  </div>
</div>
<div id="body">
<div class="card killcard" id="killcard" hidden><div class="cardhead"><div><h2>Kill switch hit - this sniper is paused</h2>
  <div class="sub" id="killmsg"></div></div><button id="contbtn" class="cont">Continue trading</button></div></div>
<div class="tiles" id="tiles"></div>
<div class="card">
  <h2 id="ctitle">Balance</h2>
  <div class="legend"><span><i style="border-color:var(--series-1)"></i>Balance (closed trades)</span><span><i style="border-color:var(--series-2)"></i>Including open trades (live)</span></div>
  <div id="chart"><div class="tip" id="tip"></div></div>
  <div class="note" id="note"></div>
</div>
<div class="grid2">
  <div class="card"><div class="cardhead"><h2>Open positions</h2><button id="sellall" class="sell" hidden>SELL ALL NOW</button></div>
    <div class="sub" id="sellmsg"></div><div class="scroll" id="open"></div></div>
  <div class="card"><h2>Log</h2><pre id="log"></pre></div>
</div>
<div class="card"><h2>Trade log</h2><div class="scroll" id="trades"></div></div>
</div>
</div>
<script>
const $=s=>document.querySelector(s);
let RUN=null, RANGE=0, DATA=null;
const GROUP=location.pathname.startsWith('/pump')?'pump':'main';
document.getElementById('tab-'+GROUP).setAttribute('aria-current','page');
document.title=GROUP==='pump'?'pump.fun snipers':'cryptobot dashboard';
document.getElementById('lbtitle').textContent=GROUP==='pump'?'Pump.fun leaderboard':'Exchange bots leaderboard';
document.getElementById('lbsub').textContent=GROUP==='pump'
  ?'Paper snipers on brand-new pump.fun coins, best total P&L first. Click a row to open it below. "Rugs" = trades that lost 50% or more (the coin dumped faster than the stop could sell). A sniper needs 100+ trades with a positive average before its result means much.'
  :'Alpaca, Bitget, meme and trend bots, best total P&L first. Click a row to open it below. A bot needs 100+ trades with a positive average before its result means much. "Avg / trade" % is of the money put in: the position on spot, the margin on futures (so leverage multiplies it).';
const money=v=>(v<0?'-':'')+'$'+Math.abs(v).toFixed(2);
const sgn=v=>(v>0?'+':v<0?'-':'')+'$'+Math.abs(v).toFixed(2);
const pct=v=>(v>0?'+':'')+v.toFixed(2)+'%';
const fmtT=t=>new Date(t*1000).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit',second:'2-digit'});
const fmtD=t=>{const d=new Date(t*1000);return d.toLocaleDateString([], {month:'short',day:'numeric'})+' '+d.toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'})};
function price(v){if(v==null)return '-';const a=Math.abs(v);return a>=1000?v.toFixed(2):a>=1?v.toFixed(4):v.toPrecision(4)}
function el(tag,txt,cls){const e=document.createElement(tag);if(txt!=null)e.textContent=txt;if(cls)e.className=cls;return e}

async function loadRuns(){
  const runs=await (await fetch('/api/runs?group='+GROUP)).json();
  const sel=$('#run'); sel.textContent='';
  if(!runs.length){sel.appendChild(el('option','no runs found yet'));return}
  for(const r of runs){const o=el('option',r.label);o.value=r.key;sel.appendChild(o)}
  const want=new URLSearchParams(location.search).get('run');
  RUN=(want&&runs.find(r=>r.key===want))?want:(RUN&&runs.find(r=>r.key===RUN)?RUN:runs[0].key);
  sel.value=RUN;
}
$('#run').onchange=e=>{RUN=e.target.value;history.replaceState(null,'','?run='+RUN);DATA=null;tick();board()};
for(const b of document.querySelectorAll('#range button'))b.onclick=()=>{RANGE=+b.dataset.r;
  document.querySelectorAll('#range button').forEach(x=>x.setAttribute('aria-pressed',x===b));if(DATA)draw()};

async function tick(){
  if(!RUN){await loadRuns();if(!RUN)return}
  $('#body').classList.add('stale');
  try{
    const d=await (await fetch('/api/data?run='+encodeURIComponent(RUN))).json();
    DATA=d; draw();
    $('#status').textContent='updated '+fmtT(d.now)+' - refreshes every 3 s';
  }catch(e){$('#status').textContent='cannot reach dashboard server - is python dashboard.py running?'}
  $('#body').classList.remove('stale');
}

function tiles(s){
  const t=$('#tiles'); t.textContent='';
  const add=(k,v,d,cls)=>{const x=el('div',null,'tile');x.appendChild(el('div',k,'k'));const vv=el('div',v,'v'+(cls?' '+cls:''));x.appendChild(vv);if(d)x.appendChild(el('div',d,'d'));t.appendChild(x)};
  const ch=s.live-s.capital, chp=ch/s.capital*100;
  add('Live balance',money(s.live),'incl. open trades ('+sgn(s.unreal)+')');
  add('Change since start',sgn(ch),pct(chp)+' of '+money(s.capital),ch>0?'up':ch<0?'down':'');
  add('Closed-trade balance',money(s.realized),'realized only');
  add('Trades',String(s.n),s.n?('target '+s.exits.tp+' / stop '+s.exits.stop+' / time '+s.exits.time):'none yet');
  add('Win rate',s.win==null?'-':s.win.toFixed(1)+'%',s.avg==null?'':'avg '+pct(s.avg)+' per trade');
  add('Best / worst',s.best==null?'-':sgn(s.best),s.worst==null?'':'worst '+sgn(s.worst));
}

async function board(){
  let d; try{d=await (await fetch('/api/leaderboard?group='+GROUP)).json()}catch(e){return}
  const run=d.rows.filter(r=>r.running);
  $('#lbruntitle').textContent='Running now ('+run.length+')';
  renderBoard($('#lbrun'),run,'nothing running - start one above, or press Rerun on a bot below');
  $('#lbtitle').textContent=(GROUP==='pump'?'Pump.fun leaderboard':'Exchange bots leaderboard')+' - all bots ('+d.rows.length+')';
  renderBoard($('#lb'),d.rows,GROUP==='pump'?'no pump.fun snipers have data yet - start one with: python pump_sim.py 5k':'no bots have data yet');
}
async function deleteBot(key,label,btn){
  if(!confirm('DELETE "'+label+'"?\n\nIts balance, trade history, log and chart are removed from the dashboard. '
    +'Starting it again later begins fresh from its budget.\n\n(The files are moved to the "deleted" folder, so you can still restore them by hand.)'))return;
  btn.disabled=true; btn.textContent='deleting...';
  let msg;
  try{const r=await fetch('/api/delete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({run:key})});msg=(await r.json()).msg}
  catch(e){msg='failed: dashboard not reachable'}
  $('#l_msg').textContent=msg;
  if(key===RUN){RUN=null;DATA=null}
  await loadRuns(); board(); tick();
}
async function rerunBot(key,label,cmd,btn){
  const live=/ live$/.test(cmd);
  if(!confirm((live?'START AGAIN WITH REAL MONEY?\n\n':'Start "'+label+'" again?\n\n')+cmd+'\n\nIt continues from its saved balance and open trades. '
    +(live?'Every buy and sell is a REAL Solana transaction from the wallet in .env.':'(paper trade)')))return;
  btn.disabled=true; btn.textContent='starting...';
  let msg;
  try{const r=await fetch('/api/rerun',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({run:key,confirm_live:live})});msg=(await r.json()).msg}
  catch(e){msg='failed: dashboard not reachable'}
  $('#l_msg').textContent=msg;
  setTimeout(board,6000);
}
function renderBoard(box,rows,emptyMsg){
  box.textContent='';
  if(!rows.length){box.appendChild(el('div',emptyMsg,'empty'));return}
  const d={rows};
  const PUMP=GROUP==='pump';
  const head=['#','Bot','Status','Trades','Win rate','Avg / trade','Avg $ / trade','Total P&L','Balance now','Profit factor','Worst drop',...(PUMP?['Exits: target / stop / time','Rugs']:[]),'Last trade','Proof'];
  const right=PUMP?[3,4,5,6,7,8,9,10,12]:[3,4,5,6,7,8,9,10];
  const tb=el('table'),th=el('thead'),hr=el('tr');
  head.forEach((h,i)=>hr.appendChild(el('th',h,right.includes(i)?'r':'')));th.appendChild(hr);tb.appendChild(th);
  const body=el('tbody');
  d.rows.forEach((r,i)=>{
    const tr=el('tr'); if(r.key===RUN)tr.className='sel';
    tr.tabIndex=0; tr.onclick=tr.onkeydown=ev=>{if(ev.type==='keydown'&&ev.key!=='Enter')return;RUN=r.key;$('#run').value=r.key;history.replaceState(null,'','?run='+r.key);DATA=null;tick();board()};
    const cls=v=>v==null?'':v>0?'up':v<0?'down':'';
    const st=el('td'); const dot=el('span',null,'dot '+(r.running?'on':'off')); st.appendChild(dot); st.appendChild(document.createTextNode(r.running?(r.paused?'PAUSED (kill switch)':'running'):'stopped'));
    if(r.running){const sb=el('button','Stop','stopbtn');sb.title='stop this bot (open trades stay saved and resume when you start it again)';
      sb.onclick=ev=>{ev.stopPropagation();stopBot(r.key,r.label,sb)};sb.onkeydown=ev=>ev.stopPropagation();st.appendChild(sb)}
    else if(r.rerun){const rb=el('button','Rerun','rerunbtn');rb.title='start again with the same settings: '+r.rerun;
      rb.onclick=ev=>{ev.stopPropagation();rerunBot(r.key,r.label,r.rerun,rb)};rb.onkeydown=ev=>ev.stopPropagation();st.appendChild(rb)}
    if(!r.running){const db=el('button','Delete','delbtn');db.title='remove this bot and its results from the dashboard (files go to the deleted folder)';
      db.onclick=ev=>{ev.stopPropagation();deleteBot(r.key,r.label,db)};db.onkeydown=ev=>ev.stopPropagation();st.appendChild(db)}
    const cells=[[String(i+1),'rank'],[r.label,''],null,[String(r.n),''],[r.win==null?'-':r.win.toFixed(1)+'%',''],
      [r.avg==null?'-':pct(r.avg),cls(r.avg)],[r.avg_usd==null?'-':sgn(r.avg_usd),cls(r.avg_usd)],[sgn(r.pnl),cls(r.pnl)],
      [money(r.live)+' ('+pct(r.ret)+')',cls(r.ret)],[r.pf==null?'-':(r.pf>=99?'all wins':r.pf.toFixed(2)),r.pf==null?'':r.pf>1?'up':'down'],
      [r.mdd?r.mdd.toFixed(1)+'%':'0.0%',''],
      ...(PUMP?[[r.n?`${r.exits.tp} / ${r.exits.stop} / ${r.exits.time}`:'-',''],[r.n?`${r.rugs} (${(r.rugs/r.n*100).toFixed(0)}%)`:'-',r.rugs?'down':'']]:[]),
      [r.last?fmtD(r.last):'-',''],[r.proof,r.proof.startsWith('PASSING')?'up':r.proof.startsWith('FAILING')?'down':'']];
    cells.forEach((c,j)=>{ if(c===null){tr.appendChild(st);return} const td=el('td',c[0],[right.includes(j)?'r':'',c[1]].join(' ').trim()); tr.appendChild(td)});
    body.appendChild(tr);
  });
  tb.appendChild(body); box.appendChild(tb);
}

function stepAt(curve,t,cap){let v=cap;for(const [x,y] of curve){if(x<=t)v=y;else break}return v}

function draw(){
  const d=DATA, s=d.stats;
  tiles(s);
  $('#note').textContent=d.note+' Live line is sampled every 5 s while the dashboard runs; open trades are valued at the last price minus the exit fee.';
  $('#ctitle').textContent='Balance - '+d.label;
  chart(d);
  const sideCell=s=>[s==='Short'?'▼ Short':'▲ Long','side '+(s==='Short'?'short':'long')];
  const PUMPRUN=GROUP==='pump';
  // pump.fun coins have a fixed 1B supply, so market cap = price x 1,000,000,000
  const mc=v=>{if(v==null)return '-';const m=v*1e9;return '$'+(m>=1e6?(m/1e6).toFixed(2)+'M':m>=1e3?(m/1e3).toFixed(1)+'k':m.toFixed(0))};
  table('#open',['Coin','Side','Status','Entry',...(PUMPRUN?['Entry MC']:[]),'Last',...(PUMPRUN?['Last MC']:[]),'Margin','Open P&L','Stop','Target',...(PUMPRUN?['']:[])],d.open.map(o=>[coinCell(o.sym,PUMPRUN?o.key:''),sideCell(o.side),o.force?'SELLING...':o.stage==='entry'?'waiting to fill @ '+price(o.lim):'open',
    price(o.entry),...(PUMPRUN?[mc(o.entry)]:[]),price(o.mark),...(PUMPRUN?[mc(o.mark)]:[]),o.size?money(o.size):'-',o.upnl==null?['-','']:[sgn(o.upnl)+' ('+pct(o.upct)+')',o.upnl>0?'up':o.upnl<0?'down':''],price(o.stop),price(o.tp),
    ...(PUMPRUN?[{btn:o}]:[])]),
    PUMPRUN?[3,4,5,6,7,8,9,10]:[3,4,5,6,7,8],'no open positions');
  const kc=$('#killcard'); kc.hidden=!(PUMPRUN&&d.paused);
  if(d.paused){$('#killmsg').textContent='Balance '+money(s.live)+' fell 15% below '+money(d.kill_base)+', so it stopped buying. Continue trades on from '+money(s.live)+' and re-arms the kill switch at '+money(s.live*0.85)+'.';
    $('#contbtn').disabled=false}
  const sa=$('#sellall'); sa.hidden=!(PUMPRUN&&d.open.length); sa.disabled=d.open.every(o=>o.force);
  table('#trades',['Closed','Coin','Side','Entry',...(PUMPRUN?['Entry MC']:[]),'Exit',...(PUMPRUN?['Exit MC']:[]),'Size','Net','P&L','Exit reason'],d.trades.map(t=>[fmtD(t.t),coinCell(t.sym,GROUP==='pump'?t.mint:''),sideCell(t.side),price(t.entry),...(PUMPRUN?[mc(t.entry)]:[]),price(t.exit),...(PUMPRUN?[mc(t.exit)]:[]),money(t.size),
    [pct(t.net),t.net>0?'up':t.net<0?'down':''],[sgn(t.pnl),t.pnl>0?'up':t.pnl<0?'down':''],{tp:'target',stop:'stop',time:'time limit',liquidated:'LIQUIDATED',manual:'manual sell'}[t.why]||t.why]),
    PUMPRUN?[3,4,5,6,7,8,9]:[3,4,5,6,7],'no closed trades yet');
  $('#log').textContent=d.log.join('\n')||'(empty)';
  const lg=$('#log'); lg.scrollTop=lg.scrollHeight;
}

// pump.fun coin address (base58, 32-44 chars) -> link to its live page; anything else stays plain text
function coinCell(sym,mint){return mint&&/^[1-9A-HJ-NP-Za-km-z]{32,44}$/.test(mint)?{link:'https://pump.fun/coin/'+mint,text:sym+' ↗'}:sym}
function table(sel,head,rows,right,empty){
  const box=$(sel); box.textContent='';
  if(!rows.length){box.appendChild(el('div',empty,'empty'));return}
  const tb=el('table'),thead=el('thead'),tr=el('tr');
  head.forEach((h,i)=>tr.appendChild(el('th',h,right.includes(i)?'r':'')));thead.appendChild(tr);tb.appendChild(thead);
  const body=el('tbody');
  for(const r of rows){const row=el('tr');r.forEach((c,i)=>{
    if(c&&typeof c==='object'&&!Array.isArray(c)&&c.link){ /* plain strings have a built-in .link, so check the type */ const td=el('td');const a=el('a',c.text,'coinlink');a.href=c.link;a.target='_blank';a.rel='noopener noreferrer';
      a.title='open this coin live on pump.fun (new tab)';td.appendChild(a);row.appendChild(td);return}
    if(c&&c.btn){const td=el('td',null,'r');const b=el('button',c.btn.force?'selling...':'Sell now','sell');b.disabled=c.btn.force;
      b.onclick=()=>urgentSell([c.btn.key],c.btn.sym);td.appendChild(b);row.appendChild(td);return}
    const [txt,cls]=Array.isArray(c)?c:[c,''];row.appendChild(el('td',txt,[right.includes(i)?'r':'',cls].join(' ').trim()))});body.appendChild(row)}
  tb.appendChild(body);box.appendChild(tb);
}

const NS='http://www.w3.org/2000/svg';
function sv(tag,a,parent){const e=document.createElementNS(NS,tag);for(const k in a)e.setAttribute(k,a[k]);if(parent)parent.appendChild(e);return e}
function chart(d){
  const box=$('#chart'); box.querySelector('svg')?.remove();
  const W=box.clientWidth,H=box.clientHeight,m={l:56,r:96,t:12,b:28};
  const cap=d.stats.capital, now=d.now;
  let curve=d.curve.slice(); curve.push([now,d.stats.realized]);
  let live=d.live.slice();
  const t0all=Math.min(curve[0][0],live.length?live[0][0]:now,now-600);   // always show at least 10 minutes
  const t0=RANGE?Math.max(t0all,now-RANGE):t0all, t1=now;
  const lv=live.filter(p=>p[0]>=t0);
  const vals=[cap,...curve.filter(p=>p[0]>=t0).map(p=>p[1]),...lv.map(p=>p[1]),stepAt(curve,t0,cap)];
  let lo=Math.min(...vals),hi=Math.max(...vals); const pad=Math.max((hi-lo)*0.15,0.25); lo-=pad; hi+=pad;
  const X=t=>m.l+(t-t0)/Math.max(t1-t0,1)*(W-m.l-m.r), Y=v=>m.t+(hi-v)/(hi-lo)*(H-m.t-m.b);
  const svg=sv('svg',{viewBox:`0 0 ${W} ${H}`,role:'img','aria-label':'Balance over time'});
  box.insertBefore(svg,box.firstChild);
  // grid + y ticks
  const step=nice((hi-lo)/4);
  for(let v=Math.ceil(lo/step)*step;v<=hi;v+=step){
    sv('line',{x1:m.l,x2:W-m.r,y1:Y(v),y2:Y(v),stroke:'var(--grid)','stroke-width':1},svg);
    const tx=sv('text',{x:m.l-8,y:Y(v)+4,'text-anchor':'end','font-size':11,fill:'var(--text-secondary)'},svg);tx.textContent='$'+v.toFixed(step<1?2:0);
  }
  // x ticks
  const n=Math.max(2,Math.floor((W-m.l-m.r)/120));
  for(let i=0;i<=n;i++){const t=t0+(t1-t0)*i/n;const tx=sv('text',{x:X(t),y:H-8,'text-anchor':i===0?'start':i===n?'end':'middle','font-size':11,fill:'var(--text-secondary)'},svg);
    tx.textContent=(t1-t0>86400?fmtD(t):new Date(t*1000).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit',hour12:false}))}
  // start capital reference
  sv('line',{x1:m.l,x2:W-m.r,y1:Y(cap),y2:Y(cap),stroke:'var(--axis)','stroke-width':1,'stroke-dasharray':'4 4'},svg);
  const rl=sv('text',{x:W-m.r-6,y:Y(cap)-6,'text-anchor':'end','font-size':11,fill:'var(--text-secondary)'},svg);rl.textContent='start '+money(cap);
  // realized step line
  const v0=stepAt(curve,t0,cap); let dpath=`M${X(t0)},${Y(v0)}`; let prev=v0;
  for(const [t,v] of curve){if(t<t0)continue;dpath+=`L${X(t)},${Y(prev)}L${X(t)},${Y(v)}`;prev=v}
  dpath+=`L${X(t1)},${Y(prev)}`;
  sv('path',{d:dpath,fill:'none',stroke:'var(--series-1)','stroke-width':2,'stroke-linejoin':'round'},svg);
  // live line
  if(lv.length>1){sv('path',{d:lv.map((p,i)=>(i?'L':'M')+X(p[0])+','+Y(p[1])).join(''),fill:'none',stroke:'var(--series-2)','stroke-width':2,'stroke-linejoin':'round'},svg)}
  // end dots + direct labels
  const ends=[[d.stats.realized,'var(--series-1)','closed '+money(d.stats.realized)]];
  if(lv.length)ends.push([lv[lv.length-1][1],'var(--series-2)','live '+money(lv[lv.length-1][1])]);
  let ly=ends.map(e=>Y(e[0])); if(ends.length===2&&Math.abs(ly[0]-ly[1])<14){const mid=(ly[0]+ly[1])/2;ly=ly[0]<=ly[1]?[mid-8,mid+8]:[mid+8,mid-8]}
  ends.forEach((e,i)=>{sv('circle',{cx:X(t1),cy:Y(e[0]),r:4,fill:e[1],stroke:'var(--surface-1)','stroke-width':2},svg);
    const tx=sv('text',{x:X(t1)+8,y:ly[i]+4,'font-size':11,fill:'var(--text-primary)'},svg);tx.textContent=e[2]});
  // crosshair + tooltip
  const cross=sv('line',{y1:m.t,y2:H-m.b,stroke:'var(--axis)','stroke-width':1,visibility:'hidden'},svg);
  const hit=sv('rect',{x:m.l,y:m.t,width:W-m.l-m.r,height:H-m.t-m.b,fill:'transparent'},svg);
  const tip=$('#tip');
  const show=px=>{
    const t=t0+(px-m.l)/(W-m.l-m.r)*(t1-t0);
    cross.setAttribute('x1',px);cross.setAttribute('x2',px);cross.setAttribute('visibility','visible');
    tip.textContent='';tip.appendChild(el('div',new Date(t*1000).toLocaleString([], {month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',second:'2-digit'}),'t'));
    const row=(v,c,l)=>{const rw=el('div',null,'row');const k=el('i');k.style.borderColor=c;rw.appendChild(k);rw.appendChild(el('b',money(v)));rw.appendChild(el('span',l));tip.appendChild(rw)};
    row(stepAt(curve,t,cap),'var(--series-1)','closed trades');
    if(lv.length){let best=lv[0];for(const p of lv)if(Math.abs(p[0]-t)<Math.abs(best[0]-t))best=p;if(Math.abs(best[0]-t)<600)row(best[1],'var(--series-2)','incl. open')}
    tip.style.display='block';
    const tw=tip.offsetWidth; tip.style.left=Math.min(px+12,W-tw-4)+'px'; tip.style.top=(m.t+4)+'px';
  };
  hit.addEventListener('pointermove',ev=>{HOVER=ev.clientX-svg.getBoundingClientRect().left;show(HOVER)});
  hit.addEventListener('pointerleave',()=>{HOVER=null;cross.setAttribute('visibility','hidden');tip.style.display='none'});
  if(HOVER!=null&&HOVER>=m.l&&HOVER<=W-m.r)show(HOVER); else tip.style.display='none';   // keep the readout through the 3 s refresh
}
let HOVER=null;
async function stopBot(key,label,btn){
  if(!confirm('Stop "'+label+'"?\n\nOpen trades are NOT sold - they stay saved and continue when you start it again. (paper trade)'))return;
  btn.disabled=true; btn.textContent='stopping...';
  let msg;
  try{const r=await fetch('/api/stop',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({run:key})});msg=(await r.json()).msg}
  catch(e){msg='failed: dashboard not reachable'}
  $('#l_msg').textContent=msg;
  setTimeout(board,1500);
}
async function urgentSell(mints,label){
  if(!confirm('Sell '+(mints?label:'ALL open coins')+' right now at the market price? (paper trade)'))return;
  $('#sellmsg').textContent='sending sell order...';
  try{
    const r=await fetch('/api/sell',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(mints?{run:RUN,mints}:{run:RUN,all:true})});
    $('#sellmsg').textContent=r.ok?'sell order sent - the sim sells within ~2 s (it must be running)':'sell failed: '+(await r.text());
  }catch(e){$('#sellmsg').textContent='sell failed: dashboard not reachable'}
  tick();
}
$('#sellall').onclick=()=>urgentSell(null);
// ---- Start a bot ----
let PRESETS=[]; let LASTLIVE=false;
function launchArgs(){
  if(GROUP!=='pump'){const p=PRESETS.find(x=>x.id===$('#l_preset').value);return p?p.cmd:''}
  const a=['python','pump_sim.py'];
  if($('#l_mayhem').value)a.push($('#l_mayhem').value);
  const mc=$('#l_mcap').value.trim().toLowerCase().replace(/[$,]/g,''); if(mc)a.push(mc);
  const st=$('#l_stop').value; $('#l_slwrap').hidden=st!=='custom';
  if(st==='none')a.push('nostop'); else if(st==='custom'&&+$('#l_sl').value!==30)a.push('sl'+(+$('#l_sl').value));
  const tp=+$('#l_tp').value; if(tp&&tp!==10)a.push('tp'+tp);
  const live=$('#l_live').checked;
  $('#l_allin').parentNode.title=live?'LIVE all-in: every trade uses the whole bot balance (budget + profits), one coin at a time':'';
  if(live!==LASTLIVE){LASTLIVE=live; const s=$('#l_size'); if(live&&+s.value===2)s.value=5; if(!live&&+s.value===5)s.value=2}
  $('#l_run').textContent=live?'Run LIVE':'Run'; $('#l_run').classList.toggle('livego',live);
  const allin=$('#l_allin').checked; $('#l_sizewrap').hidden=allin;
  const sz=+$('#l_size').value; if(!allin&&sz>0&&sz!==(live?5:2))a.push('size'+sz);
  if($('#l_allin').checked)a.push('allin');
  $('#l_freshwrap').hidden=!mc; if(mc&&$('#l_fresh').value)a.push('fresh');
  const mh=$('#l_mayhem').value==='mayhem'; $('#l_guardwrap').hidden=!mh; if(mh&&$('#l_guard').checked)a.push('guard');
  const h=+$('#l_holders').value; if(h>0)a.push('holders'+h);
  const dv=+$('#l_dev').value; if(dv>0&&dv<100)a.push('dev'+Math.floor(dv));
  $('#l_jumpwrap').hidden=!mc; const jp=+$('#l_jump').value; if(mc&&jp>0)a.push('jump'+Math.floor(jp));
  $('#l_agewrap').hidden=!mc; const ag=+$('#l_age').value; if(mc&&ag>0)a.push('age'+Math.floor(ag));
  $('#l_instwrap').hidden=!mc; if(mc&&$('#l_instant').checked)a.push('instant');
  $('#l_maxwrap').hidden=allin; const mx=+$('#l_max').value; if(!allin&&mx>0)a.push('max'+Math.floor(mx));
  const bg=+$('#l_budget').value; if(bg>0)a.push('budget'+bg);
  if(live)a.push('live');
  return a.join(' ');
}
function launchPreview(){$('#l_cmd').textContent=launchArgs();
  if(GROUP!=='pump'){const p=PRESETS.find(x=>x.id===$('#l_preset').value);$('#l_msg').textContent=p?p.desc:''}}
async function setupLaunch(){
  $('#lpump').hidden=GROUP!=='pump'; $('#lex').hidden=GROUP==='pump';
  if(GROUP!=='pump'){try{PRESETS=await (await fetch('/api/presets')).json()}catch(e){}
    const s=$('#l_preset'); for(const p of PRESETS){const o=el('option',p.cmd.replace('python ',''));o.value=p.id;s.appendChild(o)}}
  for(const i of document.querySelectorAll('#launch input,#launch select')){i.oninput=launchPreview;i.onchange=launchPreview}
  launchPreview();
}
$('#l_run').onclick=async()=>{
  const live=GROUP==='pump'&&$('#l_live').checked;
  if(live&&!confirm('START WITH REAL MONEY?\n\n'+launchArgs()+'\n\nEvery buy and sell will be a REAL Solana transaction from the wallet in .env '
    +'(PUMP_WALLET_KEY). $'+(+$('#l_size').value||5)+' per trade, '+(+$('#l_budget').value>0?'$'+(+$('#l_budget').value)+' budget in total':'within the PUMP_LIVE_BUDGET limit in .env')
    +(+$('#l_max').value>0?', at most '+Math.floor(+$('#l_max').value)+' trades open at once':'')+'.\n'
    +'You can lose this money. Stop / Urgent Sell on this page still work.\n\nOK = trade for real'))return;
  const b=$('#l_run'); b.disabled=true; $('#l_msg').textContent='starting...';
  const st=$('#l_stop').value;
  const body=GROUP==='pump'?{kind:'pump',mayhem:$('#l_mayhem').value==='mayhem',movers:$('#l_mayhem').value==='movers',mcap:$('#l_mcap').value,stop:st==='custom'?String($('#l_sl').value):st,
    tp:$('#l_tp').value,size:$('#l_size').value,allin:$('#l_allin').checked,fresh:!!$('#l_fresh').value,guard:$('#l_mayhem').value==='mayhem'&&$('#l_guard').checked,holders:$('#l_holders').value,dev:$('#l_dev').value,jump:$('#l_jump').value,instant:$('#l_instant').checked,age:$('#l_age').value,maxpos:$('#l_max').value,budget:$('#l_budget').value,live,confirm_live:live}:{kind:'exchange',preset:$('#l_preset').value};
  try{const r=await fetch('/api/launch',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    const d=await r.json(); $('#l_msg').textContent=d.msg;}
  catch(e){$('#l_msg').textContent='failed: dashboard not reachable'}
  b.disabled=false; setTimeout(()=>{loadRuns();board()},8000);
};
setupLaunch();
$('#contbtn').onclick=async()=>{
  if(!confirm('Continue trading after the kill switch? (paper trade)'))return;
  const b=$('#contbtn'); b.disabled=true; $('#killmsg').textContent='sending...';
  try{const r=await fetch('/api/continue',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({run:RUN})});
    $('#killmsg').textContent=r.ok?'continue sent - the sim resumes within ~2 s (it must be running)':'failed: '+(await r.text())}
  catch(e){$('#killmsg').textContent='failed: dashboard not reachable'}
  setTimeout(tick,2500);
};
function nice(x){const e=Math.pow(10,Math.floor(Math.log10(x)));const f=x/e;return (f<1.5?1:f<3?2:f<7?5:10)*e}
window.addEventListener('resize',()=>DATA&&draw());
loadRuns().then(()=>{tick();board()}); setInterval(tick,3000); setInterval(board,10000); setInterval(loadRuns,60000);
</script>
</body></html>"""


# red banner on EVERY page when a live coin moved to PumpSwap (the bot can't sell it - you must, in Phantom):
# flashing tab title, a warning sound, and a desktop notification if the browser allows it
ALERT_BLOCK=r"""<div id="stuckbar" hidden style="position:sticky;top:0;z-index:50;background:#dc3c3d;color:#fff;padding:14px 24px;
 font:600 15px system-ui,'Segoe UI',sans-serif;box-shadow:0 4px 14px rgba(0,0,0,.25)">
 <div style="max-width:1240px;margin:0 auto">
  <div style="font-size:17px">&#9888; ACTION NEEDED - sell these in Phantom yourself. The bot can NOT sell them (they finished the bonding curve and moved to PumpSwap):</div>
  <div id="stucklist" style="margin-top:8px;font-weight:500"></div>
  <div style="margin-top:8px;font-weight:400;font-size:13px;opacity:.9">Once you have sold, the bot notices on its own within ~10 s, records what you got and removes this banner (the bot must be running).
   <button id="stuckmute" style="margin-left:10px;font-size:12px;padding:2px 8px;cursor:pointer">mute sound</button></div>
 </div></div>
<script>
(()=>{let seen=new Set(),muted=false,flash=null,base=document.title;
 const beep=()=>{if(muted)return;try{const a=new (window.AudioContext||window.webkitAudioContext)();[0,.35,.7].forEach(t=>{const o=a.createOscillator(),g=a.createGain();
   o.frequency.value=880;o.connect(g);g.connect(a.destination);g.gain.setValueAtTime(.2,a.currentTime+t);o.start(a.currentTime+t);o.stop(a.currentTime+t+.2)})}catch(e){}};
 document.getElementById('stuckmute').onclick=()=>{muted=true;document.getElementById('stuckmute').textContent='muted'};
 if('Notification' in window&&Notification.permission==='default')document.addEventListener('click',()=>Notification.requestPermission(),{once:true});
 async function check(){let a=[];try{a=await (await fetch('/api/alerts')).json()}catch(e){return}
  const bar=document.getElementById('stuckbar'),list=document.getElementById('stucklist');bar.hidden=!a.length;list.innerHTML='';
  a.forEach(x=>{const d=document.createElement('div');d.style.margin='4px 0';
   const s=document.createElement('b');s.textContent=x.sym+(x.live?'':' (paper)');d.append(s);
   d.append(' - $'+(x.size||0).toFixed(2)+' in it - ');
   const l=document.createElement('a');l.href='https://pump.fun/coin/'+x.mint;l.target='_blank';l.rel='noopener';l.textContent='open on pump.fun';l.style.color='#fff';d.append(l);
   d.append(' · ');const c=document.createElement('a');c.href='#';c.textContent='copy address (paste in Phantom search)';c.style.color='#fff';
   c.onclick=e=>{e.preventDefault();navigator.clipboard.writeText(x.mint);c.textContent='copied'};d.append(c);list.append(d)});
  const fresh=a.filter(x=>!seen.has(x.mint));a.forEach(x=>seen.add(x.mint));
  if(fresh.length){beep();if('Notification' in window&&Notification.permission==='granted')
    new Notification('SELL IN PHANTOM: '+fresh.map(x=>x.sym).join(', '),{body:'Moved to PumpSwap - the bot can not sell it.',requireInteraction:true})}
  if(a.length&&!flash){base=document.title;let on=false;flash=setInterval(()=>{on=!on;document.title=on?'⚠ SELL IN PHANTOM ⚠':base},900)}
  if(!a.length&&flash){clearInterval(flash);flash=null;document.title=base}}
 check();setInterval(check,3000)})();
</script>"""
PAGE=PAGE.replace('<body><div class="viz-root">','<body>'+ALERT_BLOCK+'<div class="viz-root">',1)

import whale_dash
WHALE_PAGE=whale_dash.PAGE.replace('/*SHARED_CSS*/',PAGE.split('<style>',1)[1].split('</style>',1)[0])
WHALE_PAGE=WHALE_PAGE.replace('<body><div class="viz-root">','<body>'+ALERT_BLOCK+'<div class="viz-root">',1)
import split_dash
SPLIT_PAGE=split_dash.PAGE.replace('/*SHARED_CSS*/',PAGE.split('<style>',1)[1].split('</style>',1)[0])
SPLIT_PAGE=SPLIT_PAGE.replace('<body><div class="viz-root">','<body>'+ALERT_BLOCK+'<div class="viz-root">',1)


if __name__=='__main__':
    migrate()                       # move any bot files still in the main folder into csv/ logs/ state/
    threading.Thread(target=sampler,daemon=True).start()
    class QuietServer(ThreadingHTTPServer):
        daemon_threads=True
        def handle_error(self,request,client_address):
            import sys as _s
            if isinstance(_s.exc_info()[1],(ConnectionAbortedError,ConnectionResetError,BrokenPipeError)):
                return               # browser went away mid-request: harmless, don't print a traceback
            super().handle_error(request,client_address)
    srv=QuietServer(('127.0.0.1',PORT),H)
    print(f'dashboard running: open http://127.0.0.1:{PORT}   (ctrl+c to stop)')
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
