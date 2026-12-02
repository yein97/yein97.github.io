"""알림 버튼([그대로 했어요]/[건너뛰기])과 웹앱 직접 입력."""
import json

import pytest

from engine import notify as N
from engine.live import LiveEngine
from engine.strategy import Strategy, params_from_config
from engine.timeutil import et_epoch
from tests.test_engine import CaptureNtfy, Ctx, bar, make_live

D = '2026-11-19'


def opened(cal, cfg, plan='base'):
    """04:00 매수 신호 → 04:05 체결까지 만든 계좌"""
    s = Strategy(params_from_config(cfg, plan))
    s.step(bar(cal, D, 4, 0, 108, 100), Ctx())
    s.step(bar(cal, D, 4, 5, 100, 100, Lo=100), Ctx())
    return s


# ---------- 매수 알림 ----------
def test_buy_skip_before_fill_keeps_flat_and_no_repeat_today(cal, cfg):
    s = Strategy(params_from_config(cfg, 'final'))
    s.step(bar(cal, D, 4, 0, 108, 100), Ctx())
    t0 = et_epoch(D, 4, 0)
    msg, changed = s.respond('buy', 0, t0, 'skip', D)
    assert changed and '건너뜀' in msg
    ev = s.step(bar(cal, D, 4, 5, 109, 100), Ctx())
    assert s.pos is None and not [e for e in ev if e['type'] in ('buy_fill', 'buy_signal')]   # 오늘 SOXL 은 다시 안 알림
    ev = s.step(bar(cal, D, 4, 10, 109, 108), Ctx())
    assert [e['j'] for e in ev if e['type'] == 'buy_signal'] == [1]                          # SOXS 는 가능


def test_buy_done_then_skip_after_fill_restores_cash(cal, cfg):
    s = Strategy(params_from_config(cfg, 'final'))
    cash0 = s.cash
    s.step(bar(cal, D, 4, 0, 108, 100), Ctx())
    t0 = et_epoch(D, 4, 0)
    assert s.respond('buy', 0, t0, 'done', D)[1]
    s.step(bar(cal, D, 4, 5, 100, 100, Lo=100), Ctx())
    assert s.pos and s.pos['sig'] == t0
    msg, changed = s.respond('buy', 0, t0, 'skip', D)       # 마음이 바뀜: 사실 안 샀어요
    assert changed and s.pos is None and s.cash == pytest.approx(cash0)


def test_buy_skip_after_round_trip_removes_trade(cal, cfg):
    s = opened(cal, cfg)
    cash0 = s.p.seed_usd
    s.step(bar(cal, D, 5, 0, 106, 100), Ctx())               # +5% → 매도 신호
    s.step(bar(cal, D, 5, 5, 106, 100), Ctx())               # 매도 체결
    assert len(s.trades) == 1
    assert s.respond('buy', 0, et_epoch(D, 4, 0), 'skip', D)[1]
    assert s.trades == [] and s.cash == pytest.approx(cash0)


# ---------- 매도 알림 ----------
def test_sell_skip_keeps_position_and_realerts_after_30_minutes(cal, cfg):
    s = opened(cal, cfg)
    t = et_epoch(D, 5, 0)
    ev = s.step(bar(cal, D, 5, 0, 106, 100), Ctx())
    assert [e['kind'] for e in ev if e['type'] == 'sell_signal'] == ['tp']
    msg, changed = s.respond('sell', 0, t, 'skip', D, snooze_sec=1800)
    assert changed and '30분' in msg and s.pos is not None and s.pend is None
    for mm in (5, 10, 15, 20, 25):                            # 30분 동안은 같은 조건이어도 조용히
        ev = s.step(bar(cal, D, 5, mm, 106, 100), Ctx())
        assert not [e for e in ev if e['type'] == 'sell_signal'] and s.pos is not None
    ev = s.step(bar(cal, D, 5, 30, 106, 100), Ctx())          # 30분 뒤에도 맞으면 다시 알림
    sig = [e for e in ev if e['type'] == 'sell_signal']
    assert sig and sig[0]['kind'] == 'tp' and sig[0]['again']


