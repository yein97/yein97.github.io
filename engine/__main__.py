"""python -m engine <명령>

  replay                      과거 데이터 재생 (최종안·탄력안·기본안 요약)
  run --data data             실시간 루프 (GitHub Actions 에서 사용)
  command --data data ...     실제 체결 입력을 inbox 에 넣기 (manual 워크플로에서 사용)
  notify-samples              모든 종류의 알림 견본을 테스트 토픽으로 보내기
  replay-day 2026-11-19       과거 하루를 1분 간격으로 빠르게 재생하며 테스트 토픽으로 알림
"""
from __future__ import annotations

import argparse
import os
import sys


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='python -m engine')
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('replay')
    r = sub.add_parser('run')
    r.add_argument('--data', default='data')
    r.add_argument('--max-minutes', type=float)
    r.add_argument('--once', action='store_true')
    r.add_argument('--no-git', action='store_true')
    c = sub.add_parser('command')
    c.add_argument('--data', default='data')
    c.add_argument('--action', required=True)
    c.add_argument('--symbol', default='')
    c.add_argument('--price', default='')
    c.add_argument('--qty', default='')
    c.add_argument('--source', default='manual-workflow')
    n = sub.add_parser('notify-samples')
    n.add_argument('--topic-env', default='NTFY_TOPIC_TEST')
    d = sub.add_parser('replay-day')
    d.add_argument('date')
    d.add_argument('--pace', type=float, default=1.0, help='실제 몇 초마다 1분씩 진행할지 (0 이면 최대한 빨리)')
    d.add_argument('--start', default='03:25')
    d.add_argument('--end', default=None)
    d.add_argument('--topic-env', default='NTFY_TOPIC_TEST')
    a = ap.parse_args(argv)

    from .calendar import Calendar
    from .config import load_config
    cfg = load_config()

    if a.cmd == 'replay':
        from . import replay
        return replay.main()

    if a.cmd == 'command':
        from .live import ACTIONS
        from .store import DataDir
        if ACTIONS.get(a.action.strip()) is None:
            print(f'알 수 없는 입력: {a.action}', file=sys.stderr)
            return 2
        if ACTIONS[a.action.strip()] == 'buy':
            try:
                assert float(a.price) > 0 and int(float(a.qty)) > 0 and a.symbol.upper() in ('SOXL', 'SOXS')
            except (ValueError, AssertionError):
                print('매수 체결에는 종목, 체결가(>0), 수량(>0)이 필요해요.', file=sys.stderr)
                return 2
        p = DataDir(a.data).add_command(dict(action=a.action.strip(), symbol=a.symbol.upper(), price=a.price.strip(),
                                             qty=a.qty.strip(), source=a.source))
        print('입력 저장:', os.path.basename(p))
        return 0

    from .notify import Ntfy
    if a.cmd == 'run':
        from .runner import run_live
        return run_live(cfg, Calendar(), a.data, a.max_minutes, a.once, not a.no_git)

    topic = os.environ.get(a.topic_env) or None
    ntfy = Ntfy(cfg['notify']['server'], topic, os.environ.get('NTFY_TOKEN') or None)
    if topic is None:
        print(f'{a.topic_env} 가 비어 있어 알림은 화면에만 출력해요.')
    if a.cmd == 'notify-samples':
        from .samples import send_samples
        return send_samples(cfg, ntfy)
    if a.cmd == 'replay-day':
        from .sim import replay_day
        replay_day(Calendar(), cfg, a.date, ntfy, pace=a.pace, start=a.start, end=a.end)
        return 0
    return 1


if __name__ == '__main__':
    sys.exit(main())
