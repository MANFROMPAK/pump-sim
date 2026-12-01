"""pump.fun "sniper" SIMULATOR - paper only. NO wallet, NO keys, NO transactions, NO money of any kind.
   ...UNLESS you add the word "live": then every buy and sell is a REAL Solana transaction from your wallet (pump_live.py).

    python pump_sim.py

It only READS two free public data sources:
  - PumpPortal's free websocket (wss://pumpportal.fun/api/data): announces each new pump.fun coin
    (backup when PumpPortal is down: pump.fun's own CreateEvents via Solana's public RPC websocket, PUMP_RPC_WS)
  - Solana's public RPC (api.mainnet-beta.solana.com): reads each coin's bonding-curve account = its real on-chain price
Every buy and sell is simulated on this computer with the bonding-curve formula (so your own size moves the price).

Rules (change in .env):
  PUMP_TAKE=0.5        chance of taking each new coin when a slot is free (random picks)
  PUMP_DELAY=0         seconds between seeing a new coin and the simulated buy (0 = as soon as possible: the first
                       price read, ~1 s after the feed announces it; snipers in the launch block are still earlier)
  PUMP_TP=0.10         sell when the trade is up 10% AFTER fees (what you'd really get back)
  PUMP_SL=0.30         sell when it is down 30% after fees
  PUMP_HOLD=300        sell after 5 minutes whatever happens
  PUMP_SIZE=2          dollars per trade, PUMP_MAXPOS=50 trades at once, start $100
                       (on $2 the network fee per buy+sell is ~3-4% of the trade on its own)
  PUMP_FEE=0.01        trading fee each way (set it to pump.fun's current rate)
  PUMP_TX_SOL=0.0005   Solana network + priority fee per transaction (one to buy, one to sell)
Sells are simulated 1 second after the exit is triggered, at the price THEN (a rug in that second hits you).
"""
from paths import f as _path
import os
import sys
import csv
import json
import time
import base64
import random
import struct
import asyncio
import logging
import requests
import websockets
from datetime import datetime,timezone
from dotenv import load_dotenv

load_dotenv()
# optional market-cap version:  python pump_sim.py 5k   /   python pump_sim.py 10k
# watches every new coin and buys only once its market cap reaches that many dollars (asap at that moment)
#   python pump_sim.py mayhem [5k|10k]  -> the same bots for MAYHEM-mode coins only (pump.fun's AI agent trades them for 24 h)
# the normal bots skip mayhem coins, so each group is compared like with like
#   add "nostop" to any of them to run WITHOUT the stop-loss (still sells at +TP or after PUMP_HOLD seconds)
#   add "allin" to put the WHOLE balance into one coin at a time (compounding: win 10% on $100 -> next trade is $110)
#   python pump_sim.py movers [5k|10k] -> picks coins from pump.fun's MOVERS list (explore page: coins moving fast right
#   now, old or brand-new) instead of brand-new launches. Only coins still on the pump.fun bonding curve (graduated ones
#   trade on PumpSwap, which this bot can't price or trade). Own files: sim_pump_movers...
ARGS=[a.lower().strip() for a in sys.argv[1:]]
MAYHEM='mayhem' in ARGS
MOVERS='movers' in ARGS
if MAYHEM and MOVERS:
    sys.exit('choose "mayhem" OR "movers", not both')
if MOVERS and any(a.startswith('devsold') for a in ARGS):
    sys.exit('"devsold" does not work with movers (old coins: how much the dev started with is unknown)')
NOSTOP='nostop' in ARGS
ALLIN='allin' in ARGS
#   add "holders15" (any number) to only buy coins held by at least that many wallets (bonding curve not counted)
MIN_HOLDERS=int(os.getenv('PUMP_MIN_HOLDERS','0'))
for a in list(ARGS):
    if a.startswith('holders') and a[7:].isdigit():
        MIN_HOLDERS=int(a[7:])
        ARGS.remove(a)
#   add "dev10" (any number 1-99) to never buy a coin whose creator (dev) wallet still holds more than 10% of the supply
#   at the moment it would be bought - a dev sitting on a big bag can dump it on you (rug). Checked right before each buy
#   (one quick RPC call); a coin that fails is kept on watch in case the dev sells down. Own files: ..._dev10
DEV_ARG=None
for a in list(ARGS):
    if a.startswith('dev') and a[3:].isdigit() and 0<int(a[3:])<100:
        DEV_ARG=int(a[3:])
        ARGS.remove(a)
DEV_MAX=DEV_ARG/100 if DEV_ARG else None
#   add "devsold90" (any number 1-100) to buy a coin only AFTER its creator (dev) wallet has sold at least 90% of the most
#   it ever held (devsold100 = sold everything). The dev's balance is read every ~2 s (free, batched); "most it ever held"
#   is the biggest balance the bot saw, so a dev who dumped before the bot's first look is never counted as sold.
#   Launch mode: every new coin is watched for PUMP_DEVSOLD_WATCH s (300) and bought the moment the dev has dumped.
#   Market-cap mode (e.g. "10k devsold90"): an extra condition at the buy level. Not for movers (old coins: the dev's
#   starting bag is unknown). Note: a dev who MOVES the tokens to another wallet also counts as "sold". Own files: ..._devsold90
DEVSOLD_ARG=None
for a in list(ARGS):
    if a.startswith('devsold') and a[7:].isdigit() and 0<int(a[7:])<=100:
        DEVSOLD_ARG=int(a[7:])
        ARGS.remove(a)
DEVSOLD=DEVSOLD_ARG/100 if DEVSOLD_ARG else None
DEVSOLD_WATCH=float(os.getenv('PUMP_DEVSOLD_WATCH','300'))
#   add "top15" (any number 1-99) to never buy a coin where ONE wallet (the dev or anyone else; the bonding curve doesn't
#   count) holds more than 15% of the supply right before the buy - a big holder can dump on you (rug) just like a dev.
#   One free RPC call per buy (~1 s). Market-cap mode keeps watching a coin that fails, in case the big holder sells.
#   Own files: ..._top15
TOP_ARG=None
for a in list(ARGS):
    if a.startswith('top') and a[3:].isdigit() and 0<int(a[3:])<100:
        TOP_ARG=int(a[3:])
        ARGS.remove(a)
TOP_MAX=TOP_ARG/100 if TOP_ARG else None
#   add "top20sum45" (1-99) to never buy a coin where the 20 biggest wallets TOGETHER hold more than 45% of the supply.
#   Catches rugs spread over dozens of small wallets that bought in different blocks (top15 and bundle20 miss those).
#   Same free RPC call as top15. Own files: ..._top20sum45
TOPSUM_ARG=None
for a in list(ARGS):
    if a.startswith('top20sum') and a[8:].isdigit() and 0<int(a[8:])<100:
        TOPSUM_ARG=int(a[8:])
        ARGS.remove(a)
TOPSUM_MAX=TOPSUM_ARG/100 if TOPSUM_ARG else None
#   add "watch30" (minutes, 1-1440) (market-cap mode) to keep watching each new coin for 30 min instead of PUMP_WATCH,
#   so coins that reach the level later are bought too. Own files: ..._watch30
WATCH_ARG=None
for a in list(ARGS):
    if a.startswith('watch') and a[5:].isdigit() and 0<int(a[5:])<=1440:
        WATCH_ARG=int(a[5:])
        ARGS.remove(a)
#   add "bundle20" (any number 1-99) to never buy a coin where groups of wallets that made their FIRST buy in the same
#   block (3+ wallets, each still holding 0.5%+) together hold more than 20% of the supply. That is how a "bundle" rug
#   looks: one person splits his tokens over dozens of wallets so none of them looks big (top15 can't see it), then
#   sells them all in one block. Reads pump.fun's free trade list right before the buy (~1-3 s).
#   Own files: ..._bundle20
BUNDLE_ARG=None
for a in list(ARGS):
    if a.startswith('bundle') and a[6:].isdigit() and 0<int(a[6:])<100:
        BUNDLE_ARG=int(a[6:])
        ARGS.remove(a)
BUNDLE_MAX=BUNDLE_ARG/100 if BUNDLE_ARG else None
TAPES={}                 # mint -> {ordinalKey: trade}, so a re-check only downloads trades it hasn't seen
TAPE_URL='https://frontend-api-v3.pump.fun/trades/solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp/{}'
DEVSOLD_EVERY=2.0
#   add "jump50" (any number) (market-cap / movers mode) to never buy a coin whose market cap ever rose more than 50% in
#   ONE price read (~1 s, a single 1s candle) while the bot was watching it. That is one wallet (or a bundle) buying a big
#   chunk at once and then sitting on it: the chart goes flat after the big green candle and crashes when that buyer
#   sells. The launch candle itself (the dev's buy in the create transaction) happens before the first read, so it never
#   counts. Own files: ..._jump50
JUMP_ARG=None
for a in list(ARGS):
    if a.startswith('jump') and a[4:].isdigit() and 0<int(a[4:])<=1000:
        JUMP_ARG=int(a[4:])
        ARGS.remove(a)
JUMP=JUMP_ARG/100 if JUMP_ARG else None
#   add "sellheavy" (market-cap mode) to buy only while the last 60 s of trades had MORE SOL sold than bought - the coin
#   sits at the level calmly / dipping instead of in a buying frenzy (frenzies are what rug right after). In mc_replay on
#   404 recorded coins at $20k this turned -$8.52 (110 trades) into +$2.32 (44 trades), positive on the held-back 30% too.
#   add "buyers20" (any number) to buy only if at least 20 different wallets bought in the last 60 s.
#   Both read pump.fun's free trade list right before the buy (same one as bundle20). Own files: ..._sellheavy_buyers20
SELLHEAVY='sellheavy' in ARGS
if SELLHEAVY:
    ARGS.remove('sellheavy')
BUYERS_ARG=None
for a in list(ARGS):
    if a.startswith('buyers') and a[6:].isdigit() and 0<int(a[6:])<=1000:
        BUYERS_ARG=int(a[6:])
        ARGS.remove(a)
#   add "hold180" (any number of seconds) to sell a trade that hasn't hit its target / stop after 180 s instead of the
#   default PUMP_HOLD (300 s). Own files: ..._hold180, so it can run next to the same bot and be compared
#   add "notime" (same as "hold0") for NO time limit at all: a trade is only sold at its target or its stop-loss
#   (with "nostop" too, only at the target - a coin that never gets there stays open and keeps its trade slot). Own files: ..._hold0
HOLD_ARG=None
for a in list(ARGS):
    if a.startswith('hold') and a[4:].isdigit() and 0<=int(a[4:])<=86400:
        HOLD_ARG=int(a[4:])
        ARGS.remove(a)
    elif a=='notime':
        HOLD_ARG=0
        ARGS.remove(a)
NOTIME=HOLD_ARG==0
JUMP_GAP=4.5           # only reads at most this many seconds apart count as "one candle" (coins over 90 s old are read every ~3 s)
#   add "sl50" (any number) to use a 50% stop-loss instead of the default 30% (own files: ..._sl50)
SL_ARG=None
for a in list(ARGS):
    if a.startswith('sl') and a[2:].isdigit() and 0<int(a[2:])<100:
        SL_ARG=int(a[2:])
        ARGS.remove(a)
#   add "tp5" (any number) to sell at +5% after fees instead of the default +10% (own files: ..._tp5)
TP_ARG=None
for a in list(ARGS):
    if a.startswith('tp') and a[2:].isdigit() and 0<int(a[2:])<1000:
        TP_ARG=int(a[2:])
        ARGS.remove(a)
#   add "guard" (mayhem only) to skip mayhem coins whose AI agent is already paused/completed, and to sell at once
#   when the agent pauses or completes during a trade (own files: ..._guard)
#   add "size10" (any dollar amount) for $10 per trade instead of $2 (not with allin). Max open trades becomes
#   start balance / size (e.g. $100 / $10 = 10 at once, capped at 50). own files: ..._size10
SIZE_ARG=None
for a in list(ARGS):
    if a.startswith('size'):
        try:
            v=float(a[4:])
        except ValueError:
            continue
        if 0<v<=1e6:
            SIZE_ARG=v
            ARGS.remove(a)
#   PROFIT PROTECTION (so one bad coin can't take back everything you made). Each gets its own files:
#   add "pct10"  -> each trade is 10% of the TRADING balance (balance minus the vault), instead of a fixed $ size.
#                   Not with allin. Unless you also give maxN, at most 3 trades are open at once.
#   add "bank50" -> every time the trading balance makes a new high, 50% of the new profit goes into a VAULT
#                   that is never traded again (the vault still counts in the total balance)
#   add "peak25" -> stop buying once the trading balance is 25% below its highest point (pauses like the kill switch;
#                   "Continue trading" on the dashboard re-arms it from the current balance)
#   add "cool2"  -> after 2 rug-sized losses in a row (-40% or worse) take no new trades for 30 min (PUMP_COOL_MIN)
#   add "split5" -> DIVIDE AND CONQUER (paper only): starts as ONE main bot with the whole balance. Each time a bot makes
#                   a profit it keeps only its own stake: 50% of the profit goes to the VAULT (never traded) and 50% starts
#                   a NEW sub-bot (at most 5 sub-bots; once all 5 exist, that 50% tops up a sub-bot instead, taking
#                   turns #1, #2 ... #5, #1 ...). Every bot holds one coin
#                   at a time, never the same coin as another bot. Each bot goes all-in with its own money, or uses pctN
#                   of it if you add pctN. A bot left with under $1 is retired (its dust goes to the vault).
SPLIT_ARG=None
for a in list(ARGS):
    if a.startswith('split') and a[5:].isdigit() and 0<int(a[5:])<=20:
        SPLIT_ARG=int(a[5:])
        ARGS.remove(a)
if SPLIT_ARG and ('live' in ARGS or 'allin' in ARGS):
    sys.exit('"split" is paper only and already all-in per bot (use pctN for smaller bets) - remove live / allin')
