"""PROMPT 10번의 상황별 단위 테스트."""
import copy

import pytest

from engine import replay, sim
from engine.live import LiveEngine
from engine.market import MarketStore
from engine.runner import window
from engine.store import DataDir
from engine.strategy import Bar, Strategy, params_from_config
from engine.timeutil import et_date, et_epoch, et_minute
from engine.yahoo import align, parse_chart


# ---------- 도우미 ----------
class Ctx:
    def __init__(self, ref=(100.0, 100.0), closes=None, rv=None):
        self.ref, self.closes, self.rv = ref, closes or {}, rv or {}

    def ref_close(self, date):
        return self.ref

    def close_at(self, t):
        return self.closes.get(t)

    def relvol(self, date, minute, j):
        return self.rv.get((date, minute, j))


def bar(cal, date, hh, mm, L, S, Lo=None, So=None):
    t = et_epoch(date, hh, mm)
    m = hh * 60 + mm
    return Bar(t=t, date=date, minute=m, reg=cal.is_regular(date, m), open=(Lo or L, So or S), close=(L, S))


class CaptureNtfy:
    def __init__(self):
        self.sent = []
        self.dry = False

    def send(self, m):
        self.sent.append(m)


def yahoo_res(rows):
    """rows: [(t, o, h, l, c, v)]"""
    return dict(timestamp=[r[0] for r in rows], indicators=dict(quote=[dict(
        open=[r[1] for r in rows], high=[r[2] for r in rows], low=[r[3] for r in rows], close=[r[4] for r in rows],
        volume=[r[5] for r in rows])]))


# ---------- 진행 중인 봉 제외 / 잘못된 봉 버리기 ----------
def test_in_progress_and_bad_bars_are_dropped():
    t0 = et_epoch('2026-11-19', 10, 0)
    rows = [(t0, 10, 11, 9, 10.5, 100),           # 정상
            (t0 + 300, 10, 9, 9.5, 10, 100),      # 고가 < 저가·시가 → 모순
            (t0 + 600, 10, 11, 9, None, 100),     # 종가 없음
            (t0 + 900, 10, 11, 9, 10.2, 100),     # 정상
            (t0 + 1200, 10, 11, 9, 10.3, 100)]    # 진행 중
    now = t0 + 1200 + 200
    bars, seen = parse_chart(yahoo_res(rows), now, grace=60)
    assert sorted(bars) == [t0, t0 + 900]
    assert t0 + 1200 in seen          # 진행 중 봉은 '있다'는 것만 안다
    # 끝난 지 grace(60초)가 안 지난 봉도 아직 쓰지 않는다
    bars2, _ = parse_chart(yahoo_res(rows), t0 + 1200 + 300 + 30, grace=60)
    assert t0 + 1200 not in bars2


def test_align_skips_gap_and_waits_for_missing_symbol(cal):
    t0 = et_epoch('2026-11-19', 10, 0)
    b = lambda c: dict(o=c, h=c, l=c, c=c, v=1)
    L = {t0: b(1), t0 + 300: b(2), t0 + 600: b(3)}
    S = {t0: b(1), t0 + 600: b(3)}                  # SOXS 10:05 봉 없음, 10:10 봉은 있음 → 10:05 는 공백
    out = align(cal, L, S, set(L), set(S), 0, t0 + 1000)
    assert [x.t for x in out] == [t0, t0 + 600]
    # SOXS 가 아직 10:05 봉을 안 줬고 그 뒤도 모름 → 기다린다(10:05 이후 처리 안 함)
    out = align(cal, L, {t0: b(1)}, set(L), {t0}, 0, t0 + 1000)
    assert [x.t for x in out] == [t0]


