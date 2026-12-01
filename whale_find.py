"""find the best traders of one coin, from the Solana chain itself (free public RPC, read-only, no keys)

    python whale_find.py <coin mint>            -> every wallet's buys/sells/profit on that coin  (csv/whales_<mint>.csv)
    python whale_find.py history <wallet> [n]   -> that wallet's last n trades on ANY coin, gain per coin

Profit per wallet = SOL got back from sells + tokens still held (valued at the last trade price) - SOL spent on buys.
SOL amounts are the signer's real balance change (fees included), so the numbers are what the wallet really made.
"""
from paths import f as _path
import os
import sys
import csv
import json
import time
import requests
from dotenv import load_dotenv

load_dotenv()
RPC=os.getenv('PUMP_RPC','https://api.mainnet-beta.solana.com')
WSOL='So11111111111111111111111111111111111111112'
SOL_NATIVE='11111111111111111111111111111111'      # pump.fun's trade tape uses this for bonding-curve trades (plain SOL)
CACHE=_path('whale_tx_cache.json')      # state/ - transactions already fetched (so a rerun is fast)


def rpc(method,params,tries=8):
    for k in range(tries):
        try:
            r=requests.post(RPC,json={'jsonrpc':'2.0','id':1,'method':method,'params':params},timeout=30)
            if r.status_code==429:
                time.sleep(1.5+k)
                continue
            j=r.json()
            if 'error' in j:
                if j['error'].get('code') in (-32005,429):
                    time.sleep(1.5+k)
                    continue
                raise RuntimeError(j['error'])
            return j['result']
        except (requests.RequestException,ValueError):
            time.sleep(1+k)
    raise RuntimeError(f'{method}: RPC keeps failing')


def signatures(addr,limit=None):
    out=[]
    before=None
    while True:
        p={'limit':1000}
        if before:
            p['before']=before
        r=rpc('getSignaturesForAddress',[addr,p])
        out+=[s for s in r if not s.get('err')]
        print(f'  {len(out)} transactions found so far...',flush=True)
        if len(r)<1000 or (limit and len(out)>=limit):
            return out[:limit] if limit else out
        before=r[-1]['signature']


def load_cache():
    try:
        return json.load(open(CACHE))
    except Exception:
        return {}


def tx_delta(sig,cache):
    """one transaction -> (signer, slot time, {mint: token change of the signer}, SOL change of the signer incl. WSOL)"""
    if sig in cache:
        return cache[sig]
    t=rpc('getTransaction',[sig,{'encoding':'jsonParsed','maxSupportedTransactionVersion':1,'commitment':'confirmed'}])
    if not t or not t.get('meta') or t['meta'].get('err'):
        cache[sig]=None
        return None
    keys=t['transaction']['message']['accountKeys']
    signer=keys[0]['pubkey'] if isinstance(keys[0],dict) else keys[0]
    m=t['meta']
    sol=(m['postBalances'][0]-m['preBalances'][0])/1e9
    tok={}
    for side,sgn in (('preTokenBalances',-1),('postTokenBalances',1)):
        for b in m.get(side) or []:
            if b.get('owner')!=signer:
                continue
            amt=float(b['uiTokenAmount'].get('uiAmount') or 0)
            tok[b['mint']]=tok.get(b['mint'],0)+sgn*amt
    sol+=tok.pop(WSOL,0)                          # wrapped SOL the wallet keeps counts as SOL
    tok={k:v for k,v in tok.items() if abs(v)>1e-9}
    cache[sig]=(signer,t.get('blockTime'),tok,sol)
    return cache[sig]


SOLANA='solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp'
TRADES_API='https://frontend-api-v3.pump.fun/trades/'+SOLANA+'/{mint}'


def coin_trades(mint,quiet=False):
    """every trade of a pump.fun coin (bonding curve + PumpSwap) from pump.fun's own trade tape, newest first"""
    out=[]
    cur=None
    while True:
        p={'limit':100}
        if cur:
            p['cursor']=cur
        for k in range(6):
            r=requests.get(TRADES_API.format(mint=mint),params=p,timeout=20)
            if r.status_code==429:
                time.sleep(1+k)
                continue
            r.raise_for_status()
            break
        d=r.json()
        out+=d.get('trades') or []
        cur=d.get('cursor')
        if len(out)%1000<100 and not quiet:
            print(f'  {len(out)} trades read...',flush=True)
        if not cur or not d.get('trades'):
            return out
        time.sleep(0.2)