MIN_BOT=1.0
PCT_ARG=BANK_ARG=PEAK_ARG=COOL_ARG=None
for a in list(ARGS):
    for pre in ('pct','bank','peak','cool'):
        if a.startswith(pre) and a[len(pre):].isdigit() and 0<int(a[len(pre):])<100:
            v=int(a[len(pre):])
            if pre=='pct': PCT_ARG=v
            elif pre=='bank': BANK_ARG=v
            elif pre=='peak': PEAK_ARG=v
            else: COOL_ARG=v
            ARGS.remove(a)
            break
if PCT_ARG and 'allin' in ARGS:
    sys.exit('choose "pct" OR "allin", not both')
COOL_SEC=float(os.getenv('PUMP_COOL_MIN','30'))*60
RUG=-40.0       # a loss this big (in %) counts as rug-sized for cool
#   add "max5" (any number) for at most 5 open trades at once (remembered in the state file, so Rerun keeps it)
#   add "budget30" for a $30 start balance / total budget instead of $100 (paper, PUMP_CAPITAL) or PUMP_LIVE_BUDGET (live).
#   Remembered too. A new budget
#   starts the balance again from that amount (only when no trade is open); the trades file keeps the history.
MAX_ARG=None
BUDGET_ARG=None
#   add "age120" (market-cap mode) to never buy a coin that reached the level less than 120 s after launch: those very
#   fast pumps (e.g. launch -> $14k in 36 s) mostly chop around and crash. Own files (..._age120)
MIN_AGE=0
for a in list(ARGS):
    if a.startswith('age') and a[3:].isdigit() and 0<int(a[3:])<=3600:
        MIN_AGE=int(a[3:])
        ARGS.remove(a)
for a in list(ARGS):
    if a.startswith('max') and a[3:].isdigit() and 0<int(a[3:])<=1000:
        MAX_ARG=int(a[3:])
        ARGS.remove(a)
    elif a.startswith('budget'):
        try:
            v=float(a[6:])
        except ValueError:
            continue
        if 0<v<=1e6:
            BUDGET_ARG=v
            ARGS.remove(a)
#   add "fresh" (market-cap mode) to buy ONLY coins seen below the level that are now rising into it for the first time:
#   a coin that was ever above the buy range (or was already above the level when first seen) is never bought
FRESH='fresh' in ARGS
#   add "nodip" (market-cap mode) to never buy a coin that has ever been more than 5% (PUMP_DIP_TOL) above its price
#   right now: it must be AT its high when bought, not on the way back down from a bigger pump. Checked against every
#   price read since the bot first saw the coin, pump.fun's all-time high when first seen, and - right before buying -
#   pump.fun's last 100 trades (catches a spike between two reads, e.g. $12k -> $27k -> $22k in 2 s). Own files: ..._nodip
NODIP='nodip' in ARGS
#   add "slip10" (any number, market-cap mode) = a real slippage limit: if the price at the moment the buy lands is more
#   than 10% above the price the bot decided to buy at, the buy is CANCELLED (like a pump.fun buy failing on its max
#   slippage). Stops buying the top of a sudden spike. Own files: ..._slip10
SLIP_ARG=None
#   add "drop5" (any number, market-cap mode) = the other side of the slippage limit: if the price at the moment the buy
#   lands is more than 5% BELOW the price the bot decided to buy at, the buy is CANCELLED - the coin is already being
#   dumped. Own files: ..._drop5
DROP_ARG=None
#   add "upto21k" (market-cap mode) = the top of the buy range: with 19k the bot then buys only while the market cap is
#   $19,000-$21,000 instead of the default $19,000-$23,750 (25% above the level, PUMP_MAX_OVER). Own files: ..._upto21k
UPTO_ARG=None
for a in list(ARGS):
    if a.startswith('upto'):
        v=a[4:]
        try:
            UPTO_ARG=float(v[:-1])*1000 if v.endswith('k') else float(v)
        except ValueError:
            continue
        ARGS.remove(a)
for a in list(ARGS):
    if a.startswith('slip') and a[4:].isdigit() and 0<int(a[4:])<=100:
        SLIP_ARG=int(a[4:])
        ARGS.remove(a)
    elif a.startswith('drop') and a[4:].isdigit() and 0<int(a[4:])<100:
        DROP_ARG=int(a[4:])
        ARGS.remove(a)
DIP_TOL=float(os.getenv('PUMP_DIP_TOL','0.05'))
#   add "instant" (market-cap mode) to buy AT ONCE at the market price the moment the coin enters the buy range, instead of
#   sending the order and filling on the next price read ~1 s later. Live: the real transaction goes out immediately.
#   Own files (..._instant), so it can run next to the same bot without it and be compared.
INSTANT='instant' in ARGS
#   add "live" to trade REAL money from the wallet in .env (PUMP_WALLET_KEY). Own files: ..._live. Limits (.env):
#   PUMP_LIVE_BUDGET=20 dollars the bot may use in total, PUMP_LIVE_MAX_TRADE=10 most dollars in one trade,
#   size defaults to $5 (use sizeN). The kill switch (-15%) pauses it like the sims.
#   "allin live": every trade uses the bot's WHOLE balance (budget + profits so far, compounding), one coin at a time.
#   PUMP_LIVE_MAX_TRADE does not cap all-in; each buy is still capped by what the wallet really holds (minus the SOL
#   kept back for fees / rent), so it never tries to spend more than is there.
LIVE='live' in ARGS
GUARD='guard' in ARGS and MAYHEM
if 'guard' in ARGS and not MAYHEM:
    print('note: "guard" only works for mayhem snipers - ignored')
ARGS=[a for a in ARGS if a not in ('mayhem','movers','nostop','allin','guard','fresh','live','instant','nodip')]
ARG=ARGS[0] if ARGS else ''
MCAP=None
if ARG:
    try:
        MCAP=float(ARG[:-1])*1000 if ARG.endswith('k') else float(ARG)
    except ValueError:
        sys.exit('usage: python pump_sim.py [mayhem|movers] [5k|10k|any dollar amount]')
WATCH_LIMIT=int(os.getenv('PUMP_WATCH_LIMIT','400'))   # coins watched at once (was 95 - it was full and missed new coins)
WATCH_FAST=90         # coins younger than this (s) are priced every second, older ones every 3 s (keeps the free RPC happy)
WATCH_MAX=float(os.getenv('PUMP_WATCH','600'))   # stop watching a coin that hasn't reached the market cap after 10 min
if WATCH_ARG:
    WATCH_MAX=WATCH_ARG*60.0
    WATCH_LIMIT=max(WATCH_LIMIT,30*WATCH_ARG)     # ~26 new coins a minute: room for all of them for the whole watch
SUPPLY=1e9                                       # every pump.fun coin has 1 billion tokens
TAKE=float(os.getenv('PUMP_TAKE','0.5'))
DELAY=float(os.getenv('PUMP_DELAY','0'))
TP=TP_ARG/100 if TP_ARG else float(os.getenv('PUMP_TP','0.10'))
MAX_OVER=float(os.getenv('PUMP_MAX_OVER','0.25'))
if UPTO_ARG and MCAP:
    if UPTO_ARG<=MCAP:
        sys.exit(f'upto must be above the buy level (${MCAP:,.0f})')
    MAX_OVER=UPTO_ARG/MCAP-1
# market-cap mode: buy only up to 25% ABOVE the level (e.g. 10k -> 10k-12.5k), never a coin
                                                        # that already ran far past it (all-in used to grab a $10k coin on a $1.2k sniper)
EXIT_EVERY=float(os.getenv('PUMP_EXIT_EVERY','0.5'))   # open trades: price checked this often (s), so short spikes to the target aren't missed
SL=SL_ARG/100 if SL_ARG else float(os.getenv('PUMP_SL','0.30'))
HOLD=float('inf') if NOTIME else float(HOLD_ARG) if HOLD_ARG else float(os.getenv('PUMP_HOLD','300'))
SIZE=SIZE_ARG if SIZE_ARG else float(os.getenv('PUMP_LIVE_SIZE' if LIVE else 'PUMP_SIZE','5' if LIVE else '2'))
MAXPOS=int(os.getenv('PUMP_MAXPOS','50'))
CAPITAL=float(os.getenv('PUMP_LIVE_BUDGET','20')) if LIVE else float(os.getenv('PUMP_CAPITAL','100'))
LIVE_MAX=float(os.getenv('PUMP_LIVE_MAX_TRADE','10'))
if LIVE:
    SIZE=min(SIZE,LIVE_MAX)
