"""REAL-MONEY pump.fun trading, straight on Solana. No PumpPortal, no paid API, no middleman fee:
you pay only pump.fun's own trading fee (inside the price, same as on the website) + Solana's network fee
(+ the small priority tip you choose below).

Used by pump_sim.py when you add the word "live":   python pump_sim.py 1.1k mayhem nostop guard size5 live
It can also be run on its own:
    python pump_live.py check                 wallet address + balance, and a FREE dry run of a buy (nothing is sent)
    python pump_live.py buy  <coin address> <dollars>   one real buy (to test with $1-2)
    python pump_live.py sell <coin address>             sell ALL of that coin in your wallet (any price)

Setup (.env):
    PUMP_WALLET_KEY=...       private key of a NEW, SEPARATE Phantom account (Phantom: Settings -> Manage Accounts ->
                              that account -> Show Private Key). Never your main wallet. Anyone with this key owns the money.
    PUMP_PRIORITY_SOL=0.0001  priority tip per transaction (higher = lands faster, costs more)
    PUMP_BUY_SLIP=0.15        a buy fails (and costs only the network fee) if it would get >15% fewer tokens than quoted
    PUMP_SELL_SLIP=0.25       a sell first insists on at most 25% below the quote; if that fails it sells at ANY price

Trades use pump.fun's official bonding-curve instructions buy_exact_quote_in_v3 / sell_v3
(github.com/pump-fun/pump-public-docs, docs/instructions/TRADE_V3.md). Coins that have finished their bonding
curve (moved to PumpSwap) are SOLD on PumpSwap with its official sell_v2 (pump_amm.py); buying is curve-only.
Exception: "cashback" coins on PumpSwap can't use sell_v2 - those still need selling in Phantom (the bot alerts you).
"""
import os
import sys
import time
import base64
import random
import struct
import threading
import requests
from dotenv import load_dotenv
from solders.keypair import Keypair
from solders.pubkey import Pubkey
from solders.hash import Hash
from solders.signature import Signature
from solders.instruction import Instruction,AccountMeta
from solders.message import MessageV0
from solders.transaction import VersionedTransaction
from solders.compute_budget import set_compute_unit_limit,set_compute_unit_price
import pump_amm as AMM

load_dotenv()
RPC=os.getenv('PUMP_RPC','https://api.mainnet-beta.solana.com')
PRIORITY_SOL=float(os.getenv('PUMP_PRIORITY_SOL','0.0001'))
BUY_SLIP=float(os.getenv('PUMP_BUY_SLIP','0.15'))
SELL_SLIP=float(os.getenv('PUMP_SELL_SLIP','0.25'))
RESERVE_SOL=0.01          # always left in the wallet so sells / closing accounts can still pay their network fee
FEE_EST=0.02              # used only for the slippage quote (pump.fun's real fee is lower; the real numbers are read after)
CU_LIMIT=200_000

P=Pubkey.from_string
PUMP=P('6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P')
FEE_CONFIG=P('8Wf5TiAheLUqBrKXeYg2JtAFFMWtKdG2BSFgqUcPVwTt')
WSOL=P('So11111111111111111111111111111111111111112')
TOKEN=P('TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA')
TOKEN22=P('TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb')
ATA_PROG=P('ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL')
SYSTEM=P('11111111111111111111111111111111')
BUYBACK=[P(a) for a in ('5YxQFdt3Tr9zJLvkFccqXVUwhdTWJQc1fFg2YPbxvxeD','9M4giFFMxmFGXtc3feFzRai56WbBqehoSeRE5GK7gf7',
                        'GXPFM2caqTtQYC2cJ5yJRi9VDkpsYZXzYdwYpGnLmtDL','3BpXnfJaUTiwXnJNe7Ej1rcbzqTTQUvLShZaWazebsVR',
                        '5cjcW9wExnJJiqgLjq7DEG75Pm6JBgE1hNv4B2vHXUW6','EHAAiTxcdDwQ3U4bU6YcMsQGaekdzLS3B5SmYo46kJtL',
                        '5eHhjP8JaYkz83CWwvGU2uMUXefd3AazWGx4gpcuEEYD','A7hAgCzFw14fejgCp387JUJRMNyz4j89JKnhtKU8piqW')]