def test_sell_skip_does_not_silence_other_reasons(cal, cfg):
    s = opened(cal, cfg)
    s.step(bar(cal, D, 5, 0, 106, 100), Ctx())
    s.respond('sell', 0, et_epoch(D, 5, 0), 'skip', D)
    ev = s.step(bar(cal, D, 5, 5, 87, 100), Ctx())            # 30분 안에 −13% → 손절은 바로 알림
    assert [e['kind'] for e in ev if e['type'] == 'sell_signal'] == ['sl']


def test_sell_skip_after_fill_restores_position(cal, cfg):
    s = opened(cal, cfg)
    pos0 = dict(s.pos)
    cash_before_sell = s.cash
    s.step(bar(cal, D, 5, 0, 106, 100), Ctx())
    s.step(bar(cal, D, 5, 5, 106, 100), Ctx())                # 모델 매도 체결
    assert s.pos is None and len(s.trades) == 1
    assert s.respond('sell', 0, et_epoch(D, 5, 0), 'skip', D)[1]
    assert s.trades == [] and s.cash == pytest.approx(cash_before_sell)
    assert (s.pos['q'], s.pos['px'], s.pos['ft']) == (pos0['q'], pos0['px'], pos0['ft'])


# ---------- 알림 모양 ----------
def test_buy_and_sell_messages_are_explicit(cfg):
    p = params_from_config(cfg, 'final')
    t = et_epoch('2026-11-20', 4, 0)
    m = N.event_message(dict(type='buy_signal', j=1, t=t, close=53.28, ref=49.0, chg=53.28 / 49 - 1, both=False, other_chg=0,
                             est_q=70, budget=3759), p, t + 370, 'https://x/')
    assert m['title'] == '[매수] SOXS 70주 · $53.28 부근'
    assert 'SOXS 70주를 $53.28 부근에 사세요' in m['body'] and '[그대로 샀어요]' in m['body']
    m = N.event_message(dict(type='sell_signal', j=1, t=t, kind='tp', close=55.98, r=0.05, px=53.3, q=70, est_pnl=180, cost=3735,
                             again=True), p, t + 370, 'https://x/')
    assert m['title'] == '[매도·다시] SOXS 70주 · $55.98 부근' and '70주 전부를 $55.98 부근에 파세요' in m['body']


def test_buttons_are_added_only_when_sending(cfg):
    p = params_from_config(cfg, 'final')
    t = et_epoch('2026-11-20', 4, 0)
    m = N.event_message(dict(type='buy_signal', j=0, t=t, close=40.0, ref=37.0, chg=0.08, both=False, other_chg=0, est_q=93,
                             budget=3759), p, t + 370, 'https://yein97.github.io/')
    assert 'actions' not in m and '#' not in m['click']       # 저장되는 알림에는 토픽이 없다
    d = N.decorate(m, 'https://ntfy.sh', 'soxl-secret')
    assert d['click'] == 'https://yein97.github.io/#t=soxl-secret'
    done, skip, view = d['actions']
    assert done['url'] == skip['url'] == 'https://ntfy.sh/soxl-secret-cmd' and done['method'] == 'POST'
    assert json.loads(done['body']) == dict(v=1, a='done', k=f'buy:SOXL:{t}')
    assert json.loads(skip['body'])['a'] == 'skip' and done['label'] == '그대로 샀어요'
    assert view['action'] == 'view' and view['url'].endswith(f'&in=buy%3ASOXL%3A{t}')


def test_ntfy_send_includes_buttons():
    sent = []

    class Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b'{}'

    def opener(req, timeout=None):
        sent.append(json.loads(req.data))
        return Resp()

    n = N.Ntfy('https://ntfy.sh', 'soxl-secret', opener=opener)
    n.send(dict(key='k', title='[매도] SOXL 10주', body='b', priority=4, tags=[], click='https://a/', created=0, kind='sell',
                resp=dict(typ='sell', j=0, sig=123, q=10, px=1.0)))
    assert sent[0]['topic'] == 'soxl-secret' and len(sent[0]['actions']) == 3 and sent[0]['click'].endswith('#t=soxl-secret')


# ---------- 실시간 경로: 명령 토픽 ----------
class FakeCmds:
    def __init__(self):
        self.msgs, self.n = [], 0

    def post(self, obj):
        self.n += 1
        self.msgs.append(dict(id=f'm{self.n}', time=0, message=json.dumps(obj)))

    def fetch(self, since):
        ids = [m['id'] for m in self.msgs]
        return self.msgs[ids.index(since) + 1:] if since in ids else list(self.msgs)