# ---------- 두 종목 동시 신호 ----------
def test_simultaneous_signal_picks_larger_rise(cal, cfg):
    s = Strategy(params_from_config(cfg, 'final'))
    ev = s.step(bar(cal, '2026-11-19', 4, 0, 107.5, 109.0), Ctx())
    sig = [e for e in ev if e['type'] == 'buy_signal'][0]
    assert sig['j'] == 1 and sig['both']
    s2 = Strategy(params_from_config(cfg, 'final'))
    ev = s2.step(bar(cal, '2026-11-19', 4, 0, 108.0, 108.0), Ctx())   # 같으면 SOXL
    assert [e for e in ev if e['type'] == 'buy_signal'][0]['j'] == 0


# ---------- 데이터 공백으로 매수 취소 / 매도는 취소 안 함 ----------
def test_buy_cancelled_when_next_bar_late(cal, cfg):
    s = Strategy(params_from_config(cfg, 'final'))
    s.step(bar(cal, '2026-11-19', 4, 0, 108, 100), Ctx())
    ev = s.step(bar(cal, '2026-11-19', 4, 10, 108, 100), Ctx())       # 다음 봉이 5분 늦게 옴
    assert ev[0]['type'] == 'buy_cancel' and ev[0]['late'] == 300
    assert s.pos is None
    assert ('2026-11-19', 0) not in s.used                              # 취소는 그날 진입으로 치지 않음


def test_sell_not_cancelled_when_next_bar_late(cal, cfg):
    s = Strategy(params_from_config(cfg, 'base'))
    s.step(bar(cal, '2026-11-19', 4, 0, 108, 100), Ctx())
    s.step(bar(cal, '2026-11-19', 4, 5, 108, 100), Ctx())               # 매수 체결 @ 108*(1+slip)
    assert s.pos is not None
    ev = s.step(bar(cal, '2026-11-19', 5, 0, 114, 100), Ctx())          # +5% 넘음 → 매도 신호
    assert [e['kind'] for e in ev if e['type'] == 'sell_signal'] == ['tp']
    ev = s.step(bar(cal, '2026-11-19', 5, 40, 113, 100, Lo=112.5), Ctx())  # 35분 뒤 봉이어도 체결
    fill = [e for e in ev if e['type'] == 'sell_fill'][0]
    assert fill['trade']['exit_px'] == pytest.approx(112.5 * (1 - 0.0015))
    assert s.pos is None


# ---------- 같은 날 재진입 금지 ----------
def test_no_reentry_same_day(cal, cfg):
    s = Strategy(params_from_config(cfg, 'base'))
    d = '2026-11-19'
    s.step(bar(cal, d, 4, 0, 108, 100), Ctx())
    s.step(bar(cal, d, 4, 5, 108, 100), Ctx())
    s.step(bar(cal, d, 5, 0, 114, 100), Ctx())                          # 매도 신호
    s.step(bar(cal, d, 5, 5, 114, 100), Ctx())                          # 매도 체결
    assert s.pos is None and len(s.trades) == 1
    ev = s.step(bar(cal, d, 5, 10, 115, 100), Ctx())                    # SOXL 다시 +15% → 그날은 안 삼
    assert not [e for e in ev if e['type'] == 'buy_signal']
    ev = s.step(bar(cal, d, 5, 15, 115, 108), Ctx())                    # SOXS 는 살 수 있음
    assert [e['j'] for e in ev if e['type'] == 'buy_signal'] == [1]
    s2 = Strategy(params_from_config(cfg, 'base'), copy.deepcopy(s.state()))
    s2.pend = None
    ev = s2.step(bar(cal, '2026-11-20', 4, 0, 108, 100), Ctx())          # 다음 거래일엔 SOXL 다시 가능
    assert [e['j'] for e in ev if e['type'] == 'buy_signal'] == [0]


