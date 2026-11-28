"""과거 데이터 재생: research/reference 데이터로 최종안·비교안을 돌려 expected/ 와 비교한다.

    python -m engine replay            # 세 안의 요약 출력
"""
from __future__ import annotations

import csv
import os

from .market import MarketStore
from .strategy import Bar, Strategy, params_from_config
from .timeutil import et_date, et_epoch, et_minute

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REF = os.path.join(ROOT, 'research', 'reference')
EXPECTED = os.path.join(ROOT, 'research', 'expected')


def load_bars(cal, path: str = None, trust_columns: bool = False) -> list:
    """bars_5m_all.csv → Bar 목록. 날짜·분은 epoch 에서 다시 계산해 CSV 값과 맞는지 확인한다(서머타임 검사).

    trust_columns: ref_closes_0925_0928.csv 는 t 열이 date/minute 열과 맞지 않는다(약 2일 차이).
    기준 엔진(bt3)도 그 파일의 t 는 정렬에만 쓰고 날짜는 date 열을 쓰므로, 그 파일은 date/minute 로 t 를 다시 만든다.
    """
    path = path or os.path.join(REF, 'out', 'bars_5m_all.csv')
    out = []
    for r in csv.DictReader(open(path)):
        if trust_columns:
            m0 = int(r['minute'])
            t = et_epoch(r['date'], m0 // 60, m0 % 60)
        else:
            t = int(r['t'])
        d, m = et_date(t), et_minute(t)
        if d != r['date'] or m != int(r['minute']):
            raise ValueError(f'시간 변환 불일치 {t}: {d} {m} vs {r["date"]} {r["minute"]}')
        out.append(dict(t=t, date=d, minute=m,
                        L=dict(o=float(r['L_open']), h=float(r.get('L_high') or r['L_open']), l=float(r.get('L_low') or r['L_open']), c=float(r['L_close'])),
                        S=dict(o=float(r['S_open']), h=float(r.get('S_high') or r['S_open']), l=float(r.get('S_low') or r['S_open']), c=float(r['S_close']))))
    out.sort(key=lambda x: x['t'])
    return out


def to_bar(cal, r: dict) -> Bar:
    return Bar(t=r['t'], date=r['date'], minute=r['minute'], reg=cal.is_regular(r['date'], r['minute']),
               open=(r['L']['o'], r['S']['o']), close=(r['L']['c'], r['S']['c']))


def load_volume(path: str = None) -> dict:
    """regular_volume_5m_10k.txt (1만 주 단위) → {date: {minute: [vL, vS]}}"""
    path = path or os.path.join(REF, 'data_yahoo', 'regular_volume_5m_10k.txt')
    vol = {}
    for line in open(path).read().strip().split('\n'):
        d, s, vals = line.split('|')
        j = 0 if s == 'SOXL' else 1
        for k, v in enumerate(vals.split(',')):
            if v != '':
                vol.setdefault(d, {}).setdefault(570 + 5 * k, [None, None])[j] = float(v)
    return vol


def reference_market(cal, cfg: dict) -> MarketStore:
    ms = MarketStore(cal, ref_mode='last_regular_5m_close', keep_sessions=10_000,
                     volume_days=cfg['rules']['momentum']['volume_days'])
    for r in load_bars(cal, os.path.join(REF, 'out', 'ref_closes_0925_0928.csv'), trust_columns=True):
        ms.ingest_bar(to_bar(cal, r))
    ms.vol = load_volume()
    return ms


def run(cal, cfg: dict, plans=('final', 'momentum', 'base'), until_t: int = None, bars=None):
    """reference 데이터를 처음부터 끝까지(또는 until_t 직전까지) 재생. → (market, {plan: Strategy}, 마지막 봉)"""
    bars = bars if bars is not None else load_bars(cal)
    ms = reference_market(cal, cfg)
    st = {p: Strategy(params_from_config(cfg, p)) for p in plans}
    last = None
    for r in bars:
        if until_t is not None and r['t'] >= until_t:
            break
        b = to_bar(cal, r)
        ms.ingest_bar(b)
        for s in st.values():
            s.step(b, ms)
        last = b
    return ms, st, last


def full_results(cal, cfg: dict) -> dict:
    _, st, last = run(cal, cfg)
    for s in st.values():
        s.mark_open(last)
    return {k: s.summary() for k, s in st.items()} | {'_strategies': st}


def trade_rows(s: Strategy) -> list:
    """expected_trades_final.csv 와 같은 모양."""
    from .timeutil import et_dt
    f = lambda t: et_dt(t).strftime('%Y-%m-%d %H:%M')
    return [dict(etf=x['etf'], signal_bar=f(x['sig_t']), fill=f(x['fill_t']), exit_fill=f(x['exit_t']),
                 entry_px=round(x['entry_px'], 4), exit_px=round(x['exit_px'], 4), shares=x['shares'],
                 pnl_krw=round(x['pnl_krw']), reason=x['reason']) for x in s.trades]


def main(argv=None) -> int:
    from .calendar import Calendar
    from .config import load_config
    cfg, cal = load_config(), Calendar()
    res = full_results(cal, cfg)
    names = dict(final='최종안 (탄력 + 조기 손절)', momentum='탄력안 (조기 손절 없음)', base='기본안 (항상 +5% 익절)')
    for k in ('final', 'momentum', 'base'):
        r = res[k]
        e = r['exits']
        print(f"{names[k]}: {r['net_krw']:+,.0f}원, {r['trades']}건 중 {r['wins']}승, 최대 낙폭 {r['mdd']:.2%}, "
              f"청산 +5% {e['n_tp']} · +15% {e['n_tp2']} · 바닥선 {e['n_floor']} · 추적 {e['n_trail']} · 손절 {e['n_sl']} · 조기 손절 {e['n_early']}")
    return 0
