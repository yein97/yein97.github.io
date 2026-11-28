"""Previous-day surge filter + breakout buy -> take profit / stop -> (optional) wait for trend break, buy the opposite.

FLAT: ETF j qualifies if (filter off or j's previous-day regular change >= +5%) and today's close >= prev close*(1+X)
      (X = 0 means 'at/above previous close'). One signal entry per ETF per US trading day.
LEG A (that ETF): close >= fill*(1+TP) -> sell (tp);  close <= fill*(1-SL) -> sell (sl) -> FLAT.
WATCH (only after a tp sell, if flip is on): track the sold ETF's highest close since the sell; when its close <= peak*(1-BRK)
      the trend is judged broken -> buy the opposite ETF. Watching ends at the end of that US trading day.
LEG B (opposite): same TP / SL -> FLAT.
Fill/cost/stale/unsold conventions identical to bt.py and bt2.py.
"""
import bisect
import numpy as np, pandas as pd
FX = 1330.0; SEED_KRW = 10_000_000; INIT = SEED_KRW / FX; STALE = 300
def rcm(d): return 780 if d == '2026-11-27' else 960

def close_tables(*tapes):
    a = pd.concat([x[['t', 'date', 'minute', 'L_close', 'S_close']] for x in tapes]).drop_duplicates('t').sort_values('t')
    reg = a[[570 <= m < rcm(d) for d, m in zip(a.date, a.minute)]]
    last = reg.groupby('date').tail(1).set_index('date')[['L_close', 'S_close']]
    ds = sorted(a.date.unique())
    prev = {ds[k]: tuple(last.loc[ds[k-1]].values) for k in range(1, len(ds)) if ds[k-1] in last.index}
    prevday = {ds[k]: tuple(last.loc[ds[k-1]].values / last.loc[ds[k-2]].values - 1) for k in range(2, len(ds)) if ds[k-1] in last.index and ds[k-2] in last.index}
    return prev, prevday

class Tape:
    def __init__(self, df, dates, prev, prevday):
        df = df[df.date.isin(set(dates))].sort_values('t').reset_index(drop=True)
        self.t = [int(x) for x in df.t]; self.date = list(df.date); self.minute = [int(x) for x in df.minute]; self.n = len(df)
        self.reg = [570 <= m < rcm(d) for d, m in zip(df.date, df.minute)]
        self.open = (list(map(float, df.L_open)), list(map(float, df.S_open)))
        self.close = (list(map(float, df.L_close)), list(map(float, df.S_close)))
        nan = float('nan')
        self.chg = tuple([c / prev[d][j] - 1 if d in prev else nan for c, d in zip(self.close[j], self.date)] for j in (0, 1))
        self.pd5 = tuple([bool(d in prevday and prevday[d][j] >= 0.05 - 1e-12) for d in self.date] for j in (0, 1))
        self._nxt = {}
    def fill_index(self, delay):
        if delay not in self._nxt:
            self._nxt[delay] = [bisect.bisect_left(self.t, ti + 60 * (1 + delay)) for ti in self.t]
        return self._nxt[delay]