# ---------- 탄력 신호 / 연장 모드 ----------
def test_momentum_extension_and_exits(cal, cfg):
    s = Strategy(params_from_config(cfg, 'final'))
    d = '2026-11-19'
    s.step(bar(cal, d, 4, 0, 108, 100), Ctx())
    s.step(bar(cal, d, 4, 5, 100, 100, Lo=100), Ctx())                  # 체결가 100*(1.0015)
    px = s.pos['px']
    ev = s.step(bar(cal, d, 4, 15, px * 1.06, 100), Ctx())              # 체결 10분 뒤 +6% → (a) 30분 안 → 연장
    assert [e['why'] for e in ev if e['type'] == 'extend'] == [['fast']]
    assert s.pos['mode'] == 'ext' and s.pend is None
    ev = s.step(bar(cal, d, 4, 20, px * 1.10, 100), Ctx())              # 최고 +10%
    assert not ev
    ev = s.step(bar(cal, d, 4, 25, px * 1.10 * 0.95, 100), Ctx())       # 최고 대비 −5% → 추적 매도
    assert [e['kind'] for e in ev if e['type'] == 'sell_signal'] == ['trail']


def test_early_stop_only_within_60_minutes(cal, cfg):
    s = Strategy(params_from_config(cfg, 'final'))
    d = '2026-11-19'
    s.step(bar(cal, d, 4, 0, 108, 100), Ctx())
    s.step(bar(cal, d, 4, 5, 100, 100, Lo=100), Ctx())
    px = s.pos['px']
    ev = s.step(bar(cal, d, 5, 0, px * 0.93, 100), Ctx())               # 55분 뒤 −7% → 조기 손절
    assert [e['kind'] for e in ev if e['type'] == 'sell_signal'] == ['early']
    s = Strategy(params_from_config(cfg, 'final'))
    s.step(bar(cal, d, 4, 0, 108, 100), Ctx())
    s.step(bar(cal, d, 4, 5, 100, 100, Lo=100), Ctx())
    ev = s.step(bar(cal, d, 5, 10, px * 0.93, 100), Ctx())              # 65분 뒤 −7% → 조기 손절 아님 (−12% 손절만)
    assert not [e for e in ev if e['type'] == 'sell_signal']


# ---------- 프리장 거래량 0 / 거래량 기준 ----------
def test_volume_condition_regular_only_and_zero_excluded(cal):
    ms = MarketStore(cal)
    for k, d in enumerate(['2026-11-12', '2026-11-13', '2026-11-16', '2026-11-17', '2026-11-18']):
        ms.ingest_volume(d, 600, 0, 0.0 if k == 0 else 100.0)           # 0 은 평균에서 뺌
    ms.ingest_volume('2026-11-19', 600, 0, 250.0)
    assert ms.relvol('2026-11-19', 600, 0) == pytest.approx(2.5)
    assert ms.relvol('2026-11-19', 300, 0) is None                       # 프리장: 저장 안 함 → 조건 안 씀


def test_live_engine_ignores_premarket_volume(cal, cfg, tmp_path):
    eng = make_live(cal, cfg, tmp_path, '2026-11-19', 3, 30)
    eng.tick()
    vol = eng.market.vol.get('2026-11-18', {})
    assert vol and min(vol) >= 570 and max(vol) < 960                    # 정규장 슬롯만


# ---------- 주말·휴장일을 넘기는 보유, 기준가 ----------
def test_reference_price_across_weekend_and_holiday(cal, cfg):
    ms = replay.reference_market(cal, cfg)
    for r in replay.load_bars(cal):
        ms.ingest_bar(replay.to_bar(cal, r))
    assert cal.previous_session('2026-11-27') == '2026-11-25'            # 추수감사절 휴장
    assert ms.ref_close('2026-11-27') == tuple(ms.ref['2026-11-25'][1:])
    assert ms.ref_close('2026-11-23') == tuple(ms.ref['2026-11-20'][1:])  # 주말
    assert ms.ref_close('2026-09-29') == (142.2899932861328, 34.43000030517578)


def test_position_held_over_weekend(results_final_trades):
    spans = [x for x in results_final_trades if et_date(x['exit_t']) > et_date(x['fill_t'])]
    weekend = [x for x in spans if et_date(x['fill_t']) == '2026-11-06' and et_date(x['exit_t']) == '2026-11-09']
    assert weekend and weekend[0]['reason'] == 'tp2'


