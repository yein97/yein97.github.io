"""과거 데이터 재생이 research/expected 와 정확히 같은지 확인한다 (PROMPT 3번)."""
import csv
import json
import os

import pytest

from engine import replay

EXP = os.path.join(replay.EXPECTED, 'expected_results.json')
KEYS = {'final': 'final (momentum + early stop)', 'momentum': 'momentum (no early stop)', 'base': 'base safety plan'}


@pytest.fixture(scope='module')
def results(cal, cfg):
    return replay.full_results(cal, cfg)


@pytest.mark.parametrize('plan', ['final', 'momentum', 'base'])
def test_summary_matches_expected(results, plan):
    exp = json.load(open(EXP))['results'][KEYS[plan]]
    got = results[plan]
    assert round(got['net_krw']) == exp['net_krw']
    assert got['trades'] == exp['trades']
    assert got['wins'] == exp['wins']
    assert round(got['mdd'], 4) == exp['max_drawdown']
    assert got['exits'] == exp['exits']


def test_final_headline(results):
    r = results['final']
    assert round(r['net_krw']) == 8_456_726 and r['wins'] == 26 and r['trades'] == 31
    assert r['exits'] == dict(n_tp=17, n_tp2=5, n_floor=3, n_trail=1, n_sl=3, n_early=2)
    assert round(results['momentum']['net_krw']) == 7_242_690
    assert round(results['base']['net_krw']) == 5_594_054


def test_final_trades_row_by_row(results):
    got = replay.trade_rows(results['_strategies']['final'])
    exp = list(csv.DictReader(open(os.path.join(replay.EXPECTED, 'expected_trades_final.csv'))))
    assert len(got) == len(exp) == 31
    for g, e in zip(got, exp):
        assert g['etf'] == e['etf']
        assert g['signal_bar'] == e['signal_bar']
        assert g['fill'] == e['fill']
        assert g['exit_fill'] == e['exit_fill']
        assert g['entry_px'] == pytest.approx(float(e['entry_px']), abs=1e-4)
        assert g['exit_px'] == pytest.approx(float(e['exit_px']), abs=1e-4)
        assert g['shares'] == int(e['shares'])
        assert g['pnl_krw'] == int(e['pnl_krw'])
        assert g['reason'] == e['reason']


def test_independent_reference_engine_agrees(results):
    """기준 엔진(bt7.py)을 직접 돌려 같은 값을 내는지도 본다 (pandas 필요)."""
    pytest.importorskip('pandas')
    import sys
    sys.path.insert(0, os.path.join(replay.REF, 'scripts'))
    import pandas as pd
    import bt3
    import bt7
    m5 = pd.read_csv(os.path.join(replay.REF, 'out', 'bars_5m_all.csv'))
    ref = pd.read_csv(os.path.join(replay.REF, 'out', 'ref_closes_0925_0928.csv'))
    p5, d5 = bt3.close_tables(ref, m5)
    rv = bt7.rv_table(bt7.load_volume(os.path.join(replay.REF, 'data_yahoo', 'regular_volume_5m_10k.txt')))
    d = bt7.FTape(m5, sorted(m5.date.unique()), p5, d5, rv, 5)
    r = bt7.sim(d, C='mom_any', TP2=0.15, FLOOR=0.03, TRAIL=0.05, EARLY=(60, 0.06))
    assert round(r['net_krw']) == round(results['final']['net_krw'])


def test_live_path_reproduces_replay(cal, cfg, results):
    """같은 데이터를 'Yahoo 응답 → 완성된 봉만 → 시각 맞춤 → 실시간 엔진' 경로로 흘려도 결과가 같아야 한다."""
    from engine import sim

    class Quiet:
        dry = True

        def send(self, m):
            pass

    eng = sim.simulate(cal, cfg, Quiet(), tick=300)
    for plan in ('final', 'base'):
        s, r = eng.plans[plan], results[plan]
        assert s.pos is None
        assert round((s.cash - s.p.seed_usd) * s.p.fx) == round(r['net_krw'])
        assert len(s.trades) == r['trades'] and sum(x['pnl_usd'] > 0 for x in s.trades) == r['wins']
    got = [(x['etf'], x['sig_t'], x['exit_t'], x['reason']) for x in eng.plans['final'].trades]
    exp = [(x['etf'], x['sig_t'], x['exit_t'], x['reason']) for x in results['_strategies']['final'].trades]
    assert got == exp
