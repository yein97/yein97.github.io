"""Base safety plan + conditional extension of the take profit.

Base: ETF j closes >= prev close*(1+X) (one signal entry per ETF per day) -> buy with SIZE*cash; stop at -SL; at +TP:
  if condition C is true at that bar -> do NOT sell; switch to 'extended' mode:
        sell when r >= TP2 (bigger target), or r <= FLOOR (keeps a gain), or (TRAIL) close <= peak*(1-TRAIL) while above FLOOR
  else -> sell (normal +TP take profit)
Every flag uses only data available at that bar's close:
  entry flags (signal bar): gap (first bar of the day), over10 (day change >= +10%), prevday5 (ETF rose >= 5% the previous day),
      prevhigh (close > previous session's highest close), high3 (close > highest close of the prior 3 sessions),
      wave3 (pullback-then-breakout: the highest close since the previous session's start, set >= 30 min earlier,
             was followed by a >= 3% pullback, and this close is above it), vol2 (regular-session bar volume >= 2x the average
             of the same 5-min slot over the previous 5 sessions; pre/after-market volume is not available)
  take-profit-moment flags (bar where r first >= TP): fast (<= 30 min after the fill), speed (last 5 minutes >= +2%),
      vol2tp (as vol2, on this bar), prevhigh_tp, high3_tp, mom_any (fast or speed or vol2tp), mom2 (at least two of them)
"""
import bisect, os
import numpy as np, pandas as pd
from bt3 import Tape, close_tables, FX, INIT, STALE

def load_volume(path):
    """regular-session 5-min volume (10k shares) -> {(date, minute, j): vol}"""
    vol = {}
    for line in open(path).read().strip().split('\n'):
        d, s, vals = line.split('|'); j = 0 if s == 'SOXL' else 1
        for k, v in enumerate(vals.split(',')):
            if v != '': vol[(d, 570 + 5 * k, j)] = float(v)
    return vol

def rv_table(vol):
    """relative volume vs the same slot over the previous 5 sessions"""
    dates = sorted({k[0] for k in vol}); rv = {}
    for di, d in enumerate(dates):
        prevd = dates[max(0, di - 5):di]
        for (dd, m, j), v in [(k, x) for k, x in vol.items() if k[0] == d]:
            ref = [vol[(p, m, j)] for p in prevd if (p, m, j) in vol and vol[(p, m, j)] > 0]
            if ref: rv[(d, m, j)] = v / (sum(ref) / len(ref))
    return rv