def coin_traders(mint):
    print(f'reading every trade of {mint} from pump.fun...')
    tr=coin_trades(mint)
    rows=wallet_stats(tr)
    print(f'{len(tr)} trades, venues: '+', '.join(sorted({t.get("venue","?") for t in tr})))
    out=_path(f'whales_{mint[:8]}.csv')
    with open(out,'w',newline='',encoding='utf-8') as fh:
        c=csv.DictWriter(fh,fieldnames=list(rows[0].keys()))
        c.writeheader()
        c.writerows(rows)
    dirty=[w for w in rows if w['insider']]
    print(f'\n{len(dirty)} wallets sold tokens they never bought on the market (insiders/bundles) - left out, '
          f'they made {sum(w["pnl"] for w in dirty):.1f} SOL')
    print(f'{len(rows)} wallets traded it. top 25 real traders by profit (SOL):')
    print(f'{"wallet":46} {"spent":>8} {"back+held":>10} {"pnl":>8} {"gain%":>8} {"buys":>5} {"sells":>5} {"min":>6} {"in@s":>7}')
    for w in rows[:25]:
        g=f'{w["gain_pct"]:.0f}' if w['gain_pct'] is not None else '-'
        print(f'{w["wallet"]:46} {w["spent"]:8.2f} {w["back"]+w["held_value"]:10.2f} {w["pnl"]:8.2f} {g:>8} {w["buys"]:5} {w["sells"]:5} {w["hold_min"]:6.1f} {w["entry_s"]:7.0f}')
    print(f'\nall wallets: {out}')


def wallet_stats(tr):
    """one coin's trades -> per-wallet spent / got back / tokens / profit, insiders flagged, best real traders first"""
    W={}
    last_px=None
    t_launch=min((t['blockTimeMs'] for t in tr),default=0)/1000
    for t in reversed(tr):                           # oldest first
        if t.get('kind','swap')!='swap' or (t.get('quote') or {}).get('id',WSOL) not in (WSOL,SOL_NATIVE):
            continue
        signer=t['trader']['address']
        bt=t['blockTimeMs']/1000
        q=int(t['quoteAmount']['raw'])/10**t['quoteAmount']['decimals']
        b=int(t['baseAmount']['raw'])/10**t['baseAmount']['decimals']
        dt=b if t['side']=='buy' else -b
        sol=-q if t['side']=='buy' else q
        if not dt:
            continue
        w=W.setdefault(signer,dict(wallet=signer,spent=0.0,back=0.0,bought=0.0,sold=0.0,buys=0,sells=0,first=bt,last=bt))
        w['last']=bt
        if dt>0:
            w['bought']+=dt
            w['spent']+=max(-sol,0)
            w['buys']+=1
            if sol<0:
                last_px=-sol/dt
        else:
            w['sold']+=-dt
            w['back']+=max(sol,0)
            w['sells']+=1
            if sol>0:
                last_px=sol/-dt
    rows=[]
    for w in W.values():
        held=max(w['bought']-w['sold'],0)
        w['held_value']=held*(last_px or 0)
        w['pnl']=w['back']+w['held_value']-w['spent']
        w['gain_pct']=(w['pnl']/w['spent']*100) if w['spent']>0 else None
        w['hold_min']=((w['last']or 0)-(w['first'] or 0))/60
        w['entry_s']=(w['first'] or 0)-t_launch          # seconds after the coin's first trade that this wallet came in:
                                                         # ~0-3 s = launch-block sniper / creator bundle (can't be copied)
        # sold more than it ever bought on the market = got tokens for free (dev / bundle / insider transfers):
        # its "profit" isn't trading skill and can't be copied
        w['clean']=w['spent']>0 and w['sold']<=w['bought']*1.02
        w['insider']=w['sold']>w['bought']*1.02
        w['closed']=w['clean'] and w['sold']>=w['bought']*0.9      # (mostly) sold out = a finished trade, real gain
        rows.append(w)
    rows.sort(key=lambda w:(not w['clean'],-w['pnl']))
    return rows


