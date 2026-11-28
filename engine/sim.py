"""시뮬레이션: reference 데이터를 'Yahoo 응답처럼' 흘려 실시간 엔진(LiveEngine)을 그대로 돌린다.

- replay-day: 과거 하루를 1분 간격 시계로 빠르게 재생하고 테스트 토픽으로 알림을 보낸다.
- simulate(): 전체 기간을 실시간 경로로 돌려 재생 결과와 같은지 확인(테스트용).
"""
from __future__ import annotations

import bisect
import tempfile
import time

from . import replay
from .live import LiveEngine, default_state
from .store import DataDir
from .timeutil import et_date, et_epoch


class SimClock:
    def __init__(self, t: float):
        self.t = float(t)

    def __call__(self) -> float:
        return self.t


class FakeYahoo:
    """now 시점까지 시작한 봉만 돌려준다(진행 중 봉 포함 → 엔진이 걸러야 함). 거래량은 정규장만, 나머지는 0.

    실제 Yahoo 처럼 5분봉에는 19:00 ET 이후 봉이 없고(drop_5m_from), 1분봉(interval='1m')에는 있다.
    1분봉은 5분봉 하나를 1분봉 5개로 나눠 만든다(다시 합치면 원래 5분봉과 같음)."""

    def __init__(self, cal, rows: list, vol: dict, clock, fail_until: float = None, drop_5m_from: int = 19 * 60):
        self.cal, self.rows, self.vol, self.clock = cal, rows, vol, clock
        self.drop_5m_from = drop_5m_from
        self.ts = [r['t'] for r in rows]
        self.fail_streak = 0
        self.last_error = None
        self.fail_until = fail_until
        self.calls = 0

    def chart(self, symbol: str, rng: str = '2d', interval: str = '5m', prepost: bool = True) -> dict:
        from .yahoo import YahooError
        self.calls += 1
        now = self.clock()
        if self.fail_until is not None and now < self.fail_until:
            self.fail_streak += 1
            self.last_error = 'HTTP 429 (시뮬레이션)'
            raise YahooError(self.last_error)
        self.fail_streak = 0
        k = 'L' if symbol == 'SOXL' else 'S'
        j = 0 if k == 'L' else 1
        if interval == '1d':
            last = {}
            for r in self.rows[:bisect.bisect_right(self.ts, now)]:
                if self.cal.is_regular(r['date'], r['minute']):
                    last[r['date']] = (et_epoch(r['date'], 9, 30), r[k]['c'])
            vals = sorted(last.values())
            return dict(timestamp=[v[0] for v in vals], indicators=dict(quote=[dict(close=[v[1] for v in vals])]))
        days = int(rng.rstrip('d'))
        lo = bisect.bisect_left(self.ts, now - days * 86400)
        hi = bisect.bisect_right(self.ts, now)
        sel = self.rows[lo:hi]
        vol = []
        for r in sel:
            if self.cal.is_regular(r['date'], r['minute']):
                v = self.vol.get(r['date'], {}).get(r['minute'])
                vol.append(None if v is None else v[j])
            else:
                vol.append(0)
        if interval == '1m':
            T, O, H, L, C, V = [], [], [], [], [], []
            for r, v in zip(sel, vol):
                b = r[k]
                parts = [(b['o'], b['h'], b['l'], b['o'], v)] + [(b['o'], b['o'], b['o'], b['o'], 0)] * 3 + \
                        [(b['o'], max(b['o'], b['c']), min(b['o'], b['c']), b['c'], 0)]
                for m, (o, h, l_, c, vv) in enumerate(parts):
                    if r['t'] + 60 * m <= now:
                        T.append(r['t'] + 60 * m); O.append(o); H.append(h); L.append(l_); C.append(c); V.append(vv)
            return dict(meta=dict(symbol=symbol), timestamp=T, indicators=dict(quote=[dict(open=O, high=H, low=L, close=C, volume=V)]))
        keep = [i for i, r in enumerate(sel) if self.drop_5m_from is None or r['minute'] < self.drop_5m_from]
        sel, vol = [sel[i] for i in keep], [vol[i] for i in keep]
        return dict(meta=dict(symbol=symbol, regularMarketTime=int(now)), timestamp=[r['t'] for r in sel],
                    indicators=dict(quote=[dict(open=[r[k]['o'] for r in sel], high=[r[k]['h'] for r in sel],
                                                low=[r[k]['l'] for r in sel], close=[r[k]['c'] for r in sel], volume=vol)]))


