"""PumpSwap (pump.fun's own exchange, where a coin trades after it graduates from its bonding curve).
Read-only helpers (find a coin's pool, read its price) used by pump_sim.py for paper AND live bots, and the
sell_v2 instruction used by pump_live.py. No wallet is needed for anything in this file.

Spec: github.com/pump-fun/pump-public-docs  docs/instructions/PUMP_SWAP_TRADE_V2.md, docs/PUMP_SWAP_README.md,
idl/pump_amm.json. A pool holds two stacks (the coin and wrapped SOL); price = SOL stack / coin stack, and a trade
follows constant product (x*y=k) - the same formula as the bonding curve, so the bot's math carries over unchanged.
"""
import os
import time
import base64
import struct
import requests
from dotenv import load_dotenv
from solders.pubkey import Pubkey
from solders.instruction import Instruction,AccountMeta

load_dotenv()
RPC=os.getenv('PUMP_RPC','https://api.mainnet-beta.solana.com')
P=Pubkey.from_string
AMM=P('pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA')
PUMP=P('6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P')
FEE_PROG=P('pfeeUxB6jkeY1Hxd7CsFCAjcbHA9rWtchMGdZ6VojVZ')
WSOL=P('So11111111111111111111111111111111111111112')
TOKEN=P('TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA')
TOKEN22=P('TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb')
ATA_PROG=P('ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL')
SYSTEM=P('11111111111111111111111111111111')
SELL_V2=bytes([93,246,130,60,231,233,64,178])
POOL_DISC=bytes([241,154,109,4,17,177,109,188])
FEE_EST=0.0125            # only for the slippage quote (PumpSwap's fee depends on market cap); real numbers are read after
ERRORS={6004:'price fell too much (slippage limit) - nothing sold',6079:'cashback coin: PumpSwap v2 sell not supported'}


def pda(seeds,prog):
    return Pubkey.find_program_address(seeds,prog)[0]


def ata(owner,mint,token_prog):
    return pda([bytes(owner),bytes(token_prog),bytes(mint)],ATA_PROG)


GLOBAL_CONFIG=pda([b'global_config'],AMM)
FEE_CONFIG=pda([b'fee_config',bytes(AMM)],FEE_PROG)
EVENT_AUTH=pda([b'__event_authority'],AMM)


class AmmError(Exception):
    pass


def rpc(method,params,tries=4):
    last=None
    for k in range(tries):
        try:
            r=requests.post(RPC,json={'jsonrpc':'2.0','id':1,'method':method,'params':params},timeout=15)
            if r.status_code==429:
                last='rate limit (429)'
                time.sleep(0.5+k)
                continue
            j=r.json()
            if 'error' in j:
                raise AmmError(f'{method}: {j["error"].get("message",j["error"])}')
            return j['result']
        except AmmError:
            raise
        except Exception as e:
            last=e
            time.sleep(0.5+k)
    raise AmmError(f'{method}: Solana RPC not answering ({last})')


def canonical_pool(mint):
    """the pool pump.fun creates when a coin graduates: seeds [pool, index 0, pool-authority(mint), mint, WSOL]"""
    mint=P(str(mint))
    auth=pda([b'pool-authority',bytes(mint)],PUMP)
    return pda([b'pool',struct.pack('<H',0),bytes(auth),bytes(mint),bytes(WSOL)],AMM)


def parse_pool(raw):
    if raw[:8]!=POOL_DISC:
        raise AmmError('not a PumpSwap pool account')
    o=8+1+2
    key=lambda i:str(Pubkey.from_bytes(raw[i:i+32]))
    creator,base,quote,lp,vb,vq=(key(o+32*k) for k in range(6))
    o+=32*6+8                                            # + lp_supply
    coin_creator=key(o)
    o+=32
    mayhem=len(raw)>o and raw[o]==1
    cashback=len(raw)>o+1 and raw[o+1]==1
    vqr=int.from_bytes(raw[o+2:o+18],'little',signed=True) if len(raw)>=o+18 else 0   # virtual_quote_reserves (i128)
    return dict(base_mint=base,quote_mint=quote,base_vault=vb,quote_vault=vq,coin_creator=coin_creator,
                mayhem=mayhem,cashback=cashback,vqr=vqr)


