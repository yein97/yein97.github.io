"""Independent re-implementation (no bt3/bt7 import) of the final rule: +7% breakout, half the cash, -12% stop;
at +5%: if (<=30 min since fill) or (last 5 min >= +2%) or (regular-session 5-min volume >= 2x same-slot 5-day average) -> hold for +15%,
exit on -5% from the high or at +3%; otherwise take +5%."""
import os, csv, math
from bisect import bisect_left
HERE = os.path.dirname(os.path.abspath(__file__)); OUT = os.path.join(HERE, '..', 'out'); RAW = os.path.join(HERE, '..', 'data_yahoo')
FX = 1330.0; SEED = 10_000_000; FEE = 0.001
def load(p): return [(int(r['t']), r['date'], int(r['minute']), float(r['L_open']), float(r['L_close']), float(r['S_open']), float(r['S_close'])) for r in csv.DictReader(open(p))]
def reg(d, m): return 570 <= m < (780 if d == '2026-11-27' else 960)
vol = {}
for line in open(f'{RAW}/regular_volume_5m_10k.txt').read().strip().split('\n'):
    d, s, vals = line.split('|')
    for k, v in enumerate(vals.split(',')):
        if v: vol[(d, 570 + 5 * k, s)] = float(v)
vdates = sorted({k[0] for k in vol})
def relvol(d, slot, s):
    if (d, slot, s) not in vol: return None
    i = vdates.index(d); ref = [vol[(p, slot, s)] for p in vdates[max(0, i - 5):i] if vol.get((p, slot, s), 0) > 0]
    return vol[(d, slot, s)] / (sum(ref) / len(ref)) if ref else None
def run(bars_all, refrows, dates, step):
    lastreg = {}
    for r in sorted(refrows + bars_all):
        if reg(r[1], r[2]): lastreg[r[1]] = (r[4], r[6])
    ds = sorted(lastreg); prevc = {ds[k]: lastreg[ds[k-1]] for k in range(1, len(ds))}
    closes = {b[0]: (b[4], b[6]) for b in bars_all}
    bars = sorted(b for b in bars_all if b[1] in dates); ts = [b[0] for b in bars]
    usd = SEED / FX; h = None; order = None; used = set(); n = w = 0
    for k, (t, d, m, lo, lc, so, sc) in enumerate(bars):
        o, c, s = (lo, so), (lc, sc), (0.0005 if reg(d, m) else 0.0015)
        if order and order['k'] == k:
            od, order = order, None
            if od['side'] == 'B' and t - od['want'] <= 300:
                p = o[od['j']] * (1 + s); q = math.floor(usd * 0.5 / (p * (1 + FEE)))
                if q: usd -= q * p * (1 + FEE); h = dict(j=od['j'], q=q, cost=q * p * (1 + FEE), px=p, ft=t, ext=False, hi=0.0); used.add((d, od['j']))
            elif od['side'] == 'S':
                p = o[h['j']] * (1 - s); got = h['q'] * p * (1 - FEE); usd += got; n += 1; w += got > h['cost']; h = None
        if order is None:
            want = t + 120; kk = bisect_left(ts, want)
            if h:
                j = h['j']; x = c[j] / h['px'] - 1; sell = False
                if not h['ext']:
                    if t - h['ft'] <= 3600 and x <= -0.06 + 1e-12:
                        sell = True
                    elif x >= 0.05 - 1e-12:
                        fast = t - h['ft'] <= 1800
                        b5 = closes.get(t - 300); speed = b5 is not None and c[j] / b5[j] - 1 >= 0.02 - 1e-12
                        slot = m - m % 5 if step == 5 else (m - 4) - (m - 4) % 5
                        rvv = relvol(d, slot, 'SOXL' if j == 0 else 'SOXS') if reg(d, slot) else None
                        if fast or speed or (rvv is not None and rvv >= 2.0): h['ext'] = True; h['hi'] = x
                        else: sell = True
                    elif x <= -0.12 + 1e-12: sell = True
                if h['ext'] and not sell:
                    h['hi'] = max(h['hi'], x)
                    sell = x >= 0.15 - 1e-12 or x <= 0.03 + 1e-12 or (1 + x) <= (1 + h['hi']) * 0.95 + 1e-12
                if sell and kk < len(bars): order = dict(side='S', k=kk)
            elif d in prevc:
                ok = [j for j in (0, 1) if (d, j) not in used and c[j] / prevc[d][j] - 1 >= 0.07 - 1e-12]
                if ok and kk < len(bars):
                    j = max(ok, key=lambda z: (c[z] / prevc[d][z], -z)); order = dict(side='B', j=j, k=kk, want=want)
    if h:
        t, d, m, lo, lc, so, sc = bars[-1]; s = 0.0005 if reg(d, m) else 0.0015
        v = h['q'] * (lc, sc)[h['j']] * (1 - s) * (1 - FEE); usd += v; n += 1; w += v > h['cost']
    return usd * FX - SEED, n, w
m5 = load(f'{OUT}/bars_5m_all.csv'); ref = load(f'{OUT}/ref_closes_0925_0928.csv')
D5 = sorted({b[1] for b in m5})
for nm, tape, ds, step, refr in (('5m full, final plan with early stop', m5, set(D5), 5, ref),):
    net, n, w = run(tape, refr, ds, step)
    print(f'{nm}: independent net {net:,.0f} KRW, {w}/{n} wins')