BUY_EXACT_IN=bytes([225,247,80,30,213,179,132,136])     # buy_exact_quote_in_v3
SELL=bytes([28,146,222,119,38,196,105,213])             # sell_v3
ERRORS={6002:'price moved up too much (slippage limit) - nothing bought',6003:'price fell too much (slippage limit) - nothing sold',
        6005:'coin already finished its bonding curve (on PumpSwap now)',6020:'buy amount is zero',
        6023:'not enough tokens to sell',6094:'cashback coin (not supported by this trade type)'}


def pda(seeds,prog=PUMP):
    return Pubkey.find_program_address(seeds,prog)[0]


GLOBAL=pda([b'global'])
EVENT_AUTH=pda([b'__event_authority'])


def ata(owner,mint,token_prog):
    return pda([bytes(owner),bytes(token_prog),bytes(mint)],ATA_PROG)


class TradeError(Exception):
    pass


# ---------------------------------------------------------------- wallet + RPC
_KP={}


def wallet():
    if 'kp' not in _KP:
        key=(os.getenv('PUMP_WALLET_KEY') or '').strip()
        if not key:
            raise TradeError('no wallet: put PUMP_WALLET_KEY=<private key of a NEW Phantom account> in .env (see pump_live.py)')
        try:
            _KP['kp']=Keypair.from_base58_string(key)
        except Exception:
            raise TradeError('PUMP_WALLET_KEY in .env is not a valid Solana private key (copy it again from Phantom)')
    return _KP['kp']


def rpc(method,params,tries=5):
    last=None
    for k in range(tries):
        try:
            r=requests.post(RPC,json={'jsonrpc':'2.0','id':1,'method':method,'params':params},timeout=15)
            if r.status_code==429:
                last='Solana RPC rate limit (429)'
                time.sleep(0.5+k)
                continue
            j=r.json()
            if 'error' in j:
                raise TradeError(f'{method}: {j["error"].get("message",j["error"])}')
            return j['result']
        except TradeError:
            raise
        except Exception as e:
            last=e
            time.sleep(0.5+k)
    raise TradeError(f'{method}: Solana RPC not answering ({last})')


def sol_balance(pub=None):
    return rpc('getBalance',[str(pub or wallet().pubkey()),{'commitment':'confirmed'}])['value']


def token_balance(owner,mint,token_prog):
    """raw token units the owner holds (0 if it has no account for this coin)"""
    try:
        return int(rpc('getTokenAccountBalance',[str(ata(owner,mint,token_prog)),{'commitment':'confirmed'}])['value']['amount'])
    except TradeError as e:
        if 'could not find account' in str(e).lower() or 'invalid param' in str(e).lower():
            return 0
        raise


def coin(mint):
    """the coin's token program + live bonding curve (one RPC call)"""
    curve=pda([b'bonding-curve',bytes(mint)])
    m,c=rpc('getMultipleAccounts',[[str(mint),str(curve)],{'encoding':'base64','commitment':'processed'}])['value']
    if not m or not c:
        raise TradeError('coin or its bonding curve not found')
    prog=P(m['owner'])
    if prog not in (TOKEN,TOKEN22):
        raise TradeError(f'unknown token program {prog}')
    raw=base64.b64decode(c['data'][0])
    vt,vq=struct.unpack_from('<QQ',raw,8)
    quote=raw[83:115] if len(raw)>=115 else bytes(32)
    return dict(prog=prog,curve=curve,vt=vt,vq=vq,complete=raw[48]==1,mayhem=len(raw)>81 and raw[81]==1,
                cashback=len(raw)>82 and raw[82]==1,sol_paired=quote in (bytes(32),bytes(WSOL)))


