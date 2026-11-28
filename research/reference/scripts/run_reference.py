"""Replay the final plan with the reference engine and print the summary (should match expected/expected_results.json)."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pandas as pd
import bt3, bt7
HERE = os.path.dirname(os.path.abspath(__file__)); OUT = os.path.join(HERE, '..', 'out'); RAW = os.path.join(HERE, '..', 'data_yahoo')
m5 = pd.read_csv(f'{OUT}/bars_5m_all.csv'); ref = pd.read_csv(f'{OUT}/ref_closes_0925_0928.csv')
p5, d5 = bt3.close_tables(ref, m5); rv = bt7.rv_table(bt7.load_volume(f'{RAW}/regular_volume_5m_10k.txt'))
d = bt7.FTape(m5, sorted(m5.date.unique()), p5, d5, rv, 5)
for nm, p in (('final', dict(C='mom_any', TP2=0.15, FLOOR=0.03, TRAIL=0.05, EARLY=(60, 0.06))), ('momentum, no early stop', dict(C='mom_any', TP2=0.15, FLOOR=0.03, TRAIL=0.05)), ('base', dict(C='never'))):
    r = bt7.sim(d, **p)
    print(f"{nm}: net {r['net_krw']:,.0f} KRW, {r['wins']}/{r['trades']} wins, max drawdown {r['mdd']:.2%}, exits tp {r['n_tp']} tp15 {r['n_tp2']} floor {r['n_floor']} trail {r['n_trail']} stop {r['n_sl']} early {r['n_early']}")