def test_live_sell_skip_via_button(cal, cfg, tmp_path):
    ntfy, cmds = CaptureNtfy(), FakeCmds()
    eng = make_live(cal, cfg, tmp_path, D, 9, 40, ntfy)
    eng.cmds = cmds
    for _ in range(7):                                        # 09:46 에 SOXL 매도 알림(신호 봉 09:40)
        eng.tick()
        eng.clock.t += 60
    key = f"sell:SOXL:{et_epoch(D, 9, 40)}"
    assert eng.st['awaiting']['key'] == key
    cmds.post(dict(v=1, a='skip', k=key))
    eng.tick()
    assert eng.plans['final'].pos is not None and eng.plans['final'].pend is None and eng.st['awaiting'] is None
    assert any(m['kind'] == 'control' and '매도 건너뜀' in m['title'] for m in ntfy.sent)
    n = len(ntfy.sent)
    cmds.post(dict(v=1, a='skip', k=key))                     # 같은 버튼을 또 눌러도 한 번만
    eng.tick()
    assert len(ntfy.sent) == n
    for _ in range(6):                                        # 09:45 봉: 모델이 팔지 않음
        eng.clock.t += 60
        eng.tick()
    assert eng.plans['final'].pos is not None
    eng.save()
    raw = open(tmp_path / 'state.json').read()
    assert 'actions' not in raw and '#t=' not in raw          # 공개 상태 파일에 버튼·토픽 없음


def test_live_app_input_buy_with_different_price(cal, cfg, tmp_path):
    ntfy, cmds = CaptureNtfy(), FakeCmds()
    eng = make_live(cal, cfg, tmp_path, D, 12, 10, ntfy)
    eng.cmds = cmds
    eng.plans['final'].reset_position()
    for _ in range(12):                                       # 12:21 에 SOXS 매수 알림(신호 봉 12:15)
        eng.tick()
        eng.clock.t += 60
    key = f"buy:SOXS:{et_epoch(D, 12, 15)}"
    assert eng.st['awaiting']['key'] == key
    cmds.post(dict(v=1, a='buy', k=key, sym='SOXS', px='63.10', q='50'))
    eng.tick()
    pos = eng.plans['final'].pos
    assert (pos['j'], pos['q'], pos['px'], pos['src'], pos['sig']) == (1, 50, 63.10, 'actual', et_epoch(D, 12, 15))
    assert pos['ft'] == et_epoch(D, 12, 20)                   # 그 신호의 다음 봉 체결로 봄
    assert eng.st['awaiting'] is None


def test_precheck_and_cmdwatch(monkeypatch):
    import sys
    from datetime import datetime
    from zoneinfo import ZoneInfo
    sys.path.insert(0, 'engine')
    import precheck
    sat = datetime(2026, 11, 28, 12, tzinfo=ZoneInfo('UTC'))
    assert not precheck.should_run('schedule', sat)
    assert precheck.should_run('workflow_dispatch', sat)
    calls = {}

    def fake_get(url, token='', accept=''):
        if 'ntfy' in url:
            return '\n'.join(json.dumps(dict(event='message', id=i, message='{}')) for i in calls['ids'])
        if 'contents/state.json' in url:
            return json.dumps(dict(cmd_seen=calls['seen']))
        return json.dumps(dict(workflow_runs=[dict(status=calls['engine'])]))
    monkeypatch.setattr(precheck, '_get', fake_get)
    calls.update(ids=['a', 'b'], seen=['a', 'b'], engine='completed')
    assert not precheck.cmdwatch('t', 'o/r', 'x')                 # 다 반영됨
    calls.update(seen=['a'])
    assert precheck.cmdwatch('t', 'o/r', 'x')                     # 새 입력 + 엔진 쉼 → 띄움
    calls.update(engine='in_progress')
    assert not precheck.cmdwatch('t', 'o/r', 'x')                 # 엔진이 돌고 있으면 알아서 반영