def find_pool(mint):
    """-> static pool info (all strings/bools, JSON-safe) or None if the coin has no PumpSwap pool (yet)"""
    pool=canonical_pool(mint)
    acc=rpc('getMultipleAccounts',[[str(pool),str(mint)],{'encoding':'base64','commitment':'processed'}])['value']
    if not acc[0]:
        return None
    if not acc[1]:
        raise AmmError('coin mint not found')
    info=parse_pool(base64.b64decode(acc[0]['data'][0]))
    if info['base_mint']!=str(mint) or info['quote_mint']!=str(WSOL):
        raise AmmError('pool is not this coin / SOL')
    prog=acc[1]['owner']
    if prog not in (str(TOKEN),str(TOKEN22)):
        raise AmmError(f'unknown token program {prog}')
    return dict(pool=str(pool),base_prog=prog,**{k:info[k] for k in ('base_vault','quote_vault','coin_creator','mayhem','cashback')})


def _amount(acc):
    return struct.unpack_from('<Q',base64.b64decode(acc['data'][0]),64)[0]      # SPL token account: amount at byte 64


def read_reserves(pools):
    """pools: {key: pool info}. One RPC call for up to 33 pools -> {key: (coin reserve raw, effective SOL reserve lamports)}"""
    out={}
    items=list(pools.items())
    for i in range(0,len(items),33):
        part=items[i:i+33]
        addrs=[a for _,p in part for a in (p['pool'],p['base_vault'],p['quote_vault'])]
        vals=rpc('getMultipleAccounts',[addrs,{'encoding':'base64','commitment':'processed'}])['value']
        for k,(key,p) in enumerate(part):
            pa,ba,qa=vals[3*k:3*k+3]
            if not (pa and ba and qa):
                continue
            vqr=parse_pool(base64.b64decode(pa['data'][0]))['vqr']
            base,quote=_amount(ba),_amount(qa)+vqr
            if base>0 and quote>0:
                out[key]=(base,quote)
    return out


def quote_sell(base_res,quote_res,tokens,fee=FEE_EST):
    """lamports out for selling `tokens` raw units (constant product, minus the fee estimate)"""
    return (quote_res-base_res*quote_res/(base_res+tokens))*(1-fee)


_BUYBACK={}


def buyback_recipient():
    """the 8 buyback fee wallets are listed in PumpSwap's GlobalConfig; the trade takes the WSOL account of any one"""
    if 'list' not in _BUYBACK:
        raw=base64.b64decode(rpc('getAccountInfo',[str(GLOBAL_CONFIG),{'encoding':'base64'}])['value']['data'][0])
        o=8+32+8+8+1+32*8+8+32+32+32+1+32*7+1             # fields before buyback_fee_recipients (see idl GlobalConfig)
        _BUYBACK['list']=[Pubkey.from_bytes(raw[o+32*k:o+32*k+32]) for k in range(8)]
    import random
    return ata(random.choice(_BUYBACK['list']),WSOL,TOKEN)


def sell_v2_ix(user,mint,pool,tokens,min_out):
    W=lambda k:AccountMeta(k,False,True)
    R=lambda k:AccountMeta(k,False,False)
    bp=P(pool['base_prog'])
    accs=[W(P(pool['pool'])),AccountMeta(user,True,True),R(GLOBAL_CONFIG),R(P(str(mint))),R(WSOL),
          W(ata(user,P(str(mint)),bp)),W(ata(user,WSOL,TOKEN)),W(P(pool['base_vault'])),W(P(pool['quote_vault'])),
          R(bp),R(TOKEN),R(SYSTEM),W(pda([b'user_volume_accumulator',bytes(user)],AMM)),R(FEE_CONFIG),
          W(buyback_recipient()),R(EVENT_AUTH),R(AMM)]
    return Instruction(AMM,SELL_V2+struct.pack('<QQ',int(tokens),max(int(min_out),0)),accs)


def wsol_open_ix(user):
    """create the wallet's wrapped-SOL account (idempotent): PumpSwap pays the sale into it"""
    return Instruction(ATA_PROG,bytes([1]),[AccountMeta(user,True,True),AccountMeta(ata(user,WSOL,TOKEN),False,True),
                                            AccountMeta(user,False,False),AccountMeta(WSOL,False,False),
                                            AccountMeta(SYSTEM,False,False),AccountMeta(TOKEN,False,False)])


def wsol_close_ix(user):
    """close it again in the same transaction: everything in it (the sale + its rent) becomes normal SOL"""
    return Instruction(TOKEN,bytes([9]),[AccountMeta(ata(user,WSOL,TOKEN),False,True),AccountMeta(user,False,True),
                                         AccountMeta(user,True,False)])


def why(err):
    try:
        code=err['InstructionError'][1]['Custom']
        return f'{ERRORS.get(code,"PumpSwap error")} (code {code})'
    except Exception:
        return str(err)