def test_holding_through_thanksgiving(cal, cfg):
    s = Strategy(params_from_config(cfg, 'base'))
    s.step(bar(cal, '2026-11-25', 19, 0, 108, 100), Ctx())
    s.step(bar(cal, '2026-11-25', 19, 5, 101, 100, Lo=100), Ctx())      # 매수 체결
    s.step(bar(cal, '2026-11-25', 19, 55, 101, 100), Ctx())
    assert s.pos is not None
    ev = s.step(bar(cal, '2026-11-27', 4, 0, 106, 100), Ctx())          # 휴장일 다음 날 +5% → 매도 신호
    assert [e['kind'] for e in ev if e['type'] == 'sell_signal'] == ['tp']


# ---------- 조기폐장일 ----------
def test_early_close_day(cal, cfg):
    assert cal.is_early_close('2026-11-27') and cal.reg_close_min('2026-11-27') == 780
    assert cal.is_regular('2026-11-27', 775) and not cal.is_regular('2026-11-27', 780)
    assert cal.session_bounds('2026-11-27')['post_end'] == et_epoch('2026-11-27', 17, 0)
    assert window(cal, cfg, et_epoch('2026-11-27', 17, 4))[0] == 'in'
    assert window(cal, cfg, et_epoch('2026-11-27', 17, 6)) == ('wait', et_epoch('2026-11-30', 3, 25))
    ms = replay.reference_market(cal, cfg)
    for r in replay.load_bars(cal):
        ms.ingest_bar(replay.to_bar(cal, r))
    assert et_minute(ms.ref['2026-11-27'][0]) == 12 * 60 + 45            # 12:50·12:55 봉은 빈 값 → 마지막 정규장 봉 12:45


# ---------- 서머타임 전환 ----------
def test_daylight_saving_transitions(cal, cfg):
    assert et_epoch('2026-11-02', 4) - et_epoch('2026-10-30', 4) == 3 * 86400 + 3600   # 11/1 서머타임 끝
    assert et_minute(et_epoch('2026-11-02', 4)) == 240 and et_minute(et_epoch('2026-10-30', 4)) == 240
    assert et_epoch('2027-03-15', 4) - et_epoch('2027-03-12', 4) == 3 * 86400 - 3600  # 2027-03-14 서머타임 시작
    assert window(cal, cfg, et_epoch('2026-11-02', 3, 30))[0] == 'in'
    rows = replay.load_bars(cal)   # 모든 봉의 epoch → ET 날짜·분 변환이 CSV 와 같은지 (안 맞으면 예외)
    assert {r['date'] for r in rows} >= {'2026-10-30', '2026-11-02'}


# ---------- 실시간 경로: 밀린 봉 처리, 알림 중복 방지 ----------
def make_live(cal, cfg, tmp_path, date, hh, mm, ntfy=None):
    rows, vol = replay.load_bars(cal), replay.load_volume()
    data = DataDir(str(tmp_path))
    sim._seed(cal, cfg, data, et_epoch(date, 0, 0), from_replay=True)
    clock = sim.SimClock(et_epoch(date, hh, mm) + 5)
    return LiveEngine(cfg, cal, data, sim.FakeYahoo(cal, rows, vol, clock), ntfy or CaptureNtfy(), log=lambda *a: None, clock=clock)


@pytest.fixture(scope='module')
def results_final_trades(cal, cfg):
    return replay.full_results(cal, cfg)['_strategies']['final'].trades


