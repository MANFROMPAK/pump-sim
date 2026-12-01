# pump_sim – pump.fun sniper simulator

A bot that trades new pump.fun coins (Solana) **with paper money**. It reads real, live prices from the blockchain and
simulates every buy and sell with pump.fun's own price formula, fees included, so you can test a strategy without
risking anything.

- **Paper by default:** no wallet, no keys, no transactions. Real money only happens if you add the word `live`
  (see the end of this file).
- **Free:** it only uses free public data (pump.fun's coin list, the public Solana RPC, Bitget's SOL price). No account
  or API key is needed.

> **Honest warning:** in our own tests, buying fresh launches blindly **lost money**. Most new coins never move, and
> every trade pays ~4–6% in fees. Some launches are scams built to drain bots. Treat this as a way to test ideas, not a
> money printer.

---

## 1. Setup (once)

1. Install **Python 3.10 or newer** from <https://www.python.org/downloads/>. On Windows, tick **"Add Python to PATH"**
   in the installer.
2. Unzip this folder anywhere, open a terminal in it (on Windows: click the address bar of the folder, type `cmd`, press
   Enter) and install the libraries:
   ```
   pip install -r requirements.txt
   ```
3. Optional: settings can go in a `.env` file in the same folder (e.g. `PUMP_CAPITAL=100`). Without one, the defaults below are used.

## 2. Run it

```
python pump_sim.py
```
On Windows you can also double-click `start_sim.bat`.

What you'll see in the log:
```
BOUGHT CAT.7xQ2 $2.00 (0.0279 SOL) 3.1s after launch @ $2.03e-06/token, market cap $5,120
SOLD CAT.7xQ2 (target) after 14s: got $2.25 back for $2.00 -> +12.4% ($+0.25)  balance $100.25
```
Stop it with **Ctrl+C**. Open trades are saved; start it again with the same command and it carries on.

### Dashboard (optional)
```
python dashboard.py
```
Then open <http://127.0.0.1:8050>, or double-click `start_dashboard.bat`. It shows every bot's balance, win rate, trades
and equity curve, and has Start / Stop / Sell buttons. It only listens on your own computer.

## 3. How it works

1. **New coins:** it reads pump.fun's newest-coins list every 2 s.
2. **Choose:** it picks coins according to the mode (below).
3. **Price:** every ~1 s it reads each coin's bonding-curve account on Solana. That is the coin's real price.
4. **Buy (simulated):** your dollars go into the curve; your own size moves the price, the 1% fee and network fee are
   taken.
5. **Sell:** at **+10%** after fees (target), **−30%** (stop-loss) or after **300 s** (time limit), whichever comes
   first. The sell fills 1 s after the trigger at the price then, so a rug in that second hurts you like it would for
   real.
6. If a coin "graduates" to PumpSwap, the trade follows it there.

## 4. Modes