def test_add_shares_averages_price(cal, cfg, tmp_path):
    cmds = FakeCmds()
    eng = make_live(cal, cfg, tmp_path, '2026-11-24', 21, 0, CaptureNtfy())
    eng.cmds = cmds
    eng.tick()
    eng.plans['final'].reset_position()
    cash0 = eng.plans['final'].cash
    cmds.post(dict(v=1, a='add', sym='SOXL', px='41.32', q='70'))
    cmds.post(dict(v=1, a='add', sym='SOXL', px='41.10', q='90'))
    eng.clock.t += 60
    eng.tick()
    pos = eng.plans['final'].pos
    assert pos['q'] == 160 and pos['px'] == pytest.approx((70 * 41.32 + 90 * 41.10) / 160)
    assert eng.plans['final'].cash == pytest.approx(cash0 - (70 * 41.32 + 90 * 41.10) * 1.001)
    assert eng.st['commands'][-1]['result'].startswith('SOXL 90주 @ $41.10 추가 매수 → 총 160주')
    cmds.post(dict(v=1, a='fix', sym='SOXL', px='41.20', q='150'))   # 고치기는 덮어쓰기
    eng.clock.t += 60
    eng.tick()
    assert (eng.plans['final'].pos['q'], eng.plans['final'].pos['px']) == (150, 41.20)
    cmds.post(dict(v=1, a='add', sym='SOXS', px='50', q='10'))       # 다른 종목은 거절
    eng.clock.t += 60
    eng.tick()
    assert '보유 중이에요' in eng.st['commands'][-1]['result'] and eng.plans['final'].pos['j'] == 0


def test_engine_constructor_accepts_cmds(cal, cfg, tmp_path):
    from engine.store import DataDir
    e = LiveEngine(cfg, cal, DataDir(str(tmp_path)), None, CaptureNtfy(), log=lambda *a: None, cmds=FakeCmds())
    assert e.cmds is not None


def test_test_button_changes_nothing(cal, cfg, tmp_path):
    ntfy, cmds = CaptureNtfy(), FakeCmds()
    eng = make_live(cal, cfg, tmp_path, D, 3, 40, ntfy)
    eng.cmds = cmds
    before = dict(eng.plans['final'].state())
    cmds.post(dict(v=1, a='done', k='test:button:1'))
    eng.tick()
    assert eng.plans['final'].state()['pos'] == before['pos'] and eng.plans['final'].cash == before['cash']
    assert any('테스트 버튼' in m['title'] for m in ntfy.sent if m['kind'] == 'control')


def test_live_fx_is_stored(cal, cfg, tmp_path):
    class Y:
        fail_streak, last_error = 0, None

        def chart(self, symbol, rng='2d', interval='5m', prepost=True):
            if symbol == 'KRW=X':
                return dict(meta=dict(regularMarketPrice=1333.9, regularMarketTime=1))
            return dict(timestamp=[], indicators=dict(quote=[{}]))

    eng = make_live(cal, cfg, tmp_path, D, 3, 40)
    eng.yahoo = Y()
    eng.tick()
    assert eng.st['fx']['rate'] == 1333.9
    eng.save()
    assert eng.st['view']['fx']['rate'] == 1333.9


def test_engine_starts_early_enough_for_cron_delays(cal, cfg):
    """GitHub 예약이 늦게 시작해도 03:25 ET 전에 엔진이 떠서 기다리도록: 02:07 ET 예약도 실행, 최대 100분 대기."""
    import sys
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from engine.runner import WAIT_MAX, window
    sys.path.insert(0, 'engine')
    import precheck
    mon_0207 = datetime(2026, 11, 30, 2, 7, tzinfo=ZoneInfo('America/New_York'))
    assert precheck.should_run('schedule', mon_0207, '')
    kind, at = window(cal, cfg, mon_0207.timestamp())
    assert kind == 'wait' and at - mon_0207.timestamp() <= WAIT_MAX


def test_after_close_view_rolls_to_next_session(cal, cfg, tmp_path):
    """장(애프터)이 끝나면: 기준가 = 오늘 정규장 마지막 종가, '오늘 이미 매수'는 다음 거래일 기준(비어 있음)."""
    eng = make_live(cal, cfg, tmp_path, '2026-11-24', 20, 30)      # 11/24(화) 20:30 ET = 애프터 끝난 뒤
    eng.tick()                                                         # 그날 봉을 모두 처리한 상태
    eng.plans['final'].used.add(('2026-11-24', 0))
    eng.save()
    v = eng.st['view']
    assert v['session_date'] == '2026-11-25' and v['ref_date'] == '2026-11-24'
    assert v['ref'] == list(eng.market.ref_close('2026-11-25'))
    assert v['plans']['final']['used'] == []
    eng.clock.t = et_epoch('2026-11-24', 19, 0)                       # 애프터 중에는 아직 오늘
    eng.save()
    assert eng.st['view']['session_date'] == '2026-11-24' and 'SOXL' in eng.st['view']['plans']['final']['used']