# ---------------------------------------------------------------- instructions
def trade_ix(data,user,mint,prog):
    curve=pda([b'bonding-curve',bytes(mint)])
    W=lambda k:AccountMeta(k,False,True)
    R=lambda k:AccountMeta(k,False,False)
    accs=[R(GLOBAL),R(mint),R(WSOL),R(prog),R(TOKEN),W(curve),W(ata(curve,mint,prog)),W(ata(curve,WSOL,TOKEN)),
          AccountMeta(user,True,True),W(ata(user,mint,prog)),W(ata(user,WSOL,TOKEN)),W(pda([b'user_volume_accumulator',bytes(user)])),
          R(FEE_CONFIG),W(random.choice(BUYBACK)),R(SYSTEM),R(EVENT_AUTH),R(PUMP)]
    return Instruction(PUMP,data,accs)


def create_ata_ix(user,mint,prog):
    """create the wallet's account for this coin if it is missing (idempotent; rent ~0.002 SOL, given back on close)"""
    return Instruction(ATA_PROG,bytes([1]),[AccountMeta(user,True,True),AccountMeta(ata(user,mint,prog),False,True),
                                            AccountMeta(user,False,False),AccountMeta(mint,False,False),
                                            AccountMeta(SYSTEM,False,False),AccountMeta(prog,False,False)])


def close_ata_ix(user,mint,prog):
    """close the (now empty) coin account -> its ~0.002 SOL rent comes back to the wallet"""
    return Instruction(prog,bytes([9]),[AccountMeta(ata(user,mint,prog),False,True),AccountMeta(user,False,True),
                                        AccountMeta(user,True,False)])


def budget(priority_sol):
    micro=int(priority_sol*1e9*1e6/CU_LIMIT)
    return [set_compute_unit_limit(CU_LIMIT),set_compute_unit_price(micro)]


def buy_ixs(user,mint,info,lamports,slip):
    net=lamports*(1-FEE_EST)
    expect=info['vt']-info['vt']*info['vq']/(info['vq']+net)
    min_out=int(expect*(1-slip))
    data=BUY_EXACT_IN+struct.pack('<QQ',int(lamports),max(min_out,1))+b'\x00'
    return budget(PRIORITY_SOL)+[create_ata_ix(user,mint,info['prog']),trade_ix(data,user,mint,info['prog'])],expect


def sell_ixs(user,mint,info,tokens,slip):
    expect=(info['vq']-info['vt']*info['vq']/(info['vt']+tokens))*(1-FEE_EST)
    min_out=0 if slip>=1 else int(expect*(1-slip))
    data=SELL+struct.pack('<QQ',int(tokens),max(min_out,0))
    return budget(PRIORITY_SOL)+[trade_ix(data,user,mint,info['prog'])],expect


# ---------------------------------------------------------------- send + confirm
# ---------------------------------------------------------------- speed: everything a trade needs is fetched BEFORE the trade
# (each call to the public RPC takes ~0.5-0.7 s; a buy used to make 4 of them in a row before sending = ~3 s late)
_C={'bh':None,'bh_t':0.0,'bal':None,'bal_t':0.0}
INFO={}            # mint -> coin() result (token program, sol_paired, cashback): fixed per coin, fetched once
_LOCK=threading.Lock()


def blockhash(max_age=20):
    """a recent blockhash (kept fresh by warm(); valid on chain for ~60 s, so up to 20 s old is safe)"""
    if _C['bh'] and time.time()-_C['bh_t']<max_age:
        return _C['bh']
    h=Hash.from_string(rpc('getLatestBlockhash',[{'commitment':'confirmed'}])['value']['blockhash'])
    _C['bh'],_C['bh_t']=h,time.time()
    return h