class FTape(Tape):
    def __init__(self, df, dates, prev, prevday, rv, step_min):
        super().__init__(df, dates, prev, prevday)
        self.step = step_min
        full = df.sort_values('t').reset_index(drop=True)
        n = self.n; idx_of_t = {int(t): k for k, t in enumerate(full.t)}
        sess_dates = sorted(full.date.unique())
        fl = {k: (np.zeros(n, bool), np.zeros(n, bool)) for k in ('gap', 'prevhigh', 'high3', 'wave3', 'vol2', 'speed')}
        for j, col in ((0, 'L_close'), (1, 'S_close')):
            c_full = full[col].values; d_full = full.date.values
            day_max = full.groupby('date')[col].max().to_dict()
            day_first = full.groupby('date').t.min().to_dict()
            for i in range(n):
                d = self.date[i]; ti = self.t[i]; gi = idx_of_t[ti]; c = c_full[gi]; di = sess_dates.index(d)
                fl['gap'][j][i] = ti == day_first[d]
                if di >= 1: fl['prevhigh'][j][i] = c > day_max[sess_dates[di - 1]]
                if di >= 3: fl['high3'][j][i] = c > max(day_max[x] for x in sess_dates[di - 3:di])
                if di >= 1:
                    s0 = idx_of_t[day_first[sess_dates[di - 1]]]
                    w = c_full[s0:gi]
                    if len(w) > 0:
                        h = int(np.argmax(w)); H1 = w[h]
                        if h <= len(w) - (30 // step_min) and h + 1 < len(w):
                            L = w[h + 1:].min()
                            fl['wave3'][j][i] = (H1 - L) / H1 >= 0.03 and c > H1
                back = idx_of_t.get(ti - 300)
                if back is not None: fl['speed'][j][i] = c / c_full[back] - 1 >= 0.02 - 1e-12
                m = self.minute[i]
                slot = m - m % 5 if step_min == 5 else (m - 4) - (m - 4) % 5   # 1-min tape: last completed 5-min slot
                r = rv.get((d, slot, j))
                fl['vol2'][j][i] = r is not None and r >= 2.0
        self.flags = {k: (list(map(bool, a)), list(map(bool, b))) for k, (a, b) in fl.items()}

ENTRY_FLAGS = ('gap', 'over10', 'prevday5', 'prevhigh', 'high3', 'wave3', 'vol2')
TP_FLAGS = ('fast', 'speed', 'vol2tp', 'prevhigh_tp', 'high3_tp', 'mom_any', 'mom2')

def cond_value(d, C, j, ei_sig, k, fill_t):
    f = d.flags
    if C == 'never': return False
    if C == 'always': return True
    if C == 'over10': return d.chg[j][ei_sig] >= 0.10 - 1e-12
    if C == 'prevday5': return d.pd5[j][ei_sig]
    if C in ('gap', 'prevhigh', 'high3', 'wave3', 'vol2'): return f[C][j][ei_sig]
    fast = d.t[k] - fill_t <= 1800; speed = f['speed'][j][k]; v = f['vol2'][j][k]
    if C == 'fast': return fast
    if C == 'speed': return speed
    if C == 'vol2tp': return v
    if C == 'prevhigh_tp': return f['prevhigh'][j][k]
    if C == 'high3_tp': return f['high3'][j][k]
    if C == 'mom_any': return fast or speed or v
    if C == 'mom2': return (fast + speed + v) >= 2
    raise ValueError(C)

def sim(d, C='never', TP2=0.10, FLOOR=0.02, TRAIL=None, X=0.07, TP=0.05, SL=0.12, SIZE=0.5,
        EARLY=None, MAXHOLD=None, SLMAP=None, delay=1, fee=0.001, slip_reg=0.0005, slip_ext=0.0015, slip_mult=1.0, record=False):
    t, n, reg, op, cl, chg = d.t, d.n, d.reg, d.open, d.close, d.chg
    nxt = d.fill_index(delay); sr, se = slip_reg * slip_mult, slip_ext * slip_mult
    cash = INIT; A = None; pend = None; mode = 'base'; pk = 0.0
    used = set(); trades = []; eq_peak = INIT; mdd = 0.0; day_eq = {}; log = [] if record else None
    for i in range(n):
        if pend and pend[1] == i:
            kind, _, target, j, sig = pend; pend = None; s = sr if reg[i] else se
            if kind == 'entry':
                if t[i] - target <= STALE:
                    price = op[j][i] * (1 + s); q = int(cash * SIZE // (price * (1 + fee)))
                    if q >= 1:
                        c = q * price * (1 + fee); cash -= c; A = dict(j=j, q=q, cost=c, px=price, i=i, sig=sig, ft=t[i]); used.add((d.date[i], j)); mode = 'base'; pk = 0.0
            else:
                price = op[A['j']][i] * (1 - s); pr = A['q'] * price * (1 - fee); cash += pr
                trades.append((A['j'], A['i'], i, A['px'], price, A['q'], A['cost'], pr, pr - A['cost'], kind, A['sig'])); A = None
            if record: log.append((t[i], kind))
        if pend is None:
            tgt = t[i] + 60 * (1 + delay); k = nxt[i]
            if A:
                j = A['j']; r = cl[j][i] / A['px'] - 1; kind = None
                sl_i = SLMAP.get((d.date[A['i']], j), SL) if SLMAP else SL
                if mode == 'base':
                    if EARLY and t[i] - A['ft'] <= EARLY[0] * 60 and r <= -EARLY[1] + 1e-12: kind = 'early'
                    elif MAXHOLD and t[i] - A['ft'] >= MAXHOLD and r < TP - 1e-12: kind = 'time'
                    elif r >= TP - 1e-12:
                        if cond_value(d, C, j, A['sig'], i, A['ft']): mode = 'ext'; pk = r
                        else: kind = 'tp'
                    elif r <= -sl_i + 1e-12: kind = 'sl'
                if mode == 'ext' and kind is None:
                    pk = max(pk, r)
                    if r >= TP2 - 1e-12: kind = 'tp2'
                    elif r <= FLOOR + 1e-12: kind = 'floor'
                    elif TRAIL and (1 + r) <= (1 + pk) * (1 - TRAIL) + 1e-12: kind = 'trail'
                if kind and k < n: pend = (kind, k, tgt, None, None)
            else:
                cand = [j for j in (0, 1) if chg[j][i] >= X - 1e-12 and (d.date[i], j) not in used]
                if cand and k < n:
                    j = max(cand, key=lambda x: (chg[x][i], -x)); pend = ('entry', k, tgt, j, i)
        s = sr if reg[i] else se
        eq = cash + (A['q'] * cl[A['j']][i] * (1 - s) * (1 - fee) if A else 0.0)
        eq_peak = max(eq_peak, eq); mdd = min(mdd, eq / eq_peak - 1); day_eq[d.date[i]] = eq
    if A:
        i = n - 1; s = sr if reg[i] else se; price = cl[A['j']][i] * (1 - s); v = A['q'] * price * (1 - fee)
        trades.append((A['j'], A['i'], i, A['px'], price, A['q'], A['cost'], v, v - A['cost'], 'unsold_marked', A['sig'])); cash += v
    pn = [x[8] for x in trades]; w = sum(p > 0 for p in pn); prev = INIT; worst_day = 0.0
    for e in day_eq.values(): worst_day = min(worst_day, e / prev - 1); prev = e
    res = dict(net_krw=(cash - INIT) * FX, ret=cash / INIT - 1, trades=len(pn), wins=w, win_rate=w / len(pn) if pn else float('nan'),
               mdd=mdd, worst_day=worst_day, worst_trade_krw=min(pn) * FX if pn else 0.0,
               n_tp=sum(x[9] == 'tp' for x in trades), n_tp2=sum(x[9] == 'tp2' for x in trades), n_floor=sum(x[9] == 'floor' for x in trades),
               n_trail=sum(x[9] == 'trail' for x in trades), n_sl=sum(x[9] == 'sl' for x in trades),
               n_early=sum(x[9] == 'early' for x in trades), n_time=sum(x[9] == 'time' for x in trades))
    if record: res['trades_detail'] = trades; res['log'] = log; res['day_eq'] = dict(day_eq)
    return res