def test_backlog_processed_in_order_after_delay(cal, cfg, tmp_path, results_final_trades):
    ntfy = CaptureNtfy()
    eng = make_live(cal, cfg, tmp_path, '2026-11-19', 12, 30, ntfy)     # 엔진이 12:30 ET 에야 켜짐
    eng.tick()
    assert eng.st['last_bar_t'] == et_epoch('2026-11-19', 12, 20)       # 12:25 봉은 아직 grace 안 지남
    day = [x for x in eng.plans['final'].trades if et_date(x['exit_t']) == '2026-11-19']
    exp = [x for x in results_final_trades if et_date(x['exit_t']) == '2026-11-19' and x['exit_t'] <= eng.st['last_bar_t']]
    assert [(x['etf'], x['reason'], round(x['pnl_krw'])) for x in day] == [(x['etf'], x['reason'], round(x['pnl_krw'])) for x in exp]
    kinds = [m['kind'] for m in ntfy.sent]
    assert 'health' in kinds and any('처리 지연' in m['title'] for m in ntfy.sent)
    assert kinds.count('sell') == 2 and kinds.count('buy') == 2


def test_no_duplicate_alerts_even_after_restart(cal, cfg, tmp_path):
    ntfy = CaptureNtfy()
    eng = make_live(cal, cfg, tmp_path, '2026-11-19', 11, 0, ntfy)
    eng.tick()
    n = len(ntfy.sent)
    assert n > 0
    eng.tick()                       # 같은 시각에 다시 → 새 알림 없음
    assert len(ntfy.sent) == n
    eng.save()
    eng2 = LiveEngine(cfg, cal, eng.data, eng.yahoo, ntfy, log=lambda *a: None, clock=eng.clock)
    eng2.st['last_bar_t'] -= 3600    # 일부러 봉을 다시 처리하게 해도 같은 신호는 다시 안 보냄
    eng2.queue(dict(ntfy.sent[0]))
    eng2.flush(eng.clock())
    assert len(ntfy.sent) == n


def test_yahoo_failures_alert_then_recover(cal, cfg, tmp_path):
    ntfy = CaptureNtfy()
    eng = make_live(cal, cfg, tmp_path, '2026-11-19', 10, 0, ntfy)
    eng.yahoo.fail_until = eng.clock() + 240
    for _ in range(5):
        eng.tick()
        eng.clock.t += 60
    titles = [m['title'] for m in ntfy.sent]
    assert any('Yahoo 요청 실패' in x for x in titles) and any('Yahoo 요청 복구' in x for x in titles)


def test_stale_data_alert(cal, cfg, tmp_path):
    ntfy = CaptureNtfy()
    eng = make_live(cal, cfg, tmp_path, '2026-11-19', 10, 0, ntfy)
    eng.tick()
    eng.yahoo.rows = [r for r in eng.yahoo.rows if r['t'] < et_epoch('2026-11-19', 10, 0)]   # 10:00 이후 데이터가 안 옴
    eng.yahoo.ts = [r['t'] for r in eng.yahoo.rows]
    for _ in range(15):
        eng.clock.t += 60
        eng.tick()
    assert any('데이터 갱신 멈춤' in m['title'] for m in ntfy.sent)


def test_known_yahoo_gap_0915_0925_is_not_stale(cal, cfg, tmp_path):
    ntfy = CaptureNtfy()
    eng = make_live(cal, cfg, tmp_path, '2026-11-19', 9, 0, ntfy)
    for _ in range(40):
        eng.tick()
        eng.clock.t += 60
    assert not any('데이터 갱신 멈춤' in m['title'] for m in ntfy.sent)


# ---------- 실제 체결 입력, 일시정지 ----------
def test_manual_commands(cal, cfg, tmp_path):
    ntfy = CaptureNtfy()
    eng = make_live(cal, cfg, tmp_path, '2026-11-19', 3, 40, ntfy)
    eng.data.add_command(dict(action='보유 초기화'))
    eng.tick()
    assert eng.plans['final'].pos is None
    eng.data.add_command(dict(action='매수 체결', symbol='SOXS', price='60.00', qty='50'))
    eng.tick()
    p = eng.plans['final'].pos
    assert p['j'] == 1 and p['q'] == 50 and p['px'] == 60.0 and p['src'] == 'actual'
    eng.data.add_command(dict(action='일시정지'))
    eng.tick()
    assert eng.st['paused']
    n = len(ntfy.sent)
    eng.queue(dict(key='x1', title='[매수] test', body='', priority=4, created=eng.clock(), kind='buy'))
    eng.flush(eng.clock())
    assert len(ntfy.sent) == n and eng.st['alerts'][-1]['status'] == 'paused'   # 기록만
    eng.data.add_command(dict(action='재개'))
    eng.data.add_command(dict(action='매도 완료', price='61.5'))
    eng.tick()
    assert not eng.st['paused'] and eng.plans['final'].pos is None
    assert eng.plans['final'].trades[-1]['reason'] == 'manual'
    assert eng.data.inbox() == []
    assert all(m['title'].startswith('[반영]') for m in ntfy.sent if m['kind'] == 'control')