if SIZE_ARG or LIVE:
    MAXPOS=max(1,min(MAXPOS,int(CAPITAL//SIZE)))   # each trade can really be that size
FEE=float(os.getenv('PUMP_FEE','0.01'))
TXSOL=float(os.getenv('PUMP_TX_SOL','0.0005'))
SELL_DELAY=1.0
KILL=0.15                  # not used in split mode (each bot runs until it is out of money)
FEED='wss://pumpportal.fun/api/data'
RPC=os.getenv('PUMP_RPC','https://api.mainnet-beta.solana.com')
MOVERS_EVERY=float(os.getenv('PUMP_MOVERS_EVERY','5'))       # movers: how often (s) the Movers list is read
MOVERS_COOLDOWN=float(os.getenv('PUMP_MOVERS_COOLDOWN','900')) # movers: a coin is looked at again only this long (s) after
                                                               # it was last picked / dropped / sold (no buying the same coin
                                                               # over and over while it sits on the list)
SUF=(('_mayhem' if MAYHEM else '_movers' if MOVERS else '')+(f'_{ARG}' if MCAP else '')+('_nostop' if NOSTOP else '')+(f'_sl{SL_ARG}' if SL_ARG and not NOSTOP else '')+(f'_tp{TP_ARG}' if TP_ARG and TP_ARG!=10 else '')+(f'_size{SIZE_ARG:g}' if SIZE_ARG and not ALLIN else '')+('_allin' if ALLIN else '')+('_fresh' if FRESH and MCAP else '')+('_nodip' if NODIP and MCAP else '')+(f'_slip{SLIP_ARG}' if SLIP_ARG and MCAP else '')+(f'_drop{DROP_ARG}' if DROP_ARG and MCAP else '')+(f'_upto{UPTO_ARG/1000:g}k' if UPTO_ARG and MCAP else '')+('_guard' if GUARD else '')+(f'_pct{PCT_ARG}' if PCT_ARG else '')+(f'_bank{BANK_ARG}' if BANK_ARG else '')+(f'_peak{PEAK_ARG}' if PEAK_ARG else '')+(f'_cool{COOL_ARG}' if COOL_ARG else '')+(f'_split{SPLIT_ARG}' if SPLIT_ARG else '')
     +(f'_holders{MIN_HOLDERS}' if MIN_HOLDERS>0 else '')+(f'_dev{DEV_ARG}' if DEV_ARG else '')+(f'_devsold{DEVSOLD_ARG}' if DEVSOLD_ARG else '')+(f'_top{TOP_ARG}' if TOP_ARG else '')+(f'_top20sum{TOPSUM_ARG}' if TOPSUM_ARG else '')+(f'_bundle{BUNDLE_ARG}' if BUNDLE_ARG else '')+(f'_jump{JUMP_ARG}' if JUMP_ARG else '')+('_sellheavy' if SELLHEAVY else '')+(f'_buyers{BUYERS_ARG}' if BUYERS_ARG else '')+(f'_hold{HOLD_ARG}' if HOLD_ARG is not None else '')+(f'_age{MIN_AGE}' if MIN_AGE and MCAP else '')+(f'_watch{WATCH_ARG}' if WATCH_ARG and MCAP else '')+('_instant' if INSTANT and MCAP else '')+('_live' if LIVE else ''))
if ALLIN:
    MAXPOS=1          # one coin at a time, with everything
S=_path(f'sim_pump{SUF}.json')
CONTREQ=S[:-5]+'.continue'  # the dashboard's continue-after-kill-switch button drops this file
SELLREQ=S[:-5]+'.sell'      # the dashboard's urgent-sell button drops this file; we sell and delete it
TRADES=_path(f'sim_pump_trades{SUF}.csv')

try:
    sys.stdout.reconfigure(errors='replace')
except Exception:
    pass
logging.basicConfig(level=logging.INFO,format='%(asctime)s %(message)s',
                    handlers=[logging.FileHandler(_path(f'sim_pump{SUF}.log'),encoding='utf-8'),logging.StreamHandler(sys.stdout)])
log=logging.getLogger()
st=json.load(open(S)) if os.path.exists(S) else {'trades':{}}
if BUDGET_ARG and st.get('cap') not in (None,BUDGET_ARG) and st['trades']:
    print(f'note: trades are still open - keeping the old budget ${st["cap"]:g}; restart with budget{BUDGET_ARG:g} once they are sold')
    CAPITAL=st['cap']
elif BUDGET_ARG:
    CAPITAL=BUDGET_ARG
elif st.get('cap'):
    CAPITAL=st['cap']                     # keep the budget it was last started with
MAXPOS=1 if ALLIN else max(1,min(int(os.getenv('PUMP_MAXPOS','50')),int(CAPITAL//SIZE)))   # each trade can really be that size
if MAX_ARG:
    st['maxpos']=MAX_ARG
elif st.get('maxpos'):
    MAX_ARG=st['maxpos']                  # remembered from the last start
if MAX_ARG and not ALLIN:
    MAXPOS=max(1,min(MAXPOS,MAX_ARG))
if PCT_ARG:
    MAXPOS=MAX_ARG if MAX_ARG else 3           # % sizing: the trade count is not tied to a $ size
if st.get('cap')!=CAPITAL and not st['trades']:
    st.update(cap=CAPITAL,pnl=0.0,vault=0.0,peak=CAPITAL,bad_streak=0)
    st.pop('cool_until',None)
    st.pop('bots',None)
    st.pop('traded',None)
    st.pop('retired',None)
    st.pop('split_log',None)
    st.pop('split_start',None)
    st.pop('kill_base',None)              # new budget/balance -> kill switch counts from it
    st.pop('paused',None)
if SPLIT_ARG:
    if not st.get('bots'):
        st['bots']=[dict(id=0,money=CAPITAL+st.get('pnl',0.0)-st.get('vault',0.0),parent=None,seed=CAPITAL,
                         born=time.time(),trades=0,wins=0,pnl=0.0,vaulted=0.0)]   # one main bot with everything
        st['next_bot']=1
        st['retired']=[]
        st['split_log']=[]
    st.setdefault('split_start',time.time())
    MAXPOS=len(st['bots'])
    if st.get('paused') and not PEAK_ARG:
        st['paused']=False                    # split mode has no kill switch: un-pause a run the old switch had paused
TRADED=set(st.get('traded',[]))   # split mode: every coin any bot ever bought - never bought again
SOLUSD={'px':None,'t':0}
pending=[]      # coins waiting for their simulated buy
INFLIGHT={}     # live: real buys sent but not confirmed yet (they count as open trades)
if LIVE:
    import pump_live as LV
import pump_amm as AM          # PumpSwap: where a coin trades after it graduates (read-only here; selling is in pump_live)
AMMP={}         # bonding-curve key -> PumpSwap pool info, for open trades whose coin graduated (priced from the pool)
GRAD_WAIT=60    # seconds to keep looking for a graduated coin's PumpSwap pool before giving up on it
watch={}        # market-cap mode: new coins being watched until they reach MCAP


def save():
    json.dump(st,open(S,'w'),indent=1,default=str)


def equity():
    return CAPITAL+st['pnl']


def trading():
    """balance the bot may still trade with: everything minus the banked vault"""
    return equity()-st.get('vault',0.0)


def peak_hit():
    return bool(PEAK_ARG) and trading()<=st.get('peak',CAPITAL)*(1-PEAK_ARG/100)


def free_bot():
    """split mode: a bot with no coin open right now (biggest first), or None"""
    busy={q.get('bot') for q in st['trades'].values()}
    free=[b for b in st['bots'] if b['id'] not in busy]
    return max(free,key=lambda b:b['money']) if free else None


def split_after(q,pnl):
    """split mode: a winning bot keeps its stake; profit -> 50% vault + 50% new sub-bot (vault when the subs are full)"""
    global MAXPOS
    b=next((x for x in st['bots'] if x['id']==q.get('bot')),None)
    if b is None:
        return
    name='main bot' if b['id']==0 else f'sub-bot #{b["id"]}'
    b['trades']=b.get('trades',0)+1
    b['pnl']=b.get('pnl',0.0)+pnl
    ev=dict(t=time.time(),bot=b['id'],sym=q.get('sym','?'),mint=q.get('mint',''),size=round(q['size'],4),
            t_buy=q.get('fill_ts'),mc_buy=round(q.get('mc_buy') or q.get('e',0)*SUPPLY),mc_sell=round(q.get('mc_sell',0)),
            pnl=round(pnl,4),pct=round(pnl/q['size']*100,2) if q['size'] else 0,vault=0.0,new_bot=None,topup=None,retired=False)
    if pnl>0:
        b['wins']=b.get('wins',0)+1
        half=pnl/2
        to_vault=half
        subs=sum(1 for x in st['bots'] if x['id']!=0)
        if subs<SPLIT_ARG and half>=MIN_BOT:
            nid=st['next_bot']
            st['bots'].append(dict(id=nid,money=half,parent=b['id'],seed=half,born=time.time(),trades=0,wins=0,pnl=0.0,vaulted=0.0))
            ev['new_bot']=nid
            log.info(f'SPLIT: {name} made ${pnl:.2f} -> ${half:.2f} to the vault, ${half:.2f} starts sub-bot #{nid}')
            st['next_bot']+=1
        elif subs>=SPLIT_ARG:
            # all sub-bots exist: the half tops up an existing sub-bot instead, taking turns #1, #2, ... #5, #1 ...
            alive=sorted((x for x in st['bots'] if x['id']!=0),key=lambda x:x['id'])
            k=st.get('topup_next',0)%len(alive)
            tgt=alive[k]
            st['topup_next']=k+1
            tgt['money']+=half
            tgt['topped']=tgt.get('topped',0.0)+half
            ev['topup']=tgt['id']
            log.info(f'SPLIT: {name} made ${pnl:.2f} -> ${half:.2f} to the vault, ${half:.2f} tops up sub-bot #{tgt["id"]}'
                     f' (now ${tgt["money"]:.2f})')
        else:
            to_vault=pnl
            log.info(f'SPLIT: {name} made ${pnl:.2f} -> all of it to the vault (too small for a new bot)')
        st['vault']=st.get('vault',0.0)+to_vault
        b['vaulted']=b.get('vaulted',0.0)+to_vault
        ev['vault']=round(to_vault,4)
    else:
        b['money']+=pnl
        if b['money']<MIN_BOT:
            st['vault']=st.get('vault',0.0)+max(b['money'],0)
            st['bots'].remove(b)
            b['died']=time.time()
            b['left']=max(b['money'],0)
            b['money']=0.0
            st.setdefault('retired',[]).append(b)
            ev['retired']=True
            log.info(f'SPLIT: {name} is out of money - retired')
    ev['total']=round(equity(),4)
    ev['vault_now']=round(st.get('vault',0.0),4)
    st.setdefault('split_log',[]).append(ev)
    st['split_log']=st['split_log'][-500:]
    MAXPOS=max(1,len(st['bots']))
    log.info('SPLIT bots: '+', '.join(f'{"main" if x["id"]==0 else "#"+str(x["id"])} ${x["money"]:.2f}' for x in st['bots'])
             +f' | vault ${st.get("vault",0):.2f} | total ${equity():.2f}')


def protect_after(pct):
    """after each closed trade: bank new profit, track the peak, count rug-sized losses for the cooldown"""
    tb=trading()
    peak=st.get('peak',CAPITAL)
    if tb>peak:
        if BANK_ARG and not SPLIT_ARG:
            move=(tb-peak)*BANK_ARG/100
            st['vault']=st.get('vault',0.0)+move
            log.info(f'BANKED ${move:.2f} of the new profit -> vault ${st["vault"]:.2f} (never traded), '
                     f'trading balance ${trading():.2f}')
        st['peak']=trading()
    if COOL_ARG:
        if pct<=RUG:
            st['bad_streak']=st.get('bad_streak',0)+1
        elif pct>0:
            st['bad_streak']=0
        if st.get('bad_streak',0)>=COOL_ARG:
            st['cool_until']=time.time()+COOL_SEC
            st['bad_streak']=0
            log.info(f'COOLDOWN: {COOL_ARG} rug-sized losses in a row - no new trades for {COOL_SEC/60:.0f} min')


def sol_usd():
    if time.time()-SOLUSD['t']>60 or SOLUSD['px'] is None:
        try:
            r=requests.get('https://api.bitget.com/api/v2/spot/market/tickers',params=dict(symbol='SOLUSDT'),timeout=10)
            SOLUSD.update(px=float(r.json()['data'][0]['lastPr']),t=time.time())
        except Exception as e:
            log.info(f'SOL price error {e}')
    return SOLUSD['px']


RATE={'last':0}
TOKEN22='TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb'     # pump.fun coins are Token-2022 tokens
TOKEN='TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA'       # (older coins: the classic token program)


B58='123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz'


def b58(b):
    """bytes -> Solana address text (base58)"""
    n=int.from_bytes(b,'big')
    s=''
    while n:
        n,r=divmod(n,58)
        s=B58[r]+s
    return '1'*(len(b)-len(b.lstrip(b'\0')))+s


def holder_shares(mint,curve):
    """{wallet: share of the 1B supply} for every wallet holding this coin, NOT counting the bonding curve.
    One free getProgramAccounts call (owner + amount of every token account of this mint); a wallet with several
    token accounts is added up. None if the RPC refuses or fails."""
    for prog,extra in ((TOKEN22,[]),(TOKEN,[{'dataSize':165}])):
        try:
            r=requests.post(RPC,json={'jsonrpc':'2.0','id':1,'method':'getProgramAccounts',
                                      'params':[prog,{'encoding':'base64','dataSlice':{'offset':32,'length':40},
                                                      'filters':extra+[{'memcmp':{'offset':0,'bytes':mint}}]}]},timeout=20).json()
        except Exception:
            return None
        if 'error' in r:
            return None
        accs=r.get('result') or []
        if not accs:
            continue
        out={}
        for a in accs:
            raw=base64.b64decode(a['account']['data'][0])
            owner=b58(raw[:32])
            amount=struct.unpack_from('<Q',raw,32)[0]
            if amount>0 and owner!=curve:
                out[owner]=out.get(owner,0)+amount/1e6/SUPPLY
        return out
    return {}


async def top_ok(w,now,mc=None):
    """top-holder filter: True = no single wallet (dev included, bonding curve not) holds more than TOP_MAX of the supply.
    Checked right before the buy; a coin that fails is logged once (market-cap mode keeps watching it)."""
    if now-w.get('top_t',0)>2:                       # a check from the last 2 s is fresh enough
        h=await asyncio.to_thread(holder_shares,w['mint'],w['curve'])
        if h is None:
            log.info(f'{w["sym"]}: top-holder check failed (RPC busy) - not buying yet')
            return False
        top=max(h.items(),key=lambda x:x[1]) if h else (None,0.0)
        w['top'],w['top_who'],w['top_t']=top[1],top[0],time.time()
        w['top20']=sum(sorted(h.values(),reverse=True)[:20])
    if TOPSUM_MAX and w['top20']>TOPSUM_MAX:
        if not w.get('t20logged'):
            w['t20logged']=True
            at=f' at ${mc:,.0f}' if mc else ''
            log.info(f'{w["sym"]}{at}: the 20 biggest wallets hold {w["top20"]*100:.1f}% of the supply together '
                     f'(limit {TOPSUM_ARG}%) - spread-out rug risk, not buying'+(', still watching' if MCAP else ''))
        return False
    if TOP_MAX and w['top']>TOP_MAX:
        if not w.get('tlogged'):
            w['tlogged']=True
            who=w['top_who'] or '?'
            dev=' (the dev)' if who==dev_of(w) else ''
            at=f' at ${mc:,.0f}' if mc else ''
            log.info(f'{w["sym"]}{at}: one wallet {who[:6]}{dev} holds {w["top"]*100:.1f}% of the supply '
                     f'(limit {TOP_ARG}%) - it could dump on you, not buying'+(', still watching' if MCAP else ''))
        return False
    return True


def recent_high(mint):
    """nodip: highest price in pump.fun's last 100 trades / the latest trade's price (1.0 = at its high), None if unreadable"""
    for k in range(3):
        try:
            r=requests.get(TAPE_URL.format(mint),params={'limit':100},timeout=6)
            if r.status_code==429:
                time.sleep(1+k)
                continue
            r.raise_for_status()
            tr=r.json().get('trades') or []
            if not tr:
                return None
            tr.sort(key=lambda t:(t.get('blockTimeMs',0),t.get('ordinalKey','')))
            px=[float(t['priceUsd']) for t in tr if t.get('priceUsd')]
            return max(px)/px[-1] if px and px[-1]>0 else None
        except (requests.RequestException,ValueError,KeyError,TypeError):
            time.sleep(0.3+k)
    return None


def bundle_share(mint):
    """-> (share of supply held by same-block buyer groups, wallets in the biggest group) from pump.fun's trade list,
    or None if it can't be read (or the coin has more than 5000 trades - too slow to check, treated as a fail)."""
    old=TAPES.get(mint,{})                              # trades already read earlier: only fetch the new ones
    new,cur,done={},None,False
    for _ in range(50):
        p={'limit':100}
        if cur:
            p['cursor']=cur
        d=None
        for k in range(6):
            try:
                r=requests.get(TAPE_URL.format(mint),params=p,timeout=10)
                if r.status_code==429:                   # pump.fun rate limit: back off and retry
                    time.sleep(1.5+k)
                    continue
                r.raise_for_status()
                d=r.json()
                break
            except (requests.RequestException,ValueError):
                time.sleep(0.5+k)
        if d is None:
            return None
        tr=d.get('trades') or []
        for t in tr:
            if t['ordinalKey'] in old:
                done=True
            else:
                new[t['ordinalKey']]=t
        cur=d.get('cursor')
        if done or not cur or not tr:
            break
        time.sleep(0.25)                                 # pace the pages (pump.fun refuses rapid bursts)
    else:
        return None
    if len(TAPES)>500:
        TAPES.clear()
    TAPES[mint]=all_={**old,**new}
    out=sorted(all_.values(),key=lambda t:(int(t['blockId']),t['txIndex'],t['eventIndex']))
    bal,first={},{}
    for t in out:
        a=t['trader']['address']
        q=int(t['baseAmount']['raw'])/1e6
        if t['side']=='buy':
            first.setdefault(a,t['blockId'])
            bal[a]=bal.get(a,0)+q
        else:
            bal[a]=bal.get(a,0)-q
    groups={}
    for a,v in bal.items():
        if v>=0.005*SUPPLY and a in first:
            groups.setdefault(first[a],[]).append(v)
    big=[v for v in groups.values() if len(v)>=3]
    return sum(sum(v) for v in big)/SUPPLY, max((len(v) for v in big),default=0)


async def bundle_ok(w,mc=None):
    """bundle filter: True = same-block buyer groups hold at most BUNDLE_MAX of the supply. Logged once per coin."""
    if time.time()-w.get('bundle_t',0)>5:            # a still-watched coin is re-read at most every 5 s
        r=await asyncio.to_thread(bundle_share,w['mint'])
        w['bundle_t']=time.time()
        if r is None:
            w['bundle'],w['bundle_n']=None,0
        else:
            w['bundle'],w['bundle_n']=r
    if w.get('bundle') is None:
        log.info(f'{w["sym"]}: bundle check failed (trade list unreadable or too long) - not buying')
        return False
    if w['bundle']>BUNDLE_MAX:
        if not w.get('blogged'):
            w['blogged']=True
            at=f' at ${mc:,.0f}' if mc else ''
            log.info(f'{w["sym"]}{at}: wallets that bought together in the same block hold {w["bundle"]*100:.1f}% '
                     f'(biggest group {w["bundle_n"]} wallets, limit {BUNDLE_ARG}%) - looks bundled, not buying'
                     +(', still watching' if MCAP else ''))
        return False
    return True


async def flow_ok(w,mc=None):
    """sellheavy / buyersN: last 60 s of the coin's trades (pump.fun trade list). Re-read at most every 5 s."""
    if time.time()-w.get('flow_t',0)>5:
        r=await asyncio.to_thread(bundle_share,w['mint'])       # refreshes TAPES[mint] with every trade so far
        w['flow_t']=time.time()
        if r is None:
            w['flow']=None
        else:
            cut=(time.time()-60)*1000
            win=[t for t in TAPES.get(w['mint'],{}).values() if int(t['blockTimeMs'])>=cut]
            bv=sum(int(t['quoteAmount']['raw']) for t in win if t['side']=='buy')/1e9
            sv=sum(int(t['quoteAmount']['raw']) for t in win if t['side']!='buy')/1e9
            w['flow']=(bv/(bv+sv) if bv+sv else 0.5, len({t['trader']['address'] for t in win if t['side']=='buy'}), bv, sv)
    if w.get('flow') is None:
        log.info(f'{w["sym"]}: trade-flow check failed (trade list unreadable) - not buying yet')
        return False
    share,buyers,bv,sv=w['flow']
    why=None
    if SELLHEAVY and share>=0.5:
        why=f'buying is heavier than selling in the last 60s ({bv:.2f} SOL bought vs {sv:.2f} sold)'
    elif BUYERS_ARG and buyers<BUYERS_ARG:
        why=f'only {buyers} buyers in the last 60s (need {BUYERS_ARG})'
    if why:
        if w.get('flogged')!=why[:12]:
            w['flogged']=why[:12]
            log.info(f'{w["sym"]}'+(f' at ${mc:,.0f}' if mc else '')+f': {why} - not buying, still watching')
        return False
    return True


def count_holders(mint,curve):
    """wallets holding more than zero of this coin, NOT counting the bonding curve. Free: one getProgramAccounts call that
    returns every token account of this mint (owner + amount only). Counts wallets, not people (one person can use many).
    Returns None if the RPC refuses or fails."""
    for prog,extra in ((TOKEN22,[]),(TOKEN,[{'dataSize':165}])):
        try:
            r=requests.post(RPC,json={'jsonrpc':'2.0','id':1,'method':'getProgramAccounts',
                                      'params':[prog,{'encoding':'base64','dataSlice':{'offset':32,'length':40},
                                                      'filters':extra+[{'memcmp':{'offset':0,'bytes':mint}}]}]},timeout=20).json()
        except Exception:
            return None
        if 'error' in r:
            return None
        accs=r.get('result') or []
        if not accs:
            continue
        owners=set()
        for a in accs:
            raw=base64.b64decode(a['account']['data'][0])
            owner=b58(raw[:32])
            amount=struct.unpack_from('<Q',raw,32)[0]
            if amount>0 and owner!=curve:
                owners.add(owner)
        return len(owners)
    return 0


CREATORS={}     # bonding curve -> creator address stored in the curve (fallback when the feed didn't say who the dev is)


def dev_share(mint,creator):
    """fraction of the 1B supply the creator (dev) wallet holds right now, e.g. 0.12 = 12%. None if the RPC fails."""
    try:
        r=requests.post(RPC,json={'jsonrpc':'2.0','id':1,'method':'getTokenAccountsByOwner',
                                  'params':[creator,{'mint':mint},{'encoding':'jsonParsed','commitment':'processed'}]},
                        timeout=8).json()
        accs=r['result']['value']
    except Exception:
        return None
    tot=0
    for x in accs:
        try:
            tot+=int(x['account']['data']['parsed']['info']['tokenAmount']['amount'])
        except (KeyError,TypeError,ValueError):
            pass
    return tot/1e6/SUPPLY


def dev_of(w):
    return w.get('creator') or CREATORS.get(w.get('curve'))


def dev_balances(items):
    """[(mint, dev wallet)] -> {mint: tokens the dev wallet holds now}. Free and batched: reads the dev's token account
    for both token programs (Token-2022 = new pump.fun coins, classic = older), 50 coins per RPC request.
    A coin whose read failed is left out (so a failed read never looks like 'the dev sold')."""
    from solders.pubkey import Pubkey
    keys,owner=[],[]
    for mint,dev in items:
        try:
            d,m=Pubkey.from_string(dev),Pubkey.from_string(mint)
        except Exception:
            continue
        for prog in (AM.TOKEN22,AM.TOKEN):
            keys.append(str(AM.ata(d,m,prog)))
            owner.append(mint)
    out={}
    for i in range(0,len(keys),100):                       # 100 keys = 50 coins (pairs never split: 100 is even)
        try:
            r=requests.post(RPC,json={'jsonrpc':'2.0','id':1,'method':'getMultipleAccounts',
                                      'params':[keys[i:i+100],{'encoding':'base64','commitment':'processed'}]},timeout=10)
            vals=r.json()['result']['value']
        except Exception:
            continue
        for m,acc in zip(owner[i:i+100],vals):
            amt=0
            if acc:
                raw=base64.b64decode(acc['data'][0])
                if len(raw)>=72:
                    amt=struct.unpack_from('<Q',raw,64)[0]
            out[m]=out.get(m,0)+amt/1e6
    return out


async def devsold_watch():
    """devsold bots: keep every watched coin's dev balance fresh -> w['dev_peak'] (most seen), w['dsold'] (share sold)"""
    while True:
        await asyncio.sleep(DEVSOLD_EVERY)
        now=time.time()
        items=[(m,dev_of(w)) for m,w in list(watch.items()) if dev_of(w) and now-w.get('ds_t',0)>=DEVSOLD_EVERY]
        if not items:
            continue
        try:
            bal=await asyncio.to_thread(dev_balances,items[:500])
        except Exception as e:
            log.info(f'dev balance check error ({e}) - retrying')
            continue
        for m,tok in bal.items():
            w=watch.get(m)
            if not w:
                continue
            w['ds_t']=now
            w['dev_peak']=max(w.get('dev_peak',0.0),tok)
            w['dev_now']=tok
            if w['dev_peak']>0:
                w['dsold']=1-tok/w['dev_peak']


def dev_has_sold(w):
    return w.get('dev_peak',0)>0 and w.get('dsold',0)>=DEVSOLD-1e-9


async def dev_ok(w,now,mc=None):
    """dev filter: True = buy allowed, False = dev holds too much (or check failed) - logs why (once per coin)"""
    dev=dev_of(w)
    if not dev:
        if not w.get('dlogged'):
            w['dlogged']=True
            log.info(f'{w["sym"]}: dev wallet unknown - not buying (dev filter)')
        return False
    if now-w.get('dev_t',0)>2:                       # value from the last 2 s is fresh enough
        s=await asyncio.to_thread(dev_share,w['mint'],dev)
        if s is None:
            log.info(f'{w["sym"]}: dev holdings check failed (RPC busy) - not buying yet')
            return False
        w['dev'],w['dev_t']=s,time.time()
    at=f' at ${mc:,.0f}' if mc else ''
    if w['dev']>DEV_MAX:
        if not w.get('dlogged'):
            w['dlogged']=True
            log.info(f'{w["sym"]}{at}: dev {dev[:6]} still holds {w["dev"]*100:.1f}% of the supply (limit {DEV_MAX*100:g}%) '
                     '- not buying, still watching')
        return False
    return True


def read_curves(keys):
    """one free RPC request for up to 100 bonding curves -> {key: (virtual_tokens, virtual_sol, complete)}"""
    out={}
    for i in range(0,len(keys),100):
        part=keys[i:i+100]
        for k in range(4):
            try:
                r=requests.post(RPC,json={'jsonrpc':'2.0','id':1,'method':'getMultipleAccounts',
                                          'params':[part,{'encoding':'base64','commitment':'processed'}]},timeout=10)
                if r.status_code==429:
                    if time.time()-RATE['last']>60:          # say so (at most once a minute) instead of slowing down silently
                        RATE['last']=time.time()
                        log.info('free Solana RPC is rate-limiting us (too many requests) - prices update slower. '
                                 'Running fewer market-cap snipers at once helps.')
                    time.sleep(1+k)
                    continue
                vals=r.json()['result']['value']
                break
            except Exception:
                time.sleep(1+k)
        else:
            continue
        for key,acc in zip(part,vals):
            if not acc:
                continue
            raw=base64.b64decode(acc['data'][0])
            vtok,vsol=struct.unpack_from('<QQ',raw,8)
            out[key]=(vtok/1e6,vsol/1e9,raw[48]==1)
            if (DEV_MAX or DEVSOLD) and key not in CREATORS and len(raw)>=81:
                if len(CREATORS)>20000:
                    CREATORS.clear()
                CREATORS[key]=b58(raw[49:81])
    # graduated coins we still hold: price them from their PumpSwap pool instead (same x*y=k math as the curve:
    # coin stack / SOL stack in place of the curve's virtual tokens / SOL)
    amm={k:AMMP[k] for k in keys if k in AMMP}
    if amm:
        try:
            res=AM.read_reserves(amm)
        except Exception:
            res={}
        for k in amm:
            if k in res:
                out[k]=(res[k][0]/1e6,res[k][1]/1e9,False)
            else:
                out.pop(k,None)                 # pool not readable this time: no price (never the stale curve)
    return out


def sane(vt,vs):
    """does this look like a real pump.fun bonding curve? (normal coins start at 30 SOL / 1.073B tokens and complete near
    ~115 SOL; mayhem coins' virtual SOL gets pushed around more, e.g. 20-40 SOL right after launch).
    Anything far outside that gives nonsense prices (e.g. a '$16M market cap' one second after launch) - skip it."""
    return 5<=vs<=150 and 1e8<=vt<=1.1e9


def buy_tokens(vt,vs,sol_in):
    """constant-product bonding curve: tokens received for sol_in (after the fee)"""
    s=sol_in*(1-FEE)
    return vt-vt*vs/(vs+s)


def sell_sol(vt,vs,tokens):
    """SOL received for selling tokens (after the fee)"""
    return (vs-vt*vs/(vt+tokens))*(1-FEE)


def record(q,ts,sol_back,usd,why):
    usd_back=sol_back*usd
    AMMP.pop(q.get('curve'),None)
    if q.get('amm'):
        why+=' (PumpSwap)'
    if q.get('mint'):
        MOVER_LAST[q['mint']]=time.time()     # movers: no rebuy of this coin for PUMP_MOVERS_COOLDOWN s
    pnl=usd_back-q['size']
    st['pnl']+=pnl
    new=not os.path.exists(TRADES)
    if not new:                         # old files have no hi/lo columns: keep their layout
        with open(TRADES,encoding='utf-8',errors='replace') as f:
            hilo='hi_pct' in f.readline()
    else:
        hilo=True
    with open(TRADES,'a',newline='',encoding='utf-8') as f:
        w=csv.writer(f)
        if new:
            w.writerow(['t_fill','t_exit','sym','entry','exit','size_usdt','net_pct','pnl','why','side','mint','hi_pct','lo_pct'])
        exit_px=q.get('exit_px') or ((q['vs_now']/q['vt_now'])*usd if q.get('vt_now') else 0)
        q['mc_sell']=exit_px*SUPPLY              # market cap at the sell (price after the sale lands)
        row=[q['t_fill'],datetime.now(timezone.utc).isoformat(),q['sym'],q['e'],exit_px,round(q['size'],2),
             round(pnl/q['size']*100,3),round(pnl,4),why,'long',q.get('mint','')]   # mint = full coin address (dashboard links it)
        if hilo:                        # best / worst the trade was worth (after fees) while it was open
            row+=[round(q.get('hi',0)*100,2),round(q.get('lo',0)*100,2)]
        w.writerow(row)
    if SPLIT_ARG:
        split_after(q,pnl)
    protect_after(pnl/q['size']*100)
    log.info(f'SOLD {q["sym"]} ({why}) after {ts-q["fill_ts"]:.0f}s: got ${usd_back:.2f} back for ${q["size"]:.2f} '
             f'-> {pnl/q["size"]*100:+.1f}% (${pnl:+.2f})  balance ${equity():.2f}'
             +(f' (vault ${st.get("vault",0):.2f}, trading ${trading():.2f})' if BANK_ARG else ''))


SEEN={}         # mint -> time first announced (either feed), so a coin is never handled twice
FEEDS={'pp_up':False,'pp_down_since':time.time()}


def new_coin(mint,curve,symbol,mayhem,src='?',athr=1.0,creator=None):
    """one brand-new pump.fun coin, from whichever feed saw it first"""
    now=time.time()
    if mint in SEEN:
        return
    SEEN[mint]=now
    FEEDS.setdefault('src',{})[mint]=(now,src)
    if len(SEEN)>5000:                                   # forget coins announced more than 30 min ago
        for k in [k for k,t in SEEN.items() if now-t>1800]:
            del SEEN[k]
    if st.get('paused'):
        return
    if bool(mayhem)!=MAYHEM:                             # mayhem bots: mayhem coins only; normal bots: no mayhem coins
        return
    sym=(symbol or '?')[:12]+'.'+mint[:4]
    if MCAP or DEVSOLD:
        # market-cap mode: watch EVERY new coin; it gets bought only if it reaches MCAP
        # devsold (launch mode): watch every new coin; it gets bought only once its dev has sold
        if mint not in st['trades'] and not (SPLIT_ARG and mint in TRADED) and len(watch)<WATCH_LIMIT:
            watch[mint]=dict(sym=sym,mint=mint,curve=curve,seen=now,src=src,athr=athr,creator=creator)
        return
    busy=len(st['trades'])+len(pending)+len(INFLIGHT)
    if busy>=MAXPOS or random.random()>TAKE:
        return
    pending.append(dict(sym=sym,mint=mint,curve=curve,seen=now,src=src,creator=creator))
    log.info(f'NEW COIN {sym} (via {src}) picked - simulated buy '+(f'in {DELAY:g}s' if DELAY>0 else 'at the next price read (asap)'))


async def feed():
    """main feed: PumpPortal's free websocket announces brand-new coins (no key)"""
    quiet=False
    while True:
        try:
            async with websockets.connect(FEED,max_size=2**22,ping_interval=20) as ws:
                await ws.send(json.dumps({'method':'subscribeNewToken'}))
                log.info('connected to the PumpPortal new-coin feed')
                FEEDS['pp_up']=True
                quiet=False
                async for raw in ws:
                    m=json.loads(raw)
                    if m.get('txType')!='create' or not m.get('bondingCurveKey') or m.get('pool','pump')!='pump':
                        continue
                    new_coin(m['mint'],m['bondingCurveKey'],m.get('symbol'),m.get('is_mayhem_mode'),'PumpPortal',
                             creator=m.get('traderPublicKey'))
        except Exception as e:
            if FEEDS['pp_up'] or not quiet:                  # say it once per outage, not every 5 s
                log.info(f'PumpPortal feed disconnected ({e}) - retrying every 5s, backup feed takes over meanwhile')
                quiet=True
        if FEEDS['pp_up']:
            FEEDS['pp_down_since']=time.time()
        FEEDS['pp_up']=False
        await asyncio.sleep(5)


# backup feed: pump.fun's own program on Solana's free public RPC (logsSubscribe). Every new coin emits a CreateEvent:
# name, symbol, uri, mint, bonding_curve, user, creator, timestamp, 4 reserves, token_program, is_mayhem_mode, ...
PUMP_PROGRAM='6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P'
CREATE_EVENT=bytes.fromhex('1b72a94ddeeb6376')
CREATE_B64='Program data: '+base64.b64encode(CREATE_EVENT[:6]).decode()     # cheap text test before decoding
RPC_WS=os.getenv('PUMP_RPC_WS','wss://api.mainnet-beta.solana.com')
BACKUP_AFTER=10        # seconds PumpPortal must be down before the backup connects
ONLY_PUMPFUN=True      # for now: new coins come ONLY from pump.fun's API (PumpPortal + Solana-RPC coin feeds switched off).
                       # set to False to bring the other two feeds back. Prices still come from the free Solana RPC.


def decode_create(d):
    """CreateEvent bytes -> (mint, curve, symbol, mayhem), or None if it doesn't look right"""
    try:
        o=8
        txt=[]
        for _ in range(3):                               # name, symbol, uri
            n=struct.unpack_from('<I',d,o)[0]
            o+=4
            txt.append(d[o:o+n].decode('utf-8','replace'))
            o+=n
        mint,curve=b58(d[o:o+32]),b58(d[o+32:o+64])
        o+=128+40+32                                     # 4 addresses, timestamp + 4 numbers, token program
        mayhem=d[o]==1 if o<len(d) else False
        return mint,curve,txt[1],mayhem
    except Exception:
        return None


async def backup_feed():
    while True:
        await asyncio.sleep(1)
        if FEEDS['pp_up'] or time.time()-FEEDS['pp_down_since']<BACKUP_AFTER:
            continue
        try:
            async with websockets.connect(RPC_WS,max_size=2**22,ping_interval=20) as ws:
                await ws.send(json.dumps({'jsonrpc':'2.0','id':1,'method':'logsSubscribe',
                                          'params':[{'mentions':[PUMP_PROGRAM]},{'commitment':'processed'}]}))
                log.info('BACKUP feed on: reading new coins straight from pump.fun on Solana (public RPC)')
                async for raw in ws:
                    if FEEDS['pp_up']:
                        log.info('PumpPortal is back - backup feed off')
                        break
                    if CREATE_B64 not in raw:                # most messages are trades, skip them fast
                        continue
                    v=json.loads(raw).get('params',{}).get('result',{}).get('value',{})
                    if v.get('err'):
                        continue
                    for l in v.get('logs') or []:
                        if l.startswith('Program data: '):
                            d=base64.b64decode(l[14:])
                            if d[:8]==CREATE_EVENT and (c:=decode_create(d)):
                                new_coin(*c,'Solana RPC')
        except Exception as e:
            log.info(f'backup feed disconnected ({e}), retrying in 5s')
            await asyncio.sleep(5)


PUMPFUN_API='https://frontend-api-v3.pump.fun/coins'
SOL_MINT='11111111111111111111111111111111'


def pumpfun_latest():
    r=requests.get(PUMPFUN_API,params=dict(offset=0,limit=50,sort='created_timestamp',order='DESC',includeNsfw='true'),
                   timeout=10)
    r.raise_for_status()
    return r.json()


MSTATE={}       # mayhem coins: mint -> (state, reason, time seen)  state = active / paused / completed


def note_mayhem(c,now):
    mh=c.get('mayhem')
    if not mh or not c.get('mint'):
        return
    m=c['mint']
    s=mh.get('state','?')
    why=mh.get('pause_reason') or mh.get('complete_reason') or ''
    old=MSTATE.get(m,(None,))[0]
    MSTATE[m]=(s,why,now)
    q=st['trades'].get(m)
    if q and old and old!=s:
        act=GUARD and s!='active'
        log.info(f'{q["sym"]} mayhem agent: {old} -> {s}{" ("+why+")" if why else ""}'+(' - GUARD: selling now' if act else ''))
        if act:
            q['mayhem_exit']=f'mayhem {s}'+(f' ({why})' if why else '')
    elif q and GUARD and s!='active' and not q.get('mayhem_exit'):
        q['mayhem_exit']=f'mayhem {s}'+(f' ({why})' if why else '')
        log.info(f'{q["sym"]} mayhem agent is {s}{" ("+why+")" if why else ""} - GUARD: selling now')


def mayhem_scan(mints,max_pages):
    """page back through pump.fun's newest-coins list until all these coins are found (no single-coin lookup exists)"""
    need=set(mints)
    now=time.time()
    for pg in range(max_pages):
        r=requests.get(PUMPFUN_API,params=dict(offset=pg*50,limit=50,sort='created_timestamp',order='DESC',includeNsfw='true'),timeout=10)
        r.raise_for_status()
        d=r.json()
        for c in d:
            if c.get('mint') in need:
                note_mayhem(c,now)
                need.discard(c['mint'])
        if not d or not need:
            break


async def mayhem_watch():
    """mayhem snipers: keep the agent state of open trades (every 3 s) and watched coins (every 15 s) fresh"""
    last_full=0
    err_t=0
    while True:
        await asyncio.sleep(3)
        now=time.time()
        old=[m for m in st['trades'] if now-MSTATE.get(m,(0,0,0))[2]>2.5]
        full=now-last_full>=15 and watch
        if full:
            last_full=now
            old+=[m for m in watch if now-MSTATE.get(m,(0,0,0))[2]>10]
        if not old:
            continue
        try:
            await asyncio.to_thread(mayhem_scan,old,12 if full else 8)
        except Exception as e:
            if now-err_t>60:
                err_t=now
                log.info(f'mayhem state check error ({e}) - retrying')
        for m in [m for m,(_,_,t) in MSTATE.items() if now-t>1800 and m not in st['trades']]:
            del MSTATE[m]


async def pumpfun_feed():
    """second backup: pump.fun's own website API (newest coins list), polled every 2s while PumpPortal is down"""
    on=False
    err_t=0
    while True:
        await asyncio.sleep(2)
        if not ONLY_PUMPFUN and (FEEDS['pp_up'] or time.time()-FEEDS['pp_down_since']<BACKUP_AFTER):
            if on:
                on=False
                FEEDS['pf_up']=False
            continue
        try:
            coins=await asyncio.to_thread(pumpfun_latest)
        except Exception as e:
            FEEDS['pf_up']=False
            if time.time()-err_t>60:
                err_t=time.time()
                log.info(f'pump.fun API feed error ({e}) - retrying')
            continue
        if not on:
            on=True
            log.info('pump.fun API feed on: polling pump.fun\'s newest-coins list every 2s')
        FEEDS['pf_up']=True
        now_ms=time.time()*1000
        if MAYHEM:
            for c in coins:
                note_mayhem(c,now_ms/1000)
        for c in reversed(coins):
            if (c.get('program','pump')!='pump' or c.get('complete') or not c.get('bonding_curve')
                    or c.get('quote_mint',SOL_MINT)!=SOL_MINT or now_ms-c.get('created_timestamp',0)>20000):
                continue                                     # SOL-paired bonding-curve coins under 20s old only
            try:                                             # how far above its current price the coin has already been
                athr=max(1.0,float(c.get('ath_market_cap') or 0)/float(c.get('usd_market_cap') or 0))   # (a ratio, so the
            except (TypeError,ValueError,ZeroDivisionError):                                          #  scale doesn't matter)
                athr=1.0
            new_coin(c['mint'],c['bonding_curve'],c.get('symbol'),bool(c.get('mayhem')),'pump.fun API',athr,c.get('creator'))


MOVERS_API='https://advanced-indexer.pump.fun/boards/movers'   # what pump.fun's explore page -> Movers tab shows
MOVER_LAST={}   # mint -> last time it was picked / looked at / sold (cooldown)
CURVES={}       # mint -> bonding-curve address (derived, cached)
MSKIP={'grad':0,'other':0,'n':0}


def curve_of(mint):
    """bonding-curve account of a pump.fun coin = PDA(['bonding-curve', mint]) of the pump.fun program"""
    if mint not in CURVES:
        from solders.pubkey import Pubkey
        CURVES[mint]=str(Pubkey.find_program_address([b'bonding-curve',bytes(Pubkey.from_string(mint))],
                                                     Pubkey.from_string(PUMP_PROGRAM))[0])
    return CURVES[mint]


def movers_list():
    r=requests.get(MOVERS_API,params=dict(tier='web',surface='WEB',platform='WEB',limit=150,chains='solana'),timeout=15)
    r.raise_for_status()
    return r.json().get('entries') or []


def mover_coin(c,now):
    """one coin from the Movers list (old or new - it is moving fast right now)"""
    mint=c.get('m') or ''
    if c.get('c','solana:mainnet')!='solana:mainnet' or not mint:
        MSKIP['other']+=1
        return
    if c.get('gd') or c.get('pg')!='pump' or c.get('lp')!='pump':
        MSKIP['grad']+=1                       # graduated to PumpSwap / other launchpad: can't price or trade it here
        return
    if c.get('pa','SOL')!='SOL':
        MSKIP['other']+=1                      # paired with another token instead of SOL
        return
    if mint in st['trades'] or mint in watch or mint in INFLIGHT or any(p['mint']==mint for p in pending):
        return
    if now-MOVER_LAST.get(mint,-1e9)<MOVERS_COOLDOWN:
        return
    MOVER_LAST[mint]=now
    try:
        curve=curve_of(mint)
    except Exception:
        return
    sym=(c.get('t') or '?')[:12]+'.'+mint[:4]
    born=now-float(c.get('age') or 0)
    if MCAP:
        try:
            athr=max(1.0,float(c.get('ath') or 0)/float(c.get('mc') or 0))
        except (TypeError,ValueError,ZeroDivisionError):
            athr=1.0
        if len(watch)<WATCH_LIMIT:
            watch[mint]=dict(sym=sym,mint=mint,curve=curve,seen=now,born=born,src='Movers',athr=athr)
        return
    busy=len(st['trades'])+len(pending)+len(INFLIGHT)
    if busy>=MAXPOS or random.random()>TAKE:
        return
    pending.append(dict(sym=sym,mint=mint,curve=curve,seen=now,born=born,src='Movers'))
    log.info(f'MOVER {sym} picked (coin {now-born:.0f}s old, ${float(c.get("mc") or 0):,.0f} market cap, '
             f'${float(c.get("vUsd5") or 0):,.0f} traded in 5 min) - simulated buy at the next price read')


async def movers_feed():
    """movers bots: read pump.fun's Movers list every few seconds; top of the list first"""
    on=False
    err_t=0
    while True:
        try:
            coins=await asyncio.to_thread(movers_list)
        except Exception as e:
            FEEDS['mv_up']=False
            if time.time()-err_t>60:
                err_t=time.time()
                log.info(f'pump.fun Movers list error ({e}) - retrying')
            await asyncio.sleep(MOVERS_EVERY)
            continue
        if not on:
            on=True
            log.info(f'pump.fun Movers feed on: reading the Movers list every {MOVERS_EVERY:g}s ({len(coins)} coins now)')
        FEEDS['mv_up']=True
        MSKIP.update(n=len(coins),grad=0,other=0)
        now=time.time()
        if not st.get('paused'):
            for c in coins:
                mover_coin(c,now)
        for k in [k for k,t in MOVER_LAST.items() if now-t>MOVERS_COOLDOWN*2]:
            del MOVER_LAST[k]
        await asyncio.sleep(MOVERS_EVERY)


def since_launch(p,now):
    return now-p.get('born',p['seen'])


async def trader():
    sub=max(1,round(1/EXIT_EVERY))
    while True:
        await asyncio.sleep(1/sub)
        FEEDS['sub']=FEEDS.get('sub',0)+1
        if FEEDS['sub']%sub:
            # in-between check: only the open trades, so a quick spike to the target gets sold
            if st['trades'] and SOLUSD['px']:
                cur=await asyncio.to_thread(read_curves,list({q['curve'] for q in st['trades'].values()}))
                for mint,q in list(st['trades'].items()):
                    try:
                        await manage_exit(mint,q,cur,SOLUSD['px'],time.time())
                    except Exception as e:
                        log.info(f'{q.get("sym",mint)} exit check error ({e}) - will retry')
                save()
            continue
        now=time.time()
        st['beat']=now
        if now-FEEDS.setdefault('status',now-45)>=60:          # once a minute: which feed is live, how many coins came in
            FEEDS['status']=now
            fresh=sum(1 for t in SEEN.values() if now-t<60)
            srcs=FEEDS.setdefault('src',{})
            for k in [k for k,(t,_) in srcs.items() if now-t>=60]:
                del srcs[k]
            by={}
            for _,f in srcs.values():
                by[f]=by.get(f,0)+1
            first=(' (first seen by: '+', '.join(f'{f} {n}' for f,n in sorted(by.items(),key=lambda x:-x[1]))+')') if by else ''
            src=('pump.fun API only'+('' if FEEDS.get('pf_up') else ' (not answering)')) if ONLY_PUMPFUN else 'PumpPortal' if FEEDS['pp_up'] else 'BACKUP (Solana RPC'+(' + pump.fun API)' if FEEDS.get('pf_up') else ')')
            if MOVERS:
                log.info(('PAUSED by kill switch - ' if st.get('paused') else '')+f'status: feed pump.fun Movers'
                         +('' if FEEDS.get('mv_up') else ' (not answering)')+f', {MSKIP["n"]} coins on the list '
                         f'({MSKIP["grad"]} graduated / other launchpad and {MSKIP["other"]} not SOL-paired are skipped), '
                         f'watching {len(watch)}, open trades {len(st["trades"])}, balance ${equity():.2f}')
            else:
                log.info(('PAUSED by kill switch - ' if st.get('paused') else '')+f'status: feed {src}, {fresh} new coins in the last '
                         f'minute{first}, watching {len(watch)}, open trades {len(st["trades"])}, balance ${equity():.2f}')
        usd=await asyncio.to_thread(sol_usd)
        if not usd:
            continue
        if st.get('paused'):
            if os.path.exists(CONTREQ):
                try:
                    os.remove(CONTREQ)
                except OSError:
                    pass
                st['paused']=False
                st['kill_base']=equity()
                st['peak']=trading()                            # peak stop re-armed from here too
                log.info(f'CONTINUE from dashboard: trading again from ${equity():.2f}. kill switch now at '
                         f'${equity()*(1-KILL):.2f} (-{KILL*100:.0f}%)')
            else:
                watch.clear()
                pending.clear()
                save()
                continue
        elif os.path.exists(CONTREQ):                           # stale click while not paused - ignore it
            try:
                os.remove(CONTREQ)
            except OSError:
                pass
        base=st.get('kill_base',CAPITAL)                        # Continue on the dashboard re-arms the switch from the new balance
        if not SPLIT_ARG and equity()<=base*(1-KILL) and not st['trades'] and not st.get('paused'):   # split: no kill switch
            st['paused']=True
            st['paused_at']=now
            watch.clear()
            pending.clear()
            log.info(f'KILL SWITCH: balance ${equity():.2f} is down {KILL*100:.0f}% from ${base:.2f}. PAUSED - no new buys. '
                     'press "Continue trading" on the dashboard to go on.')
            save()
            continue
        if peak_hit() and not st['trades'] and not st.get('paused'):
            st['paused']=True
            st['paused_at']=now
            watch.clear()
            pending.clear()
            log.info(f'PEAK STOP: trading balance ${trading():.2f} is {PEAK_ARG}% below its high ${st.get("peak",CAPITAL):.2f}'
                     f' (vault ${st.get("vault",0):.2f} is safe). PAUSED - press "Continue trading" on the dashboard to go on.')
            save()
            continue
        if os.path.exists(SELLREQ):                             # urgent sell from the dashboard
            try:
                req=json.load(open(SELLREQ))
            except Exception:
                req={}
            try:
                os.remove(SELLREQ)
            except OSError:
                pass
            want=req.get('mints') or []
            hit=[m for m in st['trades'] if req.get('all') or m in want]
            for m in hit:
                st['trades'][m]['force']=True
            log.info(f'URGENT SELL from dashboard: selling {", ".join(st["trades"][m]["sym"] for m in hit)} now' if hit
                     else 'URGENT SELL from dashboard: nothing open to sell')
        due=[p for p in pending if now-p['seen']>=DELAY]
        FEEDS['tick']=FEEDS.get('tick',0)+1
        slow_too=FEEDS['tick']%3==0
        keys=list({q['curve'] for q in st['trades'].values()}|{p['curve'] for p in due}|
                  {w['curve'] for w in watch.values() if w.get('trig') or now-w['seen']<WATCH_FAST
                   or (slow_too and (now-w['seen']<600 or FEEDS['tick']%6==0))})   # 10 min+ old: every ~6 s
        if not keys:
            save()
            continue
        cur=await asyncio.to_thread(read_curves,keys)
        # 0) market-cap mode: which watched coins just reached the market cap? -> buy them now
        if MCAP:
            for mint,w in list(watch.items()):
                if w['curve'] not in cur:
                    continue
                vt,vs,done=cur[w['curve']]
                if not sane(vt,vs):
                    del watch[mint]
                    continue
                if w.get('trig'):
                    # triggered on the previous read: the buy "lands" now, at THIS price (could be higher or lower)
                    del watch[mint]
                    due.append(w)
                    continue
                mc=vs/vt*SUPPLY*usd
                if NODIP:
                    if 'max_mc' not in w:
                        w['max_mc']=mc*w.get('athr',1.0)    # pump.fun's all-time high when the bot first saw it
                    w['max_mc']=max(w['max_mc'],mc)
                if JUMP:
                    # one-candle pump detector: biggest rise between two back-to-back reads (~1 s apart)
                    lm,lt=w.get('lmc'),w.get('lt',0)
                    if lm and now-lt<=JUMP_GAP and mc>lm*(1+JUMP) and mc/lm-1>w.get('jump',0):
                        w['jump'],w['jump_ab']=mc/lm-1,(lm,mc,now-lt)
                    w['lmc'],w['lt']=mc,now
                    if w.get('jump') and mc>=MCAP:
                        a,b,dt=w['jump_ab']
                        log.info(f'{w["sym"]} reached ${mc:,.0f} but had a one-candle pump: ${a:,.0f} -> ${b:,.0f} '
                                 f'(+{w["jump"]*100:.0f}% in {dt:.1f}s, limit {JUMP_ARG}%) - one big buyer is holding the bag, '
                                 'not buying it, stopped watching')
                        del watch[mint]
                        continue
                if LIVE and mc>=MCAP*0.6 and not w.get('pf'):
                    # getting close to the buy level: read the coin's fixed facts now, so the real buy needs no extra RPC call
                    w['pf']=True
                    asyncio.create_task(asyncio.to_thread(LV.prefetch,mint))
                if BUNDLE_MAX and mc>=MCAP*0.6 and mc<MCAP and now-w.get('bwarm',0)>10:
                    # getting close: pre-load its trade list in the background so the bundle check at the buy is quick
                    w['bwarm']=now
                    asyncio.create_task(asyncio.to_thread(bundle_share,mint))
                if done or now-w['seen']>WATCH_MAX:
                    del watch[mint]
                    continue
                if FRESH:
                    if not w.get('read'):
                        w['read']=True
                        if mc*w.get('athr',1.0)>=MCAP and mc<MCAP:
                            # pump.fun says it was already at the level before we saw it, then came down -> not a first rise
                            log.info(f'{w["sym"]} already reached ${mc*w["athr"]:,.0f} before the bot saw it (now ${mc:,.0f}) '
                                     '- fresh mode: never buying it')
                            del watch[mint]
                            continue
                    if w.get('touched'):
                        # it was at the level before and wasn't bought then (slots full / holders) -> it is not a first rise any more
                        log.info(f'{w["sym"]} already touched ${MCAP:,.0f} once without being bought (now ${mc:,.0f}) '
                                 '- fresh mode: never buying it, stopped watching')
                        del watch[mint]
                        continue
                    if mc<MCAP:
                        w['below']=True                   # seen under the level: a later rise into the range counts as fresh
                    elif mc>MCAP*(1+MAX_OVER) or not w.get('below'):
                        # already ran past the range, or never seen below the level -> not a fresh rise: drop it for good
                        if w.get('below'):                # (coins that were never below are dropped quietly - most are)
                            log.info(f'{w["sym"]} ran past ${MCAP*(1+MAX_OVER):,.0f} (now ${mc:,.0f}) before it could be bought'
                                     ' - fresh mode: not buying it, stopped watching')
                        del watch[mint]
                        continue
                if mc>MCAP*(1+MAX_OVER):
                    if not w.get('overlog'):
                        w['overlog']=True
                        log.info(f'{w["sym"]} is at ${mc:,.0f}, already more than {MAX_OVER*100:.0f}% above ${MCAP:,.0f} - not buying '
                                 f'(still watching in case it comes back into ${MCAP:,.0f}-${MCAP*(1+MAX_OVER):,.0f})')
                    continue
                if MIN_AGE and mc>=MCAP and since_launch(w,now)<MIN_AGE:
                    # reached the level too soon after launch -> a too-fast pump: never buy it
                    log.info(f'{w["sym"]} reached ${mc:,.0f} only {since_launch(w,now):.0f}s after launch (rule: at least {MIN_AGE}s) '
                             '- too fast a pump, not buying it, stopped watching')
                    del watch[mint]
                    continue
                if FRESH and mc>=MCAP:
                    w['touched']=True               # its one chance is now: if it isn't bought on this read, it's dropped
                if mc>=MCAP and len(st['trades'])+len(INFLIGHT)+len(due)+sum(1 for x in watch.values() if x.get('trig'))<MAXPOS:
                    hold=''
                    if NODIP:
                        if w['max_mc']>mc*(1+DIP_TOL):
                            log.info(f'{w["sym"]} is at ${mc:,.0f} but was already at ${w["max_mc"]:,.0f} - coming DOWN, not up '
                                     '(nodip): not buying it, stopped watching')
                            del watch[mint]
                            continue
                        r=await asyncio.to_thread(recent_high,mint)
                        if r is None:
                            w['dipfail']=w.get('dipfail',0)+1
                            if w['dipfail']>=3:
                                log.info(f'{w["sym"]}: could not read its recent trades 3 times (nodip) - not buying it')
                                del watch[mint]
                            continue
                        if r>1+DIP_TOL:
                            log.info(f'{w["sym"]} is at ${mc:,.0f} but its last trades went {(r-1)*100:.0f}% higher '
                                     f'(about ${mc*r:,.0f}) - a spike between price reads (nodip): not buying it, stopped watching')
                            del watch[mint]
                            continue
                        hold+=f', at its high (recent peak only {(r-1)*100:+.1f}%)'
                    if MIN_HOLDERS>0:
                        if now-w.get('hcheck',0)<15:            # re-check a coin's holders at most every 15 s
                            continue
                        w['hcheck']=now
                        h=await asyncio.to_thread(count_holders,mint,w['curve'])
                        if h is None:
                            log.info(f'{w["sym"]} reached ${mc:,.0f} but the holders check failed (RPC busy) - trying again in 15s')
                            continue
                        if h<MIN_HOLDERS:
                            if not w.get('hlogged'):
                                log.info(f'{w["sym"]} reached ${mc:,.0f} but has only {h} holders (need {MIN_HOLDERS}) - still watching')
                                w['hlogged']=True
                            continue
                        hold=f', {h} holders'
                    if DEV_MAX:
                        if not await dev_ok(w,now,mc):
                            continue
                        hold+=f', dev holds {w["dev"]*100:.1f}%'
                        w['dev_checked']=True
                    if DEVSOLD:
                        if not dev_has_sold(w):
                            if not w.get('dslogged'):
                                w['dslogged']=True
                                log.info(f'{w["sym"]} reached ${mc:,.0f} but its dev has sold only '
                                         f'{w.get("dsold",0)*100:.0f}% (need {DEVSOLD_ARG}%) - not buying, still watching')
                            continue
                        hold+=f', dev sold {w["dsold"]*100:.0f}% of his {w["dev_peak"]:,.0f} tokens'
                    if TOP_MAX or TOPSUM_MAX:
                        if not await top_ok(w,now,mc):
                            continue
                        hold+=f', biggest holder {w["top"]*100:.1f}%, top 20 wallets {w["top20"]*100:.1f}%'
                        w['top_checked']=True
                    if BUNDLE_MAX:
                        if not await bundle_ok(w,mc):
                            continue
                        hold+=f', bundled wallets {w["bundle"]*100:.1f}%'
                        w['bundle_checked']=True
                    if SELLHEAVY or BUYERS_ARG:
                        if not await flow_ok(w,mc):
                            continue
                        hold+=f', last 60s: {w["flow"][2]:.2f} SOL bought / {w["flow"][3]:.2f} sold, {w["flow"][1]} buyers'
                    w['trig']=now
                    w['mc_trig']=mc
                    if INSTANT:                     # buy right now, at this price - no waiting for the next read
                        del watch[mint]
                        due.append(w)
                        log.info(f'{w["sym"]} (via {w.get("src","?")}) reached ${mc:,.0f} market cap {since_launch(w,now):.0f}s after launch{hold} - INSTANT market buy now')
                        continue
                    log.info(f'{w["sym"]} (via {w.get("src","?")}) reached ${mc:,.0f} market cap {since_launch(w,now):.0f}s after launch{hold} - buy order sent (fills ~1s later)')
        elif DEVSOLD:
            # 0b) devsold launch mode: which watched coins' devs have just dumped? -> buy them now (at this read's price)
            for mint,w in list(watch.items()):
                if w['curve'] not in cur:
                    continue
                vt,vs,done=cur[w['curve']]
                if done or not sane(vt,vs) or now-w['seen']>DEVSOLD_WATCH:
                    del watch[mint]
                    continue
                if not dev_has_sold(w):
                    continue
                del watch[mint]
                if len(st['trades'])+len(INFLIGHT)+len(due)>=MAXPOS:
                    log.info(f'{w["sym"]}: dev sold {w["dsold"]*100:.0f}% but all {MAXPOS} trade slots are full - skipped')
                    continue
                w['dev_checked']=True
                due.append(w)
                log.info(f'{w["sym"]} (via {w.get("src","?")}): dev {dev_of(w)[:6]} sold {w["dsold"]*100:.0f}% of his '
                         f'{w["dev_peak"]:,.0f} tokens {since_launch(w,now):.0f}s after launch, market cap '
                         f'${vs/vt*SUPPLY*usd:,.0f} - buying now')
        # 1) simulated buys
        for p in due:
            if p in pending:
                pending.remove(p)
            if p['curve'] not in cur or st.get('paused') or (not SPLIT_ARG and equity()<=st.get('kill_base',CAPITAL)*(1-KILL)):
                continue
            if peak_hit():
                continue
            if time.time()<st.get('cool_until',0):
                if not p.get('cool_said'):
                    p['cool_said']=True
                    log.info(f'{p["sym"]} skipped: cooldown after rug-sized losses '
                             f'({(st["cool_until"]-time.time())/60:.0f} min left)')
                continue
            vt,vs,done=cur[p['curve']]
            if done:
                log.info(f'{p["sym"]} already finished its bonding curve - skipped')
                continue
            if not sane(vt,vs):
                log.info(f'{p["sym"]} has a non-standard bonding curve (price would be nonsense) - skipped')
                continue
            if SLIP_ARG and p.get('mc_trig') and vs/vt*SUPPLY*usd>p['mc_trig']*(1+SLIP_ARG/100):
                log.info(f'{p["sym"]}: buy CANCELLED by the {SLIP_ARG}% slippage limit - price ran from '
                         f'${p["mc_trig"]:,.0f} to ${vs/vt*SUPPLY*usd:,.0f} (+{(vs/vt*SUPPLY*usd/p["mc_trig"]-1)*100:.0f}%) before it landed')
                continue
            if DROP_ARG and p.get('mc_trig') and vs/vt*SUPPLY*usd<p['mc_trig']*(1-DROP_ARG/100):
                log.info(f'{p["sym"]}: buy CANCELLED by the {DROP_ARG}% drop limit - price fell from '
                         f'${p["mc_trig"]:,.0f} to ${vs/vt*SUPPLY*usd:,.0f} ({(vs/vt*SUPPLY*usd/p["mc_trig"]-1)*100:.0f}%) before it landed (already being dumped)')
                continue
            if GUARD and MSTATE.get(p['mint'],('active',))[0]!='active':
                s,why,_=MSTATE[p['mint']]
                log.info(f'{p["sym"]} skipped: mayhem agent is {s}{" ("+why+")" if why else ""} (guard)')
                continue
            if MIN_HOLDERS>0 and not p.get('mc_trig'):          # launch mode (market-cap mode already checked)
                h=await asyncio.to_thread(count_holders,p['mint'],p['curve'])
                if h is None or h<MIN_HOLDERS:
                    log.info(f'{p["sym"]} skipped: {"holders check failed" if h is None else f"only {h} holders"} (need {MIN_HOLDERS})')
                    continue
            if DEV_MAX and not p.get('dev_checked') and not await dev_ok(p,now):   # launch / movers mode
                continue
            if (TOP_MAX or TOPSUM_MAX) and not p.get('top_checked'):              # launch / movers / devsold mode
                if not await top_ok(p,now):
                    continue
                log.info(f'{p["sym"]}: biggest holder has {p["top"]*100:.1f}%, top 20 wallets {p["top20"]*100:.1f}% - ok to buy')
            if BUNDLE_MAX and not p.get('bundle_checked'):                        # launch / movers / devsold mode
                if not await bundle_ok(p):
                    continue
                log.info(f'{p["sym"]}: bundled wallets hold {p["bundle"]*100:.1f}% (limit {BUNDLE_ARG}%) - ok to buy')
            size=equity() if ALLIN else min(SIZE,equity()/MAXPOS*1.0)    # all-in: the whole balance, profits included
            if PCT_ARG:
                size=trading()*PCT_ARG/100                 # % of what is left to trade (the vault is never used)
            sbot=None
            if p['mint'] in st['trades']:
                continue                                   # some bot already holds this coin: never a second one on it
            if SPLIT_ARG and p['mint'] in TRADED:
                continue                                   # split mode: each coin is traded only once, ever
            if SPLIT_ARG:
                if not st['bots']:
                    continue                               # every bot retired: only the vault is left
                sbot=free_bot()
                if sbot is None:
                    continue                               # every bot already holds a coin
                size=sbot['money']*(PCT_ARG or 100)/100
            if LIVE:
                if ALLIN:                                  # whole bot balance, but never more than the wallet can pay
                    try:
                        spendable=(LV.balance_cached()/1e9-LV.RESERVE_SOL-0.003)*usd   # 0.003 SOL: coin-account rent + tx fees
                    except Exception:
                        spendable=0
                    size=min(equity(),spendable)-sum(INFLIGHT.values())
                else:
                    size=min(size if PCT_ARG else SIZE,LIVE_MAX,trading()-sum(INFLIGHT.values()))
                if size<0.5 or len(st['trades'])+len(INFLIGHT)>=MAXPOS:
                    continue
                INFLIGHT[p['mint']]=size
                asyncio.create_task(live_buy(p,size,usd,vt,vs))
                continue
            sol_in=size/usd-TXSOL
            if sol_in<=0:
                continue
            tok=buy_tokens(vt,vs,sol_in)
            e=(size/tok) if tok>0 else 0
            mark=vs/vt*usd
            if SPLIT_ARG:
                TRADED.add(p['mint'])
                st['traded']=sorted(TRADED)
            st['trades'][p['mint']]=dict(stage='open',side='long',sym=p['sym'],curve=p['curve'],tokens=tok,size=size,e=e,mark=mark,
                                         stop=e*(1-SL),tp=e*(1+TP),fill_ts=now,t_fill=datetime.now(timezone.utc).isoformat(),
                                         mc_buy=mark*SUPPLY,**({'bot':sbot['id']} if sbot else {}))
            moved=f', moved {(vs/vt*SUPPLY*usd/p["mc_trig"]-1)*100:+.1f}% since the trigger' if p.get('mc_trig') else ''
            log.info(f'BOUGHT {p["sym"]} (via {p.get("src","?")}) ${size:.2f} ({sol_in:.4f} SOL) {since_launch(p,now):.1f}s after launch @ ${e:.3e}/token, '
                     f'market cap ${vs/vt*SUPPLY*usd:,.0f}{moved} (price impact incl. fee {(e/mark-1)*100:+.1f}%)')
        # 2) exits - each trade on its own, so one strange coin can never crash the whole bot
        for mint,q in list(st['trades'].items()):
            try:
                await manage_exit(mint,q,cur,usd,now)
            except Exception as e:
                log.info(f'{q.get("sym",mint)} exit check error ({e}) - will retry next second')
        save()


def migrated_state():
    """the bonding curve's last state when a coin 'graduates' (all 793.1M sellable tokens bought): ~115 SOL / ~279.9M tokens.
    After that pump.fun empties the curve and the coin trades on PumpSwap, which this simulator can't follow,
    so a migrated coin is sold at this final curve price (what pump.fun shows right at migration)."""
    vt=1073000000-793100000
    vs=30*1073000000/vt
    return vt,vs


async def manage_exit(mint,q,cur,usd,now):
    q.setdefault('mint',mint)
    age=now-q['fill_ts']
    st_now=cur.get(q['curve'])
    if st_now is not None:
        vt,vs,done=st_now
        if (done or vt<=0 or vs<=0) and not q.get('amm') and not q.get('no_amm'):
            # graduated: find its PumpSwap pool and keep managing the trade there (target / stop / time, same rules)
            if not q.get('grad_ts'):
                q['grad_ts']=now
                log.info(f'{q["sym"]} finished its bonding curve -> moving to PumpSwap. Looking up its pool; '
                         f'the bot keeps managing the trade there (same target / stop / time limit)')
            if now-q['grad_ts']<GRAD_WAIT:
                if not q.get('pool_busy') and now-q.get('pool_try',0)>=2:
                    q['pool_try']=now
                    q['pool_busy']=True
                    asyncio.create_task(find_pool(mint,q))
                return
            q['no_amm']=True
            log.info(f'{q["sym"]}: no PumpSwap pool found {GRAD_WAIT}s after graduating')
        if (done or vt<=0 or vs<=0) and q.get('amm'):
            return                              # pool found but not readable this second: wait for the next read
        if LIVE and (done or vt<=0 or vs<=0):
            if not q.get('stuck'):
                q['stuck']=True
                q['stuck_ts']=now
                log.info(f'!! {q["sym"]} finished its bonding curve (moved to PumpSwap) - the bot can not sell it there. '
                         f'SELL IT BY HAND on https://pump.fun/coin/{mint} or in Phantom')
                save()
                desktop_alert(f'{q["sym"]} finished its bonding curve and moved to PumpSwap.\n\n'
                              f'The bot CAN NOT sell it. Sell it yourself in Phantom (or on pump.fun):\n'
                              f'https://pump.fun/coin/{mint}\n\n'
                              f'When you have sold it, the bot notices on its own (within ~10 s) and records the result.',
                              f'SELL IN PHANTOM: {q["sym"]}')
            if q.get('force') and not q.get('force_said'):
                q['force_said']=True
                log.info(f'URGENT SELL: {q["sym"]} is on PumpSwap - the bot can not sell it. Sell it in Phantom.')
            # watch the wallet: once the coin is gone (sold by hand), record what really came back and free the budget
            if now-q.get('hand_check',0)>=10 and not q.get('hand_busy'):
                q['hand_check']=now
                q['hand_busy']=True
                asyncio.create_task(check_hand_sell(mint,q,usd))
            return
        if done or vt<=0 or vs<=0:
            # paper, graduated and NO PumpSwap pool found: last resort, sell at the final curve price (optimistic)
            vt,vs=migrated_state()
            q['vt_now'],q['vs_now']=vt,vs
            q['mark']=vs/vt*usd
            record(q,time.time(),max(sell_sol(vt,vs,q['tokens'])-TXSOL,0),usd,'migrated (no PumpSwap pool found)')
            del st['trades'][mint]
            return
        q['last_vt'],q['last_vs']=vt,vs
        q['mark']=vs/vt*usd
    elif (age>=HOLD+60 or q.get('force')) and q.get('last_vt') and not LIVE:
        # can't read the coin any more: close at the time limit at the last price we saw
        vt,vs=q['last_vt'],q['last_vs']
        q['vt_now'],q['vs_now']=vt,vs
        record(q,time.time(),max(sell_sol(vt,vs,q['tokens'])-TXSOL,0),usd,
               'manual (last known price)' if q.get('force') else 'time (last known price)')
        del st['trades'][mint]
        return
    else:
        return
    back=sell_sol(vt,vs,q['tokens'])-TXSOL
    net=back*usd/q['size']-1
    q['hi']=max(q.get('hi',net),net)            # best / worst this trade was worth while open (logged in the CSV)
    q['lo']=min(q.get('lo',net),net)
    why=('manual' if q.get('force') else q['mayhem_exit'] if q.get('mayhem_exit') else 'target' if net>=TP else 'stop' if (not NOSTOP and net<=-SL) else 'time' if age>=HOLD else None)
    if not why:
        return
    if LIVE:
        if not q.get('selling'):
            q['selling']=True
            asyncio.create_task(live_sell(mint,q,why,usd))
        return
    await asyncio.sleep(SELL_DELAY)                     # the sell lands a moment later
    again=(await asyncio.to_thread(read_curves,[q['curve']])).get(q['curve'],(vt,vs,False))
    vt2,vs2,done2=again
    if done2 or vt2<=0 or vs2<=0:                       # it graduated in that second: no sale, follow it onto PumpSwap
        return
    q['vt_now'],q['vs_now']=vt2,vs2
    record(q,time.time(),max(sell_sol(vt2,vs2,q['tokens'])-TXSOL,0),usd,why)
    del st['trades'][mint]


def desktop_alert(text,title):
    """impossible-to-miss Windows popup (on top of everything, with the warning sound). Never blocks the bot."""
    log.info(f'ALERT: {title}')
    if os.name!='nt':
        return

    def show():
        try:
            import ctypes
            import winsound
            for _ in range(3):
                winsound.MessageBeep(0x30)                  # warning sound
                time.sleep(0.4)
            # MB_OK | MB_ICONWARNING | MB_SYSTEMMODAL | MB_SETFOREGROUND | MB_TOPMOST
            ctypes.windll.user32.MessageBoxW(0,text,title,0x0|0x30|0x1000|0x10000|0x40000)
        except Exception:
            pass
    import threading
    threading.Thread(target=show,daemon=True).start()


async def find_pool(mint,q):
    """a held coin just graduated: look up its PumpSwap pool (it appears within seconds of graduating)"""
    try:
        pool=await asyncio.to_thread(AM.find_pool,mint)
        if not pool:
            return                                      # not there yet - manage_exit asks again in 2 s
        if LIVE and pool['cashback']:
            q['no_amm']=True                            # the bot's PumpSwap sell can't do cashback coins -> alert
            log.info(f'{q["sym"]} is a cashback coin on PumpSwap - the bot can not sell this type there')
            return
        q['amm']=pool
        AMMP[q['curve']]=pool
        log.info(f'{q["sym"]} is on PumpSwap now (pool {pool["pool"][:8]}..) - priced from the pool, '
                 f'{"REAL sell on PumpSwap" if LIVE else "paper sell"} at target / stop / time limit as usual')
        save()
    except Exception as e:
        log.info(f'{q.get("sym",mint)}: PumpSwap pool lookup failed ({e}) - trying again')
    finally:
        q['pool_busy']=False


async def check_hand_sell(mint,q,usd):
    """a coin stuck on PumpSwap: has the wallet sold it by hand yet? then record the real result."""
    try:
        left=await asyncio.to_thread(LV.held,mint)
        if left>0:
            return
        found=await asyncio.to_thread(LV.find_hand_sell,mint,q.get('fill_ts',0))
        if found:
            back,sigs=found
            q['exit_px']=back/1e9*usd/q['tokens'] if q.get('tokens') else 0
            record(q,time.time(),max(back,0)/1e9,usd,'sold by hand (PumpSwap)')
            log.info(f'{q["sym"]}: you sold it by hand - got {back/1e9:.5f} SOL back. recorded, budget freed. '
                     + '  '.join(f'https://solscan.io/tx/{s}' for s in sigs))
        else:
            # the coin is gone from the wallet but no sell was found in the last 40 transactions: record $0 back,
            # say so clearly (the real money is in the wallet either way - this only affects the bot's own P&L)
            n=q.get('hand_miss',0)+1
            q['hand_miss']=n
            if n<6:                                         # give the RPC ~1 min to show the transaction first
                return
            record(q,time.time(),0,usd,'gone from wallet (sell not found)')
            log.info(f'{q["sym"]}: no longer in the wallet, but its sell transaction was not found - recorded as $0 back. '
                     'Check Phantom for what you really got; the bot balance may be lower than the wallet.')
        st['trades'].pop(mint,None)
        save()
    except Exception as e:
        log.info(f'{q.get("sym",mint)}: wallet check failed ({e}) - trying again in 10 s')
    finally:
        q['hand_busy']=False


async def live_buy(p,size,usd,vt,vs):
    """one REAL buy. Runs in the background; the trade is recorded with what the chain says really happened."""
    try:
        # vt/vs = the price read this decision was made on: passed in so the buy is sent without another RPC call
        r=await asyncio.to_thread(LV.buy,p['mint'],int(size/usd*1e9),LV.BUY_SLIP,(vt*1e6,vs*1e9,False))
    except Exception as e:
        log.info(f'BUY FAILED {p["sym"]}: {e}')
        return
    finally:
        INFLIGHT.pop(p['mint'],None)
    tok=r['tokens']/1e6
    if tok<=0:
        log.info(f'BUY {p["sym"]}: transaction landed but no tokens arrived?! check https://solscan.io/tx/{r["sig"]}')
        return
    cost=r['cost']/1e9*usd
    e=cost/tok
    now=time.time()
    st['trades'][p['mint']]=dict(stage='open',side='long',sym=p['sym'],curve=p['curve'],tokens=tok,size=cost,e=e,mark=vs/vt*usd,
                                 stop=e*(1-SL),tp=e*(1+TP),fill_ts=now,t_fill=datetime.now(timezone.utc).isoformat(),
                                 mint=p['mint'],live=True,sig=r['sig'],raw=r['tokens'])
    save()
    log.info(f'BOUGHT (REAL) {p["sym"]} for ${cost:.2f} ({r["cost"]/1e9:.5f} SOL, fees included) {since_launch(p,now):.1f}s after launch, '
             f'{tok:,.0f} tokens @ ${e:.3e}{" (amount estimated)" if r.get("guess") else ""} - sent {r.get("t_pre",0):.2f}s after '
             f'the decision, confirmed after {r.get("t_conf",0):.1f}s  https://solscan.io/tx/{r["sig"]}')


async def live_sell(mint,q,why,usd):
    """one REAL sell of everything held. First try: at most PUMP_SELL_SLIP below the quote; after a failure: at any price."""
    tries=q.get('sell_fails',0)
    try:
        # first try: the amount we know we bought + this second's price read -> sent with no extra RPC call.
        # a retry reads the wallet and coin again (in case something changed, e.g. sold by hand)
        fast=tries==0 and q.get('raw') and q.get('last_vt')
        if q.get('amm'):                                # graduated: sell on PumpSwap (last_vt/last_vs = the pool's stacks)
            r=await asyncio.to_thread(LV.sell_amm,mint,LV.SELL_SLIP if tries==0 else 1.0,q['raw'] if fast else None,
                                      q['amm'],(int(q['last_vt']*1e6),int(q['last_vs']*1e9)) if fast else None)
        else:
            r=await asyncio.to_thread(LV.sell,mint,LV.SELL_SLIP if tries==0 else 1.0,
                                      q['raw'] if fast else None,(q['last_vt']*1e6,q['last_vs']*1e9,False) if fast else None)
    except Exception as e:
        q['sell_fails']=tries+1
        q['selling']=False
        if 'holds none' in str(e):
            found=None
            try:
                found=await asyncio.to_thread(LV.find_hand_sell,mint,q.get('fill_ts',0))
            except Exception:
                pass
            if found:
                back,sigs=found
                q['exit_px']=back/1e9*usd/q['tokens'] if q.get('tokens') else 0
                record(q,time.time(),max(back,0)/1e9,usd,'sold by hand')
                log.info(f'{q["sym"]}: you already sold it yourself - got {back/1e9:.5f} SOL back. recorded.')
            else:
                log.info(f'{q["sym"]}: the wallet holds none of it any more (sold by hand?) - removed from the bot, counted as $0 back')
                record(q,time.time(),0,usd,'gone from wallet')
            st['trades'].pop(mint,None)
            save()
            return
        log.info(f'SELL FAILED {q["sym"]} ({why}): {e} - trying again'+(' at ANY price' if tries==0 else ''))
        return
    back=r['back']/1e9
    q['exit_px']=back*usd/q['tokens'] if q['tokens'] else 0
    record(q,time.time(),back,usd,why)
    log.info(f'   sell sent {r.get("t_pre",0):.2f}s after the decision, confirmed after {r.get("t_conf",0):.1f}s  '
             f'https://solscan.io/tx/{r["sig"]}')
    st['trades'].pop(mint,None)
    save()


def keep_awake():
    """Windows: don't let the PC fall asleep on its own while this bot runs (asleep = no internet, the bot is frozen,
    open trades can't be sold). Closing the lid / pressing Sleep still sleeps it. Ends automatically when the bot stops."""
    if os.name=='nt':
        try:
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000|0x00000001)   # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
        except Exception:
            pass


async def main():
    save()
    keep_awake()
    if LIVE:
        try:
            bal=await asyncio.to_thread(LV.sol_balance)
            usd=await asyncio.to_thread(sol_usd)
        except Exception as e:
            sys.exit(f'live: {e}')
        LV.warm()                   # keep a fresh blockhash + wallet balance ready, so trades are sent with no waiting
        log.info(f'*** LIVE - REAL MONEY *** wallet {LV.wallet().pubkey()} has {bal/1e9:.4f} SOL (${bal/1e9*(usd or 0):.2f}). '
                 f'bot budget ${CAPITAL:g}, ${SIZE:g} per trade (max {MAXPOS} at once), priority tip {LV.PRIORITY_SOL} SOL/tx')
        if usd and bal/1e9*usd<SIZE+2:
            log.info('!! the wallet has less SOL than one trade + fees - send SOL to the address above')
    how=(f'watch every {"Movers" if MOVERS else "new"} coin for {WATCH_MAX/60:.0f} min, buy as soon as its market cap '+('RISES INTO ' if FRESH else 'reaches ')+f'${MCAP:,.0f} '
         f'(only while it is ${MCAP:,.0f}-${MCAP*(1+MAX_OVER):,.0f})'+(' - INSTANT market buy at that moment' if INSTANT else '') if MCAP else
         f'take {TAKE*100:.0f}% of Movers coins (each coin again at most every {MOVERS_COOLDOWN/60:.0f} min), buy asap' if MOVERS else
         f'take {TAKE*100:.0f}% of new coins, buy {"asap" if DELAY<=0 else f"{DELAY:g}s"} after launch')
    log.info(f'PUMP.FUN SNIPER SIMULATOR{" - MAYHEM coins only" if MAYHEM else " - MOVERS list coins (old or new, still on the bonding curve)" if MOVERS else " - normal coins (no mayhem)"}'
             f'{" ("+ARG+" market cap)" if MCAP else ""} - '+('REAL trades from your wallet. ' if LIVE else 'paper only (no wallet, no keys, no transactions). ')+
             f'balance ${equity():.2f}. {how}, '+('ALL-IN: whole balance in one coin at a time (compounding), '
                                                   if ALLIN else 'bot sizes below, ' if SPLIT_ARG else f'{PCT_ARG}% of the trading balance x {MAXPOS}, ' if PCT_ARG else f'${SIZE:g} x {MAXPOS}, ')+
             f'sell at +{TP*100:.0f}% {"(NO stop-loss)" if NOSTOP else f"/ -{SL*100:.0f}%"} after fees{", NO time limit" if NOTIME else f" or after {HOLD:g}s"}. '
             f'fee {FEE*100:.2f}% each way + {TXSOL} SOL per tx'
             +(f'. only coins with at least {MIN_HOLDERS} holders' if MIN_HOLDERS>0 else '')
             +(f'. DEV FILTER: never buys a coin whose dev wallet holds more than {DEV_ARG}% of the supply' if DEV_ARG else '')
             +(f'. DEV-SOLD: buys only after the dev has sold {DEVSOLD_ARG}%+ of his bag'
               +('' if MCAP else f' (each new coin watched {DEVSOLD_WATCH:g}s)') if DEVSOLD_ARG else '')
             +(f'. TOP-HOLDER FILTER: never buys a coin where one wallet holds more than {TOP_ARG}% of the supply' if TOP_ARG else '')+(f'. TOP-20 FILTER: never buys a coin where the 20 biggest wallets hold more than {TOPSUM_ARG}% together' if TOPSUM_ARG else '')
             +(f'. BUNDLE FILTER: never buys a coin where wallets that bought in the same block together hold more than {BUNDLE_ARG}%' if BUNDLE_ARG else '')
             +(f'. NODIP: never buys a coin that was ever more than {DIP_TOL*100:.0f}% above its price now (checked against every read + its last 100 trades)' if NODIP and MCAP else '')
             +(f'. SLIPPAGE LIMIT: a buy is cancelled if the price ran more than {SLIP_ARG}% past the decision price' if SLIP_ARG and MCAP else '')
             +(f'. DROP LIMIT: a buy is cancelled if the price fell more than {DROP_ARG}% below the decision price' if DROP_ARG and MCAP else '')
             +(f'. JUMP FILTER: never buys a coin that rose more than {JUMP_ARG}% in one ~1s candle' if JUMP_ARG else '')
             +('. SELL-HEAVY FILTER: buys only while the last 60s had more SOL sold than bought' if SELLHEAVY else '')
             +(f'. BUYERS FILTER: buys only with {BUYERS_ARG}+ different buyers in the last 60s' if BUYERS_ARG else '')
             +(f'. never coins that reach the level less than {MIN_AGE}s after launch' if MIN_AGE and MCAP else '')
             +(f'. BANK: {BANK_ARG}% of every new profit high goes to a vault that is never traded' if BANK_ARG else '')
             +(f'. PEAK STOP: pause when the trading balance is {PEAK_ARG}% below its high' if PEAK_ARG else '')
             +(f'. DIVIDE AND CONQUER: 1 main bot + up to {SPLIT_ARG} sub-bots, every profit 50% vault / 50% new sub-bot (once all exist: tops up the sub-bots in turn), each bot {str(PCT_ARG)+"% of its money" if PCT_ARG else "all-in"} on its own coin' if SPLIT_ARG else '')
             +(f'. COOLDOWN: {COOL_SEC/60:.0f} min break after {COOL_ARG} rug-sized losses in a row' if COOL_ARG else ''))
    if st['trades']:
        log.info(f'continuing {len(st["trades"])} open trades from {S}')
    for m,q in st['trades'].items():
        q.pop('hand_busy',None)                 # a wallet check that was running when the bot stopped
        q.pop('pool_busy',None)
        if q.get('stuck'):
            q['no_amm']=True                    # already handed to you to sell in Phantom: keep watching the wallet for that
        if q.get('amm'):
            AMMP[q['curve']]=q['amm']           # a trade already on PumpSwap: keep pricing it from its pool
        elif q.get('grad_ts'):
            q['grad_ts']=time.time()            # was still looking for the pool: give the lookup a fresh minute
        if LIVE and q.get('stuck'):
            desktop_alert(f'{q["sym"]} is still on PumpSwap (finished its bonding curve) - the bot CAN NOT sell it.\n\n'
                          f'If you have not sold it yet, sell it in Phantom or on https://pump.fun/coin/{m}\n\n'
                          f'The bot checks the wallet every 10 s and records the result once it is sold.',
                          f'SELL IN PHANTOM: {q["sym"]}')
    await asyncio.gather(*((movers_feed(),) if MOVERS else (*(() if ONLY_PUMPFUN else (feed(),backup_feed())),pumpfun_feed())),*((mayhem_watch(),) if MAYHEM else ()),*((devsold_watch(),) if DEVSOLD else ()),guarded(trader))


async def guarded(fn):
    """keep the trading loop alive: if anything unexpected breaks it, log it and start it again"""
    while True:
        try:
            await fn()
        except Exception as e:
            log.info(f'trading loop error ({type(e).__name__}: {e}) - restarting it in 2s')
            save()
            await asyncio.sleep(2)


if __name__=='__main__':
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        save()
        log.info(f'stopped. open trades kept in {S}, restart to continue')