| Command | What it buys |
|---|---|
| `python pump_sim.py` | a random half of brand-new coins, as fast as possible |
| `python pump_sim.py 10k` | watches new coins and buys when the market cap reaches $10k (any amount: `5k`, `20k`, `7500`) |
| `python pump_sim.py mayhem` | only "mayhem mode" coins (traded by pump.fun's AI agent) |
| `python pump_sim.py movers` | coins from pump.fun's *Movers* list (moving fast right now) |
| `python pump_sim.py devsold90` | new coins, but only **after their creator has sold 90%+** of his tokens (`devsold100` = all) |

## 5. Options (add any of them, in any order)

Each combination gets its **own balance and files**, so you can run several side by side and compare them.

| Option | Meaning |
|---|---|
| `tp20` | sell at +20% instead of +10% |
| `sl50` / `nostop` | 50% stop-loss / no stop-loss |
| `hold120` | time limit 120 s instead of 300 s |
| `size5` | $5 per trade instead of $2 |
| `max5` | at most 5 trades open at once |
| `budget30` | start with $30 instead of $100 |
| `allin` | the whole balance in one coin at a time (compounding) |
| `holders15` | only coins held by at least 15 wallets |
| `dev10` | skip a coin if its creator still holds more than 10% |
| `top15` | skip a coin if **any single wallet** holds more than 15% (a big holder can rug you) |
| `jump50` | skip a coin that jumped more than 50% in one ~1 s candle (one big buyer holding the bag) |
| `age120` | market-cap mode: skip coins that got there in under 120 s |
| `fresh` | market-cap mode: only coins rising into the level for the first time |
| `nodip` | market-cap mode: never buy a coin that is coming DOWN from a higher peak (only fresh highs) |
| `slip10` | market-cap mode: cancel the buy if the price ran more than 10% past the decision price before it landed |
| `drop5` | market-cap mode: cancel the buy if the price fell more than 5% below the decision price (already being dumped) |
| `upto21k` | market-cap mode: top of the buy range (with `19k`: buy only between $19,000 and $21,000; default is level +25%) |
| `pct10` | trade 10% of the balance per trade instead of a fixed size |
| `bank50` | move 50% of every profit into a vault that is never traded |
| `peak25` | stop buying if the trading balance falls 25% from its peak |
| `cool2` | after a big loss (rug), wait 2 minutes before buying again |
| `split5` | **divide & conquer** (paper only, see below) |
| `instant` | market-cap mode: buy at that same price read instead of ~1 s later |
| `guard` | mayhem mode: skip/sell when the AI agent pauses or stops |

Examples:
```
python pump_sim.py 10k sl50 tp20 top15
python pump_sim.py devsold90 top15 holders15 size5
```

**Safety built in:** a **kill switch** pauses new buys if the balance falls 15% (press *Continue* on the dashboard to go
on). Coins with a rigged bonding curve (fake price) are skipped.

### Divide & conquer (`split5`)

```
python pump_sim.py 19k tp6 split5 fresh nodip jump50 upto21k slip10 drop5 budget20
```
Or double-click `start_split.bat` (starts the bot + dashboard and opens the *Divide & conquer* page).

- Starts with one main bot holding the whole budget.
- Every profit: **50% goes to the vault** (never traded again), **50% starts a new sub-bot** (up to 5).
  Once 5 sub-bots exist, that 50% tops up the sub-bots in turn.
- Every coin is traded **only once**, and two bots never hold the same coin.
- A bot that drops under $1 is retired and its dust goes to the vault. The kill switch is off in this mode.
- The dashboard page shows the bot family tree, the vault (and when your initial money is recovered), and every
  buy/sell with time and market cap.
- Paper only: it refuses to start together with `live` or `allin`.

## 6. Files

| Folder | What's in it |
|---|---|
| `logs/` | the log of each bot (`sim_pump_<options>.log`) |
| `csv/` | every closed trade (`sim_pump_trades_<options>.csv`), opens in Excel |
| `state/` | balance and open trades; delete a bot's `.json` here to start it from scratch |

Other files: `pump_amm.py` (PumpSwap prices), `pump_live.py` (real trading, only used with `live`), `paths.py`,
`dashboard.py`, `split_dash.py` (the Divide & conquer page), plus `whale_dash.py` / `whale_find.py`, the dashboard's wallet-research tab.

## 7. Good to know

- **Speed:** the free feed and RPC are slow. Buys land ~1–20 s after a launch. Professional snipers with paid servers
  are in the first 0.4 s, so you're always behind them.
- **"Rate-limiting" messages:** the free Solana RPC limits requests. Running many bots at once makes prices update
  slower. A free account at a provider like Helius gives you a faster `PUMP_RPC` URL to put in `.env`.
- **Paper is a bit optimistic:** a real transaction lands a little later than the simulated one.
- **Judge after 100+ trades.** A few lucky trades mean nothing.
- The pop-up alerts and keep-awake feature are Windows only; everything else works on Mac/Linux too.

## 8. Real money (`live`) – read this first

```
python pump_sim.py live
```
This sends **real transactions** from the wallet whose private key is in `.env` (`PUMP_WALLET_KEY`).

- Make a **brand-new wallet** just for the bot (e.g. a new Phantom account) and only put in what you can afford to lose.
- **Never** give your `.env` to anyone once it has a key in it.
- Limits: `PUMP_LIVE_BUDGET` (total) and `PUMP_LIVE_MAX_TRADE` (per trade).
- Some coins that graduate to PumpSwap can't be sold by the bot. It shows a pop-up telling you to sell in Phantom.
- Test the exact same settings on paper first, for a long time.