def sim(d, filt, X, TP, SL, BRK, delay=1, fee=0.001, slip_reg=0.0005, slip_ext=0.0015, slip_mult=1.0, record=False):
    """BRK=None -> no flip."""
    t = d.t; n = d.n; reg = d.reg; op = d.open; cl = d.close; chg = d.chg; pd5 = d.pd5; nxt = d.fill_index(delay)
    sr = slip_reg * slip_mult; se = slip_ext * slip_mult
    cash = INIT; pos = -1; leg = ''; q = 0; cost = 0.0; px = 0.0; ei = -1
    pk = 0; pj = -1; pidx = -1; ptarget = 0; pwhy = ''; pleg = ''
    watch = None   # (j, peak, date)
    used = set(); trades = []; orders = [] if record else None; eq_peak = INIT; mdd = 0.0; n_cancel = 0
    for i in range(n):
        if pk and pidx == i:
            s = sr if reg[i] else se
            if pk == 1:
                if t[i] - ptarget > STALE:
                    n_cancel += 1
                    if record: orders.append((t[i], 'CANCEL', pj, pleg, 0, 0.0, pwhy))
                else:
                    price = op[pj][i] * (1 + s); qq = int(cash // (price * (1 + fee)))
                    if qq >= 1:
                        c = qq * price * (1 + fee); cash -= c; pos, leg, q, cost, px, ei = pj, pleg, qq, c, price, i
                        if pleg == 'A': used.add((d.date[i], pj))
                        if record: orders.append((t[i], 'BUY', pj, pleg, qq, price, pwhy))
                pk = 0
            else:
                price = op[pos][i] * (1 - s); pr = q * price * (1 - fee)
                trades.append((pos, leg, ei, i, px, price, q, cost, pr, pr - cost, pwhy))
                if record: orders.append((t[i], 'SELL', pos, leg, q, price, pwhy))
                cash += pr; old, oldleg = pos, leg; pos = -1; q = 0; cost = 0.0; pk = 0
                if BRK is not None and oldleg == 'A' and pwhy == 'tp':
                    watch = (old, cl[old][i], d.date[i])
        if not pk:
            if pos >= 0:
                c = cl[pos][i]; why = ''
                if c >= px * (1 + TP) - 1e-12: why = 'tp'
                elif c <= px * (1 - SL) + 1e-12: why = 'sl'
                if why:
                    pk, pwhy, ptarget, pidx = 2, why, t[i] + 60 * (1 + delay), nxt[i]
                    if pidx >= n: pk = 0
            elif watch is not None:
                wj, wpeak, wdate = watch
                if d.date[i] != wdate:
                    watch = None
                else:
                    c = cl[wj][i]; wpeak = max(wpeak, c); watch = (wj, wpeak, wdate)
                    if c <= wpeak * (1 - BRK) + 1e-12:
                        watch = None
                        pk, pj, pleg, pwhy, ptarget, pidx = 1, 1 - wj, 'B', 'trend_break_switch', t[i] + 60 * (1 + delay), nxt[i]
                        if pidx >= n: pk = 0
            if pos < 0 and not pk and watch is None:
                cand = [j for j in (0, 1) if (not filt or pd5[j][i]) and chg[j][i] >= X - 1e-12 and (d.date[i], j) not in used]
                if cand:
                    j = max(cand, key=lambda x: (chg[x][i], -x))
                    pk, pj, pleg, pwhy, ptarget, pidx = 1, j, 'A', 'breakout', t[i] + 60 * (1 + delay), nxt[i]
                    if pidx >= n: pk = 0
        if pos >= 0:
            s = sr if reg[i] else se; eq = cash + q * cl[pos][i] * (1 - s) * (1 - fee)
        else:
            eq = cash
        eq_peak = max(eq_peak, eq); mdd = min(mdd, eq / eq_peak - 1)
    open_end = pos >= 0
    if open_end:
        i = n - 1; s = sr if reg[i] else se; price = cl[pos][i] * (1 - s); v = q * price * (1 - fee)
        trades.append((pos, leg, ei, i, px, price, q, cost, v, v - cost, 'unsold_marked')); cash += v
    pn = [x[9] for x in trades]; nt = len(pn); w = sum(p > 0 for p in pn)
    res = dict(filter=filt, X=X, TP=TP, SL=SL, BRK=BRK if BRK is not None else 'none',
               net_krw=(cash - INIT) * FX, ret=cash / INIT - 1, trades=nt, wins=w, win_rate=w / nt if nt else float('nan'),
               avg_win_krw=(sum(p for p in pn if p > 0) / w * FX) if w else 0.0,
               avg_loss_krw=(sum(p for p in pn if p <= 0) / (nt - w) * FX) if nt - w else 0.0,
               worst_trade_krw=min(pn) * FX if pn else 0.0, mdd=mdd,
               n_tp=sum(x[10] == 'tp' for x in trades), n_sl=sum(x[10] == 'sl' for x in trades),
               n_switch=sum(x[1] == 'B' for x in trades), n_cancel=n_cancel, open_at_end=open_end,
               open_pnl_krw=pn[-1] * FX if open_end else 0.0)
    if record: res['trades_detail'] = trades; res['orders'] = orders
    return res

def trades_frame(d, res):
    rows = []
    for (j, leg, ei, xi, px, xp, q, cost, pr, pnl, why) in res['trades_detail']:
        rows.append(dict(leg={'A': 'breakout_buy', 'B': 'opposite_after_break'}[leg], etf='SOXL' if j == 0 else 'SOXS',
                         entry_date=d.date[ei], entry_et=f'{d.minute[ei]//60:02d}:{d.minute[ei]%60:02d}',
                         exit_date=d.date[xi], exit_et=f'{d.minute[xi]//60:02d}:{d.minute[xi]%60:02d}', shares=q,
                         entry_px=round(px, 4), exit_px=round(xp, 4), pnl_krw=round(pnl * FX), ret_pct=round((pr / cost - 1) * 100, 3),
                         exit_reason={'tp': 'take_profit', 'sl': 'stop_loss', 'unsold_marked': 'unsold_marked'}[why]))
    return pd.DataFrame(rows)