def _seed(cal, cfg: dict, data: DataDir, day_start: float, from_replay: bool):
    """시작 상태 만들기. from_replay=True 면 그날 전까지 재생한 모델 계좌·시장 기억으로 시작."""
    if from_replay:
        ms, st, last = replay.run(cal, cfg, plans=('final', 'base'), until_t=day_start)
        ms.vol = {d: v for d, v in ms.vol.items() if d < et_date(day_start)}
        state = default_state(day_start)
        state['plans'] = {k: s.state() for k, s in st.items()}
        state['last_bar_t'] = last.t if last else None
        data.save('trades.json', {k: s.trades for k, s in st.items()})
    else:
        ms = replay.reference_market(cal, cfg)
        ms.vol = {}
        state = default_state(day_start)
    data.save('market.json', ms.to_json())
    data.save('state.json', state)


def replay_day(cal, cfg: dict, date: str, ntfy, pace: float = 1.0, start: str = '03:25', end: str = None, log=print,
               data_dir: str = None) -> LiveEngine:
    rows, vol = replay.load_bars(cal), replay.load_volume()
    if date not in {r['date'] for r in rows}:
        raise SystemExit(f'{date} 데이터가 없어요 (2026-09-29 ~ 2026-11-27 중 거래일)')
    hh, mm = map(int, start.split(':'))
    t0 = et_epoch(date, hh, mm)
    t_end = cal.session_bounds(date)['post_end'] + 300
    if end:
        eh, em = map(int, end.split(':'))
        t_end = et_epoch(date, eh, em)
    data = DataDir(data_dir or tempfile.mkdtemp(prefix='soxl-sim-'))
    _seed(cal, cfg, data, et_epoch(date, 0, 0), from_replay=True)
    clock = SimClock(t0 + 5)
    eng = LiveEngine(cfg, cal, data, FakeYahoo(cal, rows, vol, clock), ntfy, log=log, run_id='replay-day', clock=clock)
    log(f'재생 시작: {date} {start} ET부터 1분 간격 (실제 {pace}초마다 1분)')
    while clock.t <= t_end:
        eng.tick()
        if eng.dirty:
            eng.save()
        clock.t += 60
        if pace:
            time.sleep(pace)
    eng.save()
    log(f'재생 끝. 상태 파일: {data.path}')
    return eng


def simulate(cal, cfg: dict, ntfy, tick: int = 300, log=lambda *_: None, fail_window=None, start_offset: int = 65) -> LiveEngine:
    """전체 기간을 실시간 경로로 돈다. 거래일마다 03:25 ET 부터 애프터 끝까지 tick 초 간격."""
    rows, vol = replay.load_bars(cal), replay.load_volume()
    dates = sorted({r['date'] for r in rows})
    data = DataDir(tempfile.mkdtemp(prefix='soxl-simall-'))
    _seed(cal, cfg, data, et_epoch(dates[0], 3, 25), from_replay=False)
    clock = SimClock(et_epoch(dates[0], 3, 25))
    eng = LiveEngine(cfg, cal, data, FakeYahoo(cal, rows, vol, clock, fail_until=None), ntfy, log=log, run_id='sim', clock=clock)
    for d in dates:
        clock.t = et_epoch(d, 3, 25) + start_offset
        end = cal.session_bounds(d)['post_end'] + 300
        while clock.t <= end:
            if fail_window and fail_window[0] <= clock.t < fail_window[1]:
                eng.yahoo.fail_until = fail_window[1]
            eng.tick()
            clock.t += tick
        eng.save()
    return eng