def test_day_market_buy_counts_for_next_session(cal, cfg, tmp_path):
    cmds = FakeCmds()
    eng = make_live(cal, cfg, tmp_path, '2026-11-24', 21, 0, CaptureNtfy())   # 데이마켓 시간에 직접 매수
    eng.cmds = cmds
    eng.tick()                                                         # 그날 봉을 모두 처리한 상태
    eng.plans['final'].reset_position()
    cmds.post(dict(v=1, a='buy', sym='SOXS', px='50', q='10'))
    eng.clock.t += 60
    eng.tick()
    assert ('2026-11-25', 1) in eng.plans['final'].used


# ---------- 앱 밖 거래 추가, 운용 금액 맞추기 ----------
def test_add_trade_adds_profit_to_cash(cal, cfg):
    s = Strategy(params_from_config(cfg, 'final'))
    cash0 = s.cash
    tr = s.add_trade(0, 50, 38.45, 40.35, et_epoch('2026-11-29', 22, 30), et_epoch('2026-11-30', 14, 0))
    expected = 50 * 40.35 * 0.999 - 50 * 38.45 * 1.001
    assert tr['pnl_usd'] == pytest.approx(expected) and tr['reason'] == 'manual' and tr['src'] == 'actual'
    assert s.cash == pytest.approx(cash0 + expected)


def test_set_cash_is_a_flow_not_profit(cal, cfg, tmp_path):
    cmds = FakeCmds()
    eng = make_live(cal, cfg, tmp_path, '2026-11-24', 21, 0, CaptureNtfy())
    eng.cmds = cmds
    eng.tick()
    eng.save()
    net0 = eng.st['view']['plans']['final']['net_krw']
    cmds.post(dict(v=1, a='trade', sym='SOXL', q='50', bpx='38.45', spx='40.35', st=str(et_epoch('2026-11-24', 14, 0))))
    eng.clock.t += 60
    eng.tick()
    eng.save()
    gain = (50 * 40.35 * 0.999 - 50 * 38.45 * 1.001) * 1330
    assert eng.st['view']['plans']['final']['net_krw'] == pytest.approx(net0 + gain, abs=1)
    cmds.post(dict(v=1, a='cash', krw='5,000,000'))
    eng.clock.t += 60
    eng.tick()
    eng.save()
    v = eng.st['view']['plans']['final']
    assert v['cash_krw'] == pytest.approx(5_000_000, abs=1)
    assert v['net_krw'] == pytest.approx(net0 + gain, abs=1)               # 손익은 그대로
    eqj = json.load(open(tmp_path / 'equity.json'))
    last = max(eqj['final_net'])
    assert eqj['final_net'][last] == pytest.approx(net0 + gain, abs=2)
    assert any('운용 현금을 5,000,000원으로' in m['title'] for m in eng.ntfy.sent)


def test_late_applied_input_uses_input_time(cal, cfg, tmp_path):
    """반영이 늦어져도 산 시각은 입력한 시각 (조기손절 60분 같은 시간 조건이 틀어지지 않게)."""
    cmds = FakeCmds()
    eng = make_live(cal, cfg, tmp_path, '2026-11-24', 21, 0, CaptureNtfy())
    eng.cmds = cmds
    eng.tick()
    eng.plans['final'].reset_position()
    t_input = et_epoch('2026-11-24', 21, 57)
    cmds.msgs.append(dict(id='late1', time=t_input, message=json.dumps(dict(v=1, a='add', sym='SOXS', px='44.85', q='86'))))
    eng.clock.t = et_epoch('2026-11-24', 22, 45)                     # 48분 늦게 반영
    eng.tick()
    assert eng.plans['final'].pos['ft'] == et_epoch('2026-11-24', 21, 55)