def balance_cached(max_age=30):
    if _C['bal'] is not None and time.time()-_C['bal_t']<max_age:
        return _C['bal']
    b=sol_balance()
    _C['bal'],_C['bal_t']=b,time.time()
    return b


def warm():
    """start a background thread that keeps the blockhash (every 5 s) and wallet balance (every 10 s) fresh"""
    if _C.get('thread'):
        return

    def loop():
        while True:
            try:
                if 'list' not in AMM._BUYBACK:
                    AMM.buyback_recipient()          # PumpSwap fee wallets: read once now, not during the first sell
                if time.time()-_C['bh_t']>=5:
                    blockhash(max_age=0)
                if time.time()-_C['bal_t']>=10:
                    balance_cached(max_age=0)
            except Exception:
                pass
            time.sleep(1)
    _C['thread']=threading.Thread(target=loop,daemon=True)
    _C['thread'].start()


def prefetch(mint):
    """read a coin's fixed facts now (before it is bought) so the buy itself needs no extra RPC call. Never raises."""
    m=str(mint)
    if m in INFO:
        return
    try:
        i=coin(P(m))
        with _LOCK:
            INFO[m]=dict(prog=i['prog'],sol_paired=i['sol_paired'],cashback=i['cashback'],mayhem=i['mayhem'])
            if len(INFO)>2000:
                INFO.pop(next(iter(INFO)))
    except Exception:
        pass


def coin_fast(mint,curve=None):
    """coin() without an RPC call when the coin was prefetched and the caller already has its curve
    (curve = (virtual_tokens_raw, virtual_sol_lamports, complete) from the bot's own price read)"""
    i=INFO.get(str(mint))
    if i and curve:
        vt,vq,done=curve
        return dict(i,curve=pda([b'bonding-curve',bytes(mint)]),vt=int(vt),vq=int(vq),complete=bool(done))
    info=coin(mint)
    with _LOCK:
        INFO[str(mint)]=dict(prog=info['prog'],sol_paired=info['sol_paired'],cashback=info['cashback'],mayhem=info['mayhem'])
    return info


def why(err):
    try:
        code=err['InstructionError'][1]['Custom']
        return f'{ERRORS.get(code,"pump.fun error")} (code {code})'
    except Exception:
        return str(err)


def send(ixs,wait=45,preflight=False,explain=None):
    """sign, send, re-send every 1 s until confirmed. Returns the signature. Raises TradeError if it failed.
    preflight=False (trades): no simulation first - saves ~1.2 s; a trade that fails on chain then costs its network fee
    (~0.0001 SOL) instead of nothing. preflight=True: simulate first, a failing tx is rejected for free."""
    kp=wallet()
    tx=VersionedTransaction(MessageV0.try_compile(kp.pubkey(),ixs,[],blockhash()),[kp])
    b64=base64.b64encode(bytes(tx)).decode()
    sig=str(tx.signatures[0])
    rpc('sendTransaction',[b64,{'encoding':'base64','skipPreflight':not preflight,'preflightCommitment':'processed','maxRetries':0}],tries=3)
    t0=last=time.time()
    while time.time()-t0<wait:
        time.sleep(0.15)
        try:
            s=rpc('getSignatureStatuses',[[sig]],tries=2)['value'][0]
        except TradeError:
            s=None
        if s and s.get('confirmationStatus') in ('confirmed','finalized'):
            if s.get('err'):
                raise TradeError(f'transaction failed on chain: {(explain or why)(s["err"])} - {sig}')
            return sig
        if time.time()-last>1:
            last=time.time()
            try:
                rpc('sendTransaction',[b64,{'encoding':'base64','skipPreflight':True,'maxRetries':0}],tries=1)
            except TradeError:
                pass
    raise TradeError(f'not confirmed after {wait}s (it may still land - check the wallet) - {sig}')