def scan(n_coins=25,max_trades=12000,min_sol=0.2,min_coins=3):
    """take coins from pump.fun's Movers list, read every trade of each, and find wallets that are profitable on MANY coins
    (finished trades only, insiders left out). Coins with more than max_trades trades are skipped (too slow to read)."""
    r=requests.get('https://advanced-indexer.pump.fun/boards/movers',
                   params=dict(tier='web',surface='WEB',platform='WEB',limit=150,chains='solana'),timeout=20)
    r.raise_for_status()
    movers=r.json().get('entries') or []
    pick=[c for c in movers if c.get('c')=='solana:mainnet' and 'pump' in (c.get('lp'),c.get('pg')) and c.get('pa','SOL')=='SOL'
          and (c.get('txc') or 0)<=max_trades and (c.get('txc') or 0)>=300]
    print(f'Movers list: {len(movers)} coins, {len(pick)} pump.fun coins with 300-{max_trades} trades - reading the first {n_coins}')
    A={}            # wallet -> per-coin results
    for i,c in enumerate(pick[:n_coins]):
        t0=time.time()
        try:
            tr=coin_trades(c['m'],quiet=True)
        except Exception as e:
            print(f'  {c.get("t")}: error {e}')
            continue
        rows=wallet_stats(tr)
        for w in rows:
            a=A.setdefault(w['wallet'],dict(coins=[],insider=0))
            if w['insider']:
                a['insider']+=1
            elif w['closed'] and w['spent']>=min_sol:
                a['coins'].append((c.get('t'),w['spent'],w['back'],w['gain_pct'],w['hold_min'],w['buys'],w['sells'],w['entry_s']))
        print(f'  {i+1:2}/{min(n_coins,len(pick))} {(c.get("t") or "?")[:14]:14} {len(tr):6} trades, {len(rows):5} wallets, '
              f'{sum(w["insider"] for w in rows):3} insiders  ({time.time()-t0:.0f}s)',flush=True)
    res=[]
    for wal,a in A.items():
        g=[x[3] for x in a['coins']]
        if len(g)<min_coins:
            continue
        spent=sum(x[1] for x in a['coins'])
        back=sum(x[2] for x in a['coins'])
        res.append(dict(wallet=wal,coins=len(g),avg_gain=sum(g)/len(g),median_gain=sorted(g)[len(g)//2],
                        win_rate=sum(1 for x in g if x>0)/len(g)*100,spent=spent,pnl=back-spent,
                        insider_coins=a['insider'],avg_hold_min=sum(x[4] for x in a['coins'])/len(g),
                        trades=sum(x[5]+x[6] for x in a['coins']),detail=a['coins'],
                        launch_buys=sum(1 for x in a['coins'] if x[7]<5),med_entry_s=sorted(x[7] for x in a['coins'])[len(g)//2]))
    res.sort(key=lambda r:-r['avg_gain'])
    out=_path('whales_scan.csv')
    with open(out,'w',newline='',encoding='utf-8') as fh:
        cw=csv.writer(fh)
        cw.writerow(['wallet','coins','avg_gain','median_gain','win_rate','spent_sol','pnl_sol','insider_coins','launch_buys','med_entry_s','avg_hold_min','trades','per_coin'])
        for r in res:
            cw.writerow([r['wallet'],r['coins'],round(r['avg_gain'],1),round(r['median_gain'],1),round(r['win_rate']),round(r['spent'],3),
                         round(r['pnl'],3),r['insider_coins'],r['launch_buys'],round(r['med_entry_s']),round(r['avg_hold_min'],1),r['trades'],
                         ' | '.join(f'{x[0]} {x[3]:+.0f}%' for x in r['detail'])])
    print(f'\n{len(res)} wallets finished trades (>= {min_sol} SOL) on at least {min_coins} of these coins. best average gain:')
    print(f'{"wallet":46} {"coins":>5} {"avg%":>7} {"median%":>8} {"win%":>5} {"pnl SOL":>8} {"insider":>7} {"<5s in":>6} {"in@s":>7} {"hold min":>8}')
    for r in res[:30]:
        print(f'{r["wallet"]:46} {r["coins"]:5} {r["avg_gain"]:+7.0f} {r["median_gain"]:+8.0f} {r["win_rate"]:5.0f} {r["pnl"]:+8.2f} '
              f'{r["insider_coins"]:7} {r["launch_buys"]:6} {r["med_entry_s"]:7.0f} {r["avg_hold_min"]:8.1f}')
    print(f'\nall: {out}')


def wallet_history(wallet,n=300):
    """the wallet's last n transactions -> gain per coin it traded"""
    sigs=signatures(wallet,limit=n)
    cache=load_cache()
    C={}
    from concurrent.futures import ThreadPoolExecutor

    def get(s):
        try:
            return tx_delta(s['signature'],cache)
        except RuntimeError:
            return None
    with ThreadPoolExecutor(int(os.getenv('WHALE_THREADS','4'))) as ex:
        got=list(ex.map(get,sigs))
    print(f'  read {len(sigs)} transactions')
    for d in got:
        if not d or d[0]!=wallet:
            continue
        _,bt,tok,sol=d
        if len(tok)!=1:
            continue                                 # not a simple SOL <-> one coin swap
        (m,dt),=tok.items()
        c=C.setdefault(m,dict(mint=m,spent=0.0,back=0.0,bought=0.0,sold=0.0,first=bt,last=bt))
        c['first']=min(c['first'] or bt,bt or 0)
        c['last']=max(c['last'] or 0,bt or 0)
        if dt>0:
            c['bought']+=dt
            c['spent']+=max(-sol,0)
        else:
            c['sold']+=-dt
            c['back']+=max(sol,0)
    json.dump(cache,open(CACHE,'w'))
    closed=[c for c in C.values() if c['spent']>0.001 and c['sold']>=c['bought']*0.9]   # (mostly) sold out = finished trade
    for c in closed:
        c['gain']=(c['back']/c['spent']-1)*100
    return C,closed


if __name__=='__main__':
    try:
        sys.stdout.reconfigure(errors='replace')
    except Exception:
        pass
    a=sys.argv[1:]
    if not a:
        sys.exit(__doc__)
    if a[0]=='scan':
        scan(int(a[1]) if len(a)>1 else 25)
    elif a[0]=='history':
        C,closed=wallet_history(a[1],int(a[2]) if len(a)>2 else 300)
        hp=_path(f'whale_history_{a[1][:8]}.csv')           # for the dashboard's Whales tab
        with open(hp,'w',newline='',encoding='utf-8') as fh:
            cw=csv.writer(fh)
            cw.writerow(['wallet','mint','spent','back','pnl','gain','closed','hold_min','first','last'])
            for c in sorted(C.values(),key=lambda c:-(c['last'] or 0)):
                done=c['spent']>0.001 and c['sold']>=c['bought']*0.9
                cw.writerow([a[1],c['mint'],round(c['spent'],6),round(c['back'],6),round(c['back']-c['spent'],6),
                             round(c['gain'],1) if done else '',done,round(((c['last'] or 0)-(c['first'] or 0))/60,1),c['first'],c['last']])
        print(f'saved: {hp}')
        if not closed:
            sys.exit('no finished trades found in that range')
        g=[c['gain'] for c in closed]
        wins=sum(1 for x in g if x>0)
        print(f'{a[1]}: {len(C)} coins traded, {len(closed)} finished (sold out)')
        print(f'  average gain {sum(g)/len(g):+.0f}%   median {sorted(g)[len(g)//2]:+.0f}%   win rate {wins}/{len(g)} '
              f'({wins/len(g)*100:.0f}%)   total {sum(c["back"]-c["spent"] for c in closed):+.2f} SOL')
        for c in sorted(closed,key=lambda c:-(c['last'] or 0))[:40]:
            print(f'  {c["mint"][:10]}  spent {c["spent"]:7.3f}  back {c["back"]:7.3f}  {c["gain"]:+7.0f}%  held {((c["last"] or 0)-(c["first"] or 0))/60:6.1f} min')
    else:
        coin_traders(a[0])