def test_daily_notice_contents(cal, cfg, tmp_path):
    ntfy = CaptureNtfy()
    eng = make_live(cal, cfg, tmp_path, '2026-11-27', 3, 31, ntfy)
    eng.tick()
    m = [x for x in ntfy.sent if x['kind'] == 'daily'][0]
    ref = eng.market.ref_close('2026-11-27')
    assert f'{ref[0] * 1.07:,.2f}' in m['body'] and '조기폐장일' in m['body'] and 'KST' in m['body']


def test_buy_message_format(cal, cfg):
    from engine import notify as N
    p = params_from_config(cfg, 'final')
    t = et_epoch('2026-11-20', 4, 0)
    m = N.event_message(dict(type='buy_signal', j=1, t=t, close=53.28, ref=49.0, chg=53.28 / 49 - 1, both=False, other_chg=0,
                             est_q=70, budget=3759), p, t + 370, 'https://x/')
    assert m['title'] == '[매수] SOXS 70주 · $53.28 부근' and m['priority'] == 4
    for s in ('SOXS 70주를 $53.28 부근에 사세요', '기준가 $49.00 대비 +8.7%', '익절 +5% $55.94', '손절 −12% $46.89',
              '조기손절 −6% $50.08', '19:05 KST', '지연 1분 10초', '04:00~04:05 ET'):
        assert s in m['body'], s


# ---------- 19:00~19:55 ET: Yahoo 5분봉에 없는 칸을 1분봉으로 만든 5분봉으로 채움 ----------
def test_aggregate_1m_builds_5m_bar():
    from engine.yahoo import aggregate_1m
    t0 = et_epoch('2026-11-19', 19, 0)
    rows = [(t0, 10.0, 10.5, 9.9, 10.2, 100), (t0 + 60, 10.2, 10.8, 10.1, 10.6, 50), (t0 + 240, 10.6, 10.7, 10.0, 10.1, 30),
            (t0 + 300, 10.1, 10.2, 10.0, 10.05, 10)]          # 19:05 칸은 아직 진행 중
    bars, seen = aggregate_1m(yahoo_res(rows), t0 + 300 + 70, grace=60)
    assert list(bars) == [t0] and t0 + 300 in seen
    b = bars[t0]
    assert (b['o'], b['h'], b['l'], b['c'], b['v']) == (10.0, 10.8, 9.9, 10.1, 180.0)


def test_evening_signal_1900_2000_is_caught(cal, cfg, tmp_path):
    """백테스트의 11/19 SOXS 매도(신호 봉 19:45 ET)를 실시간 경로에서도 잡는다. 저녁에 '데이터 멈춤' 알림도 없어야 한다."""
    ntfy = CaptureNtfy()
    eng = make_live(cal, cfg, tmp_path, '2026-11-19', 18, 50, ntfy)
    for _ in range(80):
        eng.tick()
        eng.clock.t += 60
    sells = [m['key'] for m in ntfy.sent if m['kind'] == 'sell']
    assert f"final:sell:SOXS:{et_epoch('2026-11-19', 19, 45)}" in sells
    assert eng.st['last_bar_t'] == et_epoch('2026-11-19', 19, 55)
    assert not any('데이터 갱신 멈춤' in m['title'] for m in ntfy.sent)