def deltas(sig,user,mint):
    """what the transaction really did to the wallet: (SOL change, coin change, rent locked in the coin account)"""
    for _ in range(20):
        tx=rpc('getTransaction',[sig,{'encoding':'json','maxSupportedTransactionVersion':1,'commitment':'confirmed'}],tries=2)
        if tx:
            break
        time.sleep(0.5)
    else:
        return None
    m=tx['meta']
    keys=tx['transaction']['message']['accountKeys']
    u=keys.index(str(user))
    sol=m['postBalances'][u]-m['preBalances'][u]

    def tok(lst):
        return sum(int(b['uiTokenAmount']['amount']) for b in lst or [] if b.get('mint')==str(mint) and b.get('owner')==str(user))
    rent=0
    for prog in (TOKEN,TOKEN22):
        a=str(ata(user,mint,prog))
        if a in keys:
            i=keys.index(a)
            rent=m['postBalances'][i]-m['preBalances'][i]
    return sol,tok(m.get('postTokenBalances'))-tok(m.get('preTokenBalances')),rent


# ---------------------------------------------------------------- the two trades
def buy(mint,lamports,slip=BUY_SLIP,curve=None):
    """spend exactly `lamports` (fees included) on this coin.
    curve = (virtual_tokens_raw, virtual_sol_lamports, complete) the caller just read -> no RPC call before sending
    (if the coin was prefetch()ed). Returns dict(sig, tokens (raw, 6 decimals), cost (lamports really spent, rent of the
    coin account NOT counted), prog, timing)."""
    t0=time.time()
    kp=wallet()
    mint=P(str(mint))
    info=coin_fast(mint,curve)
    if info['complete']:
        raise TradeError(ERRORS[6005])
    if not info['sol_paired']:
        raise TradeError('coin is not paired with SOL - skipped')
    if info['cashback']:
        raise TradeError(ERRORS[6094])
    have=balance_cached()
    need=lamports+int((RESERVE_SOL+0.0025)*1e9)
    if have<need:
        have=balance_cached(max_age=0)                 # cached value may be old: check once more for real
        if have<need:
            raise TradeError(f'wallet has {have/1e9:.4f} SOL, needs {need/1e9:.4f} (trade + rent + {RESERVE_SOL} SOL kept for fees)')
    ixs,expect=buy_ixs(kp.pubkey(),mint,info,lamports,slip)
    _C['bal_t']=0                                       # balance changes now: refresh it on the next background pass
    t_pre=time.time()-t0
    try:
        sig=send(ixs)
    except TradeError as e:
        if 'not confirmed' in str(e):
            time.sleep(3)
            got=token_balance(kp.pubkey(),mint,info['prog'])
            if got>0:                       # it did land after all
                return dict(sig=str(e).split(' - ')[-1],tokens=got,cost=lamports,prog=str(info['prog']),guess=True,
                            t_pre=t_pre,t_conf=time.time()-t0)
        raise
    t_conf=time.time()-t0
    d=deltas(sig,kp.pubkey(),mint)
    if d is None:
        got=token_balance(kp.pubkey(),mint,info['prog'])
        return dict(sig=sig,tokens=got,cost=lamports,prog=str(info['prog']),guess=True,t_pre=t_pre,t_conf=t_conf)
    sol,tok,rent=d
    return dict(sig=sig,tokens=tok,cost=-sol-rent,prog=str(info['prog']),guess=False,t_pre=t_pre,t_conf=t_conf)


