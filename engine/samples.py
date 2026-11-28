"""모든 종류의 알림 견본 (테스트 토픽으로 보내 미리 받아 보기)."""
from __future__ import annotations

import time

from . import notify as N
from .strategy import params_from_config
from .timeutil import et_epoch


def sample_messages(cfg: dict, now: float = None) -> list:
    now = now or time.time()
    p = params_from_config(cfg, 'final')
    url = cfg['notify']['app_url']
    t = int(now // 300 * 300) - 300
    out = [
        N.event_message(dict(type='buy_signal', j=1, t=t, close=53.28, ref=49.00, chg=53.28 / 49 - 1, both=False, other_chg=-0.07,
                             est_q=70, budget=3759.4), p, now, url),
        N.event_message(dict(type='buy_signal', j=0, t=t, close=40.31, ref=37.38, chg=40.31 / 37.38 - 1, both=True,
                             other_chg=0.071, est_q=93, budget=3759.4), p, now, url),
        N.event_message(dict(type='extend', j=1, t=t, close=56.10, r=56.10 / 53.30 - 1, why=['fast', 'speed'], px=53.30), p, now, url),
    ]
    for kind, c in (('tp', 55.98), ('tp2', 61.30), ('floor', 54.90), ('trail', 57.40), ('sl', 46.90), ('early', 50.10)):
        cost = 70 * 53.30 * 1.001
        est = 70 * c * (1 - 0.0015) * (1 - 0.001) - cost
        out.append(N.event_message(dict(type='sell_signal', j=1, t=t, kind=kind, close=c, r=c / 53.30 - 1, px=53.30, q=70,
                                        est_pnl=est, cost=cost), p, now, url))
    out.append(N.event_message(dict(type='buy_cancel', j=1, t=t, sig=t - 600, late=600), p, now, url))
    d = '2026-11-30'
    b = dict(pre=et_epoch(d, 4), reg_open=et_epoch(d, 9, 30), reg_close=et_epoch(d, 16), post_end=et_epoch(d, 20))
    out.append(N.daily_message(d, (37.38, 49.00), (37.40, 48.95), p, '보유: 없음 (모델 현금 1,845만 원)', False, b, now, url, False))
    out.append(N.health_message('s1', '데이터 갱신 멈춤', ['마지막 봉 23:40 KST / 09:40 ET, 12분째 새 봉이 없어요.'], now, url))
    out.append(N.health_message('s2', 'Yahoo 요청 실패', ['3번 연속 실패: HTTP 429', '신호 판단이 멈춰 있어요. 복구되면 밀린 봉부터 처리해요.'], now, url))
    out.append(N.health_message('s3', '봉 처리 지연', ['봉 3개를 늦게 처리했어요 (최대 6분 늦음).'], now, url))
    out.append(N.msg('s4', '[입력 반영] 실제 매수 SOXS 70주 @ 53.40 — 이후 판단은 이 값 기준',
                     ['보유: SOXS 70주 @ 53.40 · 최근 53.55 (+0.3%)', N.footer(None, now)], N.NORMAL, ['memo'], url, now, 'control'))
    for m in out:
        m['title'] = '[테스트] ' + m['title']
    return out


def send_samples(cfg: dict, ntfy) -> int:
    bad = 0
    for m in sample_messages(cfg):
        try:
            ntfy.send(m)
            print('보냄:', m['title'])
        except Exception as e:  # noqa: BLE001
            bad += 1
            print('실패:', m['title'], e)
        time.sleep(1.5)
    return 1 if bad else 0
