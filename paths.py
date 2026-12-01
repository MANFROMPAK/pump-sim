"""where every bot keeps its files:
    csv/    trade logs (*.csv), the dashboard's equity history (*_equity.csv), backtest trades.csv
    logs/   every bot's log (*.log)
    state/  every bot's state (*.json: open trades, balance) + the dashboard's .sell / .continue requests
    data/   backtest price history (unchanged)
use f('sim_pump_5k.json') -> 'C:/.../cryptobot/state/sim_pump_5k.json' (folder made if missing)"""
import os
import shutil

HERE=os.path.dirname(os.path.abspath(__file__))
FOLDERS={'.csv':'csv','.log':'logs','.json':'state','.sell':'state','.continue':'state'}


def f(name):
    """file name -> full path inside the right folder"""
    sub=FOLDERS.get(os.path.splitext(name)[1].lower())
    if not sub:
        return os.path.join(HERE,name)
    d=os.path.join(HERE,sub)
    os.makedirs(d,exist_ok=True)
    return os.path.join(d,os.path.basename(name))


def migrate(verbose=True):
    """move bot files still lying in the main folder into csv/ logs/ state/ (safe to run any time no bot is running)"""
    moved=0
    for name in os.listdir(HERE):
        src=os.path.join(HERE,name)
        ext=os.path.splitext(name)[1].lower()
        if not os.path.isfile(src) or ext not in FOLDERS or name=='requirements.txt':
            continue
        dst=f(name)
        try:
            if not os.path.exists(dst):
                shutil.move(src,dst)
                moved+=1
            elif name.endswith('_equity.csv'):          # the dashboard kept writing here: add those samples to the moved file
                with open(src) as a, open(dst,'a') as b:
                    b.write(a.read())
                os.remove(src)
                moved+=1
            elif verbose:
                print(f'not moved (already exists in {FOLDERS[ext]}/): {name}')
        except OSError as e:                             # e.g. a bot still has its log open
            if verbose:
                print(f'not moved ({e.strerror}): {name} - stop that bot and run again')
    if verbose and moved:
        print(f'organized {moved} files into csv/ logs/ state/')
    return moved


if __name__=='__main__':
    migrate()