def sell(mint,slip=SELL_SLIP,tokens=None,curve=None,background=True):
    """sell EVERYTHING of this coin in the wallet, then close its account (rent comes back).
    tokens = raw amount the bot knows it holds (from the buy) and curve = the bot's fresh price read -> no RPC call
    before sending. Without them (e.g. a retry) the wallet and coin are read first.
    Returns dict(sig, tokens sold, back (lamports gained, the rent refund NOT counted))."""
    t0=time.time()
    kp=wallet()
    mint=P(str(mint))
    info=coin_fast(mint,curve)
    if info['complete']:
        return sell_amm(mint,slip,tokens,background=background)     # graduated: sell on PumpSwap instead
    have=int(tokens) if tokens else token_balance(kp.pubkey(),mint,info['prog'])
    if have<=0:
        raise TradeError('wallet holds none of this coin')
    ixs,expect=sell_ixs(kp.pubkey(),mint,info,have,slip)
    t_pre=time.time()-t0
    sig=send(ixs)
    t_conf=time.time()-t0
    _C['bal_t']=0
    d=deltas(sig,kp.pubkey(),mint)
    back=d[0] if d else int(expect)
    _close_later(kp,mint,info['prog'],background)
    return dict(sig=sig,tokens=have,back=back,guess=d is None,t_pre=t_pre,t_conf=t_conf)


def _close_later(kp,mint,prog,background):
    def close():                            # best effort, separate transaction: a failed close must never undo a sell
        try:
            if token_balance(kp.pubkey(),mint,prog)==0:
                send(budget(0.000005)+[close_ata_ix(kp.pubkey(),mint,prog)],wait=30,preflight=True)
        except TradeError:
            pass
    if background:
        threading.Thread(target=close,daemon=True).start()  # in the background: the sell is done, don't wait for this
    else:
        close()


def sell_amm(mint,slip=SELL_SLIP,tokens=None,pool=None,reserves=None,background=True):
    """sell EVERYTHING of a GRADUATED coin on PumpSwap (sell_v2), then close its account (rent comes back).
    One transaction: open a wrapped-SOL account -> sell into it -> close it (= plain SOL in the wallet).
    pool = AMM.find_pool() result and reserves = (coin raw, SOL lamports) the bot just read -> no RPC call before sending.
    Returns dict(sig, tokens sold, back (lamports gained, rent refund NOT counted))."""
    t0=time.time()
    kp=wallet()
    user=kp.pubkey()
    mint=P(str(mint))
    try:
        pool=pool or AMM.find_pool(mint)
        if not pool:
            raise TradeError('coin finished its bonding curve but its PumpSwap pool was not found - sell it in Phantom')
        if pool['cashback']:
            raise TradeError('cashback coin on PumpSwap: the bot can not sell this type - sell it in Phantom')
        prog=P(pool['base_prog'])
        have=int(tokens) if tokens else token_balance(user,mint,prog)
        if have<=0:
            raise TradeError('wallet holds none of this coin')
        if not reserves:
            reserves=AMM.read_reserves({0:pool}).get(0)
            if not reserves:
                raise TradeError('PumpSwap pool could not be read')
        expect=AMM.quote_sell(reserves[0],reserves[1],have)
        min_out=0 if slip>=1 else int(expect*(1-slip))
        ixs=budget(PRIORITY_SOL)+[AMM.wsol_open_ix(user),AMM.sell_v2_ix(user,mint,pool,have,min_out),AMM.wsol_close_ix(user)]
    except AMM.AmmError as e:
        raise TradeError(str(e))
    t_pre=time.time()-t0
    sig=send(ixs,explain=AMM.why)
    t_conf=time.time()-t0
    _C['bal_t']=0
    d=deltas(sig,user,mint)
    back=d[0] if d else int(expect)
    _close_later(kp,mint,prog,background)
    return dict(sig=sig,tokens=have,back=back,guess=d is None,t_pre=t_pre,t_conf=t_conf,venue='PumpSwap')


def held(mint):
    """raw amount of this coin the wallet holds right now (any token program)"""
    kp=wallet()
    m=P(str(mint))
    prog=(INFO.get(str(mint)) or {}).get('prog')
    progs=[prog] if prog else [TOKEN22,TOKEN]
    return sum(token_balance(kp.pubkey(),m,pg) for pg in progs)


def find_hand_sell(mint,since_ts):
    """the wallet sold this coin itself (e.g. in Phantom after it moved to PumpSwap): find those transactions.
    Returns (lamports got back, [signatures]) or None if no sell of this coin was found yet."""
    kp=wallet()
    sigs=rpc('getSignaturesForAddress',[str(kp.pubkey()),{'limit':40,'commitment':'confirmed'}])
    back=0
    found=[]
    for s in sigs:
        if s.get('err') or (s.get('blockTime') or 0)<since_ts-5:
            continue
        try:
            d=deltas(s['signature'],kp.pubkey(),P(str(mint)))
        except TradeError:
            continue                                     # a transaction we can't read: not ours to judge
        if not d:
            continue
        sol,tok,rent=d
        if tok<0:                                        # sold some of this coin in this transaction
            back+=sol+(rent if rent<0 else 0)            # a closed coin account's rent refund is not trade profit
            found.append(s['signature'])
    return (back,found) if found else None


# ---------------------------------------------------------------- dry run (free: simulateTransaction sends nothing)
def simulate(ixs,payer):
    msg=MessageV0.try_compile(payer,ixs,[],blockhash())
    tx=VersionedTransaction.populate(msg,[Signature.default()])
    r=rpc('simulateTransaction',[base64.b64encode(bytes(tx)).decode(),
                                 {'encoding':'base64','sigVerify':False,'replaceRecentBlockhash':True,'commitment':'processed'}])['value']
    return r


def newest_coins(n=20):
    r=requests.get('https://frontend-api-v3.pump.fun/coins',params=dict(offset=0,limit=50,sort='created_timestamp',order='DESC',
                                                                         includeNsfw='true'),timeout=15)
    j=r.json()
    return [c['mint'] for c in j][:n] if isinstance(j,list) else []


def check():
    kp=wallet()
    bal=sol_balance()
    print(f'wallet {kp.pubkey()}  balance {bal/1e9:.5f} SOL')
    for m in newest_coins():
        try:
            info=coin(P(m))
        except TradeError:
            continue
        if info['complete'] or not info['sol_paired'] or info['cashback']:
            continue
        payer=kp.pubkey() if bal>0.02e9 else BUYBACK[0]      # empty wallet: dry-run as a wallet that has SOL
        ixs,expect=buy_ixs(payer,P(m),info,int(0.01e9),BUY_SLIP)
        r=simulate(ixs,payer)
        who='your wallet' if payer==kp.pubkey() else 'a funded test wallet (yours is empty)'
        if r.get('err'):
            print(f'dry-run buy of 0.01 SOL of {m} as {who}: FAILED {why(r["err"])}')
            for l in (r.get('logs') or [])[-8:]:
                print('   ',l)
        else:
            print(f'dry-run buy of 0.01 SOL of {m} as {who}: OK ({r.get("unitsConsumed")} compute units, '
                  f'~{expect/1e6:,.0f} tokens). nothing was sent.')
        return
    print('no tradable new coin found right now - try again')


if __name__=='__main__':
    a=sys.argv[1:]
    try:
        if a[:1]==['check']:
            check()
        elif a[:1]==['buy'] and len(a)==3:
            px=requests.get('https://api.bitget.com/api/v2/spot/market/tickers',params=dict(symbol='SOLUSDT'),timeout=10).json()
            usd=float(px['data'][0]['lastPr'])
            r=buy(a[1],int(float(a[2])/usd*1e9))
            print(f'BOUGHT {r["tokens"]/1e6:,.0f} tokens for {r["cost"]/1e9:.5f} SOL (${r["cost"]/1e9*usd:.2f})  https://solscan.io/tx/{r["sig"]}')
        elif a[:1]==['sell'] and len(a)==2:
            r=sell(a[1],slip=1.0,background=False)
            print(f'SOLD {r["tokens"]/1e6:,.0f} tokens for {r["back"]/1e9:.5f} SOL  https://solscan.io/tx/{r["sig"]}')
        else:
            print(__doc__)
    except TradeError as e:
        sys.exit(f'stopped: {e}')
